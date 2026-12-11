#!/usr/bin/env python3
"""
task test 命令包装脚本

简化测试命令，支持参数驱动：
- task test --              # 默认：非 snapshot/sandbox 测试（并行）
- task test -- --unit       # 只跑单元测试（并行）
- task test -- --integration # 只跑集成测试（串行）
- task test -- --fast       # 快速测试（跳过 slow/integration）
- task test -- --cov        # 带覆盖率报告
- task test -- --cov-xml    # 覆盖率 XML（CI 用）
- task test -- --snapshot   # 支持 inline-snapshot（串行）
- uv run --no-sync pytest -m sandbox_live  # 物理容器安全验收（显式运行）
"""

import os
import subprocess
import sys
from pathlib import Path

# scripts/ 不在 sys.path 上；引导仓库根后共享同一 fast 选择表达式。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tooling.quality.test_selection import FAST_LANE_EXPR

_UNIT_LANE_EXPR = (
    "unit and not snapshot and not serial and not sandbox_live and not capacity"
)
_DEFAULT_LANE_EXPR = "not snapshot and not sandbox_live and not serial and not capacity"
_WRAPPER_FLAGS = frozenset(
    {
        "--snapshot",
        "--snapshot-fix",
        "--unit",
        "--integration",
        "--fast",
        "--cov",
        "--cov-xml",
    }
)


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
    cmd = build_pytest_command()
    print(f"Running: {' '.join(cmd)}", file=sys.stderr)
    # Apply before collection; xdist workers and test subprocesses inherit it.
    environment = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    return subprocess.run(cmd, env=environment, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
