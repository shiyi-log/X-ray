"""仅对账有明确套餐缺失证据的单笔自动创建失败，不重放云端写入。"""

from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import transaction
from django.utils import timezone

from apps.audit.services import AuditService
from apps.identity.models import NodeAutomationSetting
from apps.operations.models import Operation
from common.errors import DomainError
from providers.base import ResourceRef
from providers.registry import build_read_provider

from .creation_templates import resolve_creation_template
from .lifecycle import NodeLifecycle
from .models import ManagedNode
from .quota import release_quota
from .regional_plans import resolve_automatic_plan

_RELEASED = "BUNDLE_UNAVAILABLE_NO_INSTANCE"
_FAILURE = "CLOUD_PROVIDER_ERROR"


def _require(condition, code="BUNDLE_RECONCILIATION_INELIGIBLE"):
    if not condition:
        raise DomainError(code, "自动创建预留未满足安全释放条件")


def _validate(op, node, setting, replacement_plan_id):
    params = op.params
    _require(isinstance(params, dict))
    automation = params.get("automation")
    account = node.cloud_account
    version = node.cloud_credential_version
    _require(
        op.status == "NEEDS_RECONCILIATION" and op.current_step == "cloud.create.intent"
        and op.error_code == _FAILURE and not op.lease_owner and op.lease_expires_at is None
        and not op.can_cancel and not op.result and not op.error_details
        and not op.outbox_events.filter(delivered_at__isnull=True).exists()
        and isinstance(automation, dict) and automation.get("kind") in ("pool_sync", "pool_fill")
    )
    # 按 reserve_node 的命名规则校验原目标，防止对错误名称查询后误释放。
    _require(
        node.pk == uuid5(NAMESPACE_URL, f"xray-node:{node.pool_id}:{op.idempotency_key}")
        and node.deterministic_name == f"xray-{str(node.pool_id)[:8]}-{str(node.pk)[:8]}"
        and op.idempotency_key == node.operation_key
        and op.cloud_credential_version_id == version.pk
        and version.account_id == account.pk and version.version == account.credential_version
        and version.identity_verified_at and account.enabled and account.external_account_id
        and account.provider == "aws_lightsail",
        "BUNDLE_TARGET_CHANGED",
    )
    others = Operation.objects.filter(target_type="node", target_id=node.pk).exclude(pk=op.pk)
    _require(
        node.consumes_quota and node.desired_state == "PRESENT" and node.security_state == "OPEN"
        and node.provisioning_state == "RECONCILIATION" and node.observation_error == _FAILURE
        and not node.external_id and not node.addresses and not node.raw_cloud_state
        and not node.resources.exists() and not others.exists(),
        "BUNDLE_RESERVATION_CHANGED",
    )
    template, _ = resolve_creation_template(setting.pool_sync_creation_templates)
    _require(
        params.get("pool_id") == str(node.pool_id) and params.get("region") == node.region
        and params.get("account_id") == str(account.pk) and params.get("plan_id") == node.plan_id
        and params.get("image_id") == node.image_id
        and template == {
            "cloud_account_id": str(account.pk),
            "plan_id": node.plan_id if replacement_plan_id is None else replacement_plan_id,
            "image_id": node.image_id,
        },
        "BUNDLE_TEMPLATE_CHANGED",
    )
    # 只接受首次写入明确失败的原记录。超时、已接收、已重试等历史一律留待人工核对。
    steps = list(op.steps.order_by("pk"))
    _require(
        [(s.name, s.status, s.attempt) for s in steps] == [
            ("cloud.create.lookup", "STARTED", 1),
            ("cloud.create.intent", "STARTED", 1),
            ("cloud.create.intent", "FAILED", 2),
        ]
        and steps[-1].evidence == {"error_code": _FAILURE}
        and all(s.phase == "cloud" and not s.external_request_id and not s.result for s in steps),
        "BUNDLE_WRITE_AMBIGUOUS",
    )
    failed_at = steps[-1].finished_at
    _require(
        failed_at and failed_at <= timezone.now() - timedelta(minutes=15),
        "BUNDLE_RECONCILIATION_TOO_EARLY",
    )
    return (
        op.lease_fence, op.updated_at, node.updated_at, node.deterministic_name, failed_at,
        node.region, node.plan_id, node.image_id, node.pool_id, version.pk, setting.policy_version,
        NodeLifecycle._account_ref(node),
    )


def _regional_price(plans, plan_id):
    matches = [p for p in plans if p.id == plan_id]
    _require(len(matches) == 1, "BUNDLE_REPLACEMENT_UNCONFIRMED")
    plan = matches[0]
    _require(
        plan.currency == "USD" and plan.price is not None
        and plan.price.is_finite() and plan.price > 0,
        "BUNDLE_PRICE_UNCONFIRMED",
    )
    return plan.price


def _confirm_absence(node, replacement_plan_id):
    account = NodeLifecycle._account_ref(node)
    reader = build_read_provider(
        account.id, node.region, credential_version=account.credential_version,
    )
    identity = reader.validate_credentials()
    _require(
        identity.provider == account.provider
        and identity.external_account_id == account.external_account_id,
        "CLOUD_IDENTITY_MISMATCH",
    )
    plans = reader.list_plans(node.region)
    _require(
        plans and all(p.region == node.region and p.id and p.id != node.plan_id for p in plans),
        "BUNDLE_ABSENCE_UNCONFIRMED",
    )
    original = resolve_automatic_plan(node, reader)
    _require(
        original and any(p.id == original for p in plans), "BUNDLE_REPLACEMENT_UNCONFIRMED"
    )
    evidence = {}
    if replacement_plan_id is not None:
        # 复用同一份目标地区价目表比较两套模板，保留原任务与预留中的历史编号。
        replacement = resolve_automatic_plan(node, reader, template_plan_id=replacement_plan_id)
        _require(
            _regional_price(plans, replacement) <= _regional_price(plans, original),
            "BUNDLE_REPLACEMENT_PRICE_INCREASE",
        )
        evidence = {
            "replacement_plan_id": replacement_plan_id,
            "resolved_plan_id": replacement,
        }
    # 按请求匹配会漏掉失去标签的同名实例，因此须核对完整分页清单和按名称查询两份证据。
    for instance in reader.list_instances(node.region):
        _require(
            instance.ref.account == account and instance.ref.region == node.region
            and instance.name != node.deterministic_name
            and instance.ref.resource_id != node.deterministic_name
            and instance.tags.get("xray-node") != str(node.pk)
            and instance.tags.get("xray-operation") != str(node.operation_key),
            "BUNDLE_INSTANCE_CONFLICT",
        )
    try:
        reader.get_instance(ResourceRef(account, node.region, node.deterministic_name))
    except DomainError as exc:
        if (
            exc.code == "RESOURCE_NOT_FOUND"
            and exc.details.get("provider") == "aws_lightsail"
            and exc.details.get("provider_code") == "NotFoundException"
        ):
            return evidence
    raise DomainError("BUNDLE_INSTANCE_UNCONFIRMED", "实例缺失证据不足")


def reconcile_failed_bundle(
    operation_id: UUID, *, apply: bool = False, replacement_plan_id: str | None = None,
) -> str:
    operations = Operation.objects.filter(pk=operation_id, kind="node.create", target_type="node")
    op = operations.first()
    _require(op, "OPERATION_NOT_FOUND")
    if op.status == "FAILED" and op.error_code == _RELEASED:
        return "ALREADY_RELEASED"
    settings = NodeAutomationSetting.objects.filter(singleton_key=1)
    nodes = ManagedNode.objects.select_related("cloud_account", "cloud_credential_version").filter(
        pk=op.target_id,
    )
    setting, node = settings.first(), nodes.first()
    _require(setting and node)
    snapshot = _validate(op, node, setting, replacement_plan_id)
    # 所有云端读取在数据库事务外完成。异常信息只暴露稳定错误码。
    try:
        evidence = _confirm_absence(node, replacement_plan_id)
    except DomainError:
        raise
    except Exception:
        raise DomainError("BUNDLE_READ_FAILED", "云端核对失败") from None
    if not apply:
        return "DRY_RUN"
    with transaction.atomic():
        # 先与自动调度互斥，再按认领实例路径的顺序锁定任务和节点。
        setting = settings.select_for_update().first()
        op = operations.select_for_update().first()
        node = nodes.select_for_update().first()
        _require(setting and node and op and node.pk == op.target_id)
        _require(
            snapshot == _validate(op, node, setting, replacement_plan_id),
            "BUNDLE_RECONCILIATION_CHANGED",
        )
        release_quota(node.pk, cloud_absence_confirmed=True)
        op.status = "FAILED"
        op.error_code = _RELEASED
        op.current_step = "cloud.reconcile"
        op.lease_fence += 1
        op.result = {"cloud_absence_confirmed": True, "quota_released": True, **evidence}
        op.save(update_fields=[
            "status", "error_code", "current_step", "lease_fence", "result", "updated_at",
        ])
        NodeLifecycle._record_step(op, name=op.current_step, status="SUCCEEDED", evidence=op.result)
        AuditService.append(
            action="operation.reconcile.node.create", target_type="node", target_id=node.pk,
            result=op.status,
            metadata={"operation_id": str(op.pk), "reason": _RELEASED, **op.result},
        )
    return "RELEASED"
