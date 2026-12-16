import pytest

from apps.nodes.bt_results import recovery_evidence, summarize


@pytest.mark.parametrize(("row", "status", "ms"), [
    ({"success": True, "latency_ms": 0}, "PASSED", 0),
    ({"status": "success", "latency_ms": 19.6}, "PASSED", 20),
    ({"status": "failed", "latency_ms": 12}, "FAILED", None),
    ({"status": "success", "latency_ms": True}, "PASSED", None),
    ({"status": "done", "latency_ms": 12}, "UNAVAILABLE", None),
    ({"status": 0, "msg": "opaque"}, "UNAVAILABLE", None),
    ({"status": "failed", "success": True}, "UNAVAILABLE", None),
    ({"node_id": 22, "status": "failed"}, "UNAVAILABLE", None),
    ("节点结果", "UNAVAILABLE", None),
])
def test_single_site(row, status, ms):
    assert summarize([7], [7], [row]) == (
        status, [{"node_id": 7, "status": status, "latency_ms": ms}],
    )


def test_accepted_slots_and_exclusions():
    first = {"node_id": 7, "status": "success", "extra": "discard"}
    second = {"node_id": 9, "status": "failed"}
    third = {"node_id": 8, "status": "failed"}
    status, sites = summarize([7, 8, 9], [7, 9], [second, first, third])
    assert status == "PARTIAL"
    assert [s["status"] for s in sites] == ["PASSED", "UNAVAILABLE", "FAILED"]
    assert "discard" not in str(sites)
    assert summarize([7, 8], [7], [{"status": "failed"}, third])[0] == "UNAVAILABLE"
    assert summarize([7, 8], [7, 8], [first, first])[0] == "UNAVAILABLE"


@pytest.mark.parametrize("row", [
    {"status": "success", "success": 0},
    {"status": "failed", "success": "yes"},
    {"status": "failed", "success": None},
    {"status": "error", "success": True},
])
def test_ambiguous_site_is_not_evidence(row):
    assert summarize([7], [7], [row])[0] == "UNAVAILABLE"


def test_completed_tcp_task_with_three_failed_sites():
    """沿用本机实测的失败行结构，数值与错误内容均为合成样本。"""
    requested = [7, 8, 9]
    rows = [
        {
            "node_id": site,
            "status": "failed",
            "connect": 12,
            "total": 13,
            "open": None,
            "error": {"code": "demo", "message": "discard"},
        }
        for site in requested
    ]
    assert summarize(requested, requested, rows) == (
        "FAILED",
        [{"node_id": site, "status": "FAILED", "latency_ms": None} for site in requested],
    )


IP = "192.0.2.10"
SITES = [7, -8]


def _failure(site):
    return {
        "node_id": site, "host": IP, "response_ip": IP, "ip_family": "IPv4", "open": None,
        "status": "failed", "connect": 12, "total": 13,
        "error": {"code": "TCP_CONNECT_TIMEOUT", "message": "timeout"},
    }


def test_recovery_needs_a_complete_unanimous_round():
    rows = [_failure(-8), _failure(7)]
    assert recovery_evidence(SITES, SITES, rows, IP, 8388) == "FAILED"
    rows = [{"node_id": site, "status": "success", "open": True} for site in SITES]
    assert recovery_evidence(SITES, SITES, rows, IP, 8388) == "PASSED"
    assert recovery_evidence([7], [7], [_failure(7)], IP, 8388) == "UNAVAILABLE"
    assert recovery_evidence(SITES, [7], rows, IP, 8388) == "UNAVAILABLE"
    assert recovery_evidence(SITES, SITES, rows[:1], IP, 8388) == "UNAVAILABLE"
    assert recovery_evidence(SITES, SITES, rows + [_failure(4)], IP, 8388) == "UNAVAILABLE"
    assert recovery_evidence([7, 7], [7, 7], [_failure(7)] * 2, IP, 8388) == "UNAVAILABLE"


@pytest.mark.parametrize("change", [
    {"node_id": -8}, {"node_id": None}, {"node_id": "7"}, {"node_id": 77},
    {"host": "192.0.2.11"}, {"host": IP + ":22"}, {"response_ip": "192.0.2.11"},
    {"port": 22}, {"ip_family": "IPv6"}, {"open": True}, {"success": True},
    {"status": "unknown"}, {"status": "success", "open": True, "error": None},
    {"error": {"code": "INSUFFICIENT_CREDITS"}}, {"error": {"code": "NODE_OFFLINE"}},
    {"error": "no schedulable node available"}, {"error": {"code": False}},
    {"error_code": 503},
])
def test_recovery_rejects_ambiguous_or_unrelated_results(change):
    rows = [_failure(7) | change, _failure(-8)]
    assert recovery_evidence(SITES, SITES, rows, IP, 8388) == "UNAVAILABLE"


def test_recovery_does_not_use_display_slot_fallback():
    rows = [{"status": "failed"} for _ in SITES]
    assert summarize(SITES, SITES, rows)[0] == "FAILED"
    assert recovery_evidence(SITES, SITES, rows, IP, 8388) == "UNAVAILABLE"


@pytest.mark.parametrize("error", [
    {"code": "ECONNREFUSED"}, {"code": "ENETUNREACH"}, {"code": "ETIMEDOUT"},
    {"code": "TCP_CONNECT_FAILED", "message": "dial tcp: i/o timeout"},
    {"code": "TCP_ERROR", "message": "连接被拒绝"},
])
def test_recovery_accepts_confirmed_tcp_errors(error):
    rows = [_failure(site) | {"error": error, "host": IP + ":8388"} for site in SITES]
    assert recovery_evidence(SITES, SITES, rows, IP, 8388) == "FAILED"


@pytest.mark.parametrize("change", [
    {"open": False}, {"open": 1}, {"success": False}, {"error": {"code": "ETIMEDOUT"}},
    {"error_code": False}, {"error_code": "0"},
])
def test_recovery_preserves_lock_for_unconfirmed_success(change):
    rows = [{"node_id": site, "status": "success"} | change for site in SITES]
    assert recovery_evidence(SITES, SITES, rows, IP, 8388) == "UNAVAILABLE"


@pytest.mark.parametrize("site", [11, 12])
def test_single_shanxi_site_requires_explicit_mode_and_matching_receipt(site):
    requested = [site]
    rows = [_failure(site)]
    assert recovery_evidence(requested, requested, rows, IP, 8388) == "UNAVAILABLE"

    def single(accepted, result):
        return recovery_evidence(requested, accepted, result, IP, 8388, single_site=True)

    assert single(requested, rows) == "FAILED"
    assert single(requested, [{"node_id": site, "status": "success"}]) == "PASSED"
    assert single([23 - site], rows) == "UNAVAILABLE"
    assert single(requested, [_failure(23 - site)]) == "UNAVAILABLE"
    assert single(requested, rows * 2) == "UNAVAILABLE"
    assert single(requested, [{"status": "failed"}]) == "UNAVAILABLE"
    assert single(requested, [rows[0] | {"port": 123}]) == "UNAVAILABLE"
    assert single(requested, [rows[0] | {"error": {"code": "NODE_OFFLINE"}}]) == "UNAVAILABLE"


@pytest.mark.parametrize("sites", [[], [7], [11, 12], [11, 11], [-11], [11.0]])
def test_single_mode_rejects_other_site_selections(sites):
    rows = [_failure(site) for site in sites]
    assert recovery_evidence(sites, sites, rows, IP, 8388, single_site=True) == "UNAVAILABLE"


@pytest.mark.parametrize("code", [
    "TCP_CONNECTION_REFUSED", "TCP_CONNECTION_TIMEOUT", "TCP_NETWORK_UNREACHABLE",
    "TCP_HOST_UNREACHABLE", "CONNECTION_TIMED_OUT",
])
def test_tcp_connection_failure_variants(code):
    rows = [_failure(site) | {"error": {"code": code}} for site in SITES]
    assert recovery_evidence(SITES, SITES, rows, IP, 8388) == "FAILED"


@pytest.mark.parametrize("sites", [[11], SITES])
@pytest.mark.parametrize("extra", [{}, {"open": None}, {"open": None, "error": None}])
def test_status_alone_cannot_restart(sites, extra):
    rows = [{"node_id": site, "status": "failed", **extra} for site in sites]
    assert recovery_evidence(
        sites, sites, rows, IP, 8388, single_site=len(sites) == 1,
    ) == "UNAVAILABLE"
    for row in rows:
        row["open"] = False
    assert recovery_evidence(
        sites, sites, rows, IP, 8388, single_site=len(sites) == 1,
    ) == "FAILED"


@pytest.mark.parametrize("family", ["dual", "ipv4"])
def test_shanxi_receipt_matches_reported_ip_and_tcp_state(family):
    row = {
        "node_id": 11, "host": IP, "response_ip": IP, "ip_family": family,
        "status": "succeeded", "open": True, "connect": 95050,
    }

    def evidence(sample):
        return recovery_evidence([11], [11], [sample], IP, 8388, single_site=True)

    assert summarize([11], [11], [row]) == (
        "PASSED", [{"node_id": 11, "status": "PASSED", "latency_ms": 95}],
    )
    assert evidence(row) == "PASSED"
    failure = row | {
        "status": "failed", "open": None, "connect": 8000912,
        "error": {"code": "TCP_CONNECT_FAILED", "message": "合成测点错误"},
    }
    assert evidence(failure) == "FAILED"
    for change in (
        {"host": "192.0.2.90"}, {"response_ip": ""}, {"connect": 0}, {"connect": True},
        {"error": {"code": "TCP_IPV4_UNAVAILABLE"}}, {"open": True},
    ):
        assert evidence(failure | change) == "UNAVAILABLE"
    unknown = failure | {"error": {"code": "TCP_IPV4_UNAVAILABLE"}}
    assert summarize([11], [11], [unknown])[0] == "UNAVAILABLE"
