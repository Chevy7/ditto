"""Comprehensive unit, PIT, CI-gate, and multiprocess lock tests for local-214."""

from __future__ import annotations

import multiprocessing
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
import yaml
from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import DataValidationError, SourceFetchError
from ditto_data.ingestion.fetchers._fetcher_primitives import assert_exchange_coverage
from ditto_data.ingestion.fetchers.corporate_events import (
    ShareFloatFetchOptions,
    fetch_corp_equity_pledge_weekly_dates,
    fetch_smart_repurchase_range,
    fetch_smart_share_float_range,
)
from ditto_data.ingestion.fetchers.equities import fetch_equity_daily_dates
from ditto_data.ingestion.fetchers.equities_smart import (
    fetch_eq_margin_daily_dates,
    fetch_ref_margin_eligibility_intervals,
)
from ditto_data.ingestion.fetchers.etfs import (
    fetch_etf_bar_daily_dates,
    fetch_etf_dividend_range,
    fetch_etf_nav_daily_dates,
)
from ditto_data.ingestion.fetchers.etfs_normalize import ETF_NAV_COALESCE_COLUMNS
from ditto_data.ingestion.fetchers.indices_futures import (
    fetch_index_futures_basis_range,
    fetch_ref_industry_member,
)
from ditto_data.ingestion.guards import EmptySuspectError
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.corporate_events import (
    active_unlock_versions,
    aggregate_share_float_by_unlock_date,
    classify_and_dedup_repurchases,
    enrich_event_lifecycle_columns,
    filter_implemented_etf_dividends,
    unresolved_repurchase,
)
from ditto_data.lake.intervals import OPEN_ENDED_SENTINEL
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import (
    LAKE_SCHEMAS,
    compute_dividend_terms_hash,
    empty_lake_frame,
    validate_and_align_frame,
)
from ditto_data.lake.writer import LakePartitionWriter, LakeWriteOptions
from ditto_data.quality.checkers.business import BusinessChecker, _SafeRuleExprParser
from ditto_data.quality.lake_dq_gate import LAKE_DQ_RULE_FILES, LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_data.services import lake_runtime
from ditto_data.services.capital_store import CapitalStore
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.sources.tushare.client import (
    TushareClient,
    observe_tushare_field_omissions,
)
from ditto_data.sources.tushare.transport.gateway_response import (
    validate_tushare_response,
)
from ditto_data.sources.tushare.transport.rate_limiter import TushareRateLimitConfig
from ditto_kernel.etf_taxonomy import classify_etf_record
from ditto_kernel.lake_alignment import EvaluationSpine
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _seed_weekdays(store: ReferenceStore, start: date, end: date) -> None:
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


def _multiprocess_write_worker(
    lake_root_str: str,
    state_root_str: str,
    instrument_id: int,
    ts_code: str,
    trade_date_iso: str,
) -> int:
    """Top-level spawnable worker for cross-process partition write lock tests."""
    catalog_store = LakeCatalogStore(Path(state_root_str))
    writer = LakePartitionWriter(
        lake_root=Path(lake_root_str),
        catalog_store=catalog_store,
        lock_timeout=30.0,
    )
    del ts_code
    row = pl.DataFrame(
        {
            "instrument_id": [instrument_id],
            "trade_date": [date.fromisoformat(trade_date_iso)],
            "open": [10.0],
            "high": [10.5],
            "low": [9.8],
            "close": [10.2],
            "pre_close": [10.0],
            "volume": [10000.0],
            "amount": [102000.0],
            "adj_factor": [1.0],
            "up_limit": [11.0],
            "down_limit": [9.0],
            "limit_rule": ["main_10pct"],
            "limit_source": ["exchange"],
            "is_suspended": [False],
            "adj_status": ["OK"],
        }
    )
    receipt = writer.write_partition(
        "eq_bar_daily",
        row,
        partition_key="2026",
        merge_existing=True,
        options=LakeWriteOptions(lock_timeout=30.0),
    )
    return receipt.row_count


# ---------------------------------------------------------------------------
# T2.1: ETF Wave 4 coalesce, fund_adj fail-closed, gap share_change, metadata
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_t21_wave4_etf_coalesce_preserves_nav_and_shares_on_empty_zone(
    tmp_path: Path,
) -> None:
    """Wave 4 empty/failing etf_share_size keeps prior 2d persisted NAV & shares."""
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2001,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="broad_index",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            )
        ]
    )
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=catalog_store
    )
    reader = LakePartitionReader(tmp_path / "lake")

    # Seed 2 persisted sessions with valid unit_nav & fund_share from prior wave.
    class _SeedClient:
        def query_each(
            self, items: list[Any], fn: Callable[..., pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [fn(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            day = str(params.get("trade_date") or params.get("nav_date") or "")
            if api_name == "fund_daily":
                close = 4.0 if day == "20260609" else 4.1
                return pl.DataFrame(
                    {
                        "ts_code": ["510300.SH"],
                        "trade_date": [day],
                        "open": [close],
                        "high": [close],
                        "low": [close],
                        "close": [close],
                        "pre_close": [4.0],
                        "vol": [1000.0],
                        "amount": [4000.0],
                    }
                )
            if api_name == "fund_adj":
                return pl.DataFrame(
                    {"ts_code": ["510300.SH"], "trade_date": [day], "adj_factor": [1.2]}
                )
            if api_name == "etf_share_size":
                nav = 3.98 if day == "20260609" else 4.08
                sh = 1000.0 if day == "20260609" else 1050.0
                return pl.DataFrame(
                    {
                        "trade_date": [day],
                        "ts_code": ["510300.SH"],
                        "nav": [nav],
                        "total_share": [sh],
                    }
                )
            return pl.DataFrame()

    seeded_bars = fetch_etf_bar_daily_dates(
        client=cast(TushareClient, _SeedClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2026, 6, 9), date(2026, 6, 10)),
        lake_reader=reader,
    )
    writer.write_partition("etf_bar_daily", seeded_bars, partition_key="2026")
    seeded_nav = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, _SeedClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2026, 6, 9), date(2026, 6, 10)),
        lake_reader=reader,
    )
    writer.write_partition("etf_nav_daily", seeded_nav, partition_key="2026")

    # An invalid request must not be treated like an unpublished share snapshot.
    class _RejectedShareClient(_SeedClient):
        def __init__(self, code: int) -> None:
            self.code = code

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            if api_name == "etf_share_size":
                validate_tushare_response(
                    {"code": self.code, "msg": "参数错误", "data": None}
                )
            if api_name in {"fund_nav", "fund_share"}:
                pytest.fail("unexpected fallback after a parameter rejection")
            return super().query(api_name, fields, **params)

    for code in (403, 50101):
        with pytest.raises(SourceFetchError, match="参数错误"):
            fetch_etf_nav_daily_dates(
                client=cast(TushareClient, _RejectedShareClient(code)),
                reference_store=ref_store,
                catalog_store=catalog_store,
                trade_dates=(date(2026, 6, 9),),
                lake_reader=reader,
                coalesce_existing=True,
            )

    # A failed request cannot be published as an empty day or displace settled rows.
    class _ProxyFailure(_SeedClient):
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            if api_name == "etf_share_size":
                raise RuntimeError("transient proxy error")
            if api_name in {"fund_nav", "fund_share"}:
                pytest.fail("a failed request is not an unpublished day")
            return super().query(api_name, fields, **params)

    before = reader.read_partition("etf_nav_daily", "2026")
    with pytest.raises(RuntimeError, match="transient proxy error"):
        fetch_etf_nav_daily_dates(
            client=cast(TushareClient, _ProxyFailure()),
            reference_store=ref_store,
            catalog_store=catalog_store,
            trade_dates=(date(2026, 6, 9), date(2026, 6, 10)),
            lake_reader=reader,
            coalesce_existing=True,
        )
    assert reader.read_partition("etf_nav_daily", "2026").equals(before)

    # A successful empty result can use the fund feeds and coalesce both days.
    class _EmptyAuxWave4Client(_SeedClient):
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            if api_name in {"etf_share_size", "fund_nav", "fund_share"}:
                return pl.DataFrame()
            return super().query(api_name, fields, **params)

    refetched = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, _EmptyAuxWave4Client()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2026, 6, 9), date(2026, 6, 10)),
        lake_reader=reader,
        coalesce_existing=True,
    )
    writer.write_partition(
        "etf_nav_daily",
        refetched,
        partition_key="2026",
        merge_existing=True,
        options=LakeWriteOptions(coalesce_columns=ETF_NAV_COALESCE_COLUMNS),
    )

    stored = reader.read_partition("etf_nav_daily", "2026").sort("trade_date")
    rows = stored.to_dicts()
    assert len(rows) == 2
    assert rows[0]["unit_nav"] == pytest.approx(3.98)
    assert rows[0]["fund_shares"] == pytest.approx(10_000_000.0)
    assert rows[1]["unit_nav"] == pytest.approx(4.08)
    assert rows[1]["fund_shares"] == pytest.approx(10_500_000.0)

    # Partial-null Wave 4 (share arrives while NAV is null) coalesces prior unit_nav!
    class _PartialShareOnlyWave4Client(_SeedClient):
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            day = str(params.get("trade_date") or "")
            if api_name == "etf_share_size":
                return pl.DataFrame(
                    {
                        "trade_date": [day],
                        "ts_code": ["510300.SH"],
                        "nav": [None],
                        "total_share": [1100.0 if day == "20260610" else 1000.0],
                    }
                )
            if api_name in {"fund_nav", "fund_share"}:
                return pl.DataFrame()
            return super().query(api_name, fields, **params)

    partial_refetched = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, _PartialShareOnlyWave4Client()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2026, 6, 9), date(2026, 6, 10)),
        lake_reader=reader,
        coalesce_existing=True,
    )
    writer.write_partition(
        "etf_nav_daily",
        partial_refetched,
        partition_key="2026",
        merge_existing=True,
        options=LakeWriteOptions(coalesce_columns=ETF_NAV_COALESCE_COLUMNS),
    )
    stored2 = (
        reader.read_partition("etf_nav_daily", "2026").sort("trade_date").to_dicts()
    )
    assert stored2[0]["unit_nav"] == pytest.approx(3.98)
    assert stored2[1]["unit_nav"] == pytest.approx(4.08)
    assert stored2[1]["fund_shares"] == pytest.approx(11_000_000.0)


@pytest.mark.unit
def test_t21_etf_fund_adj_failure_is_fail_closed_and_gap_nulls_share_change(
    tmp_path: Path,
) -> None:
    """fund_adj errors fail closed; share_change_1d is None across a trading-day gap."""
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2001,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="broad_index",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            )
        ]
    )

    class _BrokenAdjClient:
        def query_each(
            self, items: list[Any], fn: Callable[..., pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [fn(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            day = str(params.get("trade_date") or "")
            if api_name == "fund_daily":
                return pl.DataFrame(
                    {
                        "ts_code": ["510300.SH"],
                        "trade_date": [day],
                        "open": [4.0],
                        "high": [4.0],
                        "low": [4.0],
                        "close": [4.0],
                        "pre_close": [4.0],
                        "vol": [100.0],
                        "amount": [400.0],
                    }
                )
            if api_name == "fund_adj":
                raise RuntimeError("fund_adj 502 Bad Gateway")
            return pl.DataFrame()

    with pytest.raises(RuntimeError, match="fund_adj 502"):
        fetch_etf_bar_daily_dates(
            client=cast(TushareClient, _BrokenAdjClient()),
            reference_store=ref_store,
            catalog_store=catalog_store,
            trade_dates=(date(2026, 6, 10),),
        )

    # Gap test: seed 06-08, skip 06-09, fetch 06-10 -> no fabricated 06-09 row.
    class _GapClient:
        def query_each(
            self, items: list[Any], fn: Callable[..., pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [fn(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            day = str(params.get("trade_date") or "")
            if api_name == "etf_share_size":
                sh = 1000.0 if day == "20260608" else 1200.0
                return pl.DataFrame(
                    {
                        "trade_date": [day],
                        "ts_code": ["510300.SH"],
                        "nav": [4.0],
                        "total_share": [sh],
                    }
                )
            return pl.DataFrame()

    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=catalog_store
    )
    reader = LakePartitionReader(tmp_path / "lake")
    mon = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, _GapClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2026, 6, 8),),
    )
    writer.write_partition("etf_nav_daily", mon, partition_key="2026")
    wed = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, _GapClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2026, 6, 10),),
        lake_reader=reader,
    )
    assert wed["trade_date"].to_list() == [date(2026, 6, 10)]
    assert wed["available_date"][0] == date(2026, 6, 11)
    assert wed["share_available_date"][0] == date(2026, 6, 11)
    assert wed["fund_shares"][0] == pytest.approx(12_000_000.0)


@pytest.mark.unit
def test_t21_etf_three_table_master_backfills_delist_date_and_metadata(
    tmp_path: Path,
) -> None:
    """etf_basic + fund_basic(market='E', status='D') + etf_index drive master rules."""
    store = ReferenceStore(tmp_path / "state")

    class _MasterClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            if api_name == "etf_basic" and params.get("list_status") == "L":
                return pl.DataFrame(
                    {
                        "ts_code": ["513999.SH", "588999.SH"],
                        "csname": ["某全球精选", "某创新领航"],
                        "extname": ["某全球精选", "某创新领航"],
                        "etf_type": ["QDII", "境内"],
                        "index_code": ["NDX.GI", "000688.SH"],
                        "exchange": ["SH", "SH"],
                        "list_status": ["L", "L"],
                        "list_date": ["20220101", "20220101"],
                    }
                )
            if api_name == "etf_basic" and params.get("list_status") == "D":
                return pl.DataFrame(
                    {
                        "ts_code": ["510888.SH"],
                        "csname": ["已退市示例ETF"],
                        "extname": ["已退市示例ETF"],
                        "etf_type": ["境内"],
                        "index_code": ["000300.SH"],
                        "exchange": ["SH"],
                        "list_status": ["D"],
                        "list_date": ["20180101"],
                    }
                )
            if api_name == "fund_basic" and params == {"market": "E", "status": "D"}:
                return pl.DataFrame(
                    {"ts_code": ["510888.SH"], "delist_date": ["20240515"]}
                )
            if api_name == "etf_index":
                return pl.DataFrame(
                    {
                        "ts_code": ["NDX.GI", "000688.SH"],
                        "indx_name": ["纳斯达克100指数", "上证科创板50成份指数"],
                        "pub_party_name": ["NASDAQ", "中证指数有限公司"],
                    }
                )
            return pl.DataFrame()

    rows = lake_runtime._fetch_bootstrap_instruments(
        store,
        DataSourceSettings(tushare_token="tok"),
        client=cast(TushareClient, _MasterClient()),
    )
    by_code = {r.vendor_code: r for r in rows}
    # Delisted ETF gets its real delist_date from fund_basic(market="E", status="D").
    assert by_code["510888.SH"].delist_date == date(2024, 5, 15)
    assert by_code["510888.SH"].is_active is False
    # Structured etf_type="QDII" + NASDAQ publisher classifies as T+0 QDII (lag=2)
    # even without "纳斯达克"/"QDII" in the Chinese short name!
    assert by_code["513999.SH"].etf_category == "cross_border_qdii"
    assert by_code["513999.SH"].settlement_cycle == 0
    assert by_code["513999.SH"].nav_lag_days == 2
    # Structured index_code="000688.SH" sets 20% STAR limit_pct.
    assert by_code["588999.SH"].price_limit_rate == pytest.approx(0.20)
    # Direct unit test of classify_etf_record with HK publisher.
    hk_rule = classify_etf_record(
        ticker="513888.SH", name="港味精选", index_publisher="恒生指数有限公司"
    )
    assert hk_rule.etf_category == "hk_connect"
    assert hk_rule.settlement_cycle == 0


# ---------------------------------------------------------------------------
# T2.2: Exchange coverage gate, field omission, shared limiter, ChinaBond,
#       margin_secs PIT, aligned business date, and multiprocess partition lock
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_t22_exchange_coverage_gate_detects_half_market_sync(tmp_path: Path) -> None:
    """SSE 35/35 + SZSE 0/35 triggers EmptySuspectError('Half-market sync...')."""
    store = ReferenceStore(tmp_path / "state")
    day = date(2026, 6, 12)
    sse_rows = [
        InstrumentMasterRow(
            instrument_id=100 + i,
            vendor_code=f"60{i:04d}.SH",
            ticker=f"60{i:04d}",
            name=f"SSE-{i}",
            asset_class="stock",
            exchange="SSE",
            board="main",
            list_date=date(2020, 1, 1),
        )
        for i in range(35)
    ]
    szse_rows = [
        InstrumentMasterRow(
            instrument_id=200 + i,
            vendor_code=f"00{i:04d}.SZ",
            ticker=f"00{i:04d}",
            name=f"SZSE-{i}",
            asset_class="stock",
            exchange="SZSE",
            board="main",
            list_date=date(2020, 1, 1),
        )
        for i in range(35)
    ]
    store.upsert_instruments([*sse_rows, *szse_rows])

    half_frame = pl.DataFrame(
        {
            "trade_date": [day] * 35,
            "instrument_id": [r.instrument_id for r in sse_rows],
        }
    )
    with pytest.raises(EmptySuspectError, match="Half-market sync detected on SZSE"):
        assert_exchange_coverage(
            half_frame,
            dataset_key="eq_bar_daily",
            reference_store=store,
            asset_class="stock",
        )


@pytest.mark.unit
def test_t22_single_date_guard_rejects_foreign_trade_date_echo(tmp_path: Path) -> None:
    """_collect_daily_parts fails closed when upstream ignores trade_date filter."""
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            )
        ]
    )

    class _EchoClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields, params
            if api_name == "daily":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "trade_date": ["19990104"],  # Foreign date!
                        "open": [10.0],
                        "high": [10.5],
                        "low": [9.8],
                        "close": [10.2],
                        "pre_close": [10.0],
                        "vol": [100.0],
                        "amount": [1000.0],
                    }
                )
            return pl.DataFrame()

    with pytest.raises(SourceFetchError, match="fall outside the requested trade date"):
        fetch_equity_daily_dates(
            client=cast(TushareClient, _EchoClient()),
            reference_store=store,
            trade_dates=(date(2026, 6, 12),),
        )


@pytest.mark.unit
def test_t22_upstream_field_omission_and_shared_query_each_limiter(
    respx_mock: Any,
    tmp_path: Path,
) -> None:
    """Omitted field emits UPSTREAM_FIELD_OMITTED; query_each shares one limiter."""
    store = LakeCatalogStore(tmp_path / "state")
    settings = DataSourceSettings(
        tushare_token="tok",
        http_base_url="http://api.tushare.pro",
    )
    respx_mock.post("http://api.tushare.pro").respond(
        200,
        json={
            "code": 0,
            "data": {
                # Requested ts_code,trade_date,fd_amount — proxy omits fd_amount!
                "fields": ["ts_code", "trade_date"],
                "items": [["000001.SZ", "20260612"]],
            },
        },
    )
    omitted_events: list[tuple[str, tuple[str, ...]]] = []

    def _on_omitted(api_name: str, missing: tuple[str, ...]) -> None:
        omitted_events.append((api_name, missing))
        store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="eq_limit_hit_daily",
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="UPSTREAM_FIELD_OMITTED",
                reason=f"{api_name}:{','.join(missing)}",
                disposition="open",
            )
        )

    with (
        observe_tushare_field_omissions(_on_omitted),
        TushareClient(
            settings=settings,
            rate_config=TushareRateLimitConfig(
                global_rate=500,
                daily_rate=500,
                derived_rate=500,
                special_rate=500,
                daily_quota=100,
            ),
        ) as client,
    ):
        client.query(
            "limit_list_d",
            "ts_code,trade_date,fd_amount",
            trade_date="20260612",
            limit=10,
            offset=0,
        )
        lane_limiter_ids: set[int] = set()

        def _capture_limiter(worker: TushareClient, item: str) -> pl.DataFrame:
            lane_limiter_ids.add(id(worker._limiter))
            return worker.query(
                "limit_list_d",
                "ts_code,trade_date",
                trade_date=item,
                limit=10,
                offset=0,
            )

        client.query_each(["20260611", "20260612"], _capture_limiter)
        assert lane_limiter_ids == {id(client._limiter)}
        assert client._limiter.daily_quota_used == 3

    assert omitted_events == [("limit_list_d", ("fd_amount",))]
    anomalies = store.list_dq_anomalies(dataset_key="eq_limit_hit_daily")
    assert any(a.rule_code == "UPSTREAM_FIELD_OMITTED" for a in anomalies)


@pytest.mark.unit
def test_t22_cn_bond_sixth_consecutive_carry_forward_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5 prior carried-forward CN_BOND_YIELD_10Y days trigger fail-closed on day 6."""
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=catalog_store
    )
    reader = LakePartitionReader(tmp_path / "lake")

    base_days = [
        date(2026, 6, 1),  # real
        date(2026, 6, 2),  # carry 1
        date(2026, 6, 3),  # carry 2
        date(2026, 6, 4),  # carry 3
        date(2026, 6, 5),  # carry 4
        date(2026, 6, 8),  # carry 5
    ]
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=8_000_001,
                vendor_code="CN10Y",
                ticker="CN10Y",
                name="China Sovereign Bond Yield 10Y",
                asset_class="rate",
                exchange="CHINABOND",
                is_active=True,
            )
        ]
    )
    prior = pl.DataFrame(
        {
            "instrument_id": [8_000_001] * len(base_days),
            "trade_date": base_days,
            "yield_rate": [0.021] * len(base_days),
        }
    )
    writer.write_partition("rate_cn_yield_daily", prior, partition_key="all")

    def _always_fail(
        self: CnBondYieldProvider, start_date: date, end_date: date
    ) -> pl.DataFrame:
        del self, start_date, end_date
        raise RuntimeError("upstream bond source down")

    provider = CnBondYieldProvider()
    monkeypatch.setattr(CnBondYieldProvider, "_fetch_eastmoney", _always_fail)
    monkeypatch.setattr(CnBondYieldProvider, "_fetch_chinabond", _always_fail)
    handler = lake_runtime._build_cn_rate_wave_handler(
        cn_bond_provider=provider,
        lake_reader=reader,
        reference_store=ref_store,
        allow_empty_lake_skip=False,
    )
    with pytest.raises(RuntimeError, match="exceeded 5 trading days"):
        handler(date(2026, 6, 9))


@pytest.mark.unit
@pytest.mark.pit
def test_t22_margin_secs_pre_open_and_pledge_next_pre_open_pit(
    tmp_path: Path,
) -> None:
    """margin_secs visible at PRE_OPEN(D); margin & pledge visible at PRE_OPEN(D+1)."""
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            )
        ]
    )
    fri = date(2026, 6, 12)
    mon = date(2026, 6, 15)

    class _MarginClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            if api_name == "margin_detail":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "trade_date": [params["trade_date"]],
                        "rzye": [1e9],
                        "rqye": [2e7],
                        "rzmre": [5e7],
                        "rqmcl": [1e5],
                    }
                )
            if api_name == "pledge_stat":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "end_date": [params["end_date"]],
                        "pledge_ratio": [12.5],
                        "total_share": [1000.0],
                    }
                )
            if api_name == "margin_secs":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "trade_date": [params["trade_date"]],
                        "name": ["平安银行"],
                        "exchange": ["SZSE"],
                    }
                )
            return pl.DataFrame()

    margin_frame = fetch_eq_margin_daily_dates(
        client=cast(TushareClient, _MarginClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(fri,),
    )
    margin_elig_frame = fetch_ref_margin_eligibility_intervals(
        client=cast(TushareClient, _MarginClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(fri,),
    )
    pledge_frame = fetch_corp_equity_pledge_weekly_dates(
        client=cast(TushareClient, _MarginClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(fri,),
    )
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=catalog_store
    )
    writer.write_partition("eq_margin_daily", margin_frame, partition_key="2026")
    writer.write_partition(
        "ref_margin_eligibility_intervals", margin_elig_frame, partition_key="all"
    )
    writer.write_partition(
        "corp_equity_pledge_weekly", pledge_frame, partition_key="2026"
    )
    lake_query = LakeQueryService(
        cache=LakeHotCache(
            reader=LakePartitionReader(tmp_path / "lake"), catalog_store=catalog_store
        ),
        reference_store=ref_store,
    )
    cap = CapitalStore(lake_query=lake_query, catalog_store=catalog_store)

    tue = date(2026, 6, 16)
    # Hidden on Friday (PRE_OPEN and POST_CLOSE).
    assert cap.get_margin_eligible(clock=QueryClock.pre_open(fri)).is_empty()
    assert cap.get_pledge_ratio(clock=QueryClock.pre_open(fri)).is_empty()
    assert cap.get_margin_eligible(clock=QueryClock.post_close(fri)).is_empty()
    assert cap.get_pledge_ratio(clock=QueryClock.post_close(fri)).is_empty()
    # At PRE_OPEN(Mon): ref_margin_eligibility_intervals & eq_margin_daily visible.
    assert cap.get_margin_eligible(clock=QueryClock.pre_open(mon)).height == 1
    assert cap.get_margin_trading(clock=QueryClock.pre_open(mon)).height == 1
    # Weekly CSDC pledge snapshot (offset_days=2 trading days) visible PRE_OPEN(Tue).
    assert cap.get_pledge_ratio(clock=QueryClock.pre_open(mon)).is_empty()
    pledge_tue = cap.get_pledge_ratio(clock=QueryClock.pre_open(tue))
    assert pledge_tue.height == 1
    assert pledge_tue["pledge_ratio"][0] == pytest.approx(0.125)


@pytest.mark.unit
def test_t22_aligned_business_date_and_multiprocess_partition_write_lock(
    tmp_path: Path,
) -> None:
    """get_aligned_business_date returns min watermark; 2 spawn procs lose 0 rows."""
    store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "lake"
    assert store.get_aligned_business_date(["eq_bar_daily", "etf_bar_daily"]) is None

    # Spawn two independent processes writing distinct stocks to 2026 partition.
    ctx = multiprocessing.get_context("spawn")
    with ctx.Pool(processes=2) as pool:
        results = pool.starmap(
            _multiprocess_write_worker,
            [
                (
                    str(lake_root),
                    str(tmp_path / "state"),
                    101,
                    "000001.SZ",
                    "2026-06-11",
                ),
                (
                    str(lake_root),
                    str(tmp_path / "state"),
                    102,
                    "000002.SZ",
                    "2026-06-12",
                ),
            ],
        )
    assert max(results) == 2
    reader = LakePartitionReader(lake_root)
    stored = reader.read_partition("eq_bar_daily", "2026").sort("instrument_id")
    assert stored["instrument_id"].to_list() == [101, 102]
    # Lock file created under runtime/locks/
    assert (
        tmp_path / "state" / "runtime" / "locks" / "lake_write_eq_bar_daily_2026.lock"
    ).exists()

    # Verify get_aligned_business_date returns min across datasets.
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=store)
    etf_row = empty_lake_frame("etf_bar_daily").vstack(
        pl.DataFrame(
            {
                "instrument_id": [2001],
                "trade_date": [date(2026, 6, 10)],
                "open": [4.0],
                "high": [4.0],
                "low": [4.0],
                "close": [4.0],
                "pre_close": [4.0],
                "volume": [100.0],
                "amount": [400.0],
                "adj_factor": [1.0],
                "up_limit": [4.4],
                "down_limit": [3.6],
                "limit_rule": ["etf_10pct"],
                "limit_source": ["rule_fallback"],
                "adj_status": ["OK"],
            },
            schema=LAKE_SCHEMAS["etf_bar_daily"],
        )
    )
    writer.write_partition("etf_bar_daily", etf_row, partition_key="2026")
    assert store.get_aligned_business_date(["eq_bar_daily", "etf_bar_daily"]) == date(
        2026, 6, 10
    )


# ---------------------------------------------------------------------------
# T2.3 & T2.4: DQ YAML CI hard gate, terms_hash, 7 event tables, futures basis
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_t23_ci_hard_gate_every_dq_rule_column_exists_in_lake_schema() -> None:
    """CI hard gate: 100% of business rule columns in LAKE_DQ_RULE_FILES exist."""
    repo_root = Path(__file__).resolve().parents[5]
    rules_dir = repo_root / "config" / "default" / "dq_rules"
    assert LAKE_DQ_RULE_FILES["eq_dragon_tiger_seat_daily"] == "top_inst.yml"

    checker = BusinessChecker()
    gate = LakeDQGateService(rules_dir=rules_dir)

    for dataset_key, filename in LAKE_DQ_RULE_FILES.items():
        path = rules_dir / filename
        assert path.is_file(), f"Missing DQ rule file for {dataset_key}: {path}"
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict)
        schema_cols = set(LAKE_SCHEMAS[dataset_key].keys())
        rules = gate._load_default_business_rules(dataset_key)

        for rule in rules:
            rule_type = rule.get("rule")
            if rule_type == "positive":
                for col in rule.get("columns", []):
                    assert col in schema_cols, (
                        f"{dataset_key} ({filename}) positive unknown col {col!r}"
                    )
            elif rule_type in {"range_check", "no_zero_volume"}:
                col = rule.get("column", "volume")
                assert col in schema_cols, (
                    f"{dataset_key} ({filename}) {rule_type} unknown col {col!r}"
                )
            elif rule_type == "expression":
                expr = str(rule.get("expr") or "")
                if expr.strip():
                    parser = _SafeRuleExprParser(expr, schema_cols)
                    parser.parse()
                    assert not parser.missing_columns, (
                        f"{dataset_key} ({filename}) expr {expr!r} references "
                        f"unknown columns {sorted(parser.missing_columns)}"
                    )
            elif rule_type == "volume_amount_consistency":
                assert {"volume", "amount"}.issubset(schema_cols)

        # Executing BusinessChecker on canonical empty frame must NOT raise ValueError.
        checker.check(empty_lake_frame(dataset_key), rules)


@pytest.mark.unit
def test_t23_ref_dividend_terms_hash_eliminates_float_pk_drift() -> None:
    """ref_dividend PK uses deterministic terms_hash with zero Float64 columns."""
    spec = LAKE_DATASET_SPECS["corp_dividend_events"]
    schema = LAKE_SCHEMAS["corp_dividend_events"]
    for pk_col in spec.primary_key_columns:
        assert schema[pk_col] != pl.Float64, f"Float64 PK column left: {pk_col}"
    assert "terms_hash" in spec.primary_key_columns
    # IEEE-754 noise (0.1 + 0.2 == 0.30000000000000004) hashes identically to 0.3.
    assert compute_dividend_terms_hash(0.1 + 0.2, 0.0, 1000.0) == (
        compute_dividend_terms_hash(0.3, 0.0, 1000.0)
    )


@pytest.mark.unit
def test_t23_share_float_bisection_6000_rows_and_consumer_aggregation(
    tmp_path: Path,
) -> None:
    """6000-row share_float window auto-bisects to single days; consumer aggregates."""
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            )
        ]
    )
    windows_seen: list[tuple[str, str]] = []

    class _CappedShareFloatClient:
        def query_each(
            self, items: list[Any], fn: Callable[..., pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [fn(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del api_name, fields
            s = str(params["start_date"])
            e = str(params["end_date"])
            windows_seen.append((s, e))
            if s < e:
                # Multi-day window hits 6000 rows (>= 5500 cap) -> bisects!
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"] * 6000,
                        "ann_date": ["20260501"] * 6000,
                        "float_date": [s] * 6000,
                        "float_share": [1.0] * 6000,
                        "float_ratio": [0.01] * 6000,
                        "holder_name": [f"H{i}" for i in range(6000)],
                        "share_type": ["首发原股东限售股份"] * 6000,
                    }
                )
            # Single day returns 2 split rows for same holder + 1 second holder.
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "000001.SZ", "000001.SZ"],
                    "ann_date": ["20260501", "20260501", "20260501"],
                    "float_date": [s, s, s],
                    "float_share": [
                        10.0,
                        5.0,
                        20.0,
                    ],  # shares
                    "float_ratio": [1.0, 0.5, 2.0],
                    "holder_name": ["股东A", "股东A", "股东B"],
                    "share_type": ["首发", "首发", "定增"],
                }
            )

    out = fetch_smart_share_float_range(
        client=cast(TushareClient, _CappedShareFloatClient()),
        reference_store=store,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 2),
        options=ShareFloatFetchOptions(chunk_days=2),
    )
    # Verified bisection happened: (0601, 0602) -> (0601, 0601) + (0602, 0602).
    assert windows_seen == [
        ("20260601", "20260602"),
        ("20260601", "20260601"),
        ("20260602", "20260602"),
    ]
    # Different quantities do not identify independent tranches. Retain
    # both holders, including the single 20-share lot for 股东B.
    day1 = out.filter(pl.col("unlock_date") == date(2026, 6, 1)).sort("holder_name")
    assert day1.height == 2
    assert day1["unlock_shares"].to_list() == [None, 20.0]
    assert day1["unlock_share_ratio"].to_list() == [None, 0.02]

    # Consumer aggregation collapses per (instrument_id, unlock_date) cleanly.
    agg = aggregate_share_float_by_unlock_date(out).sort("unlock_date")
    assert agg.height == 2
    assert agg["unlock_shares"].to_list() == [None, None]
    assert agg["unlock_share_ratio"].to_list() == [None, None]


@pytest.mark.unit
def test_t23_repurchase_future_ann_date_quarantine_and_cumulative_dedup(
    tmp_path: Path,
) -> None:
    """Future repurchase ann_date is quarantined; consumer dedups cumulative actuals."""
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            )
        ]
    )

    class _RepurchaseClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del api_name, fields, params
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"] * 4,
                    "ann_date": ["20260601", "20260605", "20260610", "20290101"],
                    "end_date": ["20260601", "20260531", "20260609", "20290101"],
                    "exp_date": ["20261231", "20261231", "20261231", "20291231"],
                    "proc": ["预案", "实施", "实施", "实施"],
                    "vol": [0.0, 100_000.0, 250_000.0, 999_999.0],
                    "amount": [5e7, 1e7, 2.5e7, 9e9],
                    "high_limit": [15.0, 15.0, 15.0, 15.0],
                    "low_limit": [10.0, 10.0, 10.0, 10.0],
                }
            )

    out = fetch_smart_repurchase_range(
        client=cast(TushareClient, _RepurchaseClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 12),
    )
    # 20290101 future row is quarantined!
    assert out.height == 3
    assert all(d <= date(2026, 6, 12) for d in out["ann_date"].to_list())
    assert out["max_price_limit"][0] == pytest.approx(15.0)
    anomalies = catalog_store.list_dq_anomalies(dataset_key="corp_repurchase_events")
    assert any(a.rule_code == "REPURCHASE_FUTURE_ANN_DATE" for a in anomalies)

    # Consumer separates plan vs actual and deduplicates monthly cumulative actuals!
    deduped = classify_and_dedup_repurchases(out)
    plans = deduped.filter(pl.col("repurchase_stage") == "plan")
    actuals = deduped.filter(pl.col("repurchase_stage") == "actual")
    assert plans.height == 1
    assert actuals.height == 1
    assert actuals["amount"][0] == pytest.approx(2.5e7)  # Latest cumulative end_date!


@pytest.mark.unit
def test_t23_etf_dividend_official_fields_and_industry_member_l3_seamless(
    tmp_path: Path,
) -> None:
    """etf_dividend keeps 16 official fields; ref_industry_member keeps L3/active."""
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=2001,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
            ),
        ]
    )

    class _EventClient:
        def query_each(
            self, items: list[Any], fn: Callable[..., pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [fn(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            if api_name == "fund_div":
                assert "ex_base" not in fields
                assert "baseline_year" not in fields
                assert "base_year" in fields
                assert "earpay_date" in fields
                return pl.DataFrame(
                    {
                        "ts_code": ["510300.SH", "510300.SH"],
                        "ann_date": ["20260610", "20260610"],
                        "imp_anndate": [None, "20260610"],
                        "base_date": ["20260601", "20260601"],
                        "div_proc": ["预案", "实施"],
                        "record_date": [None, "20260615"],
                        "ex_date": [None, "20260616"],
                        "pay_date": [None, "20260618"],
                        "earpay_date": [None, "20260618"],
                        "net_ex_date": [None, "20260616"],
                        "div_cash": [0.05, 0.05],
                        "base_unit": [1.0, 1.0],
                        "ear_distr": [1e6, 1e6],
                        "ear_amount": [2e6, 2e6],
                        "account_date": ["20260601", "20260601"],
                        "base_year": ["2026", "2026"],
                    }
                )
            if api_name == "index_member_all":
                if params.get("is_new") == "Y":
                    return pl.DataFrame(
                        {
                            "ts_code": ["000001.SZ"],
                            "l1_code": ["801780.SI"],
                            "l1_name": ["银行"],
                            "l2_code": ["801783.SI"],
                            "l2_name": ["股份制银行Ⅱ"],
                            "l3_code": ["857831.SI"],
                            "l3_name": ["股份制银行Ⅲ"],
                            "in_date": ["20240101"],
                            "out_date": [None],
                            "is_new": ["Y"],
                        }
                    )
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ", "000001.SZ"],
                        "l1_code": ["801790.SI", "801780.SI"],
                        "l1_name": ["非银金融", "银行"],
                        "l2_code": ["801791.SI", "801783.SI"],
                        "l2_name": ["多元金融", "股份制银行Ⅱ"],
                        "l3_code": ["857911.SI", "857831.SI"],
                        "l3_name": ["多元金融Ⅲ", "股份制银行Ⅲ"],
                        "in_date": ["20220101", "20240101"],
                        "out_date": ["20240101", "20250101"],
                        "is_new": ["N", "N"],
                    }
                )
            return pl.DataFrame()

    etf_div = fetch_etf_dividend_range(
        client=cast(TushareClient, _EventClient()),
        reference_store=store,
        start_date=date(2026, 6, 10),
        end_date=date(2026, 6, 10),
    )
    aligned_div = validate_and_align_frame("etf_dividend_events", etf_div)
    assert aligned_div.height == 2
    assert set(aligned_div["stage"].to_list()) == {"预案", "实施"}
    assert aligned_div.filter(pl.col("stage") == "预案")["ex_date"][0] is None

    ind = fetch_ref_industry_member(
        client=cast(TushareClient, _EventClient()),
        reference_store=store,
    )
    aligned_ind = validate_and_align_frame("ref_industry_intervals", ind)
    sw21 = aligned_ind.filter(pl.col("taxonomy") == "sw_2021").sort("effective_from")
    rows = sw21.to_dicts()
    assert len(rows) == 2
    # Chain-sealed half-open [2022-01-01, 2024-01-01) and [2024-01-01, 9999-12-31)!
    assert rows[0]["effective_to"] == date(2024, 1, 1)
    assert rows[0]["l3_code"] == "857911.SI"
    assert rows[1]["effective_from"] == date(2024, 1, 1)
    assert rows[1]["l3_code"] == "857831.SI"
    # Note: latest duplicate effective_from wins in project_and_seal_intervals.
    assert rows[1]["effective_to"] in {date(2025, 1, 1), OPEN_ENDED_SENTINEL}


@pytest.mark.unit
def test_t24_futures_basis_mapping_roll_and_delivery_day_zero_div_protection(
    tmp_path: Path,
) -> None:
    """Delivery day days_to_expiry==0 sets annualized_basis_rate=None (zero crash)."""
    store = ReferenceStore(tmp_path / "state")
    _seed_weekdays(store, date(2026, 6, 1), date(2026, 7, 31))

    class _BasisClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            if api_name == "fut_basic":
                return pl.DataFrame(
                    {
                        "ts_code": ["IF2606.CFX", "IF2607.CFX"],
                        "delist_date": ["20260619", "20260717"],
                    }
                )
            if api_name == "fut_mapping" and params.get("ts_code") == "IF.CFX":
                return pl.DataFrame(
                    {
                        "ts_code": ["IF.CFX", "IF.CFX", "IF.CFX"],
                        "trade_date": ["20260618", "20260619", "20260622"],
                        # Mapped to IF2606 on delivery day 06-19; rolls on 06-22.
                        "mapping_ts_code": ["IF2606.CFX", "IF2606.CFX", "IF2607.CFX"],
                    }
                )
            if api_name == "fut_daily" and params.get("ts_code") == "IF.CFX":
                return pl.DataFrame(
                    {
                        "ts_code": ["IF.CFX", "IF.CFX", "IF.CFX"],
                        "trade_date": ["20260618", "20260619", "20260622"],
                        "close": [3990.0, 4005.0, 3980.0],
                        "settle": [
                            3992.0,
                            None,
                            3982.0,
                        ],  # null settle falls back to close
                        "pre_settle": [3995.0, 3992.0, 4005.0],
                        "vol": [50000.0, 40000.0, 60000.0],
                        "oi": [80000.0, 70000.0, 90000.0],
                    }
                )
            return pl.DataFrame()

    spot = pl.DataFrame(
        {
            "index_code": ["000300.SH"] * 3,
            "trade_date": [date(2026, 6, 18), date(2026, 6, 19), date(2026, 6, 22)],
            "close": [4000.0, 4000.0, 4000.0],
        }
    )
    out = fetch_index_futures_basis_range(
        settings=DataSourceSettings(tushare_token="tok"),
        client=cast(TushareClient, _BasisClient()),
        reference_store=store,
        start_date=date(2026, 6, 18),
        end_date=date(2026, 6, 22),
        spot_index_daily=spot,
    ).sort("trade_date")
    rows = out.to_dicts()
    assert len(rows) == 3

    # Day 1 (06-18): 1 trading day to 06-19 expiry, not roll day.
    assert rows[0]["dominant_contract"] == "IF2606.CFX"
    assert rows[0]["days_to_expiry"] == 1
    assert rows[0]["is_roll_day"] is False
    assert rows[0]["pre_settle"] == pytest.approx(3995.0)
    assert rows[0]["annualized_basis_rate"] == pytest.approx((-10.0 / 4000.0) * 252.0)

    # Day 2 (06-19 delivery day): days_to_expiry == 0 -> annualized_basis_rate is None!
    assert rows[1]["dominant_contract"] == "IF2606.CFX"
    assert rows[1]["days_to_expiry"] == 0
    assert rows[1]["annualized_basis_rate"] is None
    assert rows[1]["futures_settle"] == pytest.approx(4005.0)  # fallback to close

    # Day 3 (06-22): rolled to IF2607.CFX -> is_roll_day=True, exact days to 07-17.
    assert rows[2]["dominant_contract"] == "IF2607.CFX"
    assert rows[2]["is_roll_day"] is True
    assert rows[2]["days_to_expiry"] == 19
    assert rows[2]["annualized_basis_rate"] == pytest.approx(
        (-20.0 / 4000.0) * (252.0 / 19.0)
    )


@pytest.mark.unit
def test_review_regressions_etf_rules_repurchase_null_exp_and_etf_div_null_proc(
    tmp_path: Path,
) -> None:
    """Correctness #3, #5, #6: ETF rule precedence, null-exp rounds, null div_proc."""
    # #3a: Domestic MSCI A50 ETF with etf_type="境内" stays T+1 broad_equity!
    msci_a50 = classify_etf_record(
        ticker="560050.SH",
        name="MSCI中国A50ETF",
        index_name="MSCI中国A50互联互通指数",
        etf_type="境内",
        index_code="746059.MI",
        index_publisher="MSCI",
    )
    assert msci_a50.etf_category == "broad_equity"
    assert msci_a50.settlement_cycle == 1
    assert msci_a50.nav_lag_days == 0

    # #3b: HK Connect ETF tagged etf_type="跨境" stays hk_connect (nav_lag_days=0)!
    hstech = classify_etf_record(
        ticker="513180.SH",
        name="恒生科技ETF",
        index_name="恒生科技指数",
        etf_type="跨境",
        index_code="HSTECH.HI",
        index_publisher="恒生指数有限公司",
    )
    assert hstech.etf_category == "hk_connect"
    assert hstech.settlement_cycle == 0
    assert hstech.nav_lag_days == 0

    # #5: Distinct null-expiration_date buyback rounds must NOT collapse into one row.
    rep = pl.DataFrame(
        {
            "instrument_id": [101, 101, 101],
            "ticker": ["000001.SZ"] * 3,
            "ann_date": [date(2025, 3, 1), date(2026, 5, 5), date(2026, 6, 5)],
            "cutoff_date": [date(2025, 2, 28), date(2026, 4, 30), date(2026, 5, 31)],
            "stage": ["完成", "实施", "实施"],
            "expiration_date": [None, None, None],
            "amount": [5e8, 1e8, 2e8],
        },
        schema={
            "instrument_id": pl.Int64,
            "ticker": pl.String,
            "ann_date": pl.Date,
            "cutoff_date": pl.Date,
            "stage": pl.String,
            "expiration_date": pl.Date,
            "amount": pl.Float64,
        },
    )
    deduped = classify_and_dedup_repurchases(rep).sort("ann_date")
    assert deduped.height == 2
    assert deduped["ann_date"].to_list() == [date(2025, 3, 1), date(2026, 6, 5)]
    assert deduped["amount"].to_list() == pytest.approx([5e8, 2e8])

    # #6: fund_div with null div_proc stays None (not "") and legacy dedup keeps 1 row.
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2001,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
            )
        ]
    )

    class _NullProcClient:
        def query_each(
            self, items: list[Any], fn: Callable[..., pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [fn(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del api_name, fields, params
            return pl.DataFrame(
                {
                    "ts_code": ["510300.SH"],
                    "ann_date": ["20260610"],
                    "div_proc": [None],
                    "ex_date": ["20260616"],
                    "record_date": ["20260615"],
                    "pay_date": ["20260618"],
                    "div_cash": [0.05],
                }
            )

    fetched = fetch_etf_dividend_range(
        client=cast(TushareClient, _NullProcClient()),
        reference_store=store,
        start_date=date(2026, 6, 10),
        end_date=date(2026, 6, 10),
    )
    assert fetched["stage"][0] is None
    combined = pl.concat([fetched, fetched.with_columns(pl.lit("实施").alias("stage"))])
    impl_only = filter_implemented_etf_dividends(combined)
    assert impl_only.height == 1
    assert impl_only["stage"][0] == "实施"


@pytest.mark.unit
def test_review_regressions_basis_single_day_roll_fail_closed_and_weekly_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Correctness #4, #7, #11 & Spec: live roll parity, fail-closed, Sat index."""
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 7, 31))
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
    reader = LakePartitionReader(lake_root)

    # Seed prior day 06-18 with dominant_contract=IF2606.CFX.
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=6_000_001,
                vendor_code="IF",
                ticker="IF",
                name="CFFEX IF Index Futures",
                asset_class="futures",
                exchange="CFFEX",
                is_active=True,
            )
        ]
    )
    writer.write_partition(
        "fut_index_basis_daily",
        pl.DataFrame(
            {
                "instrument_id": [6_000_001],
                "trade_date": [date(2026, 6, 18)],
                "dominant_contract": ["IF2606.CFX"],
                "futures_close": [3990.0],
                "futures_settle": [3992.0],
                "pre_settle": [3995.0],
                "spot_close": [4000.0],
                "basis": [-10.0],
                "basis_rate": [-0.0025],
                "annualized_basis_rate": [-0.63],
                "days_to_expiry": [1],
                "is_roll_day": [False],
                "volume": [50000.0],
                "open_interest": [120000.0],
            }
        ),
        partition_key="all",
    )

    class _RollClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            del args, kwargs

        def __enter__(self) -> _RollClient:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            responses: dict[tuple[str, str | None], pl.DataFrame] = {
                ("index_daily", "000300.SH"): pl.DataFrame(
                    {
                        "ts_code": ["000300.SH"],
                        "trade_date": ["20260619"],
                        "open": [4000.0],
                        "high": [4010.0],
                        "low": [3990.0],
                        "close": [4000.0],
                        "pre_close": [4000.0],
                        "vol": [1e7],
                        "amount": [1e10],
                        "pct_chg": [0.0],
                    }
                ),
                ("fut_basic", None): pl.DataFrame(
                    {"ts_code": ["IF2607.CFX"], "delist_date": ["20260717"]}
                ),
                ("fut_mapping", "IF.CFX"): pl.DataFrame(
                    {
                        "ts_code": ["IF.CFX"],
                        "trade_date": ["20260619"],
                        "mapping_ts_code": ["IF2607.CFX"],
                    }
                ),
                ("fut_daily", "IF.CFX"): pl.DataFrame(
                    {
                        "ts_code": ["IF.CFX"],
                        "trade_date": ["20260619"],
                        "close": [3985.0],
                        "settle": [3986.0],
                        "pre_settle": [3992.0],
                        "vol": [45000.0],
                        "oi": [110000.0],
                    }
                ),
            }
            ts_code = params.get("ts_code")
            return responses.get(
                (api_name, str(ts_code) if ts_code is not None else None),
                pl.DataFrame(),
            )

    monkeypatch.setattr(lake_runtime, "TushareClient", _RollClient)
    ts_settings = DataSourceSettings(tushare_token="tok")
    handlers = lake_runtime.build_lake_wave_handlers(
        cn_bond_provider=CnBondYieldProvider(),
        reference_store=ref_store,
        catalog_store=catalog_store,
        source_settings=ts_settings,
        lake_reader=reader,
    )
    basis_batch = handlers["fut_index_basis_daily"](date(2026, 6, 19))
    assert basis_batch.frame.height == 1
    assert basis_batch.frame["dominant_contract"][0] == "IF2607.CFX"
    assert basis_batch.frame["is_roll_day"][0] is True

    # #7: Saturday weekly idx_bar_daily queries past 7 days (catching Fri 06-19)!
    sat_batch = handlers["idx_bar_daily"](date(2026, 6, 20))
    assert sat_batch.optional_skip is False
    assert sat_batch.frame["trade_date"].to_list() == [date(2026, 6, 19)]
    assert sat_batch.partition_key == "2026"

    # Spec (c) #2: fut_mapping failure propagates fail-closed instead of swallowing!
    class _BrokenMappingClient(_RollClient):
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            if api_name == "fut_mapping":
                raise SourceFetchError("fut_mapping timeout", source="tushare")
            return super().query(api_name, fields, **params)

    spot = pl.DataFrame(
        {
            "index_code": ["000300.SH"],
            "trade_date": [date(2026, 6, 19)],
            "close": [4000.0],
        }
    )
    with pytest.raises(SourceFetchError, match="fut_mapping"):
        fetch_index_futures_basis_range(
            settings=ts_settings,
            client=cast(TushareClient, _BrokenMappingClient()),
            reference_store=ref_store,
            start_date=date(2026, 6, 19),
            end_date=date(2026, 6, 19),
            spot_index_daily=spot,
        )


@pytest.mark.unit
@pytest.mark.pit
def test_review_regression_qdii_lagged_premium_respects_trading_day_visibility(
    tmp_path: Path,
) -> None:
    """Spec (a) #1: QDII lagged_premium_rate only uses NAVs visible by trade_date."""
    store = ReferenceStore(tmp_path / "state")
    _seed_weekdays(store, date(2026, 6, 1), date(2026, 6, 30))
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2001,
                vendor_code="513100.SH",
                ticker="513100",
                name="纳指ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="cross_border_qdii",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=2,
            )
        ]
    )

    class _QdiiClient:
        def query_each(
            self, items: list[Any], fn: Callable[..., pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [fn(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            td = str(params.get("trade_date") or params.get("nav_date") or "")
            if api_name == "fund_daily":
                return pl.DataFrame(
                    {
                        "ts_code": ["513100.SH"],
                        "trade_date": [td],
                        "open": [1.0],
                        "high": [1.1],
                        "low": [0.99],
                        "close": [1.10 if td == "20260616" else 1.05],
                        "pre_close": [1.0],
                        "vol": [1000.0],
                        "amount": [1050.0],
                    }
                )
            if api_name == "fund_adj":
                return pl.DataFrame(
                    {"ts_code": ["513100.SH"], "trade_date": [td], "adj_factor": [1.0]}
                )
            if api_name == "etf_share_size":
                return pl.DataFrame(
                    {
                        "ts_code": ["513100.SH"],
                        "trade_date": [td],
                        "total_share": [1000.0],
                        "nav": [1.00 if td == "20260611" else 1.02],
                    }
                )
            return pl.DataFrame()

    # Thu 06-11 NAV (nav_lag_days=2 -> available Tue 06-16 PRE_OPEN).
    # On Thu 06-11 & Fri 06-12, Thu 06-11 NAV is hidden -> aligned unit_nav is None.
    # On Tue 06-16, Thu 06-11 NAV is visible -> (1.10 - 1.00) / 1.00 = 0.10.
    cat_store = LakeCatalogStore(tmp_path / "state")
    qdii_client = cast(TushareClient, _QdiiClient())
    trade_days = (date(2026, 6, 11), date(2026, 6, 12), date(2026, 6, 16))
    bars = fetch_etf_bar_daily_dates(
        client=qdii_client,
        reference_store=store,
        trade_dates=trade_days,
    ).sort("trade_date")
    navs = fetch_etf_nav_daily_dates(
        client=qdii_client,
        reference_store=store,
        trade_dates=trade_days,
    ).sort("trade_date")
    assert navs.filter(pl.col("trade_date") == date(2026, 6, 11))[
        "available_date"
    ].item() == date(2026, 6, 16)

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_partition("etf_bar_daily", bars, partition_key="2026")
    writer.write_partition("etf_nav_daily", navs, partition_key="2026")
    qs = LakeQueryService(
        cache=LakeHotCache(
            reader=LakePartitionReader(lake_root), catalog_store=cat_store
        ),
        reference_store=store,
    )
    spine = EvaluationSpine(
        frame=bars.select("instrument_id", "trade_date"),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    aligned = qs.query_aligned(
        "etf_nav_daily",
        spine=spine,
        clock=QueryClock.post_close(date(2026, 6, 16)),
    ).join(
        bars.select("instrument_id", "trade_date", "close"),
        on=["instrument_id", "trade_date"],
    )
    by_day = {row["trade_date"]: row for row in aligned.to_dicts()}
    assert by_day[date(2026, 6, 11)]["unit_nav"] is None
    assert by_day[date(2026, 6, 12)]["unit_nav"] is None
    assert by_day[date(2026, 6, 16)]["unit_nav"] == pytest.approx(1.00)
    assert (by_day[date(2026, 6, 16)]["close"] - 1.00) / 1.00 == pytest.approx(0.10)


@pytest.mark.unit
def test_edge_branches_corporate_events_schemas_writer_and_fetchers(
    tmp_path: Path,
) -> None:
    """Exercise empty/boundary/permission-degradation branches across Batch B."""
    from ditto_data.ingestion.fetchers._fetcher_primitives import (
        _collect_daily_parts,
        _DailyCollectOptions,
        _normalize_exchange_code,
        resolve_equity_instrument_ids,
    )
    from ditto_data.ingestion.fetchers.equities_pit import _load_dividend_ex_dates
    from ditto_data.lake.schemas import attach_dividend_terms_hash

    # corporate_events empty & plan-only / proposal-only paths
    assert aggregate_share_float_by_unlock_date(pl.DataFrame()).is_empty()
    empty_rep = classify_and_dedup_repurchases(pl.DataFrame())
    assert empty_rep.is_empty()
    assert "repurchase_stage" in empty_rep.columns
    plan_only = classify_and_dedup_repurchases(
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [date(2026, 6, 1)],
                "cutoff_date": [None],
                "expiration_date": [None],
                "stage": ["预案"],
            }
        )
    )
    assert plan_only["repurchase_stage"].to_list() == ["plan"]
    assert filter_implemented_etf_dividends(pl.DataFrame()).is_empty()
    proposal_only = filter_implemented_etf_dividends(
        pl.DataFrame(
            {
                "instrument_id": [2001],
                "ann_date": [date(2026, 6, 1)],
                "ex_date": [None],
                "stage": ["预案"],
            }
        )
    )
    assert proposal_only.is_empty()

    # schemas terms_hash non-numeric/NaN & empty frame branches
    assert compute_dividend_terms_hash("bad", float("nan"), None) == (
        compute_dividend_terms_hash(None, None, None)
    )
    empty_no_hash = pl.DataFrame(schema={"cash_div_per_share_pretax": pl.Float64})
    assert "terms_hash" in attach_dividend_terms_hash(empty_no_hash).columns
    empty_with_hash = pl.DataFrame(schema={"terms_hash": pl.Int64})
    assert attach_dividend_terms_hash(empty_with_hash).schema["terms_hash"] == pl.String

    # _normalize_exchange_code & resolve_equity_instrument_ids empty guard
    assert _normalize_exchange_code("BJ") == "BSE"
    assert _normalize_exchange_code("OTHER") == "OTHER"
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    assert resolve_equity_instrument_ids(
        pl.DataFrame(),
        reference_store=ref_store,
        catalog_store=catalog_store,
        inst_df=pl.DataFrame(),
        dataset_key="t",
    ).is_empty()
    assert_exchange_coverage(
        pl.DataFrame(),
        reference_store=ref_store,
        dataset_key="eq_bar_daily",
        asset_class="stock",
    )

    # _collect_daily_parts auxiliary_permission_degradable records L3 & returns empty
    class _PermDeniedClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del api_name, fields, params
            raise SourceFetchError(
                "抱歉\uff0c您没有接口访问权限",
                source="tushare",
                details={"status_code": 403},
            )

    degraded = _collect_daily_parts(
        cast(TushareClient, _PermDeniedClient()),
        "margin_secs",
        "ts_code,trade_date",
        (date(2026, 6, 12),),
        options=_DailyCollectOptions(
            auxiliary_permission_degradable=True,
            catalog_store=catalog_store,
            dataset_key="eq_margin_daily",
        ),
    )
    assert degraded.is_empty()
    anomalies = catalog_store.list_dq_anomalies(dataset_key="eq_margin_daily")
    assert any(a.rule_code == "AUXILIARY_PERMISSION_DEGRADED" for a in anomalies)

    # writer coalesce with non-overlapping PK + lock_timeout & _load_dividend_ex_dates
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
    reader = LakePartitionReader(lake_root)
    etf_div = enrich_event_lifecycle_columns(
        "etf_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [2001],
                "ann_date": [date(2026, 6, 5)],
                "stage": ["实施"],
                "ex_date": [date(2026, 6, 10)],
                "record_date": [date(2026, 6, 9)],
                "pay_date": [date(2026, 6, 12)],
                "cash_div_per_unit": [0.05],
            }
        ),
        reference_store=ref_store,
    )
    writer.write_partition(
        "etf_dividend_events",
        etf_div,
        partition_key="all",
        options=LakeWriteOptions(lock_timeout=15.0),
    )
    # Write a disjoint row with coalesce_columns to exercise non-overlapping path
    writer.write_partition(
        "etf_dividend_events",
        etf_div.with_columns(
            pl.lit(date(2026, 6, 12)).alias("ann_date"),
            pl.lit(date(2026, 6, 15)).alias("available_date"),
        ),
        partition_key="all",
        options=LakeWriteOptions(
            merge_existing=True,
            coalesce_columns=("cash_div_per_unit",),
            lock_timeout=15.0,
        ),
    )
    loaded_ex = _load_dividend_ex_dates(reader, "etf_dividend_events")
    assert loaded_ex is not None
    assert loaded_ex.height == 2

    # query_service available_date visibility for corp_equity_pledge_weekly
    _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    writer.write_partition(
        "corp_equity_pledge_weekly",
        pl.DataFrame(
            {
                "instrument_id": [101],
                "trade_date": [date(2026, 6, 12)],
                "available_date": [date(2026, 6, 15)],
                "pledge_count": [3],
                "unrestricted_pledged_shares": [100_000.0],
                "restricted_pledged_shares": [50_000.0],
                "pledge_ratio": [0.15],
            }
        ),
        partition_key="2026",
    )
    qs = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=catalog_store),
        reference_store=ref_store,
    )
    pledge_vis = qs.query(
        "corp_equity_pledge_weekly", clock=QueryClock.pre_open(date(2026, 6, 15))
    )
    assert pledge_vis["pledge_ratio"].to_list() == pytest.approx([0.15])


@pytest.mark.unit
def test_smart_limit_list_drops_suspended_zero_close_placeholder_rows(
    tmp_path: Path,
) -> None:
    """Live sign-off regression: limit_list_d zero-close ghost rows are dropped."""
    from ditto_data.ingestion.fetchers.equities_smart import (
        fetch_smart_limit_list_dates,
    )

    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="603959.SH",
                ticker="603959",
                name="百利科技",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2016, 5, 17),
            ),
            InstrumentMasterRow(
                instrument_id=102,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
            ),
        ]
    )

    class _MixedClient:
        def query(self, api_name: str, **_params: object) -> pl.DataFrame:
            assert api_name == "limit_list_d"
            return pl.DataFrame(
                {
                    "ts_code": ["603959.SH", "600519.SH"],
                    "trade_date": ["20260427", "20260427"],
                    "limit": ["D", "U"],
                    "close": [0.0, 1500.0],
                    "pct_chg": [-100.0, 10.0],
                    "amount": [0.0, 5_000_000.0],
                    "limit_amount": [0.0, None],
                    "fd_amount": [0.0, 1_000_000.0],
                    "first_time": [None, "093000"],
                    "last_time": ["0", "145900"],
                    "open_times": [0, 0],
                    "up_stat": [None, "1/1"],
                    "limit_times": [1, 1],
                    "turnover_ratio": [0.0, 2.5],
                }
            )

    res = fetch_smart_limit_list_dates(
        client=cast("TushareClient", _MixedClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2026, 4, 27),),
    )
    assert res.height == 1
    assert res["instrument_id"].to_list() == [102]
    gate = LakeDQGateService(catalog_store=catalog_store)
    outcome = gate.evaluate("eq_limit_hit_daily", res)
    assert outcome.status == "ready"

    class _OnlyGhostClient:
        def query(self, api_name: str, **_params: object) -> pl.DataFrame:
            assert api_name == "limit_list_d"
            return pl.DataFrame(
                {
                    "ts_code": ["603959.SH"],
                    "trade_date": ["20260427"],
                    "limit": ["D"],
                    "close": [0.0],
                }
            )

    empty_res = fetch_smart_limit_list_dates(
        client=cast("TushareClient", _OnlyGhostClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2026, 4, 27),),
    )
    assert empty_res.is_empty()


@pytest.mark.unit
def test_master_refresh_preserves_custom_par_value_and_dividends_use_lake_ref_store(
    tmp_path: Path,
) -> None:
    """Wave 0 refresh preserves custom par_value; dividends resolve lake_query.ref."""
    from ditto_data.config import DataSourceSettings
    from ditto_data.lake.cache import LakeHotCache
    from ditto_data.lake.dividends import load_implemented_statutory_dividends
    from ditto_data.lake.query_service import LakeQueryService
    from ditto_data.lake.reader import LakePartitionReader
    from ditto_data.lake.writer import LakePartitionWriter
    from ditto_data.services.master_refresh import fetch_bootstrap_instruments

    root = tmp_path / "par_preserve"
    lake_root = root / "lake"
    lake_root.mkdir(parents=True)
    ref_store = ReferenceStore(state_root=root)
    cat_store = LakeCatalogStore(state_root=root)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 3, 2), True),
            (date(2026, 3, 5), True),
        ],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="601899.SH",
                ticker="601899",
                name="紫金矿业",
                asset_class="stock",
                exchange="SSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=102,
                vendor_code="609999.SH",
                ticker="609999",
                name="测试半元股",
                asset_class="stock",
                exchange="SSE",
                board="main",
                par_value=0.5,
            ),
        ]
    )

    class _RefreshClient:
        def query(
            self, api_name: str, _fields: str = "", **params: object
        ) -> pl.DataFrame:
            if api_name == "stock_basic" and params.get("list_status") == "L":
                return pl.DataFrame(
                    {
                        "ts_code": ["601899.SH", "609999.SH"],
                        "symbol": ["601899", "609999"],
                        "name": ["紫金矿业", "测试半元股"],
                        "exchange": ["SSE", "SSE"],
                        "market": ["主板", "主板"],
                        "list_date": ["20080425", "20200102"],
                        "delist_date": [None, None],
                        "list_status": ["L", "L"],
                    }
                )
            return pl.DataFrame()

    from contextlib import nullcontext

    refreshed = fetch_bootstrap_instruments(
        ref_store,
        DataSourceSettings(),
        make_tushare_client=lambda _s: nullcontext(
            cast("TushareClient", _RefreshClient())
        ),
        client=cast("TushareClient", _RefreshClient()),
    )
    by_code = {r.vendor_code: r for r in refreshed}
    assert by_code["601899.SH"].par_value == pytest.approx(0.1)
    assert by_code["609999.SH"].par_value == pytest.approx(0.5)

    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)
    writer.write_partition(
        "corp_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [101, 102],
                "ann_date": [date(2026, 3, 2), date(2026, 3, 2)],
                "available_date": [date(2026, 3, 2), date(2026, 3, 2)],
                "event_key": ["div-101", "div-102"],
                "is_cancelled": [False, False],
                "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
                "imp_ann_date": [date(2026, 3, 2), date(2026, 3, 2)],
                "record_date": [date(2026, 3, 4), date(2026, 3, 4)],
                "ex_date": [date(2026, 3, 5), date(2026, 3, 5)],
                "pay_date": [date(2026, 3, 5), date(2026, 3, 5)],
                "cash_div_per_share_pretax": [0.20, 0.10],
                "stock_div_per_share": [0.50, 0.40],
                "bonus_share_ratio": [0.50, 0.40],
                "transfer_share_ratio": [0.0, 0.0],
                "stage": ["实施", "实施"],
            }
        ),
    )
    divs = load_implemented_statutory_dividends(
        lake_query,
        clock=QueryClock.post_close(date(2026, 3, 5)),
    )
    divs_by_id = {d.instrument_id: d for d in divs}
    assert divs_by_id[101].par_value == pytest.approx(0.1)
    assert divs_by_id[102].par_value == pytest.approx(0.5)


def test_share_float_holders_keep_source_order_between_month_and_day() -> None:
    """Filings tied on all dates must keep the same prefix when read separately."""
    day = date(2026, 12, 1)
    rows = pl.DataFrame(
        {
            "instrument_id": [i % 3 for i in range(512)],
            "ann_date": [date(2026, 11, 20)] * 512,
            "unlock_date": [day + timedelta(days=i % 7) for i in range(512)],
            "holder_name": [f"持有人{i}" for i in range(512)],
        }
    )
    expected = "、".join(f"持有人{i}" for i in range(0, 512, 21))
    for scope in (rows, rows.filter(pl.col("unlock_date") == day)):
        item = aggregate_share_float_by_unlock_date(scope).filter(
            (pl.col("instrument_id") == 0) & (pl.col("unlock_date") == day)
        )
        assert item.item(0, "holder_name") == expected


@pytest.mark.unit
def test_share_unlock_totals_do_not_depend_on_order_or_count_missing_as_zero() -> None:
    rows = pl.DataFrame(
        {
            "instrument_id": [101] * 1000,
            "unlock_date": [date(2026, 12, 18)] * 1000,
            "unlock_share_ratio": [0.00001, 0.00009] * 500,
            "unlock_shares": [1.0] * 999 + [None],
        }
    )
    for frame in (rows, rows.sort("unlock_share_ratio"), rows.reverse()):
        day = aggregate_share_float_by_unlock_date(frame)
        assert day.item(0, "unlock_share_ratio") == 0.05
        assert day.item(0, "unlock_shares") is None


@pytest.mark.unit
def test_unlock_non_finite_inputs_do_not_produce_a_partial_amount() -> None:
    frame = pl.DataFrame(
        {
            "instrument_id": [101, 101],
            "unlock_date": [date(2026, 12, 18)] * 2,
            "unlock_share_ratio": [0.03, float("nan")],
            "unlock_shares": [100.0, float("inf")],
        }
    )
    day = aggregate_share_float_by_unlock_date(frame)
    assert day.item(0, "unlock_share_ratio") is None
    assert day.item(0, "unlock_shares") is None


@pytest.mark.unit
def test_disputed_unlock_does_not_cancel_independent_lots_or_other_days() -> None:
    day = date(2026, 12, 18)
    rows = pl.DataFrame(
        {
            "instrument_id": [101, 101, 102, 102, 101],
            "unlock_date": [day] * 4 + [day + timedelta(days=3)],
            "ann_date": [date(2026, 12, 10)] * 5,
            "holder_name": ["甲", "甲", "甲", "乙", "甲"],
            "share_type": ["首发", "战略", "首发", "战略", "首发"],
            "unlock_shares": [50.0] * 5,
            "unlock_share_ratio": [0.025] * 4 + [0.0],
        }
    )
    for frame in (rows, rows.reverse()):
        totals = aggregate_share_float_by_unlock_date(frame).sort(
            "instrument_id", "unlock_date"
        )
        assert totals.select("unlock_shares", "unlock_share_ratio").rows() == [
            (None, None),
            (50.0, 0.0),
            (100.0, 0.05),
        ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("ratios", "expected"),
    [
        ([1.01, None, 0.0], None),
        ([0.6, None, 0.41], None),
        ([0.6, None, 0.40], 100.0),
        ([0.6, None, 0.0], 100.0),
    ],
)
def test_missing_ratio_preserves_only_plausible_known_quantity(
    ratios: list[float | None], expected: float | None
) -> None:
    rows = pl.DataFrame(
        {
            "instrument_id": [1] * 3,
            "unlock_date": [date(2026, 12, 18)] * 3,
            "unlock_shares": [60.0, 30.0, 10.0],
            "unlock_share_ratio": ratios,
        }
    )
    total = aggregate_share_float_by_unlock_date(rows)
    assert total.item(0, "unlock_share_ratio") is None
    assert total.item(0, "unlock_shares") == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("holders", "ratios", "stored", "daily"),
    [
        (
            ["甲", "甲", "乙"],
            [60, None, 41],
            [(None, None), (50.0, 0.41)],
            (None, None),
        ),
        (
            ["甲", "甲", "乙"],
            [60, None, 40],
            [(None, None), (50.0, 0.40)],
            (None, None),
        ),
        (["甲"] * 3, [101, None, 0], [(None, None)], (None, None)),
        (["甲"] * 3, [60, None, 41], [(None, None)], (None, None)),
        (["甲"] * 3, [60, None, 40], [(None, None)], (None, None)),
        (["甲"] * 3, [60, 0, 41], [(None, None)], (None, None)),
        (
            ["甲", "乙", "丙"],
            [60, None, 40],
            [(20.0, 0.6), (30.0, None), (50.0, 0.40)],
            (100.0, None),
        ),
        (
            ["甲", "乙", "丙"],
            [60, None, 41],
            [(20.0, 0.6), (30.0, None), (50.0, 0.41)],
            (None, None),
        ),
    ],
)
def test_split_unlock_known_excess_survives_missing_ratio(
    tmp_path: Path,
    holders: list[str],
    ratios: list[int | None],
    stored: list[tuple[float | None, float | None]],
    daily: tuple[float | None, float | None],
) -> None:
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                101, "000001.SZ", "000001", "平安银行", "stock", "SZSE", board="main"
            )
        ]
    )

    class Source:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            assert api_name == "share_float"
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"] * 3,
                    "ann_date": ["20260501"] * 3,
                    "float_date": ["20260601"] * 3,
                    "float_share": [20, 30, 50],
                    "float_ratio": ratios,
                    "holder_name": holders,
                    "share_type": ["首发"] * 3,
                }
            )

    fetched = fetch_smart_share_float_range(
        client=cast(TushareClient, Source()),
        reference_store=store,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 1),
    )
    fields = ["unlock_shares", "unlock_share_ratio"]
    assert fetched.select(fields).rows() == stored
    calendar = aggregate_share_float_by_unlock_date(fetched)
    assert calendar.select(fields).rows() == [daily]


@pytest.mark.unit
def test_missing_ratio_cannot_clear_known_excess_from_an_earlier_split() -> None:
    # The first key merges 60% and a missing ratio. The later 41% belongs
    # to another holder with a different quantity.
    rows = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "unlock_date": [date(2026, 6, 1)] * 2,
            "ann_date": [date(2026, 5, 6), date(2026, 5, 7)],
            "holder_name": ["甲", "乙"],
            "share_type": ["首发"] * 2,
            "unlock_shares": [50.0, 51.0],
            "unlock_share_ratio": [None, 0.41],
        }
    )
    first = aggregate_share_float_by_unlock_date(rows.head(1))
    assert first.select("unlock_shares", "unlock_share_ratio").rows() == [(50.0, None)]
    for visible in (rows, rows.reverse()):
        daily = aggregate_share_float_by_unlock_date(visible)
        assert daily.select("unlock_shares", "unlock_share_ratio").rows() == [
            (None, None)
        ]
    complete = rows.with_columns(pl.col("unlock_share_ratio").fill_null(0.59))
    assert aggregate_share_float_by_unlock_date(complete)[
        "unlock_shares"
    ].to_list() == [101.0]
    cancelled = rows.with_columns(pl.Series("is_cancelled", [False, True]))
    remaining = active_unlock_versions(cancelled, as_of=date(2026, 5, 8))
    assert aggregate_share_float_by_unlock_date(remaining).equals(first)


@pytest.mark.unit
def test_unlock_same_holder_across_types_needs_lot_evidence() -> None:
    # A fractional pre-allotment and rounded listing quantity are not proof
    # of independent lots. Never merge the evidence or assume a share count.
    rows = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "unlock_date": [date(2022, 9, 22)] * 2,
            "ann_date": [date(2021, 9, 17), date(2022, 9, 19)],
            "holder_name": ["甲", "甲"],
            "share_type": ["首发原始股", "首发战略配售股份"],
            "unlock_shares": [4_708_804.8, 4_708_805.0],
            "unlock_share_ratio": [0.025, 0.025],
        }
    )
    fields = ["unlock_shares", "unlock_share_ratio"]
    for frame in (rows, rows.reverse()):
        assert aggregate_share_float_by_unlock_date(frame).select(fields).row(0) == (
            None,
            None,
        )
    other_holder = rows.with_columns(pl.Series("holder_name", ["甲", "乙"]))
    assert aggregate_share_float_by_unlock_date(other_holder).select(fields).row(0) == (
        9_417_609.8,
        0.05,
    )
    for ratios in ([0.024999, 0.025001], [0.0, 0.0], [None, 0.05]):
        for quantities in ([4_708_804.8, 4_708_805.0], [4_708_804.8, 4_708_804.0]):
            corrected = rows.with_columns(
                pl.Series("unlock_share_ratio", ratios),
                pl.Series("unlock_shares", quantities),
            )
            for ordered in (corrected, corrected.reverse()):
                assert aggregate_share_float_by_unlock_date(ordered).select(fields).row(
                    0
                ) == (
                    None,
                    None,
                )
    distinct = rows.with_columns(
        pl.Series("unlock_shares", [100.0, 101.0]),
        pl.Series("unlock_share_ratio", [0.024999, 0.025001]),
    )
    for day in (distinct, distinct.with_columns(pl.col("ann_date").max())):
        for ordered in (day, day.reverse()):
            assert aggregate_share_float_by_unlock_date(ordered).select(fields).row(
                0
            ) == (None, None)

    # A later, not yet visible announcement cannot change the earlier decision.
    early = distinct.filter(pl.col("ann_date") <= date(2021, 9, 17))
    assert aggregate_share_float_by_unlock_date(early).select(fields).row(0) == (
        100.0,
        0.024999,
    )
    # A literal zero is not a second positive lot.
    zero = distinct.with_columns(
        pl.Series("unlock_shares", [100.0, 0.0]),
        pl.Series("unlock_share_ratio", [0.024999, 0.0]),
    )
    assert aggregate_share_float_by_unlock_date(zero).select(fields).row(0) == (
        100.0,
        0.024999,
    )


@pytest.mark.parametrize("expiry", [None, date(2026, 12, 31)])
def test_separate_repurchase_plans_never_merge_on_equal_expiry(
    expiry: date | None,
) -> None:
    events = pl.DataFrame(
        {
            "instrument_id": [1] * 3,
            "event_key": ["1:repurchase:1", "1:repurchase:2", "1:repurchase:1"],
            "stage": ["实施"] * 3,
            "ann_date": [date(2026, 4, d) for d in (2, 3, 5)],
            "cutoff_date": [date(2026, 4, d) for d in (1, 2, 4)],
            "expiration_date": [expiry] * 3,
        }
    )
    for rows in (events, events.reverse()):
        result = classify_and_dedup_repurchases(rows)
        assert result.sort("event_key")["ann_date"].to_list() == [
            date(2026, 4, 5),
            date(2026, 4, 3),
        ]


@pytest.mark.unit
@pytest.mark.parametrize("other_ratio", [2.5, 2.6, None])
def test_same_key_repeated_unlock_quantity_is_not_evidence_of_a_split(
    tmp_path: Path,
    other_ratio: float | None,
) -> None:
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                101, "000001.SZ", "000001", "A", "stock", "SZSE", board="main"
            )
        ]
    )

    class Source:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"] * 5,
                    "ann_date": ["20260501"] * 5,
                    "float_date": ["20260601"] * 5,
                    "float_share": [50, 50, 50, 0, 0],
                    "float_ratio": [2.5, other_ratio, 2.5, 0.0, 0.0],
                    "holder_name": ["甲", "甲", "乙", "丙", "丙"],
                    "share_type": ["首发"] * 5,
                }
            )

    day = date(2026, 6, 1)
    result = fetch_smart_share_float_range(
        client=cast(TushareClient, Source()),
        reference_store=store,
        start_date=day,
        end_date=day,
    )
    fields = ["unlock_shares", "unlock_share_ratio"]
    assert result.sort("holder_name").select(fields).rows() == [
        (0.0, 0.0),  # 丙: genuine zero
        (50.0, 0.025),  # 乙: independent holder of an equal quantity
        (None, None),  # 甲: both records claim the same quantity
    ]
    assert aggregate_share_float_by_unlock_date(result).select(fields).row(0) == (
        None,
        None,
    )


@pytest.mark.unit
@pytest.mark.parametrize("by_announcement", [True, False])
@pytest.mark.parametrize(
    ("holders", "shares", "ratios"),
    [
        # A single holder had just 7,312,500 shares released in the filing.
        ("AA", [125_000_000, 62_000_000], [7.2337, 3.5879]),
        # A second set of six rows would inflate 1,425,000 to 5,530,000.
        (
            "ABCDEF" * 2,
            [
                2_805_000,
                306_000,
                300_000,
                280_000,
                264_000,
                150_000,
                450_000,
                229_500,
                225_000,
                210_000,
                198_000,
                112_500,
            ],
            [
                3.1862,
                0.3476,
                0.3408,
                0.3181,
                0.2999,
                0.1704,
                0.5112,
                0.2607,
                0.2556,
                0.2385,
                0.2249,
                0.1278,
            ],
        ),
        ("AA", [10_904_188.5, 10_904_189], [1.8723, 1.8723]),
        ("AA", [10, 15], [2.0, 3.0]),
        ("AA", [None, None], [2.0, 3.0]),
    ],
)
def test_unverified_lots_never_create_a_large_unlock(
    tmp_path: Path,
    by_announcement: bool,
    holders: str,
    shares: list[float | None],
    ratios: list[float],
) -> None:
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                101, "000001.SZ", "000001", "A", "stock", "SZSE", board="main"
            )
        ]
    )
    raw = pl.DataFrame(
        {
            "ts_code": ["000001.SZ"] * len(holders),
            "ann_date": ["20261120"] * len(holders),
            "float_date": ["20261125"] * len(holders),
            "float_share": shares,
            "float_ratio": ratios,
            "holder_name": list(holders),
            "share_type": ["首发原始股"] * len(holders),
        }
    )

    class Source:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            return raw if by_announcement else raw.reverse()

    day = date(2026, 11, 20 if by_announcement else 25)
    result = fetch_smart_share_float_range(
        client=cast(TushareClient, Source()),
        reference_store=store,
        start_date=day,
        end_date=day,
        options=ShareFloatFetchOptions(by_ann_date=by_announcement),
    )
    fields = ["unlock_shares", "unlock_share_ratio"]
    assert set(result["holder_name"]) == set(holders)
    assert aggregate_share_float_by_unlock_date(result).select(fields).rows() == [
        (None, None)
    ]
    assert result.select(fields).rows() == [(None, None)] * len(set(holders))


@pytest.mark.unit
def test_independent_unlocks_keep_the_threshold_and_other_dates(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                101, "000001.SZ", "000001", "A", "stock", "SZSE", board="main"
            )
        ]
    )

    class Source:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"] * 5,
                    "ann_date": ["20261120"] * 5,
                    "float_date": ["20261125"] * 3 + ["20261126"] * 2,
                    "float_share": [10, 15, 0, 10, 15],
                    "float_ratio": [2.0, 3.0, 0.0, 2.0, 3.0],
                    "holder_name": ["A", "B", "B", "A", "A"],
                    "share_type": ["首发"] * 5,
                }
            )

    result = fetch_smart_share_float_range(
        client=cast(TushareClient, Source()),
        reference_store=store,
        start_date=date(2026, 11, 20),
        end_date=date(2026, 11, 20),
        options=ShareFloatFetchOptions(by_ann_date=True),
    )
    totals = aggregate_share_float_by_unlock_date(result).sort("unlock_date")
    assert totals.select("unlock_shares", "unlock_share_ratio").rows() == [
        (25.0, 0.05),
        (None, None),
    ]


@pytest.mark.unit
def test_repurchase_same_key_conflicts_are_not_ordered_by_provider(
    tmp_path: Path,
) -> None:
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                101, "000001.SZ", "000001", "A", "stock", "SZSE", board="main"
            )
        ]
    )
    day = date(2026, 6, 1)

    class Source:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            return rows

    def read() -> pl.DataFrame:
        return fetch_smart_repurchase_range(
            client=cast(TushareClient, Source()),
            reference_store=store,
            start_date=day,
            end_date=day,
        )

    rows = pl.DataFrame(
        {
            "ts_code": ["000001.SZ"] * 2,
            "ann_date": ["20260601"] * 2,
            "end_date": ["20260531"] * 2,
            "exp_date": ["20261231"] * 2,
            "proc": ["实施"] * 2,
            "vol": [200] * 2,
            "amount": [0.0] * 2,
            "high_limit": [12.0] * 2,
            "low_limit": [8.0] * 2,
        }
    )
    assert read().height == 1
    for column, new in (("amount", None), ("vol", None), ("high_limit", 12.01)):
        original = rows
        for reverse in (False, True):
            rows = original.with_columns(pl.Series(column, [original[column][0], new]))
            if reverse:
                rows = rows.reverse()
            with pytest.raises(
                DataValidationError, match="repurchase disclosure conflict"
            ):
                read()
        rows = original


@pytest.mark.parametrize("expiry", [None, date(2026, 12, 31)])
def test_repurchase_terminal_tie_keeps_both_disclosures_in_either_order(
    expiry: date | None,
) -> None:
    day = date(2026, 12, 3)
    events = pl.DataFrame(
        {
            "instrument_id": [1] * 3,
            "event_key": ["1:repurchase:1"] * 2 + ["1:repurchase:2"],
            "ann_date": [day] * 3,
            "stage": ["实施", "完成", "实施"],
            "cutoff_date": [date(2026, 11, 30)] * 3,
            "expiration_date": [expiry] * 3,
            "amount": [0.0, None, 20.0],
        }
    )
    for rows in (events, events.reverse()):
        result = classify_and_dedup_repurchases(rows).with_columns(
            unresolved_repurchase().alias("pending")
        )
        assert set(result.select("event_key", "stage", "amount", "pending").rows()) == {
            ("1:repurchase:1", "实施", 0.0, True),
            ("1:repurchase:1", "完成", None, True),
            ("1:repurchase:2", "实施", 20.0, False),
        }


@pytest.mark.unit
def test_unlock_repeated_quantity_with_bracket_variants_keeps_both_names() -> None:
    rows = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "unlock_date": [date(2027, 3, 1)] * 2,
            "ann_date": [date(2024, 2, 29)] * 2,
            "holder_name": ["甲(有限合伙)", "甲\uff08有限合伙\uff09"],
            "share_type": ["首发原始股"] * 2,
            "unlock_shares": [100.0, 100.0],
            "unlock_share_ratio": [0.024, 0.026],
        }
    )
    for ordered in (rows, rows.reverse()):
        day = aggregate_share_float_by_unlock_date(ordered).row(0, named=True)
        assert day["unlock_shares"] is None
        assert day["unlock_share_ratio"] is None
        assert set(day["holder_name"].split("、")) == set(rows["holder_name"])
    independent = rows.with_columns(
        pl.Series("holder_name", ["甲(一)", "甲\uff08二\uff09"])
    )
    day = aggregate_share_float_by_unlock_date(independent)
    assert day.select("unlock_shares", "unlock_share_ratio").row(0) == (200, 0.05)
