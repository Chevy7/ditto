"""FastAPI ASGI integration tests for Stage N4A Backend."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from dishka.integrations.fastapi import setup_dishka
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.openapi_contract import create_openapi_app
from ditto_apps.registry.container import make_async_app_container
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    Environment,
    ObservabilitySettings,
    Settings,
    SystemSettings,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _write_yearly_partitions(
    writer: LakePartitionWriter,
    dataset: str,
    rows: list[dict[str, object]],
) -> None:
    for year in (2024, 2025):
        subset = [
            r
            for r in rows
            if isinstance(r["trade_date"], date) and r["trade_date"].year == year
        ]
        if subset:
            writer.write_partition(
                dataset, pl.DataFrame(subset), partition_key=str(year)
            )


def _seed_n4a_reference_and_macro(
    writer: LakePartitionWriter,
    *,
    days: list[date],
    ind_rows: list[dict[str, object]],
    n_stocks: int,
) -> None:
    writer.write_partition(
        "ref_industry_intervals", pl.DataFrame(ind_rows), partition_key="all"
    )
    writer.write_partition(
        "idx_constituent_weight_monthly",
        pl.DataFrame(
            [
                {
                    "index_instrument_id": 300300,
                    "instrument_id": i,
                    "obs_date": days[0],
                    "available_date": days[0],
                    "weight": 1.0 / float(n_stocks),
                }
                for i in range(1, n_stocks + 1)
            ]
        ),
        partition_key="2024",
    )
    writer.write_dataset_frame(
        "idx_valuation_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 300300,
                    "trade_date": d,
                    "available_date": d,
                    "total_market_cap": 5e13,
                    "float_market_cap": 3e13,
                    "pe": 11.5 if idx < 42 else 21.0,
                    "pe_ttm": 11.5 if idx < 42 else 21.0,
                    "pb": 1.3,
                    "turnover_rate": 0.008,
                }
                for idx, d in enumerate(days)
            ]
        ),
    )
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 400001,
                    "trade_date": d,
                    "yield_rate": 0.022,
                }
                for d in days
            ]
        ),
    )


def _seed_n4a_lake(state_root: Path) -> list[date]:
    lake_dir = state_root / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)

    # 85 trading days spanning late 2024 into early 2025 for multi-year annual IC matrix
    days: list[date] = []
    cur = date(2024, 10, 15)
    while len(days) < 85:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])

    n_stocks = 12
    industries = ("银行", "电子", "医药生物")
    ref_store.upsert_instruments(
        [
            *[
                InstrumentMasterRow(
                    instrument_id=i,
                    vendor_code=f"6001{i:02d}.SH",
                    ticker=f"6001{i:02d}",
                    name=f"N4Stock{i}",
                    asset_class="stock",
                    exchange="SSE",
                    board="MAIN",
                    list_date=date(2020, 1, 1),
                    is_active=True,
                )
                for i in range(1, n_stocks + 1)
            ],
            InstrumentMasterRow(
                instrument_id=300300,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=400001,
                vendor_code="CN_BOND_YIELD_10Y",
                ticker="CN_BOND_YIELD_10Y",
                name="中国10年期国债收益率",
                asset_class="rate",
                exchange="CGB",
                is_active=True,
            ),
        ]
    )

    rng = np.random.default_rng(202504)
    mkt_rets = rng.normal(0.0005, 0.012, size=len(days))
    idx_rows: list[dict[str, object]] = []
    idx_px = 3600.0
    for t_idx, d in enumerate(days):
        prev_idx = idx_px
        idx_px = max(1000.0, idx_px * (1.0 + float(mkt_rets[t_idx])))
        idx_rows.append(
            {
                "instrument_id": 300300,
                "trade_date": d,
                "open": prev_idx,
                "high": max(prev_idx, idx_px) * 1.005,
                "low": min(prev_idx, idx_px) * 0.995,
                "close": idx_px,
                "pre_close": prev_idx,
                "volume": 2e9,
                "amount": 2e11,
                "change_rate": float(mkt_rets[t_idx]),
            }
        )

    eq_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []
    for i in range(1, n_stocks + 1):
        beta_i = 0.6 + 0.1 * i
        # Make stock 1 and stock 2 move closely together for Top-1 correlated pair
        px = 12.0 + float(i)
        shared_shock = mkt_rets * 1.4 if i in (1, 2) else mkt_rets * beta_i
        for t_idx, d in enumerate(days):
            noise_scale = 0.0015 if i in (1, 2) else 0.014
            ret = float(shared_shock[t_idx]) + float(
                rng.normal(0.0003 * (i - 6), noise_scale)
            )
            pre = px
            px = max(1.0, px * (1.0 + ret))
            # Deliberately small ADV for stock 1 (2M) vs large ADV for stock 3 (100M)
            adv_base = (
                2_000_000.0 if i == 1 else (100_000_000.0 if i == 3 else 20_000_000.0)
            )
            # The rolling window must never reach further back for a missing day.
            if (i == 2 and d == days[-1]) or (i == 3 and d in days[-20:-1]):
                adv_base = 0.0
            vol = adv_base / px
            eq_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "open": round(pre, 4),
                    "high": round(max(pre, px) * 1.01, 4),
                    "low": round(min(pre, px) * 0.99, 4),
                    "close": round(px, 4),
                    "pre_close": round(pre, 4),
                    "volume": round(vol, 2),
                    "amount": round(adv_base, 2),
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
                    "pe": 10.0 + 1.5 * i,
                    "pe_ttm": 10.0 + 1.5 * i,
                    "pb": 1.2 + 0.25 * i,
                    "ps": 2.0,
                    "ps_ttm": 2.0,
                    "dividend_yield": 0.02,
                    "dividend_yield_ttm": 0.02,
                    "total_market_cap": 6_000_000_000.0 * i,
                    "float_market_cap": 5_000_000_000.0 * i,
                    "free_float_shares": 400_000_000.0,
                    "free_float_turnover_rate": 0.008 + 0.002 * i,
                    "volume_ratio": 1.0,
                }
            )
        ind_rows.append(
            {
                "taxonomy": "sw_2021",
                "instrument_id": i,
                "l1_code": f"SW_{(i - 1) % len(industries)}",
                "raw_effective_from": date(2020, 1, 1),
                "effective_from": date(2020, 1, 1),
                "effective_to": date(9999, 12, 31),
                "available_date": date(2020, 1, 1),
            }
        )

    _write_yearly_partitions(writer, "eq_bar_daily", eq_rows)
    _write_yearly_partitions(writer, "eq_valuation_daily", basic_rows)
    _write_yearly_partitions(writer, "idx_bar_daily", idx_rows)
    _seed_n4a_reference_and_macro(
        writer, days=days, ind_rows=ind_rows, n_stocks=n_stocks
    )
    return days


@pytest.fixture
def n4a_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, list[date]]]:
    config = tmp_path / "config"
    state = tmp_path / "state_root"
    cache = tmp_path / "cache"
    logs = tmp_path / "logs"
    for p in (config, state, cache, logs):
        p.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(config))
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(cache))
    monkeypatch.setenv("DITTO_LOG_DIR", str(logs))
    monkeypatch.delenv("SQLITE_PATH", raising=False)
    monkeypatch.setenv(
        "DITTO_WORKSTATION_SQLITE_PATH",
        str(state / "workstation" / "workstation.sqlite"),
    )
    monkeypatch.setenv("TUSHARE_HTTP_BASE_URL", "http://127.0.0.1:9/disabled")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    days = _seed_n4a_lake(state)

    container = make_async_app_container()

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            await container.close()

    app = create_openapi_app(include_debug=False)
    app.router.lifespan_context = _lifespan
    setup_dishka(container=container, app=app)
    app.state.runtime_paths = RuntimePaths(
        config_root=config, state_root=state, cache_root=cache
    )
    app.state.runtime_initialized = True
    app.state.build_metadata = BuildMetadata(
        product_version="0.1.0",
        git_sha="a" * 40,
        api_contract_version="v1",
        api_contract_sha256="b" * 64,
    )
    app.state.settings = Settings(
        system=SystemSettings(environment=Environment.TESTING),
        observability=ObservabilitySettings(),
    )

    with TestClient(app) as client:
        yield client, days


def _seed_manual_n4a_account(client: TestClient, days: list[date]) -> None:
    assert (
        client.post(
            "/api/v1/portfolio/accounts",
            json={
                "account_id": "manual-n4a",
                "name": "Manual N4A",
                "opened_at": f"{days[0].isoformat()}T09:00:00+08:00",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/v1/portfolio/accounts/manual-n4a/events",
            headers={"Idempotency-Key": "n4a-open"},
            json={
                "event_type": "opening_cash",
                "trade_date": days[30].isoformat(),
                "settlement_date": days[30].isoformat(),
                "actor": "tester",
                "gross_amount": "1500000",
                "net_cash": "1500000",
            },
        ).status_code
        == 201
    )
    for idx, (iid, qty, price) in enumerate(
        ((1, "30000", "13.00"), (2, "20000", "14.00"), (3, "20000", "15.00"))
    ):
        gross = float(qty) * float(price)
        r_buy = client.post(
            "/api/v1/portfolio/accounts/manual-n4a/events",
            headers={"Idempotency-Key": f"n4a-buy-{idx}"},
            json={
                "event_type": "buy",
                "trade_date": days[30].isoformat(),
                "settlement_date": days[31].isoformat(),
                "actor": "tester",
                "instrument_id": iid,
                "quantity": qty,
                "price": price,
                "gross_amount": f"{gross:.2f}",
                "fees": "50.00",
                "tax": "0.00",
                "net_cash": f"{-(gross + 50.0):.2f}",
            },
        )
        assert r_buy.status_code == 201, r_buy.text


def test_n4a_factor_lab_cne6_sota_and_rolling_ridge_asgi(
    n4a_client: tuple[TestClient, list[date]],
) -> None:
    client, days = n4a_client

    # 1. Factor Lab Evaluate: CNE6-Lite + FM NW HAC + Annual IC + Macro ERP Regime
    r_eval = client.post(
        "/api/v1/research/factors/evaluate",
        json={
            "expression": "ts_pct_change(eq.close, 5)",
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
            "asset_class": "stock",
            "holding_period": 5,
            "n_quantiles": 4,
            "regime_dimension": "erp",
            "mask": {"min_listing_days": 0, "min_adv_20d": 0},
            "preprocess": {"neutralization_mode": "cne6_lite"},
        },
    )
    assert r_eval.status_code == 200, r_eval.text
    eval_data = r_eval.json()["data"]
    assert eval_data["fama_macbeth"] is not None
    assert eval_data["fama_macbeth"]["periods"] > 10
    assert eval_data["fama_macbeth"]["nw_lags"] >= 4
    years = [row["year"] for row in eval_data["annual_ic_matrix"]]
    assert years == [2024, 2025]
    assert eval_data["regime_source"] == "macro_quadrant"
    assert eval_data["regime_dimension"] == "erp"
    assert eval_data["regime_fallback_reason"] is None

    # 2. Factor Lab Combine: Walk-Forward Rolling Ridge
    r_comb = client.post(
        "/api/v1/research/factors/combine",
        json={
            "factors": [
                {"name": "mom5", "expression": "ts_pct_change(eq.close, 5)"},
                {"name": "mom10", "expression": "ts_pct_change(eq.close, 10)"},
            ],
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
            "method": "rolling_ridge",
            "holding_period": 5,
            "n_quantiles": 4,
            "ridge_train_window": 25,
            "ridge_rebalance_step": 10,
            "mask": {"min_listing_days": 0, "min_adv_20d": 0},
        },
    )
    assert r_comb.status_code == 200, r_comb.text
    comb_data = r_comb.json()["data"]
    assert comb_data["method"] == "rolling_ridge"
    assert len(comb_data["rolling_weights"]) >= 2
    assert comb_data["block2_draft"]["combine_method"] == "rolling_ridge"


def test_n4a_review_style_and_risk_scenario_recompute_asgi(
    n4a_client: tuple[TestClient, list[date]],
) -> None:
    client, days = n4a_client
    _seed_manual_n4a_account(client, days)

    # 1. Review Cockpit 6-style Carino Attribution closure
    r_cockpit = client.get(
        "/api/v1/portfolio/reviews/cockpit",
        params={
            "account_id": "manual-n4a",
            "start_date": days[40].isoformat(),
            "end_date": days[-1].isoformat(),
            "benchmark_code": "000300.SH",
        },
    )
    assert r_cockpit.status_code == 200, r_cockpit.text
    sa = r_cockpit.json()["data"]["style_attribution"]
    assert sa is not None
    assert sa["periods_count"] > 10
    assert len(sa["styles"]) == 6
    assert sa["residual_error"] <= 1e-10
    total_attr = (
        sa["industry_contribution"]
        + sa["style_total_contribution"]
        + sa["specific_contribution"]
    )
    assert total_attr == pytest.approx(sa["excess_return"], abs=1e-9)

    # 2. Risk Overview: 120d correlation matrix (top pair 1-2) & 10% ADV liquidity
    pre = client.get(
        "/api/v1/portfolio/risk/overview",
        params={
            "account_id": "manual-n4a",
            "as_of_date": days[-1].isoformat(),
            "phase": "PRE_OPEN",
        },
    )
    assert pre.status_code == 200, pre.text
    assert pre.json()["data"]["as_of_date"] == days[-1].isoformat()
    assert pre.json()["data"]["phase"] == "PRE_OPEN"

    r_risk = client.get(
        "/api/v1/portfolio/risk/overview",
        params={"account_id": "manual-n4a", "as_of_date": days[-1].isoformat()},
    )
    assert r_risk.status_code == 200, r_risk.text
    risk_data = r_risk.json()["data"]
    simulated = risk_data["current_holdings_simulated_120d_risk"]
    assert (
        simulated["sample_days"]
        == len(simulated["daily_return_rates"])
        == len(days) - 1
    )
    assert simulated["min_days"] == 2
    assert simulated["adjustment_min_days"] == 20
    assert risk_data["scenario_var_status"] == "uncomputed"

    corr = risk_data["correlation_matrix_120d"]
    assert corr is not None
    assert len(corr["symbols"]) == 3
    assert corr["overlap_days"][0][1] == 84
    assert len(corr["top_pairs"]) >= 1
    top_pair_ids = {
        corr["top_pairs"][0]["instrument_id_a"],
        corr["top_pairs"][0]["instrument_id_b"],
    }
    assert top_pair_ids == {1, 2}
    assert corr["top_pairs"][0]["correlation"] > 0.90

    liq = risk_data["liquidity_days_to_liquidate"]
    assert liq is not None
    assert liq["participation_rate"] == pytest.approx(0.10)
    assert liq["portfolio_max_days"] > 1.0  # stock 1 has ~400k+ / (0.10 * 2M) >= 1.5d
    assert len(liq["holdings"]) == 3
    assert {
        row["instrument_id"]: row["adv_sample_days"] for row in liq["holdings"]
    } == {1: 20, 2: 19, 3: 1}
    assert len(liq["by_industry"]) == 3

    # 3. On-demand Scenario Covariance VaR Recompute (CNE6-Lite + Ledoit-Wolf)
    r_scen = client.post(
        "/api/v1/portfolio/risk/scenario-recompute",
        json={
            "account_id": "manual-n4a",
            "as_of_date": days[-1].isoformat(),
            "trades": [
                {"instrument_id": 1, "side": "buy", "weight_delta": 0.20},
            ],
            "covariance_method": "cne6_lite",
        },
    )
    assert r_scen.status_code == 200, r_scen.text
    scen = r_scen.json()["data"]
    assert scen["window_days"] == 120
    assert 5 <= scen["sample_days"] < len(days)
    assert scen["covariance_min_days"] == 5
    assert len(scen["beta_samples"]) == 3
    for sample in scen["beta_samples"]:
        assert sample["min_days"] == 10
        assert sample["ticker"]
        assert sample["overlap_days"] == len(days) - 1
        assert sample["reason"] is None
    assert scen["status"] == "computed"
    assert scen["covariance_method_used"] == "cne6_lite"
    assert scen["min_covariance_eigenvalue"] > 0.0
    assert scen["baseline"]["var_95_daily_rate"] < 0.0
    assert scen["scenario"]["var_95_daily_rate"] < scen["baseline"]["var_95_daily_rate"]
    assert scen["delta_var_95_daily_rate"] < 0.0
    assert len(scen["scenario"]["stress_shocks"]) == 3

    bounded = client.post(
        "/api/v1/portfolio/risk/scenario-recompute",
        json={
            "account_id": "manual-n4a",
            "as_of_date": days[-1].isoformat(),
            "window_days": 60,
            "target_weights": {"1": 0.75},
            "covariance_method": "cne6_lite",
        },
    )
    assert bounded.status_code == 200
    shorter = bounded.json()["data"]
    assert shorter["sample_days"] == 60
    assert {s["overlap_days"] for s in shorter["beta_samples"]} == {60}
    # Explicit target_weights + ledoit_wolf method
    r_lw = client.post(
        "/api/v1/portfolio/risk/scenario-recompute",
        json={
            "account_id": "manual-n4a",
            "as_of_date": days[-1].isoformat(),
            "target_weights": {"1": 0.25, "3": 0.25},
            "covariance_method": "ledoit_wolf",
        },
    )
    assert r_lw.status_code == 200, r_lw.text
    lw_data = r_lw.json()["data"]
    assert lw_data["status"] == "computed"
    assert lw_data["covariance_method_used"] == "ledoit_wolf"
    assert lw_data["scenario"]["cash_weight"] == pytest.approx(0.50, abs=0.001)
    assert lw_data["min_covariance_eigenvalue"] > 0.0

    # Verify operation_id registered cleanly in OpenAPI schema
    assert isinstance(client.app, FastAPI)
    schema = client.app.openapi()
    post_op = schema["paths"]["/api/v1/portfolio/risk/scenario-recompute"]["post"]
    assert post_op["operationId"] == "portfolio_risk_scenario_recompute"
