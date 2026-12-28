import unittest
from unittest.mock import patch

from scripts import sync_main as sync


OLD, NEW = "a" * 40, "b" * 40


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.dest = OLD
        self.source = NEW
        self.status = "ahead"
        self.writes = []
        self.pr = {
            "number": 28, "state": "open", "draft": False, "mergeable_state": "clean",
            "head": {"sha": NEW, "ref": "main", "repo": {"id": sync.SOURCE_ID}},
            "base": {"sha": OLD, "ref": "main", "repo": {"id": sync.TARGET_ID}},
        }
        self.existing = []
        self.review = {
            "name": "PR Agent - Review", "app": {"id": 6141786}, "head_sha": NEW,
            "conclusion": "success", "status": "completed",
        }
        self.target = {
            "id": sync.TARGET_ID, "full_name": sync.TARGET, "fork": False,
            "visibility": "public", "archived": False, "default_branch": "main",
        }
        self.origin = dict(self.target, id=sync.SOURCE_ID, full_name=sync.SOURCE,
                           fork=True, parent={"id": sync.TARGET_ID})

    def api(self, repo, path="", data=None, method="GET"):
        if method != "GET":
            self.writes.append((repo, path, data, method))
        if not path:
            return self.origin if repo == sync.SOURCE else self.target
        if path == "/git/ref/heads/main":
            return {"object": {"sha": self.source if repo == sync.SOURCE else self.dest}}
        if path.startswith("/compare/"):
            return {"status": self.status, "merge_base_commit": {"sha": OLD}}
        if path.startswith("/pulls?"):
            return self.existing
        if path in ("/pulls", "/pulls/28"):
            return self.pr
        if "/check-runs" in path:
            return {"check_runs": [self.review]}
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

    def test_retry_waits_for_open_branch_pr_to_refresh_both_refs(self):
        self.existing = [self.pr]
        stale = dict(self.pr, head=dict(self.pr["head"], sha=OLD),
                     base=dict(self.pr["base"], sha="c" * 40))
        snapshots = [stale, self.pr]

        def refresh(repo, path="", *args):
            if path == "/pulls/28":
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
                with self.assertRaises(sync.SyncError):
                    sync.api(sync.SOURCE, "/pulls", {}, "POST")
                self.assertEqual(request.call_count, 2)
