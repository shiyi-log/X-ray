from dataclasses import replace
from decimal import Decimal
from unittest.mock import Mock

import pytest
from django.utils import timezone

from apps.identity.models import NodeAutomationSetting
from apps.nodes.models import ManagedNode, NodePool
from apps.nodes.quota import set_allocations
from apps.nodes.tasks import schedule_node_pool_sync
from apps.operations.models import Operation
from apps.operations.services import OperationService
from providers.base import Image, Plan

from .test_node_lifecycle import make_lifecycle

pytestmark = pytest.mark.django_db
SG = "ap-southeast-1"
HK = "ap-east-1"
BASE = "small_3_0"
LOCAL = "small_3_1"
IMAGE = "ubuntu_24_04"


def plan(region, sku):
    return Plan(
        sku, region, Decimal("12"), "USD", None, timezone.now(),
        cpu_count=2, ram_gb=Decimal("2"), disk_gb=60, public_ipv4_count=1,
        active=True, platforms=("LINUX_UNIX",), power=500, transfer_gb=3000,
    )


@pytest.fixture
def queued(admin, cloud_account, monkeypatch):
    pool = NodePool.objects.create(name="regional")
    set_allocations(pool.pk, [{"region": HK, "quota": 1}])
    NodeAutomationSetting.objects.create(
        pool_sync_enabled=True, pool_sync_creation_templates=[{
            "cloud_account_id": str(cloud_account.pk), "plan_id": BASE, "image_id": IMAGE,
        }],
    )
    assert schedule_node_pool_sync()["created"] == 1
    op = Operation.objects.get(kind="node.create")
    node = ManagedNode.objects.get(pk=op.target_id)
    lifecycle, _ = make_lifecycle(node)
    target = lifecycle.provider_for(node, None)
    target.create_instance = Mock(wraps=target.create_instance)
    target.list_plans = Mock(return_value=[plan(HK, LOCAL)])
    target.list_images = Mock(return_value=[
        Image(IMAGE, HK, "Ubuntu", "LINUX_UNIX", "ubuntu", active=True, min_power=0),
    ])
    source = Mock()
    source.list_plans.return_value = [plan(SG, BASE)]
    factory = Mock(return_value=source)
    monkeypatch.setattr("providers.registry.build_read_provider", factory)
    return lifecycle, node, op, target, factory


def execute(queued):
    lifecycle, node, op, target, factory = queued
    lifecycle.create(node.pk, operation_id=op.pk)
    node.refresh_from_db()
    op.refresh_from_db()
    return node, op, target, factory


def test_cross_region_order_keeps_template_and_records_local_bundle(queued):
    node, op, target, factory = execute(queued)
    factory.assert_called_once_with(node.cloud_account_id, SG, credential_version=1)
    assert op.status == "SUCCEEDED"
    assert target.create_instance.call_args.args[0].plan_id == node.plan_id == LOCAL
    assert op.params["plan_id"] == BASE
    assert NodeAutomationSetting.objects.get().pool_sync_creation_templates[0]["plan_id"] == BASE
    step = op.steps.get(name="cloud.create.intent")
    assert step.evidence == {"template_plan_id": BASE, "resolved_plan_id": LOCAL}
    execute(queued)
    assert target.create_calls == 1


def test_prefer_exact_bundle_and_skip_unneeded_lookup(queued):
    queued[3].list_plans.return_value.append(plan(HK, BASE))
    node, op, target, factory = execute(queued)
    assert op.status == "SUCCEEDED"
    assert target.create_instance.call_args.args[0].plan_id == node.plan_id == BASE
    factory.assert_not_called()


@pytest.mark.parametrize("change", [
    {"price": Decimal("12.01")}, {"price": None}, {"currency": "EUR"}, {"active": False},
    {"ram_gb": Decimal(4)}, {"cpu_count": 1}, {"disk_gb": 40}, {"public_ipv4_count": 0},
    {"public_ipv4_count": None}, {"platforms": ("WINDOWS",)}, {"power": 100},
    {"transfer_gb": None}, {"region": SG}, {"id": "micro_3_1"}, {"id": "small_4_1"},
])
def test_unacceptable_local_bundle_cannot_be_ordered(queued, change):
    queued[3].list_plans.return_value = [replace(plan(HK, LOCAL), **change)]
    node, op, target, _ = execute(queued)
    assert op.status == "CANCELLED" and op.error_code.startswith("BUNDLE_")
    assert not node.consumes_quota and not op.steps.filter(name="cloud.create.intent").exists()
    target.create_instance.assert_not_called()


@pytest.mark.parametrize("problem", [
    "ambiguous", "missing", "inactive", "image", "platform", "power", "unknown",
    "unreadable", "expensive", "disabled", "template", "exact_inactive",
])
def test_unverified_or_stale_never_writes(queued, problem):
    _, _, _, target, source_factory = queued
    source = source_factory.return_value
    image = target.list_images.return_value[0]
    if problem == "ambiguous":
        target.list_plans.return_value.append(plan(HK, "small_3_2"))
    elif problem == "missing":
        source.list_plans.return_value = []
    elif problem == "inactive":
        source.list_plans.return_value = [replace(plan(SG, BASE), active=False)]
    elif problem == "image":
        target.list_images.return_value = []
    elif problem == "platform":
        target.list_images.return_value = [replace(image, architecture="WINDOWS")]
    elif problem == "power":
        target.list_images.return_value = [replace(image, min_power=501)]
    elif problem == "unknown":
        source.list_plans.return_value = [replace(plan(SG, BASE), price=None)]
    elif problem == "unreadable":
        target.list_plans.side_effect = TimeoutError()
    elif problem == "expensive":
        source.list_plans.return_value = [replace(plan(SG, BASE), price=Decimal("11"))]
    elif problem == "exact_inactive":
        target.list_plans.return_value.append(replace(plan(HK, BASE), active=False))
    else:
        def drift(region):
            if problem == "disabled":
                NodePool.objects.update(allow_create=False)
            else:
                NodeAutomationSetting.objects.update(pool_sync_creation_templates=[])
            return [image]

        target.list_images.side_effect = drift
    node, op, target, _ = execute(queued)
    assert op.status == "CANCELLED" and not node.consumes_quota
    assert not op.steps.filter(name="cloud.create.intent").exists()
    target.create_instance.assert_not_called()


def test_unknown_write_after_mapping_only_adopts(queued, admin):
    queued[3].fail_after_create = True
    node, op, target, _ = execute(queued)
    assert op.status == "NEEDS_RECONCILIATION" and node.plan_id == LOCAL
    target.list_plans.reset_mock()
    OperationService.retry(op.pk, admin=admin)
    node, op, target, _ = execute(queued)
    assert op.status == "SUCCEEDED" and node.plan_id == LOCAL
    assert target.create_calls == 1
    target.list_plans.assert_not_called()


def test_same_id_in_existing_region_still_caps_price(queued):
    _, node, _, target, _ = queued
    from uuid import uuid4

    ManagedNode.objects.create(
        pool=node.pool, region=SG, plan_id=BASE, image_id=IMAGE,
        cloud_account=node.cloud_account, cloud_credential_version=node.cloud_credential_version,
        operation_key=uuid4(), deterministic_name="existing", external_id="existing",
    )
    target.list_plans.return_value = [replace(plan(HK, BASE), price=Decimal("13"))]
    node, op, target, _ = execute(queued)
    assert op.status == "CANCELLED" and not node.consumes_quota
    target.create_instance.assert_not_called()


def test_manual_creation_does_not_translate_template(prepared_node):
    node, op = prepared_node
    lifecycle, _ = make_lifecycle(node)
    provider = lifecycle.provider_for(node, None)
    provider.list_plans = Mock(side_effect=AssertionError)
    provider.list_images = Mock(side_effect=AssertionError)
    lifecycle.create(node.pk, operation_id=op.pk)
    op.refresh_from_db()
    assert op.status == "SUCCEEDED"
    provider.list_plans.assert_not_called()
    provider.list_images.assert_not_called()


def test_local_transfer_allowance_is_region_specific(queued):
    queued[3].list_plans.return_value = [replace(plan(HK, LOCAL), transfer_gb=1500)]
    node, op, target, _ = execute(queued)
    assert op.status == "SUCCEEDED" and node.plan_id == LOCAL
    assert target.create_calls == 1


def test_replacement_resolves_approved_plan_without_changing_original(queued):
    from apps.nodes.regional_plans import resolve_automatic_plan

    _, node, _, reader, factory = queued
    original = replace(plan(SG, "micro_3_0"), price=Decimal(7), transfer_gb=2048)
    factory.return_value.list_plans.return_value.append(original)
    reader.list_plans.return_value.append(
        replace(original, id="micro_3_1", region=HK, transfer_gb=1024),
    )
    assert resolve_automatic_plan(node, reader, template_plan_id="micro_3_0") == "micro_3_1"
    assert node.plan_id == BASE
