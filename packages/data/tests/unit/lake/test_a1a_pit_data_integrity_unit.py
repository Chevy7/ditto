"""PIT future-sentinel and data-integrity regressions for Stage A1 Batch A1A."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers.corporate_events import (
    fetch_corp_equity_pledge_weekly_dates,
)
from ditto_data.ingestion.fetchers.equities_pit import (
    _attach_pit_names,
    _price_limit_rule_expr,
)
from ditto_data.ingestion.fetchers.equities_smart import fetch_eq_margin_daily_dates
from ditto_data.ingestion.fetchers.etfs import (
    fetch_etf_bar_daily_dates,
    fetch_etf_nav_daily_dates,
)
from ditto_data.ingestion.fetchers.indices_futures import fetch_ref_industry_member
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.financial_ttm import (
    build_financial_ttm,
    deduplicate_financial_disclosures,
)
from ditto_data.lake.intervals import OPEN_ENDED_SENTINEL
from ditto_data.lake.layout import LAKE_DATASET_SPECS, get_lake_dataset_spec
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_runtime import (
    _build_bootstrap_dispatch,
    _concat_or_empty,
    _fetch_bootstrap_instruments,
)
from ditto_data.sources.bond.cn_bond_yield import (
    CnBondYieldFetchResult,
    CnBondYieldProvider,
)
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.lake_alignment import EvaluationSpine
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _seed_cal(store: ReferenceStore, start: date, end: date) -> None:
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


class _StubBondProvider:
    def fetch(self, *, start_date: date, end_date: date) -> CnBondYieldFetchResult:
        _ = start_date
        return CnBondYieldFetchResult(
            frame=pl.DataFrame(
                {
                    "indicator_code": ["CN_BOND_YIELD_10Y"],
                    "obs_date": [end_date],
                    "period_end": [end_date],
                    "available_date": [end_date],
                    "value": [2.30],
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


@pytest.mark.unit
@pytest.mark.pit
def test_financial_restatement_later_ann_date_does_not_leak_into_prior_pit(
    tmp_path: Path,
) -> None:
    """Restated filing (ann_date > f_ann_date) stays invisible before ann_date."""
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_cal(store, date(2024, 1, 1), date(2025, 12, 31))

    raw = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "period_end_date": [date(2023, 12, 31), date(2023, 12, 31)],
            "available_date": [date(2024, 4, 23), date(2025, 4, 11)],
            "first_ann_date": [date(2024, 4, 22), date(2024, 4, 22)],
            "ann_date": [date(2024, 4, 22), date(2025, 4, 10)],
            "statement_type": ["income", "income"],
            "report_type": [1, 1],
            "update_flag": [0, 1],
            "total_revenue": [1000.0, 9999.0],
            "operating_profit": [200.0, 1999.0],
            "net_profit_parent": [100.0, 999.0],
            "basic_eps": [1.0, 9.99],
            "total_assets": [None, None],
            "total_liabilities": [None, None],
            "parent_equity": [None, None],
            "operating_cash_flow": [None, None],
        }
    )

    dedup = deduplicate_financial_disclosures(raw, catalog_store=cat_store)
    assert dedup.frame.height == 2

    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    writer.write_partition("fin_statement_vintages", dedup.frame, partition_key="2024")
    reader = LakePartitionReader(tmp_path / "lake")
    lake = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=store,
    )

    vis_2024 = lake.query(
        "fin_statement_vintages", clock=QueryClock.post_close(date(2024, 6, 3))
    )
    assert vis_2024.height == 1
    assert vis_2024["total_revenue"][0] == pytest.approx(1000.0)

    vis_2025 = lake.query(
        "fin_statement_vintages", clock=QueryClock.post_close(date(2025, 4, 15))
    )
    assert vis_2025.height == 2
    assert sorted(vis_2025["total_revenue"].to_list()) == pytest.approx(
        [1000.0, 9999.0]
    )

    ttm = build_financial_ttm(raw, reference_store=store, catalog_store=cat_store).frame
    rev_2024 = ttm.filter(pl.col("available_date") <= date(2024, 6, 3))[
        "revenue_ttm"
    ].to_list()
    assert rev_2024 == pytest.approx([1000.0])


@pytest.mark.unit
def test_lake_query_service_fails_closed_on_unknown_visibility_rule(
    tmp_path: Path,
) -> None:
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    reader = LakePartitionReader(tmp_path / "lake")
    lake = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=store,
    )
    bad_spec = replace(
        get_lake_dataset_spec("eq_bar_daily"), visibility_rule="unknown_rule"
    )
    with pytest.raises(ValueError, match="Unsupported lake visibility_rule"):
        lake._apply_visibility_rule(
            bad_spec,
            pl.DataFrame({"trade_date": [date(2025, 1, 2)]}),
            QueryClock.post_close(date(2025, 1, 2)),
        )


@pytest.mark.unit
def test_price_limit_rules_historical_chinext_star_bse_and_st() -> None:
    df = pl.DataFrame(
        {
            "ts_code": [
                "830799.BJ",
                "688001.SH",
                "300001.SZ",
                "300001.SZ",
                "300002.SZ",
                "600001.SH",
                "600002.SH",
            ],
            "trade_date": [
                date(2024, 1, 2),
                date(2024, 1, 2),
                date(2020, 8, 21),
                date(2020, 8, 24),
                date(2020, 8, 21),
                date(2024, 1, 2),
                date(2024, 1, 2),
            ],
            "is_st": [True, True, False, True, True, True, False],
        }
    )
    out = df.select(_price_limit_rule_expr(pl.col("is_st")).alias("rule"))[
        "rule"
    ].to_list()
    assert out == [
        "bse_30pct",
        "star_20pct",
        "chinext_10pct",
        "chinext_20pct",
        "st_5pct",
        "st_5pct",
        "main_10pct",
    ]


@pytest.mark.unit
@pytest.mark.pit
def test_attach_pit_names_does_not_leak_live_st_when_missing_from_namechange() -> None:
    joined = pl.DataFrame(
        {
            "ts_code": ["000001.SZ", "000002.SZ"],
            "trade_date": [date(2019, 1, 2), date(2019, 1, 2)],
            "name": ["平安银行", "*ST万科"],
        }
    )
    nc = pl.DataFrame(
        {
            "ts_code": ["000001.SZ"],
            "name": ["平安银行"],
            "start_date": ["20120802"],
            "end_date": [None],
        }
    )
    out = _attach_pit_names(joined, nc).sort("ts_code")
    assert out["_pit_name"].to_list() == ["平安银行", ""]


@pytest.mark.unit
@pytest.mark.pit
def test_fetch_ref_industry_member_fetches_historical_and_current(
    tmp_path: Path,
) -> None:
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                is_active=True,
            )
        ]
    )

    class _Client:
        def __init__(self) -> None:
            self.flags_seen: list[str] = []

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            if api_name != "index_member_all":
                return pl.DataFrame()
            flag = str(params.get("is_new"))
            self.flags_seen.append(flag)
            if flag == "Y":
                return pl.DataFrame(
                    {
                        "l1_code": ["801780.SI"],
                        "l1_name": ["银行"],
                        "ts_code": ["000001.SZ"],
                        "in_date": ["20230101"],
                        "out_date": [None],
                    }
                )
            return pl.DataFrame(
                {
                    "l1_code": ["801790.SI"],
                    "l1_name": ["非银金融"],
                    "ts_code": ["000001.SZ"],
                    "in_date": ["20220101"],
                    "out_date": ["20230101"],
                }
            )

    client = _Client()
    frame = fetch_ref_industry_member(
        client=cast(TushareClient, client), reference_store=store
    )
    assert client.flags_seen == ["Y", "N"]
    assert set(frame["taxonomy"].to_list()) == {"sw_2021", "sw_pit"}
    sw21 = frame.filter(pl.col("taxonomy") == "sw_2021").sort("effective_from")
    assert sw21.height == 2
    assert sw21["l1_code"].to_list() == ["801790.SI", "801780.SI"]
    assert sw21["effective_to"].to_list() == [date(2023, 1, 1), OPEN_ENDED_SENTINEL]


@pytest.mark.unit
@pytest.mark.pit
def test_single_day_etf_wave_uses_prior_share_and_causal_qdii_lagged_premium(
    tmp_path: Path,
) -> None:
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_cal(store, date(2025, 1, 1), date(2025, 1, 31))
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2_000_001,
                ts_code="513100.SH",
                ticker="513100",
                name="纳指ETF",
                asset_class="etf",
                exchange="SSE",
                is_active=True,
                etf_category="cross_border",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=2,
            )
        ]
    )
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    prior_bar = pl.DataFrame(
        {
            "instrument_id": [2_000_001],
            "trade_date": [date(2025, 1, 2)],
            "open": [1.0],
            "high": [1.02],
            "low": [0.99],
            "close": [1.01],
            "pre_close": [1.0],
            "volume": [100_000.0],
            "amount": [101_000.0],
            "adj_factor": [1.0],
            "up_limit": [1.10],
            "down_limit": [0.90],
            "limit_rule": ["etf_10pct"],
            "limit_source": ["rule_fallback"],
            "adj_status": ["OK"],
        }
    )
    prior_nav = pl.DataFrame(
        {
            "instrument_id": [2_000_001],
            "trade_date": [date(2025, 1, 2)],
            # QDII nav_lag_days=2 -> visible +3 trading days (2025-01-07 PRE_OPEN)
            "available_date": [date(2025, 1, 7)],
            "unit_nav": [1.0],
            "accum_nav": [1.0],
            "fund_shares": [1_000_000.0],
            "share_available_date": [date(2025, 1, 3)],
        }
    )
    writer.write_partition("etf_bar_daily", prior_bar, partition_key="2025")
    writer.write_partition("etf_nav_daily", prior_nav, partition_key="2025")
    reader = LakePartitionReader(tmp_path / "lake")

    class _EtfClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            d_str = str(params.get("trade_date") or params.get("nav_date") or "")
            if api_name == "fund_daily":
                return pl.DataFrame(
                    {
                        "ts_code": ["513100.SH"],
                        "trade_date": [d_str],
                        "open": [1.02],
                        "high": [1.05],
                        "low": [1.01],
                        "close": [1.04],
                        "pre_close": [1.01],
                        "vol": [1200.0],
                        "amount": [124.8],
                    }
                )
            if api_name == "fund_adj":
                return pl.DataFrame(
                    {
                        "ts_code": ["513100.SH"],
                        "trade_date": [d_str],
                        "adj_factor": [1.0],
                    }
                )
            if api_name == "fund_nav":
                return pl.DataFrame(
                    {
                        "ts_code": ["513100.SH"],
                        "nav_date": [d_str],
                        "ann_date": [d_str],
                        "unit_nav": [1.20],
                        "accum_nav": [1.20],
                    }
                )
            if api_name == "fund_share":
                return pl.DataFrame(
                    {
                        "ts_code": ["513100.SH"],
                        "trade_date": [d_str],
                        "fd_share": [120.0],  # 1,200,000 shares
                    }
                )
            return pl.DataFrame()

    client = cast(TushareClient, _EtfClient())
    bar_out = fetch_etf_bar_daily_dates(
        client=client,
        reference_store=store,
        catalog_store=cat_store,
        trade_dates=(date(2025, 1, 3),),
        lake_reader=reader,
    )
    assert bar_out.height == 1
    assert "unit_nav" not in bar_out.columns
    assert "fund_shares" not in bar_out.columns
    assert "ticker" not in bar_out.columns
    writer.write_partition(
        "etf_bar_daily", bar_out, partition_key="2025", merge_existing=True
    )

    nav_out = fetch_etf_nav_daily_dates(
        client=client,
        reference_store=store,
        catalog_store=cat_store,
        trade_dates=(date(2025, 1, 3),),
        lake_reader=reader,
    )
    assert nav_out.height == 1
    assert nav_out["fund_shares"][0] == pytest.approx(1_200_000.0)
    # 2025-01-03 (Fri) + 3 trading days (nav_lag_days=2 + 1) -> Wed 2025-01-08
    assert nav_out["available_date"][0] == date(2025, 1, 8)
    assert nav_out["share_available_date"][0] == date(2025, 1, 6)
    writer.write_partition(
        "etf_nav_daily", nav_out, partition_key="2025", merge_existing=True
    )

    # Neither prior_nav (available_date=2025-01-07) nor today's NAV (2025-01-08)
    # is causally visible on 2025-01-03: aligned NAV must stay None!
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=store,
    )
    spine = EvaluationSpine(
        frame=bar_out.select("instrument_id", "trade_date"),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    aligned = query_svc.query_aligned(
        "etf_nav_daily",
        spine=spine,
        clock=QueryClock.post_close(date(2025, 1, 3)),
    )
    assert aligned["unit_nav"][0] is None
    assert aligned["fund_shares"][0] is None


@pytest.mark.unit
def test_pledge_margin_fetches_both_margin_and_pledge_stat(tmp_path: Path) -> None:
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                is_active=True,
            )
        ]
    )

    class _Client:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = (fields, params)
            if api_name == "margin_detail":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "trade_date": ["20250506"],
                        "rzye": [1e8],
                        "rqye": [2e6],
                        "rzmre": [5e6],
                        "rqmcl": [1e4],
                    }
                )
            if api_name == "pledge_stat":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ"],
                        "end_date": ["20250506"],
                        "pledge_ratio": [18.5],
                        "total_share": [100_000.0],
                    }
                )
            return pl.DataFrame()

    margin_df = fetch_eq_margin_daily_dates(
        client=cast(TushareClient, _Client()),
        reference_store=store,
        trade_dates=(date(2025, 5, 6),),
    )
    assert margin_df.height == 1
    assert margin_df["margin_buy_balance"][0] == pytest.approx(1e8)

    pledge_df = fetch_corp_equity_pledge_weekly_dates(
        client=cast(TushareClient, _Client()),
        reference_store=store,
        trade_dates=(date(2025, 5, 6),),
    )
    assert pledge_df.height == 1
    pledge = pledge_df.row(0, named=True)
    # T1.6: Tushare pledge_ratio (0..100) is scaled * 0.01 into canonical decimal 0..1.
    assert pledge["pledge_ratio"] == pytest.approx(0.185)
    assert pledge["available_date"] > date(2025, 5, 6)


@pytest.mark.unit
def test_bootstrap_instrument_ids_do_not_collide_and_all_26_tables_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2_000_001,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                is_active=True,
            ),
        ]
    )

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            if api_name == "stock_basic" and params.get("list_status") == "L":
                # New IPO listed BEFORE existing 000001.SZ must NOT hijack 1_000_001
                return pl.DataFrame(
                    {
                        "ts_code": ["000099.SZ", "000001.SZ"],
                        "symbol": ["000099", "000001"],
                        "name": ["中信海直", "平安银行"],
                        "exchange": ["SZSE", "SZSE"],
                        "market": ["主板", "主板"],
                        "list_date": ["20000731", "19910403"],
                        "delist_date": [None, None],
                        "list_status": ["L", "L"],
                    }
                )
            if api_name == "etf_basic" and params.get("list_status") == "D":
                return pl.DataFrame(
                    {
                        "ts_code": ["510999.SH"],
                        "csname": ["已退市ETF"],
                        "exchange": ["SSE"],
                        "list_date": ["20160101"],
                        "list_status": ["D"],
                    }
                )
            return pl.DataFrame()

    monkeypatch.setattr("ditto_data.services.lake_runtime.TushareClient", _Client)
    settings = DataSourceSettings(tushare_token="test-token")
    rows = _fetch_bootstrap_instruments(store, settings)
    by_code = {r.ts_code: r.instrument_id for r in rows}
    assert by_code["000001.SZ"] == 1_000_001
    assert by_code["000099.SZ"] == 1_000_002
    assert by_code["510999.SH"] == 2_000_002

    dispatch = _build_bootstrap_dispatch(
        reference_store=store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _StubBondProvider()),
        source_settings=settings,
        start_year=2025,
        end_year=2025,
        lake_reader=LakePartitionReader(tmp_path / "lake"),
    )
    assert len(LAKE_DATASET_SPECS) == 39
    assert set(dispatch.keys()) == set(LAKE_DATASET_SPECS.keys())


@pytest.mark.unit
@pytest.mark.pit
def test_qdii_single_day_prior_nav_causal_flow_and_query_mask_pit(
    tmp_path: Path,
) -> None:
    """Single-day QDII Wave 2 loads prior NAV & LakeQuery masks est_net_flow_cny."""
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_cal(store, date(2025, 1, 1), date(2025, 1, 31))
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2_000_001,
                ts_code="513100.SH",
                ticker="513100",
                name="纳指ETF",
                asset_class="etf",
                exchange="SSE",
                is_active=True,
                etf_category="cross_border",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=2,
            )
        ]
    )
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    prior_bars = pl.DataFrame(
        {
            "instrument_id": [2_000_001, 2_000_001],
            "trade_date": [date(2025, 1, 1), date(2025, 1, 2)],
            "open": [1.0, 1.0],
            "high": [1.0, 1.02],
            "low": [1.0, 0.99],
            "close": [1.0, 1.01],
            "pre_close": [1.0, 1.0],
            "volume": [100_000.0, 100_000.0],
            "amount": [100_000.0, 101_000.0],
            "adj_factor": [1.0, 1.0],
            "up_limit": [1.10, 1.10],
            "down_limit": [0.90, 0.90],
            "limit_rule": ["etf_10pct", "etf_10pct"],
            "limit_source": ["rule_fallback", "rule_fallback"],
            "adj_status": ["OK", "OK"],
        }
    )
    prior_navs = pl.DataFrame(
        {
            "instrument_id": [2_000_001, 2_000_001],
            "trade_date": [date(2025, 1, 1), date(2025, 1, 2)],
            # 2025-01-01 NAV visible PRE_OPEN(01-03); 01-02 NAV hidden until 01-06.
            "available_date": [date(2025, 1, 3), date(2025, 1, 6)],
            "unit_nav": [1.0, 1.15],
            "accum_nav": [1.0, 1.15],
            "fund_shares": [900_000.0, 1_000_000.0],
            "share_available_date": [date(2025, 1, 2), date(2025, 1, 3)],
        }
    )
    writer.write_partition("etf_bar_daily", prior_bars, partition_key="2025")
    writer.write_partition("etf_nav_daily", prior_navs, partition_key="2025")
    reader = LakePartitionReader(tmp_path / "lake")

    class _QdiiClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            d_str = str(params.get("trade_date") or params.get("nav_date") or "")
            if api_name == "fund_daily":
                return pl.DataFrame(
                    {
                        "ts_code": ["513100.SH"],
                        "trade_date": [d_str],
                        "open": [1.02],
                        "high": [1.05],
                        "low": [1.01],
                        "close": [1.04],
                        "pre_close": [1.01],
                        "vol": [1200.0],
                        "amount": [124.8],
                    }
                )
            if api_name == "fund_adj":
                return pl.DataFrame(
                    {
                        "ts_code": ["513100.SH"],
                        "trade_date": [d_str],
                        "adj_factor": [1.0],
                    }
                )
            if api_name == "fund_nav":
                return pl.DataFrame(
                    {
                        "ts_code": ["513100.SH"],
                        "nav_date": [d_str],
                        "ann_date": [d_str],
                        "unit_nav": [1.50],
                        "accum_nav": [1.50],
                    }
                )
            if api_name == "fund_share":
                return pl.DataFrame(
                    {
                        "ts_code": ["513100.SH"],
                        "trade_date": [d_str],
                        "fd_share": [120.0],  # 1,200,000 shares
                    }
                )
            return pl.DataFrame()

    qdii_client = cast(TushareClient, _QdiiClient())
    bar_out = fetch_etf_bar_daily_dates(
        client=qdii_client,
        reference_store=store,
        catalog_store=cat_store,
        trade_dates=(date(2025, 1, 3),),
        lake_reader=reader,
    )
    assert bar_out.height == 1
    writer.write_partition(
        "etf_bar_daily", bar_out, partition_key="2025", merge_existing=True
    )

    nav_out = fetch_etf_nav_daily_dates(
        client=qdii_client,
        reference_store=store,
        catalog_store=cat_store,
        trade_dates=(date(2025, 1, 3),),
        lake_reader=reader,
    )
    assert nav_out.height == 1
    assert nav_out["available_date"][0] == date(2025, 1, 8)
    assert nav_out["share_available_date"][0] == date(2025, 1, 6)

    # Give the 2025-01-03 row a later available_date (2025-01-09).
    nav_delayed = nav_out.with_columns(pl.lit(date(2025, 1, 9)).alias("available_date"))
    writer.write_partition(
        "etf_nav_daily",
        pl.concat([prior_navs, nav_delayed], how="diagonal_relaxed"),
        partition_key="2025",
    )
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=store,
    )

    # At POST_CLOSE(2025-01-03): bar is visible; 2025-01-03 NAV row is hidden;
    # bounded ASOF alignment resolves 2025-01-01 NAV (1.0), NOT 1.15 or 1.50!
    bar_day = query_svc.query(
        "etf_bar_daily",
        clock=QueryClock.post_close(date(2025, 1, 3)),
        start_date=date(2025, 1, 3),
        end_date=date(2025, 1, 3),
    )
    assert bar_day.height == 1
    assert bar_day["close"][0] == pytest.approx(1.04)

    nav_day_03 = query_svc.query(
        "etf_nav_daily",
        clock=QueryClock.post_close(date(2025, 1, 3)),
        start_date=date(2025, 1, 3),
        end_date=date(2025, 1, 3),
    )
    assert nav_day_03.is_empty()

    spine = EvaluationSpine(
        frame=bar_day.select("instrument_id", "trade_date"),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    aligned_03 = query_svc.query_aligned(
        "etf_nav_daily",
        spine=spine,
        clock=QueryClock.post_close(date(2025, 1, 3)),
    )
    assert aligned_03["unit_nav"][0] == pytest.approx(1.0)
    assert (bar_day["close"][0] - aligned_03["unit_nav"][0]) / aligned_03["unit_nav"][
        0
    ] == pytest.approx(0.04)

    # Still hidden on POST_CLOSE(2025-01-08); visible on PRE_OPEN(2025-01-09).
    still_hidden = query_svc.query(
        "etf_nav_daily",
        clock=QueryClock.post_close(date(2025, 1, 8)),
        start_date=date(2025, 1, 3),
        end_date=date(2025, 1, 3),
    )
    assert still_hidden.is_empty()

    visible = query_svc.query(
        "etf_nav_daily",
        clock=QueryClock.pre_open(date(2025, 1, 9)),
        start_date=date(2025, 1, 3),
        end_date=date(2025, 1, 3),
    )
    assert visible["unit_nav"][0] == pytest.approx(1.5)
    assert visible["fund_shares"][0] == pytest.approx(1_200_000.0)


@pytest.mark.unit
def test_etf_prior_share_fallback_restricted_to_first_row_only(tmp_path: Path) -> None:
    """Missing middle session fund_shares must not reuse batch-start _prior_share."""
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_cal(store, date(2025, 1, 1), date(2025, 1, 31))
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2_000_002,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                is_active=True,
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=1,
            )
        ]
    )
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    writer.write_partition(
        "etf_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [2_000_002],
                "trade_date": [date(2025, 1, 2)],
                "available_date": [date(2025, 1, 6)],
                "unit_nav": [4.0],
                "accum_nav": [4.0],
                "fund_shares": [1_000_000.0],
                "share_available_date": [date(2025, 1, 3)],
            }
        ),
        partition_key="2025",
    )
    reader = LakePartitionReader(tmp_path / "lake")

    class _GapShareClient:
        def query_each(
            self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [query_one(self, item) for item in items]

        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = fields
            d_str = str(params.get("trade_date") or params.get("nav_date") or "")
            share_map = {"20250103": 120.0, "20250107": 125.0}
            result = pl.DataFrame()
            if api_name == "fund_nav":
                result = pl.DataFrame(
                    {
                        "ts_code": ["510300.SH"],
                        "nav_date": [d_str],
                        "ann_date": [d_str],
                        "unit_nav": [4.0],
                        "accum_nav": [4.0],
                    }
                )
            elif api_name == "fund_share" and d_str in share_map:
                result = pl.DataFrame(
                    {
                        "ts_code": ["510300.SH"],
                        "trade_date": [d_str],
                        "fd_share": [share_map[d_str]],
                    }
                )
            return result

    out = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, _GapShareClient()),
        reference_store=store,
        catalog_store=cat_store,
        trade_dates=(date(2025, 1, 3), date(2025, 1, 6), date(2025, 1, 7)),
        lake_reader=reader,
    ).sort("trade_date")
    shares = out["fund_shares"].to_list()
    assert shares[0] == pytest.approx(1_200_000.0)
    # Missing middle session fund_shares stays None (never forward-filled)!
    assert shares[1] is None
    assert out["share_available_date"].to_list()[1] is None
    assert shares[2] == pytest.approx(1_250_000.0)


@pytest.mark.unit
def test_pledge_ratio_preserves_monotonic_percentage_points_and_concat_empty(
    tmp_path: Path,
) -> None:
    """pledge_ratio keeps percentage points monotonically; empty concat keeps schema."""
    store = ReferenceStore(tmp_path / "state")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001 + i,
                ts_code=code,
                ticker=code.split(".")[0],
                name=f"股{i}",
                asset_class="stock",
                exchange="SZSE",
                is_active=True,
            )
            for i, code in enumerate(("000001.SZ", "000002.SZ", "000003.SZ"))
        ]
    )

    class _PledgeClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            _ = (fields, params)
            if api_name == "pledge_stat":
                return pl.DataFrame(
                    {
                        "ts_code": ["000001.SZ", "000002.SZ", "000003.SZ"],
                        "end_date": ["20250506", "20250506", "20250506"],
                        "pledge_ratio": [0.85, 1.0, 9.63],
                        "total_share": [100_000.0, 100_000.0, 100_000.0],
                    }
                )
            return pl.DataFrame()

    df = fetch_corp_equity_pledge_weekly_dates(
        client=cast(TushareClient, _PledgeClient()),
        reference_store=store,
        trade_dates=(date(2025, 5, 6),),
    ).sort("instrument_id")
    ratios = df["pledge_ratio"].to_list()
    assert ratios == pytest.approx([0.0085, 0.01, 0.0963])
    assert ratios[0] < ratios[1] < ratios[2]

    empty_ind = _concat_or_empty("idx_sector_moneyflow_daily", [])
    assert empty_ind.is_empty()
    assert "trade_date" in empty_ind.columns


@pytest.mark.unit
@pytest.mark.pit
def test_etf_zone_nav_keeps_qdii_visibility_lag_pit(tmp_path: Path) -> None:
    """A zone-sourced NAV still becomes visible only at trade_date + nav_lag_days."""
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_cal(store, date(2026, 6, 1), date(2026, 6, 30))
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2_000_001,
                ts_code="513010.SH",
                ticker="513010",
                name="恒生科技ETF易方达",
                asset_class="etf",
                exchange="SSE",
                is_active=True,
                etf_category="cross_border",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=2,
            )
        ]
    )

    class _ZoneClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            day = str(params.get("trade_date") or "")
            if api_name == "fund_daily":
                return pl.DataFrame(
                    {
                        "ts_code": ["513010.SH"],
                        "trade_date": [day],
                        "open": [0.615],
                        "high": [0.62],
                        "low": [0.61],
                        "close": [0.614],
                        "pre_close": [0.611],
                        "vol": [100.0],
                        "amount": [100.0],
                    }
                )
            if api_name == "fund_adj":
                return pl.DataFrame(
                    {
                        "ts_code": ["513010.SH"],
                        "trade_date": [day],
                        "adj_factor": [1.0],
                    }
                )
            if api_name == "etf_share_size":
                # The real 2026-06-12 answer for 513010.SH; 06-11 differs in nav only.
                return pl.DataFrame(
                    {
                        "trade_date": [day],
                        "ts_code": ["513010.SH"],
                        "total_share": [4_668_030.7],
                        "nav": [0.618 if day == "20260611" else 0.619],
                    }
                )
            return pl.DataFrame()

        def query_each(
            self, items: list[Any], query_one: Callable[[Any, Any], pl.DataFrame]
        ) -> list[pl.DataFrame]:
            return [query_one(self, item) for item in items]

    out = fetch_etf_nav_daily_dates(
        client=cast(TushareClient, _ZoneClient()),
        reference_store=store,
        trade_dates=(date(2026, 6, 11), date(2026, 6, 12)),
    ).sort("trade_date")
    assert out["unit_nav"].to_list() == pytest.approx([0.618, 0.619])
    # Trading-day offset (nav_lag_days=2 -> +3 trading days PRE_OPEN visibility):
    # Thu 06-11 -> Tue 06-16; Fri 06-12 -> Wed 06-17.
    assert out["available_date"].to_list() == [
        date(2026, 6, 16),
        date(2026, 6, 17),
    ]

    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    writer.write_partition("etf_nav_daily", out, partition_key="2026")
    query_svc = LakeQueryService(
        cache=LakeHotCache(
            reader=LakePartitionReader(tmp_path / "lake"), catalog_store=cat_store
        ),
        reference_store=store,
    )

    def unit_nav(clock: QueryClock, day: date) -> list[float | None]:
        rows = query_svc.query(
            "etf_nav_daily", clock=clock, start_date=day, end_date=day
        )
        return rows["unit_nav"].to_list()

    # Future sentinel: Thu 06-11 QDII NAV (avail Tue 06-16) and Fri 06-12
    # (avail Wed 06-17) cannot leak before their respective available_date.
    assert unit_nav(QueryClock.pre_open(date(2026, 6, 12)), date(2026, 6, 11)) == []
    assert unit_nav(QueryClock.pre_open(date(2026, 6, 12)), date(2026, 6, 12)) == []
    assert unit_nav(QueryClock.post_close(date(2026, 6, 12)), date(2026, 6, 11)) == []
    assert unit_nav(QueryClock.post_close(date(2026, 6, 12)), date(2026, 6, 12)) == []
    assert unit_nav(QueryClock.pre_open(date(2026, 6, 15)), date(2026, 6, 11)) == []
    assert unit_nav(QueryClock.pre_open(date(2026, 6, 15)), date(2026, 6, 12)) == []
    assert unit_nav(QueryClock.pre_open(date(2026, 6, 16)), date(2026, 6, 11)) == [
        0.618
    ]
    assert unit_nav(QueryClock.pre_open(date(2026, 6, 16)), date(2026, 6, 12)) == []
    assert unit_nav(QueryClock.pre_open(date(2026, 6, 17)), date(2026, 6, 11)) == [
        0.618
    ]
    assert unit_nav(QueryClock.pre_open(date(2026, 6, 17)), date(2026, 6, 12)) == [
        0.619
    ]
