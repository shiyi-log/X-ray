from unittest.mock import patch

import pytest


@pytest.mark.django_db
def test_subscription_readiness_only_depends_on_database(client, settings):
    settings.ROOT_URLCONF = "config.subscription_urls"
    with patch("redis.Redis.from_url", side_effect=ConnectionError) as redis:
        response = client.get("/health/ready")

    redis.assert_not_called()
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok"}}


@pytest.mark.django_db
def test_admin_readiness_still_requires_redis(client, settings, caplog):
    settings.ROOT_URLCONF = "config.urls"
    settings.ALLOWED_HOSTS = ["sub.example.invalid"]
    with patch("redis.Redis.from_url") as redis:
        redis.return_value.ping.side_effect = ConnectionError("private diagnostic")
        response = client.get("/health/ready?check_redis=false", HTTP_HOST="sub.example.invalid")

    redis.return_value.ping.assert_called_once()
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "ok", "redis": "unavailable"},
    }
    assert "private diagnostic" not in caplog.text


@pytest.mark.django_db
def test_admin_readiness_returns_both_checks_on_success(client, settings):
    settings.ROOT_URLCONF = "config.urls"
    with patch("redis.Redis.from_url") as redis:
        redis.return_value.ping.return_value = True
        response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "redis": "ok"}}


@pytest.mark.parametrize("urlconf", ["config.urls", "config.subscription_urls"])
def test_database_failure_affects_readiness_but_not_liveness(client, settings, urlconf, caplog):
    settings.ROOT_URLCONF = urlconf
    with patch("common.health.connection") as db, patch("redis.Redis.from_url") as redis:
        db.cursor.side_effect = ConnectionError("private diagnostic")
        redis.return_value.ping.return_value = True
        live = client.get("/health/live")
        db.cursor.assert_not_called()
        redis.assert_not_called()
        ready = client.get("/health/ready")

    assert live.status_code == 200
    assert live.json() == {"status": "ok"}
    assert ready.status_code == 503
    assert ready.json()["checks"]["database"] == "unavailable"
    assert b"private diagnostic" not in ready.content
    assert "private diagnostic" not in caplog.text
