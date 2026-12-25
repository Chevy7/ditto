"""Coverage unit tests for MetadataService, MarketService, and Lake stores."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore, LakeCommitRecord
from ditto_data.errors import IdentifierNotFoundError
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_data.services.market_service import MarketService
from ditto_data.services.market_types import AdjType
from ditto_data.services.metadata_service import (
    CalendarSessionQuery,
    MetadataService,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import SQLiteClient


def _seed_calendar(store: ReferenceStore, start: date, end: date) -> None:
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


def _make_lake(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakeCatalogStore, LakePartitionWriter, LakeQueryService]:
    state_root = tmp_path / "state"
    reference_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    _seed_calendar(reference_store, date(2025, 1, 1), date(2025, 12, 31))
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
    reader = LakePartitionReader(lake_root=lake_root)
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=catalog_store),
        reference_store=reference_store,
    )
    return reference_store, catalog_store, writer, query_svc


class _StubLakeQuery:
    """Minimal LakeQueryService stub for column-variant branch testing."""

    def __init__(
        self,
        frames: dict[str, pl.DataFrame],
        reference_store: ReferenceStore | None = None,
    ) -> None:
        self._frames = frames
        self.reference_store = reference_store
        self.calls: list[tuple[str, QueryClock, date | None, date | None]] = []

    def query(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        include_quarantined: bool = False,
    ) -> pl.DataFrame:
        _ = (instrument_ids, include_quarantined)
        self.calls.append((dataset_key, clock, start_date, end_date))
        return self._frames.get(dataset_key, pl.DataFrame())


class TestFundamentalStoreCoverage:
    """Behavioral coverage for FundamentalStore clock resolution and queries."""

    def test_clock_resolution_watermark_fallback_and_missing_error(
        self, tmp_path: Path
    ) -> None:
        _, catalog_store, writer, lake_query = _make_lake(tmp_path)
        fstore = FundamentalStore(lake_query=lake_query, catalog_store=catalog_store)

        with pytest.raises(ValueError, match="Cannot resolve QueryClock"):
            fstore.get_financial_raw()

        # Write fin_statement_vintages, fin_earnings_events, and dividend event tables
        raw_df = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "period_end_date": [date(2025, 3, 31), date(2025, 3, 31)],
                "first_ann_date": [date(2025, 4, 18), date(2025, 4, 18)],
                "ann_date": [date(2025, 4, 18), date(2025, 4, 18)],
                "available_date": [date(2025, 4, 21), date(2025, 4, 21)],
                "statement_type": ["income", "balance"],
                "report_type": [1, 1],
                "update_flag": [0, 0],
                "total_revenue": [1000.0, None],
                "operating_profit": [200.0, None],
                "net_profit_parent": [150.0, None],
                "basic_eps": [0.5, None],
                "total_assets": [None, 5000.0],
                "total_liabilities": [None, 2000.0],
                "parent_equity": [None, 3000.0],
                "operating_cash_flow": [None, None],
            },
            schema_overrides={
                "total_revenue": pl.Float64,
                "operating_profit": pl.Float64,
                "net_profit_parent": pl.Float64,
                "basic_eps": pl.Float64,
                "total_assets": pl.Float64,
                "total_liabilities": pl.Float64,
                "parent_equity": pl.Float64,
                "operating_cash_flow": pl.Float64,
            },
        )
        receipt = writer.write_partition(
            "fin_statement_vintages",
            raw_df,
            partition_key="2025",
        )
        # Advance dataset watermark past 2025-04-18 announcement date (T1.8 PRE_OPEN)
        catalog_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="fin_statement_vintages",
                partition_key="2025",
                wave="wave3",
                latest_business_date=date(2025, 4, 25),
                row_count=receipt.row_count,
                checksum_sha256=receipt.checksum_sha256,
            )
        )

        earnings_df = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "event_key": ["1:forecast:2025-03-31", "1:express:2025-03-31"],
                "event_type": ["forecast", "express"],
                "period_end_date": [date(2025, 3, 31), date(2025, 3, 31)],
                "ann_date": [date(2025, 4, 15), date(2025, 4, 18)],
                "available_date": [date(2025, 4, 16), date(2025, 4, 21)],
                "net_profit_yoy_min": [0.10, None],
                "net_profit_yoy_max": [0.20, None],
                "net_profit_min": [100.0, None],
                "net_profit_max": [120.0, None],
                "total_revenue": [None, 1000.0],
                "net_profit_parent": [None, 110.0],
                "summary": ["up", "ok"],
                "event_stage": ["forecast", "express"],
                "is_cancelled": [False, False],
                "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
            },
            schema_overrides={
                "net_profit_yoy_min": pl.Float64,
                "net_profit_yoy_max": pl.Float64,
                "net_profit_min": pl.Float64,
                "net_profit_max": pl.Float64,
                "total_revenue": pl.Float64,
                "net_profit_parent": pl.Float64,
            },
        )
        writer.write_partition("fin_earnings_events", earnings_df, partition_key="all")

        ref_div = pl.DataFrame(
            {
                "instrument_id": [1],
                "event_key": ["1:2025-05-10"],
                "ann_date": [date(2025, 4, 10)],
                "imp_ann_date": [date(2025, 4, 10)],
                "available_date": [date(2025, 4, 11)],
                "ex_date": [date(2025, 5, 10)],
                "record_date": [date(2025, 5, 9)],
                "pay_date": [date(2025, 5, 11)],
                "cash_div_per_share_pretax": [0.5],
                "stock_div_per_share": [0.0],
                "bonus_share_ratio": [0.0],
                "transfer_share_ratio": [0.0],
                "share_listing_date": [None],
                "stage": ["实施"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
            },
            schema_overrides={"share_listing_date": pl.Date},
        )
        writer.write_partition("corp_dividend_events", ref_div, partition_key="all")

        etf_div = pl.DataFrame(
            {
                "instrument_id": [2],
                "event_key": ["2:2025-05-12"],
                "ann_date": [date(2025, 4, 10)],
                "available_date": [date(2025, 4, 11)],
                "ex_date": [date(2025, 5, 12)],
                "record_date": [date(2025, 5, 11)],
                "pay_date": [date(2025, 5, 15)],
                "cash_div_per_unit": [0.08],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
            }
        )
        writer.write_partition("etf_dividend_events", etf_div, partition_key="all")

        # Watermark fallback (clock=None, end=None): watermark past ann_date (T1.8)
        all_raw = fstore.get_financial_raw()
        assert all_raw.height == 2

        # Financial TTM query with explicit clock returns empty frame when none written
        clock = QueryClock.post_close(date(2025, 6, 1))
        assert fstore.get_financial_ttm(clock=clock).is_empty()

        # Statement type filtering + explicit clock + date objects
        inc_only = fstore.get_financial_raw(
            clock=clock,
            statement_type="income",
            start=date(2025, 1, 1),
            end=date(2025, 6, 1),
        )
        assert inc_only.height == 1
        assert inc_only["statement_type"][0] == "income"

        # Earnings events unfiltered (event_type=None) vs filtered
        assert fstore.get_earnings_events(clock=clock).height == 2
        assert (
            fstore.get_earnings_events(clock=clock, event_type="forecast").height == 1
        )

        # Dividends: stock vs ETF with ISO string end date
        stock_divs = fstore.get_dividend(end="2025-06-01", etf=False)
        etf_divs = fstore.get_dividend(clock=clock, etf=True)
        assert stock_divs.height == 1
        assert etf_divs.height == 1
        assert etf_divs["cash_div_per_unit"][0] == pytest.approx(0.08)


class TestCapitalStoreCoverage:
    """Behavioral coverage for CapitalStore endpoints and empty/filter branches."""

    def test_capital_store_endpoints_watermark_fallback_and_empty_branches(
        self, tmp_path: Path
    ) -> None:
        state_root = tmp_path / "state"
        reference_store = ReferenceStore(state_root)
        catalog_store = LakeCatalogStore(state_root)
        _seed_calendar(reference_store, date(2025, 1, 1), date(2025, 12, 31))
        d1 = date(2025, 5, 6)
        clock = QueryClock.post_close(d1)

        reference_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=3_000_001,
                    vendor_code="000300.SH",
                    ticker="000300",
                    name="沪深300",
                    asset_class="index",
                    exchange="SSE",
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=3_000_002,
                    vendor_code="000905.SH",
                    ticker="000905",
                    name="中证500",
                    asset_class="index",
                    exchange="SSE",
                    is_active=True,
                ),
            ]
        )
        stub_frames: dict[str, pl.DataFrame] = {
            "eq_valuation_daily": pl.DataFrame(
                {"instrument_id": [1], "trade_date": [d1], "pe": [12.0]}
            ),
            "eq_chip_distribution_daily": pl.DataFrame(
                {"instrument_id": [1], "trade_date": [d1], "winner_rate": [0.55]}
            ),
            "idx_constituent_weight_monthly": pl.DataFrame(
                {
                    "index_instrument_id": [3_000_001, 3_000_002],
                    "instrument_id": [1, 2],
                    "obs_date": [d1, d1],
                    "weight": [0.05, 0.02],
                }
            ),
            "idx_valuation_daily": pl.DataFrame(
                {
                    "instrument_id": [3_000_001, 3_000_002],
                    "trade_date": [d1, d1],
                    "pe": [11.5, 22.0],
                }
            ),
            "corp_share_unlock_events": pl.DataFrame(
                {"instrument_id": [1], "ann_date": [d1], "unlock_shares": [1000.0]}
            ),
            "corp_repurchase_events": pl.DataFrame(
                {"instrument_id": [1], "ann_date": [d1], "amount": [50000.0]}
            ),
            "corp_holder_count_events": pl.DataFrame(
                {"instrument_id": [1], "ann_date": [d1], "holder_count": [12000]}
            ),
            "corp_insider_trade_events": pl.DataFrame(
                {"instrument_id": [1], "ann_date": [d1], "change_shares": [5000.0]}
            ),
        }
        stub_lake = _StubLakeQuery(stub_frames, reference_store=reference_store)
        cstore = CapitalStore(
            lake_query=cast(LakeQueryService, stub_lake),
            catalog_store=catalog_store,
        )

        # Missing watermark + no clock/end raises ValueError
        with pytest.raises(ValueError, match="Cannot resolve QueryClock"):
            cstore.get_valuation_metrics()

        # Commit watermark so clock resolves from watermark
        catalog_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="eq_valuation_daily",
                partition_key="2025",
                wave="w1",
                latest_business_date=d1,
                row_count=1,
                checksum_sha256="a" * 64,
            )
        )
        assert cstore.get_valuation_metrics().height == 1
        assert cstore.get_cyq_perf(clock=clock).height == 1

        # Margin & pledge empty table branch
        assert cstore.get_margin_trading(clock=clock).is_empty()
        assert cstore.get_pledge_ratio(clock=clock).is_empty()

        # Pledge-only -> empty margin; margin-only -> empty pledge
        stub_frames["corp_equity_pledge_weekly"] = pl.DataFrame(
            {"instrument_id": [1], "trade_date": [d1], "pledge_ratio": [0.1]}
        )
        assert cstore.get_margin_trading(clock=clock).is_empty()

        del stub_frames["corp_equity_pledge_weekly"]
        stub_frames["eq_margin_daily"] = pl.DataFrame(
            {"instrument_id": [1], "trade_date": [d1], "margin_buy_balance": [1e8]}
        )
        assert cstore.get_pledge_ratio(clock=clock).is_empty()

        # Index weights & valuation filtered and unfiltered
        assert cstore.get_index_weights(clock=clock).height == 2
        assert cstore.get_index_weights(clock=clock, index_code="000300.SH").height == 1
        assert cstore.get_index_valuation(clock=clock).height == 2
        assert (
            cstore.get_index_valuation(clock=clock, index_codes=["000905.SH"]).height
            == 1
        )

        # Share float, repurchase, holder number, holder trade, moneyflow, top_list_inst
        assert cstore.get_moneyflow(end="2025-05-06").is_empty()
        assert cstore.get_top_list_inst(clock=clock, start=d1, end=d1).is_empty()
        assert cstore.get_share_float(clock=clock).height == 1
        assert cstore.get_repurchase(clock=clock).height == 1
        assert cstore.get_holder_number(clock=clock).height == 1
        assert cstore.get_holder_trade(clock=clock).height == 1


class TestMarketServiceCoverage:
    """Coverage for MarketService clock resolution, bars, and ETF projections."""

    def test_market_service_clock_resolution_and_all_endpoints(
        self, tmp_path: Path
    ) -> None:
        state_root = tmp_path / "state"
        reference_store = ReferenceStore(state_root)
        catalog_store = LakeCatalogStore(state_root)
        _seed_calendar(reference_store, date(2025, 1, 1), date(2025, 12, 31))
        d1 = date(2025, 5, 6)
        clock = QueryClock.post_close(d1)

        reference_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=3_000_001,
                    vendor_code="000300.SH",
                    ticker="000300",
                    name="沪深300",
                    asset_class="index",
                    exchange="SSE",
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=3_000_002,
                    vendor_code="000905.SH",
                    ticker="000905",
                    name="中证500",
                    asset_class="index",
                    exchange="SSE",
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=5_000_001,
                    vendor_code="IF",
                    ticker="IF",
                    name="沪深300股指期货",
                    asset_class="futures",
                    exchange="CFFEX",
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=5_000_002,
                    vendor_code="IC",
                    ticker="IC",
                    name="中证500股指期货",
                    asset_class="futures",
                    exchange="CFFEX",
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=6_000_001,
                    vendor_code="USDCNY",
                    ticker="USDCNY",
                    name="美元人民币",
                    asset_class="fx",
                    exchange="CFETS",
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=7_000_001,
                    vendor_code="XAUUSD",
                    ticker="XAUUSD",
                    name="现货黄金",
                    asset_class="commodity",
                    exchange="SGE",
                    is_active=True,
                ),
            ]
        )
        stub_frames: dict[str, pl.DataFrame] = {
            "etf_bar_daily": pl.DataFrame(
                {
                    "instrument_id": [10, 11],
                    "trade_date": [d1, d1],
                    "open": [3.5, 4.0],
                    "high": [3.6, 4.1],
                    "low": [3.4, 3.9],
                    "close": [3.55, 4.05],
                    "pre_close": [3.5, 4.0],
                    "adj_factor": [1.2, 1.0],
                },
            ),
            "etf_nav_daily": pl.DataFrame(
                {
                    "instrument_id": [10, 11],
                    "trade_date": [d1, d1],
                    "unit_nav": [3.54, None],
                    "accum_nav": [4.10, None],
                    "fund_shares": [1e8, None],
                    "available_date": [d1, d1],
                    "share_available_date": [d1, None],
                },
                schema_overrides={
                    "unit_nav": pl.Float64,
                    "accum_nav": pl.Float64,
                    "fund_shares": pl.Float64,
                    "share_available_date": pl.Date,
                },
            ),
            "idx_bar_daily": pl.DataFrame(
                {
                    "instrument_id": [3_000_001, 3_000_002],
                    "trade_date": [d1, d1],
                    "close": [3800.0, 5600.0],
                }
            ),
            "fut_index_basis_daily": pl.DataFrame(
                {
                    "instrument_id": [5_000_001, 5_000_002],
                    "trade_date": [d1, d1],
                    "basis": [-10.0, -25.0],
                }
            ),
            "fx_bar_daily": pl.DataFrame(
                {
                    "instrument_id": [6_000_001],
                    "trade_date": [d1],
                    "close": [7.2],
                }
            ),
            "commodity_spot_bar_daily": pl.DataFrame(
                {
                    "instrument_id": [7_000_001],
                    "trade_date": [d1],
                    "close": [2400.0],
                }
            ),
            "eq_limit_hit_daily": pl.DataFrame(
                {
                    "instrument_id": [1],
                    "trade_date": [d1],
                    "limit_type": ["U"],
                }
            ),
        }
        stub_lake = _StubLakeQuery(stub_frames, reference_store=reference_store)
        svc = MarketService(
            lake_query=cast(LakeQueryService, stub_lake),
            catalog_store=catalog_store,
        )

        # Clock resolution: missing watermark & no clock/end raises ValueError
        with pytest.raises(ValueError, match="Cannot resolve QueryClock"):
            svc.get_limit_list()

        # Clock resolution from end date (date object and ISO string)
        assert svc.get_limit_list(end=d1).height == 1
        assert svc.get_stock_bars(start="2025-05-01", end="2025-05-06").is_empty()

        # Clock resolution from watermark
        catalog_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="eq_limit_hit_daily",
                partition_key="2025",
                wave="w1",
                latest_business_date=d1,
                row_count=1,
                checksum_sha256="b" * 64,
            )
        )
        assert svc.get_limit_list().height == 1

        # ETF bars (string adj & enum adj) + NAV + share projections
        etf_bars = svc.get_etf_bars(clock=clock, adj="none", start=d1, end=d1)
        assert etf_bars.height == 2
        assert svc.get_etf_bars(clock=clock, adj=AdjType.NONE).height == 2
        nav_df = svc.get_etf_nav(clock=clock)
        assert nav_df.height == 1
        assert nav_df["instrument_id"][0] == 10
        share_df = svc.get_fund_share(clock=clock)
        assert share_df.height == 1
        assert share_df["instrument_id"][0] == 10

        # Empty ETF nav -> empty NAV and share projections
        stub_frames["etf_nav_daily"] = pl.DataFrame()
        assert svc.get_etf_nav(clock=clock).is_empty()
        assert svc.get_fund_share(clock=clock).is_empty()

        # Index bars, futures basis, fx/commodity filtered & unfiltered
        assert svc.get_index_bars(clock=clock).height == 2
        assert svc.get_index_bars(clock=clock, index_codes=["000300.SH"]).height == 1
        assert svc.get_index_futures_basis(clock=clock).height == 2
        assert svc.get_index_futures_basis(clock=clock, symbols=["IF"]).height == 1
        assert svc.get_fx_commodity_bars(clock=clock).height == 2
        assert svc.get_fx_commodity_bars(clock=clock, symbols=["USDCNY"]).height == 1


class TestMetadataServiceCoverage:
    """Behavioral coverage for Calendar, Instrument, and Universe facades."""

    def test_calendar_session_query_and_facade_boundaries(self, tmp_path: Path) -> None:
        store = ReferenceStore(tmp_path / "state")
        # Sun 05-04 (closed, no prior open), Mon open, Tue closed, Wed open
        store.upsert_trading_calendar(
            "SSE",
            [
                (date(2025, 5, 4), False),
                (date(2025, 5, 5), True),
                (date(2025, 5, 6), False),
                (date(2025, 5, 7), True),
            ],
        )
        svc = MetadataService(reference_store=store)
        session_q = CalendarSessionQuery(store)

        assert session_q.calendar_status(date(2025, 5, 5)) == "open"
        assert session_q.calendar_status("2025-05-06") == "closed"
        assert session_q.calendar_status("2025-05-10") == "missing"
        assert session_q.calendar_status(cast(Any, None)) == "missing"

        # Previous & next session: found vs gap
        assert session_q.previous_session_or_gap(date(2025, 5, 7)) == (
            date(2025, 5, 5),
            False,
        )
        assert session_q.previous_session_or_gap(date(2025, 5, 5)) == (
            date(2025, 5, 4),
            True,
        )
        assert session_q.next_session_or_gap(date(2025, 5, 5)) == (
            date(2025, 5, 7),
            False,
        )
        assert session_q.next_session_or_gap(date(2025, 5, 7)) == (
            date(2025, 5, 8),
            True,
        )

        # CalendarFacade & MetadataService delegations
        assert svc.list_trading_days("2025-05-04", "2025-05-07") == [
            "2025-05-05",
            "2025-05-07",
        ]
        cal_df = svc.calendar.list_calendar_range("2025-05-05", "2025-05-07")
        assert cal_df.height == 3
        assert svc.calendar.list_calendar_range("2024-01-01", "2024-01-02").is_empty()

        assert svc.is_trading_day(date(2025, 5, 5)) is True
        assert svc.is_trading_day("2025-05-06") is False
        assert svc.calendar.is_trading_day(cast(Any, None)) is False

        assert svc.get_last_trading_day(date(2025, 5, 5)) == "2025-05-05"
        assert svc.get_last_trading_day("2025-05-06") == "2025-05-05"
        assert svc.get_last_trading_day("2025-05-04") is None
        assert svc.calendar.get_last_trading_day(cast(Any, None)) is None
        assert svc.calendar.previous_session_or_gap(date(2025, 5, 7)) == (
            date(2025, 5, 5),
            False,
        )

    def test_instrument_facade_resolution_st_industries_and_etf_snapshots(
        self, tmp_path: Path
    ) -> None:
        store = ReferenceStore(tmp_path / "state")
        d1 = date(2025, 5, 6)

        # Without sqlite_client, accessing .universe raises RuntimeError
        bare_svc = MetadataService(reference_store=store)
        with pytest.raises(RuntimeError, match="sqlite_client"):
            _ = bare_svc.universe
        # Without lake_query, find_industries returns empty DF
        assert bare_svc.instrument.find_industries().is_empty()
        # With no ETFs and no watermark, snapshots is empty
        assert bare_svc.instrument.list_etf_reference_snapshots() == []

        # Register instruments via MetadataService.register_instrument
        id_active = bare_svc.register_instrument(
            InstrumentMasterRow(
                instrument_id=1_000_001,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2010, 1, 1),
                is_active=True,
            )
        )
        assert id_active == 1_000_001
        store.upsert_instruments(
            [
                # Same bare ticker prefix in name exercises row.ticker != ticker
                InstrumentMasterRow(
                    instrument_id=1_000_002,
                    vendor_code="000002.SZ",
                    ticker="000002",
                    name="000001关联ST公司",
                    asset_class="stock",
                    exchange="SZSE",
                    list_date=date(2026, 1, 1),  # Listed AFTER asof
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=1_000_003,
                    vendor_code="000001.SH",
                    ticker="000001",
                    name="老退市公司",
                    asset_class="stock",
                    exchange="SSE",
                    list_date=date(2005, 1, 1),
                    delist_date=date(2020, 1, 1),  # Delisted BEFORE asof
                    is_active=False,
                ),
                InstrumentMasterRow(
                    instrument_id=1_000_004,
                    vendor_code="000001.BJ",
                    ticker="000001",
                    name="未来上市同码",
                    asset_class="stock",
                    exchange="BSE",
                    list_date=date(2026, 1, 1),  # Listed AFTER asof
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=2_000_001,
                    vendor_code="510300.SH",
                    ticker="510300",
                    name="沪深300ETF",
                    asset_class="etf",
                    exchange="SSE",
                    etf_category="broad_index",
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=2_000_002,
                    vendor_code="518880.SH",
                    ticker="518880",
                    name="黄金ETF",
                    asset_class="etf",
                    exchange="SSE",
                    etf_category="commodity",
                    is_active=True,
                ),
            ]
        )

        # find_securities with asof filters future-listed & delisted rows
        active_at = bare_svc.find_securities(asset_class="stock", asof=d1)
        assert active_at["instrument_id"].to_list() == [1_000_001]
        by_ticker = bare_svc.find_securities(source_tickers=["000001.SZ"])
        assert by_ticker["instrument_id"].to_list() == [1_000_001]
        assert bare_svc.find_securities(exchange="NONEXISTENT").is_empty()
        assert bare_svc.instrument.get_instrument(1_000_001) is not None
        assert bare_svc.instrument.get_instrument(9_999_999) is None
        assert 1_000_001 in bare_svc.list_instrument_ids(asset_class="stock")
        counts = bare_svc.instrument.exchange_counts(asset_class="stock")
        assert counts["SZSE"] == 2
        assert bare_svc.resolve_instrument_id("000001.SZ") == 1_000_001

        # Positional 7+ digit ID, non-matching search, and non-tushare source
        assert bare_svc.instrument.resolve_instrument_identifier("1000001") == 1_000_001
        assert bare_svc.instrument.resolve_instrument_identifier("9999999") is None
        assert bare_svc.instrument.resolve_instrument_identifier("平安") is None
        assert (
            bare_svc.instrument.resolve_instrument_identifier(
                "000001.SZ", source="custom_vendor"
            )
            == 1_000_001
        )
        # Bare ticker with asof skips non-exact, future-listed, and delisted rows
        assert (
            bare_svc.instrument.resolve_instrument_identifier(
                ticker="000001", asset_class="stock", asof=d1
            )
            == 1_000_001
        )
        # Strict standard_ticker not found raises IdentifierNotFoundError
        with pytest.raises(IdentifierNotFoundError):
            bare_svc.resolve_source_ticker(standard_ticker="999999.XSHG")

        # Batch and single ticker/name helpers
        batch = bare_svc.instrument.resolve_instrument_ids_batch(
            ["000001.SZ", "MISSING.SZ"]
        )
        assert batch == {"000001.SZ": 1_000_001}
        assert bare_svc.instrument.get_source_ticker(1_000_001) == "000001.SZ"
        assert bare_svc.instrument.get_source_ticker(9_999_999) is None
        assert bare_svc.instrument.get_source_tickers([1_000_001]) == {
            1_000_001: "000001.SZ"
        }
        assert bare_svc.instrument.get_stock_names([1_000_001]) == {
            1_000_001: "平安银行"
        }

        # ST status fallback without lake_query (checks 'ST' in name)
        st_fallback = bare_svc.instrument.get_st_status_batch([1_000_001, 1_000_002])
        assert st_fallback == {1_000_001: False, 1_000_002: True}

        # ETF reference category filter & snapshots
        broad = bare_svc.instrument.find_etf_reference(category="broad_index")
        assert broad["vendor_code"].to_list() == ["510300.SH"]
        snaps = bare_svc.instrument.list_etf_reference_snapshots()
        assert len(snaps) == 1
        assert snaps[0]["instrument_count"] == 2

    def test_instrument_facade_st_batch_and_industry_level_variants(
        self, tmp_path: Path
    ) -> None:
        state_root = tmp_path / "state"
        store = ReferenceStore(state_root)
        catalog_store = LakeCatalogStore(state_root)
        d1 = date(2025, 5, 6)
        clock = QueryClock.post_close(d1)
        store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=1_000_001,
                    vendor_code="000001.SZ",
                    ticker="000001",
                    name="平安银行",
                    asset_class="stock",
                    exchange="SZSE",
                    is_active=True,
                ),
                InstrumentMasterRow(
                    instrument_id=1_000_002,
                    vendor_code="000002.SZ",
                    ticker="000002",
                    name="*ST测试",
                    asset_class="stock",
                    exchange="SZSE",
                    is_active=True,
                ),
            ]
        )

        # With LakeQueryService stub: ST from ref_security_status_intervals
        from ditto_kernel.reference import TaxonomySectorRow

        store.upsert_taxonomy_sectors(
            [
                TaxonomySectorRow(
                    taxonomy="sw_pit",
                    sector_code="801780",
                    level=1,
                    sector_name="银行",
                    parent_code=None,
                ),
                TaxonomySectorRow(
                    taxonomy="sw_pit",
                    sector_code="801782",
                    level=2,
                    sector_name="股份制银行",
                    parent_code="801780",
                ),
                TaxonomySectorRow(
                    taxonomy="sw_pit",
                    sector_code="857821",
                    level=3,
                    sector_name="全国性股份制银行",
                    parent_code="801782",
                ),
                TaxonomySectorRow(
                    taxonomy="sw_pit",
                    sector_code="801010",
                    level=1,
                    sector_name="农林牧渔",
                    parent_code=None,
                ),
            ]
        )
        stub_frames: dict[str, pl.DataFrame] = {
            "ref_security_status_intervals": pl.DataFrame(
                {
                    "instrument_id": [1_000_001, 1_000_002],
                    "is_st": [True, False],
                    "effective_from": [d1, d1],
                    "effective_to": [date(9999, 12, 31), date(9999, 12, 31)],
                }
            ),
            "ref_industry_intervals": pl.DataFrame(),
        }
        lake_svc = MetadataService(
            reference_store=store,
            catalog_store=catalog_store,
            lake_query=cast(
                LakeQueryService, _StubLakeQuery(stub_frames, reference_store=store)
            ),
        )
        assert lake_svc.instrument.get_st_status_batch(
            [1_000_001, 1_000_002], clock=clock
        ) == {1_000_001: True, 1_000_002: False}

        stub_frames["ref_security_status_intervals"] = pl.DataFrame()
        assert lake_svc.instrument.get_st_status_batch(
            [1_000_001, 1_000_002], clock=clock
        ) == {1_000_001: False, 1_000_002: True}

        # find_industries: missing watermark -> empty; watermark + empty frame -> empty
        assert lake_svc.instrument.find_industries().is_empty()
        catalog_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="ref_industry_intervals",
                partition_key="all",
                wave="w1",
                latest_business_date=d1,
                row_count=2,
                checksum_sha256="c" * 64,
            )
        )
        assert lake_svc.instrument.find_industries().is_empty()

        # L1/L2/L3 column variants in ref_industry_intervals
        stub_frames["ref_industry_intervals"] = pl.DataFrame(
            {
                "taxonomy": ["sw_pit"],
                "l1_code": ["801780"],
                "l2_code": ["801782"],
                "l3_code": ["857821"],
            }
        )
        assert lake_svc.instrument.find_industries()["industry_id"].to_list() == [
            "801780"
        ]
        assert lake_svc.instrument.find_industries(level="L2")[
            "industry_id"
        ].to_list() == ["801782"]
        assert lake_svc.instrument.find_industries(level="L3")[
            "industry_id"
        ].to_list() == ["857821"]

        stub_frames["ref_industry_intervals"] = pl.DataFrame(
            {"taxonomy": ["sw_pit"], "l1_code": ["801010"]}
        )
        assert lake_svc.instrument.find_industries(clock=clock)[
            "industry_id"
        ].to_list() == ["801010"]

    def test_universe_facade_crud_constituents_and_rebalances(
        self, tmp_path: Path, sqlite_client: SQLiteClient
    ) -> None:
        store = ReferenceStore(tmp_path / "state")
        svc = MetadataService(reference_store=store, sqlite_client=sqlite_client)
        uf = svc.universe

        uf.create_universe("u_demo", "Demo Universe", description="initial")
        assert svc.get_universe("u_demo") is not None
        assert uf.list_universes_df().height == 1
        assert uf.update_universe("u_demo", "Demo Renamed", "updated") is True

        uf.add_constituents(
            "u_demo",
            [
                {
                    "instrument_id": 1_000_001,
                    "effective_from": "2025-01-02",
                    "effective_to": None,
                    "weight": 0.5,
                }
            ],
        )
        assert uf.get_members_at("u_demo", asof="2025-03-01").height == 1
        assert uf.get_constituent_instrument_ids("u_demo", asof="2025-03-01") == [
            1_000_001
        ]
        assert len(uf.get_constituent_history("u_demo")) == 1

        uf.remove_constituent("u_demo", 1_000_001, "2025-04-01")
        assert uf.get_members_at("u_demo", asof="2025-04-02").is_empty()

        replaced = uf.replace_constituents(
            "u_demo",
            [{"instrument_id": 1_000_002, "weight": 1.0}],
            effective_date="2025-05-01",
        )
        assert replaced == 1

        uf.rebuild_universe(
            "u_rebuilt",
            [
                {
                    "instrument_id": 1_000_001,
                    "effective_from": "2025-01-02",
                    "effective_to": None,
                }
            ],
            name="Rebuilt Universe",
        )
        assert uf.get_constituent_instrument_ids("u_rebuilt", asof="2025-03-01") == [
            1_000_001
        ]

        uf.record_rebalance("u_demo", "2025-06-30", description="Mid-year rebalance")
        rebalances = uf.list_rebalances("u_demo")
        assert len(rebalances) == 1
        nxt = uf.get_next_rebalance("u_demo", "2025-06-01")
        assert nxt is not None
        assert nxt["rebalance_date"] == "2025-06-30"

        uf.create_universe("u_temp", "Disposable Universe")
        uf.delete_universe("u_temp")
        assert svc.get_universe("u_temp") is None
