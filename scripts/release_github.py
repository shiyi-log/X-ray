"""Publish a pinned X-ray installer or copy its verified GitHub release."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "shiyi-work/X-ray"
TARGET = "shiyi-log/X-ray"
REPOS = {SOURCE: 1503366856, TARGET: 1389397460}
FIELDS = ("tag_name", "target_commitish", "name", "body", "prerelease")
STABLE_TAG = r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
PLAN_LIMIT = " Hidden drafts are not verified. Each authorized write stage rechecks its repository."


class Stop(Exception):
    """Only static, non-sensitive diagnostics may reach the workflow log."""


def require(condition, reason):
    if not condition:
        raise Stop(reason)


def command(args, *, data=None, **env):
    # Keep both GitHub credentials out of build and Git subprocesses.
    result = subprocess.run(
        args, input=data, capture_output=True, cwd=ROOT, timeout=120,
        env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", ""), **env},
    )
    require(result.returncode == 0, "Command failed. Inspect repository access and retry.")
    return result.stdout


class GitHub:
    def __init__(self, repo, token, *, writable=False):
        self.repo = repo
        self.token = token
        self.writable = writable

    def api(self, path, method="GET", data=None, *, content_type=None, download=False):
        require((method == "GET" and data is None) or (self.writable and self.token),
                "Refusing an unauthorized GitHub write.")
        for attempt in range(3):
            try:
                return self._request(path, method, data, content_type, download)
            except (OSError, HTTPException, subprocess.TimeoutExpired, Stop, json.JSONDecodeError) as exc:
                # A failed write is ambiguous. Reconcile the remote state on a new run.
                if method != "GET" or attempt == 2 or getattr(exc, "code", 500) < 500:
                    raise Stop(f"{method} failed for {self.repo}. Check GitHub access and retry.") from None
                time.sleep(2 ** attempt)

    def _request(self, path, method, data, content_type, download):
        endpoint = f"repos/{self.repo}" + (f"/{path}" if path else "")
        if not self.token and os.environ.get("GITHUB_ACTIONS"):
            # Actions plans inspect the public mirror without sharing a source token.
            headers = {"Accept": "application/octet-stream"} if download else {}
            request = Request("https://api.github.com/" + endpoint, headers=headers)
            with urlopen(request, timeout=35) as response:
                raw = response.read()
        else:
            if content_type:
                endpoint = "https://uploads.github.com/" + endpoint
            args = ["gh", "api", endpoint, "--method", method]
            if download:
                args.extend(["-H", "Accept: application/octet-stream"])
            if content_type:
                # GitHub's asset endpoint needs a fixed Content-Length.
                with tempfile.TemporaryDirectory() as folder:
                    asset = Path(folder) / "asset"
                    asset.write_bytes(data)
                    args.extend(["-H", "Content-Type: " + content_type, "--input", str(asset)])
                    return json.loads(command(args, GH_TOKEN=self.token))
            if data is not None:
                args.extend(["--input", "-"])
                data = json.dumps(data).encode()
            # Only an interactive, read-only plan can use the local gh login.
            raw = command(args, data=data, **({"GH_TOKEN": self.token} if self.token else {}))
        return raw if download else json.loads(raw)

    def identity(self):
        repo = self.api("")
        require(
            repo["id"] == REPOS[self.repo] and repo["full_name"] == self.repo
            and repo["visibility"] == "public" and not repo["archived"]
            and repo["default_branch"] == "main" and repo["fork"] == (self.repo == SOURCE)
            and (repo.get("parent") or {}).get("id") == (REPOS[TARGET] if self.repo == SOURCE else None),
            "Repository identity, visibility or fork relationship changed.",
        )

    def tag(self, tag, sha):
        refs = self.api(f"git/matching-refs/tags/{tag}")
        ref = next((r for r in refs if r["ref"] == "refs/tags/" + tag), None)
        if ref is None:
            return None
        require(ref["object"]["type"] == "tag", "Expected an annotated tag.")
        oid = ref["object"]["sha"]
        obj = self.api("git/tags/" + oid)
        require(
            obj["sha"] == oid and obj["tag"] == tag
            and obj["object"]["type"] == "commit" and obj["object"]["sha"] == sha,
            "Tag does not match the pinned commit.",
        )
        return oid

    def release(self, tag):
        # The by-tag endpoint alone cannot reliably distinguish drafts from absence.
        found = []
        page = 1
        while True:
            entries = self.api(f"releases?per_page=100&page={page}")
            found.extend(r for r in entries if r["tag_name"] == tag)
            if len(entries) < 100:
                break
            page += 1
        require(len(found) <= 1, "Duplicate release or pending drafts.")
        return found[0] if found else None

    def create_ref(self, tag, sha, oid):
        self.api("git/refs", "POST", {"ref": "refs/tags/" + tag, "sha": oid})
        require(self.tag(tag, sha) == oid, "Created tag differs from expected object.")


def local_notes(tag, sha):
    require(command(["git", "rev-parse", "HEAD"]).decode().strip() == sha, "Wrong checkout.")
    require(not command([
        "git", "status", "--porcelain", "--ignored", "--untracked-files=all", "--",
        "installer", "VERSION", "CHANGELOG.md", "LICENSE", "THIRD_PARTY_NOTICES.md",
        "scripts/package-installer-release.sh", "scripts/release_github.py",
    ]), "Dirty release inputs.")
    version = (ROOT / "VERSION").read_text().strip()
    require(tag == "v" + version, "VERSION mismatch.")
    sections = re.split(r"(?m)^## ", (ROOT / "CHANGELOG.md").read_text())
    match = re.match(r"^" + re.escape(version) + r" - \d{4}-\d{2}-\d{2}\n", sections[1]) if len(sections) > 1 else None
    require(match and sections[1][match.end():].strip(), "Missing current changelog entry.")
    return "## " + sections[1].rstrip() + "\n"


def names(tag):
    base = "xray-installer-" + tag[1:]
    return {
        base + ".tar.gz": "application/x-gtar",
        base + "-manifest.json": "application/json",
        "SHA256SUMS": "application/octet-stream",
    }


def build(tag):
    with tempfile.TemporaryDirectory() as folder:
        command(["bash", "scripts/package-installer-release.sh", tag[1:]],
                XRAY_RELEASE_DIST_DIR=folder, XRAY_RELEASE_TAG=tag)
        return {name: (Path(folder) / name).read_bytes() for name in names(tag)}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def recover(archive, tag, sha):
    # The archive is uploaded first. A retry can restore both sidecars from it.
    packed, manifest, sums = names(tag)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
        member = bundle.getmember(packed.removesuffix(".tar.gz") + "/release-manifest.json")
        require(member.isfile() and member.size < 1024 * 1024, "Invalid embedded manifest.")
        raw = bundle.extractfile(member).read()
    metadata = json.loads(raw)
    require(metadata["tag"] == tag and metadata["version"] == tag[1:] and metadata["commit"] == sha,
            "Installer manifest differs from the pinned release.")
    files = {packed: archive, manifest: raw}
    files[sums] = b"".join(f"{digest(data)}  {name}\n".encode() for name, data in files.items())
    return files


def check_package(archive, tag):
    """An unfinished draft must not substitute files for the trusted checkout."""
    base = "xray-installer-" + tag[1:] + "/"
    expected = {base + n: ROOT / n for n in ("VERSION", "CHANGELOG.md", "LICENSE", "THIRD_PARTY_NOTICES.md")}
    for path in (ROOT / "installer").rglob("*"):
        if path.is_file():
            expected[base + path.relative_to(ROOT).as_posix()] = path
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
        for item in bundle:
            if item.isdir() or item.name == base + "release-manifest.json":
                continue
            path = expected.pop(item.name, None)
            require(item.isfile() and path and bundle.extractfile(item).read() == path.read_bytes(),
                    "Installer archive differs from the trusted checkout.")
    require(not expected, "Missing installer files.")


def download(gh, release, tag, sha):
    files = {}
    for asset in release["assets"]:
        name = asset["name"]
        require(
            name in names(tag) and name not in files and asset["state"] == "uploaded"
            and asset["content_type"] == names(tag)[name] and not asset["label"],
            "Unexpected, duplicate or incomplete release attachment.",
        )
        data = gh.api(f"releases/assets/{asset['id']}", download=True)
        require(len(data) == asset["size"] and "sha256:" + digest(data) == asset["digest"],
                "Attachment size or SHA256 mismatch.")
        files[name] = data
    if not release["draft"]:
        # Releases before the 0.0.x installer series carried no custom assets.
        if files or not re.fullmatch(r"v0\.(?:[789]|1[0-4])\.\d+", tag):
            packed = next(iter(names(tag)))
            require(packed in files and files == recover(files[packed], tag, sha),
                    "Incomplete release or SHA256SUMS mismatch.")
    return files


def metadata(release):
    return {key: release[key] for key in FIELDS}


def asset_snapshot(release):
    # Download counters may change during verification. IDs and digests must not.
    keys = ("id", "name", "size", "digest", "content_type", "label", "state")
    return sorted(tuple(asset[key] for key in keys) for asset in release["assets"])


def deliver(gh, current, spec, files, tag, sha, oid, before_publish):
    if current is None:
        current = gh.api("releases", "POST", {**spec, "draft": True, "make_latest": "false"})
    require(current["draft"] and metadata(current) == spec, "Conflicting draft.")
    path = f"releases/{current['id']}"
    present = download(gh, current, tag, sha)
    require(present.items() <= files.items(), "Draft contains different attachments.")
    for name, data in files.items():
        if name not in present:
            query = urlencode({"name": name, "label": ""})
            gh.api(f"{path}/assets?{query}", "POST", data, content_type=names(tag)[name])
    draft = gh.api(path)
    require(draft["draft"] and metadata(draft) == spec and download(gh, draft, tag, sha) == files,
            "Draft verification failed.")
    require(gh.tag(tag, sha) == oid, "Tag changed during upload.")
    # Decide Latest only after the final checks, under the workflow's cross-tag lock.
    latest = before_publish()
    # The source recheck may have taken several downloads. Re-read the draft
    # immediately before publishing and reject any intervening edits.
    final = gh.api(path)
    require(final["draft"] and metadata(final) == spec and asset_snapshot(final) == asset_snapshot(draft),
            "Draft changed during verification.")
    require(gh.tag(tag, sha) == oid, "Tag changed during verification.")
    gh.api(path, "PATCH", {"draft": False, "make_latest": "true" if latest else "false"})
    published = gh.api(path)
    require(not published["draft"] and metadata(published) == spec
            and download(gh, published, tag, sha) == files and gh.tag(tag, sha) == oid,
            "Published release verification failed.")
    if latest:
        require(gh.api("releases/latest")["tag_name"] == tag, "Latest release mismatch.")


def stable_version(tag):
    require(re.fullmatch(STABLE_TAG, tag, re.ASCII), "Expected a stable version tag.")
    return tuple(map(int, tag[1:].split(".")))


def mirror_latest(org, peer):
    # A lagging mirror is expected before a copy. Never roll an independent release back.
    source = org.api("releases/latest")["tag_name"]
    target = peer.api("releases/latest")["tag_name"]
    require(stable_version(target) <= stable_version(source), "Mirror Latest is ahead of the source.")
    return source, target


def run(mode, tag, sha):
    require(mode in ("plan", "publish", "mirror"), "Unknown mode.")
    require(re.fullmatch(STABLE_TAG + r"(?:-beta\.[1-9]\d*)?", tag, re.ASCII)
            and re.fullmatch("[0-9a-f]{40}", sha), "Invalid tag or SHA.")
    token = os.environ.get("GH_TOKEN")
    require(mode == "plan" or token, "Missing organization credential.")
    org = GitHub(SOURCE, token, writable=mode == "publish")
    org.identity()
    oid = org.tag(tag, sha)
    release = org.release(tag)
    require(not release or oid, "Release without its original tag.")

    def check_candidate():
        require(org.api("git/ref/heads/main")["object"]["sha"] == sha, "Organization main changed.")
        if "-" in tag:
            return False
        # The historical 0.14.x series predates the current 0.0.x release line.
        latest = org.api("releases/latest")["tag_name"]
        require(stable_version(tag) > stable_version(latest),
                "A new stable release must be newer than the current Latest.")
        return True

    if not release or release["draft"]:
        require(mode != "mirror", "Organization release is not published.")
        check_candidate()
        notes = local_notes(tag, sha)
        spec = dict(tag_name=tag, target_commitish=sha, name=f"X-ray {tag}",
                    body=notes, prerelease="-" in tag)
        require(not release or metadata(release) == spec, "Conflicting source draft.")
        existing = download(org, release, tag, sha) if release else {}
        packed = next(iter(names(tag)))
        require(not existing or packed in existing, "Missing original archive.")
        if existing:
            files = recover(existing[packed], tag, sha)
            require(existing.items() <= files.items(), "Draft contains different attachments.")
            check_package(files[packed], tag)
        if mode == "plan":
            peer = GitHub(TARGET, None)
            peer.identity()
            if not spec["prerelease"]:
                mirror_latest(org, peer)
            other = peer.tag(tag, sha)
            require(not peer.release(tag) and (other is None or other == oid),
                    "Conflicting release or tag on mirror.")
            return "Candidate and visible release records checked." + PLAN_LIMIT
        if not existing:
            files = build(tag)
            require(files == recover(files[packed], tag, sha), "Build verification failed.")
            check_package(files[packed], tag)
        check_candidate()
        if not oid:
            obj = org.api("git/tags", "POST", {
                "tag": tag, "message": spec["name"], "object": sha, "type": "commit",
            })
            oid = obj["sha"]
            org.create_ref(tag, sha, oid)

        deliver(org, release, spec, files, tag, sha, oid, check_candidate)
        return "Published and verified"

    files = download(org, release, tag, sha)
    if mode == "publish":
        return "Already published and verified"
    mirror_token = os.environ.get("MIRROR_TOKEN") if mode == "mirror" else None
    require(mode == "plan" or (mirror_token and mirror_token != token), "Missing independent mirror credential.")
    peer = GitHub(TARGET, mirror_token, writable=mode == "mirror")
    peer.identity()
    other = peer.tag(tag, sha)
    target = peer.release(tag)
    require(other == oid or (not other and not target), "Mirror tag conflict.")
    if target:
        require(metadata(target) == metadata(release), "Mirror release metadata conflict.")
        present = download(peer, target, tag, sha)
        require(present.items() <= files.items(), "Mirror files conflict.")
        if not target["draft"]:
            require(present == files, "Mirror is incomplete.")
            if not release["prerelease"]:
                source_latest, target_latest = mirror_latest(org, peer)
                if source_latest == tag:
                    require(target_latest == source_latest, "Latest release mismatch.")
            return "Both releases verified." + (PLAN_LIMIT if mode == "plan" else "")
    if not release["prerelease"]:
        mirror_latest(org, peer)
    if mode == "plan":
        return "Mirror pending." + PLAN_LIMIT

    def check_source():
        live = org.api(f"releases/{release['id']}")
        require(org.tag(tag, sha) == oid and not live["draft"] and metadata(live) == metadata(release)
                and download(org, live, tag, sha) == files, "Source changed during mirroring.")

        return not live["prerelease"] and mirror_latest(org, peer)[0] == tag

    if not other:
        peer.create_ref(tag, sha, oid)
    deliver(peer, target, metadata(release), files, tag, sha, oid, check_source)
    return "Mirror published and verified"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["plan", "publish", "mirror"])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--sha", required=True)
    args = parser.parse_args()
    try:
        print(run(args.mode, args.tag, args.sha))
    except Stop as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("Release operation failed. Check repository access and artifacts.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
