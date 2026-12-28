"""Fast-forward the X-ray mirror, retaining its required review on the exact commit."""

import argparse
import json
import os
import re
import subprocess
import sys
import time

SOURCE, SOURCE_ID = "shiyi-work/X-ray", 1503366856
TARGET, TARGET_ID = "shiyi-log/X-ray", 1389397460
AGENT_ID = 6141786


class SyncError(Exception):
    pass


def require(ok, message):
    if not ok:
        raise SyncError(message)


def api(repo, path="", data=None, method="GET"):
    env = os.environ.copy()
    token = env.pop("MIRROR_TOKEN", "")
    if repo == TARGET and token:
        env["GH_TOKEN"] = token
    if method != "GET":
        require(repo == TARGET, "Refusing to write to the source")
    args = ["gh", "api", "--hostname", "github.com", "--method", method, f"repos/{repo}{path}"]
    payload = None
    if data is not None:
        args += ["--input", "-"]
        payload = json.dumps(data).encode()
    # Only repeat reads. After an ambiguous write, rerun the entire reconciliation.
    for attempt in range(3):
        try:
            result = subprocess.run(
                args, env=env, input=payload, capture_output=True, timeout=35, check=False
            )
            if result.returncode == 0:
                return json.loads(result.stdout)
            status = re.search(rb"HTTP (\d{3})", result.stderr)
            code = status[1].decode() if status else "transport"
        except subprocess.TimeoutExpired:
            code = "timeout"
        if method != "GET" or code in {"401", "403", "404", "422"} or attempt == 2:
            raise SyncError(f"{method} {repo}{path} failed ({code}). Check the run and retry.")
        time.sleep(2**attempt)


def verify_pair():
    upstream, mirror = api(SOURCE), api(TARGET)
    for repo, name, repo_id in ((upstream, SOURCE, SOURCE_ID), (mirror, TARGET, TARGET_ID)):
        require(
            repo["id"] == repo_id and repo["full_name"] == name
            and repo["default_branch"] == "main" and not repo["archived"]
            and repo["visibility"] == "public",
            "Repository identity, visibility or default branch changed",
        )
    require(upstream["fork"] and upstream["parent"]["id"] == TARGET_ID and not mirror["fork"],
            "Unexpected fork relationship")


def head(repo):
    value = api(repo, "/git/ref/heads/main")["object"]["sha"]
    require(re.fullmatch(r"[a-f0-9]{40}", value), "Invalid main SHA")
    return value


def open_review():
    prs = api(TARGET, "/pulls?state=open&base=main&head=shiyi-work%3Amain")
    require(len(prs) <= 1, "Ambiguous mirror review")
    if prs:
        return prs[0]["number"]
    pr = api(TARGET, "/pulls", {
        "title": "同步组织 X-ray 主线",
        "body": "核对组织主线的原始提交。检查满足个人仓库保护规则后仅快进，不产生新的合并提交。",
        "head": "shiyi-work:main", "base": "main", "maintainer_can_modify": False,
    }, "POST")
    return pr["number"]


def clean_neutral_report(text):
    # Recognize only complete, known PR Agent reports. New formats need manual review.
    report = text.strip()
    if report == "未发现重大问题":
        return True
    return re.fullmatch(
        r"## PR 审查报告 🔍\n\n以下要点可帮助进行代码审查：\n\n<table>\n"
        r"<tr><td>⏱️&nbsp;<strong>预计审查工作量</strong>: [1-5] [🔵⚪]{5}</td></tr>\n"
        r"<tr><td>🧪&nbsp;<strong>(?:未找到相关测试|找到相关测试)</strong></td></tr>\n"
        r"<tr><td>🔒&nbsp;<strong>未发现安全隐患</strong></td></tr>\n"
        r"<tr><td>⚡&nbsp;<strong>未发现重大问题</strong></td></tr>\n</table>",
        report,
    ) is not None


def wait_for_review(number, source, target):
    print(f"Mirror review: https://github.com/{TARGET}/pull/{number}", flush=True)
    refreshes = 0
    for attempt in range(36):
        if attempt:
            time.sleep(10)
        pr = api(TARGET, f"/pulls/{number}")
        if pr["state"] != "open" and head(TARGET) == source:
            return
        for side, repo_id in (("head", SOURCE_ID), ("base", TARGET_ID)):
            ref = pr[side]
            require(ref["repo"]["id"] == repo_id and ref["ref"] == "main",
                    "Unexpected mirror review branches")
        require(not pr["draft"], "Mirror review is a draft")
        if (pr["head"]["sha"], pr["base"]["sha"]) != (source, target):
            # GitHub refreshes a branch PR asynchronously. Never merge the personal
            # base into organization main, or close someone else's review to refresh it.
            require(head(SOURCE) == source and head(TARGET) == target,
                    "Main changed while refreshing review. Rerun against current main.")
            require(refreshes < 6, "Stale branch PR. Inspect both refs and retry after GitHub refreshes.")
            refreshes += 1
            # Re-select the live branch pair, creating a new PR if the old one closed.
            number = open_review()
            print(f"Refreshing mirror review: https://github.com/{TARGET}/pull/{number}", flush=True)
            continue
        require(pr["state"] == "open", "Mirror review closed")
        runs = api(TARGET, f"/commits/{source}/check-runs?app_id={AGENT_ID}&filter=latest")
        reviews = [r for r in runs["check_runs"] if r["name"] == "PR Agent - Review"
                   and r["app"]["id"] == AGENT_ID and r["head_sha"] == source]
        if not reviews or reviews[0]["status"] != "completed":
            continue
        require(len(reviews) == 1, "Ambiguous PR Agent result")
        review = reviews[0]
        conclusion = review["conclusion"]
        # The mirror App can issue a nonblocking report as neutral. Never accept an empty skip.
        report = review.get("output", {}).get("text") or ""
        require(conclusion == "success" or (
            conclusion == "neutral" and clean_neutral_report(report)
        ), "PR Agent did not issue a clear review")
        if pr["mergeable_state"] == "clean":
            print(f"Mirror review {conclusion}, branch protection clean.")
            return
    raise SyncError("Timed out waiting for the mirror review. Inspect the PR and rerun.")


def reconcile(apply):
    verify_pair()
    source, target = head(SOURCE), head(TARGET)
    print(f"Source {source}, mirror {target}", flush=True)
    if source == target:
        print("Both main refs already match.")
        return
    diff = api(SOURCE, f"/compare/{target}...{source}?per_page=1")
    require(diff["status"] == "ahead" and diff["merge_base_commit"]["sha"] == target,
            "Mirror is ahead or has diverged. Do not force update.")
    require(apply, "Mirror is behind. Configure the mirror App or use the documented local retry.")
    wait_for_review(open_review(), source, target)
    verify_pair()
    require(head(SOURCE) == source, "Source advanced during review. Rerun for the new head.")
    current = head(TARGET)
    if current != source:
        require(current == target, "Mirror changed during review")
        api(TARGET, "/git/refs/heads/main", {"sha": source, "force": False}, "PATCH")
    require(head(TARGET) == source == head(SOURCE), "Post-sync verification failed. Rerun.")
    print(f"Verified fast-forward to {source}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Use the dedicated mirror App")
    mode.add_argument("--local", action="store_true", help="Explicit operator retry via local gh")
    args = parser.parse_args()
    if args.local:
        require(not os.getenv("GITHUB_ACTIONS"), "Local recovery cannot run in Actions")
    if args.apply:
        require(os.getenv("MIRROR_TOKEN"), "Mirror App token unavailable")
    reconcile(args.apply or args.local)


if __name__ == "__main__":
    try:
        main()
    except SyncError as error:
        print(f"::error::{error}", file=sys.stderr)
        sys.exit(1)
