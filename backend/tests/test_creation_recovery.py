import pytest
from django.utils import timezone

from apps.identity.models import NodeAutomationSetting
from apps.nodes.models import ManagedNode, NodePool, NodeResource
from apps.nodes.quota import set_allocations
from apps.nodes.tasks import schedule_node_pool_sync
from apps.operations.claims import claim_operation
from apps.operations.handlers import handle_operation
from apps.operations.models import Operation
from apps.operations.services import OperationService
from common.errors import DomainError

from .test_node_lifecycle import make_lifecycle

pytestmark = pytest.mark.django_db


def configure(pool, account, count=1):
    set_allocations(pool.pk, [{"region": pool.region, "quota": count}])
    return NodeAutomationSetting.objects.create(
        pool_sync_enabled=True,
        pool_sync_creation_templates=[{
            "cloud_account_id": str(account.pk),
            "plan_id": "nano",
            "image_id": "debian-12",
        }],
    )


def fake_worker(node, monkeypatch):
    lifecycle, _ = make_lifecycle(node)
    provider = lifecycle.provider_for(node, None)
    monkeypatch.setattr("apps.operations.handlers.NodeLifecycle", lambda: lifecycle)
    return provider


@pytest.mark.parametrize(
    "change", ["disabled", "quota", "pool", "account", "template", "conflict", "removed"]
)
@pytest.mark.parametrize("only_fill", [True, False])
def test_queued_create_observes_current_policy(admin, cloud_account, monkeypatch, change, only_fill):
    pool = NodePool.objects.create(name="review", region="us-east-1")
    setting = configure(pool, cloud_account)
    assert schedule_node_pool_sync(scale_up_only=only_fill)["created"] == 1
    op = Operation.objects.get(kind="node.create")
    node = ManagedNode.objects.get(pk=op.target_id)
    provider = fake_worker(node, monkeypatch)
    if change == "quota":
        set_allocations(pool.pk, [{"region": pool.region, "quota": 0}])
    elif change == "pool":
        NodePool.objects.update(allow_create=False)
    elif change == "account":
        cloud_account.enabled = False
        cloud_account.save()
    else:
        if change == "disabled":
            setting.pool_sync_enabled = False
        elif change == "removed":
            setting.pool_sync_creation_templates = []
        elif change == "conflict":
            template = setting.pool_sync_creation_templates[0]
            setting.pool_sync_creation_templates = [
                {**template, "region": node.region},
                {**template, "region": "ap-east-1", "plan_id": "micro"},
            ]
        else:
            setting.pool_sync_creation_templates[0]["image_id"] = "changed"
        setting.policy_version += 1
        setting.save()
    assert handle_operation(str(op.pk))["status"] == "CANCELLED"
    node.refresh_from_db()
    assert provider.create_calls == 0
    assert not node.consumes_quota


def test_oldest_reservation_wins_even_when_delivered_last(admin, cloud_account, monkeypatch):
    pool = NodePool.objects.create(name="review", region="us-east-1")
    configure(pool, cloud_account, 3)
    assert schedule_node_pool_sync()["created"] == 3
    NodeAutomationSetting.objects.update(policy_version=2, daily_restart_enabled=True)
    set_allocations(pool.pk, [{"region": pool.region, "quota": 1}])
    oldest, *others = ManagedNode.objects.order_by("created_at", "pk")
    provider = fake_worker(oldest, monkeypatch)
    for node in [*others, oldest]:
        handle_operation(str(Operation.objects.get(target_id=node.pk).pk))
    assert list(ManagedNode.objects.filter(consumes_quota=True)) == [oldest]
    assert provider.create_calls == 1
    assert oldest.deterministic_name in provider.instances


def test_existing_instance_takes_precedence_over_older_reservation(
    admin, cloud_account, monkeypatch
):
    pool = NodePool.objects.create(name="review", region="us-east-1")
    configure(pool, cloud_account, 2)
    schedule_node_pool_sync()
    first, second = ManagedNode.objects.order_by("created_at", "pk")
    provider = fake_worker(first, monkeypatch)
    assert handle_operation(str(Operation.objects.get(target_id=second.pk).pk))["status"] == "SUCCEEDED"
    set_allocations(pool.pk, [{"region": pool.region, "quota": 1}])
    assert handle_operation(str(Operation.objects.get(target_id=first.pk).pk))["status"] == "CANCELLED"
    assert provider.create_calls == 1


@pytest.mark.parametrize("allowed", [True, False])
def test_legacy_task_follows_live_creation_switch(prepared_node, monkeypatch, allowed):
    node, op = prepared_node
    NodePool.objects.update(allow_create=allowed)
    provider = fake_worker(node, monkeypatch)
    status = handle_operation(str(op.pk))["status"]
    assert status == ("SUCCEEDED" if allowed else "CANCELLED")
    assert provider.create_calls == int(allowed)


def test_cancelled_before_claim_frees_slot_once(prepared_node, admin, cloud_account):
    node, op = prepared_node
    configure(node.pool, cloud_account)
    OperationService.cancel(op.pk, admin=admin)
    assert handle_operation(str(op.pk))["status"] == "CANCELLED"
    assert schedule_node_pool_sync()["created"] == 1
    assert handle_operation(str(op.pk))["status"] == "CANCELLED"
    node.refresh_from_db()
    assert not node.consumes_quota
    assert ManagedNode.objects.filter(consumes_quota=True).count() == 1


@pytest.mark.parametrize("evidence", ["claim", "external", "resource", "step"])
def test_cancel_refuses_reservations_with_write_risk(prepared_node, admin, evidence):
    node, op = prepared_node
    if evidence == "claim":
        claim_operation(op.pk, worker_id="test")
    elif evidence == "external":
        ManagedNode.objects.filter(pk=node.pk).update(external_id="instance")
    elif evidence == "resource":
        NodeResource.objects.create(node=node, kind="instance", external_id="instance")
    else:
        op.steps.create(name="cloud.create", phase="cloud", status="UNKNOWN")
    with pytest.raises(DomainError) as caught:
        OperationService.cancel(op.pk, admin=admin)
    assert caught.value.code == "OPERATION_NOT_CANCELLABLE"
    node.refresh_from_db()
    assert node.consumes_quota


@pytest.mark.parametrize("failure", [1, 2])
def test_lookup_failure_can_be_retried_without_second_write(prepared_node, admin, monkeypatch, failure):
    from apps.operations.outbox import dispatch_pending

    node, op = prepared_node
    provider = fake_worker(node, monkeypatch)
    lookup = provider.find_instance_by_request
    calls = 0

    def fail_once(*args):
        nonlocal calls
        calls += 1
        if calls == failure:
            raise DomainError("CLOUD_READ_FAILED", "模拟失败", status_code=502)
        return lookup(*args)

    provider.find_instance_by_request = fail_once
    assert dispatch_pending(lambda *_: None) == 1
    assert handle_operation(str(op.pk))["status"] == "NEEDS_RECONCILIATION"
    op.refresh_from_db()
    assert not op.lease_owner and op.lease_expires_at is None
    assert not op.can_cancel and op.current_step
    assert provider.create_calls == failure - 1
    assert handle_operation(str(op.pk))["status"] == "NEEDS_RECONCILIATION"
    OperationService.retry(op.pk, admin=admin)
    assert dispatch_pending(lambda *_: None) == 1
    assert handle_operation(str(op.pk))["status"] == "SUCCEEDED"
    assert handle_operation(str(op.pk))["status"] == "SUCCEEDED"
    assert provider.create_calls == 1


def test_write_intent_survives_unexpected_error_and_empty_inventory(prepared_node, admin, monkeypatch):
    node, op = prepared_node
    provider = fake_worker(node, monkeypatch)
    calls = []

    def fail(*args, **kwargs):
        calls.append(op.steps.filter(name="cloud.create.intent").exists())
        raise TimeoutError

    provider.create_instance = fail
    assert handle_operation(str(op.pk))["status"] == "NEEDS_RECONCILIATION"
    OperationService.retry(op.pk, admin=admin)
    assert handle_operation(str(op.pk))["status"] == "NEEDS_RECONCILIATION"
    assert calls == [True]
    node.refresh_from_db()
    assert node.consumes_quota


def test_lease_expiry_independent_of_scheduler_and_never_recreates(
    prepared_node, admin, monkeypatch, settings
):
    from apps.operations.tasks import recover_expired_creates

    node, op = prepared_node
    provider = fake_worker(node, monkeypatch)
    now = timezone.now()
    monkeypatch.setattr("apps.operations.tasks.timezone.now", lambda: now)
    assert any(s["task"] == recover_expired_creates.name for s in settings.CELERY_BEAT_SCHEDULE.values())
    claim = claim_operation(op.pk, worker_id="old")
    assert recover_expired_creates() == 0
    Operation.objects.filter(pk=op.pk).update(lease_expires_at=now)
    assert recover_expired_creates() == 1
    assert recover_expired_creates() == 0
    op.refresh_from_db()
    assert op.status == "NEEDS_RECONCILIATION"
    assert not op.lease_owner and op.lease_fence > claim.fence
    OperationService.retry(op.pk, admin=admin)
    assert handle_operation(str(op.pk))["status"] == "NEEDS_RECONCILIATION"
    assert provider.create_calls == 0


def test_old_claim_can_only_adopt_even_after_policy_change(prepared_node, admin, monkeypatch):
    node, op = prepared_node
    provider = fake_worker(node, monkeypatch)
    provider.fail_after_create = True
    assert handle_operation(str(op.pk))["status"] == "NEEDS_RECONCILIATION"
    NodePool.objects.update(allow_create=False)
    OperationService.retry(op.pk, admin=admin)
    assert handle_operation(str(op.pk))["status"] == "SUCCEEDED"
    assert provider.create_calls == 1


def test_scheduler_blocks_missing_current_version(admin, cloud_account):
    pool = NodePool.objects.create(name="review", region="us-east-1")
    configure(pool, cloud_account)
    cloud_account.credential_version += 1
    cloud_account.save()
    result = schedule_node_pool_sync()
    assert result["created"] == 0 and result["blocked"] == 1


def test_queue_policy_checked_again_after_cloud_read(prepared_node, monkeypatch):
    node, op = prepared_node
    provider = fake_worker(node, monkeypatch)

    def find(*_args):
        NodePool.objects.update(allow_create=False)
        return ()

    provider.find_instance_by_request = find
    assert handle_operation(str(op.pk))["status"] == "CANCELLED"
    assert provider.create_calls == 0


def test_initialization_failure_does_not_consume_write_attempt(prepared_node, admin):
    node, op = prepared_node
    lifecycle, _ = make_lifecycle(node)
    provider = lifecycle.provider_for(node, None)
    lifecycle.reader_factory = lambda _: provider
    build = lifecycle.provider_factory

    def fail(*args):
        raise RuntimeError

    lifecycle.provider_factory = fail
    lifecycle.create(node.pk, operation_id=op.pk)
    assert not op.steps.filter(name="cloud.create.intent").exists()
    lifecycle.provider_factory = build
    OperationService.retry(op.pk, admin=admin)
    lifecycle.create(node.pk, operation_id=op.pk)
    op.refresh_from_db()
    assert op.status == "SUCCEEDED" and provider.create_calls == 1


def test_legacy_claim_without_steps_takes_precedence(admin, cloud_account, monkeypatch):
    pool = NodePool.objects.create(name="review", region="us-east-1")
    configure(pool, cloud_account, 2)
    schedule_node_pool_sync()
    first, second = ManagedNode.objects.order_by("created_at", "pk")
    Operation.objects.filter(target_id=second.pk).update(
        status="NEEDS_RECONCILIATION", lease_fence=1,
        params={"region": second.region, "account_id": str(cloud_account.pk)},
    )
    set_allocations(pool.pk, [{"region": pool.region, "quota": 1}])
    provider = fake_worker(first, monkeypatch)
    assert handle_operation(str(Operation.objects.get(target_id=first.pk).pk))["status"] == "CANCELLED"
    assert provider.create_calls == 0


def test_disabled_and_unreadable_account_cancels_without_lookup(prepared_node, cloud_account):
    node, op = prepared_node
    lifecycle, _ = make_lifecycle(node)
    cloud_account.enabled = False
    cloud_account.save()

    def unavailable(*_args):
        raise RuntimeError

    lifecycle.reader_factory = unavailable
    lifecycle.create(node.pk, operation_id=op.pk)
    op.refresh_from_db()
    node.refresh_from_db()
    assert op.status == "CANCELLED" and not node.consumes_quota


def test_ambiguous_lookup_then_empty_does_not_request_another_instance(prepared_node, admin):
    node, op = prepared_node
    lifecycle, _ = make_lifecycle(node)
    provider = lifecycle.provider_for(node, None)
    lookup = provider.find_instance_by_request
    provider.find_instance_by_request = lambda *_: (object(), object())
    lifecycle.create(node.pk, operation_id=op.pk)
    provider.find_instance_by_request = lookup
    OperationService.retry(op.pk, admin=admin)
    lifecycle.create(node.pk, operation_id=op.pk)
    assert provider.create_calls == 0


def test_claim_and_renew_expire_from_locked_read(prepared_node, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from django.db.models import QuerySet

    from apps.operations.claims import renew_claim

    _, op = prepared_node
    clock = [datetime(2026, 12, 13, tzinfo=UTC)]
    original = QuerySet.get

    def read_after_wait(queryset, *args, **kwargs):
        if queryset.model is Operation and queryset.query.select_for_update:
            clock[0] += timedelta(seconds=1)
        return original(queryset, *args, **kwargs)

    monkeypatch.setattr(QuerySet, "get", read_after_wait)
    monkeypatch.setattr(timezone, "now", lambda: clock[0])
    claim = claim_operation(op.pk, worker_id="test", lease_seconds=10)
    assert claim.expires_at == clock[0] + timedelta(seconds=10)
    renewed = renew_claim(claim, lease_seconds=10)
    assert renewed.expires_at == clock[0] + timedelta(seconds=10)
