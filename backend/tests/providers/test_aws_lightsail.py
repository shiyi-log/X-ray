from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError
from django.utils import timezone

from common.errors import DomainError
from providers.authorization import DenyWrites, StaticWriteAuthorizer
from providers.aws_lightsail import AwsLightsailProvider
from providers.base import AccountRef, FirewallRule, MutationPermit, ResourceRef


def account():
    return AccountRef(uuid4(), "aws_lightsail", "111111111111", 1)


def test_maps_aws_identity_and_regions_without_network():
    ref = account()
    sts = Mock()
    sts.get_caller_identity.return_value = {
        "Account": ref.external_account_id,
        "Arn": "arn:aws:iam::111111111111:user/test",
    }
    lightsail = Mock()
    lightsail.get_regions.return_value = {"regions": [{"name": "ap-northeast-1"}]}
    provider = AwsLightsailProvider(
        ref,
        "ap-northeast-1",
        lightsail_client=lightsail,
        sts_client=sts,
        authorizer=DenyWrites(),
    )
    assert provider.validate_credentials().external_account_id == "111111111111"
    assert provider.list_regions()[0].id == "ap-northeast-1"


def test_maps_lightsail_state_object_to_its_name():
    ref = account()
    provider = AwsLightsailProvider(
        ref,
        "ap-southeast-1",
        lightsail_client=Mock(),
        sts_client=Mock(),
        authorizer=DenyWrites(),
    )

    instance = provider._map_instance(
        {
            "name": "node-1",
            "state": {"code": 16, "name": "running"},
            "publicIpAddress": "203.0.113.10",
            "tags": [],
        }
    )

    assert instance.state == "running"
    assert instance.raw_state == "running"
    assert [(address.value, address.family) for address in instance.addresses] == [
        ("203.0.113.10", 4)
    ]


def test_bundle_pagination_preserves_unknown_price():
    ref = account()
    lightsail = Mock()
    lightsail.get_bundles.side_effect = [
        {
            "bundles": [{"bundleId": "small", "price": 5, "transferPerMonthGb": 1000}],
            "nextPageToken": "next",
        },
        {"bundles": [{"bundleId": "unknown"}]},
    ]
    provider = AwsLightsailProvider(
        ref,
        "ap-northeast-1",
        lightsail_client=lightsail,
        sts_client=Mock(),
        authorizer=DenyWrites(),
    )
    plans = provider.list_plans("ap-northeast-1")
    assert [plan.id for plan in plans] == ["small", "unknown"]
    assert plans[0].price is not None
    assert plans[1].price is None
    assert "price unavailable" in plans[1].exclusions


def _regional_provider(client):
    return AwsLightsailProvider(
        account(), "ap-east-1", lightsail_client=client, sts_client=Mock()
    )


@pytest.mark.parametrize(
    ("flags", "kind"),
    [({"isStaticIp": True}, "static"), ({"isStaticIp": False}, "dynamic"), ({}, "dynamic")],
)
def test_instance_readback_distinguishes_static_ipv4_without_changing_ipv6(flags, kind):
    client = Mock()
    provider = _regional_provider(client)
    resource = ResourceRef(provider.account, "ap-east-1", "node-1")
    client.get_instance.return_value = {
        "instance": {
            "name": "node-1",
            "publicIpAddress": "203.0.113.10",
            "ipv6Addresses": ["2001:db8::10"],
            **flags,
        },
    }
    assert [(ip.family, ip.kind, ip.resource_id) for ip in provider.get_public_ip(resource)] == [
        (4, kind, "node-1"),
        (6, "dynamic", "node-1"),
    ]


def test_regional_catalog_preserves_specs_and_reads_all_blueprints():
    client = Mock()
    client.get_bundles.return_value = {
        "bundles": [{
            "bundleId": "small_3_1", "price": 12.1, "cpuCount": 2, "ramSizeInGb": 1.5,
            "diskSizeInGb": 60, "publicIpv4AddressCount": 1, "isActive": True,
            "supportedPlatforms": ["LINUX_UNIX"], "power": 500, "transferPerMonthInGb": 3000,
        }]
    }
    client.get_blueprints.side_effect = [
        {"blueprints": [{"blueprintId": "old", "isActive": False}], "nextPageToken": "p2"},
        {"blueprints": [{
            "blueprintId": "ubuntu_24_04", "platform": "LINUX_UNIX",
            "isActive": True, "minPower": 0,
        }]},
    ]
    provider = _regional_provider(client)
    (plan,) = provider.list_plans("ap-east-1")
    assert plan.id == "small_3_1" and plan.active is True
    assert plan.price == Decimal("12.1") and plan.currency == "USD"
    assert (plan.cpu_count, plan.ram_gb, plan.disk_gb) == (2, Decimal("1.5"), 60)
    assert (plan.public_ipv4_count, plan.power, plan.transfer_gb) == (1, 500, 3000)
    assert plan.platforms == ("LINUX_UNIX",)
    old, image = provider.list_images("ap-east-1")
    assert old.active is False and old.min_power is None
    assert image.id == "ubuntu_24_04" and image.active is True
    assert image.architecture == "LINUX_UNIX" and image.min_power == 0
    client.get_blueprints.assert_called_with(pageToken="p2")


@pytest.mark.parametrize("bad", [True, False, -1, float("nan"), float("inf"), "1", None])
def test_regional_catalog_never_invents_specs_or_prices(bad):
    client = Mock()
    client.get_bundles.return_value = {"bundles": [{
        "bundleId": "bad", "price": bad, "cpuCount": bad, "ramSizeInGb": bad,
        "diskSizeInGb": bad, "publicIpv4AddressCount": bad, "isActive": 1,
        "supportedPlatforms": ["LINUX_UNIX", None], "power": bad, "transferPerMonthInGb": bad,
    }, {"bundleId": "ipv6", "publicIpv4AddressCount": 0}]}
    client.get_blueprints.return_value = {
        "blueprints": [{"blueprintId": "bad", "minPower": bad, "isActive": "true"}]
    }
    provider = _regional_provider(client)
    plan, ipv6 = provider.list_plans("ap-east-1")
    assert plan.price is None and plan.currency is None and plan.active is None
    assert plan.cpu_count is None and plan.ram_gb is None and plan.disk_gb is None
    assert plan.power is None and plan.transfer_gb is None and not plan.platforms
    assert plan.public_ipv4_count is None and ipv6.public_ipv4_count == 0
    (image,) = provider.list_images("ap-east-1")
    assert image.min_power is None and image.active is None


@pytest.mark.parametrize(("method", "key", "identifier"), [
    ("list_plans", "bundles", "bundleId"),
    ("list_images", "blueprints", "blueprintId"),
])
@pytest.mark.parametrize("issue", ["missing", "bad_id", "duplicate", "loop", "bad_token", "error"])
def test_regional_catalog_rejects_partial_responses(method, key, identifier, issue):
    client = Mock()
    first = {key: [{identifier: "first"}], "nextPageToken": "p2"}
    second = {
        "error": ClientError({"Error": {"Code": "ServiceException"}}, "GetCatalog"),
        "missing": {},
        "bad_id": {key: [{identifier: " "}]},
        "duplicate": {key: [{identifier: "first"}]},
        "loop": {key: [{identifier: "second"}], "nextPageToken": "p2"},
        "bad_token": {key: [{identifier: "second"}], "nextPageToken": False},
    }[issue]
    getattr(client, "get_" + key).side_effect = [first, second]
    provider = _regional_provider(client)
    with pytest.raises(DomainError) as caught:
        getattr(provider, method)("ap-east-1")
    if issue == "error":
        assert caught.value.code == "CLOUD_PROVIDER_ERROR"
        return
    expected = "PAGINATION" if issue in {"loop", "bad_token"} else "RESPONSE"
    assert caught.value.code == f"CLOUD_INVENTORY_{expected}_INVALID"


@pytest.mark.parametrize("partial", [{}, {"instance": None}, {"instance": {}}])
def test_incomplete_get_instance_does_not_prove_absence(partial):
    ref = account()
    client = Mock()
    client.get_instance.return_value = partial
    provider = AwsLightsailProvider(ref, "ap-east-1", lightsail_client=client, sts_client=Mock())
    with pytest.raises(DomainError) as caught:
        provider.get_instance(ResourceRef(ref, "ap-east-1", "expected"))
    assert caught.value.code == "CLOUD_INVENTORY_RESPONSE_INVALID"


@pytest.mark.parametrize("partial", [
    {},
    {"instances": [{"name": 123, "tags": []}]},
    {"instances": [{"name": "one", "instanceName": "another", "tags": []}]},
    {"instances": [{"name": "node", "tags": [{"key": "xray-node"}]}]},
    {"instances": [{"name": "node", "tags": [{}]}]},
    {"instances": [{"name": "node", "tags": [{"key": "xray-operation", "value": 1}]}]},
    {"instances": [{"name": "node", "tags": [
        {"key": "xray-operation", "value": "one"}, {"key": "xray-operation", "value": "two"},
    ]}]},
])
def test_incomplete_list_cannot_exclude_an_operation_match(partial):
    client = Mock()
    client.get_instances.return_value = partial
    provider = _regional_provider(client)
    with pytest.raises(DomainError) as caught:
        provider.list_instances("ap-east-1")
    assert caught.value.code == "CLOUD_INVENTORY_RESPONSE_INVALID"


def test_accepted_stop_is_not_reported_completed():
    ref = account()
    resource = ResourceRef(ref, "ap-northeast-1", "node-1")
    permit = MutationPermit(
        uuid4(),
        "op",
        "stop",
        ref.id,
        ref.external_account_id,
        resource.region,
        resource.resource_id,
        timezone.now() + timedelta(minutes=1),
        1,
    )
    lightsail = Mock()
    lightsail.get_instance.return_value = {
        "instance": {
            "name": "node-1",
            "state": "running",
            "tags": [{"key": "xray-manager", "value": "true"}],
        }
    }
    lightsail.stop_instance.return_value = {
        "ResponseMetadata": {"RequestId": "request-1"},
        "operations": [
            {
                "id": "operation-1",
                "resourceName": "node-1",
                "resourceType": "Instance",
                "operationType": "StopInstance",
            }
        ],
    }
    provider = AwsLightsailProvider(
        ref,
        resource.region,
        lightsail_client=lightsail,
        sts_client=Mock(),
        authorizer=StaticWriteAuthorizer(permit),
    )
    result = provider.stop_instance(resource, permit=permit)
    assert result.outcome == "accepted"
    assert result.request_id == "request-1"
    assert result.operation_id == "operation-1"
    assert lightsail.stop_instance.call_count == 1


@pytest.mark.parametrize(
    ("aws_status", "expected"),
    [
        ("NotStarted", "IN_PROGRESS"),
        ("Started", "IN_PROGRESS"),
        ("Succeeded", "SUCCEEDED"),
        ("Completed", "SUCCEEDED"),
        ("Failed", "FAILED"),
    ],
)
def test_get_operation_status_maps_exact_reboot_operation(aws_status, expected):
    ref = account()
    resource = ResourceRef(ref, "ap-southeast-1", "node-1")
    lightsail = Mock()
    lightsail.get_operation.return_value = {
        "operation": {
            "id": "operation-1",
            "resourceName": "node-1",
            "resourceType": "Instance",
            "operationType": "RebootInstance",
            "status": aws_status,
        }
    }
    provider = AwsLightsailProvider(
        ref,
        resource.region,
        lightsail_client=lightsail,
        sts_client=Mock(),
    )

    assert provider.get_operation_status("operation-1", resource, action="reboot") == expected
    lightsail.get_operation.assert_called_once_with(operationId="operation-1")


def test_get_operation_status_rejects_another_resource():
    ref = account()
    resource = ResourceRef(ref, "ap-southeast-1", "node-1")
    lightsail = Mock()
    lightsail.get_operation.return_value = {
        "operation": {
            "id": "operation-1",
            "resourceName": "another-node",
            "resourceType": "Instance",
            "operationType": "RebootInstance",
            "status": "Succeeded",
        }
    }
    provider = AwsLightsailProvider(
        ref,
        resource.region,
        lightsail_client=lightsail,
        sts_client=Mock(),
    )

    with pytest.raises(DomainError) as caught:
        provider.get_operation_status("operation-1", resource, action="reboot")

    assert caught.value.code == "CLOUD_OPERATION_TARGET_MISMATCH"


def test_list_operation_ids_snapshots_only_matching_action_across_pages():
    ref = account()
    resource = ResourceRef(ref, "ap-southeast-1", "node-1")
    lightsail = Mock()
    lightsail.get_operations_for_resource.side_effect = [
        {
            "operations": [
                {
                    "id": "existing-start",
                    "resourceName": "node-1",
                    "resourceType": "Instance",
                    "operationType": "StartInstance",
                },
                {
                    "id": "other-action",
                    "resourceName": "node-1",
                    "resourceType": "Instance",
                    "operationType": "RebootInstance",
                },
            ],
            "nextPageToken": "next",
        },
        {
            "operations": [
                {
                    "id": "other-resource",
                    "resourceName": "node-2",
                    "resourceType": "Instance",
                    "operationType": "StartInstance",
                },
                {
                    "id": "existing-start-2",
                    "resourceName": "node-1",
                    "resourceType": "Instance",
                    "operationType": "StartInstance",
                },
            ]
        },
    ]
    provider = AwsLightsailProvider(
        ref,
        resource.region,
        lightsail_client=lightsail,
        sts_client=Mock(),
    )

    assert provider.list_operation_ids(resource, action="start") == [
        "existing-start",
        "existing-start-2",
    ]
    assert lightsail.get_operations_for_resource.call_count == 2
    assert lightsail.get_operations_for_resource.call_args_list[0].kwargs == {
        "resourceName": "node-1"
    }
    assert lightsail.get_operations_for_resource.call_args_list[1].kwargs == {
        "resourceName": "node-1",
        "pageToken": "next",
    }


def test_cross_region_resource_is_rejected_before_sdk():
    ref = account()
    client = Mock()
    provider = AwsLightsailProvider(
        ref,
        "ap-northeast-1",
        lightsail_client=client,
        sts_client=Mock(),
        authorizer=DenyWrites(),
    )
    resource = ResourceRef(ref, "us-east-1", "node-1")
    with pytest.raises(DomainError) as caught:
        provider.get_instance(resource)
    assert caught.value.code == "RESOURCE_OWNERSHIP_MISMATCH"
    client.get_instance.assert_not_called()


def test_instance_absence_maps_to_explicit_not_found():
    ref = account()
    lightsail = Mock()
    lightsail.get_instance.side_effect = ClientError(
        {"Error": {"Code": "NotFoundException", "Message": "not echoed"},
         "ResponseMetadata": {"RequestId": "absence-request"}},
        "GetInstance",
    )
    provider = AwsLightsailProvider(
        ref, "ap-southeast-1", lightsail_client=lightsail, sts_client=Mock(),
    )
    with pytest.raises(DomainError) as caught:
        provider.get_instance(ResourceRef(ref, "ap-southeast-1", "owned-test"))
    assert caught.value.code == "RESOURCE_NOT_FOUND"
    assert caught.value.status_code == 404
    assert caught.value.details["request_id"] == "absence-request"


def test_write_not_found_does_not_prove_resource_absence():
    from providers.errors import map_provider_error

    error = ClientError({"Error": {"Code": "NotFoundException"}}, "DeleteInstance")
    mapped = map_provider_error("aws_lightsail", error, write_started=True)
    assert mapped.code != "RESOURCE_NOT_FOUND"


def test_configure_firewall_preserves_ipv4_and_ipv6_in_one_replacement():
    ref = account()
    resource = ResourceRef(ref, "ap-southeast-1", "node-1")
    permit = MutationPermit(
        uuid4(),
        "op",
        "firewall",
        ref.id,
        ref.external_account_id,
        resource.region,
        resource.resource_id,
        timezone.now() + timedelta(minutes=1),
        1,
    )
    lightsail = Mock()
    lightsail.get_instance.return_value = {
        "instance": {"name": "node-1", "state": "running", "tags": []}
    }
    lightsail.put_instance_public_ports.return_value = {
        "ResponseMetadata": {"RequestId": "firewall-request"}
    }
    provider = AwsLightsailProvider(
        ref,
        resource.region,
        lightsail_client=lightsail,
        sts_client=Mock(),
        authorizer=StaticWriteAuthorizer(permit),
    )

    result = provider.configure_firewall(
        resource,
        (
            FirewallRule("tcp", 80, 80, "0.0.0.0/0", "cidr", 4),
            FirewallRule("tcp", 80, 80, "::/0", "cidr", 6),
        ),
        permit=permit,
    )

    assert result.request_id == "firewall-request"
    lightsail.put_instance_public_ports.assert_called_once_with(
        instanceName="node-1",
        portInfos=[
            {
                "fromPort": 80,
                "toPort": 80,
                "protocol": "tcp",
                "cidrs": ["0.0.0.0/0"],
                "ipv6Cidrs": ["::/0"],
            }
        ],
    )


def test_get_firewall_reads_ipv4_ipv6_and_provider_alias_fields():
    ref = account()
    lightsail = Mock()
    lightsail.get_instance_port_states.return_value = {
        "portStates": [
            {
                "fromPort": 22,
                "toPort": 22,
                "protocol": "tcp",
                "cidrs": ["192.0.2.10/32"],
                "ipv6Cidrs": ["2001:db8::/64"],
                "cidrListAliases": ["lightsail-connect"],
            }
        ],
        "ResponseMetadata": {"RequestId": "readback-request"},
    }
    provider = AwsLightsailProvider(
        ref,
        "ap-southeast-1",
        lightsail_client=lightsail,
        sts_client=Mock(),
        authorizer=DenyWrites(),
    )

    snapshot = provider.get_firewall(ResourceRef(ref, "ap-southeast-1", "node-1"))

    assert snapshot.request_id == "readback-request"
    assert [(rule.family, rule.source_kind, rule.source) for rule in snapshot.rules] == [
        (4, "cidr", "192.0.2.10/32"),
        (6, "cidr", "2001:db8::/64"),
        (4, "provider_alias", "lightsail-connect"),
    ]


def test_list_instances_reads_every_page_for_bound_region():
    ref = account()
    lightsail = Mock()
    lightsail.get_instances.side_effect = [
        {
            "instances": [
                {"name": "managed-1", "state": {"name": "running"}, "tags": []}
            ],
            "nextPageToken": "page-2",
        },
        {
            "instances": [
                {
                    "name": "untracked-1",
                    "state": {"name": "stopped"},
                    "publicIpAddress": "203.0.113.12",
                    "tags": [{"key": "owner", "value": "manual"}],
                }
            ],
            "nextPageToken": None,
        },
    ]
    provider = AwsLightsailProvider(
        ref,
        "us-east-1",
        lightsail_client=lightsail,
        sts_client=Mock(),
        authorizer=DenyWrites(),
    )

    instances = provider.list_instances("us-east-1")

    assert [instance.ref.resource_id for instance in instances] == ["managed-1", "untracked-1"]
    assert instances[1].state == "stopped"
    assert instances[1].tags == {"owner": "manual"}
    assert [call.kwargs for call in lightsail.get_instances.call_args_list] == [
        {},
        {"pageToken": "page-2"},
    ]


def test_list_instances_rejects_other_region():
    ref = account()
    lightsail = Mock()
    provider = AwsLightsailProvider(
        ref,
        "us-east-1",
        lightsail_client=lightsail,
        sts_client=Mock(),
        authorizer=DenyWrites(),
    )

    with pytest.raises(DomainError) as caught:
        provider.list_instances("us-west-2")

    assert caught.value.code == "REGION_MISMATCH"
    lightsail.get_instances.assert_not_called()


def test_list_regions_rejects_malformed_or_duplicate_regions():
    ref = account()
    lightsail = Mock()
    provider = AwsLightsailProvider(
        ref,
        "us-east-1",
        lightsail_client=lightsail,
        sts_client=Mock(),
        authorizer=DenyWrites(),
    )

    lightsail.get_regions.return_value = {
        "regions": [{"name": "us-east-1"}, {"name": ""}]
    }
    with pytest.raises(DomainError) as caught:
        provider.list_regions()
    assert caught.value.code == "CLOUD_INVENTORY_RESPONSE_INVALID"

    lightsail.get_regions.return_value = {
        "regions": [{"name": "us-east-1"}, {"name": "us-east-1"}]
    }
    with pytest.raises(DomainError) as caught:
        provider.list_regions()
    assert caught.value.code == "CLOUD_INVENTORY_RESPONSE_INVALID"


def test_list_instances_fails_if_a_later_page_cannot_be_read():
    ref = account()
    lightsail = Mock()
    lightsail.get_instances.side_effect = [
        {"instances": [{"name": "first-page", "tags": []}], "nextPageToken": "page-2"},
        ClientError(
            {"Error": {"Code": "ServiceException", "Message": "unavailable"}},
            "GetInstances",
        ),
    ]
    provider = AwsLightsailProvider(
        ref,
        "us-east-1",
        lightsail_client=lightsail,
        sts_client=Mock(),
        authorizer=DenyWrites(),
    )

    with pytest.raises(DomainError):
        provider.list_instances("us-east-1")


def test_list_instances_rejects_malformed_pages_and_duplicate_ids():
    ref = account()
    lightsail = Mock()
    provider = AwsLightsailProvider(
        ref,
        "us-east-1",
        lightsail_client=lightsail,
        sts_client=Mock(),
        authorizer=DenyWrites(),
    )

    lightsail.get_instances.return_value = {"instances": None}
    with pytest.raises(DomainError) as caught:
        provider.list_instances("us-east-1")
    assert caught.value.code == "CLOUD_INVENTORY_RESPONSE_INVALID"

    lightsail.get_instances.return_value = {
        "instances": [{"name": "bad-tags", "tags": None}]
    }
    with pytest.raises(DomainError) as caught:
        provider.list_instances("us-east-1")
    assert caught.value.code == "CLOUD_INVENTORY_RESPONSE_INVALID"

    lightsail.get_instances.side_effect = [
        {"instances": [{"name": "duplicate", "tags": []}], "nextPageToken": "p2"},
        {"instances": [{"name": "duplicate", "tags": []}]},
    ]
    with pytest.raises(DomainError) as caught:
        provider.list_instances("us-east-1")
    assert caught.value.code == "CLOUD_INVENTORY_RESPONSE_INVALID"


def test_list_instances_rejects_repeated_page_token():
    ref = account()
    lightsail = Mock()
    lightsail.get_instances.side_effect = [
        {"instances": [], "nextPageToken": "same"},
        {"instances": [], "nextPageToken": "same"},
    ]
    provider = AwsLightsailProvider(
        ref,
        "us-east-1",
        lightsail_client=lightsail,
        sts_client=Mock(),
        authorizer=DenyWrites(),
    )

    with pytest.raises(DomainError) as caught:
        provider.list_instances("us-east-1")
    assert caught.value.code == "CLOUD_INVENTORY_PAGINATION_INVALID"


@pytest.mark.parametrize("invalid_token", [0, False, [], {}])
def test_list_instances_rejects_non_string_continuation_tokens(invalid_token):
    ref = account()
    lightsail = Mock()
    lightsail.get_instances.return_value = {
        "instances": [],
        "nextPageToken": invalid_token,
    }
    provider = AwsLightsailProvider(
        ref,
        "us-east-1",
        lightsail_client=lightsail,
        sts_client=Mock(),
    )

    with pytest.raises(DomainError) as caught:
        provider.list_instances("us-east-1")

    assert caught.value.code == "CLOUD_INVENTORY_PAGINATION_INVALID"


def test_icmp_codes_survive_replacement_and_incremental_open_uses_only_one_family():
    ref = account()
    resource = ResourceRef(ref, "ap-southeast-1", "node-1")
    permit = MutationPermit(
        uuid4(), "op", "firewall", ref.id, ref.external_account_id, resource.region,
        resource.resource_id, timezone.now() + timedelta(minutes=1), 1,
    )
    lightsail = Mock()
    lightsail.get_instance.return_value = {
        "instance": {"name": "node-1", "state": "running", "tags": []}
    }
    lightsail.put_instance_public_ports.return_value = {}
    lightsail.open_instance_public_ports.return_value = {}
    provider = AwsLightsailProvider(
        ref, resource.region, lightsail_client=lightsail, sts_client=Mock(),
        authorizer=StaticWriteAuthorizer(permit),
    )
    v4 = {"protocol": "icmp", "fromPort": 8, "toPort": 0, "cidrs": ["0.0.0.0/0"]}
    v6 = {"protocol": "icmpv6", "fromPort": 128, "toPort": 0, "ipv6Cidrs": ["::/0"]}
    lightsail.get_instance_port_states.return_value = {
        "portStates": [v4, v6, {**v4, "state": "closed", "fromPort": 3}]
    }
    rules = provider.get_firewall(resource).rules
    provider.configure_firewall(resource, rules, permit=permit)
    lightsail.put_instance_public_ports.assert_called_once_with(
        instanceName="node-1", portInfos=[v4, v6],
    )
    for family, info in ((4, v4), (6, v6)):
        provider.open_ping(resource, family, permit=permit)
        lightsail.open_instance_public_ports.assert_called_once_with(
            instanceName="node-1", portInfo=info,
        )
        lightsail.open_instance_public_ports.reset_mock()
    with pytest.raises(DomainError):
        provider.open_ping(resource, 5, permit=permit)
    with pytest.raises(DomainError):
        provider.open_ping(resource, 4, permit=None)
    lightsail.open_instance_public_ports.assert_not_called()
    assert lightsail.put_instance_public_ports.call_count == 1
