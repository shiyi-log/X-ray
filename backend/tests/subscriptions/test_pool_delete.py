from datetime import timedelta
from uuid import uuid4

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.operations.models import ActionPreview, Operation, OutboxEvent
from apps.subscriptions.models import AccessProfile, Subscription
from apps.subscriptions.tokens import TokenGone, TokenService
from common.errors import DomainError

pytestmark = pytest.mark.django_db


@pytest.fixture
def pool_client(admin):
    client = APIClient(enforce_csrf_checks=True)
    session = client.session
    session["admin_id"] = str(admin.pk)
    session["session_version"] = admin.session_version
    session["absolute_expires_at"] = (timezone.now() + timedelta(hours=1)).isoformat()
    session.save()
    csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    client.credentials(HTTP_X_CSRFTOKEN=csrf)
    return client


def test_delete_issued_entry_disables_link_and_retains_history(pool_client):
    profile = AccessProfile.objects.create(name="pool-delete-a")
    issued = TokenService.issue(profile.pk)
    other = AccessProfile.objects.create(name="pool-delete-b")
    survivor = TokenService.issue(other.pk)
    url = f"/api/v1/subscriptions/{issued.subscription_id}/"
    key = str(uuid4())
    accepted = pool_client.delete(url, HTTP_IDEMPOTENCY_KEY=key)
    assert accepted.status_code == 202
    data = accepted.json()
    assert data["link_revoked"] is True
    assert data["target_id"] == str(profile.pk)
    operation = Operation.objects.get(pk=data["operation_id"], kind="subscription.revoke")
    assert not operation.can_cancel and operation.preview_id is None
    assert not ActionPreview.objects.exists()
    assert OutboxEvent.objects.filter(operation=operation).count() == 1
    assert AuditEvent.objects.filter(
        action="operation.submit.subscription.revoke", target_id=str(profile.pk)
    ).exists()
    profile.refresh_from_db()
    assert profile.status == "REVOKING" and profile.publishing_frozen
    assert Subscription.objects.get(pk=issued.subscription_id).status == "REVOKED"
    with pytest.raises(TokenGone):
        TokenService.resolve(issued.raw_token)
    assert TokenService.resolve(survivor.raw_token).pk == survivor.subscription_id
    for collection in ("subscriptions", "access-profiles"):
        base = f"/api/v1/{collection}/"
        assert pool_client.get(base).json()["total"] == 2
        active = pool_client.get(base, {"in_pool": "true", "page_size": 1}).json()
        assert active["total"] == 1
        assert active["items"][0]["id"] == str(
            survivor.subscription_id if collection == "subscriptions" else other.pk
        )
    replay = pool_client.delete(url, HTTP_IDEMPOTENCY_KEY=key)
    assert replay.status_code == 202 and replay.json() == data
    assert pool_client.delete(url, HTTP_IDEMPOTENCY_KEY=str(uuid4())).status_code == 409
    assert Operation.objects.filter(kind="subscription.revoke").count() == 1


def test_delete_unissued_entry_does_not_issue_or_delete_a_new_link(pool_client):
    profile = AccessProfile.objects.create(name="pool-pending")
    url = f"/api/v1/access-profiles/{profile.pk}/"
    key = str(uuid4())
    response = pool_client.delete(url, HTTP_IDEMPOTENCY_KEY=key)
    assert response.status_code == 202
    assert response.json()["link_revoked"] is False
    assert pool_client.delete(url, HTTP_IDEMPOTENCY_KEY=key).json() == response.json()
    detail = pool_client.get(response["Location"])
    assert detail.status_code == 200
    assert detail.json()["link_revoked"] is False
    assert not Subscription.objects.exists()
    assert pool_client.get("/api/v1/access-profiles/?in_pool=true").json()["total"] == 0
    with pytest.raises(DomainError) as exc:
        TokenService.issue(profile.pk)
    assert exc.value.code == "PROFILE_NOT_ACTIVE"
    other = AccessProfile.objects.create(name="just-issued")
    issued = TokenService.issue(other.pk)
    stale = pool_client.delete(
        f"/api/v1/access-profiles/{other.pk}/", HTTP_IDEMPOTENCY_KEY=str(uuid4())
    )
    assert stale.status_code == 409
    assert TokenService.resolve(issued.raw_token).pk == issued.subscription_id


@pytest.mark.parametrize("issued", [True, False])
def test_delete_pool_entry_requires_session_csrf_and_key(pool_client, issued):
    profile = AccessProfile.objects.create(name="guarded-entry")
    url = f"/api/v1/access-profiles/{profile.pk}/"
    if issued:
        url = f"/api/v1/subscriptions/{TokenService.issue(profile.pk).subscription_id}/"
    assert APIClient().delete(url, HTTP_IDEMPOTENCY_KEY=str(uuid4())).status_code == 401
    assert pool_client.delete(url).status_code == 400
    pool_client.credentials()
    assert pool_client.delete(url, HTTP_IDEMPOTENCY_KEY=str(uuid4())).status_code == 403
    profile.refresh_from_db()
    assert profile.status == "ACTIVE"
    assert not Operation.objects.filter(kind="subscription.revoke").exists()


def test_pool_delete_honors_node_preflight_and_rolls_back(pool_client, monkeypatch):
    profile = AccessProfile.objects.create(name="blocked-revocation")
    issued = TokenService.issue(profile.pk)

    def unavailable(target, *, pool_delete):
        assert pool_delete
        assert target.pk == profile.pk
        raise DomainError("REVOCATION_UNCONFIRMED", "节点状态未确认", status_code=409)

    monkeypatch.setattr(
        "apps.subscriptions.revocation_runtime.validate_request_profile", unavailable
    )
    resp = pool_client.delete(
        f"/api/v1/subscriptions/{issued.subscription_id}/", HTTP_IDEMPOTENCY_KEY=str(uuid4())
    )
    assert resp.status_code == 409 and resp.json()["code"] == "REVOCATION_UNCONFIRMED"
    assert TokenService.resolve(issued.raw_token).pk == issued.subscription_id
    assert not Operation.objects.filter(kind="subscription.revoke").exists()


def test_deleted_name_can_be_reused_without_reactivating_old_subscription(pool_client):
    old = AccessProfile.objects.create(name="reuse")
    issued = TokenService.issue(old.pk)
    url = f"/api/v1/subscriptions/{issued.subscription_id}/"
    response = pool_client.delete(url, HTTP_IDEMPOTENCY_KEY=str(uuid4()))
    assert response.status_code == 202

    def create():
        return pool_client.post(
            "/api/v1/access-profiles/", {"name": "reuse"},
            format="json", HTTP_IDEMPOTENCY_KEY=str(uuid4()),
        )

    new = create()
    assert new.status_code == 201
    assert new.json()["id"] != str(old.pk)
    assert create().status_code == 409
    old.refresh_from_db()
    assert old.name == "reuse" and old.status == "REVOKING"
    with pytest.raises(TokenGone):
        TokenService.resolve(issued.raw_token)


@pytest.mark.parametrize(
    ("condition", "reason"),
    [
        ("unsupported", "REVOCATION_PROTOCOL_UNSUPPORTED"),
        ("mismatch", "REVOCATION_PROBE_UNCONFIRMED"),
        ("missing_control", "REVOCATION_POSITIVE_CONTROL_UNAVAILABLE"),
    ],
)
def test_pool_delete_revokes_link_and_reports_unconfirmed_nodes(
    pool_client, admin, ready_node, condition, reason
):
    from apps.nodes.models import NodeProtocol
    from apps.operations.services import OperationService
    from apps.subscriptions.credentials import CredentialService
    from apps.subscriptions.revocation import RevocationService

    profile = AccessProfile.objects.create(name="pending-cleanup")
    issued = TokenService.issue(profile.pk)
    protocol = NodeProtocol.objects.create(
        node=ready_node, protocol="vless" if condition == "unsupported" else "shadowsocks",
        port=8388, credential_scope="profile",
    )
    credential = CredentialService.rotate(
        ready_node.pk, profile_ids=[profile.pk], protocol_ids=[protocol.pk]
    )[0]
    ready_node.refresh_from_db()
    if condition != "mismatch":
        ready_node.applied_generation = ready_node.desired_generation
    ready_node.health_state = "UNKNOWN"
    ready_node.save(update_fields=["applied_generation", "health_state"])
    url = f"/api/v1/subscriptions/{issued.subscription_id}/"
    key = str(uuid4())
    response = pool_client.delete(url, HTTP_IDEMPOTENCY_KEY=key)
    assert response.status_code == 202
    data = response.json()
    assert data["link_revoked"] is True and data["unconfirmed_nodes"] == 1
    assert pool_client.delete(url, HTTP_IDEMPOTENCY_KEY=key).json() == data
    assert pool_client.get("/api/v1/subscriptions/?in_pool=true").json()["total"] == 0
    with pytest.raises(TokenGone):
        TokenService.resolve(issued.raw_token)
    operation = Operation.objects.get(pk=data["operation_id"])
    assert not operation.can_cancel
    assert operation.revocation_nodes.get().last_error_code == reason
    assert OutboxEvent.objects.filter(operation=operation).count() == 1

    def unexpected(*args, **kwargs):
        pytest.fail("预检不满足时不能操作或隔离共享节点")

    worker = RevocationService(
        executor_factory=unexpected, lifecycle_factory=unexpected, invalidate_node=unexpected,
    )
    for attempt in range(2):
        if attempt:
            OperationService.retry(operation.pk, admin=admin)
        result = worker.run(operation.pk)
        assert result.status == "PARTIALLY_SUCCEEDED"
        state = result.revocation_nodes.get()
        assert state.status == "REVOCATION_UNCONFIRMED"
        assert state.last_error_code == reason
        assert not Operation.objects.filter(kind="node.quarantine").exists()
        profile.refresh_from_db()
        ready_node.refresh_from_db()
        credential.refresh_from_db()
        assert profile.publishing_frozen and profile.status == "REVOKING"
        assert ready_node.security_state == "OPEN"
        assert credential.revoked_at is None


def test_overview_pool_count_includes_pending_and_excludes_removed_history(pool_client):
    def check(expected, historical):
        counts = pool_client.get("/api/v1/overview").json()["counts"]
        active = pool_client.get("/api/v1/access-profiles/?in_pool=true").json()
        assert counts["subscriptions"] == historical
        assert counts["subscription_pool"] == active["total"] == expected

    for index in range(7):
        profile = AccessProfile.objects.create(name=f"history-{index}")
        issued = TokenService.issue(profile.pk)
        if index < 6:
            response = pool_client.delete(
                f"/api/v1/subscriptions/{issued.subscription_id}/",
                HTTP_IDEMPOTENCY_KEY=str(uuid4()),
            )
            assert response.status_code == 202
    check(1, 7)
    pending = AccessProfile.objects.create(name="pending")
    check(2, 7)
    assert pool_client.delete(
        f"/api/v1/access-profiles/{pending.pk}/", HTTP_IDEMPOTENCY_KEY=str(uuid4())
    ).status_code == 202
    check(1, 7)
    assert pool_client.delete(
        f"/api/v1/subscriptions/{issued.subscription_id}/", HTTP_IDEMPOTENCY_KEY=str(uuid4())
    ).status_code == 202
    check(0, 7)
    AccessProfile.objects.create(name=profile.name)
    check(1, 7)
