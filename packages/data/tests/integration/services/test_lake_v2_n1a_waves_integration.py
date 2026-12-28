"""Integration & PIT tests for local-193 Batch N1A Data Lake v2 waves and guards."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from threading import Barrier
from typing import Any, Self, cast

import httpx
import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import DataSourceError, SourceFetchError
from ditto_data.ingestion.fetchers.equities import fetch_equity_daily_dates
from ditto_data.ingestion.fetchers.financials import fetch_equity_financial_raw_year
from ditto_data.ingestion.fetchers.financials_incremental import (
    fetch_equity_financial_raw_recent_periods,
)
from ditto_data.ingestion.signal_gate import evaluate_cross_wave_signal_gate
from ditto_data.ingestion.wave_scheduler import DataLakeWaveScheduler, WaveTaskPayload
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_runtime import build_lake_wave_handlers
from ditto_data.sources.bond.cn_bond_yield import (
    CnBondYieldFetchResult,
    CnBondYieldProvider,
)
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.transport.gateway_response import (
    validate_tushare_response,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


class _StubCnBondProvider:
    def fetch(self, *, start_date: date, end_date: date) -> CnBondYieldFetchResult:
        _ = start_date
        return CnBondYieldFetchResult(
            frame=pl.DataFrame(
                {
                    "indicator_code": ["CN_BOND_YIELD_10Y"],
                    "obs_date": [end_date],
                    "period_end": [end_date],
                    "available_date": [end_date],
                    "value": [0.0175],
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


class _DispatchTushareClient:
    def __init__(
        self,
        handler: Callable[[str, dict[str, Any]], pl.DataFrame],
        **_kwargs: Any,
    ) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __enter__(self) -> _DispatchTushareClient:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        _ = fields
        self.calls.append((api_name, dict(params)))
        return self._handler(api_name, params)

    def query_each(
        self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
    ) -> list[pl.DataFrame]:
        return [query_one(self, item) for item in items]


def _seed_stores(tmp_path: Path) -> tuple[ReferenceStore, LakeCatalogStore]:
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    days: list[tuple[date, bool]] = []
    cur = date(2025, 1, 1)
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", days)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=1_000_002,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=1_000_003,
                vendor_code="000002.SZ",
                ticker="000002",
                name="万科A",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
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
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
                is_active=True,
            ),
        ]
    )
    return ref_store, cat_store


@pytest.mark.integration
@pytest.mark.parametrize("suspensions", ["published", "empty", "stream_closed"])
def test_equity_daily_combines_suspend_d_announcements_with_volume_and_passes_dq(
    tmp_path: Path,
    suspensions: str,
) -> None:
    """suspend_d marks intraday halts, adds full-day halts, keeps resumptions active."""
    ref_store, cat_store = _seed_stores(tmp_path)
    day = date(2026, 6, 5)

    def _handler(api_name: str, params: dict[str, Any]) -> pl.DataFrame:
        if api_name == "daily":
            # 000001.SZ: intraday temporary halt (volume > 0, in suspend_d S)
            # 600519.SH: resumed trading (volume > 0, in suspend_d R only)
            # 000002.SZ: full-day suspended (absent from daily, present in suspend_d S)
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "600519.SH"],
                    "trade_date": ["20260605", "20260605"],
                    "open": [10.0, 1500.0],
                    "high": [10.5, 1520.0],
                    "low": [9.9, 1490.0],
                    "close": [10.2, 1510.0],
                    "pre_close": [10.0, 1500.0],
                    "vol": [1000.0, 500.0],
                    "amount": [1020.0, 75500.0],
                }
            )
        if api_name == "adj_factor":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "600519.SH", "000002.SZ"],
                    "trade_date": ["20260605", "20260605", "20260605"],
                    "adj_factor": [1.0, 1.0, 1.0],
                }
            )
        if api_name == "stk_limit":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "600519.SH"],
                    "trade_date": ["20260605", "20260605"],
                    "up_limit": [11.0, 1650.0],
                    "down_limit": [9.0, 1350.0],
                }
            )
        if api_name == "suspend_d":
            if suspensions == "stream_closed":
                raise httpx.StreamClosed()
            if suspensions == "empty":
                return pl.DataFrame()
            assert params.get("trade_date") == "20260605"
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "000002.SZ", "600519.SH"],
                    "trade_date": ["20260605", "20260605", "20260605"],
                    "suspend_type": ["S", "S", "R"],
                    "suspend_timing": ["09:30-10:30", None, None],
                }
            )
        return pl.DataFrame()

    client = cast(TushareClient, _DispatchTushareClient(_handler))

    def read_equities() -> pl.DataFrame:
        return fetch_equity_daily_dates(
            client=client,
            reference_store=ref_store,
            catalog_store=cat_store,
            trade_dates=(day,),
            namechange=pl.DataFrame(),
        )

    if suspensions == "stream_closed":
        with pytest.raises(httpx.StreamClosed):
            read_equities()
        return
    frame = read_equities()

    ts_by_id = ref_store.get_tickers_by_ids(frame["instrument_id"].to_list())
    by_code = {ts_by_id[int(row["instrument_id"])]: row for row in frame.to_dicts()}
    if suspensions == "empty":
        assert set(by_code) == {"000001.SZ", "600519.SH"}
        assert by_code["000001.SZ"]["is_suspended"] is False
        return
    assert set(by_code) == {"000001.SZ", "600519.SH", "000002.SZ"}
    assert by_code["000001.SZ"]["is_suspended"] is True
    assert by_code["000001.SZ"]["volume"] == pytest.approx(100_000.0)
    assert by_code["600519.SH"]["is_suspended"] is False
    assert by_code["000002.SZ"]["is_suspended"] is True
    assert by_code["000002.SZ"]["volume"] == pytest.approx(0.0)
    assert by_code["000002.SZ"]["close"] is None

    # Full-day suspended rows must NOT cause false-positive L3 DQ degradation
    dq_gate = LakeDQGateService(catalog_store=cat_store, reference_store=ref_store)
    outcome = dq_gate.evaluate("eq_bar_daily", frame, target_date=day)
    assert outcome.status == "ready"
    assert outcome.degraded_reason is None


@pytest.mark.integration
@pytest.mark.pit
def test_macro_cn_macro_wave_fetches_bond_plus_6_cn_series_with_empirical_lags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """macro_cn_macro wave covers bond curve + 6 CN series with empirical PIT lags."""
    ref_store, cat_store = _seed_stores(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2014, 1, 15), True),
            (date(2014, 1, 16), True),
            (date(2014, 1, 17), True),
        ],
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)

    cn_responses: dict[str, pl.DataFrame] = {
        "cn_cpi": pl.DataFrame({"month": ["202605"], "nt_yoy": [0.4]}),
        "cn_ppi": pl.DataFrame({"month": ["202605"], "ppi_yoy": [-1.2]}),
        "cn_pmi": pl.DataFrame({"month": ["202605"], "pmi010000": [50.3]}),
        "cn_m": pl.DataFrame({"month": ["202605"], "m2_yoy": [7.5]}),
        "shibor": pl.DataFrame({"date": ["20260605"], "on": [1.72]}),
        "shibor_lpr": pl.DataFrame({"date": ["20260520"], "1y": [3.00], "5y": [3.50]}),
    }

    def _handler(api_name: str, _params: dict[str, Any]) -> pl.DataFrame:
        return cn_responses.get(api_name, pl.DataFrame())

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient",
        lambda **_kw: _DispatchTushareClient(_handler),
    )

    handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
        source_settings=DataSourceSettings(tushare_token="tok"),
        lake_reader=reader,
    )
    rate_batch = handlers["rate_cn_yield_daily"](date(2026, 6, 5))
    writer.write_partition(
        "rate_cn_yield_daily", rate_batch.frame, partition_key=rate_batch.partition_key
    )
    assert rate_batch.frame.height >= 1

    batch = handlers["macro_cn_indicator_vintages"](date(2026, 6, 5))
    writer.write_partition(
        "macro_cn_indicator_vintages", batch.frame, partition_key=batch.partition_key
    )

    rows = {r["indicator_code"]: r for r in batch.frame.to_dicts()}
    assert {
        "CN_CPI",
        "CN_PPI",
        "CN_PMI",
        "CN_M2",
        "SHIBOR_ON",
        "LPR_1Y",
        "LPR_5Y",
    }.issubset(set(rows))

    # Empirical release dates (`ann_date`):
    # PMI +1d (2026-06-01), CPI/PPI +12d (2026-06-12), M2 +15d (2026-06-15),
    # and strict next-trading-day PRE_OPEN `available_date`
    # (2026-06-02, 2026-06-15, 2026-06-16).
    assert rows["CN_PMI"]["ann_date"] == date(2026, 6, 1)
    assert rows["CN_PMI"]["available_date"] == date(2026, 6, 2)
    assert rows["CN_CPI"]["ann_date"] == date(2026, 6, 12)
    assert rows["CN_CPI"]["available_date"] == date(2026, 6, 15)
    assert rows["CN_PPI"]["ann_date"] == date(2026, 6, 12)
    assert rows["CN_PPI"]["available_date"] == date(2026, 6, 15)
    assert rows["CN_M2"]["ann_date"] == date(2026, 6, 15)
    assert rows["CN_M2"]["available_date"] == date(2026, 6, 16)
    assert rows["SHIBOR_ON"]["ann_date"] == date(2026, 6, 5)
    assert rows["SHIBOR_ON"]["available_date"] == date(2026, 6, 8)
    assert rows["LPR_1Y"]["ann_date"] == date(2026, 5, 20)
    assert rows["LPR_1Y"]["available_date"] == date(2026, 5, 21)

    # Units: percentage series converted to decimal; PMI index preserved as-is
    assert rows["CN_CPI"]["value"] == pytest.approx(0.004)
    assert rows["CN_PPI"]["value"] == pytest.approx(-0.012)
    assert rows["CN_M2"]["value"] == pytest.approx(0.075)
    assert rows["SHIBOR_ON"]["value"] == pytest.approx(0.0172)
    assert rows["LPR_1Y"]["value"] == pytest.approx(0.03)
    assert rows["CN_PMI"]["value"] == pytest.approx(50.3)

    # Future-sentinel PIT check: on 2026-06-12 POST_CLOSE, CPI/PPI (ann_date=Jun 12)
    # are NOT yet available until next trading day PRE_OPEN (Mon Jun 15);
    # M2 (ann_date=Jun 15) remains hidden until Tue Jun 16.
    jun12 = set(
        lake_query.query(
            "macro_cn_indicator_vintages",
            clock=QueryClock.post_close(date(2026, 6, 12)),
        )["indicator_code"].to_list()
    )
    assert {"CN_PMI", "SHIBOR_ON", "LPR_1Y"}.issubset(jun12)
    assert "CN_CPI" not in jun12
    assert "CN_PPI" not in jun12
    assert "CN_M2" not in jun12

    jun15 = set(
        lake_query.query(
            "macro_cn_indicator_vintages", clock=QueryClock.pre_open(date(2026, 6, 15))
        )["indicator_code"].to_list()
    )
    assert {"CN_CPI", "CN_PPI"}.issubset(jun15)
    assert "CN_M2" not in jun15

    jun16 = set(
        lake_query.query(
            "macro_cn_indicator_vintages", clock=QueryClock.pre_open(date(2026, 6, 16))
        )["indicator_code"].to_list()
    )
    assert "CN_M2" in jun16


def _seven_new_tables_stub_handler(
    api_name: str,
    params: dict[str, Any],
) -> pl.DataFrame:
    if api_name == "fx_daily":
        fx_map = {
            "USDCNH.FXCM": pl.DataFrame(
                {
                    "ts_code": ["USDCNH.FXCM", "USDCNH.FXCM"],
                    "trade_date": ["20260417", "20260420"],
                    "bid_close": [7.20, 7.236],
                }
            ),
            "XAUUSD.FXCM": pl.DataFrame(
                {
                    "ts_code": ["XAUUSD.FXCM", "XAUUSD.FXCM"],
                    "trade_date": ["20260417", "20260420"],
                    "bid_close": [2400.0, 2424.0],
                }
            ),
        }
        return fx_map.get(str(params.get("ts_code")), pl.DataFrame())
    if api_name == "index_weight" and params.get("index_code") != "000300.SH":
        return pl.DataFrame()
    if api_name == "fina_indicator_vip":
        if params.get("period") != "20260331":
            return pl.DataFrame()
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20260420"],
                "end_date": ["20260331"],
                "update_flag": [0],
                "profit_dedt": [250.0],
                "q_roe": [1.8],
            }
        )
    if api_name == "fund_div" and params.get("ann_date") != "20260420":
        return pl.DataFrame()
    static_map: dict[str, pl.DataFrame] = {
        "income_vip": pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20260420"],
                "f_ann_date": ["20260420"],
                "end_date": ["20260331"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [1100.0],
                "operate_profit": [350.0],
                "n_income_attr_p": [260.0],
                "basic_eps": [0.6],
            }
        ),
        "balancesheet_vip": pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20260420"],
                "f_ann_date": ["20260420"],
                "end_date": ["20260331"],
                "report_type": [1],
                "update_flag": [0],
                "total_assets": [50000.0],
                "total_liab": [35000.0],
                "total_hldr_eqy_exc_min_int": [15000.0],
            }
        ),
        "cashflow_vip": pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20260420"],
                "f_ann_date": ["20260420"],
                "end_date": ["20260331"],
                "report_type": [1],
                "update_flag": [0],
                "n_cashflow_act": [300.0],
            }
        ),
        "top_inst": pl.DataFrame(
            {
                "ts_code": ["000001.SZ", "000001.SZ"],
                "trade_date": ["20260420", "20260420"],
                "side": ["0", "0"],
                "exalter": ["机构专用", "机构专用"],
                "reason": ["日涨幅偏离值达7%", "日涨幅偏离值达7%"],
                "buy": [10_000_000.0, 15_000_000.0],
                "sell": [None, None],
                "net_buy": [10_000_000.0, 15_000_000.0],
            }
        ),
        "cyq_perf": pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "trade_date": ["20260420"],
                "his_low": [8.5],
                "his_high": [14.2],
                "cost_5pct": [9.1],
                "cost_15pct": [9.8],
                "cost_50pct": [10.8],
                "cost_85pct": [11.9],
                "cost_95pct": [12.5],
                "weight_avg": [10.9],
                "winner_rate": [62.5],
            }
        ),
        "fund_div": pl.DataFrame(
            {
                "ts_code": ["510300.SH", "163406.SZ", "510300.SH"],
                "ann_date": ["20260420", "20260420", "20260420"],
                "ex_date": ["20260424", "20260424", None],
                "record_date": ["20260423", "20260423", None],
                "pay_date": ["20260427", "20260427", None],
                "div_cash": [0.052, 0.10, 0.052],
                "div_proc": ["实施", "实施", "预案"],
            }
        ),
        "index_weight": pl.DataFrame(
            {
                "index_code": ["000300.SH", "000300.SH"],
                "con_code": ["000001.SZ", "600519.SH"],
                "trade_date": ["20260420", "20260420"],
                "weight": [45.0, 55.0],
            }
        ),
    }
    return static_map.get(api_name, pl.DataFrame())


@pytest.mark.integration
@pytest.mark.pit
def test_all_26_lake_datasets_registered_and_financial_event_handlers_valid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All 26/26 golden lake datasets are registered; financial + event waves pass."""
    ref_store, cat_store = _seed_stores(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2014, 1, 15), True),
            (date(2014, 1, 16), True),
            (date(2014, 1, 17), True),
        ],
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    dq_gate = LakeDQGateService(catalog_store=cat_store)

    writer.write_partition(
        "fin_statement_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_002, 1_000_001, 1_000_002],
                "period_end_date": [
                    date(2025, 3, 31),
                    date(2025, 3, 31),
                    date(2025, 12, 31),
                    date(2025, 12, 31),
                ],
                "first_ann_date": [
                    date(2025, 4, 20),
                    date(2025, 4, 25),
                    date(2026, 3, 20),
                    date(2026, 3, 25),
                ],
                "ann_date": [
                    date(2025, 4, 20),
                    date(2025, 4, 25),
                    date(2026, 3, 20),
                    date(2026, 3, 25),
                ],
                "available_date": [
                    date(2025, 4, 21),
                    date(2025, 4, 28),
                    date(2026, 3, 23),
                    date(2026, 3, 26),
                ],
                "statement_type": ["income"] * 4,
                "report_type": [1, 1, 1, 1],
                "update_flag": [0, 0, 0, 0],
                "total_revenue": [1000.0, 2500.0, 4000.0, 10000.0],
                "operating_profit": [300.0, 1500.0, 1200.0, 6000.0],
                "net_profit_parent": [220.0, 1100.0, 900.0, 4500.0],
                "basic_eps": [0.5, 8.5, 2.0, 35.0],
                "total_assets": [None] * 4,
                "total_liabilities": [None] * 4,
                "parent_equity": [None] * 4,
                "operating_cash_flow": [None] * 4,
            }
        ),
        partition_key="2026",
    )

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient",
        lambda **_kw: _DispatchTushareClient(_seven_new_tables_stub_handler),
    )

    from ditto_data.sources.protocols import YahooChartClientPort
    from ditto_data.sources.registry import SourceRegistry

    class _EmptyYahooClient:
        def close(self) -> None:
            return None

        def fetch_daily_bars(self, *_args: Any, **_kwargs: Any) -> pl.DataFrame:
            return pl.DataFrame()

    yahoo_registry = SourceRegistry()
    yahoo_registry.register("yahoo", YahooChartClientPort, _EmptyYahooClient())

    handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
        source_settings=DataSourceSettings(tushare_token="tok", fred_api_key="fred"),
        source_registry=yahoo_registry,
        lake_reader=reader,
    )
    assert set(handlers.keys()) == set(LAKE_DATASET_SPECS.keys())
    assert len(handlers) == 39

    day = date(2026, 4, 20)
    fin_raw_batch = handlers["fin_statement_vintages"](day)
    fin_raw_dq = dq_gate.evaluate(
        "fin_statement_vintages", fin_raw_batch.frame, target_date=day
    )
    assert fin_raw_dq.status == "ready"
    writer.write_partition(
        "fin_statement_vintages",
        fin_raw_dq.frame,
        partition_key=fin_raw_batch.partition_key,
        merge_existing=True,
    )

    ttm_batch = handlers["fin_metric_vintages"](day)
    ttm_dq = dq_gate.evaluate("fin_metric_vintages", ttm_batch.frame, target_date=day)
    assert ttm_dq.status == "ready"
    q1_row = ttm_dq.frame.filter(
        (pl.col("instrument_id") == 1_000_001)
        & (pl.col("period_end_date") == date(2026, 3, 31))
    )
    assert q1_row.height == 1
    assert q1_row["revenue_q"][0] == pytest.approx(1100.0)
    assert q1_row["roe_q"][0] == pytest.approx(0.018)

    top_dq = dq_gate.evaluate(
        "eq_dragon_tiger_seat_daily",
        handlers["eq_dragon_tiger_seat_daily"](day).frame,
        target_date=day,
    )
    assert top_dq.status == "ready"
    assert top_dq.frame.height == 1
    assert top_dq.frame["buy_amount"][0] == pytest.approx(25_000_000.0)
    assert top_dq.frame["sell_amount"][0] is None

    cyq_dq = dq_gate.evaluate(
        "eq_chip_distribution_daily",
        handlers["eq_chip_distribution_daily"](day).frame,
        target_date=day,
    )
    assert cyq_dq.status == "ready"
    assert cyq_dq.frame["winner_rate"][0] == pytest.approx(0.625)

    div_dq = dq_gate.evaluate(
        "etf_dividend_events",
        handlers["etf_dividend_events"](day).frame,
        target_date=day,
    )
    assert div_dq.status == "ready"
    # local-214 D3: proposal row (ex_date=None) and implemented row are both preserved.
    assert div_dq.frame.height == 2
    imp_div = div_dq.frame.filter(pl.col("stage") == "实施")
    assert imp_div.height == 1
    assert (
        ref_store.get_tickers_by_ids(imp_div["instrument_id"].to_list())[
            int(imp_div["instrument_id"][0])
        ]
        == "510300.SH"
    )
    assert imp_div["cash_div_per_unit"][0] == pytest.approx(0.052)


@pytest.mark.integration
@pytest.mark.pit
def test_index_weights_and_macro_fx_commodity_handlers_enforce_units_and_pit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """index_weights and macro_fx_commodity normalize units and obey next PRE_OPEN."""
    ref_store, cat_store = _seed_stores(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2014, 1, 15), True),
            (date(2014, 1, 16), True),
            (date(2014, 1, 17), True),
        ],
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)
    dq_gate = LakeDQGateService(catalog_store=cat_store)

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient",
        lambda **_kw: _DispatchTushareClient(_seven_new_tables_stub_handler),
    )

    from ditto_data.sources.protocols import YahooChartClientPort
    from ditto_data.sources.registry import SourceRegistry

    class _EmptyYahooClient:
        def close(self) -> None:
            return None

        def fetch_daily_bars(self, *_args: Any, **_kwargs: Any) -> pl.DataFrame:
            return pl.DataFrame()

    yahoo_registry = SourceRegistry()
    yahoo_registry.register("yahoo", YahooChartClientPort, _EmptyYahooClient())

    handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
        source_settings=DataSourceSettings(tushare_token="tok", fred_api_key="fred"),
        source_registry=yahoo_registry,
        lake_reader=reader,
    )
    day = date(2026, 4, 20)

    wt_dq = dq_gate.evaluate(
        "idx_constituent_weight_monthly",
        handlers["idx_constituent_weight_monthly"](day).frame,
        target_date=day,
    )
    assert wt_dq.status == "ready"
    assert wt_dq.frame.height == 2
    ts_by_id = ref_store.get_tickers_by_ids(wt_dq.frame["instrument_id"].to_list())
    wt_by_code = {
        ts_by_id[int(iid)]: float(w)
        for iid, w in zip(
            wt_dq.frame["instrument_id"].to_list(),
            wt_dq.frame["weight"].to_list(),
            strict=True,
        )
    }
    assert wt_by_code["000001.SZ"] == pytest.approx(0.45)
    assert wt_by_code["600519.SH"] == pytest.approx(0.55)
    writer.write_partition(
        "idx_constituent_weight_monthly", wt_dq.frame, partition_key="2026"
    )
    assert lake_query.query(
        "idx_constituent_weight_monthly", clock=QueryClock.post_close(day)
    ).is_empty()
    assert (
        lake_query.query(
            "idx_constituent_weight_monthly",
            clock=QueryClock.pre_open(date(2026, 4, 21)),
        ).height
        == 2
    )

    wave4_morning = date(2026, 4, 21)
    fx_dq = dq_gate.evaluate(
        "fx_bar_daily",
        handlers["fx_bar_daily"](wave4_morning).frame,
        target_date=day,
    )
    assert fx_dq.status == "ready"
    fx_day = fx_dq.frame.filter(pl.col("trade_date") == day)
    assert fx_day.height == 1
    assert fx_day["change_rate"][0] == pytest.approx(0.005)
    writer.write_partition("fx_bar_daily", fx_dq.frame, partition_key="2026")
    assert (
        lake_query.query("fx_bar_daily", clock=QueryClock.post_close(day))
        .filter(pl.col("trade_date") == day)
        .is_empty()
    )
    assert (
        lake_query.query("fx_bar_daily", clock=QueryClock.pre_open(date(2026, 4, 21)))
        .filter(pl.col("trade_date") == day)
        .height
        == 1
    )

    comm_dq = dq_gate.evaluate(
        "commodity_spot_bar_daily",
        handlers["commodity_spot_bar_daily"](wave4_morning).frame,
        target_date=day,
    )
    assert comm_dq.status == "ready"
    comm_day = comm_dq.frame.filter(pl.col("trade_date") == day)
    assert comm_day.height == 1
    assert comm_day["change_rate"][0] == pytest.approx(0.01)
    writer.write_partition(
        "commodity_spot_bar_daily", comm_dq.frame, partition_key="2026"
    )
    assert (
        lake_query.query("commodity_spot_bar_daily", clock=QueryClock.post_close(day))
        .filter(pl.col("trade_date") == day)
        .is_empty()
    )
    assert (
        lake_query.query(
            "commodity_spot_bar_daily", clock=QueryClock.pre_open(date(2026, 4, 21))
        )
        .filter(pl.col("trade_date") == day)
        .height
        == 1
    )


@pytest.mark.integration
def test_fuyao_fallback_toggle_switches_equity_and_index_daily_live(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enabling FuyaoEmergencyFallbackGuard live routes equity & index to Fuyao."""
    from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard

    ref_store, cat_store = _seed_stores(tmp_path)
    fb_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    day = date(2026, 6, 5)
    tushare_calls: list[str] = []
    fuyao_calls: list[str] = []

    def _ts_handler(api_name: str, _params: dict[str, Any]) -> pl.DataFrame:
        tushare_calls.append(api_name)
        if api_name == "daily":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": ["20260605"],
                    "open": [10.0],
                    "high": [10.5],
                    "low": [9.9],
                    "close": [10.2],
                    "pre_close": [10.0],
                    "vol": [1000.0],
                    "amount": [10200.0],
                }
            )
        if api_name == "adj_factor":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": ["20260605"],
                    "adj_factor": [1.0],
                }
            )
        if api_name == "stk_limit":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": ["20260605"],
                    "up_limit": [11.0],
                    "down_limit": [9.0],
                }
            )
        return pl.DataFrame()

    class _StubFuyaoClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> _StubFuyaoClient:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    class _StubFuyaoSource:
        def __init__(self, *, client: Any) -> None:
            _ = client

        def fetch_stock_daily(self, *, trade_date: str) -> pl.DataFrame:
            fuyao_calls.append(f"stock:{trade_date}")
            return pl.DataFrame(
                {
                    "source_ticker": ["000001.SZ"],
                    "trade_date": [day],
                    "open": [10.0],
                    "high": [10.5],
                    "low": [9.9],
                    "close": [10.2],
                    "pre_close": [10.0],
                    "volume": [1000.0],
                    "amount": [10200.0],
                }
            )

        def fetch_index_daily_bars(
            self, thscodes: list[str], trade_date: str
        ) -> pl.DataFrame:
            _ = thscodes
            fuyao_calls.append(f"index:{trade_date}")
            return pl.DataFrame(
                {
                    "ticker": ["000300.SH"],
                    "trade_date": [day],
                    "open": [3800.0],
                    "high": [3820.0],
                    "low": [3790.0],
                    "close": [3810.0],
                    "volume": [5000.0],
                    "amount": [100000.0],
                }
            )

    from ditto_data.sources.protocols import FuyaoEmergencySourcePort
    from ditto_data.sources.registry import SourceRegistry

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient",
        lambda **_kw: _DispatchTushareClient(_ts_handler),
    )
    fuyao_registry = SourceRegistry()
    fuyao_registry.register(
        "fuyao",
        FuyaoEmergencySourcePort,
        cast(
            FuyaoEmergencySourcePort,
            _StubFuyaoSource(client=_StubFuyaoClient()),
        ),
    )

    handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
        source_settings=DataSourceSettings(tushare_token="tok", fuyao_api_key="fy"),
        source_registry=fuyao_registry,
        fallback_guard=fb_guard,
    )

    # Toggle OFF -> uses Tushare
    ts_batch = handlers["eq_bar_daily"](day)
    assert ts_batch.source == "tushare"
    assert ts_batch.degraded_reason is None
    assert "daily" in tushare_calls
    assert not fuyao_calls

    # Toggle ON live -> routes eq_bar_daily and idx_bar_daily to Fuyao without rebuild
    tushare_calls.clear()
    fb_guard.set_enabled(True, reason="tushare_outage")
    fy_eq = handlers["eq_bar_daily"](day)
    assert fy_eq.source == "fuyao_fallback"
    assert fy_eq.degraded_reason is not None
    assert "tushare_outage" in fy_eq.degraded_reason
    assert fy_eq.frame["volume"][0] == pytest.approx(100_000.0)
    assert fy_eq.frame["amount"][0] == pytest.approx(10_200_000.0)
    assert not tushare_calls

    fy_idx = handlers["idx_bar_daily"](day)
    assert fy_idx.source == "fuyao_fallback"
    assert fy_idx.frame["volume"][0] == pytest.approx(500_000.0)
    assert fuyao_calls == ["stock:2026-06-05", "index:2026-06-05"]

    # Toggle OFF again -> back to Tushare
    fb_guard.set_enabled(False, reason="recovered")
    ts_again = handlers["eq_bar_daily"](day)
    assert ts_again.source == "tushare"
    assert "daily" in tushare_calls


@pytest.mark.integration
def test_bisection_guard_splits_range_fetcher_hitting_page_cap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Range fetchers hitting DEFAULT_PROVIDER_PAGE_CAPS bisect without truncation."""
    from ditto_data.ingestion.fetchers.indices_futures import fetch_index_weights_range
    from ditto_data.ingestion.guards import DEFAULT_PROVIDER_PAGE_CAPS

    ref_store, _cat_store = _seed_stores(tmp_path)
    monkeypatch.setitem(DEFAULT_PROVIDER_PAGE_CAPS, "index_weight", 2)

    all_rows = [
        ("20260401", "000001.SZ", 1.0),
        ("20260402", "000001.SZ", 1.1),
        ("20260403", "000001.SZ", 1.2),
        ("20260404", "000001.SZ", 1.3),
    ]
    windows_queried: list[tuple[str, str]] = []

    def _capped_handler(api_name: str, params: dict[str, Any]) -> pl.DataFrame:
        if api_name != "index_weight":
            return pl.DataFrame()
        s = str(params["start_date"])
        e = str(params["end_date"])
        windows_queried.append((s, e))
        matched = [r for r in all_rows if s <= r[0] <= e][:2]
        if not matched:
            return pl.DataFrame()
        return pl.DataFrame(
            {
                "index_code": ["000300.SH"] * len(matched),
                "con_code": [r[1] for r in matched],
                "trade_date": [r[0] for r in matched],
                "weight": [r[2] for r in matched],
            }
        )

    out = fetch_index_weights_range(
        client=cast(TushareClient, _DispatchTushareClient(_capped_handler)),
        reference_store=ref_store,
        start_date=date(2026, 4, 1),
        end_date=date(2026, 4, 4),
        index_codes=("000300.SH",),
    )
    assert out.height == 4
    assert sorted(out["obs_date"].to_list()) == [
        date(2026, 4, 1),
        date(2026, 4, 2),
        date(2026, 4, 3),
        date(2026, 4, 4),
    ]
    assert len(windows_queried) > 1


@pytest.mark.integration
@pytest.mark.parametrize("parameter_day", ["20260530", "20260531", None])
def test_share_unlock_failure_is_optional_only_for_permission_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parameter_day: str | None
) -> None:
    ref, cat = _seed_stores(tmp_path)
    rendezvous = Barrier(2, timeout=5)
    days: list[str] = []

    def read_day(
        _client: TushareClient, api_name: str, fields: str, **params: str | int
    ) -> pl.DataFrame:
        assert api_name == "share_float"
        day = str(params["ann_date"])
        days.append(day)
        if day == "20260529":
            return pl.DataFrame()
        rendezvous.wait()
        validate_tushare_response(
            {
                "code": 50101,
                "msg": "参数错误"
                if day == parameter_day
                else "没有接口访问权限 https://example.invalid/data?key=fixture-only-value",
                "data": None,
            }
        )
        raise AssertionError("invalid gateway response accepted")

    monkeypatch.setattr(TushareClient, "query", read_day)
    handlers = build_lake_wave_handlers(
        reference_store=ref,
        catalog_store=cat,
        cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
        source_settings=DataSourceSettings(tushare_token="tok", fetch_lanes=2),
    )
    fetch = handlers["corp_share_unlock_events"]
    target = date(2026, 6, 5)
    if parameter_day is None:
        batch = fetch(target)
        assert batch.optional_skip
        assert batch.degraded_reason is not None
        assert "tushare_permission_denied" in batch.degraded_reason
        assert "fixture-only-value" not in batch.degraded_reason
    else:
        with pytest.raises(SourceFetchError) as error:
            fetch(target)
        assert error.value.details["failure_code"] == "SOURCE_PARAMETER_ERROR"
    assert sorted(days) == ["20260529", "20260530", "20260531"]


@pytest.mark.integration
def test_auxiliary_table_permission_denied_degrades_to_optional_skip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """403/points restriction on auxiliary tables returns optional_skip with reason."""
    from ditto_data.errors.network import SourceAuthenticationError, SourceFetchError

    ref_store, cat_store = _seed_stores(tmp_path)
    day = date(2026, 6, 5)

    def _perm_handler(api_name: str, _params: dict[str, Any]) -> pl.DataFrame:
        if api_name == "cyq_perf":
            err = SourceAuthenticationError(
                message="HTTP 403 积分不足无法访问 cyq_perf",
                source="tushare",
            )
            err.details["http_status"] = 403
            raise err
        if api_name == "top_inst":
            raise SourceFetchError(
                message="没有接口访问权限",
                source="tushare",
                details={"failure_code": "SOURCE_PERMISSION_DENIED"},
            )
        return pl.DataFrame()

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient",
        lambda **_kw: _DispatchTushareClient(_perm_handler),
    )

    handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
        source_settings=DataSourceSettings(tushare_token="tok"),
    )

    cyq_batch = handlers["eq_chip_distribution_daily"](day)
    assert cyq_batch.optional_skip is True
    assert cyq_batch.frame.is_empty()
    assert cyq_batch.degraded_reason is not None
    assert "tushare_permission_denied" in cyq_batch.degraded_reason

    top_batch = handlers["eq_dragon_tiger_seat_daily"](day)
    assert top_batch.optional_skip is True
    assert top_batch.frame.is_empty()
    assert top_batch.degraded_reason is not None
    assert "tushare_permission_denied" in top_batch.degraded_reason

    # Unconfigured FRED key yields explicit optional_skip instead of missing handler
    fred_batch = handlers["macro_us_indicator_vintages"](day)
    assert fred_batch.optional_skip is True
    assert fred_batch.degraded_reason == "fred_api_key_unconfigured"


@pytest.mark.integration
def test_incremental_ttm_preserves_historical_rows_and_handles_no_reader(
    tmp_path: Path,
) -> None:
    """Incremental TTM does not overwrite pre-window rows and works without reader."""
    from ditto_data.ingestion.fetchers.financials_incremental import (
        fetch_equity_financial_ttm_incremental,
    )

    ref_store, cat_store = _seed_stores(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2014, 1, 15), True),
            (date(2014, 1, 16), True),
            (date(2014, 1, 17), True),
        ],
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    client = cast(TushareClient, _DispatchTushareClient(_seven_new_tables_stub_handler))

    # 1. Without lake_reader, falls back to direct raw window fetch
    standalone = fetch_equity_financial_ttm_incremental(
        client=client,
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2026, 4, 20),
        lake_reader=None,
    )
    assert standalone.height == 1
    assert standalone["period_end_date"][0] == date(2026, 3, 31)

    # 2. With pre-window raw + persisted TTM on disk, incremental output only emits
    # rows announced in window (>= 2026-04-06) so historical fina_indicator stays safe!
    writer.write_partition(
        "fin_statement_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_001],
                "period_end_date": [date(2025, 12, 31), date(2026, 3, 31)],
                "first_ann_date": [date(2026, 3, 20), date(2026, 4, 20)],
                "ann_date": [date(2026, 3, 20), date(2026, 4, 20)],
                "available_date": [date(2026, 3, 23), date(2026, 4, 21)],
                "statement_type": ["income", "income"],
                "report_type": [1, 1],
                "update_flag": [0, 0],
                "total_revenue": [4000.0, 1100.0],
                "operating_profit": [1200.0, 350.0],
                "net_profit_parent": [900.0, 260.0],
                "basic_eps": [2.0, 0.6],
                "total_assets": [None, None],
                "total_liabilities": [None, None],
                "parent_equity": [None, None],
                "operating_cash_flow": [None, None],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "fin_metric_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1_000_001],
                "period_end_date": [date(2025, 12, 31)],
                "first_ann_date": [date(2026, 3, 20)],
                "ann_date": [date(2026, 3, 20)],
                "available_date": [date(2026, 3, 20)],
                "revenue_q": [4000.0],
                "net_profit_q": [900.0],
                "revenue_ttm": [4000.0],
                "net_profit_ttm": [900.0],
                "deducted_net_profit_ttm": [888.0],
                "roe_q": [0.12],
                "fcff_ttm": [None],
            }
        ),
        partition_key="all",
    )
    inc = fetch_equity_financial_ttm_incremental(
        client=client,
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2026, 4, 20),
        lake_reader=reader,
    )
    assert inc["first_ann_date"].to_list() == [date(2026, 4, 20)]
    writer.write_partition(
        "fin_metric_vintages", inc, partition_key="all", merge_existing=True
    )
    merged = reader.read_partition("fin_metric_vintages", "all")
    old_row = merged.filter(pl.col("period_end_date") == date(2025, 12, 31))
    assert old_row["deducted_net_profit_ttm"][0] == pytest.approx(888.0)


@pytest.mark.integration
def test_extended_fetchers_empty_malformed_and_permission_classifier_edges(
    tmp_path: Path,
) -> None:
    """Empty stores, empty/malformed responses, and permission classifier edges."""
    from ditto_data.ingestion.fetchers.cn_macro import fetch_cn_macro_series_range
    from ditto_data.ingestion.fetchers.equities import (
        fetch_equity_cyq_perf_dates,
        fetch_equity_daily_fuyao,
    )
    from ditto_data.ingestion.fetchers.equities_smart import (
        fetch_smart_top_list_inst_dates,
    )
    from ditto_data.ingestion.fetchers.etfs import fetch_etf_dividend_range
    from ditto_data.ingestion.fetchers.financials_incremental import (
        fetch_equity_financial_raw_window,
        fetch_equity_financial_ttm_incremental,
    )
    from ditto_data.ingestion.fetchers.indices_futures import (
        fetch_index_daily_fuyao,
        fetch_index_weights_range,
    )
    from ditto_data.ingestion.fetchers.macro_fx import (
        fetch_commodity_spot_bar_daily_range,
        fetch_fx_bar_daily_range,
    )
    from ditto_data.sources.fuyao.source import FuyaoSource
    from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error

    empty_ref = ReferenceStore(tmp_path / "empty_state")
    ref_store, _cat_store = _seed_stores(tmp_path / "pop_state")
    day = date(2026, 4, 20)
    empty_client = cast(
        TushareClient, _DispatchTushareClient(lambda _a, _p: pl.DataFrame())
    )
    unk_client = cast(
        TushareClient,
        _DispatchTushareClient(
            lambda api, _p: (
                pl.DataFrame(
                    {
                        "ts_code": ["999999.SZ"],
                        "con_code": ["999999.SZ"],
                        "trade_date": ["20260420"],
                        "ann_date": ["20260420"],
                        "f_ann_date": ["20260420"],
                        "end_date": ["20260331"],
                        "ex_date": ["20260424"],
                        "record_date": ["20260423"],
                        "pay_date": ["20260427"],
                        "report_type": [1],
                        "update_flag": [0],
                    }
                )
                if api
                in {
                    "income_vip",
                    "top_inst",
                    "cyq_perf",
                    "fund_div",
                    "index_weight",
                }
                else pl.DataFrame()
            )
        ),
    )

    # Empty store + empty API + unmatched ts_code branches
    assert fetch_equity_financial_raw_window(
        client=empty_client, reference_store=empty_ref, start_date=day, end_date=day
    ).is_empty()
    assert fetch_equity_financial_raw_window(
        client=empty_client, reference_store=ref_store, start_date=day, end_date=day
    ).is_empty()
    assert fetch_equity_financial_raw_window(
        client=unk_client, reference_store=ref_store, start_date=day, end_date=day
    ).is_empty()
    assert fetch_equity_financial_ttm_incremental(
        client=empty_client, reference_store=empty_ref, target_date=day
    ).is_empty()
    assert fetch_equity_financial_ttm_incremental(
        client=empty_client, reference_store=ref_store, target_date=day
    ).is_empty()
    assert fetch_smart_top_list_inst_dates(
        client=empty_client, reference_store=empty_ref, trade_dates=(day,)
    ).is_empty()
    assert fetch_smart_top_list_inst_dates(
        client=empty_client, reference_store=ref_store, trade_dates=(day,)
    ).is_empty()
    assert fetch_smart_top_list_inst_dates(
        client=unk_client, reference_store=ref_store, trade_dates=(day,)
    ).is_empty()
    assert fetch_equity_cyq_perf_dates(
        client=empty_client, reference_store=empty_ref, trade_dates=(day,)
    ).is_empty()
    assert fetch_equity_cyq_perf_dates(
        client=empty_client, reference_store=ref_store, trade_dates=(day,)
    ).is_empty()
    assert fetch_equity_cyq_perf_dates(
        client=unk_client, reference_store=ref_store, trade_dates=(day,)
    ).is_empty()
    assert fetch_etf_dividend_range(
        client=empty_client, reference_store=empty_ref, start_date=day, end_date=day
    ).is_empty()
    assert fetch_etf_dividend_range(
        client=empty_client, reference_store=ref_store, start_date=day, end_date=day
    ).is_empty()
    assert fetch_etf_dividend_range(
        client=unk_client, reference_store=ref_store, start_date=day, end_date=day
    ).is_empty()
    assert fetch_index_weights_range(
        client=empty_client, reference_store=empty_ref, start_date=day, end_date=day
    ).is_empty()
    assert fetch_index_weights_range(
        client=empty_client, reference_store=ref_store, start_date=day, end_date=day
    ).is_empty()
    assert fetch_index_weights_range(
        client=unk_client, reference_store=ref_store, start_date=day, end_date=day
    ).is_empty()
    assert fetch_fx_bar_daily_range(
        client=empty_client, reference_store=ref_store, start_date=day, end_date=day
    ).is_empty()
    assert fetch_commodity_spot_bar_daily_range(
        client=empty_client, reference_store=ref_store, start_date=day, end_date=day
    ).is_empty()

    # Malformed CN macro rows (bad month, out-of-range month, non-numeric, missing col)
    bad_macro = cast(
        TushareClient,
        _DispatchTushareClient(
            lambda api, _p: (
                pl.DataFrame(
                    {
                        "month": [None, "2026", "202613", "202605"],
                        "nt_yoy": ["1.0", "1.0", "1.0", "bad"],
                    }
                )
                if api == "cn_cpi"
                else pl.DataFrame({"date": ["20260420"], "other": [1.0]})
                if api == "shibor"
                else pl.DataFrame({"date": ["bad"], "1y": [None]})
                if api == "shibor_lpr"
                else pl.DataFrame()
            )
        ),
    )
    assert fetch_cn_macro_series_range(
        client=bad_macro, start_date=day, end_date=day
    ).is_empty()

    # Empty & unmatched Fuyao source responses
    class _EmptyFuyao:
        def __init__(self, frame: pl.DataFrame) -> None:
            self._frame = frame

        def fetch_stock_daily(self, *, trade_date: str) -> pl.DataFrame:
            _ = trade_date
            return self._frame

        def fetch_index_daily_bars(
            self, thscodes: list[str], trade_date: str
        ) -> pl.DataFrame:
            _ = (thscodes, trade_date)
            return pl.DataFrame()

    assert fetch_equity_daily_fuyao(
        fuyao_source=cast(FuyaoSource, _EmptyFuyao(pl.DataFrame())),
        reference_store=empty_ref,
        target_date=day,
    ).is_empty()
    assert fetch_equity_daily_fuyao(
        fuyao_source=cast(FuyaoSource, _EmptyFuyao(pl.DataFrame())),
        reference_store=ref_store,
        target_date=day,
    ).is_empty()
    assert fetch_equity_daily_fuyao(
        fuyao_source=cast(
            FuyaoSource,
            _EmptyFuyao(pl.DataFrame({"ts_code": ["999999.SZ"], "trade_date": [day]})),
        ),
        reference_store=ref_store,
        target_date=day,
    ).is_empty()
    assert fetch_index_daily_fuyao(
        fuyao_source=cast(FuyaoSource, _EmptyFuyao(pl.DataFrame())),
        target_date=day,
    ).is_empty()

    # Permission classifier covers status_code/http_status/code/text variants
    assert is_permission_denied_error(
        DataSourceError("forbidden", source="tushare", details={"http_status": 403})
    )
    assert not is_permission_denied_error(RuntimeError("connection reset by peer"))


@pytest.mark.integration
@pytest.mark.pit
def test_financial_raw_cross_wave_null_erasure_coalesces_and_logs_anomaly(
    tmp_path: Path,
) -> None:
    """Correctness #4: partial-NULL revision preserves prior non-null fields."""
    from ditto_data.ingestion.fetchers.financials_incremental import (
        fetch_equity_financial_raw_window,
    )

    ref_store, cat_store = _seed_stores(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2014, 1, 15), True),
            (date(2014, 1, 16), True),
            (date(2014, 1, 17), True),
        ],
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)

    writer.write_partition(
        "fin_statement_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1_000_001],
                "period_end_date": [date(2026, 3, 31)],
                "first_ann_date": [date(2026, 4, 20)],
                "ann_date": [date(2026, 4, 20)],
                "available_date": [date(2026, 4, 21)],
                "statement_type": ["income"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [1100.0],
                "operating_profit": [350.0],
                "net_profit_parent": [260.0],
                "basic_eps": [0.6],
                "total_assets": [None],
                "total_liabilities": [None],
                "parent_equity": [None],
                "operating_cash_flow": [None],
            }
        ),
        partition_key="2026",
    )

    def _partial_null_handler(api_name: str, _params: dict[str, Any]) -> pl.DataFrame:
        if api_name != "income_vip":
            return pl.DataFrame()
        return pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20260420"],
                "f_ann_date": ["20260420"],
                "end_date": ["20260331"],
                "report_type": [1],
                "update_flag": [1],
                "total_revenue": [1150.0],
                "operate_profit": [None],
                "n_income_attr_p": [None],
                "basic_eps": [0.62],
            }
        )

    out = fetch_equity_financial_raw_window(
        client=cast(TushareClient, _DispatchTushareClient(_partial_null_handler)),
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2026, 4, 7),
        end_date=date(2026, 4, 21),
        lake_reader=reader,
    )
    assert out.height == 1
    assert out["total_revenue"][0] == pytest.approx(1150.0)
    assert out["operating_profit"][0] == pytest.approx(350.0)
    assert out["net_profit_parent"][0] == pytest.approx(260.0)
    anomalies = cat_store.list_dq_anomalies(dataset_key="fin_statement_vintages")
    assert any(a.rule_code == "FINANCIAL_NULL_ERASE_BACKFILLED" for a in anomalies)


@pytest.mark.integration
@pytest.mark.pit
def test_incremental_ttm_queries_fina_indicator_by_period_and_fails_closed(
    tmp_path: Path,
) -> None:
    """Correctness #5 & Spec (c).1: trailing periods compute TTM and fail closed."""
    from ditto_data.ingestion.fetchers.financials_incremental import (
        fetch_equity_financial_ttm_incremental,
    )

    ref_store, cat_store = _seed_stores(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2014, 1, 15), True),
            (date(2014, 1, 16), True),
            (date(2014, 1, 17), True),
        ],
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)

    writer.write_partition(
        "fin_statement_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_001, 1_000_001],
                "period_end_date": [
                    date(2025, 3, 31),
                    date(2025, 12, 31),
                    date(2026, 3, 31),
                ],
                "first_ann_date": [
                    date(2025, 4, 20),
                    date(2026, 3, 20),
                    date(2026, 4, 20),
                ],
                "ann_date": [date(2025, 4, 20), date(2026, 3, 20), date(2026, 4, 20)],
                "available_date": [
                    date(2025, 4, 21),
                    date(2026, 3, 23),
                    date(2026, 4, 21),
                ],
                "statement_type": ["income", "income", "income"],
                "report_type": [1, 1, 1],
                "update_flag": [0, 0, 0],
                "total_revenue": [1000.0, 4200.0, 1100.0],
                "operating_profit": [300.0, 1250.0, 350.0],
                "net_profit_parent": [220.0, 920.0, 260.0],
                "basic_eps": [0.5, 2.0, 0.6],
                "total_assets": [None, None, None],
                "total_liabilities": [None, None, None],
                "parent_equity": [None, None, None],
                "operating_cash_flow": [None, None, None],
            }
        ),
        partition_key="2026",
    )

    queried_periods: list[str] = []
    fina_by_period = {
        "20250331": pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20250420"],
                "end_date": ["20250331"],
                "update_flag": [0],
                "profit_dedt": [200.0],
                "fcff": [100.0],
                "q_roe": [1.5],
            }
        ),
        "20251231": pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20260320"],
                "end_date": ["20251231"],
                "update_flag": [0],
                "profit_dedt": [850.0],
                "fcff": [450.0],
                "q_roe": [2.0],
            }
        ),
        "20260331": pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20260420"],
                "end_date": ["20260331"],
                "update_flag": [0],
                "profit_dedt": [250.0],
                "fcff": [120.0],
                "q_roe": [1.8],
            }
        ),
    }

    def _period_handler(api_name: str, params: dict[str, Any]) -> pl.DataFrame:
        if api_name != "fina_indicator_vip":
            return pl.DataFrame()
        assert "period" in params
        assert "start_date" not in params
        period = str(params["period"])
        queried_periods.append(period)
        return fina_by_period.get(period, pl.DataFrame())

    rebuilt = fetch_equity_financial_ttm_incremental(
        client=cast(TushareClient, _DispatchTushareClient(_period_handler)),
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2026, 4, 20),
        lake_reader=reader,
    )
    assert "20260331" in queried_periods
    assert "20251231" in queried_periods
    assert "20250331" in queried_periods
    q1_row = rebuilt.filter(pl.col("period_end_date") == date(2026, 3, 31))
    assert q1_row.height == 1
    assert q1_row["deducted_net_profit_ttm"][0] == pytest.approx(900.0)
    assert q1_row["fcff_ttm"][0] == pytest.approx(470.0)

    def _failing_handler(api_name: str, _params: dict[str, Any]) -> pl.DataFrame:
        if api_name == "fina_indicator_vip":
            raise RuntimeError("fina_indicator_vip timeout")
        return pl.DataFrame()

    with pytest.raises(RuntimeError, match="fina_indicator_vip timeout"):
        fetch_equity_financial_ttm_incremental(
            client=cast(TushareClient, _DispatchTushareClient(_failing_handler)),
            reference_store=ref_store,
            catalog_store=cat_store,
            target_date=date(2026, 4, 25),
            lake_reader=reader,
        )


@pytest.mark.integration
@pytest.mark.pit
def test_etf_dividend_catches_weekend_and_imp_anndate_without_pit_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Correctness #8: weekend announcements, imp_anndate finalization, and PIT lag."""
    ref_store, cat_store = _seed_stores(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2014, 1, 15), True),
            (date(2014, 1, 16), True),
            (date(2014, 1, 17), True),
        ],
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )

    def _fund_div_handler(api_name: str, params: dict[str, Any]) -> pl.DataFrame:
        if api_name != "fund_div":
            return pl.DataFrame()
        ann = str(params.get("ann_date", ""))
        if ann == "20260418":
            return pl.DataFrame(
                {
                    "ts_code": ["510300.SH"],
                    "ann_date": ["20260418"],
                    "imp_anndate": ["20260418"],
                    "ex_date": ["20260424"],
                    "record_date": ["20260423"],
                    "pay_date": ["20260427"],
                    "div_cash": [0.04],
                    "div_proc": ["实施"],
                }
            )
        if ann == "20260415":
            return pl.DataFrame(
                {
                    "ts_code": ["510300.SH"],
                    "ann_date": ["20260415"],
                    "imp_anndate": ["20260417"],
                    "ex_date": ["20260422"],
                    "record_date": ["20260421"],
                    "pay_date": ["20260425"],
                    "div_cash": [0.055],
                    "div_proc": ["实施"],
                }
            )
        if ann == "20140115":
            return pl.DataFrame(
                {
                    "ts_code": ["510300.SH"],
                    "ann_date": ["20140115"],
                    "imp_anndate": ["20140116"],
                    "ex_date": ["20140121"],
                    "record_date": ["20140120"],
                    "pay_date": ["20140124"],
                    "div_cash": [0.06],
                    "div_proc": ["实施"],
                }
            )
        return pl.DataFrame()

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient",
        lambda **_kw: _DispatchTushareClient(_fund_div_handler),
    )
    handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
        source_settings=DataSourceSettings(tushare_token="tok"),
    )

    mon_batch = handlers["etf_dividend_events"](date(2026, 4, 20))
    assert mon_batch.frame.height == 2
    assert set(mon_batch.frame["ann_date"].to_list()) == {
        date(2026, 4, 17),
        date(2026, 4, 18),
    }

    pre_batch = handlers["etf_dividend_events"](date(2014, 1, 15))
    assert pre_batch.frame.is_empty()

    imp_batch = handlers["etf_dividend_events"](date(2014, 1, 16))
    assert imp_batch.frame.height == 1
    assert imp_batch.frame["ann_date"][0] == date(2014, 1, 16)
    writer.write_partition("etf_dividend_events", imp_batch.frame, partition_key="all")
    assert lake_query.query(
        "etf_dividend_events", clock=QueryClock.post_close(date(2014, 1, 16))
    ).is_empty()
    visible = lake_query.query(
        "etf_dividend_events", clock=QueryClock.pre_open(date(2014, 1, 17))
    )
    assert visible.height == 1


@pytest.mark.integration
def test_fuyao_only_handlers_fail_closed_while_guard_is_standby(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Correctness #9 & Spec (c).2: Fuyao-only handlers enforce fallback_guard state."""
    from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard

    ref_store, cat_store = _seed_stores(tmp_path)
    fb_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    day = date(2026, 6, 5)
    fuyao_called = False

    class _StubFuyaoClient:
        def __init__(self, **_kw: Any) -> None:
            nonlocal fuyao_called
            fuyao_called = True

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    class _StubFuyaoSource:
        def __init__(self, *, client: Any) -> None:
            _ = client

        def fetch_stock_daily(self, *, trade_date: str) -> pl.DataFrame:
            _ = trade_date
            return pl.DataFrame(
                {
                    "source_ticker": ["000001.SZ"],
                    "trade_date": [day],
                    "open": [10.0],
                    "high": [10.3],
                    "low": [9.9],
                    "close": [10.2],
                    "pre_close": [10.0],
                    "volume": [1000.0],
                    "amount": [10200.0],
                }
            )

        def fetch_index_daily_bars(
            self, thscodes: list[str], trade_date: str
        ) -> pl.DataFrame:
            _ = (thscodes, trade_date)
            return pl.DataFrame(
                {
                    "ticker": ["000300.SH"],
                    "trade_date": [day],
                    "open": [3800.0],
                    "high": [3820.0],
                    "low": [3790.0],
                    "close": [3810.0],
                    "volume": [5000.0],
                    "amount": [100000.0],
                }
            )

    from ditto_data.sources.protocols import FuyaoEmergencySourcePort
    from ditto_data.sources.registry import SourceRegistry

    fuyao_registry = SourceRegistry()
    fuyao_registry.register_factory(
        "fuyao",
        FuyaoEmergencySourcePort,
        lambda: cast(
            FuyaoEmergencySourcePort,
            _StubFuyaoSource(client=_StubFuyaoClient()),
        ),
    )

    handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
        source_settings=DataSourceSettings(tushare_token="", fuyao_api_key="fy-key"),
        source_registry=fuyao_registry,
        fallback_guard=fb_guard,
    )

    with pytest.raises(DataSourceError, match="standby"):
        handlers["eq_bar_daily"](day)
    with pytest.raises(DataSourceError, match="standby"):
        handlers["idx_bar_daily"](day)
    assert fuyao_called is False

    fb_guard.set_enabled(True, reason="primary_down")
    eq_batch = handlers["eq_bar_daily"](day)
    idx_batch = handlers["idx_bar_daily"](day)
    assert fuyao_called is True
    assert eq_batch.source == "fuyao_fallback"
    assert idx_batch.source == "fuyao_fallback"


@pytest.mark.integration
def test_wave4_rereads_a_previous_session_whose_margin_was_published_late(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """margin_detail can publish after 08:45: one empty answer is not final."""
    ref_store, cat_store = _seed_stores(tmp_path)
    asked: list[str] = []

    def _handler(api_name: str, params: dict[str, Any]) -> pl.DataFrame:
        if api_name == "pledge_stat":
            return pl.DataFrame()
        day = str(params["trade_date"])
        asked.append(day)
        if day == "20260108" and asked.count(day) == 1:
            # Thursday's detail is still unpublished when Friday's wave asks.
            return pl.DataFrame()
        return pl.DataFrame(
            {"ts_code": ["000001.SZ"], "trade_date": [day], "rzye": [1.0]}
        )

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient",
        lambda **_kw: _DispatchTushareClient(_handler),
    )
    handler = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
        source_settings=DataSourceSettings(tushare_token="tok"),
    )["eq_margin_daily"]

    def margin_days(day: date) -> set[date]:
        return set(handler(day).frame["trade_date"].to_list())

    # Friday asks for Tuesday to Thursday; Thursday answers empty.
    assert margin_days(date(2026, 1, 9)) == {date(2026, 1, 6), date(2026, 1, 7)}
    # Monday asks for Thursday again, and the late answer lands.
    assert date(2026, 1, 8) in margin_days(date(2026, 1, 12))


@pytest.mark.integration
@pytest.mark.parametrize(
    ("dataset", "forecast", "code", "message", "expected"),
    [
        (dataset, forecast, code, message, expected)
        for dataset, forecast in [
            ("eq_chip_distribution_daily", False),
            ("fin_earnings_events", False),
            ("fin_earnings_events", True),
        ]
        for code, message, expected in [
            (403, "参数错误", "failed"),
            (50101, "参数错误", "failed"),
            (403, "接口权限不足", "skipped"),
            (50101, "接口权限不足", "skipped"),
            (403, "未知拒绝", "failed"),
            (50101, "未知拒绝", "failed"),
            (403, "Forbidden: invalid token", "failed"),
            (50101, "Forbidden: invalid token", "failed"),
            (2002, "您的token不对", "failed"),
            (2002, "没有权限", "skipped"),
            (2002, "Forbidden: 参数错误", "failed"),
            (403, "Forbidden: token is invalid", "failed"),
            (50101, "Forbidden: token has expired", "failed"),
            (403, "Forbidden", "failed"),
        ]
    ]
    + [
        ("fin_earnings_events", forecast, 0, "", "success")
        for forecast in (False, True)
    ],
)
def test_gateway_wave_blocks_only_dependent_signals_and_preserves_gap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    message: str,
    expected: str,
    dataset: str,
    forecast: bool,
) -> None:
    ref, cat = _seed_stores(tmp_path)
    target = date(2026, 6, 5)
    endpoint = (
        "cyq_perf" if dataset == "eq_chip_distribution_daily" else "disclosure_date"
    )
    calls: list[str] = []

    def reply(api_name: str, _params: dict[str, Any]) -> pl.DataFrame:
        calls.append(api_name)
        if api_name == "forecast_vip" and forecast:
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20260605"],
                    "end_date": ["20260331"],
                    "type": ["预增"],
                    "p_change_min": [20.0],
                    "p_change_max": [30.0],
                    "net_profit_min": [100.0],
                    "net_profit_max": [120.0],
                    "last_parent_net": [80.0],
                    "first_ann_date": ["20260605"],
                    "summary": ["预告"],
                    "update_flag": [0],
                }
            )
        if api_name != endpoint or code == 0:
            return pl.DataFrame()
        validate_tushare_response(
            {
                "code": code,
                "msg": message + " https://example.invalid/data?key=fixture-only-value",
                "data": None,
            }
        )
        raise AssertionError("invalid envelope accepted")

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient",
        lambda **_kw: _DispatchTushareClient(reply),
    )
    handlers = build_lake_wave_handlers(
        reference_store=ref,
        catalog_store=cat,
        cn_bond_provider=cast(CnBondYieldProvider, _StubCnBondProvider()),
        source_settings=DataSourceSettings(tushare_token="tok"),
    )

    def fetch_day(day: date) -> WaveTaskPayload:
        batch = handlers[dataset](day)
        return WaveTaskPayload(
            frame=batch.frame,
            partition_key=batch.partition_key,
            source=batch.source,
            degraded_reason=batch.degraded_reason,
            optional_skip=batch.optional_skip,
        )

    root = tmp_path / "lake"
    wave = DataLakeWaveScheduler(
        reference_store=ref,
        catalog_store=cat,
        lake_reader=LakePartitionReader(root),
        lake_writer=LakePartitionWriter(
            lake_root=root, catalog_store=cat, reference_store=ref
        ),
        task_handlers={dataset: fetch_day},
    ).run_wave("wave2", target_date=target, only_datasets=(dataset,))
    (outcome,) = wave.outcomes
    assert outcome.status == expected
    assert outcome.rows_written == int(expected == "success" and forecast)
    if code != 0:
        assert calls.count(endpoint) == 1
    else:
        assert endpoint in calls
    cat = LakeCatalogStore(tmp_path / "state")
    (saved,) = cat.list_ingestion_runs(dataset_key=dataset, limit=5)
    assert saved.status == expected
    assert "fixture-only-value" not in (saved.error_message or "")
    assert "fixture-only-value" not in (outcome.error_message or "")
    assert all(
        "fixture-only-value" not in row.reason
        for row in cat.list_dq_anomalies(dataset_key=dataset)
    )
    wm = cat.get_watermark(dataset)
    assert wm is not None
    assert wm.optional_skip is (expected == "skipped")
    if expected != "success":
        assert wm.latest_business_date is None
    badges = [a.rule_code for a in cat.list_dq_anomalies(dataset_key=dataset)]
    assert ("OPTIONAL_SKIP_DEGRADED" in badges) is (expected == "skipped")
    for required in (frozenset(), frozenset({dataset})):
        decision = evaluate_cross_wave_signal_gate(
            target_date=target,
            catalog_store=cat,
            registered_datasets=frozenset({dataset}),
            current_wave_statuses={},
            active_strategy_datasets=required,
        )
        blocked = required if expected != "success" else frozenset()
        assert decision.can_trigger is (not blocked)
        assert frozenset(decision.blocked_tier1_datasets) == blocked


@pytest.mark.parametrize(
    ("code", "failure"),
    [
        (2002, "SOURCE_PERMISSION_DENIED"),
        (403, "SOURCE_PERMISSION_DENIED"),
        (50101, "SOURCE_PERMISSION_DENIED"),
        (None, "NETWORK_ERROR"),
        (None, "SOURCE_TIMEOUT"),
        (None, "FETCH_ERROR"),
        (None, "disconnect"),
    ],
)
@pytest.mark.parametrize("window", ["annual", "recent"])
def test_required_statement_cannot_publish_without_its_balance_sheet(
    tmp_path: Path, code: int | None, failure: str, window: str
) -> None:
    ref, cat = _seed_stores(tmp_path)

    def reply(api_name: str, params: dict[str, Any]) -> pl.DataFrame:
        if api_name == "balancesheet_vip":
            if failure == "disconnect":
                raise ConnectionError("server disconnected")
            if code is None:
                raise SourceFetchError(
                    "unavailable", source="tushare", details={"failure_code": failure}
                )
            validate_tushare_response({"code": code, "msg": "没有接口访问权限"})
        if api_name == "income_vip":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "f_ann_date": ["20260430"],
                    "ann_date": ["20260430"],
                    "end_date": [params["period"]],
                    "report_type": ["1"],
                    "total_revenue": [120.0],
                    "n_income_attr_p": [25.0],
                }
            )
        return pl.DataFrame()

    client = _DispatchTushareClient(reply)

    def fetch() -> None:
        if window == "annual":
            fetch_equity_financial_raw_year(
                client=cast(TushareClient, client),
                reference_store=ref,
                catalog_store=cat,
                year=2026,
                report_types=("1",),
            )
        else:
            fetch_equity_financial_raw_recent_periods(
                client=cast(TushareClient, client),
                reference_store=ref,
                catalog_store=cat,
                target_date=date(2026, 6, 5),
                report_types=("1",),
            )

    with pytest.raises(
        ConnectionError if failure == "disconnect" else DataSourceError
    ) as error:
        fetch()
    if isinstance(error.value, DataSourceError):
        assert error.value.details["failure_code"] == failure
    assert [call[0] for call in client.calls] == ["income_vip", "balancesheet_vip"]
