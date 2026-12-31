"""Integration tests for local-228 Z3 single-track async backtests & v1 retirement."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import math
import multiprocessing
import os
import shutil
import sqlite3
import threading
from collections.abc import AsyncGenerator, Sequence
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from statistics import NormalDist, stdev
from time import monotonic
from typing import Any

import httpx
import polars as pl
import pytest
from dishka.integrations.fastapi import setup_dishka
from ditto_application.exceptions import AppCommandError, AppErrorCategory
from ditto_application.processes.execution.backtest_process import BacktestService
from ditto_application.processes.strategy.rerun import SavedRerun, Track2RerunEvidence
from ditto_apps.api.app_metadata import BuildMetadata
from ditto_apps.api.routes import backtest_run_routes
from ditto_apps.cli.main import app as cli_app
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.jobs import subprocess_executor
from ditto_apps.jobs.flows import backtest as backtest_flow
from ditto_apps.jobs.flows.backtest import execute_workbench_backtest
from ditto_apps.jobs.subprocess_executor import BoundedSubprocessExecutor
from ditto_apps.middleware import configure_exception_handlers
from ditto_apps.openapi_contract import create_openapi_app
from ditto_apps.registry.container import make_async_app_container
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.layout import get_lake_dataset_spec
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_features.panel.external_signals import ExternalSignalRegistryService
from ditto_features.panel.panel_builder import panel_reference_inputs
from ditto_features.storage.sqlite.custom_factors import SQLiteExternalAlphaSignalStore
from ditto_kernel.reference import (
    ETFProfileRow,
    FuturesProductRow,
    InstrumentMasterRow,
    TaxonomySectorRow,
)
from ditto_platform.foundation import (
    Environment,
    ObservabilitySettings,
    Settings,
    SQLitePool,
    SystemSettings,
)
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.services.strategy_artifact_service import StrategyArtifactService
from ditto_strategy.services.strategy_run_service import StrategyRunLifecycleStore
from ditto_strategy.storage.sqlite.strategy_run_store import SQLiteStrategyRunWriter
from ditto_strategy.storage.sqlite.trial_counter import SQLiteStrategyTrialCounterStore
from ditto_strategy.trial_counter import (
    TrialDedupEntry,
    TrialRecordBatchResult,
    TrialScope,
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


def _seed_etf_lake(
    state_root: Path, *, day_count: int = 65, starting_price: float = 3.50
) -> list[date]:
    """Seed deterministic ETF bars and matching trading sessions starting in 2024."""
    lake_dir = state_root / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)

    days = _build_trading_days(date(2024, 1, 2), day_count)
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
                    vendor_code=ts_code,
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
                vendor_code="000300.SH",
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
        px = starting_price + (iid % 10) * 0.4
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
    writer.write_yearly_frame(
        "etf_bar_daily",
        pl.DataFrame(bar_rows, infer_schema_length=None),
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
    writer.write_yearly_frame(
        "idx_bar_daily",
        pl.DataFrame(idx_rows, infer_schema_length=None),
    )
    return days


def _etf_strategy_payload(
    strategy_id: str,
    *,
    name: str,
    only: list[int] | None = None,
    external: bool = False,
) -> dict[str, object]:
    return {
        "strategy_id": strategy_id,
        "name": name,
        "universe": {
            "asset_class": "etf",
            **({"instrument_ids": only} if only is not None else {}),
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
                    "expression": "cs_zscore(ext.csv_alpha)"
                    if external
                    else "ts_pct_change(etf.close, 10)",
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
    *,
    day_count: int = 65,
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

    days = _seed_etf_lake(state, day_count=day_count)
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

    loop = asyncio.get_running_loop()

    def _start_job(run_id: str) -> None:
        fut = loop.run_in_executor(
            None,
            lambda: execute_workbench_backtest(run_id, in_subprocess=False),
        )
        pending.append(fut)

    def _tracked_submit(run_id: str) -> None:
        loop.call_soon_threadsafe(_start_job, run_id)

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
async def test_studio_input_refusal_is_definitive_before_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, _pending):
        assert (await client.get("/api/v1/strategies")).status_code == 200
        signal = await asyncio.to_thread(_register_external_alpha, state, days)
        created = await client.post(
            "/api/v1/strategies",
            json=_etf_strategy_payload("refusal", name="输入未就绪", external=True),
        )
        spec = created.json()["data"]
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        body = {
            "strategy_id": "refusal",
            "strategy_version": spec["version"],
            "expected_spec_hash": spec["spec_hash"],
            "studio_validation": True,
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
            "phase": "PRE_OPEN",
        }
        path = "/api/v1/backtests/runs"
        missing = signal.rename(tmp_path / "hidden.csv")
        refused = await client.post(
            path, json=body, headers={"Idempotency-Key": "missing-signal"}
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["error_code"] == "BACKTEST_INPUTS_UNAVAILABLE"
        assert not held
        db = state / "workstation/workstation.sqlite"
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM backtest_run WHERE strategy_id='refusal'"
                ).fetchone()[0]
                == 0
            )
        missing.rename(signal)
        accepted = await client.post(
            path, json=body, headers={"Idempotency-Key": "restored-signal"}
        )
        assert accepted.status_code == 202, accepted.text
        assert held == [accepted.json()["data"]["run_id"]]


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


def _assert_runs_and_trials(state: Path, strategy_id: str, expected: int = 1) -> None:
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
        assert run_cnt == expected
        assert dedup_cnt == expected
    finally:
        pool.close_all()


@asynccontextmanager
async def _indexed_report(
    state: Path,
    run_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[tuple[Path, dict[str, Any]]]:
    # Keep the index consistent to exercise the report's own identity and types.
    (report,) = await asyncio.to_thread(
        lambda: tuple(
            x
            for x in state.rglob("backtest_report.json")
            if json.loads(x.read_bytes()).get("run_id") == run_id
        )
    )
    raw = await asyncio.to_thread(report.read_bytes)
    record = json.loads(raw)
    get = StrategyArtifactService.get_artifact
    list_runs = StrategyArtifactService.list_for_runs

    def reindex(artifact: StrategyArtifactRecord) -> StrategyArtifactRecord:
        if artifact.artifact_id != f"artifact-{run_id}":
            return artifact
        files = artifact.metadata["report_files"]
        assert isinstance(files, dict)
        updated = {
            **files,
            "backtest_report.json": hashlib.sha256(report.read_bytes()).hexdigest(),
        }
        return replace(
            artifact, metadata={**artifact.metadata, "report_files": updated}
        )

    def indexed(
        service: StrategyArtifactService, artifact_id: str
    ) -> StrategyArtifactRecord | None:
        artifact = get(service, artifact_id)
        return reindex(artifact) if artifact is not None else None

    def indexed_list(
        service: StrategyArtifactService,
        run_ids: tuple[str, ...],
        artifact_type: ArtifactKind | None = None,
    ) -> list[StrategyArtifactRecord]:
        return [reindex(item) for item in list_runs(service, run_ids, artifact_type)]

    try:
        with monkeypatch.context() as patch:
            patch.setattr(StrategyArtifactService, "get_artifact", indexed)
            patch.setattr(StrategyArtifactService, "list_for_runs", indexed_list)
            yield report, record
    finally:
        await asyncio.to_thread(report.write_bytes, raw)


async def _check_restricted_report(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    state: Path,
    run_id: str,
    *,
    attempt: str | None = None,
) -> None:
    async with _indexed_report(state, run_id, monkeypatch) as (report, record):
        for change in (
            {},
            *(
                [{"lake_generation_id": record["lake_generation_id"] + 1}]
                if attempt
                else []
            ),
            {"restricted_suspension_valuation": True},
            {"restricted_suspension_valuation": "false"},
            {"lake_generation_id": float(record["lake_generation_id"])},
            {"lake_generation_id": True},
            {"run_id": "another-report"},
        ):
            await asyncio.to_thread(report.write_text, json.dumps({**record, **change}))
            if attempt:
                view = (await client.get(attempt + "/request")).json()["data"]
                assert view["input_diff"]["origin"] == (
                    "unverified" if change else "system"
                ), change
                continue
            request = (await client.get(path + "/request")).json()["data"]
            assert request["rerun_available"] is (not change), change
            if change:
                if request["input_diff"] is not None:
                    assert request["input_diff"]["origin"] == "unverified", change
                assert (await client.post(path + "/retry")).status_code == 409, change


async def _check_explicit_lineage(
    client: httpx.AsyncClient, strategy_id: str, parent: str, start: date, end: date
) -> None:
    payload = {
        "strategy_id": strategy_id,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "initial_cash": 500000,
    }
    for extra, pointer in [
        (
            {
                "parent_run_id": parent,
                "rerun_mode": "modified_rerun",
                "input_diff": {"reason": "调整本金", "parent_run_id": "unrelated-run"},
            },
            "/input_diff/parent_run_id",
        ),
        ({"parent_run_id": parent}, "/rerun_mode"),
        ({"rerun_mode": "reproduce", "parent_run_id": parent}, "/rerun_mode"),
        (
            {"rerun_mode": "modified_rerun", "input_diff": {"reason": "本金减半"}},
            "/parent_run_id",
        ),
        (
            {
                "rerun_mode": "modified_rerun",
                "parent_run_id": parent,
                "input_diff": {"foo": None},
            },
            "/input_diff/reason",
        ),
        (
            {
                "rerun_mode": "modified_rerun",
                "parent_run_id": parent,
                "input_diff": {"reason": "  "},
            },
            "/input_diff/reason",
        ),
    ]:
        rejected = await client.post(
            "/api/v1/backtests/runs", json={**payload, **extra}
        )
        assert rejected.status_code == 422, rejected.text
        assert pointer in {
            error["pointer"].removeprefix("#") for error in rejected.json()["errors"]
        }, rejected.text


def _advance_catalog(state: Path) -> tuple[LakePartitionWriter, Path, pl.DataFrame]:
    catalog = LakeCatalogStore(state)
    lake = state / "lake"
    parquet = get_lake_dataset_spec("etf_bar_daily").partition_path(lake, "2024")
    writer = LakePartitionWriter(lake_root=lake, catalog_store=catalog)
    future = (
        pl.read_parquet(parquet)
        .head(1)
        .select(
            "instrument_id",
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "volume",
            "amount",
            "adj_factor",
            "adj_status",
        )
        .with_columns(pl.lit(date(2025, 1, 2)).alias("trade_date"))
    )
    writer.write_partition("etf_bar_daily", future, partition_key="2025")
    return writer, parquet, future


def _replace_lake_same_generation(
    state: Path, tmp_path: Path, days: list[date], generation: int
) -> None:
    """Replace an isolated test catalog and its partition, keeping the number."""
    alternate = tmp_path / "independent"
    alternate.mkdir()
    assert _seed_etf_lake(alternate, starting_price=32.0) == days
    if LakeCatalogStore(alternate).latest_generation_id() + 1 == generation:
        _advance_catalog(alternate)
    assert LakeCatalogStore(alternate).latest_generation_id() == generation
    relative = Path("catalog/lake_catalog.sqlite")
    with (
        closing(sqlite3.connect(alternate / relative)) as src,
        closing(sqlite3.connect(state / relative)) as dst,
    ):
        deadline = monotonic() + 5

        def check_timeout(_status: int, _remaining: int, _total: int) -> None:
            if monotonic() > deadline:
                raise TimeoutError("isolated test catalog remained busy")

        src.backup(dst, pages=256, progress=check_timeout, sleep=0.05)
    layout = get_lake_dataset_spec("etf_bar_daily")
    shutil.copyfile(
        layout.partition_path(alternate / "lake", "2024"),
        layout.partition_path(state / "lake", "2024"),
    )


async def _create_replay_source(
    client: httpx.AsyncClient,
    days: list[date],
    pending: list[asyncio.Future[Any]],
    *,
    only: list[int] | None = None,
    external: bool = False,
    regime: dict[str, object] | None = None,
) -> tuple[str, str, str, date]:
    strategy_id = "etf_replay_sources"
    payload = _etf_strategy_payload(
        strategy_id, name="原样复现证据", only=only, external=external
    )
    if regime is not None:
        payload["regime"] = regime
    created = await client.post("/api/v1/strategies", json=payload)
    assert created.status_code == 201, created.text
    sunday = days[14] - timedelta(days=1)
    assert sunday.weekday() == 6
    res = await client.post(
        "/api/v1/backtests/runs",
        json={
            "strategy_id": strategy_id,
            "start_date": sunday.isoformat(),
            "end_date": days[-1].isoformat(),
            "as_of_date": days[-1].isoformat(),
            "phase": "POST_CLOSE",
            "initial_cash": 1_000_000.0,
        },
    )
    assert res.status_code == 202, res.text
    await asyncio.gather(*pending)
    run_id = res.json()["data"]["run_id"]
    path = f"/api/v1/backtests/runs/{run_id}"
    pending.clear()
    return strategy_id, run_id, path, sunday


def _register_external_alpha(state: Path, days: list[date]) -> Path:
    path = state / "external_signals" / "alpha.csv"
    path.parent.mkdir(exist_ok=True)
    lines = ["trade_date,instrument_id,alpha_score"]
    for day in days:
        for i in (1, 2, 3):
            lines.append(f"{day.isoformat()},{2_001_000 + i},{float(i):.4f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    store = SQLiteExternalAlphaSignalStore(state / "workstation/workstation.sqlite")
    ExternalSignalRegistryService(store, state_root=state).register_file(
        signal_name="csv_alpha", file_path=path, asset_class="etf"
    )
    return path


@pytest.mark.asyncio
async def test_z3_unversioned_external_alpha_keeps_report_without_promising_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        assert (await client.get("/api/v1/strategies")).status_code == 200
        signal = await asyncio.to_thread(_register_external_alpha, state, days)
        _, _, path, _ = await _create_replay_source(
            client, days, pending, external=True
        )
        receipt = (await client.get(path)).json()["data"]
        assert receipt["status"] == "completed", receipt["error_message"]
        await asyncio.to_thread(signal.rename, tmp_path / "hidden.csv")
        view = (await client.get(path + "/request")).json()["data"]
        assert "外部信号" in view["rerun_reason"]
        assert view["available_rerun_mode"] is None
        assert (await client.post(path + "/retry")).status_code == 409
        assert (await client.get(path + "/report")).status_code == 200


def _change_rules(state: Path) -> None:
    reference = ReferenceStore(state)
    row = reference.get_instrument(2_001_001)
    assert row is not None
    reference.upsert_instruments([replace(row, settlement_cycle=0)])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["roster", "scope", "reserve", "conversion", "unknown", "index"]
)
async def test_z3_replay_requires_readable_eligible_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        index = get_lake_dataset_spec("idx_bar_daily").partition_path(
            state / "lake", "2024"
        )
        hidden = tmp_path / "hidden.parquet"
        if change == "index":
            await asyncio.to_thread(index.rename, hidden)
        only = [2_001_001, 2_001_002] if change in {"scope", "reserve"} else None
        _, _, path, _ = await _create_replay_source(
            client,
            days,
            pending,
            only=only,
            regime={"defensive_asset_instrument_id": 2_001_003}
            if change == "reserve"
            else None,
        )
        assert (await client.get(path + "/report")).status_code == 200
        if change == "roster":
            reference = ReferenceStore(state)
            rows = [
                reference.get_instrument(i) for i in (2_001_001, 2_001_002, 2_001_003)
            ]
            reference.upsert_instruments(
                [
                    replace(row, list_date=days[-1] + timedelta(days=1))
                    for row in rows
                    if row is not None
                ]
            )
        elif change in {"scope", "reserve"}:
            bars = get_lake_dataset_spec("etf_bar_daily").partition_path(
                state / "lake", "2024"
            )
            filtered = pl.read_parquet(bars).filter(
                pl.col("instrument_id") == 2_001_003
            )
            assert filtered["trade_date"].n_unique() == len(days)
            writer = LakePartitionWriter(
                lake_root=state / "lake", catalog_store=LakeCatalogStore(state)
            )
            await asyncio.to_thread(bars.rename, tmp_path / "old-basket.parquet")
            writer.write_partition("etf_bar_daily", filtered, partition_key="2024")
        elif change == "conversion":
            config = tmp_path / "config" / "etf_share_conversions.json"
            await asyncio.to_thread(
                config.write_text,
                json.dumps(
                    {
                        "conversions": [
                            {
                                "instrument_id": 2_001_001,
                                "effective_date": days[39].isoformat(),
                                "announcement_date": days[35].isoformat(),
                                "ratio": 2.0,
                            }
                        ]
                    }
                ),
            )
        elif change == "unknown":
            monkeypatch.setenv("DITTO_GIT_SHA", "unknown")
        elif change == "index":
            await asyncio.to_thread(hidden.rename, index)
        response = await client.get(path + "/request")
        assert response.status_code == 200, response.text
        view = response.json()["data"]
        assert not view["rerun_available"], view["rerun_reason"]
        assert view["available_rerun_mode"] is None
        assert view["rerun_reason"]
        assert (await client.post(path + "/retry")).status_code == 409
        assert (await client.get(path + "/report")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["settlement", "prices", "lookback"])
async def test_z3_replay_binds_inputs_read_after_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        old_day = days[14] - timedelta(days=61)
        if change == "lookback":
            ReferenceStore(state).upsert_trading_calendar("SSE", [(old_day, True)])
        _, _, path, _ = await _create_replay_source(
            client,
            days,
            pending,
            regime={"benchmark_ma_window": 60} if change == "lookback" else None,
        )
        generation = LakeCatalogStore(state).latest_generation_id()
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        child = await client.post(
            path + "/retry",
            params={"mode": "reproduce", "expected_generation": generation},
        )
        assert child.status_code == 202, child.text
        assert held == [child.json()["data"]["run_id"]]
        original = Track2RerunEvidence.check_dispatch
        changed: list[str] = []

        def dispatch(
            self: Track2RerunEvidence,
            parent: StrategyRunRecord,
            replay: SavedRerun,
            code_version: str,
        ) -> Any:
            result = original(self, parent, replay, code_version)
            if change == "settlement":
                _change_rules(state)
            elif change == "lookback":
                ReferenceStore(state).upsert_trading_calendar("SSE", [(old_day, False)])
            else:
                _replace_lake_same_generation(state, tmp_path, days, generation)
            changed.append(change)
            return result

        monkeypatch.setattr(Track2RerunEvidence, "check_dispatch", dispatch)
        await asyncio.to_thread(
            execute_workbench_backtest, held[0], in_subprocess=False
        )
        assert changed == [change]
        target = f"/api/v1/backtests/runs/{held[0]}"
        receipt = (await client.get(target)).json()["data"]
        assert receipt["status"] == "failed"
        assert "输入" in receipt["error_message"]
        assert (await client.get(target + "/report")).status_code != 200
        assert (await client.get(path + "/report")).status_code == 200
        with closing(sqlite3.connect(state / "workstation/workstation.sqlite")) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM strategy_trial_dedup"
            ).fetchone() == (1,)
            kinds = {
                row[0]
                for row in conn.execute(
                    "SELECT artifact_type FROM backtest_artifact WHERE run_id=?",
                    (held[0],),
                )
            }
            # Keep the participation and diagnostic evidence for failed runs.
            assert kinds == {
                ArtifactKind.DAILY_PARTICIPATION.value,
                ArtifactKind.DIAGNOSTICS.value,
            }


@pytest.mark.asyncio
async def test_z3_replay_rechecks_the_actual_report_and_reference_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        strategy_id, run_id, path, sunday = await _create_replay_source(
            client, days, pending
        )
        original = (await client.get(path + "/request")).json()["data"]
        assert original["available_rerun_mode"] == "reproduce", original["rerun_reason"]
        generation = original["data_generation"]
        await _check_explicit_lineage(client, strategy_id, run_id, sunday, days[-1])
        reference = ReferenceStore(state)
        row = reference.get_instrument(2_001_001)
        assert row is not None

        async def unavailable(label: str) -> None:
            now = (await client.get(path + "/request")).json()["data"]
            assert not now["rerun_available"], label
            assert now["available_rerun_mode"] is None, label
            assert now["rerun_reason"]
            assert (await client.post(path + "/retry")).status_code == 409, label
            assert (await client.get(path + "/report")).status_code == 200
            assert LakeCatalogStore(state).latest_generation_id() == generation

        await _check_restricted_report(client, monkeypatch, path, state, run_id)
        reference.upsert_instruments(
            [replace(row, list_date=days[-1] + timedelta(days=1))]
        )
        await unavailable("上市日期变化")
        reference.upsert_instruments([row])
        reference.upsert_instruments([replace(row, settlement_cycle=0)])
        await unavailable("交易规则变化")
        reference.upsert_instruments([row])
        reference.upsert_trading_calendar("SSE", [(sunday, True)])
        await unavailable("首个有效日以前的交易日修订")
        reference.upsert_trading_calendar("SSE", [(sunday, False)])
        restored = (await client.get(path + "/request")).json()["data"]
        assert restored["rerun_available"]
        (participation,) = await asyncio.to_thread(
            lambda: tuple(state.rglob("participation.parquet"))
        )
        held = participation.with_suffix(".withheld")
        await asyncio.to_thread(participation.rename, held)
        try:
            await unavailable("已登记的参与记录暂时不可读")
        finally:
            await asyncio.to_thread(held.rename, participation)
        assert (await client.get(path + "/request")).json()["data"]["rerun_available"]

        # A fresh catalog can legitimately reach the same integer generation.
        await asyncio.to_thread(
            _replace_lake_same_generation, state, tmp_path, days, generation
        )
        await unavailable("相同代际号下重建的行情价格不同")


@pytest.mark.asyncio
async def test_studio_validation_rejects_unsafe_requests_before_persisting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    strategy_id = "studio_pinned"
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, _state, pending):
        created = await client.post(
            "/api/v1/strategies",
            json=_etf_strategy_payload(strategy_id, name="工作室条件"),
        )
        spec = created.json()["data"]
        body = {
            "strategy_id": strategy_id,
            "strategy_version": spec["version"],
            "expected_spec_hash": spec["spec_hash"],
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
            "studio_validation": True,
        }
        path = "/api/v1/backtests/runs"
        headers = {"Idempotency-Key": "studio-guards"}
        for candidate, identity in (
            ({**body, "strategy_version": None}, headers),
            ({**body, "expected_spec_hash": None}, headers),
            (body, {}),
            ({**body, "cost_config": {}}, headers),
        ):
            rejected = await client.post(path, json=candidate, headers=identity)
            assert rejected.status_code == 422, rejected.text
            assert rejected.json()["error_code"] == "STUDIO_VALIDATION_INPUTS_REQUIRED"
        stale = await client.post(
            path, json={**body, "strategy_version": 2}, headers=headers
        )
        assert stale.status_code == 404
        mismatch = await client.post(
            path, json={**body, "expected_spec_hash": "0" * 64}, headers=headers
        )
        assert mismatch.status_code == 422, mismatch.text
        assert mismatch.json()["error_code"] == "VALIDATION_ERROR"
        assert not pending
        assert (await client.get(path)).json()["data"] == []


async def _studio_evidence(
    client: httpx.AsyncClient, run_id: str
) -> tuple[object, ...]:
    root = f"/api/v1/backtests/runs/{run_id}"
    nav, trades, benchmark = await asyncio.gather(
        client.get(root + "/nav"),
        client.get(root + "/trades", params={"limit": 100}),
        client.get(root + "/benchmark"),
    )
    for item in (nav, trades, benchmark):
        assert item.status_code == 200, item.text
    round_trips = trades.json()["data"]
    assert 0 < len(round_trips) < 100
    # The catalog returns closed trips. The bill also contains still-open fills.
    report = await client.get(root + "/report")
    assert report.status_code == 200, report.text
    bill = report.json()["data"]["fee_statement"]
    assert bill["fills"]
    for fill in bill["fills"]:
        assert fill["total_fee"] == pytest.approx(
            fill["commission"] + fill["stamp_duty"] + fill["transfer_fee"]
        )
        # Independent worker attempts create new order and fill references.
        del fill["fill_id"], fill["order_id"]
    index = benchmark.json()["data"]
    assert index["run_id"] == run_id
    assert index["benchmark_return"] is not None
    return (
        nav.json()["data"],
        round_trips,
        bill,
        index["dates"],
        index["navs"],
        index["benchmark_return"],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("day_count", "prior"), [(65, False), (355, False), (355, True)]
)
async def test_studio_validation_matches_the_original_report_and_counts_trials_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, day_count: int, prior: bool
) -> None:
    """Compare the real worker with the studio API using isolated stores."""
    strategy_id = "studio_momentum"
    payload = _etf_strategy_payload(strategy_id, name="工作室终验")
    endpoint = f"/api/v1/strategies/{strategy_id}/full-backtest"

    async def previous_trial(client: httpx.AsyncClient) -> None:
        if prior:
            previous = await client.post(
                endpoint, json={**request, "start_date": days[16].isoformat()}
            )
            assert previous.status_code == 200, previous.text
            assert previous.json()["data"]["screen"]["trial_count"] == 1

    async with _open_z3_env(tmp_path / "sync", monkeypatch, day_count=day_count) as (
        client,
        days,
        _,
        _tasks,
    ):
        created = await client.post("/api/v1/strategies", json=payload)
        assert created.status_code == 201, created.text
        spec = created.json()["data"]
        request = {
            "strategy_version": spec["version"],
            "expected_spec_hash": spec["spec_hash"],
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
            "as_of_date": days[-1].isoformat(),
            "phase": "PRE_OPEN",
            "initial_cash": 500_000.0,
        }
        await previous_trial(client)
        original = await client.post(endpoint, json=request)
        assert original.status_code == 200, original.text
        expected = original.json()["data"]
        assert expected["engine_track"] == "track2"
        evidence = await _studio_evidence(client, expected["run_id"])
        assert expected["screen"]["nav_series"][-1][0] == days[-2].isoformat()
        assert len(expected["capacity"]["points"]) == 3
        assert bool(expected["walk_forward"]["folds"]) == (day_count == 355)

    async with _open_z3_env(tmp_path / "async", monkeypatch, day_count=day_count) as (
        client,
        _,
        state,
        pending,
    ):
        other = await client.post("/api/v1/strategies", json=payload)
        assert other.json()["data"]["spec_hash"] == spec["spec_hash"]
        await previous_trial(client)
        body = {**request, "strategy_id": strategy_id, "studio_validation": True}
        headers = {"Idempotency-Key": "studio-validated-once"}
        path = "/api/v1/backtests/runs"
        receipt = await client.post(path, json=body, headers=headers)
        assert receipt.status_code == 202, receipt.text
        run_id = receipt.json()["data"]["run_id"]
        repeat = await client.post(path, json=body, headers=headers)
        assert repeat.status_code == 202, repeat.text
        assert repeat.json()["data"]["run_id"] == run_id
        await asyncio.gather(*pending)
        detail = (await client.get(f"{path}/{run_id}")).json()["data"]
        assert detail["status"] == "completed", detail
        response = await client.get(f"{path}/{run_id}/report")
        assert response.status_code == 200, response.text
        report = response.json()["data"]
        assert await _studio_evidence(client, run_id) == evidence
        assert detail["strategy_version"] == str(spec["version"])
        assert detail["spec_hash"] == spec["spec_hash"]
        actual = report["studio_result"]
        assert actual["run_id"] == run_id
        assert report["benchmark_instrument_id"] is not None
        assert report["coverage"]["planned_sessions"] == [
            d for d, _ in expected["screen"]["nav_series"]
        ]
        for result in (actual, expected):
            del result["run_id"]
            for stage in ("screen", "walk_forward", "capacity"):
                del result[stage]["elapsed_ms"]
        count = 2 if prior else 1
        assert actual["screen"]["trial_count"] == count
        assert actual["walk_forward"]["dsr"]["n_trials"] == count
        assert actual == expected
        _assert_runs_and_trials(state, strategy_id, expected=count)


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

        _assert_runs_and_trials(state, "etf_mom_z3")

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
        assert async_rep["coverage"]["planned_sessions"] == [
            day for day, _ in async_nav
        ]
        assert async_rep["coverage"]["planned_trading_days"] == len(async_nav)
        assert async_rep["benchmark_instrument_id"] is not None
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
        await _verify_restricted_evidence(client, monkeypatch, run_id)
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

        await _reopen_studio_pre_open(client, pending, days)
        child_id = await _retry_original_spec(client, pending, run_id, async_nav)
        await _verify_generation_change(
            client,
            pending,
            run_id,
            child_id,
            state,
            req_view,
            async_nav_res.json()["data"],
        )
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
                "confirmed_window": True,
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
async def test_z3_cancel_zero_dsr_pollution_rollback_replay_and_retired_g2_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancel skips DSR trial recording; dispatch failure recovers; G2 CLI retired."""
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

        # 3. Retired G2 purge CLI command is rejected (E5)
        runner = CliRunner()
        ops_help = runner.invoke(cli_app, ["ops", "--help"])
        assert ops_help.exit_code == 0, ops_help.output
        assert "purge-legacy-backtest-runs" not in ops_help.output
        purge_res = runner.invoke(
            cli_app,
            ["ops", "purge-legacy-backtest-runs", "--state-root", str(state), "--yes"],
        )
        assert purge_res.exit_code != 0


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


def _check_recovery_ownership(state: Path, workbench: str, studio: str) -> None:
    pool = SQLitePool(str(state / "workstation/workstation.sqlite"))
    try:
        conn = pool.get_connection()
        conn.execute("BEGIN")
        conn.execute(
            "UPDATE backtest_run SET status='running' WHERE run_id IN (?,?)",
            (workbench, studio),
        )
        writer = SQLiteStrategyRunWriter(pool)
        assert writer.unfinished_workbench_backtests("not published") == (workbench,)
        conn.execute(
            "UPDATE backtest_run SET config_json="
            "json_set(config_json, '$.workbench_code_version', NULL) WHERE run_id=?",
            (studio,),
        )
        assert writer.unfinished_workbench_backtests("not published") == (workbench,)
    finally:
        pool.get_connection().rollback()
        pool.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "queue",
        "crash",
        "same_generation",
        "settlement",
        "external",
        "during",
        "index",
        "unchanged",
    ],
)
async def test_z3_first_submission_keeps_accepted_market_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, _pending):
        signal = None
        if change == "external":
            assert (await client.get("/api/v1/strategies")).status_code == 200
            signal = await asyncio.to_thread(_register_external_alpha, state, days)
        created = await client.post(
            "/api/v1/strategies",
            json=_etf_strategy_payload(
                "queued", name="受理代际", external=signal is not None
            ),
        )
        spec = created.json()["data"]
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        path = "/api/v1/backtests/runs"
        headers = {"Idempotency-Key": "accepted-once"}
        body: dict[str, object] = {
            "strategy_id": "queued",
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
            "phase": "PRE_OPEN",
        }
        if change in ("crash", "same_generation", "unchanged"):
            body.update(
                studio_validation=True,
                strategy_version=spec["version"],
                expected_spec_hash=spec["spec_hash"],
            )
        submitted = await client.post(path, json=body, headers=headers)
        assert submitted.status_code == 202, submitted.text
        run_id = submitted.json()["data"]["run_id"]
        target = f"{path}/{run_id}"
        if change in ("crash", "unchanged"):

            def crash(*_args: object, **_kwargs: object) -> None:
                raise SystemExit(73)

            with monkeypatch.context() as context:
                context.setattr(backtest_flow, "run_strategy_track2", crash)
                with pytest.raises(SystemExit):
                    execute_workbench_backtest(run_id, in_subprocess=False)
            assert (await client.get(target)).json()["data"]["status"] == "running"
        if change in ("queue", "crash"):
            await asyncio.to_thread(_advance_catalog, state)
        elif change == "same_generation":
            generation = LakeCatalogStore(state).latest_generation_id()
            await asyncio.to_thread(
                _replace_lake_same_generation, state, tmp_path, days, generation
            )
        elif change == "settlement":
            await asyncio.to_thread(_change_rules, state)
        elif change == "index":
            index = get_lake_dataset_spec("idx_bar_daily").partition_path(
                state / "lake", "2024"
            )
            await asyncio.to_thread(index.rename, tmp_path / "hidden.parquet")
        elif signal is not None:
            signal.write_text(signal.read_text().replace("1.0000", "4.0000"))
        elif change == "during":
            execute = BacktestService._execute_backtest

            def publish_changed(service: BacktestService, run_id: str) -> Any:
                _change_rules(state)
                return execute(service, run_id)

            monkeypatch.setattr(BacktestService, "_execute_backtest", publish_changed)
        repeated = await client.post(path, json=body, headers=headers)
        assert repeated.status_code == 202, repeated.text
        assert repeated.json()["data"]["run_id"] == run_id
        assert set(held) == {run_id}
        await asyncio.to_thread(
            execute_workbench_backtest,
            run_id,
            in_subprocess=False,
            recovering=change in ("crash", "unchanged"),
        )
        receipt = (await client.get(target)).json()["data"]
        if change == "unchanged":
            assert receipt["status"] == "completed", receipt
            assert (await client.get(target + "/report")).status_code == 200
            return
        assert receipt["status"] == "failed", receipt
        assert (await client.get(target + "/report")).status_code != 200
        with closing(sqlite3.connect(state / "workstation/workstation.sqlite")) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM strategy_trial_dedup"
            ).fetchone() == (0,)


@pytest.mark.asyncio
async def test_z3_first_submission_rejects_corrupt_clock_or_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, _pending):
        created = await client.post(
            "/api/v1/strategies", json=_etf_strategy_payload("clock", name="受理时钟")
        )
        assert created.status_code == 201
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        path = "/api/v1/backtests/runs"
        body = {
            "strategy_id": "clock",
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
            "phase": "PRE_OPEN",
        }
        for n, (key, value) in enumerate(
            (
                ("phase", "omit"),
                ("phase", "typo"),
                ("as_of_date", 1),
                ("as_of_date", days[-1].strftime("%Y%m%d")),
                ("end_date", days[-1].isoformat()),
                ("accepted_inputs", "omit"),
                ("accepted_inputs", {"generation": True}),
                ("submission_digest", "omit"),
                ("workbench_code_version", "omit"),
                ("workbench_code_version", None),
                ("workbench_code_version", False),
            )
        ):
            headers = {"Idempotency-Key": f"clock-{n}"}
            submitted = await client.post(path, json=body, headers=headers)
            assert submitted.status_code == 202, submitted.text
            run_id = held.pop()
            with closing(
                sqlite3.connect(state / "workstation/workstation.sqlite")
            ) as conn:
                saved = json.loads(
                    conn.execute(
                        "SELECT config_json FROM backtest_run WHERE run_id=?", (run_id,)
                    ).fetchone()[0]
                )
                if value == "omit":
                    del saved[key]
                else:
                    saved[key] = value
                conn.execute(
                    "UPDATE backtest_run SET config_json=? WHERE run_id=?",
                    (json.dumps(saved), run_id),
                )
                conn.commit()
            await asyncio.to_thread(
                execute_workbench_backtest, run_id, in_subprocess=False
            )
            receipt = (await client.get(f"{path}/{run_id}")).json()["data"]
            assert receipt["status"] == "failed", (key, value, receipt)
            assert (
                await client.post(path, json=body, headers=headers)
            ).status_code == 409
            assert held == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "version"),
    [
        ("root", "omit"),
        ("root", None),
        ("root", 12),
        ("retry", None),
        ("reproduce", "omit"),
    ],
)
async def test_z3_restart_fails_workbench_with_damaged_code_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, version: object
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        strategy, _, source, start = await _create_replay_source(client, days, pending)
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        path = "/api/v1/backtests/runs"
        if kind == "reproduce":
            generation = LakeCatalogStore(state).latest_generation_id()
            submitted = await client.post(
                source + "/retry",
                params={"mode": "reproduce", "expected_generation": generation},
            )
        else:
            submitted = await client.post(
                path,
                json={
                    "strategy_id": strategy,
                    "start_date": start.isoformat(),
                    "end_date": days[-1].isoformat(),
                },
            )
            if kind == "retry":
                assert submitted.status_code == 202
                parent = f"{path}/{held.pop()}"
                assert (await client.post(parent + "/cancel")).is_success
                submitted = await client.post(parent + "/retry")
        assert submitted.status_code == 202, submitted.text
        run_id = held.pop()
        if kind != "root":

            def crash(*_args: object, **_kwargs: object) -> None:
                raise SystemExit(73)

            with monkeypatch.context() as context:
                context.setattr(backtest_flow, "run_strategy_track2", crash)
                with pytest.raises(SystemExit):
                    execute_workbench_backtest(run_id, in_subprocess=False)
            assert (await client.get(f"{path}/{run_id}")).json()["data"][
                "status"
            ] == "running"
        with closing(sqlite3.connect(state / "workstation/workstation.sqlite")) as conn:
            saved = json.loads(
                conn.execute(
                    "SELECT config_json FROM backtest_run WHERE run_id=?", (run_id,)
                ).fetchone()[0]
            )
            if version == "omit":
                del saved["workbench_code_version"]
            else:
                saved["workbench_code_version"] = version
            conn.execute(
                "UPDATE backtest_run SET config_json=? WHERE run_id=?",
                (json.dumps(saved), run_id),
            )
            conn.commit()
        assert backtest_flow.recover_workbench_backtests(use_subprocess=False) == [
            run_id
        ]
        detail = (await client.get(f"{path}/{run_id}")).json()["data"]
        assert detail["status"] == "failed", detail
        assert "original code" in detail["error_message"]
        assert backtest_flow.recover_workbench_backtests(use_subprocess=False) == []
        assert (await client.get(source + "/report")).status_code == 200


@pytest.mark.asyncio
async def test_z3_default_pre_open_clock_and_async_recovery_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        strategy_id = "pre_recovery"
        create = await client.post(
            "/api/v1/strategies",
            json=_etf_strategy_payload(strategy_id, name="默认盘前时点"),
        )
        assert create.status_code == 201
        monday = days[59].isoformat()
        args = {
            "start_date": days[15].isoformat(),
            "end_date": monday,
            "phase": "PRE_OPEN",
            "initial_cash": 500000.0,
        }
        async_run = await client.post(
            "/api/v1/backtests/runs", json={"strategy_id": strategy_id, **args}
        )
        assert async_run.status_code == 202, async_run.text
        await asyncio.gather(*pending)
        async_id = async_run.json()["data"]["run_id"]
        sync_run = await client.post(
            f"/api/v1/strategies/{strategy_id}/full-backtest",
            json={
                **args,
                "include_walk_forward": False,
                "include_capacity_curve": False,
            },
        )
        assert sync_run.status_code == 200, sync_run.text
        sync_id = sync_run.json()["data"]["run_id"]
        for run_id in (async_id, sync_id):
            view = (
                await client.get(f"/api/v1/backtests/runs/{run_id}/request")
            ).json()["data"]
            assert (view["as_of_date"], view["phase"]) == (monday, "PRE_OPEN")
            assert view["effective_end_date"] == days[58].isoformat()
            assert view["available_rerun_mode"] == "reproduce", view["rerun_reason"]
        await asyncio.to_thread(_check_recovery_ownership, state, async_id, sync_id)


async def _reopen_studio_pre_open(
    client: httpx.AsyncClient,
    pending: list[asyncio.Future[Any]],
    days: list[date],
) -> None:
    monday = days[59]
    assert monday.weekday() == 0
    end = monday.isoformat()
    start = days[15].isoformat()
    created = await client.post(
        "/api/v1/strategies/etf_mom_z3/full-backtest",
        json={
            "start_date": start,
            "end_date": end,
            "phase": "PRE_OPEN",
            "initial_cash": 500000.0,
            "include_walk_forward": False,
            "include_capacity_curve": False,
        },
    )
    assert created.status_code == 200, created.text
    studio = created.json()["data"]
    source = f"/api/v1/backtests/runs/{studio['run_id']}"
    reopened = (await client.get(source + "/request")).json()["data"]
    assert reopened["end_date"] == end
    assert reopened["as_of_date"] == end
    assert reopened["phase"] == "PRE_OPEN"
    assert reopened["start_date"] == reopened["effective_start_date"] == start
    assert reopened["effective_end_date"] == days[58].isoformat()
    assert reopened["initial_cash"] == 500000
    assert reopened["available_rerun_mode"] == "reproduce", reopened["rerun_reason"]
    accepted = await client.post(
        source + "/retry",
        params={
            "mode": "reproduce",
            "expected_generation": reopened["current_generation"],
        },
    )
    assert accepted.status_code == 202, accepted.text
    await asyncio.gather(*pending)
    pending.clear()
    target = f"/api/v1/backtests/runs/{accepted.json()['data']['run_id']}"
    assert (await client.get(target)).json()["data"]["status"] == "completed"
    assert (await client.get(target + "/nav")).json()["data"] == (
        await client.get(source + "/nav")
    ).json()["data"]
    result = (await client.get(target + "/request")).json()["data"]
    assert result["effective_end_date"] == days[58].isoformat()
    assert result["phase"] == "PRE_OPEN"


async def _retry_original_spec(
    client: httpx.AsyncClient,
    pending: list[asyncio.Future[Any]],
    run_id: str,
    async_nav: list[tuple[str, float]],
) -> str:
    # 4. Mutate Draft v1 in place, then rerun original run via /retry ->
    # child run executes the pinned original StrategySpec snapshot (0 drift)!
    mutated_payload = _etf_strategy_payload("etf_mom_z3", name="宽基ETF动量已改草稿")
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
    retry_res = await client.post(
        f"/api/v1/backtests/runs/{run_id}/retry",
        headers={"Idempotency-Key": "same-rerun"},
    )
    assert retry_res.status_code == 202, retry_res.text
    child_id = retry_res.json()["data"]["run_id"]
    await asyncio.gather(*pending)
    pending.clear()
    child_nav_res = await client.get(f"/api/v1/backtests/runs/{child_id}/nav")
    assert child_nav_res.status_code == 200, child_nav_res.text
    child_nav = [(pt["trade_date"], pt["nav"]) for pt in child_nav_res.json()["data"]]
    assert child_nav == async_nav

    return str(child_id)


@pytest.mark.asyncio
async def test_z3_cancelled_modified_run_never_silently_renews_changed_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        _, _, parent, _ = await _create_replay_source(client, days, pending)
        await asyncio.to_thread(_advance_catalog, state)
        gen = LakeCatalogStore(state).latest_generation_id()
        view = (await client.get(parent + "/request")).json()["data"]
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        submitted = await client.post(
            parent + "/retry",
            params={
                "mode": "modified_rerun",
                "expected_generation": gen,
                "expected_rerun_fingerprint": view["rerun_fingerprint"],
            },
        )
        assert submitted.status_code == 202, submitted.text
        child = f"/api/v1/backtests/runs/{held[0]}"
        assert (await client.post(child + "/cancel")).status_code == 200
        await asyncio.to_thread(
            _replace_lake_same_generation, state, tmp_path, days, gen
        )
        assert (await client.get(parent + "/request")).json()["data"][
            "available_rerun_mode"
        ] == "modified_rerun"
        rejected = await client.post(child + "/retry")
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["error_code"] == "BACKTEST_RERUN_CHANGED"
        assert len(held) == 1


async def _verify_generation_change(
    client: httpx.AsyncClient,
    pending: list[asyncio.Future[Any]],
    run_id: str,
    child_id: str,
    state: Path,
    req_view: dict[str, Any],
    before_nav: object,
) -> None:
    parent = f"/api/v1/backtests/runs/{run_id}"
    original = req_view["data_generation"]
    assert original > 0
    assert req_view["available_rerun_mode"] == "reproduce"
    assert (await client.get(f"/api/v1/backtests/runs/{child_id}")).json()["data"][
        "rerun_mode"
    ] == "reproduce"

    # Advance only the catalog generation outside the original window.
    writer, parquet, future = _advance_catalog(state)
    catalog = LakeCatalogStore(state)
    current = catalog.latest_generation_id()
    assert current > original
    changed = (await client.get(parent + "/request")).json()["data"]
    assert changed["rerun_available"] is False
    assert changed["available_rerun_mode"] == "modified_rerun"
    assert changed["data_generation"] == original
    assert changed["current_generation"] == current
    assert "代际" in changed["rerun_reason"]
    replay = await client.post(
        parent + "/retry", headers={"Idempotency-Key": "same-rerun"}
    )
    assert replay.json()["data"]["run_id"] == child_id
    denied = await client.post(parent + "/retry")
    assert denied.status_code == 409
    stale = await client.post(
        parent + "/retry",
        params={"mode": "modified_rerun", "expected_generation": original},
    )
    assert stale.status_code == 409
    held: list[str] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        cancelled = await client.post(
            parent + "/retry",
            params={
                "mode": "modified_rerun",
                "expected_generation": current,
                "expected_rerun_fingerprint": changed["rerun_fingerprint"],
            },
        )
        assert cancelled.status_code == 202
        assert held == [cancelled.json()["data"]["run_id"]]
        assert (
            await client.post(f"/api/v1/backtests/runs/{held[0]}/cancel")
        ).status_code == 200
    await _recover_replay(client, held[0], parent, "modified_rerun")
    recompute = await client.post(
        parent + "/retry",
        params={
            "mode": "modified_rerun",
            "expected_generation": current,
            "expected_rerun_fingerprint": changed["rerun_fingerprint"],
        },
    )
    assert recompute.status_code == 202, recompute.text
    await asyncio.gather(*pending)
    pending.clear()
    modified_id = recompute.json()["data"]["run_id"]
    assert modified_id != child_id
    modified = f"/api/v1/backtests/runs/{modified_id}"
    child = (await client.get(modified)).json()["data"]
    assert child["parent_run_id"] == run_id
    assert child["rerun_mode"] == "modified_rerun"
    assert child["status"] == "completed"
    recomputed = (await client.get(modified + "/request")).json()["data"]
    assert recomputed["data_generation"] == current
    assert "代际" in recomputed["input_diff"]["reason"]
    assert recomputed["input_diff"]["origin"] == "system"
    assert (await client.get(parent + "/nav")).json()["data"] == before_nav

    await _check_input_damage_and_delayed_worker(
        client, modified, writer, parquet, future, current
    )


async def _check_input_damage_and_delayed_worker(
    client: httpx.AsyncClient,
    modified: str,
    writer: LakePartitionWriter,
    parquet: Path,
    future: pl.DataFrame,
    current: int,
) -> None:
    # When original inputs cannot be read, preserve the report, withdraw the action.
    missing = parquet.with_suffix(".outside-lake")
    await asyncio.to_thread(parquet.rename, missing)
    try:
        unavailable = (await client.get(modified + "/request")).json()["data"]
        assert unavailable["available_rerun_mode"] is None
        assert unavailable["rerun_available"] is False
        assert (await client.post(modified + "/retry")).status_code == 409
        assert (await client.get(modified + "/report")).status_code == 200
    finally:
        await asyncio.to_thread(missing.rename, parquet)

    held: list[str] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        delayed = await client.post(
            modified + "/retry",
            params={"mode": "reproduce", "expected_generation": current},
        )
        assert delayed.status_code == 202
        assert held == [delayed.json()["data"]["run_id"]]
        tampered = await client.post(
            modified + "/retry",
            params={"mode": "reproduce", "expected_generation": current},
        )
        assert tampered.status_code == 202
        assert len(held) == 2
        assert held[1] == tampered.json()["data"]["run_id"]
    # Same dates and schema, but corrupted prices cannot attest to the generation.
    await asyncio.to_thread(parquet.rename, missing)
    try:
        pl.read_parquet(missing).with_columns(
            (pl.col("close") * 2).alias("close")
        ).write_parquet(parquet)
        wrong = (await client.get(modified + "/request")).json()["data"]
        assert wrong["available_rerun_mode"] is None
        assert (await client.get(modified + "/report")).status_code == 200
        await asyncio.to_thread(
            execute_workbench_backtest, held[1], in_subprocess=False
        )
        damaged_state = (await client.get(f"/api/v1/backtests/runs/{held[1]}")).json()[
            "data"
        ]
        assert damaged_state["status"] == "failed"
        assert "输入" in damaged_state["error_message"]
    finally:
        await asyncio.to_thread(missing.replace, parquet)

    # The failed attempt and its completed evidence source have separate identities.
    await _recover_replay(client, held[1], modified, "reproduce")

    newer = future.with_columns(pl.lit(date(2026, 1, 5)).alias("trade_date"))
    writer.write_partition("etf_bar_daily", newer, partition_key="2026")
    await asyncio.to_thread(execute_workbench_backtest, held[0], in_subprocess=False)
    delayed_state = (await client.get(f"/api/v1/backtests/runs/{held[0]}")).json()[
        "data"
    ]
    assert delayed_state["status"] == "failed"
    assert "代际" in delayed_state["error_message"]
    stale = await client.post(f"/api/v1/backtests/runs/{held[0]}/retry")
    assert stale.status_code == 409


async def _recover_replay(
    client: httpx.AsyncClient, failed_id: str, source: str, mode: str
) -> None:
    submitted: list[str] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(backtest_run_routes, "submit_backtest_flow", submitted.append)
        retry = f"/api/v1/backtests/runs/{failed_id}/retry"
        res = await client.post(retry, headers={"Idempotency-Key": failed_id})
        assert res.status_code == 202, res.text
        child_id = res.json()["data"]["run_id"]
        assert submitted == [child_id]
        await asyncio.to_thread(
            execute_workbench_backtest, child_id, in_subprocess=False
        )
        target = f"/api/v1/backtests/runs/{child_id}"
        child = (await client.get(target)).json()["data"]
        assert child["status"] == "completed", child.get("error_message")
        assert child["parent_run_id"] == failed_id
        assert child["rerun_mode"] == mode
        inputs = (await client.get(target + "/request")).json()["data"]
        assert inputs["input_diff"]["parent_run_id"] == source.rsplit("/", 1)[1]
        assert inputs["available_rerun_mode"] == "reproduce"
        again = await client.post(retry, headers={"Idempotency-Key": failed_id})
        assert again.json()["data"]["run_id"] == child_id
        assert submitted == [child_id]


async def _verify_restricted_evidence(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    run_id: str,
) -> None:
    parent = f"/api/v1/backtests/runs/{run_id}"
    target = run_id
    read = StrategyRunLifecycleStore.get_run
    get_artifact = StrategyArtifactService.get_artifact
    for case in (
        "restricted",
        "malformed",
        "legacy",
        "missing_version",
        "hash_only",
        "unreadable_scope",
    ):

        def get_run(
            store: StrategyRunLifecycleStore, run_id: str, *, scenario: str = case
        ) -> StrategyRunRecord | None:
            record = read(store, run_id)
            if record is None or record.run_id != target:
                return record
            if scenario == "missing_version":
                return replace(record, strategy_version="")
            if scenario == "hash_only":
                return replace(
                    record,
                    config_json='{"engine_track":"track2","spec_hash":"'
                    + "a" * 64
                    + '"}',
                )
            if scenario == "legacy":
                return replace(record, config_json='{"start_date":"2024-01-01"}')
            return record

        def artifact(
            service: StrategyArtifactService, artifact_id: str, *, scenario: str = case
        ) -> StrategyArtifactRecord | None:
            if artifact_id != f"{run_id}:historical_inputs" or scenario in (
                "missing_version",
                "hash_only",
            ):
                return get_artifact(service, artifact_id)
            return StrategyArtifactRecord(
                artifact_id=artifact_id,
                strategy_id="etf_mom_z3",
                run_id=run_id,
                artifact_type=ArtifactKind.HISTORICAL_INPUTS,
                file_path="missing",
                metadata={
                    "input_status": "ready",
                    "purpose": "ordinary_backtest",
                    "data_version_id": "a" * 64,
                    "restricted_suspension_valuation": "true"
                    if scenario == "malformed"
                    else scenario == "restricted",
                },
            )

        with monkeypatch.context() as patch:
            patch.setattr(StrategyRunLifecycleStore, "get_run", get_run)
            patch.setattr(StrategyArtifactService, "get_artifact", artifact)
            request = await client.get(parent + "/request")
            assert request.status_code == 200, request.text
            data = request.json()["data"]
            assert data["available_rerun_mode"] is None, case
            assert not data["rerun_available"], case
            assert data["rerun_reason"], case
            denied = await client.post(parent + "/retry")
            assert denied.status_code == 409, (case, denied.text)
    assert (await client.get(parent + "/request")).json()["data"][
        "available_rerun_mode"
    ] == "reproduce"


@pytest.mark.asyncio
@pytest.mark.parametrize("winner", ["cancel", "completed", "publication"])
async def test_one_terminal_winner_at_tearsheet_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    winner: str,
) -> None:
    """Order HTTP cancel's read and write on opposite sides of report installation."""
    reached, release, done = threading.Event(), threading.Event(), threading.Event()
    persist = BacktestService._persist_artifact
    cancel = StrategyRunLifecycleStore.mark_cancelled

    def pause(service: BacktestService, *args: Any, **kwargs: Any) -> None:
        if winner == "publication":
            persist(service, *args, **kwargs)
        reached.set()
        assert release.wait(30)
        if winner != "publication":
            persist(service, *args, **kwargs)

    def race(runs: StrategyRunLifecycleStore, run_id: str) -> bool:
        if winner == "completed":
            release.set()
            assert done.wait(30)
        return cancel(runs, run_id)

    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        strategy = "etf_terminal"
        created = await client.post(
            "/api/v1/strategies", json=_etf_strategy_payload(strategy, name="终态复验")
        )
        assert created.status_code == 201, created.text
        monkeypatch.setattr(BacktestService, "_persist_artifact", pause)
        monkeypatch.setattr(StrategyRunLifecycleStore, "mark_cancelled", race)
        try:
            submitted = await client.post(
                "/api/v1/backtests/runs",
                json={
                    "strategy_id": strategy,
                    "start_date": days[15].isoformat(),
                    "end_date": days[-1].isoformat(),
                    "phase": "PRE_OPEN",
                },
            )
            assert submitted.status_code == 202, submitted.text
            run_id = submitted.json()["data"]["run_id"]
            path = f"/api/v1/backtests/runs/{run_id}"
            pending[0].add_done_callback(lambda _: done.set())
            assert await asyncio.to_thread(reached.wait, 30)
            detail = (await client.get(path)).json()["data"]
            assert detail["status"] == "running"
            assert detail["progress_pct"] == 96
            assert detail["current_step"] == (
                "publishing_report"
                if winner == "publication"
                else "computing_tearsheet"
            )
            receipt = await client.post(path + "/cancel")
        finally:
            release.set()
        await asyncio.gather(*pending)
        final = (await client.get(path)).json()["data"]
        report = await client.get(path + "/report")
        nav = await client.get(path + "/nav", params={"require_report": "true"})
        repeated = await client.post(path + "/cancel")
        pool = SQLitePool(
            str(state / "workstation" / "workstation.sqlite"), read_only=True
        )
        try:
            db = pool.get_connection()
            stored = db.execute(
                "SELECT status, progress_pct, current_step FROM backtest_run "
                "WHERE run_id=?",
                (run_id,),
            ).fetchone()
            trials = db.execute(
                "SELECT COUNT(*) FROM strategy_trial_dedup WHERE strategy_family=?",
                (strategy,),
            ).fetchone()[0]
            reports = db.execute(
                "SELECT COUNT(*) FROM backtest_artifact WHERE run_id=? "
                "AND artifact_type='backtest_report'",
                (run_id,),
            ).fetchone()[0]
        finally:
            pool.close_all()
        manifests = list(state.rglob(".completion.json"))
        assert tuple(stored) == (
            final["status"],
            final["progress_pct"],
            final["current_step"],
        )
        assert final["completed_days"] == detail["completed_days"]
        assert final["total_days"] == detail["total_days"]
        if winner == "cancel":
            assert receipt.status_code == 200
            assert final["status"] == receipt.json()["data"]["status"] == "cancelled"
            assert final["progress_pct"] == 96
            assert final["current_step"] == "computing_tearsheet"
            assert (trials, reports, len(manifests)) == (0, 0, 0)
            assert report.status_code == nav.status_code == 404
            assert (await client.get(path + "/nav")).json()["data"] == []
            assert repeated.status_code == 200
            assert repeated.json()["data"]["status"] == "cancelled"
        else:
            assert receipt.status_code == 409, receipt.text
            assert final["status"] == "completed"
            assert final["progress_pct"] == 100
            assert final["current_step"] == "completed"
            assert (trials, reports, len(manifests)) == (1, 1, 1)
            installed = json.loads(manifests[0].read_text())
            assert installed["run_id"] == run_id
            assert installed["terminal_status"] == "completed"
            assert "backtest_report.json" in installed["files"]
            assert report.status_code == nav.status_code == 200
            assert nav.json()["data"]
            assert repeated.status_code == 409


@pytest.mark.asyncio
async def test_cancelled_run_cannot_be_recreated_before_worker_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submit = backtest_run_routes.submit_backtest_flow
    pool = BoundedSubprocessExecutor(max_workers=1)
    jobs: list[Future[None]] = []

    def hold(*_args: object, **_kwargs: object) -> Future[None]:
        job: Future[None] = Future()
        jobs.append(job)
        return job

    monkeypatch.setattr(subprocess_executor, "_SHARED_EXECUTOR", pool)
    monkeypatch.setattr(pool, "submit", hold)
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, _state, _pending):
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", submit)
        strategy = "etf_cancelled"
        created = await client.post(
            "/api/v1/strategies", json=_etf_strategy_payload(strategy, name="退出核对")
        )
        assert created.status_code == 201, created.text
        path = "/api/v1/backtests/runs"
        body = {
            "strategy_id": strategy,
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
        }
        headers = {"Idempotency-Key": "cancel-before-exit"}
        first = await client.post(path, json=body, headers=headers)
        assert first.status_code == 202, first.text
        run_id = first.json()["data"]["run_id"]
        target = f"{path}/{run_id}"
        try:
            assert (await client.post(target + "/cancel")).status_code == 200
            # The worker has observed cancellation but its Future is still outstanding.
            await asyncio.to_thread(
                execute_workbench_backtest, run_id, in_subprocess=False
            )
            deletion = await client.delete(target)
            replay = await client.post(path, json=body, headers=headers)
        finally:
            for job in jobs:
                job.set_result(None)
        assert (await client.get(target)).json()["data"]["status"] == "cancelled"
        assert deletion.status_code == 409, deletion.text
        assert deletion.json()["error_code"] == "BACKTEST_RUN_STATE_CONFLICT"
        assert replay.status_code == 202, replay.text
        assert replay.json()["data"]["run_id"] == run_id
        assert replay.json()["data"]["status"] == "cancelled"
        assert len(jobs) == 1
        assert (await client.delete(target)).status_code == 200
        assert (await client.get(target)).status_code == 404


@pytest.mark.asyncio
async def test_retry_while_failed_worker_is_settling_cannot_orphan_a_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submit = backtest_run_routes.submit_backtest_flow
    submitted: list[tuple[str, Future[None]]] = []
    pool = BoundedSubprocessExecutor(max_workers=1)

    def hold(_fn: object, run_id: str, **_kwargs: object) -> Future[None]:
        result: Future[None] = Future()
        submitted.append((run_id, result))
        return result

    monkeypatch.setattr(subprocess_executor, "_SHARED_EXECUTOR", pool)
    monkeypatch.setattr(pool, "submit", hold)
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, _state, _pending):
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", submit)
        strategy = "etf_admission"
        created = await client.post(
            "/api/v1/strategies", json=_etf_strategy_payload(strategy, name="有界受理")
        )
        assert created.status_code == 201, created.text
        path = "/api/v1/backtests/runs"

        async def request(n: int) -> httpx.Response:
            return await client.post(
                path,
                headers={"Idempotency-Key": f"bounded-job-{n}"},
                json={
                    "strategy_id": strategy,
                    "start_date": days[15].isoformat(),
                    "end_date": days[-1].isoformat(),
                    "phase": "PRE_OPEN",
                },
            )

        marked, allow_release, released = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )
        release = backtest_flow._release_workbench_slot

        def slow_release(run_id: str) -> None:
            marked.set()
            allow_release.wait(timeout=8)
            release(run_id)
            released.set()

        first = await request(1)
        assert first.status_code == 202
        run_id = first.json()["data"]["run_id"]
        with monkeypatch.context() as patch:
            patch.setattr(backtest_flow, "_release_workbench_slot", slow_release)
            submitted[0][1].set_exception(BrokenProcessPool("lost"))
            try:
                assert await asyncio.to_thread(marked.wait, 5)
                state = (await client.get(f"{path}/{run_id}")).json()["data"]
                assert state["status"] == "failed"
                retry = await request(1)
                assert retry.status_code == 503, retry.text
                assert retry.json()["error_code"] == "BACKTEST_WORKER_SETTLING"
                assert (await client.get(f"{path}/{run_id}")).json()["data"][
                    "status"
                ] == "failed"
                assert len(submitted) == 1
            finally:
                allow_release.set()
                assert await asyncio.to_thread(released.wait, 5)
        confirmed = await request(1)
        assert confirmed.status_code == 202
        assert confirmed.json()["data"]["run_id"] == run_id
        assert len(submitted) == 2
        await asyncio.to_thread(execute_workbench_backtest, run_id, in_subprocess=False)
        submitted[1][1].set_result(None)
        assert (await client.get(f"{path}/{run_id}")).json()["data"][
            "status"
        ] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_child", [False, True])
async def test_same_key_replay_cannot_overtake_refusal_writeback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, retry_child: bool
) -> None:
    writing, release = threading.Event(), threading.Event()
    submitted: list[str] = []
    refused: list[str] = []
    mark_failed = StrategyRunLifecycleStore.mark_pending_failed

    def delayed_mark(
        self: StrategyRunLifecycleStore, run_id: str, error_message: str = ""
    ) -> bool:
        writing.set()
        assert release.wait(timeout=8)
        return mark_failed(self, run_id, error_message)

    def dispatch(run_id: str) -> None:
        if not refused:
            refused.append(run_id)
            raise AppCommandError(
                "队列已满",
                category=AppErrorCategory.UNAVAILABLE,
                error_code="BACKTEST_QUEUE_FULL",
            )
        submitted.append(run_id)

    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, _state, _pending):
        path = "/api/v1/backtests/runs"
        strategy = "etf_dispatch_race"
        created = await client.post(
            "/api/v1/strategies", json=_etf_strategy_payload(strategy, name="提交收尾")
        )
        assert created.status_code == 201, created.text
        payload = {
            "strategy_id": strategy,
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
            "phase": "PRE_OPEN",
        }
        target = path
        if retry_child:
            monkeypatch.setattr(
                backtest_run_routes, "submit_backtest_flow", lambda _: None
            )
            parent = (await client.post(path, json=payload)).json()["data"]["run_id"]
            assert (await client.post(f"{path}/{parent}/cancel")).status_code == 200
            target = f"{path}/{parent}/retry"
        monkeypatch.setattr(
            StrategyRunLifecycleStore, "mark_pending_failed", delayed_mark
        )
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", dispatch)

        async def submit() -> httpx.Response:
            return await client.post(
                target,
                json=None if retry_child else payload,
                headers={"Idempotency-Key": "retry-during-refusal"},
            )

        first = asyncio.create_task(submit())
        try:
            assert await asyncio.to_thread(writing.wait, 5)
            concurrent = await asyncio.wait_for(submit(), timeout=3)
        finally:
            release.set()
            failure = await first
        assert failure.status_code == 503
        assert failure.json()["error_code"] == "BACKTEST_QUEUE_FULL"
        assert concurrent.status_code == 503, concurrent.text
        assert concurrent.json()["error_code"] == "BACKTEST_WORKER_SETTLING"
        assert not submitted
        accepted = await submit()
        assert accepted.status_code == 202, accepted.text
        assert submitted == refused == [accepted.json()["data"]["run_id"]]
        assert (await client.get(f"{path}/{submitted[0]}")).json()["data"][
            "status"
        ] == "pending"


@pytest.mark.asyncio
async def test_saturated_backtests_refuse_and_replay_without_orphaning_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    submit = backtest_run_routes.submit_backtest_flow
    submitted: list[tuple[str, Future[None]]] = []
    pool = BoundedSubprocessExecutor(max_workers=1)

    def hold(_fn: object, run_id: str, **_kwargs: object) -> Future[None]:
        result: Future[None] = Future()
        submitted.append((run_id, result))
        return result

    monkeypatch.setattr(subprocess_executor, "_SHARED_EXECUTOR", pool)
    monkeypatch.setattr(pool, "submit", hold)
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, _pending):
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", submit)
        strategy = "etf_admission"
        created = await client.post(
            "/api/v1/strategies", json=_etf_strategy_payload(strategy, name="有界受理")
        )
        assert created.status_code == 201, created.text
        path = "/api/v1/backtests/runs"

        async def request(n: int) -> httpx.Response:
            return await client.post(
                path,
                headers={"Idempotency-Key": f"bounded-job-{n}"},
                json={
                    "strategy_id": strategy,
                    "start_date": days[15].isoformat(),
                    "end_date": days[-1].isoformat(),
                    "phase": "PRE_OPEN",
                },
            )

        first = await request(1)
        second = await request(2)
        third = await request(3)
        assert first.status_code == second.status_code == 202
        assert third.status_code == 503, third.text
        assert third.json()["error_code"] == "BACKTEST_QUEUE_FULL"
        first_id = first.json()["data"]["run_id"]
        assert (await request(1)).json()["data"]["run_id"] == first_id
        assert len(submitted) == 2
        db = SQLitePool(
            str(state / "workstation" / "workstation.sqlite"), read_only=True
        )
        try:
            refused = (
                db.get_connection()
                .execute(
                    "SELECT run_id,status,error_message FROM backtest_run "
                    "WHERE strategy_id=? AND status='failed'",
                    (strategy,),
                )
                .fetchall()
            )
            assert len(refused) == 1
            assert "BACKTEST_QUEUE_FULL" in refused[0][2]
        finally:
            db.close_all()

        await asyncio.to_thread(
            execute_workbench_backtest, first_id, in_subprocess=False
        )
        submitted[0][1].set_result(None)
        retry = await request(3)
        assert retry.status_code == 202
        assert retry.json()["data"]["run_id"] == refused[0][0]
        assert [item[0] for item in submitted] == [
            first_id,
            second.json()["data"]["run_id"],
            refused[0][0],
        ]
        submitted[1][1].set_exception(BrokenProcessPool("worker exited"))
        await client.post(f"{path}/{submitted[2][0]}/cancel")
        submitted[2][1].set_exception(BrokenProcessPool("late callback"))
        async with asyncio.timeout(12):
            while True:
                failed = (await client.get(f"{path}/{submitted[1][0]}")).json()["data"]
                if failed["status"] == "failed":
                    break
                await asyncio.sleep(0.02)
        assert "BrokenProcessPool" in failed["error_message"]
        assert (await client.get(f"{path}/{first_id}")).json()["data"][
            "status"
        ] == "completed"
        assert (await client.get(f"{path}/{submitted[2][0]}")).json()["data"][
            "status"
        ] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_version", ["c" * 40, ""])
async def test_stale_worker_version_is_explicitly_failed_with_saved_request(
    saved_version: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, _pending):
        strategy = "etf_stale"
        created = await client.post(
            "/api/v1/strategies", json=_etf_strategy_payload(strategy, name="恢复版本")
        )
        assert created.status_code == 201, created.text
        monkeypatch.setenv("DITTO_GIT_SHA", saved_version)
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        body = {
            "strategy_id": strategy,
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
            "phase": "PRE_OPEN",
        }
        response = await client.post("/api/v1/backtests/runs", json=body)
        run_id = response.json()["data"]["run_id"]
        assert held == [run_id]
        monkeypatch.setenv("DITTO_GIT_SHA", "d" * 40 if saved_version else "")
        assert backtest_flow.recover_workbench_backtests(use_subprocess=False) == [
            run_id
        ]
        assert backtest_flow.recover_workbench_backtests(use_subprocess=False) == []
        detail = (await client.get(f"/api/v1/backtests/runs/{run_id}")).json()["data"]
        assert detail["status"] == "failed"
        assert "original code" in detail["error_message"]
        db = SQLitePool(
            str(state / "workstation" / "workstation.sqlite"), read_only=True
        )
        try:
            row = (
                db.get_connection()
                .execute(
                    "SELECT config_json FROM backtest_run WHERE run_id=?", (run_id,)
                )
                .fetchone()
            )
            saved = json.loads(row[0])
            assert saved["workbench_code_version"] == saved_version
            assert saved["start_date"] == body["start_date"]
        finally:
            db.close_all()


def _exit_isolated_job(
    run_id: str, *, request_id: str | None, in_subprocess: bool, recovering: bool
) -> None:
    assert multiprocessing.parent_process() is not None
    assert in_subprocess
    assert not recovering
    assert os.environ["DITTO_ENVIRONMENT"] == "testing"
    (Path(os.environ["DITTO_STATE_ROOT"]) / "dying-child").write_text(run_id)
    os._exit(73)


@pytest.mark.asyncio
async def test_real_worker_exit_is_reconciled_and_same_request_can_be_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit = backtest_run_routes.submit_backtest_flow
    pool = BoundedSubprocessExecutor(max_workers=1)
    monkeypatch.setattr(subprocess_executor, "_SHARED_EXECUTOR", pool)
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, _pending):
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", submit)
        strategy = "etf_crash"
        created = await client.post(
            "/api/v1/strategies",
            json=_etf_strategy_payload(strategy, name="子进程退出"),
        )
        assert created.status_code == 201, created.text
        body = {
            "strategy_id": strategy,
            "start_date": days[15].isoformat(),
            "end_date": days[-1].isoformat(),
            "phase": "PRE_OPEN",
        }
        headers = {"Idempotency-Key": "crashed-worker"}
        path = "/api/v1/backtests/runs"

        async def terminal(run_id: str) -> dict[str, object]:
            async with asyncio.timeout(60):
                while True:
                    record = (await client.get(f"{path}/{run_id}")).json()["data"]
                    if record["status"] in ("completed", "failed", "cancelled"):
                        return dict(record)
                    await asyncio.sleep(0.1)

        try:
            with monkeypatch.context() as patch:
                patch.setattr(
                    backtest_flow, "execute_workbench_backtest", _exit_isolated_job
                )
                first = await client.post(path, json=body, headers=headers)
                assert first.status_code == 202, first.text
                run_id = first.json()["data"]["run_id"]
                failed = await terminal(run_id)
            assert (state / "dying-child").read_text() == run_id
            assert failed["status"] == "failed"
            assert "BrokenProcessPool" in str(failed["error_message"])
            retry = await client.post(path, json=body, headers=headers)
            assert retry.status_code == 202, retry.text
            assert retry.json()["data"]["run_id"] == run_id
            assert (await terminal(run_id))["status"] == "completed"
            _assert_runs_and_trials(state, strategy)
        finally:
            pool.shutdown(wait=True, timeout=10.0)


@pytest.mark.asyncio
async def test_z3_first_partition_of_an_empty_event_source_is_rechecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        _, _, parent, _ = await _create_replay_source(
            client, days, pending, only=[2_001_001, 2_001_002]
        )
        original = (await client.get(parent + "/request")).json()["data"]
        assert original["available_rerun_mode"] == "reproduce"
        events = enrich_event_lifecycle_columns(
            "etf_dividend_events",
            pl.DataFrame(
                {
                    "instrument_id": [2_001_003],
                    "ann_date": [days[28]],
                    "ex_date": [days[35]],
                    "record_date": [days[34]],
                    "pay_date": [days[39]],
                    "cash_div_per_unit": [0.05],
                    "stage": ["实施"],
                }
            ),
            reference_store=ReferenceStore(state),
        )
        writer = LakePartitionWriter(
            lake_root=state / "lake", catalog_store=LakeCatalogStore(state)
        )
        writer.write_partition("etf_dividend_events", events, partition_key="all")
        view = (await client.get(parent + "/request")).json()["data"]
        assert view["available_rerun_mode"] == "modified_rerun"
        replay = await client.post(
            parent + "/retry",
            params={
                "mode": "modified_rerun",
                "expected_generation": view["current_generation"],
                "expected_rerun_fingerprint": view["rerun_fingerprint"],
            },
        )
        assert replay.status_code == 202, replay.text
        await asyncio.gather(*pending)
        child = "/api/v1/backtests/runs/" + replay.json()["data"]["run_id"]
        assert (await client.get(child)).json()["data"]["status"] == "completed"
        assert (await client.get(child + "/request")).json()["data"][
            "available_rerun_mode"
        ] == "reproduce"
        assert (await client.get(parent + "/report")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["calendar", "profile"])
async def test_z3_replay_calendar_includes_real_lookback_and_static_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        ref = ReferenceStore(state)
        old_day = days[14] - timedelta(days=61)
        ref.upsert_trading_calendar("SSE", [(old_day, True)])
        profile = ETFProfileRow(2_001_001, "equity_broad", 1, 0.10)
        ref.upsert_etf_profiles([profile])
        _, _, parent, _ = await _create_replay_source(
            client, days, pending, regime={"benchmark_ma_window": 60}
        )
        assert (await client.get(parent + "/request")).json()["data"][
            "available_rerun_mode"
        ] == "reproduce"
        if change == "calendar":
            ref.upsert_trading_calendar("SSE", [(old_day, False)])
        else:
            ref.upsert_etf_profiles([replace(profile, price_limit_rate=0.20)])
        assert not (await client.get(parent + "/request")).json()["data"][
            "rerun_available"
        ]
        assert (await client.post(parent + "/retry")).status_code == 409
        ref.upsert_trading_calendar("SSE", [(old_day, True)])
        ref.upsert_etf_profiles([profile])
        assert (await client.get(parent + "/request")).json()["data"][
            "available_rerun_mode"
        ] == "reproduce"


def test_sector_names_and_futures_resolution_are_panel_inputs(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _seed_etf_lake(state)
    ref = ReferenceStore(state)
    sector = TaxonomySectorRow("sw_pit", "A", "health", 1)
    ref.upsert_taxonomy_sectors(
        [sector, replace(sector, sector_code="B", sector_name="tech")]
    )
    product = FuturesProductRow("IM", 2_001_001, None, "CFFEX", 200.0, 0.12)
    ref.upsert_futures_products([product])

    def read() -> dict[str, object]:
        return panel_reference_inputs(
            ref, asset_class="stock", dependencies=("macro.im_basis_ann",)
        )

    original = read()
    ref.upsert_taxonomy_sectors([replace(sector, sector_name="tech")])
    assert read() != original
    ref.upsert_taxonomy_sectors([sector])
    assert read() == original
    ref.upsert_futures_products([replace(product, instrument_id=2_001_002)])
    assert read() != original
    ref.upsert_futures_products([product])
    assert read() == original


@pytest.mark.asyncio
async def test_z3_manual_changes_have_a_user_reason_and_never_claim_reviewed_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        strategy_id, source_id, _, start = await _create_replay_source(
            client, days, pending
        )
        path = "/api/v1/backtests/runs"
        payload = {
            "strategy_id": strategy_id,
            "parent_run_id": source_id,
            "rerun_mode": "modified_rerun",
            "input_diff": {"reason": "本金减半"},
            "initial_cash": 500000,
            "start_date": start.isoformat(),
            "end_date": days[-1].isoformat(),
        }
        submitted = await client.post(path, json=payload)
        assert submitted.status_code == 202, submitted.text
        await asyncio.gather(*pending)
        child = path + "/" + submitted.json()["data"]["run_id"]
        assert (await client.get(child)).json()["data"]["status"] == "completed"
        viewed = (await client.get(child + "/request")).json()["data"]
        assert viewed["input_diff"] == {
            "origin": "user",
            "parent_run_id": source_id,
            "reason": "本金减半",
        }
        child_id = submitted.json()["data"]["run_id"]
        with closing(sqlite3.connect(state / "workstation/workstation.sqlite")) as conn:
            (raw,) = conn.execute(
                "SELECT config_json FROM backtest_run WHERE run_id=?", (child_id,)
            ).fetchone()
            for key, value in (
                ("parent_run_id", "unrelated-run"),
                ("reason", "篡改说明"),
            ):
                cfg = json.loads(raw)
                cfg["input_diff"][key] = value
                conn.execute(
                    "UPDATE backtest_run SET config_json=? WHERE run_id=?",
                    (json.dumps(cfg), child_id),
                )
                conn.commit()
                changed = (await client.get(child + "/request")).json()["data"]
                assert changed["available_rerun_mode"] is None
                assert changed["input_diff"] == {
                    "origin": "unverified",
                    "parent_run_id": source_id,
                }
                assert (await client.get(child + "/report")).status_code == 200
        for key in (
            "from_generation",
            "to_generation",
            "from_code",
            "to_code",
            "origin",
        ):
            forged = await client.post(
                path,
                json={**payload, "input_diff": {"reason": "不属于用户的字段", key: 1}},
            )
            assert forged.status_code == 422, (key, forged.text)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["queued", "cancelled"])
@pytest.mark.parametrize(
    "key",
    [
        "parent_run_id",
        "reason",
        "copied_request",
        "lost_pin",
        "ordinary_parent",
        "stripped",
    ],
)
async def test_z3_manual_change_cannot_be_rewritten_before_dispatch_or_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, key: str
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        strategy, source, _, start = await _create_replay_source(client, days, pending)
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        path = "/api/v1/backtests/runs"
        payload = {
            "strategy_id": strategy,
            "parent_run_id": source,
            "rerun_mode": "modified_rerun",
            "input_diff": {"reason": "本金减半"},
            "initial_cash": 500000,
            "start_date": start.isoformat(),
            "end_date": days[-1].isoformat(),
        }
        submitted = await client.post(path, json=payload)
        assert submitted.status_code == 202, submitted.text
        child_id = held.pop()
        child = path + "/" + child_id
        config_id = source if key == "ordinary_parent" else child_id
        if key == "copied_request":
            another = await client.post(
                path, json={**payload, "input_diff": {"reason": "改用一半资金"}}
            )
            assert another.status_code == 202
            config_id = held.pop()
            assert config_id != child_id
        if stage == "cancelled":
            assert (await client.post(child + "/cancel")).is_success
        with closing(sqlite3.connect(state / "workstation/workstation.sqlite")) as conn:
            (raw,) = conn.execute(
                "SELECT config_json FROM backtest_run WHERE run_id=?", (config_id,)
            ).fetchone()
            config = json.loads(raw)
            if key == "lost_pin":
                del config["child_request_digest"]
            elif key == "stripped":
                for name in ("input_diff", "rerun_mode", "child_request_digest"):
                    config.pop(name)
                config["initial_cash"] = 999999
            elif key not in {"copied_request", "ordinary_parent"}:
                config["input_diff"][key] = (
                    "unrelated-run" if key == "parent_run_id" else "改写说明"
                )
            conn.execute(
                "UPDATE backtest_run SET config_json=? WHERE run_id=?",
                (json.dumps(config), child_id),
            )
            conn.commit()
        if stage == "queued":
            await asyncio.to_thread(
                execute_workbench_backtest, child_id, in_subprocess=False
            )
            assert (await client.get(child)).json()["data"]["status"] == "failed"
        assert (await client.post(child + "/retry")).status_code == 409
        assert not held
        viewed = (await client.get(child + "/request")).json()["data"]
        if key in {"stripped", "ordinary_parent"}:
            assert viewed["input_diff"] is None
        else:
            assert viewed["input_diff"] == {
                "origin": "unverified",
                "parent_run_id": source,
            }
        assert (await client.get(child + "/report")).status_code != 200
        assert (await client.get(f"{path}/{source}/report")).status_code == 200


@pytest.mark.asyncio
async def test_z3_valid_manual_retries_keep_original_change_and_allow_reviewed_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, _, pending):
        strategy, source, _, start = await _create_replay_source(client, days, pending)
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        path = "/api/v1/backtests/runs"
        submitted = await client.post(
            path,
            json={
                "strategy_id": strategy,
                "parent_run_id": source,
                "rerun_mode": "modified_rerun",
                "input_diff": {"reason": "本金减半"},
                "initial_cash": 500000,
                "start_date": start.isoformat(),
                "end_date": days[-1].isoformat(),
            },
            headers={"Idempotency-Key": "manual-diff-accepted"},
        )
        assert submitted.status_code == 202, submitted.text
        for i in range(2):
            child = path + "/" + held.pop()
            assert (await client.post(child + "/cancel")).is_success
            retry = await client.post(
                child + "/retry", headers={"Idempotency-Key": f"manual-diff-retry-{i}"}
            )
            assert retry.status_code == 202, retry.text
        final_id = held.pop()
        await asyncio.to_thread(
            execute_workbench_backtest, final_id, in_subprocess=False
        )
        final = path + "/" + final_id
        assert (await client.get(final)).json()["data"]["status"] == "completed"
        viewed = (await client.get(final + "/request")).json()["data"]
        assert viewed["input_diff"] == {
            "origin": "user",
            "parent_run_id": source,
            "reason": "本金减半",
        }
        assert viewed["available_rerun_mode"] == "reproduce"
        submitted = await client.post(final + "/retry")
        assert submitted.status_code == 202, submitted.text
        replay_id = held.pop()
        await asyncio.to_thread(
            execute_workbench_backtest, replay_id, in_subprocess=False
        )
        replay = (await client.get(path + "/" + replay_id + "/request")).json()["data"]
        assert replay["input_diff"]["origin"] == "system"
        assert replay["input_diff"]["parent_run_id"] == final_id
        assert replay["available_rerun_mode"] == "reproduce"


@pytest.mark.asyncio
async def test_z3_repeated_cancellation_keeps_verified_source_distinct_from_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        _, source_id, source, _ = await _create_replay_source(client, days, pending)
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        prior = source
        for _ in range(2):
            request = await client.post(prior + "/retry")
            assert request.status_code == 202, request.text
            child = "/api/v1/backtests/runs/" + held[-1]
            cancelled = await client.post(child + "/cancel")
            assert cancelled.is_success, cancelled.text
            row = (await client.get(child)).json()["data"]
            assert row["status"] == "cancelled"
            assert row["parent_run_id"] == prior.rsplit("/", 1)[1]
            prior = child
        await _check_restricted_report(
            client, monkeypatch, source, state, source_id, attempt=prior
        )
        await asyncio.to_thread(_advance_catalog, state)
        assert (await client.post(prior + "/retry")).status_code == 409
        original = (await client.get(prior + "/request")).json()["data"]
        assert original["input_diff"]["parent_run_id"] == source_id
        assert original["input_diff"]["origin"] == "system"
        assert original["available_rerun_mode"] is None
        assert len(held) == 2


@pytest.mark.asyncio
async def test_z3_completed_replay_lineage_cannot_be_reassigned_by_changing_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        _, source_id, source, _ = await _create_replay_source(client, days, pending)
        submitted = await client.post(source + "/retry")
        assert submitted.status_code == 202, submitted.text
        await asyncio.gather(*pending)
        child_id = submitted.json()["data"]["run_id"]
        child = "/api/v1/backtests/runs/" + child_id
        before = (await client.get(child + "/request")).json()["data"]
        assert before["input_diff"]["origin"] == "system"
        assert before["input_diff"]["parent_run_id"] == source_id
        await _check_restricted_report(client, monkeypatch, child, state, child_id)
        with closing(sqlite3.connect(state / "workstation/workstation.sqlite")) as conn:
            cfg = json.loads(
                conn.execute(
                    "SELECT config_json FROM backtest_run WHERE run_id=?", (child_id,)
                ).fetchone()[0]
            )
            cfg["input_diff"]["parent_run_id"] = "unrelated-run"
            conn.execute(
                "UPDATE backtest_run SET config_json=? WHERE run_id=?",
                (json.dumps(cfg), child_id),
            )
            conn.commit()
        reopened = (await client.get(child + "/request")).json()["data"]
        assert reopened["available_rerun_mode"] is None
        assert reopened["input_diff"] == {
            "origin": "unverified",
            "parent_run_id": source_id,
        }
        assert (await client.get(child + "/report")).status_code == 200


@pytest.mark.asyncio
async def test_z3_damaged_replay_never_executes_or_retries_unpinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        _, _, source, _ = await _create_replay_source(client, days, pending)
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        wrongly_trusted = []
        for key, value in (
            ("expected_generation", "omit"),
            ("reviewed_rerun_fingerprint", "omit"),
            ("reviewed_rerun_fingerprint", "a" * 64),
            ("expected_input_digest", "omit"),
            ("expected_generation", None),
            ("expected_generation", True),
            ("expected_input_digest", None),
            ("expected_input_digest", "foo"),
            ("initial_cash", 500_000.0),
            ("cost_config", {"commission_rate": 0.02}),
            ("phase", "PRE_OPEN"),
            ("rerun_mode", "modified_rerun"),
            ("reason", "omit"),
            ("reason", "原样复现"),
            ("pins", "omit"),
        ):
            params: dict[str, str | int] = {}
            if key in ("reason", "pins"):
                await asyncio.to_thread(_advance_catalog, state)
                view = (await client.get(source + "/request")).json()["data"]
                params = {
                    "mode": "modified_rerun",
                    "expected_generation": view["current_generation"],
                    "expected_rerun_fingerprint": view["rerun_fingerprint"],
                }
            submitted = await client.post(source + "/retry", params=params)
            assert submitted.status_code == 202, submitted.text
            child_id = held.pop()
            child = "/api/v1/backtests/runs/" + child_id
            with closing(
                sqlite3.connect(state / "workstation/workstation.sqlite")
            ) as conn:
                cfg = json.loads(
                    conn.execute(
                        "SELECT config_json FROM backtest_run WHERE run_id=?",
                        (child_id,),
                    ).fetchone()[0]
                )
                target = cfg["input_diff"] if key == "reason" else cfg
                if key == "pins":
                    for required in (
                        "expected_generation",
                        "expected_input_digest",
                        "reviewed_rerun_fingerprint",
                    ):
                        del cfg[required]
                elif value == "omit":
                    del target[key]
                else:
                    target[key] = value
                conn.execute(
                    "UPDATE backtest_run SET config_json=? WHERE run_id=?",
                    (json.dumps(cfg), child_id),
                )
                conn.commit()
            if key == "pins":
                await asyncio.to_thread(_advance_catalog, state)
            await asyncio.to_thread(
                execute_workbench_backtest, child_id, in_subprocess=False
            )
            record = (await client.get(child)).json()["data"]
            assert record["status"] == "failed", (key, value, record["status"])
            assert (await client.get(child + "/report")).status_code != 200
            assert (await client.post(child + "/retry")).status_code == 409, (
                key,
                value,
            )
            failed = (await client.get(child + "/request")).json()["data"]
            if failed["input_diff"] != {
                "origin": "unverified",
                "parent_run_id": source.rsplit("/", 1)[1],
            }:
                wrongly_trusted.append(key)
            assert not held
        assert not wrongly_trusted
        with closing(sqlite3.connect(state / "workstation/workstation.sqlite")) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM strategy_trial_dedup"
            ).fetchone() == (1,)
        assert (await client.get(source + "/report")).status_code == 200


@pytest.mark.asyncio
async def test_z3_modified_rerun_requires_the_reviewed_inputs_and_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        _, _, source, _ = await _create_replay_source(client, days, pending)
        await asyncio.to_thread(_advance_catalog, state)
        view = (await client.get(source + "/request")).json()["data"]
        gen = view["current_generation"]
        assert view["available_rerun_mode"] == "modified_rerun"
        params = {"mode": "modified_rerun", "expected_generation": gen}
        assert (await client.post(source + "/retry", params=params)).status_code == 409
        params["expected_rerun_fingerprint"] = view["rerun_fingerprint"]
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("DITTO_GIT_SHA", "b" * 40)
            assert (
                await client.post(source + "/retry", params=params)
            ).status_code == 409
        await asyncio.to_thread(
            _replace_lake_same_generation, state, tmp_path, days, gen
        )
        assert (await client.post(source + "/retry", params=params)).status_code == 409
        assert not pending
        refreshed = (await client.get(source + "/request")).json()["data"]
        assert refreshed["current_generation"] == gen
        assert refreshed["rerun_fingerprint"] != view["rerun_fingerprint"]
        headers = {"Idempotency-Key": "one-reviewed-replay"}
        accepted = await client.post(
            source + "/retry",
            params={
                **params,
                "expected_rerun_fingerprint": refreshed["rerun_fingerprint"],
            },
            headers=headers,
        )
        assert accepted.status_code == 202, accepted.text
        await asyncio.gather(*pending)
        child = "/api/v1/backtests/runs/" + accepted.json()["data"]["run_id"]
        assert (await client.get(child)).json()["data"]["status"] == "completed"
        mismatch = await client.post(source + "/retry", params=params, headers=headers)
        assert mismatch.status_code == 422
        assert mismatch.json()["error_code"] == "IDEMPOTENCY_KEY_REUSED"
        assert (await client.get(source + "/report")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["root", "manual", "system"])
@pytest.mark.parametrize("field", ["lake_generation_id", "reference_digest"])
async def test_z3_report_must_match_accepted_inputs_even_when_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str, field: str
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        strategy, run_id, path, start = await _create_replay_source(
            client, days, pending
        )
        runs = "/api/v1/backtests/runs"
        terms = {
            "strategy_id": strategy,
            "start_date": start.isoformat(),
            "end_date": days[-1].isoformat(),
            "initial_cash": 1_000_000,
        }
        if origin != "root":
            submitted = (
                await client.post(path + "/retry")
                if origin == "system"
                else await client.post(
                    runs,
                    json={
                        **terms,
                        "initial_cash": 500_000,
                        "parent_run_id": run_id,
                        "rerun_mode": "modified_rerun",
                        "input_diff": {"reason": "本金减半"},
                    },
                )
            )
            assert submitted.status_code == 202, submitted.text
            await asyncio.gather(*pending)
            pending.clear()
            run_id = submitted.json()["data"]["run_id"]
            path = f"{runs}/{run_id}"
        original = (await client.get(path + "/request")).json()["data"]
        assert original["available_rerun_mode"] == "reproduce"
        if field == "lake_generation_id":
            await asyncio.to_thread(_advance_catalog, state)
            reviewed = (await client.get(path + "/request")).json()["data"]
            assert reviewed["available_rerun_mode"] == "modified_rerun"
            current = reviewed["current_generation"]
        else:
            reference = ReferenceStore(state)
            row = reference.get_instrument(2_001_001)
            assert row is not None
            reference.upsert_instruments([replace(row, settlement_cycle=0)])
            fresh = await client.post(runs, json=terms)
            assert fresh.status_code == 202, fresh.text
            await asyncio.gather(*pending)
            pending.clear()
            fresh_id = fresh.json()["data"]["run_id"]
            async with _indexed_report(state, fresh_id, monkeypatch) as (_, latest):
                current = latest[field]

        async with _indexed_report(state, run_id, monkeypatch) as (report, record):
            assert record[field] != current
            await asyncio.to_thread(
                report.write_text, json.dumps({**record, field: current})
            )
            view = (await client.get(path + "/request")).json()["data"]
            assert view["available_rerun_mode"] is None
            assert not view["rerun_available"]
            assert view["rerun_fingerprint"] is None
            assert view["rerun_reason"]
            assert (await client.post(path + "/retry")).status_code == 409
            assert not pending
            assert (await client.get(path + "/report")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["queued", "cancelled"])
async def test_z3_modified_replay_requires_the_reviewed_source_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        _, source_id, source, _ = await _create_replay_source(client, days, pending)
        writer, _, future = await asyncio.to_thread(_advance_catalog, state)
        await asyncio.to_thread(
            writer.write_partition,
            "etf_bar_daily",
            future.with_columns(pl.lit(date(2025, 1, 3)).alias("trade_date")),
            partition_key="2025",
        )
        view = (await client.get(source + "/request")).json()["data"]
        assert view["current_generation"] >= view["data_generation"] + 2
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        started = await client.post(
            source + "/retry",
            params={
                "mode": "modified_rerun",
                "expected_generation": view["current_generation"],
                "expected_rerun_fingerprint": view["rerun_fingerprint"],
            },
        )
        assert started.status_code == 202, started.text
        child_id = held.pop()
        child = "/api/v1/backtests/runs/" + child_id
        if stage == "cancelled":
            assert (await client.post(child + "/cancel")).is_success
        async with _indexed_report(state, source_id, monkeypatch) as (report, record):
            await asyncio.to_thread(
                report.write_text,
                json.dumps(
                    {**record, "lake_generation_id": view["data_generation"] + 1}
                ),
            )
            revised = (await client.get(source + "/request")).json()["data"]
            assert view["available_rerun_mode"] == "modified_rerun"
            assert revised["available_rerun_mode"] is None
            assert revised["rerun_fingerprint"] is None
            assert (await client.get(source + "/report")).status_code == 200
            if stage == "queued":
                await asyncio.to_thread(
                    execute_workbench_backtest, child_id, in_subprocess=False
                )
                assert (await client.get(child)).json()["data"]["status"] == "failed"
            assert (await client.post(child + "/retry")).status_code == 409
            assert not held
            assert (await client.get(child + "/report")).status_code != 200
        assert (await client.get(source + "/report")).status_code == 200


@pytest.mark.asyncio
async def test_z3_ordinary_cancellation_still_retries_twice_without_a_difference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, _, pending):
        strategy, _, _, start = await _create_replay_source(client, days, pending)
        held: list[str] = []
        monkeypatch.setattr(backtest_run_routes, "submit_backtest_flow", held.append)
        path = "/api/v1/backtests/runs"
        res = await client.post(
            path,
            json={
                "strategy_id": strategy,
                "start_date": start.isoformat(),
                "end_date": days[-1].isoformat(),
                "initial_cash": 750000,
            },
        )
        assert res.status_code == 202, res.text
        for _ in range(2):
            prior = path + "/" + held.pop()
            assert (await client.post(prior + "/cancel")).is_success
            retried = await client.post(prior + "/retry")
            assert retried.status_code == 202, retried.text
        final = held.pop()
        await asyncio.to_thread(execute_workbench_backtest, final, in_subprocess=False)
        assert (await client.get(path + "/" + final + "/report")).status_code == 200
        actual = (await client.get(path + "/" + final + "/request")).json()["data"]
        assert actual["input_diff"] is None
        assert actual["initial_cash"] == 750000


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["external", "partition"])
@pytest.mark.parametrize("before_capacity", [False, True])
async def test_z3_studio_rechecks_inputs_after_additional_panel_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, before_capacity: bool
) -> None:
    """Change the source before rolling validation or just before the capacity read."""
    from ditto_application.processes.execution.dual_speed_backtest import (
        DualSpeedBacktestService,
    )
    from ditto_application.processes.strategy.service import StrategyService

    async with _open_z3_env(tmp_path, monkeypatch) as (client, days, state, pending):
        signal = None
        if change == "external":
            assert (await client.get("/api/v1/strategies")).status_code == 200
            signal = await asyncio.to_thread(_register_external_alpha, state, days)
        strategy = "studio_recheck"
        created = await client.post(
            "/api/v1/strategies",
            json=_etf_strategy_payload(
                strategy, name="终验同代换源", external=signal is not None
            ),
        )
        assert created.status_code == 201, created.text
        spec = created.json()["data"]
        generation = LakeCatalogStore(state).latest_generation_id()
        complete = (
            DualSpeedBacktestService.run_capacity_curve
            if before_capacity
            else StrategyService.complete_validation
        )
        replaced: list[int] = []

        def replace_inputs(*args: Any, **kwargs: Any) -> Any:
            if signal is not None:
                signal.write_text(signal.read_text().replace("1.0000", "4.0000"))
            else:
                _replace_lake_same_generation(state, tmp_path, days, generation)
            replaced.append(LakeCatalogStore(state).latest_generation_id())
            return complete(*args, **kwargs)

        if before_capacity:
            monkeypatch.setattr(
                DualSpeedBacktestService, "run_capacity_curve", replace_inputs
            )
        else:
            monkeypatch.setattr(StrategyService, "complete_validation", replace_inputs)
        path = "/api/v1/backtests/runs"
        response = await client.post(
            path,
            json={
                "strategy_id": strategy,
                "strategy_version": spec["version"],
                "expected_spec_hash": spec["spec_hash"],
                "start_date": days[15].isoformat(),
                "end_date": days[-1].isoformat(),
                "phase": "PRE_OPEN",
                "studio_validation": True,
            },
            headers={"Idempotency-Key": "studio-recheck"},
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["data"]["run_id"]
        await asyncio.gather(*pending)
        assert replaced == [generation]
        target = f"{path}/{run_id}"
        detail = (await client.get(target)).json()["data"]
        with closing(sqlite3.connect(state / "workstation/workstation.sqlite")) as db:
            query = "SELECT COUNT(*) FROM strategy_trial_dedup"
            trials = db.execute(query).fetchone()[0]
        report = await client.get(target + "/report")
        assert (detail["status"], report.status_code, trials) == ("failed", 404, 0)
        assert not list(state.rglob(".completion.json"))


async def _studio_trial_request(
    client: httpx.AsyncClient, days: Sequence[date], sid: str
) -> dict[str, Any]:
    created = await client.post(
        "/api/v1/strategies", json=_etf_strategy_payload(sid, name=sid)
    )
    assert created.status_code == 201, created.text
    spec = created.json()["data"]
    return {
        "strategy_version": spec["version"],
        "expected_spec_hash": spec["spec_hash"],
        "start_date": days[15].isoformat(),
        "end_date": days[-1].isoformat(),
        "as_of_date": days[-1].isoformat(),
        "phase": "PRE_OPEN",
        "initial_cash": 500_000.0,
    }


async def _sync_trial(
    client: httpx.AsyncClient, sid: str, request: dict[str, Any]
) -> dict[str, Any]:
    response = await client.post(
        f"/api/v1/strategies/{sid}/full-backtest", json=request
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _read_studio_trial(client: httpx.AsyncClient, run: str) -> dict[str, Any]:
    response = await client.get(f"/api/v1/backtests/runs/{run}/report")
    assert response.status_code == 200, response.text
    report = response.json()["data"]
    screen = report["studio_result"]["screen"]
    assert report["trial_count"] == screen["trial_count"]
    assert report["dsr"] == screen["dsr"]["deflated_sharpe_prob"]
    return report["studio_result"]


def _assert_trial_calibration(result: dict[str, Any], samples: list[float]) -> None:
    """Compute the expected maximum and tail probability from the frozen family."""
    count = len(samples)
    assert result["screen"]["trial_count"] == count
    assert not result["walk_forward"]["dsr"]["trial_incremented"]
    for stage in ("screen", "walk_forward"):
        dsr = result[stage]["dsr"]
        assert dsr["n_trials"] == count
        observed = dsr["n_observations"]
        if observed < 3:
            assert dsr["deflated_sharpe_prob"] == 0.5
            continue
        assert dsr["sharpe_std_error"] > 0
        target = 0.0
        normal = NormalDist()
        if count > 1:
            gamma = 0.5772156649015329
            scale = max(stdev(samples), math.sqrt(244 / observed))
            target = scale * (
                (1 - gamma) * normal.inv_cdf(1 - 1 / count)
                + gamma * normal.inv_cdf(1 - 1 / (count * math.e))
            )
        assert dsr["expected_max_sharpe"] == pytest.approx(target)
        probability = normal.cdf(
            (dsr["observed_sharpe"] - target) / dsr["sharpe_std_error"]
        )
        assert dsr["deflated_sharpe_prob"] == pytest.approx(probability)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("second", "prior", "day_count"),
    [
        ("none", False, 355),
        ("sync", False, 355),
        ("async", False, 355),
        ("async", True, 355),
        ("finish_a_first", False, 355),
        ("recover", True, 355),
        ("other_family", False, 355),
        ("sync", False, 65),
    ],
)
async def test_studio_uses_one_trial_snapshot_across_concurrent_reports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    second: str,
    prior: bool,
    day_count: int,
) -> None:
    """Pause A just after COMMIT. B can finish without changing either DSR in A."""
    family = "studio_momentum"
    other = "studio_other" if second == "other_family" else family
    path = "/api/v1/backtests/runs"
    committed, release = threading.Event(), threading.Event()
    b_committed, finish_b = threading.Event(), threading.Event()
    original = SQLiteStrategyTrialCounterStore.record_strategy_trials_idempotent

    def commit_then_wait(
        store: SQLiteStrategyTrialCounterStore,
        strategy_family: str,
        entries: Sequence[TrialDedupEntry],
        *,
        trial_scope: TrialScope,
        record: bool = True,
    ) -> TrialRecordBatchResult:
        receipt = original(
            store, strategy_family, entries, trial_scope=trial_scope, record=record
        )
        if record and strategy_family == family and trial_scope == "candidate":
            if not committed.is_set():
                committed.set()
                if second == "recover":
                    raise SystemExit(73)
                assert release.wait(25), "A was not released"
            else:
                b_committed.set()
                if second == "finish_a_first":
                    assert finish_b.wait(25), "B was not released"
        return receipt

    async with _open_z3_env(tmp_path, monkeypatch, day_count=day_count) as (
        client,
        days,
        state,
        pending,
    ):

        async def submit(request: dict[str, Any], key: str) -> str:
            response = await client.post(
                path,
                json={**request, "strategy_id": family, "studio_validation": True},
                headers={"Idempotency-Key": key},
            )
            assert response.status_code == 202, response.text
            return response.json()["data"]["run_id"]

        request = await _studio_trial_request(client, days, family)
        historical: list[float] = []
        if prior:
            previous = await _sync_trial(
                client, family, {**request, "start_date": days[-12].isoformat()}
            )
            historical.append(previous["screen"]["sharpe"])
        request_b = {
            **(
                await _studio_trial_request(client, days, other)
                if other != family
                else request
            ),
            "start_date": days[16].isoformat(),
        }
        monkeypatch.setattr(
            SQLiteStrategyTrialCounterStore,
            "record_strategy_trials_idempotent",
            commit_then_wait,
        )
        b = None
        try:
            held: list[str] = []
            if second == "recover":
                monkeypatch.setattr(
                    backtest_run_routes, "submit_backtest_flow", held.append
                )
            run = await submit(request, "first-trial")
            if second == "recover":
                assert held == [run]
                with pytest.raises(SystemExit):
                    execute_workbench_backtest(run, in_subprocess=False)
                assert (await client.get(f"{path}/{run}/report")).status_code != 200
            assert await asyncio.to_thread(committed.wait, 15)
            async with asyncio.timeout(18):
                if second in ("async", "finish_a_first"):
                    run_b = await submit(request_b, "second-trial")
                    assert run_b != run
                    assert await asyncio.to_thread(b_committed.wait, 15)
                    if second == "finish_a_first":
                        release.set()
                        await pending[0]
                        finish_b.set()
                    await pending[1]
                    b = await _read_studio_trial(client, run_b)
                elif second != "none":
                    b = await _sync_trial(client, other, request_b)
                    if second == "recover":
                        await asyncio.to_thread(
                            execute_workbench_backtest,
                            run,
                            in_subprocess=False,
                            recovering=True,
                        )
        finally:
            release.set()
            finish_b.set()
        await asyncio.gather(*pending)
        a = await _read_studio_trial(client, run)
        samples = [*historical, a["screen"]["sharpe"]]
        if prior:
            assert stdev(samples) > math.sqrt(
                244 / a["walk_forward"]["dsr"]["n_observations"]
            ), samples
        _assert_trial_calibration(a, samples)
        assert a["screen"]["dsr"]["trial_incremented"]
        assert bool(a["walk_forward"]["folds"]) is (day_count == 355)
        if b is not None:
            _assert_trial_calibration(
                b, [*(samples if other == family else []), b["screen"]["sharpe"]]
            )
        assert await submit(request, "first-trial") == run
        assert await _read_studio_trial(client, run) == a
        _assert_runs_and_trials(
            state, family, len(samples) + int(b is not None and other == family)
        )
        if other != family:
            _assert_runs_and_trials(state, other)
