import ipaddress
from uuid import uuid4

import pytest

from apps.nodes.models import NodeResource
from apps.operations.handlers import handle_operation
from apps.operations.services import OperationService
from apps.subscriptions.models import AccessProfile
from apps.subscriptions.publishing import Publisher, publishable_addresses
from apps.subscriptions.tokens import TokenService
from providers.base import Address

from ..test_node_bootstrap import _BootstrapRuntime, _provisioned
from ..test_node_lifecycle import make_node_action
from . import test_google_health as google
from . import test_google_recovery as recovery
from . import test_periodic_health as health

pytestmark = pytest.mark.django_db
pool, dual = health.pool, google.dual
sync = recovery.sync
NEW = "192.0.2.87"
OTHER = "192.0.2.11"


def change_target(node, provider):
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags,
        addresses=(
            Address(NEW, 4, "dynamic", node.external_id),
            Address(google.V6, 6, "dynamic", node.external_id),
        ),
    )


@pytest.mark.parametrize("first", ["FAILED", "UNAVAILABLE"])
def test_new_ipv4_waits_for_first_success(pool, dual, admin, first):
    node, _, sub = pool
    lifecycle, provider, answers, _ = dual
    change_target(node, provider)
    answers[NEW] = (first, None)
    health.periodic(admin, node, lifecycle)
    assert google.published(sub) == {OTHER}
    assert google.checks(node)[NEW]["withdrawn"]
    answers[NEW] = ("UNAVAILABLE", None)
    health.periodic(admin, node, lifecycle)
    assert not publishable_addresses(node)
    answers[NEW] = ("PASSED", 45)
    health.periodic(admin, node, lifecycle)
    assert google.published(sub) == {NEW, google.V6, OTHER}
    answers[NEW] = ("FAILED", None)
    health.periodic(admin, node, lifecycle)
    assert NEW in google.published(sub)


def test_manual_refresh_cannot_republish_unverified_address(pool, dual, admin):
    node, _, sub = pool
    lifecycle, provider, answers, probe = dual
    change_target(node, provider)
    op = make_node_action(admin, node, "refresh")
    lifecycle.refresh(node.pk, operation_id=op.pk)
    probe.assert_not_called()
    assert google.published(sub) == {OTHER}
    Publisher.publish(sub.pk)
    assert google.published(sub) == {OTHER}
    answers[NEW] = ("PASSED", 10)
    health.periodic(admin, node, lifecycle)
    assert google.published(sub) == {OTHER, NEW, google.V6}


def test_start_verifies_new_address_before_publishing(pool, dual, admin, sync):
    node, _, sub = pool
    lifecycle, provider, answers, probe = dual
    stop = make_node_action(admin, node, "stop")
    lifecycle.dispatch("stop", node.pk, operation_id=stop.pk)
    provider.addresses_after_lifecycle_write = (
        Address(NEW, 4, "dynamic", node.external_id),
    )
    answers[NEW] = ("UNAVAILABLE", None)
    start = make_node_action(admin, node, "start")
    lifecycle.dispatch("start", node.pk, operation_id=start.pk)
    assert probe.call_count == 1
    assert google.published(sub) == {OTHER}
    assert provider.action_calls == ["stop", "start"]
    answers[NEW] = ("PASSED", 45)
    recovery._retry(start, node, lifecycle)
    assert start.status == "SUCCEEDED"
    assert google.published(sub) == {OTHER, NEW}
    assert provider.action_calls == ["stop", "start"]


@pytest.mark.parametrize("ipv4", ["PASSED", "FAILED", "UNAVAILABLE"])
def test_bootstrap_filters_addresses_and_rechecks_later(
    prepared_node, monkeypatch, settings, admin, ipv4,
):
    settings.XRAY_GOOGLE_CHECK_ENABLED = True
    node, create = prepared_node
    _provisioned(node, create)
    node.addresses = [
        {"value": value, "family": family, "kind": "dynamic", "resource_id": node.external_id}
        for value, family in [(google.V4, 4), (google.V6, 6)]
    ]
    node.save(update_fields=["addresses"])
    NodeResource.objects.create(
        node=node, kind="instance", external_id=node.external_id, cost_status="ACTIVE",
        ownership_tags={
            "xray-manager": "true", "xray-node": str(node.pk),
            "xray-operation": str(node.operation_key),
        },
    )
    for cls in (ipaddress.IPv4Address, ipaddress.IPv6Address):
        monkeypatch.setattr(cls, "is_global", property(lambda ip: True))
    answers = {google.V4: (ipv4, None), google.V6: ("UNAVAILABLE", None)}
    monkeypatch.setattr(
        "apps.nodes.google_health.probe_google", lambda address, _: answers[address],
    )
    monkeypatch.setattr("apps.nodes.bootstrap.get_bootstrap_runtime", _BootstrapRuntime)
    profile = AccessProfile.objects.create(name="address-gate")
    TokenService.issue(profile.pk)
    op = OperationService.submit(
        kind="node.bootstrap", target_id=node.pk,
        params={"region": node.region, "account_id": str(node.cloud_account_id)},
        key=uuid4(), preview_id=None, admin=admin,
        cloud_credential_version=node.cloud_credential_version,
    )
    handle_operation(str(op.pk))
    node.refresh_from_db()
    op.refresh_from_db()
    sub = profile.subscription
    sub.refresh_from_db()
    assert op.status == "SUCCEEDED" and node.provisioning_state == "READY"
    if ipv4 == "PASSED":
        assert google.published(sub) == {google.V4}
    else:
        assert not sub.current_revision_id and node.health_state != "HEALTHY"
    lifecycle, provider = health.runtime(node, lambda _: health.OK)
    provider.instances[node.external_id] = provider._instance(
        node.external_id, node.resources.get(kind="instance").ownership_tags,
        addresses=(
            Address(google.V4, 4, "dynamic", node.external_id),
            Address(google.V6, 6, "dynamic", node.external_id),
        ),
    )
    answers[google.V4] = answers[google.V6] = ("PASSED", 40)
    health.periodic(admin, node, lifecycle)
    assert google.published(sub) == {google.V4, google.V6}
