from django.urls import include, path

from common.health import liveness, readiness

urlpatterns = [
    path("health/live", liveness, name="subscription-health-live"),
    # 只读订阅服务不接入任务队列网络。
    path("health/ready", readiness, {"check_redis": False}, name="subscription-health-ready"),
    path("", include("apps.subscriptions.urls")),
]
