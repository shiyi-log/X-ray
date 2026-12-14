from datetime import timedelta
from uuid import UUID

from apps.operations.models import Operation
from apps.operations.services import OperationService
from apps.subscriptions.security_barrier import PublishingBlocked, SecurityBarrier
from common.errors import DomainError

from . import probes
from .models import ManagedNode, NodeConfigRevision

_STOP_PENDING = ("CLOUD_STATE_UNEXPECTED", "CLOUD_READ_AFTER_WRITE_UNCONFIRMED")
_START_PENDING = (
    *_STOP_PENDING, "CLOUD_ADDRESS_PROPAGATION_PENDING", "CLOUD_IPV4_READBACK_UNAVAILABLE",
)


def _unique_write(operation: Operation, step_name: str, provider_id: str) -> bool:
    """仅认领原操作唯一且不在写前清单中的成功受理回执。"""
    if not isinstance(provider_id, str) or not provider_id.strip():
        return False
    writes = list(operation.steps.filter(name=step_name)[:2])
    if len(writes) != 1 or writes[0].status != "ACCEPTED" or not writes[0].finished_at:
        return False
    write = writes[0].evidence
    if not isinstance(write, dict) or write.get("provider_operation_id") != provider_id:
        return False
    previous_ids = write.get("provider_operation_ids_before_write")
    return isinstance(previous_ids, list) and provider_id not in previous_ids


def _confirmed_receipt(operation: Operation, *, daily_start: bool) -> bool:
    step_name = {"node.reboot": "cloud.reboot", "node.start": "cloud.start"}.get(operation.kind)
    result = operation.result
    if not step_name or not isinstance(result, dict):
        return False
    provider_id = result.get("provider_operation_id")
    if (
        result.get("provider_operation_status") != "SUCCEEDED"
        or result.get("observed_state") != "running"
        or result.get("health_probe_status") != "FAILED"
        or result.get("health_state") != "UNHEALTHY"
    ):
        return False

    # 必须是原写操作的唯一回执，且最新读回已确认同一云操作成功。
    if not _unique_write(operation, step_name, provider_id):
        return False
    read = operation.steps.filter(name=f"{step_name}.read_after_write").order_by("-attempt").first()
    if read is None or read.status != "CONFIRMED" or not read.finished_at:
        return False
    evidence = read.evidence
    return (
        isinstance(evidence, dict)
        and evidence.get("provider_operation_id") == provider_id
        and evidence.get("provider_operation_status") == "SUCCEEDED"
        and evidence.get("state") == "running"
        and evidence.get("address_stabilized") is True
        and (
            evidence.get("health_probe_status") == "FAILED"
            # 旧版每日开机仅在操作结果中记录健康失败，不放宽云端回执要求。
            or (daily_start and "health_probe_status" not in evidence)
        )
    )


def _same_target(node: ManagedNode, operation: Operation) -> bool:
    from .automation import has_confirmed_instance_resource

    if (
        node.desired_state != "PRESENT"
        or node.provisioning_state != "READY"
        or node.security_state != "OPEN"
        or node.desired_generation != node.applied_generation
        or node.cloud_account.provider != "aws_lightsail"
        or not node.cloud_account.enabled
        or node.cloud_credential_version.account_id != node.cloud_account_id
        or operation.cloud_credential_version_id != node.cloud_credential_version_id
        or operation.target_type != "node"
        or operation.target_id != node.pk
        or not isinstance(operation.params, dict)
        or operation.params.get("region") != node.region
        or operation.params.get("account_id") != str(node.cloud_account_id)
        or not has_confirmed_instance_resource(node)
        or not NodeConfigRevision.objects.filter(
            node=node, generation=node.applied_generation, usable=True,
            created_at__lte=operation.created_at,
        ).exists()
    ):
        return False
    return not Operation.objects.filter(
        target_type="node", target_id=node.pk, created_at__gt=operation.created_at,
    ).exclude(kind="node.refresh").exists()


def confirmed_health_failure(node: ManagedNode, operation: Operation, *, daily_start=False) -> bool:
    """仅接受同一实例及配置上的 Lightsail 成功回执和服务探测失败。"""
    return (
        node.raw_cloud_state.casefold() == "running"
        and node.health_state == "UNHEALTHY"
        and not node.observation_error
        and _confirmed_receipt(operation, daily_start=daily_start)
        and _same_target(node, operation)
    )


def _confirmed_readback_pending(node: ManagedNode, operation: Operation, *, phase: str) -> bool:
    """原任务重试会清空错误码，须以当前实例的观测错误和最新云端读回步骤为准。"""
    if (
        operation.kind != f"node.{phase}"
        or operation.status not in {"NEEDS_RECONCILIATION", "RETRY_PENDING", "RUNNING"}
        or operation.error_code not in {"", node.observation_error}
        or node.raw_cloud_state.casefold() not in {"stopped", "running"}
        or not isinstance(operation.params, dict)
    ):
        return False
    automation = operation.params.get("automation")
    if (
        not isinstance(automation, dict)
        or automation.get("kind") != "google_recovery"
        or automation.get("phase") != phase
        or type(automation.get("policy_version")) is not int
        or automation["policy_version"] < 1
    ):
        return False
    fields = ("cycle_id", "stop_operation_id") if phase == "start" else ("cycle_id",)
    for field in fields:
        value = automation.get(field)
        if not isinstance(value, str):
            return False
        try:
            UUID(value)
        except ValueError:
            return False
    step = f"cloud.{phase}"
    read = operation.steps.filter(name=f"{step}.read_after_write").order_by("-attempt").first()
    if read is None or read.status != "OPERATION_UNCONFIRMED" or not read.finished_at:
        return False
    evidence = read.evidence
    other_operations = (
        Operation.objects.filter(target_type="node", target_id=node.pk)
        .exclude(pk=operation.pk)
        .exclude(status__in=Operation.TERMINAL_STATUSES)
    )
    return (
        isinstance(evidence, dict)
        and evidence.get("error_code") == node.observation_error
        and evidence.get("provider_operation_status") == "SUCCEEDED"
        and (phase == "stop" or (
            evidence.get("state", "running") == "running"
            and evidence.get("address_stabilized", False) is False
        ))
        and _unique_write(operation, step, evidence.get("provider_operation_id"))
        and _same_target(node, operation)
        and not other_operations.exists()
    )


def confirmed_address_pending(node: ManagedNode, operation: Operation) -> bool:
    """开机成功但尚未读到新地址，只允许复核原开机任务。"""
    return node.observation_error in _START_PENDING and _confirmed_readback_pending(
        node, operation, phase="start",
    )


def confirmed_stop_pending(node: ManagedNode, operation: Operation) -> bool:
    """停机操作已成功但实例状态尚未稳定，只允许复核原停机任务。"""
    return node.observation_error in _STOP_PENDING and _confirmed_readback_pending(
        node, operation, phase="stop",
    )


def retry_confirmed_health_check(node: ManagedNode, *, admin, now) -> bool:
    """调用方已锁定节点。只重试原 Lightsail 操作的读回，不另发云端写入。"""
    from .automation import validate_automated_restart
    from .periodic_health import has_managed_service

    # 跳过锁定行之前，先核实只有一项在途操作。
    operations = Operation.objects.filter(target_type="node", target_id=node.pk)
    active = operations.exclude(status__in=Operation.TERMINAL_STATUSES)
    ids = list(active.values_list("pk", flat=True)[:2])
    if len(ids) != 1:
        return False
    operation = active.select_for_update(skip_locked=True).filter(
        pk=ids[0], admin=admin, kind__in=["node.reboot", "node.start", "node.stop"],
        status="NEEDS_RECONCILIATION",
        error_code__in=["NODE_HEALTH_PROBE_FAILED", *_START_PENDING],
        lease_owner="", lease_expires_at=None,
        updated_at__lte=now - timedelta(minutes=1),
    ).first()
    if operation is None or not isinstance(operation.params, dict):
        return False
    if probes.configured_health_probe() is None:
        return False
    if operation.kind == "node.stop":
        if not confirmed_stop_pending(node, operation):
            return False
    elif operation.error_code in _START_PENDING:
        if not confirmed_address_pending(node, operation):
            return False
    elif node.raw_cloud_state.casefold() != "running":
        return False
    try:
        SecurityBarrier.assert_open(purpose="reopen_node")
        if "automation" in operation.params:
            automation = operation.params["automation"]
            if (
                operation.kind not in {"node.start", "node.stop"}
                or not isinstance(automation, dict)
                or automation.get("phase") != operation.kind.removeprefix("node.")
            ):
                return False
            validate_automated_restart(operation, node, automation.get("policy_version"))
        elif not confirmed_health_failure(node, operation) or (
            operation.kind == "node.start" and not has_managed_service(node)
        ):
            return False
    except (PublishingBlocked, DomainError):
        return False
    OperationService.retry(operation.pk, admin=admin)
    return True
