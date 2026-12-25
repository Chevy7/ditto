"""TDD & PIT tests for local-213 T1.8-T1.10: PRE_OPEN, CN bond, DQ YAML, FRED."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.catalog.macro_indicators import FRED_INDICATORS
from ditto_data.ingestion.fetchers.cn_macro import split_us_macro_and_rate_yields
from ditto_data.ingestion.fetchers.etfs import (
    fetch_etf_bar_daily_dates,
    fetch_etf_nav_daily_dates,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter, LakeWriteOptions
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_runtime import _build_cn_rate_wave_handler
from ditto_data.sources.bond.cn_bond_yield import (
    CnBondYieldFetchResult,
    CnBondYieldProvider,
    EmptyLakeBondCurveUnavailableError,
)
from ditto_data.sources.fred.adapters.macro import MacroFredAdapter
from ditto_data.sources.fred.client import FredClient
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.lake_alignment import EvaluationSpine
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _seed_stores(tmp_path: Path) -> tuple[ReferenceStore, LakeCatalogStore]:
    state_root = tmp_path / "state"
    store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=10,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board=None,
                list_date=date(2012, 5, 28),
                delist_date=None,
                is_active=True,
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            ),
        ]
    )
    days = []
    cur = date(2026, 1, 1)
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)
    return store, cat_store


@pytest.mark.pit
def test_pre_open_next_trading_day_visibility_for_events_fin_etf_nav_and_index_val(
    tmp_path: Path,
) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    mon = date(2026, 5, 11)
    tue = date(2026, 5, 12)

    writer.write_partition(
        "fin_statement_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "period_end_date": [date(2026, 3, 31)],
                "available_date": [tue],
                "first_ann_date": [mon],
                "ann_date": [mon],
                "statement_type": ["income"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [1e10],
                "operating_profit": [5e9],
                "net_profit_parent": [4e9],
                "basic_eps": [3.0],
                "total_assets": [None],
                "total_liabilities": [None],
                "parent_equity": [None],
                "operating_cash_flow": [None],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [mon],
                "available_date": [tue],
                "event_key": ["1:股东甲:decrease:2026-05-01:2026-05-08"],
                "event_stage": ["actual"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "holder_name": ["股东甲"],
                "holder_type": ["C"],
                "trade_direction": ["decrease"],
                "change_shares": [100_000.0],
                "change_ratio": [0.005],
                "post_trade_shares": [900_000.0],
                "post_trade_holding_ratio": [0.045],
                "avg_price": [1500.0],
                "begin_date": [date(2026, 5, 1)],
                "close_date": [date(2026, 5, 8)],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [10],
                "trade_date": [mon],
                "open": [4.0],
                "high": [4.1],
                "low": [3.95],
                "close": [4.05],
                "pre_close": [4.0],
                "volume": [100_000.0],
                "amount": [405_000.0],
                "adj_factor": [1.0],
                "up_limit": [4.400],
                "down_limit": [3.600],
                "limit_rule": ["etf_10pct"],
                "limit_source": ["exchange"],
                "adj_status": ["OK"],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "etf_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [10],
                "trade_date": [mon],
                "available_date": [tue],
                "unit_nav": [4.04],
                "accum_nav": [4.50],
                "fund_shares": [5e8],
                "share_available_date": [tue],
            }
        ),
        partition_key="2026",
    )
    writer.write_dataset_frame(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300],
                "trade_date": [mon],
                "available_date": [tue],
                "total_market_cap": [5e13],
                "float_market_cap": [4e13],
                "pe": [12.0],
                "pe_ttm": [12.5],
                "pb": [1.4],
                "turnover_rate": [0.01],
            }
        ),
    )

    reader = LakePartitionReader(lake_root=lake_root)
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )

    post_mon = QueryClock.post_close(mon)
    pre_tue = QueryClock.pre_open(tue)

    # Announcements & idx_valuation_daily: hidden POST_CLOSE(mon), visible PRE_OPEN(tue)
    assert query.query("fin_statement_vintages", clock=post_mon).is_empty()
    assert query.query("fin_statement_vintages", clock=pre_tue).height == 1

    assert query.query("corp_insider_trade_events", clock=post_mon).is_empty()
    assert query.query("corp_insider_trade_events", clock=pre_tue).height == 1

    assert query.query("idx_valuation_daily", clock=post_mon).is_empty()
    assert query.query("idx_valuation_daily", clock=pre_tue).height == 1

    # Domestic ETF: bar at POST_CLOSE(mon); etf_nav_daily hidden until PRE_OPEN(tue)
    etf_bar_post = query.query("etf_bar_daily", clock=post_mon)
    assert etf_bar_post.height == 1
    assert etf_bar_post["close"].item() == pytest.approx(4.05)
    assert query.query("etf_nav_daily", clock=post_mon).is_empty()

    etf_nav_pre = query.query("etf_nav_daily", clock=pre_tue)
    assert etf_nav_pre.height == 1
    assert etf_nav_pre["unit_nav"].item() == pytest.approx(4.04)
    assert etf_nav_pre["fund_shares"].item() == pytest.approx(5e8)


def test_cn_bond_saturday_clamps_to_friday_and_wave1_optional_skip(
    tmp_path: Path,
) -> None:
    ref_store, _ = _seed_stores(tmp_path)
    seen_dates: list[date] = []

    class _StubBondProvider:
        def __init__(self, fail_empty: bool = False) -> None:
            self._fail_empty = fail_empty

        def fetch(
            self,
            *,
            start_date: date,
            end_date: date,
            prior_frame: pl.DataFrame | None = None,
        ) -> CnBondYieldFetchResult:
            seen_dates.append(end_date)
            if self._fail_empty:
                raise EmptyLakeBondCurveUnavailableError("not published yet")
            return CnBondYieldFetchResult(
                frame=pl.DataFrame(
                    {
                        "indicator_code": ["CN_BOND_YIELD_10Y"],
                        "obs_date": [end_date],
                        "period_end": [end_date],
                        "available_date": [end_date],
                        "value": [0.021],
                        "frequency": ["daily"],
                        "source": ["chinabond"],
                    }
                ),
                provider_used="chinabond",
                degraded_reason=None,
            )

    # Saturday 2026-05-16 clamps to Friday 2026-05-15
    handler = _build_cn_rate_wave_handler(
        cn_bond_provider=cast("CnBondYieldProvider", _StubBondProvider()),
        lake_reader=None,
        reference_store=ref_store,
    )
    batch = handler(date(2026, 5, 16))
    assert seen_dates == [date(2026, 5, 15)]
    assert batch.frame["trade_date"].to_list() == [date(2026, 5, 15)]
    assert batch.frame["yield_rate"].to_list() == pytest.approx([0.021])

    # Wave 1 empty-lake bond curve unavailable -> optional_skip=True (does not raise)
    handler_skip = _build_cn_rate_wave_handler(
        cn_bond_provider=cast(
            "CnBondYieldProvider", _StubBondProvider(fail_empty=True)
        ),
        lake_reader=None,
        reference_store=ref_store,
        allow_empty_lake_skip=True,
    )
    skip_batch = handler_skip(date(2026, 5, 15))
    assert skip_batch.optional_skip is True


def test_dq_yaml_vwap_interval_and_board_limit_ratios(tmp_path: Path) -> None:
    _, cat_store = _seed_stores(tmp_path)
    gate = LakeDQGateService(catalog_store=cat_store)
    # Normal A-share bar: close=10.50 > vwap=10.10 (amount < close * volume!)
    # Previously triggered false positive on 602,745 rows; now passes cleanly!
    normal_stock = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [date(2026, 5, 11), date(2026, 5, 12)],
            "open": [10.0, 10.5],
            "high": [10.6, 12.6],
            "low": [9.9, 10.4],
            "close": [10.5, 12.6],  # +20% ChiNext limit-up!
            "pre_close": [10.0, 10.5],
            "volume": [1000.0, 1000.0],
            "amount": [10_100.0, 11_500.0],  # VWAP inside [low, high]
            "adj_factor": [1.0, 1.0],
            "up_limit": [12.0, 12.6],
            "down_limit": [8.0, 8.4],
            "limit_rule": ["chinext_20pct", "chinext_20pct"],
            "limit_source": ["exchange", "exchange"],
            "is_suspended": [False, False],
            "adj_status": ["OK", "OK"],
        }
    )
    outcome = gate.evaluate("eq_bar_daily", normal_stock)
    assert outcome.business_issues == ()
    assert outcome.status == "ready"


@pytest.mark.pit
def test_fred_60_indicators_decimal_rate_vintagedates_and_h15_h41_h10_nfci_pit(
    tmp_path: Path,
) -> None:
    assert len(FRED_INDICATORS) == 60
    series_ids = {ind.series_id for ind in FRED_INDICATORS.values()}
    assert {"T5YIFR", "INDPRO", "RSAFS"}.issubset(series_ids)
    assert "CBBTCUSD" not in series_ids
    assert "CBETHUSD" not in series_ids

    class _StubFredClient:
        def __init__(self) -> None:
            self.obs_calls: list[dict[str, Any]] = []
            self.vintage_calls: list[dict[str, Any]] = []

        def get_series_vintage_dates(
            self,
            series_id: str,
            *,
            realtime_start: str | None = None,
            realtime_end: str | None = None,
        ) -> list[str]:
            self.vintage_calls.append(
                {"series_id": series_id, "realtime_start": realtime_start}
            )
            return ["2026-05-08"] if series_id == "UNRATE" else []

        def get_series_observations(
            self,
            series_id: str,
            observation_start: str,
            observation_end: str,
            *,
            realtime_start: str | None = None,
            realtime_end: str | None = None,
            output_type: int | None = None,
        ) -> pl.DataFrame:
            self.obs_calls.append(
                {
                    "series_id": series_id,
                    "observation_start": observation_start,
                    "realtime_start": realtime_start,
                    "output_type": output_type,
                }
            )
            if series_id == "DGS10":
                # H.15 daily yield: obs Monday 2026-05-11 released Tuesday 2026-05-12
                return pl.DataFrame(
                    {
                        "date": [date(2026, 5, 11)],
                        "value": [4.25],
                        "realtime_start": [date(2026, 5, 12)],
                        "realtime_end": [date(9999, 12, 31)],
                    }
                )
            if series_id == "UNRATE":
                return pl.DataFrame(
                    {
                        "date": [date(2026, 4, 1)],
                        "value": [4.1],
                        "realtime_start": [date(2026, 5, 8)],
                        "realtime_end": [date(9999, 12, 31)],
                    }
                )
            if series_id == "WALCL":
                # H.4.1 weekly Fed balance sheet: Wed 2026-05-13 released Thu 2026-05-14
                return pl.DataFrame(
                    {
                        "date": [date(2026, 5, 13)],
                        "value": [7_000_000.0],
                        "realtime_start": [date(2026, 5, 14)],
                        "realtime_end": [date(9999, 12, 31)],
                    }
                )
            if series_id == "DEXCHUS":
                # H.10 weekly FX release: Fri 2026-05-08 released Mon 2026-05-11
                return pl.DataFrame(
                    {
                        "date": [date(2026, 5, 8)],
                        "value": [7.20],
                        "realtime_start": [date(2026, 5, 11)],
                        "realtime_end": [date(9999, 12, 31)],
                    }
                )
            if series_id == "NFCI":
                # Multi-vintage non-PIT series (previously caused 18x read duplicates)
                return pl.DataFrame(
                    {
                        "date": [date(2026, 5, 1), date(2026, 5, 1)],
                        "value": [-0.40, -0.42],
                        "realtime_start": [date(2026, 5, 6), date(2026, 5, 13)],
                        "realtime_end": [date(2026, 5, 12), date(9999, 12, 31)],
                    }
                )
            return pl.DataFrame(
                schema={
                    "date": pl.Date,
                    "value": pl.Float64,
                    "realtime_start": pl.Date,
                    "realtime_end": pl.Date,
                }
            )

    stub = _StubFredClient()
    adapter = MacroFredAdapter.__new__(MacroFredAdapter)
    adapter._client = cast("FredClient", stub)

    synced = adapter.sync_alfred_incremental(
        [
            "US_BOND_YIELD_10Y",
            "US_UNRATE",
            "US_FED_BALANCE_SHEET",
            "FX_USDCNY_H10",
            "US_CHICAGO_NFCI",
        ],
        target_date=date(2026, 5, 15),
        last_sync_date=date(2026, 5, 1),
    )

    # Verify % -> decimal_rate scaling and output_type=1 / 1776-07-04
    dgs10 = synced.filter(pl.col("indicator_code") == "US_BOND_YIELD_10Y")
    assert dgs10["value"].item() == pytest.approx(0.0425)
    assert dgs10["unit"].item() == "decimal_rate"
    assert dgs10["realtime_start"].item() == date(2026, 5, 12)

    unrate = synced.filter(pl.col("indicator_code") == "US_UNRATE")
    assert unrate["value"].item() == pytest.approx(0.041)
    assert unrate["unit"].item() == "decimal_rate"
    assert all(
        c["realtime_start"] == "1776-07-04" and c["output_type"] == 1
        for c in stub.obs_calls
    )

    # Persist into Lake and verify H.15 / H.4.1 / H.10 / NFCI read-side PIT & 0-dups
    ref_store, cat_store = _seed_stores(tmp_path)
    macro_df, rate_df = split_us_macro_and_rate_yields(
        synced, reference_store=ref_store
    )
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_partition("macro_us_indicator_vintages", macro_df, partition_key="all")
    writer.write_partition("rate_us_yield_daily", rate_df, partition_key="all")
    reader = LakePartitionReader(lake_root=lake_root)
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )

    # H.15 DGS10 -> rate_us_yield_daily: obs 5/11, rel 5/12 -> hidden POST_CLOSE(5/12),
    # visible PRE_OPEN(5/13)
    assert query.query(
        "rate_us_yield_daily", clock=QueryClock.post_close(date(2026, 5, 12))
    ).is_empty()
    q_wed_pre_rate = query.query(
        "rate_us_yield_daily", clock=QueryClock.pre_open(date(2026, 5, 13))
    )
    assert q_wed_pre_rate["yield_rate"].to_list() == pytest.approx([0.0425])

    # H.10 DEXCHUS: obs 5/8, rel 5/11 -> hidden POST_CLOSE(5/11), visible PRE_OPEN(5/12)
    assert (
        query.query(
            "macro_us_indicator_vintages",
            clock=QueryClock.post_close(date(2026, 5, 11)),
        )
        .filter(pl.col("indicator_code") == "FX_USDCNY_H10")
        .is_empty()
    )
    assert (
        query.query(
            "macro_us_indicator_vintages",
            clock=QueryClock.pre_open(date(2026, 5, 12)),
        )
        .filter(pl.col("indicator_code") == "FX_USDCNY_H10")
        .height
        == 1
    )

    # H.4.1 WALCL: obs 5/13, rel 5/14 -> hidden POST_CLOSE(5/14), visible PRE_OPEN(5/15)
    assert (
        query.query(
            "macro_us_indicator_vintages",
            clock=QueryClock.post_close(date(2026, 5, 14)),
        )
        .filter(pl.col("indicator_code") == "US_FED_BALANCE_SHEET")
        .is_empty()
    )
    q_fri_pre = query.query(
        "macro_us_indicator_vintages", clock=QueryClock.pre_open(date(2026, 5, 15))
    )
    assert (
        q_fri_pre.filter(pl.col("indicator_code") == "US_FED_BALANCE_SHEET").height == 1
    )

    # NFCI: 2 vintages (5/6 & 5/13) -> 0 dupes on PRE_OPEN(5/15), latest -0.42 wins
    nfci_fri = q_fri_pre.filter(pl.col("indicator_code") == "US_CHICAGO_NFCI")
    assert nfci_fri.height == 1
    assert nfci_fri["value"].item() == pytest.approx(-0.42)

    # Regression (local-214 live sign-off): incremental PIT vintage probe must omit
    # realtime_start so FRED /series/vintagedates does not HTTP 500 on empty windows,
    # and must filter ``>= probe_start`` locally instead.
    stub.vintage_calls.clear()
    stub.obs_calls.clear()
    existing_only_unrate = synced.filter(pl.col("indicator_code") == "US_UNRATE")
    adapter.sync_alfred_incremental(
        ["US_UNRATE"],
        existing_frame=existing_only_unrate,
        target_date=date(2026, 5, 15),
        last_sync_date=date(2026, 5, 10),
    )
    assert stub.vintage_calls == [{"series_id": "UNRATE", "realtime_start": None}]
    # Vintage 2026-05-08 < probe_start 2026-05-10 -> filtered locally, 0 obs fetches
    assert stub.obs_calls == []

    stub.vintage_calls.clear()
    adapter.sync_alfred_incremental(
        ["US_UNRATE"],
        existing_frame=existing_only_unrate,
        target_date=date(2026, 5, 15),
        last_sync_date=date(2026, 5, 1),
    )
    assert stub.vintage_calls == [{"series_id": "UNRATE", "realtime_start": None}]
    # Vintage 2026-05-08 >= probe_start 2026-05-01 -> triggers full PIT sync
    assert len(stub.obs_calls) == 1


@pytest.mark.pit
def test_etf_lagged_premium_excludes_same_day_nav_available_date_and_atomic_replace(
    tmp_path: Path,
) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    # Seed a QDII ETF
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=3,
                vendor_code="513100.SH",
                ticker="513100",
                name="纳指ETF",
                asset_class="etf",
                exchange="SSE",
                board="main",
                list_date=date(2013, 5, 15),
                delist_date=None,
                is_active=True,
                etf_category="qdii",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=1,
            )
        ]
    )
    mon = date(2026, 5, 11)
    tue = date(2026, 5, 12)
    wed = date(2026, 5, 13)
    daily = pl.DataFrame(
        {
            "ts_code": ["513100.SH", "513100.SH", "513100.SH"],
            "trade_date": ["20260511", "20260512", "20260513"],
            "open": [1.50, 1.52, 1.54],
            "high": [1.55, 1.56, 1.58],
            "low": [1.48, 1.50, 1.52],
            "close": [1.50, 1.55, 1.54],
            "pre_close": [1.49, 1.50, 1.55],
            "vol": [1000.0, 1000.0, 1000.0],
            "amount": [1500.0, 1550.0, 1540.0],
        }
    )
    adj = pl.DataFrame(
        {
            "ts_code": ["513100.SH", "513100.SH", "513100.SH"],
            "trade_date": ["20260511", "20260512", "20260513"],
            "adj_factor": [1.0, 1.0, 1.0],
        }
    )
    # Monday 2026-05-11 QDII (nav_lag_days=1) NAV has nav_available_date = tue (5/12).
    # Must stay None on mon and tue (allow_exact_matches=False: nav_avail < trade_date),
    # and become visible on wed (nav_available_date=tue < wed)!
    nav = pl.DataFrame(
        {
            "ts_code": ["513100.SH"],
            "nav_date": ["20260511"],
            "ann_date": ["20260512"],
            "unit_nav": [1.40],
        }
    )

    class _StubEtfClient:
        def __init__(self, responses: dict[str, pl.DataFrame]) -> None:
            self._responses = responses

        def query(
            self, api_name: str, fields: str | None = None, **params: Any
        ) -> pl.DataFrame:
            _ = fields
            df = self._responses.get(api_name, pl.DataFrame())
            if (
                not df.is_empty()
                and "trade_date" in params
                and "trade_date" in df.columns
            ):
                return df.filter(pl.col("trade_date") == params["trade_date"])
            if not df.is_empty() and "nav_date" in params and "nav_date" in df.columns:
                return df.filter(pl.col("nav_date") == params["nav_date"])
            return df

        def query_each(self, items: list[Any], fn: Any) -> list[pl.DataFrame]:
            return [fn(self, item) for item in items]

    etf_client = _StubEtfClient(
        {
            "fund_daily": daily,
            "fund_adj": adj,
            "fund_nav": nav,
        }
    )
    bars = fetch_etf_bar_daily_dates(
        client=cast("TushareClient", etf_client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[mon, tue, wed],
    )
    navs = fetch_etf_nav_daily_dates(
        client=cast("TushareClient", etf_client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[mon, tue, wed],
    )
    # Monday 2026-05-11 QDII (nav_lag_days=1, ann_date=2026-05-12) NAV becomes visible
    # strictly at PRE_OPEN(wed = 2026-05-13), never on mon or tue!
    assert navs.height == 1
    assert navs["available_date"].item() == wed

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_partition("etf_bar_daily", bars, partition_key="2026")
    writer.write_partition("etf_nav_daily", navs, partition_key="2026")
    reader = LakePartitionReader(lake_root=lake_root)
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    spine = EvaluationSpine(
        frame=bars.select("instrument_id", "trade_date").sort("trade_date"),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    aligned = query.query_aligned(
        "etf_nav_daily",
        spine=spine,
        clock=QueryClock.post_close(wed),
    ).join(
        bars.select("instrument_id", "trade_date", "close"),
        on=["instrument_id", "trade_date"],
    )
    by_day = {r["trade_date"]: r for r in aligned.to_dicts()}
    assert by_day[mon]["unit_nav"] is None
    assert by_day[tue]["unit_nav"] is None
    assert by_day[wed]["unit_nav"] == pytest.approx(1.40)
    assert (by_day[wed]["close"] - by_day[wed]["unit_nav"]) / by_day[wed][
        "unit_nav"
    ] == pytest.approx((1.54 - 1.40) / 1.40)

    # Verify write_dataset_frame honors options.merge_existing=False (atomic replace)
    stale = pl.DataFrame(
        {
            "indicator_code": ["US_UNRATE"],
            "series_id": ["UNRATE"],
            "obs_date": [date(2026, 4, 1)],
            "available_date": [date(2026, 5, 4)],
            "realtime_start": [date(2026, 5, 1)],
            "value": [0.049],
            "unit": ["decimal_rate"],
            "frequency": ["monthly"],
            "is_pit_revised": [True],
        }
    )
    writer.write_dataset_frame("macro_us_indicator_vintages", stale)
    fresh = stale.with_columns(
        pl.lit(date(2026, 5, 11)).alias("available_date"),
        pl.lit(date(2026, 5, 8)).alias("realtime_start"),
        pl.lit(0.041).alias("value"),
    )
    writer.write_dataset_frame(
        "macro_us_indicator_vintages",
        fresh,
        options=LakeWriteOptions(merge_existing=False),
    )
    persisted = reader.read_dataset("macro_us_indicator_vintages")
    assert persisted.height == 1
    assert persisted["realtime_start"].item() == date(2026, 5, 8)
    assert persisted["value"].item() == pytest.approx(0.041)
