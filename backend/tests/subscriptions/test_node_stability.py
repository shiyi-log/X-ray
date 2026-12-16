from unittest.mock import Mock

import pytest

from apps.nodes import bootstrap_runtime, probes
from apps.nodes.models import NodeConfigRevision, NodeProtocol
from apps.operations.services import OperationService
from apps.subscriptions.access import AccessService
from apps.subscriptions.models import AccessProfile
from apps.subscriptions.tokens import TokenService
from common.errors import DomainError

from . import test_bt_health as bt
from . import test_google_health as google
from . import test_periodic_health as health

pytestmark = pytest.mark.django_db
pool = health.pool
dual = google.dual
queue = bt.queue
run = bt.run


def ssh_down():
    return DomainError("SSH_UNAVAILABLE", "模拟管理线路中断", status_code=503)


def test_ssh_outage_preserves_existing_evidence_and_both_probes(
    pool, dual, queue, run, monkeypatch,
):
    node, _, sub = pool
    lifecycle, provider, _, probe = dual
    run()
    revision = NodeConfigRevision.objects.get(node=node, generation=node.applied_generation)
    evidence = revision.probe_result.copy()
    before = google.published(sub)
    queue.reset_mock()
    probe.reset_mock()
    lifecycle.health_probe = bootstrap_runtime.health_probe
    monkeypatch.setattr(bootstrap_runtime, "_ssh_transport", Mock(side_effect=ssh_down()))

    op = run()

    assert op.result["health_probe_status"] == "UNAVAILABLE"
    assert op.result["management_unavailable"] is True
    assert node.health_state == "HEALTHY" and google.published(sub) == before
    revision.refresh_from_db()
    assert revision.probe_result == evidence
    assert probe.call_count == 2 and queue.call_count == 2
    assert "模拟管理线路中断" not in str(op.result)
    assert not provider.action_calls


def test_ssh_outage_must_not_hide_google_failure_or_recover_previous_failure(
    pool, dual, admin,
):
    node, _, sub = pool
    lifecycle, _, answers, _ = dual
    health.periodic(admin, node, lifecycle)
    lifecycle.health_probe = Mock(side_effect=ssh_down())
    answers[google.V4] = ("FAILED", None)
    for count in range(1, 4):
        op = health.periodic(admin, node, lifecycle)
        assert google.checks(node)[google.V4]["failures"] == count
        assert (google.V4 in google.published(sub)) == (count < 3)
    assert op.error_code == "NODE_HEALTH_PROBE_FAILED"
    answers[google.V4] = ("PASSED", 10)
    health.periodic(admin, node, lifecycle)
    assert node.health_state == "UNHEALTHY" and google.V4 not in google.published(sub)


@pytest.mark.parametrize("error", [
    "SSH_HOST_KEY_CHANGED", "SSH_HOST_KEY_NOT_APPROVED", "SSH_AUTHENTICATION_FAILED",
    "RESOURCE_OWNERSHIP_MISMATCH",
])
def test_identity_failures_still_withdraw(pool, dual, admin, error):
    node, _, sub = pool
    dual[0].health_probe = Mock(side_effect=DomainError(error, "拒绝", status_code=403))
    op = health.periodic(admin, node, dual[0])
    assert op.result["health_probe_status"] == "FAILED"
    assert node.health_state == "UNHEALTHY" and google.V4 not in google.published(sub)


def test_ssh_outage_on_retest_cannot_erase_definite_failure(pool, dual, admin):
    node, _, sub = pool
    dual[0].health_probe = Mock(side_effect=[{}, ssh_down()])
    op = health.periodic(admin, node, dual[0])
    assert op.result["health_probe_status"] == "FAILED"
    assert node.health_state == "UNHEALTHY" and google.V4 not in google.published(sub)


def test_post_apply_wait_for_port_only_and_stop_after_two_retries(pool, monkeypatch):
    node = pool[0]
    wait = Mock()
    monkeypatch.setattr("time.sleep", wait)
    pending = {key: False for key in health.OK}
    probe = Mock(side_effect=[pending, health.OK])
    assert probes.run_post_apply_health_probe(node, probe)[0] == "CONFIRMED"
    assert wait.call_count == 1 and probe.call_count == 2
    probe = Mock(return_value=pending)
    assert probes.run_post_apply_health_probe(node, probe)[0] == "FAILED"
    assert probe.call_count == 3
    probe = Mock(side_effect=DomainError("SSH_HOST_KEY_CHANGED", "拒绝", status_code=409))
    assert probes.run_post_apply_health_probe(node, probe)[0] == "FAILED"
    assert probe.call_count == 1


@pytest.mark.parametrize("change", ["none", "hash", "revision", "during_retry"])
def test_access_retry_checks_current_applied_revision_without_restarting(
    ready_node, admin, monkeypatch, change,
):
    ready_node.raw_cloud_state = "running"
    ready_node.save(update_fields=["raw_cloud_state"])
    NodeProtocol.objects.create(node=ready_node, protocol="vless", port=21114)
    profile = AccessProfile.objects.create(name="delayed-health")
    TokenService.issue(profile.pk)
    (operation,) = AccessService.assign(profile.pk, admin=admin)
    probe = Mock(return_value={key: False for key in health.OK})
    monkeypatch.setattr("time.sleep", lambda _: None)
    monkeypatch.setattr(probes, "configured_health_probe", lambda: probe)
    transport = Mock()
    transport.apply.return_value = {
        "applied_generation": operation.params["generation"],
        "config_test_passed": True, "service_restarted": True,
    }
    AccessService.sync(operation.pk, transport_factory=lambda _: transport)
    operation.refresh_from_db()
    assert operation.status == "NEEDS_RECONCILIATION"
    probe.return_value = health.OK
    ready_node.refresh_from_db()
    if change == "hash":
        ready_node.applied_config_hash = "changed"
        ready_node.save(update_fields=["applied_config_hash"])
    elif change == "revision":
        NodeConfigRevision.objects.filter(node=ready_node).update(usable=False)
    elif change == "during_retry":
        def changed_target(node):
            node.desired_generation += 1
            node.save(update_fields=["desired_generation"])
            return health.OK

        probe.side_effect = changed_target
    OperationService.retry(operation.pk, admin=admin)
    if change == "none":
        AccessService.sync(operation.pk, transport_factory=lambda _: transport)
        operation.refresh_from_db()
        assert operation.status == "SUCCEEDED"
    else:
        with pytest.raises(DomainError) as caught:
            AccessService.sync(operation.pk, transport_factory=lambda _: transport)
        assert caught.value.code == "STALE_CONFIG_GENERATION"
        ready_node.refresh_from_db()
        assert ready_node.provisioning_state != "READY"
    transport.apply.assert_called_once()


@pytest.mark.parametrize("timeout", [
    DomainError("BOOTSTRAP_REMOTE_TIMEOUT", "模拟远程超时", status_code=504),
    TimeoutError(), EOFError(),
])
def test_ssh_command_timeout_does_not_claim_failure(pool, dual, admin, monkeypatch, timeout):
    node, _, sub = pool
    health.periodic(admin, node, dual[0])
    connection = Mock()
    monkeypatch.setattr(bootstrap_runtime, "_ssh_transport", lambda _: connection)
    monkeypatch.setattr(bootstrap_runtime, "_subscription_port_reachable", lambda *_: True)
    monkeypatch.setattr(bootstrap_runtime, "_exec", Mock(side_effect=timeout))
    dual[0].health_probe = bootstrap_runtime.health_probe
    op = health.periodic(admin, node, dual[0])
    assert op.result["health_probe_status"] == "UNAVAILABLE"
    connection.close.assert_called_once()
    assert google.V4 in google.published(sub)


def test_ssh_auth_exception_still_fails_closed(pool, monkeypatch):
    import paramiko

    from apps.nodes import ssh
    from apps.subscriptions import node_agent

    monkeypatch.setattr(node_agent, "aws_transport", lambda _: Mock())
    monkeypatch.setattr(ssh, "sha256_fingerprint", Mock())
    monkeypatch.setattr(ssh.HostKeyService, "verify_provider_attested", Mock())
    connection = Mock()
    connection.auth_publickey.side_effect = paramiko.AuthenticationException()
    monkeypatch.setattr(paramiko, "Transport", Mock(return_value=connection))
    with pytest.raises(DomainError) as exc:
        bootstrap_runtime._ssh_transport(pool[0])
    assert exc.value.code == "SSH_AUTHENTICATION_FAILED"
    connection.close.assert_called_once()
