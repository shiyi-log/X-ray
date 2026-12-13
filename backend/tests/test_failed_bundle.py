from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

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
from providers.base import ResourceRef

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
    reader = Mock(spec=["validate_credentials", "list_plans", "list_instances", "get_instance"])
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


def run(op, *, apply=True):
    output = StringIO()
    args = ["--apply"] if apply else []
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
