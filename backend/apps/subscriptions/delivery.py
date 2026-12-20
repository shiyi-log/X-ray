from __future__ import annotations

from uuid import UUID

from django.db import transaction

from .models import SecretDeliveryReceipt, Subscription
from .tokens import IssuedToken, TokenService


class DeliveryService:
    @staticmethod
    def _receipt(issued: IssuedToken, *, kind: str) -> IssuedToken:
        subscription = Subscription.objects.get(pk=issued.subscription_id)
        SecretDeliveryReceipt.objects.create(
            subscription=subscription,
            token_epoch=subscription.token_epoch,
            token_digest=subscription.token_digest,
            kind=kind,
        )
        return issued

    @classmethod
    def issue(cls, profile_id: UUID, *, admin=None) -> IssuedToken:
        with transaction.atomic():
            issued = TokenService.issue(profile_id)
            if admin is not None:
                from .access import AccessService
                from .publishing import NoPublishableEndpoints, Publisher

                sync_operations = AccessService.assign(profile_id, protocol_ids=None, admin=admin)
                # 新凭据由访问同步下发，节点通过探测后会自动发布。
                # 无下发任务时，可能已有就绪凭据，也可能没有可分配协议。
                # 只有缺少可发布端点允许等待，其余发布错误应回滚本次签发。
                if not sync_operations:
                    try:
                        Publisher.publish(issued.subscription_id)
                    except NoPublishableEndpoints:
                        pass
            return cls._receipt(issued, kind="ISSUE")

    @classmethod
    def rotate(cls, subscription_id: UUID) -> IssuedToken:
        return cls._receipt(TokenService.rotate(subscription_id), kind="ROTATE")

    @classmethod
    def stable_link(cls, subscription_id: UUID) -> IssuedToken:
        return TokenService.stable_link(subscription_id)

    @staticmethod
    def retrieve(_receipt_id: UUID):
        raise LookupError("one-time secret is not recoverable")
