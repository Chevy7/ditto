"""PR-2 tests for local-209 D1/D3, B22, 6 probe fixes, and B24."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import IngestionRunInput, LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.errors import SourceFetchError
from ditto_data.ingestion.fetchers.corporate_events import (
    ShareFloatFetchOptions,
    fetch_corp_equity_pledge_weekly_dates,
    fetch_ref_dividend_range,
    fetch_smart_share_float_range,
)
from ditto_data.ingestion.fetchers.equities import fetch_equity_daily_dates
from ditto_data.ingestion.fetchers.equities_smart import fetch_smart_industry_flow_dates
from ditto_data.ingestion.fetchers.financials import fetch_equity_financial_raw_year
from ditto_data.ingestion.fetchers.financials_incremental import (
    fetch_equity_financial_raw_window,
)
from ditto_data.lake.financial_ttm import deduplicate_financial_disclosures
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services import lake_runtime
from ditto_data.sources.bond.cn_bond_yield import (
    CnBondYieldProvider,
    EmptyLakeBondCurveUnavailableError,
)
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.reference import InstrumentMasterRow


class _StubClient:
    def __init__(self, handler: Callable[[str, dict[str, Any]], pl.DataFrame]) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.query_each_calls: int = 0

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        self.calls.append((api_name, dict(params)))
        return self._handler(api_name, params)

    def query_each[T](
        self, items: list[T], query_one: Callable[[Any, T], pl.DataFrame]
    ) -> list[pl.DataFrame]:
        self.query_each_calls += 1
        return [query_one(self, item) for item in items]


def _seed_calendar(store: ReferenceStore, start: date, end: date) -> None:
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


@pytest.mark.unit
def test_local209_etf_basic_upsert_preserves_reits_and_b22_fails_closed(
    tmp_path: Path,
) -> None:
    """local-209 D1/D3 + B22: etf_basic keeps REITs; upstream errors raise."""
    store = ReferenceStore(tmp_path / "state")
    # Pre-existing REIT outside etf_basic must remain intact after refresh!
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=90001,
                vendor_code="508000.SH",
                ticker="508000",
                name="华安张江REIT",
                asset_class="etf",
                exchange="SSE",
                etf_category="reit",
                is_active=True,
            )
        ]
    )

    def _handler(api: str, params: dict[str, Any]) -> pl.DataFrame:
        if api == "stock_basic" and params.get("list_status") == "L":
            return pl.DataFrame(
                {
                    "ts_code": ["920799.BJ"],
                    "symbol": ["920799"],
                    "name": ["艾融软件"],
                    "exchange": ["BSE"],
                    "market": ["北交所"],
                    "list_status": ["L"],
                    "list_date": ["20200727"],
                    "delist_date": [None],
                }
            )
        if api == "etf_basic" and params.get("list_status") == "L":
            return pl.DataFrame(
                {
                    "ts_code": ["510300.SH", "159915.SZ", "163406.SZ"],
                    "csname": ["沪深300ETF", "创业板ETF", "兴全合润LOF"],
                    "extname": ["沪深300ETF", "创业板ETF", "兴全合润LOF"],
                    # Live etf_basic returns "SH"/"SZ", NOT "SSE"/"SZSE"!
                    "exchange": ["SH", "SZ", "SZ"],
                    "list_status": ["L", "L", "L"],
                    "list_date": ["20120528", "20111209", "20100422"],
                    "delist_date": [None, None, None],
                }
            )
        return pl.DataFrame()

    client = _StubClient(_handler)
    rows = lake_runtime._fetch_bootstrap_instruments(
        store,
        DataSourceSettings(tushare_token="tok"),
        client=cast(TushareClient, client),
    )
    store.upsert_instruments(rows)

    by_code = {r.vendor_code: r for r in store.list_instruments()}
    assert "920799.BJ" in by_code
    assert "510300.SH" in by_code
    assert by_code["510300.SH"].exchange == "SSE"  # Correctness #6: SH -> SSE
    assert by_code["159915.SZ"].exchange == "SZSE"  # Correctness #6: SZ -> SZSE
    assert "508000.SH" in by_code  # REIT preserved!
    assert "163406.SZ" not in by_code  # LOF filtered out!
    # local-214 D1.3: fund_basic is queried strictly for delisted ETF backfill.
    fund_basic_calls = [params for api, params in client.calls if api == "fund_basic"]
    assert fund_basic_calls == [{"market": "E", "status": "D"}]

    # B22: upstream error in etf_basic must raise (never silently swallowed).
    def _failing(api: str, _params: dict[str, Any]) -> pl.DataFrame:
        if api == "etf_basic":
            raise SourceFetchError("etf_basic down", source="tushare")
        return pl.DataFrame()

    with pytest.raises(SourceFetchError, match="etf_basic down"):
        lake_runtime._fetch_bootstrap_instruments(
            store,
            DataSourceSettings(tushare_token="tok"),
            client=cast(TushareClient, _StubClient(_failing)),
        )


@pytest.mark.unit
def test_local209_bse_alias_sync_normalizes_old_codes_and_flags_unmapped(
    tmp_path: Path,
) -> None:
    """local-209 D1: bse_mapping aliases 43/83/87->920 without overriding master."""
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="920799.BJ",
                ticker="920799",
                name="艾融软件",
                asset_class="stock",
                exchange="BSE",
                board="bse",
                is_active=True,
            ),
            # Separate transfer/relisted instrument in master: never aliased!
            InstrumentMasterRow(
                instrument_id=102,
                vendor_code="833874.BJ",
                ticker="833874",
                name="泰祥股份(旧)",
                asset_class="stock",
                exchange="BSE",
                board="bse",
                is_active=False,
            ),
            InstrumentMasterRow(
                instrument_id=103,
                vendor_code="301192.SZ",
                ticker="301192",
                name="泰祥股份",
                asset_class="stock",
                exchange="SZSE",
                board="chinext",
                is_active=True,
            ),
        ]
    )

    def _bse_handler(api: str, _params: dict[str, Any]) -> pl.DataFrame:
        if api == "bse_mapping":
            return pl.DataFrame(
                {
                    "name": ["艾融软件", "泰祥股份"],
                    "o_code": ["830799.BJ", "833874.BJ"],
                    "n_code": ["920799.BJ", "301192.SZ"],
                    "list_date": ["20200727", "20220811"],
                }
            )
        if api == "dividend":
            return pl.DataFrame(
                {
                    "ts_code": ["830799.BJ", "833874.BJ", "900901.SH", "609999.SH"],
                    "ann_date": ["20250401"] * 4,
                    "imp_ann_date": ["20250510"] * 4,
                    "ex_date": ["20250520"] * 4,
                    "cash_div_tax": [0.5, 0.2, 0.1, 0.3],
                    "stk_div": [0.0] * 4,
                    "div_proc": ["实施"] * 4,
                }
            )
        return pl.DataFrame()

    client = _StubClient(_bse_handler)
    synced = lake_runtime.sync_bse_code_aliases(
        reference_store=ref_store, client=cast(TushareClient, client)
    )
    assert synced == 1
    alias_map = ref_store.list_alias_map(source="tushare")
    assert alias_map == {"830799.BJ": "920799.BJ"}
    assert "833874.BJ" not in alias_map

    # Fetch dividend: 830799.BJ -> 920799.BJ (iid=101); 833874.BJ stays iid=102;
    # 900901.SH (B-share) ignored; 609999.SH (unmapped A-share) logs DQ anomaly.
    df = fetch_ref_dividend_range(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        catalog_store=catalog_store,
        target_date=date(2025, 5, 10),
        since=date(2025, 5, 10),
    )
    assert sorted(df["instrument_id"].to_list()) == [101, 102]
    anomalies = catalog_store.list_dq_anomalies(
        dataset_key="corp_dividend_events", limit=10
    )
    assert len(anomalies) == 1
    assert anomalies[0].rule_code == "UNMAPPED_TS_CODE_DROPPED"
    assert "609999.SH" in anomalies[0].reason
    assert "900901.SH" not in anomalies[0].reason


@pytest.mark.unit
def test_probe_fixes_share_float_ann_date_report_type_1_and_fanout(
    tmp_path: Path,
) -> None:
    """PR-2 probe fixes: share_float ann_date, financial report_type=1, query_each."""
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                is_active=True,
            )
        ]
    )

    # 1. smart_share_float Wave 2 passes ann_date while bootstrap passes start/end_date.
    float_client = _StubClient(lambda _api, _p: pl.DataFrame())
    fetch_smart_share_float_range(
        client=cast(TushareClient, float_client),
        reference_store=store,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 2),
        options=ShareFloatFetchOptions(by_ann_date=True),
    )
    assert [p for _, p in float_client.calls] == [
        {"ann_date": "20260601"},
        {"ann_date": "20260602"},
    ]

    boot_float_client = _StubClient(lambda _api, _p: pl.DataFrame())
    fetch_smart_share_float_range(
        client=cast(TushareClient, boot_float_client),
        reference_store=store,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 5),
        options=ShareFloatFetchOptions(by_ann_date=False),
    )
    assert boot_float_client.calls[0][1] == {
        "start_date": "20260601",
        "end_date": "20260601",
    }
    assert "ann_date" not in boot_float_client.calls[0][1]

    # 2. income_vip / balancesheet_vip / cashflow_vip use report_type in (1, 5, 4)
    # (local-215 T3.1: consolidated + restatements, never parent report_type=6).
    fin_client = _StubClient(lambda _api, _p: pl.DataFrame())
    fetch_equity_financial_raw_year(
        client=cast(TushareClient, fin_client),
        reference_store=store,
        year=2025,
    )
    vip_calls = [
        (api, p)
        for api, p in fin_client.calls
        if api in {"income_vip", "balancesheet_vip", "cashflow_vip"}
    ]
    assert vip_calls
    assert {p.get("report_type") for _, p in vip_calls} == {"1", "4", "5"}

    win_client = _StubClient(lambda _api, _p: pl.DataFrame())
    fetch_equity_financial_raw_window(
        client=cast(TushareClient, win_client),
        reference_store=store,
        start_date=date(2025, 4, 1),
        end_date=date(2025, 4, 2),
    )
    win_vip = [
        (api, p)
        for api, p in win_client.calls
        if api in {"income_vip", "balancesheet_vip", "cashflow_vip"}
    ]
    assert win_vip
    assert {p.get("report_type") for _, p in win_vip} == {"1", "4", "5"}

    # 3. deduplicate_financial_disclosures drops non-consolidated report_type (2, 6).
    raw_fin = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1],
            "ticker": ["000001.SZ"] * 3,
            "statement_type": ["income"] * 3,
            "period_end_date": [date(2025, 3, 31)] * 3,
            "ann_date": [date(2025, 4, 20)] * 3,
            "first_ann_date": [date(2025, 4, 20)] * 3,
            "report_type": [1, 2, 6],
            "update_flag": [1, 1, 1],
            "revenue": [1000.0, 250.0, 50.0],
        }
    )
    dedup = deduplicate_financial_disclosures(raw_fin)
    assert dedup.frame.height == 1
    assert dedup.frame["revenue"].to_list() == [1000.0]

    # 4. idx_ths_sector_moneyflow_daily & pledge_stat fan out via query_each.
    fan_client = _StubClient(lambda _api, _p: pl.DataFrame())
    fetch_smart_industry_flow_dates(
        settings=DataSourceSettings(tushare_token="tok"),
        client=cast(TushareClient, fan_client),
        trade_dates=(date(2026, 6, 1), date(2026, 6, 2)),
    )
    fetch_corp_equity_pledge_weekly_dates(
        client=cast(TushareClient, fan_client),
        reference_store=store,
        trade_dates=(date(2026, 6, 1), date(2026, 6, 2)),
    )
    assert fan_client.query_each_calls >= 2

    # 5. equity_daily queries stock_st (never namechange) by default.
    eq_client = _StubClient(lambda _api, _p: pl.DataFrame())
    fetch_equity_daily_dates(
        client=cast(TushareClient, eq_client),
        reference_store=store,
        trade_dates=(date(2026, 6, 1),),
    )
    apis_called = {api for api, _ in eq_client.calls}
    assert "namechange" not in apis_called


@pytest.mark.unit
def test_probe_fixes_available_from_wave4_etf_reread_and_b24_cn_macro(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-2: available_from clamping, Wave 4 3-day etf_daily, and B24 macro_cn_macro."""
    # available_from prevents pre-inception bootstrap fetches.
    assert LAKE_DATASET_SPECS["idx_sector_moneyflow_daily"].available_from == date(
        2024, 9, 11
    )
    assert LAKE_DATASET_SPECS["eq_chip_distribution_daily"].available_from == date(
        2018, 1, 2
    )
    assert (
        lake_runtime._clamped_bootstrap_range(
            "idx_sector_moneyflow_daily", date(2015, 1, 1), date(2024, 9, 10)
        )
        is None
    )
    assert lake_runtime._clamped_bootstrap_range(
        "idx_sector_moneyflow_daily", date(2024, 1, 1), date(2025, 12, 31)
    ) == (date(2024, 9, 11), date(2025, 12, 31))

    # Wave 4 etf_nav_daily re-reads 3 trading days (etf_bar_daily never rewritten).
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    _seed_calendar(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    seen_dates: list[tuple[date, ...]] = []

    class _NullClient:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def __enter__(self) -> _NullClient:
            return self

        def __exit__(self, *_exc: Any) -> None:
            pass

    from ditto_data.ingestion.descriptors import etf_cb_index

    monkeypatch.setattr(lake_runtime, "TushareClient", _NullClient)
    monkeypatch.setattr(
        etf_cb_index,
        "fetch_etf_nav_daily_dates",
        lambda **kw: seen_dates.append(tuple(kw["trade_dates"])) or pl.DataFrame(),
    )
    w4 = lake_runtime.build_lake_wave4_handlers(
        reference_store=ref_store,
        catalog_store=catalog_store,
        source_settings=DataSourceSettings(tushare_token="tok"),
    )
    w4["etf_nav_daily"](date(2026, 6, 10))
    assert seen_dates == [(date(2026, 6, 5), date(2026, 6, 8), date(2026, 6, 9))]

    # B24: empty lake first evening -> optional_skip instead of crashing Wave 1.
    class _EmptyLakeBondProvider:
        def __init__(self) -> None:
            self.saw_prior: list[bool] = []

        def fetch(
            self,
            *,
            start_date: date,
            end_date: date,
            prior_frame: pl.DataFrame | None = None,
        ) -> Any:
            _ = start_date, end_date
            self.saw_prior.append(prior_frame is not None)
            if prior_frame is None:
                msg = "ChinaBond curve not published and no prior_frame available"
                raise EmptyLakeBondCurveUnavailableError(msg)
            return type(
                "_Res",
                (),
                {
                    "frame": prior_frame,
                    "provider_used": "chinabond",
                    "degraded_reason": "carried_forward",
                },
            )()

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
    reader = LakePartitionReader(lake_root=lake_root)
    bond = _EmptyLakeBondProvider()
    handlers = lake_runtime.build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=catalog_store,
        cn_bond_provider=cast(CnBondYieldProvider, bond),
        lake_reader=reader,
    )
    batch_empty = handlers["rate_cn_yield_daily"](date(2026, 6, 10))
    assert batch_empty.optional_skip is True
    assert (
        batch_empty.degraded_reason
        == "rate_cn_yield_daily_empty_lake_curve_not_published"
    )

    # Spec (c)3: Wave 3 override does NOT skip on empty lake (fails closed).
    w3 = lake_runtime.build_lake_wave3_handlers(
        reference_store=ref_store,
        cn_bond_provider=cast(CnBondYieldProvider, bond),
        lake_reader=reader,
    )
    with pytest.raises(EmptyLakeBondCurveUnavailableError):
        w3["rate_cn_yield_daily"](date(2026, 6, 10))

    # Once lake has a prior partition, prior_frame IS passed to cn_bond_provider.fetch!
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=8_000_001,
                vendor_code="CN_BOND_YIELD_10Y",
                ticker="CN_BOND_YIELD_10Y",
                name="CN 10Y Treasury Yield",
                asset_class="rate",
                exchange="CFETS",
                is_active=True,
            )
        ]
    )
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [8_000_001],
                "trade_date": [date(2026, 6, 9)],
                "yield_rate": [0.0215],
            }
        ),
        partition_key="all",
    )
    batch_prior = handlers["rate_cn_yield_daily"](date(2026, 6, 10))
    assert batch_prior.optional_skip is False
    assert bond.saw_prior == [False, False, True]


@pytest.mark.unit
@pytest.mark.pit
def test_correctness_stock_st_never_leaks_live_master_name_into_history(
    tmp_path: Path,
) -> None:
    """Correctness #4: empty stock_st on pre-2016 date must NOT copy live *ST name."""
    store = ReferenceStore(tmp_path / "st_state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="*ST未来",  # Live 2026 name!
                asset_class="stock",
                exchange="SZSE",
                board="main",
                is_active=True,
            )
        ]
    )

    def _hist_handler(api: str, params: dict[str, Any]) -> pl.DataFrame:
        if api == "daily":
            td = str(params["trade_date"])
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": [td],
                    "open": [10.0],
                    "high": [10.5],
                    "low": [9.8],
                    "close": [10.2],
                    "pre_close": [10.0],
                    "vol": [1000.0],
                    "amount": [10200.0],
                }
            )
        if api == "adj_factor":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": [str(params["trade_date"])],
                    "adj_factor": [1.0],
                }
            )
        if api == "stk_limit":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": [str(params["trade_date"])],
                    "up_limit": [11.0],
                    "down_limit": [9.0],
                }
            )
        return pl.DataFrame()  # stock_st returns empty for 2015-06-01

    df = fetch_equity_daily_dates(
        client=cast(TushareClient, _StubClient(_hist_handler)),
        reference_store=store,
        trade_dates=(date(2015, 6, 1),),
    )
    assert df.height == 1
    assert df["limit_rule"].to_list() == ["main_10pct"]


@pytest.mark.unit
def test_correctness_ref_dividend_window_ignores_older_historical_refetch(
    tmp_path: Path,
) -> None:
    """Correctness #7: historical refetch must not regress ref_dividend cursor."""
    from ditto_data.ingestion.fetchers.corporate_events import ref_dividend_window_start

    store = LakeCatalogStore(tmp_path / "cursor_state")
    store.record_ingestion_run(
        IngestionRunInput(
            run_id="daily-2026",
            wave="wave2",
            dataset_key="corp_dividend_events",
            source="tushare",
            target_date=date(2026, 6, 15),
            status="success",
            rows_fetched=1,
            rows_written=1,
            duration_ms=5.0,
        )
    )
    # Later operator historical refetch for 2020-06-01 (newer started_at!).
    store.record_ingestion_run(
        IngestionRunInput(
            run_id="backfill-2020",
            wave="wave2",
            dataset_key="corp_dividend_events",
            source="tushare",
            target_date=date(2020, 6, 1),
            status="success",
            rows_fetched=1,
            rows_written=1,
            duration_ms=5.0,
        )
    )
    assert ref_dividend_window_start(store, date(2026, 6, 16)) == date(2026, 5, 18)
