from django.conf import settings
from django.db import transaction

from apps.operations.claims import Claim, assert_current
from apps.operations.models import Operation
from apps.subscriptions.policy import assignable_subscriptions
from apps.subscriptions.publishing import Publisher, publishable_addresses
from apps.subscriptions.security_barrier import PublishingBlocked, SecurityBarrier

from .automation import has_confirmed_instance_resource
from .google_health import managed_credentials, measure_google, record_google
from .models import ManagedNode, NodeConfigRevision
from .probes import record_node_health_probe, run_node_health_probe


def has_managed_service(node: ManagedNode) -> bool:
    """仅对有活动订阅和已应用配置的受管服务执行内置探测。"""
    if (
        node.cloud_account.provider != "aws_lightsail"
        or not node.cloud_account.enabled
        or node.desired_state != "PRESENT"
        or node.security_state != "OPEN"
        or node.provisioning_state != "READY"
        or node.desired_generation != node.applied_generation
        or not has_confirmed_instance_resource(node)
        or not NodeConfigRevision.objects.filter(
            node=node, generation=node.applied_generation, usable=True
        ).exists()
    ):
        return False
    return managed_credentials(node).exists()


def can_probe(node: ManagedNode, *, operation_id=None) -> bool:
    try:
        SecurityBarrier.assert_open(purpose="reopen_node")
    except PublishingBlocked:
        return False
    other_operations = (
        Operation.objects.filter(target_type="node", target_id=node.pk)
        .exclude(pk=operation_id)
        .exclude(status__in=Operation.TERMINAL_STATUSES)
    )
    return (
        node.raw_cloud_state.casefold() == "running"
        and not node.observation_error
        and not other_operations.exists()
        and has_managed_service(node)
    )


def _publication_stale(node: ManagedNode, health: str) -> bool:
    """发现丢失或过期的端点时重试发布，正常轮询不锁定其他节点。"""
    subscriptions = assignable_subscriptions().filter(
        profile__node_credentials__node=node,
        profile__node_credentials__revoked_at__isnull=True,
        profile__node_credentials__applied_generation=node.applied_generation,
    )
    expected = {host for _, host in publishable_addresses(node)} if health == "HEALTHY" else set()
    for usable, versions in subscriptions.values_list(
        "current_revision__usable", "current_revision__node_versions"
    ).distinct():
        published = {
            item.get("host")
            for item in (versions or {}).values()
            if item.get("node_id") == str(node.pk)
        }
        if expected:
            if not usable or published != expected:
                return True
        elif usable and published:
            return True
    return False


def check_service(
    node: ManagedNode, claim: Claim, probe, observed: dict, *, recovering: bool = False,
) -> dict:
    """网络检查在事务外执行。只允许当前云端快照的结果改变健康状态和订阅。"""
    node.refresh_from_db()
    if not can_probe(node, operation_id=claim.operation_id):
        return {"health_probe_status": "SKIPPED"}
    status, health, evidence, generation = run_node_health_probe(node, probe)
    if status == "FAILED" and node.health_state == "HEALTHY":
        # 短暂抖动时用一次独立新连接复验，避免因单次失败下线。
        retry = run_node_health_probe(node, probe)
        if retry[0] != "UNAVAILABLE":
            status, health, evidence, generation = retry
    management_unavailable = evidence.get("management_unavailable") is True
    if status == "UNAVAILABLE" and (recovering or not management_unavailable):
        if not recovering:
            return {"health_probe_status": status}
        # 已经开机但应用尚不能验证，保留撤下状态，后续只复核原开机任务。
        status, health = "FAILED", "UNHEALTHY"

    sample = None
    if settings.XRAY_GOOGLE_CHECK_ENABLED:
        sample = measure_google(node)
        if sample is None:
            return {"health_probe_status": "STALE"}

    with transaction.atomic():
        Operation.objects.select_for_update().get(pk=claim.operation_id)
        operation = assert_current(claim)
        current = ManagedNode.objects.select_for_update().get(pk=node.pk)
        if (
            operation.status != "RUNNING"
            or current.external_id != node.external_id
            or current.cloud_account_id != node.cloud_account_id
            or current.cloud_credential_version_id != node.cloud_credential_version_id
            or current.region != node.region
            or current.observed_at != node.observed_at
            or current.addresses != node.addresses
            or current.applied_generation != node.applied_generation
            or generation != node.applied_generation
            or not can_probe(current, operation_id=claim.operation_id)
            or (
                sample is not None
                and not managed_credentials(current).filter(pk=sample.credential_id).exists()
            )
        ):
            return {"health_probe_status": "STALE"}
        google = {}
        if sample is not None:
            checks = record_google(
                current, claim.operation_id, sample, service_passed=status == "CONFIRMED",
                recovering=recovering,
            )
            google["google_checks"] = checks
            # IPv4 是整台服务器的必需入口。IPv6 单独失败不影响健康的 IPv4。
            if "restart" in current.google_probe_state or any(
                row["family"] == 4 and row["withdrawn"] for row in checks
            ):
                status, health = "FAILED", "UNHEALTHY"
        if status == "UNAVAILABLE":
            # 管理通道中断不改变同代服务的健康证据，也不能使未验证的新地址恢复。
            health = current.health_state
        else:
            record_node_health_probe(
                current,
                external_id=node.external_id,
                generation=generation,
                health_state=health,
                probe_status=status,
                probe_evidence=evidence,
            )
    # 健康证据提交后再发布，避免同时持有目标节点和全部活动订阅的锁。
    if not recovering and (current.health_state != health or _publication_stale(current, health)):
        publication = Publisher.refresh_node_address(
            node.pk, allow_empty=health != "HEALTHY" or current.bt_republish_pending,
        )
        observed["published"] += publication["published"]
        observed["publication_failures"] += publication["failed"]
    return {
        "health_probe_status": status, "health_state": health, "health_probe": evidence, **google,
        **({"management_unavailable": True} if management_unavailable else {}),
    }
