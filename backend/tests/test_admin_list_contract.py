from uuid import uuid4

import pytest
from jsonschema import Draft7Validator

from apps.nodes.models import ManagedNode
from apps.nodes.quota import release_quota
from common.regions import DEFAULT_REGION
from config.openapi import inject_contract
from providers.capabilities import capabilities_for

from .test_node_refresh_api import _client_for_admin


@pytest.mark.django_db
@pytest.mark.parametrize("missing", [25, 100])
def test_node_list_filters_before_pagination_and_counts_missing_in_scope(
    admin, prepared_node, missing
):
    client = _client_for_admin(admin)
    node, _ = prepared_node
    ManagedNode.objects.bulk_create(
        [
            ManagedNode(
                pool=node.pool,
                cloud_account=node.cloud_account,
                cloud_credential_version=node.cloud_credential_version,
                region=node.region,
                plan_id=node.plan_id,
                image_id=node.image_id,
                deterministic_name=f"absent-{index}",
                operation_key=uuid4(),
                observation_error="RESOURCE_NOT_FOUND",
                security_state="MAINTENANCE" if index == 0 else "OPEN",
            )
            for index in range(missing)
        ]
    )
    path = "/api/v1/nodes/"
    visible = client.get(path, {"include_missing": "false"}).json()
    assert visible["total"] == 1
    assert visible["missing_count"] == missing
    assert [item["id"] for item in visible["items"]] == [str(node.pk)]

    # 省略筛选项的旧客户端仍能遍历所有未删除的节点，包括云端暂时找不到的节点。
    first = client.get(path).json()
    assert first["total"] == missing + 1 and len(first["items"]) == 25
    assert first["missing_count"] == missing
    last = client.get(path, {"page": missing // 25 + 1, "include_missing": "true"}).json()
    assert last["total"] == missing + 1 and last["missing_count"] == missing
    assert [item["id"] for item in last["items"]] == [str(node.pk)]
    scoped = client.get(path, {"security_state": "OPEN", "include_missing": "false"}).json()
    assert scoped["total"] == 1 and scoped["missing_count"] == missing - 1


@pytest.mark.django_db
@pytest.mark.parametrize("observation_error", ["", "RESOURCE_NOT_FOUND"])
def test_deleted_node_stays_out_of_lists_but_keeps_historical_detail(
    admin, prepared_node, observation_error
):
    client = _client_for_admin(admin)
    node, _ = prepared_node
    node.raw_cloud_state = "NOT_FOUND" if observation_error else "RUNNING"
    node.observation_error = observation_error
    node.save(update_fields=["raw_cloud_state", "observation_error"])
    release_quota(node.pk, cloud_absence_confirmed=True)

    for query in ({}, {"include_missing": "false"}, {"include_missing": "true"}):
        page = client.get("/api/v1/nodes/", query).json()
        assert page["total"] == 0
        assert page["missing_count"] == 0
        assert page["items"] == []
    detail = client.get(f"/api/v1/nodes/{node.pk}/")
    assert detail.status_code == 200
    assert detail.json()["desired_state"] == "DELETED"


@pytest.mark.django_db
def test_overview_excludes_deleted_nodes_but_keeps_unconfirmed_missing(admin, prepared_node):
    client = _client_for_admin(admin)
    node, _ = prepared_node
    node.observation_error = "RESOURCE_NOT_FOUND"
    node.save(update_fields=["observation_error"])
    assert client.get("/api/v1/overview").json()["counts"]["nodes"] == 1

    release_quota(node.pk, cloud_absence_confirmed=True)
    assert client.get("/api/v1/overview").json()["counts"]["nodes"] == 0


@pytest.mark.django_db
def test_node_list_rejects_invalid_missing_filter(admin):
    response = _client_for_admin(admin).get("/api/v1/nodes/?include_missing=invalid")
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_REQUEST"


def test_list_query_and_node_creation_contract():
    contract = inject_contract({}, None, None, True)
    for collection in ("operations", "audit-events", "nodes"):
        operation = contract["paths"][f"/api/v1/{collection}/"]["get"]
        query = {p["name"]: p["schema"] for p in operation["parameters"] if p["in"] == "query"}
        assert query["page"]["default"] == 1
        assert query["page_size"]["default"] == 25
        assert query["page_size"]["maximum"] == 100
        if collection == "nodes":
            assert query["include_missing"] == {"type": "boolean", "default": True}
    response = contract["components"]["schemas"]["PaginatedManagedNodeList"]
    assert "missing_count" in response["required"]
    create = contract["paths"]["/api/v1/nodes/"]["post"]
    assert "IDEMPOTENCY_CONFLICT" in create["responses"]["409"]["description"]


@pytest.mark.django_db
@pytest.mark.parametrize("region", [None, "ap-northeast-1"])
def test_capabilities_contract_is_scoped_to_the_requested_region(
    admin, cloud_account, monkeypatch, region
):
    monkeypatch.setattr(
        "apps.cloud_accounts.views.capabilities",
        lambda account_id, region: capabilities_for(cloud_account.provider, region),
    )
    contract = inject_contract({}, None, None, True)
    path = "/api/v1/cloud-accounts/{account_id}/capabilities/"
    operation = contract["paths"][path]["get"]
    param = next(p for p in operation["parameters"] if p["name"] == "region")
    assert param["in"] == "query" and param["schema"]["default"] == DEFAULT_REGION
    response = _client_for_admin(admin).get(
        path.format(account_id=cloud_account.pk), {"region": region} if region else {}
    )
    assert response.status_code == 200
    body = response.json()
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    Draft7Validator({**schema, "components": contract["components"]}).validate(body)
    create = next(item for item in body["items"] if item["name"] == "create_instance")
    assert create["regions"] == [region or DEFAULT_REGION]
