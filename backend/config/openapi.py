from __future__ import annotations

from common.regions import DEFAULT_REGION, SUPPORTED_REGIONS


def _ref(name: str) -> dict:
    return {"$ref": f"#/components/schemas/{name}"}


def _response(name: str | None = None, description: str = "OK") -> dict:
    value = {"description": description}
    if name:
        value["content"] = {"application/json": {"schema": _ref(name)}}
    return value


def _path_parameter(name: str) -> dict:
    return {
        "name": name,
        "in": "path",
        "required": True,
        "schema": {"type": "string", "format": "uuid"},
    }


def _operation(
    operation_id: str,
    *,
    response: str | None = None,
    request: str | None = None,
    parameters: list[dict] | None = None,
    extra_responses: dict[str, dict] | None = None,
    status: str = "200",
    security: bool = True,
) -> dict:
    value = {
        "operationId": operation_id,
        "responses": {
            status: _response(response),
            "400": _response("ApiError", "Invalid request"),
            "401": _response("ApiError", "Authentication required"),
            "409": _response("ApiError", "Conflict"),
        },
    }
    if extra_responses:
        value["responses"].update(extra_responses)
    if security:
        value["security"] = [{"cookieAuth": []}]
    if request:
        value["requestBody"] = {
            "required": True,
            "content": {"application/json": {"schema": _ref(request)}},
        }
    if parameters:
        value["parameters"] = parameters
    return value


def _page_parameters() -> list[dict]:
    return [
        {
            "name": "page",
            "in": "query",
            "schema": {"type": "integer", "minimum": 1, "default": 1},
        },
        {
            "name": "page_size",
            "in": "query",
            "schema": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
        },
    ]


def _pool_parameters() -> list[dict]:
    return [
        *_page_parameters(),
        {
            "name": "in_pool",
            "in": "query",
            "description": "仅显示访问配置为 ACTIVE 的订阅池记录。默认包含撤销历史。",
            "schema": {"type": "boolean", "default": False},
        },
    ]


def _pool_delete(operation_id: str, identifier: str, description: str) -> dict:
    return {
        "description": description,
        **_operation(
            operation_id,
            response="SubscriptionRevocationAccepted",
            status="202",
            parameters=[
                _path_parameter(identifier),
                {
                    "name": "X-CSRFToken",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "string"},
                },
            ],
            extra_responses={
                "403": _response("ApiError", "CSRF 校验失败"),
                "404": _response("ApiError", "订阅池记录不存在"),
            },
        ),
    }


def _page_schema(item: str) -> dict:
    return {
        "type": "object",
        "required": ["items", "total", "page", "page_size"],
        "properties": {
            "items": {"type": "array", "items": _ref(item)},
            "total": {"type": "integer", "minimum": 0},
            "page": {"type": "integer", "minimum": 1},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 100},
        },
    }


def inject_contract(result: dict, generator, request, public) -> dict:
    components = result.setdefault("components", {})
    components.setdefault("securitySchemes", {})["cookieAuth"] = {
        "type": "apiKey",
        "in": "cookie",
        "name": "__Host-xray_session",
    }
    schemas = components.setdefault("schemas", {})
    schemas.update(
        {
            "ApiError": {
                "type": "object",
                "required": ["code", "message", "retryable"],
                "properties": {
                    "code": {"type": "string"},
                    "message": {"type": "string"},
                    "retryable": {"type": "boolean"},
                    "operation_id": {"type": "string", "format": "uuid", "nullable": True},
                    "details": {"type": "object", "additionalProperties": True},
                },
            },
            "AdminSession": {
                "type": "object",
                "required": ["authenticated", "mfa_required", "mfa_enabled"],
                "properties": {
                    "authenticated": {"type": "boolean"},
                    "mfa_required": {"type": "boolean"},
                    "mfa_enabled": {"type": "boolean"},
                    "admin": {
                        "type": "object",
                        "properties": {"username": {"type": "string"}},
                    },
                    "expires_at": {"type": "string", "format": "date-time", "nullable": True},
                    "recent_auth_until": {
                        "type": "string",
                        "format": "date-time",
                        "nullable": True,
                    },
                },
            },
            "LoginRequest": {
                "type": "object",
                "required": ["username", "password"],
                "properties": {
                    "username": {"type": "string"},
                    "password": {"type": "string", "format": "password", "writeOnly": True},
                },
            },
            "LoginChallenge": {
                "type": "object",
                "required": ["challenge_id", "mfa_required", "totp_setup_required"],
                "properties": {
                    "challenge_id": {"type": "string", "format": "uuid"},
                    "mfa_required": {"type": "boolean"},
                    "totp_setup_required": {"type": "boolean"},
                    "expires_at": {"type": "string", "format": "date-time"},
                },
            },
            "LoginResponse": {
                "oneOf": [
                    {
                        "allOf": [
                            _ref("AdminSession"),
                            {"properties": {"authenticated": {"enum": [True]}}},
                        ]
                    },
                    _ref("LoginChallenge"),
                ]
            },
            "TotpSetupRequest": {
                "type": "object",
                "description": "已登录管理员可省略 challenge_id 开始绑定，也可使用已有的密码挑战。",
                "properties": {"challenge_id": {"type": "string", "format": "uuid"}},
            },
            "TotpSetup": {
                "type": "object",
                "required": ["challenge_id", "secret", "otpauth_uri", "expires_at"],
                "properties": {
                    "challenge_id": {"type": "string", "format": "uuid"},
                    "secret": {"type": "string"},
                    "otpauth_uri": {"type": "string"},
                    "expires_at": {"type": "string", "format": "date-time"},
                },
            },
            "TotpConfirmRequest": {
                "type": "object",
                "required": ["challenge_id", "code"],
                "properties": {
                    "challenge_id": {"type": "string", "format": "uuid"},
                    "code": {"type": "string", "writeOnly": True},
                },
            },
            "TotpConfirmedSession": {
                "allOf": [
                    _ref("AdminSession"),
                    {
                        "type": "object",
                        "properties": {
                            "recovery_codes": {"type": "array", "items": {"type": "string"}}
                        },
                    },
                ]
            },
            "StepUpRequest": {
                "type": "object",
                "required": ["password"],
                "properties": {
                    "password": {"type": "string", "format": "password", "writeOnly": True},
                    "code": {
                        "type": "string",
                        "writeOnly": True,
                        "description": "Required when the administrator has enabled TOTP.",
                    },
                },
            },
            "StepUpResult": {
                "type": "object",
                "required": ["recent_auth_until"],
                "properties": {
                    "recent_auth_until": {"type": "string", "format": "date-time"}
                },
            },
            "LocalLoginCapability": {
                "type": "object",
                "required": ["enabled"],
                "properties": {"enabled": {"type": "boolean"}},
            },
            "CloudAccount": {
                "type": "object",
                "required": ["id", "name", "provider", "credential_version", "enabled"],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "name": {"type": "string"},
                    "provider": {"type": "string", "enum": ["aws_lightsail", "aliyun_swas"]},
                    "external_account_id": {
                        "type": "string",
                        "description": "Empty until the cloud identity is verified.",
                    },
                    "credential_version": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Zero when no credentials are stored.",
                    },
                    "enabled": {"type": "boolean"},
                    "validated_at": {"type": "string", "format": "date-time", "nullable": True},
                    "last_validation_code": {"type": "string"},
                },
            },
            "CloudCapability": {
                "type": "object",
                "required": [
                    "name", "status", "regions", "plans", "evidence_url", "checked_at",
                    "document_verified", "stub_verified", "live_verified", "reason",
                ],
                "properties": {
                    "name": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["SUPPORTED", "UNSUPPORTED", "UNVERIFIED"],
                    },
                    "regions": {"type": "array", "items": {"type": "string"}},
                    "plans": {"type": "array", "items": {"type": "string"}},
                    "evidence_url": {"type": "string", "format": "uri"},
                    "checked_at": {"type": "string", "format": "date"},
                    "document_verified": {"type": "boolean"},
                    "stub_verified": {"type": "boolean"},
                    "live_verified": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
            },
            "CloudCapabilityList": {
                "type": "object",
                "required": ["items"],
                "properties": {"items": {"type": "array", "items": _ref("CloudCapability")}},
            },
            "CloudAccountCreate": {
                "type": "object",
                "description": "Saves a disabled account locally without contacting the provider.",
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string"},
                    "provider": {
                        "type": "string",
                        "enum": ["aws_lightsail", "aliyun_swas"],
                        "default": "aws_lightsail",
                    },
                    "credentials": {
                        "type": "object",
                        "nullable": True,
                        "writeOnly": True,
                        "additionalProperties": {"type": "string"},
                    },
                    "region": {"type": "string", "deprecated": True},
                },
            },
            "DraftCloudCredentialsPatch": {
                "type": "object",
                "description": "Saves unverified credentials locally without calling the provider.",
                "additionalProperties": False,
                "required": ["credentials", "expected_version"],
                "properties": {
                    "credentials": {
                        "type": "object",
                        "writeOnly": True,
                        "description": (
                            "Partial updates retain omitted or blank fields. "
                            "Providing both primary keys replaces the stored credential set."
                        ),
                        "additionalProperties": {"type": "string"},
                    },
                    "expected_version": {"type": "integer", "minimum": 0},
                },
            },
            "CloudAccountPatch": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string"},
                    "enabled": {"type": "boolean"},
                },
                "minProperties": 1,
            },
            "NodePool": {
                "type": "object",
                "required": [
                    "id",
                    "name",
                    "region",
                    "regions",
                    "allocations",
                    "quota",
                    "used",
                    "available",
                    "allow_create",
                ],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "name": {"type": "string"},
                    "region": {"type": "string", "enum": list(SUPPORTED_REGIONS)},
                    "regions": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(SUPPORTED_REGIONS)},
                    },
                    "allocations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["region", "quota", "used", "available"],
                            "properties": {
                                "region": {"type": "string", "enum": list(SUPPORTED_REGIONS)},
                                "quota": {"type": "integer", "minimum": 0},
                                "used": {"type": "integer", "minimum": 0},
                                "available": {"type": "integer", "minimum": 0},
                            },
                        },
                    },
                    "quota": {"type": "integer"},
                    "used": {"type": "integer"},
                    "available": {"type": "integer"},
                    "allow_create": {"type": "boolean"},
                    "created_at": {"type": "string", "format": "date-time"},
                    "updated_at": {"type": "string", "format": "date-time"},
                },
            },
            "NodePoolAllocationInput": {
                "type": "object",
                "required": ["region", "quota"],
                "additionalProperties": False,
                "properties": {
                    "region": {"type": "string", "enum": list(SUPPORTED_REGIONS)},
                    "quota": {"type": "integer", "minimum": 0},
                },
            },
            "NodePoolWriteRequest": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "allocations": {
                        "type": "array",
                        "minItems": 1,
                        "items": _ref("NodePoolAllocationInput"),
                    },
                    "region": {"type": "string", "enum": list(SUPPORTED_REGIONS)},
                    "quota": {"type": "integer", "minimum": 1},
                    "allow_create": {"type": "boolean"},
                    "create_only": {
                        "type": "boolean",
                        "description": "When true, a pool that already exists causes a conflict.",
                    },
                },
                "anyOf": [
                    {"required": ["allocations"]},
                    {"required": ["region"]},
                    {"required": ["quota"]},
                ],
            },
            "NodePoolPatchRequest": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "allocations": {
                        "type": "array",
                        "minItems": 1,
                        "items": _ref("NodePoolAllocationInput"),
                    },
                    "region": {"type": "string", "enum": list(SUPPORTED_REGIONS)},
                    "quota": {"type": "integer", "minimum": 1},
                    "allow_create": {"type": "boolean"},
                    "expected_allocations": {
                        "type": "array",
                        "minItems": 1,
                        "description": "Previous allocation snapshot. Requires allocations.",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["region", "quota", "used"],
                            "properties": {
                                "region": {"type": "string"},
                                "quota": {"type": "integer", "minimum": 0},
                                "used": {"type": "integer", "minimum": 0},
                            },
                        },
                    },
                },
            },
            "NodeCreateRequest": {
                "type": "object",
                "required": ["account_id", "plan_id", "image_id"],
                "additionalProperties": False,
                "properties": {
                    "account_id": {"type": "string", "format": "uuid"},
                    "region": {"type": "string", "enum": list(SUPPORTED_REGIONS)},
                    "plan_id": {"type": "string"},
                    "image_id": {"type": "string"},
                },
            },
            "NodeActionRequest": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "preview_id": {"type": "string", "format": "uuid"},
                    "confirmation": {"type": "string"},
                },
            },
            "OperationAccepted": {
                "type": "object",
                "required": ["operation_id", "status", "target_type", "target_id"],
                "properties": {
                    "operation_id": {"type": "string", "format": "uuid"},
                    "status": {"type": "string"},
                    "target_type": {"type": "string"},
                    "target_id": {"type": "string", "format": "uuid"},
                },
            },
            "SubscriptionRevocationAccepted": {
                "allOf": [
                    _ref("OperationAccepted"),
                    {
                        "type": "object",
                        "required": ["link_revoked"],
                        "properties": {
                            "unconfirmed_nodes": {
                                "type": "integer",
                                "minimum": 0,
                                "description": "从订阅池删除时，尚不满足清理条件的节点数。旧客户端可能仍可连接。",
                            },
                            "link_revoked": {
                                "type": "boolean",
                                "description": "已签发的链接已失效。待签发记录没有链接，返回 false。",
                            },
                        },
                    },
                ],
            },
            "BtSiteCheck": {
                "type": "object",
                "required": ["node_id", "status", "latency_ms"],
                "properties": {
                    "node_id": {"type": "integer"},
                    "status": {"type": "string", "enum": ["PASSED", "FAILED", "UNAVAILABLE"]},
                    "latency_ms": {"type": "integer", "minimum": 0, "nullable": True},
                },
            },
            "BtAddressCheck": {
                "type": "object",
                "required": ["address", "family", "port", "checked_at", "status", "sites"],
                "properties": {
                    "address": {"type": "string"},
                    "family": {"type": "integer", "enum": [4, 6]},
                    "port": {"type": "integer", "minimum": 1, "maximum": 65535},
                    "checked_at": {"type": "string", "format": "date-time"},
                    "status": {
                        "type": "string",
                        "enum": ["PENDING", "PASSED", "PARTIAL", "FAILED", "UNAVAILABLE"],
                    },
                    "sites": {"type": "array", "items": _ref("BtSiteCheck")},
                },
            },
            "GoogleAddressCheck": {
                "type": "object",
                "required": [
                    "address", "family", "status", "latency_ms", "failures", "withdrawn",
                    "checked_at",
                ],
                "properties": {
                    "address": {"type": "string"},
                    "family": {"type": "integer", "enum": [4, 6]},
                    "status": {"type": "string", "enum": ["PASSED", "FAILED", "UNAVAILABLE"]},
                    "latency_ms": {"type": "integer", "minimum": 0, "nullable": True},
                    "failures": {"type": "integer", "minimum": 0},
                    "withdrawn": {"type": "boolean"},
                    "checked_at": {"type": "string", "format": "date-time"},
                },
            },
            "ManagedNode": {
                "type": "object",
                "required": [
                    "id",
                    "name",
                    "provider",
                    "region",
                    "provisioning_state",
                    "health_state",
                    "security_state",
                    "traffic_upload_bytes",
                    "traffic_download_bytes",
                    "traffic_total_bytes",
                    "traffic_state",
                    "metering_coverage",
                ],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "name": {"type": "string"},
                    "cloud_account_id": {"type": "string", "format": "uuid"},
                    "cloud_account_name": {"type": "string"},
                    "provider": {"type": "string"},
                    "region": {"type": "string"},
                    "plan_id": {"type": "string"},
                    "image_id": {"type": "string"},
                    "external_id": {"type": "string"},
                    "addresses": {"type": "array", "items": {"type": "object"}},
                    "google_checks": {"type": "array", "items": _ref("GoogleAddressCheck")},
                    "bt_checks": {"type": "array", "items": _ref("BtAddressCheck")},
                    "bt_republish_pending": {"type": "boolean"},
                    "traffic_upload_bytes": {"type": "integer", "minimum": 0},
                    "traffic_download_bytes": {"type": "integer", "minimum": 0},
                    "traffic_total_bytes": {"type": "integer", "minimum": 0},
                    "traffic_sampled_at": {
                        "type": "string",
                        "format": "date-time",
                        "nullable": True,
                    },
                    "traffic_state": {"type": "string", "enum": ["COLLECTED", "NO_DATA"]},
                    "metering_coverage": {
                        "type": "string",
                        "enum": ["SUPPORTED", "PARTIAL"],
                    },
                    "raw_cloud_state": {"type": "string"},
                    "desired_state": {"type": "string"},
                    "provisioning_state": {"type": "string"},
                    "health_state": {"type": "string"},
                    "security_state": {"type": "string"},
                    "consumes_quota": {"type": "boolean"},
                    "desired_generation": {"type": "integer"},
                    "applied_generation": {"type": "integer"},
                    "observed_at": {"type": "string", "format": "date-time", "nullable": True},
                    "observation_error": {"type": "string"},
                    "last_error_code": {"type": "string"},
                    "created_at": {"type": "string", "format": "date-time"},
                    "updated_at": {"type": "string", "format": "date-time"},
                },
            },
            "OperationStep": {
                "type": "object",
                "required": ["name", "phase", "status", "attempt"],
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "phase": {"type": "string"},
                    "status": {"type": "string"},
                    "attempt": {"type": "integer"},
                    "external_request_id": {"type": "string"},
                    "result": {"type": "object", "additionalProperties": True},
                    "evidence": {"type": "object", "additionalProperties": True},
                    "started_at": {"type": "string", "format": "date-time", "nullable": True},
                    "finished_at": {"type": "string", "format": "date-time", "nullable": True},
                },
            },
            "Operation": {
                "type": "object",
                "required": [
                    "id",
                    "kind",
                    "target_type",
                    "target_id",
                    "status",
                    "current_step",
                    "can_cancel",
                ],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "kind": {"type": "string"},
                    "target_type": {"type": "string"},
                    "target_id": {"type": "string", "format": "uuid"},
                    "status": {"type": "string"},
                    "current_step": {"type": "string"},
                    "can_cancel": {"type": "boolean"},
                    "error_code": {"type": "string"},
                    "error_details": {"type": "object", "additionalProperties": True},
                    "result": {"type": "object", "additionalProperties": True},
                    "steps": {"type": "array", "items": _ref("OperationStep")},
                    "revocation_nodes": {"type": "array", "items": {"type": "object"}},
                    "link_revoked": {"type": "boolean"},
                    "created_at": {"type": "string", "format": "date-time"},
                    "updated_at": {"type": "string", "format": "date-time"},
                },
            },
            "AccessProfile": {
                "type": "object",
                "required": ["id", "name", "status", "publishing_frozen"],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "name": {"type": "string"},
                    "status": {"type": "string"},
                    "publishing_frozen": {"type": "boolean"},
                    "credential_count": {"type": "integer"},
                    "subscription_id": {"type": "string", "format": "uuid", "nullable": True},
                    "subscription_status": {"type": "string", "nullable": True},
                    "revoked_at": {"type": "string", "format": "date-time", "nullable": True},
                    "created_at": {"type": "string", "format": "date-time"},
                    "updated_at": {"type": "string", "format": "date-time"},
                },
            },
            "Subscription": {
                "type": "object",
                "required": [
                    "id",
                    "pool_id",
                    "pool_name",
                    "profile_id",
                    "profile_name",
                    "status",
                    "current_token_status",
                    "token_epoch",
                    "node_counts",
                ],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "pool_id": {"type": "string", "format": "uuid"},
                    "pool_name": {"type": "string"},
                    "profile_id": {"type": "string", "format": "uuid"},
                    "profile_name": {"type": "string"},
                    "profile_status": {"type": "string"},
                    "status": {"type": "string"},
                    "current_token_status": {
                        "type": "string",
                        "enum": ["ACTIVE", "REVOKED", "EXPIRED"],
                        "nullable": True,
                    },
                    "token_epoch": {"type": "integer"},
                    "current_revision": {"type": "integer", "nullable": True},
                    "public_version": {"type": "string", "nullable": True},
                    "revision_usable": {"type": "boolean"},
                    "node_counts": _ref("SubscriptionNodeCounts"),
                    "formats": {"type": "array", "items": {"type": "string"}},
                    "unavailable_reasons": {"type": "object", "additionalProperties": True},
                    "created_at": {"type": "string", "format": "date-time"},
                    "updated_at": {"type": "string", "format": "date-time"},
                },
            },
            "SubscriptionToken": {
                "type": "object",
                "required": [
                    "id",
                    "subscription_id",
                    "token_epoch",
                    "status",
                    "is_current",
                    "created_at",
                ],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "subscription_id": {"type": "string", "format": "uuid"},
                    "token_epoch": {"type": "integer"},
                    "status": {"type": "string", "enum": ["ACTIVE", "REVOKED", "EXPIRED"]},
                    "is_current": {"type": "boolean"},
                    "revoked_at": {"type": "string", "format": "date-time", "nullable": True},
                    "replaced_by_id": {"type": "string", "format": "uuid", "nullable": True},
                    "created_at": {"type": "string", "format": "date-time"},
                },
            },
            "AuditEvent": {
                "type": "object",
                "required": ["id", "action", "target_type", "result", "created_at"],
                "properties": {
                    "id": {"type": "integer"},
                    "action": {"type": "string"},
                    "target_type": {"type": "string"},
                    "target_id": {"type": "string"},
                    "result": {"type": "string"},
                    "metadata": {"type": "object", "additionalProperties": True},
                    "actor": {"type": "string", "nullable": True},
                    "request_id": {"type": "string"},
                    "created_at": {"type": "string", "format": "date-time"},
                },
            },
            "Overview": {
                "type": "object",
                "properties": {
                    "counts": {"type": "object", "additionalProperties": {"type": "integer"}},
                    "security_mode": {"type": "string"},
                    "recent_operations": {"type": "array", "items": {"type": "object"}},
                    "recent_audit": {"type": "array", "items": {"type": "object"}},
                },
            },
            "SystemInfo": {
                "type": "object",
                "properties": {
                    "version": {"type": "string"},
                    "environment": {"type": "string"},
                    "debug": {"type": "boolean"},
                    "allowed_hosts": {"type": "array", "items": {"type": "string"}},
                    "csrf_trusted_origins": {"type": "array", "items": {"type": "string"}},
                    "provider_identity_network": _ref("ProviderIdentityNetworkSetting"),
                    "node_status_sync": _ref("NodeStatusSyncSetting"),
                    "node_pool_sync": _ref("NodePoolSyncSetting"),
                    "node_daily_restart": _ref("NodeDailyRestartSetting"),
                    "usage_sync": _ref("UsageSyncSetting"),
                },
            },
            "ProviderIdentityNetworkSetting": {
                "type": "object",
                "required": ["enabled", "source"],
                "properties": {
                    "enabled": {"type": "boolean"},
                    "source": {"type": "string", "enum": ["DATABASE", "ENVIRONMENT"]},
                },
            },
            "NodeStatusSyncSetting": {
                "type": "object",
                "required": [
                    "enabled",
                    "interval_minutes",
                    "last_scheduled_at",
                    "source",
                ],
                "properties": {
                    "enabled": {"type": "boolean"},
                    "interval_minutes": {"type": "integer", "minimum": 5, "maximum": 1440},
                    "last_scheduled_at": {
                        "type": "string",
                        "format": "date-time",
                        "nullable": True,
                    },
                    "source": {"type": "string", "enum": ["DATABASE", "DEFAULT"]},
                },
            },
            "NodePoolCreationTemplate": {
                "type": "object",
                "required": ["cloud_account_id", "plan_id", "image_id"],
                "additionalProperties": False,
                "properties": {
                    "cloud_account_id": {"type": "string", "format": "uuid"},
                    "plan_id": {"type": "string", "minLength": 1, "maxLength": 160},
                    "image_id": {"type": "string", "minLength": 1, "maxLength": 160},
                },
            },
            "NodePoolSyncSetting": {
                "type": "object",
                "required": [
                    "enabled",
                    "interval_minutes",
                    "creation_templates",
                    "last_scheduled_at",
                    "source",
                ],
                "properties": {
                    "enabled": {"type": "boolean"},
                    "interval_minutes": {"type": "integer", "minimum": 5, "maximum": 1440},
                    "creation_templates": {
                        "type": "array",
                        "maxItems": 1,
                        "items": _ref("NodePoolCreationTemplate"),
                    },
                    "legacy_creation_templates": {
                        "type": "array",
                        "description": "旧地区模板不一致时供管理员选择，保存一套通用模板后恢复自动补机。",
                        "items": _ref("NodePoolCreationTemplate"),
                    },
                    "last_scheduled_at": {
                        "type": "string",
                        "format": "date-time",
                        "nullable": True,
                    },
                    "source": {"type": "string", "enum": ["DATABASE", "DEFAULT"]},
                },
            },
            "NodeDailyRestartSetting": {
                "type": "object",
                "required": ["enabled", "time", "timezone", "last_scheduled_at", "source"],
                "properties": {
                    "enabled": {"type": "boolean"},
                    "time": {"type": "string", "pattern": "^(?:[01]\\d|2[0-3]):[0-5]\\d$"},
                    "timezone": {"type": "string", "minLength": 1, "maxLength": 64},
                    "last_scheduled_at": {
                        "type": "string",
                        "format": "date-time",
                        "nullable": True,
                    },
                    "source": {"type": "string", "enum": ["DATABASE", "DEFAULT"]},
                },
            },
            "UsageSyncSetting": {
                "type": "object",
                "required": ["enabled", "interval_minutes", "last_scheduled_at", "source"],
                "properties": {
                    "enabled": {"type": "boolean"},
                    "interval_minutes": {"type": "integer", "minimum": 1, "maximum": 1440},
                    "last_scheduled_at": {
                        "type": "string",
                        "format": "date-time",
                        "nullable": True,
                    },
                    "source": {"type": "string", "enum": ["DATABASE", "DEFAULT"]},
                },
            },
            "SubscriptionNodeCounts": {
                "type": "object",
                "required": [
                    "expected", "assigned", "ready", "published", "mismatch", "mismatch_reason"
                ],
                "properties": {
                    "expected": {"type": "integer", "minimum": 0},
                    "assigned": {"type": "integer", "minimum": 0},
                    "ready": {"type": "integer", "minimum": 0},
                    "published": {"type": "integer", "minimum": 0},
                    "mismatch": {"type": "boolean"},
                    "mismatch_reason": {
                        "type": "string",
                        "enum": ["OK", "ASSIGNMENT", "NOT_READY", "NOT_PUBLISHED"],
                    },
                },
            },
            "SystemSettingsPatch": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "provider_identity_network_enabled": {"type": "boolean"},
                    "node_status_sync_enabled": {"type": "boolean"},
                    "node_status_sync_interval_minutes": {
                        "type": "integer", "minimum": 5, "maximum": 1440
                    },
                    "node_pool_sync_enabled": {"type": "boolean"},
                    "node_pool_sync_interval_minutes": {
                        "type": "integer", "minimum": 5, "maximum": 1440
                    },
                    "node_pool_sync_creation_templates": {
                        "type": "array",
                        "maxItems": 1,
                        "items": _ref("NodePoolCreationTemplate"),
                    },
                    "node_daily_restart_enabled": {"type": "boolean"},
                    "node_daily_restart_time": {
                        "type": "string",
                        "pattern": "^(?:[01]\\d|2[0-3]):[0-5]\\d$",
                    },
                    "node_daily_restart_timezone": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "usage_sync_enabled": {"type": "boolean"},
                    "usage_sync_interval_minutes": {
                        "type": "integer", "minimum": 1, "maximum": 1440
                    },
                },
            },
            "ActionPreview": {
                "type": "object",
                "required": ["id", "kind", "target_id", "required_phrase", "expires_at"],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "kind": {"type": "string"},
                    "target_id": {"type": "string", "format": "uuid"},
                    "snapshot": {"type": "object", "additionalProperties": True},
                    "required_phrase": {"type": "string"},
                    "expires_at": {"type": "string", "format": "date-time"},
                },
            },
            "SecretDelivery": {
                "type": "object",
                "required": ["subscription_id", "token", "url", "display_once"],
                "properties": {
                    "subscription_id": {"type": "string", "format": "uuid"},
                    "token": {"type": "string", "writeOnly": True},
                    "url": {"type": "string", "format": "uri"},
                    "display_once": {"type": "boolean"},
                    "stable": {
                        "type": "boolean",
                        "description": (
                            "Whether the current token can be retrieved again while active."
                        ),
                    },
                    "published_revision": {
                        "type": "integer",
                        "minimum": 1,
                        "nullable": True,
                        "description": (
                            "Current published revision. Null while waiting for a node."
                        ),
                    },
                },
            },
            "SubscriptionTokenRevokeRequest": {
                "type": "object",
                "required": ["preview_id", "confirmation"],
                "additionalProperties": False,
                "properties": {
                    "preview_id": {"type": "string", "format": "uuid"},
                    "confirmation": {"type": "string", "minLength": 1},
                },
            },
            "ActionPreviewRequest": {
                "type": "object",
                "required": ["kind", "target_id"],
                "additionalProperties": False,
                "properties": {
                    "kind": {"type": "string"},
                    "target_id": {"type": "string", "format": "uuid"},
                    "params": {"type": "object", "additionalProperties": True},
                },
            },
            "SubscriptionTokenRevoke": {
                "type": "object",
                "required": [
                    "id",
                    "subscription_id",
                    "token_epoch",
                    "status",
                    "is_current",
                    "created_at",
                ],
                "properties": {
                    "id": {"type": "string", "format": "uuid"},
                    "subscription_id": {"type": "string", "format": "uuid"},
                    "token_epoch": {"type": "integer"},
                    "status": {"type": "string", "enum": ["REVOKED"]},
                    "is_current": {"type": "boolean"},
                    "revoked_at": {"type": "string", "format": "date-time", "nullable": True},
                    "replaced_by_id": {"type": "string", "format": "uuid", "nullable": True},
                    "created_at": {"type": "string", "format": "date-time"},
                },
            },
            "GenericObject": {"type": "object", "additionalProperties": True},
            "SystemUpgradeRequest": {
                "type": "object",
                "additionalProperties": False,
                "required": ["version", "confirmation"],
                "properties": {
                    "version": {
                        "type": "string",
                        "pattern": r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$",
                    },
                    "confirmation": {"type": "string", "enum": ["确认在线升级"]},
                },
            },
            "PaginatedCloudAccountList": _page_schema("CloudAccount"),
            "PaginatedNodePoolList": {
                "allOf": [
                    _page_schema("NodePool"),
                    {
                        "type": "object",
                        "properties": {
                            "allocation_write_guard": {
                                "type": "boolean",
                                "description": (
                                    "Supports allocation snapshots and create-only requests."
                                ),
                            },
                        },
                    },
                ],
            },
            "PaginatedManagedNodeList": _page_schema("ManagedNode"),
            "PaginatedOperationList": _page_schema("Operation"),
            "PaginatedAccessProfileList": _page_schema("AccessProfile"),
            "PaginatedSubscriptionList": _page_schema("Subscription"),
            "PaginatedSubscriptionTokenList": _page_schema("SubscriptionToken"),
            "PaginatedAuditEventList": _page_schema("AuditEvent"),
        }
    )

    node_page = schemas["PaginatedManagedNodeList"]
    node_page["required"].append("missing_count")
    node_page["properties"]["missing_count"] = {
        "type": "integer",
        "minimum": 0,
        "description": "与其他筛选条件匹配的云端缺失实例总数，不受分页和 include_missing 影响。",
    }

    def uuid(name: str) -> list[dict]:
        return [_path_parameter(name)]

    local_login_create = _operation(
        "auth_local_login_create", response="AdminSession", security=False
    )
    local_login_create["responses"]["404"] = _response(
        "ApiError", "Local test login is unavailable"
    )

    paths = {
        "/api/v1/auth/session": {
            "get": _operation("auth_session_retrieve", response="AdminSession", security=False)
        },
        "/api/v1/auth/local-login/status": {
            "get": _operation(
                "auth_local_login_status_retrieve",
                response="LocalLoginCapability",
                security=False,
            )
        },
        "/api/v1/auth/local-login": {"post": local_login_create},
        "/api/v1/auth/login": {
            "post": _operation(
                "auth_login_create",
                response="LoginResponse",
                request="LoginRequest",
                security=False,
            )
        },
        "/api/v1/auth/totp/setup": {
            "post": _operation(
                "auth_totp_setup_create",
                response="TotpSetup",
                request="TotpSetupRequest",
                extra_responses={"403": _response("ApiError", "CSRF 校验失败")},
            )
        },
        "/api/v1/auth/totp/confirm": {
            "post": _operation(
                "auth_totp_confirm_create",
                response="TotpConfirmedSession",
                request="TotpConfirmRequest",
                security=False,
            )
        },
        "/api/v1/auth/step-up": {
            "post": _operation(
                "auth_step_up_create", response="StepUpResult", request="StepUpRequest"
            )
        },
        "/api/v1/cloud-accounts/": {
            "get": _operation("cloud_accounts_list", response="PaginatedCloudAccountList"),
            "post": _operation(
                "cloud_accounts_create",
                response="CloudAccount",
                request="CloudAccountCreate",
                status="201",
            ),
        },
        "/api/v1/cloud-accounts/{account_id}/": {
            "get": _operation(
                "cloud_accounts_retrieve",
                response="CloudAccount",
                parameters=uuid("account_id"),
            ),
            "patch": _operation(
                "cloud_accounts_partial_update",
                response="CloudAccount",
                request="CloudAccountPatch",
                parameters=uuid("account_id"),
            ),
        },
        "/api/v1/cloud-accounts/{account_id}/capabilities/": {
            "get": _operation(
                "cloud_accounts_capabilities_list",
                response="CloudCapabilityList",
                parameters=[
                    _path_parameter("account_id"),
                    {
                        "name": "region",
                        "in": "query",
                        "description": "查询指定地区的云服务能力，每次仅返回该地区的数据。",
                        "schema": {"type": "string", "default": DEFAULT_REGION},
                    },
                ],
                extra_responses={"404": _response("ApiError", "云账号不存在")},
            )
        },
        "/api/v1/cloud-accounts/{account_id}/draft-credentials/": {
            "patch": _operation(
                "cloud_accounts_save_draft_credentials",
                response="CloudAccount",
                request="DraftCloudCredentialsPatch",
                parameters=uuid("account_id"),
                extra_responses={"403": _response("ApiError", "CSRF 校验失败")},
            )
        },
        "/api/v1/node-pools/": {
            "get": _operation("node_pools_list", response="PaginatedNodePoolList"),
            "post": _operation(
                "node_pools_create",
                response="NodePool",
                request="NodePoolWriteRequest",
                status="201",
                extra_responses={"409": _response("ApiError", "Node pool already exists")},
            ),
        },
        "/api/v1/node-pools/{pool_id}/": {
            "get": _operation(
                "node_pools_retrieve",
                response="NodePool",
                parameters=uuid("pool_id"),
            ),
            "patch": _operation(
                "node_pools_partial_update",
                response="NodePool",
                request="NodePoolPatchRequest",
                parameters=uuid("pool_id"),
                extra_responses={"409": _response("ApiError", "Node pool allocations changed")},
            ),
        },
        "/api/v1/nodes/": {
            "get": _operation(
                "nodes_list",
                response="PaginatedManagedNodeList",
                parameters=[
                    *_page_parameters(),
                    {
                        "name": "include_missing",
                        "in": "query",
                        "description": "是否包含云端已确认不存在的服务器。",
                        "schema": {"type": "boolean", "default": True},
                    },
                ],
            ),
            "post": _operation(
                "nodes_create",
                response="OperationAccepted",
                request="NodeCreateRequest",
                status="202",
                extra_responses={
                    "409": _response(
                        "ApiError", "创建条件冲突，或同一幂等键的创建参数不同（IDEMPOTENCY_CONFLICT）。"
                    )
                },
            ),
        },
        "/api/v1/nodes/{node_id}/": {
            "get": _operation("nodes_retrieve", response="ManagedNode", parameters=uuid("node_id"))
        },
        "/api/v1/nodes/{node_id}/refresh/": {
            "post": _operation(
                "node_refresh_create",
                response="OperationAccepted",
                request="GenericObject",
                parameters=uuid("node_id"),
                status="202",
            )
        },
        "/api/v1/nodes/{node_id}/actions/{action}/": {
            "post": _operation(
                "node_actions_create",
                response="OperationAccepted",
                request="NodeActionRequest",
                parameters=uuid("node_id")
                + [
                    {
                        "name": "action",
                        "in": "path",
                        "required": True,
                        "schema": {
                            "type": "string",
                            "enum": [
                                "start",
                                "stop",
                                "reboot",
                                "delete",
                                "reinstall",
                                "quarantine",
                            ],
                        },
                    }
                ],
                status="202",
            )
        },
        "/api/v1/operations/": {
            "get": _operation(
                "operations_list", response="PaginatedOperationList", parameters=_page_parameters()
            )
        },
        "/api/v1/operations/previews/": {
            "post": _operation(
                "action_previews_create",
                response="ActionPreview",
                request="ActionPreviewRequest",
                extra_responses={"403": _response("ApiError", "CSRF 校验失败")},
                status="201",
            )
        },
        "/api/v1/operations/{operation_id}/": {
            "get": _operation(
                "operations_retrieve", response="Operation", parameters=uuid("operation_id")
            )
        },
        "/api/v1/operations/{operation_id}/cancel/": {
            "post": _operation(
                "operations_cancel_create",
                response="Operation",
                parameters=uuid("operation_id"),
                status="202",
            )
        },
        "/api/v1/operations/{operation_id}/retry/": {
            "post": _operation(
                "operations_retry_create",
                response="Operation",
                parameters=uuid("operation_id"),
                status="202",
            )
        },
        "/api/v1/access-profiles/": {
            "get": _operation(
                "access_profiles_list",
                response="PaginatedAccessProfileList",
                parameters=_pool_parameters(),
            ),
            "post": _operation(
                "access_profiles_create",
                response="AccessProfile",
                request="AccessProfileCreate",
                status="201",
            ),
        },
        "/api/v1/access-profiles/{profile_id}/subscription/": {
            "post": _operation(
                "subscriptions_issue_create",
                response="SecretDelivery",
                parameters=uuid("profile_id"),
                status="201",
            )
        },
        "/api/v1/access-profiles/{profile_id}/force-revoke/": {
            "post": _operation(
                "subscriptions_force_revoke_create",
                response="SubscriptionRevocationAccepted",
                request="GenericObject",
                parameters=uuid("profile_id"),
                status="202",
            )
        },
        "/api/v1/subscriptions/": {
            "get": _operation(
                "subscriptions_list",
                response="PaginatedSubscriptionList",
                parameters=[
                    *_pool_parameters(),
                    {"name": "q", "in": "query", "schema": {"type": "string"}},
                ],
            ),
            "post": _operation(
                "subscriptions_create",
                request="AccessProfileCreate",
                response="SecretDelivery",
                status="201",
            ),
        },
        "/api/v1/subscriptions/{subscription_id}/tokens/": {
            "get": _operation(
                "subscription_tokens_list",
                response="PaginatedSubscriptionTokenList",
                parameters=uuid("subscription_id"),
            )
        },
        "/api/v1/subscriptions/{subscription_id}/tokens/{token_id}/revoke/": {
            "post": _operation(
                "subscription_token_revoke_create",
                response="SubscriptionTokenRevoke",
                request="SubscriptionTokenRevokeRequest",
                parameters=uuid("subscription_id") + uuid("token_id"),
                extra_responses={
                    "403": _response("ApiError", "CSRF 校验失败"),
                    "404": _response("ApiError", "Subscription token not found"),
                },
            )
        },
        "/api/v1/subscriptions/{subscription_id}/rotate/": {
            "post": _operation(
                "subscriptions_rotate_create",
                response="SecretDelivery",
                parameters=uuid("subscription_id"),
                status="201",
            )
        },
        "/api/v1/subscriptions/{subscription_id}/link/": {
            "get": _operation(
                "subscriptions_stable_link_retrieve",
                response="SecretDelivery",
                parameters=uuid("subscription_id"),
            )
        },
        "/api/v1/audit-events/": {
            "get": _operation(
                "audit_events_list", response="PaginatedAuditEventList", parameters=_page_parameters()
            )
        },
        "/api/v1/overview": {"get": _operation("overview_retrieve", response="Overview")},
        "/api/v1/system": {
            "get": _operation("system_retrieve", response="SystemInfo"),
            "patch": _operation(
                "system_partial_update",
                response="SystemInfo",
                request="SystemSettingsPatch",
            ),
        },
    }
    paths["/api/v1/node-pools/"]["post"]["responses"]["200"] = _response("NodePool")
    policy_properties = {
        "plan_id": {"type": "string", "format": "uuid", "nullable": True},
        "expires_at": {"type": "string", "format": "date-time", "nullable": True},
        "traffic_limit_bytes": {"type": "integer", "nullable": True},
        "upload_bytes": {"type": "integer"},
        "download_bytes": {"type": "integer"},
        "usage_updated_at": {"type": "string", "format": "date-time", "nullable": True},
        "entitlement_state": {"type": "string"},
        "metering_coverage": {"type": "string"},
        "access_sync_pending": {"type": "boolean"},
    }
    schemas["AccessProfile"]["properties"].update(policy_properties)
    schemas["AccessProfileCreate"] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["name"],
        "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 120}},
    }
    schemas["AccessProfilePatch"] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 120}},
    }
    schemas["Subscription"]["properties"]["policy"] = _ref("AccessProfile")
    schemas["SubscriptionPlan"] = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "format": "uuid"},
            "name": {"type": "string"},
            "duration_days": {"type": "integer", "nullable": True},
            "traffic_limit_bytes": {"type": "integer", "nullable": True},
            "enabled": {"type": "boolean"},
        },
    }
    schemas["PaginatedSubscriptionPlanList"] = _page_schema("SubscriptionPlan")
    paths.update(
        {
            "/api/v1/access-profiles/{profile_id}/": {
                "delete": _pool_delete(
                    "access_profiles_destroy",
                    "profile_id",
                    "从订阅池移除待签发记录。已签发的记录返回 409，请刷新后按订阅 ID 删除。",
                ),
                "get": _operation(
                    "access_profiles_retrieve",
                    response="AccessProfile",
                    parameters=uuid("profile_id"),
                ),
                "patch": _operation(
                    "access_profiles_update",
                    response="AccessProfile",
                    request="AccessProfilePatch",
                    parameters=uuid("profile_id"),
                ),
            },
            "/api/v1/subscriptions/plans/": {
                "get": _operation(
                    "subscription_plans_list", response="PaginatedSubscriptionPlanList"
                ),
                "post": _operation(
                    "subscription_plans_create",
                    response="SubscriptionPlan",
                    request="GenericObject",
                    status="201",
                ),
            },
            "/api/v1/subscriptions/plans/{plan_id}/": {
                "patch": _operation(
                    "subscription_plans_update",
                    response="SubscriptionPlan",
                    request="GenericObject",
                    parameters=uuid("plan_id"),
                )
            },
            "/api/v1/subscriptions/catalog/": {
                "get": _operation("subscription_protocols_list", response="GenericObject"),
                "post": _operation(
                    "subscription_protocols_create",
                    response="GenericObject",
                    request="GenericObject",
                    status="201",
                ),
            },
            "/api/v1/subscriptions/{subscription_id}/": {
                "delete": _pool_delete(
                    "subscriptions_destroy",
                    "subscription_id",
                    "从订阅池移除已签发记录，立即停用订阅链接，并异步清理关联凭据。",
                ),
                "get": _operation(
                    "subscriptions_retrieve",
                    response="GenericObject",
                    parameters=uuid("subscription_id"),
                )
            },
            "/api/v1/subscriptions/{subscription_id}/assign/": {
                "post": _operation(
                    "subscriptions_assign",
                    response="GenericObject",
                    request="GenericObject",
                    parameters=uuid("subscription_id"),
                    status="202",
                )
            },
            "/api/v1/subscriptions/{subscription_id}/publish/": {
                "post": _operation(
                    "subscriptions_publish",
                    response="Subscription",
                    parameters=uuid("subscription_id"),
                )
            },
        }
    )
    paths["/api/v1/system/upgrade/"] = {
        "get": _operation("system_upgrade_retrieve", response="GenericObject"),
        "post": _operation(
            "system_upgrade_create",
            request="SystemUpgradeRequest",
            response="GenericObject",
            status="202",
            extra_responses={"403": _response("ApiError", "CSRF 校验失败")},
        ),
    }
    idempotency = {
        "name": "Idempotency-Key",
        "in": "header",
        "required": True,
        "schema": {"type": "string", "format": "uuid"},
    }
    for path, methods in paths.items():
        if (
            "/subscriptions/" in path
            or "/access-profiles/" in path
            or path == "/api/v1/nodes/"
            or "/api/v1/nodes/{node_id}/refresh/" in path
            or "/api/v1/nodes/{node_id}/actions/" in path
            or path == "/api/v1/system/upgrade/"
        ):
            for method, operation in methods.items():
                if method in {"post", "patch", "delete"}:
                    operation.setdefault("parameters", []).append(idempotency)
    result.setdefault("paths", {}).update(paths)
    return result
