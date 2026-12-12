from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.cloud_accounts.models import CloudAccount
from apps.identity.models import ProviderIdentityNetworkSetting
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
    monkeypatch.setattr("providers.registry._provider_for_credentials", read_provider)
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
    assert read_provider.call_args.args[2].fields == credentials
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
@pytest.mark.parametrize(
    ("provider", "secret_field"),
    [("aws_lightsail", "secret_access_key"), ("aliyun_swas", "access_key_secret")],
)
def test_manual_verification_uses_official_provider_with_network_switch_off(
    authenticated_client, monkeypatch, provider, secret_field
):
    client, _ = authenticated_client
    ProviderIdentityNetworkSetting.objects.create(enabled=False)
    reader = Mock()
    identity = AccountIdentity(provider, "111111111111", "fixture", timezone.now())
    reader.validate_credentials.return_value = identity
    factory = Mock(return_value=reader)
    monkeypatch.setattr("providers.registry._provider_for_credentials", factory)
    credentials = {"access_key_id": "fixture-a", secret_field: "fixture-b"}
    created = client.post(
        "/api/v1/cloud-accounts/", {"provider": provider, "credentials": credentials}, format="json"
    )
    assert created.status_code == 201
    detail = f"/api/v1/cloud-accounts/{created.json()['id']}/"
    assert APIClient().post(f"{detail}validate/", {}, format="json").status_code == 401
    csrf_client = APIClient(enforce_csrf_checks=True)
    csrf_client.cookies = client.cookies
    assert csrf_client.post(f"{detail}validate/", {}, format="json").status_code == 403
    factory.assert_not_called()

    verified = client.post(f"{detail}validate/", {}, format="json")
    assert verified.status_code == 200
    assert verified.json()["external_account_id"] == identity.external_account_id
    reader.validate_credentials.assert_called_once_with()
    assert factory.call_args.args[1] == DEFAULT_REGION
    assert factory.call_args.args[2].fields == credentials
    account = CloudAccount.objects.get(pk=created.json()["id"])
    assert account.last_validation_code == "OK"
    assert account.enabled is False
    assert account.credential_versions.get(version=2).identity_verified_at == identity.verified_at

    rotation = client.post(
        f"{detail}rotate-credentials/",
        {"provider": provider, "credentials": credentials, "expected_version": 2},
        format="json",
    )
    assert rotation.status_code == 503
    assert rotation.json()["code"] == "CLOUD_NETWORK_DISABLED"
    assert factory.call_count == 1
    assert ProviderIdentityNetworkSetting.objects.get().enabled is False


@pytest.mark.django_db
def test_manual_verification_of_custom_endpoint_requires_network_setting(
    authenticated_client, monkeypatch
):
    client, _ = authenticated_client
    setting = ProviderIdentityNetworkSetting.objects.create(enabled=False)
    reader = Mock()
    reader.validate_credentials.return_value = AccountIdentity(
        "aliyun_swas", "111111111111", "fixture", timezone.now()
    )
    factory = Mock(return_value=reader)
    monkeypatch.setattr("providers.registry._provider_for_credentials", factory)
    credentials = {
        "access_key_id": "fixture-a",
        "access_key_secret": "fixture-b",
        "endpoint": "custom.invalid",
    }
    created = client.post(
        "/api/v1/cloud-accounts/",
        {"provider": "aliyun_swas", "credentials": credentials},
        format="json",
    )
    assert created.status_code == 201
    validate_url = f"/api/v1/cloud-accounts/{created.json()['id']}/validate/"

    denied = client.post(validate_url, {}, format="json")
    assert denied.status_code == 503
    assert denied.json()["code"] == "CLOUD_NETWORK_DISABLED"
    factory.assert_not_called()

    setting.enabled = True
    setting.save(update_fields=["enabled"])
    assert client.post(validate_url, {}, format="json").status_code == 200
    assert factory.call_args.args[2].fields["endpoint"] == "custom.invalid"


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


@pytest.mark.django_db
def test_pending_credentials_can_be_completed_offline(authenticated_client, monkeypatch):
    client, _ = authenticated_client
    credentials = {"access_key_id": "fixture-access"}
    created = client.post("/api/v1/cloud-accounts/", {"credentials": credentials}, format="json")
    account = CloudAccount.objects.get(pk=created.json()["id"])
    detail = f"/api/v1/cloud-accounts/{account.pk}/"
    endpoint = f"{detail}draft-credentials/"
    original = account.credential_versions.get(version=1).encrypted_credentials
    reader = Mock(side_effect=DomainError("CLOUD_PROVIDER_ERROR", "offline", status_code=502))
    monkeypatch.setattr("providers.registry._provider_for_credentials", reader)

    empty_save = client.patch(endpoint, {"credentials": {}, "expected_version": 1}, format="json")
    assert empty_save.status_code == 200
    assert empty_save.json()["credential_version"] == 1

    updated = client.patch(
        endpoint,
        {"credentials": {"secret_access_key": "fixture-secret"}, "expected_version": 1},
        format="json",
    )
    assert updated.status_code == 200
    assert updated.json()["credential_version"] == 2
    assert updated.json()["external_account_id"] == ""
    assert updated.json()["enabled"] is False
    assert updated.json()["last_validation_code"] == "CLOUD_ACCOUNT_UNVERIFIED"
    assert "fixture-secret" not in updated.content.decode()
    assert account.credential_versions.get(version=1).encrypted_credentials == original
    assert account.credential_versions.get(version=2).identity_verified_at is None
    reader.assert_not_called()

    failed = client.post(f"{detail}validate/", {}, format="json")
    assert failed.status_code == 502
    assert reader.call_args.args[2].fields == {**credentials, "secret_access_key": "fixture-secret"}
    account.refresh_from_db()
    assert account.credential_version == 2
    assert account.last_validation_code == "CLOUD_PROVIDER_ERROR"

    reader.side_effect = None
    reader.return_value.validate_credentials.return_value = AccountIdentity(
        "aws_lightsail", "111111111111", "fixture", timezone.now()
    )
    assert client.post(f"{detail}validate/", {}, format="json").status_code == 200
    account.refresh_from_db()
    assert account.external_account_id == "111111111111"
    assert account.credential_version == 3
    assert account.credential_versions.get(version=3).identity_verified_at is not None


@pytest.mark.django_db
def test_draft_credentials_reject_stale_updates_and_bound_accounts(authenticated_client):
    client, _ = authenticated_client
    created = client.post("/api/v1/cloud-accounts/", {}, format="json")
    pending = CloudAccount.objects.get(pk=created.json()["id"])
    bound = CloudAccount.objects.create(
        name="bound", provider="aws_lightsail", external_account_id="111111111111"
    )
    for account, version, code in (
        (pending, 1, "CLOUD_CREDENTIAL_VERSION_CONFLICT"),
        (bound, 1, "CLOUD_ACCOUNT_ALREADY_VERIFIED"),
    ):
        response = client.patch(
            f"/api/v1/cloud-accounts/{account.pk}/draft-credentials/",
            {"credentials": {"access_key_id": "fixture-replacement"}, "expected_version": version},
            format="json",
        )
        assert response.status_code == 409
        assert response.json()["code"] == code
        assert not account.credential_versions.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("provider", "secret_field", "token_field"),
    [
        ("aws_lightsail", "secret_access_key", "session_token"),
        ("aliyun_swas", "access_key_secret", "security_token"),
    ],
)
def test_replacing_both_draft_keys_removes_previous_token(
    authenticated_client, monkeypatch, provider, secret_field, token_field
):
    client, _ = authenticated_client
    created = client.post(
        "/api/v1/cloud-accounts/",
        {
            "provider": provider,
            "credentials": {
                "access_key_id": "fixture-old-access",
                secret_field: "fixture-old-secret",
                token_field: "fixture-expired",
            },
        },
        format="json",
    )
    detail = f"/api/v1/cloud-accounts/{created.json()['id']}/"
    replacement = {"access_key_id": "fixture-new-access", secret_field: "fixture-new-secret"}
    update = client.patch(
        f"{detail}draft-credentials/",
        {"credentials": replacement, "expected_version": 1},
        format="json",
    )
    assert update.status_code == 200
    reader = Mock(side_effect=DomainError("CLOUD_PROVIDER_ERROR", "offline", status_code=502))
    monkeypatch.setattr("providers.registry._provider_for_credentials", reader)
    assert client.post(f"{detail}validate/", {}, format="json").status_code == 502
    assert reader.call_args.args[2].fields == replacement


@pytest.mark.django_db
def test_draft_credentials_require_recent_admin_verification(authenticated_client):
    client, _ = authenticated_client
    created = client.post("/api/v1/cloud-accounts/", {}, format="json")
    endpoint = f"/api/v1/cloud-accounts/{created.json()['id']}/draft-credentials/"
    payload = {"credentials": {"access_key_id": "fixture-access"}, "expected_version": 0}
    assert APIClient().patch(endpoint, payload, format="json").status_code == 401
    assert client.patch(endpoint, {"credentials": {}}, format="json").status_code == 400
    csrf_client = APIClient(enforce_csrf_checks=True)
    csrf_client.cookies = client.cookies
    assert csrf_client.patch(endpoint, payload, format="json").status_code == 403
    session = client.session
    session.pop("recent_auth_until")
    session.save()
    denied = client.patch(endpoint, payload, format="json")
    assert denied.status_code == 403
    assert denied.json()["code"] == "STEP_UP_REQUIRED"
    assert not CloudAccount.objects.get(pk=created.json()["id"]).credential_versions.exists()
