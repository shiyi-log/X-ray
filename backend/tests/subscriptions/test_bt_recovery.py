"""宝塔多测点失败后的安全换址流程，只使用替身。"""

from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.utils import timezone

from apps.identity.models import NodeStatusSyncSetting
from apps.nodes import bt_client, tasks
from apps.nodes.models import ManagedNode
from apps.operations.models import Operation
from apps.subscriptions.publishing import Publisher

from . import test_bt_health as bt
from . import test_google_recovery as google

pytestmark = pytest.mark.django_db
pool, dual, queue, run = bt.pool, bt.dual, bt.queue, bt.run
OLD, NEW, V6 = google.OLD, google.NEW, google.V6
SITES = [7, 8, 9]


@pytest.fixture
def enabled(queue, settings, monkeypatch):
    settings.XRAY_BT_RECOVERY_ENABLED = True
    settings.XRAY_BT_NODE_IDS = list(map(str, SITES))
    NodeStatusSyncSetting.objects.update(last_scheduled_at=timezone.now())
    monkeypatch.setattr("apps.nodes.probes.configured_health_probe", lambda: lambda _: bt.health.OK)
    firewall = Mock(return_value=True)
    monkeypatch.setattr("apps.nodes.bt_firewall.bt_firewall_ready", firewall)
    return firewall


@pytest.fixture
def measure(enabled, run, queue, monkeypatch):
    def sample(*, slots=SITES, failed=True, family=4, missing=False):
        queue.reset_mock()
        op = run()
        rows = [
            {"node_id": n, "status": "failed" if failed else "success",
             "open": not failed}
            for n in slots
        ]
        monkeypatch.setattr(bt_client, "create_task", Mock(return_value=("mock", slots)))
        monkeypatch.setattr(bt_client, "poll_task", Mock(return_value=(
            True, rows[:-1] if missing else rows,
        )))
        run(tasks.run_bt_probe, *queue.call_args_list[0 if family == 4 else 1].kwargs["args"])
        run(tasks.run_bt_probe, *queue.call_args.kwargs["args"])
        return op

    return sample


def test_bt_only_failure_immediately_replaces_once_and_waits_for_bt_success(
    pool, dual, measure, enabled, run,
):
    node, _, sub = pool
    lifecycle, provider, answers, _ = dual
    trigger = measure()
    stop = Operation.objects.get(kind="node.stop")
    assert stop.params["automation"]["trigger"] == "bt"
    assert stop.params["automation"]["cycle_id"] == str(trigger.pk)
    assert enabled.call_count == 1
    assert not {OLD, V6}.intersection(google.checks.published(sub))
    run(lambda: lifecycle.dispatch("stop", node.pk, operation_id=stop.pk))
    assert enabled.call_count == 2
    start = Operation.objects.get(kind="node.start")
    assert start.params["automation"]["trigger"] == "bt"
    provider.addresses_after_lifecycle_write = google._addresses(node)
    answers[NEW] = ("PASSED", 6)
    run(lambda: lifecycle.dispatch("start", node.pk, operation_id=start.pk))
    start.refresh_from_db()
    assert start.status == "SUCCEEDED"
    assert not {OLD, NEW, V6}.intersection(google.checks.published(sub))
    for _ in range(2):
        measure()
    assert Operation.objects.filter(kind="node.stop").count() == 1
    assert provider.action_calls == ["stop", "start"]
    assert not {NEW, V6}.intersection(google.checks.published(sub))
    measure(failed=False)
    assert {NEW, V6} <= google.checks.published(sub)
    measure()
    assert Operation.objects.filter(kind="node.stop").count() == 2


@pytest.mark.parametrize("block", [
    "disabled", "single", "missing", "excluded", "firewall", "firewall_error", "ipv6",
    "changed", "expired", "withdrawal", "success",
])
def test_failed_or_uncertain_evidence_cannot_stop(
    pool, dual, measure, enabled, block, settings, monkeypatch,
):
    node, _, sub = pool
    if block == "disabled":
        settings.XRAY_BT_RECOVERY_ENABLED = False
    if block == "single":
        settings.XRAY_BT_NODE_IDS = ["7"]
    if block == "firewall":
        enabled.return_value = False
    if block == "firewall_error":
        enabled.side_effect = RuntimeError("mock")
    if block == "changed":
        def change(_):
            ManagedNode.objects.filter(pk=node.pk).update(addresses=[])
            return True
        enabled.side_effect = change
    if block == "expired":
        def expire(_):
            now = timezone.now()
            monkeypatch.setattr(timezone, "now", lambda: now + timedelta(minutes=5))
            return True
        enabled.side_effect = expire
    if block == "withdrawal":
        monkeypatch.setattr(Publisher, "refresh_node_address", Mock(return_value={"failed": 1}))
    measure(
        slots=[7] if block == "single" else SITES[:2] if block == "excluded" else SITES,
        missing=block == "missing", failed=block != "success", family=6 if block == "ipv6" else 4,
    )
    assert not Operation.objects.filter(kind="node.stop").exists()
    assert OLD in google.checks.published(sub)
    assert not dual[1].action_calls


@pytest.mark.parametrize("block", ["disabled", "firewall", "expired", "sites", "changed"])
def test_bt_stop_rechecks_target_before_cloud_write(
    pool, dual, measure, enabled, block, settings, monkeypatch,
):
    node, _, _ = pool
    measure()
    stop = Operation.objects.get(kind="node.stop")
    if block == "disabled":
        settings.XRAY_BT_RECOVERY_ENABLED = False
    if block == "firewall":
        enabled.return_value = False
    if block == "expired":
        now = timezone.now()
        monkeypatch.setattr(timezone, "now", lambda: now + timedelta(minutes=5))
    if block == "sites":
        settings.XRAY_BT_NODE_IDS = ["7", "8"]
    if block == "changed":
        ManagedNode.objects.filter(pk=node.pk).update(addresses=[])
    dual[0].dispatch("stop", node.pk, operation_id=stop.pk)
    stop.refresh_from_db()
    assert stop.status == "FAILED" and not dual[1].action_calls


def test_firewall_drift_before_first_write_restores_unchanged_healthy_entrance(
    pool, dual, measure, enabled, run,
):
    node, _, sub = pool
    measure()
    stop = Operation.objects.get(kind="node.stop")
    assert OLD not in google.checks.published(sub)
    enabled.return_value = False
    run(lambda: dual[0].dispatch("stop", node.pk, operation_id=stop.pk))
    node.refresh_from_db()
    assert node.health_state == "HEALTHY" and "restart" not in node.google_probe_state
    assert OLD in google.checks.published(sub)
    assert not dual[1].action_calls


def test_other_recovery_not_interrupted_and_scheduler_resumes_once(
    pool, measure, run, enabled, admin,
):
    from uuid import uuid4

    from apps.operations.services import OperationService

    other = pool[1]
    busy = OperationService.submit(
        kind="node.stop", target_id=other.pk, admin=admin, key=uuid4(), preview_id=None,
        cloud_credential_version=other.cloud_credential_version,
        params={"automation": {"kind": "google_recovery", "phase": "stop"}},
    )
    measure()
    assert Operation.objects.filter(kind="node.stop").count() == 1
    enabled.assert_not_called()
    Operation.objects.filter(pk=busy.pk).update(status="CANCELLED")
    run(tasks.schedule_node_status_refreshes)
    run(tasks.schedule_node_status_refreshes)
    assert Operation.objects.filter(kind="node.stop").count() == 2
    assert Operation.objects.filter(kind="node.stop", target_id=pool[0].pk).count() == 1


def test_disabled_after_stop_still_starts_same_node(pool, dual, measure, run, settings):
    node = pool[0]
    measure()
    stop = Operation.objects.get(kind="node.stop")
    dual[0].dispatch("stop", node.pk, operation_id=stop.pk)
    settings.XRAY_BT_CHECK_ENABLED = False
    settings.XRAY_BT_RECOVERY_ENABLED = False
    NodeStatusSyncSetting.objects.update(enabled=False)
    run(tasks.schedule_node_status_refreshes)
    start = Operation.objects.get(kind="node.start")
    dual[1].addresses_after_lifecycle_write = google._addresses(node)
    dual[2][NEW] = ("PASSED", 9)
    dual[0].dispatch("start", node.pk, operation_id=start.pk)
    start.refresh_from_db()
    assert start.status == "SUCCEEDED" and dual[1].action_calls == ["stop", "start"]


@pytest.fixture
def shanxi(settings, enabled, monkeypatch):
    from datetime import UTC, datetime

    settings.XRAY_BT_SINGLE_SITE_ENABLED = True
    settings.XRAY_BT_NODE_IDS = ["11", "12"]
    clock = [datetime(2027, 1, 1, 16, 0, tzinfo=UTC)]
    monkeypatch.setattr(timezone, "now", lambda: clock[0])
    NodeStatusSyncSetting.objects.update(last_scheduled_at=clock[0])
    return clock


def test_single_site_failure_stops_after_first_confirmed_round(measure, shanxi, enabled):
    measure(slots=[11])
    assert enabled.call_count == 1
    assert Operation.objects.get(kind="node.stop").params["automation"]["trigger"] == "bt"


def test_single_site_mismatch_cannot_trigger(measure, shanxi, enabled):
    measure(slots=[12])
    enabled.assert_not_called()
    assert not Operation.objects.filter(kind="node.stop").exists()


def test_single_site_windows_preserve_results_and_switch_sites(
    pool, dual, queue, run, measure, shanxi, monkeypatch,
):
    from dataclasses import replace

    node = pool[0]
    measure(slots=[11], failed=False)
    first = bt.checks(node)[OLD]
    assert first["sites"][0]["node_id"] == 11
    queue.reset_mock()
    provider = dual[1]
    for elapsed in [5]:
        shanxi[0] += timedelta(minutes=elapsed)
        provider.instances[node.external_id] = replace(
            provider.instances[node.external_id], observed_at=shanxi[0],
        )
        run()
        assert bt.checks(node)[OLD] == first
    queue.assert_not_called()
    shanxi[0] += timedelta(minutes=4)
    measure(slots=[12], failed=False)
    assert bt.checks(node)[OLD]["sites"][0]["node_id"] == 12
    shanxi[0] += timedelta(minutes=9)
    measure(slots=[11], failed=False)
    assert bt.checks(node)[OLD]["sites"][0]["node_id"] == 11


def test_single_site_cross_window_busy_does_not_submit_twice(shanxi, queue, run):
    shanxi[0] += timedelta(minutes=8)
    run()
    assert queue.call_count == 1
    shanxi[0] += timedelta(minutes=1)
    run()
    assert queue.call_count == 1
    shanxi[0] += timedelta(minutes=4)
    run()
    assert queue.call_count == 2


def test_budget_denied_before_creating_task(pool, queue, run, shanxi, monkeypatch):
    reserve = Mock(return_value=False)
    create = Mock()
    monkeypatch.setattr("apps.nodes.bt_budget.reserve_bt_credit", reserve)
    monkeypatch.setattr(bt_client, "create_task", create)
    run()
    args = queue.call_args_list[0].kwargs["args"]
    run(tasks.run_bt_probe, *args)
    run(tasks.run_bt_probe, *args)
    reserve.assert_called_once_with(1)
    create.assert_not_called()
    assert bt.checks(pool[0])[OLD]["status"] == "UNAVAILABLE"
    assert not Operation.objects.filter(kind="node.stop").exists()


def test_single_site_beijing_full_day_and_next_midnight(shanxi):
    from apps.nodes.bt_health import _site_ids, _window

    now = shanxi[0]
    slots = [_window(now + timedelta(minutes=n)) for n in range(0, 1440, 5)]
    ordered = list(dict.fromkeys(slots))
    assert len(ordered) == 160
    assert [_site_ids(window)[0] for window in ordered] == [11, 12] * 80
    assert _site_ids(_window(now - timedelta(microseconds=1))) == [12]
    assert _site_ids(_window(now + timedelta(days=1))) == [11]


def test_single_site_deducts_once_for_creation_never_for_polling(
    shanxi, measure, queue, run,
):
    measure(slots=[11], failed=False)
    run(tasks.run_bt_probe, *queue.call_args.kwargs["args"])
    sync = NodeStatusSyncSetting.objects.get(singleton_key=1)
    assert sync.bt_budget == {"day": "2027-01-02", "used": 1}


def test_existing_handled_node_waits_through_unknown_and_other_publications(
    pool, dual, measure, run, enabled,
):
    from apps.nodes.serializers import node_representation

    node, other, sub = pool
    node.bt_probe_state = {"handled": "previous-cycle"}
    node.save(update_fields=["bt_probe_state"])
    assert OLD in google.checks.published(sub)
    run()
    assert not {OLD, V6}.intersection(google.checks.published(sub))
    assert node_representation(node)["bt_republish_pending"] is True
    Publisher.publish(sub.pk)
    assert not {OLD, V6}.intersection(google.checks.published(sub))
    measure(missing=True)
    measure(failed=False, family=6)
    assert OLD not in google.checks.published(sub)
    dual[2][OLD] = ("UNAVAILABLE", None)
    measure(failed=False)
    assert OLD not in google.checks.published(sub)
    dual[2][OLD] = ("PASSED", 70)
    measure(failed=False)
    assert {OLD, V6} <= google.checks.published(sub)
    node.refresh_from_db()
    assert not node_representation(node)["bt_republish_pending"]
    assert not dual[1].action_calls


def test_changed_ipv4_without_stop_waits_for_bt(pool, dual, run, measure, enabled):
    from .test_address_gate import NEW as replacement
    from .test_address_gate import change_target

    node, _, sub = pool
    change_target(node, dual[1])
    dual[2][replacement] = ("PASSED", 61)
    run()
    assert not {OLD, replacement, V6}.intersection(google.checks.published(sub))
    measure(failed=False)
    assert {replacement, V6} <= google.checks.published(sub)


def test_pending_only_node_has_no_usable_revision_until_bt(pool, run, measure, enabled):
    node, other, sub = pool
    ManagedNode.objects.filter(pk=other.pk).update(health_state="UNHEALTHY")
    ManagedNode.objects.filter(pk=node.pk).update(bt_probe_state={"handled": "previous-cycle"})
    op = run()
    assert op.status == "SUCCEEDED"
    assert not google.checks.published(sub)
    measure(failed=False)
    assert google.checks.published(sub) == {OLD, V6}


def test_last_node_start_can_finish_before_new_ipv4_passes_bt(
    pool, dual, measure, enabled, run, admin,
):
    from ..test_node_lifecycle import make_node_action

    node, other, sub = pool
    lifecycle, provider, answers, _ = dual
    ManagedNode.objects.filter(pk=other.pk).update(health_state="UNHEALTHY")
    Publisher.refresh_node_address(other.pk)
    stop = make_node_action(admin, node, "stop")
    run(lambda: lifecycle.dispatch("stop", node.pk, operation_id=stop.pk))
    assert not google.checks.published(sub)
    provider.addresses_after_lifecycle_write = google._addresses(node)
    answers[NEW] = ("PASSED", 9)
    start = make_node_action(admin, node, "start")
    run(lambda: lifecycle.dispatch("start", node.pk, operation_id=start.pk))
    start.refresh_from_db()
    assert start.status == "SUCCEEDED"
    assert not google.checks.published(sub)
    measure(failed=False)
    assert NEW in google.checks.published(sub)
    assert provider.action_calls == ["stop", "start"]


@pytest.fixture
def replaced(pool, dual, measure, run, shanxi):
    node = pool[0]
    lifecycle, provider, answers, _ = dual
    measure(slots=[11])
    stop = Operation.objects.get(kind="node.stop")
    run(lambda: lifecycle.dispatch("stop", node.pk, operation_id=stop.pk))
    start = Operation.objects.get(kind="node.start")
    provider.addresses_after_lifecycle_write = google._addresses(node)
    answers[NEW] = ("PASSED", 6)
    shanxi[0] += timedelta(minutes=1)
    run(lambda: lifecycle.dispatch("start", node.pk, operation_id=start.pk))
    start.refresh_from_db()
    assert start.status == "SUCCEEDED" and start.result["addresses_changed"]
    return stop, start


def test_retry_only_on_new_failure_after_confirmed_change(
    pool, dual, replaced, measure, run, shanxi,
):
    from providers.base import Address

    node, _, sub = pool
    lifecycle, provider, answers, _ = dual
    shanxi[0] += timedelta(minutes=8)
    op = measure(slots=[12])
    assert Operation.objects.filter(kind="node.stop").count() == 2
    retry = Operation.objects.get(kind="node.stop", status="PENDING")
    assert retry.params["automation"]["cycle_id"] == str(op.pk)
    assert NEW not in google.checks.published(sub)
    run(lambda: lifecycle.dispatch("stop", node.pk, operation_id=retry.pk))
    start = Operation.objects.get(kind="node.start", status="PENDING")
    final = "192.0.2.96"
    provider.addresses_after_lifecycle_write = (Address(final, 4, "dynamic", node.external_id),)
    answers[final] = ("PASSED", 8)
    shanxi[0] += timedelta(minutes=1)
    run(lambda: lifecycle.dispatch("start", node.pk, operation_id=start.pk))
    assert final not in google.checks.published(sub)
    shanxi[0] += timedelta(minutes=8)
    measure(slots=[11], failed=False)
    assert final in google.checks.published(sub)
    node.refresh_from_db()
    assert not node.bt_republish_pending
    assert provider.action_calls == ["stop", "start", "stop", "start"]


@pytest.mark.parametrize("reason", ["early", "unconfirmed", "failed_start", "disabled", "unknown"])
def test_retry_must_confirm_previous_and_current(replaced, measure, shanxi, reason, settings):
    _, start = replaced
    shanxi[0] += timedelta(minutes=8)
    if reason == "early":
        Operation.objects.filter(pk=start.pk).update(
            updated_at=shanxi[0] - timedelta(minutes=4, seconds=59)
        )
    if reason == "unconfirmed":
        Operation.objects.filter(pk=start.pk).update(
            result={**start.result, "addresses_changed": False}
        )
    if reason == "failed_start":
        Operation.objects.filter(pk=start.pk).update(status="FAILED")
    if reason == "disabled":
        settings.XRAY_BT_RECOVERY_ENABLED = False
    measure(slots=[12], missing=reason == "unknown")
    assert Operation.objects.filter(kind="node.stop").count() == 1


def test_retry_firewall_change_keeps_waiting_for_current_address(
    pool, dual, replaced, measure, enabled, run, shanxi,
):
    node, _, sub = pool
    prior = replaced[0].params["automation"]["cycle_id"]
    shanxi[0] += timedelta(minutes=8)
    measure(slots=[12])
    retry = Operation.objects.get(kind="node.stop", status="PENDING")
    enabled.return_value = False
    run(lambda: dual[0].dispatch("stop", node.pk, operation_id=retry.pk))
    node.refresh_from_db()
    assert node.bt_probe_state["handled"] == prior
    assert node.bt_republish_pending and NEW not in google.checks.published(sub)
    assert dual[1].action_calls == ["stop", "start"]
    enabled.return_value = True
    shanxi[0] += timedelta(minutes=9)
    measure(slots=[11])
    assert Operation.objects.filter(kind="node.stop", status="PENDING").count() == 1
