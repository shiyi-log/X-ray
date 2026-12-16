"""独立记录宝塔多地 TCP 拨测，整轮明确失败时复核换址条件。"""

import logging
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.identity.models import NodeStatusSyncSetting
from apps.operations.models import Operation
from apps.operations.services import canonical_hash

from . import bt_client
from .bootstrap import BOOTSTRAP_PROTOCOL
from .bt_results import recovery_evidence, summarize
from .google_health import google_checks, public_probe_targets
from .models import ManagedNode
from .periodic_health import can_probe

logger = logging.getLogger(__name__)


def _window(now):
    """北京时间每日 160 个半开窗口，午夜从山西移动重新开始。"""
    if not getattr(settings, "XRAY_BT_SINGLE_SITE_ENABLED", False):
        return None
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    return local.date().toordinal() * 160 + (local.hour * 60 + local.minute) // 9


def _site_ids(window):
    if not settings.XRAY_BT_CHECK_ENABLED:
        return []
    sites = settings.XRAY_BT_NODE_IDS
    if not all(re.fullmatch(r"-?[1-9][0-9]{0,9}", item) for item in sites):
        return []
    requested = list(dict.fromkeys(map(int, sites)))
    if getattr(settings, "XRAY_BT_SINGLE_SITE_ENABLED", False):
        if type(window) is not int or set(requested) != {11, 12}:
            return []
        return [11 + window % 2]
    return requested if window is None else []


def _snapshot(node, *, historical=False):
    return canonical_hash({
        "account": node.cloud_account_id, "credential": node.cloud_credential_version_id,
        "region": node.region, "instance": node.external_id, "addresses": node.addresses,
        "generation": node.applied_generation,
        "observed": None if historical else node.observed_at,
        "port": BOOTSTRAP_PROTOCOL["port"],
    })


def bt_checks(node: ManagedNode) -> list[dict]:
    """管理面只读本地快照，隐藏上游任务编号和内部调度字段。"""
    state = node.bt_probe_state
    if (
        not state or node.security_state != "OPEN" or node.desired_state != "PRESENT"
        or node.provisioning_state != "READY" or node.raw_cloud_state.casefold() != "running"
        or node.observation_error or node.desired_generation != node.applied_generation
        or state.get("identity") != _snapshot(node, historical=True)
    ):
        return []
    expired = timezone.now() >= parse_datetime(state["deadline"])
    rows = []
    for item in state["checks"]:
        row = {k: item[k] for k in ("address", "family", "port", "status", "checked_at")}
        row["sites"] = [
            {k: site[k] for k in ("node_id", "status", "latency_ms")} for site in item["sites"]
        ]
        if expired and row["status"] == "PENDING":
            row["status"] = "UNAVAILABLE"
        rows.append(row)
    return rows


def _enqueue(node_id, operation_id, slot, step):
    from .tasks import run_bt_probe

    def submit():
        try:
            run_bt_probe.apply_async(
                args=(str(node_id), str(operation_id), slot, step),
                countdown=10 if step else 0, retry=False,
            )
        except Exception:
            # 不重投可能已入队的消息。截止后未得到结果的入口按未验证展示。
            logger.warning("宝塔拨测投递未确认，操作 %s", operation_id)

    transaction.on_commit(submit)


def _eligible(node):
    return (
        NodeStatusSyncSetting.objects.filter(singleton_key=1, enabled=True).exists()
        and can_probe(node)
    )


def queue_bt_checks(node: ManagedNode, operation_id):
    """刷新提交后再创建独立的一轮记录，过期回调不能覆盖后续刷新。"""
    started = timezone.now()
    window = _window(started)
    sites = _site_ids(window)
    if not sites:
        return
    snapshot = _snapshot(node)
    deadline = started + timedelta(minutes=5)

    def start():
        try:
            with transaction.atomic():
                current = ManagedNode.objects.select_for_update().get(pk=node.pk)
                latest = Operation.objects.filter(
                    target_type="node", target_id=node.pk, kind="node.refresh",
                ).order_by("-created_at", "-pk").values_list("pk", flat=True).first()
                if (
                    str(latest) != str(operation_id)
                    or current.bt_probe_state.get("operation_id") == str(operation_id)
                    or _snapshot(current) != snapshot or sites != _site_ids(window)
                    or timezone.now() >= deadline or not _eligible(current)
                ):
                    return
                previous = current.bt_probe_state
                if window is not None and previous.get("window") is not None:
                    # 同一节点每个窗口只提交一次，上一轮未完成时不跨窗重复下单。
                    if previous["window"] >= window or (
                        timezone.now() < parse_datetime(previous["deadline"])
                        and any(row["status"] == "PENDING" for row in previous["checks"])
                    ):
                        return
                now = timezone.now().isoformat()
                checks = [
                    {"address": address, "family": family, "port": BOOTSTRAP_PROTOCOL["port"],
                     "checked_at": now, "sites": [], "status": "PENDING", "step": 0}
                    for address, family in public_probe_targets(current).items()
                    # 山西单测点的 TCP 接口按 IPv4 执行，IPv6 继续由 Google 双栈检查。
                    if window is None or family == 4
                ]
                # 已尝试换址的故障跨轮次、跨新地址保留，完整验证可达后才能重新触发。
                handled = previous.get("handled")
                current.bt_probe_state = {
                    "operation_id": str(operation_id), "snapshot": snapshot, "window": window,
                    "identity": _snapshot(current, historical=True),
                    "deadline": deadline.isoformat(), "requested": sites, "checks": checks,
                }
                if handled:
                    current.bt_probe_state["handled"] = handled
                if previous.get("awaiting_ipv4"):
                    current.bt_probe_state["awaiting_ipv4"] = True
                current.save(update_fields=["bt_probe_state"])
                for slot in range(len(checks)):
                    _enqueue(current.pk, operation_id, slot, 0)
        except Exception:
            logger.warning("宝塔拨测未能排队，操作 %s", operation_id)

    transaction.on_commit(start)


def _current(node_id, operation_id, slot, step):
    """调用方持有事务，领取和落库时均校验目标、轮次、时限和同步开关。"""
    node = ManagedNode.objects.select_for_update().filter(pk=node_id).first()
    state = node.bt_probe_state if node else {}
    if (
        state.get("operation_id") != operation_id or not 0 <= slot < len(state["checks"])
        or state["snapshot"] != _snapshot(node)
        or state["requested"] != _site_ids(state.get("window"))
        or timezone.now() >= parse_datetime(state["deadline"])
    ):
        return None
    item = state["checks"][slot]
    if item["status"] != "PENDING" or item["step"] != step or not _eligible(node):
        return None
    return node


def _request(item, requested, operation_id, slot):
    if "task_id" not in item:
        from .bt_budget import reserve_bt_credit

        if not reserve_bt_credit(len(requested)):
            item["status"] = "UNAVAILABLE"
            return
        result = bt_client.create_task(
            item["address"], item["port"], requested, f"xray-bt-{operation_id}-{slot}",
        )
        if result:
            item["task_id"], item["accepted"] = result
            return
    else:
        result = bt_client.poll_task(item["task_id"])
        if result and not result[0]:
            return
        if result:
            item["status"], item["sites"] = summarize(requested, item["accepted"], result[1])
            if item["family"] == 4:
                item["evidence"] = recovery_evidence(
                    requested, item["accepted"], result[1], item["address"], item["port"],
                    single_site=getattr(settings, "XRAY_BT_SINGLE_SITE_ENABLED", False),
                )
            return
    item["status"] = "UNAVAILABLE"


def _release_ready(node, operation_id, item):
    """宝塔结果已经过轮次和地址快照校验，应用与 Google 也必须在同轮明确通过。"""
    return (
        node.bt_republish_pending
        and item["family"] == 4
        and node.health_state == "HEALTHY"
        and node.google_probe_state.get("operation_id") == operation_id
        and any(
            row["address"] == item["address"] and row["status"] == "PASSED"
            and not row["withdrawn"]
            for row in google_checks(node)
        )
        and Operation.objects.filter(
            pk=operation_id, kind="node.refresh", target_type="node", target_id=node.pk,
            status="SUCCEEDED", result__health_probe_status="CONFIRMED",
        ).exists()
    )


def _republish(node_id):
    # 释放节点锁再由发布器读取最新状态。若发布失败，下一次同步会核对缺失地址。
    from apps.subscriptions.publishing import Publisher

    try:
        Publisher.refresh_node_address(node_id)
    except Exception:
        logger.warning("宝塔复验后的订阅发布待下轮重试，节点 %s", node_id)


def advance_bt_probe(node_id, operation_id, slot, step):
    """先原子领取当前步，再在事务外请求。相同消息只发起一次调用。"""
    if type(step) is not int or type(slot) is not int:
        return
    with transaction.atomic():
        node = _current(node_id, operation_id, slot, step)
        if not node:
            return
        item = node.bt_probe_state["checks"][slot]
        item["step"] = None
        node.save(update_fields=["bt_probe_state"])

    try:
        _request(item, node.bt_probe_state["requested"], operation_id, slot)
    except Exception:
        item["status"] = "UNAVAILABLE"

    with transaction.atomic():
        current = _current(node_id, operation_id, slot, None)
        if not current:
            return
        item["checked_at"] = timezone.now().isoformat()
        if item["status"] == "PENDING":
            item["step"] = step + 1
            _enqueue(node_id, operation_id, slot, step + 1)
        else:
            item.pop("task_id", None)
            item.pop("accepted", None)
        if item.get("evidence") == "PASSED" and _release_ready(current, operation_id, item):
            current.bt_probe_state.pop("handled", None)
            current.bt_probe_state.pop("awaiting_ipv4", None)
            transaction.on_commit(lambda: _republish(current.pk))
        elif item.get("evidence") == "FAILED":
            from .bt_recovery import enabled, queue_after_commit

            if enabled() and not current.bt_probe_state.get("handled"):
                current.bt_probe_state["candidate"] = True
                queue_after_commit(current.pk, operation_id)
        current.bt_probe_state["checks"][slot] = item
        current.save(update_fields=["bt_probe_state"])
