"""将自动补机的 Lightsail 模板解析为目标地区唯一可用的套餐。"""

import re

from common.errors import DomainError
from common.regions import DEFAULT_REGION
from providers import registry
from providers.base import Image, Plan

from .models import ManagedNode


def _family(plan_id: str) -> str | None:
    # 仅允许标准套餐同一档、同一代的地区变体，不能靠替换末位猜测可售编号。
    match = re.fullmatch(r"([a-z0-9]+_[0-9]+)_[0-9]+", plan_id)
    return match[1] if match else None


def _available(plan: Plan, image: Image) -> bool:
    return (
        plan.active is True and not plan.exclusions
        and plan.currency == "USD" and plan.price is not None and plan.price > 0
        and plan.cpu_count is not None and plan.cpu_count > 0
        and plan.ram_gb is not None and plan.ram_gb > 0
        and plan.disk_gb is not None and plan.disk_gb > 0
        and plan.public_ipv4_count in (0, 1)
        and plan.transfer_gb is not None and plan.transfer_gb > 0
        and image.architecture in plan.platforms
        and plan.power is not None and plan.power >= image.min_power
    )


def _reference(node, region: str, image: Image, plan_id: str) -> Plan:
    reader = registry.build_read_provider(
        node.cloud_account_id, region, credential_version=node.cloud_credential_version.version,
    )
    plans = [
        p for p in reader.list_plans(region)
        if p.id == plan_id and p.region == region
    ]
    if len(plans) != 1 or not _available(plans[0], image):
        raise DomainError("BUNDLE_REFERENCE_UNAVAILABLE", "无法核实原套餐规格或价格")
    return plans[0]


def resolve_automatic_plan(
    node: ManagedNode, reader, *, template_plan_id: str | None = None,
) -> str:
    """只读查询，调用者必须在提交创建意图前重新核对模板与配额。"""
    plan_id = node.plan_id if template_plan_id is None else template_plan_id
    region = node.region
    plans = reader.list_plans(region)
    images = [i for i in reader.list_images(region) if i.id == node.image_id]
    if (
        len(images) != 1 or images[0].region != region or images[0].active is not True
        or images[0].min_power is None or images[0].min_power < 0
    ):
        raise DomainError("BUNDLE_IMAGE_UNAVAILABLE", "目标地区镜像不可用或规格不完整")
    image = images[0]
    exact = [p for p in plans if p.id == plan_id]
    if exact and (
        len(exact) != 1 or exact[0].region != region or not _available(exact[0], image)
    ):
        raise DomainError("BUNDLE_UNAVAILABLE", "目标地区原套餐不可用")

    # 优先用同账号、同模板已有实例所在地区做参照。没有存量时用项目默认地区。
    source = (
        ManagedNode.objects.filter(
            pool_id=node.pool_id, cloud_account_id=node.cloud_account_id,
            plan_id=plan_id, consumes_quota=True, external_id__gt="",
        )
        .exclude(desired_state="DELETED")
        .order_by("created_at", "pk")
        .values_list("region", flat=True).first()
    )
    if exact and (not source or source == region):
        return plan_id
    source = source or DEFAULT_REGION
    family = _family(plan_id)
    if source == region or (not exact and not family):
        raise DomainError("BUNDLE_REFERENCE_UNAVAILABLE", "没有可核实的原套餐")
    original = _reference(node, source, image, plan_id)
    candidates = [
        p for p in (exact or plans)
        if p.region == region and (p.id == original.id or _family(p.id) == family)
        and _available(p, image)
        and p.cpu_count == original.cpu_count and p.ram_gb == original.ram_gb
        and p.disk_gb == original.disk_gb
        and p.public_ipv4_count == original.public_ipv4_count
        and p.power == original.power and set(p.platforms) == set(original.platforms)
        # 包含流量由地区决定，仍须核实其为正数，不据此升级套餐。
        and p.price <= original.price
    ]
    if len(candidates) != 1:
        raise DomainError("BUNDLE_NO_UNIQUE_MATCH", "未找到唯一同规格且不涨价的地区套餐")
    return candidates[0].id
