"""Validate cross-platform smoke test manifests for liveness and collection."""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, NamedTuple

import yaml

from tooling.dev.system_tests import FIXTURE_LANES, PRIMARY_SPECS

_PYTEST_PLATFORM_TASKS = ("platform-native-test", "platform-backend-unit")
_FIXTURE_SPEC_BY_NAME = {lane.name: lane.spec for lane in FIXTURE_LANES}


class PlatformManifestTarget(NamedTuple):
    """One declared platform smoke test entry extracted from Taskfile or Deep CI."""

    task_name: str
    kind: Literal["pytest", "system_lane", "python_module"]
    targets: tuple[str, ...]


def _load_yaml(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text("utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must parse to a YAML mapping")
    return raw


def _extract_pytest_paths(cmds: Sequence[object]) -> tuple[str, ...]:
    paths: list[str] = []
    for entry in cmds:
        if not isinstance(entry, str):
            continue
        tokens = shlex.split(entry)
        try:
            idx = tokens.index("pytest")
        except ValueError:
            continue
        for tok in tokens[idx + 1 :]:
            if tok.startswith("-") or "{{" in tok:
                continue
            if tok.endswith(".py"):
                paths.append(tok)
    return tuple(paths)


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


def _extract_webkit_lanes(deep_ci: dict[str, Any]) -> tuple[str, ...]:
    jobs = deep_ci.get("jobs")
    if not isinstance(jobs, dict):
        return ()
    plat = jobs.get("platform-smoke")
    if not isinstance(plat, dict):
        return ()
    steps = plat.get("steps")
    if not isinstance(steps, list):
        return ()
    lanes: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        run_cmd = step.get("run")
        if not isinstance(run_cmd, str) or "tooling.dev.system_tests" not in run_cmd:
            continue
        tokens = shlex.split(run_cmd)
        for i, tok in enumerate(tokens):
            if tok == "--lane" and i + 1 < len(tokens):
                lanes.append(tokens[i + 1])
            elif tok.startswith("--lane="):
                lanes.append(tok.split("=", 1)[1])
    return tuple(lanes)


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
                targets=_extract_pytest_paths(cmds if isinstance(cmds, list) else ()),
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

    deep_ci = _load_yaml(root / ".github/workflows/deep-ci.yml")
    targets.append(
        PlatformManifestTarget(
            task_name="platform-smoke:webkit",
            kind="system_lane",
            targets=_extract_webkit_lanes(deep_ci),
        )
    )
    return tuple(targets)


def _check_system_lanes(root: Path, lanes: Sequence[str], errors: list[str]) -> None:
    if not lanes:
        errors.append("platform-smoke:webkit declares no --lane targets")
        return
    for raw in lanes:
        name = raw.strip().removesuffix(".spec.ts")
        if name == "primary":
            specs: Sequence[str] = PRIMARY_SPECS
        elif (spec := _FIXTURE_SPEC_BY_NAME.get(name)) is not None:
            specs = (spec,)
        else:
            errors.append(f"platform-smoke:webkit references unknown lane '{raw}'")
            continue
        for spec_name in specs:
            if not (root / "tests/system" / spec_name).is_file():
                errors.append(
                    f"platform-smoke:webkit lane '{raw}' missing spec "
                    f"tests/system/{spec_name}"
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
    rel_paths: Sequence[str],
    *,
    python_executable: str | None = None,
) -> list[str]:
    cmd = [
        python_executable or sys.executable,
        "-m",
        "pytest",
        *rel_paths,
        "-o",
        "addopts=",
        "-p",
        "no:tach",
        "--import-mode=importlib",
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
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        tail = detail[-1] if detail else f"exit {proc.returncode}"
        return [f"{task_name}: pytest collection failed ({proc.returncode}): {tail}"]
    collected_files = {
        line.split("::", 1)[0].strip()
        for line in proc.stdout.splitlines()
        if "::" in line
    }
    errors: list[str] = []
    if not collected_files:
        errors.append(f"{task_name}: pytest collected 0 items")
        return errors
    for rel in rel_paths:
        if rel not in collected_files:
            errors.append(f"{task_name}: pytest collected 0 items from {rel}")
    return errors


def validate_platform_manifest(
    root: Path,
    *,
    collect: bool = False,
    python_executable: str | None = None,
) -> list[str]:
    """Verify all platform smoke targets exist and optionally collect > 0 tests."""
    errors: list[str] = []
    try:
        entries = extract_platform_targets(root)
    except (FileNotFoundError, OSError, ValueError, yaml.YAMLError) as err:
        return [f"platform manifest load failed: {err}"]

    for entry in entries:
        if entry.kind == "system_lane":
            _check_system_lanes(root, entry.targets, errors)
            continue
        if entry.kind == "python_module":
            _check_python_modules(root, entry.task_name, entry.targets, errors)
            continue
        if not entry.targets:
            errors.append(f"{entry.task_name}: declares no pytest target paths")
            continue
        missing = [p for p in entry.targets if not (root / p).is_file()]
        for path in missing:
            errors.append(f"{entry.task_name}: missing test file {path}")
        if collect and not missing:
            errors.extend(
                _collect_pytest_targets(
                    root,
                    entry.task_name,
                    entry.targets,
                    python_executable=python_executable,
                )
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
        help="Run pytest --collect-only to prove non-empty collection for every file.",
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
