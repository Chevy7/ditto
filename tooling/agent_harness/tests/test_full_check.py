"""Tests for V1 local staged full check, concurrency budget, and fail-fast."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest
import yaml

from tooling.agent_harness import full_check as fc
from tooling.agent_harness import runner as rm
from tooling.quality.concurrency_budget import compute_concurrency_budget
from tooling.quality.test_selection import UPFRONT_SERIAL_EXPR

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_concurrency_budget_scales_safely_and_honors_overrides() -> None:
    tiny = compute_concurrency_budget(cpu_count=2, memory_bytes=8 * 1024**3, env={})
    assert (tiny.pytest_workers, tiny.vitest_workers, tiny.system_workers) == (1, 1, 1)

    small = compute_concurrency_budget(cpu_count=4, memory_bytes=8 * 1024**3, env={})
    assert small.pytest_workers == 2
    assert small.vitest_workers == 1
    assert small.system_workers == 1
    assert small.thread_cap_env["POLARS_MAX_THREADS"] == "1"
    assert small.thread_cap_env["OMP_NUM_THREADS"] == "1"

    mac16 = compute_concurrency_budget(cpu_count=10, memory_bytes=16 * 1024**3, env={})
    assert 2 <= mac16.pytest_workers <= 4
    assert 1 <= mac16.vitest_workers <= 2
    assert mac16.pytest_workers + mac16.vitest_workers <= 8

    override = compute_concurrency_budget(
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


def test_discover_upfront_serial_integration_and_trigger_liveness(
    tmp_path: Path,
) -> None:
    # Every hardcoded serial trigger file/dir must exist in the real repository.
    for rel_file in fc._SERIAL_TRIGGER_FILES:
        assert (REPO_ROOT / rel_file).is_file(), f"missing trigger file: {rel_file}"
    for rel_dir in fc._SERIAL_TRIGGER_DIRS:
        assert (REPO_ROOT / rel_dir).is_dir(), f"missing trigger dir: {rel_dir}"

    (tmp_path / "apps/backend/tests/integration").mkdir(parents=True)
    t_schema = (
        tmp_path
        / "apps/backend/tests/integration/test_sqlite_baseline_schema_integration.py"
    )
    t_other = tmp_path / "apps/backend/tests/integration/test_api_startup.py"
    t_schema.write_text("def test_s(): pass\n", encoding="utf-8")
    t_other.write_text("def test_o(): pass\n", encoding="utf-8")

    direct = fc.discover_upfront_serial_integration_tests(
        tmp_path, ["apps/backend/tests/integration/test_api_startup.py"]
    )
    assert direct == ("apps/backend/tests/integration/test_api_startup.py",)

    for trigger in (
        "apps/backend/src/ditto_apps/registry/infra/workstation_schema.sql",
        "apps/backend/src/ditto_apps/registry/container.py",
        "apps/backend/tests/integration/conftest.py",
    ):
        sel = fc.discover_upfront_serial_integration_tests(tmp_path, [trigger])
        assert set(sel) == {
            "apps/backend/tests/integration/test_api_startup.py",
            "apps/backend/tests/integration/test_sqlite_baseline_schema_integration.py",
        }

    assert (
        fc.discover_upfront_serial_integration_tests(
            tmp_path, ["apps/web/src/lib/format.ts"]
        )
        == ()
    )

    budget = compute_concurrency_budget(cpu_count=8, memory_bytes=16 * 1024**3, env={})
    upfront, pool = fc.build_tests_phase_steps(
        tmp_path, budget, ["apps/backend/tests/integration/test_api_startup.py"]
    )
    assert len(upfront) == 1
    up_cmd = list(upfront[0].command)
    assert upfront[0].lane == "serial-optional"
    assert "-m" in up_cmd
    assert up_cmd[up_cmd.index("-m") + 1] == UPFRONT_SERIAL_EXPR
    assert "not capacity" in UPFRONT_SERIAL_EXPR
    assert "not slow" in UPFRONT_SERIAL_EXPR
    assert "not snapshot" in UPFRONT_SERIAL_EXPR
    assert {s.label for s in pool} >= {
        "test-fast",
        "web-test",
        "web-scripts-test",
        "golden-snapshot",
        "contract-conformance",
        "harness-test",
        "tooling-test",
    }


def test_run_phase_steps_fails_fast_kills_grandchildren_and_handles_exit5(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Fail-fast cancels slow sibling promptly and excludes it from durations.
    steps = (
        rm.AffectedStep(
            "fast-fail",
            [
                sys.executable,
                "-c",
                "print('FAILED packages/risk/tests/test_a.py::test_x"
                " - AssertionError: bad'); import sys; sys.exit(1)",
            ],
        ),
        rm.AffectedStep(
            "slow-sibling",
            [sys.executable, "-c", "import time; time.sleep(30)"],
        ),
    )
    t0 = time.monotonic()
    ok, failures, durations = fc.run_phase_steps(
        tmp_path, steps, {}, max_workers=2, fail_fast=True
    )
    elapsed = time.monotonic() - t0
    assert ok is False
    assert elapsed < 6.0
    assert len(failures) == 1
    assert failures[0]["step"] == "fast-fail"
    assert "packages/risk/tests/test_a.py::test_x" in failures[0]["targets"]
    assert "fast-fail" in durations
    assert "slow-sibling" not in durations
    err = capsys.readouterr().err
    assert "verify: FAILURE [fast-fail]" in err
    assert "repro:" in err

    # 2. Surviving SIGTERM-ignoring grandchild holding stdout is killed via PGID
    #    after leader exits immediately on SIGTERM (must not hang communicate()).
    pid_file = tmp_path / "grandchild.pid"
    wrapper_code = (
        "import signal, subprocess, sys, time; "
        f"p = subprocess.Popen([sys.executable, '-c', "
        "'import os, pathlib, signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
        "time.sleep(30)']); "
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); "
        "time.sleep(30)"
    )
    gc_steps = (
        rm.AffectedStep(
            "trigger-fail",
            [sys.executable, "-c", "import time, sys; time.sleep(0.4); sys.exit(2)"],
        ),
        rm.AffectedStep("leader-with-grandchild", [sys.executable, "-c", wrapper_code]),
    )
    t1 = time.monotonic()
    ok_gc, fails_gc, _ = fc.run_phase_steps(
        tmp_path, gc_steps, {}, max_workers=2, fail_fast=True
    )
    assert ok_gc is False
    assert len(fails_gc) == 1
    assert time.monotonic() - t1 < 8.0
    if pid_file.is_file():
        gc_pid = int(pid_file.read_text("utf-8").strip())
        with pytest.raises(ProcessLookupError):
            os.kill(gc_pid, 0)

    # 3. serial-optional tolerates pytest exit code 5 (no matching tests).
    ok_e5, fails_e5, _ = fc.run_phase_steps(
        tmp_path,
        (
            rm.AffectedStep(
                "upfront-serial-integration",
                [sys.executable, "-c", "import sys; sys.exit(5)"],
                lane="serial-optional",
            ),
        ),
        {},
        max_workers=1,
    )
    assert ok_e5 is True
    assert fails_e5 == []


def test_run_phase_steps_cancels_siblings_on_exception_and_interrupt(
    tmp_path: Path,
) -> None:
    """Missing executable exception cancels active sibling process groups cleanly."""
    sibling_pid = tmp_path / "sib.pid"
    sib_code = (
        f"import os, pathlib, time; "
        f"pathlib.Path({str(sibling_pid)!r}).write_text(str(os.getpid())); "
        f"time.sleep(30)"
    )
    steps = (
        rm.AffectedStep("running-sib", [sys.executable, "-c", sib_code]),
        rm.AffectedStep("missing-bin", ["/nonexistent/ditto-missing-binary-xyz"]),
    )
    t0 = time.monotonic()
    with pytest.raises(FileNotFoundError):
        fc.run_phase_steps(tmp_path, steps, {}, max_workers=2, fail_fast=True)
    assert time.monotonic() - t0 < 6.0
    if sibling_pid.is_file():
        with pytest.raises(ProcessLookupError):
            os.kill(int(sibling_pid.read_text("utf-8").strip()), 0)


def test_web_package_scripts_and_taskfile_phase_parity() -> None:
    pkg = json.loads((REPO_ROOT / "apps/web/package.json").read_text("utf-8"))
    scripts = pkg["scripts"]
    assert scripts["test:unit"] == "vitest run --project unit --project unit-node"
    assert scripts["test:coverage"] == (
        "pnpm run routes:generate && "
        "vitest run --project unit --project unit-node --coverage"
    )
    assert scripts["test:coverage:shard"] == (
        "pnpm run routes:generate && "
        "vitest run --project unit --project unit-node --coverage --reporter=blob"
    )
    assert scripts["test:coverage:merge"] == (
        "vitest run --project unit --project unit-node --coverage "
        "--merge-reports=.vitest-reports"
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

    # Every static task referenced by _PHASE1_STATIC_STEPS must exist in Taskfile.yml.
    static_tasks = {cmd[1] for _, cmd in fc._PHASE1_STATIC_STEPS if cmd[0] == "task"}
    for tname in static_tasks:
        assert tname in tasks, f"missing static task in Taskfile.yml: {tname}"
    expected_static_union = {
        "toolchain-check",
        "python-environment-check",
        "fmt-check",
        "lint",
        "type-all",
        "arch-check",
        "web-static-check",
        "contract-static",
        "cohort-compatibility-check",
        "harness-validate",
        "harness-type",
        "platform-manifest-check",
    }
    assert expected_static_union <= static_tasks

    # CONTRACT_CONFORMANCE_FILES must exist on disk and match Taskfile.yml 2-way parity.
    con_cmd = " ".join(
        c for c in tasks["contract-conformance"]["cmds"] if isinstance(c, str)
    )
    for rel_contract in fc.CONTRACT_CONFORMANCE_FILES:
        assert (REPO_ROOT / rel_contract).is_file(), f"missing: {rel_contract}"
    task_contract_files = {tok for tok in con_cmd.split() if tok.endswith(".py")}
    assert task_contract_files == set(fc.CONTRACT_CONFORMANCE_FILES)

    # Production EvidencePaths mode wires --junitxml on test-fast and marker-dump step.
    ev = fc.EvidencePaths(
        fast_junit=Path("/tmp/fast.xml"), markers_json=Path("/tmp/markers.json")
    )
    _, ev_pool = fc.build_tests_phase_steps(
        REPO_ROOT,
        compute_concurrency_budget(cpu_count=8, memory_bytes=16 * 1024**3, env={}),
        [],
        evidence=ev,
    )
    ev_labels = {s.label for s in ev_pool}
    assert "marker-dump" in ev_labels
    assert "contract-conformance" not in ev_labels
    fast_step = next(s for s in ev_pool if s.label == "test-fast")
    assert any(a == f"--junitxml={ev.fast_junit}" for a in fast_step.command)


def test_run_phase_steps_unset_env_strips_parent_marker_dump(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Child subprocess must not inherit MARKER_DUMP when stripped via unset_env."""
    monkeypatch.setenv("MARKER_DUMP", "/tmp/should-not-leak.json")
    probe = rm.AffectedStep(
        "check-env",
        [
            sys.executable,
            "-c",
            "import os, sys; sys.exit(0 if 'MARKER_DUMP' not in os.environ else 9)",
        ],
    )
    ok, fails, _ = fc.run_phase_steps(
        tmp_path,
        (probe,),
        dict(os.environ),
        max_workers=1,
        inherit_env=False,
        unset_env=("MARKER_DUMP",),
    )
    assert ok is True
    assert fails == []


def test_explicit_base_propagates_to_phase2_fails_closed_and_macos_readme_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Explicit --base propagates to Phase 2, bad --base fails closed, docs align."""
    from tooling.agent_harness.tests._git_helpers import git as _git
    from tooling.agent_harness.tests._git_helpers import init_repo as _init

    repo = tmp_path / "hist_repo"
    _init(repo)
    (repo / "README.md").write_text("# base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "c0")
    parent_sha = rm._git_out(repo, "rev-parse", "HEAD")[0]

    # Merge a SQL + integration test commit onto main so HEAD == main has 0 diff.
    sql_rel = "apps/backend/src/ditto_apps/registry/infra/workstation_schema.sql"
    int_rel = "apps/backend/tests/integration/test_schema_serial.py"
    for rel, body in (
        (sql_rel, "CREATE TABLE t (id INTEGER PRIMARY KEY) STRICT;\n"),
        (int_rel, "def test_ser(): assert True\n"),
    ):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "c1-merged-on-main")
    _git(repo, "branch", "-M", "main")

    monkeypatch.chdir(repo)
    capsys.readouterr()

    # 1. Dry-run --full --base <parent_sha> forwards --base to check-tests.
    assert (
        rm.main(["--event", "verify-push", "--full", "--base", parent_sha, "--dry-run"])
        == 0
    )
    dry_out = capsys.readouterr().out
    assert f"task check-tests -- --include-pit --base {parent_sha}" in dry_out

    # 2. Execution --full --base <parent_sha> forwards --base to check-tests.
    executed: list[list[str]] = []

    def _capture_exec(
        cmds: list[list[str]],
        _root: Path,
        _env: dict[str, str],
        **_kw: object,
    ) -> rm.VerificationResult:
        executed.extend(list(c) for c in cmds)
        return rm.VerificationResult(True, "", (), "full")

    monkeypatch.setattr(rm, "execute_commands", _capture_exec)
    assert rm.main(["--event", "verify-push", "--full", "--base", parent_sha]) == 0
    assert executed == [
        ["task", "check-static"],
        ["task", "check-tests", "--", "--include-pit", "--base", parent_sha],
        ["task", "test-system"],
    ]

    # 3. Phase 2 full_check with --base <parent_sha> sees the SQL change and
    #    selects the integration test even on a clean merged main checkout!
    seen_phase2_paths: list[str] = []

    def _spy_tests_phase(
        _root: Path,
        _env: object,
        _budget: object,
        *,
        changed_paths: list[str],
        include_pit: bool = False,
    ) -> bool:
        assert include_pit is True
        seen_phase2_paths.extend(changed_paths)
        return True

    monkeypatch.setattr(fc, "run_tests_phase", _spy_tests_phase)
    assert fc.main(["--phase", "tests", "--include-pit", "--base", parent_sha]) == 0
    assert sql_rel in seen_phase2_paths
    assert fc.discover_upfront_serial_integration_tests(repo, seen_phase2_paths) == (
        int_rel,
    )

    # 4. Invalid explicit --base fails closed in BOTH runner (--full) and full_check!
    capsys.readouterr()
    assert (
        rm.main(["--event", "verify-push", "--full", "--base", "no-such-ref-xyz"]) == 1
    )
    assert (
        fc.main(["--phase", "tests", "--include-pit", "--base", "no-such-ref-xyz"]) == 1
    )

    # 5. deploy/macos/README.md matches staged --full commands (no stale $ task pit).
    macos_doc = (REPO_ROOT / "deploy/macos/README.md").read_text(encoding="utf-8")
    assert "task check-static" in macos_doc
    assert "task check-tests -- --include-pit" in macos_doc
    assert "`$ task check`、`$ task test-system`、`$ task pit`" not in macos_doc
