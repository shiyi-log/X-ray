from __future__ import annotations

import json
from uuid import UUID

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.services import AuditService
from common.crypto import configured_secret_store
from common.errors import DomainError
from common.regions import normalize_region
from providers.base import AccountIdentity, SecretInput
from providers.registry import build_read_provider, provider_for_input, verify_input_identity

from .models import CloudAccount, CloudCredentialVersion


def _aad(account_id: UUID, version: int) -> bytes:
    return f"cloud-account:{account_id}:credentials:{version}".encode()


def reader_for_input(credentials: SecretInput, region: str):
    return provider_for_input(credentials, normalize_region(region))


def _credential_payload(credentials: SecretInput) -> dict[str, str]:
    if any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in credentials.fields.items()
    ):
        raise DomainError("CLOUD_CREDENTIALS_INVALID", "云凭据字段格式无效", status_code=400)
    return {key: value for key, value in credentials.fields.items() if value.strip()}


def _save_credential_version(account, version, fields, *, verified_at=None):
    envelope = configured_secret_store().encrypt(
        json.dumps(fields, sort_keys=True, separators=(",", ":")).encode(),
        purpose="control.cloud_credentials",
        aad=_aad(account.pk, version),
    )
    CloudCredentialVersion.objects.create(
        account=account,
        version=version,
        encrypted_credentials=envelope,
        identity_verified_at=verified_at,
    )


@transaction.atomic
def create_account(*, name: str, credentials: SecretInput) -> CloudAccount:
    if credentials.provider not in dict(CloudAccount.PROVIDER_CHOICES):
        raise DomainError("CLOUD_PROVIDER_UNSUPPORTED", "不支持的云厂商", status_code=400)
    fields = _credential_payload(credentials)
    account = CloudAccount.objects.create(
        name=name.strip()[: CloudAccount._meta.get_field("name").max_length] or "未命名云账号",
        provider=credentials.provider,
        credential_version=1 if fields else 0,
        enabled=False,
        last_validation_code="CLOUD_ACCOUNT_UNVERIFIED",
    )
    if fields:
        _save_credential_version(account, account.credential_version, fields)
    AuditService.append(
        action="cloud_account.create",
        target_type="CloudAccount",
        target_id=account.pk,
        result="SUCCEEDED",
        metadata={"provider": account.provider},
    )
    return account


def _current_credentials(account: CloudAccount) -> SecretInput:
    selected = account.credential_version
    if not selected:
        raise DomainError("CLOUD_CREDENTIALS_REQUIRED", "请先补充云凭据", status_code=400)
    record = account.credential_versions.get(version=selected)
    payload = configured_secret_store().decrypt(
        record.encrypted_credentials,
        purpose="control.cloud_credentials",
        aad=_aad(account.pk, selected),
    )
    return SecretInput(provider=account.provider, fields=json.loads(payload.decode()))


def _require_version(account: CloudAccount, expected_version: int | None):
    if expected_version is not None and account.credential_version != expected_version:
        raise DomainError(
            "CLOUD_CREDENTIAL_VERSION_CONFLICT",
            "云凭据版本已被其他操作更新",
            status_code=409,
        )


@transaction.atomic
def save_draft_credentials(
    account_id: UUID, *, fields: dict, expected_version: int
) -> CloudAccount:
    account = CloudAccount.objects.select_for_update().get(pk=account_id)
    if account.external_account_id:
        raise DomainError(
            "CLOUD_ACCOUNT_ALREADY_VERIFIED", "已验证账号请使用凭据轮换", status_code=409
        )
    _require_version(account, expected_version)
    updates = _credential_payload(SecretInput(provider=account.provider, fields=fields))
    if not updates:
        return account
    secret_field = (
        "secret_access_key" if account.provider == "aws_lightsail" else "access_key_secret"
    )
    if {"access_key_id", secret_field} <= updates.keys():
        combined = updates
    else:
        previous = dict(_current_credentials(account).fields) if account.credential_version else {}
        combined = {**previous, **updates}
        if combined == previous:
            return account

    version = account.credential_version + 1
    _save_credential_version(account, version, combined)
    account.credential_version = version
    account.last_validation_code = "CLOUD_ACCOUNT_UNVERIFIED"
    account.save(update_fields=["credential_version", "last_validation_code", "updated_at"])
    AuditService.append(
        action="cloud_account.save_draft_credentials",
        target_type="CloudAccount",
        target_id=account.pk,
        result="SUCCEEDED",
        metadata={"credential_version": version},
    )
    return account


def _require_identity(account: CloudAccount, identity: AccountIdentity):
    if (
        not identity.external_account_id
        or identity.provider != account.provider
        or (
            account.external_account_id
            and identity.external_account_id != account.external_account_id
        )
    ):
        raise DomainError(
            "CLOUD_IDENTITY_MISMATCH", "云凭据指向的身份与账号不匹配", status_code=409
        )


def _save_verified_credentials(account, identity, fields):
    new_version = account.credential_version + 1
    try:
        with transaction.atomic():
            account.external_account_id = identity.external_account_id
            account.credential_version = new_version
            account.validated_at = identity.verified_at
            account.last_validation_code = "OK"
            account.save(
                update_fields=[
                    "external_account_id",
                    "credential_version",
                    "validated_at",
                    "last_validation_code",
                    "updated_at",
                ]
            )
            _save_credential_version(account, new_version, fields, verified_at=identity.verified_at)
    except IntegrityError as exc:
        if CloudAccount.objects.filter(
            provider=identity.provider, external_account_id=identity.external_account_id
        ).exclude(pk=account.pk).exists():
            raise DomainError("CLOUD_ACCOUNT_EXISTS", "相同云身份已存在", status_code=409) from exc
        raise


def rotate_credentials(
    account_id: UUID,
    *,
    credentials: SecretInput,
    region: str,
    expected_version: int | None = None,
) -> CloudAccount:
    region = normalize_region(region)
    account = CloudAccount.objects.get(pk=account_id)
    if credentials.provider != account.provider:
        raise DomainError("CLOUD_PROVIDER_MISMATCH", "云厂商不能在轮换时改变", status_code=400)
    _require_version(account, expected_version)
    fields = _credential_payload(credentials)
    if not fields:
        raise DomainError("CLOUD_CREDENTIALS_REQUIRED", "必须提供云凭据", status_code=400)
    reader = reader_for_input(SecretInput(account.provider, fields), region)
    identity = reader.validate_credentials()
    with transaction.atomic():
        locked = CloudAccount.objects.select_for_update().get(pk=account_id)
        _require_version(locked, expected_version)
        _require_identity(locked, identity)
        _save_verified_credentials(locked, identity, fields)
        AuditService.append(
            action="cloud_account.rotate_credentials",
            target_type="CloudAccount",
            target_id=locked.pk,
            result="SUCCEEDED",
            metadata={
                "credential_version": locked.credential_version,
                "external_account_id": locked.external_account_id,
            },
        )
        return locked


def validate_account(account_id: UUID, *, region: str) -> AccountIdentity:
    region = normalize_region(region)
    account = CloudAccount.objects.get(pk=account_id)
    version = account.credential_version
    try:
        credentials = _current_credentials(account)
        identity = verify_input_identity(credentials, region)
        with transaction.atomic():
            locked = CloudAccount.objects.select_for_update().get(pk=account_id)
            _require_version(locked, version)
            _require_identity(locked, identity)
            if not locked.external_account_id:
                # 保留原凭据版本，通过新版本记录首次身份验证结果。
                _save_verified_credentials(locked, identity, credentials.fields)
                AuditService.append(
                    action="cloud_account.validate",
                    target_type="CloudAccount",
                    target_id=locked.pk,
                    result="SUCCEEDED",
                    metadata={
                        "provider": locked.provider,
                        "external_account_id": locked.external_account_id,
                    },
                )
            else:
                CloudAccount.objects.filter(pk=locked.pk).update(
                    validated_at=identity.verified_at,
                    last_validation_code="OK",
                    updated_at=timezone.now(),
                )
    except DomainError as exc:
        CloudAccount.objects.filter(pk=account.pk, credential_version=version).update(
            last_validation_code=exc.code
        )
        raise
    return identity


def set_account_enabled(account_id: UUID, *, enabled: bool) -> CloudAccount:
    account = CloudAccount.objects.get(pk=account_id)
    if enabled and not account.external_account_id:
        raise DomainError("CLOUD_ACCOUNT_UNVERIFIED", "请先验证云账号", status_code=409)
    account.enabled = enabled
    account.save(update_fields=["enabled", "updated_at"])
    AuditService.append(
        action="cloud_account.enable" if enabled else "cloud_account.disable",
        target_type="CloudAccount",
        target_id=account.pk,
        result="SUCCEEDED",
        metadata={"enabled": enabled},
    )
    return account


def capabilities(account_id: UUID, *, region: str):
    region = normalize_region(region)
    provider = build_read_provider(account_id, region)
    return provider.get_capabilities(region)
