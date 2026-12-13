import pytest
import yaml

from apps.nodes.models import ManagedNode, NodeProtocol
from apps.operations.services import OperationService
from apps.subscriptions.access import AccessService
from apps.subscriptions.models import AccessProfile, NodeCredential, SubscriptionRevision
from apps.subscriptions.publishing import Publisher, decrypt_payload
from apps.subscriptions.tokens import TokenService
from providers.base import Address

from ..test_node_automation import _publish_subscription_on_nodes, _ready_node, _sibling
from ..test_node_lifecycle import make_lifecycle, make_node_action

pytestmark = pytest.mark.django_db


def _published_nodes(subscription):
    subscription.refresh_from_db()
    revision = subscription.current_revision
    assert revision.usable
    return {entry["node_id"] for entry in revision.node_versions.values()}


@pytest.mark.parametrize("recovered_ip", ["192.0.2.10", "192.0.2.99"])
def test_reboot_retry_restores_dropped_node_once(prepared_node, admin, monkeypatch, recovered_ip):
    node, _ = prepared_node
    _ready_node(node)
    sibling = _sibling(node, "other")
    subscription = _publish_subscription_on_nodes("recovery", [node, sibling])
    assert _published_nodes(subscription) == {str(node.pk), str(sibling.pk)}
    initial_epoch = subscription.token_epoch
    action = make_node_action(admin, node, "reboot")
    healthy = {"accepted": True, "fresh_connection": True, "positive_control": True}
    responses = iter([{}, healthy])
    lifecycle, _ = make_lifecycle(node, health_probe=lambda _: next(responses))
    provider = lifecycle.provider_for(node, None)
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags
    )
    monkeypatch.setattr("apps.nodes.lifecycle.INSTANCE_READBACK_POLL_INTERVAL_SECONDS", 0)

    lifecycle.dispatch("reboot", node.pk, operation_id=action.pk)
    action.refresh_from_db()
    assert action.status == "NEEDS_RECONCILIATION"
    assert _published_nodes(subscription) == {str(sibling.pk)}
    assert action.result["subscription_publication_failures"] == 0

    OperationService.retry(action.pk, admin=admin)
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags,
        addresses=(Address(recovered_ip, 4, "dynamic", node.external_id),),
    )
    lifecycle.dispatch("reboot", node.pk, operation_id=action.pk)
    action.refresh_from_db()
    assert action.status == "SUCCEEDED"
    assert provider.action_calls == ["reboot"]
    assert _published_nodes(subscription) == {str(node.pk), str(sibling.pk)}
    assert subscription.token_epoch == initial_epoch
    assert action.result["subscriptions_published"] == 1
    assert any(
        entry["node_id"] == str(node.pk) and entry["host"] == recovered_ip
        for entry in subscription.current_revision.node_versions.values()
    )
    assert Publisher.refresh_node_address(node.pk) == {"published": 0, "failed": 0}
    assert subscription.revisions.count() == 3


def test_recovery_publish_failure_keeps_healthy_fallback_and_retries(prepared_node, monkeypatch):
    node, _ = prepared_node
    _ready_node(node)
    sibling = _sibling(node, "other")
    subscription = _publish_subscription_on_nodes("recovery", [node, sibling])
    ManagedNode.objects.filter(pk=node.pk).update(health_state="UNHEALTHY")
    Publisher.refresh_node_address(node.pk)
    assert _published_nodes(subscription) == {str(sibling.pk)}
    ManagedNode.objects.filter(pk=node.pk).update(health_state="HEALTHY")
    with monkeypatch.context() as patch:
        def unavailable(*args, **kwargs):
            raise ValueError("模拟渲染失败")

        patch.setattr("apps.subscriptions.publishing.render_subscription", unavailable)
        assert Publisher.refresh_node_address(node.pk) == {"published": 0, "failed": 1}
    assert _published_nodes(subscription) == {str(sibling.pk)}
    assert Publisher.refresh_node_address(node.pk) == {"published": 1, "failed": 0}
    assert _published_nodes(subscription) == {str(node.pk), str(sibling.pk)}


@pytest.mark.parametrize("blocked", ["revoked", "frozen", "unapplied", "removed"])
def test_recovery_skips_ineligible_assignment(prepared_node, blocked):
    node, _ = prepared_node
    _ready_node(node)
    sibling = _sibling(node, "other")
    subscription = _publish_subscription_on_nodes("recovery", [node, sibling])
    ManagedNode.objects.filter(pk=node.pk).update(health_state="UNHEALTHY")
    Publisher.refresh_node_address(node.pk)
    assert _published_nodes(subscription) == {str(sibling.pk)}
    ManagedNode.objects.filter(pk=node.pk).update(health_state="HEALTHY")
    if blocked == "revoked":
        TokenService.disable(subscription.pk)
    elif blocked == "frozen":
        AccessProfile.objects.filter(pk=subscription.profile_id).update(publishing_frozen=True)
    elif blocked == "unapplied":
        NodeCredential.objects.filter(node=node).update(applied_generation=0)
    else:
        NodeProtocol.objects.filter(node=node).update(enabled=False)
    assert Publisher.refresh_node_address(node.pk) == {"published": 0, "failed": 0}
    assert subscription.revisions.count() == 2


@pytest.mark.parametrize("legacy", [False, True])
def test_repeated_health_does_not_overwrite_unchanged_revision_but_protocol_change_does(
    publishable_subscription, legacy,
):
    _, subscription, node, credential = publishable_subscription
    revision = Publisher.publish(subscription.pk)
    if legacy:
        # 模拟旧版本元数据，仅在隔离测试记录上还原历史格式。
        fields = {
            "node_id", "credential_ref", "credential_version", "applied_generation",
            "address_family", "host",
        }
        SubscriptionRevision.objects.filter(pk=revision.pk).update(
            node_versions={
                key: {field: value[field] for field in fields}
                for key, value in revision.node_versions.items()
            }
        )
    assert Publisher.refresh_node_address(node.pk) == {"published": 0, "failed": 0}
    assert Publisher.publish_for_node(node.pk) == {"published": 0, "failed": 0}
    NodeProtocol.objects.filter(pk=credential.protocol_id).update(port=8443)
    assert Publisher.refresh_node_address(node.pk) == {"published": 1, "failed": 0}
    subscription.refresh_from_db()
    document = yaml.safe_load(decrypt_payload(subscription.current_revision, "mihomo"))
    assert document["proxies"][0]["port"] == 8443
    assert document["proxies"][0]["name"] == f"192.0.2.50:8443-{node.deterministic_name}"
    assert subscription.revisions.count() == 2


def test_sync_retries_failed_publication_only_without_reapplying_generation(
    ready_node, admin, monkeypatch,
):
    ready_node.raw_cloud_state = "running"
    ready_node.save(update_fields=["raw_cloud_state"])
    for port, transport in ((21113, "ws"), (21114, "tcp")):
        NodeProtocol.objects.create(
            node=ready_node, protocol="vless", port=port, transport=transport
        )
    profile = AccessProfile.objects.create(name="published-on-retry")
    TokenService.issue(profile.pk)
    (operation,) = AccessService.assign(profile.pk, admin=admin)
    monkeypatch.setattr(
        "apps.nodes.probes.configured_health_probe",
        lambda: lambda _: {"accepted": True, "fresh_connection": True, "positive_control": True},
    )

    class Transport:
        calls = 0

        def apply(self, request):
            self.calls += 1
            return {
                "applied_generation": request["generation"],
                "config_test_passed": True,
                "service_restarted": True,
            }

    transport = Transport()
    with monkeypatch.context() as patch:
        patch.setattr(Publisher, "publish_for_node", lambda _: {"published": 0, "failed": 1})
        AccessService.sync(operation.pk, transport_factory=lambda _: transport)
    operation.refresh_from_db()
    assert operation.status == "NEEDS_RECONCILIATION"
    assert operation.result["subscription_publication_failures"] == 1
    OperationService.retry(operation.pk, admin=admin)
    AccessService.sync(operation.pk, transport_factory=lambda _: transport)
    operation.refresh_from_db()
    assert operation.status == "SUCCEEDED"
    assert operation.result["subscription_publication_failures"] == 0
    assert transport.calls == 1
    document = yaml.safe_load(decrypt_payload(profile.subscription.current_revision, "mihomo"))
    names = document["proxy-groups"][0]["proxies"]
    assert set(names) == {
        f"192.0.2.50:21113-{ready_node.deterministic_name}",
        f"192.0.2.50:21114-{ready_node.deterministic_name}",
    }
    assert {item["port"] for item in document["proxies"]} == {21113, 21114}
    assert names == [item["name"] for item in document["proxies"]]
