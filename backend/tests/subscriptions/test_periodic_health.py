import pytest

from apps.nodes.bootstrap import BOOTSTRAP_PROTOCOL
from apps.nodes.models import ManagedNode, NodeProtocol
from apps.subscriptions.credentials import CredentialService
from apps.subscriptions.models import AccessProfile
from apps.subscriptions.publishing import Publisher
from apps.subscriptions.tokens import TokenService
from providers.base import Address

from ..test_node_automation import _ready_node, _sibling
from ..test_node_lifecycle import make_lifecycle, make_node_action
from .test_node_reconciliation import trusted_health
from .test_node_recovery import _published_nodes

pytestmark = pytest.mark.django_db
OK = {"accepted": True, "positive_control": True, "fresh_connection": True}


@pytest.fixture
def pool(prepared_node, monkeypatch):
    monkeypatch.setattr("apps.nodes.lifecycle.INSTANCE_READBACK_POLL_INTERVAL_SECONDS", 0)
    node = _ready_node(prepared_node[0])
    other = _sibling(node, "other")
    profile = AccessProfile.objects.create(name="health")
    TokenService.issue(profile.pk)
    subscription = profile.subscription
    for n, ip in [(node, "192.0.2.10"), (other, "192.0.2.11")]:
        protocol = NodeProtocol.objects.create(node=n, **BOOTSTRAP_PROTOCOL)
        credential = CredentialService.rotate(
            n.pk, profile_ids=[profile.pk], protocol_ids=[protocol.pk]
        )[0]
        n.refresh_from_db()
        n.addresses = [
            {"value": ip, "family": 4, "kind": "dynamic", "resource_id": n.external_id}
        ]
        n.applied_generation = n.desired_generation
        n.save(update_fields=["addresses", "applied_generation"])
        credential.applied_generation = credential.desired_generation
        credential.save(update_fields=["applied_generation"])
        trusted_health(n)
    Publisher.publish(subscription.pk)
    return node, other, subscription


def runtime(node, probe):
    lifecycle, _ = make_lifecycle(node, health_probe=probe)
    provider = lifecycle.provider_for(node, None)
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags
    )
    return lifecycle, provider


def periodic(admin, node, lifecycle):
    op = make_node_action(admin, node, "refresh")
    op.params["check_health"] = True
    op.save(update_fields=["params"])
    lifecycle.refresh(node.pk, operation_id=op.pk)
    op.refresh_from_db()
    node.refresh_from_db()
    return op


def test_periodic_health_withdraws_and_recovers_without_address_change(pool, admin):
    node, other, sub = pool
    lifecycle, provider = runtime(node, lambda _: {})
    failed = periodic(admin, node, lifecycle)
    assert (node.health_state, failed.result["health_probe_status"]) == ("UNHEALTHY", "FAILED")
    assert _published_nodes(sub) == {str(other.pk)}
    lifecycle.health_probe = lambda _: OK
    recovered = periodic(admin, node, lifecycle)
    assert recovered.result["health_probe_status"] == "CONFIRMED"
    assert _published_nodes(sub) == {str(node.pk), str(other.pk)}
    assert periodic(admin, node, lifecycle).result["subscriptions_published"] == 0
    assert sub.revisions.count() == 3
    assert provider.action_calls == []


def test_one_transient_failure_preserves_current_revision(pool, admin):
    node, other, sub = pool
    answers = iter([{}, OK])
    lifecycle, _ = runtime(node, lambda _: next(answers))
    op = periodic(admin, node, lifecycle)
    assert op.result["health_probe_status"] == "CONFIRMED"
    assert sub.revisions.count() == 1
    assert node.health_state == "HEALTHY"


def test_changed_generation_during_probe_cannot_publish(pool, admin):
    node, _, sub = pool

    def changed(candidate):
        ManagedNode.objects.filter(pk=node.pk).update(desired_generation=node.applied_generation + 1)
        return OK

    lifecycle, _ = runtime(node, changed)
    op = periodic(admin, node, lifecycle)
    assert op.result["health_probe_status"] == "STALE"
    assert sub.revisions.count() == 1


def test_stop_with_retained_ip_and_start_waits_for_health(pool, admin):
    node, other, sub = pool
    lifecycle, provider = runtime(node, lambda _: {})
    stop = make_node_action(admin, node, "stop")
    lifecycle.dispatch("stop", node.pk, operation_id=stop.pk)
    stop.refresh_from_db()
    assert stop.status == "SUCCEEDED" and not stop.result["addresses_changed"]
    assert _published_nodes(sub) == {str(other.pk)}
    provider.addresses_after_lifecycle_write = (
        Address("192.0.2.99", 4, "dynamic", node.external_id),
    )
    start = make_node_action(admin, node, "start")
    lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    start.refresh_from_db()
    assert start.result["health_probe_status"] == "FAILED"
    assert _published_nodes(sub) == {str(other.pk)}
    assert provider.action_calls == ["stop", "start"]


def test_new_ip_unavailable_probe_withdraws_old_address_until_verified(pool, admin, monkeypatch):
    node, other, sub = pool
    lifecycle, provider = runtime(node, None)
    monkeypatch.setattr("apps.nodes.probes.configured_health_probe", lambda: None)
    provider.instances[node.external_id] = provider._instance(
        node.external_id,
        node.resources.get(kind="instance").ownership_tags,
        addresses=(Address("192.0.2.88", 4, "dynamic", node.external_id),),
    )
    op = periodic(admin, node, lifecycle)
    assert op.result["health_probe_status"] == "UNAVAILABLE"
    assert node.health_state == "UNKNOWN"
    assert _published_nodes(sub) == {str(other.pk)}
    lifecycle.health_probe = lambda _: OK
    periodic(admin, node, lifecycle)
    assert _published_nodes(sub) == {str(node.pk), str(other.pk)}
    assert {v["host"] for v in sub.current_revision.node_versions.values()} == {
        "192.0.2.88", "192.0.2.11"
    }


def test_other_protocol_returns_on_running_without_duplicate_health_check(prepared_node, admin):
    from ..test_node_automation import _publish_subscription_on_nodes

    node = _ready_node(prepared_node[0])
    other = _sibling(node, "other")
    sub = _publish_subscription_on_nodes("legacy", [node, other])
    lifecycle, provider = runtime(node, lambda _: pytest.fail("不应探测其他协议"))
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags, state="stopped"
    )
    periodic(admin, node, lifecycle)
    assert _published_nodes(sub) == {str(other.pk)}
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags
    )
    periodic(admin, node, lifecycle)
    assert _published_nodes(sub) == {str(node.pk), str(other.pk)}


def test_healthy_poll_avoids_republishing_unchanged_service(pool, admin, monkeypatch):
    node, _, _ = pool
    lifecycle, _ = runtime(node, lambda _: OK)
    monkeypatch.setattr(
        Publisher, "refresh_node_address", lambda *a, **kw: pytest.fail("不应重复锁定订阅")
    )
    op = periodic(admin, node, lifecycle)
    assert op.result["health_probe_status"] == "CONFIRMED"


def test_last_down_endpoint_expires_revision_and_recovers_on_next_poll(pool, admin):
    node, other, sub = pool
    ManagedNode.objects.filter(pk=other.pk).update(health_state="UNHEALTHY")
    Publisher.refresh_node_address(other.pk)
    assert _published_nodes(sub) == {str(node.pk)}
    lifecycle, provider = runtime(node, lambda _: {})
    failed = periodic(admin, node, lifecycle)
    assert failed.status == "FAILED"
    assert failed.error_code == "NODE_HEALTH_PROBE_FAILED"
    sub.refresh_from_db()
    assert not sub.current_revision.usable
    lifecycle.health_probe = lambda _: OK
    assert periodic(admin, node, lifecycle).status == "SUCCEEDED"
    assert _published_nodes(sub) == {str(node.pk)}
    assert not provider.action_calls


def test_publication_failure_cannot_block_later_polls(pool, admin, monkeypatch):
    node, other, sub = pool
    lifecycle, _ = runtime(node, lambda _: {})
    periodic(admin, node, lifecycle)
    assert _published_nodes(sub) == {str(other.pk)}
    lifecycle.health_probe = lambda _: OK
    with monkeypatch.context() as patch:
        patch.setattr(
            Publisher, "refresh_node_address", lambda *a, **kw: {"published": 0, "failed": 1}
        )
        partial = periodic(admin, node, lifecycle)
    assert partial.status == "FAILED"
    assert partial.error_code == "SUBSCRIPTION_ADDRESS_REFRESH_PARTIAL"
    assert periodic(admin, node, lifecycle).result["subscriptions_published"] == 1
    assert _published_nodes(sub) == {str(node.pk), str(other.pk)}
