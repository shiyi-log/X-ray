"""宝塔开放 API 的 TCP 任务。仅在 Worker 发起请求时读取密钥。"""

import json
import re
from contextlib import closing
from http.client import HTTPSConnection
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlencode

from django.conf import settings

_TASK_PATH = "/api/v1/open-api/tasks/tcp"
_TASK_ID = re.compile(
    r"(?:v[1-9][0-9]{0,2}-)?[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
)
_MAX_BODY = 256 * 1024


def _read_key() -> bytes:
    source = Path(settings.XRAY_BT_API_KEY_FILE)
    if not source.is_absolute():
        return b""
    with source.open("rb") as stream:
        if source.suffix != ".enc":
            return stream.read(1025)
        from common.crypto import configured_secret_store

        store = configured_secret_store(allow_development_fallback=False)
        return store.decrypt(json.loads(stream.read(4097)), purpose="control.bt.api")


def _request(method: str, path: str, params: dict, headers: dict) -> dict | None:
    try:
        data = _read_key()
        key = data.strip().decode("ascii")
        if len(data) > 1024 or not key or not key.isprintable() or " " in key:
            return None

        # 官方接口只支持查询参数鉴权。固定主机、直接使用 HTTPS，拒绝重定向和调试输出。
        with closing(HTTPSConnection("t.bt.cn", timeout=5)) as conn:
            conn.set_debuglevel(0)
            query = urlencode({"key": key, **params})
            conn.request(
                method, f"{path}?{query}", headers={"Accept": "application/json", **headers},
            )
            with closing(conn.getresponse()) as response:
                if response.status != 200:
                    return None
                body = response.read(_MAX_BODY + 1)
        if len(body) > _MAX_BODY:
            return None
        payload = json.loads(body)
        if isinstance(payload, dict) and type(payload.get("error_code")) is int:
            if payload["error_code"] == 0:
                return payload
    except Exception:
        # 传输异常可能携带完整请求路径，不向任务日志、结果或调用方传播。
        return None
    return None


def create_task(
    address: str, port: int, node_ids: list[int], idempotency_key: str,
) -> tuple[str, list[int]] | None:
    """返回受理的任务编号和测点顺序，拒绝不完整或相互矛盾的受理回执。"""
    if (
        not isinstance(address, str) or "%" in address
        or type(port) is not int or not 1 <= port <= 65535
        or not node_ids or any(type(n) is not int or not n for n in node_ids)
        or len(set(node_ids)) != len(node_ids)
        or not isinstance(idempotency_key, str)
        or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", idempotency_key)
    ):
        return None
    try:
        ip = ip_address(address)
    except ValueError:
        return None
    if not ip.is_global or ip.is_multicast:
        return None
    response = _request(
        "POST", _TASK_PATH,
        {"host": address, "port": port, "node_ids": ",".join(map(str, node_ids))},
        {"X-Idempotency-Key": idempotency_key},
    )
    data = response.get("data") if response else None
    if not isinstance(data, dict):
        return None
    task_id = data.get("id")
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        return None
    excluded = data.get("excluded_nodes", [])
    if not isinstance(excluded, list) or type(data.get("max_node")) is not int:
        return None
    accepted = node_ids.copy()
    for item in excluded:
        node_id = item.get("node_id") if isinstance(item, dict) else None
        if type(node_id) is not int or node_id not in accepted:
            return None
        accepted.remove(node_id)
    if not accepted or len(accepted) != data["max_node"]:
        return None
    return task_id, accepted


def poll_task(task_id: str) -> tuple[bool, list] | None:
    """单次查询同一任务，尚未完成时允许测点列表为空。"""
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        return None
    response = _request("GET", f"{_TASK_PATH}/{task_id}", {}, {})
    if not response or response.get("id") != task_id:
        return None
    done = response.get("done")
    rows = response.get("list")
    if done is False and rows is None:
        return False, []
    if not isinstance(done, bool) or not isinstance(rows, list):
        return None
    return done, rows
