"""Unit tests for Tier-2.5 intraday cache, resampler, LRU, and Tier-3 live store."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.errors import AdjustmentFactorMissingError, SourceFetchError
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    IntradayBarCacheStore,
    IntradayTickCacheStore,
    apply_qfq_adjustment,
    prune_intraday_cache,
    resample_5m_bars,
)
from ditto_data.intraday_cache.protocols import (
    BARS_5M_SCHEMA,
    TICKS_SCHEMA,
    IntradayBarFetchResult,
    IntradayFallbackPeriod,
    IntradayPeriod,
    IntradayTickFetchResult,
    LiveAuctionData,
    LiveBatchQuote,
    LiveFullQuote,
    LiveMarketStat,
    LiveVolumeComparison,
    OrderBookLevel,
    align_5m_session_ends,
)
from ditto_platform.foundation.concurrency import FileLockManager

CST = ZoneInfo("Asia/Shanghai")


def _full_day_5m_bars(day: date, *, base_price: float = 10.0) -> pl.DataFrame:
    """Build all 48 standard A-share closed 5m bars for one trading day."""
    rows: list[dict[str, object]] = []
    idx = 0
    for start_h, start_m in ((9, 30), (13, 0)):
        cursor = datetime(day.year, day.month, day.day, start_h, start_m, tzinfo=CST)
        for _ in range(24):
            cursor = cursor + timedelta(minutes=5)
            o = round(base_price + idx * 0.02, 4)
            h = round(o + 0.05 + (idx % 3) * 0.01, 4)
            low_px = round(o - 0.03 - (idx % 2) * 0.01, 4)
            c = round(o + 0.015, 4)
            vol = 10_000.0 + idx * 500.0
            amt = round(c * vol, 2)
            rows.append(
                {
                    "bar_end": cursor,
                    "trade_date": day,
                    "open": o,
                    "high": h,
                    "low": low_px,
                    "close": c,
                    "volume": vol,
                    "amount": amt,
                }
            )
            idx += 1
    return pl.DataFrame(rows, schema=BARS_5M_SCHEMA)


def test_incomplete_grid_cannot_borrow_evidence_from_a_later_day() -> None:
    shift = pl.col("bar_end") + pl.duration(minutes=5)
    prior = _full_day_5m_bars(date(2026, 12, 24)).with_columns(shift)
    short = pl.concat([prior.head(23), prior.tail(23)])
    empty = short.clear()
    assert align_5m_session_ends(empty, one_feed=False).equals(empty)
    assert align_5m_session_ends(short, one_feed=True).equals(short)
    later = _full_day_5m_bars(date(2026, 12, 25))
    combined = pl.concat([short, later.with_columns(shift)])
    assert align_5m_session_ends(combined, one_feed=True).equals(
        pl.concat([short, later])
    )


def test_shifted_closed_days_restore_both_sessions_before_as_of_and_resampling(
    tmp_path: Path,
) -> None:
    d1, d2, d3 = date(2026, 12, 23), date(2026, 12, 24), date(2026, 12, 25)
    clean = _full_day_5m_bars(d1)
    regular = pl.concat(
        [
            _full_day_5m_bars(d2, base_price=4.006),
            _full_day_5m_bars(d3, base_price=3.978),
        ]
    )
    shifted = regular.with_columns(pl.col("bar_end") + pl.duration(minutes=5))
    # Same file can hold an earlier, correctly labelled session.
    settings = IntradayCacheSettings(cache_dir=tmp_path)
    settings.bars_dir.mkdir()
    path = settings.bars_dir / "510300.parquet"
    pl.concat([clean, shifted]).write_parquet(path)
    original = path.read_bytes()

    class NoNetwork:
        def fetch_5m_bars(
            self, symbol: str, *, count: int = 800, now_cst: datetime | None = None
        ) -> IntradayBarFetchResult:
            raise AssertionError(symbol)

    store = IntradayBarCacheStore(
        settings=settings,
        primary_source=NoNetwork(),
        cst_clock=lambda: datetime(2026, 12, 26, 8, tzinfo=CST),
    )
    for day in [d1, d2, d3]:
        expected = pl.concat([clean, regular]).filter(pl.col("trade_date") <= day)
        buckets: tuple[IntradayPeriod, ...] = ("5m", "15m", "60m", "120m")
        for bucket in buckets:
            result = store.get_bars(
                instrument_id=510300,
                symbol="510300.SH",
                period=bucket,
                as_of_date=day,
                refresh=False,
            )
            assert result.bars.drop("is_complete").equals(
                resample_5m_bars(expected, bucket)
            )
            assert result.bars["is_complete"].all()
    assert path.read_bytes() == original
    # 800 cached atoms can start partway into a historical bucket.
    pl.concat([clean.tail(32), shifted]).write_parquet(path)
    truncated = store.get_bars(
        instrument_id=510300,
        symbol="510300.SH",
        period="15m",
        as_of_date=d3,
        refresh=False,
    )
    assert not truncated.bars["is_complete"][0]
    assert truncated.bars["is_complete"][-1]
    assert truncated.freshness_semantics == "intraday_cached_closed"


def test_missing_atomic_close_cannot_finish_a_fifteen_minute_bar() -> None:
    atoms = _full_day_5m_bars(date(2026, 12, 25)).with_columns(
        pl.lit(True).alias("is_complete")
    )
    for index in (45, 46, 47):
        sparse = atoms.filter(pl.col("bar_end") != atoms["bar_end"][index])
        result = resample_5m_bars(sparse, "15m")
        assert result["is_complete"].to_list() == [True] * 15 + [False]


def test_invalid_cached_turnover_does_not_complete_a_bucket(tmp_path: Path) -> None:
    day = date(2026, 12, 25)
    atoms = (
        _full_day_5m_bars(day)
        .head(9)
        .with_columns(
            pl.Series("volume", [100.0] * 6 + [None, -2.0, float("inf")]),
            pl.Series(
                "amount", [0.0, 50.0, None, 30.0, -1.0, float("nan"), 20.0, 2.0, 4.0]
            ),
        )
    )
    settings = IntradayCacheSettings(cache_dir=tmp_path)
    settings.bars_dir.mkdir()
    path = settings.bars_dir / "510300.parquet"
    atoms.write_parquet(path)
    original = path.read_bytes()

    class NoNetwork:
        def fetch_5m_bars(
            self, symbol: str, *, count: int = 800, now_cst: datetime | None = None
        ) -> IntradayBarFetchResult:
            raise AssertionError(symbol)

    store = IntradayBarCacheStore(
        settings=settings,
        primary_source=NoNetwork(),
        cst_clock=lambda: datetime(2026, 12, 26, 8, tzinfo=CST),
    )
    cached = store.read_cached_5m_bars(instrument_id=510300, as_of_date=day)
    assert cached["amount"].to_list() == [0.0, 50.0, 30.0]
    result = store.get_bars(
        instrument_id=510300,
        symbol="510300.SH",
        period="15m",
        as_of_date=day,
        refresh=False,
    )
    assert result.bars.select("volume", "amount", "is_complete").rows() == [
        (200.0, 50.0, False),
        (100.0, 30.0, False),
    ]
    assert path.read_bytes() == original


def test_off_grid_atom_cannot_replace_a_missing_five_minute_close() -> None:
    atoms = (
        _full_day_5m_bars(date(2026, 12, 25))
        .head(3)
        .with_columns(pl.lit(True).alias("is_complete"))
    )
    for delta in [
        timedelta(minutes=3),
        timedelta(seconds=1),
        timedelta(microseconds=1),
    ]:
        malformed = atoms.with_columns(
            pl.when(pl.col("bar_end") == atoms["bar_end"][-1])
            .then(pl.col("bar_end") - delta)
            .otherwise(pl.col("bar_end"))
            .alias("bar_end")
        )
        assert resample_5m_bars(malformed, "15m")["is_complete"].to_list() == [False]
        assert resample_5m_bars(malformed, "5m").height == 2


def test_resample_5m_bars_zero_error_across_all_a_share_sessions() -> None:
    day = date(2026, 12, 11)
    bars_5m = _full_day_5m_bars(day)
    assert bars_5m.height == 48

    bars_15m = resample_5m_bars(bars_5m, "15m")
    assert bars_15m.height == 16
    bar_ends_15m = bars_15m["bar_end"].to_list()
    assert bar_ends_15m[0] == datetime(2026, 12, 11, 9, 45, tzinfo=CST)
    assert bar_ends_15m[7] == datetime(2026, 12, 11, 11, 30, tzinfo=CST)
    assert bar_ends_15m[8] == datetime(2026, 12, 11, 13, 15, tzinfo=CST)
    assert bar_ends_15m[-1] == datetime(2026, 12, 11, 15, 0, tzinfo=CST)
    # First 15m bar matches exact OHLCV of bars 0..2
    first3 = bars_5m.slice(0, 3)
    row0 = bars_15m.row(0, named=True)
    assert row0["open"] == pytest.approx(first3["open"][0])
    assert row0["high"] == pytest.approx(first3["high"].max())
    assert row0["low"] == pytest.approx(first3["low"].min())
    assert row0["close"] == pytest.approx(first3["close"][-1])
    assert row0["volume"] == pytest.approx(first3["volume"].sum())
    assert row0["amount"] == pytest.approx(first3["amount"].sum())

    bars_30m = resample_5m_bars(bars_5m, "30m")
    assert bars_30m.height == 8
    assert bars_30m["volume"].sum() == pytest.approx(bars_5m["volume"].sum())

    bars_60m = resample_5m_bars(bars_5m, "60m")
    assert bars_60m.height == 4
    assert bars_60m["bar_end"].to_list() == [
        datetime(2026, 12, 11, 10, 30, tzinfo=CST),
        datetime(2026, 12, 11, 11, 30, tzinfo=CST),
        datetime(2026, 12, 11, 14, 0, tzinfo=CST),
        datetime(2026, 12, 11, 15, 0, tzinfo=CST),
    ]
    assert bars_60m["volume"].sum() == pytest.approx(bars_5m["volume"].sum())
    assert bars_60m["amount"].sum() == pytest.approx(bars_5m["amount"].sum())

    bars_120m = resample_5m_bars(bars_5m, "120m")
    assert bars_120m.height == 2
    assert bars_120m["bar_end"].to_list() == [
        datetime(2026, 12, 11, 11, 30, tzinfo=CST),
        datetime(2026, 12, 11, 15, 0, tzinfo=CST),
    ]
    morning = bars_5m.slice(0, 24)
    afternoon = bars_5m.slice(24, 24)
    assert bars_120m["open"].to_list() == pytest.approx(
        [morning["open"][0], afternoon["open"][0]]
    )
    assert bars_120m["close"].to_list() == pytest.approx(
        [morning["close"][-1], afternoon["close"][-1]]
    )
    assert bars_120m["volume"].to_list() == pytest.approx(
        [morning["volume"].sum(), afternoon["volume"].sum()]
    )


def test_apply_qfq_adjustment_scales_ohlc_and_fails_closed_on_missing_factor() -> None:
    d1, d2 = date(2026, 12, 10), date(2026, 12, 11)
    bars = pl.concat(
        [
            _full_day_5m_bars(d1, base_price=20.0).head(2),
            _full_day_5m_bars(d2, base_price=10.0).head(2),
        ]
    )
    adjusted = apply_qfq_adjustment(
        bars,
        adj_factors={d1: 1.0, d2: 2.0},
        anchor_date=d2,
    )
    # Day 1 prices scaled by 1.0 / 2.0 = 0.5; Day 2 prices scaled by 2.0 / 2.0 = 1.0
    assert adjusted["open"][0] == pytest.approx(bars["open"][0] * 0.5)
    assert adjusted["close"][2] == pytest.approx(bars["close"][2] * 1.0)
    # Volume/amount untouched
    assert adjusted["volume"].to_list() == pytest.approx(bars["volume"].to_list())

    with pytest.raises(AdjustmentFactorMissingError):
        apply_qfq_adjustment(bars, adj_factors={d2: 2.0}, anchor_date=d2)


def test_bar_cache_never_persists_in_flight_bar_and_truncates_historical_as_of(
    tmp_path: Path,
) -> None:
    d1, d2 = date(2026, 12, 11), date(2026, 12, 14)
    now_cst = datetime(2026, 12, 14, 10, 4, tzinfo=CST)
    closed_all = pl.concat([_full_day_5m_bars(d1), _full_day_5m_bars(d2).head(6)])
    in_flight = _full_day_5m_bars(d2).slice(6, 1)  # 10:05 bar (> 10:04!)

    class _StubBarSource:
        def __init__(self) -> None:
            self.calls = 0

        def fetch_5m_bars(
            self, symbol: str, *, count: int = 800, now_cst: datetime | None = None
        ) -> IntradayBarFetchResult:
            self.calls += 1
            return IntradayBarFetchResult(
                closed_bars=closed_all,
                in_progress_bar=in_flight,
                source="eltdx",
                fetched_at=now_cst or datetime(2026, 12, 14, 10, 4, tzinfo=CST),
            )

    settings = IntradayCacheSettings(cache_dir=tmp_path / "intraday")
    source = _StubBarSource()
    store = IntradayBarCacheStore(
        settings=settings,
        primary_source=source,
        cst_clock=lambda: now_cst,
    )

    resp = store.get_bars(
        instrument_id=510300,
        symbol="510300.SH",
        period="5m",
        adjustment="none",
        refresh=True,
    )
    assert resp.freshness_semantics == "intraday_live_overlay"
    assert resp.bars.height == closed_all.height + 1
    assert resp.bars["is_complete"].to_list()[-1] is False
    assert all(resp.bars["is_complete"].to_list()[:-1])

    # Inspect persisted Parquet directly: strictly closed bars ONLY!
    parquet_path = settings.bars_dir / "510300.parquet"
    assert parquet_path.is_file()
    persisted = pl.read_parquet(parquet_path)
    assert persisted.height == closed_all.height
    max_bar_end = persisted["bar_end"].max()
    assert isinstance(max_bar_end, datetime)
    assert max_bar_end <= now_cst

    # Historical as_of_date hard-truncates at 2026-12-11 15:00+08:00 (zero leak)
    hist = store.get_bars(
        instrument_id=510300,
        symbol="510300.SH",
        period="60m",
        adjustment="none",
        as_of_date=d1,
        refresh=False,
    )
    assert hist.freshness_semantics == "intraday_cached_closed"
    assert hist.bars.height == 4
    assert hist.bars["trade_date"].unique().to_list() == [d1]
    assert hist.bars["bar_end"].max() == datetime(2026, 12, 11, 15, 0, tzinfo=CST)
    assert all(hist.bars["is_complete"].to_list())


def test_bar_cache_singleflight_and_concurrent_per_symbol_atomic_writes(
    tmp_path: Path,
) -> None:
    day = date(2026, 12, 11)
    now_cst = datetime(2026, 12, 11, 15, 10, tzinfo=CST)
    calls_by_symbol: dict[str, int] = {}
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    class _SlowBarSource:
        def fetch_5m_bars(
            self, symbol: str, *, count: int = 800, now_cst: datetime | None = None
        ) -> IntradayBarFetchResult:
            with lock:
                calls_by_symbol[symbol] = calls_by_symbol.get(symbol, 0) + 1
            time.sleep(0.05)
            return IntradayBarFetchResult(
                closed_bars=_full_day_5m_bars(day),
                in_progress_bar=None,
                source="eltdx",
                fetched_at=now_cst or datetime(2026, 12, 11, 15, 10, tzinfo=CST),
            )

    settings = IntradayCacheSettings(cache_dir=tmp_path / "intraday")
    store = IntradayBarCacheStore(
        settings=settings,
        primary_source=_SlowBarSource(),
        cst_clock=lambda: now_cst,
    )

    def _same_symbol_worker(_: int) -> int:
        barrier.wait()
        resp = store.get_bars(
            instrument_id=1,
            symbol="000001.SZ",
            period="15m",
            refresh=True,
        )
        return resp.bars.height

    with ThreadPoolExecutor(max_workers=4) as pool:
        heights = list(pool.map(_same_symbol_worker, range(4)))
    assert heights == [16, 16, 16, 16]
    # Singleflight coalesced all 4 concurrent callers into 1 upstream fetch!
    assert calls_by_symbol["000001.SZ"] == 1

    # Parallel multi-symbol atomic writes succeed cleanly with no temp leftovers
    symbols = [(100 + i, f"60000{i}.SH") for i in range(6)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(
                lambda pair: store.get_bars(
                    instrument_id=pair[0],
                    symbol=pair[1],
                    period="5m",
                    refresh=True,
                ),
                symbols,
            )
        )
    assert all(r.bars.height == 48 for r in results)
    leftovers = list(settings.bars_dir.glob("*.tmp.parquet"))
    assert leftovers == []


def test_bar_cache_circuit_fallback_to_tencent_and_daily_fallback_signal(
    tmp_path: Path,
) -> None:
    day = date(2026, 12, 11)
    now_cst = datetime(2026, 12, 11, 15, 10, tzinfo=CST)
    fallback_15m = resample_5m_bars(_full_day_5m_bars(day), "15m")

    class _FailingPrimary:
        def fetch_5m_bars(
            self, symbol: str, *, count: int = 800, now_cst: datetime | None = None
        ) -> IntradayBarFetchResult:
            raise SourceFetchError("eltdx circuit open", source="eltdx")

    class _TencentFallback:
        def __init__(self, *, fail: bool = False) -> None:
            self.fail = fail

        def fetch_bars(
            self,
            symbol: str,
            *,
            period: IntradayFallbackPeriod,
            count: int = 320,
            now_cst: datetime | None = None,
        ) -> IntradayBarFetchResult:
            if self.fail:
                raise SourceFetchError("tencent down", source="tencent_ifzq")
            return IntradayBarFetchResult(
                closed_bars=fallback_15m,
                in_progress_bar=None,
                source="tencent_ifzq",
                degraded_source="tencent_ifzq",
                is_partial_depth=True,
                fetched_at=now_cst or datetime(2026, 12, 11, 15, 10, tzinfo=CST),
            )

    settings = IntradayCacheSettings(cache_dir=tmp_path / "intraday")
    store_degraded = IntradayBarCacheStore(
        settings=settings,
        primary_source=_FailingPrimary(),
        fallback_source=_TencentFallback(fail=False),
        cst_clock=lambda: now_cst,
    )
    resp = store_degraded.get_bars(
        instrument_id=510300,
        symbol="510300.SH",
        period="15m",
        refresh=True,
    )
    assert resp.degraded_source == "tencent_ifzq"
    assert resp.freshness_semantics == "degraded_tencent_fallback"
    assert resp.fallback_to_daily is False
    assert resp.is_partial_depth is True
    assert resp.bars.height == 16
    # Fallback 15m data must NOT pollute the 5m atomic cache!
    assert not (settings.bars_dir / "510300.parquet").exists()

    # When ALL intraday sources fail -> clean fallback_to_daily signal (never crashes!)
    store_all_down = IntradayBarCacheStore(
        settings=settings,
        primary_source=_FailingPrimary(),
        fallback_source=_TencentFallback(fail=True),
        cst_clock=lambda: now_cst,
    )
    down_resp = store_all_down.get_bars(
        instrument_id=510300,
        symbol="510300.SH",
        period="15m",
        refresh=True,
    )
    assert down_resp.fallback_to_daily is True
    assert down_resp.freshness_semantics == "degraded_daily_fallback"
    assert down_resp.bars.is_empty()
    assert down_resp.degraded_reason is not None


def test_tick_cache_persists_closed_history_only_and_keeps_intraday_memory_only(
    tmp_path: Path,
) -> None:
    d_hist = date(2026, 12, 11)
    d_today = date(2026, 12, 14)
    now_intraday = datetime(2026, 12, 14, 10, 30, tzinfo=CST)

    def _sample_ticks(day: date) -> pl.DataFrame:
        return pl.DataFrame(
            [
                {
                    "trade_date": day,
                    "time_label": "09:31",
                    "time_minutes": 571,
                    "price": 10.5,
                    "volume": 20_000.0,
                    "amount": 210_000.0,
                    "side": "buy",
                    "order_count": 5,
                }
            ],
            schema=TICKS_SCHEMA,
        )

    class _StubTickSource:
        def __init__(self) -> None:
            self.hist_calls = 0
            self.today_calls = 0

        def fetch_history_ticks(
            self,
            symbol: str,
            trade_date: date,
            *,
            asset_class: str = "stock",
            ref_price: float | None = None,
        ) -> IntradayTickFetchResult:
            self.hist_calls += 1
            return IntradayTickFetchResult(
                ticks=_sample_ticks(trade_date),
                scale_normalized=1.0,
                source="eltdx",
                fetched_at=now_intraday,
            )

        def fetch_today_ticks(
            self,
            symbol: str,
            *,
            asset_class: str = "stock",
            ref_price: float | None = None,
        ) -> IntradayTickFetchResult:
            self.today_calls += 1
            return IntradayTickFetchResult(
                ticks=_sample_ticks(d_today),
                scale_normalized=1.0,
                source="eltdx",
                fetched_at=now_intraday,
            )

    settings = IntradayCacheSettings(cache_dir=tmp_path / "intraday")
    source = _StubTickSource()
    tick_store = IntradayTickCacheStore(
        settings=settings,
        source=source,
        cst_clock=lambda: now_intraday,
    )

    # Historical day -> written once, cached immutably on second read
    t1 = tick_store.get_ticks(1, "000001.SZ", d_hist)
    t2 = tick_store.get_ticks(1, "000001.SZ", d_hist)
    assert t1.height == 1
    assert t2.height == 1
    assert source.hist_calls == 1
    assert (settings.ticks_dir / "1" / "2026-12-11.parquet").is_file()

    # Today before 15:05 -> fetched via today_ticks, NEVER persisted to disk
    t_live = tick_store.get_ticks(1, "000001.SZ", d_today)
    assert t_live.height == 1
    assert source.today_calls == 1
    assert not (settings.ticks_dir / "1" / "2026-12-14.parquet").exists()

    # Future date -> fail closed
    with pytest.raises(ValueError, match="future"):
        tick_store.get_ticks(1, "000001.SZ", date(2026, 12, 15))


def test_lazy_lru_eviction_protects_held_symbols_and_skips_when_prune_locked(
    tmp_path: Path,
) -> None:
    settings = IntradayCacheSettings(
        cache_dir=tmp_path / "intraday", max_total_bytes=4096
    )
    settings.bars_dir.mkdir(parents=True, exist_ok=True)
    settings.ticks_dir.mkdir(parents=True, exist_ok=True)
    locks = FileLockManager(settings.locks_dir)

    # 3 files (~2 KiB each -> 6 KiB total > 4 KiB budget):
    # 10 (oldest, PROTECTED), 20 (middle, unprotected), 30 (newest, unprotected)
    f10 = settings.bars_dir / "10.parquet"
    f20 = settings.bars_dir / "20.parquet"
    f30 = settings.bars_dir / "30.parquet"
    for idx, path in enumerate((f10, f20, f30)):
        path.write_bytes(b"x" * 2048)
        ts = 1_700_000_000 + idx * 100
        os.utime(path, (ts, ts))

    # Non-blocking prune skips cleanly when prune.lock is already held
    with locks.acquire("prune", timeout=1.0):
        skipped = prune_intraday_cache(
            settings.cache_dir,
            max_total_bytes=settings.max_total_bytes,
            lock_manager=locks,
            protected_instrument_ids=frozenset({10}),
            blocking=False,
        )
    assert skipped.skipped_due_to_lock is True
    assert f20.exists()

    # Real prune evicts oldest NON-protected (20) while keeping protected (10)!
    report = prune_intraday_cache(
        settings.cache_dir,
        max_total_bytes=settings.max_total_bytes,
        lock_manager=locks,
        protected_instrument_ids=frozenset({10}),
        blocking=False,
    )
    assert report.skipped_due_to_lock is False
    assert report.total_bytes_after <= settings.max_total_bytes
    assert f10.exists()
    assert not f20.exists()
    assert f30.exists()
    # Zero hot-write index file exists anywhere in cache_dir
    assert not list(settings.cache_dir.rglob("*index*.json"))

    # Throttled mtime touch only updates once per interval
    from ditto_data.intraday_cache import touch_mtime_throttled

    initial_mtime = f30.stat().st_mtime
    assert (
        touch_mtime_throttled(
            f30, now_epoch=initial_mtime + 60.0, min_interval_seconds=3600.0
        )
        is False
    )
    assert f30.stat().st_mtime == pytest.approx(initial_mtime, abs=1.0)
    assert (
        touch_mtime_throttled(
            f30, now_epoch=initial_mtime + 3601.0, min_interval_seconds=3600.0
        )
        is True
    )
    assert f30.stat().st_mtime == pytest.approx(initial_mtime + 3601.0, abs=1.0)


def _make_stub_live_source(
    cst_now: list[datetime],
    batch_chunks: list[tuple[str, ...]],
    counts: dict[str, int],
):
    class _StubLiveSource:
        def fetch_batch_quotes(
            self, symbols: Sequence[str]
        ) -> dict[str, LiveBatchQuote]:
            batch_chunks.append(tuple(symbols))
            return {
                sym: LiveBatchQuote(
                    symbol=sym,
                    last_price=10.0,
                    pre_close=9.9,
                    open_price=9.95,
                    high_price=10.1,
                    low_price=9.9,
                    change_rate=1.01,
                    volume_shares=100_000.0,
                    amount_cny=1_000_000.0,
                    inside_dish_shares=40_000.0,
                    outer_disc_shares=60_000.0,
                    fetched_at=cst_now[0],
                )
                for sym in symbols
            }

        def fetch_full_quotes(self, symbols: Sequence[str]) -> dict[str, LiveFullQuote]:
            counts["full"] += 1
            return {
                sym: LiveFullQuote(
                    symbol=sym,
                    last_price=10.0,
                    pre_close=9.9,
                    open_price=9.95,
                    high_price=10.1,
                    low_price=9.9,
                    change_rate=0.0101,
                    volume_shares=100_000.0,
                    amount_cny=1_000_000.0,
                    inside_dish_shares=40_000.0,
                    outer_disc_shares=60_000.0,
                    buy_levels=(OrderBookLevel(9.99, 1000.0, 9990.0),),
                    sell_levels=(OrderBookLevel(10.01, 1000.0, 10010.0),),
                    fetched_at=cst_now[0],
                )
                for sym in symbols
            }

        def fetch_auction_data(
            self,
            symbol: str,
            *,
            trade_date: date | None = None,
            asset_class: str = "stock",
            ref_price: float | None = None,
        ) -> LiveAuctionData:
            counts["auction"] += 1
            frozen = cst_now[0].time().hour > 9 or (
                cst_now[0].time().hour == 9 and cst_now[0].time().minute >= 30
            )
            return LiveAuctionData(
                symbol=symbol,
                trade_date=trade_date or cst_now[0].date(),
                pre_close=10.0,
                open_price=10.1,
                open_volume_shares=50_000.0,
                open_amount_cny=505_000.0,
                open_change_rate=1.0,
                series=(),
                scale_normalized=1.0,
                frozen=frozen,
                fetched_at=cst_now[0],
            )

        def fetch_market_stat(self) -> LiveMarketStat:
            counts["stat"] += 1
            return LiveMarketStat(
                up_count=3000,
                down_count=2000,
                neutral_count=100,
                suspended_count=20,
                total_count=5120,
                total_amount_cny=500_000_000_000.0,
                total_volume_shares=50_000_000_000.0,
                total_market_cap_cny=80_000_000_000_000.0,
                limit_up_count=40,
                limit_down_count=3,
                fetched_at=cst_now[0],
            )

        def fetch_volume_comparison(self, symbol: str) -> LiveVolumeComparison:
            counts["vc"] += 1
            return LiveVolumeComparison(symbol=symbol, points=(), fetched_at=cst_now[0])

        def fetch_suspended_codes(self) -> frozenset[str]:
            counts["susp"] += 1
            return frozenset({"000002.SZ"})

        def fetch_st_codes(self) -> frozenset[str]:
            counts["st"] += 1
            return frozenset({"600001.SH"})

    return _StubLiveSource()


def test_ephemeral_live_store_prefilter_sharding_and_quote_ttls(
    tmp_path: Path,
) -> None:
    mono = [1000.0]
    cst_now = [datetime(2026, 12, 14, 9, 22, 0, tzinfo=CST)]
    batch_chunks: list[tuple[str, ...]] = []
    counts = {"full": 0, "auction": 0, "stat": 0, "vc": 0, "susp": 0, "st": 0}
    cache_dir = tmp_path / "never_created"
    settings = IntradayCacheSettings(cache_dir=cache_dir, max_batch_symbols=50)
    active = frozenset(f"{600000 + i:06d}.SH" for i in range(115))
    store = EphemeralLiveStore(
        settings=settings,
        source=_make_stub_live_source(cst_now, batch_chunks, counts),
        active_symbols_provider=lambda: active,
        monotonic_clock=lambda: mono[0],
        cst_clock=lambda: cst_now[0],
    )

    # Pass 115 listed + 3 delisted/invalid -> filtered & sharded 50+50+15!
    requested = [*sorted(active), "000999.SZ", "600999.SH", "INVALID"]
    assert len(store.get_batch_quotes(requested)) == 115
    assert [len(c) for c in batch_chunks] == [50, 50, 15]
    # Within 3s TTL -> 0 new upstream calls
    mono[0] += 2.0
    assert len(store.get_batch_quotes(requested)) == 115
    assert len(batch_chunks) == 3
    # Past 3s TTL -> refreshes
    mono[0] += 2.0
    assert len(store.get_batch_quotes(requested[:10])) == 10
    assert len(batch_chunks) == 4

    # full_quotes TTL = 5s
    store.get_full_quotes(["600000.SH"])
    mono[0] += 4.0
    store.get_full_quotes(["600000.SH"])
    assert counts["full"] == 1
    mono[0] += 2.0
    store.get_full_quotes(["600000.SH"])
    assert counts["full"] == 2
    assert not cache_dir.exists()


def test_ephemeral_live_store_auction_freeze_and_aux_ttls(
    tmp_path: Path,
) -> None:
    mono = [1000.0]
    cst_now = [datetime(2026, 12, 14, 9, 22, 0, tzinfo=CST)]
    batch_chunks: list[tuple[str, ...]] = []
    counts = {"full": 0, "auction": 0, "stat": 0, "vc": 0, "susp": 0, "st": 0}
    cache_dir = tmp_path / "never_created_aux"
    store = EphemeralLiveStore(
        settings=IntradayCacheSettings(cache_dir=cache_dir),
        source=_make_stub_live_source(cst_now, batch_chunks, counts),
        monotonic_clock=lambda: mono[0],
        cst_clock=lambda: cst_now[0],
    )

    # auction_data TTL = 3s at 09:22, then frozen 09:30+
    store.get_auction_data("600000.SH")
    mono[0] += 4.0
    store.get_auction_data("600000.SH")
    assert counts["auction"] == 2
    cst_now[0] = datetime(2026, 12, 14, 9, 31, 0, tzinfo=CST)
    mono[0] += 4.0
    assert store.get_auction_data("600000.SH").frozen is True
    assert counts["auction"] == 3
    mono[0] += 1000.0
    store.get_auction_data("600000.SH")
    assert counts["auction"] == 3

    # market_stat 10s, volume_comparison 15s, suspended/st 300s
    store.get_market_stat()
    mono[0] += 9.0
    store.get_market_stat()
    assert counts["stat"] == 1
    mono[0] += 2.0
    store.get_market_stat()
    assert counts["stat"] == 2

    store.get_volume_comparison("600000.SH")
    mono[0] += 14.0
    store.get_volume_comparison("600000.SH")
    assert counts["vc"] == 1
    mono[0] += 2.0
    store.get_volume_comparison("600000.SH")
    assert counts["vc"] == 2

    store.get_suspended_codes()
    store.get_st_codes()
    mono[0] += 250.0
    store.get_suspended_codes()
    store.get_st_codes()
    assert (counts["susp"], counts["st"]) == (1, 1)
    mono[0] += 60.0
    store.get_suspended_codes()
    store.get_st_codes()
    assert (counts["susp"], counts["st"]) == (2, 2)
    assert not cache_dir.exists()


@pytest.mark.parametrize("damaged_minute", [None, (10, 0), (15, 0)])
def test_bar_cache_partial_day_does_not_shadow_historical_full_session(
    tmp_path: Path,
    damaged_minute: tuple[int, int] | None,
) -> None:
    """Regression (#11): partial morning cache for day D must refetch on D+3."""
    day_d = date(2026, 6, 5)
    morning_only = _full_day_5m_bars(day_d).head(6)  # 09:35..10:00
    full_day = _full_day_5m_bars(day_d)  # 09:35..15:00 (48 bars)
    clock = [datetime(2026, 6, 5, 10, 0, tzinfo=CST)]

    class _ProgressiveBarSource:
        def __init__(self) -> None:
            self.calls = 0

        def fetch_5m_bars(
            self, symbol: str, *, count: int = 800, now_cst: datetime | None = None
        ) -> IntradayBarFetchResult:
            self.calls += 1
            data = morning_only if self.calls == 1 else full_day
            return IntradayBarFetchResult(
                closed_bars=data,
                in_progress_bar=None,
                source="eltdx",
                fetched_at=now_cst or clock[0],
            )

    settings = IntradayCacheSettings(cache_dir=tmp_path / "intraday")
    source = _ProgressiveBarSource()
    store = IntradayBarCacheStore(
        settings=settings,
        primary_source=source,
        cst_clock=lambda: clock[0],
    )

    # Live morning fetch at 10:00 persists 6 closed morning bars for day_d
    live_resp = store.get_bars(
        instrument_id=1,
        symbol="000001.SZ",
        period="5m",
        refresh=True,
    )
    assert live_resp.bars.height == 6
    assert source.calls == 1

    if damaged_minute:
        bad_end = datetime(2026, 6, 5, *damaged_minute, tzinfo=CST)
        damaged = full_day.with_columns(
            pl.when(pl.col("bar_end") == bad_end)
            .then(None)
            .otherwise(pl.col("amount"))
            .alias("amount")
        )
        # A raw off-grid sample can survive the merge by timestamp. It must
        # neither count as the lost bar nor force every future read online.
        stray = full_day.head(1).with_columns(
            pl.lit(datetime(2026, 6, 5, 10, 2, tzinfo=CST))
            .cast(BARS_5M_SCHEMA["bar_end"])
            .alias("bar_end")
        )
        pl.concat([damaged, stray]).write_parquet(settings.bars_dir / "1.parquet")
        assert store.read_cached_5m_bars(instrument_id=1, as_of_date=day_d).height == 47

    # Advance to D+3 and request historical day_d -> must MISS cache and fetch 48 bars
    clock[0] = datetime(2026, 6, 8, 16, 0, tzinfo=CST)
    hist_resp = store.get_bars(
        instrument_id=1,
        symbol="000001.SZ",
        period="5m",
        as_of_date=day_d,
        refresh=True,
    )
    assert source.calls == 2
    assert hist_resp.cache_hit is False
    assert hist_resp.bars.height == 48
    assert hist_resp.bars["bar_end"].max() == datetime(2026, 6, 5, 15, 0, tzinfo=CST)

    # Subsequent historical read for day_d hits complete EOD cache without refetching
    hist_hit = store.get_bars(
        instrument_id=1,
        symbol="000001.SZ",
        period="5m",
        as_of_date=day_d,
        refresh=True,
    )
    assert source.calls == 2
    assert hist_hit.cache_hit is True
    assert hist_hit.bars.height == 48


def test_bar_and_tick_cache_eviction_reader_toctou_degrades_to_miss(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression (#12): concurrent LRU eviction degrades readers cleanly to miss."""
    day = date(2026, 6, 5)
    now_cst = datetime(2026, 6, 8, 16, 0, tzinfo=CST)
    full_bars = _full_day_5m_bars(day)
    sample_ticks = pl.DataFrame(
        [
            {
                "trade_date": day,
                "time_label": "09:31",
                "time_minutes": 571,
                "price": 10.5,
                "volume": 20_000.0,
                "amount": 210_000.0,
                "side": "buy",
                "order_count": 5,
            }
        ],
        schema=TICKS_SCHEMA,
    )

    class _BarSource:
        def __init__(self) -> None:
            self.calls = 0

        def fetch_5m_bars(
            self, symbol: str, *, count: int = 800, now_cst: datetime | None = None
        ) -> IntradayBarFetchResult:
            self.calls += 1
            return IntradayBarFetchResult(
                closed_bars=full_bars,
                in_progress_bar=None,
                source="eltdx",
                fetched_at=now_cst or datetime(2026, 6, 8, 16, 0, tzinfo=CST),
            )

    class _TickSource:
        def __init__(self) -> None:
            self.calls = 0

        def fetch_history_ticks(
            self,
            symbol: str,
            trade_date: date,
            *,
            asset_class: str = "stock",
            ref_price: float | None = None,
        ) -> IntradayTickFetchResult:
            self.calls += 1
            return IntradayTickFetchResult(
                ticks=sample_ticks,
                scale_normalized=1.0,
                source="eltdx",
                fetched_at=now_cst,
            )

        def fetch_today_ticks(
            self,
            symbol: str,
            *,
            asset_class: str = "stock",
            ref_price: float | None = None,
        ) -> IntradayTickFetchResult:
            return self.fetch_history_ticks(symbol, day)

    settings = IntradayCacheSettings(cache_dir=tmp_path / "intraday")
    bar_src = _BarSource()
    tick_src = _TickSource()
    bar_store = IntradayBarCacheStore(
        settings=settings,
        primary_source=bar_src,
        cst_clock=lambda: now_cst,
    )
    tick_store = IntradayTickCacheStore(
        settings=settings,
        source=tick_src,
        cst_clock=lambda: now_cst,
    )

    # Seed both caches
    bar_store.get_bars(instrument_id=1, symbol="000001.SZ", period="5m", as_of_date=day)
    tick_store.get_ticks(1, "000001.SZ", day)
    assert bar_src.calls == 1
    assert tick_src.calls == 1

    # Simulate prune unlinking the file right between is_file() and pl.read_parquet()
    real_read_parquet = pl.read_parquet
    evicted_once: set[Path] = set()

    def _evicting_read_parquet(source: Path | str) -> pl.DataFrame:
        if isinstance(source, Path) and source not in evicted_once:
            evicted_once.add(source)
            source.unlink(missing_ok=True)
        return real_read_parquet(source)

    monkeypatch.setattr(pl, "read_parquet", _evicting_read_parquet)

    bar_resp = bar_store.get_bars(
        instrument_id=1,
        symbol="000001.SZ",
        period="5m",
        as_of_date=day,
        refresh=True,
    )
    assert bar_resp.bars.height == 48
    assert bar_src.calls == 2

    tick_df = tick_store.get_ticks(1, "000001.SZ", day)
    assert tick_df.height == 1
    assert tick_src.calls == 2

    # Also assert prune skips a symbol whose per-symbol write lock is currently held
    locks = FileLockManager(settings.locks_dir)
    bar_path = settings.bars_dir / "1.parquet"
    assert bar_path.is_file()
    with locks.acquire("bars_1", timeout=1.0):
        report = prune_intraday_cache(
            settings.cache_dir,
            max_total_bytes=0,
            lock_manager=locks,
            blocking=False,
        )
    assert bar_path.is_file()
    assert "bars_5m/1.parquet" not in report.evicted_files
