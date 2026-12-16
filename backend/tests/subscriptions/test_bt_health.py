import json
from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.utils import timezone

from apps.identity.models import NodeStatusSyncSetting
from apps.nodes import tasks
from apps.nodes.models import ManagedNode
from apps.nodes.serializers import node_representation

from . import test_google_health as google
from . import test_periodic_health as health

pytestmark = pytest.mark.django_db
pool = health.pool
dual = google.dual


def checks(node):
    node.refresh_from_db()
    return {row["address"]: row for row in node_representation(node)["bt_checks"]}


@pytest.fixture
def queue(monkeypatch, settings, dual):
    settings.XRAY_BT_CHECK_ENABLED = True
    settings.XRAY_BT_NODE_IDS = ["7", "8", "-9", "7"]
    NodeStatusSyncSetting.objects.update_or_create(singleton_key=1, defaults={"enabled": True})
    submit = Mock()
    monkeypatch.setattr(tasks.run_bt_probe, "apply_async", submit)
    return submit


@pytest.fixture
def run(pool, admin, dual, django_capture_on_commit_callbacks):
    def execute(func=None, *args):
        with django_capture_on_commit_callbacks(execute=True):
            if func is None:
                return health.periodic(admin, pool[0], dual[0])
            return func(*args)
    return execute


def test_bt_disabled_by_default(pool, run, monkeypatch):
    submit = Mock()
    monkeypatch.setattr(tasks.run_bt_probe, "apply_async", submit)
    run()
    assert checks(pool[0]) == {}
    submit.assert_not_called()


def test_bt_async_dual_stack_and_independent_evidence(pool, dual, run, queue, monkeypatch):
    from apps.nodes import bt_client

    node, _, sub = pool
    revision = sub.revisions.count()
    create = Mock(return_value=("test-task", [7, 8]))
    poll = Mock(side_effect=[
        (False, [{"status": "success"}]),
        (True, [
            {"node_id": 7, "status": "success", "latency_ms": 19.6, "raw": "not-public"},
            {"node_id": 8, "status": "failed"},
            {"node_id": -9, "status": "failed"},
        ]),
    ])
    monkeypatch.setattr(bt_client, "create_task", create)
    monkeypatch.setattr(bt_client, "poll_task", poll)
    op = run()
    assert op.status == "SUCCEEDED" and "bt_checks" not in op.result
    assert queue.call_count == 2
    initial = checks(node)
    assert set(initial) == {google.V4, google.V6}
    assert all(row["status"] == "PENDING" for row in initial.values())
    create.assert_not_called()
    first, second = [call.kwargs["args"] for call in queue.call_args_list]
    run(tasks.run_bt_probe, *first)
    run(tasks.run_bt_probe, *first)
    create.assert_called_once()
    assert create.call_args.args[:3] == (google.V4, 8388, [7, 8, -9])
    assert queue.call_count == 3 and queue.call_args.kwargs["countdown"] == 10
    run(tasks.run_bt_probe, *queue.call_args.kwargs["args"])
    assert checks(node)[google.V4]["status"] == "PENDING"
    run(tasks.run_bt_probe, *queue.call_args.kwargs["args"])
    assert queue.call_count == 4
    create.return_value = None
    run(tasks.run_bt_probe, *second)
    assert create.call_args.args[0] == google.V6
    results = checks(node)
    assert results[google.V4]["status"] == "PARTIAL"
    assert results[google.V4]["sites"] == [
        {"node_id": 7, "status": "PASSED", "latency_ms": 20},
        {"node_id": 8, "status": "FAILED", "latency_ms": None},
        {"node_id": -9, "status": "UNAVAILABLE", "latency_ms": None},
    ]
    assert results[google.V6]["status"] == "UNAVAILABLE"
    assert "not-public" not in json.dumps(node.bt_probe_state)
    assert "test-task" not in json.dumps(results)
    assert "test-task" not in str(queue.call_args_list)
    assert node.health_state == "HEALTHY"
    assert all(row["failures"] == 0 for row in google.checks(node).values())
    assert sub.revisions.count() == revision and not dual[1].action_calls


@pytest.mark.parametrize("field", ["addresses", "generation", "security", "sync", "superseded"])
def test_bt_rechecks_target_before_create(pool, run, queue, monkeypatch, field):
    from apps.nodes import bt_client

    node = pool[0]
    run()
    args = queue.call_args_list[0].kwargs["args"]
    if field == "superseded":
        run()
    elif field == "sync":
        NodeStatusSyncSetting.objects.update(enabled=False)
    else:
        changes = {
            "addresses": {"addresses": []},
            "generation": {"applied_generation": node.applied_generation + 1},
            "security": {"security_state": "QUARANTINED"},
        }
        ManagedNode.objects.filter(pk=node.pk).update(**changes[field])
        assert not checks(node)
    create = Mock()
    monkeypatch.setattr(bt_client, "create_task", create)
    run(tasks.run_bt_probe, *args)
    create.assert_not_called()


def test_bt_late_response_discarded(pool, queue, run, monkeypatch):
    from apps.nodes import bt_client

    node = pool[0]
    run()

    def replace_target(*args):
        ManagedNode.objects.filter(pk=node.pk).update(addresses=[])
        return "obsolete", [7, 8, -9]

    monkeypatch.setattr(bt_client, "create_task", replace_target)
    run(tasks.run_bt_probe, *queue.call_args.kwargs["args"])
    assert not checks(node)
    assert "obsolete" not in json.dumps(node.bt_probe_state)
    assert queue.call_count == 2


def test_bt_expiry_ends_pending_even_if_queue_lost(pool, run, queue, monkeypatch):
    from apps.nodes import bt_client

    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    run()
    now += timedelta(seconds=299)
    assert checks(pool[0])[google.V4]["status"] == "PENDING"
    now += timedelta(seconds=1)
    assert checks(pool[0])[google.V4]["status"] == "UNAVAILABLE"
    create = Mock()
    monkeypatch.setattr(bt_client, "create_task", create)
    run(tasks.run_bt_probe, *queue.call_args.kwargs["args"])
    create.assert_not_called()


def test_failed_submission_does_not_change_health(pool, run, queue, caplog):
    queue.side_effect = RuntimeError("untrusted-upstream")
    op = run()
    assert op.status == "SUCCEEDED" and pool[0].health_state == "HEALTHY"
    assert "untrusted-upstream" not in caplog.text


@pytest.mark.parametrize("ids", [[], ["0"], ["7", "wrong"], ["1,2"], ["-0"]])
def test_invalid_configuration_never_bills(settings, run, queue, ids):
    settings.XRAY_BT_NODE_IDS = ids
    run()
    queue.assert_not_called()


def test_rolled_back_refresh_never_submits(
    pool, dual, admin, queue, django_capture_on_commit_callbacks,
):
    from django.db import transaction

    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            health.periodic(admin, pool[0], dual[0])
            transaction.set_rollback(True)
    queue.assert_not_called()
    assert not checks(pool[0])


def test_duplicate_callback_cannot_replace_newer_refresh(
    pool, dual, admin, queue, run, django_capture_on_commit_callbacks,
):
    node = pool[0]
    with django_capture_on_commit_callbacks() as callbacks:
        health.periodic(admin, node, dual[0])
    run()
    expected = checks(node)
    for callback in callbacks:
        callback()
    assert queue.call_count == 2
    assert checks(node) == expected


@pytest.mark.parametrize("stage", ["create", "poll"])
def test_bt_transport_error_keeps_evidence_private(
    stage, pool, queue, run, monkeypatch, caplog,
):
    from apps.nodes import bt_client

    create = Mock(return_value=("private-reference", [7, 8, -9]))
    poll = Mock()
    (create if stage == "create" else poll).side_effect = RuntimeError("transport-detail")
    monkeypatch.setattr(bt_client, "create_task", create)
    monkeypatch.setattr(bt_client, "poll_task", poll)
    run()
    run(tasks.run_bt_probe, *queue.call_args_list[0].kwargs["args"])
    if stage == "poll":
        assert "private-reference" not in json.dumps(checks(pool[0]))
        run(tasks.run_bt_probe, *queue.call_args.kwargs["args"])
    assert checks(pool[0])[google.V4]["status"] == "UNAVAILABLE"
    assert "transport-detail" not in caplog.text + json.dumps(pool[0].bt_probe_state)
    assert pool[0].health_state == "HEALTHY"


def test_bt_poll_target_changes_cancel_job(queue, run, monkeypatch, settings):
    from apps.nodes import bt_client

    create = Mock(return_value=("private-reference", [7, 8, -9]))
    poll = Mock()
    monkeypatch.setattr(bt_client, "create_task", create)
    monkeypatch.setattr(bt_client, "poll_task", poll)
    run()
    run(tasks.run_bt_probe, *queue.call_args.kwargs["args"])
    assert queue.call_count == 3
    settings.XRAY_BT_NODE_IDS = ["7"]
    run(tasks.run_bt_probe, *queue.call_args.kwargs["args"])
    poll.assert_not_called()
    assert queue.call_count == 3


def test_poll_cannot_overwrite_newer_refresh(pool, queue, run, monkeypatch):
    from apps.nodes import bt_client

    node = pool[0]
    create = Mock(return_value=("first-round", [7, 8, -9]))
    monkeypatch.setattr(bt_client, "create_task", create)
    run()
    run(tasks.run_bt_probe, *queue.call_args_list[0].kwargs["args"])

    def replace_round(*args):
        run()
        return False, []

    monkeypatch.setattr(bt_client, "poll_task", replace_round)
    tasks.run_bt_probe(*queue.call_args.kwargs["args"])
    assert queue.call_count == 5
    assert checks(node)[google.V4]["status"] == "PENDING"
    assert "first-round" not in json.dumps(node.bt_probe_state)


def test_synchronous_reentry_does_not_submit_twice(queue, run, monkeypatch):
    from apps.nodes import bt_client

    run()
    args = queue.call_args_list[0].kwargs["args"]

    def reenter(*_):
        run(tasks.run_bt_probe, *args)
        return "once", [7, 8, -9]

    create = Mock(side_effect=reenter)
    monkeypatch.setattr(bt_client, "create_task", create)
    run(tasks.run_bt_probe, *args)
    create.assert_called_once()
    assert queue.call_count == 3


def test_bt_checks_no_database_and_no_extra_fields(pool, queue, run, django_assert_num_queries):
    from apps.nodes.bt_health import bt_checks

    node = pool[0]
    run()
    node.refresh_from_db()
    row = node.bt_probe_state["checks"][0]
    row["task_id"] = "private-reference"
    row["sites"] = [{"node_id": 7, "status": "PASSED", "latency_ms": 8, "raw": "not-public"}]
    with django_assert_num_queries(0):
        results = json.dumps(bt_checks(node))
    assert "not-public" not in results and "private-reference" not in results


def test_bt_task_has_worker_deadline():
    assert 0 < tasks.run_bt_probe.soft_time_limit < tasks.run_bt_probe.time_limit <= 30
