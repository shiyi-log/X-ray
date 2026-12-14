from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from django.utils import timezone

from apps.nodes import reboot_recovery
from apps.nodes.lifecycle import NodeLifecycle
from apps.operations.models import Operation
from apps.operations.services import OperationService
from common.errors import DomainError

from .test_node_automation import _ready_node, _rebootable_node
from .test_node_lifecycle import make_node_action

pytestmark = pytest.mark.django_db
PENDING = "CLOUD_ADDRESS_PROPAGATION_PENDING"


def _pending(prepared_node, admin, monkeypatch, phase, error):
    node = _ready_node(prepared_node[0])
    _rebootable_node(node)
    # 状态或新地址未稳定时，数据库保留旧快照，云端成功信息只在步骤回执中。
    node.raw_cloud_state = "stopped" if phase == "start" else "running"
    node.health_state = "UNKNOWN"
    node.observation_error = error
    node.save(update_fields=["raw_cloud_state", "health_state", "observation_error"])
    automation = {
        "kind": "google_recovery", "phase": phase, "policy_version": 1,
        "cycle_id": str(uuid4()),
    }
    if phase == "start":
        automation["stop_operation_id"] = str(uuid4())
    operation = OperationService.submit(
        kind=f"node.{phase}", target_id=node.pk, key=uuid4(), preview_id=None, admin=admin,
        cloud_credential_version=node.cloud_credential_version,
        params={
            "account_id": str(node.cloud_account_id), "region": node.region,
            "automation": automation,
        },
    )
    operation.outbox_events.update(delivered_at=timezone.now())
    write = NodeLifecycle._record_step(
        operation, name=f"cloud.{phase}", status="ACCEPTED",
        evidence={"provider_operation_id": f"{phase}-1", "provider_operation_ids_before_write": []},
    )
    read = NodeLifecycle._record_step(
        operation, name=f"cloud.{phase}.read_after_write", status="OPERATION_UNCONFIRMED",
        evidence={
            "provider_operation_id": f"{phase}-1", "provider_operation_status": "SUCCEEDED",
            "error_code": error,
        },
    )
    operation.status = "NEEDS_RECONCILIATION"
    operation.error_code = error
    operation.save(update_fields=["status", "error_code", "updated_at"])
    monkeypatch.setattr("apps.nodes.probes.configured_health_probe", lambda: lambda _: None)
    # 周期和停机快照的绑定由自动化校验器及完整流程测试覆盖。
    validate = Mock(return_value=("192.0.2.10",))
    monkeypatch.setattr("apps.nodes.automation.validate_automated_restart", validate)
    return node, operation, write, read, validate


@pytest.fixture
def pending(prepared_node, admin, monkeypatch):
    return _pending(prepared_node, admin, monkeypatch, "start", PENDING)


@pytest.mark.parametrize("error", ["CLOUD_STATE_UNEXPECTED", "CLOUD_READ_AFTER_WRITE_UNCONFIRMED"])
def test_retry_only_requeues_original_google_stop(prepared_node, admin, monkeypatch, error):
    node, operation, _, _, validate = _pending(prepared_node, admin, monkeypatch, "stop", error)
    due = timezone.now() + timedelta(minutes=5)
    assert reboot_recovery.retry_confirmed_health_check(node, admin=admin, now=due)
    validate.assert_called_once_with(operation, node, 1)
    operation.refresh_from_db()
    assert (operation.status, operation.error_code) == ("RETRY_PENDING", "")
    assert reboot_recovery.confirmed_stop_pending(node, operation)
    assert not reboot_recovery.retry_confirmed_health_check(node, admin=admin, now=due)
    assert operation.outbox_events.filter(delivered_at__isnull=True).count() == 1
    assert Operation.objects.get(kind="node.stop") == operation
    assert operation.steps.filter(name="cloud.stop").count() == 1
    assert not Operation.objects.filter(kind="node.start").exists()


@pytest.mark.parametrize("reason", [
    "manual", "daily", "wrong_phase", "unconfirmed", "wrong_receipt", "duplicate", "stale_read",
    "different_error", "health_error", "changed_target", "busy",
])
def test_stop_requires_matching_confirmed_recovery(prepared_node, admin, monkeypatch, reason):
    node, operation, write, read, _ = _pending(
        prepared_node, admin, monkeypatch, "stop", "CLOUD_STATE_UNEXPECTED",
    )
    if reason == "manual":
        del operation.params["automation"]
    elif reason == "daily":
        operation.params["automation"]["kind"] = "daily_restart"
    elif reason == "wrong_phase":
        operation.params["automation"]["phase"] = "start"
    elif reason == "unconfirmed":
        read.evidence["provider_operation_status"] = "IN_PROGRESS"
    elif reason == "wrong_receipt":
        read.evidence["provider_operation_id"] = "stop-2"
    elif reason == "duplicate":
        NodeLifecycle._record_step(
            operation, name=write.name, status=write.status, evidence=write.evidence,
        )
    elif reason == "stale_read":
        NodeLifecycle._record_step(operation, name=read.name, status="FAILED")
    elif reason == "different_error":
        read.evidence["error_code"] = "CLOUD_READ_AFTER_WRITE_UNCONFIRMED"
    elif reason == "health_error":
        operation.error_code = "NODE_HEALTH_PROBE_FAILED"
    elif reason == "changed_target":
        node.resources.update(ownership_tags={})
    elif reason == "busy":
        make_node_action(admin, node, "refresh")
    operation.save(update_fields=["params", "error_code"])
    read.save(update_fields=["evidence"])
    assert not reboot_recovery.confirmed_stop_pending(node, operation)
    due = timezone.now() + timedelta(minutes=5)
    assert not reboot_recovery.retry_confirmed_health_check(node, admin=admin, now=due)
    assert not operation.outbox_events.filter(delivered_at__isnull=True).exists()


@pytest.mark.parametrize("state", ["stopped", "running"])
def test_retry_only_requeues_original_google_start(pending, admin, state):
    node, operation, _, _, validate = pending
    node.raw_cloud_state = state
    due = timezone.now() + timedelta(minutes=5)
    assert not reboot_recovery.retry_confirmed_health_check(node, admin=admin, now=timezone.now())
    assert reboot_recovery.retry_confirmed_health_check(node, admin=admin, now=due)
    validate.assert_called_once_with(operation, node, 1)
    operation.refresh_from_db()
    assert (operation.status, operation.error_code) == ("RETRY_PENDING", "")
    assert reboot_recovery.confirmed_address_pending(node, operation)
    assert not reboot_recovery.retry_confirmed_health_check(node, admin=admin, now=due)
    assert operation.outbox_events.filter(delivered_at__isnull=True).count() == 1
    assert Operation.objects.get(kind="node.start") == operation
    assert operation.steps.filter(name="cloud.start").count() == 1


@pytest.mark.parametrize("reason", [
    "daily", "manual", "stop", "cycle", "policy", "busy", "superseded", "unowned", "new_config",
    "observation", "duplicate", "not_accepted", "stale_id", "wrong_id", "unfinished", "new_read",
    "unconfirmed", "wrong_error", "changed_target", "different_version", "policy_rejected",
    "not_running", "already_stable", "other_error",
])
def test_unverified_or_superseded_google_start_is_never_requeued(pending, admin, reason):
    node, operation, write, read, validate = pending
    automation = operation.params["automation"]
    if reason == "daily":
        automation["kind"] = "daily_restart"
    elif reason == "manual":
        del operation.params["automation"]
    elif reason == "stop":
        automation["phase"] = "stop"
    elif reason == "cycle":
        automation["cycle_id"] = "invalid"
    elif reason == "policy":
        automation["policy_version"] = True
    elif reason == "busy":
        make_node_action(admin, node, "refresh")
    elif reason == "superseded":
        other = make_node_action(admin, node, "stop")
        Operation.objects.filter(pk=other.pk).update(status="SUCCEEDED")
    elif reason == "unowned":
        node.resources.update(ownership_tags={})
    elif reason == "new_config":
        node.desired_generation += 1
    elif reason == "observation":
        node.observation_error = "CLOUD_STATE_UNEXPECTED"
    elif reason == "duplicate":
        NodeLifecycle._record_step(
            operation, name=write.name, status=write.status, evidence=write.evidence,
        )
    elif reason == "not_accepted":
        write.status = "UNKNOWN"
    elif reason == "stale_id":
        write.evidence["provider_operation_ids_before_write"] = ["start-1"]
    elif reason == "wrong_id":
        read.evidence["provider_operation_id"] = "start-2"
    elif reason == "unfinished":
        read.finished_at = None
    elif reason == "new_read":
        NodeLifecycle._record_step(operation, name=read.name, status="FAILED")
    elif reason == "unconfirmed":
        read.evidence["provider_operation_status"] = "IN_PROGRESS"
    elif reason == "wrong_error":
        read.evidence["error_code"] = "CLOUD_IPV4_READBACK_UNAVAILABLE"
    elif reason == "not_running":
        read.evidence["state"] = "stopped"
    elif reason == "already_stable":
        read.evidence["address_stabilized"] = True
    elif reason == "other_error":
        operation.error_code = "CLOUD_OPERATION_PENDING"
    elif reason == "changed_target":
        operation.params["account_id"] = str(uuid4())
    elif reason == "different_version":
        operation.cloud_credential_version = None
    elif reason == "policy_rejected":
        validate.side_effect = DomainError("AUTOMATION_POLICY_STALE", "周期不匹配")
    operation.save(update_fields=["params", "cloud_credential_version", "error_code"])
    write.save(update_fields=["status", "evidence"])
    read.save(update_fields=["evidence", "finished_at"])
    if reason != "policy_rejected":
        assert not reboot_recovery.confirmed_address_pending(node, operation)
    due = timezone.now() + timedelta(minutes=5)
    assert not reboot_recovery.retry_confirmed_health_check(node, admin=admin, now=due)
    operation.refresh_from_db()
    assert operation.status == "NEEDS_RECONCILIATION"
    assert not operation.outbox_events.filter(delivered_at__isnull=True).exists()
