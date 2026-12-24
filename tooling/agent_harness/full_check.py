"""Staged local full-verification runner with concurrency budget and nodeid dedup."""

from __future__ import annotations

import argparse
import hashlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from types import FrameType
from typing import Any, NamedTuple

from tooling.agent_harness import policy as pm
from tooling.agent_harness import runner as rm
from tooling.quality.required_suite_evidence import (
    EvidenceError,
    JUnitReport,
    check_no_disqualified_required_nodes,
    compute_remaining_required_nodes,
    load_marker_dump,
    required_from_dump,
    verify_combined_required_suite_evidence,
    verify_junit_report,
)
from tooling.quality.test_selection import (
    CONTRACT_CONFORMANCE_FILES,
    UPFRONT_SERIAL_EXPR,
)

_MIN_PARALLEL_CPUS = 2
_SMALL_CPU_CEILING = 2
_LOW_MEM_GIB = 12.0
_DEFAULT_MEM_BYTES = 16 * 1024**3
_PYTEST_NO_TESTS = 5
_MIN_PORCELAIN_REC_LEN = 4
_PGROUP_TERM_GRACE_S = 2.0
_PGROUP_POLL_STEP_S = 0.05
_THREAD_CAP_KEYS = (
    "POLARS_MAX_THREADS",
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
)
_SERIAL_TRIGGER_FILES: tuple[str, ...] = (
    "apps/backend/src/ditto_apps/main.py",
    "apps/backend/src/ditto_apps/registry/container.py",
    "apps/backend/tests/conftest.py",
    "apps/backend/tests/integration/conftest.py",
)
_SERIAL_TRIGGER_DIRS: tuple[str, ...] = (
    "apps/backend/src/ditto_apps/registry/infra/",
    "apps/backend/tests/fixtures/",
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

    if cpus <= _SMALL_CPU_CEILING:
        py_default = 1
        web_default = 1
    else:
        py_default = min(4, max(2, cpus // 2))
        if mem_gib < _LOW_MEM_GIB:
            py_default = min(py_default, 2)
        web_default = min(2, max(1, cpus // 4))
        if py_default + web_default > max(_MIN_PARALLEL_CPUS, cpus - 1):
            web_default = max(1, max(_MIN_PARALLEL_CPUS, cpus - 1) - py_default)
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
    root: Path, changed_paths: Sequence[str]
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
        triggers_serial = (
            norm.endswith(".sql")
            or norm in _SERIAL_TRIGGER_FILES
            or any(norm.startswith(prefix) for prefix in _SERIAL_TRIGGER_DIRS)
        )
        if triggers_serial and int_root.is_dir():
            selected.update(
                p.relative_to(root).as_posix()
                for p in sorted(int_root.rglob("test_*.py"))
            )
    return tuple(sorted(selected))


def _pgroup_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _terminate_proc_group(proc: subprocess.Popen[str]) -> None:
    """Terminate the entire process group (leader + grandchildren) without hanging."""
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        if proc.poll() is None:
            proc.terminate()
    deadline = time.monotonic() + _PGROUP_TERM_GRACE_S
    while time.monotonic() < deadline:
        if proc.poll() is not None and not _pgroup_alive(pgid):
            return
        time.sleep(_PGROUP_POLL_STEP_S)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        if proc.poll() is None:
            proc.kill()
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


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
        self.event.set()
        with self._lock:
            victims = list(self._active.items())
            for lbl, _ in victims:
                self._cancelled.add(lbl)
        for _, proc in victims:
            _terminate_proc_group(proc)


def _execute_step(
    root: Path,
    step: rm.AffectedStep,
    env: Mapping[str, str],
    gate: _PhaseCancellation,
    log_out: Any,
) -> tuple[rm.AffectedStep, int, str, float]:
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
        _terminate_proc_group(proc)
        if proc.stdout is not None:
            proc.stdout.close()
        return step, -1, "", 0.0
    try:
        out, _ = proc.communicate()
    finally:
        gate.unregister(step.label)
        if proc.stdout is not None:
            proc.stdout.close()
    return step, proc.returncode, (out or "").strip(), time.monotonic() - t0


def run_phase_steps(
    root: Path,
    steps: Sequence[rm.AffectedStep],
    env: Mapping[str, str],
    *,
    max_workers: int,
    fail_fast: bool = True,
    inherit_env: bool = True,
    unset_env: Sequence[str] = (),
    out_s: Any = None,
    err_s: Any = None,
) -> tuple[bool, list[dict[str, Any]], dict[str, int]]:
    """Run phase steps concurrently with fail-fast cancellation and immediate repro."""
    if not steps:
        return True, [], {}
    log_out = sys.stdout if out_s is None else out_s
    log_err = sys.stderr if err_s is None else err_s
    gate = _PhaseCancellation()
    full_env = {**os.environ, **env} if inherit_env else dict(env)
    for key in unset_env:
        full_env.pop(key, None)
    failures: list[dict[str, Any]] = []
    durations: dict[str, int] = {}
    eff_workers = max(1, min(max_workers, len(steps)))
    with ThreadPoolExecutor(max_workers=eff_workers) as pool:
        futs = [
            pool.submit(_execute_step, root, step, full_env, gate, log_out)
            for step in steps
        ]
        try:
            for fut in as_completed(futs):
                step, code, text, sec = fut.result()
                if gate.is_cancelled(step.label):
                    continue
                durations[step.label] = round(sec * 1000)
                is_opt_empty = (
                    step.lane == "serial-optional" and code == _PYTEST_NO_TESTS
                )
                status = "passed" if (code == 0 or is_opt_empty) else f"FAILED ({code})"
                print(
                    f"verify: {step.label}: {status} in {sec:.1f}s",
                    file=log_out,
                    flush=True,
                )
                if code != 0 and not is_opt_empty:
                    summary = rm.summarize_failure(step, code, text)
                    failures.append(summary)
                    print(rm.format_failure_summary(summary), file=log_err, flush=True)
                    if fail_fast:
                        gate.cancel_all()
        except BaseException:
            for fut in futs:
                fut.cancel()
            gate.cancel_all()
            raise
    return not failures, failures, durations


class EvidencePaths(NamedTuple):
    """Coupled temp artifact paths for exact nodeid diff dedup within a run."""

    fast_junit: Path
    markers_json: Path


def _worktree_signature(root: Path) -> str | None:
    """Hash HEAD + porcelain status + dirty file bytes to detect mid-run mutations."""
    clean_env = pm.clean_git_env()
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    status = subprocess.run(
        [
            "git",
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--no-renames",
        ],
        cwd=root,
        env=clean_env,
        capture_output=True,
        check=False,
    )
    if head.returncode != 0 or status.returncode != 0:
        return None
    hasher = hashlib.sha256()
    hasher.update(head.stdout.strip().encode("utf-8") + b"\0")
    hasher.update(status.stdout + b"\0")
    for rec in status.stdout.split(b"\0"):
        if len(rec) < _MIN_PORCELAIN_REC_LEN or rec[2:3] != b" ":
            continue
        rel = os.fsdecode(rec[3:])
        disk = root / rel
        if disk.is_symlink():
            hasher.update(b"L\0" + str(disk.readlink()).encode("utf-8") + b"\0")
        elif disk.is_file():
            try:
                hasher.update(b"F\0" + disk.read_bytes() + b"\0")
            except OSError:
                return None
    return hasher.hexdigest()


def _resolve_changed_paths(root: Path, base_ref: str | None) -> list[str]:
    paths: set[str] = set()
    try:
        paths.update(pm.changed_paths(root))
    except (RuntimeError, subprocess.SubprocessError):
        pass
    if base_ref is not None:
        paths.update(rm.branch_changed_paths(root, base_ref))
    else:
        try:
            paths.update(rm.branch_changed_paths(root, rm.default_base_ref(root)))
        except RuntimeError:
            pass
    return sorted(paths)


def run_static_phase(
    root: Path, env: Mapping[str, str], budget: LocalConcurrencyBudget
) -> bool:
    """Phase 1: pure static, contract snapshot, and manifest fail-fast barrier."""
    steps = tuple(rm.AffectedStep(lbl, cmd) for lbl, cmd in _PHASE1_STATIC_STEPS)
    ok, _, _ = run_phase_steps(
        root,
        steps,
        env,
        max_workers=min(6, max(_MIN_PARALLEL_CPUS, budget.cpu_count)),
        fail_fast=True,
        inherit_env=False,
    )
    return ok


def build_tests_phase_steps(
    root: Path,
    budget: LocalConcurrencyBudget,
    changed_paths: Sequence[str],
    *,
    evidence: EvidencePaths | None = None,
) -> tuple[list[rm.AffectedStep], list[rm.AffectedStep]]:
    """Build upfront serial and concurrency-budgeted Phase 2 test steps."""
    upfront: list[rm.AffectedStep] = []
    serial_targets = discover_upfront_serial_integration_tests(root, changed_paths)
    if serial_targets:
        upfront.append(
            rm.AffectedStep(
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
                    "-p",
                    "no:cacheprovider",
                    "-m",
                    UPFRONT_SERIAL_EXPR,
                    *serial_targets,
                ],
                "serial-optional",
            )
        )
    fast_cmd = [
        "task",
        "test",
        "--",
        "--fast",
        "-n",
        str(budget.pytest_workers),
        "--dist=worksteal",
        "-p",
        "no:cacheprovider",
    ]
    if evidence is not None:
        fast_cmd.append(f"--junitxml={evidence.fast_junit}")
    pool_steps = [
        rm.AffectedStep("test-fast", fast_cmd, "fast"),
        rm.AffectedStep(
            "web-test",
            ["task", "web-test", "--", f"--maxWorkers={budget.vitest_workers}"],
            "web-test",
        ),
        rm.AffectedStep(
            "web-scripts-test",
            [
                "task",
                "web-scripts-test",
                "--",
                f"--maxWorkers={budget.vitest_workers}",
            ],
            "web-test",
        ),
        rm.AffectedStep(
            "golden-snapshot",
            [
                "task",
                "test",
                "--",
                "--snapshot",
                "-q",
                "--no-cov",
                "-p",
                "no:cacheprovider",
            ],
            "snapshot",
        ),
        rm.AffectedStep(
            "harness-test",
            ["task", "harness-test", "--", "-p", "no:cacheprovider"],
            "tooling",
        ),
        rm.AffectedStep(
            "tooling-test",
            ["task", "tooling-test", "--", "-p", "no:cacheprovider"],
            "tooling",
        ),
    ]
    if evidence is not None:
        pool_steps.append(
            rm.AffectedStep(
                "marker-dump",
                [
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-m",
                    "tooling.quality.required_suite_evidence",
                    "--dump-to",
                    str(evidence.markers_json),
                ],
                "evidence",
            )
        )
    else:
        pool_steps.append(
            rm.AffectedStep(
                "contract-conformance",
                ["task", "contract-conformance", "--", "-p", "no:cacheprovider"],
                "contract",
            )
        )
    return upfront, pool_steps


def _run_remainder_suite(
    root: Path,
    env: Mapping[str, str],
    *,
    label: str,
    required_nodes: Sequence[str],
    fast_report: JUnitReport,
    scratch: Path,
) -> bool:
    """Run exact remaining required nodeids and verify combined JUnit fail-closed."""
    check_no_disqualified_required_nodes(required_nodes, [fast_report])
    remaining = compute_remaining_required_nodes(required_nodes, [fast_report])
    reports: list[JUnitReport] = [fast_report]
    if remaining:
        sel_file = scratch / f"{label}-selection.txt"
        rem_junit = scratch / f"{label}-junit.xml"
        sel_file.write_text("\n".join(remaining) + "\n", encoding="utf-8")
        target_files = sorted({n.split("::", 1)[0] for n in remaining})
        rem_env = {k: v for k, v in env.items() if k != "MARKER_DUMP"}
        step = rm.AffectedStep(
            f"{label}-remainder",
            [
                "uv",
                "run",
                "--no-sync",
                "pytest",
                "-o",
                "addopts=",
                "--strict-markers",
                "--strict-config",
                "--import-mode=importlib",
                "-q",
                "-n",
                "0",
                "--no-cov",
                "-p",
                "no:cacheprovider",
                "-p",
                "tooling.quality.pytest_inventory",
                f"--selection-input={sel_file}",
                f"--junitxml={rem_junit}",
                *target_files,
            ],
            label,
        )
        print(
            f"verify: {label}: {len(required_nodes) - len(remaining)}/"
            f"{len(required_nodes)} verified in test-fast; "
            f"running {len(remaining)} remaining node(s)",
            flush=True,
        )
        ok_rem, _, _ = run_phase_steps(
            root,
            (step,),
            rem_env,
            max_workers=1,
            fail_fast=True,
            inherit_env=False,
            unset_env=("MARKER_DUMP",),
        )
        if not ok_rem:
            return False
        rem_report = verify_junit_report(
            rem_junit,
            label=f"{label}-remainder",
            expected_tests=len(remaining),
            allow_skips=False,
            disallow_duplicate_cases=True,
        )
        reports.append(rem_report)
    else:
        print(
            f"verify: {label}: all {len(required_nodes)} required node(s) "
            "verified in test-fast",
            flush=True,
        )
    verify_combined_required_suite_evidence(required_nodes, reports)
    return True


def _run_full_required_fallback(
    root: Path, env: Mapping[str, str], *, scratch: Path, include_pit: bool
) -> bool:
    """Run full required suites with zero-skip JUnit enforcement after tree drift."""
    con_junit = scratch / "contract-full-junit.xml"
    fb_steps = [
        rm.AffectedStep(
            "contract-conformance",
            [
                "task",
                "contract-conformance",
                "--",
                "-p",
                "no:cacheprovider",
                f"--junitxml={con_junit}",
            ],
            "contract",
        )
    ]
    pit_junit = scratch / "pit-full-junit.xml"
    if include_pit:
        fb_steps.append(
            rm.AffectedStep(
                "pit",
                [
                    "task",
                    "pit",
                    "--",
                    "-p",
                    "no:cacheprovider",
                    f"--junitxml={pit_junit}",
                ],
                "pit",
            )
        )
    ok_fb, _, _ = run_phase_steps(root, fb_steps, env, max_workers=1, fail_fast=True)
    if not ok_fb:
        return False
    try:
        verify_junit_report(
            con_junit,
            label="contract-conformance",
            allow_skips=False,
            disallow_duplicate_cases=True,
        )
        if include_pit:
            verify_junit_report(
                pit_junit,
                label="pit",
                allow_skips=False,
                disallow_duplicate_cases=True,
            )
    except EvidenceError as err:
        print(
            f"verify: required-suite evidence failed: {err}",
            file=sys.stderr,
            flush=True,
        )
        return False
    return True


def _run_required_suites_with_dedup(
    root: Path,
    env: Mapping[str, str],
    *,
    evidence: EvidencePaths,
    scratch: Path,
    include_pit: bool,
    candidate_stable: bool,
    pre_sig: str | None = None,
) -> bool:
    """Verify contract (and optional PIT) suites via exact nodeid diff fail-closed."""
    if not candidate_stable:
        print(
            "verify: candidate mutated mid-run; running full required suites",
            file=sys.stderr,
            flush=True,
        )
        return _run_full_required_fallback(
            root, env, scratch=scratch, include_pit=include_pit
        )
    if not evidence.fast_junit.is_file() or not evidence.markers_json.is_file():
        print(
            "verify: required-suite evidence failed: missing test-fast junit or "
            "marker-dump artifact",
            file=sys.stderr,
            flush=True,
        )
        return False

    try:
        dump = load_marker_dump(evidence.markers_json)
        contract_nodes = required_from_dump(
            dump, pit_marker=False, paths=CONTRACT_CONFORMANCE_FILES
        )
        pit_nodes = required_from_dump(dump, pit_marker=True) if include_pit else []
        fast_report = verify_junit_report(
            evidence.fast_junit,
            label="test-fast",
            allow_skips=True,
            disallow_duplicate_cases=True,
        )
        ok = _run_remainder_suite(
            root,
            env,
            label="contract",
            required_nodes=contract_nodes,
            fast_report=fast_report,
            scratch=scratch,
        )
        if ok and include_pit:
            if pre_sig is not None and _worktree_signature(root) != pre_sig:
                ok = _run_full_required_fallback(
                    root, env, scratch=scratch, include_pit=True
                )
            else:
                ok = _run_remainder_suite(
                    root,
                    env,
                    label="pit",
                    required_nodes=pit_nodes,
                    fast_report=fast_report,
                    scratch=scratch,
                )
        if ok and pre_sig is not None and _worktree_signature(root) != pre_sig:
            ok = _run_full_required_fallback(
                root, env, scratch=scratch, include_pit=include_pit
            )
    except EvidenceError as err:
        print(
            f"verify: required-suite evidence failed: {err}",
            file=sys.stderr,
            flush=True,
        )
        return False
    return ok


def run_tests_phase(
    root: Path,
    env: Mapping[str, str],
    budget: LocalConcurrencyBudget,
    *,
    changed_paths: Sequence[str],
    include_pit: bool = False,
) -> bool:
    """Phase 2: upfront serial integration, budgeted pool, and exact nodeid dedup."""
    budget_env = {**env, **budget.thread_cap_env}
    with tempfile.TemporaryDirectory(prefix="ditto-full-check-") as td:
        scratch = Path(td)
        evidence = EvidencePaths(
            fast_junit=scratch / "fast-junit.xml",
            markers_json=scratch / "markers.json",
        )
        upfront, pool_steps = build_tests_phase_steps(
            root, budget, changed_paths, evidence=evidence
        )
        if upfront:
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
        pre_sig = _worktree_signature(root)
        pool_workers = 1 if budget.cpu_count <= _SMALL_CPU_CEILING else 2
        ok_pool, _, _ = run_phase_steps(
            root, pool_steps, budget_env, max_workers=pool_workers, fail_fast=True
        )
        if not ok_pool:
            return False
        post_sig = _worktree_signature(root)
        stable = pre_sig is not None and pre_sig == post_sig
        return _run_required_suites_with_dedup(
            root,
            budget_env,
            evidence=evidence,
            scratch=scratch,
            include_pit=include_pit,
            candidate_stable=stable,
            pre_sig=pre_sig,
        )


def _sigterm_to_interrupt(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for staged local verification phases."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--phase",
        choices=("static", "tests"),
        default="tests",
    )
    parser.add_argument("--base", default=None)
    parser.add_argument(
        "--include-pit",
        action="store_true",
        help="Include exact nodeid-deduped PIT verification in Phase 2.",
    )
    args = parser.parse_args(argv)
    prev_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, _sigterm_to_interrupt)
    try:
        root = pm.git_root(Path.cwd())
        env = rm.sanitized_environment(root)
        budget = compute_concurrency_budget(env=env)
        if args.phase == "static":
            return 0 if run_static_phase(root, env, budget) else 1
        changed = _resolve_changed_paths(root, args.base)
        return (
            0
            if run_tests_phase(
                root,
                env,
                budget,
                changed_paths=changed,
                include_pit=args.include_pit,
            )
            else 1
        )
    except KeyboardInterrupt:
        print("verify: interrupted.", file=sys.stderr, flush=True)
        return 130
    except RuntimeError as err:
        print(f"verify: error: {err}", file=sys.stderr, flush=True)
        return 1
    finally:
        signal.signal(signal.SIGTERM, prev_sigterm)


if __name__ == "__main__":
    raise SystemExit(main())
