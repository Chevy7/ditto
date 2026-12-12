"""Unit & PIT future-sentinel tests for the unified Polars in-memory factor engine."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.factor_engine.combiner import (
    FactorCombineItem,
    FactorCombineRequest,
    FactorCombinerService,
)
from ditto_application.factor_engine.panel_builder import (
    FactorPanelBuilder,
)
from ditto_application.factor_engine.pipeline import (
    FactorEvaluationRequest,
    FactorLabService,
    PreprocessConfig,
)
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_kernel.query_clock import QueryClock


def _seed_mini_lake(
    tmp_path: Path, *, inject_future_sentinel: bool = False
) -> tuple[LakeQueryService, StateControlStore]:
    lake_root = tmp_path / "lake"
    state_root = tmp_path / "state"
    store = StateControlStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)

    # 30 trading days in 2025-01..02
    days = [date(2025, 1, 2) + timedelta(days=i) for i in range(30)]
    store.upsert_trading_calendar("SSE", [(d, True) for d in days])
    inst_ids = list(range(1, 11))
    store.upsert_instruments(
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
                    "ts_code": f"0000{i:02d}.SZ",
                    "board": "MAIN" if i <= 8 else "STAR",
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
                    "ts_code": f"0000{i:02d}.SZ",
                    "pe": 15.0 + i,
                    "pe_ttm": 15.0 + i,
                    "pb": 2.0 + 0.1 * i,
                    "ps": 3.0,
                    "ps_ttm": 3.0,
                    "dv_ratio": 0.02,
                    "dv_ttm": 0.02,
                    "total_mv": 1e10 * i,
                    "circ_mv": 5e9 * i,
                    "free_share": 1e8,
                    "turnover_rate_f": 0.02,
                    "volume_ratio": 1.0,
                }
            )
    writer.write_partition("equity_daily", pl.DataFrame(eq_rows), partition_key="2025")
    writer.write_partition(
        "equity_daily_basic", pl.DataFrame(basic_rows), partition_key="2025"
    )

    # Industry membership (half-open [effective_from, effective_to))
    ind_rows = [
        {
            "instrument_id": i,
            "ts_code": f"0000{i:02d}.SZ",
            "industry_code": f"SW{i % 3}",
            "industry_name": ["银行", "电子", "医药"][i % 3],
            "effective_from": date(2020, 1, 1),
            "effective_to": None,
        }
        for i in inst_ids
    ]
    writer.write_partition("ref_industry_member", pl.DataFrame(ind_rows))

    # PIT financial TTM: safe row on 2025-01-05; future sentinel on 2025-01-25
    fin_rows = [
        {
            "instrument_id": i,
            "ts_code": f"0000{i:02d}.SZ",
            "end_date": date(2024, 9, 30),
            "f_ann_date": date(2025, 1, 5),
            "ann_date": date(2025, 1, 5),
            "available_date": date(2025, 1, 5),
            "revenue_q": 1e8,
            "net_profit_q": 1e7,
            "revenue_ttm": 4e8,
            "net_profit_ttm": 4e7,
            "profit_dedt_ttm": 3.5e7,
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
                    "ts_code": f"0000{i:02d}.SZ",
                    "end_date": date(2024, 12, 31),
                    "f_ann_date": date(2025, 1, 25),
                    "ann_date": date(2025, 1, 25),
                    "available_date": date(2025, 1, 25),
                    "revenue_q": 9e12,
                    "net_profit_q": 9e12,
                    "revenue_ttm": 9e12,
                    "net_profit_ttm": 9e12,
                    "profit_dedt_ttm": 9e12,
                    "roe_q": 999.0,
                    "fcff_ttm": 9e12,
                    "roe_ttm": 999.0,
                }
            )
    writer.write_partition("equity_financial_ttm", pl.DataFrame(fin_rows))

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
    writer.write_partition("macro_cn_macro", pl.DataFrame(cn_rows))

    fred_rows = [
        {
            "indicator_code": "us_10y",
            "series_id": "DGS10",
            "obs_date": date(2025, 1, 2),
            "realtime_start": date(2025, 1, 2),
            "realtime_end": None,
            "value": 0.045,
            "need_pit": False,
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
            "need_pit": False,
            "frequency": "daily",
            "unit": "pct",
        },
    ]
    writer.write_partition("macro_us_fred", pl.DataFrame(fred_rows))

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
                    "ts_code": f"51000{i}.SH",
                    "etf_category": "宽基",
                    "open": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "close": close,
                    "pre_close": close,
                    "volume": 500_000.0,
                    "amount": close * 500_000.0,
                    "fund_adj": 1.0,
                    "adj_status": "OK",
                    "unit_nav": close,
                    "accum_nav": close,
                    "nav_as_of_date": d,
                    "nav_available_date": d,
                    "nav_premium_rate": 0.001 * i,
                    "lagged_premium_rate": 0.001 * i,
                    "fund_share": 1e8 + t * 1e5 * i,
                    "share_as_of_date": d,
                    "share_change_1d": 1e5 * i,
                    "est_net_flow_cny": 1e5 * i * close,
                    "settlement_cycle": 1,
                    "limit_pct": 0.10,
                    "source": "test",
                }
            )
    writer.write_partition("etf_daily", pl.DataFrame(etf_rows), partition_key="2025")

    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, control_store=store)
    return LakeQueryService(cache=cache, control_store=store), store


@pytest.mark.pit
def test_cross_table_eq_fin_macro_future_sentinel_zero_leakage(tmp_path: Path) -> None:
    """Future rows after QueryClock (and same-day FRED) yield identical results."""
    clean_dir = tmp_path / "clean"
    poison_dir = tmp_path / "poison"
    clean_lake, clean_store = _seed_mini_lake(clean_dir, inject_future_sentinel=False)
    poison_lake, poison_store = _seed_mini_lake(poison_dir, inject_future_sentinel=True)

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
            lake_query=clean_lake, control_store=clean_store
        )
    )
    poison_svc = FactorLabService(
        panel_builder=FactorPanelBuilder(
            lake_query=poison_lake, control_store=poison_store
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
    clean_lake, clean_store = _seed_mini_lake(
        tmp_path / "clean", inject_future_sentinel=False
    )
    poison_lake, poison_store = _seed_mini_lake(
        tmp_path / "poison", inject_future_sentinel=True
    )
    clock = QueryClock.post_close(date(2025, 1, 20))

    clean_builder = FactorPanelBuilder(lake_query=clean_lake, control_store=clean_store)
    poison_builder = FactorPanelBuilder(
        lake_query=poison_lake, control_store=poison_store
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
    lake, store = _seed_mini_lake(tmp_path / "dict")
    svc = FactorLabService(
        panel_builder=FactorPanelBuilder(lake_query=lake, control_store=store)
    )
    fields, ops = svc.get_schema_dictionary()
    namespaces = {f.namespace for f in fields}
    assert namespaces == {"eq", "fin", "etf", "macro"}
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
