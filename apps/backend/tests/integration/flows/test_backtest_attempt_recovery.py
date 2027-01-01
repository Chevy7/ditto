"""Real local-lock workbench backtest execution and restart recovery tests."""

from __future__ import annotations

import multiprocessing
import os
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep

import polars as pl
import pytest
from ditto_application.processes.execution import backtest_audit
from ditto_application.processes.execution.backtest_process import BacktestService
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_apps.jobs.flows.backtest import (
    BacktestFlowRequest,
    execute_workbench_backtest,
)
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.strategy import create_strategy_bundle
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.services.metadata_service import MetadataService
from ditto_execution.audit.execution_audit_service import ExecutionAuditService
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import ConfigInitCoordinator, InitScope, SQLitePool
from ditto_strategy.services.strategy_artifact_service import StrategyArtifactService
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import StrategySpecStorePort
from packages.application.tests.lake_v2_test_support import (
    write_etf_bars,
    write_index_bars,
)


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
            "instrument_id": 3_000_001,
            "trade_date": day,
            "open": 2200.0 + i * 0.5,
            "high": 2210.0 + i * 0.5,
            "low": 2190.0 + i * 0.5,
            "close": 2205.0 + i * 0.5,
            "pre_close": 2204.5 + i * 0.5,
            "volume": 100_000_000.0,
            "amount": 1_000_000_000.0,
            "change_rate": 0.0,
        }
        for i, day in enumerate(open_days)
    ]

    with closing(make_app_container()) as container:
        container.get(ConfigInitCoordinator).initialize(
            scope=InitScope.STARTUP, data_root=container.get(Path)
        )
        store = container.get(ReferenceStore)
        store.upsert_trading_calendar(
            "SSE", [(day, day.weekday() < 5) for day in all_days]
        )
        store.upsert_instruments(
            [
                *[
                    InstrumentMasterRow(
                        instrument_id=iid,
                        vendor_code=ts_code,
                        ticker=ticker,
                        name=name,
                        asset_class="etf",
                        exchange="SSE",
                        etf_category="broad_equity",
                        list_date=list_dt,
                        is_active=True,
                    )
                    for iid, ts_code, ticker, name, list_dt in etf_defs
                ],
                InstrumentMasterRow(
                    instrument_id=3_000_001,
                    vendor_code="000300.SH",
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

        now = datetime(2026, 11, 9, 0, 0, tzinfo=UTC)
        spec_store = container.get(StrategySpecStorePort)
        spec_store.save(
            StrategySpec(
                strategy_id="seed_etf_industry_rotation",
                version=1,
                name="ETF 行业轮动-恢复验收",
                description="5-block attempt recovery fixture",
                universe=UniverseMaskBlock(
                    asset_class="etf",
                    instrument_ids=(2_001_001, 2_001_002, 2_001_004),
                    exclude_st=False,
                    exclude_suspended=True,
                    min_listing_days=0,
                    exclude_one_word_limit=False,
                    min_adv_20d=0.0,
                ),
                alpha=AlphaRankingBlock(
                    factors=(
                        AlphaFactorTerm(
                            name="mom_10d",
                            expression="ts_slope(etf.close, 10)",
                            weight=1.0,
                            direction="desc",
                        ),
                    ),
                    holding_period=5,
                    top_k=2,
                ),
                regime=RegimeExitBlock(),
                allocation=AllocationRebalanceBlock(
                    allocation_method="equal_weight",
                    rebalance_freq="weekly",
                    enter_rank=2,
                    exit_rank=3,
                ),
                execution=ExecutionAssumptionsBlock(),
                state="active",
                created_at=now,
                updated_at=now,
            )
        )
        return container.get(LakeMarketReader).version_id("etf_bar_daily")


def _execution_facts(run_id: str):
    with closing(make_app_container()) as container:
        return container.get(ExecutionAuditService).query(run_id=run_id)


def _assert_relocated_report(
    root: Path, request: BacktestFlowRequest, _version: str, patch: pytest.MonkeyPatch
) -> None:
    relocated = root / "relocated"
    (root / "state").rename(relocated)
    patch.setenv("DITTO_STATE_ROOT", str(relocated))
    patch.setenv(
        "DITTO_WORKSTATION_SQLITE_PATH",
        str(relocated / "workstation/workstation.sqlite"),
    )
    with closing(make_app_container()) as container:
        product = container.get(BacktestQueryFacade)
        assert product.get_report(request.run_id) is not None
        assert product.get_nav_series(request.run_id)
        saved = product.get_request(request.run_id)
        assert saved is not None
        assert saved["start_date"] == request.start_date


def _submit_workbench_and_interrupt(version: str, receipt: Path, fault: str) -> None:
    from ditto_apps.api.routes import backtest_run_routes
    from ditto_apps.main import app
    from fastapi.testclient import TestClient

    reached = Event()
    release = Event()
    duplicate_finished = Event()
    persist = (
        backtest_audit._publish_report_directory
        if fault.startswith("worker_")
        else BacktestService._persist_artifact
    )

    def interrupt(*args, **kwargs):
        if fault.endswith("after_install"):
            persist(*args, **kwargs)
        reached.set()
        assert release.wait(35)
        os._exit(73)

    def observe_active_duplicate(run_id: str) -> None:
        execute_workbench_backtest(run_id, in_subprocess=False)
        duplicate_finished.set()

    with pytest.MonkeyPatch.context() as patch, TestClient(app) as client:
        if fault.startswith("worker_"):
            patch.setattr(backtest_audit, "_publish_report_directory", interrupt)
        else:
            patch.setattr(BacktestService, "_persist_artifact", interrupt)
        patch.setattr(
            backtest_run_routes,
            "submit_backtest_flow",
            lambda run_id: Thread(
                target=observe_active_duplicate, args=(run_id,)
            ).start(),
        )
        body = {
            "strategy_id": "seed_etf_industry_rotation",
            "strategy_version": 1,
            "start_date": "2014-10-13",
            "end_date": "2014-11-07",
            "initial_cash": 250_000.0,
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


def _publication_counts(run_id: str) -> tuple[int, int]:
    with closing(make_app_container()) as container:
        db = container.get(SQLitePool).get_connection()
        trials = db.execute("SELECT COUNT(*) FROM strategy_trial_dedup").fetchone()[0]
        reports = db.execute(
            "SELECT COUNT(*) FROM backtest_artifact WHERE run_id = ? "
            "AND artifact_type = 'backtest_report'",
            (run_id,),
        ).fetchone()[0]
        return trials, reports


def _recover_interrupted_publication(client, patch, run_id: str, fault: str) -> None:
    from ditto_apps.api.routes import backtest_run_routes
    from ditto_apps.jobs.flows.backtest import recover_workbench_backtests

    path = f"/api/v1/backtests/runs/{run_id}"
    failed = client.get(path).json()["data"]
    assert failed["status"] == "failed"
    assert failed["progress_pct"] == 96
    assert failed["current_step"] == "publishing_report"
    assert _publication_counts(run_id) == (1, 0)
    # Explicit retry owns a separate, still cancellable child.
    queued: list[str] = []
    patch.setattr(backtest_run_routes, "submit_backtest_flow", queued.append)
    retry = client.post(path + "/retry")
    assert retry.status_code == 202, retry.text
    child = retry.json()["data"]["run_id"]
    assert queued == [child]
    assert child != run_id
    assert client.post(f"/api/v1/backtests/runs/{child}/cancel").status_code == 200

    # Interrupt the resumed owner before it can register the installed report
    # or reserve publication again when the previous trial had no files yet.
    receipts: list[int] = []

    def race_cancellation(original):
        def interrupt(*args, **kwargs):
            receipts.append(client.post(path + "/cancel").status_code)
            result = original(*args, **kwargs)
            receipts.append(client.post(path + "/cancel").status_code)
            return result

        return interrupt

    if fault == "worker_after_install":
        patch.setattr(
            StrategyArtifactService,
            "save_artifact",
            race_cancellation(StrategyArtifactService.save_artifact),
        )
    else:
        patch.setattr(
            BacktestService,
            "_persist_artifact",
            race_cancellation(BacktestService._persist_artifact),
        )
    assert recover_workbench_backtests(use_subprocess=False) == [run_id]
    assert receipts == [409, 409], receipts
    assert _publication_counts(run_id) == (1, 1)


def _read_resumed_workbench(run_id: str, fault: str) -> None:
    from ditto_apps import main
    from ditto_apps.jobs.flows import backtest
    from fastapi.testclient import TestClient

    expected = "cancelled" if fault == "cancel" else "completed"
    with pytest.MonkeyPatch.context() as patch:
        if fault.startswith("worker_"):
            backtest._reconcile_lost_worker(run_id, "BrokenProcessPool")
            patch.setattr(main, "recover_workbench_backtests", lambda **kwargs: [])
        with TestClient(main.app) as client:
            if fault.startswith("worker_"):
                _recover_interrupted_publication(client, patch, run_id, fault)
            _check_terminal_report(client, run_id, expected)


def _check_terminal_report(client, run_id: str, expected: str) -> None:
    deadline = monotonic() + 45
    while True:
        response = client.get(f"/api/v1/backtests/runs/{run_id}")
        assert response.is_success, response.text
        detail = response.json()["data"]
        status = detail["status"]
        if status not in ("running", "pending"):
            break
        assert monotonic() < deadline, response.text
        sleep(0.05)
    assert status == expected, response.text
    report = client.get(f"/api/v1/backtests/runs/{run_id}/report")
    assert report.status_code == (200 if status == "completed" else 404), report.text
    if status == "completed":
        assert detail["progress_pct"] == 100
        assert detail["current_step"] == "completed"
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


@pytest.mark.parametrize(
    "fault",
    [
        "before_install",
        "after_install",
        "cancel",
        "worker_after_trial",
        "worker_after_install",
    ],
)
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
        monkeypatch.delenv("SQLITE_PATH", raising=False)
        monkeypatch.setenv(
            "DITTO_WORKSTATION_SQLITE_PATH",
            f"{root}/state/workstation/workstation.sqlite",
        )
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
        audit = _execution_facts(run_id)
        assert audit

        expected = "cancelled" if fault == "cancel" else "completed"
        # Simulate two restarts racing to recover the same interrupted run.
        workers = [
            context.Process(target=_read_resumed_workbench, args=(run_id, fault))
            for _ in range(2 if fault == "before_install" else 1)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            _finish_workbench_process(worker, exitcode=0)
        final = _workbench_attempt(run_id)
        assert final is not None
        if fault in ("before_install", "worker_after_trial"):
            assert final.previous_state_id == first.running_state_id
            assert final.previous_state_type == "LOCK_RELEASED"
        else:
            # An installed report is registered as-is, and cancelled runs stay terminal.
            assert final == first
        assert _execution_facts(run_id) == audit
        if expected == "completed":
            original = BacktestFlowRequest(
                run_id=run_id,
                strategy_id="seed_etf_industry_rotation",
                start_date="2014-10-13",
                end_date="2014-11-07",
            )
            _assert_relocated_report(Path(root), original, version, monkeypatch)
