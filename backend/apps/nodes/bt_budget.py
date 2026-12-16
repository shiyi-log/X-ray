"""按北京时间和实际提交的测点个数预扣，结果查询不扣额度。"""

from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.identity.models import NodeStatusSyncSetting


@transaction.atomic
def reserve_bt_credit(count: int) -> bool:
    if not settings.XRAY_BT_CHECK_ENABLED or type(count) is not int or count <= 0:
        return False
    sync = NodeStatusSyncSetting.objects.select_for_update().filter(singleton_key=1).first()
    if not sync or not sync.enabled:
        return False
    day = timezone.localdate(timezone=ZoneInfo("Asia/Shanghai")).isoformat()
    previous = sync.bt_budget
    # 时钟回拨时不可重置计数，受理回执丢失也不可退回预扣额度。
    if previous.get("day", "") > day:
        return False
    used = previous["used"] if previous.get("day") == day else 0
    # 0 表示只统计用量；历史部署显式设置的正数上限仍有效。
    limit = settings.XRAY_BT_DAILY_LIMIT
    if type(used) is not int or used < 0 or (limit != 0 and used + count > limit):
        return False
    sync.bt_budget = {"day": day, "used": used + count}
    sync.save(update_fields=["bt_budget"])
    return True
