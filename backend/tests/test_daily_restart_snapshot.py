from datetime import UTC, datetime
from uuid import uuid4

import pytest

from apps.identity.models import NodeAutomationSetting
from apps.nodes.tasks import schedule_daily_node_restart
from apps.operations import handlers
from apps.operations.models import Operation
from providers.base import Address

from .test_node_automation import _ready_node, _rebootable_node
from .test_node_lifecycle import make_lifecycle, make_node_action


@pytest.fixture
def stopped_cycle(prepared_node, monkeypatch):
    node, _ = prepared_node
    _ready_node(node)
    _rebootable_node(node)
    setting = NodeAutomationSetting.objects.create(daily_restart_enabled=True)
    monkeypatch.setattr("apps.nodes.probes.configured_health_probe", lambda: lambda _node: {})
    monkeypatch.setattr("apps.nodes.lifecycle.INSTANCE_READBACK_POLL_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(
        "apps.nodes.automation.timezone.now",
        lambda: datetime(2026, 11, 5, 20, 0, tzinfo=UTC),
    )
    lifecycle, _ = make_lifecycle(node)
    provider = lifecycle.provider_for(node, None)
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags
    )
    monkeypatch.setattr(handlers, "NodeLifecycle", lambda: lifecycle)
    provider.lifecycle_readback_addresses = [()]
    stop_id = schedule_daily_node_restart()["operation_id"]
    assert handlers.handle_operation(stop_id)["status"] == "SUCCEEDED"
    node.refresh_from_db()
    assert node.raw_cloud_state == "stopped"
    assert node.addresses[0]["value"] == "192.0.2.10"
    setting.daily_restart_enabled = False
    setting.policy_version += 1
    setting.save(update_fields=["daily_restart_enabled", "policy_version"])
    monkeypatch.setattr(
        "apps.nodes.automation.timezone.now",
        lambda: datetime(2026, 11, 6, 20, 0, tzinfo=UTC),
    )
    return node, provider, stop_id


def test_start_survives_empty_status_refresh_across_days(stopped_cycle, admin):
    node, provider, stop_id = stopped_cycle
    refresh = make_node_action(admin, node, "refresh")
    assert handlers.handle_operation(str(refresh.pk))["status"] == "SUCCEEDED"
    node.refresh_from_db()
    assert node.addresses == []

    start_id = schedule_daily_node_restart()["operation_id"]
    assert schedule_daily_node_restart()["in_flight"] is True
    provider.addresses_after_lifecycle_write = (
        Address("192.0.2.77", 4, "dynamic", node.external_id),
    )
    assert handlers.handle_operation(start_id)["status"] == "SUCCEEDED"
    assert handlers.handle_operation(start_id)["status"] == "SUCCEEDED"
    assert provider.action_calls == ["stop", "start"]
    start = Operation.objects.get(pk=start_id)
    assert start.params["automation"]["stop_operation_id"] == stop_id
    assert start.params["automation"]["local_date"] == "2026-11-06"
    node.refresh_from_db()
    assert node.health_state == "HEALTHY"
    assert node.addresses[0]["value"] == "192.0.2.77"
    assert schedule_daily_node_restart()["disabled"] is True


def test_start_compares_readback_against_pre_stop_address(stopped_cycle):
    node, provider, _ = stopped_cycle
    node.addresses = [{"value": "192.0.2.31", "family": 4, "kind": "dynamic"}]
    node.save(update_fields=["addresses"])
    old = (Address("192.0.2.10", 4, "dynamic", node.external_id),)
    new = (Address("192.0.2.77", 4, "dynamic", node.external_id),)
    # 开机前读取一次，随后出现三次相同的旧地址，仍需等待新地址稳定。
    provider.lifecycle_readback_addresses = [old] * 4 + [new] * 3
    start_id = schedule_daily_node_restart()["operation_id"]
    assert handlers.handle_operation(start_id)["status"] == "SUCCEEDED"
    node.refresh_from_db()
    assert node.addresses[0]["value"] == "192.0.2.77"


def test_start_rejects_mismatched_stop_reference(stopped_cycle):
    node, provider, _ = stopped_cycle
    provider.addresses_after_lifecycle_write = (
        Address("192.0.2.77", 4, "dynamic", node.external_id),
    )
    start = Operation.objects.get(pk=schedule_daily_node_restart()["operation_id"])
    start.params["automation"]["stop_operation_id"] = str(uuid4())
    start.save(update_fields=["params"])
    assert handlers.handle_operation(str(start.pk))["status"] == "FAILED"
    start.refresh_from_db()
    assert start.error_code == "AUTOMATION_POLICY_STALE"
    assert provider.action_calls == ["stop"]


def test_start_resolves_exact_stop_when_multiple_stops_share_local_date(stopped_cycle, admin):
    node, provider, stop_id = stopped_cycle
    start_id = schedule_daily_node_restart()["operation_id"]
    stop = Operation.objects.get(pk=stop_id)
    # 同日的历史记录不能覆盖已绑定的停机操作。
    Operation.objects.create(
        admin=admin,
        kind="node.stop",
        target_id=node.pk,
        params=stop.params,
        status="SUCCEEDED",
        idempotency_key=uuid4(),
    )
    node.addresses = []
    node.save(update_fields=["addresses"])
    provider.addresses_after_lifecycle_write = (
        Address("192.0.2.77", 4, "dynamic", node.external_id),
    )
    assert handlers.handle_operation(start_id)["status"] == "SUCCEEDED"
    assert provider.action_calls == ["stop", "start"]
