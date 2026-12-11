#!/usr/bin/env python3
"""
task test 命令包装脚本

简化测试命令，支持参数驱动：
- task test --              # 默认：非 snapshot/sandbox 测试（并行）
- task test -- --unit       # 只跑单元测试（并行）
- task test -- --integration # 只跑集成测试（串行）
- task test -- --fast       # 快速测试（跳过 slow/integration）
- task test -- --pit        # PIT 专项（并行非 serial + 串行 serial）
- task test -- --cov        # 带覆盖率报告
- task test -- --cov-xml    # 覆盖率 XML（CI 用）
- task test -- --snapshot   # 支持 inline-snapshot（串行）
- uv run --no-sync pytest -m sandbox_live  # 物理容器安全验收（显式运行）
"""

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

# scripts/ 不在 sys.path 上；引导仓库根后共享同一 fast 选择表达式。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tooling.quality.test_selection import FAST_LANE_EXPR

_UNIT_LANE_EXPR = (
    "unit and not snapshot and not serial and not sandbox_live and not capacity"
)
_DEFAULT_LANE_EXPR = "not snapshot and not sandbox_live and not serial and not capacity"
_PIT_PARALLEL_EXPR = "pit and not serial"
_PIT_SERIAL_EXPR = "pit and serial"
_PYTEST_NO_TESTS_COLLECTED = 5
_WRAPPER_FLAGS = frozenset(
    {
        "--snapshot",
        "--snapshot-fix",
        "--unit",
        "--integration",
        "--fast",
        "--pit",
        "--cov",
        "--cov-xml",
    }
)


def _has_short_flag(args: Sequence[str], flag: str) -> bool:
    """Return True when a short flag (e.g. ``-n`` or ``-m``) appears in ``args``."""
    return any(
        arg == flag or (arg.startswith(flag) and not arg.startswith("--"))
        for arg in args
    )


def _has_explicit_target_path(args: Sequence[str], *, root: Path | None = None) -> bool:
    """Return True when ``args`` already contains an on-disk test path or nodeid."""
    base = root or Path.cwd()
    for arg in args:
        if arg.startswith("-"):
            continue
        candidate = Path(arg.split("::", maxsplit=1)[0])
        if (candidate if candidate.is_absolute() else base / candidate).exists():
            return True
    return False


def _pit_has_explicit_override(args: Sequence[str]) -> bool:
    has_workers = _has_short_flag(args, "-n") or any(
        arg == "--numprocesses" or arg.startswith("--numprocesses=") for arg in args
    )
    has_marker = _has_short_flag(args, "-m")
    has_junit = any(
        arg == "--junitxml" or arg.startswith("--junitxml=") for arg in args
    )
    return has_workers or has_marker or has_junit


def build_pit_commands(
    forwarded: Sequence[str],
    *,
    parallel_targets: Sequence[str] | None = None,
    serial_targets: Sequence[str] | None = None,
) -> list[list[str]]:
    """Build two-phase (parallel + serial) PIT commands unless caller overrides."""
    extra = list(forwarded)
    has_workers = _has_short_flag(extra, "-n") or any(
        arg == "--numprocesses" or arg.startswith("--numprocesses=") for arg in extra
    )
    has_marker = _has_short_flag(extra, "-m")
    has_junit = any(
        arg == "--junitxml" or arg.startswith("--junitxml=") for arg in extra
    )
    quiet = [] if any(arg in {"-v", "--verbose"} for arg in extra) else ["-q"]

    if has_workers or has_marker or has_junit:
        cmd = ["pytest", "--import-mode=importlib"]
        if not has_marker:
            cmd.extend(["-m", "pit"])
        if not has_workers:
            cmd.extend(["-n", "0"])
        cmd.extend([*quiet, "--no-cov", *extra])
        return [cmd]

    commands: list[list[str]] = []
    if parallel_targets is None or len(parallel_targets) > 0:
        commands.append(
            [
                "pytest",
                "--import-mode=importlib",
                "-m",
                _PIT_PARALLEL_EXPR,
                "-n",
                "auto",
                *quiet,
                "--no-cov",
                *extra,
                *(parallel_targets or ()),
            ]
        )
    if serial_targets is None or len(serial_targets) > 0:
        commands.append(
            [
                "pytest",
                "--import-mode=importlib",
                "-m",
                _PIT_SERIAL_EXPR,
                "-n",
                "0",
                *quiet,
                "--no-cov",
                *extra,
                *(serial_targets or ()),
            ]
        )
    return commands


def _collect_pit_file_groups(
    forwarded: Sequence[str],
    environment: dict[str, str],
) -> tuple[int, list[str], list[str]]:
    """Collect PIT tests once via pytest_inventory and split into parallel/serial."""
    with tempfile.TemporaryDirectory(prefix="ditto-pit-inventory-") as tmp_dir:
        inventory_path = Path(tmp_dir) / "pit-inventory.json"
        cmd = [
            "pytest",
            "-o",
            "addopts=",
            "--import-mode=importlib",
            "-p",
            "tooling.quality.pytest_inventory",
            "--inventory-output",
            str(inventory_path),
            "--collect-only",
            "-q",
            "-m",
            "pit",
            *forwarded,
        ]
        rc = subprocess.run(cmd, env=environment, check=False).returncode
        if rc != 0:
            return rc, [], []
        if not inventory_path.is_file():
            return _PYTEST_NO_TESTS_COLLECTED, [], []
        raw: list[list[object]] = json.loads(inventory_path.read_text(encoding="utf-8"))
        parallel_files = sorted(
            {
                str(nodeid).split("::", maxsplit=1)[0]
                for nodeid, is_serial in raw
                if not is_serial
            }
        )
        serial_files = sorted(
            {
                str(nodeid).split("::", maxsplit=1)[0]
                for nodeid, is_serial in raw
                if is_serial
            }
        )
        return 0, parallel_files, serial_files


def run_pit_commands(
    commands: Sequence[Sequence[str]],
    environment: dict[str, str],
    runner: Callable[[list[str], dict[str, str]], int] | None = None,
) -> int:
    """Run PIT commands; fail closed if both parallel and serial select 0 tests."""
    execute = runner or (
        lambda cmd, env: subprocess.run(cmd, env=env, check=False).returncode
    )
    if not commands:
        return _PYTEST_NO_TESTS_COLLECTED
    if len(commands) == 1:
        single = list(commands[0])
        single_env = (
            {
                "POLARS_MAX_THREADS": "1",
                "OMP_NUM_THREADS": "1",
                **environment,
            }
            if "-n" in single and "auto" in single
            else environment
        )
        print(f"Running: {' '.join(single)}", file=sys.stderr)
        return execute(single, single_env)

    parallel_cmd, serial_cmd = list(commands[0]), list(commands[1])
    parallel_env = {
        "POLARS_MAX_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        **environment,
    }
    print(f"Running (parallel PIT): {' '.join(parallel_cmd)}", file=sys.stderr)
    rc_parallel = execute(parallel_cmd, parallel_env)
    if rc_parallel not in {0, _PYTEST_NO_TESTS_COLLECTED}:
        return rc_parallel

    print(f"Running (serial PIT): {' '.join(serial_cmd)}", file=sys.stderr)
    rc_serial = execute(serial_cmd, environment)
    if rc_serial == 0:
        return 0
    if rc_serial == _PYTEST_NO_TESTS_COLLECTED:
        return 0 if rc_parallel == 0 else _PYTEST_NO_TESTS_COLLECTED
    return rc_serial


def _coverage_args(*, has_cov: bool, has_cov_xml: bool) -> list[str]:
    if has_cov_xml:
        return [
            "--cov",
            "--cov-report=xml",
            "--cov-report=json:coverage.json",
            "--cov-report=term-missing",
        ]
    if has_cov:
        return ["--cov", "--cov-report=html", "--cov-report=term-missing"]
    return []


def _lane_args(*, has_integration: bool, has_fast: bool, has_unit: bool) -> list[str]:
    if has_integration:
        return ["-m", "integration and not snapshot", "-n", "0"]
    if has_fast:
        # 快速测试：按资源/旅程成本选择，10s/用例硬顶超时兜住异常用例（#330 B1）
        return ["-m", FAST_LANE_EXPR, "--timeout=10", "--no-cov", "-q"]
    if has_unit:
        return ["-m", _UNIT_LANE_EXPR, "-n", "auto"]
    return ["-m", _DEFAULT_LANE_EXPR, "-n", "auto"]


def build_pytest_command() -> list[str]:
    """根据参数构建 pytest 命令"""
    args = sys.argv[1:]
    flags = set(args)
    forwarded = [arg for arg in args if arg not in _WRAPPER_FLAGS]
    has_fast = "--fast" in flags
    wants_quiet = any(arg in {"-q", "--quiet"} for arg in forwarded)

    cmd = ["pytest", "--import-mode=importlib"]
    if not has_fast and not wants_quiet:
        cmd.insert(1, "-v")

    if "--snapshot" in flags or "--snapshot-fix" in flags:
        cmd.append(
            "--inline-snapshot=fix"
            if "--snapshot-fix" in flags
            else "--inline-snapshot=report"
        )
        cmd.extend(["-n", "0", "-m", "snapshot", "--strict-markers"])
        cmd.extend(forwarded)
        return cmd

    cmd.extend(
        _coverage_args(has_cov="--cov" in flags, has_cov_xml="--cov-xml" in flags)
    )
    cmd.extend(
        _lane_args(
            has_integration="--integration" in flags,
            has_fast=has_fast,
            has_unit="--unit" in flags,
        )
    )
    cmd.extend(forwarded)
    return cmd


def main() -> int:
    """主函数"""
    # Apply before collection; xdist workers and test subprocesses inherit it.
    environment = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    args = sys.argv[1:]
    if "--pit" in args:
        forwarded = [arg for arg in args if arg not in _WRAPPER_FLAGS]
        if _pit_has_explicit_override(forwarded) or _has_explicit_target_path(
            forwarded
        ):
            return run_pit_commands(build_pit_commands(forwarded), environment)
        rc, parallel_files, serial_files = _collect_pit_file_groups(
            forwarded, environment
        )
        if rc != 0:
            return rc
        return run_pit_commands(
            build_pit_commands(
                forwarded,
                parallel_targets=parallel_files,
                serial_targets=serial_files,
            ),
            environment,
        )

    cmd = build_pytest_command()
    print(f"Running: {' '.join(cmd)}", file=sys.stderr)
    return subprocess.run(cmd, env=environment, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
