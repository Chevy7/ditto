"""Tests for V1 local three-phase full check, budget, and fail-fast repro."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from tooling.agent_harness import full_check as fc

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_concurrency_budget_scales_safely_and_honors_overrides() -> None:
    small = fc.compute_concurrency_budget(cpu_count=4, memory_bytes=8 * 1024**3, env={})
    assert small.pytest_workers == 2
    assert small.vitest_workers == 1
    assert small.system_workers == 1
    assert small.thread_cap_env["POLARS_MAX_THREADS"] == "1"
    assert small.thread_cap_env["OMP_NUM_THREADS"] == "1"

    mac16 = fc.compute_concurrency_budget(
        cpu_count=10, memory_bytes=16 * 1024**3, env={}
    )
    assert 2 <= mac16.pytest_workers <= 4
    assert 1 <= mac16.vitest_workers <= 2
    assert mac16.pytest_workers + mac16.vitest_workers <= 8

    override = fc.compute_concurrency_budget(
        cpu_count=10,
        memory_bytes=16 * 1024**3,
        env={
            "DITTO_LOCAL_PYTEST_WORKERS": "3",
            "DITTO_LOCAL_VITEST_WORKERS": "1",
            "DITTO_LOCAL_SYSTEM_WORKERS": "2",
        },
    )
    assert (
        override.pytest_workers,
        override.vitest_workers,
        override.system_workers,
    ) == (3, 1, 2)


def test_discover_upfront_serial_integration_tests_selects_schema_and_startup_suites(
    tmp_path: Path,
) -> None:
    (tmp_path / "apps/backend/tests/integration").mkdir(parents=True)
    t_schema = (
        tmp_path
        / "apps/backend/tests/integration/test_sqlite_baseline_schema_integration.py"
    )
    t_other = tmp_path / "apps/backend/tests/integration/test_api_startup.py"
    t_schema.write_text("def test_s(): pass\n", encoding="utf-8")
    t_other.write_text("def test_o(): pass\n", encoding="utf-8")

    # Direct integration test edit selects that file.
    direct = fc.discover_upfront_serial_integration_tests(
        tmp_path, ["apps/backend/tests/integration/test_api_startup.py"]
    )
    assert direct == ("apps/backend/tests/integration/test_api_startup.py",)

    # SQLite baseline schema edit selects integration suite upfront.
    schema_sel = fc.discover_upfront_serial_integration_tests(
        tmp_path, ["apps/backend/src/ditto_apps/registry/infra/workstation_schema.sql"]
    )
    assert set(schema_sel) == {
        "apps/backend/tests/integration/test_api_startup.py",
        "apps/backend/tests/integration/test_sqlite_baseline_schema_integration.py",
    }

    # Unrelated frontend edit selects no backend serial integration tests.
    assert (
        fc.discover_upfront_serial_integration_tests(
            tmp_path, ["apps/web/src/lib/format.ts"]
        )
        == ()
    )


def test_run_phase_steps_fails_fast_prints_repro_and_cancels_siblings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    steps = (
        fc.PhaseStep(
            "fast-fail",
            [
                sys.executable,
                "-c",
                "print('FAILED packages/risk/tests/test_a.py::test_x"
                " - AssertionError: bad'); import sys; sys.exit(1)",
            ],
        ),
        fc.PhaseStep(
            "slow-sibling",
            [sys.executable, "-c", "import time; time.sleep(30)"],
        ),
    )
    ok, failures, durations = fc.run_phase_steps(
        tmp_path, steps, {}, max_workers=2, fail_fast=True
    )
    assert ok is False
    assert len(failures) == 1
    assert failures[0]["step"] == "fast-fail"
    assert "packages/risk/tests/test_a.py::test_x" in failures[0]["targets"]
    assert "repro_cmd" in failures[0]
    assert "fast-fail" in durations
    err = capsys.readouterr().err
    assert "verify: FAILURE [fast-fail]" in err
    assert "repro:" in err


def test_web_package_scripts_do_not_swallow_targeted_file_args() -> None:
    pkg = json.loads((REPO_ROOT / "apps/web/package.json").read_text("utf-8"))
    scripts = pkg["scripts"]
    assert scripts["test:unit"] == "vitest run --project unit"
    assert (
        scripts["test:coverage"]
        == "pnpm run routes:generate && vitest run --project unit --coverage"
    )
    assert scripts["test:scripts"] == "vitest run --project scripts"

    tasks = yaml.safe_load((REPO_ROOT / "Taskfile.yml").read_text("utf-8"))["tasks"]
    token_cmds = [c for c in tasks["web-token-check"]["cmds"] if isinstance(c, str)]
    assert any(
        c.strip() == "pnpm run test:scripts scripts/chart-fallback-sync.test.mjs"
        for c in token_cmds
    )
    quality_seq = [
        c["task"] for c in tasks["web-quality"]["cmds"] if isinstance(c, dict)
    ]
    assert "web-scripts-test" in quality_seq
    check_web_seq = [
        c["task"] for c in tasks["check-web"]["cmds"] if isinstance(c, dict)
    ]
    assert "web-scripts-test" in check_web_seq
    assert "check-static" in tasks
    assert "check-tests" in tasks
    check_seq = [c["task"] for c in tasks["check"]["cmds"] if isinstance(c, dict)]
    assert check_seq == ["check-static", "check-tests"]
