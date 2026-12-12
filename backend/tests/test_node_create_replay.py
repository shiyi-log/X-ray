from unittest.mock import Mock, call
from uuid import uuid4

import pytest

from apps.nodes.lifecycle import NodeLifecycle
from apps.nodes.models import ManagedNode, NodePool
from apps.operations.models import Operation, OutboxEvent
from common.errors import DomainError
from providers.aws_lightsail import AwsLightsailProvider

from .test_node_refresh_api import _client_for_admin

pytestmark = pytest.mark.django_db


def _submit(client, key, **payload):
    return client.post(
        "/api/v1/nodes/", payload, format="json", HTTP_IDEMPOTENCY_KEY=str(key)
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("account_id", "00000000-0000-4000-8000-000000000001"),
        ("region", "ap-northeast-1"),
        ("plan_id", "large"),
        ("image_id", "ubuntu"),
    ],
)
def test_node_create_conflicts_on_changed_request(prepared_node, admin, field, value):
    node, operation = prepared_node
    payload = {
        "account_id": str(node.cloud_account_id),
        "region": node.region,
        "plan_id": node.plan_id,
        "image_id": node.image_id,
        field: value,
    }
    response = _submit(_client_for_admin(admin), operation.idempotency_key, **payload)

    assert response.status_code == 409
    assert response.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert ManagedNode.objects.count() == 1
    assert Operation.objects.count() == 1
    assert OutboxEvent.objects.count() == 1


def test_node_create_replays_legacy_operation_without_rewriting_hash(prepared_node, admin):
    node, operation = prepared_node
    old_hash = operation.request_hash
    NodePool.objects.update(allow_create=False)
    response = _submit(
        _client_for_admin(admin),
        operation.idempotency_key,
        account_id=str(node.cloud_account_id),
        plan_id=node.plan_id,
        image_id=node.image_id,
    )

    assert response.status_code == 202
    assert response.json()["operation_id"] == str(operation.pk)
    operation.refresh_from_db()
    assert operation.request_hash == old_hash
    assert "source" not in operation.params
    assert OutboxEvent.objects.count() == 1


def test_manual_node_create_normalizes_request_and_replays_once(admin, cloud_account):
    pool = NodePool.objects.create(name="primary", region="us-east-1", quota=1)
    client = _client_for_admin(admin)
    key = uuid4()
    payload = {
        "account_id": str(cloud_account.pk),
        "region": pool.region,
        "plan_id": "nano",
        "image_id": "debian-12",
    }
    first = _submit(client, key, **{k: f" {v} " for k, v in payload.items()})
    assert first.status_code == 202
    assert _submit(client, key, **payload).json() == first.json()
    assert Operation.objects.get().params == {
        **payload, "source": "manual", "pool_id": str(pool.pk)
    }
    node = ManagedNode.objects.get()
    assert (node.plan_id, node.image_id) == ("nano", "debian-12")
    assert OutboxEvent.objects.count() == 1
    changed = _submit(client, key, **{**payload, "image_id": "ubuntu"})
    assert changed.status_code == 409
    assert changed.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_create_adopts_lightsail_instance_on_later_page(prepared_node):
    node, operation = prepared_node
    request = NodeLifecycle._request(node, operation)
    tags = [{"key": key, "value": value} for key, value in request.tags.items()]
    sdk = Mock()
    sdk.get_instances.side_effect = [
        {"instances": [{"name": "other", "tags": tags}], "nextPageToken": "second"},
        {"instances": [{"name": request.name, "tags": tags}]},
    ]
    provider = AwsLightsailProvider(
        NodeLifecycle._account_ref(node), node.region, lightsail_client=sdk, sts_client=Mock()
    )
    lifecycle = NodeLifecycle(provider_factory=lambda candidate, authorizer: provider)
    lifecycle.create(node.pk, operation_id=operation.pk)

    node.refresh_from_db()
    operation.refresh_from_db()
    assert sdk.get_instances.call_args_list == [call(), call(pageToken="second")]
    assert operation.status == "SUCCEEDED"
    assert operation.current_step == "cloud.reconcile"
    assert operation.steps.filter(name=operation.current_step, status="SUCCEEDED").exists()
    assert node.external_id == request.name
    sdk.create_instances.assert_not_called()


def test_lightsail_request_lookup_checks_tag_and_rejects_partial_listing(prepared_node):
    node, operation = prepared_node
    request = NodeLifecycle._request(node, operation)
    sdk = Mock()
    provider = AwsLightsailProvider(
        NodeLifecycle._account_ref(node), node.region, lightsail_client=sdk, sts_client=Mock()
    )
    item = {"name": request.name, "tags": [{"key": "xray-operation", "value": "other"}]}
    sdk.get_instances.return_value = {"instances": [item]}
    assert not provider.find_instance_by_request(request, str(operation.idempotency_key))
    sdk.get_instances.side_effect = [
        {"instances": [item], "nextPageToken": "second"},
        {"instances": [], "nextPageToken": "second"},
    ]
    with pytest.raises(DomainError) as caught:
        provider.find_instance_by_request(request, str(operation.idempotency_key))
    assert caught.value.code == "CLOUD_INVENTORY_PAGINATION_INVALID"
