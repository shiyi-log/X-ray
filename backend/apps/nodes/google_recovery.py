"""IPv4 连续失败后，通过已有操作队列执行一次停机换址。"""

import logging
from uuid import NAMESPACE_URL, uuid5

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.identity.models import NodeStatusSyncSetting, SuperAdmin
from apps.operations.models import Operation
from apps.operations.services import OperationService
from apps.subscriptions.security_barrier import PublishingBlocked, SecurityBarrier
from common.errors import DomainError

from . import probes
from .automation import dynamic_ipv4_addresses, has_confirmed_instance_resource
from .google_health import FAILURE_LIMIT, google_checks
from .models import ManagedNode
from .periodic_health import has_managed_service
from .reboot_recovery import (
    confirmed_address_pending,
    confirmed_health_failure,
    confirmed_stop_pending,
    retry_confirmed_health_check,
)

logger = logging.getLogger(__name__)


def _active(node):
    return Operation.objects.filter(target_type="node", target_id=node.pk).exclude(
        status__in=Operation.TERMINAL_STATUSES
    )


def _superseded(stop):
    """同一实例后续已有其他电源操作时，保留管理员最新决定。"""
    return Operation.objects.filter(
        target_type="node", target_id=stop.target_id, created_at__gt=stop.created_at,
        kind__in=["node.start", "node.stop", "node.reboot"], status="SUCCEEDED",
    ).exists()


def _trigger(node, sync, *, queued=False):
    """只接受当前同步周期、同一配置、已完成订阅撤下的明确失败。"""
    state = node.google_probe_state
    addresses = dynamic_ipv4_addresses(node)
    checks = google_checks(node)
    if (
        not sync or not sync.enabled or not sync.last_scheduled_at
        or node.health_state != "UNHEALTHY" or node.observation_error
        or node.raw_cloud_state.casefold() != "running"
        or len(addresses) != 1 or not has_managed_service(node)
        or not any(
            c["address"] == addresses[0] and c["family"] == 4
            and c["status"] == "FAILED" and c["failures"] >= FAILURE_LIMIT for c in checks
        )
    ):
        return None
    trigger = Operation.objects.filter(
        pk=state["operation_id"], target_type="node", target_id=node.pk,
        kind="node.refresh", status="FAILED", error_code="NODE_HEALTH_PROBE_FAILED",
        params__check_health=True,
        cloud_credential_version=node.cloud_credential_version,
        result__subscription_publication_failures=0, result__cloud_status="PRESENT",
    ).first()
    # 入队的同一轮可能同时推进同步时钟。执行时核对已绑定的操作，不再用新时钟淘汰它。
    if (
        trigger and (queued or trigger.created_at >= sync.last_scheduled_at)
        and trigger.result.get("google_checks") == checks
    ):
        return str(trigger.pk)
    return None


def _submit(node, admin, cycle, phase, stop=None, *, trigger=None):
    automation = {
        "kind": "google_recovery", "phase": phase, "cycle_id": cycle, "policy_version": 1,
    }
    if stop is not None:
        automation["stop_operation_id"] = str(stop.pk)
        trigger = stop.params["automation"].get("trigger")
    if trigger:
        automation["trigger"] = trigger
    return OperationService.submit(
        kind=f"node.{phase}", target_id=node.pk, admin=admin,
        key=uuid5(NAMESPACE_URL, f"xray-google-recovery:{node.pk}:{cycle}:{phase}"),
        cloud_credential_version=node.cloud_credential_version, preview_id=None,
        params={
            "region": node.region, "account_id": str(node.cloud_account_id),
            "automation": automation,
        },
    )


def queue_recovery_after_commit(operation):
    """仅在本轮撤下或故障停机已确认后，接续同一目标的下一步。"""
    if operation.kind == "node.refresh":
        if not (
            operation.status == "FAILED" and operation.error_code == "NODE_HEALTH_PROBE_FAILED"
            and operation.result.get("subscription_publication_failures") == 0
            and any(
                row["family"] == 4 and row["status"] == "FAILED"
                and row["failures"] >= FAILURE_LIMIT
                for row in operation.result.get("google_checks", [])
            )
        ):
            return
    elif (
        operation.kind == "node.stop" and operation.status == "FAILED"
        and (operation.params.get("automation") or {}).get("trigger") == "bt"
        and not operation.steps.filter(name="cloud.stop").exists()
    ):
        from .bt_recovery import restore_after_rejected_stop

        restore_after_rejected_stop(operation)
        return
    elif not (
        operation.kind == "node.stop" and operation.status == "SUCCEEDED"
        and (operation.params.get("automation") or {}).get("kind") == "google_recovery"
        and operation.result.get("provider_operation_status") == "SUCCEEDED"
        and operation.result.get("observed_state") == "stopped"
    ):
        return

    operation_id = operation.pk

    def resume():
        # 终态事务已释放操作锁。按定时调度的相同顺序锁定同步设置和目标节点。
        try:
            with transaction.atomic():
                sync = NodeStatusSyncSetting.objects.select_for_update().filter(
                    singleton_key=1
                ).first()
                if sync is not None:
                    completed = Operation.objects.only("kind", "target_id").get(pk=operation_id)
                    advance_google_recovery(sync, completed=completed)
        except Exception:
            # 避免向任务日志输出异常原文。入队事务已回滚，由每分钟调度重新判断。
            logger.warning("故障重启即时入队失败，等待调度复核，操作 %s", operation_id)

    transaction.on_commit(resume)


def advance_google_recovery(sync, *, completed=None):
    """调用方持有状态同步设置锁。先接续已确认的停机，再考虑新故障。"""
    if not settings.XRAY_GOOGLE_CHECK_ENABLED:
        return
    try:
        SecurityBarrier.assert_open(purpose="cloud_write")
    except PublishingBlocked:
        return
    admin = SuperAdmin.objects.filter(singleton_key=1, is_active=True).first()
    if not admin:
        return
    cycles = Operation.objects.filter(
        target_type="node", params__automation__kind="google_recovery"
    )
    nodes = ManagedNode.objects.select_for_update(of=("self",)).filter(
        desired_state="PRESENT", security_state="OPEN", provisioning_state="READY",
        consumes_quota=True, cloud_account__enabled=True,
    ).order_by("pk")
    if completed is not None:
        # 旧回调不得接续其他服务器或同一服务器的新一轮故障。
        nodes = nodes.filter(pk=completed.target_id)
        if completed.kind == "node.refresh":
            nodes = nodes.filter(
                google_probe_state__operation_id=str(completed.pk),
                google_probe_state__restart__isnull=True,
            )
        else:
            nodes = nodes.filter(google_probe_state__restart__stop_id=str(completed.pk))
    # 已经停机后即使关闭了同步也应接续开机。任意失败或未知回执都不能发起第二轮。
    if not sync.enabled and completed is None:
        pending_stops = cycles.filter(
            kind="node.stop", status="NEEDS_RECONCILIATION",
        ).values("target_id")
        for node in nodes.filter(pk__in=pending_stops, google_probe_state__restart__isnull=False):
            if retry_confirmed_health_check(node, admin=admin, now=timezone.now()):
                return
    for node in nodes.filter(
        google_probe_state__restart__isnull=False, raw_cloud_state__iexact="stopped"
    ):
        restart = node.google_probe_state["restart"]
        stop = cycles.filter(
            pk=restart["stop_id"], target_id=node.pk, kind="node.stop", status="SUCCEEDED",
            cloud_credential_version_id=node.cloud_credential_version_id,
            params__automation__cycle_id=restart["cycle_id"],
        ).first()
        if (
            stop and not node.observation_error and not _active(node).exists()
            and not _superseded(stop)
            and not cycles.filter(params__automation__stop_operation_id=str(stop.pk)).exists()
        ):
            _submit(node, admin, restart["cycle_id"], "start", stop)
            return
    if (
        not sync.enabled or probes.configured_health_probe() is None
        or cycles.filter(status__in=["PENDING", "RUNNING", "RETRY_PENDING"]).exists()
    ):
        return
    for node in nodes.filter(health_state="UNHEALTHY", google_probe_state__restart__isnull=True):
        if not node.google_probe_state or _active(node).exists():
            continue
        cycle = _trigger(node, sync)
        if not cycle:
            continue
        stop = _submit(node, admin, cycle, "stop")
        node.google_probe_state["restart"] = {
            "stop_id": str(stop.pk), "cycle_id": cycle,
            "previous_ipv4": list(dynamic_ipv4_addresses(node)),
        }
        node.save(update_fields=["google_probe_state"])
        return

    # 同轮有多台失败时，上一台换址结束后只接续仍在有效期内的宝塔任务。
    if completed is None:
        from .bt_recovery import confirmed_failure, enabled, queue_after_commit

        if enabled():
            for node in nodes.filter(bt_probe_state__candidate=True):
                cycle = node.bt_probe_state.get("operation_id")
                if confirmed_failure(node, sync, cycle) and not _active(node).exists():
                    queue_after_commit(node.pk, cycle)
                    return


def _require(condition):
    if not condition:
        raise DomainError(
            "AUTOMATION_TARGET_INELIGIBLE", "IPv4 故障重启条件已变化", status_code=409
        )


@transaction.atomic
def validate_google_recovery(operation, node, automation, *, write_resource_id=None):
    """执行前绑定故障轮次、目标、停机前地址和云端回执。"""
    phase = automation.get("phase")
    sync = None
    if phase == "stop":
        sync = NodeStatusSyncSetting.objects.select_for_update().filter(singleton_key=1).first()
    node = ManagedNode.objects.select_for_update().get(pk=node.pk)
    state = node.google_probe_state
    restart = state.get("restart")
    _require(
        phase in {"stop", "start"} and automation["policy_version"] == 1
        and operation.kind == f"node.{phase}" and operation.target_id == node.pk
        and settings.XRAY_GOOGLE_CHECK_ENABLED
        and restart and restart["cycle_id"] == automation.get("cycle_id")
        and restart.get("trigger") == automation.get("trigger")
        and state["external_id"] == node.external_id
        and state["generation"] == node.applied_generation == node.desired_generation
        and operation.params.get("region") == node.region
        and operation.params.get("account_id") == str(node.cloud_account_id)
        and operation.cloud_credential_version_id == node.cloud_credential_version_id
        and node.cloud_account.enabled and node.cloud_account.provider == "aws_lightsail"
        and node.desired_state == "PRESENT" and node.provisioning_state == "READY"
        and node.security_state == "OPEN" and node.consumes_quota
        and has_confirmed_instance_resource(node)
        and not _active(node).exclude(pk=operation.pk).exists()
    )
    previous = tuple(restart["previous_ipv4"])
    _require(len(previous) == 1)
    writes = operation.steps.filter(name=f"cloud.{phase}")
    writing = write_resource_id is not None
    if writing:
        # 只允许本轮首次写入。云端清单查询期间，管理员可能已关闭同步或更改节点。
        _require(
            write_resource_id == node.external_id
            and list(writes.values_list("status", flat=True)[:2]) == ["WRITE_INTENT"]
        )
    if phase == "stop":
        _require(
            restart["stop_id"] == str(operation.pk)
            and previous == dynamic_ipv4_addresses(node)
        )
        if not writing and writes.exists():
            _require(confirmed_stop_pending(node, operation))
            return previous
        _require(probes.configured_health_probe() is not None)
        if restart.get("trigger") == "bt":
            from .bt_recovery import confirmed_failure
            from .periodic_health import can_probe

            _require(
                node.health_state == "UNHEALTHY"
                and confirmed_failure(node, sync, restart["cycle_id"], queued=True)
                and can_probe(node, operation_id=operation.pk)
            )
        else:
            _require(_trigger(node, sync, queued=True) == restart["cycle_id"])
        return previous
    _require(automation.get("stop_operation_id") == restart["stop_id"])
    stop = Operation.objects.filter(
        pk=restart["stop_id"], target_id=node.pk, target_type="node", kind="node.stop",
        status="SUCCEEDED", params__automation__kind="google_recovery",
        params__region=node.region, params__account_id=str(node.cloud_account_id),
        params__automation__cycle_id=restart["cycle_id"], params__automation__phase="stop",
        cloud_credential_version_id=node.cloud_credential_version_id,
        result__provider_operation_status="SUCCEEDED", result__observed_state="stopped",
    ).first()
    _require(stop and not _superseded(stop) and stop.steps.filter(
        name="cloud.stop.automation_preflight", status="CONFIRMED",
        evidence__external_id=node.external_id, evidence__previous_ipv4=list(previous),
    ).exists())
    if not writing and writes.exists():
        _require(confirmed_address_pending(node, operation) or (
            confirmed_health_failure(node, operation)
            and any(ip not in previous for ip in dynamic_ipv4_addresses(node))
        ))
    else:
        _require(node.raw_cloud_state.casefold() == "stopped" and not node.observation_error)
    return previous
