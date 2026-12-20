"""Unit tests for intraday session gate, adj-factor reader, and lake helpers."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import cast

import polars as pl
import pytest
from ditto_application.queries.intraday.session import (
    SHANGHAI_TZ,
    LakeAdjFactorReader,
    _dataset_for_meta,
    _opt_pos_float,
    bars_df_to_domain,
    default_cst_now,
    evaluate_live_session_gate,
    map_bar_freshness,
    read_daily_reference_metrics,
    read_day_ohlc_from_lake,
    resolve_instruments_by_ids_or_symbols,
    ticks_df_to_domain,
    to_cst,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow


class _FakeLake:
    def __init__(
        self,
        frames: dict[str, pl.DataFrame] | None = None,
        *,
        raise_err: Exception | None = None,
    ) -> None:
        self._frames = frames or {}
        self._raise_err = raise_err

    def query(self, dataset_key: str, **_kwargs: object) -> pl.DataFrame:
        if self._raise_err is not None:
            raise self._raise_err
        return self._frames.get(dataset_key, pl.DataFrame())


def _seed_store(tmp_path: Path) -> ReferenceStore:
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2001, 8, 27),
                is_active=True,
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=201,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board="ETF",
                list_date=date(2012, 5, 28),
                is_active=True,
                price_limit_rate=0.10,
            ),
        ]
    )
    return store


def test_session_clock_freshness_and_live_gate_all_states(tmp_path: Path) -> None:
    """Verify to_cst, map_bar_freshness, and all 5 market session gate states."""
    assert default_cst_now().tzinfo == SHANGHAI_TZ
    naive = datetime(2026, 6, 15, 10, 0)
    assert to_cst(naive).tzinfo == SHANGHAI_TZ

    assert map_bar_freshness("intraday_cached_closed") == "intraday_cached_non_pit"
    assert map_bar_freshness("ephemeral_live") == "intraday_live_ephemeral"
    assert map_bar_freshness("degraded_tencent_fallback") == "degraded_tencent_fallback"

    store = _seed_store(tmp_path)
    # Historical clock mode
    g_hist = evaluate_live_session_gate(
        store,
        now_cst=datetime(2026, 6, 15, 10, 0, tzinfo=SHANGHAI_TZ),
        clock_mode="historical",
    )
    assert (g_hist.allow_live_network, g_hist.market_session) == (False, "HISTORICAL")

    # Past as_of_date
    g_past = evaluate_live_session_gate(
        store,
        now_cst=datetime(2026, 6, 15, 10, 0, tzinfo=SHANGHAI_TZ),
        as_of_date=date(2026, 6, 12),
    )
    assert (g_past.allow_live_network, g_past.short_circuit_reason) == (
        False,
        "historical_as_of_date",
    )

    # Non-trading day (Saturday without calendar falls back to weekday check)
    g_wknd = evaluate_live_session_gate(
        store, now_cst=datetime(2026, 6, 13, 10, 0, tzinfo=SHANGHAI_TZ)
    )
    assert (g_wknd.allow_live_network, g_wknd.short_circuit_reason) == (
        False,
        "non_trading_day",
    )

    # Open weekday sessions: PRE_OPEN, LIVE morning, LUNCH_BREAK, LIVE afternoon, CLOSED
    assert (
        evaluate_live_session_gate(
            store, now_cst=datetime(2026, 6, 15, 9, 20, tzinfo=SHANGHAI_TZ)
        ).market_session
        == "PRE_OPEN"
    )
    assert (
        evaluate_live_session_gate(
            store, now_cst=datetime(2026, 6, 15, 10, 0, tzinfo=SHANGHAI_TZ)
        ).market_session
        == "LIVE"
    )
    assert (
        evaluate_live_session_gate(
            store, now_cst=datetime(2026, 6, 15, 12, 0, tzinfo=SHANGHAI_TZ)
        ).market_session
        == "LUNCH_BREAK"
    )
    assert (
        evaluate_live_session_gate(
            store, now_cst=datetime(2026, 6, 15, 14, 0, tzinfo=SHANGHAI_TZ)
        ).market_session
        == "LIVE"
    )
    g_closed = evaluate_live_session_gate(
        store, now_cst=datetime(2026, 6, 15, 16, 0, tzinfo=SHANGHAI_TZ)
    )
    assert (g_closed.allow_live_network, g_closed.market_session) == (False, "CLOSED")


def test_lake_adj_factor_reader_daily_metrics_and_day_ohlc(tmp_path: Path) -> None:
    """Exercise adj factor reading, daily ref metrics, day OHLC, and fallback paths."""
    store = _seed_store(tmp_path)
    stock_meta = store.get_instrument(101)
    etf_meta = store.get_instrument(201)
    assert _dataset_for_meta(stock_meta) == "eq_bars_daily"
    assert _dataset_for_meta(etf_meta) == "etf_bars_nav_daily"
    assert _dataset_for_meta(None) == "eq_bars_daily"

    # Lake error -> empty
    err_reader = LakeAdjFactorReader(
        cast(LakeQueryService, _FakeLake(raise_err=FileNotFoundError("no lake"))),
        store,
    )
    assert (
        err_reader.read_adj_factors(
            101, start_date=date(2026, 6, 1), end_date=date(2026, 6, 10)
        )
        == {}
    )

    # Empty frame and missing factor column -> empty
    empty_reader = LakeAdjFactorReader(cast(LakeQueryService, _FakeLake({})), store)
    assert (
        empty_reader.read_adj_factors(
            101, start_date=date(2026, 6, 1), end_date=date(2026, 6, 10)
        )
        == {}
    )
    no_col_reader = LakeAdjFactorReader(
        cast(
            LakeQueryService,
            _FakeLake(
                {"eq_bars_daily": pl.DataFrame({"trade_date": [date(2026, 6, 1)]})}
            ),
        ),
        store,
    )
    assert (
        no_col_reader.read_adj_factors(
            101, start_date=date(2026, 6, 1), end_date=date(2026, 6, 10)
        )
        == {}
    )

    # Valid ETF adj_factor with null/non-positive/NaN skipped & string trade_date parsed
    etf_adj_df = pl.DataFrame(
        {
            "trade_date": ["2026-06-01", "2026-06-02", "2026-06-03", None],
            "adj_factor": [1.25, -1.0, float("nan"), 1.5],
        }
    )
    etf_reader = LakeAdjFactorReader(
        cast(LakeQueryService, _FakeLake({"etf_bars_nav_daily": etf_adj_df})),
        store,
    )
    assert etf_reader.read_adj_factors(
        201, start_date=date(2026, 6, 1), end_date=date(2026, 6, 10)
    ) == {date(2026, 6, 1): pytest.approx(1.25)}

    # read_daily_reference_metrics: error, invalid-only closes, and valid ATR/ADV
    err_m = read_daily_reference_metrics(
        cast(LakeQueryService, _FakeLake(raise_err=OSError("io"))),
        instrument_id=101,
        asset_class="stock",
        as_of_date=date(2026, 6, 10),
    )
    assert err_m.pre_close is None

    bad_m = read_daily_reference_metrics(
        cast(
            LakeQueryService,
            _FakeLake(
                {
                    "eq_bars_daily": pl.DataFrame(
                        {"trade_date": [date(2026, 6, 8)], "close": [0.0]}
                    )
                }
            ),
        ),
        instrument_id=101,
        asset_class="stock",
        as_of_date=date(2026, 6, 10),
    )
    assert bad_m.pre_close is None

    good_m = read_daily_reference_metrics(
        cast(
            LakeQueryService,
            _FakeLake(
                {
                    "eq_bars_daily": pl.DataFrame(
                        {
                            "trade_date": [date(2026, 6, 8), date(2026, 6, 9)],
                            "open": [10.0, 10.2],
                            "high": [10.5, 11.0],
                            "low": [9.8, 10.0],
                            "close": [10.2, 10.8],
                            "pre_close": [None, 10.2],
                            "volume": [1000.0, 2000.0],
                        }
                    )
                }
            ),
        ),
        instrument_id=101,
        asset_class="stock",
        as_of_date=date(2026, 6, 10),
    )
    assert good_m.pre_close == pytest.approx(10.8)
    assert good_m.atr_20 is not None
    assert good_m.adv_20_shares == pytest.approx(1500.0)

    # read_day_ohlc_from_lake: error, empty, exact missing pre_close, prior-only
    assert read_day_ohlc_from_lake(
        cast(LakeQueryService, _FakeLake(raise_err=LookupError("missing"))),
        instrument_id=101,
        asset_class="stock",
        trade_date=date(2026, 6, 10),
    ) == (None, None, None, None, None)
    assert read_day_ohlc_from_lake(
        cast(LakeQueryService, _FakeLake({})),
        instrument_id=101,
        asset_class="stock",
        trade_date=date(2026, 6, 10),
    ) == (None, None, None, None, None)

    ohlc_df = pl.DataFrame(
        {
            "trade_date": [date(2026, 6, 9), date(2026, 6, 10)],
            "open": [10.0, 10.5],
            "high": [10.6, 11.0],
            "low": [9.9, 10.2],
            "close": [10.4, 10.9],
            "pre_close": [None, None],
        }
    )
    pc, o, h, low, c = read_day_ohlc_from_lake(
        cast(LakeQueryService, _FakeLake({"eq_bars_daily": ohlc_df})),
        instrument_id=101,
        asset_class="stock",
        trade_date=date(2026, 6, 10),
    )
    assert (pc, o, h, low, c) == (
        pytest.approx(10.4),
        pytest.approx(10.5),
        pytest.approx(11.0),
        pytest.approx(10.2),
        pytest.approx(10.9),
    )
    assert read_day_ohlc_from_lake(
        cast(LakeQueryService, _FakeLake({"eq_bars_daily": ohlc_df})),
        instrument_id=101,
        asset_class="stock",
        trade_date=date(2026, 6, 11),
    ) == (pytest.approx(10.9), None, None, None, None)
    assert read_day_ohlc_from_lake(
        cast(LakeQueryService, _FakeLake({"eq_bars_daily": ohlc_df})),
        instrument_id=101,
        asset_class="stock",
        trade_date=date(2026, 6, 8),
    ) == (None, None, None, None, None)


def test_opt_float_domain_conversions_and_instrument_resolution(tmp_path: Path) -> None:
    """Exercise _opt_pos_float, bars/ticks domain converters, and symbol resolver."""
    assert _opt_pos_float(True) is None
    assert _opt_pos_float(None) is None
    assert _opt_pos_float("10.0") is None
    assert _opt_pos_float(-5.0) is None
    assert _opt_pos_float(12.3) == pytest.approx(12.3)

    assert bars_df_to_domain(pl.DataFrame()) == ()
    bars_bad_and_good = pl.DataFrame(
        {
            "bar_end": [None, datetime(2026, 6, 15, 9, 35, tzinfo=SHANGHAI_TZ)],
            "trade_date": [date(2026, 6, 15), date(2026, 6, 15)],
            "open": [10.0, 10.0],
            "high": [10.5, 10.5],
            "low": [9.9, 9.9],
            "close": [10.2, 10.2],
            "volume": [100.0, 100.0],
            "amount": [1020.0, 1020.0],
        }
    )
    assert len(bars_df_to_domain(bars_bad_and_good)) == 1

    assert ticks_df_to_domain(pl.DataFrame()) == ()
    ticks_df = pl.DataFrame(
        {
            "trade_date": [None, date(2026, 6, 15)],
            "time_label": ["09:30", "09:31"],
            "time_minutes": [570, 571],
            "price": [10.0, 10.1],
            "volume": [100.0, 200.0],
            "amount": [1000.0, 2020.0],
            "side": ["buy", "sell"],
        }
    )
    assert len(ticks_df_to_domain(ticks_df)) == 1

    store = _seed_store(tmp_path)
    resolved = resolve_instruments_by_ids_or_symbols(
        store,
        instrument_ids=[101, 101],
        symbols=["  ", "NO_SUCH_SYM", "600519.SH", "510300.SH"],
    )
    assert [r.instrument_id for r in resolved] == [101, 201]
