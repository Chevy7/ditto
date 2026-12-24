"""Staged local full-verification runner with concurrency budget and fail-fast."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, NamedTuple

from tooling.agent_harness import impact_scope
from tooling.agent_harness import policy as pm
from tooling.agent_harness import runner as rm
from tooling.dev.system_tests import web_build_matches_cohort

_MIN_PARALLEL_CPUS = 2
_LOW_MEM_GIB = 12.0
_DEFAULT_MEM_BYTES = 16 * 1024**3
_THREAD_CAP_KEYS = (
    "POLARS_MAX_THREADS",
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
)
_SERIAL_TRIGGER_PREFIXES = (
    "apps/backend/src/ditto_apps/main.py",
    "apps/backend/src/ditto_apps/registry/infra/",
    "apps/backend/tests/fixtures/",
    "apps/backend/tests/conftest.py",
    "packages/data/src/ditto_data/catalog/catalog_schema.sql",
    "packages/data/src/ditto_data/reference/reference_schema.sql",
)
_PHASE1_STATIC_STEPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("toolchain-check", ("task", "toolchain-check")),
    ("python-env", ("task", "python-environment-check")),
    ("fmt-check", ("task", "fmt-check")),
    ("lint", ("task", "lint")),
    ("type-all", ("task", "type-all")),
    ("arch-check", ("task", "arch-check")),
    ("web-static-check", ("task", "web-static-check")),
    ("contract-static", ("task", "contract-static")),
    ("cohort-compatibility", ("task", "cohort-compatibility-check")),
    ("harness-validate", ("task", "harness-validate")),
    ("harness-type", ("task", "harness-type")),
    ("platform-manifest", ("task", "platform-manifest-check")),
)


class LocalConcurrencyBudget(NamedTuple):
    """Unified CPU and memory concurrency budget for local test runners."""

    cpu_count: int
    memory_gib: float
    pytest_workers: int
    vitest_workers: int
    system_workers: int
    thread_cap_env: dict[str, str]


class PhaseStep(NamedTuple):
    """One executable step inside a staged verification phase."""

    label: str
    command: Sequence[str]
    lane: str = ""
    directory: str = ""


def _detect_memory_bytes() -> int:
    if sys.platform == "darwin":
        res = subprocess.run(
            ["sysctl", "-n", "hw.memsize"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip().isdigit():
            return int(res.stdout.strip())
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if isinstance(pages, int) and isinstance(page_size, int) and pages > 0:
            return pages * page_size
    except (AttributeError, OSError, ValueError):
        pass
    return _DEFAULT_MEM_BYTES


def _env_positive_int(env: Mapping[str, str], key: str) -> int | None:
    raw = env.get(key, "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return int(raw)
    return None


def compute_concurrency_budget(
    *,
    cpu_count: int | None = None,
    memory_bytes: int | None = None,
    env: Mapping[str, str] | None = None,
) -> LocalConcurrencyBudget:
    """Compute bounded local worker counts to prevent CPU/RAM thrashing."""
    cpus = max(1, cpu_count if cpu_count is not None else (os.cpu_count() or 4))
    mem_b = memory_bytes if memory_bytes is not None else _detect_memory_bytes()
    mem_gib = round(mem_b / (1024**3), 2)
    src_env = os.environ if env is None else env

    py_default = min(4, max(2, cpus // 2)) if cpus >= _MIN_PARALLEL_CPUS else 1
    if mem_gib < _LOW_MEM_GIB:
        py_default = min(py_default, 2)
    web_default = min(2, max(1, cpus // 4))
    if py_default + web_default > max(2, cpus - 1):
        web_default = max(1, max(2, cpus - 1) - py_default)
    sys_default = min(2, max(1, cpus // 4))

    py_w = _env_positive_int(src_env, "DITTO_LOCAL_PYTEST_WORKERS") or py_default
    web_w = _env_positive_int(src_env, "DITTO_LOCAL_VITEST_WORKERS") or web_default
    sys_w = _env_positive_int(src_env, "DITTO_LOCAL_SYSTEM_WORKERS") or sys_default

    return LocalConcurrencyBudget(
        cpu_count=cpus,
        memory_gib=mem_gib,
        pytest_workers=py_w,
        vitest_workers=web_w,
        system_workers=sys_w,
        thread_cap_env=dict.fromkeys(_THREAD_CAP_KEYS, "1"),
    )


def discover_upfront_serial_integration_tests(
    root: Path,
    changed_paths: Sequence[str],
    *,
    graph: impact_scope.ModuleGraph | None = None,
) -> tuple[str, ...]:
    """Identify serial backend integration tests affected by changed files."""
    if not changed_paths:
        return ()
    selected: set[str] = set()
    int_root = root / "apps/backend/tests/integration"

    for raw in changed_paths:
        norm = raw.replace("\\", "/")
        if (
            norm.startswith("apps/backend/tests/integration/")
            and norm.endswith(".py")
            and Path(norm).name.startswith("test_")
            and (root / norm).is_file()
        ):
            selected.add(norm)
        triggers_serial = norm.endswith(".sql") or any(
            norm == pref or norm.startswith(pref) for pref in _SERIAL_TRIGGER_PREFIXES
        )
        if triggers_serial and int_root.is_dir():
            selected.update(
                p.relative_to(root).as_posix()
                for p in sorted(int_root.rglob("test_*.py"))
            )
    if graph is not None and not graph.incomplete:
        sel = impact_scope.select_affected_tests(graph, changed_paths)
        if not sel.incomplete:
            selected.update(
                p
                for p in sel.selected
                if p.startswith("apps/backend/tests/integration/")
            )
    return tuple(sorted(selected))


def _terminate_proc_group(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        proc.terminate()
    try:
        proc.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            proc.kill()
        proc.wait(timeout=2.0)


class _PhaseCancellation:
    """Coordinate fail-fast process-group cancellation across worker threads."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self._lock = threading.Lock()
        self._active: dict[str, subprocess.Popen[str]] = {}
        self._cancelled: set[str] = set()

    def register(self, label: str, proc: subprocess.Popen[str]) -> bool:
        with self._lock:
            if self.event.is_set():
                self._cancelled.add(label)
                _terminate_proc_group(proc)
                return False
            self._active[label] = proc
            return True

    def unregister(self, label: str) -> None:
        with self._lock:
            self._active.pop(label, None)

    def mark_skipped(self, label: str) -> None:
        with self._lock:
            self._cancelled.add(label)

    def is_cancelled(self, label: str) -> bool:
        with self._lock:
            return label in self._cancelled

    def cancel_all(self) -> None:
        if self.event.is_set():
            return
        self.event.set()
        with self._lock:
            victims = list(self._active.items())
            for lbl, _ in victims:
                self._cancelled.add(lbl)
        for _, proc in victims:
            _terminate_proc_group(proc)


def _execute_step(
    root: Path,
    step: PhaseStep,
    env: Mapping[str, str],
    gate: _PhaseCancellation,
    log_out: Any,
) -> tuple[PhaseStep, int, str, float]:
    if gate.event.is_set():
        gate.mark_skipped(step.label)
        return step, -1, "", 0.0
    cwd = root / step.directory if step.directory else root
    t0 = time.monotonic()
    print(
        f"verify: start {step.label}: {' '.join(step.command)}",
        file=log_out,
        flush=True,
    )
    proc = subprocess.Popen(
        list(step.command),
        cwd=cwd,
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    if not gate.register(step.label, proc):
        return step, -1, "", 0.0
    try:
        out, _ = proc.communicate()
    finally:
        gate.unregister(step.label)
    return step, proc.returncode, (out or "").strip(), time.monotonic() - t0


def run_phase_steps(
    root: Path,
    steps: Sequence[PhaseStep],
    env: Mapping[str, str],
    *,
    max_workers: int,
    fail_fast: bool = True,
    out_s: Any = None,
    err_s: Any = None,
) -> tuple[bool, list[dict[str, Any]], dict[str, int]]:
    """Run phase steps concurrently with fail-fast cancellation and immediate repro."""
    if not steps:
        return True, [], {}
    log_out = sys.stdout if out_s is None else out_s
    log_err = sys.stderr if err_s is None else err_s
    gate = _PhaseCancellation()
    full_env = {**os.environ, **env}
    failures: list[dict[str, Any]] = []
    durations: dict[str, int] = {}
    eff_workers = max(1, min(max_workers, len(steps)))
    with ThreadPoolExecutor(max_workers=eff_workers) as pool:
        futs = [
            pool.submit(_execute_step, root, step, full_env, gate, log_out)
            for step in steps
        ]
        for fut in as_completed(futs):
            step, code, text, sec = fut.result()
            if gate.is_cancelled(step.label):
                continue
            durations[step.label] = round(sec * 1000)
            status = "passed" if code == 0 else f"FAILED ({code})"
            print(
                f"verify: {step.label}: {status} in {sec:.1f}s",
                file=log_out,
                flush=True,
            )
            if code != 0:
                aff = rm.AffectedStep(
                    step.label, step.command, step.lane, step.directory
                )
                summary = rm.summarize_failure(aff, code, text)
                failures.append(summary)
                print(rm.format_failure_summary(summary), file=log_err, flush=True)
                if fail_fast:
                    gate.cancel_all()
    return not failures, failures, durations


def _resolve_changed_paths(root: Path, base_ref: str | None) -> list[str]:
    paths: set[str] = set()
    try:
        paths.update(pm.changed_paths(root))
    except RuntimeError:
        pass
    try:
        base = base_ref or rm.default_base_ref(root)
        paths.update(rm.branch_changed_paths(root, base))
    except RuntimeError:
        pass
    return sorted(paths)


def run_static_phase(
    root: Path, env: Mapping[str, str], budget: LocalConcurrencyBudget
) -> bool:
    """Phase 1 (~10s): pure static, contract snapshot, and manifest checks."""
    steps = tuple(PhaseStep(lbl, cmd) for lbl, cmd in _PHASE1_STATIC_STEPS)
    ok, _, _ = run_phase_steps(
        root,
        steps,
        env,
        max_workers=min(6, max(2, budget.cpu_count)),
        fail_fast=True,
    )
    return ok


def run_tests_phase(
    root: Path,
    env: Mapping[str, str],
    budget: LocalConcurrencyBudget,
    *,
    changed_paths: Sequence[str],
    include_pit: bool = False,
) -> bool:
    """Phase 2: upfront serial integration & snapshot, then budgeted test pool."""
    budget_env = {**env, **budget.thread_cap_env}
    upfront: list[PhaseStep] = []
    serial_targets = discover_upfront_serial_integration_tests(root, changed_paths)
    if serial_targets:
        upfront.append(
            PhaseStep(
                "upfront-serial-integration",
                [
                    "uv",
                    "run",
                    "--no-sync",
                    "pytest",
                    "-q",
                    "-n",
                    "0",
                    "--no-cov",
                    *serial_targets,
                ],
                "serial",
            )
        )
    upfront.append(
        PhaseStep(
            "golden-snapshot", ["task", "test", "--", "--snapshot", "-q", "--no-cov"]
        )
    )
    ok_upfront, _, _ = run_phase_steps(
        root, upfront, budget_env, max_workers=1, fail_fast=True
    )
    if not ok_upfront:
        return False

    print(
        f"verify: local concurrency budget: cpus={budget.cpu_count} "
        f"ram={budget.memory_gib:.1f}GiB pytest=-n{budget.pytest_workers} "
        f"vitest=--maxWorkers={budget.vitest_workers}",
        flush=True,
    )
    pool_steps = [
        PhaseStep(
            "test-fast",
            [
                "task",
                "test",
                "--",
                "--fast",
                "-n",
                str(budget.pytest_workers),
                "--dist=worksteal",
            ],
            "fast",
        ),
        PhaseStep(
            "web-test",
            ["task", "web-test", "--", f"--maxWorkers={budget.vitest_workers}"],
            "web-test",
        ),
        PhaseStep(
            "web-scripts-test",
            [
                "task",
                "web-scripts-test",
                "--",
                f"--maxWorkers={budget.vitest_workers}",
            ],
            "web-test",
        ),
        PhaseStep("contract-conformance", ["task", "contract-conformance"], "contract"),
        PhaseStep("harness-test", ["task", "harness-test"], "tooling"),
        PhaseStep("tooling-test", ["task", "tooling-test"], "tooling"),
    ]
    if include_pit:
        pool_steps.append(
            PhaseStep(
                "pit",
                ["task", "pit", "--", f"--maxprocesses={budget.pytest_workers}"],
                "pit",
            )
        )
    ok_pool, _, _ = run_phase_steps(
        root, pool_steps, budget_env, max_workers=2, fail_fast=True
    )
    return ok_pool


def run_system_phase(
    root: Path, env: Mapping[str, str], budget: LocalConcurrencyBudget
) -> bool:
    """Phase 3: full-stack system E2E with cohort-verified Web build reuse."""
    sys_env = {**env, **budget.thread_cap_env}
    if web_build_matches_cohort(root):
        sys_env["DITTO_REUSE_WEB_BUILD"] = "1"
        print(
            "verify: reusing cohort-verified apps/web/dist for system tests",
            flush=True,
        )
    steps = (
        PhaseStep(
            "test-system",
            ["task", "test-system", "--", "--workers", str(budget.system_workers)],
        ),
    )
    ok, _, _ = run_phase_steps(root, steps, sys_env, max_workers=1, fail_fast=True)
    return ok


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for staged local verification phases."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--phase",
        choices=("static", "tests", "full"),
        default="tests",
    )
    parser.add_argument("--base", default=None)
    args = parser.parse_args(argv)
    root = pm.git_root(Path.cwd())
    env = rm.sanitized_environment(root)
    budget = compute_concurrency_budget(env=env)
    changed = _resolve_changed_paths(root, args.base)

    if args.phase in {"static", "full"} and not run_static_phase(root, env, budget):
        return 1
    if args.phase in {"tests", "full"} and not run_tests_phase(
        root, env, budget, changed_paths=changed, include_pit=(args.phase == "full")
    ):
        return 1
    if args.phase == "full" and not run_system_phase(root, env, budget):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
