from __future__ import annotations

from celery import shared_task
from django.db.models import F
from django.utils import timezone


@shared_task(acks_late=True)
def execute_operation(operation_id: str, schema_version: int = 1):
    if schema_version != 1:
        raise ValueError("unsupported operation schema version")
    from .handlers import handle_operation

    return handle_operation(operation_id)


@shared_task
def recover_expired_creates():
    """只收回已过期的创建租约，由操作中心重试并核对实际结果。"""
    from .models import Operation

    now = timezone.now()
    return Operation.objects.filter(
        kind="node.create",
        status__in=["RUNNING", "CANCELLING"],
        lease_expires_at__lte=now,
    ).update(
        status="NEEDS_RECONCILIATION",
        lease_fence=F("lease_fence") + 1,
        lease_owner="",
        lease_expires_at=None,
        can_cancel=False,
        error_code="CREATE_LEASE_EXPIRED",
        updated_at=now,
    )


@shared_task
def recover_deleted_quarantines():
    """收回目标已删除的过期隔离任务，不调用云端。"""
    from apps.nodes.quarantine_recovery import recover_expired_for_deleted_nodes

    return recover_expired_for_deleted_nodes()
