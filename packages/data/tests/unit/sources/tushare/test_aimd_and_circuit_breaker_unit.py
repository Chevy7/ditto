"""Unit & chaos tests for G6A AIMD concurrency, circuit breaker & tiered retries."""

from __future__ import annotations

import time

import httpx
import pytest
from ditto_data.config import DataSourceSettings
from ditto_data.sources.base import (
    SourceAuthenticationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.sources.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
)
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.transport.aimd_limiter import (
    AIMDCongestionController,
    CriticalityTier,
    get_tushare_transport_telemetry,
    reset_shared_tushare_telemetry,
    tushare_criticality_tier,
    tushare_lane_cap,
)


def _settings(*, fetch_lanes: int = 8) -> DataSourceSettings:
    return DataSourceSettings(tushare_token="test-token", fetch_lanes=fetch_lanes)


def _ok_response(val: str = "20260601") -> httpx.Response:
    return httpx.Response(
        200,
        json={"code": 0, "data": {"fields": ["cal_date"], "items": [[val]]}},
    )


def test_aimd_halves_on_congestion_and_recovers_after_30_healthy_successes() -> None:
    """MD halves effective_limit on congestion; AI increments after 30 successes."""
    aimd = AIMDCongestionController(max_limit=8, ai_window=30)
    assert aimd.effective_limit == 8

    # First congestion: 8 -> 4; second: 4 -> 2; third: 2 -> 1; floor stays 1
    assert aimd.on_congestion(reason="429") == 4
    assert aimd.on_congestion(reason="timeout") == 2
    assert aimd.on_congestion(reason="disconnect") == 1
    assert aimd.on_congestion(reason="disconnect") == 1

    # 29 successes: not yet incremented
    for _ in range(29):
        aimd.on_success(0.05)
    assert aimd.effective_limit == 1

    # 30th healthy success increments 1 -> 2
    aimd.on_success(0.05)
    assert aimd.effective_limit == 2

    # High P95 latency (>2.5x baseline) suppresses additive increase
    for _ in range(30):
        aimd.on_success(0.50)
    assert aimd.effective_limit == 2

    # Healthy latency resumes additive increase up to ceiling
    for _ in range(60):
        aimd.on_success(0.04)
    assert aimd.effective_limit >= 3
    snap = aimd.snapshot()
    assert snap.max_limit == 8
    assert snap.effective_limit == aimd.effective_limit


def test_circuit_breaker_closed_open_half_open_closed_and_reopen() -> None:
    """60s window >=10 samples & >=60% failures -> OPEN -> HALF_OPEN -> CLOSED."""
    now = [100.0]
    opened_reasons: list[str] = []
    cb = CircuitBreaker(
        window_seconds=60.0,
        min_samples=10,
        failure_rate_threshold=0.60,
        cooldown_seconds=30.0,
        clock=lambda: now[0],
        on_open=opened_reasons.append,
    )

    # 4 successes + 5 failures = 9 samples (<10): remains CLOSED
    for _ in range(4):
        assert cb.before_request() is False
        cb.record_success()
    for _ in range(5):
        assert cb.before_request() is False
        cb.record_transient_failure(reason="503")
    assert cb.snapshot().state == "closed"

    # 10th sample is a failure -> 6/10 = 60% -> OPEN!
    assert cb.before_request() is False
    cb.record_transient_failure(reason="503")
    assert cb.snapshot().state == "open"
    assert len(opened_reasons) == 1

    # During 30s cooldown, requests are rejected immediately
    with pytest.raises(CircuitOpenError) as exc_info:
        cb.before_request()
    assert exc_info.value.details["failure_code"] == "UPSTREAM_CIRCUIT_OPEN"
    assert exc_info.value.details["retryable"] is False

    # After 30s cooldown -> HALF_OPEN allows 1 probe, blocks concurrent second request
    now[0] += 30.1
    assert cb.before_request() is True
    with pytest.raises(CircuitOpenError):
        cb.before_request()

    # Probe fails -> re-OPENs with fresh 30s cooldown and notifies listener
    cb.record_transient_failure(is_probe=True, reason="still down")
    assert cb.snapshot().state == "open"
    assert len(opened_reasons) == 2

    # Wait another 30s -> HALF_OPEN probe succeeds -> CLOSED
    now[0] += 30.1
    assert cb.before_request() is True
    cb.record_success(is_probe=True)
    snap = cb.snapshot()
    assert snap.state == "closed"
    assert snap.window_failures == 0


def test_circuit_breaker_ignores_stale_inflight_and_does_not_retrigger_open() -> None:
    """Concurrent failures fire on_open once; stale flights cannot hijack HALF_OPEN."""
    now = [100.0]
    opened: list[str] = []
    cb = CircuitBreaker(
        window_seconds=60.0,
        min_samples=10,
        failure_rate_threshold=0.60,
        cooldown_seconds=30.0,
        clock=lambda: now[0],
        on_open=opened.append,
    )
    for _ in range(10):
        cb.record_transient_failure(reason="503")
    assert cb.snapshot().state == "open"
    assert len(opened) == 1

    # Concurrent in-flight failures must NOT re-fire on_open or extend cooldown
    now[0] += 10.0
    for _ in range(5):
        cb.record_transient_failure(is_probe=False, reason="late 503")
    assert len(opened) == 1
    assert cb.snapshot().cooldown_remaining_seconds == pytest.approx(20.0, abs=0.1)

    # Enter HALF_OPEN with active probe; stale pre-OPEN responses must be ignored
    now[0] += 20.5
    assert cb.before_request() is True
    cb.record_success(is_probe=False)
    assert cb.snapshot().state == "half_open"
    with pytest.raises(CircuitOpenError):
        cb.before_request()
    cb.record_transient_failure(is_probe=False, reason="stale")
    assert cb.snapshot().state == "half_open"

    # Only the real probe closes the breaker
    cb.record_success(is_probe=True)
    assert cb.snapshot().state == "closed"


def test_aimd_recovers_under_multilane_load_excluding_queue_wait(respx_mock) -> None:
    """Latency timer excludes semaphore queue wait so AIMD climbs back from 1."""

    def respond(_request: httpx.Request) -> httpx.Response:
        time.sleep(0.005)
        return _ok_response("20260602")

    respx_mock.post("http://api.tushare.pro").mock(side_effect=respond)
    client = TushareClient(settings=_settings(fetch_lanes=6))
    # Force AIMD to 1 via congestion
    client.aimd_controller.on_congestion(reason="429")
    client.aimd_controller.on_congestion(reason="429")
    client.aimd_controller.on_congestion(reason="429")
    assert client.aimd_controller.effective_limit == 1

    items = [str(i) for i in range(36)]
    results = client.query_each(
        items,
        lambda lane, _item: lane.query("trade_cal", "cal_date", limit=1, offset=0),
    )
    assert len(results) == 36
    assert client.aimd_controller.effective_limit >= 2


def test_tushare_client_crosses_20s_fault_window_and_halves_aimd_on_429_and_disconnect(
    respx_mock, fake_time
) -> None:
    """429 & RemoteProtocolError halve AIMD and survive a >20s fault window."""
    started = time.time()

    def respond(request: httpx.Request) -> httpx.Response:
        elapsed = time.time() - started
        if elapsed < 10.0:
            return httpx.Response(429, text="Too Many Requests")
        if elapsed < 22.0:
            raise httpx.RemoteProtocolError("Server disconnected", request=request)
        return _ok_response("20260602")

    respx_mock.post("http://api.tushare.pro").mock(side_effect=respond)
    client = TushareClient(settings=_settings(fetch_lanes=8))

    with tushare_criticality_tier("C0"):
        df = client.query("trade_cal", "cal_date", limit=1, offset=0)

    assert df.height == 1
    # Survived >20s fault window via C0 backoff (1.5 + 4 + 9 + 18 = 32.5s+)
    assert time.time() - started >= 22.0
    # AIMD halved on congestion from 8 down to <= 2
    assert client.aimd_controller.effective_limit <= 2
    assert client.circuit_breaker.snapshot().last_24h_transient_retries >= 3


@pytest.mark.parametrize(
    ("status_code", "json_body", "expected_exc"),
    [
        (401, None, SourceAuthenticationError),
        (403, None, SourceAuthenticationError),
        (200, {"code": 2002, "msg": "token invalid"}, SourceAuthenticationError),
        (
            200,
            {"code": 50101, "msg": "抱歉\uff0c您每天最多访问该接口10000次"},
            SourceRateLimitError,
        ),
        (200, {"code": 50101, "msg": "daily quota exceeded"}, SourceRateLimitError),
        (
            200,
            {"code": 403, "msg": "权限不足" + " " * 350 + "每天最多访问该接口10000次"},
            SourceRateLimitError,
        ),
        (
            200,
            {"code": 50101, "msg": "权限不足" + " " * 350 + "IP超限"},
            SourceRateLimitError,
        ),
        (
            200,
            {"code": 50101, "msg": "x" * 301 + "Daily Quota exceeded"},
            SourceRateLimitError,
        ),
        (
            200,
            {"code": 50101, "msg": "IP超限\uff0c请勿多IP调用"},
            SourceRateLimitError,
        ),
    ],
)
def test_hard_failures_execute_zero_retries_and_do_not_penalize_aimd(
    respx_mock,
    fake_time,
    status_code: int,
    json_body: dict[str, object] | None,
    expected_exc: type[Exception],
) -> None:
    """401/403/daily quota/IP errors fail with 0 retries and no AIMD drop."""
    if json_body is not None:
        route = respx_mock.post("http://api.tushare.pro").respond(
            status_code, json=json_body
        )
    else:
        route = respx_mock.post("http://api.tushare.pro").respond(status_code)

    client = TushareClient(settings=_settings(fetch_lanes=6))
    with tushare_criticality_tier("C0"), pytest.raises(expected_exc):
        client.query("daily", "ts_code", limit=1, offset=0)

    assert route.call_count == 1
    assert client.aimd_controller.effective_limit == 6
    assert client.circuit_breaker.snapshot().last_24h_transient_retries == 0


@pytest.mark.parametrize(
    ("tier", "expected_attempts"),
    [("C0", 6), ("C1", 5), ("C2", 4), ("C3", 3)],
)
def test_criticality_tiers_apply_exact_retry_attempt_budgets(
    respx_mock,
    fake_time,
    tier: CriticalityTier,
    expected_attempts: int,
) -> None:
    """C0..C3 criticality tiers enforce 6/5/4/3 attempt budgets respectively."""
    route = respx_mock.post("http://api.tushare.pro").respond(503, text="Bad Gateway")
    client = TushareClient(settings=_settings(fetch_lanes=4))
    with (
        tushare_criticality_tier(tier),
        pytest.raises(SourceFetchError),
    ):
        client.query("daily", "ts_code", limit=1, offset=0)
    assert route.call_count == expected_attempts


def test_shared_telemetry_and_lane_cap_context(respx_mock) -> None:
    """share_limiter=True exposes process telemetry and respects lane caps."""
    reset_shared_tushare_telemetry(max_limit=6)
    try:
        respx_mock.post("http://api.tushare.pro").respond(
            200,
            json={"code": 0, "data": {"fields": ["cal_date"], "items": [["20260602"]]}},
        )
        client = TushareClient(settings=_settings(fetch_lanes=6), share_limiter=True)
        with tushare_lane_cap(2):
            df = client.query("trade_cal", "cal_date", limit=1, offset=0)
        assert df.height == 1
        snap = get_tushare_transport_telemetry()
        assert snap.configured_fetch_lanes == 6
        assert snap.effective_fetch_lanes == 6
        assert snap.circuit_breaker_state == "closed"
    finally:
        reset_shared_tushare_telemetry(max_limit=8)


def test_minute_limit_after_public_message_cut_still_uses_retry_budget(
    respx_mock, fake_time
) -> None:
    route = respx_mock.post("http://api.tushare.pro").respond(
        200,
        json={
            "code": 50101,
            "msg": "权限不足" + " " * 350 + "每分钟最多访问该接口120次",
        },
    )
    client = TushareClient(settings=_settings(fetch_lanes=4))
    with tushare_criticality_tier("C3"), pytest.raises(SourceRateLimitError):
        client.query("daily", "ts_code", limit=1, offset=0)
    assert route.call_count == 3
