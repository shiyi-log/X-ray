"""Offline GitHub release contract tests. No installer or workflow is run."""

import hashlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from scripts import release_github as release


TAG = "v0.0.22"
SHA = "a" * 40
OBJECT = "b" * 40
ORG = "shiyi-work/X-ray"
PERSONAL = "shiyi-log/X-ray"
BASE = "xray-installer-0.0.22"


def make_files(root=None):
    manifest = json.dumps({"version": TAG[1:], "tag": TAG, "commit": SHA}).encode()
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        info = tarfile.TarInfo(BASE + "/release-manifest.json")
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
        if root:
            for path in root.rglob("*"):
                if path.is_file():
                    archive.add(path, arcname=BASE + "/" + path.relative_to(root).as_posix())
    files = {BASE + ".tar.gz": packed.getvalue(), BASE + "-manifest.json": manifest}
    files["SHA256SUMS"] = b"".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode()
        for name, data in files.items()
    )
    return files


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.files = make_files()
        self.published = {}
        self.hidden_drafts = set()
        self.tags = {}
        self.assets = {}
        self.writes = []
        self.main = SHA
        self.latest = {ORG: "v0.0.21", PERSONAL: "v0.0.21"}
        self.after_upload = None
        self.metadata = {
            ORG: {"id": 1503366856, "parent": {"id": 1389397460}, "fork": True},
            PERSONAL: {"id": 1389397460, "fork": False},
        }
        for name, metadata in self.metadata.items():
            metadata.update(full_name=name, visibility="public", default_branch="main", archived=False)
        self.enterContext(patch.dict(os.environ, {"GH_TOKEN": "org-test", "MIRROR_TOKEN": "mirror-test"}))
        self.enterContext(patch.object(release.GitHub, "api", autospec=True, side_effect=self.api))
        self.build = self.enterContext(patch.object(release, "build", return_value=self.files))
        self.real_check_package = release.check_package
        self.check_package = self.enterContext(patch.object(release, "check_package"))
        self.local = self.enterContext(patch.object(release, "local_notes", return_value="release notes"))

    def api(self, gh, path, method="GET", data=None, *, content_type=None, download=False):
        name = gh.repo
        current = self.published.get(name)
        if method == "GET":
            if path == "":
                return self.metadata[name]
            if path == "git/ref/heads/main":
                return {"object": {"sha": self.main}}
            if path.startswith("git/matching-refs/tags/"):
                if name not in self.tags:
                    return []
                return [{"ref": "refs/tags/" + TAG, "object": {"type": "tag", "sha": self.tags[name]}}]
            if path.startswith("git/tags/"):
                return {"sha": path.split("/")[-1], "tag": TAG, "object": {"type": "commit", "sha": SHA}}
            if path.startswith("releases?"):
                if name in self.hidden_drafts and not gh.writable and current and current["draft"]:
                    return []
                return [deepcopy(current)] if current else []
            if path == "releases/latest":
                return {"tag_name": self.latest[name]}
            if path.startswith("releases/assets/"):
                self.assertTrue(download)
                return self.assets[name, int(path.rsplit("/", 1)[1])]
            if path == "releases/1":
                return deepcopy(current)
        self.writes.append((name, method, path))
        if method == "POST":
            if path == "git/tags":
                self.assertEqual((data["tag"], data["object"], data["type"]), (TAG, SHA, "commit"))
                return {"sha": OBJECT}
            if path == "git/refs":
                self.assertNotIn(name, self.tags)
                self.assertEqual(data, {"sha": OBJECT, "ref": "refs/tags/" + TAG})
                self.tags[name] = data["sha"]
                return {}
            if path == "releases":
                self.assertIsNone(current)
                self.assertTrue(data["draft"])
                self.published[name] = dict(data, id=1, assets=[])
                return deepcopy(self.published[name])
            if path.startswith("releases/1/assets?name="):
                self.assertTrue(current["draft"])
                filename = path.split("=", 1)[1].split("&")[0]
                asset = {
                    "name": filename, "id": len(current["assets"]) + 1, "size": len(data),
                    "content_type": content_type, "state": "uploaded", "label": "",
                    "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                }
                current["assets"].append(asset)
                self.assets[name, asset["id"]] = data
                if self.after_upload and len(current["assets"]) == 3:
                    self.after_upload()
                return deepcopy(asset)
        if method == "PATCH" and path == "releases/1":
            self.assertTrue(current["draft"])
            self.assertEqual(len(current["assets"]), 3)
            current.update(data)
            if data["make_latest"] == "true":
                self.latest[name] = current["tag_name"]
            return deepcopy(current)
        self.fail("unexpected GitHub request")

    def run_mode(self, mode):
        release.run(mode, TAG, SHA)

    def test_publish_and_repair_are_idempotent(self):
        self.run_mode("publish")
        self.assertFalse(self.published[ORG]["draft"])
        self.run_mode("mirror")
        self.assertEqual(self.tags, {ORG: OBJECT, PERSONAL: OBJECT})
        self.assertEqual(self.published[ORG]["assets"], self.published[PERSONAL]["assets"])
        self.writes.clear()
        self.main = "c" * 40
        self.run_mode("plan")
        self.run_mode("mirror")
        self.assertEqual(self.writes, [])
        self.build.assert_called_once()

    def test_first_plan_is_read_only_and_rejects_existing_mirror_tag(self):
        self.run_mode("plan")
        self.tags[PERSONAL] = OBJECT
        with self.assertRaises(release.Stop):
            self.run_mode("plan")
        self.build.assert_not_called()
        self.assertFalse(self.writes)

    def test_new_stable_must_not_roll_latest_back(self):
        self.latest[ORG] = "v0.0.100"
        for mode in ["plan", "publish"]:
            with self.subTest(mode=mode), self.assertRaisesRegex(release.Stop, "newer"):
                self.run_mode(mode)
        self.assertFalse(self.writes)
        self.build.assert_not_called()

    def test_numeric_patch_increase_can_publish(self):
        self.latest = {ORG: "v0.0.9", PERSONAL: "v0.0.9"}
        self.run_mode("plan")
        self.run_mode("publish")
        self.assertEqual(self.latest[ORG], TAG)
        self.build.assert_called_once()

    def test_newer_stable_does_not_block_beta_plan(self):
        self.latest[ORG] = "v1.0.0"
        self.assertIn("Hidden drafts", release.run("plan", TAG + "-beta.1", SHA))
        self.build.assert_not_called()
        self.assertFalse(self.writes)

    def test_newer_release_during_build_prevents_first_write(self):
        def change_latest(_):
            self.latest[ORG] = "v0.1.0"
            return self.files

        self.build.side_effect = change_latest
        with self.assertRaisesRegex(release.Stop, "newer"):
            self.run_mode("publish")
        self.assertFalse(self.writes)

    def test_newer_release_during_organization_upload_leaves_draft(self):
        self.after_upload = lambda: self.latest.update({ORG: "v0.0.23"})
        with self.assertRaisesRegex(release.Stop, "newer"):
            self.run_mode("publish")
        self.assertTrue(self.published[ORG]["draft"])
        self.assertEqual(self.latest[ORG], "v0.0.23")
        self.assertFalse(any(method == "PATCH" for _, method, _ in self.writes))

    def test_plan_rejects_manifest_only_source_draft_without_writing(self):
        self.run_mode("publish")
        self.published[ORG]["draft"] = True
        self.latest[ORG] = "v0.0.21"
        self.check_package.side_effect = self.real_check_package
        self.build.reset_mock()
        self.writes.clear()
        with self.assertRaisesRegex(release.Stop, "Missing installer files"):
            self.run_mode("plan")
        self.build.assert_not_called()
        self.assertFalse(self.writes)

    def test_plan_accepts_complete_source_draft_without_rebuilding(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(release, "ROOT", Path(temp)):
            (Path(temp) / "installer").mkdir()
            for filename in ("VERSION", "CHANGELOG.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "installer/README.md"):
                (Path(temp) / filename).write_text("fixture")
            self.build.return_value = make_files(Path(temp))
            self.check_package.side_effect = self.real_check_package
            self.run_mode("publish")
            self.published[ORG]["draft"] = True
            self.latest[ORG] = "v0.0.21"
            self.build.reset_mock()
            self.check_package.reset_mock()
            self.writes.clear()
            self.assertIn("Hidden drafts", release.run("plan", TAG, SHA))
            self.check_package.assert_called_once()
            self.build.assert_not_called()
            self.assertFalse(self.writes)

    def test_plan_cannot_clear_a_hidden_source_draft(self):
        self.run_mode("publish")
        self.latest[ORG] = "v0.0.21"
        self.published[ORG].update(draft=True, body="conflicting draft")
        self.hidden_drafts.add(ORG)
        self.writes.clear()
        self.build.reset_mock()
        result = release.run("plan", TAG, SHA)
        self.assertNotIn("Ready for publication", result)
        self.assertIn("Hidden drafts", result)
        with self.assertRaisesRegex(release.Stop, "Conflicting source draft"):
            self.run_mode("publish")
        self.build.assert_not_called()
        self.assertFalse(self.writes)

    def test_anonymous_plan_cannot_clear_a_hidden_mirror_draft(self):
        self.run_mode("publish")
        self.tags[PERSONAL] = OBJECT
        self.published[PERSONAL] = dict(self.published[ORG], draft=True, body="conflicting draft")
        self.hidden_drafts.add(PERSONAL)
        self.writes.clear()
        result = release.run("plan", TAG, SHA)
        self.assertIn("Mirror pending", result)
        self.assertIn("Hidden drafts", result)
        with self.assertRaisesRegex(release.Stop, "Mirror release metadata conflict"):
            self.run_mode("mirror")
        self.assertFalse(self.writes)

    def test_invalid_inputs_stop_before_github(self):
        for tag, sha in [("../main", SHA), ("v01.0.0", SHA), (TAG, SHA[:7]), (TAG, SHA + "\n")]:
            with self.subTest(tag=tag, sha=sha), self.assertRaises(release.Stop):
                release.run("publish", tag, sha)
        release.GitHub.api.assert_not_called()

    def test_wrong_identity_or_moved_main_cannot_create_tag(self):
        self.main = "c" * 40
        with self.assertRaises(release.Stop):
            self.run_mode("publish")
        self.main = SHA
        self.metadata[ORG]["id"] = 1
        with self.assertRaises(release.Stop):
            self.run_mode("publish")
        self.assertFalse(self.writes)
        self.build.assert_not_called()

    def test_repeat_publish_is_read_only(self):
        self.run_mode("publish")
        self.writes.clear()
        self.run_mode("publish")
        self.assertFalse(self.writes)
        self.build.assert_called_once()

    def test_recover_from_existing_archive_without_rebuilding(self):
        self.run_mode("publish")
        source = self.published[ORG]
        source["draft"] = True
        self.latest[ORG] = "v0.0.21"
        source["assets"] = source["assets"][:1]
        self.writes.clear()
        self.run_mode("publish")
        self.build.assert_called_once()
        self.assertEqual(self.check_package.call_count, 2)
        self.assertFalse(source["draft"])
        self.assertEqual([m for _, m, _ in self.writes], ["POST", "POST", "PATCH"])

    def test_published_asset_changed_or_missing_fails_closed(self):
        self.run_mode("publish")
        self.writes.clear()
        self.assets[ORG, 1] = b"corrupt"
        with self.assertRaises(release.Stop):
            self.run_mode("mirror")
        self.published[ORG]["assets"].clear()
        with self.assertRaises(release.Stop):
            self.run_mode("publish")
        self.assertFalse(self.writes)

    def test_unauthorized_destination_never_receives_source_writes(self):
        self.run_mode("publish")
        self.writes.clear()
        for token in ["", "org-test"]:
            with patch.dict(os.environ, MIRROR_TOKEN=token), self.assertRaises(release.Stop):
                self.run_mode("mirror")
        self.metadata[PERSONAL]["visibility"] = "private"
        with self.assertRaises(release.Stop):
            self.run_mode("mirror")
        self.assertFalse(self.writes)

    def test_mirror_conflict_is_not_overwritten(self):
        self.run_mode("publish")
        self.run_mode("mirror")
        self.writes.clear()
        self.published[PERSONAL]["body"] += " changed"
        for mode in ["mirror", "plan"]:
            with self.assertRaises(release.Stop):
                self.run_mode(mode)
        self.assertFalse(self.writes)

    def test_different_annotated_object_for_same_commit_is_blocked(self):
        self.run_mode("publish")
        self.tags[PERSONAL] = "c" * 40
        self.writes.clear()
        for mode in ["mirror", "plan"]:
            with self.assertRaises(release.Stop):
                self.run_mode(mode)
        self.assertFalse(self.writes)

    def test_history_repair_preserves_latest_and_does_not_repeat_uploads(self):
        self.run_mode("publish")
        self.latest = {ORG: "v0.0.23", PERSONAL: "v0.0.23"}
        self.run_mode("mirror")
        target = self.published[PERSONAL]
        self.assertEqual(target["make_latest"], "false")
        target["draft"] = True
        target["assets"].pop()
        self.writes.clear()
        self.run_mode("mirror")
        self.assertEqual([m for _, m, _ in self.writes], ["POST", "PATCH"])
        self.build.assert_called_once()

    def test_later_release_during_upload_prevents_latest_rollback(self):
        self.run_mode("publish")
        self.after_upload = lambda: self.latest.update({ORG: "v0.0.23", PERSONAL: "v0.0.23"})
        self.run_mode("mirror")
        self.assertEqual(self.published[PERSONAL]["make_latest"], "false")
        self.assertFalse(self.published[PERSONAL]["draft"])

    def test_current_release_is_still_marked_latest(self):
        self.run_mode("publish")
        self.latest[PERSONAL] = "v0.0.9"
        self.assertIn("Mirror pending", release.run("plan", TAG, SHA))
        self.run_mode("mirror")
        self.assertEqual(self.published[PERSONAL]["make_latest"], "true")
        self.assertEqual(self.latest[PERSONAL], TAG)

    def test_new_release_plan_detects_independent_mirror_advance(self):
        self.latest[PERSONAL] = "v0.0.100"
        with self.assertRaisesRegex(release.Stop, "ahead"):
            self.run_mode("plan")
        self.build.assert_not_called()
        self.assertFalse(self.writes)

    def test_mirror_ahead_before_start_blocks_plan_and_mirror_without_writes(self):
        self.run_mode("publish")
        self.latest[PERSONAL] = "v0.0.100"
        self.writes.clear()
        for mode in ("plan", "mirror"):
            with self.subTest(mode=mode), self.assertRaisesRegex(release.Stop, "ahead"):
                self.run_mode(mode)
        self.assertFalse(self.writes)
        self.assertEqual(self.latest[PERSONAL], "v0.0.100")

    def test_mirror_advance_during_upload_keeps_draft_until_resolved(self):
        self.run_mode("publish")
        self.writes.clear()
        self.after_upload = lambda: self.latest.update({PERSONAL: "v0.0.23"})
        with self.assertRaisesRegex(release.Stop, "ahead"):
            self.run_mode("mirror")
        self.assertTrue(self.published[PERSONAL]["draft"])
        self.assertEqual(self.latest[PERSONAL], "v0.0.23")
        self.assertFalse(any(method == "PATCH" for _, method, _ in self.writes))
        self.writes.clear()
        with self.assertRaisesRegex(release.Stop, "ahead"):
            self.run_mode("plan")
        self.assertFalse(self.writes)
        self.latest[ORG] = "v0.0.23"
        self.run_mode("mirror")
        self.assertEqual(self.writes, [(PERSONAL, "PATCH", "releases/1")])
        self.assertEqual(self.published[PERSONAL]["make_latest"], "false")
        self.assertEqual(self.latest[PERSONAL], "v0.0.23")

    def test_historical_copy_preserves_a_lagging_mirrors_latest(self):
        self.run_mode("publish")
        self.latest[ORG] = "v0.0.23"
        self.run_mode("mirror")
        self.assertEqual(self.published[PERSONAL]["make_latest"], "false")
        self.assertEqual(self.latest[PERSONAL], "v0.0.21")
        self.writes.clear()
        for mode in ("plan", "mirror"):
            self.assertIn("Both releases verified", release.run(mode, TAG, SHA))
        self.assertFalse(self.writes)
        self.latest[PERSONAL] = "v0.0.24"
        with self.assertRaisesRegex(release.Stop, "ahead"):
            self.run_mode("mirror")
        self.assertFalse(self.writes)

    def test_existing_release_with_stale_mirror_latest_fails_without_writes(self):
        self.run_mode("publish")
        self.run_mode("mirror")
        self.latest[PERSONAL] = "v0.0.21"
        self.writes.clear()
        for mode in ["plan", "mirror"]:
            with self.subTest(mode=mode), self.assertRaisesRegex(release.Stop, "Latest release mismatch"):
                self.run_mode(mode)
        self.assertFalse(self.writes)

    def test_historical_release_with_matching_newer_latest_is_verified(self):
        self.run_mode("publish")
        self.run_mode("mirror")
        self.latest = {ORG: "v0.0.23", PERSONAL: "v0.0.23"}
        self.writes.clear()
        for mode in ["plan", "mirror"]:
            self.assertIn("Both releases verified", release.run(mode, TAG, SHA))
        self.assertFalse(self.writes)

    def test_draft_attachment_conflict_never_publishes(self):
        self.run_mode("publish")
        self.run_mode("mirror")
        self.writes.clear()
        target = self.published[PERSONAL]
        target["draft"] = True
        self.assets[PERSONAL, 3] = b"other"
        target["assets"][2].update(size=5, digest="sha256:" + release.digest(b"other"))
        with self.assertRaises(release.Stop):
            self.run_mode("mirror")
        self.assertTrue(target["draft"])
        self.assertFalse(self.writes)

    def test_changed_source_during_build_cannot_create_tag(self):
        def change_main(_):
            self.main = "c" * 40
            return self.files

        self.build.side_effect = change_main
        with self.assertRaises(release.Stop):
            self.run_mode("publish")
        self.assertFalse(self.writes)

    def test_mirror_rechecks_draft_after_slow_source_verification(self):
        self.run_mode("publish")
        self.writes.clear()
        original = release.download

        def concurrent_change(gh, snapshot, tag, sha):
            files = original(gh, snapshot, tag, sha)
            if gh.repo == ORG and PERSONAL in self.published:
                self.published[PERSONAL]["body"] = "concurrent edit"
            return files

        with patch.object(release, "download", concurrent_change), self.assertRaises(release.Stop):
            self.run_mode("mirror")
        self.assertTrue(self.published[PERSONAL]["draft"])
        self.assertFalse(any(method == "PATCH" for _, method, _ in self.writes))

    def test_mirror_rechecks_original_tag_object_after_source_verification(self):
        self.run_mode("publish")
        self.writes.clear()
        original = release.download

        def replace_tag(gh, snapshot, tag, sha):
            files = original(gh, snapshot, tag, sha)
            if gh.repo == ORG and PERSONAL in self.published:
                self.tags[PERSONAL] = "d" * 40  # Different annotation, same commit.
            return files

        with patch.object(release, "download", replace_tag), self.assertRaises(release.Stop):
            self.run_mode("mirror")
        self.assertTrue(self.published[PERSONAL]["draft"])
        self.assertFalse(any(method == "PATCH" for _, method, _ in self.writes))

    def test_conflicting_asset_during_upload_leaves_draft(self):
        self.run_mode("publish")
        self.writes.clear()

        def replace_attachment():
            self.assets[PERSONAL, 3] = b"other"
            self.published[PERSONAL]["assets"][2].update(size=5, digest="sha256:" + release.digest(b"other"))

        self.after_upload = replace_attachment
        with self.assertRaises(release.Stop):
            self.run_mode("mirror")
        self.assertTrue(self.published[PERSONAL]["draft"])
        self.assertFalse(any(method == "PATCH" for _, method, _ in self.writes))


class ClientTests(unittest.TestCase):
    def test_only_retry_reads(self):
        client = release.GitHub(ORG, "org-test", writable=True)
        with patch.object(release.time, "sleep"), patch.object(release, "command") as cmd:
            cmd.side_effect = [TimeoutError(), b"{}", TimeoutError()]
            self.assertEqual(client.api(""), {})
            with self.assertRaises(release.Stop):
                client.api("releases", "POST", {})
            self.assertEqual(cmd.call_count, 3)

    def test_local_checkout_must_match_head_and_first_changelog_entry(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(release, "ROOT", Path(temp)):
            (Path(temp) / "VERSION").write_text("0.0.22\n")
            notes = Path(temp) / "CHANGELOG.md"
            notes.write_text("## 0.0.21 - 2026-12-22\n\nOld release\n")
            with patch.object(release, "command", side_effect=[SHA.encode(), b""]):
                with self.assertRaises(release.Stop):
                    release.local_notes(TAG, SHA)
            notes.write_text("## 0.0.22 - 2026-12-26\n\nLatest release\n\n" + notes.read_text())
            with patch.object(release, "command", side_effect=[SHA.encode(), b""]):
                self.assertEqual(release.local_notes(TAG, SHA), "## 0.0.22 - 2026-12-26\n\nLatest release\n")
            with patch.object(release, "command", return_value=b"wrong"), self.assertRaises(release.Stop):
                release.local_notes(TAG, SHA)

    def test_draft_archive_missing_package_files_is_rejected(self):
        with self.assertRaises(release.Stop):
            release.check_package(make_files()[BASE + ".tar.gz"], TAG)

    def test_build_subprocess_does_not_inherit_access_credentials(self):
        with patch.dict(os.environ, GH_TOKEN="a", MIRROR_TOKEN="b", GITHUB_TOKEN="c"):
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"")) as call:
                release.command(["git", "status"])
        env = call.call_args.kwargs["env"]
        self.assertFalse({"GH_TOKEN", "MIRROR_TOKEN", "GITHUB_TOKEN"} & env.keys())

    def test_upload_uses_temporary_file_and_only_the_selected_credential(self):
        def inspect(args, **kwargs):
            path = Path(args[args.index("--input") + 1])
            self.assertEqual(path.read_bytes(), b"asset")
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(kwargs, {"GH_TOKEN": "mirror-test"})
            self.assertNotIn("mirror-test", args)
            return b"{}"

        with patch.object(release, "command", side_effect=inspect) as request:
            release.GitHub(PERSONAL, "mirror-test", writable=True).api(
                "releases/1/assets?name=test", "POST", b"asset", content_type="application/octet-stream",
            )
        self.assertFalse(Path(request.call_args.args[0][-1]).exists())

    def test_gh_login_is_read_only_outside_actions(self):
        with patch.dict(os.environ, GITHUB_ACTIONS=""), patch.object(release, "command", return_value=b"{}") as cmd:
            release.GitHub(ORG, None).api("")
            self.assertNotIn("GH_TOKEN", cmd.call_args.kwargs)
            for client in [release.GitHub(ORG, None, writable=True), release.GitHub(ORG, "read-only")]:
                with self.assertRaises(release.Stop):
                    client.api("releases", "POST", {})
            cmd.assert_called_once()

    def test_no_exception_detail_in_log(self):
        with patch.object(release, "run", side_effect=ValueError("private upstream message")):
            with patch("sys.argv", ["release", "plan", "--tag", TAG, "--sha", SHA]), patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(release.main(), 1)
                self.assertNotIn("private upstream message", err.getvalue())
