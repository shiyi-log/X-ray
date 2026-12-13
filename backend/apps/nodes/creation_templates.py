"""统一解析自动补机模板，地区始终由目标配额决定。"""

from uuid import UUID


def normalize_creation_template(item: dict) -> dict[str, str]:
    if not isinstance(item, dict) or set(item) != {"cloud_account_id", "plan_id", "image_id"}:
        raise ValueError("通用模板仅包含云账号、套餐和镜像")
    try:
        account_id = UUID(str(item["cloud_account_id"]))
    except ValueError as exc:
        raise ValueError("通用模板的云账号编号无效") from exc
    template = {"cloud_account_id": str(account_id)}
    for field in ("plan_id", "image_id"):
        value = item[field]
        if not isinstance(value, str) or not value.strip() or len(value) > 160:
            raise ValueError("通用模板的套餐和镜像不能为空，且不能超过 160 个字符")
        template[field] = value.strip()
    return template


def resolve_creation_template(stored: list) -> tuple[dict | None, list[dict]]:
    """返回生效模板和冲突候选。读取旧配置时不写库，也不擅自选择付费账号。"""
    if not isinstance(stored, list):
        return None, []
    options = []
    for item in stored:
        if not isinstance(item, dict):
            return None, []
        if "region" in item and (not isinstance(item["region"], str) or not item["region"].strip()):
            return None, []
        try:
            template = normalize_creation_template(
                {key: value for key, value in item.items() if key != "region"}
            )
        except ValueError:
            # 不可跳过损坏项后将其余配置意外应用到所有地区。
            return None, []
        if template not in options:
            options.append(template)
    if len(options) == 1:
        return options[0], []
    return None, options
