from __future__ import annotations

from datetime import datetime
from ipaddress import IPv4Address
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.utils import timezone

from apps.identity.models import NodeAutomationSetting
from apps.operations.models import Operation
from apps.operations.services import canonical_hash, preview_params
from common.errors import DomainError

from .models import ManagedNode, NodePool, NodeResource


def node_delete_snapshot(node: ManagedNode) -> dict:
    return {
        "external_id": node.external_id,
        "region": node.region,
        "account_id": str(node.cloud_account_id),
        "addresses": list(node.addresses or []),
        "desired_state": node.desired_state,
        "desired_generation": node.desired_generation,
    }


def has_confirmed_instance_resource(node: ManagedNode) -> bool:
    # 按唯一资源读取标签，在 SQLite 上也能严格区分字符串和布尔值。
    tags = (
        NodeResource.objects.filter(
            node=node,
            kind="instance",
            external_id=node.external_id,
            cost_status="ACTIVE",
        )
        .values_list("ownership_tags", flat=True)
        .first()
    )
    return (
        isinstance(tags, dict)
        and tags.get("xray-manager") == "true"
        and tags.get("xray-node") == str(node.pk)
        and tags.get("xray-operation") == str(node.operation_key)
    )


@transaction.atomic
def has_subscription_endpoint_fallback(node: ManagedNode) -> bool:
    """Require affected active subscriptions to retain a publishable endpoint."""
    from apps.subscriptions.models import Subscription
    from apps.subscriptions.publishing import Publisher
    from apps.subscriptions.renderers import NoCompatibleEndpoints, render_subscription

    node_id = str(node.pk)
    subscriptions = (
        Subscription.objects.select_for_update(of=("self",))
        .select_related("profile", "current_revision")
        .filter(status="ACTIVE", profile__status="ACTIVE")
        .order_by("pk")
    )
    for subscription in subscriptions:
        if Publisher._has_confirmed_current_token_revocation(subscription):
            continue
        revision = subscription.current_revision
        node_versions = revision.node_versions if revision else {}
        if not isinstance(node_versions, dict) or not any(
            key == node_id
            or (isinstance(value, dict) and value.get("node_id") == node_id)
            for key, value in node_versions.items()
        ):
            continue
        required_formats = revision.payloads if revision else {}
        if not isinstance(required_formats, dict) or not required_formats:
            return False
        try:
            endpoints = Publisher._endpoints(subscription, excluded_node_ids={node.pk})
            if not endpoints:
                return False
            for subscription_format in required_formats:
                try:
                    render_subscription(
                        subscription_format,
                        endpoints=endpoints,
                        public_version="fallback-check",
                    )
                except NoCompatibleEndpoints:
                    return False
        except Exception:
            return False
    return True


@transaction.atomic
def validate_automated_delete(
    operation: Operation, node: ManagedNode, policy_version: int
) -> None:
    """Fence queued pool deletions against the current desired quota and target."""
    automation = operation.params.get("automation")
    if (
        operation.kind != "node.delete"
        or operation.target_type != "node"
        or operation.target_id != node.pk
        or not isinstance(automation, dict)
        or automation.get("kind") != "pool_sync"
        or isinstance(policy_version, bool)
        or not isinstance(policy_version, int)
        or automation.get("policy_version") != policy_version
    ):
        raise DomainError("AUTOMATION_POLICY_STALE", "自动删除策略已变化", status_code=409)

    setting = NodeAutomationSetting.objects.select_for_update().filter(singleton_key=1).first()
    if (
        setting is None
        or not setting.pool_sync_enabled
        or setting.policy_version != policy_version
    ):
        raise DomainError("AUTOMATION_POLICY_STALE", "自动删除策略已变化", status_code=409)

    pool = NodePool.objects.select_for_update().filter(singleton_key=1).first()
    node = ManagedNode.objects.select_for_update().select_related(
        "cloud_account", "cloud_credential_version"
    ).get(pk=node.pk)
    if pool is None or node.pool_id != pool.pk:
        raise DomainError("AUTOMATION_TARGET_INELIGIBLE", "自动删除目标已变化", status_code=409)
    allocation = pool.region_allocations.select_for_update().filter(region=node.region).first()
    if allocation is None:
        raise DomainError("AUTOMATION_OVERAGE_CHANGED", "地区额度已变化", status_code=409)

    preview = operation.preview
    now = timezone.now()
    if (
        preview is None
        or preview.kind != "node.delete"
        or preview.target_id != node.pk
        or preview.consumed_at is None
        or preview.expires_at <= now
        or preview.required_phrase != operation.params.get("confirmation")
        or preview.params_hash != canonical_hash(preview_params(operation.params))
        or preview.snapshot != node_delete_snapshot(node)
        or operation.params.get("region") != node.region
        or operation.params.get("account_id") != str(node.cloud_account_id)
    ):
        raise DomainError("AUTOMATION_PREVIEW_STALE", "自动删除预览已失效", status_code=409)

    if (
        node.external_id == ""
        or node.desired_state != "PRESENT"
        or node.provisioning_state != "READY"
        or node.security_state != "OPEN"
        or node.observation_error
        or not has_confirmed_instance_resource(node)
    ):
        raise DomainError(
            "AUTOMATION_TARGET_INELIGIBLE", "自动删除目标缺少有效资源读回", status_code=409
        )

    consuming = ManagedNode.objects.filter(
        pool=pool, region=node.region, consumes_quota=True
    )
    excess = max(consuming.count() - allocation.quota, 0)
    if excess == 0:
        raise DomainError("AUTOMATION_OVERAGE_CHANGED", "地区已无超额服务器", status_code=409)
    oldest_id = consuming.order_by("created_at", "pk").values_list("pk", flat=True).first()
    if node.pk != oldest_id:
        raise DomainError(
            "AUTOMATION_OVERAGE_CHANGED", "目标不再是地区内最早的超额服务器", status_code=409
        )
    if not has_subscription_endpoint_fallback(node):
        raise DomainError(
            "AUTOMATION_SUBSCRIPTION_FALLBACK_REQUIRED",
            "删除后活跃订阅将没有可发布节点",
            status_code=409,
        )

    other_deletes = Operation.objects.filter(
        kind="node.delete",
        target_type="node",
        target_id=node.pk,
    ).exclude(pk=operation.pk).exclude(status__in=Operation.TERMINAL_STATUSES)
    if other_deletes.exists():
        raise DomainError(
            "AUTOMATION_OPERATION_IN_FLIGHT", "该服务器已有删除操作", status_code=409
        )


def dynamic_ipv4_addresses(node: ManagedNode) -> tuple[str, ...]:
    return tuple(
        sorted(
            str(address["value"])
            for address in node.addresses or []
            if isinstance(address, dict)
            and address.get("family", 4) == 4
            and address.get("kind") == "dynamic"
            and address.get("value")
        )
    )


def daily_restart_eligible(node: ManagedNode) -> bool:
    """应用检查可能先恢复，整机尚未通过 IPv4 复验时不能发起每日停机。"""
    from .google_health import google_checks

    return (
        node.health_state == "HEALTHY"
        and node.raw_cloud_state.casefold() == "running"
        and not node.bt_republish_pending
        and not node.google_probe_state.get("restart")
        and not any(row["family"] == 4 and row["withdrawn"] for row in google_checks(node))
    )


@transaction.atomic
def validate_automated_restart(
    operation: Operation, node: ManagedNode, policy_version: int
) -> tuple[str, ...]:
    """校验本轮重启条件，并返回开机读回须排除的停机前地址。"""
    automation = operation.params.get("automation")
    phase = automation.get("phase", "reboot") if isinstance(automation, dict) else None
    expected_kind = {
        "stop": "node.stop",
        "start": "node.start",
        "reboot": "node.reboot",
    }.get(phase)
    if (
        operation.kind != expected_kind
        or operation.target_type != "node"
        or operation.target_id != node.pk
        or not isinstance(automation, dict)
        or automation.get("kind") not in {"daily_restart", "google_recovery"}
        or isinstance(policy_version, bool)
        or not isinstance(policy_version, int)
        or policy_version < 1
        or automation.get("policy_version") != policy_version
    ):
        raise DomainError("AUTOMATION_POLICY_STALE", "每日重启策略已变化", status_code=409)
    if automation["kind"] == "google_recovery":
        from .google_recovery import validate_google_recovery

        return validate_google_recovery(operation, node, automation)

    # 开机以本轮停机记录为准，健康复核时不反向获取调度设置锁。
    if phase in {"stop", "reboot"}:
        setting = NodeAutomationSetting.objects.select_for_update().filter(singleton_key=1).first()
    node = ManagedNode.objects.select_for_update().get(pk=node.pk)
    local_date_text = str(automation.get("local_date") or "")
    try:
        scheduled_date = datetime.strptime(local_date_text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise DomainError("AUTOMATION_POLICY_STALE", "每日重启日期无效", status_code=409) from exc
    now = timezone.now()
    if timezone.is_naive(now):
        raise DomainError("AUTOMATION_POLICY_STALE", "当前时间缺少时区", status_code=409)
    if (
        local_date_text != scheduled_date.isoformat()
        or operation.params.get("region") != node.region
        or operation.params.get("account_id") != str(node.cloud_account_id)
    ):
        raise DomainError("AUTOMATION_POLICY_STALE", "每日重启策略已变化", status_code=409)

    previous_ipv4 = dynamic_ipv4_addresses(node)
    if phase in {"stop", "reboot"}:
        if setting is None:
            raise DomainError("AUTOMATION_POLICY_STALE", "每日重启策略已变化", status_code=409)
        try:
            current_local_date = now.astimezone(ZoneInfo(setting.daily_restart_timezone)).date()
        except (AttributeError, ValueError, ZoneInfoNotFoundError) as exc:
            raise DomainError(
                "AUTOMATION_POLICY_STALE", "每日重启时区无效", status_code=409
            ) from exc
        if (
            current_local_date != scheduled_date
            or not setting.daily_restart_enabled
            or setting.policy_version != policy_version
            or setting.daily_restart_last_local_date != scheduled_date
            or setting.daily_restart_last_node_id != node.pk
        ):
            raise DomainError("AUTOMATION_POLICY_STALE", "每日重启策略已变化", status_code=409)
    elif phase == "start":
        stops = Operation.objects.filter(
            kind="node.stop",
            target_type="node",
            target_id=node.pk,
            status="SUCCEEDED",
            params__automation__kind="daily_restart",
            params__automation__phase="stop",
            params__automation__local_date=local_date_text,
            params__automation__policy_version=policy_version,
            params__region=node.region,
            params__account_id=str(node.cloud_account_id),
        )
        try:
            if "stop_operation_id" in automation:
                stops = stops.filter(pk=UUID(str(automation["stop_operation_id"])))
            # 旧开机任务没有停机操作编号，只允许唯一匹配同一轮的成功停机。
            stop = stops.get()
        except (ValueError, Operation.DoesNotExist, Operation.MultipleObjectsReturned) as exc:
            raise DomainError(
                "AUTOMATION_POLICY_STALE", "每日重启停机阶段尚未确认", status_code=409
            ) from exc
        # 停机后普通刷新可能清空或替换地址。仅旧版没有快照时回退到节点当前地址。
        snapshot = stop.steps.filter(
            name="cloud.stop.automation_preflight", status="CONFIRMED"
        ).first()
        if snapshot is not None:
            if (
                not isinstance(snapshot.evidence, dict)
                or snapshot.evidence.get("external_id") != node.external_id
            ):
                raise DomainError("AUTOMATION_POLICY_STALE", "每日重启实例已变化", status_code=409)
            saved = snapshot.evidence.get("previous_ipv4")
            previous_ipv4 = tuple(saved) if isinstance(saved, list) else ()
        if node.raw_cloud_state.casefold() != "stopped":
            from .reboot_recovery import confirmed_health_failure

            # 已开机只能复核本次操作，必须保留本轮停机前地址，禁止重新启动实例。
            current_ipv4 = dynamic_ipv4_addresses(node)
            try:
                for address in (*previous_ipv4, *current_ipv4):
                    IPv4Address(str(address))
            except ValueError as exc:
                raise DomainError(
                    "AUTOMATION_TARGET_INELIGIBLE", "每日重启地址快照无效", status_code=409
                ) from exc
            if (
                snapshot is None
                or stop.cloud_credential_version_id != node.cloud_credential_version_id
                or not any(ip not in previous_ipv4 for ip in current_ipv4)
                or not confirmed_health_failure(node, operation, daily_start=True)
            ):
                raise DomainError(
                    "AUTOMATION_TARGET_INELIGIBLE", "每日重启目标尚未确认停机", status_code=409
                )

    if (
        node.desired_state != "PRESENT"
        or node.provisioning_state != "READY"
        or node.security_state != "OPEN"
        or node.observation_error
    ):
        raise DomainError(
            "AUTOMATION_TARGET_INELIGIBLE", "每日重启目标状态已变化", status_code=409
        )
    if phase in {"stop", "reboot"} and not daily_restart_eligible(node):
        raise DomainError(
            "AUTOMATION_TARGET_INELIGIBLE", "每日重启目标状态已变化", status_code=409
        )
    if not previous_ipv4:
        raise DomainError(
            "AUTOMATION_TARGET_INELIGIBLE", "每日重启目标缺少旧动态 IPv4", status_code=409
        )

    from apps.nodes.models import NodeConfigRevision
    from apps.nodes.probes import configured_health_probe

    if configured_health_probe() is None:
        raise DomainError(
            "AUTOMATION_HEALTH_PROBE_UNAVAILABLE",
            "未配置可信健康探测，不能执行每日重启",
            status_code=409,
        )
    if (
        node.desired_generation != node.applied_generation
        or not NodeConfigRevision.objects.filter(
            node=node,
            generation=node.applied_generation,
            usable=True,
        ).exists()
    ):
        raise DomainError(
            "AUTOMATION_TARGET_INELIGIBLE", "每日重启目标缺少可用配置", status_code=409
        )
    return previous_ipv4
