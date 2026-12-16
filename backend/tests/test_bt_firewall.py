from dataclasses import replace
from unittest.mock import Mock

import pytest

from apps.nodes.bootstrap import BOOTSTRAP_FIREWALL_RULES
from apps.nodes.bootstrap_runtime import firewall_rules_match, merge_firewall_rules
from apps.nodes.lifecycle import NodeLifecycle
from common.errors import DomainError
from providers.base import Address, FirewallRule

from .fakes import FakeCloudProvider
from .test_node_automation import _ready_node

V4 = FirewallRule("icmp", 8, 0, "0.0.0.0/0", "cidr", 4)
V6 = FirewallRule("icmpv6", 128, 0, "::/0", "cidr", 6)
SSH = FirewallRule("tcp", 22, 22, "192.0.2.0/24", "cidr", 4)
SERVICE = FirewallRule("tcp", 8388, 8388, "0.0.0.0/0", "cidr", 4)


def test_ping_is_family_specific_and_idempotent():
    v4 = merge_firewall_rules([SSH], BOOTSTRAP_FIREWALL_RULES)
    assert set(v4) == {SSH, SERVICE, replace(SERVICE, protocol="udp"), V4}
    dual = merge_firewall_rules(v4, BOOTSTRAP_FIREWALL_RULES, address_families={4, 6})
    assert V6 in dual and V4 in dual
    assert len(dual) == 7
    assert dual == merge_firewall_rules(dual, BOOTSTRAP_FIREWALL_RULES, address_families={4, 6})
    assert firewall_rules_match(dual, dual)


def test_preserve_existing_unrelated_and_wildcard_icmp():
    ping = replace(V4, port_to=-1)
    other = replace(V6, port_from=133)
    merged = merge_firewall_rules([SSH, ping, other], [], address_families={4, 6})
    assert set(merged) == {SSH, ping, other, V6}


@pytest.mark.parametrize("invalid", [
    replace(V4, port_from=-2), replace(V6, port_to=256), replace(V4, port_to=None),
    replace(V6, protocol="icmp"), replace(SSH, port_to=0), replace(SSH, port_from=-1),
])
def test_invalid_snapshot_not_replaced(invalid):
    with pytest.raises(DomainError):
        merge_firewall_rules([SSH, invalid], BOOTSTRAP_FIREWALL_RULES)


@pytest.fixture
def owner(prepared_node, monkeypatch):
    node = _ready_node(prepared_node[0])
    node.addresses = [{
        "resource_id": node.external_id, "family": 4, "kind": "dynamic", "value": "192.0.2.10",
    }]
    provider = FakeCloudProvider(NodeLifecycle._account_ref(node), node.region, authorizer=None)
    instance = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags,
    )
    provider.instances[node.external_id] = instance
    provider.firewalls[node.external_id] = [SSH, SERVICE]
    monkeypatch.setattr(NodeLifecycle, "_build_reader", lambda n: provider)
    return node, provider, instance


def test_ping_not_required_for_tcp_recovery(owner):
    from apps.nodes.bt_firewall import bt_firewall_ready

    node, provider, _ = owner
    assert bt_firewall_ready(node)
    provider.firewalls[node.external_id] = [V4, V6, SSH]
    assert not bt_firewall_ready(node)
    assert not provider.action_calls


@pytest.mark.parametrize("issue", [
    "udp", "restricted", "wrong_port", "wrong_family", "unknown", "tags",
    "stopped", "static", "changed", "extra", "local_static", "alias",
])
def test_bt_must_confirm_current_dynamic_address_ownership_and_public_tcp(owner, issue):
    from apps.nodes.bt_firewall import bt_firewall_ready

    node, provider, instance = owner
    rule_changes = {
        "udp": {"protocol": "udp"}, "restricted": {"source": "192.0.2.0/24"},
        "wrong_port": {"port_from": 80, "port_to": 80},
        "wrong_family": {"source": "::/0", "family": 6},
        "alias": {"source_kind": "provider_alias"},
    }
    if issue in rule_changes:
        provider.firewalls[node.external_id] = [replace(SERVICE, **rule_changes[issue])]
    elif issue == "unknown":
        provider.get_firewall = Mock(side_effect=TimeoutError())
    elif issue == "tags":
        instance = replace(instance, tags={})
    elif issue == "stopped":
        instance = replace(instance, state="stopped")
    elif issue == "local_static":
        node.addresses[0]["kind"] = "static"
    else:
        ip = Address("192.0.2.11", 4, "dynamic", node.external_id)
        options = {
            "static": (replace(ip, value="192.0.2.10", kind="static"),),
            "changed": (ip,), "extra": (*instance.addresses, ip),
        }
        instance = replace(instance, addresses=options[issue])
    provider.instances[node.external_id] = instance
    assert not bt_firewall_ready(node)
    assert not provider.action_calls
