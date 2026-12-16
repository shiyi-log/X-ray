"""宝塔 TCP 测点结果仅保留可识别的连通性和毫秒值。"""

from ipaddress import ip_address


def _site(node_id: int, row: dict) -> dict:
    status = "UNAVAILABLE"
    latency = None
    state = row.get("status")
    success = row.get("success")
    if "success" in row and type(success) is not bool:
        return {"node_id": node_id, "status": status, "latency_ms": None}
    error = row.get("error")
    if isinstance(error, dict) and error.get("code") == "TCP_IPV4_UNAVAILABLE":
        return {"node_id": node_id, "status": status, "latency_ms": None}
    if (state in ("success", "succeeded") and success is not False) or (
        state is None and success is True
    ):
        if error is not None or row.get("open") is False:
            return {"node_id": node_id, "status": status, "latency_ms": None}
        status = "PASSED"
        value = row.get("latency_ms")
        if type(value) in (float, int) and 0 <= value <= 300_000:
            latency = round(value)
        elif state == "succeeded" and row.get("open") is True:
            # TCP 结果的 connect 为微秒，展示统一使用毫秒。
            micros = row.get("connect")
            if type(micros) is int and 0 <= micros <= 300_000_000:
                latency = round(micros / 1000)
    elif (state == "failed" and success is not True) or (state is None and success is False):
        status = "FAILED"
    return {"node_id": node_id, "status": status, "latency_ms": latency}


def summarize(requested: list[int], accepted: list[int], rows: list) -> tuple[str, list[dict]]:
    # 官方约定排除项追加在末尾，不能把测点不可调度认作入口不可达。
    assigned = {}
    for slot, row in zip(accepted, rows, strict=False):
        if not isinstance(row, dict):
            continue
        node_id = row.get("node_id", slot)
        if type(node_id) is int and node_id in accepted:
            assigned[node_id] = row if node_id not in assigned else {}
    sites = [_site(n, assigned.get(n, {})) for n in requested]
    states = {s["status"] for s in sites}
    if states == {"PASSED"}:
        status = "PASSED"
    elif states == {"FAILED"}:
        status = "FAILED"
    elif "PASSED" in states:
        status = "PARTIAL"
    else:
        status = "UNAVAILABLE"
    return status, sites


def _connection_failure(error: object) -> bool:
    """只在内存中识别明确的连接错误，不能把上游或测点故障计作入口故障。"""
    if not isinstance(error, dict):
        return False
    code = error.get("code")
    message = error.get("message", "")
    if not isinstance(code, str) or not code or not isinstance(message, str):
        return False
    code = code.strip().upper().replace("-", "_")
    if code in {
        "ETIMEDOUT", "ECONNREFUSED", "ECONNRESET", "EHOSTUNREACH", "ENETUNREACH",
        "TCP_TIMEOUT", "TCP_CONNECT_TIMEOUT", "TCP_CONNECT_REFUSED", "TCP_CONNECT_RESET",
        "CONNECT_TIMEOUT", "CONNECT_REFUSED", "CONNECT_RESET", "CONNECTION_TIMEOUT",
        "CONNECTION_REFUSED", "CONNECTION_RESET", "HOST_UNREACHABLE", "NETWORK_UNREACHABLE",
        "TCP_CONNECTION_TIMEOUT", "TCP_CONNECTION_REFUSED", "TCP_CONNECTION_RESET",
        "CONNECTION_TIMED_OUT", "TCP_NETWORK_UNREACHABLE", "TCP_HOST_UNREACHABLE",
    }:
        return True
    if code not in {"TCP_ERROR", "TCP_FAILED", "TCP_CONNECT_FAILED", "CONNECT_FAILED", "TIMEOUT"}:
        return False
    return message.strip().lower().endswith((
        "connection refused", "connection timed out", "connection reset by peer",
        "network is unreachable", "no route to host", "i/o timeout",
        "连接超时", "连接被拒绝", "拒绝连接", "连接重置", "主机不可达", "网络不可达",
    ))


def _matches_target(row: dict, address: str, port: int) -> bool:
    try:
        ip = ip_address(address)
    except ValueError:
        return False
    host = f"[{address}]" if ip.version == 6 else address
    family = str(row.get("ip_family", ip.version)).lower()
    if family == "dual":
        # 测点能力并非目标地址族。仅在请求和应答都能对应本次 IP 时接纳。
        if row.get("host") is None or row.get("response_ip") != address:
            return False
        family = str(ip.version)
    return (
        row.get("host", address) in (address, f"{host}:{port}")
        and row.get("response_ip") in (None, "", address)
        and str(row.get("port", port)) == str(port)
        and family in (str(ip.version), f"v{ip.version}", f"ipv{ip.version}")
    )


def recovery_evidence(
    requested: list[int], accepted: list[int], rows: list, address: str, port: int,
    *, single_site: bool = False,
) -> str:
    """自动停启与解除故障锁都要求整轮测点逐一确认，不使用展示用的槽位推断。"""
    # 仅山西双测点交替策略允许单点判定，多测点配置不能因部分受理自动降级。
    if single_site is True:
        if requested not in ([11], [12]):
            return "UNAVAILABLE"
    elif len(requested) < 2:
        return "UNAVAILABLE"
    if (
        not isinstance(rows, list) or len(requested) != len(accepted) or len(rows) != len(requested)
        or any(type(site) is not int or not site for site in requested + accepted)
        or len(set(requested)) != len(requested) or set(requested) != set(accepted)
    ):
        return "UNAVAILABLE"
    pending = set(requested)
    states = set()
    for row in rows:
        if not isinstance(row, dict):
            return "UNAVAILABLE"
        site = row.get("node_id")
        error_code = row.get("error_code", 0)
        if (
            type(site) is not int or site not in pending or not _matches_target(row, address, port)
            or type(error_code) is not int or error_code != 0
            or row.get("status") not in ("success", "succeeded", "failed")
        ):
            return "UNAVAILABLE"
        pending.remove(site)
        status = _site(site, row)["status"]
        opened = row.get("open")
        if opened is not None and opened is not (status == "PASSED"):
            return "UNAVAILABLE"
        error = row.get("error")
        if error is not None:
            if status != "FAILED" or not isinstance(error, dict):
                return "UNAVAILABLE"
            # 实测失败回执的说明由测点生成，不依赖说明文本来匹配目标。
            if error.get("code") == "TCP_CONNECT_FAILED" and "connect" in row:
                duration = row["connect"]
                if (
                    row.get("response_ip") != address or row.get("host") is None
                    or type(duration) is not int or not 0 < duration <= 300_000_000
                ):
                    return "UNAVAILABLE"
            elif not _connection_failure(error):
                return "UNAVAILABLE"
        # 仅有任务失败状态无法排除测点自身异常，不能据此发起停机。
        if status == "FAILED" and opened is not False and error is None:
            return "UNAVAILABLE"
        states.add(status)
    return states.pop() if len(states) == 1 else "UNAVAILABLE"
