"""Unit and PIT tests for CNE6-Lite neutralization_mode in Factor Lab pipeline."""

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
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_features.panel.pipeline import (
    FactorEvaluationRequest,
    FactorLabService,
    PreprocessConfig,
    apply_factor_preprocessing,
)
from ditto_features.panel.tradable_mask import TradableMaskConfig
from ditto_features.risk_estimation.cne6_lite import (
    CNE6_STYLE_COLUMNS,
    CNE6LiteConfig,
    compute_cne6_lite_exposures,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _build_panel_df(n_days: int = 70, n_stocks: int = 24) -> pl.DataFrame:
    rng = np.random.default_rng(77)
    days: list[date] = []
    cur = date(2024, 1, 2)
    while len(days) < n_days:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)

    industries = ("银行", "电子", "医药生物", "机械设备")
    rows: list[dict[str, object]] = []
    for i in range(1, n_stocks + 1):
        ind = industries[(i - 1) % len(industries)]
        px = 10.0 + i
        drift = 0.0008 * ((i % 6) - 2.5)
        vol = 0.01 + 0.015 * ((i % 4) / 3.0)
        mv0 = 3e9 * (1.2 ** (i % 8))
        for d in days:
            ret = drift + float(rng.normal(0.0, vol))
            px = max(1.0, px * (1.0 + ret))
            mv = mv0 * (px / (10.0 + i))
            turn = 0.01 + 0.005 * (i % 5)
            rows.append(
                {
                    "trade_date": d,
                    "instrument_id": i,
                    "adj_close": px,
                    "circ_mv": mv,
                    "eq.log_circ_mv": float(np.log(mv)),
                    "industry": ind,
                    "pb": 1.5 + 0.3 * (i % 6),
                    "pe_ttm": 12.0 + 2.5 * (i % 7),
                    "turnover_rate_f": turn,
                    "amount": mv * turn,
                    "__tradable_mask__": True,
                }
            )
    return pl.DataFrame(rows)


def test_preprocess_config_neutralization_mode_backward_compat_and_cne6_lite() -> None:
    panel = _build_panel_df(n_days=70, n_stocks=24)
    cfg_small = CNE6LiteConfig(
        beta_window=30,
        min_beta_obs=10,
        momentum_window=35,
        momentum_skip=5,
        min_momentum_obs=10,
        vol_window=30,
        liq_short_window=10,
        liq_long_window=20,
        min_cross_section=8,
    )
    exps = compute_cne6_lite_exposures(panel, config=cfg_small)
    # Build factor loaded heavily on beta + momentum + size + noise
    rng = np.random.default_rng(11)
    panel_f = exps.with_columns(
        (
            1.5 * pl.col("cne6_size")
            + 2.0 * pl.col("cne6_beta")
            + 1.8 * pl.col("cne6_momentum")
            + pl.Series("_eps", rng.normal(0.0, 0.5, size=exps.height))
        ).alias("factor_value")
    )

    assert PreprocessConfig().resolved_neutralization_mode == "none"
    assert (
        PreprocessConfig(neutralize_industry_size=True).resolved_neutralization_mode
        == "industry_size"
    )
    assert (
        PreprocessConfig(neutralization_mode="cne6_lite").resolved_neutralization_mode
        == "cne6_lite"
    )

    # Backward compatibility: legacy bool matches explicit industry_size mode exactly
    out_legacy = apply_factor_preprocessing(
        panel_f,
        config=PreprocessConfig(
            winsorize_mad=False,
            fill_industry_median=False,
            neutralize_industry_size=True,
            standardize=True,
        ),
    )
    out_explicit = apply_factor_preprocessing(
        panel_f,
        config=PreprocessConfig(
            winsorize_mad=False,
            fill_industry_median=False,
            neutralization_mode="industry_size",
            standardize=True,
        ),
    )
    np.testing.assert_allclose(
        out_legacy["factor_value"].to_numpy(),
        out_explicit["factor_value"].to_numpy(),
        rtol=0.0,
        atol=1e-12,
    )

    # CNE6-Lite strips all 6 styles, unlike industry_size which leaves beta/momentum
    out_cne6 = apply_factor_preprocessing(
        panel_f,
        config=PreprocessConfig(
            winsorize_mad=False,
            fill_industry_median=False,
            neutralization_mode="cne6_lite",
            standardize=False,
        ),
    )
    last_day = out_cne6["trade_date"].max()
    cs_cne6 = out_cne6.filter(pl.col("trade_date") == last_day)
    cs_is = out_explicit.filter(pl.col("trade_date") == last_day)
    w = np.sqrt(cs_cne6["circ_mv"].to_numpy())
    y_cne6 = cs_cne6["factor_value"].to_numpy()
    for col in CNE6_STYLE_COLUMNS:
        assert abs(float(np.sum(w * cs_cne6[col].to_numpy() * y_cne6))) < 1e-8

    # Industry+size alone still leaves substantial beta/momentum correlation
    beta_corr_is = abs(
        float(
            np.corrcoef(
                cs_is["factor_value"].to_numpy(), cs_is["cne6_beta"].to_numpy()
            )[0, 1]
        )
    )
    assert beta_corr_is > 0.3


@pytest.mark.pit
def test_factor_lab_cne6_lite_neutralization_pit_future_sentinel(
    tmp_path: Path,
) -> None:
    """FactorLabService with neutralization_mode='cne6_lite' obeys QueryClock PIT."""
    state_dir = tmp_path / "state"
    lake_dir = tmp_path / "lake"
    ref_store = ReferenceStore(state_dir)
    cat_store = LakeCatalogStore(state_dir)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_dir)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)

    days: list[date] = []
    cur = date(2024, 1, 2)
    while len(days) < 85:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])

    n_stocks = 16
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
            )
        ]
    )

    rng = np.random.default_rng(2025)
    eq_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []
    idx_rows: list[dict[str, object]] = []
    idx_px = 3500.0
    for d in days:
        prev_idx = idx_px
        idx_px *= 1.0 + float(rng.normal(0.0003, 0.01))
        idx_rows.append(
            {
                "instrument_id": 300001,
                "trade_date": d,
                "open": prev_idx,
                "high": max(prev_idx, idx_px) * 1.005,
                "low": min(prev_idx, idx_px) * 0.995,
                "close": idx_px,
                "pre_close": prev_idx,
                "volume": 1e9,
                "amount": 1e11,
                "change_rate": idx_px / prev_idx - 1.0,
            }
        )

    for i in range(1, n_stocks + 1):
        px = 10.0 + i
        for d in days:
            ret = float(rng.normal(0.0004 * (i - 8), 0.015))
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
            basic_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "pe": 10.0 + i,
                    "pe_ttm": 10.0 + i,
                    "pb": 1.2 + 0.2 * i,
                    "ps": 2.0,
                    "ps_ttm": 2.0,
                    "dividend_yield": 0.02,
                    "dividend_yield_ttm": 0.02,
                    "total_market_cap": 6_000_000_000.0 * i,
                    "float_market_cap": 5_000_000_000.0 * i,
                    "free_float_shares": 500_000_000.0,
                    "free_float_turnover_rate": 0.01 + 0.002 * i,
                    "volume_ratio": 1.0,
                }
            )
        ind_rows.append(
            {
                "taxonomy": "sw_pit",
                "instrument_id": i,
                "l1_code": "SW_A" if i <= 8 else "SW_B",
                "raw_effective_from": date(2020, 1, 1),
                "effective_from": date(2020, 1, 1),
                "effective_to": date(9999, 12, 31),
                "available_date": date(2020, 1, 1),
            }
        )

    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2024")
    writer.write_partition(
        "eq_valuation_daily", pl.DataFrame(basic_rows), partition_key="2024"
    )
    writer.write_partition("ref_industry_intervals", pl.DataFrame(ind_rows))
    writer.write_partition(
        "idx_bar_daily", pl.DataFrame(idx_rows), partition_key="2024"
    )

    cutoff = days[69]
    start_d = days[30]
    svc = FactorLabService(
        panel_builder=FactorPanelBuilder(
            lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
        )
    )
    req = FactorEvaluationRequest(
        expression="ts_pct_change(eq.close, 5)",
        clock=QueryClock.post_close(cutoff),
        start_date=start_d,
        end_date=cutoff,
        mask=TradableMaskConfig(min_listing_days=0, min_adv_20d=0.0),
        preprocess=PreprocessConfig(neutralization_mode="cne6_lite"),
        holding_period=5,
        n_quantiles=4,
    )
    out_before = svc.evaluate(req)
    assert out_before.diagnostics.n_dates > 0

    # Poison future rows strictly after cutoff and re-evaluate at the same QueryClock
    poisoned_eq_df = pl.DataFrame(eq_rows).with_columns(
        pl.when(pl.col("trade_date") > cutoff)
        .then(pl.col("close") * 50.0)
        .otherwise(pl.col("close"))
        .alias("close")
    )
    from ditto_data.lake.writer import LakeWriteOptions

    writer.write_partition(
        "eq_bar_daily",
        poisoned_eq_df,
        partition_key="2024",
        options=LakeWriteOptions(allow_historical_rewrite=True),
    )
    out_after = svc.evaluate(req)
    assert out_after.diagnostics.mean_rank_ic == pytest.approx(
        out_before.diagnostics.mean_rank_ic, abs=1e-12
    )
    assert out_after.diagnostics.ic_ir == pytest.approx(
        out_before.diagnostics.ic_ir, abs=1e-12
    )
