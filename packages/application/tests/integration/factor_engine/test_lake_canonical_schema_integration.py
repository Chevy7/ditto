"""Integration and PIT tests for canonical 27-table lake schemas and DSL aliases."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_application.factor_engine.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_application.factor_engine.schema_dictionary import build_schema_dictionary
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.contracts import (
    LAKE_FIELD_CONTRACTS,
    parse_parquet_lineage_metadata,
    validate_parquet_lineage_metadata,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _setup_pit_env(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakeCatalogStore, LakePartitionWriter, LakeQueryService]:
    lake_root = tmp_path / "lake"
    lake_root.mkdir(parents=True, exist_ok=True)
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 3, 2), True),
            (date(2026, 3, 3), True),
            (date(2026, 3, 4), True),
            (date(2026, 3, 5), True),
            (date(2026, 3, 6), True),
        ],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
                delist_date=None,
            ),
            InstrumentMasterRow(
                instrument_id=2,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(1991, 4, 3),
                delist_date=None,
            ),
        ]
    )
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    query = LakeQueryService(cache=cache, reference_store=ref_store)
    return ref_store, cat_store, writer, query


@pytest.mark.pit
def test_split_margin_and_pledge_strict_next_pre_open_pit_future_sentinel(
    tmp_path: Path,
) -> None:
    """Split eq_margin_daily & corp_equity_pledge_weekly enforce D+1 PRE_OPEN."""
    _, _, writer, query = _setup_pit_env(tmp_path)
    d1, d2 = date(2026, 3, 2), date(2026, 3, 3)

    margin_frame = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [d1, d2],
            "ticker": ["600519.SH", "600519.SH"],
            "margin_buy_balance": [2.0e10, 9.99e12],  # d2 is future sentinel
            "margin_buy_amount": [5.0e8, 9.99e11],
            "margin_repay_amount": [4.5e8, 1.0e8],
            "short_sell_balance": [1.0e8, 2.0e8],
            "short_sell_volume": [10_000.0, 20_000.0],
            "short_sell_balance_shares": [50_000.0, 60_000.0],
            "total_margin_short_balance": [2.01e10, 9.99e12],
            "is_margin_eligible": [True, True],
        }
    )
    pledge_frame = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [d1, d2],
            "ticker": ["600519.SH", "600519.SH"],
            "pledge_count": [3, 99],  # d2 is future sentinel
            "unrestricted_pledged_shares": [1.0e7, 9.0e8],
            "restricted_pledged_shares": [5.0e6, 1.0e8],
            "total_shares": [1.25e9, 1.25e9],
            "pledge_ratio": [0.012, 0.80],
        }
    )
    writer.write_yearly_frame("eq_margin_daily", margin_frame)
    writer.write_yearly_frame("corp_equity_pledge_weekly", pledge_frame)

    # POST_CLOSE(d1): neither d1 nor d2 is visible yet (published D+1 pre-open)
    assert query.query("eq_margin_daily", clock=QueryClock.post_close(d1)).is_empty()
    assert query.query(
        "corp_equity_pledge_weekly", clock=QueryClock.post_close(d1)
    ).is_empty()

    # PRE_OPEN(d2): d1 becomes visible; d2 future sentinel MUST NOT leak!
    m_vis = query.query("eq_margin_daily", clock=QueryClock.pre_open(d2))
    p_vis = query.query("corp_equity_pledge_weekly", clock=QueryClock.pre_open(d2))
    assert m_vis["trade_date"].to_list() == [d1]
    assert m_vis["margin_buy_balance"].item() == pytest.approx(2.0e10)
    assert p_vis["trade_date"].to_list() == [d1]
    assert p_vis["pledge_ratio"].item() == pytest.approx(0.012)

    # Parquet footer lineage metadata stamped by LakePartitionWriter
    for ds_key in ("eq_margin_daily", "corp_equity_pledge_weekly"):
        pq_path = LAKE_DATASET_SPECS[ds_key].partition_path(tmp_path / "lake", "2026")
        raw_meta = pl.read_parquet_metadata(pq_path)
        assert validate_parquet_lineage_metadata(ds_key, raw_meta) == []
        parsed = parse_parquet_lineage_metadata(raw_meta)
        assert set(parsed) == {c.canonical_name for c in LAKE_FIELD_CONTRACTS[ds_key]}


def test_legacy_dsl_aliases_and_canonical_formulas_evaluate_bit_identically(
    tmp_path: Path,
) -> None:
    """Seam 1: Legacy DSL aliases evaluate bit-identically to canonical formulas."""
    ref_store, cat_store, writer, query = _setup_pit_env(tmp_path)
    dates = [date(2026, 3, 2), date(2026, 3, 3), date(2026, 3, 4)]

    writer.write_yearly_frame(
        "eq_bars_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 2, 2, 2],
                "trade_date": dates + dates,
                "ticker": ["600519.SH"] * 3 + ["000001.SZ"] * 3,
                "board": ["main"] * 6,
                "open": [1500.0, 1510.0, 1520.0, 12.0, 12.1, 12.2],
                "high": [1520.0, 1530.0, 1540.0, 12.3, 12.4, 12.5],
                "low": [1490.0, 1500.0, 1510.0, 11.9, 12.0, 12.1],
                "close": [1510.0, 1520.0, 1535.0, 12.1, 12.2, 12.4],
                "pre_close": [1495.0, 1510.0, 1520.0, 12.0, 12.1, 12.2],
                "volume": [100_000.0] * 6,
                "amount": [1.5e8, 1.6e8, 1.7e8, 6.0e6, 6.5e6, 7.0e6],
                "adj_factor": [1.0] * 6,
                "up_limit": [1644.5, 1661.0, 1672.0, 13.2, 13.31, 13.42],
                "down_limit": [1345.5, 1359.0, 1368.0, 10.8, 10.89, 10.98],
                "limit_rule": ["main_10"] * 6,
                "limit_source": ["tushare_stk_limit"] * 6,
                "is_suspended": [False] * 6,
                "suspend_timing": [None] * 6,
                "is_st": [False] * 6,
                "is_limit_up": [False] * 6,
                "is_limit_down": [False] * 6,
                "is_one_word_limit": [False] * 6,
                "adj_status": ["OK"] * 6,
                "source": ["tushare"] * 6,
            },
            schema_overrides={"suspend_timing": pl.String},
        ),
    )
    writer.write_yearly_frame(
        "eq_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 2, 2, 2],
                "trade_date": dates + dates,
                "ticker": ["600519.SH"] * 3 + ["000001.SZ"] * 3,
                "pe": [22.0, 22.1, 22.3, 5.1, 5.2, 5.3],
                "pe_ttm": [21.5, 21.6, 21.8, 5.0, 5.1, 5.2],
                "pb": [7.0, 7.1, 7.2, 0.55, 0.56, 0.57],
                "ps": [10.0, 10.1, 10.2, 1.5, 1.5, 1.6],
                "ps_ttm": [9.8, 9.9, 10.0, 1.4, 1.4, 1.5],
                "dividend_yield": [0.031, 0.031, 0.030, 0.055, 0.054, 0.053],
                "dividend_yield_ttm": [0.032, 0.032, 0.031, 0.056, 0.055, 0.054],
                "total_market_cap": [
                    1.9e12,
                    1.91e12,
                    1.93e12,
                    2.3e11,
                    2.32e11,
                    2.35e11,
                ],
                "float_market_cap": [
                    1.9e12,
                    1.91e12,
                    1.93e12,
                    2.2e11,
                    2.22e11,
                    2.25e11,
                ],
                "total_shares": [1.25e9] * 3 + [1.94e10] * 3,
                "float_shares": [1.25e9] * 3 + [1.94e10] * 3,
                "free_float_shares": [1.25e9] * 3 + [1.94e10] * 3,
                "free_float_turnover_rate": [
                    0.004,
                    0.0042,
                    0.0045,
                    0.012,
                    0.013,
                    0.014,
                ],
                "volume_ratio": [1.0, 1.1, 1.2, 0.9, 1.0, 1.1],
            }
        ),
    )
    writer.write_yearly_frame(
        "eq_chip_dist_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 2, 2, 2],
                "trade_date": dates + dates,
                "ticker": ["600519.SH"] * 3 + ["000001.SZ"] * 3,
                "hist_low_price": [1200.0] * 3 + [9.0] * 3,
                "hist_high_price": [1800.0] * 3 + [16.0] * 3,
                "chip_cost_p05": [1350.0] * 3 + [10.0] * 3,
                "chip_cost_p15": [1420.0] * 3 + [11.0] * 3,
                "chip_cost_p50": [1500.0, 1505.0, 1510.0, 12.0, 12.05, 12.1],
                "chip_cost_p85": [1610.0] * 3 + [13.0] * 3,
                "chip_cost_p95": [1700.0] * 3 + [14.0] * 3,
                "weighted_avg_cost": [1502.0, 1506.0, 1512.0, 12.02, 12.06, 12.12],
                "winner_rate": [0.60, 0.62, 0.65, 0.55, 0.58, 0.61],
            }
        ),
    )

    compiler = ExpressionCompiler()
    legacy_expr = (
        "val = -eq.log_circ_mv + eq.dv_ttm - eq.turnover_rate_f "
        "+ (eq.close / eq.cost_50pct - 1.0) + (eq.close / eq.weight_avg - 1.0); val"
    )
    canonical_expr = (
        "val = -eq.log_float_market_cap + eq.dividend_yield_ttm "
        "- eq.free_float_turnover_rate "
        "+ (eq.close / eq.chip_cost_p50 - 1.0) "
        "+ (eq.close / eq.weighted_avg_cost - 1.0); val"
    )

    def _compile(expr: str, fid: str):
        spec = DerivedSpec(
            id=fid,
            role=DerivedRole.FACTOR,
            version=1,
            expression=expr,
            entity_keys=("instrument_id",),
            time_keys=("trade_date",),
            materialization_profile=MaterializationProfile.SERIES,
        )
        return compiler.compile(spec)

    c_legacy = _compile(legacy_expr, "f_legacy")
    c_canon = _compile(canonical_expr, "f_canon")
    assert set(c_legacy.analysis.dependencies) == set(c_canon.analysis.dependencies)

    builder = FactorPanelBuilder(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    panel = builder.build_panel(
        PanelBuildRequest(
            asset_class="stock",
            clock=QueryClock.post_close(date(2026, 3, 4)),
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 4),
            dependencies=c_legacy.analysis.dependencies,
        )
    )
    out_legacy = c_legacy.evaluate(panel, output="f_legacy").sort(
        ["instrument_id", "trade_date"]
    )
    out_canon = c_canon.evaluate(panel, output="f_canon").sort(
        ["instrument_id", "trade_date"]
    )

    assert out_legacy["f_legacy"].to_list() == out_canon["f_canon"].to_list()
    assert all(v is not None for v in out_canon["f_canon"].to_list())

    # Schema dictionary derives metadata from LakeFieldContract (0 legacy keys)
    schema_fields = build_schema_dictionary()
    field_datasets = {f.dataset for f in schema_fields}
    assert "eq_bars_daily" in field_datasets
    assert "eq_valuation_daily" in field_datasets
    assert "eq_margin_daily" in field_datasets
    assert "corp_equity_pledge_weekly" in field_datasets
    assert "equity_daily" not in field_datasets
    assert "smart_pledge_margin" not in field_datasets


def test_screener_filter_rules_and_runner_accept_legacy_dsl_aliases() -> None:
    """Screener rules using pre-rename columns work via column_resolver."""
    from datetime import UTC, datetime

    from ditto_features.expression.aliases import normalize_dsl_column_name
    from ditto_strategy.spec_v3.models import (
        AlphaFactorTerm,
        AlphaRankingBlock,
        ScreenerFilterRule,
        UniverseMaskBlock,
    )
    from ditto_strategy.spec_v3.screener import (
        ScreenerBlockRunner,
        ScreenerSpec,
        apply_filter_rules,
    )

    panel = pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "trade_date": [date(2026, 3, 4), date(2026, 3, 4)],
            "ticker": ["600519.SH", "000001.SZ"],
            "name": ["茅台", "平安"],
            "close": [1500.0, 12.0],
            "eq.float_market_cap": [2.0e12, 2.0e8],
            "score": [1.5, 0.5],
            "__tradable_mask__": [True, True],
        }
    )
    rule = ScreenerFilterRule(column="eq.circ_mv", operator="gte", threshold=1.0e9)
    filtered = apply_filter_rules(
        panel, (rule,), column_resolver=normalize_dsl_column_name
    )
    assert filtered["instrument_id"].to_list() == [1]

    spec = ScreenerSpec(
        screener_id="scr_legacy",
        name="Legacy Alias Screener",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="m1", expression="eq.close"),),
            top_k=5,
        ),
        filter_rules=(rule,),
    )
    runner = ScreenerBlockRunner(column_resolver=normalize_dsl_column_name)
    snap = runner.run_on_panel(
        spec=spec,
        scored_panel=panel,
        trade_date=date(2026, 3, 4),
        as_of_phase="POST_CLOSE",
        created_at=datetime(2026, 3, 4, 15, 30, tzinfo=UTC),
    )
    assert [c.instrument_id for c in snap.candidates] == [1]
    assert snap.candidates[0].ts_code == "600519.SH"
    assert snap.candidates[0].hit_value == pytest.approx(2.0e12)


def test_fundamental_earnings_and_etf_nav_retain_and_filter_canonical_ticker(
    tmp_path: Path,
) -> None:
    """FundamentalQueryFacade & read_etf_nav filter/project canonical ``ticker``."""
    from ditto_application.lake_market import LakeMarketReader
    from ditto_application.queries.etf_nav import read_etf_nav
    from ditto_application.queries.fundamental import FundamentalQueryFacade
    from ditto_data.services.fundamental_store import FundamentalStore

    ref_store, cat_store, writer, query = _setup_pit_env(tmp_path)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board="etf",
                list_date=date(2012, 5, 28),
                delist_date=None,
            ),
        ]
    )
    d1 = date(2026, 3, 2)
    writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ticker": ["600519.SH", "000001.SZ"],
                "event_type": ["express", "express"],
                "ann_date": [d1, d1],
                "period_end_date": [date(2025, 12, 31), date(2025, 12, 31)],
                "net_profit_yoy_min": [None, None],
                "net_profit_yoy_max": [None, None],
                "net_profit_min": [None, None],
                "net_profit_max": [None, None],
                "total_revenue": [1.0e11, 2.0e10],
                "net_profit_parent": [5.0e10, 1.0e10],
                "summary": ["ok", "ok"],
                "source": ["tushare", "tushare"],
            }
        ),
        partition_key="all",
    )
    fund_store = FundamentalStore(lake_query=query, catalog_store=cat_store)
    facade = FundamentalQueryFacade(fund_store, lake_market=None)
    express_df = facade.get_earnings_express(
        "600519.SH",
        start="2025-01-01",
        end="2026-06-01",
        allow_experimental_data=True,
        clock=QueryClock.post_close(date(2026, 3, 4)),
    )
    assert express_df["ticker"].to_list() == ["600519.SH"]

    writer.write_partition(
        "etf_bars_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [101],
                "trade_date": [d1],
                "ticker": ["510300.SH"],
                "etf_category": ["domestic_equity"],
                "open": [4.0],
                "high": [4.1],
                "low": [3.9],
                "close": [4.05],
                "pre_close": [4.0],
                "volume": [1e6],
                "amount": [4e6],
                "adj_factor": [1.0],
                "adj_status": ["OK"],
                "unit_nav": [4.04],
                "accum_nav": [4.04],
                "nav_as_of_date": [d1],
                "nav_available_date": [d1],
                "nav_premium_rate": [0.0025],
                "lagged_premium_rate": [0.0025],
                "fund_shares": [1e8],
                "share_as_of_date": [d1],
                "share_change_1d": [0.0],
                "est_net_flow_cny": [0.0],
                "settlement_cycle": [1],
                "price_limit_rate": [0.1],
                "source": ["tushare"],
            }
        ),
        partition_key="2026",
    )
    lake_market = LakeMarketReader(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    nav_df = read_etf_nav(lake_market, clock=QueryClock.post_close(date(2026, 3, 4)))
    assert nav_df["ticker"].to_list() == ["510300.SH"]
