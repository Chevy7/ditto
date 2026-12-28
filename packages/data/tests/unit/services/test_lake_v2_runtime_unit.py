"""Unit tests for Data Layer v2 runtime, wave handlers, bootstrap, and proxy probe."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, tzinfo
from pathlib import Path
from typing import Any, cast

import httpx
import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.reference.store import ReferenceStore
from ditto_data.services import lake_runtime
from ditto_data.services.lake_runtime import (
    WaveFetchBatch,
    build_lake_bootstrap_fetchers,
    build_lake_runtime,
    build_lake_wave3_handlers,
    build_lake_wave_handlers,
    run_readonly_proxy_probe,
)
from ditto_data.sources.bond.cn_bond_yield import (
    CnBondYieldFetchResult,
    CnBondYieldProvider,
)
from ditto_kernel.reference import InstrumentMasterRow


class _StubCnBondProvider:
    def fetch(self, *, start_date: date, end_date: date) -> CnBondYieldFetchResult:
        return CnBondYieldFetchResult(
            frame=pl.DataFrame(
                {
                    "indicator_code": ["CN_BOND_YIELD_10Y"],
                    "obs_date": [end_date],
                    "period_end": [end_date],
                    "available_date": [end_date],
                    "value": [0.0165],
                    "frequency": ["daily"],
                    "source": ["eastmoney"],
                }
            ),
            provider_used="eastmoney",
            degraded=False,
            severity="OK",
            carry_forward_days=0,
            degraded_reason=None,
        )


class _StubTushareClient:
    def __init__(self, **_kwargs: Any) -> None:
        pass

    def __enter__(self) -> _StubTushareClient:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def query_each(
        self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
    ) -> list[pl.DataFrame]:
        return [query_one(self, item) for item in items]

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        del fields, params
        responses: dict[str, pl.DataFrame] = {
            "trade_cal": pl.DataFrame(
                {
                    "cal_date": ["20260605", "2026-06-06", None, "bad"],
                    "is_open": [1, 0, 0, 0],
                }
            ),
            "stock_basic": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "600519.SH"],
                    "symbol": ["000001", "600519"],
                    "name": ["平安银行", "贵州茅台"],
                    "exchange": ["SZSE", "SSE"],
                    "market": ["主板", "主板"],
                    "list_date": ["19910403", "20010827"],
                    "delist_date": [None, None],
                    "list_status": ["L", "L"],
                }
            ),
            "etf_basic": pl.DataFrame(
                {
                    "ts_code": ["510300.SH", "163406.SZ"],
                    "csname": ["华泰柏瑞沪深300ETF", "兴全合润LOF"],
                    "index_code": ["000300.SH", None],
                    "index_name": ["沪深300", None],
                    "exchange": ["SSE", "SZSE"],
                    "list_date": ["20120528", "20100422"],
                    "list_status": ["L", "L"],
                    "etf_type": ["境内", "境内"],
                }
            ),
            "bse_mapping": pl.DataFrame(
                {
                    "name": ["示例北交所"],
                    "o_code": ["430001.BJ"],
                    "n_code": ["920001.BJ"],
                    "list_date": ["20211115"],
                }
            ),
            "moneyflow_ind_ths": pl.DataFrame(
                {
                    "trade_date": ["20260605"],
                    "ts_code": ["881101.TI"],
                    "industry": ["银行"],
                    "lead_stock": ["平安银行"],
                    "pct_change": [1.2],
                    "company_num": [42],
                    "net_buy_amount": [20.0],
                    "net_sell_amount": [18.0],
                    "net_amount": [2.0],
                }
            ),
            "stk_holdernumber": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "999999.SZ"],
                    "ann_date": ["20260605", "20260605"],
                    "end_date": ["20260531", "20260531"],
                    "holder_num": [300_000.0, 100_000.0],
                }
            ),
            "stk_holdertrade": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20260605"],
                    "holder_name": ["股东甲"],
                    "holder_type": ["C"],
                    "in_de": ["IN"],
                    "change_vol": [500_000.0],
                    "change_ratio": [0.5],
                    "after_share": [10_000_000.0],
                    "after_ratio": [5.0],
                    "avg_price": [11.5],
                    "total_share": [200_000_000.0],
                    "begin_date": ["20260604"],
                    "close_date": ["20260605"],
                }
            ),
        }
        return responses.get(api_name, pl.DataFrame())


class _StubFredAdapter:
    def __init__(self, *, api_key: str) -> None:
        self._api_key = api_key

    def __enter__(self) -> _StubFredAdapter:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def fetch_alfred_vintages(
        self,
        codes: list[str],
        *,
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        del codes, start_date
        d = date.fromisoformat(end_date)
        return pl.DataFrame(
            {
                "indicator_code": ["US_BOND_YIELD_10Y", "US_CPI_INDEX"],
                "series_id": ["DGS10", "CPIAUCSL"],
                "obs_date": [d, d],
                "realtime_start": [d, d],
                "realtime_end": [date(9999, 12, 31), date(9999, 12, 31)],
                "value": [0.042, 315.0],
                "is_pit_revised": [False, True],
                "frequency": ["daily", "monthly"],
                "unit": ["decimal", "index"],
            }
        )

    def sync_alfred_incremental(
        self,
        codes: list[str],
        *,
        target_date: date,
        existing_frame: pl.DataFrame | None = None,
        last_sync_date: date | None = None,
    ) -> pl.DataFrame:
        del existing_frame, last_sync_date
        return self.fetch_alfred_vintages(
            codes=codes,
            start_date=target_date.isoformat(),
            end_date=target_date.isoformat(),
        )


@pytest.mark.unit
def test_build_lake_v2_wave_handlers_and_bootstrap_fetchers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto_data.sources.protocols import FredMacroSyncPort
    from ditto_data.sources.registry import SourceRegistry

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient", _StubTushareClient
    )
    registry = SourceRegistry()
    registry.register_factory(
        "fred", FredMacroSyncPort, lambda: _StubFredAdapter(api_key="fred-demo")
    )

    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store: ReferenceStore = bundle.reference_store
    catalog_store: LakeCatalogStore = bundle.catalog_store
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
            )
        ]
    )

    settings = DataSourceSettings(
        tushare_token="tok-demo",
        fred_api_key="fred-demo",
    )
    bond_stub = cast(CnBondYieldProvider, _StubCnBondProvider())
    handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=catalog_store,
        cn_bond_provider=bond_stub,
        source_settings=settings,
        source_registry=registry,
    )
    assert {
        "eq_bar_daily",
        "eq_valuation_daily",
        "etf_bar_daily",
        "etf_nav_daily",
        "idx_bar_daily",
        "idx_global_bar_daily",
        "idx_valuation_daily",
        "fut_index_basis_daily",
        "rate_cn_yield_daily",
        "rate_us_yield_daily",
        "macro_cn_indicator_vintages",
        "macro_us_indicator_vintages",
        "idx_sector_moneyflow_daily",
        "corp_holder_count_events",
        "corp_insider_trade_events",
    }.issubset(set(handlers))

    day = date(2026, 6, 5)
    assert handlers["rate_cn_yield_daily"](day).frame.height == 1
    assert handlers["macro_us_indicator_vintages"](day).frame.height == 1
    assert handlers["idx_sector_moneyflow_daily"](day).frame.height == 1

    hn_batch = handlers["corp_holder_count_events"](day)
    assert hn_batch.frame["instrument_id"].to_list() == [1001]
    ht_batch = handlers["corp_insider_trade_events"](day)
    assert ht_batch.frame["instrument_id"].to_list() == [1001]

    # Bootstrap fetchers require tushare_token
    with pytest.raises(ValueError, match="Tushare token"):
        build_lake_bootstrap_fetchers(
            reference_store=ref_store,
            catalog_store=catalog_store,
            cn_bond_provider=bond_stub,
            source_settings=DataSourceSettings(tushare_token=""),
            year_range=(2025, 2026),
        )

    fetchers = build_lake_bootstrap_fetchers(
        reference_store=ref_store,
        catalog_store=catalog_store,
        cn_bond_provider=bond_stub,
        source_settings=settings,
        source_registry=registry,
        year_range=(2025, 2026),
    )
    assert "rate_cn_yield_daily" in fetchers.dataset_keys
    assert "macro_cn_indicator_vintages" in fetchers.dataset_keys
    assert "macro_us_indicator_vintages" in fetchers.dataset_keys
    assert "eq_bar_daily" in fetchers.dataset_keys
    assert "fin_metric_vintages" in fetchers.dataset_keys
    cal_rows = list(fetchers.calendar_fetcher())
    assert cal_rows == [(date(2026, 6, 5), True), (date(2026, 6, 6), False)]

    inst_rows = list(fetchers.instrument_fetcher())
    by_code = {r.vendor_code: r for r in inst_rows}
    assert by_code["000001.SZ"].instrument_id == 1001
    assert by_code["600519.SH"].asset_class == "stock"
    assert by_code["510300.SH"].asset_class == "etf"
    assert "163406.SZ" not in by_code  # LOF filtered out

    assert fetchers.yearly_dataset_fetcher("rate_cn_yield_daily", 2026).height == 1
    assert (
        fetchers.yearly_dataset_fetcher("macro_us_indicator_vintages", 2026).height == 1
    )
    assert fetchers.yearly_dataset_fetcher("unknown_key", 2026).is_empty()


@pytest.mark.unit
def test_run_readonly_proxy_probe_requires_explicit_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="token"):
        run_readonly_proxy_probe(base_url="https://t.xiaodefa.top/", token="  ")

    class _StubProbeReport:
        def to_dict(self) -> dict[str, object]:
            return {"ok": True, "endpoints": 5}

    class _StubProbe:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(self, *, probe_trade_date: date) -> _StubProbeReport:
            assert probe_trade_date == date(2026, 6, 5)
            return _StubProbeReport()

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient", _StubTushareClient
    )
    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareProxyProbe", _StubProbe
    )

    out = run_readonly_proxy_probe(
        base_url="https://t.xiaodefa.top/",
        token="secret-tok",
        probe_date=date(2026, 6, 5),
    )
    assert out == {"ok": True, "endpoints": 5}


@pytest.mark.unit
def test_fetch_equity_daily_infers_exchange_ex_dividend_and_catches_corrupt_jump(
    tmp_path: Path,
) -> None:
    """Real ex-dividend pre_close passes without refetch; corrupt jump quarantines."""
    from ditto_data.ingestion.fetchers.equities import (
        build_equity_adj_refetcher,
        fetch_equity_daily_dates,
    )
    from ditto_data.quality.lake_dq_gate import LakeDQGateService
    from ditto_data.sources.tushare.client import TushareClient

    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="600261.SH",
                ticker="600261",
                name="阳光照明",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2000, 7, 20),
            ),
            InstrumentMasterRow(
                instrument_id=102,
                vendor_code="000670.SZ",
                ticker="000670",
                name="盈方微",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(1996, 12, 17),
            ),
        ]
    )
    refetched_codes: list[str] = []

    class _AdjClient:
        def query_each(
            self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [query_one(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            if api_name == "daily":
                td = str(params["trade_date"])
                day_data = (
                    {
                        "ts_code": ["600261.SH", "000670.SZ"],
                        "trade_date": ["20140619", "20140619"],
                        "open": [16.5, 18.0],
                        "high": [16.8, 18.5],
                        "low": [16.1, 17.9],
                        "close": [16.22, 18.41],
                        "pre_close": [16.76, 18.00],
                        "vol": [1000.0, 1000.0],
                        "amount": [10000.0, 10000.0],
                    }
                    if td == "20140619"
                    else {
                        "ts_code": ["600261.SH", "000670.SZ"],
                        "trade_date": ["20140620", "20140620"],
                        "open": [10.8, 18.41],
                        "high": [10.9, 18.6],
                        "low": [10.7, 18.3],
                        "close": [10.84, 18.50],
                        "pre_close": [10.71, 18.41],
                        "vol": [1000.0, 1000.0],
                        "amount": [10000.0, 10000.0],
                    }
                )
                return pl.DataFrame(day_data)
            if api_name == "stk_limit":
                td = str(params["trade_date"])
                return pl.DataFrame(
                    {
                        "ts_code": ["600261.SH", "000670.SZ"],
                        "trade_date": [td, td],
                        "up_limit": [18.0, 20.0],
                        "down_limit": [14.0, 16.0],
                    }
                )
            if api_name == "adj_factor":
                if "ts_code" in params:
                    code = str(params["ts_code"])
                    refetched_codes.append(code)
                    return pl.DataFrame(
                        {
                            "ts_code": [code, code],
                            "trade_date": ["20140619", "20140620"],
                            "adj_factor": [3.3633, 10.0899],
                        }
                    )
                td = str(params["trade_date"])
                if td == "20140619":
                    return pl.DataFrame(
                        {
                            "ts_code": ["600261.SH", "000670.SZ"],
                            "trade_date": ["20140619", "20140619"],
                            "adj_factor": [7.107, 3.3633],
                        }
                    )
                return pl.DataFrame(
                    {
                        "ts_code": ["600261.SH", "000670.SZ"],
                        "trade_date": ["20140620", "20140620"],
                        "adj_factor": [10.7634, 10.0899],
                    }
                )
            return pl.DataFrame()

    adj_client = cast(TushareClient, _AdjClient())
    raw_frame = fetch_equity_daily_dates(
        client=adj_client,
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2014, 6, 19), date(2014, 6, 20)),
    )
    # local-214 D1.1: adj jump quarantine is converged at LakeDQGateService.
    gate = LakeDQGateService(
        catalog_store=catalog_store,
        reference_store=ref_store,
        refetch_instrument=build_equity_adj_refetcher(
            adj_client,
            start_date=date(2014, 6, 19),
            end_date=date(2014, 6, 20),
        ),
    )
    frame = gate.evaluate("eq_bar_daily", raw_frame).frame
    ts_by_id = ref_store.get_tickers_by_ids(frame["instrument_id"].to_list())
    by_pair = {
        (ts_by_id[int(row["instrument_id"])], row["trade_date"]): row["adj_status"]
        for row in frame.iter_rows(named=True)
    }
    assert by_pair[("600261.SH", date(2014, 6, 20))] == "OK"
    assert by_pair[("000670.SZ", date(2014, 6, 20))] == "SUSPECT_JUMP"
    assert refetched_codes == ["000670.SZ"]


@pytest.mark.unit
def test_fetch_equity_financial_raw_preserves_report_type_priority_and_coalesces_nulls(
    tmp_path: Path,
) -> None:
    """Correctness #5: field-level coalescing + report_type priority + update_flag."""
    from ditto_data.ingestion.fetchers.financials import fetch_equity_financial_raw_year
    from ditto_data.sources.tushare.client import TushareClient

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
                instrument_id=102,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            ),
        ]
    )
    fina_fields_seen: list[str] = []

    class _FinClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            period = str(params.get("period", ""))
            if api_name == "fina_indicator_vip":
                fina_fields_seen.append(fields)
                if period == "20240331":
                    return pl.DataFrame(
                        {
                            "ts_code": ["000001.SZ"],
                            "ann_date": ["20240425"],
                            "end_date": ["20240331"],
                            "update_flag": [1],
                            "profit_dedt": [24.0],
                        }
                    )
                return pl.DataFrame()
            if api_name == "income_vip" and period == "20240331":
                return pl.DataFrame(
                    {
                        "ts_code": [
                            "000001.SZ",
                            "000001.SZ",
                            "600519.SH",
                            "600519.SH",
                        ],
                        "ann_date": ["20240425"] * 4,
                        "f_ann_date": ["20240425"] * 4,
                        "end_date": ["20240331"] * 4,
                        # 000001.SZ: uf=0 (rev=100) + uf=1 (rev=None, np=25)
                        # 600519.SH: rt=4/uf=1 vs rt=1/uf=0
                        "report_type": [1, 1, 4, 1],
                        "update_flag": [0, 1, 1, 0],
                        "total_revenue": [100.0, None, 80.0, 200.0],
                        "operate_profit": [30.0, 32.0, 20.0, 90.0],
                        "n_income_attr_p": [20.0, 25.0, 15.0, 70.0],
                        "basic_eps": [0.2, 0.25, 0.15, 0.70],
                    }
                )
            return pl.DataFrame()

    raw_df, fina_df = fetch_equity_financial_raw_year(
        client=cast(TushareClient, _FinClient()),
        reference_store=store,
        year=2024,
    )
    assert fina_fields_seen
    assert all("update_flag" in f.split(",") for f in fina_fields_seen)
    assert "update_flag" in fina_df.columns

    ts_by_id = store.get_tickers_by_ids(raw_df["instrument_id"].to_list())
    by_code_rt = {
        (ts_by_id[int(row["instrument_id"])], row["report_type"]): row
        for row in raw_df.to_dicts()
    }
    # 000001.SZ keeps updated net_profit_parent=25.0 AND backfills total_revenue=100.0!
    assert by_code_rt[("000001.SZ", 1)]["total_revenue"] == pytest.approx(100.0)
    assert by_code_rt[("000001.SZ", 1)]["net_profit_parent"] == pytest.approx(25.0)
    # 600519.SH preserves BOTH report_type=1 AND report_type=4 under the
    # local-215 5-col PK (instrument_id, period_end_date, first_ann_date,
    # statement_type, report_type)!
    assert ("600519.SH", 1) in by_code_rt
    assert ("600519.SH", 4) in by_code_rt
    assert by_code_rt[("600519.SH", 1)]["total_revenue"] == pytest.approx(200.0)
    assert by_code_rt[("600519.SH", 1)]["net_profit_parent"] == pytest.approx(70.0)
    assert by_code_rt[("600519.SH", 4)]["total_revenue"] == pytest.approx(80.0)


@pytest.mark.unit
def test_bootstrap_calendar_extends_end_year_plus_one_and_resumes_from_disk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Correctness #6 & #7: trade_cal fetches end_year+1; resume reads Lake disks."""
    from datetime import timedelta

    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    store = bundle.reference_store
    catalog_store = bundle.catalog_store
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
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
                is_active=True,
            ),
        ]
    )
    cal_days: list[tuple[date, bool]] = []
    cur = date(2023, 1, 1)
    while cur <= date(2026, 12, 31):
        cal_days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", cal_days)

    # Pre-persist 2024 fin_statement_vintages and idx_bar_daily partitions on disk
    # (simulating a prior bootstrap run that checkpointed them before crashing).
    bundle.partition_writer.write_partition(
        "fin_statement_vintages",
        pl.DataFrame(
            {
                "instrument_id": [101],
                "period_end_date": [date(2024, 12, 31)],
                "first_ann_date": [date(2025, 4, 15)],
                "ann_date": [date(2025, 4, 15)],
                "available_date": [date(2025, 4, 16)],
                "statement_type": ["income"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [500.0],
                "operating_profit": [100.0],
                "net_profit_parent": [60.0],
                "basic_eps": [0.60],
                "total_assets": [1000.0],
                "total_liabilities": [400.0],
                "parent_equity": [600.0],
                "operating_cash_flow": [70.0],
            }
        ),
        partition_key="2024",
    )
    bundle.partition_writer.write_partition(
        "idx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001],
                "trade_date": [date(2024, 6, 5)],
                "open": [3500.0],
                "high": [3520.0],
                "low": [3490.0],
                "close": [3510.0],
                "pre_close": [3500.0],
                "volume": [1e8],
                "amount": [2e11],
                "change_rate": [0.0028],
            }
        ),
        partition_key="2024",
    )

    recorded_calls: list[tuple[str, dict[str, Any]]] = []
    basis_spot_rows: list[int] = []

    class _ResumeClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> _ResumeClient:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            recorded_calls.append((api_name, dict(params)))
            if api_name == "trade_cal":
                return pl.DataFrame({"cal_date": ["20260415"], "is_open": [1]})
            if api_name == "fina_indicator_vip" and params.get("period") == "20241231":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "ann_date": ["20250415"],
                        "end_date": ["20241231"],
                        "update_flag": [0],
                        "profit_dedt": [55.0],
                    }
                )
            return pl.DataFrame()

    def _stub_basis(
        *,
        settings: DataSourceSettings,
        client: Any,
        start_date: date,
        end_date: date,
        spot_index_daily: pl.DataFrame,
        reference_store: Any = None,
    ) -> pl.DataFrame:
        del settings, client, start_date, end_date, reference_store
        basis_spot_rows.append(spot_index_daily.height)
        return pl.DataFrame()

    monkeypatch.setattr("ditto_data.services.lake_runtime.TushareClient", _ResumeClient)
    monkeypatch.setattr(
        "ditto_data.ingestion.descriptors.cross_market.fetch_index_futures_basis_range",
        _stub_basis,
    )

    settings = DataSourceSettings(tushare_token="tok-resume")
    bond_stub = cast(CnBondYieldProvider, _StubCnBondProvider())
    fetchers = build_lake_bootstrap_fetchers(
        reference_store=store,
        catalog_store=catalog_store,
        cn_bond_provider=bond_stub,
        source_settings=settings,
        year_range=(2024, 2024),
        lake_reader=bundle.partition_reader,
    )

    # #7: trade_cal must fetch through end_year + 1 (20251231)
    list(fetchers.calendar_fetcher())
    cal_call = next(p for api, p in recorded_calls if api == "trade_cal")
    assert cal_call["start_date"] == "20240101"
    assert cal_call["end_date"] == "20251231"

    # #6a: fin_metric_vintages resumes without in-memory acc_fin_raw
    ttm = fetchers.yearly_dataset_fetcher("fin_metric_vintages", 2024)
    assert ttm.height == 1
    row = ttm.to_dicts()[0]
    assert row["revenue_ttm"] == pytest.approx(500.0)
    assert row["deducted_net_profit_ttm"] == pytest.approx(55.0)

    # #6b: fut_index_basis_daily reads persisted idx_bar_daily without Tushare refetch
    fetchers.yearly_dataset_fetcher("fut_index_basis_daily", 2024)
    assert basis_spot_rows == [1]
    assert not any(api == "index_daily" for api, _ in recorded_calls)


@pytest.mark.unit
def test_fetch_equity_daily_pit_namechange_st_and_missing_adj_quarantine(
    tmp_path: Path,
) -> None:
    """Correctness #9b & #12: PIT is_st/limit_rule from namechange; no adj=1.0 fill."""
    from ditto_data.ingestion.fetchers.equities import fetch_equity_daily_dates
    from ditto_data.quality.lake_dq_gate import LakeDQGateService
    from ditto_data.sources.tushare.client import TushareClient

    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    extra_codes = [f"60{i:04d}.SH" for i in range(1, 101)]
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                # Current master name is *ST, but not ST before May 1!
                name="*ST样例",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=102,
                vendor_code="000002.SZ",
                ticker="000002",
                name="万科A",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            ),
            *[
                InstrumentMasterRow(
                    instrument_id=200 + idx,
                    vendor_code=code,
                    ticker=code.split(".")[0],
                    name=f"样本{idx}",
                    asset_class="stock",
                    exchange="SSE",
                    board="main",
                )
                for idx, code in enumerate(extra_codes, start=1)
            ],
        ]
    )

    class _PitClient:
        def query_each(
            self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [query_one(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            if api_name == "stock_st":
                td = str(params["trade_date"])
                st_map = {
                    "20240429": ("000099.SZ", "*ST其他"),
                    "20240506": ("000001.SZ", "*ST样例"),
                }
                if td in st_map:
                    code, name = st_map[td]
                    return pl.DataFrame(
                        {"ts_code": [code], "trade_date": [td], "name": [name]}
                    )
                return pl.DataFrame()
            if api_name == "daily":
                td = str(params["trade_date"])
                n_ex = len(extra_codes)
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ", "000002.SZ", *extra_codes],
                        "trade_date": [td] * (2 + n_ex),
                        "open": [10.0, 20.0, *([10.0] * n_ex)],
                        "high": [10.5, 20.5, *([10.5] * n_ex)],
                        "low": [9.8, 19.8, *([9.8] * n_ex)],
                        "close": [10.2, 20.1, *([10.2] * n_ex)],
                        "pre_close": [10.0, 20.0, *([10.0] * n_ex)],
                        "vol": [1000.0, 0.0, *([1000.0] * n_ex)],
                        "amount": [1020.0, 0.0, *([1020.0] * n_ex)],
                    }
                )
            if api_name == "stk_limit":
                td = str(params["trade_date"])
                all_c = ["000001.SZ", *extra_codes]
                return pl.DataFrame(
                    {
                        "ts_code": all_c,
                        "trade_date": [td] * len(all_c),
                        "up_limit": [11.0] * len(all_c),
                        "down_limit": [9.0] * len(all_c),
                    }
                )
            if api_name == "adj_factor":
                # Missing adj_factor for 000001.SZ & 000002.SZ (100/101 active >= 99%)
                td = str(params["trade_date"])
                return pl.DataFrame(
                    {
                        "ts_code": extra_codes,
                        "trade_date": [td] * len(extra_codes),
                        "adj_factor": [1.0] * len(extra_codes),
                    }
                )
            return pl.DataFrame()

    raw_frame = fetch_equity_daily_dates(
        client=cast(TushareClient, _PitClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2024, 4, 29), date(2024, 5, 6)),
    )
    frame = (
        LakeDQGateService(catalog_store=catalog_store, reference_store=ref_store)
        .evaluate("eq_bar_daily", raw_frame)
        .frame
    )
    ts_by_id = ref_store.get_tickers_by_ids(frame["instrument_id"].to_list())
    by_key = {
        (ts_by_id[int(row["instrument_id"])], row["trade_date"]): row
        for row in frame.to_dicts()
    }
    # PIT ST & limit_rule from namechange: NOT ST on Apr 29, ST on May 6
    apr29 = by_key[("000001.SZ", date(2024, 4, 29))]
    may06 = by_key[("000001.SZ", date(2024, 5, 6))]
    assert apr29["limit_rule"] == "main_10pct"
    assert may06["limit_rule"] == "st_5pct"
    # Missing adj_factor on priced non-suspended bar MUST stay None & SUSPECT_JUMP!
    assert apr29["adj_factor"] is None
    assert apr29["adj_status"] == "SUSPECT_JUMP"
    # Missing adj_factor on suspended bar stays None & MISSING (not fabricated 1.0/OK)
    susp = by_key[("000002.SZ", date(2024, 4, 29))]
    assert susp["adj_factor"] is None
    assert susp["adj_status"] == "MISSING"


@pytest.mark.unit
def test_fetch_etf_daily_computes_share_change_flow_and_quarantines_missing_adj(
    tmp_path: Path,
) -> None:
    """Correctness #9b & #19: split ETF bar adj quarantine and ETF NAV/share fetch."""
    from ditto_data.ingestion.fetchers.etfs import (
        fetch_etf_bar_daily_dates,
        fetch_etf_nav_daily_dates,
    )
    from ditto_data.sources.tushare.client import TushareClient

    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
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
            ),
            InstrumentMasterRow(
                instrument_id=2002,
                vendor_code="510500.SH",
                ticker="510500",
                name="中证500ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="broad_index",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            ),
        ]
    )

    class _EtfClient:
        def query_each(
            self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [query_one(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            if api_name == "fund_daily":
                td = str(params["trade_date"])
                return pl.DataFrame(
                    {
                        "ts_code": ["510300.SH", "510500.SH"],
                        "trade_date": [td, td],
                        "open": [4.0, 5.0],
                        "high": [4.1, 5.1],
                        "low": [3.9, 4.9],
                        "close": [4.05, 5.05],
                        "pre_close": [4.0, 5.0],
                        "vol": [10000.0, 10000.0],
                        "amount": [40500.0, 50500.0],
                    }
                )
            if api_name == "fund_adj":
                td = str(params["trade_date"])
                # Only 510300.SH has fund_adj; 510500.SH is missing fund_adj!
                return pl.DataFrame(
                    {
                        "ts_code": ["510300.SH"],
                        "trade_date": [td],
                        "adj_factor": [1.5],
                    }
                )
            if api_name == "fund_nav":
                nd = str(params["nav_date"])
                nav = 2.0 if nd == "20260604" else 2.1
                return pl.DataFrame(
                    {
                        "ts_code": ["510300.SH"],
                        "nav_date": [nd],
                        "ann_date": [nd],
                        "unit_nav": [nav],
                        "accum_nav": [nav + 0.5],
                    }
                )
            if api_name == "fund_share":
                td = str(params["trade_date"])
                fd = 1000.0 if td == "20260604" else 1100.0  # 万份 -> +1_000_000 shares
                return pl.DataFrame(
                    {
                        "ts_code": ["510300.SH"],
                        "trade_date": [td],
                        "fd_share": [fd],
                    }
                )
            return pl.DataFrame()

    from ditto_data.quality.lake_dq_gate import LakeDQGateService

    raw_bars = fetch_etf_bar_daily_dates(
        client=cast(TushareClient, _EtfClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2026, 6, 4), date(2026, 6, 5)),
    )
    bar_frame = (
        LakeDQGateService(catalog_store=catalog_store, reference_store=ref_store)
        .evaluate("etf_bar_daily", raw_bars)
        .frame
    )
    bar_by_key = {
        (int(r["instrument_id"]), r["trade_date"]): r for r in bar_frame.to_dicts()
    }
    assert bar_by_key[(2001, date(2026, 6, 5))]["adj_status"] == "OK"
    missing_adj = bar_by_key[(2002, date(2026, 6, 4))]
    assert missing_adj["adj_factor"] is None
    assert missing_adj["adj_status"] == "SUSPECT_JUMP"

    raw_nav = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, _EtfClient()),
        reference_store=ref_store,
        catalog_store=catalog_store,
        trade_dates=(date(2026, 6, 4), date(2026, 6, 5)),
    )
    nav_by_key = {
        (int(r["instrument_id"]), r["trade_date"]): r for r in raw_nav.to_dicts()
    }
    d1_row = nav_by_key[(2001, date(2026, 6, 4))]
    d2_row = nav_by_key[(2001, date(2026, 6, 5))]
    assert d1_row["unit_nav"] == pytest.approx(2.0)
    assert d1_row["fund_shares"] == pytest.approx(10_000_000.0)
    assert d2_row["unit_nav"] == pytest.approx(2.1)
    assert d2_row["fund_shares"] == pytest.approx(11_000_000.0)


class _EtfZoneClient:
    """
    ETF zone published 2026-06-11 and 2026-06-12; 2026-06-15 is the unpublished day.

    510300.SH is a plain ETF whose zone share is missing on 06-11; 180101.SZ a
    REIT the zone never covers; 513100.SH a cross-border ETF whose zone ``nav`` is
    null on 06-12 only. The by-code fund answers disagree with the zone wherever
    the zone has a value, to prove the zone wins.
    """

    _CODES = ("510300.SH", "180101.SZ", "513100.SH")
    _ZONE = (  # (trade_date, ts_code, nav, total_share)
        ("20260611", "510300.SH", 3.9, None),
        ("20260611", "513100.SH", 1.19, 490.0),
        ("20260612", "510300.SH", 4.0, 1000.0),
        ("20260612", "513100.SH", None, 500.0),
    )
    _NAV_BY_CODE = (  # (nav_date, ts_code, unit_nav)
        ("20260611", "510300.SH", 3.5),
        ("20260612", "510300.SH", 4.05),
        ("20260611", "513100.SH", 1.18),
        ("20260612", "513100.SH", 1.2),
        ("20260615", "513100.SH", 1.25),
    )
    _SHARE_BY_CODE = (  # (trade_date, ts_code, fd_share 万份)
        ("20260611", "510300.SH", 995.0),
        ("20260612", "510300.SH", 1001.0),
        ("20260611", "513100.SH", 999.0),
        ("20260611", "180101.SZ", 295.0),
        ("20260612", "180101.SZ", 300.0),
    )

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def query_each(
        self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
    ) -> list[pl.DataFrame]:
        return [query_one(self, item) for item in items]

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        del fields
        self.calls.append((api_name, dict(params)))
        if "ts_code" in params:
            return self._by_code(api_name, params)
        if api_name == "etf_share_size":
            rows = [r for r in self._ZONE if r[0] == params["trade_date"]]
            return pl.DataFrame(
                {
                    "trade_date": [r[0] for r in rows],
                    "ts_code": [r[1] for r in rows],
                    "nav": [r[2] for r in rows],
                    "total_share": [r[3] for r in rows],
                },
                schema={
                    "trade_date": pl.String,
                    "ts_code": pl.String,
                    "nav": pl.Float64,
                    "total_share": pl.Float64,
                },
            )
        day = str(params.get("trade_date") or params.get("nav_date") or "")
        if day == "20260615":
            return self._unpublished(api_name, day)
        return self._bars_and_adj(api_name, day)

    def _bars_and_adj(self, api_name: str, day: str) -> pl.DataFrame:
        if api_name == "fund_daily":
            return pl.DataFrame(
                {
                    "ts_code": self._CODES,
                    "trade_date": [day] * 3,
                    "open": [4.0, 1.3, 1.1],
                    "high": [4.1, 1.3, 1.1],
                    "low": [3.9, 1.3, 1.1],
                    "close": [4.0, 1.3, 1.1],
                    "pre_close": [4.0, 1.3, 1.1],
                    "vol": [100.0] * 3,
                    "amount": [400.0] * 3,
                }
            )
        if api_name == "etf_limit":
            return pl.DataFrame()
        assert api_name == "fund_adj", f"unexpected call {api_name}"
        return pl.DataFrame(
            {
                "ts_code": self._CODES,
                "trade_date": [day] * 3,
                "adj_factor": [1.0] * 3,
            }
        )

    def _unpublished(self, api_name: str, day: str) -> pl.DataFrame:
        # No zone rows yet; the by-date fund answers exist for this day only.
        if api_name == "fund_nav":
            return pl.DataFrame(
                {
                    "ts_code": ["510300.SH"],
                    "nav_date": [day],
                    "ann_date": [day],
                    "unit_nav": [4.1],
                }
            )
        if api_name == "fund_share":
            return pl.DataFrame(
                {
                    "ts_code": self._CODES,
                    "trade_date": [day] * 3,
                    "fd_share": [1010.0, 300.0, 505.0],
                }
            )
        return self._bars_and_adj(api_name, day)

    def _by_code(self, api_name: str, params: dict[str, Any]) -> pl.DataFrame:
        assert params["ts_code"] == "180101.SZ,510300.SH,513100.SH"
        assert (params["start_date"], params["end_date"]) == (
            "20260611",
            "20260615",
        )
        assert api_name in {"fund_nav", "fund_share"}, f"unexpected call {api_name}"
        day_col, value_col, rows = (
            ("nav_date", "unit_nav", self._NAV_BY_CODE)
            if api_name == "fund_nav"
            else ("trade_date", "fd_share", self._SHARE_BY_CODE)
        )
        return pl.DataFrame(
            {
                "ts_code": [r[1] for r in rows],
                day_col: [r[0] for r in rows],
                value_col: [r[2] for r in rows],
            },
            schema={"ts_code": pl.String, day_col: pl.String, value_col: pl.Float64},
        )


def _etf_zone_store(tmp_path: Path) -> ReferenceStore:
    store = ReferenceStore(tmp_path / "state")
    rows = []
    for instrument_id, ts_code, lag in (
        (2001, "510300.SH", 0),
        (2002, "180101.SZ", 0),
        (2003, "513100.SH", 1),
    ):
        rows.append(
            InstrumentMasterRow(
                instrument_id=instrument_id,
                vendor_code=ts_code,
                ticker=ts_code[:6],
                name=ts_code,
                asset_class="etf",
                exchange="SZ" if ts_code.endswith("SZ") else "SSE",
                etf_category="sector_theme",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=lag,
            )
        )
    store.upsert_instruments(rows)
    return store


@pytest.mark.unit
def test_fetch_etf_daily_takes_nav_and_shares_from_etf_zone_with_fund_fallback(
    tmp_path: Path,
) -> None:
    """NAV/shares come from etf_share_size; fund interfaces fill the gaps only."""
    from ditto_data.ingestion.fetchers.etfs import fetch_etf_nav_daily_dates
    from ditto_data.sources.tushare.client import TushareClient

    client = _EtfZoneClient()
    ref_store = _etf_zone_store(tmp_path)
    frame = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        trade_dates=(date(2026, 6, 11), date(2026, 6, 12), date(2026, 6, 15)),
    )
    ts_by_id = ref_store.get_tickers_by_ids(frame["instrument_id"].to_list())
    by_key = {
        (ts_by_id[int(r["instrument_id"])], r["trade_date"]): r
        for r in frame.to_dicts()
    }
    assert len(by_key) >= 8

    # Zone wins wherever it has a value, even where the fallback disagrees.
    plain_11 = by_key[("510300.SH", date(2026, 6, 11))]
    assert plain_11["unit_nav"] == pytest.approx(3.9)
    assert plain_11["accum_nav"] is None
    assert plain_11["available_date"] == date(2026, 6, 12)
    # The zone share is null on 06-11, so the by-code share fills in.
    assert plain_11["fund_shares"] == pytest.approx(995 * 10_000.0)
    assert plain_11["share_available_date"] is not None
    plain_12 = by_key[("510300.SH", date(2026, 6, 12))]
    assert plain_12["unit_nav"] == pytest.approx(4.0)
    assert plain_12["fund_shares"] == pytest.approx(1000 * 10_000.0)

    cross_11 = by_key[("513100.SH", date(2026, 6, 11))]
    assert cross_11["unit_nav"] == pytest.approx(1.19)
    assert cross_11["fund_shares"] == pytest.approx(490 * 10_000.0)
    # Zone nav null on 06-12: filled per code from fund_nav, zone share kept.
    cross_12 = by_key[("513100.SH", date(2026, 6, 12))]
    assert cross_12["unit_nav"] == pytest.approx(1.2)
    assert cross_12["fund_shares"] == pytest.approx(500 * 10_000.0)

    # REIT is not in the zone at all: share filled per code, NAV stays unknown.
    reit_11 = by_key[("180101.SZ", date(2026, 6, 11))]
    assert reit_11["unit_nav"] is None
    assert reit_11["fund_shares"] == pytest.approx(295 * 10_000.0)
    assert by_key[("180101.SZ", date(2026, 6, 12))]["fund_shares"] == pytest.approx(
        300 * 10_000.0
    )

    # Unpublished day (the evening wave fetching today): by-date fund path.
    evening = by_key[("510300.SH", date(2026, 6, 15))]
    assert evening["unit_nav"] == pytest.approx(4.1)
    assert evening["accum_nav"] is None
    assert evening["fund_shares"] == pytest.approx(1010 * 10_000.0)
    assert by_key[("180101.SZ", date(2026, 6, 15))]["fund_shares"] == pytest.approx(
        300 * 10_000.0
    )
    # By-code rows only count for days the zone published.
    assert ("513100.SH", date(2026, 6, 15)) not in by_key or by_key[
        ("513100.SH", date(2026, 6, 15))
    ]["unit_nav"] is None

    zone_days = sorted(
        str(p["trade_date"]) for a, p in client.calls if a == "etf_share_size"
    )
    assert zone_days == ["20260611", "20260612", "20260615"]
    by_code = sorted(
        (a, p["ts_code"])
        for a, p in client.calls
        if a in {"fund_nav", "fund_share"} and "ts_code" in p
    )
    assert by_code == [
        ("fund_nav", "180101.SZ,510300.SH,513100.SH"),
        ("fund_share", "180101.SZ,510300.SH,513100.SH"),
    ]
    by_date = sorted(
        (a, p.get("nav_date") or p.get("trade_date"))
        for a, p in client.calls
        if a in {"fund_nav", "fund_share"} and "ts_code" not in p
    )
    assert by_date == [("fund_nav", "20260615"), ("fund_share", "20260615")]


@pytest.mark.unit
def test_fetch_etf_daily_keeps_bars_and_reads_fund_rows_for_empty_zone(
    tmp_path: Path,
) -> None:
    """An unpublished etf_share_size day can be completed through the fund feeds."""
    from ditto_data.ingestion.fetchers.etfs import (
        fetch_etf_bar_daily_dates,
        fetch_etf_nav_daily_dates,
    )
    from ditto_data.sources.tushare.client import TushareClient

    class _UnpublishedZoneClient(_EtfZoneClient):
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            if api_name == "etf_share_size":
                return pl.DataFrame()
            return super().query(api_name, fields, **params)

    client = _UnpublishedZoneClient()
    ref_store = _etf_zone_store(tmp_path)
    bars = fetch_etf_bar_daily_dates(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        trade_dates=(date(2026, 6, 15),),
    )
    navs = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, client),
        reference_store=ref_store,
        trade_dates=(date(2026, 6, 15),),
    )
    ts_by_id = ref_store.get_tickers_by_ids(bars["instrument_id"].to_list())
    bar_by_code = {ts_by_id[int(r["instrument_id"])]: r for r in bars.to_dicts()}
    nav_by_code = {ts_by_id[int(r["instrument_id"])]: r for r in navs.to_dicts()}
    assert set(bar_by_code) == set(_EtfZoneClient._CODES)
    assert bar_by_code["510300.SH"]["close"] == pytest.approx(4.0)
    row = nav_by_code["510300.SH"]
    assert row["unit_nav"] == pytest.approx(4.1)
    assert row["accum_nav"] is None
    assert row["fund_shares"] == pytest.approx(1010 * 10_000.0)
    assert not any("ts_code" in p for _, p in client.calls)


@pytest.mark.unit
@pytest.mark.parametrize(
    "error",
    [
        httpx.StreamClosed(),
        RuntimeError("zone down"),
        RuntimeError("Cannot send a request, as the client has been closed."),
    ],
)
@pytest.mark.parametrize("source", ["etf_share_size", "fund_nav", "fund_share"])
def test_fetch_etf_daily_propagates_interrupted_response(
    tmp_path: Path, source: str, error: RuntimeError
) -> None:
    from ditto_data.ingestion.fetchers.etfs import fetch_etf_nav_daily_dates
    from ditto_data.sources.tushare.client import TushareClient

    class _InterruptedClient(_EtfZoneClient):
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            if api_name == source:
                raise error
            if api_name == "etf_share_size":
                return pl.DataFrame()
            return super().query(api_name, fields, **params)

    with pytest.raises(type(error)) as caught:
        fetch_etf_nav_daily_dates(
            client=cast(TushareClient, _InterruptedClient()),
            reference_store=_etf_zone_store(tmp_path),
            trade_dates=(date(2026, 6, 15),),
        )
    assert caught.value is error


@pytest.mark.unit
def test_fetch_etf_daily_propagates_etf_zone_permission_denied(tmp_path: Path) -> None:
    """A permission denial on etf_share_size is not hidden behind the slow path."""
    from ditto_data.ingestion.fetchers.etfs import fetch_etf_nav_daily_dates
    from ditto_data.sources.tushare.client import TushareClient

    class _DeniedZoneClient(_EtfZoneClient):
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            if api_name == "etf_share_size":
                raise RuntimeError("HTTP 403 Forbidden")
            return super().query(api_name, fields, **params)

    with pytest.raises(RuntimeError, match="403"):
        fetch_etf_nav_daily_dates(
            client=cast(TushareClient, _DeniedZoneClient()),
            reference_store=_etf_zone_store(tmp_path),
            trade_dates=(date(2026, 6, 12),),
        )


@pytest.mark.unit
def test_fetch_etf_daily_f7_null_nav_ann_date_off_date_and_pending_permission(
    tmp_path: Path,
) -> None:
    """F7: Null NAV/shares omit PIT dates; ann_date orders ties; 403 propagates."""
    from ditto_data.ingestion.fetchers.etfs import fetch_etf_nav_daily_dates
    from ditto_data.sources.tushare.client import TushareClient

    class _EdgeFallbackClient(_EtfZoneClient):
        def _unpublished(self, api_name: str, day: str) -> pl.DataFrame:
            if api_name == "fund_nav":
                return pl.DataFrame(
                    {
                        "ts_code": [
                            "510300.SH",  # null unit_nav -> no phantom PIT date
                            "513100.SH",  # newer ann_date arrives first
                            "513100.SH",  # older ann_date arrives second
                            "510300.SH",  # off-date row trying to clobber 06-12 zone
                        ],
                        "nav_date": [day, day, day, "20260612"],
                        "ann_date": [day, "20260616", "20260615", "20260616"],
                        "unit_nav": [None, 1.35, 1.30, 9.99],
                    },
                    schema={
                        "ts_code": pl.String,
                        "nav_date": pl.String,
                        "ann_date": pl.String,
                        "unit_nav": pl.Float64,
                    },
                )
            if api_name == "fund_share":
                return pl.DataFrame(
                    {
                        "ts_code": ["510300.SH", "510300.SH"],
                        "trade_date": [day, "20260612"],
                        "fd_share": [None, 9999.0],
                    },
                    schema={
                        "ts_code": pl.String,
                        "trade_date": pl.String,
                        "fd_share": pl.Float64,
                    },
                )
            return self._bars_and_adj(api_name, day)

    ref_store = _etf_zone_store(tmp_path)
    frame = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, _EdgeFallbackClient()),
        reference_store=ref_store,
        trade_dates=(date(2026, 6, 11), date(2026, 6, 12), date(2026, 6, 15)),
    )
    ts_by_id = ref_store.get_tickers_by_ids(frame["instrument_id"].to_list())
    by_key = {
        (ts_by_id[int(r["instrument_id"])], r["trade_date"]): r
        for r in frame.to_dicts()
    }

    # 1. Null unit_nav / fd_share must NOT produce phantom rows or PIT dates.
    if ("510300.SH", date(2026, 6, 15)) in by_key:
        pending_plain = by_key[("510300.SH", date(2026, 6, 15))]
        assert pending_plain["unit_nav"] is None
        assert pending_plain["fund_shares"] is None
        assert pending_plain["share_available_date"] is None

    # 2. Duplicate fund_nav rows deterministically select the latest ann_date.
    pending_qdii = by_key[("513100.SH", date(2026, 6, 15))]
    assert pending_qdii["unit_nav"] == pytest.approx(1.35)

    # 3. Off-date pending rows must NEVER overwrite published zone values.
    published_plain = by_key[("510300.SH", date(2026, 6, 12))]
    assert published_plain["unit_nav"] == pytest.approx(4.0)
    assert published_plain["fund_shares"] == pytest.approx(1000 * 10_000.0)

    # 4. Permission denial on pending-day fund_nav or fund_share must propagate.
    class _DeniedPendingClient(_EtfZoneClient):
        def __init__(self, target_api: str) -> None:
            super().__init__()
            self._target_api = target_api

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            if api_name == self._target_api and "ts_code" not in params:
                raise RuntimeError("HTTP 403 Forbidden")
            return super().query(api_name, fields, **params)

    for blocked_api in ("fund_nav", "fund_share"):
        with pytest.raises(RuntimeError, match="403"):
            fetch_etf_nav_daily_dates(
                client=cast(TushareClient, _DeniedPendingClient(blocked_api)),
                reference_store=_etf_zone_store(tmp_path / blocked_api),
                trade_dates=(date(2026, 6, 15),),
            )


@pytest.mark.unit
def test_smart_share_float_units_and_empty_smart_holder_schema(
    tmp_path: Path,
) -> None:
    """Correctness #10 & #11: share_float in shares; empty holder has lake schema."""
    from ditto_data.ingestion.fetchers.corporate_events import (
        fetch_smart_share_float_range,
    )
    from ditto_data.ingestion.fetchers.holder_trades import fetch_smart_holder_window
    from ditto_data.lake.schemas import get_lake_schema, validate_and_align_frame
    from ditto_data.sources.tushare.client import TushareClient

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

    class _SmartClient:
        def query_each(
            self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [query_one(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields, params
            if api_name == "share_float":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "ann_date": ["20260601"],
                        "float_date": ["20260615"],
                        "float_share": [
                            50.0
                        ],  # Already shares (Tushare share_float, doc 160)
                        "float_ratio": [2.5],  # percent -> 0.025
                        "holder_name": ["股东甲"],
                        "share_type": ["首发原股东限售股份"],
                    }
                )
            return pl.DataFrame()

    sf = fetch_smart_share_float_range(
        client=cast(TushareClient, _SmartClient()),
        reference_store=store,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 15),
    )
    assert sf.height == 1
    assert sf.to_dicts()[0]["unlock_shares"] == pytest.approx(50.0)
    assert sf.to_dicts()[0]["unlock_share_ratio"] == pytest.approx(0.025)

    settings = DataSourceSettings(tushare_token="tok-empty")
    for kind, ds_key in (
        ("number", "corp_holder_count_events"),
        ("trade", "corp_insider_trade_events"),
    ):
        empty = fetch_smart_holder_window(
            settings=settings,
            client=cast(TushareClient, _SmartClient()),
            reference_store=store,
            target_date=date(2026, 6, 5),
            kind=kind,
        )
        assert empty.is_empty()
        assert list(empty.columns) == list(get_lake_schema(ds_key))
        # Must pass L1 validation without missing instrument_id error!
        aligned = validate_and_align_frame(ds_key, empty)
        assert aligned.is_empty()


@pytest.mark.unit
def test_today_follows_shanghai_wall_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wave targets use the Shanghai calendar day, not the host timezone."""
    frozen = datetime(2026, 12, 17, 17, 30, tzinfo=UTC)  # 12-18 01:30 in Shanghai

    class _FrozenClock:
        @staticmethod
        def now(tz: tzinfo | None = None) -> datetime:
            return (
                frozen.astimezone(tz) if tz is not None else frozen.replace(tzinfo=None)
            )

    monkeypatch.setattr(lake_runtime, "datetime", _FrozenClock)
    assert lake_runtime._today() == date(2026, 12, 18)


@pytest.mark.unit
def test_fred_singleton_survives_multi_day_waves_and_bootstrap_until_registry_close(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Correctness #1: FRED singleton from SourceRegistry is never closed mid-run."""
    from ditto_data.di.sources import build_lake_source_registry
    from ditto_data.sources.fred.adapters.macro import MacroFredAdapter
    from ditto_data.sources.protocols import FredMacroSyncPort, SourceId
    from ditto_data.sources.throttle import MinIntervalThrottle

    monkeypatch.setattr(MinIntervalThrottle, "wait", lambda self: None)

    def _fake_get(
        self: httpx.Client,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        del params, kwargs
        assert not self.is_closed, "FRED httpx.Client closed prematurely"
        return httpx.Response(
            200,
            json={"observations": []},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx.Client, "get", _fake_get)
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    settings = DataSourceSettings(tushare_token="tok", fred_api_key="test-fred-key")
    registry = build_lake_source_registry(source_settings=settings)

    handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=settings,
        source_registry=registry,
    )
    # Day 1 + Day 2 wave calls share the same singleton without closing its HTTP pool.
    handlers["rate_us_yield_daily"](date(2026, 6, 4))
    handlers["macro_us_indicator_vintages"](date(2026, 6, 4))
    handlers["rate_us_yield_daily"](date(2026, 6, 5))
    handlers["macro_us_indicator_vintages"](date(2026, 6, 5))

    adapter = registry.get(SourceId.FRED, FredMacroSyncPort)
    assert isinstance(adapter, MacroFredAdapter)
    assert not adapter._client._client.is_closed

    # Bootstrap pair also reuses the singleton without closing it.
    fetchers = build_lake_bootstrap_fetchers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=settings,
        source_registry=registry,
        year_range=(2026, 2026),
    )
    fetchers.yearly_dataset_fetcher("rate_us_yield_daily", 2026)
    fetchers.yearly_dataset_fetcher("macro_us_indicator_vintages", 2026)
    assert not adapter._client._client.is_closed

    registry.close()
    assert adapter._client._client.is_closed


@pytest.mark.unit
def test_fred_wave_cache_is_thread_safe_under_concurrent_wave4(
    tmp_path: Path,
) -> None:
    """Correctness #2: concurrent Wave 4 FRED tasks share exactly one sync call."""
    import threading
    import time

    from ditto_data.ingestion.wave_scheduler import (
        DataLakeWaveScheduler,
        WaveSchedulerHooks,
        WaveTaskPayload,
    )
    from ditto_data.lake.reader import LakePartitionReader
    from ditto_data.lake.writer import LakePartitionWriter
    from ditto_data.sources.protocols import FredMacroSyncPort, SourceId
    from ditto_data.sources.registry import SourceRegistry

    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 4), True),
            (date(2026, 6, 5), True),
            (date(2026, 6, 8), True),
        ],
    )

    call_count = 0
    count_lock = threading.Lock()

    class _SlowFredStub:
        def sync_alfred_incremental(
            self,
            codes: list[str],
            *,
            target_date: date | None = None,
            existing_frame: pl.DataFrame | None = None,
            last_sync_date: date | None = None,
            initial_start: date | None = None,
        ) -> pl.DataFrame:
            nonlocal call_count
            del codes, target_date, existing_frame, last_sync_date, initial_start
            time.sleep(0.05)
            with count_lock:
                call_count += 1
            return pl.DataFrame(
                {
                    "indicator_code": ["DGS10", "CPIAUCSL"],
                    "obs_date": [date(2026, 6, 4), date(2026, 5, 1)],
                    "realtime_start": [date(2026, 6, 4), date(2026, 6, 4)],
                    "value": [4.25, 314.0],
                }
            )

        def close(self) -> None:
            return None

    registry = SourceRegistry()
    registry.register(SourceId.FRED, FredMacroSyncPort, _SlowFredStub())
    settings = DataSourceSettings(tushare_token="tok", fred_api_key="test-fred-key")
    reader = LakePartitionReader(lake_root)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    raw_wave_handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=settings,
        source_registry=registry,
        lake_reader=reader,
    )

    def _adapt(
        fn: Callable[[date], WaveFetchBatch],
    ) -> Callable[[date], WaveTaskPayload]:
        def _wrapped(d: date) -> WaveTaskPayload:
            b = fn(d)
            return WaveTaskPayload(
                frame=b.frame,
                partition_key=b.partition_key,
                source=b.source,
                degraded_reason=b.degraded_reason,
                optional_skip=b.optional_skip,
                replace_window=b.replace_window,
                merge_existing=b.merge_existing,
                coalesce_columns=b.coalesce_columns,
            )

        return _wrapped

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            ds: _adapt(raw_wave_handlers[ds])
            for ds in ("rate_us_yield_daily", "macro_us_indicator_vintages")
        },
    ).with_hooks(WaveSchedulerHooks(max_workers=3))
    report = scheduler.run_wave(
        "wave4",
        target_date=date(2026, 6, 5),
        only_datasets=("rate_us_yield_daily", "macro_us_indicator_vintages"),
    )
    assert report.failed_datasets == ()
    assert call_count == 1

    # Finding #2: subsequent retry / force re-run for the same date MUST re-fetch.
    retry_report = scheduler.run_wave(
        "wave4",
        target_date=date(2026, 6, 5),
        only_datasets=("rate_us_yield_daily",),
        force=True,
    )
    assert retry_report.failed_datasets == ()
    assert call_count == 2

    # Second single-dataset retry on the same date also evicts & re-fetches.
    retry_report_2 = scheduler.run_wave(
        "wave4",
        target_date=date(2026, 6, 5),
        only_datasets=("rate_us_yield_daily",),
        force=True,
    )
    assert retry_report_2.failed_datasets == ()
    assert call_count == 3


@pytest.mark.unit
def test_runtime_registry_cn_bond_override_and_fail_closed_missing_sources(
    tmp_path: Path,
) -> None:
    """Correctness #4: cn_bond override wins without mutation; missing sources fail."""
    from typing import TypeVar

    from ditto_data.di.sources import build_lake_source_registry
    from ditto_data.errors.network import SourceConfigurationError
    from ditto_data.sources.bond.cn_bond_yield import CnBondYieldFetchResult
    from ditto_data.sources.protocols import CnBondYieldProviderPort, SourceId
    from ditto_data.sources.registry import SourceRegistry

    _T = TypeVar("_T")
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    override_calls: list[tuple[date, date]] = []

    class _OverrideCnBond:
        def fetch(
            self,
            *,
            start_date: date,
            end_date: date,
            prior_frame: pl.DataFrame | None = None,
            carry_forward_days_used: int = 0,
        ) -> CnBondYieldFetchResult:
            del prior_frame, carry_forward_days_used
            override_calls.append((start_date, end_date))
            return CnBondYieldFetchResult(
                frame=pl.DataFrame(
                    {
                        "indicator_code": ["CN_BOND_YIELD_10Y"],
                        "obs_date": [end_date],
                        "period_end": [end_date],
                        "available_date": [end_date],
                        "value": [0.021],
                        "frequency": ["daily"],
                        "source": ["override_stub"],
                    }
                ),
                provider_used="override_stub",
                degraded=False,
                severity="OK",
            )

    class _CustomRegistryPort:
        def __init__(self) -> None:
            self.default_provider = _OverrideCnBond()

        def get(self, name: str, protocol: type[_T]) -> _T:
            raise ValueError(f"missing {name}:{protocol.__name__}")

        def try_get(self, name: str, protocol: type[_T]) -> _T | None:
            del name, protocol
            return None

        def get_all(self, protocol: type[_T]) -> list[_T]:
            del protocol
            return []

        def has(self, name: str, protocol: type[Any]) -> bool:
            del name, protocol
            return False

        def close(self) -> None:
            return None

    override = _OverrideCnBond()
    # (a) Overrides real build_lake_source_registry() without mutating it, and
    #     get_all() shadows base lazy factory without instantiating it (Finding #5).
    lazy_base = SourceRegistry()
    base_factory_calls = 0

    def _base_cn_bond_factory() -> CnBondYieldProviderPort:
        nonlocal base_factory_calls
        base_factory_calls += 1
        return CnBondYieldProvider(provider_mode="auto")

    lazy_base.register_factory(
        SourceId.CN_BOND,
        CnBondYieldProviderPort,
        _base_cn_bond_factory,
        owned=False,
    )
    overlaid = lake_runtime._resolve_runtime_registry(
        lazy_base, cn_bond_provider=override
    )
    assert overlaid.get_all(CnBondYieldProviderPort) == [override]
    assert base_factory_calls == 0

    base_reg = build_lake_source_registry()
    before_provider = base_reg.get(SourceId.CN_BOND, CnBondYieldProviderPort)
    w3 = build_lake_wave3_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=override,
        source_registry=base_reg,
    )
    batch = w3["rate_cn_yield_daily"](date(2026, 6, 5))
    assert batch.source == "override_stub"
    assert base_reg.get(SourceId.CN_BOND, CnBondYieldProviderPort) is before_provider

    # (b) Overrides custom non-SourceRegistry SourceRegistryPort.
    custom_port = _CustomRegistryPort()
    w3_custom = build_lake_wave3_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=override,
        source_registry=custom_port,
    )
    assert w3_custom["rate_cn_yield_daily"](date(2026, 6, 5)).source == "override_stub"
    assert len(override_calls) == 2

    # (c) Missing cn_bond in strict Wave 3 / bootstrap fails closed.
    empty_reg = SourceRegistry()
    w3_missing = build_lake_wave3_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_registry=empty_reg,
    )
    with pytest.raises(SourceConfigurationError, match="CN bond yield provider"):
        w3_missing["rate_cn_yield_daily"](date(2026, 6, 5))

    boot_missing = build_lake_bootstrap_fetchers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=DataSourceSettings(tushare_token="tok", fred_api_key="fk"),
        source_registry=empty_reg,
        year_range=(2026, 2026),
    )
    with pytest.raises(SourceConfigurationError, match="CN bond yield provider"):
        boot_missing.yearly_dataset_fetcher("rate_cn_yield_daily", 2026)

    # (d) Configured fred_api_key without registered FRED source fails closed.
    with pytest.raises(SourceConfigurationError, match="FRED"):
        boot_missing.yearly_dataset_fetcher("rate_us_yield_daily", 2026)

    w_missing = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=DataSourceSettings(tushare_token="tok", fred_api_key="fk"),
        source_registry=empty_reg,
    )
    with pytest.raises(SourceConfigurationError, match="FRED"):
        w_missing["rate_us_yield_daily"](date(2026, 6, 5))


@pytest.mark.unit
def test_cross_market_descriptor_helpers_and_unregistered_source_guards(
    tmp_path: Path,
) -> None:
    """Cover cross-market loaders, prior-contract fallbacks, and empty guards."""
    from ditto_data.ingestion.descriptors.cross_market import (
        _load_prior_dominant_contracts,
        load_bootstrap_cn_futures,
        load_persisted_cn_futures_range,
        load_prior_cn_futures_dominant_contracts,
    )
    from ditto_data.lake.reader import LakePartitionReader
    from ditto_data.lake.writer import LakePartitionWriter
    from ditto_data.sources.registry import SourceRegistry

    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    reader = LakePartitionReader(lake_root)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)

    # Empty / None reader guards
    assert (
        load_prior_cn_futures_dominant_contracts(None, before_date=date(2026, 6, 5))
        == {}
    )
    assert (
        load_prior_cn_futures_dominant_contracts(reader, before_date=date(2026, 6, 5))
        == {}
    )
    assert (
        load_persisted_cn_futures_range(
            None, start_date=date(2026, 1, 1), end_date=date(2026, 6, 5)
        )
        is None
    )
    assert (
        load_persisted_cn_futures_range(
            reader, start_date=date(2026, 1, 1), end_date=date(2026, 6, 5)
        )
        is None
    )
    assert (
        load_bootstrap_cn_futures(
            fut_cn_by_year=None,
            expected_years=(2025, 2026),
            lake_reader=reader,
            date_range=(date(2025, 1, 1), date(2026, 6, 5)),
        )
        is None
    )
    assert _load_prior_dominant_contracts(None, before_date=date(2026, 6, 5)) == {}
    assert _load_prior_dominant_contracts(reader, before_date=date(2026, 6, 5)) == {}

    # Persisted fut_cn_bar_daily + in-memory merge in load_bootstrap_cn_futures
    disk_df = pl.DataFrame(
        {
            "instrument_id": [9001],
            "trade_date": [date(2025, 12, 31)],
            "open": [4000.0],
            "high": [4050.0],
            "low": [3980.0],
            "close": [4020.0],
            "settle": [4015.0],
            "pre_close": [4000.0],
            "pre_settle": [4000.0],
            "change_rate": [0.005],
            "volume": [1000.0],
            "amount": [4e7],
            "open_interest": [5000.0],
            "dominant_contract": ["IF2603.CFX"],
            "roll_flag": [False],
        }
    )
    writer.write_partition(
        "fut_cn_bar_daily",
        disk_df,
        partition_key="2025",
        source="test",
    )
    prior_dom = load_prior_cn_futures_dominant_contracts(
        reader, before_date=date(2026, 1, 5)
    )
    assert prior_dom == {9001: "IF2603.CFX"}
    persisted = load_persisted_cn_futures_range(
        reader, start_date=date(2025, 1, 1), end_date=date(2025, 12, 31)
    )
    assert persisted is not None
    assert persisted.height == 1

    mem_df = disk_df.with_columns(
        pl.lit(date(2026, 1, 5)).alias("trade_date"),
        pl.lit("IF2606.CFX").alias("dominant_contract"),
    )
    merged = load_bootstrap_cn_futures(
        fut_cn_by_year={2026: mem_df},
        expected_years=(2025, 2026),
        lake_reader=reader,
        date_range=(date(2025, 1, 1), date(2026, 12, 31)),
    )
    assert merged is not None
    assert merged.height == 2

    # Unregistered BINANCE / YAHOO return empty frames in bootstrap without crashing
    empty_reg = SourceRegistry()
    boot = build_lake_bootstrap_fetchers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=DataSourceSettings(tushare_token="tok"),
        source_registry=empty_reg,
        year_range=(2012, 2012),
    )
    assert boot.yearly_dataset_fetcher("crypto_bar_daily", 2012).is_empty()
    assert boot.yearly_dataset_fetcher("fut_global_bar_daily", 2012).is_empty()

    boot_2025 = build_lake_bootstrap_fetchers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=DataSourceSettings(tushare_token="tok"),
        source_registry=empty_reg,
        year_range=(2025, 2025),
    )
    assert boot_2025.yearly_dataset_fetcher("crypto_bar_daily", 2025).is_empty()
