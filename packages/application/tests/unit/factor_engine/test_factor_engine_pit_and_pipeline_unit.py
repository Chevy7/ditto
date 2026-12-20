"""Unit & PIT future-sentinel tests for the unified Polars in-memory factor engine."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from ditto_application.factor_engine.combiner import (
    FactorCombineItem,
    FactorCombineRequest,
    FactorCombinerService,
)
from ditto_application.factor_engine.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_application.factor_engine.pipeline import (
    FactorEvaluationRequest,
    FactorLabService,
    PreprocessConfig,
)
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_features.evaluation.practical_diagnostics import (
    PracticalFactorDiagnostics,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _seed_mini_lake(
    tmp_path: Path, *, inject_future_sentinel: bool = False
) -> tuple[LakeQueryService, ReferenceStore, LakeCatalogStore]:
    lake_root = tmp_path / "lake"
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)

    # 30 trading days in 2025-01..02
    days = [date(2025, 1, 2) + timedelta(days=i) for i in range(30)]
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])
    inst_ids = list(range(1, 11))
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=i,
                ts_code=f"0000{i:02d}.SZ",
                ticker=f"0000{i:02d}",
                name=f"Stock{i}",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN" if i <= 8 else "STAR",
                list_date=date(2020, 1, 1) if i != 9 else date(2025, 1, 1),
            )
            for i in inst_ids
        ]
    )

    eq_rows = []
    basic_rows = []
    for t, d in enumerate(days):
        for i in inst_ids:
            is_future = d > date(2025, 1, 20)
            shock = 9999.0 if (inject_future_sentinel and is_future) else 0.0
            close = 10.0 + i * 0.5 + t * (0.05 * i) + shock
            eq_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "ticker": f"0000{i:02d}.SZ",
                    "board": "main" if i <= 8 else "star",
                    "open": close * 0.99,
                    "high": close * 1.02 if i != 10 else close,
                    "low": close * 0.98 if i != 10 else close,
                    "close": close,
                    "pre_close": close * 0.995,
                    "volume": 1_000_000.0 if i != 8 else 0.0,
                    "amount": close * 1_000_000.0 if i != 8 else 0.0,
                    "adj_factor": 1.0,
                    "up_limit": close * 1.1,
                    "down_limit": close * 0.9,
                    "limit_rule": "10pct",
                    "is_suspended": i == 8,
                    "is_st": i == 7,
                    "is_limit_up": i == 10,
                    "is_limit_down": False,
                    "is_one_word_limit": i == 10,
                    "adj_status": "OK",
                    "source": "test",
                }
            )
            basic_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "ticker": f"0000{i:02d}.SZ",
                    "pe": 15.0 + i,
                    "pe_ttm": 15.0 + i,
                    "pb": 2.0 + 0.1 * i,
                    "ps": 3.0,
                    "ps_ttm": 3.0,
                    "dividend_yield": 0.02,
                    "dividend_yield_ttm": 0.02,
                    "total_market_cap": 1e10 * i,
                    "float_market_cap": 5e9 * i,
                    "free_float_shares": 1e8,
                    "free_float_turnover_rate": 0.02,
                    "volume_ratio": 1.0,
                }
            )
    writer.write_partition("eq_bars_daily", pl.DataFrame(eq_rows), partition_key="2025")
    writer.write_partition(
        "eq_valuation_daily", pl.DataFrame(basic_rows), partition_key="2025"
    )

    # Industry membership (half-open [effective_from, effective_to))
    ind_rows = [
        {
            "instrument_id": i,
            "ticker": f"0000{i:02d}.SZ",
            "industry_code": f"SW{i % 3}",
            "industry_name": ["银行", "电子", "医药"][i % 3],
            "effective_from": date(2020, 1, 1),
            "effective_to": None,
        }
        for i in inst_ids
    ]
    writer.write_partition("ref_industry_membership_intervals", pl.DataFrame(ind_rows))

    # PIT financial TTM: safe row on 2025-01-05; future sentinel on 2025-01-25
    fin_rows = [
        {
            "instrument_id": i,
            "ticker": f"0000{i:02d}.SZ",
            "period_end_date": date(2024, 9, 30),
            "first_ann_date": date(2025, 1, 5),
            "ann_date": date(2025, 1, 5),
            "available_date": date(2025, 1, 5),
            "revenue_q": 1e8,
            "net_profit_q": 1e7,
            "revenue_ttm": 4e8,
            "net_profit_ttm": 4e7,
            "deducted_net_profit_ttm": 3.5e7,
            "roe_q": 0.03 * i,
            "fcff_ttm": 2e7,
            "roe_ttm": 0.05 + 0.02 * i,
        }
        for i in inst_ids
    ]
    if inject_future_sentinel:
        for i in inst_ids:
            fin_rows.append(
                {
                    "instrument_id": i,
                    "ticker": f"0000{i:02d}.SZ",
                    "period_end_date": date(2024, 12, 31),
                    "first_ann_date": date(2025, 1, 25),
                    "ann_date": date(2025, 1, 25),
                    "available_date": date(2025, 1, 25),
                    "revenue_q": 9e12,
                    "net_profit_q": 9e12,
                    "revenue_ttm": 9e12,
                    "net_profit_ttm": 9e12,
                    "deducted_net_profit_ttm": 9e12,
                    "roe_q": 999.0,
                    "fcff_ttm": 9e12,
                    "roe_ttm": 999.0,
                }
            )
    writer.write_partition("fin_metrics_ttm", pl.DataFrame(fin_rows))

    # Macro CN 10Y + US FRED 10Y with future sentinel on 2025-01-20/25
    cn_rows = [
        {
            "indicator_code": "cn_10y",
            "obs_date": date(2025, 1, 2),
            "period_end": date(2025, 1, 2),
            "available_date": date(2025, 1, 2),
            "value": 0.02,
            "frequency": "daily",
            "source": "test",
        }
    ]
    if inject_future_sentinel:
        cn_rows.append(
            {
                "indicator_code": "cn_10y",
                "obs_date": date(2025, 1, 22),
                "period_end": date(2025, 1, 22),
                "available_date": date(2025, 1, 22),
                "value": 99.0,
                "frequency": "daily",
                "source": "test",
            }
        )
    writer.write_partition("macro_cn_indicators_pit", pl.DataFrame(cn_rows))

    fred_rows = [
        {
            "indicator_code": "us_10y",
            "series_id": "DGS10",
            "obs_date": date(2025, 1, 2),
            "realtime_start": date(2025, 1, 2),
            "realtime_end": None,
            "value": 0.045,
            "is_pit_revised": False,
            "frequency": "daily",
            "unit": "pct",
        },
        # Same-day US obs on 2025-01-20 MUST NOT leak onto CN trade_date 2025-01-20!
        {
            "indicator_code": "us_10y",
            "series_id": "DGS10",
            "obs_date": date(2025, 1, 20),
            "realtime_start": date(2025, 1, 20),
            "realtime_end": None,
            "value": 888.0 if inject_future_sentinel else 0.046,
            "is_pit_revised": False,
            "frequency": "daily",
            "unit": "pct",
        },
    ]
    writer.write_partition("macro_us_indicators_pit", pl.DataFrame(fred_rows))

    # ETF daily
    etf_rows = []
    for t, d in enumerate(days):
        for i in range(1, 7):
            shock = (
                5000.0 if (inject_future_sentinel and d > date(2025, 1, 20)) else 0.0
            )
            close = 1.0 + 0.02 * i + 0.005 * t * i + shock
            etf_rows.append(
                {
                    "instrument_id": 5000 + i,
                    "trade_date": d,
                    "ticker": f"51000{i}.SH",
                    "etf_category": "宽基",
                    "open": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "close": close,
                    "pre_close": close,
                    "volume": 500_000.0,
                    "amount": close * 500_000.0,
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                    "unit_nav": close,
                    "accum_nav": close,
                    "nav_as_of_date": d,
                    "nav_available_date": d,
                    "nav_premium_rate": 0.001 * i,
                    "lagged_premium_rate": 0.001 * i,
                    "fund_shares": 1e8 + t * 1e5 * i,
                    "share_as_of_date": d,
                    "share_change_1d": 1e5 * i,
                    "est_net_flow_cny": 1e5 * i * close,
                    "settlement_cycle": 1,
                    "price_limit_rate": 0.10,
                    "source": "test",
                }
            )
    writer.write_partition(
        "etf_bars_nav_daily", pl.DataFrame(etf_rows), partition_key="2025"
    )

    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    return (
        LakeQueryService(cache=cache, reference_store=ref_store),
        ref_store,
        cat_store,
    )


@pytest.mark.pit
def test_cross_table_eq_fin_macro_future_sentinel_zero_leakage(tmp_path: Path) -> None:
    """Future rows after QueryClock (and same-day FRED) yield identical results."""
    clean_dir = tmp_path / "clean"
    poison_dir = tmp_path / "poison"
    clean_lake, clean_ref, clean_cat = _seed_mini_lake(
        clean_dir, inject_future_sentinel=False
    )
    poison_lake, poison_ref, poison_cat = _seed_mini_lake(
        poison_dir, inject_future_sentinel=True
    )

    clock = QueryClock.post_close(date(2025, 1, 20))
    expr = (
        "mom = ts_pct_change(eq.close, 3);\n"
        "spread = macro.us_10y - macro.cn_10y;\n"
        "cs_zscore(mom + fin.roe_ttm + spread)"
    )
    req = FactorEvaluationRequest(
        expression=expr,
        clock=clock,
        start_date=date(2025, 1, 6),
        end_date=date(2025, 1, 20),
        asset_class="stock",
        holding_period=2,
        n_quantiles=3,
        mask=TradableMaskConfig(
            exclude_st=True,
            exclude_suspended=True,
            min_listing_days=30,
            exclude_one_word_limit=True,
        ),
        preprocess=PreprocessConfig(
            winsorize_mad=True,
            fill_industry_median=True,
            neutralize_industry_size=True,
            standardize=True,
        ),
    )

    clean_svc = FactorLabService(
        panel_builder=FactorPanelBuilder(
            lake_query=clean_lake,
            reference_store=clean_ref,
            catalog_store=clean_cat,
        )
    )
    poison_svc = FactorLabService(
        panel_builder=FactorPanelBuilder(
            lake_query=poison_lake,
            reference_store=poison_ref,
            catalog_store=poison_cat,
        )
    )

    out_clean = clean_svc.evaluate(req)
    out_poison = poison_svc.evaluate(req)

    assert out_clean.diagnostics.n_dates > 0
    assert out_clean.diagnostics.mean_rank_ic == pytest.approx(
        out_poison.diagnostics.mean_rank_ic, abs=1e-12
    )
    assert out_clean.diagnostics.long_only_excess_annual == pytest.approx(
        out_poison.diagnostics.long_only_excess_annual, abs=1e-12
    )
    assert out_clean.diagnostics.latest_date == "2025-01-20"
    assert out_clean.mask_summary.excluded_st > 0
    assert out_clean.mask_summary.excluded_suspended > 0
    assert out_clean.mask_summary.excluded_new_listing > 0
    assert out_clean.mask_summary.excluded_one_word_limit > 0


@pytest.mark.pit
def test_etf_cross_table_future_sentinel_and_combiner_pipeline(tmp_path: Path) -> None:
    """ETF panel honors QueryClock future sentinel and emits Block 2 draft."""
    clean_lake, clean_ref, clean_cat = _seed_mini_lake(
        tmp_path / "clean", inject_future_sentinel=False
    )
    poison_lake, poison_ref, poison_cat = _seed_mini_lake(
        tmp_path / "poison", inject_future_sentinel=True
    )
    clock = QueryClock.post_close(date(2025, 1, 20))

    clean_builder = FactorPanelBuilder(
        lake_query=clean_lake, reference_store=clean_ref, catalog_store=clean_cat
    )
    poison_builder = FactorPanelBuilder(
        lake_query=poison_lake, reference_store=poison_ref, catalog_store=poison_cat
    )

    req = FactorEvaluationRequest(
        expression="ts_slope(log(etf.close), 5) * ts_r2(log(etf.close), 5)",
        clock=clock,
        start_date=date(2025, 1, 8),
        end_date=date(2025, 1, 20),
        asset_class="etf",
        holding_period=2,
        n_quantiles=3,
    )
    res_clean = FactorLabService(panel_builder=clean_builder).evaluate(req)
    res_poison = FactorLabService(panel_builder=poison_builder).evaluate(req)
    assert res_clean.diagnostics.n_dates > 0
    assert res_clean.diagnostics.mean_rank_ic == pytest.approx(
        res_poison.diagnostics.mean_rank_ic, abs=1e-12
    )

    combiner = FactorCombinerService(panel_builder=clean_builder)
    comb_out = combiner.combine(
        FactorCombineRequest(
            factors=(
                FactorCombineItem(
                    name="slope_r2",
                    expression="ts_slope(log(etf.close), 5) * ts_r2(log(etf.close), 5)",
                ),
                FactorCombineItem(name="prem", expression="-etf.nav_premium_rate"),
            ),
            clock=clock,
            start_date=date(2025, 1, 8),
            end_date=date(2025, 1, 20),
            method="equal_weight",
            asset_class="etf",
            holding_period=2,
            n_quantiles=3,
        )
    )
    assert len(comb_out.drop_one) == 2
    assert comb_out.block2_draft.combine_method == "equal_weight"
    assert len(comb_out.block2_draft.factors) == 2


def test_factor_lab_schema_dictionary_and_presets(tmp_path: Path) -> None:
    """Schema dictionary exposes eq/fin/etf/macro fields, operators, & presets."""
    lake, ref_store, cat_store = _seed_mini_lake(tmp_path / "dict")
    svc = FactorLabService(
        panel_builder=FactorPanelBuilder(
            lake_query=lake, reference_store=ref_store, catalog_store=cat_store
        )
    )
    fields, ops = svc.get_schema_dictionary()
    namespaces = {f.namespace for f in fields}
    assert namespaces == {"eq", "fin", "etf", "macro"}
    valid_waves = {
        "Wave 4 (08:45)",
        "Wave 1 (17:30)",
        "Wave 2 (20:15)",
        "Wave 3 (22:15)",
        "Weekly (Sat 07:00)",
        "Monthly (First Sat 04:00)",
    }
    assert {f.wave for f in fields} == valid_waves
    op_names = {o.name for o in ops}
    for required in (
        "ts_slope",
        "ts_r2",
        "ts_skew",
        "ts_zscore",
        "cs_winsorize_mad",
        "cs_fill_industry_median",
        "cs_neutralize",
    ):
        assert required in op_names
    presets = svc.get_presets()
    assert len(presets) == 3


@pytest.mark.pit
def test_qdii_etf_nav_lookahead_and_etf_one_word_limit_mask(tmp_path: Path) -> None:
    """Regressions #2 & #16: QDII future NAV masked; limit-up ETF flagged."""
    lake, ref_store, cat_store = _seed_mini_lake(tmp_path / "qdii")
    d0 = date(2025, 1, 2)
    d1 = date(2025, 1, 3)
    d2 = date(2025, 1, 6)
    etf_df = pl.DataFrame(
        {
            "instrument_id": [9901, 9901, 9901],
            "trade_date": [d0, d1, d2],
            "ticker": ["513100.SH", "513100.SH", "513100.SH"],
            "etf_category": ["QDII", "QDII", "QDII"],
            # On d1: trading (volume=50_000) one-word limit-up at 1.10
            "open": [1.0, 1.10, 1.10],
            "high": [1.0, 1.10, 1.12],
            "low": [1.0, 1.10, 1.09],
            "close": [1.0, 1.10, 1.11],
            "pre_close": [1.0, 1.0, 1.10],
            "volume": [10_000.0, 50_000.0, 50_000.0],
            "amount": [10_000.0, 55_000.0, 55_000.0],
            "adj_factor": [1.0, 1.0, 1.0],
            "adj_status": ["OK", "OK", "OK"],
            "unit_nav": [1.05, 1.15, 1.16],
            "accum_nav": [1.05, 1.15, 1.16],
            "nav_as_of_date": [d0, d1, d2],
            # QDII 2-day lag: d0's NAV only available on d2 (> d0)
            "nav_available_date": [d2, date(2025, 1, 7), date(2025, 1, 8)],
            "nav_premium_rate": [9.99, 8.88, 7.77],
            "lagged_premium_rate": [0.01, 0.02, 0.03],
            "fund_shares": [1e6, 1e6, 1e6],
            "share_as_of_date": [d0, d0, d1],
            "share_change_1d": [0.0, 0.0, 0.0],
            "est_net_flow_cny": [0.0, 0.0, 0.0],
            "settlement_cycle": [0, 0, 0],
            "price_limit_rate": [0.10, 0.10, 0.10],
            "source": ["tushare", "tushare", "tushare"],
        }
    )
    writer = LakePartitionWriter(
        lake_root=tmp_path / "qdii" / "lake", catalog_store=cat_store
    )
    writer.write_partition("etf_bars_nav_daily", etf_df, partition_key="2025")
    lake._cache.invalidate()

    builder = FactorPanelBuilder(
        lake_query=lake, reference_store=ref_store, catalog_store=cat_store
    )
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(date(2025, 1, 15)),
            start_date=d0,
            end_date=d2,
            asset_class="etf",
            instrument_ids=(9901,),
        )
    )
    row_d0 = panel.filter(pl.col("trade_date") == d0).row(0, named=True)
    row_d1 = panel.filter(pl.col("trade_date") == d1).row(0, named=True)
    row_d2 = panel.filter(pl.col("trade_date") == d2).row(0, named=True)
    # Historical QDII NAV with nav_available_date > trade_date must be masked null
    assert row_d0["etf.nav_premium_rate"] is None
    assert row_d0["etf.unit_nav"] is None
    assert row_d0["etf.lagged_premium_rate"] == pytest.approx(0.01)
    # Trading one-word limit-up ETF (volume > 0) must be flagged True
    assert row_d1["is_one_word_limit"] is True
    # d1 opens at its 1.10 limit price; d2 opens at 1.10 against a 1.21 limit.
    assert row_d1["is_open_at_limit_up"] is True
    assert row_d2["is_open_at_limit_up"] is False


@pytest.mark.pit
def test_historical_industry_switch_preserved_and_future_switch_excluded(
    tmp_path: Path,
) -> None:
    """Regression #3: pre-switch industry intervals survive at later clock."""
    lake, ref_store, cat_store = _seed_mini_lake(tmp_path / "ind_hist")
    ind_df = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1],
            "ticker": ["000001.SZ", "000001.SZ", "000001.SZ"],
            "industry_code": ["801780.SI", "801790.SI", "801150.SI"],
            "industry_name": ["银行", "非银金融", "医药生物"],
            "l1_code": ["801780.SI", "801790.SI", "801150.SI"],
            "l1_name": ["银行", "非银金融", "医药生物"],
            "effective_from": [
                date(2024, 1, 1),
                date(2025, 1, 13),
                date(2025, 1, 22),  # future relative to clock=2025-01-20
            ],
            "effective_to": [
                date(2025, 1, 13),
                date(2025, 1, 22),
                None,
            ],
            "is_new": [False, True, True],
        }
    )
    writer = LakePartitionWriter(
        lake_root=tmp_path / "ind_hist" / "lake", catalog_store=cat_store
    )
    writer.write_partition("ref_industry_membership_intervals", ind_df)
    lake._cache.invalidate()

    builder = FactorPanelBuilder(
        lake_query=lake, reference_store=ref_store, catalog_store=cat_store
    )
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(date(2025, 1, 20)),
            start_date=date(2025, 1, 6),
            end_date=date(2025, 1, 20),
            asset_class="stock",
            instrument_ids=(1,),
        )
    )
    pre_switch = panel.filter(pl.col("trade_date") < date(2025, 1, 13))[
        "industry"
    ].to_list()
    post_switch = panel.filter(pl.col("trade_date") >= date(2025, 1, 13))[
        "industry"
    ].to_list()
    assert pre_switch
    assert all(v == "银行" for v in pre_switch)
    assert post_switch
    assert all(v == "非银金融" for v in post_switch)


def test_combiner_let_binding_presets_compile_and_reject_invalid_names(
    tmp_path: Path,
) -> None:
    """Regressions #11 & #17: let-binding presets compile; bad names fail."""
    from ditto_application.exceptions import AppValidationError
    from ditto_features.derived_types import (
        DerivedRole,
        DerivedSpec,
        MaterializationProfile,
    )
    from ditto_features.expression.compiler import ExpressionCompiler

    lake, ref_store, cat_store = _seed_mini_lake(tmp_path / "comb_let")
    builder = FactorPanelBuilder(
        lake_query=lake, reference_store=ref_store, catalog_store=cat_store
    )
    combiner = FactorCombinerService(panel_builder=builder)
    clock = QueryClock.post_close(date(2025, 1, 20))

    # Built-in let-binding expressions sharing the same local binding name `lp`
    out = combiner.combine(
        FactorCombineRequest(
            factors=(
                FactorCombineItem(
                    name="slope_a",
                    expression="lp = log(etf.close); ts_slope(lp, 5) * ts_r2(lp, 5)",
                ),
                FactorCombineItem(
                    name="slope_b",
                    expression="lp = log(etf.close); ts_slope(lp, 3)",
                ),
            ),
            clock=clock,
            start_date=date(2025, 1, 8),
            end_date=date(2025, 1, 20),
            asset_class="etf",
            holding_period=2,
            n_quantiles=3,
        )
    )
    compiled = ExpressionCompiler().get_or_compile(
        DerivedSpec(
            id="factor.combined.test",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression=out.block2_draft.composite_expression,
        )
    )
    assert compiled.analysis.lookback >= 5

    # Duplicate and reserved names must raise AppValidationError (HTTP 422)
    with pytest.raises(AppValidationError, match="duplicate factor name"):
        combiner.combine(
            FactorCombineRequest(
                factors=(
                    FactorCombineItem(name="dup", expression="etf.close"),
                    FactorCombineItem(name="dup", expression="etf.volume"),
                ),
                clock=clock,
                start_date=date(2025, 1, 8),
                end_date=date(2025, 1, 20),
                asset_class="etf",
            )
        )
    with pytest.raises(AppValidationError, match="reserved"):
        combiner.combine(
            FactorCombineRequest(
                factors=(
                    FactorCombineItem(name="composite", expression="etf.close"),
                    FactorCombineItem(name="other", expression="etf.volume"),
                ),
                clock=clock,
                start_date=date(2025, 1, 8),
                end_date=date(2025, 1, 20),
                asset_class="etf",
            )
        )


def test_empty_optional_datasets_and_empty_allowed_boards_and_mask_before_eval(
    tmp_path: Path,
) -> None:
    """Regressions #12, #15, #16, #23: empty tables/boards, mask, ERP."""
    from ditto_application.factor_engine.tradable_mask import (
        TradableMaskConfig,
        apply_tradable_mask,
    )

    lake, ref_store, cat_store = _seed_mini_lake(tmp_path / "edges")
    builder = FactorPanelBuilder(
        lake_query=lake, reference_store=ref_store, catalog_store=cat_store
    )
    svc = FactorLabService(panel_builder=builder)
    clock = QueryClock.post_close(date(2025, 1, 20))

    # Empty optional datasets never raise ColumnNotFoundError
    for expr in (
        "eq.net_amount",
        "eq.winner_rate",
        "eq.margin_buy_balance",
        "eq.pledge_ratio",
    ):
        res = svc.evaluate(
            FactorEvaluationRequest(
                expression=expr,
                clock=clock,
                start_date=date(2025, 1, 8),
                end_date=date(2025, 1, 20),
                asset_class="stock",
                holding_period=2,
                n_quantiles=2,
            )
        )
        assert res.expression == expr

    # Explicit allowed_boards=() excludes all board-tagged rows
    sample = pl.DataFrame({"board": ["MAIN", "CHINEXT"], "is_st": [False, False]})
    _, summary = apply_tradable_mask(sample, TradableMaskConfig(allowed_boards=()))
    assert summary.eligible_rows == 0
    assert summary.excluded_board == 2

    # Mask summary counts strictly cover [start_date, end_date], excluding warmup rows
    out_win = svc.evaluate(
        FactorEvaluationRequest(
            expression="cs_zscore(eq.close)",
            clock=clock,
            start_date=date(2025, 1, 15),
            end_date=date(2025, 1, 20),
            asset_class="stock",
            holding_period=1,
            n_quantiles=2,
        )
    )
    # 6 calendar trading days (Jan 15..20) x 10 stocks = 60 rows (no warmup)
    assert out_win.mask_summary.total_rows == 60

    # Regression #23: missing macro.cn_10y leaves macro.csi300_erp as None
    cn_path = tmp_path / "edges" / "lake" / "macro" / "cn_indicators_pit.parquet"
    if cn_path.exists():
        cn_path.unlink()
    lake._cache.invalidate()
    erp_panel = builder.build_panel(
        PanelBuildRequest(
            clock=clock,
            start_date=date(2025, 1, 10),
            end_date=date(2025, 1, 20),
            asset_class="stock",
            dependencies=("macro.csi300_erp",),
        )
    )
    assert erp_panel["macro.csi300_erp"].null_count() == erp_panel.height


def test_track2_serialization_tearsheet_fee_slippage_and_monotonic_progress(
    tmp_path: Path,
) -> None:
    """Regressions #13, #14, #19: tearsheet JSON, fill slippage, split-safe vol."""
    from datetime import datetime
    from types import MappingProxyType

    import orjson
    from ditto_application.processes.execution._lake_backtest_provider import (
        _enrich_bar_frame,
    )
    from ditto_application.processes.execution.backtest_serialization import (
        serialize_report,
    )
    from ditto_application.processes.execution.fee_statement import build_fee_statement
    from ditto_backtest.audit import ExecutionAuditCollector
    from ditto_backtest.statistics import BacktestReport, build_report
    from ditto_execution.reality import AShareFeeModel
    from ditto_execution.rules import InMemoryRuleProvider
    from ditto_kernel.identity import InstrumentId
    from ditto_kernel.order import OrderSide
    from ditto_kernel.trading import FeeSchedule
    from ditto_portfolio.accounting import AccountView, CashBook, FillEvent

    collector = ExecutionAuditCollector()
    for dt, nav in (
        ("2025-01-02", 100_000.0),
        ("2025-01-03", 102_000.0),
        ("2025-01-06", 99_000.0),
        ("2025-01-07", 103_000.0),
    ):
        collector.record_account_view(
            dt,
            AccountView(
                positions=MappingProxyType({}),
                cash=CashBook(available=nav, settled=nav, frozen=0.0),
                total_value=nav,
                nav=nav,
                exposure=0.0,
            ),
        )
    fee_model = AShareFeeModel()
    sched = FeeSchedule(
        instrument_id=InstrumentId(1),
        as_of_date="2025-01-01",
        commission_rate=0.0003,
        min_commission=5.0,
        stamp_duty_rate=0.0005,
        transfer_fee_rate=0.00001,
    )
    c, s, t = fee_model.components(10.0, 1_000, OrderSide.BUY, sched)
    collector.record_fill(
        FillEvent(
            fill_id="f-1",
            order_id="o-1",
            instrument_id=InstrumentId(1),
            direction=OrderSide.BUY,
            filled_quantity=1_000,
            fill_price=10.0,
            fee=c + s + t,
            slippage=0.025,
            event_time=datetime(2025, 1, 2, 15, 0),
            cumulative_quantity=1_000,
            leaves_quantity=0,
        )
    )
    report: BacktestReport = build_report(
        collector,
        run_id="r-ser",
        initial_cash=100_000.0,
    )
    raw_json, _ = serialize_report(report)
    parsed = orjson.loads(raw_json)
    assert "tearsheet_analytics" in parsed
    assert len(parsed["tearsheet_analytics"]["monthly_returns"]) == 1
    assert "1" in parsed["tearsheet_analytics"]["monthly_returns"][0]["months"]

    provider = InMemoryRuleProvider(
        fee_schedules={InstrumentId(1): [sched]},
    )
    statement = build_fee_statement(
        report,
        provider,
        fee_model,
        {InstrumentId(1): "000001.SZ"},
    )
    assert statement is not None
    fills = statement["fills"]
    assert isinstance(fills, list)
    assert len(fills) == 1
    assert fills[0]["slippage"] == pytest.approx(25.0, abs=1e-9)

    # Regression #19: _enrich_bar_frame computes split-adjusted lagged volatility_20d
    split_df = pl.DataFrame(
        {
            "instrument_id": [1] * 6,
            "trade_date": [
                date(2025, 1, 2),
                date(2025, 1, 3),
                date(2025, 1, 6),
                date(2025, 1, 7),
                date(2025, 1, 8),
                date(2025, 1, 9),
            ],
            "open": [20.0, 20.0, 20.0, 10.0, 10.0, 10.0],
            "high": [20.0, 20.0, 20.0, 10.0, 10.0, 10.0],
            "low": [20.0, 20.0, 20.0, 10.0, 10.0, 10.0],
            "close": [20.0, 20.0, 20.0, 10.0, 10.0, 10.0],
            "pre_close": [20.0, 20.0, 20.0, 10.0, 10.0, 10.0],
            "adj_factor": [1.0, 1.0, 1.0, 2.0, 2.0, 2.0],
            "volume": [1e5] * 6,
            "amount": [2e6] * 6,
        }
    )
    enriched = _enrich_bar_frame(split_df, asset_class="stock", version_id="v1")
    # Lagged day 0 adv_20d is null; post-split volatility_20d stays 0.0
    assert enriched["adv_20d"][0] is None
    assert enriched["volatility_20d"][-1] == pytest.approx(0.0, abs=1e-12)


def test_panel_builder_load_benchmark_returns_and_empty_panel(
    tmp_path: Path,
) -> None:
    """Cover index/ETF/empty benchmark resolution and empty panel short-circuit."""
    lake, ref_store, cat_store = _seed_mini_lake(tmp_path / "bench_lake")
    builder = FactorPanelBuilder(
        lake_query=lake, reference_store=ref_store, catalog_store=cat_store
    )
    clock = QueryClock.post_close(date(2025, 1, 20))

    # Empty panel short-circuit for non-existent instrument
    empty_eq = builder.build_panel(
        PanelBuildRequest(
            clock=clock,
            start_date=date(2025, 1, 6),
            end_date=date(2025, 1, 20),
            asset_class="stock",
            instrument_ids=(999_999,),
        )
    )
    assert empty_eq.is_empty()

    empty_etf = builder.build_panel(
        PanelBuildRequest(
            clock=clock,
            start_date=date(2025, 1, 6),
            end_date=date(2025, 1, 20),
            asset_class="etf",
            instrument_ids=(999_999,),
        )
    )
    assert empty_etf.is_empty()

    # Fallback to etf_daily when index_daily does not contain the benchmark code
    etf_bench = builder.load_benchmark_returns(
        clock=clock,
        benchmark_code="510001.SH",
        start_date=date(2025, 1, 2),
        end_date=date(2025, 1, 20),
        holding_period=2,
        horizons=(1, 2, 5),
    )
    assert not etf_bench.is_empty()
    assert {"trade_date", "benchmark_return", "bench_1", "bench_2", "bench_5"} <= set(
        etf_bench.columns
    )

    # Empty typed schema fallback when neither index_daily nor etf_daily matches
    missing_bench = builder.load_benchmark_returns(
        clock=clock,
        benchmark_code="NO_SUCH_BENCH",
        start_date=date(2025, 1, 2),
        end_date=date(2025, 1, 20),
        holding_period=2,
        horizons=(1, 5),
    )
    assert missing_bench.is_empty()
    assert set(missing_bench.columns) == {
        "trade_date",
        "benchmark_return",
        "bench_1",
        "bench_2",
        "bench_5",
    }

    # Index daily primary match path
    writer = LakePartitionWriter(
        lake_root=tmp_path / "bench_lake" / "lake", catalog_store=cat_store
    )
    idx_df = pl.DataFrame(
        {
            "index_code": ["000300.SH"] * 5,
            "trade_date": [
                date(2025, 1, 2),
                date(2025, 1, 3),
                date(2025, 1, 6),
                date(2025, 1, 7),
                date(2025, 1, 8),
            ],
            "market": ["CN"] * 5,
            "open": [3800.0, 3810.0, 3820.0, 3830.0, 3840.0],
            "high": [3805.0, 3815.0, 3825.0, 3835.0, 3845.0],
            "low": [3795.0, 3805.0, 3815.0, 3825.0, 3835.0],
            "close": [3800.0, 3810.0, 3820.0, 3830.0, 3840.0],
            "pre_close": [3790.0, 3800.0, 3810.0, 3820.0, 3830.0],
            "volume": [1e9] * 5,
            "amount": [1e11] * 5,
            "change_rate": [0.0026] * 5,
        }
    )
    writer.write_partition("idx_bars_daily", idx_df, partition_key="2025")
    lake._cache.invalidate()
    idx_bench = builder.load_benchmark_returns(
        clock=clock,
        benchmark_code="000300.SH",
        start_date=date(2025, 1, 2),
        end_date=date(2025, 1, 8),
        holding_period=2,
        horizons=(1, 2),
    )
    assert len(idx_bench) == 5
    assert idx_bench["benchmark_return"][0] == pytest.approx(
        3820.0 / 3800.0 - 1.0, rel=1e-9
    )


def _write_gapping_index(tmp_path: Path, catalog_store: LakeCatalogStore) -> None:
    """A +0.1%-a-close index whose every open gaps 1% above the previous close."""
    days = [date(2025, 1, 2) + timedelta(days=i) for i in range(30)]
    closes = [3800.0 * 1.001**t for t in range(30)]
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=catalog_store
    )
    writer.write_partition(
        "idx_bars_daily",
        pl.DataFrame(
            {
                "index_code": ["000300.SH"] * 30,
                "trade_date": days,
                "market": ["CN"] * 30,
                "open": [closes[t - 1] * 1.01 if t else closes[0] for t in range(30)],
                "high": [c * 1.01 for c in closes],
                "low": [c * 0.99 for c in closes],
                "close": closes,
                "pre_close": [closes[t - 1] if t else closes[0] for t in range(30)],
                "volume": [1e9] * 30,
                "amount": [1e11] * 30,
                "change_rate": [0.001] * 30,
            }
        ),
        partition_key="2025",
    )


def test_benchmark_measures_an_open_entry_from_the_open(tmp_path: Path) -> None:
    """An open-entry benchmark spans open[t+1] -> close[t+h], like the factor itself."""
    lake, ref_store, cat_store = _seed_mini_lake(tmp_path / "bench_open_lake")
    _write_gapping_index(tmp_path / "bench_open_lake", cat_store)
    lake._cache.invalidate()
    builder = FactorPanelBuilder(
        lake_query=lake, reference_store=ref_store, catalog_store=cat_store
    )
    window: dict[str, Any] = {
        "clock": QueryClock.post_close(date(2025, 1, 20)),
        "benchmark_code": "000300.SH",
        "start_date": date(2025, 1, 2),
        "end_date": date(2025, 1, 20),
        "holding_period": 1,
        "horizons": (1,),
    }
    closes = [3800.0 * 1.001**t for t in range(20)]

    from_close = builder.load_benchmark_returns(**window)
    from_open = builder.load_benchmark_returns(**window, entry_at_next_open=True)

    assert from_close["benchmark_return"][0] == pytest.approx(
        closes[1] / closes[0] - 1.0
    )
    assert from_open["benchmark_return"][0] == pytest.approx(
        closes[1] / (closes[0] * 1.01) - 1.0
    )
    # The last visible session has no next open yet: no return, never a stale one.
    assert from_open["benchmark_return"][-1] is None
    assert from_open["bench_1"][0] == pytest.approx(
        closes[1] / (closes[0] * 1.01) - 1.0
    )


def test_one_day_open_entry_request_is_answered_as_two_sessions_with_its_benchmark(
    tmp_path: Path,
) -> None:
    """1d and 2d open-entry requests are one computation, benchmark included."""
    lake, ref_store, cat_store = _seed_mini_lake(tmp_path / "bench_effective_lake")
    _write_gapping_index(tmp_path / "bench_effective_lake", cat_store)
    lake._cache.invalidate()
    svc = FactorLabService(
        panel_builder=FactorPanelBuilder(
            lake_query=lake, reference_store=ref_store, catalog_store=cat_store
        )
    )

    def evaluate(
        holding_period: int, *, with_benchmark: bool
    ) -> PracticalFactorDiagnostics:
        return svc.evaluate(
            FactorEvaluationRequest(
                expression="eq.close",
                clock=QueryClock.post_close(date(2025, 1, 20)),
                start_date=date(2025, 1, 2),
                end_date=date(2025, 1, 20),
                asset_class="stock",
                holding_period=holding_period,
                n_quantiles=2,
                benchmark_code="000300.SH" if with_benchmark else None,
            )
        ).diagnostics

    one_day = evaluate(1, with_benchmark=True)
    two_day = evaluate(2, with_benchmark=True)

    assert (one_day.holding_period, two_day.holding_period) == (2, 2)
    assert one_day.decay_horizons == two_day.decay_horizons == (2, 5, 10, 20)
    assert one_day.long_only_excess_annual == pytest.approx(
        two_day.long_only_excess_annual
    )
    assert one_day.horizon_decay == two_day.horizon_decay
    # Decay points are benchmark-relative: none equals its universe-relative twin.
    universe = evaluate(1, with_benchmark=False)
    assert [point.horizon for point in universe.horizon_decay] == [2, 5, 10, 20]
    assert any(
        point.long_only_excess_annual != pytest.approx(twin.long_only_excess_annual)
        for point, twin in zip(
            one_day.horizon_decay, universe.horizon_decay, strict=True
        )
    )
    # The benchmark spans the same window as the factor: two closes of +0.1% measured
    # from an open that gaps 1% above the first close, on every date alike.
    open_entry_benchmark_return = 1.001**2 / 1.01 - 1.0
    assert one_day.long_only_excess_annual == pytest.approx(
        one_day.long_only_top_annual_return - open_entry_benchmark_return * 244 / 2
    )
