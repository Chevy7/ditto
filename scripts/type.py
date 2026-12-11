#!/usr/bin/env python3
"""
task type 命令包装脚本

简化类型检查命令，支持参数驱动：
- task type --              # 默认：源码增量类型检查（strict + warnings）
- task type -- --clean      # 源码全量检查（清除缓存后 strict + warnings）
- task type -- --tests      # 测试代码类型检查（basic 模式）
- task type -- --all        # 源码 + 测试全部检查
- task type -- --all --clean # 全量清除缓存后检查所有
"""

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import IO

_MACOS_GHA_NODE_MAX_OLD_SPACE_MB = 5120


def clear_pyright_cache() -> None:
    """清除 basedpyright/pyright 缓存以确保类型检查准确。"""
    for name in (".pyright_cache", ".basedpyright"):
        cache_dir = Path.cwd() / name
        if cache_dir.exists():
            shutil.rmtree(cache_dir, ignore_errors=True)


def _reap_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _is_macos_gha() -> bool:
    """Return True on memory-constrained GitHub Actions macOS runners (7 GB RAM)."""
    return sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS") == "true"


def _child_env() -> dict[str, str] | None:
    """Ensure solo basedpyright on macOS GHA does not hit V8's ~3.5 GB default cap."""
    if not _is_macos_gha():
        return None
    env = dict(os.environ)
    existing = env.get("NODE_OPTIONS", "")
    if "--max-old-space-size" not in existing:
        flag = f"--max-old-space-size={_MACOS_GHA_NODE_MAX_OLD_SPACE_MB}"
        env["NODE_OPTIONS"] = f"{existing} {flag}".strip()
    return env


def _run_sequential(
    commands: list[tuple[str, list[str]]],
    *,
    env: dict[str, str] | None = None,
) -> int:
    """Run basedpyright commands sequentially to avoid overlapping V8 heaps."""
    exit_code = 0
    for label, cmd in commands:
        print(f"Running ({label}): {' '.join(cmd)}", file=sys.stderr)
        completed = subprocess.run(cmd, check=False, env=env)
        if completed.returncode != 0:
            exit_code = exit_code or completed.returncode
    return exit_code


def _run_parallel(
    commands: list[tuple[str, list[str]]],
) -> int:
    """Run basedpyright commands concurrently without pipe stalls or child leaks."""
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
    """主函数"""
    args = list(sys.argv[1:] if argv is None else argv)

    # 仅在 --clean 时清除缓存，启用增量检查加速日常开发
    if "--clean" in args:
        clear_pyright_cache()
        args = [a for a in args if a != "--clean"]

    has_tests = "--tests" in args
    has_all = "--all" in args
    extra_args = [a for a in args if a not in {"--tests", "--all"}]

    if has_all:
        commands = [
            ("src", ["basedpyright", "--warnings", *extra_args]),
            (
                "tests",
                ["basedpyright", "--project", "pyright.tests.json", *extra_args],
            ),
        ]
        if _is_macos_gha():
            return _run_sequential(commands, env=_child_env())
        return _run_parallel(commands)
    if has_tests:
        cmd = ["basedpyright", "--project", "pyright.tests.json", *extra_args]
        print(f"Running: {' '.join(cmd)}", file=sys.stderr)
        return subprocess.run(cmd, check=False, env=_child_env()).returncode

    cmd = ["basedpyright", "--warnings", *extra_args]
    print(f"Running: {' '.join(cmd)}", file=sys.stderr)
    return subprocess.run(cmd, check=False, env=_child_env()).returncode


if __name__ == "__main__":
    raise SystemExit(main())
