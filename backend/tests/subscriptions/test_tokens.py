import hashlib
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier
from time import monotonic, sleep

import pytest
from django.db import connection, connections, transaction

from common.errors import DomainError


@pytest.mark.django_db(transaction=True)
def test_rotation_is_disabled_and_retains_the_current_url():
    from apps.subscriptions.models import AccessProfile, Subscription, SubscriptionToken
    from apps.subscriptions.tokens import TokenService

    profile = AccessProfile.objects.create(name="phone", status="ACTIVE")
    old = TokenService.issue(profile.id)
    with pytest.raises(DomainError) as caught:
        TokenService.rotate(old.subscription_id)

    assert caught.value.code == "SUBSCRIPTION_LINK_STABLE"
    assert TokenService.resolve(old.raw_token).pk == old.subscription_id
    row = Subscription.objects.get(pk=old.subscription_id)
    persisted = repr(row.__dict__) + repr(list(SubscriptionToken.objects.values()))
    assert old.raw_token not in persisted
    assert row.token_epoch == 1
    assert SubscriptionToken.objects.filter(subscription_id=old.subscription_id).count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_rotation_is_rejected_without_changing_the_current_token():
    from apps.subscriptions.models import AccessProfile
    from apps.subscriptions.tokens import TokenService

    profile = AccessProfile.objects.create(name="tablet", status="ACTIVE")
    issued = TokenService.issue(profile.pk)
    barrier = Barrier(2)

    def rotate():
        connections.close_all()
        barrier.wait(timeout=5)
        try:
            TokenService.rotate(issued.subscription_id)
        except DomainError as exc:
            return exc.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        tokens = list(executor.map(lambda _value: rotate(), range(2)))

    assert tokens == ["SUBSCRIPTION_LINK_STABLE", "SUBSCRIPTION_LINK_STABLE"]
    assert TokenService.resolve(issued.raw_token).pk == issued.subscription_id


@pytest.mark.django_db
def test_issue_is_one_time_and_rejects_revoking_profile():
    from apps.subscriptions.models import AccessProfile
    from apps.subscriptions.tokens import TokenService

    profile = AccessProfile.objects.create(name="laptop", status="ACTIVE")
    TokenService.issue(profile.pk)
    with pytest.raises(DomainError) as caught:
        TokenService.issue(profile.pk)
    assert caught.value.code == "SECRET_ALREADY_DELIVERED"

    profile.status = "REVOKING"
    profile.save(update_fields=["status", "updated_at"])
    with pytest.raises(DomainError) as caught:
        TokenService.rotate(profile.subscription.pk)
    assert caught.value.code == "PROFILE_NOT_ACTIVE"


@pytest.mark.django_db
def test_subscription_link_rotation_is_disabled_and_keeps_current_token():
    from apps.subscriptions.models import AccessProfile, Subscription, SubscriptionToken
    from apps.subscriptions.tokens import TokenService

    profile = AccessProfile.objects.create(name="stable-link")
    issued = TokenService.issue(profile.pk)

    with pytest.raises(DomainError) as caught:
        TokenService.rotate(issued.subscription_id)

    assert caught.value.code == "SUBSCRIPTION_LINK_STABLE"
    assert TokenService.resolve(issued.raw_token).pk == issued.subscription_id
    subscription = Subscription.objects.get(pk=issued.subscription_id)
    assert subscription.token_epoch == 1
    assert subscription.token_digest == SubscriptionToken.objects.get(
        subscription_id=issued.subscription_id, token_epoch=1
    ).token_digest
    assert SubscriptionToken.objects.filter(subscription_id=issued.subscription_id).count() == 1


@pytest.mark.django_db
def test_revoking_subscription_clears_encrypted_current_token():
    from apps.subscriptions.models import AccessProfile, SubscriptionToken
    from apps.subscriptions.tokens import TokenGone, TokenService

    profile = AccessProfile.objects.create(name="cleared-stable-link")
    issued = TokenService.issue(profile.pk)
    token = SubscriptionToken.objects.get(subscription_id=issued.subscription_id)
    assert token.encrypted_token

    TokenService.disable(issued.subscription_id)

    token.refresh_from_db()
    assert token.status == "REVOKED"
    assert token.encrypted_token is None
    with pytest.raises(TokenGone):
        TokenService.resolve(issued.raw_token)


def test_malformed_token_is_unknown_without_echoing_input():
    from apps.subscriptions.tokens import TokenService, TokenUnknown

    raw = "not/a/valid/token"
    with pytest.raises(TokenUnknown) as caught:
        TokenService.resolve(raw)
    assert raw not in str(caught.value)


@pytest.mark.django_db
def test_recovery_inconsistent_revoked_token_fails_closed_without_tombstone():
    from apps.subscriptions.models import AccessProfile, SubscriptionToken
    from apps.subscriptions.tokens import TokenGone, TokenService

    profile = AccessProfile.objects.create(name="inconsistent-revocation")
    issued = TokenService.issue(profile.pk)
    token = SubscriptionToken.objects.get(subscription_id=issued.subscription_id)
    token.status = "REVOKED"
    token.save(update_fields=["status"])

    with pytest.raises(TokenGone):
        TokenService.resolve(issued.raw_token)


@pytest.mark.django_db
def test_token_digest_collision_fails_without_recursive_retry(monkeypatch):
    from apps.subscriptions import tokens
    from apps.subscriptions.models import AccessProfile
    from apps.subscriptions.tokens import TokenService

    first_profile = AccessProfile.objects.create(name="collision-source")
    first = TokenService.issue(first_profile.pk)
    calls = 0

    def colliding_token():
        nonlocal calls
        calls += 1
        if calls > 1:
            raise AssertionError("token issue retried recursively")
        return first.raw_token, hashlib.sha256(first.raw_token.encode("ascii")).hexdigest()

    monkeypatch.setattr(tokens, "_fresh_token", colliding_token)
    second_profile = AccessProfile.objects.create(name="collision-target")
    with pytest.raises(DomainError) as caught:
        TokenService.issue(second_profile.pk)
    assert caught.value.code == "SECRET_ALREADY_DELIVERED"
    assert calls == 1


@pytest.mark.django_db(transaction=True)
def test_tokens_use_one_pool_and_revoke_independently():
    from apps.subscriptions.models import AccessProfile, SubscriptionPool, SubscriptionToken
    from apps.subscriptions.tokens import TokenGone, TokenService

    first_profile = AccessProfile.objects.create(name="first-token")
    second_profile = AccessProfile.objects.create(name="second-token")
    first = TokenService.issue(first_profile.pk)
    second = TokenService.issue(second_profile.pk)

    first_subscription = TokenService.resolve(first.raw_token)
    second_subscription = TokenService.resolve(second.raw_token)
    assert first_subscription.pool_id == second_subscription.pool_id
    assert SubscriptionPool.objects.count() == 1

    first_token = SubscriptionToken.objects.get(subscription_id=first.subscription_id)
    TokenService.revoke_token(first.subscription_id, first_token.pk)
    with pytest.raises(TokenGone):
        TokenService.resolve(first.raw_token)
    assert TokenService.resolve(second.raw_token).pk == second.subscription_id


@pytest.mark.django_db(transaction=True)
def test_concurrent_token_revoke_and_rotation_rejection_use_consistent_lock_order():
    from apps.subscriptions.models import AccessProfile, SubscriptionToken
    from apps.subscriptions.tokens import TokenGone, TokenService

    profile = AccessProfile.objects.create(name="revoke-and-rotate")
    issued = TokenService.issue(profile.pk)
    token = SubscriptionToken.objects.get(subscription_id=issued.subscription_id)
    barrier = Barrier(2)

    def revoke():
        connections.close_all()
        barrier.wait(timeout=5)
        try:
            TokenService.revoke_token(issued.subscription_id, token.pk)
        finally:
            connections.close_all()

    def rotate():
        connections.close_all()
        barrier.wait(timeout=5)
        try:
            TokenService.rotate(issued.subscription_id)
        except DomainError as exc:
            return exc.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        revoked = executor.submit(revoke)
        rotated = executor.submit(rotate)
        revoked.result(timeout=10)
        rotation_error = rotated.result(timeout=10)

    with pytest.raises(TokenGone):
        TokenService.resolve(issued.raw_token)
    assert rotation_error in {"SUBSCRIPTION_LINK_STABLE", "PROFILE_NOT_ACTIVE"}
    tokens = list(
        SubscriptionToken.objects.filter(subscription_id=issued.subscription_id)
        .order_by("token_epoch")
        .values_list("token_epoch", "status")
    )
    assert tokens == [(1, "REVOKED")]


def _assert_stable_link_matches(issued):
    from apps.subscriptions.tokens import TokenService

    retrieved = TokenService.stable_link(issued.subscription_id)
    # 使用固定失败提示，避免 pytest 将令牌展开到断言信息中。
    if retrieved.raw_token != issued.raw_token:
        pytest.fail("活动订阅重读结果与首次签发不一致")


def _assert_stable_link_inactive(subscription_id):
    from apps.subscriptions.tokens import TokenService

    with pytest.raises(DomainError) as caught:
        TokenService.stable_link(subscription_id)
    assert caught.value.status_code == 409
    assert caught.value.code == "SUBSCRIPTION_LINK_INACTIVE"


def _assert_individual_revocation(issued, token):
    from apps.subscriptions.models import RevocationTombstone, Subscription
    from apps.subscriptions.tokens import TokenGone, TokenService

    token.refresh_from_db()
    assert token.status == "REVOKED"
    if token.encrypted_token is not None:
        pytest.fail("撤销后仍保存链接密文")
    assert Subscription.objects.filter(
        pk=issued.subscription_id, status="ACTIVE", profile__status="ACTIVE"
    ).exists()
    assert RevocationTombstone.objects.filter(
        token_digest=token.token_digest, reason="token-revoked"
    ).exists()
    _assert_stable_link_inactive(issued.subscription_id)
    with pytest.raises(TokenGone):
        TokenService.resolve(issued.raw_token)


@pytest.mark.django_db
def test_stable_link_before_and_after_individual_revocation():
    from apps.subscriptions.models import AccessProfile, SubscriptionToken
    from apps.subscriptions.tokens import TokenService

    issued = TokenService.issue(AccessProfile.objects.create(name="stable-before-revoke").pk)
    token = SubscriptionToken.objects.get(subscription_id=issued.subscription_id)
    _assert_stable_link_matches(issued)
    TokenService.revoke_token(issued.subscription_id, token.pk)
    _assert_individual_revocation(issued, token)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("read_first", [True, False], ids=["read-first", "revoke-first"])
def test_concurrent_stable_link_and_individual_revocation_serialize(read_first):
    from apps.subscriptions.models import AccessProfile, SubscriptionToken
    from apps.subscriptions.tokens import TokenService

    if connection.vendor != "postgresql":
        pytest.skip("需专用 PostgreSQL 测试库验证实际行锁等待")

    issued = TokenService.issue(AccessProfile.objects.create(name="stable-revoke-race").pk)
    token = SubscriptionToken.objects.get(subscription_id=issued.subscription_id)
    worker_pid = Queue(maxsize=1)

    def run_second():
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '15s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_pid.put(cursor.fetchone()[0])
                if read_first:
                    TokenService.revoke_token(issued.subscription_id, token.pk)
                else:
                    _assert_stable_link_inactive(issued.subscription_id)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        # 只延长第一个服务事务的持锁期，不手动加锁，以免掩盖服务漏锁。
        with transaction.atomic():
            if read_first:
                _assert_stable_link_matches(issued)
            else:
                TokenService.revoke_token(issued.subscription_id, token.pk)
            second = executor.submit(run_second)
            pid = worker_pid.get(timeout=5)
            deadline = monotonic() + 5
            with connection.cursor() as cursor:
                while monotonic() < deadline:
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                    if cursor.fetchone()[0]:
                        break
                    if second.done():
                        second.result()
                        pytest.fail("第二个操作未等待第一个事务提交")
                    sleep(0.02)
                else:
                    pytest.fail("未观察到两个服务事务之间的锁等待")
        # 先提交外层事务，释放锁后再等待另一连接完成。
        second.result(timeout=20)

    _assert_individual_revocation(issued, token)


@pytest.mark.django_db(transaction=True)
def test_concurrent_token_revoke_and_subscription_disable_serialize():
    from apps.subscriptions.models import AccessProfile, Subscription, SubscriptionToken
    from apps.subscriptions.tokens import TokenGone, TokenService

    profile = AccessProfile.objects.create(name="revoke-and-disable")
    issued = TokenService.issue(profile.pk)
    token = SubscriptionToken.objects.get(subscription_id=issued.subscription_id)
    barrier = Barrier(2)

    def revoke_token():
        connections.close_all()
        barrier.wait(timeout=5)
        try:
            TokenService.revoke_token(issued.subscription_id, token.pk)
        finally:
            connections.close_all()

    def disable_subscription():
        connections.close_all()
        barrier.wait(timeout=5)
        try:
            TokenService.disable(issued.subscription_id)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        revoked = executor.submit(revoke_token)
        disabled = executor.submit(disable_subscription)
        revoked.result(timeout=10)
        disabled.result(timeout=10)

    subscription = Subscription.objects.get(pk=issued.subscription_id)
    token.refresh_from_db()
    assert subscription.status == "REVOKED"
    assert token.status == "REVOKED"
    with pytest.raises(TokenGone):
        TokenService.resolve(issued.raw_token)


@pytest.mark.django_db
def test_rotation_preserves_individual_revocation_timestamp_and_tombstone_reason():
    from apps.subscriptions.models import (
        AccessProfile,
        RevocationTombstone,
        SubscriptionToken,
    )
    from apps.subscriptions.tokens import TokenService

    profile = AccessProfile.objects.create(name="revoked-then-rotated")
    issued = TokenService.issue(profile.pk)
    token = SubscriptionToken.objects.get(subscription_id=issued.subscription_id)
    TokenService.revoke_token(issued.subscription_id, token.pk)
    token.refresh_from_db()
    tombstone = RevocationTombstone.objects.get(token_digest=token.token_digest)
    original_revoked_at = tombstone.revoked_at

    with pytest.raises(DomainError) as caught:
        TokenService.rotate(issued.subscription_id)
    assert caught.value.code == "SUBSCRIPTION_LINK_STABLE"

    token.refresh_from_db()
    tombstone.refresh_from_db()
    assert token.revoked_at == original_revoked_at
    assert tombstone.revoked_at == original_revoked_at
    assert tombstone.reason == "token-revoked"
    assert token.replaced_by_id is None
