from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.identity.models import NodeAutomationSetting
from apps.nodes.lifecycle import NodeLifecycle
from apps.nodes.models import ManagedNode, NodePool
from apps.nodes.tasks import schedule_node_pool_sync
from apps.operations.handlers import handle_operation
from apps.operations.models import Operation, OutboxEvent
from common.errors import DomainError
from providers.base import Image, ResourceRef

from .test_regional_plans import plan

pytestmark = pytest.mark.django_db


@pytest.fixture
def failed_bundle(admin, cloud_account, monkeypatch):
    NodePool.objects.create(name="pool", region="ap-east-1", quota=1)
    NodeAutomationSetting.objects.create(
        pool_sync_enabled=True,
        pool_sync_creation_templates=[{
            "cloud_account_id": str(cloud_account.pk),
            "plan_id": "small_3_0",
            "image_id": "ubuntu_24_04",
        }],
    )
    assert schedule_node_pool_sync()["created"] == 1
    op = Operation.objects.get(kind="node.create")
    node = ManagedNode.objects.get(pk=op.target_id)
    op.outbox_events.update(delivered_at=timezone.now())
    op.status = "NEEDS_RECONCILIATION"
    op.error_code = "CLOUD_PROVIDER_ERROR"
    op.current_step = "cloud.create.intent"
    op.can_cancel = False
    op.lease_fence = 1
    op.save()
    node.observation_error = op.error_code
    node.provisioning_state = "RECONCILIATION"
    node.save()
    NodeLifecycle._record_step(op, name="cloud.create.lookup", status="STARTED")
    NodeLifecycle._record_step(op, name=op.current_step, status="STARTED")
    step = NodeLifecycle._record_step(
        op, name=op.current_step, status="FAILED", evidence={"error_code": op.error_code},
    )
    step.finished_at = timezone.now() - timedelta(minutes=15)
    step.save()
    reader = Mock(spec=[
        "validate_credentials", "list_plans", "list_images", "list_instances", "get_instance",
    ])
    reader.validate_credentials.return_value = cloud_account
    reader.list_plans.return_value = [SimpleNamespace(id="small_3_1", region=node.region)]
    reader.list_instances.return_value = ()
    reader.get_instance.side_effect = DomainError(
        "RESOURCE_NOT_FOUND", "未找到",
        details={"provider": "aws_lightsail", "provider_code": "NotFoundException"},
    )
    monkeypatch.setattr("apps.nodes.failed_bundle.build_read_provider", lambda *a, **kw: reader)
    resolver = Mock(return_value="small_3_1")
    monkeypatch.setattr("apps.nodes.failed_bundle.resolve_automatic_plan", resolver)
    return op, node, reader, resolver


def run(op, *, apply=True, replacement_plan_id=None):
    output = StringIO()
    args = ["--apply"] if apply else []
    if replacement_plan_id is not None:
        args += ["--replacement-plan-id", replacement_plan_id]
    call_command("reconcile_failed_bundle", str(op.pk), *args, stdout=output)
    return output.getvalue()


def test_preview_then_release_exactly_once_without_resubmission(failed_bundle):
    op, node, reader, _ = failed_bundle
    events = AuditEvent.objects.filter(action="operation.reconcile.node.create")
    assert "DRY_RUN" in run(op, apply=False)
    reader.get_instance.assert_called_once_with(
        ResourceRef(NodeLifecycle._account_ref(node), node.region, node.deterministic_name)
    )
    assert not events.exists() and op.steps.count() == 3
    assert ManagedNode.objects.get().consumes_quota
    assert "RELEASED" in run(op)
    assert "ALREADY_RELEASED" in run(op)
    assert reader.get_instance.call_count == 2
    node.refresh_from_db()
    op.refresh_from_db()
    assert not node.consumes_quota and node.desired_state == node.provisioning_state == "DELETED"
    assert op.status == "FAILED" and op.lease_fence == 2 and op.steps.count() == 4
    assert events.get().metadata["operation_id"] == str(op.pk)
    assert handle_operation(str(op.pk))["status"] == "FAILED"
    assert Operation.objects.count() == 1 and OutboxEvent.objects.count() == 1


def test_rollback_if_audit_fails(failed_bundle, monkeypatch):
    op, node, *_ = failed_bundle
    monkeypatch.setattr("apps.audit.services.AuditService.append", Mock(side_effect=RuntimeError))
    with pytest.raises(RuntimeError):
        run(op)
    op.refresh_from_db()
    node.refresh_from_db()
    assert op.status == "NEEDS_RECONCILIATION" and op.steps.count() == 3
    assert node.consumes_quota and node.provisioning_state == "RECONCILIATION"


@pytest.mark.parametrize("risk", [
    "manual", "unknown", "receipt", "age", "lease", "resource", "task", "template",
    "changed", "name", "tag", "partial", "ambiguous", "present", "plan", "cost", "account",
    "renamed", "invalid_params", "outbox",
])
def test_release_requires_conclusive_unchanged_evidence(failed_bundle, risk):
    op, node, reader, resolver = failed_bundle
    if risk == "manual":
        del op.params["automation"]
        op.save()
    elif risk == "unknown":
        op.error_code = "CLOUD_WRITE_OUTCOME_UNKNOWN"
        op.save()
    elif risk == "receipt":
        op.steps.filter(status="FAILED").update(external_request_id="receipt")
    elif risk == "age":
        op.steps.filter(status="FAILED").update(finished_at=timezone.now())
    elif risk == "lease":
        op.lease_owner = "worker"
        op.save()
    elif risk == "resource":
        node.resources.create(kind="instance", external_id="existing")
    elif risk == "renamed":
        node.deterministic_name = "unrelated"
        node.save()
    elif risk == "invalid_params":
        op.params = []
        op.save()
    elif risk == "outbox":
        op.outbox_events.update(delivered_at=None)
    elif risk == "task":
        Operation.objects.create(
            kind="node.refresh", target_id=node.pk, admin=op.admin,
            idempotency_key=op.idempotency_key,
        )
    elif risk == "template":
        NodeAutomationSetting.objects.update(pool_sync_creation_templates=[])
    elif risk == "changed":
        def change_policy(region):
            Operation.objects.filter(pk=op.pk).update(lease_fence=2)
            return ()

        reader.list_instances.side_effect = change_policy
    elif risk in {"name", "tag"}:
        name = node.deterministic_name if risk == "name" else "other"
        reader.list_instances.return_value = [SimpleNamespace(
            name=name, ref=ResourceRef(NodeLifecycle._account_ref(node), node.region, name),
            tags={"xray-node": str(node.pk)} if risk == "tag" else {},
        )]
    elif risk == "partial":
        reader.list_instances.side_effect = DomainError("CLOUD_INVENTORY_INVALID", "不完整")
    elif risk == "ambiguous":
        reader.get_instance.side_effect = DomainError("RESOURCE_NOT_FOUND", "响应缺少实例字段")
    elif risk == "present":
        reader.get_instance.side_effect = None
    elif risk == "plan":
        reader.list_plans.return_value.append(SimpleNamespace(id=node.plan_id, region=node.region))
    elif risk == "cost":
        resolver.side_effect = DomainError("PRICE_MISMATCH", "费用变更")
    elif risk == "account":
        reader.validate_credentials.return_value = SimpleNamespace(
            provider="aws_lightsail", external_account_id="other",
        )
    with pytest.raises(CommandError):
        run(op)
    op.refresh_from_db()
    assert op.status == "NEEDS_RECONCILIATION" and op.steps.count() == 3
    assert ManagedNode.objects.get().consumes_quota
    assert not AuditEvent.objects.filter(action="operation.reconcile.node.create").exists()


@pytest.fixture
def changed_bundle(failed_bundle):
    op, node, reader, resolver = failed_bundle
    setting = NodeAutomationSetting.objects.get()
    setting.pool_sync_creation_templates[0]["plan_id"] = "micro_3_0"
    setting.policy_version += 1
    setting.save()
    reader.list_plans.return_value = [
        SimpleNamespace(id="small_3_1", price=Decimal("12"), currency="USD", region=node.region),
        SimpleNamespace(id="micro_3_1", price=Decimal("7"), currency="USD", region=node.region),
    ]

    def resolve(target, provider, *, template_plan_id=None):
        assert target.plan_id == "small_3_0" and provider is reader
        return {None: "small_3_1", "micro_3_0": "micro_3_1"}[template_plan_id]

    resolver.side_effect = resolve
    return op, node, reader, resolver, setting


@pytest.mark.parametrize("price", ["7", "12"])
def test_explicit_template_change_does_not_mutate_failed_order(changed_bundle, price):
    op, node, reader, resolver, _ = changed_bundle
    reader.list_plans.return_value[1].price = Decimal(price)
    with pytest.raises(CommandError, match="BUNDLE_TEMPLATE_CHANGED"):
        run(op)
    assert "DRY_RUN" in run(op, apply=False, replacement_plan_id="micro_3_0")
    assert ManagedNode.objects.get().consumes_quota
    assert "RELEASED" in run(op, replacement_plan_id="micro_3_0")
    assert resolver.call_count == 4 and reader.get_instance.call_count == 2
    op.refresh_from_db()
    node.refresh_from_db()
    assert not node.consumes_quota and op.status == "FAILED"
    assert op.params["plan_id"] == node.plan_id == "small_3_0"
    audit = AuditEvent.objects.get(action="operation.reconcile.node.create")
    assert audit.metadata["replacement_plan_id"] == "micro_3_0"
    assert audit.metadata["resolved_plan_id"] == "micro_3_1"
    assert Operation.objects.count() == 1 and OutboxEvent.objects.count() == 1


def test_micro_template_reconciles_old_small_reservation_in_hong_kong(changed_bundle, monkeypatch):
    from apps.nodes.regional_plans import resolve_automatic_plan

    op, node, reader, _, _ = changed_bundle
    monkeypatch.setattr("apps.nodes.failed_bundle.resolve_automatic_plan", resolve_automatic_plan)
    source = Mock()
    source.list_plans.return_value = [
        plan("ap-southeast-1", "small_3_0"),
        replace(plan("ap-southeast-1", "micro_3_0"), price=Decimal("7"), ram_gb=Decimal("1")),
    ]
    monkeypatch.setattr("providers.registry.build_read_provider", Mock(return_value=source))
    small, micro = source.list_plans.return_value
    reader.list_plans.return_value = [
        replace(small, id="small_3_1", region=node.region, transfer_gb=1536),
        replace(micro, id="micro_3_1", region=node.region, transfer_gb=1536),
    ]
    reader.list_images.return_value = [
        Image(node.image_id, node.region, "Ubuntu", "LINUX_UNIX", "ubuntu", True, 0),
    ]
    assert "RELEASED" in run(op, replacement_plan_id="micro_3_0")
    op.refresh_from_db()
    assert op.result["resolved_plan_id"] == "micro_3_1"
    assert op.params["plan_id"] == "small_3_0"


@pytest.mark.parametrize("risk", [
    "mismatch", "account", "image", "higher", "unknown", "currency", "unavailable",
    "price_missing", "nonfinite", "ambiguous", "unresolved", "changed", "instance", "unknown_write",
])
def test_explicit_replacement_requires_binding_and_comparable_price(changed_bundle, risk):
    op, node, reader, resolver, setting = changed_bundle
    plans = reader.list_plans.return_value
    if risk == "account":
        setting.pool_sync_creation_templates[0]["cloud_account_id"] = str(uuid4())
        setting.save()
    elif risk == "image":
        setting.pool_sync_creation_templates[0]["image_id"] = "other"
        setting.save()
    elif risk == "higher":
        plans[1].price = Decimal("12.01")
    elif risk == "unknown":
        plans[0].price = None
    elif risk == "currency":
        plans[1].currency = "EUR"
    elif risk == "unavailable":
        plans.pop()
    elif risk == "price_missing":
        plans[1].price = None
    elif risk == "nonfinite":
        plans[0].price = Decimal("Infinity")
    elif risk == "ambiguous":
        plans.append(plans[1])
    elif risk == "unresolved":
        resolver.side_effect = ["small_3_1", DomainError("BUNDLE_NO_UNIQUE_MATCH", "未匹配")]
    elif risk == "changed":
        def change_template(region):
            NodeAutomationSetting.objects.update(pool_sync_creation_templates=[])
            return ()

        reader.list_instances.side_effect = change_template
    elif risk == "instance":
        reader.get_instance.side_effect = None
    elif risk == "unknown_write":
        op.error_code = "CLOUD_WRITE_OUTCOME_UNKNOWN"
        op.save()
    with pytest.raises(CommandError, match="^BUNDLE_"):
        run(op, replacement_plan_id="nano_3_0" if risk == "mismatch" else "micro_3_0")
    op.refresh_from_db()
    node.refresh_from_db()
    assert node.consumes_quota and op.status == "NEEDS_RECONCILIATION"
    assert not AuditEvent.objects.filter(action="operation.reconcile.node.create").exists()
