from __future__ import annotations

from providers.base import SecretInput

from .models import CloudAccount


class CloudAccountSerializer:
    fields = (
        "id",
        "name",
        "provider",
        "external_account_id",
        "credential_version",
        "enabled",
        "validated_at",
        "last_validation_code",
    )

    @classmethod
    def to_representation(cls, account: CloudAccount) -> dict:
        return {
            "id": str(account.pk),
            "name": account.name,
            "provider": account.provider,
            "external_account_id": account.external_account_id or "",
            "credential_version": account.credential_version,
            "enabled": account.enabled,
            "validated_at": account.validated_at.isoformat() if account.validated_at else None,
            "last_validation_code": account.last_validation_code,
        }

    @classmethod
    def validate_create(cls, payload: dict) -> tuple[str, SecretInput]:
        allowed = {"name", "provider", "credentials", "region"}
        if set(payload) - allowed:
            raise ValueError("请求包含不支持的字段")
        name = str(payload.get("name") or "").strip()
        provider = str(payload.get("provider") or "").strip() or "aws_lightsail"
        fields = payload.get("credentials")
        if fields is None:
            fields = {}
        if not isinstance(fields, dict):
            raise ValueError("云凭据必须为对象")
        return name, SecretInput(provider=provider, fields=fields)

    @classmethod
    def validate_patch(cls, payload: dict) -> dict:
        unknown = set(payload) - {"name", "enabled"}
        if unknown:
            raise ValueError(f"unsupported fields: {sorted(unknown)}")
        result = {}
        if "name" in payload:
            name = str(payload["name"]).strip()
            if not name:
                raise ValueError("name cannot be empty")
            result["name"] = name
        if "enabled" in payload:
            if not isinstance(payload["enabled"], bool):
                raise ValueError("enabled must be boolean")
            result["enabled"] = payload["enabled"]
        return result
