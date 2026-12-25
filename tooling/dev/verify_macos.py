#!/usr/bin/env python3
"""Unified macOS native/loopback/WebKit verification runner (isolated temp root)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from tooling.dev import supervisor as sup
from tooling.quality.platform_manifest import (
    MACOS_PLATFORM_SUITE,
    MACOS_SINGLE_THREAD_ENV,
    PlatformManifestTarget,
)
from tooling.quality.required_suite_evidence import EvidenceError, verify_junit_report

RECEIPT_SCHEMA = "ditto.macos-platform-receipt.v1"
_REAL_USER_DIRS = (
    ".local/state/ditto",
    ".config/ditto",
    ".cache/ditto",
    ".local/share/ditto/data",
)

type CommandRunner = Callable[[Sequence[str], Path, Mapping[str, str]], int]


class MacOSVerificationError(RuntimeError):
    """Unified macOS platform verification failed or violated isolation."""


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


_PROTECTED_ENV_PATH_KEYS = (
    "DITTO_CONFIG_ROOT",
    "DITTO_STATE_ROOT",
    "DITTO_CACHE_ROOT",
    "DITTO_LOG_DIR",
    "DITTO_DATA_ROOT",
    "DATA_ROOT",
    "DITTO_CONFIG_DIR",
    "DITTO_STATE_DIR",
    "DITTO_CACHE_DIR",
    "DITTO_DATA_DIR",
    "DITTO_RUNTIME_DIR",
    "DITTO_BASE_DIR",
    "DITTO_WORKSTATION_SQLITE_PATH",
    "DITTO_TRADING_SQLITE_PATH",
    "SQLITE_PATH",
    "DUCKDB_PATH",
)


def assert_isolated_from_user_state(
    env: Mapping[str, str], *, home: Path | None = None
) -> None:
    """Fail closed if any Ditto runtime/DB path overlaps real workstation state."""
    homes: list[Path] = []
    if home is not None:
        homes.append(home.expanduser().resolve())
    else:
        homes.append(Path.home().resolve())
        env_home = env.get("HOME", "").strip()
        if env_home:
            resolved_env_home = Path(env_home).expanduser().resolve()
            if resolved_env_home not in homes:
                homes.append(resolved_env_home)
    protected = [h / rel for h in homes for rel in _REAL_USER_DIRS]
    for key in _PROTECTED_ENV_PATH_KEYS:
        raw = env.get(key, "").strip()
        if not raw:
            continue
        candidate = Path(raw).expanduser()
        for guard in protected:
            if _is_within(candidate, guard) or _is_within(guard, candidate):
                raise MacOSVerificationError(
                    f"{key}={raw!r} overlaps protected workstation path {guard}"
                )
    if env.get("DITTO_ALLOW_REAL_DATA") != "0":
        raise MacOSVerificationError(
            "verify-macos requires DITTO_ALLOW_REAL_DATA='0' isolation"
        )


def build_isolated_macos_env(
    temp_root: Path, source_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Build single-threaded, secret-scrubbed isolated env rooted in ``temp_root``."""
    src = os.environ if source_env is None else source_env
    env = sup.isolated_runtime_environment(temp_root, src)
    env.update(MACOS_SINGLE_THREAD_ENV)
    xdg_root = temp_root.resolve() / "xdg"
    for key, sub in (
        ("DITTO_CONFIG_DIR", "config"),
        ("DITTO_STATE_DIR", "state"),
        ("DITTO_CACHE_DIR", "cache"),
        ("DITTO_DATA_DIR", "data"),
        ("DITTO_RUNTIME_DIR", "runtime"),
    ):
        sub_dir = xdg_root / sub
        sub_dir.mkdir(parents=True, exist_ok=True)
        env[key] = str(sub_dir)
    sys_out = temp_root.resolve() / "system-e2e"
    sys_out.mkdir(parents=True, exist_ok=True)
    env["DITTO_SYSTEM_OUTPUT_ROOT"] = str(sys_out)
    assert_isolated_from_user_state(env)
    return env


def _command_for_entry(
    entry: PlatformManifestTarget,
    *,
    junit_dir: Path,
    python_executable: str,
) -> tuple[list[str], Path | None]:
    if entry.kind == "pytest":
        junit_path = junit_dir / f"junit-{entry.task_name}.xml"
        cmd = [
            python_executable,
            "-m",
            "pytest",
            *entry.targets,
            "-q",
            "-n",
            "0",
            "--no-cov",
            f"--junitxml={junit_path}",
        ]
        return cmd, junit_path
    if entry.kind == "python_module":
        return [python_executable, "-m", entry.targets[0]], None
    lane_flags = [flag for ln in entry.targets for flag in ("--lane", ln)]
    cmd = [
        python_executable,
        "-m",
        "tooling.dev.system_tests",
        "--project",
        "webkit",
        *lane_flags,
        "--workers",
        "1",
    ]
    return cmd, None


def _default_runner(cmd: Sequence[str], cwd: Path, env: Mapping[str, str]) -> int:
    proc = subprocess.run(list(cmd), cwd=cwd, env=dict(env), check=False)
    return proc.returncode


def _host_platform_metadata() -> dict[str, str]:
    mac_release = platform.mac_ver()[0]
    return {
        "sys_platform": sys.platform,
        "system": platform.system(),
        "os_release": platform.release(),
        "macos_version": mac_release or "non-macos",
        "machine": platform.machine(),
        "python_version": sys.version.split()[0],
    }


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", "utf-8")
    tmp.replace(path)


def _execute_suite_entries(
    suite: Sequence[PlatformManifestTarget],
    *,
    root: Path,
    junit_dir: Path,
    env: Mapping[str, str],
    python_executable: str,
    runner: CommandRunner,
    verify_junit: bool,
) -> tuple[list[dict[str, Any]], str | None]:
    results: list[dict[str, Any]] = []
    failure_msg: str | None = None
    for entry in suite:
        cmd, junit_path = _command_for_entry(
            entry, junit_dir=junit_dir, python_executable=python_executable
        )
        sys.stdout.write(f"verify-macos: start {entry.task_name}\n")
        sys.stdout.flush()
        t0 = time.monotonic()
        rc = runner(cmd, root, env)
        elapsed_ms = round((time.monotonic() - t0) * 1000)
        passed_cases: int | None = None
        step_err: str | None = None
        if rc != 0:
            step_err = f"{entry.task_name} exited with code {rc}"
        elif junit_path is not None and verify_junit:
            try:
                rep = verify_junit_report(junit_path, allow_skips=False)
                passed_cases = rep.passed
            except EvidenceError as err:
                step_err = f"{entry.task_name} JUnit proof failed: {err}"
        status = "passed" if step_err is None else "failed"
        rec: dict[str, Any] = {
            "name": entry.task_name,
            "kind": entry.kind,
            "targets": list(entry.targets),
            "status": status,
            "exit_code": rc,
            "duration_ms": elapsed_ms,
        }
        if passed_cases is not None:
            rec["passed_test_cases"] = passed_cases
        if step_err is not None:
            rec["error"] = step_err
        results.append(rec)
        if step_err is not None:
            sys.stderr.write(f"verify-macos: FAILED {entry.task_name}: {step_err}\n")
            failure_msg = step_err
            break
        sys.stdout.write(
            f"verify-macos: {entry.task_name} passed in {elapsed_ms / 1000:.1f}s\n"
        )
    return results, failure_msg


def run_verify_macos(
    workspace_root: Path,
    *,
    receipt_path: Path | None = None,
    require_darwin: bool = True,
    python_executable: str = sys.executable,
    runner: CommandRunner | None = None,
    source_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Execute all 4 authoritative macOS platform checks in an isolated temp root."""
    if require_darwin and sys.platform != "darwin":
        raise MacOSVerificationError(
            f"verify-macos requires macOS ('darwin'); got {sys.platform!r}"
        )
    root = workspace_root.resolve(strict=True)
    cohort = sup.development_cohort_environment(root)
    lock_bytes = (root / "uv.lock").read_bytes()
    lock_sha256 = hashlib.sha256(lock_bytes).hexdigest()
    host_meta = _host_platform_metadata()
    exec_fn = _default_runner if runner is None else runner
    verify_junit = runner is None

    t_all = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="ditto-verify-macos-") as tmp_str:
        tmp_root = Path(tmp_str)
        env = build_isolated_macos_env(tmp_root, source_env)
        junit_dir = tmp_root / "junit"
        junit_dir.mkdir(parents=True, exist_ok=True)
        steps, failure_msg = _execute_suite_entries(
            MACOS_PLATFORM_SUITE,
            root=root,
            junit_dir=junit_dir,
            env=env,
            python_executable=python_executable,
            runner=exec_fn,
            verify_junit=verify_junit,
        )
        isolated_state_root = env["DITTO_STATE_ROOT"]

    total_ms = round((time.monotonic() - t_all) * 1000)
    overall_ok = failure_msg is None and len(steps) == len(MACOS_PLATFORM_SUITE)
    receipt: dict[str, Any] = {
        "schema": RECEIPT_SCHEMA,
        "status": "passed" if overall_ok else "failed",
        "git_sha": cohort["DITTO_GIT_SHA"],
        "product_version": cohort["DITTO_PRODUCT_VERSION"],
        "api_contract_version": cohort["DITTO_API_CONTRACT_VERSION"],
        "api_contract_sha256": cohort["DITTO_API_CONTRACT_SHA256"],
        "uv_lock_sha256": lock_sha256,
        "platform": host_meta,
        "single_thread_env": dict(MACOS_SINGLE_THREAD_ENV),
        "isolated_state_root_ephemeral": isolated_state_root,
        "total_duration_ms": total_ms,
        "checks": steps,
    }
    if failure_msg is not None:
        receipt["error"] = failure_msg
    if receipt_path is not None:
        _atomic_write_json(receipt_path, receipt)
    if not overall_ok:
        raise MacOSVerificationError(
            failure_msg or "incomplete macOS platform suite execution"
        )
    return receipt


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for ``task verify-macos``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="Repository root directory.",
    )
    parser.add_argument(
        "--receipt",
        type=Path,
        default=None,
        help="Optional JSON receipt output path.",
    )
    parser.add_argument(
        "--allow-non-darwin",
        action="store_true",
        help="Allow execution on non-macOS hosts (testing/rehearsal only).",
    )
    args = parser.parse_args(argv)
    try:
        receipt = run_verify_macos(
            args.root,
            receipt_path=args.receipt,
            require_darwin=not args.allow_non_darwin,
        )
    except (MacOSVerificationError, OSError, RuntimeError) as err:
        sys.stderr.write(f"verify-macos failed: {err}\n")
        return 1
    plat = receipt["platform"]
    sys.stdout.write(
        f"verify-macos passed: os={plat['system']}-{plat['macos_version']} "
        f"arch={plat['machine']} sha={receipt['git_sha'][:12]} "
        f"version={receipt['product_version']} "
        f"checks={len(receipt['checks'])}/{len(MACOS_PLATFORM_SUITE)} "
        f"duration={receipt['total_duration_ms'] / 1000:.1f}s\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
