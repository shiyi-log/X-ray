from uuid import uuid4

import pytest

from apps.cloud_accounts.services import set_account_enabled
from apps.identity.models import NodeAutomationSetting
from apps.nodes.models import NodePool
from apps.nodes.quota import set_allocations
from apps.nodes.tasks import schedule_node_pool_sync
from apps.operations.models import Operation

from .test_node_automation import system_client as system_client

pytestmark = pytest.mark.django_db


def _patch(client, **changes):
    return client.patch("/api/v1/system", changes, format="json")


def _template(account, region):
    return {
        "region": region,
        "cloud_account_id": str(account.pk),
        "plan_id": "nano",
        "image_id": "debian-12",
    }


@pytest.fixture
def disabled_template(system_client, cloud_account):
    NodePool.objects.create(name="settings", region="us-east-1", quota=1)
    template = _template(cloud_account, "us-east-1")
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


def test_replace_one_inactive_template_without_disrupting_other_regions(
    system_client, cloud_account
):
    pool = NodePool.objects.create(name="settings", region="us-east-1", quota=1)
    regions = ["us-east-1", "ap-northeast-1"]
    set_allocations(pool.pk, [{"region": region, "quota": 1} for region in regions])
    stale = [
        {**_template(cloud_account, region), "cloud_account_id": str(uuid4())}
        for region in regions
    ]
    NodeAutomationSetting.objects.create(
        pool_sync_enabled=True, pool_sync_creation_templates=stale
    )
    replacement = [_template(cloud_account, regions[0]), stale[1]]
    response = _patch(system_client, node_pool_sync_creation_templates=replacement)
    assert response.status_code == 200
    assert response.json()["node_pool_sync"]["creation_templates"] == replacement
    outcome = schedule_node_pool_sync()
    assert outcome["created"] == 1
    assert outcome["blocked"] == 1
    assert Operation.objects.get(kind="node.create").params["region"] == regions[0]
    removed = _patch(system_client, node_pool_sync_creation_templates=replacement[:1])
    assert removed.status_code == 400


def test_only_positive_targets_require_usable_templates_on_enable(system_client, cloud_account):
    pool = NodePool.objects.create(name="settings", region="us-east-1", quota=1)
    set_allocations(
        pool.pk,
        [
            {"region": "us-east-1", "quota": 1},
            {"region": "ap-northeast-1", "quota": 0},
        ],
    )
    templates = [
        _template(cloud_account, "us-east-1"),
        {**_template(cloud_account, "ap-northeast-1"), "cloud_account_id": str(uuid4())},
    ]
    NodeAutomationSetting.objects.create(pool_sync_creation_templates=templates)
    assert _patch(system_client, node_pool_sync_enabled=True).status_code == 200


@pytest.mark.parametrize("region", ["", False, "invalid-region"])
def test_reject_invalid_new_template_region(system_client, cloud_account, region):
    response = _patch(
        system_client,
        node_pool_sync_creation_templates=[_template(cloud_account, region)],
    )
    assert response.status_code == 400


def test_unverified_current_version_blocked_when_enabling(system_client, cloud_account):
    from apps.cloud_accounts.models import CloudCredentialVersion

    NodePool.objects.create(name="settings", region="us-east-1", quota=1)
    CloudCredentialVersion.objects.filter(account=cloud_account).update(identity_verified_at=None)
    response = _patch(
        system_client,
        node_pool_sync_enabled=True,
        node_pool_sync_creation_templates=[_template(cloud_account, "us-east-1")],
    )
    assert response.status_code == 400
