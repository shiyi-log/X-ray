import ipaddress
import json
from unittest.mock import MagicMock

import pytest

from apps.nodes import bootstrap_runtime
from apps.nodes.bootstrap import BOOTSTRAP_PROTOCOL
from apps.nodes.models import NodeProtocol
from apps.nodes.probes import run_node_health_probe
from apps.subscriptions.credentials import CredentialService
from apps.subscriptions.models import AccessProfile
from apps.subscriptions.tokens import TokenService

from .test_node_automation import _ready_node


@pytest.fixture
def assigned_endpoint(prepared_node, monkeypatch):
    node = _ready_node(prepared_node[0])
    node.addresses = [
        {"family": 6, "value": "2001:db8::10", "resource_id": node.external_id},
        {"family": 4, "value": "192.0.2.10", "resource_id": node.external_id},
    ]
    node.save(update_fields=["addresses"])
    protocol = NodeProtocol.objects.create(node=node, **BOOTSTRAP_PROTOCOL)
    profile = AccessProfile.objects.create(name="probe")
    TokenService.issue(profile.pk)
    (credential,) = CredentialService.rotate(
        node.pk, profile_ids=[profile.pk], protocol_ids=[protocol.pk]
    )
    node.refresh_from_db()
    node.applied_generation = node.desired_generation
    node.save(update_fields=["applied_generation"])
    credential.applied_generation = node.applied_generation
    credential.save(update_fields=["applied_generation"])

    # 只在隔离测试中将示例地址视为公网地址，所有网络操作均替换为模拟对象。
    monkeypatch.setattr(
        ipaddress.IPv4Address, "is_global", property(lambda ip: str(ip) == "192.0.2.10")
    )
    connection = MagicMock()
    connection.getpeername.return_value = ("192.0.2.10", 22)
    monkeypatch.setattr(bootstrap_runtime, "_ssh_transport", lambda node: connection)
    result = {"accepted": True, "positive_control": True, "fresh_connection": True}
    monkeypatch.setattr(
        bootstrap_runtime, "_exec", lambda *args, **kwargs: (0, json.dumps(result).encode())
    )
    connect = MagicMock()
    monkeypatch.setattr("socket.create_connection", connect)
    return node, connection, connect, result


def test_dual_stack_requires_public_ipv4_and_local_service(assigned_endpoint):
    node, connection, connect, result = assigned_endpoint
    status, state, evidence, _ = run_node_health_probe(node, bootstrap_runtime.health_probe)
    assert (status, state, evidence) == ("CONFIRMED", "HEALTHY", result)
    connect.assert_called_once_with(("192.0.2.10", 8388), timeout=3)
    connect.return_value.__exit__.assert_called_once()
    connection.close.assert_called_once()

    result["positive_control"] = False
    assert run_node_health_probe(node, bootstrap_runtime.health_probe)[:2] == (
        "FAILED", "UNHEALTHY"
    )


@pytest.mark.parametrize("failure", [TimeoutError, ConnectionRefusedError])
def test_failed_public_connect_cannot_be_masked_by_loopback(assigned_endpoint, failure):
    node, connection, connect, _ = assigned_endpoint
    connect.side_effect = failure
    assert run_node_health_probe(node, bootstrap_runtime.health_probe)[:2] == (
        "FAILED", "UNHEALTHY"
    )
    connect.assert_called_once()
    connection.close.assert_called_once()


@pytest.mark.parametrize("case", ["private", "foreign", "unowned", "stale", "wrong-port"])
def test_unverified_endpoint_is_never_contacted(assigned_endpoint, case):
    node, connection, connect, _ = assigned_endpoint
    if case == "private":
        connection.getpeername.return_value = ("127.0.0.1", 22)
        node.addresses[1]["value"] = "127.0.0.1"
    elif case == "foreign":
        node.addresses[1]["resource_id"] = "other-instance"
    elif case == "unowned":
        node.resources.update(ownership_tags={})
    elif case == "stale":
        node.addresses[1]["value"] = "192.0.2.11"
    else:
        node.protocols.update(port=8443)
    node.save(update_fields=["addresses"])
    assert run_node_health_probe(node, bootstrap_runtime.health_probe)[:2] == (
        "FAILED", "UNHEALTHY"
    )
    connect.assert_not_called()
