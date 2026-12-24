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

import ast
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

# scripts/ 不在 sys.path 上；引导仓库根后共享同一 fast 选择表达式。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tooling.quality.pytest_layering import layer_markers_for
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
        "--maxprocesses",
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
    has_maxprocesses: bool = False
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
        elif name == "--maxprocesses":
            state.has_maxprocesses = True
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
    maxprocesses = [] if info.has_maxprocesses else ["--maxprocesses=4"]
    if parallel_targets is None or len(parallel_targets) > 0:
        commands.append(
            [
                "pytest",
                "--import-mode=importlib",
                "-m",
                _PIT_PARALLEL_EXPR,
                "-n",
                "auto",
                *maxprocesses,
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


_PIT_TOKEN_RE = re.compile(r"\bpit\b")
_PIT_MARK_RE = re.compile(r"\bmark\.pit\b")
_PYTESTMARK_RE = re.compile(r"\bpytestmark\b")
_SERIAL_TOKEN_RE = re.compile(r"\bserial\b")
_SERIAL_MARK_RE = re.compile(r"\bmark\.serial\b")
_SNAPSHOT_TOKEN_RE = re.compile(r"\bsnapshot\b")
_SNAPSHOT_MARK_RE = re.compile(r"\bmark\.snapshot\b")


def _is_non_target_marker_expr(node: ast.AST, target: str) -> bool:
    """Return True iff AST node is provably composed solely of non-target marks."""
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_non_target_marker_expr(elt, target) for elt in node.elts)
    if isinstance(node, ast.Call):
        return _is_non_target_marker_expr(node.func, target)
    if isinstance(node, ast.Attribute):
        if node.attr == target:
            return False
        if isinstance(node.value, ast.Attribute) and node.value.attr == "mark":
            return True
        if isinstance(node.value, ast.Name) and node.value.id == "mark":
            return True
    return False


def _node_may_add_target_pytestmark(node: ast.AST, target: str) -> bool:
    """Return True if an AST node mutates or dynamically assigns ``pytestmark``."""
    if isinstance(node, ast.Assign):
        return any(
            isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets
        ) and not _is_non_target_marker_expr(node.value, target)
    if isinstance(node, ast.AnnAssign):
        return (
            isinstance(node.target, ast.Name)
            and node.target.id == "pytestmark"
            and (
                node.value is None or not _is_non_target_marker_expr(node.value, target)
            )
        )
    if isinstance(node, ast.AugAssign):
        return isinstance(node.target, ast.Name) and node.target.id == "pytestmark"
    if isinstance(node, ast.Attribute):
        return isinstance(node.value, ast.Name) and node.value.id == "pytestmark"
    return False


def _has_dynamic_or_target_pytestmark(source: str, target: str) -> bool:
    """Fail-closed check whether any ``pytestmark`` statement could add ``target``."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return True
    return any(_node_may_add_target_pytestmark(node, target) for node in ast.walk(tree))


def _ast_may_apply_mark(source: str, target: str) -> bool:
    """Fail-closed AST scan for dynamic or aliased ``pytest.mark.<target>`` usage."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return True
    docstring_ids = {
        id(body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        )
        and (body := node.body)
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    }
    has_mark = "mark" in source
    for node in ast.walk(tree):
        is_attr = isinstance(node, ast.Attribute) and node.attr == target
        is_hook = (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "pytest_collection_modifyitems"
        )
        is_call = isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Name) and node.func.id == "getattr")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "add_marker")
        )
        is_str = (
            has_mark
            and isinstance(node, ast.Constant)
            and node.value == target
            and id(node) not in docstring_ids
        )
        if is_attr or is_hook or is_call or is_str:
            return True
    return False


def _file_may_have_mark(
    path: Path,
    *,
    target: str,
    mark_re: re.Pattern[str],
    token_re: re.Pattern[str],
) -> bool:
    """Fail-closed AST check whether ``path`` can apply ``pytest.mark.<target>``."""
    try:
        source = path.read_text(encoding="utf-8")
    except OSError:
        return True
    if mark_re.search(source) is not None:
        return True
    if path.name == "conftest.py" and "pytest_collection_modifyitems" in source:
        return True
    if _PYTESTMARK_RE.search(source) is not None and _has_dynamic_or_target_pytestmark(
        source, target
    ):
        return True
    if token_re.search(source) is not None:
        return _ast_may_apply_mark(source, target)
    return False


def _file_may_have_pit_mark(path: Path) -> bool:
    """Fail-closed check whether a test file can contain any ``pit``-marked item."""
    return _file_may_have_mark(
        path, target="pit", mark_re=_PIT_MARK_RE, token_re=_PIT_TOKEN_RE
    )


def _file_may_have_serial_mark(path: Path) -> bool:
    """Fail-closed check whether a file can apply ``serial`` (ignores comments)."""
    return _file_may_have_mark(
        path, target="serial", mark_re=_SERIAL_MARK_RE, token_re=_SERIAL_TOKEN_RE
    )


def _file_may_have_snapshot_mark(path: Path) -> bool:
    """Fail-closed check whether a file can apply ``snapshot``."""
    return _file_may_have_mark(
        path, target="snapshot", mark_re=_SNAPSHOT_MARK_RE, token_re=_SNAPSHOT_TOKEN_RE
    )


def _load_pit_test_roots(repo_root: Path) -> list[Path] | None:
    """Resolve pytest testpath directories from ``pyproject.toml`` (fail-closed)."""
    pyproject_path = repo_root / "pyproject.toml"
    if not pyproject_path.is_file():
        return None
    try:
        config = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    raw_testpaths = (
        config.get("tool", {}).get("pytest", {}).get("ini_options", {}).get("testpaths")
    )
    if not isinstance(raw_testpaths, list) or not raw_testpaths:
        return None
    if not all(isinstance(pattern, str) for pattern in raw_testpaths):
        return None
    test_roots = [
        p
        for pattern in raw_testpaths
        for p in sorted(repo_root.glob(pattern))
        if p.is_dir()
    ]
    return test_roots or None


def _discover_pit_file_groups(
    repo_root: Path,
) -> tuple[list[str], list[str]] | None:
    """Split candidate PIT test files into (parallel, serial) without importing."""
    root_conftest = repo_root / "conftest.py"
    if root_conftest.is_file() and _file_may_have_pit_mark(root_conftest):
        return None
    test_roots = _load_pit_test_roots(repo_root)
    if test_roots is None:
        return None

    pit_trees = {
        conftest.parent
        for root in test_roots
        for conftest in root.rglob("conftest.py")
        if _file_may_have_pit_mark(conftest)
    }
    serial_trees = {
        conftest.parent
        for root in test_roots
        for conftest in root.rglob("conftest.py")
        if _file_may_have_serial_mark(conftest)
    }

    pit_files: list[str] = []
    serial_files: list[str] = []
    for root in test_roots:
        for test_file in sorted(root.rglob("test_*.py")):
            in_pit = any(
                test_file.is_relative_to(tree) for tree in pit_trees
            ) or _file_may_have_pit_mark(test_file)
            if not in_pit:
                continue
            rel = test_file.relative_to(repo_root).as_posix()
            layer_serial = "serial" in layer_markers_for(test_file, repo_root)
            if not layer_serial:
                pit_files.append(rel)
            is_serial = (
                layer_serial
                or any(test_file.is_relative_to(tree) for tree in serial_trees)
                or _file_may_have_serial_mark(test_file)
            )
            if is_serial:
                serial_files.append(rel)
    return sorted(set(pit_files)), sorted(set(serial_files))


def _discover_snapshot_files(repo_root: Path) -> list[str] | None:
    """Discover candidate ``snapshot`` test files without importing (fail-closed)."""
    root_conftest = repo_root / "conftest.py"
    if root_conftest.is_file() and _file_may_have_snapshot_mark(root_conftest):
        return None
    test_roots = _load_pit_test_roots(repo_root)
    if test_roots is None:
        return None
    snapshot_trees = {
        conftest.parent
        for root in test_roots
        for conftest in root.rglob("conftest.py")
        if _file_may_have_snapshot_mark(conftest)
    }
    snapshot_files: list[str] = []
    for root in test_roots:
        for test_file in sorted(root.rglob("test_*.py")):
            in_snap = any(
                test_file.is_relative_to(tree) for tree in snapshot_trees
            ) or _file_may_have_snapshot_mark(test_file)
            if in_snap:
                snapshot_files.append(test_file.relative_to(repo_root).as_posix())
    return sorted(set(snapshot_files)) or None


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


def _lane_args(
    *,
    has_integration: bool,
    has_fast: bool,
    has_unit: bool,
    has_explicit_cov: bool = False,
) -> list[str]:
    if has_integration:
        return [
            "-m",
            "integration and not snapshot and not capacity and not sandbox_live",
            "-n",
            "0",
        ]
    if has_fast:
        # 快速测试：按资源/旅程成本选择，10s/用例硬顶超时兜住异常用例（#330 B1）
        cov_opt = [] if has_explicit_cov else ["--no-cov"]
        return ["-m", FAST_LANE_EXPR, "--timeout=10", *cov_opt, "-q"]
    if has_unit:
        return ["-m", _UNIT_LANE_EXPR, "-n", "auto"]
    return ["-m", _DEFAULT_LANE_EXPR, "-n", "auto"]


def build_pytest_command(*, snapshot_targets: Sequence[str] | None = None) -> list[str]:
    """根据参数构建 pytest 命令"""
    args = sys.argv[1:]
    flags = set(args)
    forwarded = [arg for arg in args if arg not in _WRAPPER_FLAGS]
    has_fast = "--fast" in flags
    wants_quiet = any(arg in {"-q", "--quiet"} for arg in forwarded)
    has_explicit_cov = any(
        arg == "--cov" or arg.startswith("--cov=") for arg in forwarded
    )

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
        if snapshot_targets:
            cmd.extend(snapshot_targets)
        return cmd

    cmd.extend(
        _coverage_args(has_cov="--cov" in flags, has_cov_xml="--cov-xml" in flags)
    )
    cmd.extend(
        _lane_args(
            has_integration="--integration" in flags,
            has_fast=has_fast,
            has_unit="--unit" in flags,
            has_explicit_cov=has_explicit_cov,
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
        repo_root = Path(__file__).resolve().parent.parent
        groups = _discover_pit_file_groups(repo_root)
        if groups is None:
            return run_pit_commands(build_pit_commands(forwarded), environment)
        parallel_files, serial_files = groups
        return run_pit_commands(
            build_pit_commands(
                forwarded,
                parallel_targets=parallel_files,
                serial_targets=serial_files,
            ),
            environment,
        )

    snapshot_targets: list[str] | None = None
    if "--snapshot" in args or "--snapshot-fix" in args:
        forwarded = [arg for arg in args if arg not in _WRAPPER_FLAGS]
        analysis = _analyze_pit_args(forwarded)
        if not (
            analysis.has_explicit_target
            or analysis.has_pyargs_or_argfile
            or analysis.has_info_only
            or analysis.has_last_failed
            or analysis.has_marker
        ):
            repo_root = Path(__file__).resolve().parent.parent
            snapshot_targets = _discover_snapshot_files(repo_root)

    cmd = build_pytest_command(snapshot_targets=snapshot_targets)
    print(f"Running: {' '.join(cmd)}", file=sys.stderr)
    return subprocess.run(cmd, env=environment, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
