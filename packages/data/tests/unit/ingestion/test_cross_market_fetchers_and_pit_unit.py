"""Unit & PIT tests for 37-table cross-market lake, fetchers & PIT alignment."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.fetchers.crypto import fetch_crypto_bar_daily_range
from ditto_data.ingestion.fetchers.futures import (
    CnFuturesSpec,
    GlobalFuturesSpec,
    fetch_fut_cn_bar_daily_range,
    fetch_fut_global_bar_daily_range,
)
from ditto_data.ingestion.fetchers.indices_futures import (
    derive_index_futures_basis_from_cn_bars,
    fetch_index_global_range,
)
from ditto_data.ingestion.fetchers.macro_fx import (
    CrossMarketFetchOptions,
    clean_fx_commodity_weekend_noise,
    fetch_commodity_spot_bar_daily_range,
    fetch_fx_bar_daily_range,
)
from ditto_data.ingestion.waves import WAVE_DEFINITIONS
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.contracts import LAKE_FIELD_CONTRACTS
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import LAKE_SCHEMAS, empty_lake_frame
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.binance import BINANCE_VISION_BASE_URL, BinanceVisionClient
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.twelvedata import TWELVEDATA_BASE_URL, TwelveDataClient
from ditto_data.sources.yahoo import YAHOO_CHART_BASE_URL, YahooChartClient
from ditto_features.panel.schema_dictionary import build_field_to_dataset_map
from ditto_kernel.lake_alignment import EvaluationSpine
from ditto_kernel.query_clock import ClockPhase, QueryClock


def _seed_calendar(
    store: ReferenceStore,
    start: date,
    end: date,
    *,
    closed_days: set[date] | None = None,
) -> None:
    closed = closed_days or set()
    rows: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        is_open = cur.weekday() < 5 and cur not in closed
        rows.append((cur, is_open))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", rows)


def _yahoo_chart_json(
    *,
    symbol: str,
    bars: list[tuple[date, float, float, float, float, float]],
    tz_name: str = "America/New_York",
) -> dict[str, object]:
    timestamps = [
        int(datetime(d.year, d.month, d.day, 15, 0, tzinfo=UTC).timestamp())
        for d, *_ in bars
    ]
    return {
        "chart": {
            "result": [
                {
                    "meta": {"symbol": symbol, "exchangeTimezoneName": tz_name},
                    "timestamp": timestamps,
                    "indicators": {
                        "quote": [
                            {
                                "open": [b[1] for b in bars],
                                "high": [b[2] for b in bars],
                                "low": [b[3] for b in bars],
                                "close": [b[4] for b in bars],
                                "volume": [b[5] for b in bars],
                            }
                        ]
                    },
                }
            ],
            "error": None,
        }
    }


def _kline_row(day: date, o: float, h: float, lo: float, c: float) -> list[object]:
    open_ms = int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)
    return [
        open_ms,
        str(o),
        str(h),
        str(lo),
        str(c),
        "100.0",
        open_ms + 86_399_999,
        str(c * 100.0),
        500,
        "50.0",
        str(c * 50.0),
        "0",
    ]


@pytest.mark.unit
def test_39_table_contracts_waves_dependencies_and_schema_dictionary() -> None:
    """Exit criterion 1: 39 tables, zero cross tables, basis depends on fut_cn."""
    assert len(LAKE_DATASET_SPECS) == 39
    assert set(LAKE_FIELD_CONTRACTS) == set(LAKE_DATASET_SPECS)
    assert set(LAKE_SCHEMAS) == set(LAKE_DATASET_SPECS)
    assert all("cross" not in key for key in LAKE_DATASET_SPECS)

    basis_spec = LAKE_DATASET_SPECS["fut_index_basis_daily"]
    assert basis_spec.hard_dependencies == ("idx_bar_daily", "fut_cn_bar_daily")

    wave1 = WAVE_DEFINITIONS["wave1"].datasets
    wave4 = WAVE_DEFINITIONS["wave4"].datasets
    assert wave1.index("fut_cn_bar_daily") < wave1.index("fut_index_basis_daily")
    assert "crypto_bar_daily" in wave4
    assert "fut_global_bar_daily" in wave4

    crypto_spec = LAKE_DATASET_SPECS["crypto_bar_daily"]
    assert crypto_spec.max_staleness == timedelta(days=7)
    assert crypto_spec.availability_phase == "NEXT_PRE_OPEN"
    assert crypto_spec.alignment_mode == "bounded_asof"

    fut_cn_spec = LAKE_DATASET_SPECS["fut_cn_bar_daily"]
    assert fut_cn_spec.availability_phase == "POST_CLOSE"
    assert fut_cn_spec.alignment_mode == "same_calendar_equi"

    field_map = build_field_to_dataset_map()
    assert field_map["fx.close"] == "fx_bar_daily"
    assert field_map["cmdty.close"] == "commodity_spot_bar_daily"
    assert field_map["fut.close"] == "fut_cn_bar_daily"
    assert field_map["fut.global_close"] == "fut_global_bar_daily"
    assert field_map["crypto.close"] == "crypto_bar_daily"
    assert field_map["rate.cn_yield"] == "rate_cn_yield_daily"
    assert field_map["rate.us_yield"] == "rate_us_yield_daily"
    assert field_map["gidx.close"] == "idx_global_bar_daily"


@pytest.mark.unit
@pytest.mark.pit
def test_cross_timezone_pit_visibility_and_7day_holiday_folding(
    tmp_path: Path, respx_mock: Any
) -> None:
    """
    Exit criterion 2:
    1) POST_CLOSE(D) excludes D overnight US/FX/crypto/SGE bars (future sentinel);
    2) 7-day National Day holiday collapses to the last holiday bar on PRE_OPEN(reopen);
    3) fut_cn_bar_daily is visible at POST_CLOSE(D) and hidden at PRE_OPEN(D).
    """
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    # National Day 7-day closure: 2025-10-01 .. 2025-10-07; reopens Wed 2025-10-08.
    holiday_closed = {date(2025, 10, d) for d in range(1, 8)}
    _seed_calendar(
        ref_store, date(2025, 9, 20), date(2025, 10, 20), closed_days=holiday_closed
    )
    seeded = seed_cross_market_instruments(ref_store)
    btc_id = seeded.instrument_ids["BTCUSDT"]
    es_id = seeded.instrument_ids["ES"]
    if_id = seeded.instrument_ids["IF"]

    # Mock Binance Vision BTCUSDT across pre-holiday, 7-day holiday, and reopen day.
    respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
        return_value=httpx.Response(
            200,
            json=[
                _kline_row(date(2025, 9, 29), 60000.0, 61000.0, 59500.0, 60500.0),
                _kline_row(date(2025, 9, 30), 60500.0, 62000.0, 60000.0, 61500.0),
                _kline_row(date(2025, 10, 1), 61500.0, 62500.0, 61000.0, 62000.0),
                _kline_row(date(2025, 10, 4), 62000.0, 64000.0, 61800.0, 63500.0),
                _kline_row(date(2025, 10, 7), 63500.0, 65500.0, 63000.0, 65000.0),
                # Future sentinel on reopen day (closes 2025-10-09 08:00 CST)
                _kline_row(date(2025, 10, 8), 999999.0, 999999.0, 999999.0, 999999.0),
            ],
        )
    )
    with BinanceVisionClient(min_request_interval=0.0) as b_client:
        crypto_df = fetch_crypto_bar_daily_range(
            start_date=date(2025, 9, 29),
            end_date=date(2025, 10, 8),
            reference_store=ref_store,
            client=b_client,
            symbols=("BTCUSDT",),
        )

    # OHLC invariant 100% satisfied & all 2025-09-30..2025-10-07 map to 2025-10-08.
    assert (crypto_df["low"] <= crypto_df["open"]).all()
    assert (crypto_df["open"] <= crypto_df["high"]).all()
    assert (crypto_df["low"] <= crypto_df["close"]).all()
    assert (crypto_df["close"] <= crypto_df["high"]).all()
    holiday_avail = (
        crypto_df.filter(
            (pl.col("trade_date") >= date(2025, 9, 30))
            & (pl.col("trade_date") <= date(2025, 10, 7))
        )
        .get_column("available_date")
        .unique()
        .to_list()
    )
    assert holiday_avail == [date(2025, 10, 8)]

    writer = LakePartitionWriter(
        lake_root=lake_root, catalog_store=cat_store, reference_store=ref_store
    )
    writer.write_partition("crypto_bar_daily", crypto_df, partition_key="2025")

    # Also write fut_global_bar_daily (ES) & fut_cn_bar_daily (IF).
    respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/ES=F").mock(
        return_value=httpx.Response(
            200,
            json=_yahoo_chart_json(
                symbol="ES=F",
                bars=[
                    (date(2025, 9, 29), 5700.0, 5720.0, 5690.0, 5710.0, 1000.0),
                    (date(2025, 9, 30), 5710.0, 5740.0, 5700.0, 5730.0, 1100.0),
                    (date(2025, 10, 7), 5750.0, 5810.0, 5740.0, 5800.0, 1200.0),
                    (date(2025, 10, 8), 999999.0, 999999.0, 999999.0, 999999.0, 10.0),
                ],
            ),
        )
    )
    with YahooChartClient(min_request_interval=0.0) as y_client:
        fut_global_df = fetch_fut_global_bar_daily_range(
            start_date=date(2025, 9, 29),
            end_date=date(2025, 10, 8),
            reference_store=ref_store,
            yahoo_client=y_client,
            products=(GlobalFuturesSpec("ES", "ES=F", "CME"),),
        )
    writer.write_partition("fut_global_bar_daily", fut_global_df, partition_key="2025")

    fut_cn_df = pl.DataFrame(
        {
            "instrument_id": [if_id, if_id],
            "trade_date": [date(2025, 9, 30), date(2025, 10, 8)],
            "dominant_contract": ["IF2510.CFX", "IF2510.CFX"],
            "open": [4000.0, 4100.0],
            "high": [4050.0, 4150.0],
            "low": [3990.0, 4080.0],
            "close": [4040.0, 4140.0],
            "settle": [4035.0, 4135.0],
            "pre_close": [3980.0, 4040.0],
            "pre_settle": [3985.0, 4035.0],
            "volume": [10000.0, 12000.0],
            "amount": [1.2e10, 1.5e10],
            "open_interest": [80000.0, 82000.0],
            "change_rate": [0.015, 0.02475],
            "is_roll_day": [False, False],
        }
    )
    writer.write_partition("fut_cn_bar_daily", fut_cn_df, partition_key="2025")

    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    query_svc = LakeQueryService(cache=cache, reference_store=ref_store)

    # (A) POST_CLOSE(2025-09-30): 2025-09-30 BTC/ES NOT visible yet (only 2025-09-29).
    clk_sep30_close = QueryClock.post_close(date(2025, 9, 30))
    vis_crypto_sep30 = query_svc.query("crypto_bar_daily", clock=clk_sep30_close)
    assert vis_crypto_sep30["trade_date"].to_list() == [date(2025, 9, 29)]
    vis_es_sep30 = query_svc.query("fut_global_bar_daily", clock=clk_sep30_close)
    assert vis_es_sep30["trade_date"].to_list() == [date(2025, 9, 29)]

    # (B) PRE_OPEN(2025-10-08): 7-day holiday folds to latest holiday bar (2025-10-07),
    # and 2025-10-08 sentinel (999_999) is strictly masked!
    clk_oct08_open = QueryClock.pre_open(date(2025, 10, 8))
    spine_btc = EvaluationSpine(
        frame=pl.DataFrame(
            {"instrument_id": [btc_id], "trade_date": [date(2025, 10, 8)]},
            schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
        ),
        decision_phase=ClockPhase.PRE_OPEN,
    )
    aligned_btc = query_svc.query_aligned(
        "crypto_bar_daily", spine=spine_btc, clock=clk_oct08_open, columns=["close"]
    )
    assert aligned_btc["close"].to_list() == [pytest.approx(65000.0)]

    spine_es = EvaluationSpine(
        frame=pl.DataFrame(
            {"instrument_id": [es_id], "trade_date": [date(2025, 10, 8)]},
            schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
        ),
        decision_phase=ClockPhase.PRE_OPEN,
    )
    aligned_es = query_svc.query_aligned(
        "fut_global_bar_daily", spine=spine_es, clock=clk_oct08_open, columns=["close"]
    )
    assert aligned_es["close"].to_list() == [pytest.approx(5800.0)]

    # (C) fut_cn_bar_daily: PRE_OPEN hides 2025-10-08; POST_CLOSE reveals it.
    vis_cn_pre = query_svc.query("fut_cn_bar_daily", clock=clk_oct08_open)
    assert vis_cn_pre["trade_date"].to_list() == [date(2025, 9, 30)]
    vis_cn_post = query_svc.query(
        "fut_cn_bar_daily", clock=QueryClock.post_close(date(2025, 10, 8))
    )
    assert vis_cn_post["trade_date"].to_list() == [date(2025, 9, 30), date(2025, 10, 8)]


@pytest.mark.unit
@pytest.mark.pit
def test_fx_and_sge_spot_cross_timezone_pit_visibility(tmp_path: Path) -> None:
    """fx_bar_daily & SGE commodity_spot_bar_daily hide day D at POST_CLOSE(D)."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    holiday_closed = {date(2025, 10, d) for d in range(1, 8)}
    _seed_calendar(
        ref_store, date(2025, 9, 20), date(2025, 10, 20), closed_days=holiday_closed
    )
    seeded = seed_cross_market_instruments(ref_store)
    writer = LakePartitionWriter(
        lake_root=lake_root, catalog_store=cat_store, reference_store=ref_store
    )
    cnh_id = seeded.instrument_ids["USDCNH"]
    au9999_id = seeded.instrument_ids["AU9999"]
    writer.write_partition(
        "fx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [cnh_id, cnh_id],
                "trade_date": [date(2025, 9, 29), date(2025, 9, 30)],
                "available_date": [date(2025, 9, 30), date(2025, 10, 8)],
                "open": [7.20, 7.22],
                "high": [7.23, 7.25],
                "low": [7.19, 7.21],
                "close": [7.22, 7.24],
                "pre_close": [7.19, 7.22],
                "change_rate": [0.004, 0.0028],
            }
        ),
        partition_key="2025",
    )
    writer.write_partition(
        "commodity_spot_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [au9999_id, au9999_id],
                "trade_date": [date(2025, 9, 29), date(2025, 9, 30)],
                "available_date": [date(2025, 9, 30), date(2025, 10, 8)],
                "open": [600.0, 610.0],
                "high": [605.0, 615.0],
                "low": [598.0, 608.0],
                "close": [604.0, 614.0],
                "pre_close": [599.0, 604.0],
                "volume": [1000.0, 1200.0],
                "amount": [6e8, 7.3e8],
                "change_rate": [0.008, 0.0165],
            }
        ),
        partition_key="2025",
    )
    reader = LakePartitionReader(lake_root=lake_root)
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    clk_sep30_close = QueryClock.post_close(date(2025, 9, 30))
    clk_oct08_open = QueryClock.pre_open(date(2025, 10, 8))
    assert query_svc.query("fx_bar_daily", clock=clk_sep30_close)[
        "trade_date"
    ].to_list() == [date(2025, 9, 29)]
    assert query_svc.query("fx_bar_daily", clock=clk_oct08_open)[
        "trade_date"
    ].to_list() == [date(2025, 9, 29), date(2025, 9, 30)]
    assert query_svc.query("commodity_spot_bar_daily", clock=clk_sep30_close)[
        "trade_date"
    ].to_list() == [date(2025, 9, 29)]
    assert query_svc.query("commodity_spot_bar_daily", clock=clk_oct08_open)[
        "trade_date"
    ].to_list() == [date(2025, 9, 29), date(2025, 9, 30)]


@pytest.mark.unit
def test_fx_and_commodity_twelvedata_fallback_weekend_filter_and_sge(
    tmp_path: Path, respx_mock: Any
) -> None:
    """TwelveData quota/no-key degrades seamlessly to Tushare midpoint + Yahoo + SGE."""
    ref_store = ReferenceStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 1, 1), date(2026, 2, 15))
    seeded = seed_cross_market_instruments(ref_store)

    class _StubTushare:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            ts_code = str(params.get("ts_code") or "")
            if api_name == "fx_daily" and ts_code == "USDCNH.FXCM":
                return pl.DataFrame(
                    {
                        "ts_code": ["USDCNH.FXCM"] * 3,
                        "trade_date": ["20260109", "20260110", "20260112"],
                        "bid_open": [7.20, 7.21, 7.22],
                        "bid_high": [7.24, 7.21, 7.26],
                        "bid_low": [7.18, 7.21, 7.20],
                        "bid_close": [7.22, 7.21, 7.24],
                        "ask_open": [7.22, 7.21, 7.24],
                        "ask_high": [7.26, 7.21, 7.28],
                        "ask_low": [7.20, 7.21, 7.22],
                        "ask_close": [7.24, 7.21, 7.26],
                        "tick_qty": [1000.0, 1.0, 1200.0],
                    }
                )
            if api_name == "fx_daily" and ts_code == "XAUUSD.FXCM":
                return pl.DataFrame(
                    {
                        "ts_code": ["XAUUSD.FXCM"],
                        "trade_date": ["20260112"],
                        "bid_open": [2640.0],
                        "bid_high": [2660.0],
                        "bid_low": [2630.0],
                        "bid_close": [2650.0],
                        "ask_open": [2642.0],
                        "ask_high": [2662.0],
                        "ask_low": [2632.0],
                        "ask_close": [2652.0],
                        "tick_qty": [5000.0],
                    }
                )
            if api_name == "sge_daily" and ts_code == "Au99.99":
                return pl.DataFrame(
                    {
                        "ts_code": ["Au99.99"],
                        "trade_date": ["20260112"],
                        "open": [620.0],
                        "high": [625.0],
                        "low": [618.0],
                        "close": [623.0],
                        "vol": [15000.0],
                        "amount": [9.3e9],
                    }
                )
            return pl.DataFrame()

    # Yahoo serves DXY and USDCNY; TwelveData hits daily quota 429 on first request.
    respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
        return_value=httpx.Response(
            429,
            json={
                "code": 429,
                "message": "Daily API credits exhausted for the day.",
                "status": "error",
            },
        )
    )
    respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/DX-Y.NYB").mock(
        return_value=httpx.Response(
            200,
            json=_yahoo_chart_json(
                symbol="DX-Y.NYB",
                bars=[(date(2026, 1, 12), 106.0, 106.5, 105.8, 106.3, 0.0)],
            ),
        )
    )
    respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/CNY=X").mock(
        return_value=httpx.Response(
            200,
            json=_yahoo_chart_json(
                symbol="CNY=X",
                bars=[(date(2026, 1, 12), 7.19, 7.21, 7.18, 7.20, 0.0)],
            ),
        )
    )

    ts_stub = cast(TushareClient, _StubTushare())
    prov_fx: list[str] = []
    with (
        TwelveDataClient(api_key="td-quota-hit", min_request_interval=0.0) as td_client,
        YahooChartClient(min_request_interval=0.0) as y_client,
    ):
        fx_df = fetch_fx_bar_daily_range(
            client=ts_stub,
            reference_store=ref_store,
            start_date=date(2026, 1, 9),
            end_date=date(2026, 1, 12),
            fx_codes=("DXY", "USDCNH", "USDCNY"),
            options=CrossMarketFetchOptions(
                twelvedata_client=td_client,
                yahoo_client=y_client,
                provenance_out=prov_fx,
            ),
        )
    assert set(prov_fx) == {"tushare_fxcm", "yahoo_chart"}
    # Saturday 2026-01-10 stripped; USDCNH uses midpoint 0.5*(7.24+7.26) = 7.25!
    cnh_rows = fx_df.filter(pl.col("instrument_id") == seeded.instrument_ids["USDCNH"])
    assert cnh_rows["trade_date"].to_list() == [date(2026, 1, 9), date(2026, 1, 12)]
    assert cnh_rows["close"].to_list() == [pytest.approx(7.23), pytest.approx(7.25)]
    assert seeded.instrument_ids["DXY"] in fx_df["instrument_id"].to_list()
    assert seeded.instrument_ids["USDCNY"] in fx_df["instrument_id"].to_list()

    # Commodity spot: unconfigured TwelveData -> Tushare FXCM midpoint + SGE Au99.99.
    prov_spot: list[str] = []
    with TwelveDataClient(api_key="", min_request_interval=0.0) as td_empty:
        spot_df = fetch_commodity_spot_bar_daily_range(
            client=ts_stub,
            reference_store=ref_store,
            start_date=date(2026, 1, 12),
            end_date=date(2026, 1, 12),
            options=CrossMarketFetchOptions(
                twelvedata_client=td_empty,
                include_sge=True,
                provenance_out=prov_spot,
            ),
        )
    assert set(prov_spot) == {"tushare_fxcm", "tushare_sge"}
    xau_row = spot_df.filter(pl.col("instrument_id") == seeded.instrument_ids["XAUUSD"])
    assert xau_row["close"].to_list() == [pytest.approx(2651.0)]
    au9999_row = spot_df.filter(
        pl.col("instrument_id") == seeded.instrument_ids["AU9999"]
    )
    assert au9999_row["close"].to_list() == [pytest.approx(623.0)]
    assert au9999_row["available_date"].to_list() == [date(2026, 1, 13)]

    # Direct weekend noise filter check: Saturday + flat Sunday dropped, OHLC clamped.
    noisy = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 1],
            "trade_date": [
                date(2026, 1, 9),  # Fri
                date(2026, 1, 10),  # Sat -> drop
                date(2026, 1, 11),  # Sun flat ghost -> drop
                date(2026, 1, 12),  # Mon inverted H/L -> clamp
            ],
            "open": [7.20, 7.20, 7.20, 7.25],
            "high": [7.22, 7.20, 7.20, 7.21],
            "low": [7.19, 7.20, 7.20, 7.26],
            "close": [7.21, 7.20, 7.20, 7.23],
        }
    )
    cleaned = clean_fx_commodity_weekend_noise(noisy)
    assert cleaned["trade_date"].to_list() == [date(2026, 1, 9), date(2026, 1, 12)]
    assert (cleaned["low"] <= cleaned["open"]).all()
    assert (cleaned["open"] <= cleaned["high"]).all()
    assert (cleaned["low"] <= cleaned["close"]).all()
    assert (cleaned["close"] <= cleaned["high"]).all()


@pytest.mark.unit
def test_global_index_yahoo_supplement_and_cn_futures_to_basis_pipeline(
    tmp_path: Path, respx_mock: Any
) -> None:
    """Global index adds NDX/SOX/VIX/STOXX50E; basis consumes fut_cn_bar_daily."""
    ref_store = ReferenceStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 1, 1), date(2026, 4, 30))
    seeded = seed_cross_market_instruments(ref_store)

    queried_apis: list[tuple[str, str]] = []

    class _StubTs:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            ts_code = str(params.get("ts_code") or params.get("exchange") or "")
            queried_apis.append((api_name, ts_code))
            if api_name == "index_global" and ts_code == "SPX":
                return pl.DataFrame(
                    {
                        "ts_code": ["SPX"],
                        "trade_date": ["20260112"],
                        "open": [5900.0],
                        "high": [5950.0],
                        "low": [5890.0],
                        "close": [5940.0],
                        "pre_close": [5900.0],
                        "vol": [100.0],
                        "amount": [0.0],
                        "pct_chg": [0.68],
                    }
                )
            if api_name == "fut_daily" and ts_code == "IF.CFX":
                return pl.DataFrame(
                    {
                        "ts_code": ["IF.CFX", "IF.CFX"],
                        "trade_date": ["20260112", "20260113"],
                        "open": [4000.0, 4050.0],
                        "high": [4060.0, 4100.0],
                        "low": [3990.0, 4040.0],
                        "close": [4050.0, 4090.0],
                        "settle": [4045.0, 4085.0],
                        "pre_close": [3995.0, 4050.0],
                        "pre_settle": [3990.0, 4045.0],
                        "vol": [10000.0, 11000.0],
                        "amount": [1200000.0, 1300000.0],
                        "oi": [80000.0, 82000.0],
                    }
                )
            if api_name == "fut_mapping" and ts_code == "IF.CFX":
                return pl.DataFrame(
                    {
                        "ts_code": ["IF.CFX", "IF.CFX"],
                        "trade_date": ["20260112", "20260113"],
                        "mapping_ts_code": ["IF2601.CFX", "IF2602.CFX"],
                    }
                )
            if api_name == "fut_basic":
                return pl.DataFrame(
                    {
                        "ts_code": ["IF2601.CFX", "IF2602.CFX"],
                        "delist_date": ["20260116", "20260220"],
                    }
                )
            return pl.DataFrame()

    for sym_encoded, sym_raw, close_v in (
        ("%5ENDX", "^NDX", 21500.0),
        ("%5ESOX", "^SOX", 5200.0),
        ("%5EVIX", "^VIX", 16.5),
        ("%5ESTOXX50E", "^STOXX50E", 5050.0),
    ):
        respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/{sym_encoded}").mock(
            return_value=httpx.Response(
                200,
                json=_yahoo_chart_json(
                    symbol=sym_raw,
                    bars=[
                        (
                            date(2026, 1, 12),
                            close_v - 10,
                            close_v + 10,
                            close_v - 20,
                            close_v,
                            100.0,
                        )
                    ],
                ),
            )
        )

    ts_stub = cast(TushareClient, _StubTs())
    prov_idx: list[str] = []
    with YahooChartClient(min_request_interval=0.0) as y_client:
        gidx_df = fetch_index_global_range(
            client=ts_stub,
            start_date=date(2026, 1, 12),
            end_date=date(2026, 1, 12),
            index_codes=("SPX",),
            reference_store=ref_store,
            yahoo_client=y_client,
            provenance_out=prov_idx,
        )
    assert set(prov_idx) == {"tushare", "yahoo_chart"}
    assert {
        seeded.instrument_ids["SPX"],
        seeded.instrument_ids["NDX"],
        seeded.instrument_ids["SOX"],
        seeded.instrument_ids["VIX"],
        seeded.instrument_ids["STOXX50E"],
    }.issubset(set(gidx_df["instrument_id"].to_list()))

    # Fetch fut_cn_bar_daily once, verify roll-day, then derive basis cleanly.
    fut_cn_df = fetch_fut_cn_bar_daily_range(
        client=ts_stub,
        start_date=date(2026, 1, 12),
        end_date=date(2026, 1, 13),
        reference_store=ref_store,
        products=(CnFuturesSpec("IF", "IF.CFX", "CFFEX"),),
    )
    assert fut_cn_df.height == 2
    assert fut_cn_df["dominant_contract"].to_list() == ["IF2601.CFX", "IF2602.CFX"]
    assert fut_cn_df["is_roll_day"].to_list() == [False, True]
    assert fut_cn_df["amount"][0] == pytest.approx(12_000_000_000.0)

    queried_apis.clear()
    spot_idx = pl.DataFrame(
        {
            "instrument_id": [seeded.instrument_ids["000300.SH"]] * 2,
            "trade_date": [date(2026, 1, 12), date(2026, 1, 13)],
            "close": [4060.0, 4100.0],
        }
    )
    basis_df = derive_index_futures_basis_from_cn_bars(
        settings=DataSourceSettings(tushare_token="tok"),
        client=ts_stub,
        fut_cn_bars=fut_cn_df,
        spot_index_daily=spot_idx,
        reference_store=ref_store,
    )
    assert basis_df.height == 2
    assert basis_df["is_roll_day"].to_list() == [False, True]
    assert basis_df["basis"].to_list() == [pytest.approx(-10.0), pytest.approx(-10.0)]
    # Zero fut_daily / fut_mapping refetch when deriving from fut_cn_bar_daily!
    assert [api for api, _ in queried_apis] == ["fut_basic"]


@pytest.mark.unit
def test_doctor_validates_all_37_tables_and_cross_market_fk_existence(
    tmp_path: Path,
) -> None:
    """Exit criterion 1 & 3: DataLakeDoctor passes 37/37 with FK verification."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    _seed_calendar(ref_store, date(2026, 1, 1), date(2026, 1, 31))
    seeded = seed_cross_market_instruments(ref_store)

    writer = LakePartitionWriter(
        lake_root=lake_root, catalog_store=cat_store, reference_store=ref_store
    )
    for ds_key, spec in LAKE_DATASET_SPECS.items():
        part_key = "2026" if spec.partitioned_by_year else "all"
        writer.write_partition(ds_key, empty_lake_frame(ds_key), partition_key=part_key)

    # Materialize one valid row in each of the 3 new G8B tables to prove FK & SLA pass.
    writer.write_partition(
        "crypto_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [seeded.instrument_ids["BTCUSDT"]],
                "trade_date": [date(2026, 1, 5)],
                "available_date": [date(2026, 1, 6)],
                "open": [95000.0],
                "high": [96000.0],
                "low": [94500.0],
                "close": [95500.0],
                "pre_close": [94800.0],
                "volume": [1000.0],
                "quote_amount": [9.55e7],
                "trade_count": [12000],
                "change_rate": [0.00738],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "fut_global_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [seeded.instrument_ids["ES"]],
                "trade_date": [date(2026, 1, 5)],
                "available_date": [date(2026, 1, 6)],
                "open": [5950.0],
                "high": [5990.0],
                "low": [5940.0],
                "close": [5980.0],
                "pre_close": [5945.0],
                "volume": [500000.0],
                "change_rate": [0.00589],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "fut_cn_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [seeded.instrument_ids["IF"]],
                "trade_date": [date(2026, 1, 5)],
                "dominant_contract": ["IF2601.CFX"],
                "open": [4000.0],
                "high": [4050.0],
                "low": [3990.0],
                "close": [4040.0],
                "settle": [4035.0],
                "pre_close": [3995.0],
                "pre_settle": [3990.0],
                "volume": [12000.0],
                "amount": [1.45e10],
                "open_interest": [85000.0],
                "change_rate": [0.01126],
                "is_roll_day": [False],
            }
        ),
        partition_key="2026",
    )

    doctor = DataLakeDoctor(
        lake_reader=LakePartitionReader(lake_root=lake_root),
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    report = doctor.run()
    assert report.ok is True, f"Doctor failed: {report.checks}"
    assert report.parquet_files_checked == 39
    assert report.dataset_watermarks_count == 39


@pytest.mark.unit
def test_cross_market_fetcher_edge_errors_and_twelvedata_happy_path(
    tmp_path: Path,
    respx_mock: Any,
) -> None:
    """Cover error propagation, partial resilience, & TwelveData primary path."""
    from ditto_data.sources.base import SourceConfigurationError, SourceFetchError

    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    _seed_calendar(ref_store, date(2026, 1, 1), date(2026, 2, 15))
    seeded = seed_cross_market_instruments(ref_store)

    # 1. Crypto edge cases: inverted range, whitelist reject, partial fail, all fail.
    assert fetch_crypto_bar_daily_range(
        start_date=date(2026, 1, 10),
        end_date=date(2026, 1, 5),
        reference_store=ref_store,
    ).is_empty()
    respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(
                200,
                json=[_kline_row(date(2026, 1, 5), 3000.0, 3100.0, 2950.0, 3050.0)],
            ),
            httpx.Response(503),
        ]
    )
    with BinanceVisionClient(min_request_interval=0.0, max_attempts=1) as b_client:
        with pytest.raises(SourceConfigurationError):
            fetch_crypto_bar_daily_range(
                start_date=date(2026, 1, 5),
                end_date=date(2026, 1, 5),
                reference_store=ref_store,
                client=b_client,
                symbols=("DOGEUSDT",),
            )
        partial_df = fetch_crypto_bar_daily_range(
            start_date=date(2026, 1, 5),
            end_date=date(2026, 1, 5),
            reference_store=ref_store,
            client=b_client,
            symbols=("BTCUSDT", "ETHUSDT"),
        )
        assert partial_df.height == 1
        assert partial_df["instrument_id"][0] == seeded.instrument_ids["ETHUSDT"]
        with pytest.raises(SourceFetchError):
            fetch_crypto_bar_daily_range(
                start_date=date(2026, 1, 5),
                end_date=date(2026, 1, 5),
                reference_store=ref_store,
                client=b_client,
                symbols=("BTCUSDT",),
            )

    # 2. Global futures: inverted range, partial fail, all fail.
    assert fetch_fut_global_bar_daily_range(
        start_date=date(2026, 1, 10),
        end_date=date(2026, 1, 5),
        reference_store=ref_store,
    ).is_empty()
    respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/ES=F").mock(
        return_value=httpx.Response(503)
    )
    respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/NQ=F").mock(
        return_value=httpx.Response(
            200,
            json=_yahoo_chart_json(
                symbol="NQ=F",
                bars=[(date(2026, 1, 5), 21000.0, 21200.0, 20900.0, 21100.0, 100.0)],
            ),
        )
    )
    with YahooChartClient(min_request_interval=0.0, max_attempts=1) as y_client:
        partial_fg = fetch_fut_global_bar_daily_range(
            start_date=date(2026, 1, 5),
            end_date=date(2026, 1, 5),
            reference_store=ref_store,
            yahoo_client=y_client,
            products=(
                GlobalFuturesSpec("ES", "ES=F", "CME"),
                GlobalFuturesSpec("NQ", "NQ=F", "CME"),
            ),
        )
        assert partial_fg.height == 1
        assert partial_fg["instrument_id"][0] == seeded.instrument_ids["NQ"]
        with pytest.raises(SourceFetchError):
            fetch_fut_global_bar_daily_range(
                start_date=date(2026, 1, 5),
                end_date=date(2026, 1, 5),
                reference_store=ref_store,
                yahoo_client=y_client,
                products=(GlobalFuturesSpec("ES", "ES=F", "CME"),),
            )

    # 3. CN futures: inverted range, missing fut_mapping fallback & prior roll flag.
    from ditto_data.errors.network import SourceFetchError as _NetFetchError

    class _SingleDayCnTs:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields, params
            if api_name == "fut_daily":
                return pl.DataFrame(
                    {
                        "ts_code": ["IF.CFX"],
                        "trade_date": ["20260105"],
                        "open": [4000.0],
                        "high": [4050.0],
                        "low": [3990.0],
                        "close": [4040.0],
                        "settle": [None],
                        "pre_close": [None],
                        "pre_settle": [4000.0],
                        "vol": [1000.0],
                        "amount": [100000.0],
                        "oi": [50000.0],
                    }
                )
            if api_name == "sge_daily":
                raise _NetFetchError("permission denied: 没有接口访问权限", "tushare")
            return pl.DataFrame()

    ts_single = cast(TushareClient, _SingleDayCnTs())
    assert fetch_fut_cn_bar_daily_range(
        client=ts_single,
        start_date=date(2026, 1, 10),
        end_date=date(2026, 1, 5),
        reference_store=ref_store,
    ).is_empty()
    cn_no_map = fetch_fut_cn_bar_daily_range(
        client=ts_single,
        start_date=date(2026, 1, 5),
        end_date=date(2026, 1, 5),
        reference_store=ref_store,
        products=(CnFuturesSpec("IF", "IF.CFX", "CFFEX"),),
        prior_dominant_contracts={seeded.instrument_ids["IF"]: "IF2512.CFX"},
    )
    assert cn_no_map["dominant_contract"].to_list() == [None]
    assert cn_no_map["is_roll_day"].to_list() == [False]
    assert cn_no_map["settle"][0] == pytest.approx(4040.0)

    # 4. TwelveData primary happy path for FX & spot gold + SGE permission-denied skip.
    respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "status": "ok",
                    "values": [
                        {
                            "datetime": "2026-01-05",
                            "open": "7.21",
                            "high": "7.23",
                            "low": "7.20",
                            "close": "7.22",
                        }
                    ],
                },
            ),
            httpx.Response(
                200,
                json={
                    "status": "ok",
                    "values": [
                        {
                            "datetime": "2026-01-05",
                            "open": "2650.0",
                            "high": "2670.0",
                            "low": "2640.0",
                            "close": "2660.0",
                        }
                    ],
                },
            ),
        ]
    )
    prov_td_fx: list[str] = []
    prov_td_spot: list[str] = []
    with TwelveDataClient(api_key="td-ok-key", min_request_interval=0.0) as td_ok:
        td_fx = fetch_fx_bar_daily_range(
            client=ts_single,
            reference_store=ref_store,
            start_date=date(2026, 1, 5),
            end_date=date(2026, 1, 5),
            fx_codes=("USDCNH",),
            options=CrossMarketFetchOptions(
                twelvedata_client=td_ok, provenance_out=prov_td_fx
            ),
        )
        td_spot = fetch_commodity_spot_bar_daily_range(
            client=ts_single,
            reference_store=ref_store,
            start_date=date(2026, 1, 5),
            end_date=date(2026, 1, 5),
            commodity_codes=("XAUUSD",),
            options=CrossMarketFetchOptions(
                twelvedata_client=td_ok,
                include_sge=True,
                provenance_out=prov_td_spot,
            ),
        )
    assert prov_td_fx == ["twelvedata"]
    assert td_fx["close"][0] == pytest.approx(7.22)
    assert prov_td_spot == ["twelvedata"]
    assert td_spot["close"][0] == pytest.approx(2660.0)


@pytest.mark.unit
def test_cross_market_runtime_wave_and_bootstrap_wiring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify G8B wave handlers, wave4/weekly overrides, bootstrap & alias seeding."""
    from ditto_data.services import lake_runtime as lr
    from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider

    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    _seed_calendar(ref_store, date(2026, 1, 1), date(2026, 2, 15))
    seeded = seed_cross_market_instruments(ref_store)

    cn_bar = pl.DataFrame(
        {
            "instrument_id": [seeded.instrument_ids["IF"]],
            "trade_date": [date(2026, 1, 5)],
            "dominant_contract": ["IF2601.CFX"],
            "open": [4000.0],
            "high": [4050.0],
            "low": [3990.0],
            "close": [4040.0],
            "settle": [4040.0],
            "pre_close": [4000.0],
            "pre_settle": [4000.0],
            "volume": [1000.0],
            "amount": [1e9],
            "open_interest": [50000.0],
            "change_rate": [0.01],
            "is_roll_day": [False],
        }
    )
    writer = LakePartitionWriter(
        lake_root=lake_root, catalog_store=cat_store, reference_store=ref_store
    )
    writer.write_partition("fut_cn_bar_daily", cn_bar, partition_key="2026")
    reader = LakePartitionReader(lake_root=lake_root)

    from ditto_data.sources.protocols import (
        BinanceKlinesClientPort,
        TwelveDataClientPort,
        YahooChartClientPort,
    )
    from ditto_data.sources.registry import SourceRegistry

    class _NoopClient:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def __enter__(self) -> _NoopClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def close(self) -> None:
            return None

        def query(self, *_a: Any, **_kw: Any) -> pl.DataFrame:
            return pl.DataFrame()

        def fetch_daily_klines(self, *_a: Any, **_kw: Any) -> pl.DataFrame:
            return pl.DataFrame()

        def fetch_daily_bars(self, *_a: Any, **_kw: Any) -> Any:
            return pl.DataFrame()

    monkeypatch.setattr(lr, "TushareClient", _NoopClient)
    registry = SourceRegistry()
    registry.register("binance", BinanceKlinesClientPort, _NoopClient())
    registry.register("yahoo", YahooChartClientPort, _NoopClient())
    registry.register_factory(
        "twelvedata",
        TwelveDataClientPort,
        lambda: TwelveDataClient(api_key="", min_request_interval=0.0),
    )

    class _StubBond:
        def fetch(self, **_kw: Any) -> Any:
            raise AssertionError("not called")

    settings = DataSourceSettings(tushare_token="tok-demo")
    handlers = lr.build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubBond()),
        source_settings=settings,
        source_registry=registry,
        lake_reader=reader,
    )
    day = date(2026, 1, 5)
    assert handlers["crypto_bar_daily"](day).optional_skip is True
    assert handlers["fut_global_bar_daily"](day).optional_skip is True
    assert handlers["fut_cn_bar_daily"](day).frame.is_empty()
    assert handlers["fut_index_basis_daily"](day).frame.is_empty()
    assert handlers["idx_global_bar_daily"](day).optional_skip is True
    assert handlers["fx_bar_daily"](day).optional_skip is True
    assert handlers["commodity_spot_bar_daily"](day).optional_skip is True

    w4 = lr.build_lake_wave4_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=settings,
        source_registry=registry,
        lake_reader=reader,
    )
    assert w4["idx_global_bar_daily"](day).optional_skip is True

    wk = lr.build_lake_weekly_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=settings,
        source_registry=registry,
    )
    assert wk["idx_global_bar_daily"](day).optional_skip is True

    fetchers = lr.build_lake_bootstrap_fetchers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubBond()),
        source_settings=settings,
        source_registry=registry,
        year_range=(2026, 2026),
        lake_reader=reader,
    )
    registry.close()
    assert {
        "crypto_bar_daily",
        "fut_global_bar_daily",
        "fut_cn_bar_daily",
    } <= set(fetchers.dataset_keys)
    assert fetchers.yearly_dataset_fetcher("crypto_bar_daily", 2016).is_empty()
    assert fetchers.yearly_dataset_fetcher("crypto_bar_daily", 2026).is_empty()
    assert fetchers.yearly_dataset_fetcher("fut_global_bar_daily", 2026).is_empty()
    assert fetchers.yearly_dataset_fetcher("fut_cn_bar_daily", 2026).is_empty()
    assert fetchers.yearly_dataset_fetcher("idx_global_bar_daily", 2026).is_empty()
    assert fetchers.yearly_dataset_fetcher("fx_bar_daily", 2026).is_empty()
    assert fetchers.yearly_dataset_fetcher("commodity_spot_bar_daily", 2026).is_empty()
    assert fetchers.alias_syncer is not None
    assert fetchers.alias_syncer() >= 0


@pytest.mark.unit
def test_cross_market_null_store_empty_and_midpoint_fallback_branches(
    tmp_path: Path, respx_mock: Any
) -> None:
    """Exercise empty/None-store guards, midpoint single-side, and error fallbacks."""
    from ditto_data.ingestion.fetchers.macro_fx import _midpoint_expr

    ref_store = ReferenceStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 1, 1), date(2026, 1, 31))
    d = date(2026, 1, 5)

    # None reference_store short-circuits cleanly across all G8B fetchers.
    assert fetch_crypto_bar_daily_range(
        start_date=d, end_date=d, reference_store=None
    ).is_empty()
    assert fetch_fut_global_bar_daily_range(
        start_date=d, end_date=d, reference_store=None
    ).is_empty()
    assert fetch_fut_cn_bar_daily_range(
        client=cast(TushareClient, object()),
        start_date=d,
        end_date=d,
        reference_store=None,
    ).is_empty()
    assert fetch_fx_bar_daily_range(
        start_date=d, end_date=d, reference_store=None
    ).is_empty()
    assert fetch_commodity_spot_bar_daily_range(
        start_date=d, end_date=d, reference_store=None
    ).is_empty()
    assert fetch_fx_bar_daily_range(
        start_date=date(2026, 1, 10), end_date=d, reference_store=ref_store
    ).is_empty()
    assert fetch_commodity_spot_bar_daily_range(
        start_date=date(2026, 1, 10), end_date=d, reference_store=ref_store
    ).is_empty()

    # Single-side midpoint expressions and empty/all-Saturday noise filter.
    df_bid = pl.DataFrame({"bid_close": [7.2]})
    df_ask = pl.DataFrame({"ask_close": [7.3]})
    df_raw = pl.DataFrame({"close": [7.25]})
    assert df_bid.select(_midpoint_expr(df_bid, "close")).item() == pytest.approx(7.2)
    assert df_ask.select(_midpoint_expr(df_ask, "close")).item() == pytest.approx(7.3)
    assert df_raw.select(_midpoint_expr(df_raw, "close")).item() == pytest.approx(7.25)
    assert clean_fx_commodity_weekend_noise(
        pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
            }
        )
    ).is_empty()
    assert clean_fx_commodity_weekend_noise(
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2026, 1, 10)],
                "open": [7.2],
                "high": [7.2],
                "low": [7.2],
                "close": [7.2],
            }
        )
    ).is_empty()

    # Upstream empty & error fallbacks (Binance/Yahoo/TwelveData/SGE non-perm error).
    respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/DX-Y.NYB").mock(
        return_value=httpx.Response(503)
    )
    respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/ES=F").mock(
        return_value=httpx.Response(200, json={"chart": {"result": [], "error": None}})
    )
    respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
        side_effect=[
            httpx.Response(500, text="upstream error"),
            httpx.Response(200, json={"status": "ok", "values": []}),
        ]
    )

    from ditto_data.errors.network import SourceFetchError as _DataFetchError

    class _ErrSgeTs:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields, params
            if api_name == "sge_daily":
                raise _DataFetchError("transient network drop", "tushare")
            return pl.DataFrame()

    ts_err = cast(TushareClient, _ErrSgeTs())
    with (
        BinanceVisionClient(min_request_interval=0.0) as b_cli,
        YahooChartClient(min_request_interval=0.0, max_attempts=1) as y_cli,
        TwelveDataClient(api_key="td-key", min_request_interval=0.0) as td_cli,
    ):
        assert fetch_crypto_bar_daily_range(
            start_date=d,
            end_date=d,
            reference_store=ref_store,
            client=b_cli,
            symbols=("BTCUSDT",),
        ).is_empty()
        assert fetch_fut_global_bar_daily_range(
            start_date=d,
            end_date=d,
            reference_store=ref_store,
            yahoo_client=y_cli,
            products=(GlobalFuturesSpec("ES", "ES=F", "CME"),),
        ).is_empty()
        assert fetch_fx_bar_daily_range(
            client=ts_err,
            reference_store=ref_store,
            start_date=d,
            end_date=d,
            fx_codes=("DXY", "USDCNH", "USDCHF.FXCM"),
            options=CrossMarketFetchOptions(
                twelvedata_client=td_cli, yahoo_client=y_cli
            ),
        ).is_empty()
        assert fetch_commodity_spot_bar_daily_range(
            client=ts_err,
            reference_store=ref_store,
            start_date=d,
            end_date=d,
            commodity_codes=("XAUUSD", "XPTUSD.FXCM"),
            options=CrossMarketFetchOptions(twelvedata_client=td_cli, include_sge=True),
        ).is_empty()
    assert fetch_fut_cn_bar_daily_range(
        client=ts_err,
        start_date=d,
        end_date=d,
        reference_store=ref_store,
        products=(CnFuturesSpec("IF", "IF.CFX", "CFFEX"),),
    ).is_empty()


@pytest.mark.unit
def test_cross_market_alias_failover_and_sunday_cleaning(
    tmp_path: Path, respx_mock: Any
) -> None:
    """Verify alias routing, unconditional Sunday drop, +Inf OHLC & FX failover."""
    from ditto_data.errors.network import SourceFetchError

    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    _seed_calendar(ref_store, date(2025, 1, 1), date(2026, 3, 1))
    seeded = seed_cross_market_instruments(ref_store)

    # 1. Unconditional Sunday drop + +Inf/NaN OHLC clamping.
    dirty = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [date(2026, 1, 11), date(2026, 1, 12)],
            "open": [7.20, float("inf")],
            "high": [7.50, float("nan")],
            "low": [7.00, -1.0],
            "close": [7.25, 7.22],
        }
    )
    clean = clean_fx_commodity_weekend_noise(dirty)
    assert clean["trade_date"].to_list() == [date(2026, 1, 12)]
    assert clean["open"][0] == pytest.approx(7.22)
    assert clean["high"][0] == pytest.approx(7.22)
    assert clean["low"][0] == pytest.approx(7.22)

    # 2. Alias routing & Tushare fx_daily permission-denied fallback to Yahoo.
    class _PermDeniedFxTs:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            ts_code = str(params.get("ts_code") or "")
            if api_name == "fx_daily":
                raise SourceFetchError("permission denied: 没有接口访问权限", "tushare")
            if api_name == "sge_daily" and ts_code == "Au99.99":
                return pl.DataFrame(
                    {
                        "ts_code": ["Au99.99"],
                        "trade_date": ["20260112"],
                        "open": [620.0],
                        "high": [625.0],
                        "low": [618.0],
                        "close": [623.0],
                        "vol": [100.0],
                        "amount": [6e7],
                    }
                )
            if api_name == "index_global" and ts_code == "SPX":
                return pl.DataFrame(
                    {
                        "ts_code": ["SPX"],
                        "trade_date": ["20260112"],
                        "open": [0.0],
                        "high": [0.0],
                        "low": [0.0],
                        "close": [0.0],
                    }
                )
            if api_name == "index_global" and ts_code == "CSX5P":
                return pl.DataFrame(
                    {
                        "ts_code": ["CSX5P"],
                        "trade_date": ["20260112"],
                        "open": [5000.0],
                        "high": [5050.0],
                        "low": [4990.0],
                        "close": [5040.0],
                    }
                )
            return pl.DataFrame()

    respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/EURUSD=X").mock(
        return_value=httpx.Response(
            200,
            json=_yahoo_chart_json(
                symbol="EURUSD=X",
                bars=[(date(2026, 1, 12), 1.08, 1.09, 1.07, 1.085, 0.0)],
            ),
        )
    )
    respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/DX-Y.NYB").mock(
        return_value=httpx.Response(
            200,
            json=_yahoo_chart_json(
                symbol="DX-Y.NYB",
                bars=[(date(2026, 1, 12), 106.0, 106.5, 105.8, 106.2, 0.0)],
            ),
        )
    )
    for enc, raw_s, cv in (
        ("%5EGSPC", "^GSPC", 5950.0),
        ("%5ENDX", "^NDX", 21500.0),
        ("%5ESOX", "^SOX", 5200.0),
        ("%5EVIX", "^VIX", 16.5),
    ):
        respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/{enc}").mock(
            return_value=httpx.Response(
                200,
                json=_yahoo_chart_json(
                    symbol=raw_s,
                    bars=[(date(2026, 1, 12), cv - 5, cv + 5, cv - 10, cv, 10.0)],
                ),
            )
        )
    # ^STOXX50E is NOT mocked: CSX5P succeeded in Tushare, so Yahoo skips it.

    ts_perm = cast(TushareClient, _PermDeniedFxTs())
    with YahooChartClient(min_request_interval=0.0) as y_cli:
        fx_res = fetch_fx_bar_daily_range(
            client=ts_perm,
            reference_store=ref_store,
            start_date=date(2026, 1, 12),
            end_date=date(2026, 1, 12),
            fx_codes=("DX-Y.NYB", "EUR/USD"),
            options=CrossMarketFetchOptions(yahoo_client=y_cli),
        )
        assert set(fx_res["instrument_id"].to_list()) == {
            seeded.instrument_ids["DXY"],
            seeded.instrument_ids["EURUSD"],
        }

        sge_res = fetch_commodity_spot_bar_daily_range(
            client=ts_perm,
            reference_store=ref_store,
            start_date=date(2026, 1, 12),
            end_date=date(2026, 1, 12),
            commodity_codes=("Au99.99",),
        )
        assert sge_res["instrument_id"].to_list() == [seeded.instrument_ids["AU9999"]]

        gidx_res = fetch_index_global_range(
            client=ts_perm,
            start_date=date(2026, 1, 12),
            end_date=date(2026, 1, 12),
            index_codes=("SPX", "CSX5P"),
            reference_store=ref_store,
            yahoo_client=y_cli,
        )
        assert seeded.instrument_ids["SPX"] in gidx_res["instrument_id"].to_list()
        assert seeded.instrument_ids["STOXX50E"] in gidx_res["instrument_id"].to_list()


@pytest.mark.unit
def test_cross_market_shared_pool_basis_roll_and_resume_merge(
    tmp_path: Path, respx_mock: Any
) -> None:
    """Verify pre-listing error raise, IF.CFX roll flag, client pool & disk merge."""
    from ditto_data.errors.network import SourceFetchError
    from ditto_data.ingestion.descriptors.cross_market_macro import (
        load_bootstrap_cn_futures,
    )
    from ditto_data.sources.protocols import (
        BinanceKlinesClientPort,
        TwelveDataClientPort,
        YahooChartClientPort,
    )
    from ditto_data.sources.registry import SourceRegistry
    from ditto_data.sources.tushare.adapters.futures_basis import (
        FuturesBasisTushareAdapter,
    )

    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    _seed_calendar(ref_store, date(2025, 1, 1), date(2026, 3, 1))
    seeded = seed_cross_market_instruments(ref_store)

    # 1. Pre-listing empty SOLUSDT + BTCUSDT 503 raises instead of silent empty.
    respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json=[])]
    )
    with (
        BinanceVisionClient(min_request_interval=0.0, max_attempts=1) as b_cli,
        pytest.raises(SourceFetchError),
    ):
        fetch_crypto_bar_daily_range(
            start_date=date(2019, 1, 5),
            end_date=date(2019, 1, 5),
            reference_store=ref_store,
            client=b_cli,
            symbols=("BTCUSDT", "SOLUSDT"),
        )

    # 2. derive_basis_from_cn_bars normalizes "IF.CFX" & honors prior contract.
    class _BasicTs:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields, params
            if api_name == "fut_basic":
                return pl.DataFrame(
                    {"ts_code": ["IF2601.CFX"], "delist_date": ["20260116"]}
                )
            return pl.DataFrame()

    adapter = FuturesBasisTushareAdapter(
        settings=DataSourceSettings(tushare_token="tok"),
        _client=cast(TushareClient, _BasicTs()),
    )
    fut_bars = pl.DataFrame(
        {
            "instrument_id": [seeded.instrument_ids["IF"]],
            "trade_date": [date(2026, 1, 12)],
            "dominant_contract": ["IF2601.CFX"],
            "close": [4050.0],
            "settle": [4045.0],
            "pre_settle": [4000.0],
            "open_interest": [80000.0],
            "volume": [10000.0],
            "is_roll_day": [False],
        }
    )
    spot = pl.DataFrame(
        {
            "index_code": ["000300.SH"],
            "trade_date": [date(2026, 1, 12)],
            "close": [4060.0],
        }
    )
    derived = adapter.derive_basis_from_cn_bars(
        fut_cn_bars=fut_bars,
        product_by_instrument_id={seeded.instrument_ids["IF"]: "IF.CFX"},
        spot_index_daily=spot,
        prior_dominant_contracts={"IF": "IF2512.CFX"},
    )
    assert derived.height == 1
    assert derived["is_roll_day"].to_list() == [True]

    # 3. SourceRegistry lazy factories reuse instances and close deterministically.
    created: list[str] = []
    closed_tags: list[str] = []

    class _CountingClient:
        def __init__(self, tag: str) -> None:
            self.tag = tag
            created.append(tag)
            self.closed = False

        def close(self) -> None:
            self.closed = True
            closed_tags.append(self.tag)

    pool = SourceRegistry()
    pool.register_factory(
        "binance",
        BinanceKlinesClientPort,
        lambda: cast(BinanceKlinesClientPort, _CountingClient("b")),
    )
    pool.register_factory(
        "yahoo",
        YahooChartClientPort,
        lambda: cast(YahooChartClientPort, _CountingClient("y")),
    )
    pool.register_factory(
        "twelvedata",
        TwelveDataClientPort,
        lambda: cast(TwelveDataClientPort, _CountingClient("td")),
    )
    assert pool.get("binance", BinanceKlinesClientPort) is pool.get(
        "binance", BinanceKlinesClientPort
    )
    assert pool.get("yahoo", YahooChartClientPort) is pool.get(
        "yahoo", YahooChartClientPort
    )
    assert pool.get("twelvedata", TwelveDataClientPort) is pool.get(
        "twelvedata", TwelveDataClientPort
    )
    assert created == ["b", "y", "td"]
    pool.close()
    assert closed_tags == ["td", "y", "b"]

    writer = LakePartitionWriter(
        lake_root=lake_root, catalog_store=cat_store, reference_store=ref_store
    )
    disk_2025 = pl.DataFrame(
        {
            "instrument_id": [seeded.instrument_ids["IF"]],
            "trade_date": [date(2025, 12, 31)],
            "dominant_contract": ["IF2601.CFX"],
            "open": [3990.0],
            "high": [4010.0],
            "low": [3980.0],
            "close": [4000.0],
            "settle": [4000.0],
            "pre_close": [3990.0],
            "pre_settle": [3990.0],
            "volume": [1000.0],
            "amount": [1e9],
            "open_interest": [50000.0],
            "change_rate": [0.0025],
            "is_roll_day": [False],
        }
    )
    writer.write_partition("fut_cn_bar_daily", disk_2025, partition_key="2025")
    mem_2026 = disk_2025.with_columns(pl.lit(date(2026, 1, 5)).alias("trade_date"))
    combined_cn = load_bootstrap_cn_futures(
        fut_cn_by_year={2026: mem_2026},
        expected_years=(2025, 2026),
        lake_reader=LakePartitionReader(lake_root=lake_root),
        date_range=(date(2025, 1, 1), date(2026, 12, 31)),
    )
    assert combined_cn is not None
    assert sorted(combined_cn["trade_date"].to_list()) == [
        date(2025, 12, 31),
        date(2026, 1, 5),
    ]
