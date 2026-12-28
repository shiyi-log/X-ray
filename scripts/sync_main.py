"""Fast-forward the X-ray mirror, retaining its required review on the exact commit."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

SOURCE, SOURCE_ID = "shiyi-work/X-ray", 1503366856
TARGET, TARGET_ID = "shiyi-log/X-ray", 1389397460
AGENT_ID = 6141786
AGENT_BOT_ID = 367158765
DISCUSSION_QUERY = """
query($number: Int!) {
  repository(owner: "shiyi-log", name: "X-ray") {
    databaseId
    pullRequests(first: 1, states: [OPEN, CLOSED, MERGED]) { totalCount }
    pullRequest(number: $number) {
      headRefOid baseRefOid headRefName baseRefName state isDraft reviewDecision
      headRepository { databaseId }
      baseRepository { databaseId }
      pendingReviews: reviews(first: 1, states: [PENDING]) { totalCount nodes { state } }
      reviewThreads(first: 100) { nodes { isResolved } pageInfo { hasNextPage } }
      latestReviews(first: 100) { nodes { state } pageInfo { hasNextPage } }
    }
  }
}
"""

# Only the known static hints in the mirror review can accompany a clean verdict.
RISK_HINTS = {
    "Sensitive paths": {
        f"<code>.github/workflows/{name}.yml</code>" for name in ("ci", "sync-main", "release")
    },
    "Risky shapes": {
        "<code>Credential or secret key</code> in <code>.github/workflows/sync-main.yml</code>",
        "<code>Credential or secret key</code> in <code>docs/workflow-templates/release.yml</code>",
        "<code>Removed Python function</code> in <code>tests/deploy/test_delivery_contract.py</code>",
        "<code>Removed Python function</code> in <code>tests/deploy/test_runner_workflows.py</code>",
    },
}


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
    discussion = path == "graphql"
    if discussion:
        require(repo == TARGET and method == "POST" and (data or {}).get("query") == DISCUSSION_QUERY,
                "Unexpected discussion query")
    endpoint = "graphql" if discussion else f"repos/{repo}{path}"
    args = ["gh", "api", "--hostname", "github.com", "--method", method, endpoint]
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
        if (method != "GET" and not discussion) or code in {"401", "403", "404", "422"} or attempt == 2:
            raise SyncError(f"{method} {endpoint} failed ({code}). Check the run and retry.")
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


def known_hints(total, rows):
    seen = set()
    count = 0
    for row in rows.split("<br>\n"):
        group = re.fullmatch(r"<strong>(Sensitive paths|Risky shapes) \(([0-9]+)\):</strong> (.+)", row)
        if not group or group[1] in seen:
            return False
        seen.add(group[1])
        items = group[3].split(", ")
        if (str(len(items)) != group[2] or len(set(items)) != len(items)
                or not set(items) <= RISK_HINTS[group[1]]):
            return False
        count += len(items)
    return str(count) == total


def clean_neutral_report(text):
    # Recognize only complete, known PR Agent reports. New formats need manual review.
    report = text.strip().replace("\r\n", "\n")
    if report == "未发现重大问题":
        return True
    match = re.fullmatch(
        r"## PR 审查报告 🔍\n\n以下要点可帮助进行代码审查：\n\n<table>\n"
        r"(?:<tr><td>⚠️&nbsp;<strong>Risk checks:</strong> ([0-9]+) finding\(s\) detected<br>\n"
        r"(.+(?:<br>\n.+)?)</td></tr>\n)?"
        r"<tr><td>⏱️&nbsp;<strong>预计审查工作量</strong>: [1-5] [🔵⚪]{5}</td></tr>\n"
        r"<tr><td>🧪&nbsp;<strong>(?:未找到相关测试|找到相关测试|此 PR 包含测试)</strong></td></tr>\n"
        r"<tr><td>🔒&nbsp;<strong>未发现安全隐患</strong></td></tr>\n"
        r"<tr><td>⚡&nbsp;<strong>未发现重大问题</strong></td></tr>\n</table>",
        report,
    )
    return bool(match and (not match[1] or known_hints(match[1], match[2])))


def verify_discussion(number, source, target, history_size=None):
    # REST review comments do not expose whether the thread was resolved.
    result = api(TARGET, "graphql", {"query": DISCUSSION_QUERY, "variables": {"number": number}}, "POST")
    require(not result.get("errors"), "Could not verify mirror review discussions")
    repository = (result.get("data") or {}).get("repository")
    if history_size is not None:
        count = ((repository or {}).get("pullRequests") or {}).get("totalCount")
        require(type(count) is int and count == history_size and repository.get("databaseId") == TARGET_ID,
                "Incomplete mirror PR history")
    pr = (repository or {}).get("pullRequest")
    require(pr and pr["state"] == "OPEN" and pr.get("isDraft") is False
            and pr.get("headRefName") == pr.get("baseRefName") == "main"
            and (pr.get("headRepository") or {}).get("databaseId") == SOURCE_ID
            and (pr.get("baseRepository") or {}).get("databaseId") == TARGET_ID
            and (pr["headRefOid"], pr["baseRefOid"]) == (source, target),
            "Mirror review changed while checking discussions")
    # latestReviews excludes pending reviews. Only the caller's visible reviews can be queried.
    pending = pr.get("pendingReviews") or {}
    require(type(pending.get("totalCount")) is int and pending["totalCount"] == 0
            and pending.get("nodes") == [], "Pending or unverifiable mirror reviews")
    threads, reviews = pr["reviewThreads"], pr["latestReviews"]
    require(threads["pageInfo"]["hasNextPage"] is False and reviews["pageInfo"]["hasNextPage"] is False,
            "Mirror review is too large to verify automatically")
    require(pr["reviewDecision"] in (None, "APPROVED")
            and all(r["state"] in ("APPROVED", "COMMENTED", "DISMISSED") for r in reviews["nodes"])
            and all(t["isResolved"] is True for t in threads["nodes"]),
            "Mirror review has outstanding feedback")


def event_time(item, field):
    stamp = item.get(field)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    try:
        when = datetime.strptime(stamp, fmt)
    except (TypeError, ValueError):
        raise SyncError("Missing or invalid mirror review timestamp") from None
    require(when.strftime(fmt) == stamp, "Invalid mirror review timestamp format")
    return when


def matches_review(pr, number, source, target):
    if not isinstance(pr, dict) or pr.get("number") != number:
        return False
    for side, repo_id, sha in (("head", SOURCE_ID, source), ("base", TARGET_ID, target)):
        ref = pr.get(side) or {}
        if ((ref.get("repo") or {}).get("id"), ref.get("ref"), ref.get("sha")) != (repo_id, "main", sha):
            return False
    return True


def verify_agent_activity(number, started, completed, *, require_label):
    # Cross-fork checks can omit pull_requests. Match the App's action on this PR,
    # including any later changes to the PR's identity on subsequent pages.
    path = f"/issues/{number}/timeline?per_page=100"
    page = 1
    found = False
    while True:
        events = api(TARGET, path if page == 1 else f"{path}&page={page}")
        require(isinstance(events, list) and len(events) <= 100, "Invalid mirror review timeline")
        for event in events:
            kind = event.get("event")
            require(kind, "Missing mirror review event")
            if kind in {
                "base_ref_changed", "reopened", "closed", "merged", "convert_to_draft", "converted_to_draft",
                "ready_for_review",
                "head_ref_force_pushed", "base_ref_force_pushed", "head_ref_deleted", "head_ref_restored",
            }:
                require(event_time(event, "created_at") < started, "Mirror review history changed")
                continue
            label = (event.get("label") or {}).get("name")
            if not require_label or kind != "labeled" or not re.fullmatch(r"Review effort [1-5]/5", label or ""):
                continue
            when = event_time(event, "created_at")
            if when < started:
                continue
            actor = event.get("actor") or {}
            require(not found and when <= completed and actor.get("id") == AGENT_BOT_ID
                    and actor.get("login") == "shiyi-pr-agent[bot]", "Ambiguous mirror review activity")
            found = True
        if len(events) < 100:
            break
        page += 1
    require(not require_label or found, "Missing PR Agent activity for the current mirror review")


def pull_items(path):
    page = 1
    separator = "&" if "?" in path else "?"
    while True:
        rows = api(TARGET, f"{path}{separator}per_page=100&page={page}")
        require(isinstance(rows, list) and len(rows) <= 100 and all(isinstance(row, dict) for row in rows),
                "Invalid mirror pull request page")
        yield from rows
        if len(rows) < 100:
            return
        page += 1


def unindexed_review(pr, source):
    # An open cross-fork PR can be missing from both of GitHub's commit indexes.
    # Search closed PRs too, since reusing the same head would make the check ambiguous.
    matches = []
    seen = set()
    for candidate in pull_items("/pulls?state=all&sort=created&direction=asc"):
        number = candidate.get("number")
        require(type(number) is int and number > 0 and number not in seen, "Invalid mirror review history")
        seen.add(number)
        ref = candidate.get("head")
        sha = ref.get("sha") if isinstance(ref, dict) else None
        require(isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha), "Missing pull request head")
        if sha == source:
            matches.append(candidate)
    require(len(matches) == 1 and matches[0].get("number") == pr["number"]
            and matches[0].get("created_at") == pr["created_at"]
            and matches[0].get("state") == "open" and matches[0].get("draft") is False,
            "No unique open review for the source commit")
    # The PR commits endpoint returns at most 250 entries, even with pagination.
    expected = pr.get("commits")
    require(type(expected) is int and 0 < expected <= 250, "Cannot verify full mirror commit history")
    commits = []
    for item in pull_items(f"/pulls/{pr['number']}/commits"):
        sha = item.get("sha")
        require(len(commits) < expected and isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha),
                "Invalid mirror commit list")
        commits.append(sha)
    require(len(set(commits)) == expected and commits[-1] == source, "Incomplete or stale mirror commit list")
    return matches, len(seen)


def verify_review_origin(pr, review, source, target):
    number = pr["number"]
    started = event_time(review, "started_at")
    completed = event_time(review, "completed_at")
    require(event_time(pr, "created_at") < started <= completed, "Stale PR Agent check")
    linked = review.get("pull_requests")
    history_size = None
    cross_fork = linked == []
    if cross_fork:
        linked = api(TARGET, f"/commits/{source}/pulls?per_page=100")
        if linked == []:
            linked, history_size = unindexed_review(pr, source)
    require(isinstance(linked, list) and len(linked) == 1 and matches_review(linked[0], number, source, target),
            "PR Agent check does not uniquely identify this mirror review")
    activity = api(TARGET, "/activity?ref=refs%2Fheads%2Fmain&per_page=1")
    require(isinstance(activity, list) and len(activity) == 1
            and activity[0].get("ref") == "refs/heads/main" and activity[0].get("after") == target
            and event_time(activity[0], "timestamp") < started, "Cannot verify the reviewed mirror base")
    verify_agent_activity(number, started, completed, require_label=cross_fork)
    return history_size


def latest_clear_check(source):
    runs = api(TARGET, f"/commits/{source}/check-runs?app_id={AGENT_ID}&filter=latest")
    reviews = [r for r in runs["check_runs"] if r["name"] == "PR Agent - Review"
               and r["app"]["id"] == AGENT_ID and r["head_sha"] == source]
    require(runs.get("total_count") == len(runs["check_runs"]) and len(reviews) <= 1, "Ambiguous PR Agent result")
    if not reviews or reviews[0]["status"] != "completed":
        return None
    review = reviews[0]
    require(type(review.get("id")) is int and review["id"] > 0, "Invalid PR Agent check ID")
    conclusion = review["conclusion"]
    # The mirror App can issue a nonblocking report as neutral. Never accept an empty skip.
    output = review.get("output") or {}
    report = output.get("text") or ""
    require(conclusion in ("success", "neutral") and not output.get("annotations_count")
            and ((conclusion == "success" and not report) or clean_neutral_report(report)),
            "PR Agent did not issue a clear review")
    return review


def current_review(pr, number, source, target):
    require(matches_review(pr, number, source, target) and pr.get("state") == "open"
            and pr.get("draft") is False, "Mirror review changed or closed")
    review = latest_clear_check(source)
    if not review or pr.get("mergeable_state") != "clean":
        return None
    return review, verify_review_origin(pr, review, source, target)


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
        checked = current_review(pr, number, source, target)
        if checked:
            review, history_size = checked
            print(f"Mirror review check {review['id']}, branch protection clean.")
            return number, review, history_size
    raise SyncError("Timed out waiting for the mirror review. Inspect the PR and rerun.")


def require_fast_forward(source, target):
    diff = api(SOURCE, f"/compare/{target}...{source}?per_page=1")
    require(diff["status"] == "ahead" and diff["merge_base_commit"]["sha"] == target,
            "Mirror is ahead or has diverged. Do not force update.")


def observe():
    """Watch both live refs without delegating credentials to this checkout."""
    verify_pair()
    previous = None
    for attempt in range(41):
        if attempt:
            time.sleep(30)
        source, target = head(SOURCE), head(TARGET)
        if source == target:
            verify_pair()
            if head(SOURCE) == source == head(TARGET):
                print(f"Verified both main refs at {source}")
                return
            continue
        if previous != (source, target):
            # A fast-forward between the two reads can make the mirror look ahead.
            if head(SOURCE) != source or head(TARGET) != target:
                continue
            require_fast_forward(source, target)
            print(f"Waiting for main sync: source {source}, mirror {target}", flush=True)
            previous = (source, target)
    raise SyncError("Timed out waiting for main sync. Check the controller and mirror PR, then retry.")


def reconcile(apply):
    verify_pair()
    source, target = head(SOURCE), head(TARGET)
    print(f"Source {source}, mirror {target}", flush=True)
    if source == target:
        print("Both main refs already match.")
        return
    require_fast_forward(source, target)
    require(apply, "Mirror is behind. Check the controller or use the documented local retry.")
    approval = wait_for_review(open_review(), source, target)
    verify_pair()
    require(head(SOURCE) == source, "Source advanced during review. Rerun for the new head.")
    current = head(TARGET)
    if current != source:
        require(current == target, "Mirror changed during review")
        require(approval, "Mirror review closed before fast-forward")
        number, review, history_size = approval
        pr = api(TARGET, f"/pulls/{number}")
        require(current_review(pr, number, source, target) == (review, history_size),
                "PR Agent check changed before sync")
        verify_discussion(number, source, target, history_size)
        # An agent can also replace the report in place without changing the run ID.
        require(latest_clear_check(source) == review, "PR Agent check changed during verification")
        require(head(SOURCE) == source and head(TARGET) == target, "Main changed before fast-forward")
        api(TARGET, "/git/refs/heads/main", {"sha": source, "force": False}, "PATCH")
    require(head(TARGET) == source == head(SOURCE), "Post-sync verification failed. Rerun.")
    print(f"Verified fast-forward to {source}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--wait", action="store_true", help="Observe automatic synchronization without writes")
    mode.add_argument("--apply", action="store_true", help="Use the dedicated mirror App")
    mode.add_argument("--local", action="store_true", help="Explicit operator retry via local gh")
    args = parser.parse_args()
    if args.wait:
        return observe()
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
