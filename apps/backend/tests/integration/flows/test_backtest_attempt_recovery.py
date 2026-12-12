"""Real Prefect attempts over a retained and published backtest input."""

from __future__ import annotations

import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import UUID

import polars as pl
import pytest
from ditto_application.commands.backtest import BacktestRunCommand, BacktestRunHandler
from ditto_application.exceptions import AppProcessError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.processes.execution.backtest_audit import REPORT_WRITE_FAILURE
from ditto_application.processes.execution.backtest_process import BacktestService
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_apps.jobs.flows.backtest import BacktestFlowRequest, run_backtest_flow
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.strategy import create_strategy_bundle
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.lineage.contracts import DataLineageReader
from ditto_data.services.metadata_service import MetadataService
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_execution.audit.execution_audit_service import ExecutionAuditService
from ditto_platform.foundation import ConfigInitCoordinator, InitScope
from ditto_strategy.governance.service import GovernanceService
from ditto_strategy.storage.sqlite.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from ditto_strategy.storage.sqlite.strategy_run_store import SQLiteStrategyRunWriter
from packages.application.tests.lake_v2_test_support import (
    write_etf_bars,
    write_index_bars,
)
from prefect.client.orchestration import SyncPrefectClient, get_client
from prefect.client.schemas.objects import State
from prefect.flow_engine import run_flow
from prefect.settings import PREFECT_API_URL
from prefect.states import Crashed


def _seed_lake_backtest_inputs() -> str:
    """Seed isolated 2014 Lake v2 ETF bars, benchmark, calendar, and universe."""
    all_days = pl.date_range(date(2014, 1, 1), date(2014, 12, 31), eager=True).to_list()
    open_days = [day for day in all_days if day.weekday() < 5]

    etf_defs = (
        (2_001_001, "510300.SH", "510300", "沪深300ETF", date(2012, 5, 28)),
        (2_001_002, "510500.SH", "510500", "中证500ETF", date(2013, 3, 15)),
        (2_001_004, "510050.SH", "510050", "晚上市-固定样例", date(2014, 10, 14)),
    )
    etf_rows = [
        {
            "instrument_id": iid,
            "ts_code": ts_code,
            "trade_date": day,
            "open": 4.0 + i * 0.001,
            "high": 4.05 + i * 0.001,
            "low": 3.95 + i * 0.001,
            "close": 4.01 + i * 0.001,
            "pre_close": 4.009 + i * 0.001,
            "volume": 10_000_000.0,
            "amount": 4_000_000.0,
            "fund_adj": 1.0,
            "is_suspended": False,
        }
        for iid, ts_code, _tk, _nm, list_dt in etf_defs
        for i, day in enumerate(open_days)
        if day >= list_dt
    ]
    index_rows = [
        {
            "index_code": "000300.SH",
            "trade_date": day,
            "open": 2200.0 + i * 0.5,
            "high": 2210.0 + i * 0.5,
            "low": 2190.0 + i * 0.5,
            "close": 2205.0 + i * 0.5,
            "pre_close": 2204.5 + i * 0.5,
            "volume": 100_000_000.0,
            "amount": 1_000_000_000.0,
        }
        for i, day in enumerate(open_days)
    ]

    with closing(make_app_container()) as container:
        container.get(ConfigInitCoordinator).initialize(
            scope=InitScope.STARTUP, data_root=container.get(Path)
        )
        store = container.get(StateControlStore)
        store.upsert_trading_calendar(
            "SSE", [(day, day.weekday() < 5) for day in all_days]
        )
        store.upsert_instruments(
            [
                *[
                    InstrumentMasterRow(
                        instrument_id=iid,
                        ts_code=ts_code,
                        ticker=ticker,
                        name=name,
                        asset_class="etf",
                        exchange="SSE",
                        list_date=list_dt,
                        is_active=True,
                    )
                    for iid, ts_code, ticker, name, list_dt in etf_defs
                ],
                InstrumentMasterRow(
                    instrument_id=3_000_001,
                    ts_code="000300.SH",
                    ticker="000300",
                    name="沪深300-历史验收",
                    asset_class="index",
                    exchange="SSE",
                    list_date=date(2005, 4, 8),
                    is_active=True,
                ),
            ]
        )
        writer = container.get(LakePartitionWriter)
        write_etf_bars(writer, pl.DataFrame(etf_rows), partition_key="2014")
        write_index_bars(writer, pl.DataFrame(index_rows), partition_key="2014")

        metadata = container.get(MetadataService)
        metadata.universe.create_universe(
            "csi_etf_broad",
            "历史请求验收池",
            description="Synthetic fixed pool; no historical membership certification",
        )
        metadata.universe.add_constituents(
            "csi_etf_broad",
            [
                {
                    "instrument_id": 2_001_001,
                    "effective_from": "2014-01-01",
                    "source": "synthetic",
                },
                {
                    "instrument_id": 2_001_002,
                    "effective_from": "2014-01-01",
                    "effective_to": "2014-10-20",
                    "source": "synthetic",
                },
                {
                    "instrument_id": 2_001_002,
                    "effective_from": "2014-11-03",
                    "source": "synthetic",
                },
                {
                    "instrument_id": 2_001_004,
                    "effective_from": "2014-01-01",
                    "source": "synthetic",
                },
            ],
        )

        with create_strategy_bundle() as bundle:
            assert bundle.seed_bootstrap is not None
            bundle.seed_bootstrap.run()
        catalog = container.get(StrategyCatalogService)
        original = catalog.get_spec("seed_etf_industry_rotation", 1)
        assert original is not None
        container.get(GovernanceService).create_draft(
            strategy_id=original.strategy_id,
            version=2,
            spec_record=replace(original, version=2, parent_version=1),
            created_at="2026-11-09T00:00:00Z",
        )
        return container.get(LakeMarketReader).version_id("etf_daily")


def _crash_before_installation(flow_run_id: UUID) -> None:
    def exit_before_installation(*_args: object, **_kwargs: object) -> None:
        os._exit(73)

    with pytest.MonkeyPatch.context() as patch, get_client(sync_client=True) as client:
        patch.setattr(BacktestService, "_persist_artifact", exit_before_installation)
        run_flow(
            flow=run_backtest_flow.with_options(retries=0),
            flow_run=client.read_flow_run(flow_run_id),
        )


def _stop_worker(flow_run_id: UUID) -> None:
    worker = multiprocessing.get_context("spawn").Process(
        target=_crash_before_installation, args=(flow_run_id,)
    )
    worker.start()
    worker.join(timeout=60)
    if worker.is_alive():
        worker.kill()
        worker.join()
        pytest.fail("backtest worker did not reach the installation boundary")
    assert worker.exitcode == 73


def _execution_facts(run_id: str):
    with closing(make_app_container()) as container:
        audit = container.get(ExecutionAuditService).query(run_id=run_id)
        lineage = container.get(DataLineageReader).list_events_for_run(run_id)
        return audit, lineage


def _run_state(request: BacktestFlowRequest) -> State[object]:
    result: object = run_backtest_flow.with_options(retries=0)(
        request, return_state=True
    )
    assert isinstance(result, State)
    return result


def _claim_concurrently(
    request: BacktestFlowRequest, patch: pytest.MonkeyPatch
) -> list[State[object]]:
    ready = Barrier(2, timeout=25)
    claim = SQLiteStrategyRunWriter.claim_backtest_attempt

    def simultaneous_claim(self, *args, **kwargs):
        ready.wait()
        return claim(self, *args, **kwargs)

    with patch.context() as race, ThreadPoolExecutor(max_workers=2) as executor:
        race.setattr(
            SQLiteStrategyRunWriter, "claim_backtest_attempt", simultaneous_claim
        )
        results = [
            executor.submit(copy_context().run, _run_state, request) for _ in range(2)
        ]
        return [result.result(timeout=60) for result in results]


def test_prefect_takeover_requires_the_original_attempt_to_be_terminal(
    prefect_test_session: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    api_url = PREFECT_API_URL.value()
    assert api_url
    monkeypatch.setenv("PREFECT_API_URL", api_url)
    monkeypatch.setenv("DITTO_ENVIRONMENT", "testing")
    monkeypatch.setenv("TUSHARE_TOKEN", "isolated-prefect-backtest")
    monkeypatch.setenv("DITTO_GIT_SHA", "a" * 40)
    monkeypatch.setenv("DITTO_RESEARCH_CODE_VERSION", "a" * 40)
    with TemporaryDirectory(dir="/tmp", prefix="ditto-backtest-attempt-") as root:
        monkeypatch.setenv("DITTO_ACCEPTANCE_DATA_ROOT", root)
        monkeypatch.setenv("DITTO_STATE_ROOT", f"{root}/state")
        monkeypatch.setenv("SQLITE_PATH", f"{root}/state/metadata/metadata.sqlite")
        version = _seed_lake_backtest_inputs()
        request = BacktestFlowRequest(
            run_id="prefect-backtest-crashed-before-install",
            strategy_id="seed_etf_industry_rotation",
            strategy_version=1,
            start_date="2014-10-13",
            end_date="2014-11-07",
            initial_cash=250_000.0,
            historical_reconstruction=True,
            data_version_id=version,
        )
        job = run_backtest_flow.with_options(retries=0)
        with get_client(sync_client=True) as client:
            original = client.create_flow_run(
                job, parameters={"request": asdict(request)}
            )
            _stop_worker(original.id)
            actual = client.read_flow_run(original.id)
            assert actual.state is not None
            assert actual.state.is_running()
            audit, lineage = _execution_facts(request.run_id)
            assert audit
            assert len(lineage) == 1

            live_duplicate = _run_state(request)
            assert live_duplicate.is_failed()
            assert "requires a terminal original attempt" in (
                live_duplicate.message or ""
            )
            with create_strategy_bundle() as bundle:
                assert bundle.run_service is not None
                saved = bundle.run_service.get_run(request.run_id)
                assert saved is not None
                assert saved.status == "running"

            terminal = client.set_flow_run_state(
                original.id, Crashed(message="worker exited 73 before report install")
            )
            assert terminal.state is not None
            assert terminal.state.is_crashed()

            changed = _run_state(replace(request, initial_cash=240_000.0))
            assert changed.is_failed()
            states = _claim_concurrently(request, monkeypatch)
            assert sum(item.is_completed() for item in states) == 1
            (loser,) = [item for item in states if item.is_failed()]
            assert "lost the claim" in (loser.message or "")
            assert _execution_facts(request.run_id) == (audit, lineage)
            result = job(request)
            assert result["status"] == "completed"

            _assert_cancelled_refuses_takeover(client, request)
            _assert_handled_failure_retries_same_flow(request, monkeypatch)
            _assert_persisted_request_matches_first_claim(request)

        _assert_relocated_report(Path(root), request, version, monkeypatch)


def _assert_persisted_request_matches_first_claim(
    original: BacktestFlowRequest,
) -> None:
    command = BacktestRunCommand(
        strategy_id=original.strategy_id,
        strategy_version=original.strategy_version,
        start_date=original.start_date,
        end_date=original.end_date,
        initial_cash=original.initial_cash,
        historical_reconstruction=original.historical_reconstruction,
        data_version_id=original.data_version_id,
    )
    with closing(make_app_container()) as container:
        prepared = container.get(BacktestRunHandler).handle(command)
    saved = replace(
        original, run_id=prepared.run_id, rebalance_freq=prepared.rebalance_freq
    )
    for other in (
        replace(saved, start_date="2014-10-14"),
        replace(saved, initial_cash=240_000.0),
        replace(saved, data_version_id="b" * 64),
        replace(saved, participation_rate=0.15),
    ):
        state = _run_state(other)
        assert state.is_failed()
        assert "conflicts with saved run" in (state.message or "")
    with create_strategy_bundle() as bundle:
        assert bundle.run_service is not None
        assert bundle.backtest_attempts is not None
        record = bundle.run_service.get_run(saved.run_id)
        assert record is not None
        assert record.status == "pending"
        assert bundle.backtest_attempts.latest_backtest_attempt(saved.run_id) is None

    job = run_backtest_flow.with_options(retries=0)
    assert job(saved)["status"] == "completed"


def _assert_handled_failure_retries_same_flow(
    original: BacktestFlowRequest, patch: pytest.MonkeyPatch
) -> None:
    request = replace(original, run_id="prefect-backtest-report-write-retry")
    persist = BacktestService._persist_artifact
    calls = 0

    def interrupt_once(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise AppProcessError(f"{REPORT_WRITE_FAILURE}: injected pre-install exit")
        return persist(self, *args, **kwargs)

    with patch.context() as fault:
        fault.setattr(BacktestService, "_persist_artifact", interrupt_once)
        result = run_backtest_flow.with_options(retries=1, retry_delay_seconds=0)(
            request
        )
    assert result["status"] == "completed"
    assert calls == 2
    with create_strategy_bundle() as bundle:
        assert bundle.backtest_attempts is not None
        attempt = bundle.backtest_attempts.latest_backtest_attempt(request.run_id)
        assert attempt is not None
        assert attempt.previous_state_type == "SCHEDULED"


def _assert_cancelled_refuses_takeover(
    client: SyncPrefectClient, request: BacktestFlowRequest
) -> None:
    job = run_backtest_flow.with_options(retries=0)
    cancelled = replace(request, run_id="prefect-backtest-cancelled")
    stopped = client.create_flow_run(job, parameters={"request": asdict(cancelled)})
    _stop_worker(stopped.id)
    with create_strategy_bundle() as bundle:
        assert bundle.run_service is not None
        assert bundle.run_service.mark_cancelled(cancelled.run_id)
    client.set_flow_run_state(stopped.id, Crashed(message="cancelled after exit"))
    assert _run_state(cancelled).is_failed()
    with create_strategy_bundle() as bundle:
        assert bundle.run_service is not None
        record = bundle.run_service.get_run(cancelled.run_id)
        assert record is not None
        assert record.status == "cancelled"


def _assert_relocated_report(
    root: Path, request: BacktestFlowRequest, version: str, patch: pytest.MonkeyPatch
) -> None:
    relocated = root / "relocated"
    (root / "state").rename(relocated)
    patch.setenv("DITTO_STATE_ROOT", str(relocated))
    patch.setenv("SQLITE_PATH", str(relocated / "metadata/metadata.sqlite"))
    with closing(make_app_container()) as container:
        product = container.get(BacktestQueryFacade)
        assert product.get_report(request.run_id) is not None
        assert product.get_nav_series(request.run_id)
        saved = product.get_request(request.run_id)
        assert saved is not None
        assert saved["data_version_id"] == version


def _submit_workbench_and_interrupt(version: str, receipt: Path, fault: str) -> None:
    from ditto_apps.api.routes import backtest_run_routes
    from ditto_apps.main import app
    from fastapi.testclient import TestClient

    reached = Event()
    release = Event()
    duplicate_finished = Event()
    persist = BacktestService._persist_artifact
    execute = backtest_run_routes.execute_workbench_backtest

    def interrupt(self, *args, **kwargs):
        if fault == "after_install":
            persist(self, *args, **kwargs)
        reached.set()
        assert release.wait(35)
        os._exit(73)

    def observe_active_duplicate(run_id: str) -> None:
        execute(run_id)
        duplicate_finished.set()

    with pytest.MonkeyPatch.context() as patch, TestClient(app) as client:
        patch.setattr(BacktestService, "_persist_artifact", interrupt)
        patch.setattr(
            backtest_run_routes, "execute_workbench_backtest", observe_active_duplicate
        )
        body = {
            "strategy_id": "seed_etf_industry_rotation",
            "strategy_version": 1,
            "start_date": "2014-10-13",
            "end_date": "2014-11-07",
            "initial_cash": 250_000.0,
            "historical_reconstruction": True,
            "data_version_id": version,
        }
        headers = {"Idempotency-Key": "http-recovery-original"}
        response = client.post("/api/v1/backtests/runs", json=body, headers=headers)
        assert response.status_code == 202, response.text
        run_id = response.json()["data"]["run_id"]
        assert reached.wait(35)
        replay = client.post("/api/v1/backtests/runs", json=body, headers=headers)
        assert replay.status_code == 202, replay.text
        assert replay.json()["data"]["run_id"] == run_id
        assert duplicate_finished.wait(20)
        current = client.get(f"/api/v1/backtests/runs/{run_id}")
        assert current.json()["data"]["status"] == "running"
        if fault == "cancel":
            cancel = client.post(f"/api/v1/backtests/runs/{run_id}/cancel")
            assert cancel.status_code == 200, cancel.text
        receipt.write_text(run_id, encoding="utf-8")
        release.set()
        Event().wait(5)  # A different thread exits the entire process.


def _read_resumed_workbench(run_id: str, expected: str) -> None:
    from ditto_apps.main import app
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        deadline = monotonic() + 35
        while True:
            response = client.get(f"/api/v1/backtests/runs/{run_id}")
            assert response.is_success, response.text
            status = response.json()["data"]["status"]
            if status not in ("running", "pending"):
                break
            assert monotonic() < deadline, response.text
            sleep(0.025)
        assert status == expected, response.text
        report = client.get(f"/api/v1/backtests/runs/{run_id}/report")
        assert report.status_code == (200 if status == "completed" else 404), (
            report.text
        )
        if status == "completed":
            nav = client.get(f"/api/v1/backtests/runs/{run_id}/nav?require_report=true")
            assert nav.is_success, nav.text
            assert nav.json()["data"]


def _finish_workbench_process(worker, *, exitcode: int) -> None:
    worker.join(timeout=65)
    if worker.is_alive():
        worker.kill()
        worker.join()
        pytest.fail("workbench worker did not reach the expected boundary")
    assert worker.exitcode == exitcode


def _workbench_attempt(run_id: str):
    with create_strategy_bundle() as bundle:
        assert bundle.backtest_attempts is not None
        return bundle.backtest_attempts.latest_backtest_attempt(run_id)


@pytest.mark.parametrize("fault", ["before_install", "after_install", "cancel"])
def test_workbench_http_restart_takes_over_the_same_frozen_run(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    monkeypatch.setenv("DITTO_ENVIRONMENT", "testing")
    monkeypatch.setenv("TUSHARE_TOKEN", "isolated-workbench-backtest")
    monkeypatch.setenv("DITTO_GIT_SHA", "a" * 40)
    monkeypatch.setenv("DITTO_RESEARCH_CODE_VERSION", "a" * 40)
    with TemporaryDirectory(dir="/tmp", prefix="ditto-workbench-attempt-") as root:
        monkeypatch.setenv("DITTO_ACCEPTANCE_DATA_ROOT", root)
        monkeypatch.setenv("DITTO_STATE_ROOT", f"{root}/state")
        monkeypatch.setenv("SQLITE_PATH", f"{root}/state/metadata/metadata.sqlite")
        version = _seed_lake_backtest_inputs()
        context = multiprocessing.get_context("spawn")
        receipt = Path(root) / "http-run-id"
        worker = context.Process(
            target=_submit_workbench_and_interrupt, args=(version, receipt, fault)
        )
        worker.start()
        _finish_workbench_process(worker, exitcode=73)
        run_id = receipt.read_text(encoding="utf-8")
        first = _workbench_attempt(run_id)
        assert first is not None
        assert first.previous_state_id == ""
        audit, lineage = _execution_facts(run_id)
        assert audit
        assert len(lineage) == 1

        expected = "cancelled" if fault == "cancel" else "completed"
        # Simulate multiple API workers each sweeping the same interrupted run.
        workers = [
            context.Process(target=_read_resumed_workbench, args=(run_id, expected))
            for _ in range(2 if fault == "before_install" else 1)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            _finish_workbench_process(worker, exitcode=0)
        final = _workbench_attempt(run_id)
        assert final is not None
        if fault == "before_install":
            assert final.previous_state_id == first.running_state_id
            assert final.previous_state_type == "LOCK_RELEASED"
        else:
            # An installed report is registered as-is, and cancelled runs stay terminal.
            assert final == first
        assert _execution_facts(run_id) == (audit, lineage)
        if expected == "completed":
            original = BacktestFlowRequest(
                run_id=run_id,
                strategy_id="seed_etf_industry_rotation",
                start_date="2014-10-13",
                end_date="2014-11-07",
            )
            _assert_relocated_report(Path(root), original, version, monkeypatch)
