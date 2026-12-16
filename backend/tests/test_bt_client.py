"""只用模拟的 HTTPS 连接与内存文件验证宝塔请求。"""

import io
import json
import secrets
from ipaddress import IPv6Address
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from apps.nodes import bt_client

TASK = f"v2-{uuid4()}"
TARGET = "2001:db8::10"
SITES = [7, 8, -9]
REQUEST = str(uuid4())


@pytest.fixture
def peer(monkeypatch, settings):
    settings.XRAY_BT_API_KEY_FILE = "/run/secrets/mock_bt"
    value = secrets.token_urlsafe() + "+&="
    monkeypatch.setattr(IPv6Address, "is_global", property(lambda ip: str(ip) == TARGET))
    monkeypatch.setattr(Path, "open", lambda *_: io.BytesIO(f"{value}\n".encode()))
    factory = MagicMock()
    monkeypatch.setattr(bt_client, "HTTPSConnection", factory)
    conn = factory.return_value
    response = conn.getresponse.return_value
    response.status = 200
    return factory, response, value


def test_create_partial_and_poll(peer):
    factory, response, value = peer
    response.read.return_value = json.dumps({
        "error_code": 0,
        "data": {"id": TASK, "max_node": 2, "excluded_nodes": [{"node_id": 8}]},
    }).encode()
    assert bt_client.create_task(TARGET, 8388, SITES, REQUEST) == (TASK, [7, -9])
    assert factory.call_args.args == ("t.bt.cn",)
    assert 0 < factory.call_args.kwargs["timeout"] <= 10
    conn = factory.return_value
    conn.set_debuglevel.assert_called_once_with(0)
    conn.close.assert_called_once()
    method, path = conn.request.call_args.args
    assert method == "POST" and urlsplit(path).path == "/api/v1/open-api/tasks/tcp"
    assert parse_qs(urlsplit(path).query) == {
        "key": [value], "node_ids": ["7,8,-9"], "host": [TARGET], "port": ["8388"],
    }
    assert conn.request.call_args.kwargs["headers"]["X-Idempotency-Key"] == REQUEST
    result = [{"node_id": 7}]
    response.read.return_value = json.dumps({
        "error_code": 0, "id": TASK, "done": True, "list": result,
    }).encode()
    assert bt_client.poll_task(TASK) == (True, result)
    method, path = conn.request.call_args.args
    assert method == "GET" and urlsplit(path).path == f"/api/v1/open-api/tasks/tcp/{TASK}"
    assert parse_qs(urlsplit(path).query) == {"key": [value]}


def test_all_accepted_and_empty_unfinished_result(peer):
    peer[1].read.return_value = json.dumps({
        "error_code": 0, "data": {"id": TASK, "max_node": 3},
    }).encode()
    assert bt_client.create_task(TARGET, 8388, SITES, REQUEST) == (TASK, SITES)
    peer[1].read.return_value = json.dumps({
        "error_code": 0, "id": TASK, "done": False, "list": None,
    }).encode()
    assert bt_client.poll_task(TASK) == (False, [])


@pytest.mark.parametrize("data", [
    {"id": "../other", "max_node": 3},
    {"id": TASK, "max_node": 2},
    {"id": TASK, "max_node": 2, "excluded_nodes": [{"node_id": 101}]},
    {"id": TASK, "max_node": 1, "excluded_nodes": [{"node_id": 7}, {"node_id": 7}]},
    {"id": TASK, "max_node": 2, "excluded_nodes": [8]},
    {"id": TASK, "max_node": 3.0},
])
def test_inconsistent_acceptance_is_unavailable(peer, data):
    peer[1].read.return_value = json.dumps({"error_code": 0, "data": data}).encode()
    assert bt_client.create_task(TARGET, 8388, SITES, REQUEST) is None


@pytest.mark.parametrize("changes", [
    {"error_code": 1}, {"error_code": False}, {"done": 1}, {"id": str(uuid4())},
    {"list": {}}, {"list": None, "done": True},
])
def test_untrusted_result_rejected(peer, changes):
    data = {"error_code": 0, "id": TASK, "done": False, "list": []}
    peer[1].read.return_value = json.dumps(data).encode()
    assert bt_client.poll_task(TASK) == (False, [])
    peer[1].read.return_value = json.dumps({**data, **changes}).encode()
    assert bt_client.poll_task(TASK) is None


def test_no_redirect_no_raw_error_and_bounded_read(peer, caplog, capsys):
    factory, response, value = peer
    response.status = 302
    assert bt_client.poll_task(TASK) is None
    factory.assert_called_once()
    response.read.assert_not_called()
    response.status = 200
    response.read.return_value = json.dumps({
        "error_code": 0, "id": TASK, "done": True, "list": [],
    }).encode() + b" " * (1024 * 1024)
    assert bt_client.poll_task(TASK) is None
    assert 0 < response.read.call_args.args[0] < 1024 * 1024
    response.read.side_effect = TimeoutError(value)
    assert bt_client.poll_task(TASK) is None
    assert factory.return_value.close.call_count == 3
    assert value not in caplog.text and value not in "".join(capsys.readouterr())


def test_missing_key_or_invalid_request_never_connects(peer, settings, monkeypatch):
    assert bt_client.poll_task(TASK + "?query") is None
    assert bt_client.create_task(TARGET, 8388, [7, 7], REQUEST) is None
    assert bt_client.create_task(TARGET, 8388, [], REQUEST) is None
    assert bt_client.create_task(TARGET, 8388, SITES, "bad\r\n") is None
    assert bt_client.create_task("example.invalid", 8388, SITES, REQUEST) is None
    assert bt_client.create_task("127.0.0.1", 8388, SITES, REQUEST) is None
    assert bt_client.create_task("ff02::1", 8388, SITES, REQUEST) is None
    monkeypatch.setattr(Path, "open", lambda *_: io.BytesIO(b"\n"))
    assert bt_client.poll_task(TASK) is None
    settings.XRAY_BT_API_KEY_FILE = "relative"
    assert bt_client.poll_task(TASK) is None
    assert peer[0].call_count == 0


def test_encrypted_key_only_decrypts_correct_purpose(settings, monkeypatch):
    from common.crypto import configured_secret_store

    settings.XRAY_BT_API_KEY_FILE = "/run/bt/api-key.enc"
    store = configured_secret_store()
    monkeypatch.setattr("common.crypto.configured_secret_store", lambda **kw: store)
    sample = secrets.token_bytes(44)
    for purpose in ("control.bt.api", "control.other"):
        data = json.dumps(store.encrypt(sample, purpose=purpose)).encode()
        monkeypatch.setattr(Path, "open", lambda *_: io.BytesIO(data))
        if purpose == "control.bt.api":
            assert bt_client._read_key() == sample
        else:
            with pytest.raises(ValueError):
                bt_client._read_key()
