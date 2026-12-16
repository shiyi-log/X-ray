from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from common.errors import DomainError

from .authorization import DenyWrites
from .base import (
    AccountIdentity,
    AccountRef,
    Address,
    Capability,
    CreateRequest,
    FirewallRule,
    FirewallSnapshot,
    Image,
    Instance,
    MutationPermit,
    MutationResult,
    Plan,
    Region,
    ResourceRef,
)
from .capabilities import capabilities_for
from .errors import map_provider_error


def _number(value: object) -> Decimal | None:
    if type(value) not in (int, float, Decimal):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() and number > 0 else None


def _integer(value: object, minimum: int = 1) -> int | None:
    # 布尔值是 int 的子类，不能把 True 当成一个公网地址或一颗 CPU。
    return value if type(value) is int and value >= minimum else None


def _active(item: dict[str, Any]) -> bool | None:
    value = item.get("isActive")
    return value if isinstance(value, bool) else None


def _platforms(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or any(p not in ("LINUX_UNIX", "WINDOWS") for p in value):
        return ()
    return tuple(value) if len(set(value)) == len(value) else ()


def _invalid_inventory() -> DomainError:
    return DomainError(
        "CLOUD_INVENTORY_RESPONSE_INVALID", "AWS 清单响应不完整或标识重复", status_code=502
    )


def ping_rule(family: int) -> FirewallRule:
    """Lightsail 用 fromPort、toPort 分别表示 ICMP 类型和代码。"""
    if family == 4:
        return FirewallRule("icmp", 8, 0, "0.0.0.0/0", "cidr", 4)
    if family == 6:
        return FirewallRule("icmpv6", 128, 0, "::/0", "cidr", 6)
    raise DomainError("INVALID_ADDRESS_FAMILY", "不支持的地址族", status_code=400)


class AwsLightsailProvider:
    provider = "aws_lightsail"

    def __init__(
        self,
        account: AccountRef,
        region: str,
        *,
        lightsail_client: object,
        sts_client: object,
        authorizer=None,
    ):
        self.account = account
        self.region = region
        self.lightsail = lightsail_client
        self.sts = sts_client
        self.authorizer = authorizer or DenyWrites()

    @classmethod
    def from_credentials(cls, account, region: str, fields: dict[str, str], *, authorizer):
        if not fields.get("access_key_id") or not fields.get("secret_access_key"):
            raise DomainError("CLOUD_CREDENTIALS_INVALID", "AWS 凭据字段不完整", status_code=400)
        import boto3
        from botocore.config import Config

        config = Config(
            connect_timeout=5,
            read_timeout=5,
            retries={"total_max_attempts": 1},
            region_name=region,
        )
        kwargs = {
            "region_name": region,
            "aws_access_key_id": fields["access_key_id"],
            "aws_secret_access_key": fields["secret_access_key"],
            "config": config,
        }
        if fields.get("session_token"):
            kwargs["aws_session_token"] = fields["session_token"]
        return cls(
            account,
            region,
            lightsail_client=boto3.client("lightsail", **kwargs),
            sts_client=boto3.client("sts", **kwargs),
            authorizer=authorizer,
        )

    def _assert_region(self, resource: ResourceRef):
        if resource.account != self.account or resource.region != self.region:
            raise DomainError(
                "RESOURCE_OWNERSHIP_MISMATCH", "资源不属于当前云账号或区域", status_code=409
            )

    @staticmethod
    def _request_id(response: dict[str, Any]) -> str | None:
        return str(response.get("ResponseMetadata", {}).get("RequestId") or "")[:120] or None

    def validate_credentials(self) -> AccountIdentity:
        try:
            result = self.sts.get_caller_identity()
        except Exception as exc:
            raise map_provider_error(self.provider, exc, write_started=False) from exc
        account_id = str(result.get("Account") or "")
        principal = str(result.get("Arn") or result.get("UserId") or "")
        if not account_id or not principal:
            raise DomainError("CLOUD_IDENTITY_INVALID", "AWS 身份响应缺少必要字段", status_code=502)
        return AccountIdentity(self.provider, account_id, principal, datetime.now(UTC))

    def list_regions(self) -> tuple[Region, ...]:
        try:
            response = self.lightsail.get_regions(includeAvailabilityZones=False)
        except Exception as exc:
            raise map_provider_error(self.provider, exc, write_started=False) from exc
        values = response.get("regions") if isinstance(response, dict) else None
        if not isinstance(values, list) or any(not isinstance(item, dict) for item in values):
            raise DomainError(
                "CLOUD_INVENTORY_RESPONSE_INVALID",
                "AWS 区域清单响应格式无效",
                status_code=502,
            )
        ids = [item.get("name") for item in values]
        if (
            any(not isinstance(region_id, str) or not region_id for region_id in ids)
            or len(set(ids)) != len(ids)
        ):
            raise DomainError(
                "CLOUD_INVENTORY_RESPONSE_INVALID",
                "AWS 区域清单包含无效或重复区域标识",
                status_code=502,
            )
        return tuple(Region(region_id, region_id) for region_id in ids)

    def _inventory(
        self, region: str, fetch: Callable, key: str, id_field: str,
    ) -> Iterator[dict[str, Any]]:
        """读全清单并校验分页，避免用部分结果判定资源不存在或套餐唯一。"""
        if region != self.region:
            raise DomainError("REGION_MISMATCH", "适配器已绑定其他区域", status_code=400)
        seen_ids = set()
        seen_tokens = set()
        token = None
        while True:
            try:
                response = fetch(**({"pageToken": token} if token else {}))
            except Exception as exc:
                raise map_provider_error(self.provider, exc, write_started=False) from exc
            page = response.get(key) if isinstance(response, dict) else None
            if not isinstance(page, list):
                raise _invalid_inventory()
            for item in page:
                if not isinstance(item, dict):
                    raise _invalid_inventory()
                item_id = item.get(id_field)
                if key == "instances" and "instanceName" in item:
                    if item_id is not None and item_id != item["instanceName"]:
                        raise _invalid_inventory()
                    item_id = item["instanceName"]
                if (
                    not isinstance(item_id, str)
                    or not item_id
                    or item_id != item_id.strip()
                    or item_id in seen_ids
                ):
                    raise _invalid_inventory()
                seen_ids.add(item_id)
                yield item
            token = response.get("nextPageToken")
            if token is None:
                return
            if (
                not isinstance(token, str)
                or not token.strip()
                or token in seen_tokens
                or len(seen_tokens) >= 9999
            ):
                raise DomainError(
                    "CLOUD_INVENTORY_PAGINATION_INVALID", "AWS 清单分页标记异常", status_code=502
                )
            seen_tokens.add(token)

    def list_plans(self, region: str) -> tuple[Plan, ...]:
        values = []
        for item in self._inventory(region, self.lightsail.get_bundles, "bundles", "bundleId"):
            price = _number(item.get("price"))
            ipv4 = _integer(item.get("publicIpv4AddressCount"), minimum=0)
            values.append(
                Plan(
                    id=item["bundleId"],
                    region=self.region,
                    price=price,
                    currency="USD" if price is not None else None,
                    period=str(item.get("transferPerMonthGb") or "") or None,
                    captured_at=datetime.now(UTC),
                    exclusions=("price unavailable",) if price is None else (),
                    cpu_count=_integer(item.get("cpuCount")),
                    ram_gb=_number(item.get("ramSizeInGb")),
                    disk_gb=_integer(item.get("diskSizeInGb")),
                    public_ipv4_count=ipv4 if ipv4 in (0, 1) else None,
                    active=_active(item),
                    platforms=_platforms(item.get("supportedPlatforms")),
                    power=_integer(item.get("power")),
                    transfer_gb=_integer(item.get("transferPerMonthInGb")),
                )
            )
        return tuple(values)

    def list_images(self, region: str) -> tuple[Image, ...]:
        return tuple(
            Image(
                id=item["blueprintId"],
                region=self.region,
                name=str(item.get("name") or item["blueprintId"]),
                architecture=str(item.get("platform") or "unknown"),
                os_family=str(item.get("os") or "unknown"),
                active=_active(item),
                # 最低要求为 0 表示所有套餐可用，与缺失字段不同。
                min_power=_integer(item.get("minPower"), minimum=0),
            )
            for item in self._inventory(
                region, self.lightsail.get_blueprints, "blueprints", "blueprintId"
            )
        )

    def _map_instance(self, item: dict[str, Any]) -> Instance:
        resource_id = str(item.get("name") or item.get("instanceName") or "")
        raw_state = item.get("state")
        if isinstance(raw_state, dict):
            raw_state = raw_state.get("name") or raw_state.get("code")
        if not raw_state:
            raw_state = item.get("instanceState")
        if isinstance(raw_state, dict):
            raw_state = raw_state.get("name") or raw_state.get("code")
        normalized_state = str(raw_state or "UNKNOWN")
        addresses = []
        if item.get("publicIpAddress"):
            kind = "static" if item.get("isStaticIp") is True else "dynamic"
            addresses.append(Address(str(item["publicIpAddress"]), 4, kind, resource_id))
        if item.get("ipv6Addresses"):
            addresses.extend(
                Address(str(value), 6, "dynamic", resource_id) for value in item["ipv6Addresses"]
            )
        tags = {
            str(tag.get("key")): str(tag.get("value"))
            for tag in item.get("tags", [])
            if tag.get("key") is not None
        }
        ref = ResourceRef(self.account, self.region, resource_id)
        return Instance(
            ref=ref,
            name=resource_id,
            state=normalized_state,
            raw_state=normalized_state,
            addresses=tuple(addresses),
            tags=tags,
            observed_at=datetime.now(UTC),
        )

    def list_instances(self, region: str) -> tuple[Instance, ...]:
        instances = []
        for item in self._inventory(region, self.lightsail.get_instances, "instances", "name"):
            tags = item.get("tags", [])
            ipv6 = item.get("ipv6Addresses", [])
            if not isinstance(tags, list) or not isinstance(ipv6, list):
                raise _invalid_inventory()
            seen_keys = set()
            for tag in tags:
                if not isinstance(tag, dict):
                    raise _invalid_inventory()
                key, value = tag.get("key"), tag.get("value", "")
                if not isinstance(key, str) or not key.strip() or key in seen_keys:
                    raise _invalid_inventory()
                # 普通标签允许无值，归属标签缺值则无法排除同一笔创建。
                if not isinstance(value, str) or (
                    key in ("xray-node", "xray-operation") and not value.strip()
                ):
                    raise _invalid_inventory()
                seen_keys.add(key)
            if any(not isinstance(address, str) for address in ipv6):
                raise _invalid_inventory()
            instances.append(self._map_instance(item))
        return tuple(instances)

    def find_instance_by_request(
        self, request: CreateRequest, operation_key: str
    ) -> tuple[Instance, ...]:
        return tuple(
            instance
            for instance in self.list_instances(request.region)
            if instance.name == request.name
            and instance.tags.get("xray-operation") == operation_key
        )

    def get_instance(self, resource: ResourceRef) -> Instance:
        self._assert_region(resource)
        try:
            response = self.lightsail.get_instance(instanceName=resource.resource_id)
        except Exception as exc:
            raise map_provider_error(self.provider, exc, write_started=False) from exc
        # 只有云端明确的 NotFoundException 能证明不存在，空的成功响应不是证据。
        item = response.get("instance") if isinstance(response, dict) else None
        if not isinstance(item, dict):
            raise _invalid_inventory()
        name = item.get("name") or item.get("instanceName")
        if not isinstance(name, str) or not name.strip():
            raise _invalid_inventory()
        instance = self._map_instance(item)
        if instance.ref != resource:
            raise DomainError("RESOURCE_OWNERSHIP_MISMATCH", "云实例归属不匹配", status_code=409)
        return instance

    def get_public_ip(self, resource: ResourceRef) -> tuple[Address, ...]:
        return self.get_instance(resource).addresses

    def get_firewall(self, resource: ResourceRef) -> FirewallSnapshot:
        self._assert_region(resource)
        try:
            response = self.lightsail.get_instance_port_states(instanceName=resource.resource_id)
        except Exception as exc:
            raise map_provider_error(self.provider, exc, write_started=False) from exc
        rules = []
        for item in response.get("portStates", []):
            if item.get("state") == "closed":
                continue
            if item.get("state", "open") != "open" or not item.get("protocol"):
                raise _invalid_inventory()
            from_port = item.get("fromPort")
            to_port = item.get("toPort")
            for cidr in (item.get("cidrs") or item.get("cidrList") or []):
                family = 6 if ":" in str(cidr) else 4
                rules.append(
                    FirewallRule(
                        protocol=str(item.get("protocol") or "all").lower(),
                        port_from=int(from_port) if from_port is not None else None,
                        port_to=int(to_port) if to_port is not None else None,
                        source=str(cidr),
                        source_kind="cidr",
                        family=family,
                    )
                )
            for cidr in item.get("ipv6Cidrs", []) or []:
                rules.append(
                    FirewallRule(
                        protocol=str(item.get("protocol") or "all").lower(),
                        port_from=int(from_port) if from_port is not None else None,
                        port_to=int(to_port) if to_port is not None else None,
                        source=str(cidr),
                        source_kind="cidr",
                        family=6,
                    )
                )
            for alias in item.get("cidrListAliases", []) or []:
                rules.append(
                    FirewallRule(
                        protocol=str(item.get("protocol") or "all").lower(),
                        port_from=int(from_port) if from_port is not None else None,
                        port_to=int(to_port) if to_port is not None else None,
                        source=str(alias),
                        source_kind="provider_alias",
                        family=4,
                    )
                )
        return FirewallSnapshot(
            tuple(rules), datetime.now(UTC), self._request_id(response)
        )

    def get_capabilities(self, region: str) -> tuple[Capability, ...]:
        return capabilities_for(self.provider, region)

    def _authorize_and_verify(self, resource: ResourceRef, permit: MutationPermit, action: str):
        self.authorizer.assert_allowed(
            permit, action=action, account=self.account, resource_id=resource.resource_id
        )
        self.get_instance(resource)
        self.authorizer.assert_allowed(
            permit, action=action, account=self.account, resource_id=resource.resource_id
        )

    def _simple_action(
        self, resource: ResourceRef, permit: MutationPermit, action: str, method: str
    ) -> MutationResult:
        self._authorize_and_verify(resource, permit, action)
        try:
            response = getattr(self.lightsail, method)(instanceName=resource.resource_id)
        except Exception as exc:
            raise map_provider_error(self.provider, exc, write_started=True) from exc
        operation_type = {
            "start": "StartInstance",
            "stop": "StopInstance",
            "reboot": "RebootInstance",
            "delete": "DeleteInstance",
        }.get(action)
        operation_id = next(
            (
                str(item.get("id"))
                for item in response.get("operations", [])
                if item.get("id")
                and item.get("resourceName") == resource.resource_id
                and item.get("operationType") == operation_type
            ),
            None,
        )
        return MutationResult(
            "accepted",
            self._request_id(response),
            resource.resource_id,
            None,
            None,
            operation_id,
        )

    def get_operation_status(
        self, operation_id: str, resource: ResourceRef, *, action: str
    ) -> str:
        self._assert_region(resource)
        expected_type = {
            "start": "StartInstance",
            "stop": "StopInstance",
            "reboot": "RebootInstance",
        }.get(action)
        if not expected_type:
            raise DomainError("CLOUD_OPERATION_TYPE_INVALID", "云操作类型不匹配", status_code=400)
        try:
            response = self.lightsail.get_operation(operationId=operation_id)
        except Exception as exc:
            raise map_provider_error(self.provider, exc, write_started=False) from exc
        operation = response.get("operation") or {}
        if (
            operation.get("id") != operation_id
            or operation.get("resourceName") != resource.resource_id
            or operation.get("resourceType") != "Instance"
            or operation.get("operationType") != expected_type
        ):
            raise DomainError(
                "CLOUD_OPERATION_TARGET_MISMATCH", "云操作目标与请求不匹配", status_code=409
            )
        status = str(operation.get("status") or "").upper()
        if status in {"SUCCEEDED", "COMPLETED"}:
            return "SUCCEEDED"
        if status == "FAILED":
            return "FAILED"
        if status in {"NOTSTARTED", "STARTED", "INPROGRESS"}:
            return "IN_PROGRESS"
        raise DomainError(
            "CLOUD_OPERATION_STATE_UNKNOWN", "云操作状态无法确认", status_code=502
        )

    def _list_operations_for_resource(self, resource: ResourceRef) -> list[dict[str, Any]]:
        self._assert_region(resource)
        operations = []
        page_token = None
        for _ in range(5):
            request = {"resourceName": resource.resource_id}
            if page_token:
                request["pageToken"] = page_token
            try:
                response = self.lightsail.get_operations_for_resource(**request)
            except Exception as exc:
                raise map_provider_error(self.provider, exc, write_started=False) from exc
            page_operations = response.get("operations", [])
            if not isinstance(page_operations, list):
                raise DomainError(
                    "CLOUD_OPERATION_LOOKUP_INVALID", "云操作记录格式无法确认", status_code=502
                )
            operations.extend(page_operations)
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        if page_token:
            raise DomainError(
                "CLOUD_OPERATION_LOOKUP_INCOMPLETE", "云操作记录分页未完成", status_code=502
            )
        return operations

    @staticmethod
    def _lifecycle_operation_type(action: str) -> str:
        operation_type = {
            "start": "StartInstance",
            "stop": "StopInstance",
            "reboot": "RebootInstance",
        }.get(action)
        if not operation_type:
            raise DomainError("CLOUD_OPERATION_TYPE_INVALID", "云操作类型不匹配", status_code=400)
        return operation_type

    def list_operation_ids(self, resource: ResourceRef, *, action: str) -> list[str]:
        expected_type = self._lifecycle_operation_type(action)
        return [
            str(operation["id"])
            for operation in self._list_operations_for_resource(resource)
            if operation.get("resourceName") == resource.resource_id
            and operation.get("resourceType") == "Instance"
            and operation.get("operationType") == expected_type
            and operation.get("id")
        ]

    def create_instance(self, request: CreateRequest, *, permit: MutationPermit) -> MutationResult:
        self.authorizer.assert_allowed(
            permit, action="create", account=self.account, resource_id=None
        )
        if request.region != self.region:
            raise DomainError("REGION_MISMATCH", "创建区域与适配器不一致", status_code=400)
        try:
            response = self.lightsail.create_instances(
                instanceNames=[request.name],
                availabilityZone=f"{self.region}a",
                blueprintId=request.image_id,
                bundleId=request.plan_id,
                tags=[
                    {"key": str(key), "value": str(value)} for key, value in request.tags.items()
                ],
            )
        except Exception as exc:
            raise map_provider_error(self.provider, exc, write_started=True) from exc
        return MutationResult("accepted", self._request_id(response), request.name, None, None)

    def start_instance(self, resource: ResourceRef, *, permit: MutationPermit) -> MutationResult:
        return self._simple_action(resource, permit, "start", "start_instance")

    def stop_instance(self, resource: ResourceRef, *, permit: MutationPermit) -> MutationResult:
        return self._simple_action(resource, permit, "stop", "stop_instance")

    def reboot_instance(self, resource: ResourceRef, *, permit: MutationPermit) -> MutationResult:
        return self._simple_action(resource, permit, "reboot", "reboot_instance")

    def delete_instance(self, resource: ResourceRef, *, permit: MutationPermit) -> MutationResult:
        return self._simple_action(resource, permit, "delete", "delete_instance")

    def rotate_public_ip(self, resource: ResourceRef, *, permit: MutationPermit) -> MutationResult:
        raise DomainError(
            "CAPABILITY_UNVERIFIED", "AWS 原地换 IP 需要 P3 多步骤证据", status_code=409
        )

    @staticmethod
    def _port_infos(rules: tuple[FirewallRule, ...]) -> list[dict[str, object]]:
        # 整体替换规则时，合并同端口双栈来源。ICMP 的代码 0 和通配值 -1 必须原样传递。
        grouped: dict[tuple[int, int, str], dict[str, object]] = {}
        for rule in rules:
            key = (
                rule.port_from if rule.port_from is not None else 0,
                rule.port_to if rule.port_to is not None else 65535,
                rule.protocol,
            )
            entry = grouped.setdefault(
                key,
                {
                    "fromPort": key[0],
                    "toPort": key[1],
                    "protocol": key[2],
                },
            )
            if rule.source_kind == "provider_alias":
                field = "cidrListAliases"
            elif rule.family == 6:
                field = "ipv6Cidrs"
            else:
                field = "cidrs"
            entry.setdefault(field, []).append(rule.source)
        return list(grouped.values())

    def open_ping(
        self, resource: ResourceRef, family: int, *, permit: MutationPermit
    ) -> MutationResult:
        """存量实例仅增量放行一个地址族的回显请求，避免覆盖其它规则。"""
        info = self._port_infos((ping_rule(family),))[0]
        self._authorize_and_verify(resource, permit, "firewall")
        try:
            response = self.lightsail.open_instance_public_ports(
                instanceName=resource.resource_id, portInfo=info,
            )
        except Exception as exc:
            raise map_provider_error(self.provider, exc, write_started=True) from exc
        return MutationResult(
            "accepted", self._request_id(response), resource.resource_id, None, None
        )

    def configure_firewall(
        self, resource: ResourceRef, rules: tuple[FirewallRule, ...], *, permit: MutationPermit
    ) -> MutationResult:
        self._authorize_and_verify(resource, permit, "firewall")
        port_infos = self._port_infos(rules)
        try:
            response = self.lightsail.put_instance_public_ports(
                instanceName=resource.resource_id, portInfos=port_infos
            )
        except Exception as exc:
            raise map_provider_error(self.provider, exc, write_started=True) from exc
        return MutationResult(
            "accepted", self._request_id(response), resource.resource_id, None, None
        )
