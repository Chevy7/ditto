#!/usr/bin/env python3
"""
task type 命令包装脚本（Astral ty Rust 类型检查）

支持参数驱动：
- task type --              # 默认：生产源码类型检查（--error-on-warning）
- task type -- --tests      # 测试代码类型检查（ty.tests.toml + --error-on-warning）
- task type -- --all        # 源码 + 测试并发检查
- task type -- --clean      # 兼容保留参数（ty 无磁盘缓存，直接全量执行）
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
import tempfile
from typing import IO

_TY_PYTHON = ".venv"
_TY_TESTS_CONFIG = "ty.tests.toml"


def _src_command(extra_args: list[str]) -> list[str]:
    return [
        "ty",
        "check",
        "--error-on-warning",
        "--python",
        _TY_PYTHON,
        *extra_args,
    ]


def _tests_command(extra_args: list[str]) -> list[str]:
    return [
        "ty",
        "check",
        "--config-file",
        _TY_TESTS_CONFIG,
        "--error-on-warning",
        "--python",
        _TY_PYTHON,
        *extra_args,
    ]


def _reap_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _run_parallel(
    commands: list[tuple[str, list[str]]],
) -> int:
    """Run ty commands concurrently without pipe stalls or child leaks."""
    running: list[tuple[str, subprocess.Popen[str], IO[str]]] = []
    with contextlib.ExitStack() as stack:
        try:
            for label, cmd in commands:
                print(f"Running ({label}): {' '.join(cmd)}", file=sys.stderr)
                transcript = stack.enter_context(
                    tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
                )
                process = subprocess.Popen(
                    cmd,
                    stdout=transcript,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                running.append((label, process, transcript))

            exit_code = 0
            for label, process, transcript in running:
                code = process.wait()
                transcript.seek(0)
                output = transcript.read()
                if output:
                    print(f"=== {label} ===", file=sys.stderr)
                    print(output, end="")
                if code != 0:
                    exit_code = exit_code or code
            return exit_code
        finally:
            for _label, process, _transcript in running:
                _reap_process(process)


def main(argv: list[str] | None = None) -> int:
    """主函数。"""
    args = list(sys.argv[1:] if argv is None else argv)

    # ty 无持久化磁盘缓存；保留 --clean 以兼容历史 CLI 调用。
    args = [a for a in args if a != "--clean"]

    has_tests = "--tests" in args
    has_all = "--all" in args
    extra_args = [a for a in args if a not in {"--tests", "--all"}]

    if has_all:
        commands = [
            ("src", _src_command(extra_args)),
            ("tests", _tests_command(extra_args)),
        ]
        return _run_parallel(commands)
    if has_tests:
        cmd = _tests_command(extra_args)
        print(f"Running: {' '.join(cmd)}", file=sys.stderr)
        return subprocess.run(cmd, check=False).returncode

    cmd = _src_command(extra_args)
    print(f"Running: {' '.join(cmd)}", file=sys.stderr)
    return subprocess.run(cmd, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
