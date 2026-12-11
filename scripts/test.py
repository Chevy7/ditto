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
from dataclasses import dataclass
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
_SHORT_VALUE_FLAGS = frozenset({"k", "m", "n", "c", "o", "p", "r", "W"})
_LONG_VALUE_FLAGS = frozenset(
    {
        "--numprocesses",
        "--junitxml",
        "--junit-xml",
        "--rootdir",
        "--basetemp",
        "--confcutdir",
        "--maxfail",
        "--tb",
        "--timeout",
        "--durations",
        "--durations-min",
        "--log-level",
        "--log-cli-level",
        "--cov",
        "--cov-report",
        "--dist",
        "--tx",
        "--import-mode",
        "--lfnf",
    }
)
_INFO_ONLY_FLAGS = frozenset(
    {
        "-h",
        "--help",
        "-V",
        "--version",
        "--markers",
        "--fixtures",
        "--fixtures-per-test",
    }
)
_COLLECT_ONLY_FLAGS = frozenset(
    {
        "--collect-only",
        "--co",
        "--setup-plan",
        "--setup-only",
    }
)
_LAST_FAILED_FLAGS = frozenset({"--lf", "--last-failed", "--ff", "--failed-first"})


@dataclass
class _PitArgState:
    has_workers: bool = False
    has_marker: bool = False
    has_junit: bool = False
    has_info_only: bool = False
    has_collect_only: bool = False
    has_last_failed: bool = False
    has_cov: bool = False
    has_verbosity: bool = False
    has_explicit_target: bool = False
    has_pyargs_or_argfile: bool = False
    parallel_workers: bool = False

    @property
    def needs_single_phase(self) -> bool:
        return (
            self.has_workers
            or self.has_marker
            or self.has_junit
            or self.has_info_only
            or self.has_collect_only
            or self.has_last_failed
            or self.has_cov
        )


def _worker_value_is_parallel(value: str) -> bool:
    return value not in {"", "0"}


def _path_exists(arg: str, base: Path) -> bool:
    candidate = Path(arg.split("::", maxsplit=1)[0])
    return (candidate if candidate.is_absolute() else base / candidate).exists()


def _apply_short_cluster(
    state: _PitArgState,
    arg: str,
    next_arg: str | None,
) -> bool:
    """Apply a single-dash option cluster to ``state``; return True if next consumed."""
    chars = arg[1:]
    for idx, ch in enumerate(chars):
        rest = chars[idx + 1 :]
        if ch == "n":
            state.has_workers = True
            value = rest if rest else (next_arg or "")
            state.parallel_workers = _worker_value_is_parallel(value)
            return not rest
        if ch == "m":
            state.has_marker = True
            return not rest
        if ch in _SHORT_VALUE_FLAGS:
            return not rest
        if ch in {"h", "V"}:
            state.has_info_only = True
        elif ch in {"v", "q"}:
            state.has_verbosity = True
    return False


def _apply_long_option(
    state: _PitArgState,
    arg: str,
    next_arg: str | None,
) -> bool:
    """Apply a ``--...`` option to ``state``; return True if ``next_arg`` consumed."""
    consumed = False
    if arg == "--pyargs":
        state.has_pyargs_or_argfile = True
    elif arg in _INFO_ONLY_FLAGS:
        state.has_info_only = True
    elif arg in _COLLECT_ONLY_FLAGS:
        state.has_collect_only = True
    elif arg in _LAST_FAILED_FLAGS:
        state.has_last_failed = True
    elif arg in {"--verbose", "--quiet"}:
        state.has_verbosity = True
    else:
        name, sep, value = arg.partition("=")
        consumed = not sep and next_arg is not None
        if name == "--numprocesses":
            state.has_workers = True
            state.parallel_workers = _worker_value_is_parallel(
                value if sep else (next_arg or "")
            )
        elif name in {"--junitxml", "--junit-xml"}:
            state.has_junit = True
        elif name == "--cov":
            state.has_cov = True
        else:
            consumed = consumed and name in _LONG_VALUE_FLAGS
    return consumed


def _analyze_pit_args(args: Sequence[str], *, root: Path | None = None) -> _PitArgState:
    base = root or Path.cwd()
    state = _PitArgState()
    after_double_dash = False
    index = 0
    while index < len(args):
        arg = args[index]
        next_arg = args[index + 1] if index + 1 < len(args) else None
        index += 1

        if after_double_dash:
            state.has_explicit_target = state.has_explicit_target or _path_exists(
                arg, base
            )
        elif arg == "--":
            after_double_dash = True
        elif arg.startswith("@"):
            state.has_pyargs_or_argfile = True
        elif arg.startswith("--"):
            if _apply_long_option(state, arg, next_arg):
                index += 1
        elif arg.startswith("-") and len(arg) > 1:
            if _apply_short_cluster(state, arg, next_arg) and next_arg is not None:
                index += 1
        else:
            state.has_explicit_target = state.has_explicit_target or _path_exists(
                arg, base
            )
    return state


def build_pit_commands(
    forwarded: Sequence[str],
    *,
    parallel_targets: Sequence[str] | None = None,
    serial_targets: Sequence[str] | None = None,
) -> list[list[str]]:
    """Build two-phase (parallel + serial) PIT commands unless caller overrides."""
    extra = list(forwarded)
    info = _analyze_pit_args(extra)
    quiet = [] if info.has_verbosity else ["-q"]
    no_cov = [] if info.has_cov else ["--no-cov"]

    if info.needs_single_phase:
        cmd = ["pytest", "--import-mode=importlib"]
        if not info.has_info_only:
            if not info.has_marker:
                cmd.extend(["-m", "pit"])
            if not info.has_workers:
                cmd.extend(["-n", "0"])
            cmd.extend([*quiet, *no_cov])
        cmd.extend(extra)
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
        completed = subprocess.run(
            cmd, env=environment, capture_output=True, text=True, check=False
        )
        if completed.returncode != 0:
            if completed.stdout:
                sys.stdout.write(completed.stdout)
            if completed.stderr:
                sys.stderr.write(completed.stderr)
            return completed.returncode, [], []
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


def _parallel_env(environment: dict[str, str]) -> dict[str, str]:
    return {
        "POLARS_MAX_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        **environment,
    }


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
        single_info = _analyze_pit_args(single[1:])
        single_env = (
            _parallel_env(environment) if single_info.parallel_workers else environment
        )
        print(f"Running: {' '.join(single)}", file=sys.stderr)
        return execute(single, single_env)

    parallel_cmd, serial_cmd = list(commands[0]), list(commands[1])
    print(f"Running (parallel PIT): {' '.join(parallel_cmd)}", file=sys.stderr)
    rc_parallel = execute(parallel_cmd, _parallel_env(environment))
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
        conflicting = sorted(
            {arg for arg in args if arg in _WRAPPER_FLAGS and arg != "--pit"}
        )
        if conflicting:
            print(
                "error: --pit cannot be combined with wrapper flags: "
                + f"{', '.join(conflicting)}",
                file=sys.stderr,
            )
            return 2
        forwarded = [arg for arg in args if arg != "--pit"]
        analysis = _analyze_pit_args(forwarded)
        if (
            analysis.needs_single_phase
            or analysis.has_explicit_target
            or analysis.has_pyargs_or_argfile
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
