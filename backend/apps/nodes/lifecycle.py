from __future__ import annotations

import os
import socket
import time
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.operations.authorization import DatabaseWriteAuthorizer
from apps.operations.claims import Claim, assert_current, claim_operation, renew_claim
from apps.operations.models import Operation, OperationStep
from common.errors import DomainError
from providers.base import (
    AccountRef,
    CreateRequest,
    FirewallRule,
    MutationPermit,
    ResourceRef,
)
from providers.registry import build_read_provider, build_write_provider

from .execution_types import IsolationResult
from .models import ManagedNode, NodeConfigRevision, NodeResource
from .quota import release_quota

UNSAFE_SECURITY_STATES = {
    "REVOKING",
    "REVOCATION_UNCONFIRMED",
    "ISOLATION_UNCONFIRMED",
    "QUARANTINED",
    "MAINTENANCE",
}

PROVIDER_OPERATION_TIMEOUT_SECONDS = 90
PROVIDER_OPERATION_POLL_INTERVAL_SECONDS = 2
INSTANCE_READBACK_TIMEOUT_SECONDS = 60
INSTANCE_READBACK_POLL_INTERVAL_SECONDS = 2
INSTANCE_STABLE_READS = 3
LIFECYCLE_OPERATION_LEASE_SECONDS = 240


def _node_delete_snapshot(node: ManagedNode) -> dict:
    return {
        "external_id": node.external_id,
        "region": node.region,
        "account_id": str(node.cloud_account_id),
        "addresses": list(node.addresses or []),
        "desired_state": node.desired_state,
        "desired_generation": node.desired_generation,
    }


def _default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


class NodeLifecycle:
    def __init__(
        self,
        *,
        provider_factory=None,
        reader_factory=None,
        isolation_probe=None,
        health_probe=None,
        worker_id: str | None = None,
    ):
        self.provider_factory = provider_factory or self._build_provider
        self.reader_factory = reader_factory or (
            (lambda node: provider_factory(node, None))
            if provider_factory is not None
            else self._build_reader
        )
        self.isolation_probe = isolation_probe or (lambda _node: {})
        self.health_probe = health_probe
        self.worker_id = worker_id or _default_worker_id()

    @staticmethod
    def _build_provider(node: ManagedNode, authorizer):
        return build_write_provider(
            node.cloud_account_id,
            node.region,
            authorizer=authorizer,
            credential_version=node.cloud_credential_version.version,
        )

    @staticmethod
    def _build_reader(node: ManagedNode):
        return build_read_provider(
            node.cloud_account_id,
            node.region,
            credential_version=node.cloud_credential_version.version,
        )

    def provider_for(self, node: ManagedNode, authorizer):
        return self.provider_factory(node, authorizer)

    @staticmethod
    def _wait_for_provider_operation(
        provider, operation_id, resource, action, *, renew_claim_callback=None
    ):
        get_status = getattr(provider, "get_operation_status", None)
        if not callable(get_status):
            return "UNCONFIRMED", "CLOUD_OPERATION_STATUS_UNSUPPORTED"
        deadline = time.monotonic() + PROVIDER_OPERATION_TIMEOUT_SECONDS
        last_renewal = time.monotonic()
        while True:
            now = time.monotonic()
            if (
                renew_claim_callback
                and now - last_renewal >= LIFECYCLE_OPERATION_LEASE_SECONDS // 2
            ):
                renew_claim_callback()
                last_renewal = now
            try:
                status = get_status(operation_id, resource, action=action)
            except DomainError as exc:
                return "UNCONFIRMED", exc.code
            except Exception:
                return "UNCONFIRMED", "CLOUD_OPERATION_STATUS_READ_FAILED"
            if status in {"SUCCEEDED", "FAILED"}:
                return status, "" if status == "SUCCEEDED" else "CLOUD_OPERATION_FAILED"
            if status != "IN_PROGRESS":
                return "UNCONFIRMED", "CLOUD_OPERATION_STATE_UNKNOWN"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "TIMED_OUT", "CLOUD_OPERATION_PENDING"
            time.sleep(min(PROVIDER_OPERATION_POLL_INTERVAL_SECONDS, remaining))

    @staticmethod
    def _wait_for_instance_readback(
        provider,
        resource,
        *,
        expected_state,
        previous_ipv4=(),
        require_ipv4_change=False,
        renew_claim_callback=None,
    ):
        deadline = time.monotonic() + INSTANCE_READBACK_TIMEOUT_SECONDS
        last_renewal = time.monotonic()
        previous_snapshot = None
        stable_reads = 0
        latest_state = "UNKNOWN"
        last_error = ""
        while True:
            now = time.monotonic()
            if (
                renew_claim_callback
                and now - last_renewal >= LIFECYCLE_OPERATION_LEASE_SECONDS // 2
            ):
                renew_claim_callback()
                last_renewal = now
            try:
                instance = provider.get_instance(resource)
            except DomainError as exc:
                if exc.code in {"RESOURCE_OWNERSHIP_MISMATCH", "CLOUD_OPERATION_TARGET_MISMATCH"}:
                    return None, exc.code
                instance = None
                last_error = exc.code
            except Exception:
                instance = None
                last_error = "CLOUD_READ_AFTER_WRITE_FAILED"

            if instance is not None:
                last_error = ""
                latest_state = str(instance.state).casefold()
                ipv4 = tuple(
                    sorted(
                        (address.value, address.kind, address.resource_id)
                        for address in instance.addresses
                        if address.family == 4
                    )
                )
                snapshot = (latest_state, str(instance.raw_state), ipv4)
                changed_ipv4 = not require_ipv4_change or any(
                    address[0] not in previous_ipv4 for address in ipv4
                )
                address_requirement_met = bool(ipv4) or expected_state == "stopped"
                if latest_state == expected_state and address_requirement_met and changed_ipv4:
                    stable_reads = stable_reads + 1 if snapshot == previous_snapshot else 1
                    if stable_reads >= INSTANCE_STABLE_READS:
                        return instance, ""
                else:
                    stable_reads = 0
                previous_snapshot = snapshot
            else:
                stable_reads = 0
                previous_snapshot = None

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if latest_state != expected_state:
                    return None, last_error or "CLOUD_STATE_UNEXPECTED"
                if instance is None:
                    return None, last_error or "CLOUD_READ_AFTER_WRITE_FAILED"
                if not ipv4 and expected_state != "stopped":
                    return None, "CLOUD_IPV4_READBACK_UNAVAILABLE"
                if require_ipv4_change and not changed_ipv4:
                    return None, "CLOUD_ADDRESS_PROPAGATION_PENDING"
                return None, last_error or "CLOUD_READ_AFTER_WRITE_UNCONFIRMED"
            time.sleep(min(INSTANCE_READBACK_POLL_INTERVAL_SECONDS, remaining))

    @staticmethod
    def _account_ref(node: ManagedNode) -> AccountRef:
        return AccountRef(
            node.cloud_account_id,
            node.cloud_account.provider,
            node.cloud_account.external_account_id,
            node.cloud_credential_version.version,
        )

    @staticmethod
    def _request(node: ManagedNode, operation: Operation) -> CreateRequest:
        return CreateRequest(
            name=node.deterministic_name,
            region=node.region,
            plan_id=node.plan_id,
            image_id=node.image_id,
            tags={
                "xray-manager": "true",
                "xray-node": str(node.pk),
                "xray-operation": str(operation.idempotency_key),
            },
        )

    @staticmethod
    def _permit(
        node: ManagedNode,
        operation: Operation,
        claim: Claim,
        action: str,
        *,
        resource_id: str | None,
    ) -> MutationPermit:
        return MutationPermit(
            operation_id=operation.pk,
            operation_key=str(operation.idempotency_key),
            action=action,
            account_id=node.cloud_account_id,
            external_account_id=node.cloud_account.external_account_id,
            region=node.region,
            resource_id=resource_id,
            expires_at=timezone.now() + timedelta(minutes=2),
            fence=claim.fence,
        )

    @staticmethod
    def _ensure_scope(node: ManagedNode, operation: Operation) -> None:
        if operation.target_id != node.pk or operation.target_type != "node":
            raise DomainError(
                "OPERATION_TARGET_MISMATCH", "操作与节点目标不匹配", status_code=409
            )
        if operation.cloud_credential_version_id != node.cloud_credential_version_id:
            raise DomainError(
                "CLOUD_CREDENTIAL_VERSION_CONFLICT",
                "操作与节点云凭据版本不匹配",
                status_code=409,
            )
        if str(operation.params.get("region") or "") != node.region:
            raise DomainError("REGION_MISMATCH", "操作区域与节点不匹配", status_code=409)

    @staticmethod
    def _record_step(
        operation: Operation,
        *,
        name: str,
        status: str,
        started_at=None,
        result: dict | None = None,
        evidence: dict | None = None,
        external_request_id: str = "",
        finished: bool = True,
    ) -> OperationStep:
        attempt = OperationStep.objects.filter(operation=operation, name=name).count() + 1
        now = timezone.now()
        return OperationStep.objects.create(
            operation=operation,
            name=name,
            phase="cloud",
            status=status,
            attempt=attempt,
            result=result or {},
            evidence=evidence or {},
            external_request_id=external_request_id,
            started_at=started_at or now,
            finished_at=now if finished else None,
        )

    @staticmethod
    def _finish(
        claim: Claim,
        *,
        status: str,
        result: dict | None = None,
        error_code: str = "",
        error_details: dict | None = None,
    ) -> Operation:
        with transaction.atomic():
            operation = Operation.objects.select_for_update().get(pk=claim.operation_id)
            assert_current(claim)
            operation.status = status
            operation.result = result or {}
            operation.error_code = error_code
            operation.error_details = error_details or {}
            operation.lease_owner = ""
            operation.lease_expires_at = None
            operation.save(
                update_fields=[
                    "status",
                    "result",
                    "error_code",
                    "error_details",
                    "lease_owner",
                    "lease_expires_at",
                    "updated_at",
                ]
            )
            automation = operation.params.get("automation")
            if operation.kind in {"node.refresh", "node.stop"}:
                from .google_recovery import queue_recovery_after_commit

                queue_recovery_after_commit(operation)
            if (
                status == "SUCCEEDED"
                and operation.kind == "node.reboot"
                and isinstance(automation, dict)
                and automation.get("kind") == "daily_restart"
            ):
                from apps.identity.models import NodeAutomationSetting

                setting = NodeAutomationSetting.objects.select_for_update().filter(
                    singleton_key=1
                ).first()
                if setting is not None:
                    setting.daily_restart_last_success_node_id = operation.target_id
                    setting.save(
                        update_fields=["daily_restart_last_success_node_id", "updated_at"]
                    )
            return operation

    @staticmethod
    def _adopt(node: ManagedNode, operation: Operation, instance) -> None:
        if instance.ref.account.id != node.cloud_account_id or instance.ref.region != node.region:
            raise DomainError(
                "RESOURCE_OWNERSHIP_MISMATCH", "云实例归属不匹配", status_code=409
            )
        expected_tags = {
            "xray-manager": "true",
            "xray-node": str(node.pk),
            "xray-operation": str(operation.idempotency_key),
        }
        if any(instance.tags.get(key) != value for key, value in expected_tags.items()):
            raise DomainError(
                "RESOURCE_OWNERSHIP_MISMATCH", "云实例标签不能证明归属", status_code=409
            )
        with transaction.atomic():
            locked = ManagedNode.objects.select_for_update().get(pk=node.pk)
            locked.external_id = instance.ref.resource_id
            locked.addresses = [
                {
                    "value": address.value,
                    "family": address.family,
                    "kind": address.kind,
                    "resource_id": address.resource_id,
                }
                for address in instance.addresses
            ]
            locked.raw_cloud_state = instance.raw_state
            locked.provisioning_state = "PROVISIONED"
            locked.observed_at = instance.observed_at
            locked.observation_error = ""
            locked.save(
                update_fields=[
                    "external_id",
                    "addresses",
                    "raw_cloud_state",
                    "provisioning_state",
                    "observed_at",
                    "observation_error",
                    "updated_at",
                ]
            )
            NodeResource.objects.get_or_create(
                node=locked,
                kind="instance",
                external_id=instance.ref.resource_id,
                defaults={
                    "ownership_tags": expected_tags,
                    "cost_status": "ACTIVE",
                    "releasable": False,
                },
            )

    @staticmethod
    def _mark_observation_error(node: ManagedNode, code: str) -> None:
        ManagedNode.objects.filter(
            pk=node.pk,
            cloud_account_id=node.cloud_account_id,
            region=node.region,
            external_id=node.external_id,
        ).update(observation_error=code, updated_at=timezone.now())

    @staticmethod
    def _record_instance_observation(
        node: ManagedNode,
        resource: ResourceRef,
        instance,
        *,
        refresh_subscriptions: bool = False,
        defer_subscription_refresh: bool = False,
        preserve_dynamic_ipv4_if_missing: bool = False,
        verify_new_address: bool = False,
        already_withdrawn: bool = False,
    ) -> dict:
        if instance.ref != resource:
            raise DomainError(
                "RESOURCE_OWNERSHIP_MISMATCH", "云读回资源与操作目标不匹配", status_code=409
            )
        expected_tags = {
            "xray-manager": "true",
            "xray-node": str(node.pk),
            "xray-operation": str(node.operation_key),
        }
        if any(instance.tags.get(key) != value for key, value in expected_tags.items()):
            raise DomainError(
                "RESOURCE_OWNERSHIP_MISMATCH", "云实例标签不能证明归属", status_code=409
            )

        addresses = [
            {
                "value": address.value,
                "family": address.family,
                "kind": address.kind,
                "resource_id": address.resource_id,
            }
            for address in instance.addresses
        ]
        with transaction.atomic():
            locked = ManagedNode.objects.select_for_update().get(pk=node.pk)
            if (
                locked.cloud_account_id != resource.account.id
                or locked.region != resource.region
                or locked.external_id != resource.resource_id
                or locked.desired_state == "DELETED"
            ):
                raise DomainError(
                    "NODE_TARGET_CHANGED", "节点目标在云读回期间发生变化", status_code=409
                )
            if preserve_dynamic_ipv4_if_missing and not any(
                address.get("family") == 4 and address.get("kind") == "dynamic"
                for address in addresses
            ):
                previous_dynamic_ipv4 = [
                    address
                    for address in locked.addresses or []
                    if isinstance(address, dict)
                    and address.get("family", 4) == 4
                    and address.get("kind") == "dynamic"
                ]
                addresses = [*previous_dynamic_ipv4, *addresses]
            addresses_changed = locked.addresses != addresses
            from .google_health import (
                managed_credentials,
                retain_verified_addresses,
                verified_addresses,
            )

            gate_changed_addresses = (
                addresses_changed and settings.XRAY_GOOGLE_CHECK_ENABLED
                and (bool(locked.google_probe_state) or managed_credentials(locked).exists())
            )
            previous = verified_addresses(locked) if gate_changed_addresses else set()
            stopped = str(instance.state).casefold() == "stopped"
            was_stopped = locked.raw_cloud_state.casefold() == "stopped"
            pending_health = verify_new_address and addresses_changed
            if stopped:
                from .periodic_health import has_managed_service

                if has_managed_service(locked):
                    locked.health_state = "UNKNOWN"
            elif pending_health:
                # 旧地址的健康证据不能用于发布尚未验证的新地址。
                locked.health_state = "UNKNOWN"
            locked.addresses = addresses
            if gate_changed_addresses:
                retain_verified_addresses(locked, previous)
                from .google_health import public_probe_targets

                if settings.XRAY_BT_CHECK_ENABLED and any(
                    family == 4 and address not in previous
                    for address, family in public_probe_targets(locked).items()
                ):
                    locked.bt_probe_state["awaiting_ipv4"] = True
            locked.raw_cloud_state = instance.raw_state
            locked.observed_at = instance.observed_at
            locked.observation_error = ""
            locked.save(
                update_fields=[
                    "addresses",
                    "bt_probe_state",
                    "google_probe_state",
                    "raw_cloud_state",
                    "health_state",
                    "observed_at",
                    "observation_error",
                    "updated_at",
                ]
            )

        # 发布器会锁定同一订阅涉及的其他节点，须先释放当前节点的行锁。
        publication = {"published": 0, "failed": 0}
        withdraw = (stopped and not was_stopped and not already_withdrawn) or pending_health
        if withdraw or (
            (addresses_changed or was_stopped != stopped or refresh_subscriptions)
            and not defer_subscription_refresh
        ):
            from apps.subscriptions.publishing import Publisher

            if stopped or pending_health or gate_changed_addresses:
                publication = Publisher.refresh_node_address(locked.pk, allow_empty=True)
            else:
                publication = Publisher.refresh_node_address(locked.pk)
        return {
            "addresses_changed": addresses_changed,
            "published": publication["published"],
            "publication_failures": publication["failed"],
        }

    def _probe_reboot_health(self, node: ManagedNode) -> tuple[str, str, dict, int]:
        from .probes import run_node_health_probe

        return run_node_health_probe(node, self.health_probe)

    @staticmethod
    def _record_reboot_health(
        node: ManagedNode,
        resource: ResourceRef,
        *,
        generation: int,
        health_state: str,
        probe_status: str,
        probe_evidence: dict[str, bool | None],
    ) -> str:
        from .probes import record_node_health_probe

        return record_node_health_probe(
            node,
            external_id=resource.resource_id,
            generation=generation,
            health_state=health_state,
            probe_status=probe_status,
            probe_evidence=probe_evidence,
        )

    @staticmethod
    def _refresh_subscriptions_after_reboot(node_id: UUID) -> dict[str, int]:
        from apps.subscriptions.publishing import Publisher

        try:
            # 末台服务器等待国内复验时允许暂时没有入口，开机任务须先结束。
            node = ManagedNode.objects.only("bt_probe_state").get(pk=node_id)
            if node.bt_republish_pending:
                return Publisher.refresh_node_address(node_id, allow_empty=True)
            return Publisher.refresh_node_address(node_id)
        except Exception:
            return {"published": 0, "failed": 1}

    def create(self, node_id: UUID, *, operation_id: UUID) -> None:
        self._create_or_reconcile(node_id, operation_id, reconcile_only=False)

    def reconcile(self, node_id: UUID, *, operation_id: UUID) -> None:
        self._create_or_reconcile(node_id, operation_id, reconcile_only=True)

    @transaction.atomic
    def _check_creation(
        self, node, operation, claim, *, resolved_plan=None, plan_error="",
    ):
        from .creation import creation_blocker

        reason = creation_blocker(node, operation, claim) or plan_error
        if reason:
            release_quota(node.pk, cloud_absence_confirmed=True)
            self._record_step(
                operation, name="cloud.create.lookup", status="CANCELLED",
                evidence={"error_code": reason},
            )
            self._finish(claim, status="CANCELLED", error_code=reason)
            return False
        if resolved_plan is not None:
            evidence = {}
            if resolved_plan != node.plan_id:
                # 保留原任务的模板和幂等摘要，节点及写入意图记录实际套餐。
                evidence = {"template_plan_id": node.plan_id, "resolved_plan_id": resolved_plan}
                node.plan_id = resolved_plan
                node.save(update_fields=["plan_id", "updated_at"])
            # 先提交写入意图。即使进程在请求返回前退出，重试也只能对账。
            operation.current_step = "cloud.create.intent"
            operation.save(update_fields=["current_step"])
            self._record_step(
                operation, name=operation.current_step, status="STARTED", evidence=evidence,
            )
        return True

    def _create_or_reconcile(self, node_id, operation_id, *, reconcile_only):
        from .creation import untouched_reservation

        node = ManagedNode.objects.select_related(
            "cloud_account", "cloud_credential_version"
        ).get(pk=node_id)
        with transaction.atomic():
            operation = Operation.objects.select_for_update().get(pk=operation_id)
            # 重复投递不能代替操作中心的显式重试，也不能抢走同一进程持有的租约。
            allowed = {"PENDING", "RETRY_PENDING"}
            if reconcile_only:
                allowed.add("NEEDS_RECONCILIATION")
            if operation.status not in allowed:
                return
            self._ensure_scope(node, operation)
            first = (
                operation.status == "PENDING"
                and operation.lease_fence == 0
                and not operation.steps.exists()
            )
            # 旧任务一旦领取就可能已经提交过创建。只有新版写前检查可证明未提交。
            safe_retry = operation.steps.filter(
                name="cloud.create.lookup", status="STARTED"
            ).exists() and not operation.steps.exclude(name="cloud.create.lookup").exists()
            may_create = (
                not reconcile_only
                and (first or safe_retry)
                and untouched_reservation(node, operation)
            )
            claim = claim_operation(
                operation_id, worker_id=self.worker_id,
                lease_seconds=LIFECYCLE_OPERATION_LEASE_SECONDS,
            )
            stage = "cloud.create.lookup" if may_create else "cloud.reconcile"
            operation.current_step = stage
            operation.can_cancel = False
            operation.save(update_fields=["current_step", "can_cancel"])
            self._record_step(operation, name=stage, status="STARTED")

        request = self._request(node, operation)
        key = str(operation.idempotency_key)
        try:
            if may_create and not self._check_creation(node, operation, claim):
                return
            reader = self.reader_factory(node)
            matches = reader.find_instance_by_request(request, key)
            if matches:
                # 查到实例后即进入对账阶段，即使归属核对失败也不能再次创建。
                stage = "cloud.reconcile"
            elif may_create:
                if (
                    node.cloud_account.provider == "aws_lightsail"
                    and operation.params.get("automation") is not None
                ):
                    from .regional_plans import resolve_automatic_plan

                    try:
                        plan_id = resolve_automatic_plan(node, reader)
                    except Exception as exc:
                        # 已确认无匹配实例，且尚未记录写入意图。复核认领后才能释放预留。
                        reason = "BUNDLE_CATALOG_UNAVAILABLE"
                        if isinstance(exc, DomainError) and exc.code.startswith("BUNDLE_"):
                            reason = exc.code
                        self._check_creation(node, operation, claim, plan_error=reason)
                        return
                    request = replace(request, plan_id=plan_id)
                provider = self.provider_for(node, DatabaseWriteAuthorizer(claim))
                if not self._check_creation(node, operation, claim, resolved_plan=request.plan_id):
                    return
                stage = "cloud.create.intent"
                permit = self._permit(node, operation, claim, "create", resource_id=None)
                mutation = provider.create_instance(request, permit=permit)
                if mutation.outcome == "unknown":
                    raise DomainError("CLOUD_WRITE_OUTCOME_UNKNOWN", "创建结果需要核对")
                with transaction.atomic():
                    Operation.objects.select_for_update().get(pk=operation_id)
                    assert_current(claim)
                    self._record_step(
                        operation,
                        name="cloud.create",
                        status=mutation.outcome.upper(),
                        external_request_id=mutation.request_id or "",
                    )
                    stage = "cloud.create.readback"
                    operation.current_step = stage
                    operation.save(update_fields=["current_step"])
                matches = provider.find_instance_by_request(request, key)

            if len(matches) != 1:
                if len(matches) > 1:
                    code = "MULTIPLE_CLOUD_RESOURCES"
                elif stage == "cloud.create.readback":
                    code = "CLOUD_READ_AFTER_WRITE_UNCONFIRMED"
                else:
                    code = "CLOUD_RESOURCE_NOT_UNAMBIGUOUS"
                raise DomainError(code, "未能确认唯一云资源")
            with transaction.atomic():
                Operation.objects.select_for_update().get(pk=operation_id)
                assert_current(claim)
                self._adopt(node, operation, matches[0])
                if operation.current_step != stage:
                    operation.current_step = stage
                    operation.save(update_fields=["current_step"])
                self._record_step(operation, name=stage, status="SUCCEEDED")
                self._finish(
                    claim,
                    status="SUCCEEDED",
                    result={
                        "resource_id": matches[0].ref.resource_id,
                        "adopted": stage != "cloud.create.readback",
                        "reconciled": reconcile_only or not may_create,
                    },
                )
        except Exception as exc:
            # 只持久化稳定的错误代码，避免保存 SDK 的原始异常文本。
            code = exc.code if isinstance(exc, DomainError) else (
                "CLOUD_WRITE_OUTCOME_UNKNOWN" if stage == "cloud.create.intent"
                else "CLOUD_READ_FAILED"
            )
            with transaction.atomic():
                Operation.objects.select_for_update().get(pk=operation_id)
                assert_current(claim)
                operation.current_step = stage
                operation.save(update_fields=["current_step"])
                if stage == "cloud.create.intent":
                    ManagedNode.objects.filter(pk=node.pk).update(
                        provisioning_state="RECONCILIATION",
                        observation_error=code,
                        updated_at=timezone.now(),
                    )
                self._record_step(
                    operation, name=stage, status="FAILED", evidence={"error_code": code}
                )
                self._finish(claim, status="NEEDS_RECONCILIATION", error_code=code)

    def refresh(self, node_id: UUID, *, operation_id: UUID) -> None:
        node = ManagedNode.objects.select_related(
            "cloud_account", "cloud_credential_version"
        ).get(pk=node_id)
        operation = Operation.objects.get(pk=operation_id)
        self._ensure_scope(node, operation)
        claim = claim_operation(operation_id, worker_id=self.worker_id)
        operation = assert_current(claim)
        if not node.external_id or node.desired_state == "DELETED":
            self._finish(claim, status="FAILED", error_code="NODE_NOT_PROVISIONED")
            return

        resource = ResourceRef(
            self._account_ref(node), node.region, node.external_id
        )
        try:
            instance = self.reader_factory(node).get_instance(resource)
        except DomainError as exc:
            if exc.code == "RESOURCE_NOT_FOUND":
                with transaction.atomic():
                    locked = ManagedNode.objects.select_for_update().get(pk=node.pk)
                    if (
                        locked.cloud_account_id != resource.account.id
                        or locked.region != resource.region
                        or locked.external_id != resource.resource_id
                        or locked.desired_state == "DELETED"
                    ):
                        self._finish(
                            claim,
                            status="FAILED",
                            error_code="NODE_TARGET_CHANGED",
                        )
                        return
                    locked.raw_cloud_state = "NOT_FOUND"
                    locked.observation_error = "RESOURCE_NOT_FOUND"
                    locked.observed_at = timezone.now()
                    locked.save(
                        update_fields=[
                            "raw_cloud_state",
                            "observation_error",
                            "observed_at",
                            "updated_at",
                        ]
                    )
                self._record_step(
                    operation,
                    name="cloud.refresh",
                    status="CONFIRMED_ABSENT",
                    evidence={"error_code": "RESOURCE_NOT_FOUND"},
                )
                self._finish(
                    claim,
                    status="SUCCEEDED",
                    result={"cloud_status": "NOT_FOUND"},
                )
                return
            self._mark_observation_error(node, exc.code)
            self._record_step(
                operation,
                name="cloud.refresh",
                status="FAILED",
                evidence={"error_code": exc.code},
            )
            self._finish(claim, status="FAILED", error_code=exc.code)
            return
        except Exception:
            self._mark_observation_error(node, "CLOUD_STATUS_READ_FAILED")
            self._record_step(
                operation,
                name="cloud.refresh",
                status="FAILED",
                evidence={"error_code": "CLOUD_STATUS_READ_FAILED"},
            )
            self._finish(
                claim, status="FAILED", error_code="CLOUD_STATUS_READ_FAILED"
            )
            return

        from .periodic_health import check_service, has_managed_service

        check_health = (
            operation.params.get("check_health") is True
            and str(instance.state).casefold() == "running"
            and has_managed_service(node)
        )
        if check_health:
            claim = renew_claim(claim, lease_seconds=LIFECYCLE_OPERATION_LEASE_SECONDS)
        previous_publication_failures = operation.result.get(
            "subscription_publication_failures", 0
        )
        retry_subscription_publication = (
            isinstance(previous_publication_failures, int)
            and previous_publication_failures > 0
        )
        try:
            observed = self._record_instance_observation(
                node,
                resource,
                instance,
                refresh_subscriptions=retry_subscription_publication,
                defer_subscription_refresh=check_health,
                verify_new_address=check_health,
            )
        except DomainError as exc:
            self._mark_observation_error(node, exc.code)
            self._record_step(
                operation,
                name="cloud.refresh",
                status="FAILED",
                evidence={"error_code": exc.code},
            )
            self._finish(claim, status="FAILED", error_code=exc.code)
            return
        health = check_service(node, claim, self.health_probe, observed) if check_health else {}
        publication_failed = observed["publication_failures"] > 0
        result = {
            "addresses_changed": observed["addresses_changed"],
            "subscriptions_published": observed["published"],
            "subscription_publication_failures": observed["publication_failures"],
            **health,
        }
        self._record_step(
            operation,
            name="cloud.refresh",
            status="PUBLICATION_PARTIAL" if publication_failed else "OBSERVED",
            result=result,
        )
        status, error = "SUCCEEDED", ""
        if publication_failed:
            status = "FAILED" if check_health else "NEEDS_RECONCILIATION"
            error = "SUBSCRIPTION_ADDRESS_REFRESH_PARTIAL"
        elif health.get("health_probe_status") in {"FAILED", "UNAVAILABLE"}:
            # 记录本轮失败，下一周期仍须允许重新检查。
            status = "FAILED"
            error = "NODE_HEALTH_PROBE_" + health["health_probe_status"]
        self._finish(
            claim,
            status=status,
            result={"cloud_status": "PRESENT", **result},
            error_code=error,
        )
        if (
            health.get("health_probe_status") in {"CONFIRMED", "FAILED"}
            or health.get("management_unavailable") is True
        ):
            from .bt_health import queue_bt_checks

            queue_bt_checks(node, operation_id)

    @staticmethod
    def _firewall_safe(snapshot) -> bool:
        for rule in snapshot.rules:
            if rule.protocol in {"all", "udp"}:
                return False
            if rule.port_from is None or rule.port_to is None:
                return False
            if rule.port_from != 22 or rule.port_to != 22:
                return False
        return True

    def quarantine(self, node_id: UUID, *, operation_id: UUID) -> IsolationResult:
        node = ManagedNode.objects.select_related(
            "cloud_account", "cloud_credential_version"
        ).get(pk=node_id)
        operation = Operation.objects.get(pk=operation_id)
        self._ensure_scope(node, operation)
        if node.desired_state == "DELETED":
            from .quarantine_recovery import cancel_deleted_quarantine

            if cancel_deleted_quarantine(operation_id, delivery=True):
                return IsolationResult(False, {"error_code": "QUARANTINE_TARGET_DELETED"})
            raise DomainError("NODE_DELETED", "目标节点已删除，不能继续隔离", status_code=409)
        if not node.external_id:
            raise DomainError("NODE_NOT_PROVISIONED", "节点尚无云实例", status_code=409)
        claim = claim_operation(operation_id, worker_id=self.worker_id)
        operation = assert_current(claim)
        try:
            result = self._check_isolation(node, operation, claim)
        except Exception:
            # 读回或探测异常时只记录未确认，不重发变更，也不保存原始异常。
            result = IsolationResult(False, {"error_code": "ISOLATION_EXECUTION_FAILED"})
        confirmed, evidence = result.confirmed, result.evidence
        with transaction.atomic():
            # 先校验当前租约，避免旧执行者覆盖接管后的任务和节点状态。
            self._finish(
                claim,
                status="SUCCEEDED" if confirmed else "PARTIALLY_SUCCEEDED",
                result={"isolation_confirmed": confirmed, "evidence": evidence},
                error_code="" if confirmed else "ISOLATION_UNCONFIRMED",
            )
            # 云端调用期间目标可能已被删除，保留删除时的节点记录。
            ManagedNode.objects.filter(pk=node.pk).exclude(desired_state="DELETED").update(
                security_state="QUARANTINED" if confirmed else "ISOLATION_UNCONFIRMED",
                updated_at=timezone.now(),
            )
            self._record_step(
                operation,
                name="security.quarantine",
                status="SUCCEEDED" if confirmed else "UNCONFIRMED",
                evidence=evidence,
                external_request_id=evidence.get("firewall_request_id") or "",
            )
        return result

    def _check_isolation(
        self, node: ManagedNode, operation: Operation, claim: Claim
    ) -> IsolationResult:
        provider = self.provider_for(node, DatabaseWriteAuthorizer(claim))
        resource = ResourceRef(self._account_ref(node), node.region, node.external_id)
        permit = self._permit(
            node, operation, claim, "firewall", resource_id=node.external_id
        )
        ssh_source = str(operation.params.get("ssh_source") or "")
        rules = (
            (
                FirewallRule("tcp", 22, 22, ssh_source, "cidr", 6 if ":" in ssh_source else 4),
            )
            if ssh_source
            else ()
        )
        mutation = provider.configure_firewall(resource, rules, permit=permit)
        snapshot = provider.get_firewall(resource)
        firewall_safe = mutation.outcome != "unknown" and self._firewall_safe(snapshot)
        probe = dict(self.isolation_probe(node) or {})
        confirmed = bool(
            firewall_safe
            and probe.get("fresh_connections_blocked") is True
            and probe.get("existing_sessions_closed") is True
            and probe.get("positive_control") is True
        )
        evidence = {
            "firewall_request_id": mutation.request_id,
            "firewall_read_request_id": snapshot.request_id,
            "firewall_safe": firewall_safe,
            "data_plane": probe,
        }
        return IsolationResult(confirmed, evidence)

    def _delete_instance(
        self,
        node: ManagedNode,
        operation: Operation,
        claim: Claim,
        provider,
        resource: ResourceRef,
        permit: MutationPermit,
    ) -> None:
        preview = operation.preview
        if (
            preview is None
            or preview.kind != "node.delete"
            or preview.target_id != node.pk
            or preview.consumed_at is None
            or operation.params.get("confirmation") != preview.required_phrase
        ):
            self._record_step(
                operation,
                name="cloud.delete.preflight",
                status="REJECTED",
                evidence={"reason": "PREVIEW_REQUIRED"},
            )
            self._finish(claim, status="FAILED", error_code="PREVIEW_REQUIRED")
            return

        current_snapshot = _node_delete_snapshot(node)
        if (
            operation.params.get("account_id") != str(node.cloud_account_id)
            or preview.snapshot != current_snapshot
        ):
            self._record_step(
                operation,
                name="cloud.delete.preflight",
                status="STALE",
                evidence={"reason": "PREVIEW_STALE"},
            )
            self._finish(claim, status="FAILED", error_code="PREVIEW_STALE")
            return

        automation = operation.params.get("automation")
        if automation is not None:
            policy_version = (
                automation.get("policy_version") if isinstance(automation, dict) else None
            )
            if (
                not isinstance(automation, dict)
                or automation.get("kind") != "pool_sync"
                or isinstance(policy_version, bool)
                or not isinstance(policy_version, int)
                or policy_version < 1
            ):
                error_code = "AUTOMATED_DELETE_POLICY_INVALID"
            else:
                try:
                    from .automation import validate_automated_delete

                    validate_automated_delete(operation, node, policy_version)
                except DomainError as exc:
                    error_code = exc.code
                except Exception:
                    error_code = "AUTOMATED_DELETE_VALIDATION_FAILED"
                else:
                    error_code = ""
            if error_code:
                self._record_step(
                    operation,
                    name="cloud.delete.automation_preflight",
                    status="REJECTED",
                    evidence={"error_code": error_code},
                )
                self._finish(claim, status="FAILED", error_code=error_code)
                return

        mutation = None
        mutation_error = None
        try:
            mutation = provider.delete_instance(resource, permit=permit)
        except DomainError as exc:
            mutation_error = exc
        except Exception:
            mutation_error = DomainError(
                "CLOUD_WRITE_OUTCOME_UNKNOWN", "云删除写入结果未知，需要对账"
            )

        self._record_step(
            operation,
            name="cloud.delete",
            status=(mutation.outcome.upper() if mutation else "UNKNOWN"),
            external_request_id=mutation.request_id or "" if mutation else "",
            evidence={"error_code": mutation_error.code} if mutation_error else {},
        )

        observed = None
        absence_confirmed = False
        read_error_code = ""
        try:
            observed = provider.get_instance(resource)
        except DomainError as exc:
            if exc.code == "RESOURCE_NOT_FOUND":
                absence_confirmed = True
            else:
                read_error_code = exc.code
        except Exception:
            read_error_code = "CLOUD_READ_AFTER_WRITE_FAILED"

        if observed is None and not absence_confirmed and not read_error_code:
            read_error_code = "CLOUD_READ_AFTER_WRITE_UNCONFIRMED"

        if observed is not None and observed.ref != resource:
            read_error_code = "CLOUD_DELETE_TARGET_MISMATCH"

        if read_error_code:
            self._record_step(
                operation,
                name="cloud.delete.read_after_write",
                status="UNCONFIRMED",
                evidence={"error_code": read_error_code},
            )
            self._finish(
                claim,
                status="NEEDS_RECONCILIATION",
                error_code="CLOUD_DELETE_READ_AFTER_WRITE_UNCONFIRMED",
                error_details={"read_error_code": read_error_code},
            )
            return

        if observed is not None:
            self._record_step(
                operation,
                name="cloud.delete.read_after_write",
                status="RESOURCE_PRESENT",
                evidence={"resource_id": resource.resource_id},
            )
            if mutation_error and mutation_error.code != "CLOUD_WRITE_OUTCOME_UNKNOWN":
                self._finish(
                    claim,
                    status="FAILED",
                    error_code=mutation_error.code,
                    error_details=mutation_error.details,
                )
                raise mutation_error
            self._finish(
                claim,
                status="NEEDS_RECONCILIATION",
                error_code="CLOUD_DELETE_READ_AFTER_WRITE_UNCONFIRMED",
                error_details={"resource_present": True},
            )
            return

        with transaction.atomic():
            locked_node = ManagedNode.objects.select_for_update().get(pk=node.pk)
            if _node_delete_snapshot(locked_node) != preview.snapshot:
                self._record_step(
                    operation,
                    name="cloud.delete.read_after_write",
                    status="DATABASE_TARGET_CHANGED",
                    evidence={"resource_absent": True},
                )
                self._finish(
                    claim,
                    status="NEEDS_RECONCILIATION",
                    error_code="PREVIEW_STALE",
                )
                return
            from apps.subscriptions.publishing import Publisher

            publication_batch = Publisher.invalidate_node(locked_node.pk)
            release_quota(locked_node.pk, cloud_absence_confirmed=True)
            node_resource = (
                NodeResource.objects.select_for_update()
                .filter(
                    node=locked_node,
                    kind="instance",
                    external_id=locked_node.external_id,
                )
                .first()
            )
            if node_resource is not None:
                node_resource.cost_status = "RELEASED"
                node_resource.released_at = node_resource.released_at or timezone.now()
                node_resource.save(update_fields=["cost_status", "released_at"])

        self._record_step(
            operation,
            name="subscriptions.invalidate_deleted_node",
            status=publication_batch.status,
            evidence={
                "publication_batch_id": str(publication_batch.pk),
                "affected_subscriptions": len(publication_batch.subscription_ids),
                "published": publication_batch.result.get("published", 0),
                "skipped": publication_batch.result.get("skipped", 0),
                "failed": len(publication_batch.result.get("failures", [])),
            },
        )
        self._record_step(
            operation,
            name="cloud.delete.read_after_write",
            status="CONFIRMED_ABSENT",
            evidence={"resource_id": resource.resource_id},
        )
        publication_failures = len(publication_batch.result.get("failures", []))
        self._finish(
            claim,
            status="PARTIALLY_SUCCEEDED" if publication_failures else "SUCCEEDED",
            result={
                "resource_id": resource.resource_id,
                "cloud_absence_confirmed": True,
                "quota_released": True,
                "publication_batch_id": str(publication_batch.pk),
                "publication_batch_status": publication_batch.status,
                "subscriptions_published": publication_batch.result.get("published", 0),
                "subscriptions_skipped": publication_batch.result.get("skipped", 0),
                "subscription_publication_failures": publication_failures,
                "provider_request_id": mutation.request_id if mutation else None,
            },
        )

    def dispatch(self, kind: str, node_id: UUID, *, operation_id: UUID) -> None:
        if kind == "create":
            return self.create(node_id, operation_id=operation_id)
        if kind == "refresh":
            return self.refresh(node_id, operation_id=operation_id)
        if kind == "quarantine":
            self.quarantine(node_id, operation_id=operation_id)
            return None
        if kind == "reconcile":
            return self.reconcile(node_id, operation_id=operation_id)
        if kind not in {"start", "stop", "reboot", "delete", "rotate_ip", "reinstall"}:
            raise DomainError("OPERATION_KIND_UNSUPPORTED", "不支持的节点操作", status_code=400)

        node = ManagedNode.objects.select_related(
            "cloud_account", "cloud_credential_version"
        ).get(pk=node_id)
        operation = Operation.objects.get(pk=operation_id)
        self._ensure_scope(node, operation)
        if kind in {"start", "reboot", "reinstall"}:
            from apps.subscriptions.security_barrier import (
                PublishingBlocked,
                SecurityBarrier,
            )

            try:
                SecurityBarrier.assert_open(purpose="reopen_node")
            except PublishingBlocked as exc:
                raise DomainError(
                    "RESTORE_REQUIRED", "需先完成恢复安全核验", status_code=409
                ) from exc
            if node.security_state in UNSAFE_SECURITY_STATES:
                raise DomainError(
                    "RESTORE_REQUIRED", "需先完成撤销状态核验", status_code=409
                )
        if kind == "reinstall":
            raise DomainError(
                "REINSTALL_CONFIRMATION_REQUIRED", "重装必须使用独立破坏性确认流程", status_code=409
            )
        if kind == "rotate_ip":
            raise DomainError(
                "CAPABILITY_UNSUPPORTED", "当前节点不支持安全的原地换 IP", status_code=409
            )
        if not node.external_id or node.desired_state == "DELETED":
            claim = claim_operation(operation_id, worker_id=self.worker_id)
            return self._finish(
                claim,
                status="FAILED",
                error_code="NODE_NOT_PROVISIONED",
                error_details={"resource_unavailable": True},
            )

        tracks_provider_operation = (
            kind in {"start", "stop", "reboot"}
            and node.cloud_account.provider == "aws_lightsail"
        )
        claim = claim_operation(
            operation_id,
            worker_id=self.worker_id,
            lease_seconds=LIFECYCLE_OPERATION_LEASE_SECONDS
            if tracks_provider_operation
            else 60,
        )
        operation = assert_current(claim)
        automation = operation.params.get("automation")
        restart_kind = automation.get("kind") if isinstance(automation, dict) else None
        automated_restart = restart_kind in ("daily_restart", "google_recovery")
        automated_start = automated_restart and kind == "start"
        google_recovery_start = automated_start and restart_kind == "google_recovery"
        from .periodic_health import has_managed_service

        requires_health_check = kind == "reboot" or automated_start or (
            kind == "start" and has_managed_service(node)
        )

        from .automation import dynamic_ipv4_addresses, validate_automated_restart

        previous_ipv4 = dynamic_ipv4_addresses(node)
        if kind in {"start", "stop", "reboot"} and automation is not None:
            policy_version = (
                automation.get("policy_version") if isinstance(automation, dict) else None
            )
            if (
                not isinstance(automation, dict)
                or not automated_restart
                or isinstance(policy_version, bool)
                or not isinstance(policy_version, int)
                or policy_version < 1
                or (restart_kind == "daily_restart" and (
                    not isinstance(automation.get("local_date"), str)
                    or not automation.get("local_date")
                ))
            ):
                error_code = "AUTOMATED_RESTART_POLICY_INVALID"
            else:
                try:
                    previous_ipv4 = validate_automated_restart(operation, node, policy_version)
                except DomainError as exc:
                    error_code = exc.code
                except Exception:
                    error_code = "AUTOMATED_RESTART_VALIDATION_FAILED"
                else:
                    error_code = ""
            if error_code:
                self._record_step(
                    operation,
                    name=f"cloud.{kind}.automation_preflight",
                    status="REJECTED",
                    evidence={"error_code": error_code},
                )
                self._finish(claim, status="FAILED", error_code=error_code)
                return None
            if kind == "stop" and not operation.steps.filter(name="cloud.stop").exists():
                if restart_kind == "google_recovery" and automation.get("trigger") == "bt":
                    from .bt_recovery import firewall_ready

                    if not firewall_ready(node):
                        self._finish(claim, status="FAILED", error_code="BT_FIREWALL_UNCONFIRMED")
                        return None
                self._record_step(
                    operation,
                    name="cloud.stop.automation_preflight",
                    status="CONFIRMED",
                    evidence={
                        "external_id": node.external_id,
                        "previous_ipv4": list(previous_ipv4),
                    },
                )
        # 故障停机前保留已撤下的异常证据，供发出云写入前再次核验。
        if requires_health_check or restart_kind == "daily_restart":
            with transaction.atomic():
                locked_node = ManagedNode.objects.select_for_update().get(pk=node.pk)
                if (
                    locked_node.external_id == node.external_id
                    and locked_node.desired_state == "PRESENT"
                ):
                    locked_node.health_state = "UNKNOWN"
                    locked_node.save(update_fields=["health_state", "updated_at"])
                    NodeConfigRevision.objects.filter(
                        node=locked_node, generation=locked_node.applied_generation
                    ).update(probe_result={})
        provider = self.provider_for(node, DatabaseWriteAuthorizer(claim))
        resource = ResourceRef(self._account_ref(node), node.region, node.external_id)
        permit = self._permit(node, operation, claim, kind, resource_id=node.external_id)
        if kind == "delete":
            self._delete_instance(node, operation, claim, provider, resource, permit)
            return None
        method = getattr(provider, f"{kind}_instance")
        previous_write_step = (
            operation.steps.filter(name=f"cloud.{kind}").order_by("-attempt").first()
        )
        previous_readback_step = (
            operation.steps.filter(name=f"cloud.{kind}.read_after_write")
            .order_by("-attempt")
            .first()
        )
        previous_evidence = previous_readback_step.evidence if previous_readback_step else {}
        retrying_provider_action = tracks_provider_operation and previous_write_step is not None
        force_subscription_refresh = bool(
            previous_evidence.get("subscription_publication_failures", 0)
        )
        mutation = None
        write_error = None
        current_write_step = previous_write_step
        if tracks_provider_operation and not retrying_provider_action:
            list_operation_ids = getattr(provider, "list_operation_ids", None)
            if not callable(list_operation_ids):
                self._finish(
                    claim,
                    status="FAILED",
                    error_code="CLOUD_OPERATION_SNAPSHOT_UNSUPPORTED",
                )
                return None
            try:
                operation_ids_before_write = list(list_operation_ids(resource, action=kind))
            except DomainError as exc:
                self._record_step(
                    operation,
                    name=f"cloud.{kind}",
                    status="SNAPSHOT_FAILED",
                    evidence={"error_code": exc.code},
                )
                self._finish(claim, status="FAILED", error_code=exc.code)
                return None
            except Exception:
                self._record_step(
                    operation,
                    name=f"cloud.{kind}",
                    status="SNAPSHOT_FAILED",
                    evidence={"error_code": "CLOUD_OPERATION_SNAPSHOT_FAILED"},
                )
                self._finish(
                    claim,
                    status="FAILED",
                    error_code="CLOUD_OPERATION_SNAPSHOT_FAILED",
                )
                return None

            current_write_step = self._record_step(
                operation,
                name=f"cloud.{kind}",
                status="WRITE_INTENT",
                evidence={"provider_operation_ids_before_write": operation_ids_before_write},
                finished=False,
            )
            try:
                mutation = method(resource, permit=permit)
            except DomainError as exc:
                write_error = exc
            except Exception:
                write_error = DomainError(
                    "CLOUD_WRITE_OUTCOME_UNKNOWN", "云操作结果未知，需要对账", status_code=502
                )

            write_evidence = dict(current_write_step.evidence)
            if write_error:
                write_evidence["error_code"] = write_error.code
            if mutation and mutation.operation_id:
                write_evidence["provider_operation_id"] = mutation.operation_id
            OperationStep.objects.filter(pk=current_write_step.pk).update(
                status=mutation.outcome.upper() if mutation else "UNKNOWN",
                external_request_id=mutation.request_id or "" if mutation else "",
                evidence=write_evidence,
                finished_at=timezone.now(),
            )
            current_write_step.refresh_from_db()
        elif not tracks_provider_operation:
            write_started_at = timezone.now()
            try:
                mutation = method(resource, permit=permit)
            except DomainError as exc:
                write_error = exc
            except Exception:
                write_error = DomainError(
                    "CLOUD_WRITE_OUTCOME_UNKNOWN", "云操作结果未知，需要对账", status_code=502
                )
            current_write_step = self._record_step(
                operation,
                name=f"cloud.{kind}",
                status=mutation.outcome.upper() if mutation else "UNKNOWN",
                started_at=write_started_at,
                external_request_id=mutation.request_id or "" if mutation else "",
                evidence={"error_code": write_error.code} if write_error else {},
            )

        provider_operation_id = (
            mutation.operation_id
            if mutation and mutation.operation_id
            else (
                current_write_step.evidence.get("provider_operation_id")
                if current_write_step
                else None
            )
        )
        provider_operation_status = "NOT_REQUIRED"
        provider_operation_error = ""
        unattributed_operation_candidate_found = False
        if tracks_provider_operation:
            if not provider_operation_id:
                list_operation_ids = getattr(provider, "list_operation_ids", None)
                before_operation_ids = (
                    current_write_step.evidence.get("provider_operation_ids_before_write")
                    if current_write_step
                    else None
                )
                if (
                    callable(list_operation_ids)
                    and current_write_step
                    and isinstance(before_operation_ids, list)
                ):
                    try:
                        current_operation_ids = set(
                            list_operation_ids(resource, action=kind)
                        )
                        candidate_count = len(
                            current_operation_ids - set(before_operation_ids)
                        )
                        unattributed_operation_candidate_found = candidate_count > 0
                        if candidate_count > 1:
                            provider_operation_error = "CLOUD_OPERATION_LOOKUP_AMBIGUOUS"
                        elif candidate_count == 1:
                            provider_operation_error = "CLOUD_OPERATION_ID_UNOWNED"
                    except DomainError as exc:
                        provider_operation_error = exc.code
                    except Exception:
                        provider_operation_error = "CLOUD_OPERATION_LOOKUP_FAILED"
                elif current_write_step:
                    provider_operation_error = "CLOUD_OPERATION_SNAPSHOT_MISSING"
            if provider_operation_id:
                provider_operation_status, provider_operation_error = (
                    self._wait_for_provider_operation(
                        provider,
                        provider_operation_id,
                        resource,
                        kind,
                        renew_claim_callback=lambda: renew_claim(
                            claim, lease_seconds=LIFECYCLE_OPERATION_LEASE_SECONDS
                        ),
                    )
                )
            else:
                provider_operation_status = "UNCONFIRMED"
                if not provider_operation_error:
                    provider_operation_error = "CLOUD_OPERATION_ID_MISSING"

            if provider_operation_status != "SUCCEEDED":
                error_code = (
                    write_error.code
                    if write_error and write_error.code != "CLOUD_WRITE_OUTCOME_UNKNOWN"
                    else provider_operation_error or "CLOUD_OPERATION_PENDING"
                )
                self._mark_observation_error(node, error_code)
                self._record_step(
                    operation,
                    name=f"cloud.{kind}.read_after_write",
                    status=(
                        "FAILED"
                        if provider_operation_status == "FAILED"
                        else "OPERATION_UNCONFIRMED"
                    ),
                    evidence={
                        "error_code": error_code,
                        "provider_operation_status": provider_operation_status,
                        **(
                            {"provider_operation_error": provider_operation_error}
                            if provider_operation_error
                            else {}
                        ),
                        **(
                            {"provider_operation_id": provider_operation_id}
                            if provider_operation_id
                            else {}
                        ),
                        **(
                            {"unattributed_operation_candidate_found": True}
                            if unattributed_operation_candidate_found
                            else {}
                        ),
                    },
                )
                self._finish(
                    claim,
                    status=(
                        "FAILED"
                        if provider_operation_status == "FAILED"
                        or (write_error and write_error.code != "CLOUD_WRITE_OUTCOME_UNKNOWN")
                        else "NEEDS_RECONCILIATION"
                    ),
                    error_code=error_code,
                    error_details=write_error.details if write_error else {},
                )
                return None

        instance = None
        read_error_code = ""
        expected_state = {"start": "running", "reboot": "running", "stop": "stopped"}.get(
            kind
        )
        if tracks_provider_operation:
            require_ipv4_change = (
                kind == "start"
                and bool(previous_ipv4)
                and (
                    str(node.raw_cloud_state).casefold() == "stopped"
                    or automated_start
                )
            )
            instance, read_error_code = self._wait_for_instance_readback(
                provider,
                resource,
                expected_state=expected_state,
                previous_ipv4=previous_ipv4,
                require_ipv4_change=require_ipv4_change,
                renew_claim_callback=lambda: renew_claim(
                    claim, lease_seconds=LIFECYCLE_OPERATION_LEASE_SECONDS
                ),
            )
        else:
            try:
                instance = provider.get_instance(resource)
            except DomainError as exc:
                read_error_code = exc.code
            except Exception:
                read_error_code = "CLOUD_READ_AFTER_WRITE_FAILED"
        if instance is None and not read_error_code:
            read_error_code = "CLOUD_READ_AFTER_WRITE_EMPTY"

        if read_error_code:
            error_code = (
                read_error_code
                if read_error_code in {
                    "CLOUD_ADDRESS_PROPAGATION_PENDING",
                    "CLOUD_STATE_UNEXPECTED",
                    "CLOUD_IPV4_READBACK_UNAVAILABLE",
                }
                else "CLOUD_READ_AFTER_WRITE_UNCONFIRMED"
            )
            self._mark_observation_error(node, error_code)
            self._record_step(
                operation,
                name=f"cloud.{kind}.read_after_write",
                status=(
                    "OPERATION_UNCONFIRMED"
                    if tracks_provider_operation
                    else "UNCONFIRMED"
                ),
                evidence={
                    "error_code": error_code,
                    "provider_operation_status": provider_operation_status,
                    **(
                        {"provider_operation_id": provider_operation_id}
                        if provider_operation_id
                        else {}
                    ),
                    **(
                        {"provider_operation_error": provider_operation_error}
                        if provider_operation_error
                        else {}
                    ),
                },
            )
            self._finish(
                claim,
                status="NEEDS_RECONCILIATION",
                error_code=error_code,
                error_details={"provider_read_error": read_error_code},
            )
            return None

        if tracks_provider_operation:
            claim = renew_claim(claim, lease_seconds=LIFECYCLE_OPERATION_LEASE_SECONDS)
        try:
            observation = self._record_instance_observation(
                node,
                resource,
                instance,
                refresh_subscriptions=force_subscription_refresh,
                defer_subscription_refresh=requires_health_check or automated_restart,
                preserve_dynamic_ipv4_if_missing=kind == "stop",
                already_withdrawn=kind == "stop" and restart_kind == "google_recovery",
            )
        except DomainError as exc:
            error_code = (
                "CLOUD_READ_AFTER_WRITE_TARGET_MISMATCH"
                if exc.code in {"RESOURCE_OWNERSHIP_MISMATCH", "NODE_TARGET_CHANGED"}
                else "CLOUD_READ_AFTER_WRITE_UNCONFIRMED"
            )
            self._mark_observation_error(node, exc.code)
            self._record_step(
                operation,
                name=f"cloud.{kind}.read_after_write",
                status="TARGET_MISMATCH",
                evidence={
                    "error_code": error_code,
                    "provider_operation_status": provider_operation_status,
                },
            )
            self._finish(
                claim,
                status="NEEDS_RECONCILIATION",
                error_code=error_code,
                error_details={"observation_error": exc.code},
            )
            return None
        except Exception:
            error_code = "CLOUD_OBSERVATION_WRITE_FAILED"
            self._mark_observation_error(node, error_code)
            self._record_step(
                operation,
                name=f"cloud.{kind}.read_after_write",
                status="UNCONFIRMED",
                evidence={
                    "error_code": error_code,
                    "provider_operation_status": provider_operation_status,
                },
            )
            self._finish(
                claim,
                status="NEEDS_RECONCILIATION",
                error_code=error_code,
            )
            return None

        expected_state = {"start": "running", "reboot": "running", "stop": "stopped"}.get(
            kind
        )
        state_matches = str(instance.state).casefold() == expected_state
        health_probe_status = "NOT_REQUIRED"
        health_state = ""
        health_probe_evidence = {}
        health_error_code = ""
        node_reconciliation = {"scheduled": 0, "operation_ids": []}
        publication = {
            "published": observation["published"],
            "failed": observation["publication_failures"],
        }
        google_result = {}
        if requires_health_check:
            from .periodic_health import check_service, has_managed_service

            if state_matches and (
                google_recovery_start
                or (settings.XRAY_GOOGLE_CHECK_ENABLED and has_managed_service(node))
            ):

                # 复用节点内部和外部检查。开机后的第一次 IPv4 成功之前不允许发布。
                checked = check_service(
                    node, claim, self.health_probe, observation, recovering=True,
                )
                health_probe_status = checked["health_probe_status"]
                health_state = checked.get("health_state", "UNKNOWN")
                health_probe_evidence = checked.get("health_probe", {})
                google_result = {"google_checks": checked.get("google_checks", [])}
                if health_probe_status != "CONFIRMED":
                    health_error_code = "NODE_HEALTH_PROBE_FAILED"
            else:
                if state_matches:
                    (
                        health_probe_status,
                        health_state,
                        health_probe_evidence,
                        health_generation,
                    ) = self._probe_reboot_health(node)
                else:
                    health_probe_status = "SKIPPED_CLOUD_STATE_UNCONFIRMED"
                    health_state = "UNKNOWN"
                    health_generation = node.applied_generation
                    health_probe_evidence = {
                        "accepted": None,
                        "positive_control": None,
                        "fresh_connection": None,
                    }
                health_error_code = self._record_reboot_health(
                    node,
                    resource,
                    generation=health_generation,
                    health_state=health_state,
                    probe_status=(
                        "UNAVAILABLE"
                        if health_probe_status in {"UNAVAILABLE", "SKIPPED_CLOUD_STATE_UNCONFIRMED"}
                        else health_probe_status
                    ),
                    probe_evidence=health_probe_evidence,
                )
            if not state_matches:
                health_error_code = "CLOUD_STATE_UNEXPECTED"

            if not health_error_code and health_state == "HEALTHY":
                try:
                    from apps.subscriptions.access import (
                        reconcile_node_for_active_subscriptions,
                    )

                    node_reconciliation = reconcile_node_for_active_subscriptions(node.pk)
                except Exception:
                    health_error_code = "NODE_SUBSCRIPTION_RECONCILIATION_FAILED"

            # 健康恢复时即使地址没变，也要补回上次探测失败后退出订阅的节点。
            publication = self._refresh_subscriptions_after_reboot(node.pk)

        operation_confirmed = (
            not tracks_provider_operation or provider_operation_status == "SUCCEEDED"
        )
        self._record_step(
            operation,
            name=f"cloud.{kind}.read_after_write",
            status=(
                "CONFIRMED"
                if state_matches and operation_confirmed
                else "OPERATION_UNCONFIRMED"
                if not operation_confirmed
                else "STATE_UNCONFIRMED"
            ),
            evidence={
                "state": str(instance.state),
                "provider_operation_status": provider_operation_status,
                **(
                    {"provider_operation_error": provider_operation_error}
                    if provider_operation_error
                    else {}
                ),
                **(
                    {"provider_operation_id": provider_operation_id}
                    if provider_operation_id
                    else {}
                ),
                **(
                    {"address_stabilized": True}
                    if tracks_provider_operation
                    else {}
                ),
                "addresses_changed": observation["addresses_changed"],
                "subscriptions_published": publication["published"],
                "subscription_publication_failures": publication["failed"],
                **(
                    {
                        "health_probe_status": health_probe_status,
                        "health_state": health_state,
                        "health_probe": health_probe_evidence,
                        **google_result,
                        "node_reconciliation": node_reconciliation,
                    }
                    if requires_health_check
                    else {}
                ),
            },
        )

        if write_error and write_error.code != "CLOUD_WRITE_OUTCOME_UNKNOWN":
            status = (
                "FAILED"
            )
            error_code = write_error.code
        elif tracks_provider_operation and provider_operation_status != "SUCCEEDED":
            status = "NEEDS_RECONCILIATION"
            error_code = provider_operation_error or "CLOUD_OPERATION_PENDING"
        elif retrying_provider_action or (
            tracks_provider_operation
            and write_error
            and write_error.code == "CLOUD_WRITE_OUTCOME_UNKNOWN"
        ):
            status = "SUCCEEDED" if state_matches else "NEEDS_RECONCILIATION"
            error_code = "" if state_matches else "CLOUD_STATE_UNEXPECTED"
            if publication["failed"]:
                status = "NEEDS_RECONCILIATION"
                error_code = "SUBSCRIPTION_ADDRESS_REFRESH_PARTIAL"
        elif write_error:
            status = "NEEDS_RECONCILIATION"
            error_code = write_error.code
        elif mutation is None or mutation.outcome == "unknown":
            status = "NEEDS_RECONCILIATION"
            error_code = "CLOUD_WRITE_OUTCOME_UNKNOWN"
        elif not state_matches:
            status = "NEEDS_RECONCILIATION"
            error_code = "CLOUD_STATE_UNEXPECTED"
        elif publication["failed"]:
            status = "NEEDS_RECONCILIATION"
            error_code = "SUBSCRIPTION_ADDRESS_REFRESH_PARTIAL"
        else:
            status = "SUCCEEDED"
            error_code = ""

        if requires_health_check and health_error_code and status != "FAILED":
            status = "NEEDS_RECONCILIATION"
            error_code = health_error_code
        if (
            google_recovery_start and operation_confirmed and state_matches
            and health_probe_status == "CONFIRMED"
            and error_code == "SUBSCRIPTION_ADDRESS_REFRESH_PARTIAL"
        ):
            # 云端和连通性已经确认，释放任务，让下一轮状态同步补发缺失的入口。
            status = "PARTIALLY_SUCCEEDED"

        self._finish(
            claim,
            status=status,
            result={
                "provider_request_id": (
                    mutation.request_id
                    if mutation
                    else previous_write_step.external_request_id
                    if retrying_provider_action
                    else None
                ),
                "outcome": (
                    mutation.outcome
                    if mutation
                    else "reconciled"
                    if retrying_provider_action
                    or (write_error and write_error.code == "CLOUD_WRITE_OUTCOME_UNKNOWN")
                    else "unknown"
                ),
                "reconciled": retrying_provider_action
                or (write_error and write_error.code == "CLOUD_WRITE_OUTCOME_UNKNOWN"),
                "provider_operation_status": provider_operation_status,
                "provider_operation_id": provider_operation_id,
                "observed_state": str(instance.state),
                "addresses_changed": observation["addresses_changed"],
                "subscriptions_published": publication["published"],
                "subscription_publication_failures": publication["failed"],
                **(
                    {
                        "health_probe_status": health_probe_status,
                        "health_state": health_state,
                        "health_probe": health_probe_evidence,
                        **google_result,
                        "node_reconciliation": node_reconciliation,
                    }
                    if requires_health_check
                    else {}
                ),
            },
            error_code=error_code,
            error_details=write_error.details if write_error else {},
        )
        return None
