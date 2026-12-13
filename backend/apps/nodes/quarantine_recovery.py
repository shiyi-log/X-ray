from datetime import timedelta
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.services import AuditService
from apps.operations.models import Operation

from .models import ManagedNode


def _deleted_nodes():
    # 仅认可 release_quota 在确认云端不存在后写入的完整终态。
    return ManagedNode.objects.filter(
        desired_state="DELETED", provisioning_state="DELETED", consumes_quota=False,
    )


def _expired():
    now = timezone.now()
    return Q(
        status="RUNNING",
        lease_expires_at__lt=now - timedelta(minutes=5),
        updated_at__lt=now - timedelta(minutes=10),
    )


def _quarantines():
    return Operation.objects.filter(kind="node.quarantine", target_type="node")


def recover_expired_for_deleted_nodes() -> int:
    # 先限制目标再分批，每条独立提交，避免长时间占用任务和节点锁。
    candidates = (
        _quarantines()
        .filter(_expired(), target_id__in=_deleted_nodes().values("pk"))
        .order_by("updated_at", "pk")
        .values_list("pk", flat=True)[:100]
    )
    return sum(cancel_deleted_quarantine(pk) for pk in candidates)


@transaction.atomic
def cancel_deleted_quarantine(operation_id: UUID, *, delivery: bool = False) -> bool:
    eligible = _expired()
    if delivery:
        # 只有实际投递时才处理尚未领取的任务，定时对账不触碰排队任务。
        eligible |= Q(status__in=["PENDING", "RETRY_PENDING"], lease_expires_at=None, lease_owner="")
    # 投递消息已出队，必须等锁并复查。只有周期对账可以留给下轮补偿。
    operation = (
        _quarantines()
        .select_for_update(skip_locked=not delivery)
        .filter(eligible, pk=operation_id)
        .first()
    )
    if operation is None:
        return False
    # 与隔离完成路径保持一致，先锁操作，再锁节点并复核删除状态。
    targets = _deleted_nodes().select_for_update(skip_locked=not delivery)
    if not targets.filter(pk=operation.target_id).exists():
        return False

    operation.status = "CANCELLED"
    operation.can_cancel = False
    operation.lease_fence += 1
    operation.lease_owner = ""
    operation.lease_expires_at = None
    operation.error_code = "QUARANTINE_TARGET_DELETED"
    operation.result = {**operation.result, "isolation_confirmed": False}
    operation.save(update_fields=[
        "status", "can_cancel", "lease_fence", "lease_owner", "lease_expires_at",
        "error_code", "result", "updated_at",
    ])
    AuditService.append(
        action="operation.cancel.node.quarantine",
        target_type="node",
        target_id=operation.target_id,
        result=operation.status,
        metadata={"operation_id": str(operation.pk), "reason": operation.error_code},
    )
    return True
