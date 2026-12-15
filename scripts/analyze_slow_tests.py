#!/usr/bin/env python
"""分析慢速测试并报告超过阈值的测试（本地诊断脚本）。

一次全量运行（排除 slow/capacity/sandbox_live/serial/snapshot 标记，
null keyring 隔离个人凭证）解析 junit 证据；JUnit 解析复用
tooling.quality.test_shards.parse_junit。unit/integration 预算优先按标记判定，
未打标时按测试文件的路径层级兜底。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tooling.quality.test_shards import parse_junit

UNIT_THRESHOLD, INTEGRATION_THRESHOLD = 0.5, 5.0
_COLLECT_TIMEOUT = 120
_COLLECT_FLAGS = (
    "-m",
    "pytest",
    "--collect-only",
    "-q",
    "--import-mode=importlib",
    "-o",
    "addopts=",
    "-p",
    "no:cacheprovider",
)
_EXCLUSION = (
    "not slow and not capacity and not sandbox_live and not serial and not snapshot"
)


def threshold_for(path: str) -> float:
    is_slow = "/tests/integration/" in path or "/tests/e2e/" in path
    return INTEGRATION_THRESHOLD if is_slow else UNIT_THRESHOLD


def function_of(case: str) -> str:
    return case.split("[", 1)[0]


def layer_budget(file: str, case: str, unit_fns: set[str], int_fns: set[str]) -> float:
    fn = function_of(case)
    if fn in unit_fns:
        return UNIT_THRESHOLD
    return INTEGRATION_THRESHOLD if fn in int_fns else threshold_for(file)


def normalize_case(raw: str) -> tuple[str, str] | None:
    head, _, param = raw.partition("[")
    fp, *rest = head.split("::")
    if not (fp.endswith(".py") and rest):
        return None
    return fp, ".".join(rest) + (f"[{param}" if param else "")


def collect_ids(
    changed_files: Sequence[str] | None,
    marker_expr: str | None = None,
    *,
    cwd: Path | None = None,
    tolerate_collection_errors: bool = False,
    extra_env: Mapping[str, str] | None = None,
) -> set[str]:
    cmd = [sys.executable, *_COLLECT_FLAGS]
    if marker_expr is not None:
        cmd += ["-m", marker_expr]
    if tolerate_collection_errors:
        cmd.append("--continue-on-collection-errors")
    if changed_files:
        cmd += list(changed_files)
    env = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        **(extra_env or {}),
    }
    try:
        res = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=_COLLECT_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SystemExit(f"collect-only timed out after {_COLLECT_TIMEOUT}s") from exc
    ok_codes = (0, 1, 2, 5) if tolerate_collection_errors else (0, 5)
    if res.returncode not in ok_codes:
        raise SystemExit(f"collect-only failed ({res.returncode}):\n{res.stderr}")
    return {
        ln
        for raw in res.stdout.splitlines()
        if (ln := raw.strip())
        and not ln.startswith(("=", "!", " "))
        and normalize_case(ln)
    }


def all_marked_functions(
    raw_all: set[str], raw_marked: set[str]
) -> set[tuple[str, str]]:
    tot = Counter(
        (n[0], function_of(n[1])) for r in raw_all if (n := normalize_case(r))
    )
    mk = Counter(
        (n[0], function_of(n[1])) for r in raw_marked if (n := normalize_case(r))
    )
    return {k for k, cnt in tot.items() if mk[k] == cnt}


def _run_suite(junit: Path) -> int:
    """Run the whole suite once with marker exclusion into a junit report."""
    env = dict(os.environ, PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=no",
            "--import-mode=importlib",
            "-o",
            "addopts=",
            "-n",
            "auto",
            "--dist",
            "loadfile",
            "-p",
            "no:cacheprovider",
            "-m",
            _EXCLUSION,
            f"--junitxml={junit}",
        ],
        check=False,
        env=env,
    ).returncode


def _collect_over_budget(
    durations: dict[str, dict[str, float]],
    unit_by_file: dict[str, set[str]],
    integration_by_file: dict[str, set[str]],
) -> tuple[list[tuple[float, str]], list[tuple[float, str]]]:
    """Split measured cases into over-budget unit and integration lists."""
    slow_unit: list[tuple[float, str]] = []
    slow_integration: list[tuple[float, str]] = []
    for file, by_case in sorted(durations.items()):
        for case, seconds in by_case.items():
            limit = layer_budget(
                file,
                case,
                unit_by_file.get(file, set()),
                integration_by_file.get(file, set()),
            )
            if seconds <= limit:
                continue
            entry = (seconds, f"{file}::{case}")
            target = slow_unit if limit == UNIT_THRESHOLD else slow_integration
            target.append(entry)
    return slow_unit, slow_integration


def analyze_slow_tests() -> int:
    """Run the suite and report tests above their budget; 0 when compliant."""
    with tempfile.TemporaryDirectory() as td:
        junit = Path(td) / "junit.xml"
        exit_code = _run_suite(junit)
        if exit_code not in (0, 1) or not junit.is_file():
            # 0/1 = 完整跑完（含失败）；其他退出码或缺失报告 = 证据不完整，fail closed
            print(
                f"[analyze-slow-tests] FAIL: 套件未完整运行 (pytest exit {exit_code})"
            )
            return 2
        durations = parse_junit([junit], Path.cwd())

    print("[*] 收集标记身份...")
    raw_all = collect_ids(None)
    unit_by_file: dict[str, set[str]] = {}
    integration_by_file: dict[str, set[str]] = {}
    for file, name in all_marked_functions(raw_all, collect_ids(None, "unit")):
        unit_by_file.setdefault(file, set()).add(name)
    for file, name in all_marked_functions(raw_all, collect_ids(None, "integration")):
        integration_by_file.setdefault(file, set()).add(name)

    slow_unit, slow_integration = _collect_over_budget(
        durations, unit_by_file, integration_by_file
    )

    print("\n" + "=" * 60)
    print("慢速测试报告(已排除 slow/capacity/sandbox_live/serial/snapshot 标记)")
    print("=" * 60)

    def _report(items: list[tuple[float, str]], label: str, limit: float) -> None:
        if items:
            print(f"\n[!] {label}超过 {limit}s 阈值 ({len(items)} 个):")
            for seconds, node in sorted(items, reverse=True):
                print(f"  {seconds:.2f}s - {node}")
        else:
            print(f"\n[OK] 所有{label}符合性能要求 (<{limit}s)")

    _report(slow_unit, "单元测试", UNIT_THRESHOLD)
    _report(slow_integration, "集成测试", INTEGRATION_THRESHOLD)

    if slow_unit or slow_integration:
        print("\n[建议] 修复建议:")
        print("  - 检查是否有未 mock 的外部依赖")
        print("  - 检查是否有真实的 time.sleep()")
        print("  - 检查是否有重复的 fixture 初始化")
        print("  - 确属慢的测试打 @pytest.mark.slow / capacity 进慢车道")
        return 1
    print("\n[SUCCESS] 所有测试性能良好!")
    return 0


def main() -> int:
    return analyze_slow_tests()


if __name__ == "__main__":
    raise SystemExit(main())
