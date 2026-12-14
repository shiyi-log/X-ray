"""仅模拟管理机与受管节点之间的流，不创建监听或真实连接。"""

import errno
import hashlib
import hmac
import ipaddress
import secrets
import socket
import ssl
from unittest.mock import MagicMock

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from apps.nodes import google_probe

_V4 = "192.0.2.9"
_V6 = "2001:db8::9"


def _cipher(password, salt):
    # 用独立的 HKDF 提取和展开步骤核对 AES-128-GCM 帧。
    key = hashlib.md5(password.encode()).digest()
    prk = hmac.digest(salt, key, "sha1")
    return AESGCM(hmac.digest(prk, b"ss-subkey\x01", "sha1")[:16])


class _Peer:
    def __init__(self):
        self.password = secrets.token_urlsafe()
        self.request = bytearray()
        self.sni = None
        self.response = b"HTTP/1.1 204 No Content\r\nServer: test\r\n\r\n"
        self.error = None
        self.sock = MagicMock()
        self.sock.__enter__.return_value = self.sock
        self.sock.sendall.side_effect = self.request.extend
        self.sock.recv.side_effect = self.recv
        self.wire = None

    def recv(self, size):
        if self.wire is None:
            salt = secrets.token_bytes(16)
            cipher = _cipher(self.password, salt)
            self.wire = bytearray(salt)
            for i, data in enumerate([b"hello", self.response[:10], self.response[10:]]):
                for j, part in enumerate([len(data).to_bytes(2), data]):
                    nonce = (2 * i + j).to_bytes(12, "little")
                    self.wire.extend(cipher.encrypt(nonce, part, None))
        # 模拟 TCP 分片，一次只返回部分数据。
        count = min(size, 11)
        result = bytes(self.wire[:count])
        del self.wire[:count]
        return result

    def wrap(self, ctx, incoming, outgoing, *, server_hostname):
        self.sni = (ctx.verify_mode, ctx.check_hostname, server_hostname)
        self.incoming, self.outgoing = incoming, outgoing
        return self

    def do_handshake(self):
        if self.error:
            raise self.error
        if self.incoming.read() != b"hello":
            self.outgoing.write(b"client hello")
            raise ssl.SSLWantReadError

    def write(self, data):
        return self.outgoing.write(data)

    def read(self, size):
        if not self.incoming.pending:
            raise ssl.SSLWantReadError
        return self.incoming.read(size)

    def plaintext(self):
        raw = bytes(self.request)
        cipher = _cipher(self.password, raw[:16])
        raw = raw[16:]
        plain = bytearray()
        n = 0
        while raw:
            size = int.from_bytes(cipher.decrypt(n.to_bytes(12, "little"), raw[:18], None))
            end = 18 + size + 16
            plain.extend(cipher.decrypt((n + 1).to_bytes(12, "little"), raw[18:end], None))
            raw = raw[end:]
            n += 2
        return bytes(plain)


@pytest.fixture
def peer(monkeypatch):
    p = _Peer()
    # 测试地址只在此夹具中视为公网地址，替换整个连接过程。
    for family in (ipaddress.IPv4Address, ipaddress.IPv6Address):
        public = property(lambda ip: str(ip) in {_V4, _V6})
        monkeypatch.setattr(family, "is_global", public)
    p.factory = MagicMock(return_value=p.sock)
    monkeypatch.setattr(socket, "socket", p.factory)
    monkeypatch.setattr(ssl.SSLContext, "wrap_bio", lambda ctx, *a, **kw: p.wrap(ctx, *a, **kw))
    return p


@pytest.mark.parametrize(("address", "family"), [(_V4, socket.AF_INET), (_V6, socket.AF_INET6)])
def test_verified_tls_204_only_through_selected_address(peer, address, family):
    status, elapsed = google_probe.probe_google(address, peer.password)
    assert status == "PASSED" and 0 <= elapsed <= 6000
    peer.factory.assert_called_once_with(family, socket.SOCK_STREAM)
    peer.sock.connect.assert_called_once_with((address, 8388))
    assert peer.sni == (ssl.CERT_REQUIRED, True, "www.google.com")
    request = peer.plaintext()
    assert request.startswith(
        b"\x03\x0ewww.google.com\x01\xbbclient helloGET /generate_204 HTTP/1.1\r\n"
    )
    assert b"\r\nHost: www.google.com\r\n" in request
    assert peer.password.encode() not in request
    peer.sock.__exit__.assert_called_once()


@pytest.mark.parametrize("address", [
    "localhost", "127.0.0.1", "10.0.0.1", "::", "::1", "::ffff:127.0.0.1",
    "ff02::1", "224.0.0.1", "fe80::1%lo0", "169.254.169.254", "bad",
])
def test_unusable_input_does_not_open_connection(peer, address):
    assert google_probe.probe_google(address, peer.password) == ("UNAVAILABLE", None)
    assert google_probe.probe_google(_V4, "") == ("UNAVAILABLE", None)
    peer.factory.assert_not_called()


@pytest.mark.parametrize(("cause", "result"), [
    (errno.ENETUNREACH, "UNAVAILABLE"), (errno.EAFNOSUPPORT, "UNAVAILABLE"),
    (errno.EADDRNOTAVAIL, "UNAVAILABLE"), (errno.EHOSTUNREACH, "UNAVAILABLE"),
    (errno.ECONNREFUSED, "FAILED"), (errno.ETIMEDOUT, "FAILED"),
])
def test_connect_errors_no_retry_or_disclosure(peer, cause, result, caplog):
    peer.sock.connect.side_effect = OSError(cause, peer.password)
    assert google_probe.probe_google(_V6, peer.password) == (result, None)
    assert peer.password not in caplog.text
    peer.factory.assert_called_once()
    peer.sock.connect.assert_called_once()
    peer.sock.__exit__.assert_called_once()


@pytest.mark.parametrize("response", [
    b"HTTP/1.1 200 OK\r\n\r\n", b"HTTP/1.1 302 Found\r\n\r\n", b"HTTP/1.1 2040 invalid\r\n\r\n",
    b"HTTP/1.1 204 missing terminator", b"HTTP/1.1 204 OK\r\nX: " + b"a" * 9000 + b"\r\n\r\n",
])
def test_bad_or_incomplete_response_rejected(peer, response):
    peer.response = response
    assert google_probe.probe_google(_V4, peer.password) == ("FAILED", None)


@pytest.mark.parametrize("failure", ["certificate", "mac", "eof", "timeout"])
def test_failure_is_sanitized_and_closes_socket(peer, failure, caplog):
    if failure == "certificate":
        peer.error = ssl.SSLCertVerificationError(ssl.SSL_ERROR_SSL, peer.password)
    if failure == "mac":
        peer.wire = bytearray(secrets.token_bytes(64))
    if failure == "eof":
        peer.wire = bytearray()
    if failure == "timeout":
        peer.sock.recv.side_effect = TimeoutError(peer.password)
    assert google_probe.probe_google(_V4, peer.password) == ("FAILED", None)
    assert peer.password not in caplog.text
    peer.sock.__exit__.assert_called_once()


def test_deadline_is_shared_by_all_reads(peer, monkeypatch):
    clock = MagicMock()
    clock.monotonic.side_effect = (float(t) for t in range(100))
    monkeypatch.setattr(google_probe, "time", clock)
    assert google_probe.probe_google(_V4, peer.password) == ("FAILED", None)
    assert peer.sock.recv.call_count < 6
    assert all(0 < call.args[0] <= 6 for call in peer.sock.settimeout.call_args_list)


@pytest.mark.parametrize("size", [0, 0x4000, 0xFFFF])
def test_invalid_authenticated_length_rejected_before_payload(peer, size):
    salt = secrets.token_bytes(16)
    cipher = _cipher(peer.password, salt)
    peer.wire = bytearray(salt + cipher.encrypt(bytes(12), size.to_bytes(2), None))
    assert google_probe.probe_google(_V4, peer.password) == ("FAILED", None)
    assert peer.sock.recv.call_count == 4


def test_wire_budget_limits_tls_handshake_input(peer):
    stream = google_probe._ProbeStream(peer.sock, peer.password, float("inf"))
    with pytest.raises(OSError):
        stream._read(128 * 1024 + 1)
    peer.sock.recv.assert_not_called()


def test_local_unexpected_error_not_attributed_to_remote(peer, caplog):
    peer.error = RuntimeError(peer.password)
    assert google_probe.probe_google(_V4, peer.password) == ("UNAVAILABLE", None)
    assert peer.password not in caplog.text
