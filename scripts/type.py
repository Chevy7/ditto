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

import shutil
import subprocess
import sys
from pathlib import Path


def clear_pyright_cache() -> None:
    """清除 basedpyright/pyright 缓存以确保类型检查准确。"""
    for name in (".pyright_cache", ".basedpyright"):
        cache_dir = Path.cwd() / name
        if cache_dir.exists():
            shutil.rmtree(cache_dir, ignore_errors=True)


def _run_parallel(
    commands: list[tuple[str, list[str]]],
) -> int:
    """Run basedpyright commands concurrently and flush outputs deterministically."""
    processes: list[tuple[str, list[str], subprocess.Popen[str]]] = []
    for label, cmd in commands:
        print(f"Running ({label}): {' '.join(cmd)}", file=sys.stderr)
        processes.append(
            (
                label,
                cmd,
                subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                ),
            )
        )
    exit_code = 0
    for label, _cmd, process in processes:
        output, _ = process.communicate()
        if output:
            print(f"=== {label} ===", file=sys.stderr)
            print(output, end="")
        if process.returncode != 0:
            exit_code = exit_code or process.returncode
    return exit_code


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
        return _run_parallel(
            [
                ("src", ["basedpyright", "--warnings", *extra_args]),
                (
                    "tests",
                    ["basedpyright", "--project", "pyright.tests.json", *extra_args],
                ),
            ]
        )
    if has_tests:
        cmd = ["basedpyright", "--project", "pyright.tests.json", *extra_args]
        print(f"Running: {' '.join(cmd)}", file=sys.stderr)
        return subprocess.run(cmd, check=False).returncode

    cmd = ["basedpyright", "--warnings", *extra_args]
    print(f"Running: {' '.join(cmd)}", file=sys.stderr)
    return subprocess.run(cmd, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
