"""受管节点各公网入口的 Google 可用性和发布状态。"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import ip_address
from uuid import UUID

from django.utils import timezone

from apps.subscriptions.credentials import decrypt_material
from apps.subscriptions.models import NodeCredential
from apps.subscriptions.policy import assignable_subscriptions

from .automation import dynamic_ipv4_addresses
from .bootstrap import BOOTSTRAP_PROTOCOL
from .google_probe import probe_google
from .models import ManagedNode

FAILURE_LIMIT = 3


def managed_credentials(node):
    return NodeCredential.objects.filter(
        node=node,
        profile_id__in=assignable_subscriptions().values("profile_id"),
        desired_generation=node.applied_generation,
        applied_generation=node.applied_generation,
        revoked_at__isnull=True,
        credential_scope="profile",
        protocol__enabled=True,
        **{f"protocol__{key}": value for key, value in BOOTSTRAP_PROTOCOL.items()},
    )


def _targets(node):
    # 从云端确认的地址取样，不能从当前订阅取样，否则撤下的地址永远无法恢复。
    targets = {}
    for item in node.addresses or []:
        if not isinstance(item, dict) or item.get("resource_id") != node.external_id:
            continue
        address = item.get("value")
        if not isinstance(address, str):
            continue
        try:
            ip = ip_address(address)
        except ValueError:
            continue
        if ip.version == item.get("family") and ip.is_global and not ip.is_multicast:
            targets[address] = ip.version
    return targets


@dataclass(frozen=True)
class GoogleSample:
    credential_id: UUID
    results: dict[str, tuple[str, int | None]]


def measure_google(node: ManagedNode) -> GoogleSample | None:
    """每台机器用一份当前已应用的活动配置，按地址分别建立新连接。"""
    credential = managed_credentials(node).order_by("profile_id", "-version").first()
    if credential is None:
        return None
    try:
        material = decrypt_material(credential)
        password = material.get("password") if material.get("method") == "aes-128-gcm" else None
    except Exception:
        # 本地无法读取配置时不将其计为网络故障。
        password = None
    results = {}
    for address in _targets(node):
        results[address] = probe_google(address, password) if password else ("UNAVAILABLE", None)
    return GoogleSample(credential.pk, results)


def google_checks(node: ManagedNode) -> list[dict]:
    """只展示当前实例、当前配置代数和当前地址对应的结果。"""
    state = node.google_probe_state
    if (
        not state or state.get("generation") != node.applied_generation
        or state.get("external_id") != node.external_id
    ):
        return []
    targets = _targets(node)
    rows = [
        row for row in state["checks"] if targets.get(row["address"]) == row["family"]
    ]
    blocked = "restart" in state or any(
        row["family"] == 4 and row["failures"] >= FAILURE_LIMIT for row in rows
    )
    return [
        {**row, "withdrawn": blocked or row["failures"] >= FAILURE_LIMIT}
        for row in rows
    ]


def record_google(
    node: ManagedNode, operation_id: UUID, sample: GoogleSample, *, service_passed: bool,
    recovering: bool = False,
) -> list[dict]:
    """在调用方锁定的节点上计数，同一操作重入不重复计数。"""
    restart = node.google_probe_state.get("restart")
    if not restart and node.google_probe_state.get("operation_id") == str(operation_id):
        return google_checks(node)
    previous = {row["address"]: row["failures"] for row in google_checks(node)}
    checked_at = timezone.now().isoformat()
    rows = []
    for address, family in _targets(node).items():
        status, latency = sample.results[address]
        failures = previous.get(address, 0)
        if status == "PASSED":
            failures = 0
        elif status == "FAILED":
            failures += 1
        # 本地无路由等未验证情形既不增加失败次数，也不能解除已有的撤下状态。
        rows.append({
            "address": address,
            "family": family,
            "status": status,
            "latency_ms": latency,
            "failures": failures,
            "checked_at": checked_at,
        })
    node.google_probe_state = {
        "operation_id": str(operation_id),
        "external_id": node.external_id,
        "generation": node.applied_generation,
        "checks": rows,
    }
    if restart:
        current = dynamic_ipv4_addresses(node)
        if not (
            service_passed and len(current) == 1
            and (not recovering or current[0] not in restart["previous_ipv4"])
            and any(r["address"] == current[0] and r["status"] == "PASSED" for r in rows)
        ):
            node.google_probe_state["restart"] = restart
    node.save(update_fields=["google_probe_state"])
    return google_checks(node)
