"""The benchmark certifies artifacts actually written and the exact worker inputs."""

import hashlib
import json
import subprocess
import sys
from dataclasses import replace
from types import MappingProxyType

import orjson
import pytest
from ditto_application.processes.execution.strategy_input import (
    BacktestArtifactWriteOptions,
    write_backtest_artifacts,
)
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.accounting.account import AccountView
from ditto_portfolio.accounting.cash import CashBook
from ditto_portfolio.accounting.position import Position
from packages.application.tests.unit.process.test_backtest_serialization_unit import (
    _make_report,
)
from scripts.evidence import canonical_run_baseline as baseline


def test_measurement_certifies_persisted_artifacts_and_daily_positions(tmp_path):
    iid = InstrumentId(1)
    position = Position(iid, 1000, 1000, 4.0, 4000.0, 0.0, 0.0, 5.0)
    account = AccountView(
        MappingProxyType({iid: position}),
        CashBook(1001000.0, 1001000.0, 0.0),
        1005000.0,
        1005000.0,
        4000.0,
    )
    report = replace(
        _make_report(),
        account_series=(("2026-03-21", account),),
        final_account_state=account,
    )
    options = BacktestArtifactWriteOptions(
        fee_statement={
            "final_cash": account.cash.total,
            "fills": [
                {"fill_id": fill.fill_id, "total_fee": fill.fee}
                for fill in report.fill_log
            ],
        }
    )
    write_backtest_artifacts(report, tmp_path, options=options)
    first = baseline._verified_result(report, tmp_path)
    changed = replace(
        account,
        positions=MappingProxyType(
            {
                iid: replace(
                    position, available_quantity=0, average_cost=9, total_fees=999
                )
            }
        ),
    )
    altered = replace(report, account_series=(("2026-03-21", changed),))
    write_backtest_artifacts(altered, tmp_path, options=options)
    assert (
        first["daily_accounts"]
        != baseline._verified_result(altered, tmp_path)["daily_accounts"]
    )

    artifact = tmp_path / "backtest_report.json"
    original = artifact.read_bytes()
    saved = orjson.loads(original)
    saved["nav_series"] = [-123.0, -456.0]
    artifact.write_bytes(orjson.dumps(saved))
    with pytest.raises(ValueError, match="persisted report"):
        baseline._verified_result(altered, tmp_path)
    artifact.write_bytes(original)
    (tmp_path / "fill_log.parquet").unlink()
    with pytest.raises(FileNotFoundError):
        baseline._verified_result(altered, tmp_path)


def test_workers_use_one_frozen_input(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    output = tmp_path / "result.json"
    original = {"data_version_id": "a" * 64, "request": {"initial_cash": 1000}}
    payload = json.dumps(original).encode()
    config.write_bytes(payload)
    observed = []

    def worker(command, **kwargs):
        received = kwargs["input"]
        config.write_text(json.dumps({"data_version_id": "b" * 64, "request": {}}))
        observed.append(received)
        sample = {
            "version": original["data_version_id"],
            "request": original["request"],
            "code": "rev",
            "environment": "env",
            "mode": command[-1],
            "repeat": 0,
            "logical_object_bytes": {"object": 16},
            "read_plan_sha256": "read-plan",
            "seconds": 1.0,
            "object_bytes": {"object": 16},
            "result_sha256": "expected",
            "config_sha256": hashlib.sha256(received).hexdigest(),
        }
        assert command[3] == "-"
        return subprocess.CompletedProcess(
            command, 0, stdout=json.dumps([sample]).encode()
        )

    monkeypatch.setattr(
        sys, "argv", ["bench", str(config), str(output), "--repeats", "1"]
    )
    monkeypatch.setattr(baseline, "_source_revision", lambda: "rev")
    monkeypatch.setattr(baseline.platform, "platform", lambda: "test-machine")
    monkeypatch.setattr(baseline.subprocess, "run", worker)
    baseline.main()
    assert observed == [payload] * 10
    result = json.loads(output.read_bytes())
    assert result["version"] == original["data_version_id"]
    assert result["comparison"] == "parquet"
    assert result["cold_process"]["within_budget"]

    samples = result["samples"]
    samples[0]["read_plan_sha256"] = "different"
    with pytest.raises(ValueError, match="different code, files, queries"):
        baseline._validate_pair(
            samples, original, hashlib.sha256(payload).hexdigest(), "rev"
        )


def test_benchmark_rejects_main_worktree_live_roots_and_linked_copies(
    tmp_path, monkeypatch
):
    main = tmp_path / "main"
    current = tmp_path / "worktrees" / "candidate"
    copied = current / ".cache" / "benchmark"
    live = tmp_path / "active-runtime"
    for root in (main / "data", copied, live):
        (root / "canonical").mkdir(parents=True)
        (root / "canonical/catalog.sqlite").touch()
    monkeypatch.setenv("DITTO_STATE_ROOT", str(live))
    monkeypatch.setattr(
        baseline.subprocess,
        "check_output",
        lambda *args, **kwargs: f"worktree {main}\0\0worktree {current}\0\0",
    )

    baseline._require_disposable_state(copied, current)
    for protected in (main / "data", live):
        with pytest.raises(ValueError, match="select a prepared disposable"):
            baseline._require_disposable_state(protected, current)
    monkeypatch.delenv("DITTO_STATE_ROOT")
    monkeypatch.setenv("DITTO_DATA_ROOT", str(live))
    with pytest.raises(ValueError, match="select a prepared disposable"):
        baseline._require_disposable_state(live, current)
    (copied / "metadata").symlink_to(live, target_is_directory=True)
    with pytest.raises(ValueError, match="must own its files"):
        baseline._require_disposable_state(copied, current)


def test_benchmark_worker_cannot_inherit_the_live_storage_or_provider(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    state = tmp_path / ".cache" / "copy"
    (state / "canonical").mkdir(parents=True)
    (state / "canonical/catalog.sqlite").touch()
    overrides = {
        "DATA_ROOT": str(tmp_path / "actual"),
        "DITTO_TRADING_SQLITE_PATH": str(tmp_path / "actual" / "trading.sqlite"),
        "DUCKDB_PATH": str(tmp_path / "actual" / "legacy"),
        "TUSHARE_TOKEN": "example",
    }
    monkeypatch.setattr(baseline.os, "environ", overrides.copy())
    monkeypatch.setattr(baseline.subprocess, "check_output", lambda *args, **kwargs: "")
    monkeypatch.setattr(baseline, "_source_revision", lambda: "code")
    monkeypatch.setattr(
        baseline, "environment_identity", lambda *args, **kwargs: "lock"
    )
    baseline._configure_state({"state_copy": str(state)})
    env = baseline.os.environ
    assert env["DITTO_STATE_ROOT"] == str(state.resolve())
    assert env["DITTO_TRADING_SQLITE_PATH"] == str(
        state.resolve() / "trading/trading.sqlite"
    )
    assert set(env).isdisjoint({"DATA_ROOT", "DUCKDB_PATH", "TUSHARE_TOKEN"})
    assert env["DITTO_CONFIG_ROOT"] != str(tmp_path)
