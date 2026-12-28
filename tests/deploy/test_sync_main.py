import unittest
from unittest.mock import patch

from scripts import sync_main as sync


OLD, NEW = "a" * 40, "b" * 40

RISK_ROW = """<tr><td>⚠️&nbsp;<strong>Risk checks:</strong> 7 finding(s) detected<br>
<strong>Sensitive paths (3):</strong> <code>.github/workflows/ci.yml</code>, <code>.github/workflows/release.yml</code>, <code>.github/workflows/sync-main.yml</code><br>
<strong>Risky shapes (4):</strong> <code>Credential or secret key</code> in <code>.github/workflows/sync-main.yml</code>, <code>Credential or secret key</code> in <code>docs/workflow-templates/release.yml</code>, <code>Removed Python function</code> in <code>tests/deploy/test_delivery_contract.py</code>, <code>Removed Python function</code> in <code>tests/deploy/test_runner_workflows.py</code></td></tr>
"""
MIRROR_REPORT = f"""## PR 审查报告 🔍

以下要点可帮助进行代码审查：

<table>
{RISK_ROW}<tr><td>⏱️&nbsp;<strong>预计审查工作量</strong>: 4 🔵🔵🔵🔵⚪</td></tr>
<tr><td>🧪&nbsp;<strong>此 PR 包含测试</strong></td></tr>
<tr><td>🔒&nbsp;<strong>未发现安全隐患</strong></td></tr>
<tr><td>⚡&nbsp;<strong>未发现重大问题</strong></td></tr>
</table>"""


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.dest = OLD
        self.source = NEW
        self.status = "ahead"
        self.writes = []
        self.pr = {
            "number": 28, "state": "open", "draft": False, "mergeable_state": "clean",
            "created_at": "2026-12-28T16:30:00Z", "commits": 1,
            "head": {"sha": NEW, "ref": "main", "repo": {"id": sync.SOURCE_ID}},
            "base": {"sha": OLD, "ref": "main", "repo": {"id": sync.TARGET_ID}},
        }
        self.existing = []
        self.discussion = {
            "state": "OPEN", "isDraft": False, "headRefOid": NEW, "baseRefOid": OLD,
            "headRefName": "main", "baseRefName": "main",
            "headRepository": {"databaseId": sync.SOURCE_ID},
            "baseRepository": {"databaseId": sync.TARGET_ID},
            "pendingReviews": {"totalCount": 0, "nodes": []},
            "reviewDecision": None,
            "reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": False}},
            "latestReviews": {"nodes": [], "pageInfo": {"hasNextPage": False}},
        }
        self.review = {
            "name": "PR Agent - Review", "app": {"id": 6141786}, "head_sha": NEW,
            "conclusion": "success", "status": "completed",
            "id": 123, "pull_requests": [self.pr], "started_at": "2026-12-28T16:46:19Z",
            "completed_at": "2026-12-28T16:46:48Z",
        }
        self.associated = [self.pr]
        self.history = []
        self.history_count = None
        self.commits = [{"sha": NEW}]
        self.activity = [{"ref": "refs/heads/main", "after": OLD, "timestamp": "2026-12-28T16:20:00Z"}]
        self.effort = {
            "event": "labeled", "actor": {"login": "shiyi-pr-agent[bot]", "id": 367158765},
            "label": {"name": "Review effort 4/5"}, "created_at": "2026-12-28T16:46:46Z",
        }
        self.timeline = [self.effort]
        self.next_events = []
        self.target = {
            "id": sync.TARGET_ID, "full_name": sync.TARGET, "fork": False,
            "visibility": "public", "archived": False, "default_branch": "main",
        }
        self.origin = dict(self.target, id=sync.SOURCE_ID, full_name=sync.SOURCE,
                           fork=True, parent={"id": sync.TARGET_ID})

    def api(self, repo, path="", data=None, method="GET"):
        if path == "graphql":
            self.assertEqual((repo, method), (sync.TARGET, "POST"))
            self.assertEqual(data["variables"], {"number": 28})
            self.assertIn("reviewThreads", data["query"])
            self.assertNotIn("mutation", data["query"])
            count = len(self.history) if self.history_count is None else self.history_count
            return {"data": {"repository": {
                "databaseId": sync.TARGET_ID, "pullRequests": {"totalCount": count},
                "pullRequest": self.discussion,
            }}}
        if method != "GET":
            self.writes.append((repo, path, data, method))
        if not path:
            return self.origin if repo == sync.SOURCE else self.target
        if path == "/git/ref/heads/main":
            return {"object": {"sha": self.source if repo == sync.SOURCE else self.dest}}
        if path.startswith("/compare/"):
            return {"status": self.status, "merge_base_commit": {"sha": OLD}}
        for prefix, rows in (
            ("/pulls?state=all&sort=created&direction=asc&per_page=100&page=", self.history),
            ("/pulls/28/commits?per_page=100&page=", self.commits),
        ):
            if path.startswith(prefix):
                self.assertEqual((repo, method), (sync.TARGET, "GET"))
                page = int(path.removeprefix(prefix))
                return rows[(page - 1) * 100:page * 100]
        if path.startswith("/pulls?state=open"):
            return self.existing
        if path in ("/pulls", "/pulls/28"):
            return self.pr
        if "/check-runs" in path:
            return {"total_count": 1, "check_runs": [self.review]}
        evidence = {
            f"/commits/{NEW}/pulls?per_page=100": self.associated,
            "/activity?ref=refs%2Fheads%2Fmain&per_page=1": self.activity,
            "/issues/28/timeline?per_page=100": self.timeline,
            "/issues/28/timeline?per_page=100&page=2": self.next_events,
        }
        if path in evidence:
            self.assertEqual((repo, method), (sync.TARGET, "GET"))
            return evidence[path]
        if path == "/git/refs/heads/main":
            self.dest = data["sha"]
            return {"object": {"sha": self.dest}}
        raise AssertionError(path)

    def run_sync(self, apply=True):
        with patch.object(sync, "api", self.api), patch.object(sync.time, "sleep"):
            sync.reconcile(apply)

    def test_fast_forward_after_target_pr(self):
        self.run_sync()
        create, update = self.writes
        self.assertEqual(create[0:2], (sync.TARGET, "/pulls"))
        self.assertEqual(create[2]["head"], "shiyi-work:main")
        self.assertEqual(update, (sync.TARGET, "/git/refs/heads/main",
                                  {"sha": NEW, "force": False}, "PATCH"))
        self.assertEqual(self.dest, NEW)

    def test_already_equal(self):
        self.dest = NEW
        self.run_sync()
        self.assertFalse(self.writes)

    def test_no_permission_no_write(self):
        with self.assertRaises(sync.SyncError):
            self.run_sync(False)
        self.assertFalse(self.writes)

    def test_fork_identity_and_visibility(self):
        for field, value in (("visibility", "private"), ("archived", True),
                             ("id", 1), ("default_branch", "other")):
            with self.subTest(field=field), patch.dict(self.target, {field: value}):
                with self.assertRaises(sync.SyncError):
                    self.run_sync()
        self.origin["parent"]["id"] = 0
        with self.assertRaises(sync.SyncError):
            self.run_sync()
        self.assertFalse(self.writes)

    def test_divergence_and_target_ahead(self):
        for self.status in ("diverged", "behind"):
            with self.assertRaises(sync.SyncError):
                self.run_sync()
        self.assertFalse(self.writes)

    def test_existing_pr_and_nonblocking_neutral(self):
        self.existing = [self.pr]
        self.review.update(conclusion="neutral", output={"text": "未发现重大问题"})
        self.run_sync()
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.dest, NEW)

    def test_complete_mirror_report_and_resolved_threads(self):
        self.existing = [self.pr]
        self.review.update(conclusion="neutral", output={"text": MIRROR_REPORT})
        self.discussion["reviewThreads"]["nodes"] = [{"isResolved": True}]
        self.run_sync()
        self.assertEqual(self.dest, NEW)

    def test_optional_known_risk_groups_with_consistent_counts(self):
        single = (
            "<tr><td>⚠️&nbsp;<strong>Risk checks:</strong> 1 finding(s) detected<br>\n"
            "<strong>Sensitive paths (1):</strong> <code>.github/workflows/ci.yml</code></td></tr>\n"
        )
        for row in ("", single, RISK_ROW):
            self.assertTrue(sync.clean_neutral_report(MIRROR_REPORT.replace(RISK_ROW, row)))

    def test_ambiguous_or_problematic_reports_block_fast_forward(self):
        self.existing = [self.pr]
        changes = [
            ("7 finding(s)", "1 finding(s)"),
            ("Risky shapes (4)", "Risky shapes (5)"),
            ("Sensitive paths", "Other warnings"),
            ("Credential or secret key", "Credential leaked"),
            ("tests/deploy/test_runner_workflows.py", "scripts/sync_main.py"),
            (".github/workflows/ci.yml", ".github/workflows/release.yml"),
            ("未发现安全隐患", "发现安全隐患"),
            ("未发现重大问题", "未发现重大问题，但存在缺陷"),
            ("</table>", "</table>\n分析失败"),
        ]
        for old, new in changes:
            self.review.update(conclusion="neutral", output={"text": MIRROR_REPORT.replace(old, new)})
            with self.subTest(old=old), self.assertRaises(sync.SyncError):
                self.run_sync()
        self.assertFalse(self.writes)

    def test_unresolved_or_unverifiable_discussion_blocks_current_head(self):
        self.existing = [self.pr]
        self.review.update(conclusion="neutral", output={"text": "未发现重大问题"})
        for changed in (
            {"headRefOid": OLD}, {"baseRefOid": NEW}, {"state": "CLOSED"}, {"isDraft": True},
            {"reviewDecision": "CHANGES_REQUESTED"},
            {"latestReviews": {"nodes": [{"state": "CHANGES_REQUESTED"}], "pageInfo": {"hasNextPage": False}}},
            {"latestReviews": {"nodes": [{"state": "PENDING"}], "pageInfo": {"hasNextPage": False}}},
            {"reviewThreads": {"nodes": [{"isResolved": False}], "pageInfo": {"hasNextPage": False}}},
            {"reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": True}}},
        ):
            with self.subTest(changed=changed), patch.dict(self.discussion, changed):
                with self.assertRaises(sync.SyncError):
                    self.run_sync()
        self.assertFalse(self.writes)

    def test_equal_oids_do_not_authorize_a_retargeted_or_pending_review(self):
        self.existing = [self.pr]
        self.assertEqual(self.discussion["latestReviews"]["nodes"], [])
        for change in (
            {"headRefName": "other"}, {"baseRefName": "other"},
            {"headRepository": {"databaseId": sync.TARGET_ID}},
            {"baseRepository": {"databaseId": sync.SOURCE_ID}},
            {"headRepository": None}, {"baseRepository": None},
            {"pendingReviews": None}, {"pendingReviews": {}},
            {"pendingReviews": {"totalCount": 1, "nodes": [{"state": "PENDING"}]}},
            {"pendingReviews": {"totalCount": 1, "nodes": []}},
            {"pendingReviews": {"totalCount": 0, "nodes": [{"state": "PENDING"}]}},
            {"pendingReviews": {"totalCount": False, "nodes": []}},
        ):
            with self.subTest(change=change), patch.dict(self.discussion, change):
                with self.assertRaises(sync.SyncError):
                    self.run_sync()
            self.dest = OLD
        self.assertFalse(self.writes)

    def test_discussion_requests_ref_identity_and_pending_reviews_separately(self):
        for part in ("headRefName", "baseRefName", "headRepository { databaseId }",
                     "baseRepository { databaseId }", "pendingReviews: reviews(first: 1, states: [PENDING])"):
            self.assertIn(part, sync.DISCUSSION_QUERY)

    def test_check_success_does_not_override_an_adverse_report(self):
        self.existing = [self.pr]
        for output in (
            {"text": MIRROR_REPORT.replace("未发现重大问题", "发现重大问题")},
            {"text": MIRROR_REPORT, "annotations_count": 1},
        ):
            self.review.update(output=output)
            with self.assertRaises(sync.SyncError):
                self.run_sync()
        self.assertFalse(self.writes)

    def test_graphql_error_is_not_an_empty_review(self):
        with patch.object(sync, "api", return_value={"errors": [{"type": "FORBIDDEN"}]}):
            with self.assertRaises(sync.SyncError):
                sync.verify_discussion(28, NEW, OLD)

    def test_complete_neutral_agent_report(self):
        self.existing = [self.pr]
        report = """## PR 审查报告 🔍

以下要点可帮助进行代码审查：

<table>
<tr><td>⏱️&nbsp;<strong>预计审查工作量</strong>: 2 🔵🔵⚪⚪⚪</td></tr>
<tr><td>🧪&nbsp;<strong>未找到相关测试</strong></td></tr>
<tr><td>🔒&nbsp;<strong>未发现安全隐患</strong></td></tr>
<tr><td>⚡&nbsp;<strong>未发现重大问题</strong></td></tr>
</table>"""
        for invalid in ("上次未发现重大问题，本次检查未完成", "不能确认未发现重大问题",
                        "未发现重大问题\n执行失败", report + "\n失败",
                        report.replace("未发现安全隐患", "检查中断")):
            self.review.update(conclusion="neutral", output={"text": invalid})
            with self.subTest(report=invalid), self.assertRaises(sync.SyncError):
                self.run_sync()
        self.assertFalse(self.writes)
        self.review.update(conclusion="neutral", output={"text": report})
        self.run_sync()
        self.assertEqual(self.dest, NEW)

    def test_refuse_old_wrong_or_failed_reviews(self):
        self.existing = [self.pr]
        for changed in ({"app": {"id": 1}}, {"head_sha": OLD}, {"conclusion": "failure"},
                        {"conclusion": "neutral"}, {"conclusion": "skipped"}, {"status": "queued"}):
            with self.subTest(changed=changed), patch.dict(self.review, changed):
                with self.assertRaises(sync.SyncError):
                    self.run_sync()
        self.assertFalse(self.writes)

    def test_review_cannot_authorize_a_replaced_head(self):
        self.existing = [self.pr]
        self.pr["head"]["sha"] = OLD
        with self.assertRaises(sync.SyncError):
            self.run_sync()
        self.assertFalse(self.writes)

    def test_review_requires_current_pr_and_both_exact_refs(self):
        self.existing = [self.pr]
        for changed in (
            {"started_at": self.pr["created_at"]}, {"started_at": "2026-12-28T16:29:59Z"},
            {"started_at": None}, {"completed_at": "invalid"}, {"completed_at": self.pr["created_at"]},
            {"id": None}, {"pull_requests": None}, {"pull_requests": [self.pr, self.pr]},
            {"pull_requests": [dict(self.pr, number=29)]},
            {"pull_requests": [dict(self.pr, head=dict(self.pr["head"], ref="feature"))]},
            {"pull_requests": [dict(self.pr, base=dict(self.pr["base"], sha=NEW))]},
            {"pull_requests": [dict(self.pr, base=dict(self.pr["base"], repo={"id": 99}))]},
        ):
            with self.subTest(changed=changed), patch.dict(self.review, changed):
                with self.assertRaises(sync.SyncError):
                    self.run_sync()
        self.assertFalse(self.writes)

    def test_cross_fork_review_accepts_only_the_current_bot_label(self):
        self.pr["created_at"] = "2026-12-28T16:46:18Z"  # One second before this check started.
        self.review.update(pull_requests=[], conclusion="neutral", output={"text": MIRROR_REPORT})
        old = dict(self.effort, label={"name": "Review effort 5/5"})
        self.timeline = [
            dict(old, created_at="2026-12-28T16:39:57Z"), {"event": "committed"},
            dict(old, event="unlabeled"), self.effort,
        ]
        self.run_sync()
        self.assertEqual(self.dest, NEW)

    def test_cross_fork_review_requires_unambiguous_commit_base_and_timeline(self):
        self.existing = [self.pr]
        self.review["pull_requests"] = []
        for attribute, values in (
            ("associated", [[], [self.pr, self.pr], [dict(self.pr, number=27)],
                            [dict(self.pr, head=dict(self.pr["head"], sha=OLD))],
                            [dict(self.pr, base=dict(self.pr["base"], ref="other"))]]),
            ("activity", [[], [dict(self.activity[0], after=NEW)], [dict(self.activity[0], ref="other")],
                          [dict(self.activity[0], timestamp=self.review["started_at"])]]),
            ("timeline", [
                [], [self.effort, self.effort],
                [dict(self.effort, actor={"id": 1, "login": "shiyi-pr-agent[bot]"})],
                [dict(self.effort, actor={"id": 367158765, "login": "other"})],
                [dict(self.effort, label={"name": "Review effort 6/5"})],
                [dict(self.effort, created_at="2026-12-28T16:46:18Z")],
                [dict(self.effort, created_at="2026-12-28T16:46:49Z")],
                *[[self.effort, {"event": event}] for event in
                  ("base_ref_changed", "reopened", "closed", "head_ref_force_pushed")],
            ]),
        ):
            for value in values:
                with self.subTest(attribute=attribute, evidence=value), patch.object(self, attribute, value):
                    with self.assertRaises(sync.SyncError):
                        self.run_sync()
        self.assertFalse(self.writes)

    def test_cross_fork_verifies_all_timeline_pages(self):
        self.existing = [self.pr]
        self.review["pull_requests"] = []
        self.timeline = [{"event": "committed"}] * 99 + [self.effort]
        self.next_events = [{"event": "reopened"}]
        with self.assertRaises(sync.SyncError):
            self.run_sync()

        def failing_page(repo, path="", *args):
            if path.endswith("&page=2"):
                raise sync.SyncError("second page unavailable")
            return self.api(repo, path, *args)

        with patch.object(sync, "api", failing_page), self.assertRaisesRegex(sync.SyncError, "unavailable"):
            sync.reconcile(True)
        self.assertFalse(self.writes)
        self.timeline = [{"event": "committed"}] * 100
        self.next_events = [self.effort]
        self.run_sync()
        self.assertEqual(self.dest, NEW)

    def test_draft_transitions_at_or_after_review_invalidate_the_check(self):
        self.review["pull_requests"] = []
        self.existing = [self.pr]
        for kind in ("convert_to_draft", "ready_for_review"):
            for when in (self.review["started_at"], self.review["completed_at"], "2026-02-30T12:00:00Z"):
                self.timeline = [self.effort, {"event": kind, "created_at": when}]
                with self.subTest(kind=kind, when=when), self.assertRaises(sync.SyncError):
                    self.run_sync()
                self.dest = OLD
        self.assertFalse(self.writes)

    def test_only_identity_changes_strictly_before_review_are_historical(self):
        self.existing = [self.pr]
        self.review["pull_requests"] = []
        for timestamp in (self.review["started_at"], self.review["completed_at"], None,
                          "2026-12-28T16:46:1Z", "not-a-date"):
            self.timeline = [self.effort, {"event": "reopened", "created_at": timestamp}]
            with self.subTest(timestamp=timestamp), self.assertRaises(sync.SyncError):
                self.run_sync()
        self.assertFalse(self.writes)
        self.timeline = [
            {"event": "base_ref_changed", "created_at": "2026-12-28T16:46:16Z"},
            {"event": "closed", "created_at": "2026-12-28T16:46:17Z"},
            {"event": "reopened", "created_at": "2026-12-28T16:46:18Z"},
            {"event": "committed"}, {"event": "reviewed"}, self.effort,
        ]
        self.run_sync()
        self.assertEqual(self.dest, NEW)

    def test_unindexed_open_fork_requires_unique_pr_and_complete_commit_pages(self):
        self.existing = [self.pr]
        self.review["pull_requests"] = self.associated = []
        self.history = [{"number": i + 100, "head": {"sha": OLD}} for i in range(100)] + [self.pr]
        self.commits = [{"sha": f"{i:040x}"} for i in range(249)] + [{"sha": NEW}]
        self.pr["commits"] = 250
        self.run_sync()
        self.assertEqual(self.dest, NEW)

    def test_empty_commit_lookup_never_overrides_conflicting_or_missing_evidence(self):
        self.existing = self.history = [self.pr]
        self.review["pull_requests"] = self.associated = []
        for attribute, values in (
            ("associated", [None, {}, [dict(self.pr, number=27)], [self.pr, self.pr]]),
            ("history", [
                [], [{}], [dict(self.pr, number=27)], [dict(self.pr, state="closed")],
                [dict(self.pr, draft=True)], [dict(self.pr, head=dict(self.pr["head"], sha=OLD))],
                [dict(self.pr, head=dict(self.pr["head"], repo={"id": 1}))],
                [dict(self.pr, base=dict(self.pr["base"], sha=NEW))],
                [dict(self.pr, base=dict(self.pr["base"], ref="other"))],
                [self.pr] + [{"number": i + 100, "head": {"sha": OLD}} for i in range(99)] + [dict(self.pr, state="closed", number=27)],
            ]),
            ("commits", [[], [{}], [{"sha": OLD}], [{"sha": OLD}, {"sha": NEW}]]),
            ("timeline", [[]]),
            ("activity", [[]]),
        ):
            for index, value in enumerate(values):
                with self.subTest(attribute=attribute, index=index), patch.object(self, attribute, value):
                    with self.assertRaises(sync.SyncError):
                        self.run_sync()
        self.assertFalse(self.writes)

    def test_unindexed_history_requires_independent_count_even_on_successful_reads(self):
        self.existing = [self.pr]
        self.review["pull_requests"] = self.associated = []
        for size, count in ((100, 101), (101, 102), (1, 0), (1, "1"), (1, True)):
            self.history = [self.pr] + [{"number": 100+i, "head": {"sha": OLD}} for i in range(size-1)]
            self.history_count = count
            with self.subTest(size=size, count=count), self.assertRaises(sync.SyncError):
                self.run_sync()
            self.dest = OLD
        self.assertFalse(self.writes)

    def test_unindexed_review_rejects_duplicate_pages_or_a_changed_creation_time(self):
        self.existing = [self.pr]
        self.review["pull_requests"] = self.associated = []
        other = dict(self.pr, number=42, head={"sha": OLD})
        for history in ([other, other, self.pr], [dict(self.pr, created_at=self.review["started_at"])]):
            self.history = history
            with self.assertRaises(sync.SyncError):
                self.run_sync()
        self.assertFalse(self.writes)

    def test_unindexed_fork_refuses_partial_commit_history_or_incorrect_tip(self):
        self.existing = self.history = [self.pr]
        self.review["pull_requests"] = self.associated = []
        self.commits = [{"sha": NEW}] + [{"sha": f"{i:040x}"} for i in range(100)]
        self.pr["commits"] = len(self.commits)
        with self.assertRaises(sync.SyncError):
            self.run_sync()
        self.commits = [{"sha": f"{i:040x}"} for i in range(249)] + [{"sha": NEW}]
        for count in (None, 251):
            self.pr["commits"] = count
            with self.assertRaises(sync.SyncError):
                self.run_sync()
        self.assertFalse(self.writes)

    def test_cross_fork_lookup_errors_are_not_empty_pages(self):
        self.existing = [self.pr]
        self.review["pull_requests"] = self.associated = []
        self.history = [self.pr] + [{"number": i + 100, "head": {"sha": OLD}} for i in range(99)]
        self.commits = [{"sha": f"{i:040x}"} for i in range(99)] + [{"sha": NEW}]
        self.pr["commits"] = 100
        for failed in (f"/commits/{NEW}/pulls?per_page=100", "/pulls?state=all&sort=created&direction=asc&per_page=100&page=2",
                       "/pulls/28/commits?per_page=100&page=2"):
            def unavailable(repo, path="", *args):
                if path == failed:
                    raise sync.SyncError("page unavailable")
                return self.api(repo, path, *args)

            with self.subTest(path=failed), patch.object(sync, "api", unavailable):
                with self.assertRaisesRegex(sync.SyncError, "page unavailable"):
                    sync.reconcile(True)
        self.assertFalse(self.writes)

    def test_direct_link_still_checks_base_and_every_page_of_identity_events(self):
        self.existing = [self.pr]
        self.timeline = [{"event": "committed"}] * 100
        for kind in ("closed", "reopened", "convert_to_draft", "ready_for_review", "base_ref_changed"):
            for when in (None, self.review["started_at"], "2026-12-28T16:47:00Z"):
                self.next_events = [{"event": kind, "created_at": when}]
                with self.subTest(kind=kind, when=when), self.assertRaises(sync.SyncError):
                    self.run_sync()
                self.dest = OLD
        self.next_events = [{"event": "reopened", "created_at": "2026-12-28T16:46:18Z"}]
        with patch.dict(self.activity[0], timestamp=self.review["started_at"]), self.assertRaises(sync.SyncError):
            self.run_sync()
        self.assertFalse(self.writes)
        self.run_sync()  # Direct association doesn't require a label.
        self.assertEqual(self.dest, NEW)

    def test_recheck_after_slow_queries_rejects_replaced_or_edited_results(self):
        self.existing = self.history = [self.pr]
        self.review["pull_requests"] = self.associated = []
        for trigger, occurrence in (("timeline", 2), ("graphql", 1)):
            for change in ({"id": 124}, {"status": "queued"}, {"conclusion": "failure"},
                           {"output": {"text": "review changed"}},
                           {"conclusion": "neutral", "output": {"text": MIRROR_REPORT}},
                           {"completed_at": "2026-12-28T16:46:50Z"}):
                seen = 0

                def racing(repo, path="", *args):
                    nonlocal seen
                    if trigger in path:
                        seen += 1
                    if "/check-runs" in path and seen >= occurrence:
                        return {"total_count": 1, "check_runs": [dict(self.review, **change)]}
                    return self.api(repo, path, *args)

                with self.subTest(trigger=trigger, change=change), patch.object(sync, "api", racing):
                    with self.assertRaises(sync.SyncError):
                        sync.reconcile(True)
                    self.assertEqual(seen, occurrence)
                self.dest = OLD
        self.assertFalse(self.writes)

    def test_rechecks_latest_review_before_fast_forward(self):
        self.existing = [self.pr]
        for change in ({"id": 124}, {"status": "queued"}, {"conclusion": "failure"},
                       {"pull_requests": [dict(self.pr, number=27)]}):
            checks = iter([self.review, dict(self.review, **change)])

            def replaced(repo, path="", *args):
                if "/check-runs" in path:
                    return {"total_count": 1, "check_runs": [next(checks)]}
                return self.api(repo, path, *args)

            with self.subTest(change=change), patch.object(sync, "api", replaced):
                with self.assertRaises(sync.SyncError):
                    sync.reconcile(True)
        self.assertFalse(self.writes)

    def test_ambiguous_or_incomplete_check_page_is_not_an_approval(self):
        self.existing = [self.pr]
        for checks in ([self.review], [self.review, dict(self.review, id=124)]):
            def partial(repo, path="", *args):
                if "/check-runs" in path:
                    return {"total_count": 2, "check_runs": checks}
                return self.api(repo, path, *args)

            with self.subTest(count=len(checks)), patch.object(sync, "api", partial):
                with self.assertRaises(sync.SyncError):
                    sync.reconcile(True)
        self.assertFalse(self.writes)

    def test_rechecks_refs_after_final_discussion(self):
        self.existing = [self.pr]

        def race(repo, path="", *args):
            if path == "graphql":
                self.source = "c" * 40
            return self.api(repo, path, *args)

        with patch.object(sync, "api", race), self.assertRaises(sync.SyncError):
            sync.reconcile(True)
        self.assertFalse(self.writes)

    def test_retry_waits_for_open_branch_pr_to_refresh_both_refs(self):
        self.existing = [self.pr]
        stale = dict(self.pr, head=dict(self.pr["head"], sha=OLD),
                     base=dict(self.pr["base"], sha="c" * 40))
        snapshots = [stale, self.pr]

        def refresh(repo, path="", *args):
            if path == "/pulls/28" and snapshots:
                return snapshots.pop(0)
            if "/check-runs" in path:
                self.assertFalse(snapshots)
                self.assertIn(NEW, path)
            return self.api(repo, path, *args)

        with patch.object(sync, "api", refresh), patch.object(sync.time, "sleep"):
            sync.reconcile(True)
        self.assertEqual(self.writes, [(sync.TARGET, "/git/refs/heads/main",
                                       {"sha": NEW, "force": False}, "PATCH")])

    def test_retry_after_stale_review_closed_creates_current_review(self):
        stale = dict(self.pr, state="closed", number=27, head=dict(self.pr["head"], sha=OLD))
        self.existing = [stale]

        def refresh(repo, path="", *args):
            if path == "/pulls/27":
                self.existing = []
                return stale
            return self.api(repo, path, *args)

        with patch.object(sync, "api", refresh), patch.object(sync.time, "sleep"):
            sync.reconcile(True)
        self.assertEqual([write[3] for write in self.writes], ["POST", "PATCH"])
        self.assertEqual(self.dest, NEW)

    def test_stale_pr_does_not_reopen_after_source_advances_again(self):
        self.existing = [self.pr]
        self.pr["head"]["sha"] = OLD

        def advance(repo, path="", *args):
            if path == "/pulls/28":
                self.source = "c" * 40
            return self.api(repo, path, *args)

        with patch.object(sync, "api", advance), patch.object(sync.time, "sleep"):
            with self.assertRaises(sync.SyncError):
                sync.reconcile(True)
        self.assertFalse(self.writes)

    def test_source_advanced_while_waiting(self):
        self.existing = [self.pr]
        with patch.object(sync, "wait_for_review", side_effect=lambda *_: setattr(self, "source", OLD)):
            with self.assertRaises(sync.SyncError):
                self.run_sync()
        self.assertFalse(self.writes)

    def test_cli_never_falls_back_to_an_actions_write(self):
        for flag in ("--local", "--apply"):
            with self.subTest(flag=flag), patch.dict(sync.os.environ, {"GITHUB_ACTIONS": "true"}, clear=True):
                with patch.object(sync.sys, "argv", ["sync_main.py", flag]), patch.object(sync, "api") as request:
                    with self.assertRaises(sync.SyncError):
                        sync.main()
                    request.assert_not_called()

    def test_app_credentials_are_scoped_to_target(self):
        with patch.dict(sync.os.environ, {"GH_TOKEN": "source", "MIRROR_TOKEN": "target"}, clear=True):
            with patch.object(sync.subprocess, "run") as request:
                request.return_value.returncode = 0
                request.return_value.stdout = b"{}"
                for repo, expected in ((sync.SOURCE, "source"), (sync.TARGET, "target")):
                    sync.api(repo)
                    env = request.call_args.kwargs["env"]
                    self.assertNotIn("MIRROR_TOKEN", env)
                    self.assertEqual(env["GH_TOKEN"], expected)
                sync.api(sync.TARGET, "graphql", {"query": sync.DISCUSSION_QUERY, "variables": {"number": 28}}, "POST")
                self.assertEqual(request.call_args.kwargs["env"]["GH_TOKEN"], "target")
                self.assertIn("graphql", request.call_args.args[0])
                with self.assertRaises(sync.SyncError):
                    sync.api(sync.TARGET, "graphql", {"query": "mutation {}"}, "POST")
                with self.assertRaises(sync.SyncError):
                    sync.api(sync.SOURCE, "/pulls", {}, "POST")
                self.assertEqual(request.call_count, 3)

    def test_observer_waits_without_writing_or_opening_a_pr(self):
        def advance(_):
            self.dest = NEW
        with patch.object(sync, "api", self.api), patch.object(sync.time, "sleep", advance):
            sync.observe()
        self.assertFalse(self.writes)

    def test_observer_timeout_and_divergence_fail_without_writes(self):
        with patch.object(sync, "api", self.api), patch.object(sync.time, "sleep") as pause:
            with self.assertRaisesRegex(sync.SyncError, "Timed out"):
                sync.observe()
            self.assertGreater(pause.call_count, 0)
            pause.reset_mock()
            self.status = "diverged"
            with self.assertRaisesRegex(sync.SyncError, "diverged"):
                sync.observe()
            pause.assert_not_called()
        self.assertFalse(self.writes)

    def test_observer_tracks_newer_source_when_old_head_catches_up(self):
        def moved(_):
            self.dest = NEW
            self.source = "c" * 40
            self.status = "diverged"
        with patch.object(sync, "api", self.api), patch.object(sync.time, "sleep", moved):
            with self.assertRaisesRegex(sync.SyncError, "diverged"):
                sync.observe()
        self.assertFalse(self.writes)

    def test_observer_resamples_when_both_refs_move_between_reads(self):
        self.source = self.dest = OLD
        self.status = "behind"
        first = True

        def advance_between_reads(repo, path="", *args):
            nonlocal first
            if first and repo == sync.TARGET and path == "/git/ref/heads/main":
                first = False
                self.source = self.dest = NEW
            return self.api(repo, path, *args)

        with patch.object(sync, "api", advance_between_reads), patch.object(sync.time, "sleep"):
            sync.observe()
        self.assertFalse(first)
        self.assertFalse(self.writes)
