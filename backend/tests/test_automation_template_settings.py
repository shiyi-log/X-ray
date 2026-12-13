import pytest

from apps.cloud_accounts.services import set_account_enabled
from apps.identity.models import NodeAutomationSetting
from apps.nodes.models import ManagedNode, NodePool
from apps.nodes.quota import set_allocations
from apps.nodes.tasks import schedule_node_pool_sync
from apps.operations.models import Operation

from .test_node_automation import system_client as system_client

pytestmark = pytest.mark.django_db


def _patch(client, **changes):
    return client.patch("/api/v1/system", changes, format="json")


def _template(account):
    return {
        "cloud_account_id": str(account.pk),
        "plan_id": "nano",
        "image_id": "debian-12",
    }


@pytest.fixture
def disabled_template(system_client, cloud_account):
    NodePool.objects.create(name="settings", region="us-east-1", quota=1)
    template = _template(cloud_account)
    saved = _patch(
        system_client,
        node_pool_sync_enabled=True,
        node_pool_sync_creation_templates=[template],
    )
    assert saved.status_code == 200
    set_account_enabled(cloud_account.pk, enabled=False)
    return template


def test_disable_keeps_inactive_template_but_reenable_requires_valid_account(
    system_client, disabled_template
):
    response = _patch(system_client, node_pool_sync_enabled=False)
    assert response.status_code == 200
    saved = response.json()["node_pool_sync"]
    assert not saved["enabled"]
    assert saved["creation_templates"] == [disabled_template]
    assert _patch(system_client, node_pool_sync_enabled=True).status_code == 400
    assert not NodeAutomationSetting.objects.get().pool_sync_enabled
    assert not Operation.objects.exists()


def test_unrelated_changes_do_not_revalidate_disabled_account(system_client, disabled_template):
    response = _patch(system_client, node_daily_restart_time="07:30", usage_sync_enabled=False)
    assert response.status_code == 200
    body = response.json()
    assert body["node_pool_sync"]["enabled"]
    assert body["node_pool_sync"]["creation_templates"] == [disabled_template]
    assert body["node_daily_restart"]["time"] == "07:30"
    assert not body["usage_sync"]["enabled"]
    invalid = _patch(
        system_client,
        node_pool_sync_enabled=False,
        node_pool_sync_creation_templates=[{**disabled_template, "plan_id": "micro"}],
    )
    assert invalid.status_code == 400
    assert NodeAutomationSetting.objects.get().pool_sync_enabled


def _two_regions():
    pool = NodePool.objects.create(name="settings", region="us-east-1", quota=1)
    regions = ["ap-east-1", "ap-southeast-1"]
    set_allocations(pool.pk, [{"region": region, "quota": 1} for region in regions])
    return regions


@pytest.mark.parametrize("scale_up_only", [False, True])
def test_one_template_fills_each_region_locally(system_client, cloud_account, scale_up_only):
    regions = _two_regions()
    template = _template(cloud_account)
    response = _patch(
        system_client,
        node_pool_sync_enabled=True,
        node_pool_sync_creation_templates=[template],
    )
    assert response.status_code == 200
    assert response.json()["node_pool_sync"]["creation_templates"] == [template]
    assert NodeAutomationSetting.objects.get().pool_sync_creation_templates == [template]
    result = schedule_node_pool_sync(scale_up_only=scale_up_only)
    assert result["created"] == 2
    assert result["blocked"] == 0
    assert sorted(ManagedNode.objects.values_list("region", flat=True)) == regions
    queued = Operation.objects.filter(kind="node.create")
    assert queued.count() == 2
    for op in queued:
        node = ManagedNode.objects.get(pk=op.target_id)
        assert node.region == op.params["region"]
        assert str(node.cloud_account_id) == op.params["account_id"] == template["cloud_account_id"]
        assert node.plan_id == op.params["plan_id"] == template["plan_id"]
        assert node.image_id == op.params["image_id"] == template["image_id"]


@pytest.mark.parametrize("count", [1, 2])
def test_matching_legacy_templates_cover_all_regions(system_client, cloud_account, count):
    regions = _two_regions()
    template = _template(cloud_account)
    legacy = [{**template, "region": region} for region in regions[-count:]]
    NodeAutomationSetting.objects.create(pool_sync_enabled=True, pool_sync_creation_templates=legacy)
    sync = system_client.get("/api/v1/system").json()["node_pool_sync"]
    assert sync["creation_templates"] == [template]
    assert not sync.get("legacy_creation_templates")
    assert NodeAutomationSetting.objects.get().pool_sync_creation_templates == legacy
    assert schedule_node_pool_sync()["created"] == 2


@pytest.mark.parametrize("invalid", [{"region": ""}, {"plan_id": None}, {"region": False}])
def test_damaged_legacy_row_cannot_select_another_paid_template(
    system_client, cloud_account, invalid
):
    regions = _two_regions()
    template = _template(cloud_account)
    legacy = [
        {**template, "region": regions[0]},
        {**template, "region": regions[1], **invalid},
    ]
    NodeAutomationSetting.objects.create(pool_sync_enabled=True, pool_sync_creation_templates=legacy)
    sync = system_client.get("/api/v1/system").json()["node_pool_sync"]
    assert sync["creation_templates"] == []
    assert schedule_node_pool_sync()["blocked"] == 2
    assert not Operation.objects.exists()
    assert _patch(system_client, node_pool_sync_creation_templates=[template]).status_code == 200


def test_conflicting_legacy_templates_require_explicit_choice(system_client, cloud_account):
    regions = _two_regions()
    template = _template(cloud_account)
    other = {**template, "plan_id": "micro"}
    legacy = [{**template, "region": regions[0]}, {**other, "region": regions[1]}]
    legacy.append({**template, "region": "us-east-1"})
    NodeAutomationSetting.objects.create(pool_sync_enabled=True, pool_sync_creation_templates=legacy)
    sync = system_client.get("/api/v1/system").json()["node_pool_sync"]
    assert sync["creation_templates"] == []
    assert sync["legacy_creation_templates"] == [template, other]
    assert schedule_node_pool_sync()["blocked"] == 2
    assert not ManagedNode.objects.exists()
    assert not Operation.objects.exists()
    assert _patch(system_client, node_pool_sync_enabled=True).status_code == 400
    response = _patch(system_client, node_pool_sync_creation_templates=[other])
    assert response.status_code == 200
    sync = response.json()["node_pool_sync"]
    assert sync["creation_templates"] == [other]
    assert not sync.get("legacy_creation_templates")
    NodeAutomationSetting.objects.update(pool_sync_last_scheduled_at=None)
    assert schedule_node_pool_sync()["created"] == 2
    assert ManagedNode.objects.filter(plan_id=other["plan_id"]).count() == 2


def test_positive_targets_need_a_template_until_sync_is_disabled(system_client, cloud_account):
    _two_regions()
    assert _patch(system_client, node_pool_sync_enabled=True).status_code == 400
    setting = NodeAutomationSetting.objects.create(pool_sync_enabled=True)
    assert schedule_node_pool_sync()["blocked"] == 2
    assert not ManagedNode.objects.exists()
    template = _template(cloud_account)
    assert _patch(system_client, node_pool_sync_creation_templates=[template]).status_code == 200
    assert _patch(system_client, node_pool_sync_creation_templates=[]).status_code == 400
    setting.refresh_from_db()
    assert setting.pool_sync_creation_templates == [template]
    disabled = _patch(
        system_client, node_pool_sync_enabled=False, node_pool_sync_creation_templates=[]
    )
    assert disabled.status_code == 200
    assert disabled.json()["node_pool_sync"]["creation_templates"] == []


@pytest.mark.parametrize(
    "changes",
    [
        {"cloud_account_id": "00000000-0000-0000-0000-000000000000"},
        {"cloud_account_id": "not-a-uuid"},
        {"plan_id": " "},
        {"image_id": None},
        {"image_id": "a" * 161},
    ],
)
def test_shared_template_validates_account_and_shape(system_client, cloud_account, changes):
    response = _patch(
        system_client, node_pool_sync_creation_templates=[{**_template(cloud_account), **changes}]
    )
    assert response.status_code == 400
    assert not Operation.objects.exists()


@pytest.mark.parametrize("different", [False, True])
def test_reject_multiple_templates_even_when_identical(system_client, cloud_account, different):
    template = _template(cloud_account)
    other = {**template, "plan_id": "micro"} if different else template
    response = _patch(system_client, node_pool_sync_creation_templates=[template, other])
    assert response.status_code == 400
    assert not Operation.objects.exists()


@pytest.mark.parametrize("region", ["ap-east-1", "", False, "invalid-region"])
def test_reject_region_on_new_template(system_client, cloud_account, region):
    response = _patch(
        system_client,
        node_pool_sync_creation_templates=[{**_template(cloud_account), "region": region}],
    )
    assert response.status_code == 400


def test_unverified_current_version_blocked_when_enabling(system_client, cloud_account):
    from apps.cloud_accounts.models import CloudCredentialVersion

    NodePool.objects.create(name="settings", region="us-east-1", quota=1)
    CloudCredentialVersion.objects.filter(account=cloud_account).update(identity_verified_at=None)
    response = _patch(
        system_client,
        node_pool_sync_enabled=True,
        node_pool_sync_creation_templates=[_template(cloud_account)],
    )
    assert response.status_code == 400
