"""Integration tests for local-228 Z3 single-track async backtests & v1 retirement."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import polars as pl
import pytest
from dishka.integrations.fastapi import setup_dishka
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.api.routes import backtest_run_routes
from ditto_apps.cli.main import app as cli_app
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.jobs.flows.backtest import execute_workbench_backtest
from ditto_apps.middleware import configure_exception_handlers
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
    SQLitePool,
    SystemSettings,
)
from typer.testing import CliRunner


def _build_trading_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _seed_etf_lake(state_root: Path) -> list[date]:
    """Seed deterministic Lake v2 ETF bars & trading calendar for 2024."""
    lake_dir = state_root / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)

    days = _build_trading_days(date(2024, 1, 2), 65)
    open_set = set(days)
    cal_rows: list[tuple[date, bool]] = []
    cur_cal = date(2024, 1, 1)
    while cur_cal <= days[-1] + timedelta(days=15):
        cal_rows.append(
            (
                cur_cal,
                cur_cal in open_set or (cur_cal > days[-1] and cur_cal.weekday() < 5),
            )
        )
        cur_cal += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_rows)

    etfs = (
        (2_001_001, "510300.SH", "510300", "沪深300ETF", 0.0025),
        (2_001_002, "510500.SH", "510500", "中证500ETF", 0.0040),
        (2_001_003, "159915.SZ", "159915", "创业板ETF", -0.0015),
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=iid,
                ts_code=ts_code,
                ticker=ticker,
                name=name,
                asset_class="etf",
                exchange="SSE" if ts_code.endswith(".SH") else "SZSE",
                list_date=date(2015, 1, 1),
                is_active=True,
                etf_category="equity_broad",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            )
            for iid, ts_code, ticker, name, _drift in etfs
        ]
    )

    bar_rows: list[dict[str, object]] = []
    for iid, _ts, _tk, _nm, drift in etfs:
        px = 3.50 + (iid % 10) * 0.4
        for idx, d in enumerate(days):
            pre_close = round(px, 3)
            step = drift if (idx // 10) % 2 == 0 else -drift * 0.4
            close = round(max(0.5, pre_close * (1.0 + step)), 3)
            open_p = round(max(0.5, pre_close * (1.0 + step * 0.5)), 3)
            high = round(max(open_p, close) * 1.008, 3)
            low = round(min(open_p, close) * 0.992, 3)
            vol = 8_000_000.0
            bar_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": d,
                    "open": open_p,
                    "high": high,
                    "low": low,
                    "close": close,
                    "pre_close": pre_close,
                    "volume": vol,
                    "amount": round(close * vol, 2),
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                }
            )
            px = close
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(bar_rows, infer_schema_length=None),
        partition_key="2024",
    )
    return days


def _etf_strategy_payload(strategy_id: str, *, name: str) -> dict[str, object]:
    return {
        "strategy_id": strategy_id,
        "name": name,
        "universe": {
            "asset_class": "etf",
            "exclude_st": False,
            "exclude_suspended": True,
            "min_listing_days": 20,
            "exclude_one_word_limit": False,
            "min_adv_20d": 0.0,
        },
        "alpha": {
            "factors": [
                {
                    "name": "mom10",
                    "expression": "ts_pct_change(etf.close, 10)",
                    "weight": 1.0,
                    "direction": "desc",
                }
            ],
            "holding_period": 5,
            "top_k": 2,
        },
        "regime": {"macro_regime_filter": "none"},
        "allocation": {
            "allocation_method": "equal_weight",
            "rebalance_freq": "weekly",
            "cash_target": 0.0,
            "max_single_weight": 0.60,
            "min_weight": 0.0,
            "enter_rank": 2,
            "exit_rank": 2,
        },
        "execution": {
            "price_mode": "next_open",
            "commission_rate": 0.0002,
            "stamp_duty_rate": 0.0,
            "transfer_fee_rate": 0.0,
            "base_slippage_bps": 1.0,
            "impact_model": "square_root",
            "impact_y": 0.25,
            "max_adv_participation": 0.05,
        },
    }


@asynccontextmanager
async def _open_z3_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[
    tuple[httpx.AsyncClient, list[date], Path, list[asyncio.Future[Any]]]
]:
    config = tmp_path / "config"
    state = tmp_path / "state"
    cache = tmp_path / "cache"
    logs = tmp_path / "logs"
    for d in (config, state, cache, logs):
        d.mkdir(parents=True, exist_ok=True)

    fake_sha = "c" * 40
    for k, v in {
        "ENVIRONMENT": "testing",
        "DITTO_ENVIRONMENT": "testing",
        "DITTO_CONFIG_ROOT": str(config),
        "DITTO_STATE_ROOT": str(state),
        "DITTO_CACHE_ROOT": str(cache),
        "DITTO_LOG_DIR": str(logs),
        "DITTO_WORKSTATION_SQLITE_PATH": str(
            state / "workstation" / "workstation.sqlite"
        ),
        "DITTO_GIT_SHA": fake_sha,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)

    days = _seed_etf_lake(state)
    pending: list[asyncio.Future[Any]] = []
    container = make_async_app_container()
    app = create_openapi_app(include_debug=False)
    setup_dishka(container=container, app=app)
    configure_exception_handlers(app)
    app.state.runtime_paths = RuntimePaths(
        config_root=config, state_root=state, cache_root=cache
    )
    app.state.runtime_initialized = True
    app.state.build_metadata = BuildMetadata(
        product_version="0.1.0",
        git_sha=fake_sha,
        api_contract_version="v1",
        api_contract_sha256="d" * 64,
    )
    app.state.settings = Settings(
        system=SystemSettings(environment=Environment.TESTING),
        observability=ObservabilitySettings(),
    )

    def _tracked_submit(run_id: str) -> None:
        loop = asyncio.get_running_loop()
        fut = loop.run_in_executor(
            None,
            lambda: execute_workbench_backtest(run_id, in_subprocess=False),
        )
        pending.append(fut)

    monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", _tracked_submit)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            yield client, days, state, pending
    finally:
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await container.close()


@pytest.mark.asyncio
async def test_z3_async_backtest_runs_parity_idempotency_and_zero_legacy_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E3 main example & invariants: 5-block parity, idempotency, zero compat DB."""
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        # 1. Create Draft 5-block StrategySpec in workstation.sqlite
        created = await client.post(
            "/api/v1/strategies",
            json=_etf_strategy_payload("etf_mom_z3", name="宽基ETF动量轮动Z3"),
        )
        assert created.status_code == 201, created.text

        start_s = days[15].isoformat()
        end_s = days[-1].isoformat()

        # 2. Submit async POST /api/v1/backtests/runs with Idempotency-Key on Draft
        req_body = {
            "strategy_id": "etf_mom_z3",
            "start_date": start_s,
            "end_date": end_s,
            "as_of_date": end_s,
            "initial_cash": 1_000_000.0,
        }
        headers = {"Idempotency-Key": "z3-idem-etf-001"}
        sub1 = await client.post(
            "/api/v1/backtests/runs", json=req_body, headers=headers
        )
        assert sub1.status_code == 202, sub1.text
        run_id = sub1.json()["data"]["run_id"]

        # Wait for worker completion
        await asyncio.gather(*pending)
        pending.clear()

        # Replay identical Idempotency-Key -> same run_id, no duplicate trial count
        sub2 = await client.post(
            "/api/v1/backtests/runs", json=req_body, headers=headers
        )
        assert sub2.status_code == 202, sub2.text
        assert sub2.json()["data"]["run_id"] == run_id
        if pending:
            await asyncio.gather(*pending)
            pending.clear()

        run_detail = await client.get(f"/api/v1/backtests/runs/{run_id}")
        assert run_detail.status_code == 200, run_detail.text
        run_data = run_detail.json()["data"]
        assert run_data["status"] == "completed"
        assert run_data["engine_track"] == "track2"

        async_nav_res = await client.get(f"/api/v1/backtests/runs/{run_id}/nav")
        assert async_nav_res.status_code == 200, async_nav_res.text
        async_nav = [
            (pt["trade_date"], pt["nav"]) for pt in async_nav_res.json()["data"]
        ]
        assert len(async_nav) > 0

        async_rep_res = await client.get(f"/api/v1/backtests/runs/{run_id}/report")
        assert async_rep_res.status_code == 200, async_rep_res.text
        async_rep = async_rep_res.json()["data"]

        async_trades_res = await client.get(f"/api/v1/backtests/runs/{run_id}/trades")
        assert async_trades_res.status_code == 200, async_trades_res.text

        # 3. Trigger Strategy Studio full-backtest with same params -> 0 error parity
        studio_res = await client.post(
            "/api/v1/strategies/etf_mom_z3/full-backtest",
            json={
                "start_date": start_s,
                "end_date": end_s,
                "as_of_date": end_s,
                "initial_cash": 1_000_000.0,
                "include_walk_forward": False,
                "include_capacity_curve": False,
            },
        )
        assert studio_res.status_code == 200, studio_res.text
        studio_data = studio_res.json()["data"]
        studio_nav = [(pt[0], pt[1]) for pt in studio_data["screen"]["nav_series"]]
        assert async_nav == studio_nav
        assert async_rep["final_nav"] == studio_data["final_nav"]

        # 4. DSR trial deduplication invariant: only 1 dedup row for this spec+window
        pool = SQLitePool(
            str(state / "workstation" / "workstation.sqlite"), read_only=True
        )
        try:
            conn = pool.get_connection()
            dedup_cnt = conn.execute(
                "SELECT COUNT(*) FROM strategy_trial_dedup WHERE strategy_family = ?",
                ("etf_mom_z3",),
            ).fetchone()[0]
            assert dedup_cnt == 1
        finally:
            pool.close_all()

        # 5. Zero _legacy_pre219_compat.sqlite anywhere under state_root
        assert not (state / "runtime" / "_legacy_pre219_compat.sqlite").exists()
        sqlite_files = sorted(
            p.relative_to(state).as_posix() for p in state.rglob("*.sqlite")
        )
        assert sqlite_files == [
            "catalog/lake_catalog.sqlite",
            "reference/reference.sqlite",
            "workstation/workstation.sqlite",
        ]


@pytest.mark.asyncio
async def test_z3_boundaries_missing_strategy_404_and_retired_endpoints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E3 adjacent boundaries: 404 unknown strategy/retired route, 422 v1 fields."""
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, _state, _pending):
        # Missing strategy_id -> 404 NotFoundError with SCREAMING_SNAKE_CASE error_code
        missing = await client.post(
            "/api/v1/backtests/runs",
            json={
                "strategy_id": "seed_etf_industry_rotation",
                "start_date": days[10].isoformat(),
                "end_date": days[30].isoformat(),
                "initial_cash": 500_000.0,
            },
        )
        assert missing.status_code == 404, missing.text
        err_code = missing.json().get("error_code", "")
        assert err_code == err_code.upper()
        assert "_" in err_code

        # Retired GET /api/v1/backtests/historical-coverage -> 404
        retired_cov = await client.get(
            "/api/v1/backtests/historical-coverage",
            params={"strategy_id": "any", "strategy_version": 1},
        )
        assert retired_cov.status_code == 404

        # Legacy v1 request fields rejected at boundary (422)
        legacy_field = await client.post(
            "/api/v1/backtests/runs",
            json={
                "strategy_id": "any",
                "start_date": days[10].isoformat(),
                "end_date": days[30].isoformat(),
                "historical_reconstruction": True,
            },
        )
        assert legacy_field.status_code == 422


def test_z3_retired_cli_commands_and_v1_shadow_modules_absent() -> None:
    """E3 CLI & module retirement: old ops commands and 4 v1 subsystems gone."""
    runner = CliRunner()
    for retired_subcmd in ("factor-materialize", "verify-publications"):
        res = runner.invoke(cli_app, ["ops", retired_subcmd, "--help"])
        assert res.exit_code != 0

    for retired_mod in (
        "ditto_execution.storage.sqlite.broker_events",
        "ditto_features.materialization",
        "ditto_features.services.derived_catalog_service",
        "ditto_features.storage.sqlite.derived",
        "ditto_application.processes.materialization.orchestrator",
        "ditto_data.lineage",
        "ditto_application.processes.execution.backtest_lineage",
        "ditto_application.queries.publication_verification",
        "ditto_strategy.services.strategy_catalog_service",
        "ditto_strategy.storage.sqlite.strategy_spec_store",
        "ditto_application.builders.service_factory",
        "ditto_application.processes.execution.factor_bridge",
        "ditto_application.contracts.published_history",
    ):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(retired_mod)

    foundation = importlib.import_module("ditto_platform.foundation")
    assert not hasattr(foundation, "LegacyCompatDatabase")
