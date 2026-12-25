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
        (2_001_001, "510300.SH", "510300", "沪深300ETF", 0.0025, date(2015, 1, 1)),
        (2_001_002, "510500.SH", "510500", "中证500ETF", 0.0040, date(2015, 1, 1)),
        (2_001_003, "159915.SZ", "159915", "创业板ETF", -0.0015, days[22]),
    )
    ref_store.upsert_instruments(
        [
            *(
                InstrumentMasterRow(
                    instrument_id=iid,
                    ts_code=ts_code,
                    ticker=ticker,
                    name=name,
                    asset_class="etf",
                    exchange="SSE" if ts_code.endswith(".SH") else "SZSE",
                    list_date=list_d,
                    is_active=True,
                    etf_category="equity_broad",
                    settlement_cycle=1,
                    price_limit_rate=0.10,
                    nav_lag_days=0,
                )
                for iid, ts_code, ticker, name, _drift, list_d in etfs
            ),
            InstrumentMasterRow(
                instrument_id=3_000_300,
                ts_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
                list_date=date(2005, 4, 8),
                is_active=True,
            ),
        ]
    )

    bar_rows: list[dict[str, object]] = []
    for iid, _ts, _tk, _nm, drift, _list_d in etfs:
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
    idx_rows: list[dict[str, object]] = []
    idx_px = 3500.0
    for idx, d in enumerate(days):
        pre_c = round(idx_px, 2)
        step = 0.0018 if (idx // 8) % 2 == 0 else -0.0009
        cls_c = round(pre_c * (1.0 + step), 2)
        idx_rows.append(
            {
                "instrument_id": 3_000_300,
                "trade_date": d,
                "open": pre_c,
                "high": round(max(pre_c, cls_c) * 1.004, 2),
                "low": round(min(pre_c, cls_c) * 0.996, 2),
                "close": cls_c,
                "pre_close": pre_c,
                "change_rate": round((cls_c - pre_c) / pre_c, 6),
                "volume": 50_000_000.0,
                "amount": round(cls_c * 50_000_000.0, 2),
            }
        )
        idx_px = cls_c
    writer.write_partition(
        "idx_bar_daily",
        pl.DataFrame(idx_rows, infer_schema_length=None),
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


def _assert_only_three_sqlites(state: Path) -> None:
    assert not (state / "runtime" / "_legacy_pre219_compat.sqlite").exists()
    sqlite_files = sorted(
        p.relative_to(state).as_posix() for p in state.rglob("*.sqlite")
    )
    assert sqlite_files == [
        "catalog/lake_catalog.sqlite",
        "reference/reference.sqlite",
        "workstation/workstation.sqlite",
    ]


def _assert_single_run_and_dedup(state: Path, strategy_id: str) -> None:
    pool = SQLitePool(str(state / "workstation" / "workstation.sqlite"), read_only=True)
    try:
        conn = pool.get_connection()
        run_cnt = conn.execute(
            "SELECT COUNT(*) FROM backtest_run WHERE strategy_id = ?",
            (strategy_id,),
        ).fetchone()[0]
        dedup_cnt = conn.execute(
            "SELECT COUNT(*) FROM strategy_trial_dedup WHERE strategy_family = ?",
            (strategy_id,),
        ).fetchone()[0]
        assert run_cnt == 1
        assert dedup_cnt == 1
    finally:
        pool.close_all()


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
            "phase": "POST_CLOSE",
            "initial_cash": 1_000_000.0,
            "cost_config": {
                "commission_rate": 0.0002,
                "commission_min": 0.0,
                "stamp_duty_rate": 0.0,
                "slippage_bps": 1.0,
                "impact_model": "square_root",
            },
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

        _assert_single_run_and_dedup(state, "etf_mom_z3")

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
        assert async_rep["rebalance_freq"] == "weekly"
        assert async_rep["tearsheet_analytics"] is not None

        async_trades_res = await client.get(f"/api/v1/backtests/runs/{run_id}/trades")
        assert async_trades_res.status_code == 200, async_trades_res.text
        assert len(async_trades_res.json()["data"]) > 0

        bench_res = await client.get(f"/api/v1/backtests/runs/{run_id}/benchmark")
        assert bench_res.status_code == 200, bench_res.text
        bench_data = bench_res.json()["data"]
        assert len(bench_data["dates"]) == len(async_nav)
        assert len(bench_data["navs"]) == len(async_nav)
        assert bench_data["benchmark_return"] is not None

        req_view_res = await client.get(f"/api/v1/backtests/runs/{run_id}/request")
        assert req_view_res.status_code == 200, req_view_res.text
        req_view = req_view_res.json()["data"]
        assert req_view["rerun_available"] is True
        part_summary = req_view["participation_summary"]
        assert part_summary is not None
        assert "eligible" in part_summary["statuses"]
        assert {"not_listed", "outside_universe"} & set(part_summary["statuses"])
        part_res = await client.get(
            f"/api/v1/backtests/runs/{run_id}/participation",
            params={"identity": part_summary["identity"]},
        )
        assert part_res.status_code == 200, part_res.text
        part_items = part_res.json()["data"]["items"]
        assert len(part_items) > 0
        assert {item["status"] for item in part_items} <= {
            "eligible",
            "not_listed",
            "outside_universe",
        }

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

        # 4. Mutate Draft v1 in place, then rerun original run via /retry ->
        # child run executes the pinned original StrategySpec snapshot (0 drift)!
        mutated_payload = _etf_strategy_payload(
            "etf_mom_z3", name="宽基ETF动量已改草稿"
        )
        mutated_payload.pop("strategy_id", None)
        mutated_payload["alpha"] = {
            "factors": [
                {
                    "name": "rev5",
                    "expression": "-ts_pct_change(etf.close, 5)",
                    "weight": 1.0,
                    "direction": "desc",
                }
            ],
            "holding_period": 5,
            "top_k": 1,
        }
        upd = await client.put("/api/v1/strategies/etf_mom_z3", json=mutated_payload)
        assert upd.status_code == 200, upd.text
        retry_res = await client.post(f"/api/v1/backtests/runs/{run_id}/retry")
        assert retry_res.status_code == 202, retry_res.text
        child_id = retry_res.json()["data"]["run_id"]
        await asyncio.gather(*pending)
        pending.clear()
        child_nav_res = await client.get(f"/api/v1/backtests/runs/{child_id}/nav")
        assert child_nav_res.status_code == 200, child_nav_res.text
        child_nav = [
            (pt["trade_date"], pt["nav"]) for pt in child_nav_res.json()["data"]
        ]
        assert child_nav == async_nav

        # 5. Zero _legacy_pre219_compat.sqlite anywhere under state_root
        _assert_only_three_sqlites(state)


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

        # Extreme/malformed dates return 422 RFC 9457 field errors (never 500)
        for bad_payload in (
            {
                "strategy_id": "any",
                "start_date": "0001-01-01",
                "end_date": "0001-01-01",
                "phase": "PRE_OPEN",
            },
            {
                "strategy_id": "any",
                "start_date": "20240102",
                "end_date": "2024-12-31",
            },
            {
                "strategy_id": "any",
                "start_date": days[10].isoformat(),
                "end_date": days[30].isoformat(),
                "as_of_date": 0,
            },
        ):
            bad_res = await client.post("/api/v1/backtests/runs", json=bad_payload)
            assert bad_res.status_code == 422, bad_res.text
            assert len(bad_res.json().get("errors", [])) >= 1


@pytest.mark.asyncio
async def test_z3_cancel_zero_dsr_pollution_rollback_replay_and_g2_purge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancel skips DSR trial recording; dispatch failure recovers; G2 purges legacy."""
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        created = await client.post(
            "/api/v1/strategies",
            json=_etf_strategy_payload("etf_cancel_z3", name="取消与回滚验证"),
        )
        assert created.status_code == 201, created.text
        start_s, end_s = days[15].isoformat(), days[-1].isoformat()

        # 1. Hold worker execution, cancel before worker runs -> 0 DSR dedup rows
        held_runs: list[str] = []
        orig_submit = backtest_run_routes.submit_backtest_flow
        monkeypatch.setattr(
            backtest_run_routes, "submit_backtest_flow", held_runs.append
        )
        sub_cancel = await client.post(
            "/api/v1/backtests/runs",
            json={
                "strategy_id": "etf_cancel_z3",
                "start_date": start_s,
                "end_date": end_s,
                "phase": "PRE_OPEN",
            },
        )
        assert sub_cancel.status_code == 202
        cancel_id = sub_cancel.json()["data"]["run_id"]
        c_res = await client.post(f"/api/v1/backtests/runs/{cancel_id}/cancel")
        assert c_res.status_code == 200
        execute_workbench_backtest(cancel_id, in_subprocess=False)

        # Also exercise mid-run cooperative EngineLoop cancellation -> _post_process:
        from dataclasses import replace as dc_replace

        from ditto_application.processes.strategy.spec_resolution import (
            resolve_strategy_spec,
        )
        from ditto_application.processes.strategy.track2_runner import (
            Track2RunRequest,
            run_strategy_track2,
        )
        from ditto_apps.registry.contexts.strategy import create_strategy_bundle

        with create_strategy_bundle() as bundle:
            assert bundle.run_service is not None
            run_svc = bundle.run_service
            spec_c = resolve_strategy_spec(
                bundle.strategy_store, strategy_id="etf_cancel_z3"
            )
            mid_id = "mid-cancel-z3"
            cancel_opts = dc_replace(
                bundle.backtest_services,
                on_stage=lambda stage, _pct: (
                    run_svc.mark_cancelled(mid_id)
                    if stage == "computing_signals"
                    else None
                ),
            )
            run_strategy_track2(
                Track2RunRequest(
                    spec=spec_c,
                    start_date=days[15],
                    end_date=days[-1],
                    as_of_date=days[-1],
                    initial_cash=1_000_000.0,
                    run_id=mid_id,
                ),
                lake_market=bundle.lake_market,
                dual_speed=bundle.dual_speed,
                backtest_services=cancel_opts,
            )
            mid_rec = run_svc.get_run(mid_id)
            assert mid_rec is not None
            assert mid_rec.status == "cancelled"

        pool = SQLitePool(
            str(state / "workstation" / "workstation.sqlite"), read_only=False
        )
        try:
            conn = pool.get_connection()
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM strategy_trial_dedup "
                    "WHERE strategy_family = ?",
                    ("etf_cancel_z3",),
                ).fetchone()[0]
                == 0
            )
            # Seed 2 legacy pre-5-block backtest_run rows (engine_track absent) for G2
            conn.execute(
                "INSERT INTO backtest_run "
                "(run_id, strategy_id, strategy_version, mode, status, config_json) "
                "VALUES ('leg-1', 'old-v1', 1, 'backtest', 'completed', '{}'), "
                "('leg-2', 'old-v1', 1, 'backtest', 'failed', NULL)"
            )
            conn.commit()
        finally:
            pool.close_all()

        # 2. Simulate transient worker-dispatch failure on Idempotency-Key K-recover,
        # then restore submitter and replay K-recover -> recovers and completes!
        def _boom(_run_id: str) -> None:
            raise RuntimeError("transient subprocess pool error")

        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", _boom)
        idem_body = {
            "strategy_id": "etf_cancel_z3",
            "start_date": start_s,
            "end_date": end_s,
            "phase": "PRE_OPEN",
        }
        boom_res = await client.post(
            "/api/v1/backtests/runs",
            json=idem_body,
            headers={"Idempotency-Key": "z3-recover-001"},
        )
        assert boom_res.status_code == 500
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", orig_submit)
        replayed = await client.post(
            "/api/v1/backtests/runs",
            json=idem_body,
            headers={"Idempotency-Key": "z3-recover-001"},
        )
        assert replayed.status_code == 202
        rec_id = replayed.json()["data"]["run_id"]
        await asyncio.gather(*pending)
        pending.clear()
        rec_detail = await client.get(f"/api/v1/backtests/runs/{rec_id}")
        assert rec_detail.json()["data"]["status"] == "completed"
        rec_nav = (await client.get(f"/api/v1/backtests/runs/{rec_id}/nav")).json()[
            "data"
        ]
        # PRE_OPEN(end_s) strictly excludes end_s session!
        assert all(pt["trade_date"] < end_s for pt in rec_nav)

        # 3. G2 CLI purge removes the 2 legacy rows while preserving Track 2 runs
        runner = CliRunner()
        purge_res = runner.invoke(
            cli_app,
            [
                "ops",
                "purge-legacy-backtest-runs",
                "--state-root",
                str(state),
                "--yes",
            ],
        )
        assert purge_res.exit_code == 0, purge_res.output
        ro_pool = SQLitePool(
            str(state / "workstation" / "workstation.sqlite"), read_only=True
        )
        try:
            conn = ro_pool.get_connection()
            rem_ids = {
                r[0] for r in conn.execute("SELECT run_id FROM backtest_run").fetchall()
            }
            assert "leg-1" not in rem_ids
            assert "leg-2" not in rem_ids
            assert rec_id in rem_ids
        finally:
            ro_pool.close_all()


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
