"""只在受管动态 IPv4 的同一轮全部测点明确失败时，申请一次换址。"""

import logging
from datetime import timedelta
from functools import partial

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.identity.models import NodeStatusSyncSetting, SuperAdmin
from apps.operations.models import Operation
from apps.subscriptions.models import Subscription
from apps.subscriptions.publishing import Publisher
from apps.subscriptions.security_barrier import SecurityBarrier

from . import probes
from .automation import dynamic_ipv4_addresses
from .bt_health import _site_ids, _snapshot
from .models import ManagedNode
from .periodic_health import can_probe

logger = logging.getLogger(__name__)


def enabled():
    return (
        settings.XRAY_GOOGLE_CHECK_ENABLED
        and settings.XRAY_BT_CHECK_ENABLED
        and getattr(settings, "XRAY_BT_RECOVERY_ENABLED", False)
    )


def _retry_confirmed(node, prior_cycle, current_ip, refresh):
    """只重试上次确认换出的新地址，不能把同一轮失败重复当作授权。"""
    operations = Operation.objects.filter(target_type="node", target_id=node.pk)
    previous = operations.filter(
        params__automation__kind="google_recovery", params__automation__trigger="bt",
        params__automation__cycle_id=prior_cycle, params__region=node.region,
        params__account_id=str(node.cloud_account_id),
        cloud_credential_version_id=node.cloud_credential_version_id,
        status="SUCCEEDED", result__provider_operation_status="SUCCEEDED",
    )
    stop = previous.filter(kind="node.stop", result__observed_state="stopped").first()
    if not stop:
        return False
    evidence = stop.steps.filter(
        name="cloud.stop.automation_preflight", status="CONFIRMED",
        evidence__external_id=node.external_id,
    ).values_list("evidence", flat=True).first()
    old = (evidence or {}).get("previous_ipv4", [])
    if len(old) != 1 or current_ip == old[0]:
        return False
    start = previous.filter(
        kind="node.start", params__automation__stop_operation_id=str(stop.pk),
        result__addresses_changed=True, result__observed_state="running",
        result__health_probe_status="CONFIRMED",
    ).first()
    if not start or refresh.created_at < start.updated_at + timedelta(minutes=5):
        return False
    # 只忽略本故障中确认未执行云写入、并已成功回滚的自动停机尝试。
    rejected = operations.filter(
        kind="node.stop", status="FAILED", params__automation__trigger="bt",
        steps__name="bt.stop.restored", steps__status="CONFIRMED",
        steps__evidence__prior_cycle=prior_cycle,
    ).exclude(steps__name="cloud.stop")
    return (
        any(row.get("address") == current_ip and row.get("status") == "PASSED"
            for row in start.result.get("google_checks", []))
        and not operations.filter(
            kind__in=["node.stop", "node.start", "node.reboot"],
            created_at__gt=start.created_at,
        ).exclude(pk__in=rejected).exists()
    )


def _candidate(node, cycle, *, queued):
    state = node.bt_probe_state
    google = node.google_probe_state
    window = state.get("window")
    sites = _site_ids(window)
    addresses = dynamic_ipv4_addresses(node)
    if (
        not enabled() or not cycle or state.get("operation_id") != cycle
        or state.get("candidate") is not True
        or state.get("requested") != sites or not sites
        or (window is None and len(sites) < 2)
        or state.get("snapshot") != _snapshot(node)
        or timezone.now() >= parse_datetime(state["deadline"])
        or not node.consumes_quota or len(addresses) != 1
        or google.get("operation_id") != cycle or google.get("external_id") != node.external_id
        or google.get("generation") != node.applied_generation
        or (queued and state.get("handled") != cycle)
        or (not queued and (state.get("handled") == cycle or google.get("restart")))
    ):
        return False
    rows = [row for row in state["checks"] if row["family"] == 4]
    return (
        len(rows) == 1 and rows[0]["address"] == addresses[0]
        and rows[0].get("evidence") == "FAILED" and rows[0]["status"] == "FAILED"
        and [site["node_id"] for site in rows[0]["sites"]] == sites
        and all(site["status"] == "FAILED" for site in rows[0]["sites"])
    )


def confirmed_failure(node, sync, cycle, *, queued=False):
    """来源须为当前同步周期的已完成刷新，且任务绑定、测点和地址都未变。"""
    if (
        not sync or not sync.enabled or not sync.last_scheduled_at
        or not _candidate(node, cycle, queued=queued)
    ):
        return False
    refreshes = Operation.objects.filter(
        target_type="node", target_id=node.pk, kind="node.refresh",
    )
    trigger = refreshes.filter(
        pk=cycle, params__check_health=True, result__cloud_status="PRESENT",
        status__in=["SUCCEEDED", "FAILED"], result__subscription_publication_failures=0,
        cloud_credential_version_id=node.cloud_credential_version_id,
        params__region=node.region, params__account_id=str(node.cloud_account_id),
        created_at__gte=sync.last_scheduled_at,
    )
    refresh = trigger.first()
    latest = refreshes.order_by("-created_at", "-pk").values_list("pk", flat=True).first()
    if not refresh or str(latest) != cycle:
        return False
    prior = node.bt_probe_state.get("handled")
    if prior and not queued:
        return _retry_confirmed(node, prior, dynamic_ipv4_addresses(node)[0], refresh)
    return True


def firewall_ready(node):
    from .bt_firewall import bt_firewall_ready

    try:
        return bt_firewall_ready(node) is True
    except Exception:
        return False


def queue_after_commit(node_id, cycle):
    transaction.on_commit(partial(_resume, node_id, cycle))


def _busy():
    return Operation.objects.filter(
        target_type="node", params__automation__kind="google_recovery",
        status__in=["PENDING", "RUNNING", "RETRY_PENDING"],
    ).exists()


def _lock_subscriptions():
    # 与订阅发布沿用相同锁顺序；不能先锁定目标再等待其他发布者。
    list(Subscription.objects.select_for_update().filter(
        status="ACTIVE",
    ).order_by("pk").values_list("pk", flat=True))


def restore_after_rejected_stop(stop):
    """若首次云写入前即终止，只能还原同一地址、同一轮且原本健康的入口。"""
    def restore():
        try:
            with transaction.atomic():
                _lock_subscriptions()
                node = ManagedNode.objects.select_for_update().get(pk=stop.target_id)
                state = node.bt_probe_state
                restart = node.google_probe_state.get("restart", {})
                if (
                    restart.get("stop_id") != str(stop.pk)
                    or restart.get("trigger") != "bt"
                    or state.get("snapshot") != _snapshot(node)
                    or state.get("handled") != node.google_probe_state.get("operation_id")
                    or node.health_state != "UNHEALTHY" or not can_probe(node)
                    or stop.steps.filter(name="cloud.stop").exists()
                ):
                    return
                node.google_probe_state.pop("restart")
                state.pop("candidate", None)
                if restart.get("prior_bt_cycle"):
                    state["handled"] = restart["prior_bt_cycle"]
                    stop.steps.create(
                        name="bt.stop.restored", phase="recovery", status="CONFIRMED",
                        evidence={"prior_cycle": state["handled"]},
                        finished_at=timezone.now(),
                    )
                else:
                    state.pop("handled", None)
                if restart.get("was_healthy"):
                    node.health_state = "HEALTHY"
                node.save(update_fields=["google_probe_state", "bt_probe_state", "health_state"])
                if node.health_state == "HEALTHY":
                    Publisher.refresh_node_address(node.pk)
        except Exception:
            logger.warning("已中止的宝塔换址待下轮同步复核，操作 %s", stop.pk)

    transaction.on_commit(restore)


def _resume(node_id, cycle):
    """防火墙读回在事务外；锁内原子撤下订阅、绑定故障、提交停机。"""
    from .google_recovery import _submit

    try:
        candidate = ManagedNode.objects.get(pk=node_id)
        sync = NodeStatusSyncSetting.objects.filter(singleton_key=1).first()
        if (
            not confirmed_failure(candidate, sync, cycle)
            or _busy() or not can_probe(candidate) or not firewall_ready(candidate)
        ):
            return
        with transaction.atomic():
            sync = NodeStatusSyncSetting.objects.select_for_update().get(singleton_key=1)
            admin = SuperAdmin.objects.filter(singleton_key=1, is_active=True).first()
            if not admin or _busy() or probes.configured_health_probe() is None:
                return
            SecurityBarrier.assert_open(purpose="cloud_write")
            _lock_subscriptions()
            node = ManagedNode.objects.select_for_update().get(pk=node_id)
            if not confirmed_failure(node, sync, cycle) or not can_probe(node):
                return
            was_healthy = node.health_state == "HEALTHY"
            node.health_state = "UNHEALTHY"
            node.save(update_fields=["health_state", "updated_at"])
            if Publisher.refresh_node_address(node.pk, allow_empty=True)["failed"]:
                transaction.set_rollback(True)
                return
            stop = _submit(node, admin, cycle, "stop", trigger="bt")
            node.google_probe_state["restart"] = {
                "trigger": "bt", "stop_id": str(stop.pk), "cycle_id": cycle,
                "was_healthy": was_healthy,
                "previous_ipv4": list(dynamic_ipv4_addresses(node)),
            }
            if prior := node.bt_probe_state.get("handled"):
                node.google_probe_state["restart"]["prior_bt_cycle"] = prior
            node.bt_probe_state["handled"] = cycle
            node.save(update_fields=["google_probe_state", "bt_probe_state"])
    except Exception:
        logger.warning("宝塔换址未能安全入队，操作 %s", cycle)
