from datetime import timedelta
from uuid import uuid4

import pytest
from django.utils import timezone

from apps.identity.models import NodeAutomationSetting, NodeStatusSyncSetting
from apps.nodes.models import ManagedNode
from apps.nodes.tasks import schedule_daily_node_restart, schedule_node_status_refreshes
from apps.operations.models import Operation
from apps.operations.services import OperationService
from providers.base import Address

from .subscriptions import test_periodic_health as health
from .subscriptions.test_node_recovery import _published_nodes
from .test_node_automation import _ready_node, _rebootable_node
from .test_node_lifecycle import make_node_action

pool = health.pool


@pytest.mark.django_db
def test_scheduler_is_disabled_by_default(prepared_node):
    node, _ = prepared_node
    node.external_id = node.deterministic_name
    node.save(update_fields=["external_id", "updated_at"])

    result = schedule_node_status_refreshes()

    assert result["disabled"] is True
    assert not Operation.objects.filter(kind="node.refresh").exists()


@pytest.mark.django_db
def test_scheduler_waits_for_interval_then_submits_and_skips_inflight(prepared_node, admin):
    node, create_operation = prepared_node
    create_operation.status = "SUCCEEDED"
    create_operation.save(update_fields=["status", "updated_at"])
    node.external_id = node.deterministic_name
    node.provisioning_state = "PROVISIONED"
    node.save(update_fields=["external_id", "provisioning_state", "updated_at"])
    setting = NodeStatusSyncSetting.objects.create(
        enabled=True,
        interval_minutes=5,
        last_scheduled_at=timezone.now() - timedelta(minutes=5),
    )

    result = schedule_node_status_refreshes()

    assert result["scheduled"] == 1
    refresh = Operation.objects.get(kind="node.refresh", target_id=node.pk)
    assert refresh.status == "PENDING"
    assert refresh.params["check_health"] is True
    assert refresh.cloud_credential_version_id == node.cloud_credential_version_id
    assert NodeStatusSyncSetting.objects.get(pk=setting.pk).last_scheduled_at is not None

    too_early = schedule_node_status_refreshes()
    assert too_early["scheduled"] == 0
    assert "due_at" in too_early

    refresh.status = "SUCCEEDED"
    refresh.save(update_fields=["status", "updated_at"])
    setting.last_scheduled_at = timezone.now() - timedelta(minutes=5)
    setting.save(update_fields=["last_scheduled_at", "updated_at"])
    result = schedule_node_status_refreshes()
    assert result["scheduled"] == 1

    second = ManagedNode.objects.create(
        pool=node.pool,
        cloud_account=node.cloud_account,
        cloud_credential_version=node.cloud_credential_version,
        region=node.region,
        plan_id=node.plan_id,
        image_id=node.image_id,
        deterministic_name=f"{node.deterministic_name}-second",
        operation_key=uuid4(),
        external_id="second-instance",
        provisioning_state="PROVISIONED",
    )
    OperationService.submit(
        kind="node.refresh",
        target_id=second.pk,
        params={"region": second.region, "account_id": str(second.cloud_account_id)},
        key=uuid4(),
        preview_id=None,
        admin=admin,
        cloud_credential_version=second.cloud_credential_version,
    )
    setting.refresh_from_db()
    setting.last_scheduled_at = timezone.now() - timedelta(minutes=5)
    setting.save(update_fields=["last_scheduled_at", "updated_at"])

    result = schedule_node_status_refreshes()

    assert result["scheduled"] == 0
    assert result["skipped"] == 2


@pytest.mark.django_db
def test_scheduler_skips_node_with_inflight_lifecycle_operation(prepared_node, admin):
    node, create_operation = prepared_node
    create_operation.status = "SUCCEEDED"
    create_operation.save(update_fields=["status", "updated_at"])
    node.external_id = node.deterministic_name
    node.save(update_fields=["external_id", "updated_at"])
    NodeStatusSyncSetting.objects.create(
        enabled=True,
        interval_minutes=5,
        last_scheduled_at=timezone.now() - timedelta(minutes=5),
    )
    OperationService.submit(
        kind="node.reboot",
        target_id=node.pk,
        params={"region": node.region, "account_id": str(node.cloud_account_id)},
        key=uuid4(),
        preview_id=None,
        admin=admin,
        cloud_credential_version=node.cloud_credential_version,
    )

    result = schedule_node_status_refreshes()

    assert result["scheduled"] == 0
    assert result["skipped"] == 1
    assert not Operation.objects.filter(kind="node.refresh", target_id=node.pk).exists()


@pytest.fixture
def reboot_awaiting_health(prepared_node, admin, monkeypatch):
    node = _ready_node(prepared_node[0])
    _rebootable_node(node)
    monkeypatch.setattr("apps.nodes.probes.configured_health_probe", lambda: lambda _: health.OK)
    monkeypatch.setattr("apps.nodes.lifecycle.INSTANCE_READBACK_POLL_INTERVAL_SECONDS", 0)
    lifecycle, provider = health.runtime(node, lambda _: {})
    NodeStatusSyncSetting.objects.create(enabled=True, interval_minutes=5)
    reboot = make_node_action(admin, node, "reboot")
    reboot.outbox_events.update(delivered_at=timezone.now())
    lifecycle.dispatch("reboot", node.pk, operation_id=reboot.pk)
    reboot.refresh_from_db()
    node.refresh_from_db()
    assert reboot.status == "NEEDS_RECONCILIATION"
    assert reboot.error_code == "NODE_HEALTH_PROBE_FAILED"
    return node, reboot, lifecycle, provider


@pytest.mark.django_db
def test_scheduler_rechecks_confirmed_reboot_without_another_write(
    reboot_awaiting_health, monkeypatch,
):
    node, reboot, lifecycle, provider = reboot_awaiting_health
    assert schedule_node_status_refreshes()["skipped"] == 1
    due = timezone.now() + timedelta(minutes=5)
    monkeypatch.setattr(timezone, "now", lambda: due)
    assert schedule_node_status_refreshes()["scheduled"] == 1
    assert schedule_node_status_refreshes()["scheduled"] == 0
    reboot.refresh_from_db()
    assert reboot.status == "RETRY_PENDING"
    assert reboot.outbox_events.filter(delivered_at__isnull=True).count() == 1
    assert not Operation.objects.filter(kind="node.refresh").exists()
    lifecycle.health_probe = lambda _: health.OK
    lifecycle.dispatch("reboot", node.pk, operation_id=reboot.pk)
    reboot.refresh_from_db()
    node.refresh_from_db()
    assert reboot.status == "SUCCEEDED"
    assert node.health_state == "HEALTHY"
    assert provider.action_calls == ["reboot"]


@pytest.mark.django_db
@pytest.mark.parametrize("reason", [
    "automation", "busy", "other_error", "wrong_provider", "wrong_region",
    "wrong_account", "wrong_version", "wrong_resource", "new_generation",
    "no_write", "unconfirmed", "wrong_receipt", "missing_probe", "newer_action",
    "disabled_account", "stale_receipt", "maintenance",
])
def test_scheduler_leaves_unverified_reboot_untouched(
    reboot_awaiting_health, admin, monkeypatch, reason,
):
    node, reboot, _, provider = reboot_awaiting_health
    due = timezone.now() + timedelta(minutes=5)
    monkeypatch.setattr(timezone, "now", lambda: due)
    if reason == "automation":
        reboot.params["automation"] = {"kind": "daily_restart"}
    elif reason == "busy":
        make_node_action(admin, node, "stop")
    elif reason == "newer_action":
        stop = make_node_action(admin, node, "stop")
        Operation.objects.filter(pk=stop.pk).update(status="SUCCEEDED")
    elif reason == "other_error":
        reboot.error_code = "CLOUD_OPERATION_PENDING"
    elif reason == "wrong_provider":
        node.cloud_account.provider = "aliyun_swas"
        node.cloud_account.save(update_fields=["provider"])
    elif reason == "disabled_account":
        node.cloud_account.enabled = False
        node.cloud_account.save(update_fields=["enabled"])
    elif reason == "wrong_region":
        reboot.params["region"] = "us-west-2"
    elif reason == "wrong_account":
        reboot.params["account_id"] = str(uuid4())
    elif reason == "wrong_version":
        reboot.cloud_credential_version = None
    elif reason == "wrong_resource":
        node.resources.update(ownership_tags={})
    elif reason == "new_generation":
        ManagedNode.objects.filter(pk=node.pk).update(
            desired_generation=node.applied_generation + 1
        )
    elif reason == "no_write":
        reboot.steps.filter(name="cloud.reboot").delete()
    elif reason == "unconfirmed":
        reboot.steps.filter(name="cloud.reboot.read_after_write").update(status="UNCONFIRMED")
    elif reason == "wrong_receipt":
        step = reboot.steps.get(name="cloud.reboot")
        step.evidence["provider_operation_id"] = "different-operation"
        step.save(update_fields=["evidence"])
    elif reason == "stale_receipt":
        step = reboot.steps.get(name="cloud.reboot")
        step.evidence["provider_operation_ids_before_write"] = [
            step.evidence["provider_operation_id"]
        ]
        step.save(update_fields=["evidence"])
    elif reason == "missing_probe":
        monkeypatch.setattr("apps.nodes.probes.configured_health_probe", lambda: None)
    elif reason == "maintenance":
        from apps.subscriptions.models import SecurityState

        SecurityState.objects.update(mode="MAINTENANCE")
    reboot.save(update_fields=["params", "error_code", "cloud_credential_version"])
    assert schedule_node_status_refreshes()["skipped"] == 1
    reboot.refresh_from_db()
    assert reboot.status == "NEEDS_RECONCILIATION"
    assert not reboot.outbox_events.filter(delivered_at__isnull=True).exists()
    assert provider.action_calls == ["reboot"]


def _failed_start(pool, admin, monkeypatch, *, daily):
    node, other, subscription = pool
    lifecycle, provider = health.runtime(node, lambda _: {})
    monkeypatch.setattr("apps.nodes.probes.configured_health_probe", lambda: lambda _: health.OK)
    NodeStatusSyncSetting.objects.create(enabled=True, interval_minutes=5)
    if daily:
        NodeAutomationSetting.objects.create(daily_restart_enabled=True, daily_restart_time="00:00")
        stop = Operation.objects.get(pk=schedule_daily_node_restart()["operation_id"])
    else:
        stop = make_node_action(admin, node, "stop")
    lifecycle.dispatch("stop", node.pk, operation_id=stop.pk)
    node.refresh_from_db()
    assert node.raw_cloud_state == "stopped"
    provider.addresses_after_lifecycle_write = (
        Address("192.0.2.77", 4, "dynamic", node.external_id),
    )
    if daily:
        start = Operation.objects.get(pk=schedule_daily_node_restart()["operation_id"])
    else:
        start = make_node_action(admin, node, "start")
    start.outbox_events.update(delivered_at=timezone.now())
    lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    start.refresh_from_db()
    node.refresh_from_db()
    assert node.raw_cloud_state == "running"
    assert start.status == "NEEDS_RECONCILIATION"
    assert start.error_code == "NODE_HEALTH_PROBE_FAILED"
    assert _published_nodes(subscription) == {str(other.pk)}
    return stop, start, lifecycle, provider


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["manual", "daily", "legacy_daily"])
def test_scheduler_rechecks_start_without_a_second_cloud_write(
    pool, admin, monkeypatch, mode,
):
    node, other, subscription = pool
    _, start, lifecycle, provider = _failed_start(pool, admin, monkeypatch, daily=mode != "manual")
    if mode == "legacy_daily":
        # 旧版仅在操作结果内记录开机健康证据。
        read = start.steps.get(name="cloud.start.read_after_write")
        for key in ("health_probe_status", "health_state", "health_probe"):
            read.evidence.pop(key, None)
        read.save(update_fields=["evidence"])
    due = timezone.now() + timedelta(minutes=5)
    monkeypatch.setattr(timezone, "now", lambda: due)
    assert schedule_node_status_refreshes()["scheduled"] == 2
    assert Operation.objects.get(kind="node.refresh").target_id == other.pk
    start.refresh_from_db()
    assert start.status == "RETRY_PENDING"
    lifecycle.health_probe = lambda _: health.OK
    lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    start.refresh_from_db()
    node.refresh_from_db()
    assert start.status == "SUCCEEDED"
    assert node.health_state == "HEALTHY"
    assert node.addresses[0]["value"] == "192.0.2.77"
    assert _published_nodes(subscription) == {str(node.pk), str(other.pk)}
    assert provider.action_calls == ["stop", "start"]


@pytest.mark.django_db
def test_confirmed_manual_start_is_not_retried_after_service_removal(pool, admin, monkeypatch):
    node, _, _ = pool
    _, start, _, provider = _failed_start(pool, admin, monkeypatch, daily=False)
    node.protocols.update(enabled=False)
    due = timezone.now() + timedelta(minutes=5)
    monkeypatch.setattr(timezone, "now", lambda: due)
    assert schedule_node_status_refreshes()["skipped"] == 1
    start.refresh_from_db()
    assert start.status == "NEEDS_RECONCILIATION"
    assert provider.action_calls == ["stop", "start"]


@pytest.mark.django_db
@pytest.mark.parametrize("reason", ["snapshot", "malformed", "old_ip", "write", "cycle", "read"])
def test_running_daily_start_retry_requires_same_cycle_and_receipt(
    pool, admin, monkeypatch, reason,
):
    node, _, _ = pool
    stop, start, lifecycle, provider = _failed_start(pool, admin, monkeypatch, daily=True)
    if reason == "snapshot":
        stop.steps.filter(name="cloud.stop.automation_preflight").update(status="UNCONFIRMED")
    elif reason in {"old_ip", "malformed"}:
        saved = stop.steps.get(name="cloud.stop.automation_preflight")
        saved.evidence["previous_ipv4"] = ["192.0.2.77" if reason == "old_ip" else "bad-address"]
        saved.save(update_fields=["evidence"])
    elif reason == "write":
        start.steps.filter(name="cloud.start").update(status="UNKNOWN")
    elif reason == "cycle":
        start.params["automation"]["policy_version"] += 1
        start.save(update_fields=["params"])
    elif reason == "read":
        start.steps.filter(name="cloud.start.read_after_write").update(status="UNCONFIRMED")

    due = timezone.now() + timedelta(minutes=5)
    monkeypatch.setattr(timezone, "now", lambda: due)
    assert schedule_node_status_refreshes()["skipped"] == 1
    OperationService.retry(start.pk, admin=admin)
    lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    start.refresh_from_db()
    assert start.status == "FAILED"
    assert provider.action_calls == ["stop", "start"]
