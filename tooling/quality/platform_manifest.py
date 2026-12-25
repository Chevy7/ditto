"""Validate cross-platform smoke test manifests for liveness and collection."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, NamedTuple

import yaml

from tooling.dev.system_tests import PRIMARY_SPECS, resolve_lanes

_PYTEST_PLATFORM_TASKS = ("platform-native-test", "platform-backend-unit")
_PYTEST_VALUE_FLAGS = frozenset(
    {
        "-c",
        "-k",
        "-m",
        "-n",
        "-o",
        "-p",
        "-r",
        "-W",
        "--basetemp",
        "--confcutdir",
        "--cov",
        "--cov-config",
        "--cov-report",
        "--dist",
        "--durations",
        "--ignore",
        "--ignore-glob",
        "--import-mode",
        "--junitxml",
        "--log-level",
        "--maxfail",
        "--numprocesses",
        "--override-ini",
        "--rootdir",
        "--tb",
        "--timeout",
    }
)
_PLAYWRIGHT_TOTAL_RE = re.compile(r"Total:\s+(\d+)\s+tests?")


class PlatformManifestTarget(NamedTuple):
    """One declared platform smoke test entry extracted from Taskfile or workflows."""

    task_name: str
    kind: Literal["pytest", "system_lane", "python_module"]
    targets: tuple[str, ...]


MACOS_SINGLE_THREAD_ENV: dict[str, str] = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "POLARS_MAX_THREADS": "1",
    "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
}

MACOS_PLATFORM_SUITE: tuple[PlatformManifestTarget, ...] = (
    PlatformManifestTarget(
        task_name="platform-native-test",
        kind="pytest",
        targets=(
            "packages/portfolio/tests/unit/rebalancing/test_cvxpy_optimizer_unit.py",
            "packages/data/tests/integration/runtime/test_sqlite_pool_integration.py",
        ),
    ),
    PlatformManifestTarget(
        task_name="platform-backend-unit",
        kind="pytest",
        targets=(
            "packages/kernel/tests/unit/test_identity.py",
            "apps/backend/tests/unit/test_main_unit.py",
            "apps/backend/tests/unit/test_loopback_binding_unit.py",
            "apps/backend/tests/unit/api/test_static_web_unit.py",
            "apps/backend/tests/unit/cli/commands/test_serve_unit.py",
            "apps/backend/tests/unit/cli/commands/test_init_unit.py",
            "packages/platform/tests/unit/util/test_io_unit.py",
            "packages/platform/tests/unit/util/test_io_bytes_edges_unit.py",
            "packages/platform/tests/unit/storage/test_parquet_write_unit.py",
            "packages/platform/tests/unit/storage/test_workstation_backup_unit.py",
        ),
    ),
    PlatformManifestTarget(
        task_name="platform-api-smoke",
        kind="python_module",
        targets=("tooling.dev.platform_smoke",),
    ),
    PlatformManifestTarget(
        task_name="platform-smoke:webkit",
        kind="system_lane",
        targets=("today-markets-v2",),
    ),
)


def _load_yaml(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text("utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must parse to a YAML mapping")
    return raw


def _extract_pytest_targets(cmds: Sequence[object]) -> tuple[str, ...]:
    targets: list[str] = []
    for entry in cmds:
        if not isinstance(entry, str):
            continue
        tokens = shlex.split(entry)
        try:
            idx = tokens.index("pytest")
        except ValueError:
            continue
        pos = idx + 1
        while pos < len(tokens):
            tok = tokens[pos]
            if "{{" in tok:
                pos += 1
                continue
            if tok == "--":
                targets.extend(t for t in tokens[pos + 1 :] if "{{" not in t)
                break
            if tok in _PYTEST_VALUE_FLAGS:
                pos += 2
                continue
            if tok.startswith("-"):
                pos += 1
                continue
            targets.append(tok)
            pos += 1
    return tuple(targets)


def _extract_python_module(cmds: Sequence[object]) -> tuple[str, ...]:
    modules: list[str] = []
    for entry in cmds:
        if not isinstance(entry, str):
            continue
        tokens = shlex.split(entry)
        for i, tok in enumerate(tokens[:-1]):
            if tok == "-m" and not tokens[i + 1].startswith("-"):
                modules.append(tokens[i + 1])
    return tuple(modules)


def _lanes_from_command_strings(cmds: Sequence[object]) -> tuple[str, ...]:
    lanes: list[str] = []
    for entry in cmds:
        if not isinstance(entry, str) or "tooling.dev.system_tests" not in entry:
            continue
        cleaned = entry.replace("{{.CLI_ARGS}}", "")
        tokens = shlex.split(cleaned)
        for i, tok in enumerate(tokens):
            if tok == "--lane" and i + 1 < len(tokens):
                lanes.append(tokens[i + 1])
            elif tok.startswith("--lane="):
                lanes.append(tok.split("=", 1)[1])
    return tuple(lanes)


def _extract_webkit_lanes(root: Path, _tasks: Mapping[str, Any]) -> tuple[str, ...]:
    for wf_rel in (
        ".github/workflows/platform-macos.yml",
        ".github/workflows/deep-ci.yml",
    ):
        wf_path = root / wf_rel
        if not wf_path.is_file():
            continue
        wf = _load_yaml(wf_path)
        jobs = wf.get("jobs")
        plat = jobs.get("platform-smoke") if isinstance(jobs, dict) else None
        steps = plat.get("steps") if isinstance(plat, dict) else None
        if not isinstance(steps, list):
            continue
        runs = [s.get("run") for s in steps if isinstance(s, dict)]
        lanes = _lanes_from_command_strings(runs)
        if lanes:
            return lanes
    action_path = root / ".github/actions/verify-macos-platform/action.yml"
    if action_path.is_file() and "task verify-macos" in action_path.read_text("utf-8"):
        for item in MACOS_PLATFORM_SUITE:
            if item.kind == "system_lane":
                return item.targets
    return ()


def extract_platform_targets(root: Path) -> tuple[PlatformManifestTarget, ...]:
    """Extract all platform-smoke pytest, module, and system-lane targets."""
    taskfile = _load_yaml(root / "Taskfile.yml")
    tasks = taskfile.get("tasks")
    if not isinstance(tasks, dict):
        raise ValueError("Taskfile.yml missing 'tasks' mapping")

    targets: list[PlatformManifestTarget] = []
    for task_name in _PYTEST_PLATFORM_TASKS:
        defn = tasks.get(task_name)
        cmds = defn.get("cmds", ()) if isinstance(defn, dict) else ()
        targets.append(
            PlatformManifestTarget(
                task_name=task_name,
                kind="pytest",
                targets=_extract_pytest_targets(cmds if isinstance(cmds, list) else ()),
            )
        )

    api_defn = tasks.get("platform-api-smoke")
    api_cmds = api_defn.get("cmds", ()) if isinstance(api_defn, dict) else ()
    targets.append(
        PlatformManifestTarget(
            task_name="platform-api-smoke",
            kind="python_module",
            targets=_extract_python_module(
                api_cmds if isinstance(api_cmds, list) else ()
            ),
        )
    )

    targets.append(
        PlatformManifestTarget(
            task_name="platform-smoke:webkit",
            kind="system_lane",
            targets=_extract_webkit_lanes(root, tasks),
        )
    )
    return tuple(targets)


def _normalize_target_path(raw: str) -> tuple[str, str]:
    file_part, sep, node_suffix = raw.partition("::")
    norm_path = Path(file_part).as_posix()
    return norm_path, (f"{norm_path}::{node_suffix}" if sep else norm_path)


def _collect_playwright_specs(
    root: Path,
    specs: Sequence[str],
    *,
    playwright_cli: Path | None = None,
) -> list[str]:
    cli = playwright_cli or (root / "node_modules/@playwright/test/cli.js")
    cfg = root / "tests/system/playwright.config.ts"
    node = shutil.which("node")
    if not cli.is_file() or not cfg.is_file() or node is None:
        return ["platform-smoke:webkit: Playwright CLI or config missing for --collect"]
    env = {**os.environ, "DITTO_SYSTEM_WEB_ORIGIN": "http://127.0.0.1:1"}
    errors: list[str] = []
    for spec_name in specs:
        cmd = [
            node,
            str(cli),
            "test",
            "--config",
            str(cfg),
            "--project=webkit",
            "--list",
            spec_name,
        ]
        proc = subprocess.run(  # noqa: S603 - fixed Playwright --list probe
            cmd, cwd=root, env=env, capture_output=True, text=True, check=False
        )
        combined = f"{proc.stdout}\n{proc.stderr}".strip()
        if proc.returncode != 0:
            tail = combined.splitlines()[-1] if combined else f"exit {proc.returncode}"
            errors.append(
                f"platform-smoke:webkit: Playwright collection failed for "
                f"{spec_name}: {tail}"
            )
            continue
        match = _PLAYWRIGHT_TOTAL_RE.search(combined)
        count = int(match.group(1)) if match else 0
        if count <= 0:
            errors.append(
                f"platform-smoke:webkit: Playwright collected 0 tests from {spec_name}"
            )
    return errors


def _check_system_lanes(
    root: Path,
    lanes: Sequence[str],
    errors: list[str],
    *,
    collect: bool,
    playwright_cli: Path | None = None,
) -> None:
    if not lanes:
        errors.append("platform-smoke:webkit declares no --lane targets")
        return
    try:
        run_primary, fixture_lanes = resolve_lanes(lanes)
    except ValueError as err:
        errors.append(f"platform-smoke:webkit: {err}")
        return
    specs: list[str] = []
    if run_primary:
        specs.extend(PRIMARY_SPECS)
    specs.extend(lane.spec for lane in fixture_lanes)
    missing = [s for s in specs if not (root / "tests/system" / s).is_file()]
    for spec_name in missing:
        errors.append(f"platform-smoke:webkit: missing spec tests/system/{spec_name}")
    if collect and not missing:
        errors.extend(
            _collect_playwright_specs(root, specs, playwright_cli=playwright_cli)
        )


def _check_python_modules(
    root: Path, task_name: str, modules: Sequence[str], errors: list[str]
) -> None:
    if not modules:
        errors.append(f"{task_name}: declares no python -m target")
        return
    for mod in modules:
        rel_py = Path(*mod.split(".")).with_suffix(".py")
        rel_pkg = Path(*mod.split(".")) / "__init__.py"
        if not (root / rel_py).is_file() and not (root / rel_pkg).is_file():
            errors.append(f"{task_name}: missing module source for '{mod}'")


def _collect_pytest_targets(
    root: Path,
    task_name: str,
    raw_targets: Sequence[str],
    *,
    python_executable: str | None = None,
) -> list[str]:
    cmd = [
        python_executable or sys.executable,
        "-m",
        "pytest",
        *raw_targets,
        "-o",
        "addopts=",
        "-p",
        "no:tach",
        "--import-mode=importlib",
        "--strict-markers",
        "--strict-config",
        "--collect-only",
        "-q",
        "-n0",
        "--no-cov",
    ]
    env = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }
    proc = subprocess.run(  # noqa: S603 - fixed pytest collection probe
        cmd, cwd=root, env=env, capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        combined = "\n".join(
            part for part in (proc.stdout.strip(), proc.stderr.strip()) if part
        )
        lines = [ln.strip() for ln in combined.splitlines() if ln.strip()]
        tail = lines[-1] if lines else f"exit {proc.returncode}"
        return [f"{task_name}: pytest collection failed ({proc.returncode}): {tail}"]
    collected_nodes = [
        line.strip() for line in proc.stdout.splitlines() if "::" in line
    ]
    collected_files = {node.split("::", 1)[0] for node in collected_nodes}
    errors: list[str] = []
    if not collected_nodes:
        errors.append(f"{task_name}: pytest collected 0 items")
        return errors
    for raw in raw_targets:
        norm_path, norm_full = _normalize_target_path(raw)
        if "::" in raw:
            matched = any(
                n == norm_full or n.startswith(f"{norm_full}[") for n in collected_nodes
            )
        elif (root / norm_path).is_dir():
            prefix = f"{norm_path.rstrip('/')}/"
            matched = any(f.startswith(prefix) for f in collected_files)
        else:
            matched = norm_path in collected_files
        if not matched:
            errors.append(f"{task_name}: pytest collected 0 items from {raw}")
    return errors


def _check_pytest_entry(
    root: Path,
    entry: PlatformManifestTarget,
    errors: list[str],
    *,
    collect: bool,
    python_executable: str | None = None,
) -> None:
    if not entry.targets:
        errors.append(f"{entry.task_name}: declares no pytest target paths")
        return
    missing: list[str] = []
    for raw in entry.targets:
        norm_path, _ = _normalize_target_path(raw)
        disk = root / norm_path
        exists = disk.is_file() if "::" in raw else (disk.is_file() or disk.is_dir())
        if not exists:
            missing.append(raw)
            errors.append(f"{entry.task_name}: missing test target {raw}")
    if collect and not missing:
        errors.extend(
            _collect_pytest_targets(
                root,
                entry.task_name,
                entry.targets,
                python_executable=python_executable,
            )
        )


def _check_single_source_suite_parity(
    root: Path,
    entries: Sequence[PlatformManifestTarget],
    errors: list[str],
    *,
    expected_suite: Sequence[PlatformManifestTarget] | None = None,
) -> None:
    """Enforce fail-closed zero drift vs ``MACOS_PLATFORM_SUITE`` and Mac workflows."""
    target_suite = MACOS_PLATFORM_SUITE if expected_suite is None else expected_suite
    plat_wf = root / ".github/workflows/platform-macos.yml"
    if not plat_wf.is_file():
        errors.append("missing .github/workflows/platform-macos.yml")
    if tuple(entries) != tuple(target_suite):
        errors.append(
            "Taskfile.yml platform targets drifted from MACOS_PLATFORM_SUITE: "
            f"got {tuple(entries)!r}, expected {tuple(target_suite)!r}"
        )
    tasks = _load_yaml(root / "Taskfile.yml").get("tasks", {})
    vm_defn = tasks.get("verify-macos") if isinstance(tasks, dict) else None
    vm_cmds = vm_defn.get("cmds", ()) if isinstance(vm_defn, dict) else ()
    if "tooling.dev.verify_macos" not in _extract_python_module(
        vm_cmds if isinstance(vm_cmds, list) else ()
    ):
        errors.append("verify-macos: Taskfile must invoke tooling.dev.verify_macos")
    else:
        _check_python_modules(
            root, "verify-macos", ("tooling.dev.verify_macos",), errors
        )
    action_path = root / ".github/actions/verify-macos-platform/action.yml"
    if not action_path.is_file():
        errors.append("missing .github/actions/verify-macos-platform/action.yml")
        return
    action_raw = action_path.read_text("utf-8")
    if "task verify-macos" not in action_raw:
        errors.append("verify-macos-platform action must invoke 'task verify-macos'")
    for wf_rel in (
        ".github/workflows/platform-macos.yml",
        ".github/workflows/deep-ci.yml",
    ):
        wf_path = root / wf_rel
        if wf_path.is_file() and "./.github/actions/verify-macos-platform" not in (
            wf_path.read_text("utf-8")
        ):
            errors.append(f"{wf_rel} must delegate to verify-macos-platform action")


def validate_platform_manifest(
    root: Path,
    *,
    collect: bool = False,
    python_executable: str | None = None,
    playwright_cli: Path | None = None,
    check_suite_parity: bool = True,
) -> list[str]:
    """Verify all platform smoke targets exist and optionally collect > 0 tests."""
    errors: list[str] = []
    try:
        entries = extract_platform_targets(root)
        if check_suite_parity:
            _check_single_source_suite_parity(root, entries, errors)
    except (FileNotFoundError, OSError, ValueError, yaml.YAMLError) as err:
        return [f"platform manifest load failed: {err}"]

    for entry in entries:
        if entry.kind == "system_lane":
            _check_system_lanes(
                root,
                entry.targets,
                errors,
                collect=collect,
                playwright_cli=playwright_cli,
            )
        elif entry.kind == "python_module":
            _check_python_modules(root, entry.task_name, entry.targets, errors)
        else:
            _check_pytest_entry(
                root,
                entry,
                errors,
                collect=collect,
                python_executable=python_executable,
            )
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for platform smoke manifest precheck."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="Repository root path.",
    )
    parser.add_argument(
        "--collect",
        action="store_true",
        help="Run pytest and Playwright collection probes to prove non-empty targets.",
    )
    parser.add_argument(
        "--python",
        default=None,
        help="Optional explicit Python interpreter for pytest collection.",
    )
    args = parser.parse_args(argv)
    errors = validate_platform_manifest(
        args.root.resolve(),
        collect=args.collect,
        python_executable=args.python,
    )
    if errors:
        print("Platform manifest check failed:", file=sys.stderr)
        for err in errors:
            print(f"- {err}", file=sys.stderr)
        return 1
    mode = "liveness + collection" if args.collect else "liveness"
    print(f"Platform manifest check passed ({mode}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
