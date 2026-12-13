from datetime import timedelta
from uuid import uuid4

import pytest
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.nodes.lifecycle import NodeLifecycle
from apps.nodes.quota import release_quota
from apps.operations.claims import assert_current, claim_operation
from apps.operations.handlers import handle_operation
from apps.operations.models import Operation
from apps.operations.services import OperationService
from common.errors import DomainError

pytestmark = pytest.mark.django_db


def _submit(node, admin):
    return OperationService.submit(
        kind="node.quarantine",
        target_id=node.pk,
        params={"region": node.region, "account_id": str(node.cloud_account_id)},
        key=uuid4(),
        preview_id=None,
        admin=admin,
        cloud_credential_version=node.cloud_credential_version,
    )


@pytest.fixture
def expired(admin, prepared_node):
    node, _ = prepared_node
    node.external_id = "historical-instance"
    node.security_state = "ISOLATION_UNCONFIRMED"
    node.save(update_fields=["external_id", "security_state"])
    operation = _submit(node, admin)
    claim = claim_operation(operation.pk, worker_id="old-worker")
    ago = timezone.now() - timedelta(hours=1)
    Operation.objects.filter(pk=operation.pk).update(
        lease_expires_at=ago, updated_at=ago, result={"evidence": {"previous": True}},
    )
    node = release_quota(node.pk, cloud_absence_confirmed=True)
    operation.refresh_from_db()
    return node, operation, claim


def test_scheduled_recovery_keeps_evidence_and_fences_late_delivery(expired, settings):
    from apps.operations.tasks import recover_deleted_quarantines

    node, operation, claim = expired
    assert any(s["task"] == recover_deleted_quarantines.name
               for s in settings.CELERY_BEAT_SCHEDULE.values())
    previous_audits = AuditEvent.objects.count()
    previous_events = operation.outbox_events.count()
    assert recover_deleted_quarantines() == 1
    assert recover_deleted_quarantines() == 0
    operation.refresh_from_db()
    assert operation.status == "CANCELLED"
    assert operation.error_code == "QUARANTINE_TARGET_DELETED"
    assert not operation.can_cancel
    assert operation.lease_fence == claim.fence + 1
    assert not operation.lease_owner and operation.lease_expires_at is None
    assert operation.result["evidence"] == {"previous": True}
    assert operation.result["isolation_confirmed"] is False
    assert operation.outbox_events.count() == previous_events
    assert AuditEvent.objects.count() == previous_audits + 1
    audit = AuditEvent.objects.get(action="operation.cancel.node.quarantine")
    assert audit.actor_id is None and audit.target_id == str(node.pk)
    assert audit.result == "CANCELLED"
    assert audit.metadata == {"operation_id": str(operation.pk), "reason": operation.error_code}
    assert handle_operation(str(operation.pk))["status"] == "CANCELLED"
    with pytest.raises(DomainError, match="fence"):
        assert_current(claim)
    node.refresh_from_db()
    assert node.security_state == "ISOLATION_UNCONFIRMED"
    assert not node.consumes_quota


@pytest.mark.parametrize("state", [
    {"desired_state": "PRESENT"}, {"provisioning_state": "READY"}, {"consumes_quota": True},
])
def test_incomplete_deletion_keeps_quarantine(expired, state):
    from apps.operations.tasks import recover_deleted_quarantines

    node, operation, _ = expired
    type(node).objects.filter(pk=node.pk).update(**state)
    assert recover_deleted_quarantines() == 0
    operation.refresh_from_db()
    assert operation.status == "RUNNING"


def test_only_stale_running_node_quarantines_are_eligible(expired):
    from apps.operations.tasks import recover_deleted_quarantines

    node, operation, _ = expired
    now = timezone.now()
    for change in (
        {"lease_expires_at": None},
        {"lease_expires_at": now + timedelta(minutes=2)},
        {"lease_expires_at": now - timedelta(minutes=1)},
        {"updated_at": now},
        {"target_id": uuid4()},
        {"target_type": "subscription"},
        {"kind": "node.refresh"},
        {"status": "PENDING"},
        {"status": "PARTIALLY_SUCCEEDED"},
        {"status": "SUCCEEDED"},
    ):
        row = Operation.objects.filter(pk=operation.pk)
        row.update(**change)
        assert recover_deleted_quarantines() == 0
        row.update(**{field: getattr(operation, field) for field in change})
    assert recover_deleted_quarantines() == 1


def test_failed_audit_rolls_back_operation(expired, monkeypatch):
    from apps.audit.services import AuditService
    from apps.operations.tasks import recover_deleted_quarantines

    _, operation, claim = expired

    def fail(**kwargs):
        raise RuntimeError("模拟审计写入失败")

    monkeypatch.setattr(AuditService, "append", fail)
    with pytest.raises(RuntimeError, match="模拟审计"):
        recover_deleted_quarantines()
    operation.refresh_from_db()
    assert operation.status == "RUNNING"
    assert operation.lease_fence == claim.fence and operation.lease_owner == claim.owner


def test_delivery_to_deleted_node_does_not_contact_provider(admin, expired):
    node, old, _ = expired
    queued = _submit(node, admin)
    lifecycle = NodeLifecycle(provider_factory=lambda *_: pytest.fail("已删除节点不得调用云端"))
    for operation in (old, queued):
        result = lifecycle.quarantine(node.pk, operation_id=operation.pk)
        assert not result.confirmed
        operation.refresh_from_db()
        assert operation.status == "CANCELLED"
    node.refresh_from_db()
    assert node.security_state == "ISOLATION_UNCONFIRMED"


def test_delivery_never_replaces_current_lease_of_deleted_node(expired):
    node, operation, claim = expired
    Operation.objects.filter(pk=operation.pk).update(
        lease_expires_at=timezone.now() + timedelta(minutes=5)
    )
    lifecycle = NodeLifecycle(provider_factory=lambda *_: pytest.fail("不得接管有效租约"))
    with pytest.raises(DomainError):
        lifecycle.quarantine(node.pk, operation_id=operation.pk)
    assert assert_current(claim).status == "RUNNING"


def test_late_result_does_not_change_deleted_node_security(admin, prepared_node, monkeypatch):
    from apps.nodes.execution_types import IsolationResult

    node, _ = prepared_node
    node.external_id = "instance-before-deletion"
    node.save(update_fields=["external_id"])
    prior_state = node.security_state
    operation = _submit(node, admin)
    lifecycle = NodeLifecycle()

    def delete_during_execution(*_args):
        release_quota(node.pk, cloud_absence_confirmed=True)
        return IsolationResult(False, {"error_code": "TARGET_GONE"})

    monkeypatch.setattr(lifecycle, "_check_isolation", delete_during_execution)
    lifecycle.quarantine(node.pk, operation_id=operation.pk)
    node.refresh_from_db()
    assert node.desired_state == "DELETED"
    assert node.security_state == prior_state


def test_recheck_after_selection_protects_replacement_worker(expired, monkeypatch):
    from apps.nodes import quarantine_recovery
    from apps.operations.tasks import recover_deleted_quarantines

    _, operation, _ = expired
    original = quarantine_recovery.cancel_deleted_quarantine

    def take_over(pk):
        claim_operation(pk, worker_id="replacement-worker")
        return original(pk)

    monkeypatch.setattr(quarantine_recovery, "cancel_deleted_quarantine", take_over)
    assert recover_deleted_quarantines() == 0
    operation.refresh_from_db()
    assert operation.status == "RUNNING" and operation.lease_owner == "replacement-worker"
    assert not AuditEvent.objects.filter(action="operation.cancel.node.quarantine").exists()


def test_actual_delivery_waits_for_locked_operation_and_node(admin, expired, monkeypatch):
    from django.db.models import QuerySet

    from apps.nodes.models import ManagedNode

    node, _, _ = expired
    queued = _submit(node, admin)
    locks = []
    original = QuerySet.select_for_update

    def track_lock(queryset, *args, **kwargs):
        if queryset.model in (Operation, ManagedNode):
            locks.append((queryset.model, kwargs.get("skip_locked", False)))
        return original(queryset, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "select_for_update", track_lock)
    assert handle_operation(str(queued.pk))["status"] == "CANCELLED"
    assert (Operation, False) in locks and (ManagedNode, False) in locks
    assert not any(skipped for _, skipped in locks)
