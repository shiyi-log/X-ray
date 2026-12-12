from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.cloud_accounts.models import CloudAccount
from common.errors import DomainError
from common.regions import DEFAULT_REGION
from providers.base import AccountIdentity
from providers.registry import build_read_provider


@pytest.fixture
def authenticated_client(db):
    from apps.identity.models import SuperAdmin

    admin = SuperAdmin.objects.create_superuser("owner", "test-only-password-A")
    client = APIClient()
    session = client.session
    session["admin_id"] = str(admin.pk)
    session["session_version"] = admin.session_version
    session["absolute_expires_at"] = (timezone.now() + timedelta(hours=1)).isoformat()
    session["recent_auth_until"] = (timezone.now() + timedelta(minutes=5)).isoformat()
    session.save()
    return client, admin


@pytest.mark.django_db
def test_cloud_account_list_never_returns_credentials(authenticated_client):
    client, admin = authenticated_client
    account = CloudAccount.objects.create(
        name="fake",
        provider="aws_lightsail",
        external_account_id="111111111111",
        credential_version=1,
    )
    response = client.get("/api/v1/cloud-accounts/")
    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == str(account.pk)
    assert "encrypted_credentials" not in response.json()
    assert "secret_access_key" not in response.json()


@pytest.mark.django_db
def test_cloud_account_delete_is_rejected(authenticated_client):
    client, account_admin = authenticated_client
    account = CloudAccount.objects.create(
        name="fake",
        provider="aws_lightsail",
        external_account_id="111111111111",
        credential_version=1,
    )
    response = client.delete(f"/api/v1/cloud-accounts/{account.pk}/")
    assert response.status_code == 405
    assert CloudAccount.objects.filter(pk=account.pk).exists()


@pytest.mark.django_db
def test_cloud_account_api_requires_authentication():
    response = APIClient().get("/api/v1/cloud-accounts/")
    assert response.status_code == 401


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("payload", "version"),
    [
        ({}, 0),
        ({"name": "  ", "credentials": {"access_key_id": "", "secret_access_key": ""}}, 0),
        ({"name": "partial", "credentials": {"access_key_id": "offline-fixture"}}, 1),
        (
            {
                "name": "complete",
                "provider": "aliyun_swas",
                "region": "any-region",
                "credentials": {
                    "access_key_id": "offline-fixture",
                    "access_key_secret": "offline-fixture-value",
                },
            },
            1,
        ),
    ],
)
def test_cloud_account_create_saves_locally_without_provider(
    authenticated_client, monkeypatch, payload, version
):
    client, _ = authenticated_client
    reader = Mock(side_effect=DomainError("CLOUD_NETWORK_DISABLED", "offline", status_code=503))
    monkeypatch.setattr("apps.cloud_accounts.services.reader_for_input", reader)
    endpoint = "/api/v1/cloud-accounts/"

    first = client.post(endpoint, payload, format="json")
    second = client.post(endpoint, payload, format="json")

    assert (first.status_code, second.status_code) == (201, 201)
    body = first.json()
    assert body["id"] != second.json()["id"]
    assert body["name"] == (payload.get("name", "").strip() or "未命名云账号")
    assert body["provider"] == payload.get("provider", "aws_lightsail")
    assert body["external_account_id"] == ""
    assert body["validated_at"] is None
    assert body["last_validation_code"] == "CLOUD_ACCOUNT_UNVERIFIED"
    assert body["enabled"] is False
    assert body["credential_version"] == version
    assert "offline-fixture" not in first.content.decode()
    records = CloudAccount.objects.get(pk=body["id"]).credential_versions.all()
    assert records.count() == version
    if version:
        record = records.get(version=version)
        assert record.identity_verified_at is None
        assert "offline-fixture" not in str(record.encrypted_credentials)
    reader.assert_not_called()


@pytest.mark.django_db
def test_pending_account_can_be_verified_then_enabled(authenticated_client, monkeypatch):
    client, _ = authenticated_client
    identity = AccountIdentity("aws_lightsail", "111111111111", "fixture", timezone.now())
    reader = Mock()
    reader.validate_credentials.return_value = identity
    read_provider = Mock(return_value=reader)
    monkeypatch.setattr("apps.cloud_accounts.services.reader_for_input", read_provider)
    credentials = {"access_key_id": "fixture-a", "secret_access_key": "fixture-b"}
    created = client.post("/api/v1/cloud-accounts/", {"credentials": credentials}, format="json")
    assert created.status_code == 201
    detail = f"/api/v1/cloud-accounts/{created.json()['id']}/"

    assert client.patch(detail, {"enabled": True}, format="json").status_code == 409
    assert client.get(f"{detail}capabilities/").status_code == 409
    read_provider.assert_not_called()
    verified = client.post(f"{detail}validate/", {}, format="json")
    assert verified.status_code == 200
    assert verified.json()["external_account_id"] == identity.external_account_id
    assert read_provider.call_args.args[0].fields == credentials
    assert read_provider.call_args.args[1] == DEFAULT_REGION
    enabled = client.patch(detail, {"enabled": True}, format="json")
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True
    stored = CloudAccount.objects.get(pk=created.json()["id"])
    assert stored.credential_versions.get(version=1).identity_verified_at is None
    with pytest.raises(DomainError) as historical:
        build_read_provider(stored.pk, DEFAULT_REGION, credential_version=1)
    assert historical.value.code == "CLOUD_ACCOUNT_UNVERIFIED"
    assert stored.credential_versions.get(
        version=stored.credential_version
    ).identity_verified_at == identity.verified_at


@pytest.mark.django_db
def test_pending_account_can_receive_credentials_and_duplicate_identity_stays_unbound(
    authenticated_client, monkeypatch
):
    client, _ = authenticated_client
    endpoint = "/api/v1/cloud-accounts/"
    first = client.post(endpoint, {}, format="json")
    second = client.post(endpoint, {}, format="json")
    assert (first.status_code, second.status_code) == (201, 201)
    first_detail = f"{endpoint}{first.json()['id']}/"
    second_detail = f"{endpoint}{second.json()['id']}/"
    assert client.post(f"{first_detail}validate/", {}, format="json").json()["code"] == (
        "CLOUD_CREDENTIALS_REQUIRED"
    )

    reader = Mock()
    reader.validate_credentials.return_value = AccountIdentity(
        "aws_lightsail", "111111111111", "fixture", timezone.now()
    )
    monkeypatch.setattr(
        "apps.cloud_accounts.services.reader_for_input", lambda credentials, region: reader
    )
    payload = {
        "provider": "aws_lightsail",
        "credentials": {"access_key_id": "fixture-a", "secret_access_key": "fixture-b"},
        "expected_version": 0,
    }
    verified = client.post(f"{first_detail}rotate-credentials/", payload, format="json")
    assert verified.status_code == 200
    assert verified.json()["credential_version"] == 1
    assert verified.json()["external_account_id"] == "111111111111"
    duplicate = client.post(f"{second_detail}rotate-credentials/", payload, format="json")
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "CLOUD_ACCOUNT_EXISTS"
    stored = CloudAccount.objects.get(pk=second.json()["id"])
    assert stored.external_account_id is None
    assert stored.credential_version == 0
    assert not stored.credential_versions.exists()


@pytest.mark.django_db
def test_cloud_account_create_requires_admin_and_csrf(authenticated_client):
    admin_client, _ = authenticated_client
    endpoint = "/api/v1/cloud-accounts/"
    assert APIClient().post(endpoint, {}, format="json").status_code == 401
    client = APIClient(enforce_csrf_checks=True)
    client.cookies = admin_client.cookies
    assert client.post(endpoint, {}, format="json").status_code == 403
    assert not CloudAccount.objects.exists()
