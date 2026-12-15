from datetime import timedelta

import pytest
from django.db import transaction
from django.utils import timezone

from apps.identity.models import NodeAutomationSetting, NodeStatusSyncSetting
from apps.nodes.models import ManagedNode
from apps.nodes.tasks import schedule_daily_node_restart, schedule_node_status_refreshes
from apps.operations.models import Operation
from providers.base import Address

from . import test_google_health as checks
from . import test_periodic_health as health

pytestmark = pytest.mark.django_db
pool, dual = health.pool, checks.dual
OLD, NEW, V6 = checks.V4, "192.0.2.78", checks.V6


@pytest.fixture
def sync(dual, monkeypatch):
    monkeypatch.setattr("apps.nodes.probes.configured_health_probe", lambda: lambda _: health.OK)
    return NodeStatusSyncSetting.objects.create(
        enabled=True, interval_minutes=5, last_scheduled_at=timezone.now()
    )


def _three_failures(node, dual, admin):
    lifecycle, _, answers, _ = dual
    answers[OLD] = ("FAILED", None)
    for _ in range(2):
        health.periodic(admin, node, lifecycle)
        schedule_node_status_refreshes()
        assert not Operation.objects.filter(kind="node.stop").exists()
    return health.periodic(admin, node, lifecycle)


def _cycle(node, dual, admin):
    failure = _three_failures(node, dual, admin)
    schedule_node_status_refreshes()
    schedule_node_status_refreshes()
    stop = Operation.objects.get(kind="node.stop")
    assert stop.params["automation"]["cycle_id"] == str(failure.pk)
    assert stop.params["automation"]["kind"] == "google_recovery"
    dual[0].dispatch("stop", node.pk, operation_id=stop.pk)
    stop.refresh_from_db()
    assert stop.status == "SUCCEEDED"
    schedule_node_status_refreshes()
    schedule_node_status_refreshes()
    start = Operation.objects.get(kind="node.start")
    assert start.params["automation"]["stop_operation_id"] == str(stop.pk)
    return start


def _addresses(node):
    return (
        Address(NEW, 4, "dynamic", node.external_id),
        Address(V6, 6, "dynamic", node.external_id),
    )


def _retry(operation, node, lifecycle):
    operation.outbox_events.update(delivered_at=timezone.now())
    Operation.objects.filter(pk=operation.pk).update(
        updated_at=timezone.now() - timedelta(minutes=3)
    )
    NodeStatusSyncSetting.objects.update(last_scheduled_at=timezone.now() - timedelta(minutes=6))
    schedule_node_status_refreshes()
    operation.refresh_from_db()
    assert operation.status == "RETRY_PENDING"
    lifecycle.dispatch(operation.kind.removeprefix("node."), node.pk, operation_id=operation.pk)
    operation.refresh_from_db()


def test_automatic_stop_start_checks_new_ipv4_before_publish(pool, dual, sync, admin):
    node, _, sub = pool
    daily = NodeAutomationSetting.objects.create(daily_restart_enabled=False)
    lifecycle, provider, answers, _ = dual
    start = _cycle(node, dual, admin)
    assert checks.published(sub) == {"192.0.2.11"}
    provider.addresses_after_lifecycle_write = _addresses(node)
    answers[NEW] = ("PASSED", 128)
    lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    node.refresh_from_db()
    start.refresh_from_db()
    daily.refresh_from_db()
    assert daily.daily_restart_last_local_date is None
    assert start.status == "SUCCEEDED" and node.health_state == "HEALTHY"
    assert checks.checks(node)[NEW]["latency_ms"] == 128
    assert checks.published(sub) == {NEW, V6, "192.0.2.11"}
    schedule_node_status_refreshes()
    assert provider.action_calls == ["stop", "start"]
    assert Operation.objects.filter(kind="node.stop").count() == 1


@pytest.mark.parametrize("failure", ["FAILED", "UNAVAILABLE", "local"])
def test_start_retries_probes_without_repeating_cloud_write(pool, dual, sync, admin, failure):
    node, _, sub = pool
    lifecycle, provider, answers, _ = dual
    start = _cycle(node, dual, admin)
    provider.addresses_after_lifecycle_write = _addresses(node)
    if failure == "local":
        lifecycle.health_probe = lambda _: {}
    answers[NEW] = ("FAILED" if failure == "local" else failure, None)
    lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    start.refresh_from_db()
    assert (start.status, start.error_code) == ("NEEDS_RECONCILIATION", "NODE_HEALTH_PROBE_FAILED")
    assert checks.published(sub) == {"192.0.2.11"}
    _retry(start, node, lifecycle)
    assert start.status == "NEEDS_RECONCILIATION"
    lifecycle.health_probe = lambda _: health.OK
    answers[NEW] = ("PASSED", 54)
    _retry(start, node, lifecycle)
    assert start.status == "SUCCEEDED"
    assert checks.published(sub) == {NEW, V6, "192.0.2.11"}
    assert provider.action_calls == ["stop", "start"]


@pytest.mark.parametrize("delayed", ["same", "missing", "starting"])
def test_delayed_readback_only_rechecks_existing_start(
    pool, dual, admin, sync, monkeypatch, delayed,
):
    node, _, sub = pool
    lifecycle, provider, answers, _ = dual
    start = _cycle(node, dual, admin)
    if delayed == "missing":
        provider.addresses_after_lifecycle_write = (_addresses(node)[1],)
    elif delayed == "starting":
        provider.lifecycle_state_after_write = "starting"
    with monkeypatch.context() as patch:
        patch.setattr("apps.nodes.lifecycle.INSTANCE_READBACK_TIMEOUT_SECONDS", 0)
        lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    start.refresh_from_db()
    assert start.error_code == {
        "same": "CLOUD_ADDRESS_PROPAGATION_PENDING",
        "missing": "CLOUD_IPV4_READBACK_UNAVAILABLE",
        "starting": "CLOUD_STATE_UNEXPECTED",
    }[delayed]
    assert checks.published(sub) == {"192.0.2.11"}
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags,
        addresses=_addresses(node),
    )
    answers[NEW] = ("PASSED", 94)
    _retry(start, node, lifecycle)
    assert start.status == "SUCCEEDED"
    assert checks.published(sub) == {NEW, V6, "192.0.2.11"}
    assert provider.action_calls == ["stop", "start"]


@pytest.mark.parametrize("disable", [True, False])
def test_stop_late_readback_retries_without_second_stop(
    pool, dual, sync, admin, monkeypatch, disable,
):
    node, _, sub = pool
    lifecycle, provider, _, _ = dual
    _three_failures(node, dual, admin)
    schedule_node_status_refreshes()
    stop = Operation.objects.get(kind="node.stop")
    provider.lifecycle_state_after_write = "stopping"
    with monkeypatch.context() as patch:
        patch.setattr("apps.nodes.lifecycle.INSTANCE_READBACK_TIMEOUT_SECONDS", 0)
        lifecycle.dispatch("stop", node.pk, operation_id=stop.pk)
    stop.refresh_from_db()
    assert stop.error_code == "CLOUD_STATE_UNEXPECTED"
    assert checks.published(sub) == {"192.0.2.11"}
    provider.lifecycle_state_after_write = None
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags, state="stopped",
    )
    if disable:
        NodeStatusSyncSetting.objects.update(enabled=False)
    _retry(stop, node, lifecycle)
    assert stop.status == "SUCCEEDED"
    assert stop.steps.filter(name="cloud.stop.automation_preflight").count() == 1
    schedule_node_status_refreshes()
    assert Operation.objects.filter(kind="node.start").count() == 1
    assert provider.action_calls == ["stop"]


def test_unavailable_application_on_start_needs_new_success(pool, dual, sync, admin, monkeypatch):
    node, _, sub = pool
    lifecycle, provider, answers, _ = dual
    start = _cycle(node, dual, admin)
    provider.addresses_after_lifecycle_write = _addresses(node)
    answers[NEW] = ("PASSED", 35)
    with monkeypatch.context() as patch:
        patch.setattr(
            "apps.nodes.periodic_health.run_node_health_probe",
            lambda *_: ("UNAVAILABLE", "UNKNOWN", {}, node.applied_generation),
        )
        lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    assert checks.published(sub) == {"192.0.2.11"}
    _retry(start, node, lifecycle)
    assert start.status == "SUCCEEDED"
    assert checks.published(sub) == {NEW, V6, "192.0.2.11"}
    assert provider.action_calls == ["stop", "start"]


def test_publication_retry_after_verified_recovery(pool, dual, sync, admin, monkeypatch):
    node, _, sub = pool
    lifecycle, provider, answers, _ = dual
    start = _cycle(node, dual, admin)
    provider.addresses_after_lifecycle_write = _addresses(node)
    answers[NEW] = ("PASSED", 35)
    with monkeypatch.context() as patch:
        patch.setattr(
            checks.Publisher, "refresh_node_address", lambda *_: {"published": 0, "failed": 1},
        )
        lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    start.refresh_from_db()
    assert start.status == "PARTIALLY_SUCCEEDED"
    assert start.error_code == "SUBSCRIPTION_ADDRESS_REFRESH_PARTIAL"
    assert checks.published(sub) == {"192.0.2.11"}
    health.periodic(admin, node, lifecycle)
    assert checks.published(sub) == {NEW, V6, "192.0.2.11"}
    assert provider.action_calls == ["stop", "start"]


def test_ipv6_failure_never_stops_node(pool, dual, admin, sync):
    node, _, sub = pool
    lifecycle, _, answers, _ = dual
    answers[V6] = ("FAILED", None)
    for _ in range(4):
        health.periodic(admin, node, lifecycle)
        schedule_node_status_refreshes()
    assert checks.published(sub) == {OLD, "192.0.2.11"}
    assert not Operation.objects.filter(kind="node.stop").exists()


def test_failed_ipv4_port_is_not_masked_by_unreachable_google(pool, dual, admin, sync):
    node, _, sub = pool
    dual[0].health_probe = lambda _: {}
    _three_failures(node, dual, admin)
    schedule_node_status_refreshes()
    assert checks.published(sub) == {"192.0.2.11"}
    assert Operation.objects.filter(kind="node.stop").count() == 1


@pytest.mark.parametrize("case", ["disabled", "changed", "unowned", "superseded"])
def test_stop_revalidates_before_change(pool, dual, sync, admin, case):
    node, _, sub = pool
    _three_failures(node, dual, admin)
    schedule_node_status_refreshes()
    stop = Operation.objects.get(kind="node.stop")
    if case == "disabled":
        NodeStatusSyncSetting.objects.update(enabled=False)
    elif case == "changed":
        node.external_id = "different"
        node.save(update_fields=["external_id"])
    elif case == "unowned":
        node.resources.update(ownership_tags={})
    else:
        node.health_state = "HEALTHY"
        node.save(update_fields=["health_state"])
    dual[0].dispatch("stop", node.pk, operation_id=stop.pk)
    stop.refresh_from_db()
    assert stop.status == "FAILED" and not dual[1].action_calls
    assert not Operation.objects.filter(kind="node.start").exists()


def test_queued_stop_survives_scheduler_advancing_next_window(pool, dual, sync, admin):
    node, _, _ = pool
    _three_failures(node, dual, admin)
    NodeStatusSyncSetting.objects.update(last_scheduled_at=timezone.now() - timedelta(minutes=6))
    schedule_node_status_refreshes()
    stop = Operation.objects.get(kind="node.stop")
    assert not Operation.objects.filter(
        target_id=node.pk, kind="node.refresh", status="PENDING"
    ).exists()
    dual[0].dispatch("stop", node.pk, operation_id=stop.pk)
    stop.refresh_from_db()
    assert stop.status == "SUCCEEDED"
    assert dual[1].action_calls == ["stop"]


def test_unrelated_waiting_recovery_does_not_block_next_node(pool, dual, sync, admin):
    from ..test_node_lifecycle import make_node_action

    node, other, _ = pool
    previous = make_node_action(admin, other, "start")
    previous.params["automation"] = {"kind": "google_recovery", "phase": "start"}
    previous.status = "NEEDS_RECONCILIATION"
    previous.save(update_fields=["status", "params"])
    _three_failures(node, dual, admin)
    schedule_node_status_refreshes()
    assert Operation.objects.filter(kind="node.stop", target_id=node.pk).count() == 1


def test_success_between_failures_resets_streak_and_allows_later_new_incident(
    pool, dual, sync, admin,
):
    node, _, _ = pool
    lifecycle, provider, answers, _ = dual
    answers[OLD] = ("FAILED", None)
    health.periodic(admin, node, lifecycle)
    health.periodic(admin, node, lifecycle)
    answers[OLD] = ("PASSED", 10)
    health.periodic(admin, node, lifecycle)
    assert checks.checks(node)[OLD]["failures"] == 0
    start = _cycle(node, dual, admin)
    provider.addresses_after_lifecycle_write = _addresses(node)
    answers[NEW] = ("PASSED", 55)
    lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    answers[NEW] = ("FAILED", None)
    for _ in range(3):
        health.periodic(admin, node, lifecycle)
        schedule_node_status_refreshes()
    assert Operation.objects.filter(kind="node.stop").count() == 2


def test_recovery_finishes_start_even_if_sync_disabled_after_stop(pool, dual, sync, admin):
    node, _, sub = pool
    lifecycle, provider, answers, _ = dual
    _three_failures(node, dual, admin)
    schedule_node_status_refreshes()
    stop = Operation.objects.get(kind="node.stop")
    lifecycle.dispatch("stop", node.pk, operation_id=stop.pk)
    NodeStatusSyncSetting.objects.update(enabled=False)
    assert schedule_node_status_refreshes()["disabled"] is True
    start = Operation.objects.get(kind="node.start")
    provider.addresses_after_lifecycle_write = _addresses(node)
    answers[NEW] = ("PASSED", 51)
    lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    assert checks.published(sub) == {NEW, V6, "192.0.2.11"}
    assert provider.action_calls == ["stop", "start"]


def test_disabled_after_preflight_prevents_cloud_stop(pool, dual, sync, admin, monkeypatch):
    node, _, _ = pool
    lifecycle, provider, _, _ = dual
    _three_failures(node, dual, admin)
    schedule_node_status_refreshes()
    stop = Operation.objects.get(kind="node.stop")
    original = provider.list_operation_ids

    def disable(*args, **kwargs):
        NodeStatusSyncSetting.objects.update(enabled=False)
        return original(*args, **kwargs)

    monkeypatch.setattr(provider, "list_operation_ids", disable)
    lifecycle.dispatch("stop", node.pk, operation_id=stop.pk)
    assert not provider.action_calls


def test_static_ipv4_is_withdrawn_without_stop(pool, dual, sync, admin):
    node, _, sub = pool
    _, provider, _, _ = dual
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags,
        addresses=(Address(OLD, 4, "static", node.external_id), _addresses(node)[1]),
    )
    _three_failures(node, dual, admin)
    schedule_node_status_refreshes()
    assert node.health_state == "UNHEALTHY"
    assert checks.published(sub) == {"192.0.2.11"}
    assert not Operation.objects.filter(kind="node.stop").exists()


def test_unverified_ipv4_no_incident_or_reboot(pool, dual, sync, admin):
    node, _, sub = pool
    lifecycle, _, answers, _ = dual
    answers[OLD] = ("UNAVAILABLE", None)
    for _ in range(3):
        health.periodic(admin, node, lifecycle)
        schedule_node_status_refreshes()
    assert checks.checks(node)[OLD]["failures"] == 0
    assert checks.published(sub) == {OLD, V6, "192.0.2.11"}
    assert not Operation.objects.filter(kind="node.stop").exists()


@pytest.mark.django_db(transaction=True)
def test_scheduler_to_worker_three_distinct_rounds_then_recovery(pool, dual, sync, monkeypatch):
    from apps.operations.tasks import execute_operation

    node, _, sub = pool
    lifecycle, provider, answers, probe = dual
    monkeypatch.setattr("apps.operations.handlers.NodeLifecycle", lambda: lifecycle)
    answers[OLD] = ("FAILED", None)
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    queue = Operation.objects.filter(target_id=node.pk)

    def run_once(kind, expected):
        op = queue.get(kind=kind, status="PENDING")
        assert op.outbox_events.filter(delivered_at__isnull=True).count() == 1
        op.outbox_events.update(delivered_at=now)
        for _ in range(2):
            assert execute_operation(str(op.pk))["status"] == expected

    for attempt in range(1, 4):
        now += timedelta(minutes=5)
        schedule_node_status_refreshes()
        schedule_node_status_refreshes()
        run_once("node.refresh", "FAILED" if attempt == 3 else "SUCCEEDED")
        node.refresh_from_db()
        assert checks.checks(node)[OLD]["failures"] == attempt
        assert not provider.action_calls
    assert checks.published(sub) == {"192.0.2.11"}
    # 第三轮失败提交时已撤下整机并排队停机，两次动作之间不再运行定时器。
    assert queue.get(kind="node.stop").created_at == now
    run_once("node.stop", "SUCCEEDED")
    assert queue.get(kind="node.start").created_at == now
    provider.addresses_after_lifecycle_write = _addresses(node)
    answers[NEW] = ("PASSED", 73)
    run_once("node.start", "SUCCEEDED")
    assert queue.filter(kind="node.refresh").count() == 3
    assert provider.action_calls == ["stop", "start"]
    assert probe.call_count == 8
    assert checks.published(sub) == {NEW, V6, "192.0.2.11"}


def test_immediate_recovery_after_commit_only_once(
    pool, dual, sync, admin, django_capture_on_commit_callbacks,
):
    node, _, sub = pool
    lifecycle, provider, _, _ = dual
    daily = NodeAutomationSetting.objects.create(
        daily_restart_enabled=True, daily_restart_time="04:00",
    )
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        failure = _three_failures(node, dual, admin)
        assert checks.published(sub) == {"192.0.2.11"}
        assert not Operation.objects.filter(kind="node.stop").exists()
    stop = Operation.objects.get(kind="node.stop")
    assert stop.params["automation"]["cycle_id"] == str(failure.pk)
    assert stop.outbox_events.count() == 1
    for callback in callbacks:
        callback()
    schedule_node_status_refreshes()
    assert Operation.objects.filter(kind="node.stop").count() == 1
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        lifecycle.dispatch("stop", node.pk, operation_id=stop.pk)
        assert not Operation.objects.filter(kind="node.start").exists()
        NodeStatusSyncSetting.objects.update(enabled=False)
    for callback in callbacks:
        callback()
    start = Operation.objects.get(kind="node.start")
    assert start.params["automation"]["stop_operation_id"] == str(stop.pk)
    assert start.outbox_events.count() == 1
    assert provider.action_calls == ["stop"]
    daily.refresh_from_db()
    assert daily.daily_restart_last_local_date is None
    assert daily.daily_restart_last_scheduled_at is None
    assert not Operation.objects.filter(params__automation__kind="daily_restart").exists()


def test_immediate_recovery_submit_error_leaves_scheduler_fallback(
    pool, dual, sync, admin, monkeypatch, django_capture_on_commit_callbacks, caplog,
):
    node, _, _ = pool
    attempts = []

    def unavailable(node, admin, cycle, phase, stop=None):
        attempts.append(phase)
        raise RuntimeError("unpublished-debug-payload")

    with monkeypatch.context() as patch:
        patch.setattr("apps.nodes.google_recovery._submit", unavailable)
        with django_capture_on_commit_callbacks(execute=True):
            failure = _three_failures(node, dual, admin)
    assert attempts == ["stop"]
    assert "unpublished-debug-payload" not in caplog.text
    failure.refresh_from_db()
    node.refresh_from_db()
    assert failure.status == "FAILED" and "restart" not in node.google_probe_state
    schedule_node_status_refreshes()
    stop = Operation.objects.get(kind="node.stop")
    assert stop.params["automation"]["cycle_id"] == str(failure.pk)


def test_immediate_recovery_drops_rolled_back_failure(
    pool, dual, sync, admin, django_capture_on_commit_callbacks,
):
    node, _, sub = pool
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with transaction.atomic():
            _three_failures(node, dual, admin)
            transaction.set_rollback(True)
    assert not callbacks
    assert not Operation.objects.filter(kind="node.stop").exists()
    assert checks.published(sub) == {OLD, V6, "192.0.2.11"}


def test_immediate_recovery_ignores_superseded_failure(
    pool, dual, sync, admin, django_capture_on_commit_callbacks,
):
    node, _, _ = pool
    with django_capture_on_commit_callbacks() as earlier:
        _three_failures(node, dual, admin)
    with django_capture_on_commit_callbacks() as later:
        newest = health.periodic(admin, node, dual[0])
    assert len(earlier) == len(later) == 1
    earlier[0]()
    assert not Operation.objects.filter(kind="node.stop").exists()
    later[0]()
    stop = Operation.objects.get(kind="node.stop")
    assert stop.params["automation"]["cycle_id"] == str(newest.pk)


def test_failed_withdrawal_does_not_queue_immediate_stop(
    pool, dual, sync, admin, monkeypatch, django_capture_on_commit_callbacks,
):
    node, _, sub = pool
    monkeypatch.setattr(
        checks.Publisher, "refresh_node_address", lambda *a, **kw: {"failed": 1, "published": 0},
    )
    with django_capture_on_commit_callbacks(execute=True):
        failure = _three_failures(node, dual, admin)
    assert failure.error_code == "SUBSCRIPTION_ADDRESS_REFRESH_PARTIAL"
    assert OLD in checks.published(sub)
    assert not Operation.objects.filter(kind="node.stop").exists()


def test_immediate_start_rechecks_newer_manual_stop(
    pool, dual, sync, admin, django_capture_on_commit_callbacks,
):
    from ..test_node_lifecycle import make_node_action

    node, _, _ = pool
    lifecycle, provider, _, _ = dual
    with django_capture_on_commit_callbacks(execute=True):
        _three_failures(node, dual, admin)
    stop = Operation.objects.get(kind="node.stop")
    with django_capture_on_commit_callbacks(execute=True):
        lifecycle.dispatch("stop", node.pk, operation_id=stop.pk)
    start = Operation.objects.get(kind="node.start")
    manual = make_node_action(admin, node, "stop")
    Operation.objects.filter(pk=manual.pk).update(status="SUCCEEDED")
    lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    start.refresh_from_db()
    assert start.status == "FAILED" and provider.action_calls == ["stop"]


def test_newer_manual_stop_prevents_automatic_start(pool, dual, sync, admin):
    from ..test_node_lifecycle import make_node_action

    node, _, _ = pool
    _three_failures(node, dual, admin)
    schedule_node_status_refreshes()
    stop = Operation.objects.get(kind="node.stop")
    dual[0].dispatch("stop", node.pk, operation_id=stop.pk)
    manual = make_node_action(admin, node, "stop")
    Operation.objects.filter(pk=manual.pk).update(status="SUCCEEDED")
    schedule_node_status_refreshes()
    assert not Operation.objects.filter(kind="node.start").exists()


def test_daily_rotation_continues_after_previous_node_enters_recovery(pool, dual, sync, admin):
    from ..test_node_automation import _rebootable_node, _sibling

    previous, oldest, _ = pool
    ManagedNode.objects.filter(pk=oldest.pk).update(
        region="ap-southeast-1", created_at=previous.created_at - timedelta(days=1),
    )
    following = _sibling(previous, "following", region="ap-east-1")
    _rebootable_node(following)
    daily = NodeAutomationSetting.objects.create(
        daily_restart_enabled=True, daily_restart_time="00:00",
        daily_restart_last_success_node_id=previous.pk,
    )
    _three_failures(previous, dual, admin)
    schedule_node_status_refreshes()
    assert Operation.objects.get(kind="node.stop").target_id == previous.pk
    rotation = schedule_daily_node_restart()
    assert rotation["node_id"] == str(following.pk)
    assert schedule_daily_node_restart()["in_flight"]
    daily.refresh_from_db()
    assert daily.daily_restart_last_success_node_id == previous.pk
    assert daily.daily_restart_last_node_id == following.pk


@pytest.mark.parametrize("fault_first", [True, False])
def test_daily_and_fault_restart_each_keep_their_own_cycle(pool, dual, sync, admin, fault_first):
    node, _, sub = pool
    lifecycle, provider, answers, _ = dual
    daily = NodeAutomationSetting.objects.create(
        daily_restart_enabled=True, daily_restart_time="00:00",
    )
    current = OLD
    for fault, replacement in [(fault_first, NEW), (not fault_first, "192.0.2.79")]:
        if fault:
            answers[current] = ("FAILED", None)
            for _ in range(3):
                health.periodic(admin, node, lifecycle)
            schedule = schedule_node_status_refreshes
            kind = "google_recovery"
        else:
            schedule = schedule_daily_node_restart
            kind = "daily_restart"
        cycle = Operation.objects.filter(params__automation__kind=kind)
        schedule()
        stop = cycle.get(kind="node.stop")
        assert stop.target_id == node.pk
        lifecycle.dispatch("stop", node.pk, operation_id=stop.pk)
        schedule()
        start = cycle.get(kind="node.start")
        assert start.params["automation"]["stop_operation_id"] == str(stop.pk)
        provider.addresses_after_lifecycle_write = (
            Address(replacement, 4, "dynamic", node.external_id),
            Address(V6, 6, "dynamic", node.external_id),
        )
        answers[replacement] = ("PASSED", 41)
        lifecycle.dispatch("start", node.pk, operation_id=start.pk)
        start.refresh_from_db()
        assert start.status == "SUCCEEDED"
        assert checks.published(sub) == {replacement, V6, "192.0.2.11"}
        provider.addresses_after_lifecycle_write = None
        current = replacement
        if fault and fault_first:
            daily.refresh_from_db()
            assert daily.daily_restart_last_local_date is None
            assert daily.daily_restart_last_success_node_id is None
    assert schedule_daily_node_restart()["scheduled"] == 0
    schedule_node_status_refreshes()
    daily.refresh_from_db()
    assert daily.daily_restart_last_success_node_id == node.pk
    assert Operation.objects.filter(kind="node.stop").count() == 2
    assert Operation.objects.filter(kind="node.start").count() == 2
    assert provider.action_calls == ["stop", "start", "stop", "start"]


@pytest.mark.parametrize("queued", [True, False])
def test_daily_skips_unresolved_fault_even_if_local_service_passes(pool, dual, sync, admin, queued):
    node, other, _ = pool
    _three_failures(node, dual, admin)
    if queued:
        schedule_node_status_refreshes()
        Operation.objects.filter(kind="node.stop").update(status="CANCELLED")
    ManagedNode.objects.filter(pk=node.pk).update(health_state="HEALTHY")
    NodeAutomationSetting.objects.create(daily_restart_enabled=True, daily_restart_time="00:00")
    assert schedule_daily_node_restart()["node_id"] == str(other.pk)


def test_daily_rotation_keeps_node_with_only_ipv6_withdrawn(pool, dual, sync, admin):
    node, _, _ = pool
    lifecycle, _, answers, _ = dual
    answers[V6] = ("FAILED", None)
    for _ in range(3):
        health.periodic(admin, node, lifecycle)
    assert checks.checks(node)[V6]["withdrawn"]
    NodeAutomationSetting.objects.create(daily_restart_enabled=True, daily_restart_time="00:00")
    assert schedule_daily_node_restart()["node_id"] == str(node.pk)


def test_daily_stop_rechecks_unresolved_fault_before_execution(pool, dual, sync):
    node, _, _ = pool
    NodeAutomationSetting.objects.create(daily_restart_enabled=True, daily_restart_time="00:00")
    stop = Operation.objects.get(pk=schedule_daily_node_restart()["operation_id"])
    assert stop.target_id == node.pk
    ManagedNode.objects.filter(pk=node.pk).update(google_probe_state={"restart": {"cycle_id": "x"}})
    dual[0].dispatch("stop", node.pk, operation_id=stop.pk)
    stop.refresh_from_db()
    assert stop.error_code == "AUTOMATION_TARGET_INELIGIBLE"
    assert not dual[1].action_calls
