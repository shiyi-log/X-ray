import signal
from io import StringIO
from pathlib import Path
from signal import SIGINT, SIGTERM
from unittest.mock import Mock, call

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.operations.management.commands import dispatch_outbox
from apps.subscriptions.management.commands import dispatch_security_events


@pytest.mark.parametrize(
    ("script", "command", "variable"),
    [
        ("run-outbox.sh", "dispatch_outbox", "XRAY_OUTBOX_INTERVAL_SECONDS"),
        (
            "run-security-outbox.sh",
            "dispatch_security_events",
            "XRAY_SECURITY_OUTBOX_INTERVAL_SECONDS",
        ),
    ],
)
def test_scripts_replace_the_shell_with_a_single_dispatcher(script, command, variable):
    path = Path(__file__).resolve().parents[2] / "deploy" / "scripts" / script
    source = path.read_text()
    assert f'exec python /app/backend/manage.py {command} --poll-interval "$interval"' in source
    assert "${" + variable + ":-2}" in source
    assert "while true" not in source


def test_one_shot_keeps_its_output_and_security_options(monkeypatch, tmp_path):
    send = Mock(return_value=0)
    append = Mock(return_value=1)
    monkeypatch.setattr(dispatch_outbox, "dispatch_pending", send)
    monkeypatch.setattr(dispatch_security_events, "dispatch_security_events", append)
    output = StringIO()
    call_command("dispatch_outbox", stdout=output)
    call_command("dispatch_security_events", directory=str(tmp_path), limit=9, stdout=output)
    send.assert_called_once()
    append.assert_called_once_with(tmp_path, limit=9)
    assert output.getvalue() == "dispatched=0\ndispatched=1\n"


@pytest.mark.parametrize("interval", ["0", "-1", "invalid"])
def test_invalid_interval_never_dispatches(monkeypatch, interval):
    send = Mock()
    monkeypatch.setattr(dispatch_outbox, "dispatch_pending", send)
    with pytest.raises(CommandError):
        call_command("dispatch_outbox", "--poll-interval", interval)
    send.assert_not_called()


@pytest.fixture
def close_old(monkeypatch):
    callback = Mock()
    monkeypatch.setattr("common.dispatch_loop.close_old_connections", callback)
    return callback


@pytest.mark.parametrize("security", [False, True])
def test_polling_reuses_command_backs_off_and_stops_during_wait(
    monkeypatch, tmp_path, security, close_old
):
    from common import dispatch_loop

    send = Mock(side_effect=[0, 0, 0, 3, 0])
    monkeypatch.setattr(dispatch_outbox, "dispatch_pending", send)
    monkeypatch.setattr(dispatch_security_events, "dispatch_security_events", send)
    waits = [0] * 5

    def track_wait(seconds):
        waits[send.call_count - 1] += seconds
        if send.call_count == 5 and waits[-1] >= 2:
            signal.getsignal(SIGTERM)(SIGTERM, None)

    monkeypatch.setattr(dispatch_loop, "sleep", track_wait)
    output = StringIO()

    if security:
        call_command(
            "dispatch_security_events", "--poll-interval", "2",
            directory=str(tmp_path), limit=8, stdout=output,
        )
        assert send.call_args_list == [call(tmp_path, limit=8)] * 5
    else:
        call_command("dispatch_outbox", "--poll-interval", "2", stdout=output)
    assert send.call_count == close_old.call_count == 5
    assert waits == [2, 4, 5, 2, 2]
    assert output.getvalue() == "dispatched=3\n"


@pytest.mark.parametrize("signum", [SIGINT, SIGTERM])
def test_shutdown_finishes_batch_and_restores_signal_handlers(monkeypatch, signum, close_old):
    initial = {s: signal.getsignal(s) for s in (SIGINT, SIGTERM)}

    def finish_batch(_publisher):
        signal.getsignal(signum)(signum, None)
        return 7

    send = Mock(side_effect=finish_batch)
    monkeypatch.setattr(dispatch_outbox, "dispatch_pending", send)
    output = StringIO()
    call_command("dispatch_outbox", "--poll-interval", "1", stdout=output)
    send.assert_called_once()
    close_old.assert_called_once()
    assert output.getvalue() == "dispatched=7\n"
    assert initial == {s: signal.getsignal(s) for s in (SIGINT, SIGTERM)}


def test_ledger_write_failure_exits_without_logging_exception(monkeypatch, tmp_path, close_old):
    append = Mock(side_effect=OSError("private detail"))
    monkeypatch.setattr(dispatch_security_events, "dispatch_security_events", append)
    with pytest.raises(CommandError, match="security ledger append failed") as caught:
        call_command("dispatch_security_events", "--poll-interval", "1", directory=str(tmp_path))
    assert "private detail" not in str(caught.value)
    append.assert_called_once()
    close_old.assert_called_once()


def test_stop_during_idle_wait_does_not_start_another_batch(monkeypatch, close_old):
    from common import dispatch_loop

    send = Mock(return_value=0)
    monkeypatch.setattr(dispatch_outbox, "dispatch_pending", send)
    previous = signal.getsignal(SIGTERM)

    def stop_while_idle(seconds):
        assert 0 < seconds <= 1
        signal.getsignal(SIGTERM)(SIGTERM, None)

    monkeypatch.setattr(dispatch_loop, "sleep", stop_while_idle)
    call_command("dispatch_outbox", "--poll-interval", "30")
    assert signal.getsignal(SIGTERM) == previous
    send.assert_called_once()
    close_old.assert_called_once()
