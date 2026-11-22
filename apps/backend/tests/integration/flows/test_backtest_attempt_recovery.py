"""Real Prefect attempts over a retained and published backtest input."""

from __future__ import annotations

import multiprocessing
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from uuid import UUID

import pytest
from ditto_application.commands.backtest import BacktestRunCommand, BacktestRunHandler
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.backtest_audit import REPORT_WRITE_FAILURE
from ditto_application.processes.execution.backtest_process import BacktestService
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_apps.api.routes.backtest_run_routes import build_flow_params
from ditto_apps.jobs.flows.backtest import BacktestFlowRequest, run_backtest_flow
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.strategy import create_strategy_bundle
from ditto_data.lineage.contracts import DataLineageReader
from ditto_execution.audit.execution_audit_service import ExecutionAuditService
from ditto_strategy.storage.sqlite.strategy_run_store import SQLiteStrategyRunWriter
from prefect.client.orchestration import SyncPrefectClient, get_client
from prefect.client.schemas.objects import State
from prefect.flow_engine import run_flow
from prefect.settings import PREFECT_API_URL
from prefect.states import Crashed

_PREPARE_INPUTS = """
from pathlib import Path
from sys import argv

from ditto_application.processes.ingestion.prepare_history import (
    HistoryPreparationRequest,
)
from tests.system.fixtures.historical_backtest_app import prepare_history, repair

repair()
version = prepare_history(
    HistoryPreparationRequest(
        universe="csi_etf_broad",
        asset_class="etf",
        start="2014-01-01",
        end="2014-11-07",
        trading_from="2014-10-13",
        benchmark={"000300.SH": 3_000_001},
    )
)["data_version_id"]
Path(argv[1]).write_text(version, encoding="utf-8")
"""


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
        version_file = Path(root) / "version"
        subprocess.run(  # noqa: S603 - fixed interpreter and fixture code.
            [sys.executable, "-c", _PREPARE_INPUTS, str(version_file)],
            timeout=60,
            check=True,
        )
        version = version_file.read_text(encoding="utf-8")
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
    saved = BacktestFlowRequest.from_mapping(build_flow_params(command, prepared))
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
