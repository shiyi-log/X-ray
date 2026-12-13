"""创建任务的预留、写入前检查与旧任务兼容。"""

from django.db.models import Exists, OuterRef, Q

from apps.cloud_accounts.models import CloudAccount
from apps.identity.models import NodeAutomationSetting
from apps.operations.claims import assert_current
from apps.operations.models import Operation, OperationStep
from common.errors import DomainError

from .creation_templates import resolve_creation_template
from .models import ManagedNode, NodePool
from .quota import release_quota


def untouched_reservation(node, operation):
    return (
        operation.target_type == "node"
        and node.pk == operation.target_id
        and node.operation_key == operation.idempotency_key
        and node.provisioning_state == "RESERVED"
        and node.desired_state == "PRESENT"
        and node.consumes_quota
        and not node.external_id
        and not node.resources.filter(kind="instance").exists()
    )


def cancel_unclaimed_creation(operation):
    """调用方已锁定操作，领取和取消只能有一个成功。"""
    node = ManagedNode.objects.select_for_update().get(pk=operation.target_id)
    if (
        operation.status != "PENDING"
        or operation.lease_fence
        or operation.lease_owner
        or operation.lease_expires_at
        or operation.steps.exists()
        or not untouched_reservation(node, operation)
    ):
        raise DomainError(
            "OPERATION_NOT_CANCELLABLE", "创建任务已经执行或需要核对云端状态", status_code=409
        )
    release_quota(node.pk, cloud_absence_confirmed=True)


def _within_quota(node, quota):
    # 已有实例、已进入写入阶段和待对账的资源优先占额。其余预留按提交顺序分配。
    steps = OperationStep.objects.filter(operation_id=OuterRef("pk"))
    pending_writes = (
        Operation.objects.filter(kind="node.create", target_type="node")
        .alias(
            checked=Exists(steps.filter(name="cloud.create.lookup", status="STARTED")),
            advanced=Exists(steps.exclude(name="cloud.create.lookup")),
        )
        .filter(Q(advanced=True) | Q(lease_fence__gt=0, checked=False))
        .values("target_id")
    )
    earlier = Q(created_at__lt=node.created_at) | Q(created_at=node.created_at, pk__lt=node.pk)
    reserved = Q(provisioning_state="RESERVED", external_id="") & ~Q(pk__in=pending_writes)
    ahead = (
        ManagedNode.objects.filter(pool_id=node.pool_id, region=node.region, consumes_quota=True)
        .exclude(pk=node.pk)
        .filter(~reserved | earlier)
    )
    return ahead.count() < quota


def creation_blocker(node, operation, claim):
    """在写入意图所在的事务中按调度器的顺序加锁，锁内不访问云服务。"""
    automation = operation.params.get("automation")
    setting = None
    if automation is not None:
        setting = NodeAutomationSetting.objects.select_for_update().filter(singleton_key=1).first()
    pool = NodePool.objects.select_for_update().get(pk=node.pool_id)
    allocation = pool.region_allocations.select_for_update().filter(region=node.region).first()
    account = CloudAccount.objects.select_for_update().get(pk=node.cloud_account_id)
    locked = ManagedNode.objects.select_for_update().get(pk=node.pk)
    Operation.objects.select_for_update().get(pk=operation.pk)
    assert_current(claim)
    if (
        not untouched_reservation(locked, operation)
        or locked.security_state != "OPEN"
        or locked.cloud_credential_version_id != operation.cloud_credential_version_id
        or locked.cloud_account_id != node.cloud_account_id
        or locked.pool_id != node.pool_id
        or locked.region != node.region
        or locked.plan_id != node.plan_id
        or locked.image_id != node.image_id
        or locked.deterministic_name != node.deterministic_name
    ):
        raise DomainError("NODE_TARGET_CHANGED", "创建目标已变化，需要对账", status_code=409)
    if not pool.allow_create:
        return "POOL_CREATION_DISABLED"
    if not account.enabled or not account.external_account_id:
        return "CLOUD_ACCOUNT_DISABLED"
    if (
        account.credential_version != node.cloud_credential_version.version
        or not node.cloud_credential_version.identity_verified_at
    ):
        return "CLOUD_CREDENTIAL_VERSION_CONFLICT"
    if not allocation or not _within_quota(node, allocation.quota):
        return "POOL_QUOTA_EXCEEDED"
    # 老版本没有来源标记。仅明确标记的自动任务受调度开关与模板约束。
    if automation is not None:
        if (
            not isinstance(automation, dict)
            or automation.get("kind") not in {"pool_sync", "pool_fill"}
            or not setting
            or not setting.pool_sync_enabled
        ):
            return "AUTOMATION_POLICY_STALE"
        # 配额按实际地区校验，模板只比较已预留的云账号、套餐和镜像。
        template, _ = resolve_creation_template(setting.pool_sync_creation_templates)
        if template != {
            "cloud_account_id": str(account.pk),
            "plan_id": node.plan_id,
            "image_id": node.image_id,
        }:
            return "AUTOMATION_TEMPLATE_CHANGED"
    return ""
