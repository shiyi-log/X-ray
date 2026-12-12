from __future__ import annotations

from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import connection, transaction
from django.db.models import Count, F

from common.errors import DomainError
from common.regions import is_supported_region, normalize_region

from .models import ManagedNode, NodePool, NodePoolRegionAllocation


def ensure_pool_allocations(pool: NodePool) -> list[NodePoolRegionAllocation]:
    """Return allocations, creating a legacy single-region allocation if needed."""

    allocations = list(pool.region_allocations.all())
    if allocations:
        return allocations
    allocation = NodePoolRegionAllocation.objects.create(
        pool=pool,
        region=normalize_region(pool.region),
        quota=max(int(pool.quota or 1), 1),
    )
    return [allocation]


def reserve_node(
    pool_id: UUID,
    *,
    account_id: UUID,
    region: str | None = None,
    plan_id: str,
    image_id: str,
    operation_key: UUID,
) -> ManagedNode:
    from apps.cloud_accounts.models import CloudAccount

    region = str(region or "").strip()
    plan_id = plan_id.strip()
    image_id = image_id.strip()
    if not plan_id or not image_id:
        raise ValueError("套餐和镜像不能为空")
    with transaction.atomic():
        pool = NodePool.objects.select_for_update().get(pk=pool_id)
        existing = ManagedNode.objects.filter(pool=pool, operation_key=operation_key).first()
        if existing:
            # 旧任务的请求摘要只含账号和地区，重放前先核对预留时的实际规格。
            if (
                existing.cloud_account_id != account_id
                or (region and normalize_region(existing.region) != region)
                or existing.plan_id.strip() != plan_id
                or existing.image_id.strip() != image_id
            ):
                raise DomainError(
                    "IDEMPOTENCY_CONFLICT", "同一幂等键对应的参数不同", status_code=409
                )
            return existing
        if not pool.allow_create:
            raise DomainError("POOL_CREATION_DISABLED", "节点池已禁止创建", status_code=409)
        allocations = ensure_pool_allocations(pool)
        if not region:
            if len(allocations) != 1:
                raise DomainError(
                    "POOL_REGION_REQUIRED",
                    "多地区节点池创建节点时必须指定地区",
                    status_code=400,
                )
            requested_region = allocations[0].region
        else:
            requested_region = region
        allocation = next(
            (item for item in allocations if item.region == requested_region), None
        )
        if allocation is None:
            if len(allocations) == 1:
                raise DomainError(
                    "POOL_REGION_MISMATCH",
                    "节点地区必须与节点池已分配地区一致",
                    status_code=409,
                )
            raise DomainError(
                "POOL_REGION_UNALLOCATED",
                "该地区未在节点池中分配额度",
                status_code=409,
            )
        allocation = NodePoolRegionAllocation.objects.select_for_update().get(pk=allocation.pk)
        region = allocation.region
        used = ManagedNode.objects.filter(
            pool=pool, region=region, consumes_quota=True
        ).count()
        if used >= allocation.quota:
            raise DomainError(
                "POOL_QUOTA_EXCEEDED", "该地区节点额度已用完", status_code=409
            )
        account = CloudAccount.objects.select_for_update().get(pk=account_id)
        if not account.enabled:
            raise DomainError("CLOUD_ACCOUNT_DISABLED", "云账号已停用", status_code=409)
        credential = account.credential_versions.get(version=account.credential_version)
        node_id = uuid5(NAMESPACE_URL, f"xray-node:{pool.pk}:{operation_key}")
        name = f"xray-{str(pool.pk)[:8]}-{str(node_id)[:8]}"
        return ManagedNode.objects.create(
            id=node_id,
            pool=pool,
            cloud_account=account,
            cloud_credential_version=credential,
            region=region,
            plan_id=plan_id,
            image_id=image_id,
            deterministic_name=name,
            operation_key=operation_key,
            consumes_quota=True,
        )


def release_quota(node_id: UUID, *, cloud_absence_confirmed: bool) -> ManagedNode:
    if not cloud_absence_confirmed:
        raise DomainError(
            "RESOURCE_ABSENCE_UNCONFIRMED",
            "未确认云资源已不存在，不能释放额度",
            status_code=409,
        )
    with transaction.atomic():
        node = ManagedNode.objects.select_for_update().get(pk=node_id)
        node.consumes_quota = False
        node.desired_state = "DELETED"
        node.provisioning_state = "DELETED"
        node.save(
            update_fields=[
                "consumes_quota",
                "desired_state",
                "provisioning_state",
                "updated_at",
            ]
        )
        return node


def set_quota(pool_id: UUID, quota: int) -> NodePool:
    if quota < 1:
        raise DomainError("INVALID_QUOTA", "额度必须至少为 1", status_code=400)
    with transaction.atomic():
        pool = NodePool.objects.select_for_update().get(pk=pool_id)
        allocations = ensure_pool_allocations(pool)
        # Legacy quota updates resize the single allocation. For multi-region
        # pools, callers should use set_allocations so each region is explicit.
        if len(allocations) != 1:
            raise DomainError(
                "MULTI_REGION_ALLOCATION_REQUIRED",
                "多地区节点池必须分别调整各地区额度",
                status_code=400,
            )
        allocation = allocations[0]
        # Quota is the desired capacity. Existing nodes continue consuming
        # quota until the lifecycle worker confirms cloud deletion.
        allocation.quota = quota
        allocation.save(update_fields=["quota", "updated_at"])
        pool.quota = quota
        pool.region = allocation.region
        pool.save(update_fields=["quota", "region", "updated_at"])
        return pool


def node_pool_changed() -> DomainError:
    return DomainError(
        "NODE_POOL_CHANGED", "地区配置或占用台数已变化，请重新读取后保存。", status_code=409
    )


def parse_allocation_snapshot(raw: object) -> dict[str, tuple[int, int]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("expected_allocations must be a non-empty list")
    snapshot = {}
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"region", "quota", "used"}:
            raise ValueError("expected_allocations entries require region, quota and used")
        region, quota, used = item["region"], item["quota"], item["used"]
        if not isinstance(region, str) or not region.strip():
            raise ValueError("expected_allocations regions must be non-empty strings")
        region = normalize_region(region)
        invalid_counts = any(type(value) is not int or value < 0 for value in (quota, used))
        if region in snapshot or invalid_counts:
            raise ValueError("expected_allocations requires unique regions and non-negative counts")
        snapshot[region] = (quota, used)
    return snapshot


def set_allocations(
    pool_id: UUID,
    raw_allocations: object,
    *,
    expected_allocations: dict[str, tuple[int, int]] | None = None,
) -> NodePool:
    """Replace desired regional quotas; automation reconciles any overage."""

    if not isinstance(raw_allocations, list) or not raw_allocations:
        raise ValueError("allocations must be a non-empty list")
    parsed: list[tuple[str, int]] = []
    seen: set[str] = set()
    for item in raw_allocations:
        if not isinstance(item, dict):
            raise ValueError("each allocation must be an object")
        region = normalize_region(item.get("region"))
        quota = int(item.get("quota", 0))
        if quota < 0:
            raise ValueError("allocation quota must be at least 0")
        if region in seen:
            raise ValueError("allocation regions must be unique")
        seen.add(region)
        parsed.append((region, quota))

    with transaction.atomic():
        if expected_allocations is not None and connection.vendor == "sqlite":
            # SQLite 的行锁不可用，先取得写锁再读取及校验快照。
            NodePool.objects.filter(pk=pool_id).update(updated_at=F("updated_at"))
        pool = NodePool.objects.select_for_update().get(pk=pool_id)
        current = dict(
            ManagedNode.objects.filter(pool=pool, consumes_quota=True)
            .values("region")
            .annotate(usage=Count("pk"))
            .values_list("region", "usage")
        )
        existing = {
            item.region: item
            for item in pool.region_allocations.select_for_update()
        }
        if expected_allocations is not None:
            quotas = (
                {region: item.quota for region, item in existing.items()}
                if existing
                else {normalize_region(pool.region): max(int(pool.quota or 1), 1)}
            )
            snapshot = {region: (quota, current.get(region, 0)) for region, quota in quotas.items()}
            if snapshot != expected_allocations:
                raise node_pool_changed()
        for region, _quota in parsed:
            if (
                not is_supported_region(region)
                and region not in existing
                and region not in current
            ):
                raise ValueError(f"unsupported region: {region}")
        removed = set(current) - {region for region, _quota in parsed}
        if removed:
            raise DomainError(
                "REGION_ALLOCATION_IN_USE",
                "已有节点的地区不能移除分配",
                status_code=409,
            )
        for region, quota in parsed:
            allocation = existing.get(region)
            if allocation:
                allocation.quota = quota
                allocation.save(update_fields=["quota", "updated_at"])
            else:
                NodePoolRegionAllocation.objects.create(pool=pool, region=region, quota=quota)
        stale_regions = set(existing) - {region for region, _quota in parsed}
        if stale_regions:
            pool.region_allocations.filter(region__in=stale_regions).delete()
        pool.quota = sum(quota for _region, quota in parsed)
        pool.region = parsed[0][0]
        pool.save(update_fields=["quota", "region", "updated_at"])
        return pool


def set_allow_create(pool_id: UUID, allow_create: bool) -> NodePool:
    if not isinstance(allow_create, bool):
        raise ValueError("allow_create must be a boolean")
    with transaction.atomic():
        pool = NodePool.objects.select_for_update().get(pk=pool_id)
        if pool.allow_create != allow_create:
            pool.allow_create = allow_create
            pool.save(update_fields=["allow_create", "updated_at"])
        return pool
