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

    def unavailable(target):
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
