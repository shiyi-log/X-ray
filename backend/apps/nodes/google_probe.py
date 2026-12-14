"""通过受管 Shadowsocks TCP 入口验证固定 Google HTTPS 204，无直连路径。"""

import errno
import hashlib
import ipaddress
import re
import secrets
import socket
import ssl
import time
from itertools import count

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_HOST = "www.google.com"
_DESTINATION = bytes([3, len(_HOST)]) + _HOST.encode() + (443).to_bytes(2)
_GET = f"GET /generate_204 HTTP/1.1\r\nHost: {_HOST}\r\nConnection: close\r\n\r\n".encode()
_MAX_FRAME = 0x3FFF
_LOCAL_ERRORS = {
    errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL, errno.ENETDOWN,
    errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT, errno.EACCES, errno.EPERM,
    errno.ENOBUFS, errno.EMFILE, errno.ENFILE,
}


def _cipher(key: bytes, salt: bytes, *, sending: bool):
    # SIP004 每个方向独立派生密钥，帧长和内容各消耗一次小端计数器。
    kdf = HKDF(algorithm=hashes.SHA1(), length=16, salt=salt, info=b"ss-subkey")
    aes = AESGCM(kdf.derive(key))
    transform = aes.encrypt if sending else aes.decrypt
    nonces = count()

    def apply(data):
        return transform(next(nonces).to_bytes(12, "little"), data, None)

    return apply


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


class _ProbeStream:
    def __init__(self, sock, password, deadline):
        self.sock = sock
        self.deadline = deadline
        # 固定 aes-128-gcm 的 EVP_BytesToKey 只需要第一组 16 字节。
        self.key = hashlib.md5(password.encode()).digest()
        self.salt = secrets.token_bytes(16)
        self.encrypt = _cipher(self.key, self.salt, sending=True)
        self.decrypt = None
        self.budget = 128 * 1024

    def send(self, data):
        if not data:
            return
        # 首帧携带固定域名与目标端口，由节点解析。后续只转发 TLS 数据。
        prefix = b""
        if self.salt:
            prefix, self.salt = self.salt, None
            data = _DESTINATION + data
        for start in range(0, len(data), _MAX_FRAME):
            frame = data[start:start + _MAX_FRAME]
            packet = prefix + self.encrypt(len(frame).to_bytes(2)) + self.encrypt(frame)
            self.sock.settimeout(_remaining(self.deadline))
            self.sock.sendall(packet)
            prefix = b""

    def _read(self, size):
        self.budget -= size
        if self.budget < 0:
            raise OSError
        data = bytearray()
        while len(data) < size:
            self.sock.settimeout(_remaining(self.deadline))
            part = self.sock.recv(size - len(data))
            if not part:
                raise OSError
            data.extend(part)
        return bytes(data)

    def receive(self):
        if self.decrypt is None:
            self.decrypt = _cipher(self.key, self._read(16), sending=False)
        size = int.from_bytes(self.decrypt(self._read(2 + 16)))
        if not 0 < size <= _MAX_FRAME:
            raise OSError
        return self.decrypt(self._read(size + 16))


def _verified_204(stream, context):
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = context.wrap_bio(incoming, outgoing, server_hostname=_HOST)

    def exchange(action, *args):
        # MemoryBIO 只能经所选节点收发，TLS 校验证书链和目标主机名。
        while True:
            try:
                result = action(*args)
            except ssl.SSLWantReadError:
                stream.send(outgoing.read())
                incoming.write(stream.receive())
            else:
                stream.send(outgoing.read())
                return result

    exchange(tls.do_handshake)
    if exchange(tls.write, _GET) != len(_GET):
        return False
    headers = bytearray()
    while len(headers) < 8192:
        chunk = exchange(tls.read, 8192 - len(headers))
        if not chunk:
            return False
        headers.extend(chunk)
        if b"\r\n\r\n" in headers:
            return bool(re.match(rb"HTTP/1\.[01] 204(?: [^\r\n]*)?\r\n", headers))
    return False


def probe_google(address: str, password: str) -> tuple[str, int | None]:
    """仅接受公网单播 IP。无本地路由或不具备检测条件不判为节点失败。"""
    try:
        if not isinstance(address, str) or not isinstance(password, str) or not password:
            return "UNAVAILABLE", None
        ip = ipaddress.ip_address(address)
        if (
            not ip.is_global or ip.is_multicast or ip.is_reserved or "%" in address
            or (ip.version == 6 and (ip.ipv4_mapped or ip.is_site_local))
        ):
            return "UNAVAILABLE", None
        started = time.monotonic()
        deadline = started + 6
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(_remaining(deadline))
            sock.connect((str(ip), 8388))
            if not _verified_204(_ProbeStream(sock, password, deadline), context):
                return "FAILED", None
            finished = time.monotonic()
            if finished <= deadline:
                return "PASSED", int((finished - started) * 1000)
    except (ssl.SSLError, InvalidTag):
        # TLS 错误号与系统错误号可能重叠，证书错误不能误判为本地网络不可用。
        return "FAILED", None
    except OSError as exc:
        if exc.errno in _LOCAL_ERRORS:
            return "UNAVAILABLE", None
    except Exception:
        # 配置、依赖或本地运行环境异常不写入原始错误信息。
        return "UNAVAILABLE", None
    return "FAILED", None
