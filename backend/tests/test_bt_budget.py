from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from django.test import RequestFactory

from apps.identity.models import NodeStatusSyncSetting
from apps.subscriptions import public_views


@pytest.mark.django_db
def test_daily_limit_rolls_at_beijing_midnight(settings, monkeypatch):
    from apps.nodes.bt_budget import reserve_bt_credit

    settings.XRAY_BT_DAILY_LIMIT = 500
    settings.XRAY_BT_CHECK_ENABLED = True
    sync, _ = NodeStatusSyncSetting.objects.update_or_create(
        singleton_key=1, defaults={"enabled": True},
    )
    clock = Mock(return_value=datetime(2026, 12, 16, 15, 59, 59, tzinfo=UTC))
    monkeypatch.setattr("apps.nodes.bt_budget.timezone.now", clock)
    assert reserve_bt_credit(499)
    assert not reserve_bt_credit(2)
    assert reserve_bt_credit(1)
    assert not reserve_bt_credit(1)
    clock.return_value = datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
    assert reserve_bt_credit(1)
    sync.refresh_from_db()
    assert sync.bt_budget == {"day": "2026-12-17", "used": 1}
    clock.return_value = datetime(2026, 12, 16, 15, 59, tzinfo=UTC)
    assert not reserve_bt_credit(1)
    sync.enabled = False
    sync.save(update_fields=["enabled"])
    assert not reserve_bt_credit(1)


def test_subscription_refresh_after_address_change(monkeypatch):
    monkeypatch.setattr(public_views.PublicSubscriptionReader, "read", Mock(return_value=b""))
    response = public_views.public_subscription(RequestFactory().get("/"), "")
    assert response["profile-update-interval"] == "1"


@pytest.mark.django_db
def test_unlimited_still_counts_past_five_hundred(settings):
    from apps.nodes.bt_budget import reserve_bt_credit

    settings.XRAY_BT_CHECK_ENABLED = True
    settings.XRAY_BT_DAILY_LIMIT = 0
    sync, _ = NodeStatusSyncSetting.objects.update_or_create(
        singleton_key=1, defaults={"enabled": True},
    )
    assert reserve_bt_credit(500)
    assert reserve_bt_credit(1)
    assert not reserve_bt_credit(0)
    assert not reserve_bt_credit(-1)
    sync.refresh_from_db()
    assert sync.bt_budget["used"] == 501
