"""Unit and PIT tests for real 4-quadrant macro regime series in Factor Lab."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter, LakeWriteOptions
from ditto_data.reference.store import ReferenceStore
from ditto_features.panel.macro_regime import (
    MacroRegimeDimension,
    build_macro_regime_series,
)
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_features.panel.pipeline import (
    FactorEvaluationRequest,
    FactorLabService,
)
from ditto_features.panel.tradable_mask import TradableMaskConfig
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _seed_macro_lake(
    root: Path, *, include_macro: bool = True
) -> tuple[LakeQueryService, ReferenceStore, LakeCatalogStore, list[date]]:
    state_dir = root / "state"
    lake_dir = root / "lake"
    ref_store = ReferenceStore(state_dir)
    cat_store = LakeCatalogStore(state_dir)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_dir)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)

    days: list[date] = []
    cur = date(2024, 1, 2)
    while len(days) < 80:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])

    n_stocks = 10
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=i,
                vendor_code=f"6000{i:02d}.SH",
                ticker=f"6000{i:02d}",
                name=f"Stock{i}",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2020, 1, 1),
                is_active=True,
            )
            for i in range(1, n_stocks + 1)
        ]
        + [
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
                list_date=date(2005, 1, 1),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=400001,
                vendor_code="CN_BOND_YIELD_10Y",
                ticker="CN_BOND_YIELD_10Y",
                name="中国10年期国债收益率",
                asset_class="rate",
                exchange="CGB",
                list_date=date(2005, 1, 1),
                is_active=True,
            ),
        ]
    )

    rng = np.random.default_rng(1234)
    eq_rows: list[dict[str, object]] = []
    for i in range(1, n_stocks + 1):
        px = 10.0 + float(i)
        for t_idx, d in enumerate(days):
            # First half broad rally (strong breadth), second half broad selloff (weak)
            drift = 0.012 if t_idx < 40 else -0.012
            ret = drift + float(rng.normal(0.0, 0.004))
            pre = px
            px = max(1.0, px * (1.0 + ret))
            eq_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "open": pre,
                    "high": max(pre, px) * 1.01,
                    "low": min(pre, px) * 0.99,
                    "close": px,
                    "pre_close": pre,
                    "volume": 1_000_000.0,
                    "amount": px * 1_000_000.0,
                    "adj_factor": 1.0,
                    "up_limit": round(pre * 1.1, 2),
                    "down_limit": round(pre * 0.9, 2),
                    "limit_rule": "10pct",
                    "is_suspended": False,
                    "adj_status": "OK",
                }
            )
    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2024")

    if include_macro:
        # Index daily: low vol first half (~8% ann), high vol second half (~39% ann)
        idx_rows: list[dict[str, object]] = []
        idx_px = 3500.0
        for t_idx, d in enumerate(days):
            prev_px = idx_px
            if t_idx < 40:
                step = 0.003 if t_idx % 2 == 0 else -0.0025
            else:
                step = 0.028 if t_idx % 2 == 0 else -0.026
            idx_px = max(500.0, idx_px * (1.0 + step))
            idx_rows.append(
                {
                    "instrument_id": 300001,
                    "trade_date": d,
                    "open": prev_px,
                    "high": max(prev_px, idx_px) * 1.005,
                    "low": min(prev_px, idx_px) * 0.995,
                    "close": idx_px,
                    "pre_close": prev_px,
                    "volume": 1e9,
                    "amount": 1e11,
                    "change_rate": step,
                }
            )
        writer.write_partition(
            "idx_bar_daily", pl.DataFrame(idx_rows), partition_key="2024"
        )

        # Index valuation + CN 10Y yield -> high ERP early (~6.8%), low later (~2.2%)
        val_rows = [
            {
                "instrument_id": 300001,
                "trade_date": d,
                "available_date": (
                    days[t_idx + 1] if t_idx + 1 < len(days) else d + timedelta(days=1)
                ),
                "total_market_cap": 5e13,
                "float_market_cap": 3e13,
                "pe": 11.0 if t_idx < 40 else 22.0,
                "pe_ttm": 11.0 if t_idx < 40 else 22.0,
                "pb": 1.3 if t_idx < 40 else 2.2,
                "turnover_rate": 0.008,
            }
            for t_idx, d in enumerate(days)
        ]
        writer.write_dataset_frame("idx_valuation_daily", pl.DataFrame(val_rows))

        cn_rows = [
            {
                "instrument_id": 400001,
                "trade_date": d,
                "yield_rate": 2.3,  # percent -> normalized to 0.023
            }
            for d in days
        ]
        writer.write_partition("rate_cn_yield_daily", pl.DataFrame(cn_rows))

        # FRED WALCL expanding first half, contracting second half
        fred_rows: list[dict[str, object]] = []
        for t_idx, d in enumerate(days):
            walcl_m = (
                7_500_000.0 + t_idx * 15_000.0
                if t_idx < 40
                else 8_100_000.0 - (t_idx - 40) * 20_000.0
            )
            for code, sid, val, unit in (
                ("US_FED_WALCL", "WALCL", walcl_m, "Millions of Dollars"),
                ("US_TGA", "WTREGEN", 500_000.0, "Millions of Dollars"),
                ("US_RRP", "RRPONTSYD", 400.0, "Billions of Dollars"),
            ):
                fred_rows.append(
                    {
                        "indicator_code": code,
                        "series_id": sid,
                        "obs_date": d,
                        "available_date": d + timedelta(days=1),
                        "realtime_start": d,
                        "value": val,
                        "is_pit_revised": False,
                        "frequency": "D",
                        "unit": unit,
                    }
                )
        writer.write_partition("macro_us_indicator_vintages", pl.DataFrame(fred_rows))

    return lake_query, ref_store, cat_store, days


@pytest.mark.parametrize(
    ("dimension", "expected_subset"),
    [
        ("erp", {"erp_high", "erp_low"}),
        ("net_liquidity", {"liquidity_expanding", "liquidity_contracting"}),
        ("breadth", {"breadth_strong", "breadth_weak"}),
        ("volatility", {"vol_low", "vol_high"}),
    ],
)
def test_macro_regime_series_all_four_dimensions_produce_real_regimes(
    tmp_path: Path,
    dimension: MacroRegimeDimension,
    expected_subset: set[str],
) -> None:
    lake_query, ref_store, cat_store, days = _seed_macro_lake(
        tmp_path, include_macro=True
    )
    clock = QueryClock.post_close(days[-1])
    res = build_macro_regime_series(
        lake_query,
        clock=clock,
        start_date=days[10],
        end_date=days[-1],
        dimension=dimension,
    )
    assert res.fallback_reason is None
    assert not res.frame.is_empty()
    observed = set(res.frame["regime"].unique().to_list())
    assert expected_subset.issubset(observed)

    # Wire through FactorLabService.evaluate
    svc = FactorLabService(
        panel_builder=FactorPanelBuilder(
            lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
        )
    )
    out = svc.evaluate(
        FactorEvaluationRequest(
            expression="ts_pct_change(eq.close, 5)",
            clock=clock,
            start_date=days[10],
            end_date=days[-1],
            mask=TradableMaskConfig(min_listing_days=0, min_adv_20d=0.0),
            holding_period=5,
            n_quantiles=3,
            regime_dimension=dimension,
        )
    )
    assert out.diagnostics.regime_source == "macro_quadrant"
    assert out.diagnostics.regime_dimension == dimension
    assert out.diagnostics.regime_fallback_reason is None
    assert len(out.diagnostics.regime_ic) >= 2


def test_factor_lab_discloses_fallback_when_macro_tables_absent(tmp_path: Path) -> None:
    lake_query, ref_store, cat_store, days = _seed_macro_lake(
        tmp_path, include_macro=False
    )
    clock = QueryClock.post_close(days[-1])
    svc = FactorLabService(
        panel_builder=FactorPanelBuilder(
            lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
        )
    )
    out = svc.evaluate(
        FactorEvaluationRequest(
            expression="ts_pct_change(eq.close, 5)",
            clock=clock,
            start_date=days[10],
            end_date=days[-1],
            mask=TradableMaskConfig(min_listing_days=0, min_adv_20d=0.0),
            holding_period=5,
            n_quantiles=3,
            regime_dimension="erp",
        )
    )
    assert out.diagnostics.regime_source == "return_20d_fallback"
    assert out.diagnostics.regime_dimension == "erp"
    assert out.diagnostics.regime_fallback_reason is not None
    assert "erp" in out.diagnostics.regime_fallback_reason
    assert len(out.diagnostics.regime_ic) >= 1


@pytest.mark.pit
def test_macro_regime_series_pit_future_sentinel_invariance(tmp_path: Path) -> None:
    """Mutating macro tables after clock cannot alter regimes on or before clock."""
    lake_query, _ref_store, cat_store, days = _seed_macro_lake(
        tmp_path, include_macro=True
    )
    cutoff = days[55]
    clock = QueryClock.post_close(cutoff)

    base = build_macro_regime_series(
        lake_query,
        clock=clock,
        start_date=days[10],
        end_date=cutoff,
        dimension="erp",
    )
    assert base.fallback_reason is None

    # Rewrite index_valuation with extreme values strictly after cutoff
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    val_df = lake_query.query(
        "idx_valuation_daily", clock=QueryClock.post_close(days[-1])
    ).with_columns(
        pl.when(pl.col("trade_date") > cutoff)
        .then(pl.lit(1000.0))
        .otherwise(pl.col("pe_ttm"))
        .alias("pe_ttm")
    )
    writer.write_dataset_frame(
        "idx_valuation_daily",
        val_df,
        options=LakeWriteOptions(allow_historical_rewrite=True),
    )

    after = build_macro_regime_series(
        lake_query,
        clock=clock,
        start_date=days[10],
        end_date=cutoff,
        dimension="erp",
    )
    assert base.frame.to_dicts() == after.frame.to_dicts()
