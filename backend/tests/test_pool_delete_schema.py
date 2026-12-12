import pytest
from jsonschema import Draft7Validator

from config.openapi import inject_contract


@pytest.mark.parametrize(
    ("resource", "identifier", "issued"),
    [("subscriptions", "subscription_id", True), ("access-profiles", "profile_id", False)],
)
def test_pool_delete_contract(resource, identifier, issued):
    contract = inject_contract({}, None, None, True)
    paths = contract["paths"]
    operation = paths[f"/api/v1/{resource}/{{{identifier}}}/"]["delete"]
    assert operation["security"] == [{"cookieAuth": []}]
    assert "requestBody" not in operation
    parameters = {(p["in"], p["name"]): p for p in operation["parameters"]}
    for key in [("path", identifier), ("header", "Idempotency-Key")]:
        assert parameters[key]["required"] and parameters[key]["schema"]["format"] == "uuid"
    assert parameters["header", "X-CSRFToken"]["required"]
    assert {"401", "403", "404", "409"} <= operation["responses"].keys()
    schema = operation["responses"]["202"]["content"]["application/json"]["schema"]
    revoke = paths["/api/v1/access-profiles/{profile_id}/force-revoke/"]["post"]
    assert schema == revoke["responses"]["202"]["content"]["application/json"]["schema"]
    validator = Draft7Validator({**schema, "components": contract["components"]})
    accepted = {
        "operation_id": "826515f3-08cb-43cb-a47a-4705cae56e18",
        "target_type": "access_profile",
        "target_id": "0cf41355-a163-4845-bfec-8e0ca874c593",
        "status": "PENDING",
        "link_revoked": issued,
    }
    assert validator.is_valid(accepted)
    assert validator.is_valid({**accepted, "unconfirmed_nodes": 2})
    assert not validator.is_valid({**accepted, "unconfirmed_nodes": -1})
    for key in accepted:
        assert not validator.is_valid({k: v for k, v in accepted.items() if k != key})


@pytest.mark.parametrize("resource", ["subscriptions", "access-profiles"])
def test_pool_filter_is_optional_and_preserves_history_by_default(resource):
    paths = inject_contract({}, None, None, True)["paths"]
    parameters = paths[f"/api/v1/{resource}/"]["get"]["parameters"]
    pool = next(p for p in parameters if p["name"] == "in_pool")
    assert pool["in"] == "query" and not pool.get("required")
    assert pool["schema"] == {"type": "boolean", "default": False}


def test_contract_keeps_optional_step_up_without_requiring_it_for_actions():
    contract = inject_contract({}, None, None, True)
    assert "post" in contract["paths"]["/api/v1/auth/step-up"]
    setup = contract["components"]["schemas"]["TotpSetupRequest"]
    assert "step-up" not in setup["description"].lower()
    for methods in contract["paths"].values():
        for operation in methods.values():
            forbidden = operation["responses"].get("403", {})
            assert "step-up" not in forbidden.get("description", "").lower()
