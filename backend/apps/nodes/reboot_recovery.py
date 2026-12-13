from datetime import timedelta

from apps.operations.models import Operation
from apps.operations.services import OperationService
from apps.subscriptions.security_barrier import PublishingBlocked, SecurityBarrier
from common.errors import DomainError

from . import probes
from .models import ManagedNode, NodeConfigRevision


def _confirmed_receipt(operation: Operation, *, daily_start: bool) -> bool:
    step_name = {"node.reboot": "cloud.reboot", "node.start": "cloud.start"}.get(operation.kind)
    result = operation.result
    if not step_name or not isinstance(result, dict):
        return False
    provider_id = result.get("provider_operation_id")
    if (
        not isinstance(provider_id, str)
        or not provider_id.strip()
        or result.get("provider_operation_status") != "SUCCEEDED"
        or result.get("observed_state") != "running"
        or result.get("health_probe_status") != "FAILED"
        or result.get("health_state") != "UNHEALTHY"
    ):
        return False

    # 必须是原写操作的唯一回执，且最新读回已确认同一云操作成功。
    writes = list(operation.steps.filter(name=step_name)[:2])
    if len(writes) != 1 or writes[0].status != "ACCEPTED" or not writes[0].finished_at:
        return False
    write = writes[0].evidence
    if not isinstance(write, dict) or write.get("provider_operation_id") != provider_id:
        return False
    previous_ids = write.get("provider_operation_ids_before_write")
    if not isinstance(previous_ids, list) or provider_id in previous_ids:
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


def confirmed_health_failure(node: ManagedNode, operation: Operation, *, daily_start=False) -> bool:
    """仅接受同一实例及配置上的 Lightsail 成功回执和服务探测失败。"""
    from .automation import has_confirmed_instance_resource

    if (
        node.desired_state != "PRESENT"
        or node.provisioning_state != "READY"
        or node.security_state != "OPEN"
        or node.raw_cloud_state.casefold() != "running"
        or node.health_state != "UNHEALTHY"
        or node.observation_error
        or node.desired_generation != node.applied_generation
        or node.cloud_account.provider != "aws_lightsail"
        or not node.cloud_account.enabled
        or node.cloud_credential_version.account_id != node.cloud_account_id
        or operation.cloud_credential_version_id != node.cloud_credential_version_id
        or operation.target_type != "node"
        or operation.target_id != node.pk
        or operation.params.get("region") != node.region
        or operation.params.get("account_id") != str(node.cloud_account_id)
        or not _confirmed_receipt(operation, daily_start=daily_start)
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


def retry_confirmed_health_check(node: ManagedNode, *, admin, now) -> bool:
    """调用方已锁定节点。只重试原 Lightsail 操作的读回，不另发开机或重启。"""
    from .automation import validate_automated_restart
    from .periodic_health import has_managed_service

    # 跳过锁定行之前，先核实只有一项在途操作。
    operations = Operation.objects.filter(target_type="node", target_id=node.pk)
    active = operations.exclude(status__in=Operation.TERMINAL_STATUSES)
    ids = list(active.values_list("pk", flat=True)[:2])
    if len(ids) != 1:
        return False
    operation = active.select_for_update(skip_locked=True).filter(
        pk=ids[0], admin=admin, kind__in=["node.reboot", "node.start"],
        status="NEEDS_RECONCILIATION",
        error_code="NODE_HEALTH_PROBE_FAILED", lease_owner="", lease_expires_at=None,
        updated_at__lte=now - timedelta(minutes=1),
    ).first()
    if operation is None or not isinstance(operation.params, dict):
        return False
    if node.raw_cloud_state.casefold() != "running" or probes.configured_health_probe() is None:
        return False
    try:
        SecurityBarrier.assert_open(purpose="reopen_node")
        if "automation" in operation.params:
            automation = operation.params["automation"]
            if (
                operation.kind != "node.start"
                or not isinstance(automation, dict)
                or automation.get("phase") != "start"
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
