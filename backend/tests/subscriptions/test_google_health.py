import ipaddress
from unittest.mock import Mock

import pytest

from apps.nodes.models import ManagedNode
from apps.nodes.serializers import node_representation
from apps.subscriptions.publishing import Publisher
from apps.subscriptions.serializers import subscription_representation
from providers.base import Address

from . import test_periodic_health as health

pytestmark = pytest.mark.django_db
pool = health.pool
V4, V6 = "192.0.2.10", "2001:db8::10"


def published(sub):
    sub.refresh_from_db()
    if not sub.current_revision.usable:
        return set()
    return {entry["host"] for entry in sub.current_revision.node_versions.values()}


def checks(node):
    return {c["address"]: c for c in node_representation(node)["google_checks"]}


@pytest.fixture
def dual(pool, settings, monkeypatch):
    settings.XRAY_GOOGLE_CHECK_ENABLED = True
    node, _, sub = pool
    lifecycle, provider = health.runtime(node, lambda _: health.OK)
    for cls in (ipaddress.IPv4Address, ipaddress.IPv6Address):
        monkeypatch.setattr(cls, "is_global", property(lambda ip: True))
    node.addresses.append(
        {"value": V6, "family": 6, "kind": "dynamic", "resource_id": node.external_id}
    )
    node.save(update_fields=["addresses"])
    Publisher.publish(sub.pk)
    provider.instances[node.external_id] = provider._instance(
        node.external_id,
        node.resources.get(kind="instance").ownership_tags,
        addresses=(Address(V4, 4, "dynamic", node.external_id),
                   Address(V6, 6, "dynamic", node.external_id)),
    )
    answers = {V4: ("PASSED", 95), V6: ("PASSED", 123)}
    probe = Mock(side_effect=lambda address, password: answers[address])
    monkeypatch.setattr("apps.nodes.google_health.probe_google", probe)
    return lifecycle, provider, answers, probe


def test_no_checks_before_first_poll(pool):
    assert node_representation(pool[0])["google_checks"] == []


def test_only_failed_ipv6_withdrawn_and_monitored_until_recovery(pool, dual, admin):
    bad, good = V6, V4
    node, _, sub = pool
    lifecycle, provider, answers, probe = dual
    initial = sub.revisions.count()
    answers[bad] = ("FAILED", None)
    for attempt in range(1, 4):
        op = health.periodic(admin, node, lifecycle)
        assert op.status == "SUCCEEDED" and node.health_state == "HEALTHY"
        current = checks(node)
        assert current[bad]["failures"] == attempt
        assert current[bad]["withdrawn"] is (attempt == 3)
        assert current[bad]["latency_ms"] is None
        assert current[good]["latency_ms"] == answers[good][1]
        assert current[good]["status"] == "PASSED"
        assert current[good]["checked_at"] and current[good]["failures"] == 0
        assert published(sub) == {"192.0.2.11", good} | ({bad} if attempt < 3 else set())
    assert sub.revisions.count() == initial + 1
    Publisher.publish(sub.pk)
    assert bad not in published(sub)
    answers[bad] = ("UNAVAILABLE", None)
    health.periodic(admin, node, lifecycle)
    assert checks(node)[bad]["withdrawn"] and bad not in published(sub)
    answers[bad] = ("PASSED", 91)
    op = health.periodic(admin, node, lifecycle)
    assert checks(node)[bad]["failures"] == 0
    assert not checks(node)[bad]["withdrawn"]
    assert published(sub) == {V4, V6, "192.0.2.11"}
    assert op.result["subscriptions_published"] == 1
    assert probe.call_count == 10 and not provider.action_calls


def test_all_addresses_out_then_last_subscription_recovers(pool, dual, admin):
    node, other, sub = pool
    lifecycle, _, answers, _ = dual
    ManagedNode.objects.filter(pk=other.pk).update(health_state="UNHEALTHY")
    Publisher.refresh_node_address(other.pk)
    answers[V4] = answers[V6] = ("FAILED", None)
    for _ in range(3):
        op = health.periodic(admin, node, lifecycle)
    assert op.result["subscription_publication_failures"] == 0
    assert not published(sub)
    assert subscription_representation(sub)["node_counts"]["ready"] == 0
    answers[V6] = ("PASSED", 88)
    health.periodic(admin, node, lifecycle)
    assert not published(sub) and node.health_state == "UNHEALTHY"
    answers[V4] = ("PASSED", 77)
    health.periodic(admin, node, lifecycle)
    assert published(sub) == {V4, V6}
    assert subscription_representation(sub)["node_counts"]["ready"] == 1


def test_ipv4_failure_marks_whole_node_and_blocks_even_passing_ipv6(pool, dual, admin):
    node, _, sub = pool
    lifecycle, provider, answers, _ = dual
    answers[V4] = ("FAILED", None)
    for _ in range(2):
        health.periodic(admin, node, lifecycle)
        assert node.health_state == "HEALTHY" and V6 in published(sub)
    failed = health.periodic(admin, node, lifecycle)
    assert (failed.status, node.health_state) == ("FAILED", "UNHEALTHY")
    assert all(item["withdrawn"] for item in checks(node).values())
    assert checks(node)[V6]["status"] == "PASSED"
    assert published(sub) == {"192.0.2.11"}
    assert subscription_representation(sub)["node_counts"]["ready"] == 1
    answers[V4] = ("UNAVAILABLE", None)
    health.periodic(admin, node, lifecycle)
    assert node.health_state == "UNHEALTHY" and published(sub) == {"192.0.2.11"}
    answers[V4] = ("PASSED", 42)
    ok = health.periodic(admin, node, lifecycle)
    assert (ok.status, node.health_state) == ("SUCCEEDED", "HEALTHY")
    assert published(sub) == {V4, V6, "192.0.2.11"}
    assert not provider.action_calls


def test_core_health_failure_still_withdraws_entire_node(pool, dual, admin):
    node, _, sub = pool
    lifecycle, _, _, probe = dual
    lifecycle.health_probe = lambda _: {}
    health.periodic(admin, node, lifecycle)
    assert node.health_state == "UNHEALTHY" and published(sub) == {"192.0.2.11"}
    assert probe.call_count == 2


@pytest.mark.parametrize("change", ["addresses", "credential"])
def test_changed_target_during_google_probe_drops_result(pool, dual, admin, change):
    from apps.nodes.google_health import managed_credentials

    node, _, sub = pool
    lifecycle, _, _, probe = dual
    before = sub.revisions.count()

    def stale(*_):
        if change == "addresses":
            ManagedNode.objects.filter(pk=node.pk).update(addresses=[])
        else:
            managed_credentials(node).update(applied_generation=0)
        return "FAILED", None

    probe.side_effect = stale
    op = health.periodic(admin, node, lifecycle)
    assert op.result["health_probe_status"] == "STALE"
    assert not node.google_probe_state
    assert sub.revisions.count() == before


def test_only_matching_node_public_ip_family_is_probed(pool, dual):
    from apps.nodes.google_health import measure_google

    node, _, _ = pool
    node.addresses = [
        {"resource_id": node.external_id, "family": 6, "value": V4},
        {"resource_id": "other", "family": 6, "value": V6},
        {"resource_id": node.external_id, "family": 4, "value": "invalid"},
    ]
    assert not measure_google(node).results
    assert not dual[3].called


def test_new_unmeasured_ipv6_cannot_bypass_whole_server_withdrawal(pool, dual, admin):
    from apps.subscriptions.publishing import publishable_addresses

    node, _, _ = pool
    lifecycle, _, answers, _ = dual
    answers[V4] = ("FAILED", None)
    for _ in range(3):
        health.periodic(admin, node, lifecycle)
    node.addresses.append({
        "resource_id": node.external_id, "family": 6, "value": "2001:db8::99", "kind": "dynamic",
    })
    assert publishable_addresses(node) == []
