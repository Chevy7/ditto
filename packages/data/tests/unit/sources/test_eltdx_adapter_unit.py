"""Unit tests for eltdx guards, client pool circuit breaker, and intraday adapter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.errors import DataValidationError, SourceFetchError
from ditto_data.sources.eltdx import (
    EldtxCircuitOpenError,
    EldtxClientPool,
    EldtxIntradayAdapter,
    calibrate_etf_price_scale,
    clean_trade_batch_to_df,
    from_eltdx_symbol,
    normalize_and_split_5m_bars,
    to_eltdx_symbol,
)

CST = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class _FakeBar:
    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume_wire_value: float
    volume_lots: float
    amount: float


@dataclass(frozen=True)
class _FakeQuoteLevel:
    price: float
    volume: int


class _FakeTradeBatch:
    def __init__(self, cols: dict[str, tuple[object, ...]]) -> None:
        self._cols = cols

    def to_columns(
        self, names: tuple[str, ...] | None = None
    ) -> dict[str, tuple[object, ...]]:
        if names is None:
            return dict(self._cols)
        return {name: self._cols[name] for name in names}


def test_symbol_bidirectional_conversion_and_validation() -> None:
    assert to_eltdx_symbol("000001.SZ") == "sz000001"
    assert to_eltdx_symbol("510300.SH") == "sh510300"
    assert to_eltdx_symbol("920002.BJ") == "bj920002"
    assert to_eltdx_symbol("000300.SH") == "sh000300"
    assert to_eltdx_symbol("sh510300") == "sh510300"

    assert from_eltdx_symbol("sz000001") == "000001.SZ"
    assert from_eltdx_symbol("sh510300") == "510300.SH"
    assert from_eltdx_symbol("bj920002") == "920002.BJ"
    assert from_eltdx_symbol("510300.SH") == "510300.SH"

    for bad in ("", "AAPL", "hk00700", "12345.SH", "000001.US"):
        with pytest.raises(DataValidationError):
            to_eltdx_symbol(bad)


def test_l1_etf_price_scale_self_calibration_10x_1x_and_fail_closed() -> None:
    # eltdx==3.3.8 10x ETF payload -> auto-scale by 0.1 and flag
    scale_10x, scaled_10x = calibrate_etf_price_scale(
        [40.60, 40.67, 40.70],
        asset_class="etf",
        ref_price=4.067,
        symbol="510300.SH",
    )
    assert scale_10x == pytest.approx(0.1)
    assert scaled_10x is True

    # Future upstream fix returning 1.0x ETF payload -> seamlessly untouched
    scale_1x, scaled_1x = calibrate_etf_price_scale(
        [4.060, 4.067, 4.070],
        asset_class="etf",
        ref_price=4.067,
        symbol="510300.SH",
    )
    assert scale_1x == pytest.approx(1.0)
    assert scaled_1x is False

    # Normal equity payload
    scale_eq, scaled_eq = calibrate_etf_price_scale(
        [11.20, 11.25],
        asset_class="stock",
        ref_price=11.15,
        symbol="000001.SZ",
    )
    assert scale_eq == pytest.approx(1.0)
    assert scaled_eq is False

    # Fail-closed when post-calibration ratio is outside [0.5, 2.0]
    with pytest.raises(DataValidationError, match="outside"):
        calibrate_etf_price_scale(
            [100.0, 102.0],
            asset_class="etf",
            ref_price=4.0,
            symbol="510300.SH",
        )
    with pytest.raises(DataValidationError, match="outside"):
        calibrate_etf_price_scale(
            [1.0, 1.1],
            asset_class="etf",
            ref_price=4.0,
            symbol="510300.SH",
        )
    with pytest.raises(DataValidationError, match="outside"):
        calibrate_etf_price_scale(
            [110.0, 112.0],
            asset_class="stock",
            ref_price=11.0,
            symbol="000001.SZ",
        )


def test_clean_trade_batch_strips_status_5_after_hours_and_normalizes_units() -> None:
    batch = _FakeTradeBatch(
        {
            "time_label": ("09:20", "09:25", "09:31", "15:00", "15:05", "15:06"),
            "time_minutes": (560, 565, 571, 900, 905, 906),
            "price": (40.50, 40.60, 40.70, 40.80, 40.80, 40.80),
            "volume": (50, 100, 200, 100, 500, 300),
            "order_count": (1, 10, 20, 15, 5, 3),
            "status_raw": (8, 2, 0, 1, 5, 0),
            "side": ("auction", "neutral", "buy", "sell", "status_5", "buy"),
            "event_kind": (
                "auction_snapshot",
                "opening_match",
                "trade",
                "trade",
                "trade",
                "trade",
            ),
        }
    )
    df, scale = clean_trade_batch_to_df(
        batch,
        trade_date=date(2026, 12, 11),
        asset_class="etf",
        ref_price=4.067,
        symbol="510300.SH",
    )
    assert scale == pytest.approx(0.1)
    # 09:20 auction_snapshot (status=8), 15:05 status_5, and 15:06 (>15:00) stripped!
    assert df["time_label"].to_list() == ["09:25", "09:31", "15:00"]
    assert df["price"].to_list() == pytest.approx([4.06, 4.07, 4.08])
    # Volume converted from hands (100, 200, 100) -> shares (10_000, 20_000, 10_000)
    assert df["volume"].to_list() == pytest.approx([10_000.0, 20_000.0, 10_000.0])
    assert df["amount"].to_list() == pytest.approx([40_600.0, 81_400.0, 40_800.0])


def test_shifted_session_evidence_applies_before_the_live_split() -> None:
    previous = datetime(2026, 12, 24, 13, 10, tzinfo=CST)
    first = datetime(2026, 12, 25, 9, 40, tzinfo=CST)
    stamps = [previous + timedelta(minutes=i * 5) for i in range(24)]
    stamps.extend([first, first + timedelta(minutes=5)])
    bars = [_FakeBar(t, 4.00, 4.02, 3.99, 4.006, 1000.0, 10.0, 4006.0) for t in stamps]
    closed, forming = normalize_and_split_5m_bars(
        bars, now_cst=first - timedelta(minutes=2)
    )
    assert closed["bar_end"].to_list()[-2:] == [
        previous.replace(hour=15, minute=0),
        first.replace(minute=35),
    ]
    assert forming is not None
    assert forming["bar_end"].to_list() == [first]
    assert forming["volume"].sum() == 1000


def test_bad_close_is_removed_before_cache_or_live_split() -> None:
    start = datetime(2026, 12, 25, 9, 35, tzinfo=CST)
    bars = [
        _FakeBar(
            start + timedelta(minutes=d), 4.00, 4.02, 3.99, 4.006, 1000.0, 10.0, 4006.0
        )
        for d in (0, 5, 7)
    ]
    closed, forming = normalize_and_split_5m_bars(
        bars, now_cst=start + timedelta(minutes=5)
    )
    assert closed.height == 2
    assert forming is None


def test_normalize_and_split_5m_bars_separates_in_progress_bars() -> None:
    now_cst = datetime(2026, 12, 11, 10, 4, 0, tzinfo=CST)
    bars = [
        _FakeBar(
            time=datetime(2026, 12, 11, 9, 30, tzinfo=CST),
            open=10.0,
            high=10.0,
            low=10.0,
            close=10.0,
            volume_wire_value=0.0,  # placeholder bar -> stripped
            volume_lots=0.0,
            amount=0.0,
        ),
        _FakeBar(
            time=datetime(2026, 12, 11, 9, 35, tzinfo=CST),
            open=10.0,
            high=10.2,
            low=9.9,
            close=10.1,
            volume_wire_value=150_000.0,
            volume_lots=1500.0,
            amount=1_515_000.0,
        ),
        _FakeBar(
            time=datetime(2026, 12, 11, 10, 0, tzinfo=CST),
            open=10.1,
            high=10.3,
            low=10.0,
            close=10.2,
            volume_wire_value=120_000.0,
            volume_lots=1200.0,
            amount=1_224_000.0,
        ),
        _FakeBar(
            time=datetime(2026, 12, 11, 10, 5, tzinfo=CST),
            open=10.2,
            high=10.25,
            low=10.15,
            close=10.22,
            volume_wire_value=40_000.0,
            volume_lots=400.0,
            amount=408_800.0,
        ),
    ]
    closed, in_progress = normalize_and_split_5m_bars(bars, now_cst=now_cst)
    assert closed.height == 2
    assert closed["bar_end"].to_list() == [
        datetime(2026, 12, 11, 9, 35, tzinfo=CST),
        datetime(2026, 12, 11, 10, 0, tzinfo=CST),
    ]
    assert closed["volume"].to_list() == pytest.approx([150_000.0, 120_000.0])
    assert in_progress is not None
    assert in_progress.height == 1
    assert in_progress["bar_end"].to_list() == [
        datetime(2026, 12, 11, 10, 5, tzinfo=CST)
    ]


def test_eltdx_client_pool_lazy_circuit_breaker_and_lifecycle_close() -> None:
    created: list[SimpleNamespace] = []
    closed_count = 0
    now_mono = [100.0]

    def _factory() -> SimpleNamespace:
        def _close() -> None:
            nonlocal closed_count
            closed_count += 1

        client = SimpleNamespace(close=_close, id=len(created))
        created.append(client)
        return client

    settings = DataSourceSettings(
        eltdx_pool_size=2,
        eltdx_circuit_breaker_threshold=2,
        eltdx_circuit_breaker_cooldown_seconds=60.0,
    )
    pool = EldtxClientPool(
        settings=settings,
        client_factory=_factory,
        monotonic_clock=lambda: now_mono[0],
    )
    # Strictly lazy: no client created at init
    assert len(created) == 0

    # DataValidationError must NOT trip circuit breaker
    with pytest.raises(DataValidationError):
        pool.execute(
            lambda _c: (_ for _ in ()).throw(
                DataValidationError("bad scale", source="eltdx")
            )
        )
    assert pool.health_snapshot()["consecutive_failures"] == 0
    assert pool.health_snapshot()["circuit_open"] is False

    # 2 consecutive transport failures trip the 60s circuit breaker
    for _ in range(2):
        with pytest.raises(SourceFetchError):
            pool.execute(lambda _c: (_ for _ in ()).throw(TimeoutError("7709 timeout")))
    assert pool.health_snapshot()["circuit_open"] is True

    # While open, executes fail immediately without invoking callback
    called = False

    def _should_not_run(_c: object) -> str:
        nonlocal called
        called = True
        return "ok"

    with pytest.raises(EldtxCircuitOpenError):
        pool.execute(_should_not_run)
    assert called is False

    # Advance past 60s cooldown -> half-open probe succeeds and resets circuit
    now_mono[0] += 61.0
    assert pool.execute(lambda _c: "recovered") == "recovered"
    assert pool.health_snapshot()["circuit_open"] is False
    assert pool.health_snapshot()["consecutive_failures"] == 0

    # Clean lifecycle close is idempotent
    pool.close()
    pool.close()
    assert closed_count == len(created)
    assert len(created) >= 1


def test_eltdx_adapter_end_to_end_bars_quotes_and_etf_auction() -> None:
    calls: dict[str, list[object]] = {"snapshots": []}

    class _StubClient:
        def __init__(self) -> None:
            self.bars = SimpleNamespace(get=self._get_bars)
            self.quotes = SimpleNamespace(get_snapshots=self._get_snapshots)
            self.helpers = SimpleNamespace(
                full_quotes=self._full_quotes,
                auction_data=self._auction_data,
                market_stat=self._market_stat,
                latest_suspended=lambda: [SimpleNamespace(full_code="sz000002")],
                latest_st=lambda: [SimpleNamespace(full_code="sh600001")],
            )
            self.minutes = SimpleNamespace(volume_comparison=self._vol_cmp)
            self.trades = SimpleNamespace(
                all_history_batch=self._hist_ticks,
                all_today_batch=self._today_ticks,
            )

        def _get_bars(self, code: str, **kwargs: object) -> SimpleNamespace:
            assert code == "sh510300"
            assert kwargs["period"] == "5m"
            assert kwargs["adjust"] == "none"
            assert kwargs["bar_time"] == "end"
            return SimpleNamespace(
                bars=(
                    _FakeBar(
                        datetime(2026, 12, 11, 9, 35, tzinfo=CST),
                        4.05,
                        4.07,
                        4.04,
                        4.06,
                        50_000.0,
                        500.0,
                        203_000.0,
                    ),
                )
            )

        def _get_snapshots(
            self, codes: list[str], *, on_missing: str = "raise"
        ) -> list[SimpleNamespace]:
            calls["snapshots"].append((tuple(codes), on_missing))
            return [
                SimpleNamespace(
                    full_code="sh510300",
                    last_price=4.08,
                    pre_close_price=4.06,
                    open_price=4.065,
                    high_price=4.09,
                    low_price=4.05,
                    change_pct=(4.08 - 4.06) / 4.06 * 100.0,
                    total_hand=2000,
                    amount=816_000.0,
                    inside_dish=900,
                    outer_disc=1100,
                )
            ]

        def _full_quotes(self, codes: list[str]) -> list[SimpleNamespace]:
            assert codes == ["sh510300"]
            return [
                SimpleNamespace(
                    full_code="sh510300",
                    last_price=4.08,
                    pre_close_price=4.06,
                    open_price=4.065,
                    high_price=4.09,
                    low_price=4.05,
                    change_pct=0.4926,
                    total_hand=2000,
                    amount=816_000.0,
                    inside_dish=900,
                    outer_disc=1100,
                    buy_levels=(_FakeQuoteLevel(4.079, 50),),
                    sell_levels=(_FakeQuoteLevel(4.081, 60),),
                )
            ]

        def _auction_data(self, code: str, **kwargs: object) -> SimpleNamespace:
            assert code == "sh510300"
            return SimpleNamespace(
                code=code,
                trading_date=date(2026, 12, 11),
                pre_close_price=4.06,
                open_price=40.70,  # 10x ETF bug!
                open_volume=1000,  # hands
                open_amount=4_070_000.0,
                open_change_rate=902.46,
                series=SimpleNamespace(
                    points=(
                        SimpleNamespace(
                            time_label="09:20:00",
                            time_seconds=9 * 3600 + 20 * 60,
                            price=40.65,
                            matched_volume=800,
                            unmatched_volume=100,
                            unmatched_direction_raw=1,
                        ),
                        SimpleNamespace(
                            time_label="09:25:00",
                            time_seconds=9 * 3600 + 25 * 60,
                            price=40.70,
                            matched_volume=1000,
                            unmatched_volume=0,
                            unmatched_direction_raw=0,
                        ),
                    )
                ),
            )

        def _market_stat(self) -> SimpleNamespace:
            return SimpleNamespace(
                up_count=3100,
                down_count=1900,
                neutral_count=150,
                suspended_count=30,
                total_count=5180,
                total_amount=980_000_000_000.0,
                total_volume=850_000_000.0,
                total_market_cap=85_000_000_000_000.0,
                limit_up_count=65,
                limit_down_count=5,
            )

        def _vol_cmp(self, code: str) -> SimpleNamespace:
            return SimpleNamespace(
                points=(
                    SimpleNamespace(
                        index=0,
                        time_label="09:31",
                        previous_day_cumulative_volume=1000.0,
                        current_day_cumulative_volume=1500.0,
                    ),
                )
            )

        def _hist_ticks(self, code: str, trading_date: date) -> _FakeTradeBatch:
            return _FakeTradeBatch(
                {
                    "time_label": ("09:25",),
                    "time_minutes": (565,),
                    "price": (40.70,),
                    "volume": (100,),
                    "order_count": (5,),
                    "status_raw": (2,),
                    "side": ("neutral",),
                    "event_kind": ("opening_match",),
                }
            )

        def _today_ticks(self, code: str) -> _FakeTradeBatch:
            return self._hist_ticks(code, date(2026, 12, 11))

        def close(self) -> None:
            pass

    pool = EldtxClientPool(
        settings=DataSourceSettings(),
        client_factory=_StubClient,
    )
    adapter = EldtxIntradayAdapter(
        pool=pool,
        cst_clock=lambda: datetime(2026, 12, 11, 15, 10, tzinfo=CST),
    )

    bars_res = adapter.fetch_5m_bars("510300.SH", count=48)
    assert bars_res.source == "eltdx"
    assert bars_res.closed_bars.height == 1

    quotes = adapter.fetch_batch_quotes(["510300.SH"])
    assert calls["snapshots"] == [(("sh510300",), "skip")]
    assert quotes["510300.SH"].volume_shares == pytest.approx(200_000.0)

    full = adapter.fetch_full_quotes(["510300.SH"])
    assert full["510300.SH"].buy_levels[0].volume_shares == pytest.approx(5_000.0)

    auction = adapter.fetch_auction_data(
        "510300.SH",
        asset_class="etf",
        ref_price=4.06,
    )
    assert auction.scale_normalized == pytest.approx(0.1)
    assert auction.open_price == pytest.approx(4.07)
    assert auction.open_volume_shares == pytest.approx(100_000.0)
    assert auction.open_amount_cny == pytest.approx(407_000.0)
    assert auction.open_change_rate == pytest.approx((4.07 - 4.06) / 4.06, abs=1e-8)
    assert auction.series[0].price == pytest.approx(4.065)

    stat = adapter.fetch_market_stat()
    assert stat.up_count == 3100
    assert stat.limit_up_count == 65

    vc = adapter.fetch_volume_comparison("510300.SH")
    assert len(vc.points) == 1
    assert adapter.fetch_suspended_codes() == frozenset({"000002.SZ"})
    assert adapter.fetch_st_codes() == frozenset({"600001.SH"})
    pool.close()


def test_eltdx_5m_bar_time_end_excludes_inflight_and_preserves_opening_bars() -> None:
    """Regression (#1): eltdx requests bar_time='end' and start-mode converts +5m."""

    from ditto_data.intraday_cache import resample_5m_bars

    now_cst = datetime(2026, 6, 5, 10, 2, 0, tzinfo=CST)
    seen_bar_times: list[object] = []

    class _BarStubClient:
        def __init__(self) -> None:
            self.bars = SimpleNamespace(get=self._get_bars)

        def _get_bars(self, code: str, **kwargs: object) -> SimpleNamespace:
            bar_time = kwargs.get("bar_time")
            seen_bar_times.append(bar_time)
            # Simulate eltdx BarApi.get behavior: "start" gives 09:30..10:00,
            # "end" shifts +5m to 09:35..10:05.
            offset = timedelta(minutes=5) if bar_time == "end" else timedelta(0)
            start_times = [
                datetime(2026, 6, 5, 9, 30, tzinfo=CST),
                datetime(2026, 6, 5, 9, 35, tzinfo=CST),
                datetime(2026, 6, 5, 9, 40, tzinfo=CST),
                datetime(2026, 6, 5, 9, 55, tzinfo=CST),
                datetime(2026, 6, 5, 10, 0, tzinfo=CST),  # live [10:00, 10:05)
            ]
            return SimpleNamespace(
                bars=tuple(
                    _FakeBar(
                        time=ts + offset,
                        open=10.0,
                        high=10.2,
                        low=9.9,
                        close=10.1,
                        volume_wire_value=10_000.0,
                        volume_lots=100.0,
                        amount=101_000.0,
                    )
                    for ts in start_times
                )
            )

        def close(self) -> None:
            pass

    pool = EldtxClientPool(
        settings=DataSourceSettings(),
        client_factory=_BarStubClient,
    )
    adapter = EldtxIntradayAdapter(pool=pool, cst_clock=lambda: now_cst)
    fetched = adapter.fetch_5m_bars("000001.SZ", count=10, now_cst=now_cst)
    pool.close()

    assert seen_bar_times == ["end"]
    assert fetched.closed_bars["bar_end"].to_list() == [
        datetime(2026, 6, 5, 9, 35, tzinfo=CST),
        datetime(2026, 6, 5, 9, 40, tzinfo=CST),
        datetime(2026, 6, 5, 9, 45, tzinfo=CST),
        datetime(2026, 6, 5, 10, 0, tzinfo=CST),
    ]
    assert fetched.in_progress_bar is not None
    assert fetched.in_progress_bar["bar_end"].to_list() == [
        datetime(2026, 6, 5, 10, 5, tzinfo=CST)
    ]

    # Resampling first 3 closed bars (09:35..09:45) preserves 100% of opening volume.
    bars_15m = resample_5m_bars(fetched.closed_bars.head(3), "15m")
    assert bars_15m.height == 1
    assert bars_15m["bar_end"].to_list() == [datetime(2026, 6, 5, 9, 45, tzinfo=CST)]
    assert bars_15m["volume"].sum() == pytest.approx(30_000.0)

    # Explicit bar_time="start" conversion shifts start-stamped bars to bar_end.
    start_bars = [
        _FakeBar(
            time=datetime(2026, 6, 5, 9, 30, tzinfo=CST),
            open=10.0,
            high=10.2,
            low=9.9,
            close=10.1,
            volume_wire_value=10_000.0,
            volume_lots=100.0,
            amount=101_000.0,
        ),
        _FakeBar(
            time=datetime(2026, 6, 5, 10, 0, tzinfo=CST),
            open=10.1,
            high=10.3,
            low=10.0,
            close=10.2,
            volume_wire_value=5_000.0,
            volume_lots=50.0,
            amount=51_000.0,
        ),
    ]
    closed_s, in_flight_s = normalize_and_split_5m_bars(
        start_bars,
        now_cst=now_cst,
        bar_time="start",
    )
    assert closed_s["bar_end"].to_list() == [datetime(2026, 6, 5, 9, 35, tzinfo=CST)]
    assert in_flight_s is not None
    assert in_flight_s["bar_end"].to_list() == [datetime(2026, 6, 5, 10, 5, tzinfo=CST)]


@pytest.mark.parametrize("bad", [None, -1, float("inf"), float("nan"), True, "0"])
def test_intraday_invalid_revision_is_a_gap_not_a_zero_or_stale_bar(
    bad: object,
) -> None:
    start = datetime(2026, 12, 25, 9, 35, tzinfo=CST)
    base = {"open": 4.0, "high": 4.1, "low": 3.9, "close": 4.0}
    bars = [
        SimpleNamespace(**base, time=start, volume_wire_value=103, amount=412),
        SimpleNamespace(**base, time=start, volume_wire_value=103, amount=bad),
        SimpleNamespace(
            **base, time=start + timedelta(minutes=5), volume_lots=2, amount=0
        ),
        SimpleNamespace(
            **base, time=start + timedelta(minutes=10), volume_wire_value=bad, amount=1
        ),
        SimpleNamespace(
            **base, time=start + timedelta(minutes=15), volume_wire_value=100
        ),
    ]
    closed, forming = normalize_and_split_5m_bars(
        bars, now_cst=start + timedelta(minutes=5)
    )
    assert closed.select("bar_end", "volume", "amount").rows() == [
        (start + timedelta(minutes=5), 200, 0)
    ]
    assert forming is None


def test_daily_bars_preserve_wire_shares_lots_and_zeros_but_skip_invalid_days() -> None:
    start = datetime(2026, 12, 1, tzinfo=CST)
    raw: list[dict[str, object]] = [
        {"volume_wire_value": 103, "volume_lots": 1, "amount": 412},
        {"volume_lots": 2, "amount": 800},
        {"volume_wire_value": 0, "amount": 0},
        {"volume_wire_value": 100},
        {"amount": 100},
        {"volume_lots": 1e308, "amount": 100},
        {"volume_wire_value": 10**400, "amount": 100},
    ]
    for bad in (-1, float("nan"), float("inf"), True, "1"):
        raw.append({"volume_wire_value": bad, "volume_lots": 1, "amount": 100})
        raw.append({"volume_wire_value": 100, "amount": bad})
    bars = [
        SimpleNamespace(
            time=start + timedelta(days=i), open=4, high=4, low=4, close=4, **fields
        )
        for i, fields in enumerate(raw)
    ]

    # The last observation of a day is authoritative even if unusable.
    bars.insert(
        0, SimpleNamespace(time=start + timedelta(days=3), volume_lots=1, amount=400)
    )
    bars.insert(0, SimpleNamespace(time=start, volume_lots=5, amount=2000))

    class DailyClient:
        def __init__(self) -> None:
            self.bars = SimpleNamespace(get=self.get)

        def get(self, code: str, **kwargs: object) -> SimpleNamespace:
            assert kwargs["period"] == "1d"
            return SimpleNamespace(bars=bars)

        def close(self) -> None:
            pass

    pool = EldtxClientPool(settings=DataSourceSettings(), client_factory=DailyClient)
    try:
        got = EldtxIntradayAdapter(pool=pool).fetch_daily_bars(
            "510300.SH", count=len(bars)
        )
    finally:
        pool.close()
    assert [(b.trade_date, b.volume_shares, b.amount_cny) for b in got] == [
        (date(2026, 12, 1), 103, 412),
        (date(2026, 12, 2), 200, 800),
        (date(2026, 12, 3), 0, 0),
    ]
