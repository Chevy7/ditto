#!/usr/bin/env python3
"""Changed-scope and affected-ladder verification runner."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from tooling.agent_harness import impact_scope, module_graph
from tooling.agent_harness.lease import authorize_paths
from tooling.agent_harness.policy import (
    CONTRACT_PROVIDER_PATHS,
    backend_owner,
    changed_paths,
    classify_diff,
    git_root,
    is_package_manifest,
    is_test,
    path_categories,
    path_classes,
    test_owner,
)
from tooling.agent_harness.repository_policy import forbidden_package_manager_paths
from tooling.quality.slow_test_gate import parse_junit
from tooling.quality.test_selection import FAST_LANE_EXPR

MAX_FEEDBACK = 6_000
_PYTEST_NO_TESTS_COLLECTED = 5
_AFFECTED_CLASSES = frozenset(
    {"backend", "backend-tests", "high-risk", "contract", "web"}
)
_SCOPED_TYPE_LIMIT = 80
_AFFECTED_WORKERS = 4
_EVIDENCE_LANES = frozenset({"fast", "pit", "tooling"})
_FAILED_OUTPUT_LINES = 120
_WEB_TEST = re.compile(r"\.(?:test\.tsx?|type-test\.ts)$")


@dataclass(frozen=True)
class VerificationResult:
    """Result of a changed-scope verification run."""

    ok: bool
    summary: str


@dataclass(frozen=True)
class AffectedStep:
    """One command of the affected ladder; a group's steps run at the same time."""

    label: str
    command: list[str]
    # A test step writes junit evidence under its lane (see _EVIDENCE_LANES).
    lane: str = ""
    directory: str = ""


@dataclass(frozen=True)
class AffectedPlan:
    """What a change set can reach and the commands that prove it."""

    level: str
    steps: tuple[AffectedStep, ...]
    notes: tuple[str, ...]
    # Test files and trees the test lanes were asked to execute.
    selected: tuple[str, ...]


@dataclass(frozen=True)
class StepOutcome:
    """How one step of the affected ladder ended."""

    step: AffectedStep
    code: int
    output: str
    seconds: float


def sanitized_environment(root: Path | None = None) -> dict[str, str]:
    """Strip Git local repository env vars and isolate keyring/terminal state."""
    environment = {
        **os.environ,
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "_TYPER_FORCE_DISABLE_TERMINAL": "1",
    }
    cwd = root if root is not None and root.is_dir() else Path.cwd()
    result = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        for name in result.stdout.splitlines():
            environment.pop(name, None)
    return environment


def _backend_test_commands(
    paths: Sequence[str], *, root: Path | None = None
) -> list[list[str]]:
    workspace = root if root is not None else git_root(Path.cwd())
    test_files = [path for path in paths if is_test(path) and path.endswith(".py")]
    existing_test_files = [path for path in test_files if (workspace / path).is_file()]
    test_targets = {
        path for path in existing_test_files if Path(path).name.startswith("test_")
    }
    for path in paths:
        if is_test(path) and (path not in test_targets) and (owner := test_owner(path)):
            test_targets.add(owner)
    commands: list[list[str]] = []
    if existing_test_files:
        commands.extend(
            [
                [
                    "uv",
                    "run",
                    "--no-sync",
                    "ruff",
                    "format",
                    "--check",
                    *existing_test_files,
                ],
                [
                    "uv",
                    "run",
                    "--no-sync",
                    "ruff",
                    "check",
                    *existing_test_files,
                ],
            ]
        )
    commands.append(["task", "type", "--", "--tests"])
    if test_targets:
        commands.append(
            [
                "uv",
                "run",
                "--no-sync",
                "pytest",
                "-q",
                "--import-mode=importlib",
                *sorted(test_targets),
            ]
        )
    return commands


def _workspace_signature(root: Path) -> tuple[tuple[str, int, int, int], ...]:
    """Stat fingerprint over manifests and test files so cache never goes stale."""
    entries: list[tuple[str, int, int, int]] = []
    manifest_candidates: list[Path] = [
        root / "pyproject.toml",
        root / "apps/backend/pyproject.toml",
    ]
    packages_dir = root / "packages"
    if packages_dir.is_dir():
        manifest_candidates.extend(sorted(packages_dir.glob("*/pyproject.toml")))
    for manifest in manifest_candidates:
        if manifest.is_file():
            stat = manifest.stat()
            entries.append(
                (
                    manifest.relative_to(root).as_posix(),
                    stat.st_ino,
                    stat.st_mtime_ns,
                    stat.st_size,
                )
            )
    test_roots: list[Path] = [root / "apps/backend/tests", root / "tests"]
    if packages_dir.is_dir():
        test_roots.extend(sorted(packages_dir.glob("*/tests")))
    for test_root in test_roots:
        if not test_root.is_dir():
            continue
        for py_file in sorted(test_root.rglob("*.py")):
            if py_file.is_file():
                stat = py_file.stat()
                entries.append(
                    (
                        py_file.relative_to(root).as_posix(),
                        stat.st_ino,
                        stat.st_mtime_ns,
                        stat.st_size,
                    )
                )
    return tuple(entries)


@lru_cache(maxsize=8)
def _cached_workspace_facts(
    resolved_root: Path,
    signature: tuple[tuple[str, int, int, int], ...],
) -> tuple[impact_scope.WorkspaceGraph, impact_scope.TestUsageFacts]:
    del signature
    graph = impact_scope.load_workspace_graph(resolved_root)
    return graph, impact_scope.test_usage_edges(resolved_root, graph)


def _workspace_facts(
    root: Path,
) -> tuple[impact_scope.WorkspaceGraph, impact_scope.TestUsageFacts]:
    """Graph + usage facts invalidated automatically whenever tree files change."""
    resolved = root.resolve()
    return _cached_workspace_facts(resolved, _workspace_signature(resolved))


def _backend_source_commands(
    paths: Sequence[str], *, root: Path | None = None, resolve_usage: bool = True
) -> list[list[str]]:
    owners = {owner for owner in map(backend_owner, paths) if owner is not None}
    if any(
        (path.startswith(("config/", "scripts/")) or is_package_manifest(path))
        and path_categories(path) != {"docs"}
        for path in paths
    ):
        return [["task", "check"]]
    if not owners:
        return [["task", "check"]]
    workspace = root if root is not None else git_root(Path.cwd())
    material = [path for path in paths if backend_owner(path) is not None]
    usage = None
    if resolve_usage:
        graph, usage = _workspace_facts(workspace)
    else:
        graph = impact_scope.load_workspace_graph(workspace)
    plan = impact_scope.plan_backend_scope(material, graph=graph, usage=usage)
    if plan.escalation is not None or not plan.test_dirs:
        return [["task", "check"]]
    for owner in (*plan.production_owners, *plan.test_owners):
        tests_dir = workspace / owner / "tests"
        if not tests_dir.is_dir() or not any(tests_dir.rglob("test_*.py")):
            return [["task", "check"]]
    return [
        ["task", "lint"],
        ["task", "fmt-check"],
        ["task", "type-all"],
        ["task", "arch-check"],
        ["task", "test", "--", "--fast", *plan.test_dirs],
    ]


def verification_commands(
    level: str,
    paths: Sequence[str],
    *,
    root: Path | None = None,
    resolve_usage: bool = True,
) -> list[list[str]]:
    """Build a monotonic, non-destructive validation plan for all path classes."""
    if paths:
        classes = path_classes(paths, root=root)
    elif level == "contract-high-risk":
        classes = {"contract", "high-risk"}
    else:
        classes = {level}
    active_classes = classes - {"docs"}
    if active_classes <= {"none", "skills"}:
        return {
            frozenset({"skills"}): [["task", "harness-validate"]],
        }.get(frozenset(active_classes), [])

    backend_classes = {"backend", "backend-tests", "high-risk"}
    crosses_stacks = "web" in active_classes and bool(active_classes & backend_classes)
    needs_system = (
        "contract" in active_classes or crosses_stacks or level == "cross-stack"
    )
    needs_full_check = (
        bool(active_classes & {"contract", "harness", "root", "unknown", "skills"})
        or needs_system
    )

    commands: list[list[str]] = []
    if needs_full_check:
        commands.append(["task", "check"])
    elif "web" in active_classes:
        commands.append(["task", "check-web"])
    elif active_classes & {"backend", "high-risk"}:
        commands.extend(
            _backend_source_commands(paths, root=root, resolve_usage=resolve_usage)
        )

    if needs_system:
        commands.append(["task", "test-system"])
    if "high-risk" in active_classes:
        commands.append(["task", "pit"])
    if needs_full_check or active_classes != {"backend-tests"}:
        return commands
    return _backend_test_commands(paths, root=root)


def fast_lane_scope_dirs(command: Sequence[str]) -> list[str]:
    """Scope dirs of a merged fast-lane test command ([] for other commands)."""
    if list(command[:3]) != ["task", "test", "--"] or "--fast" not in command:
        return []
    return [
        argument
        for argument in command[3:]
        if argument != "--fast" and not argument.startswith("--")
    ]


def fast_lane_evidence_complete(
    junit_path: Path, scope_dirs: Sequence[str], root: Path
) -> bool:
    """Whether the run's own junit proves every scope dir executed a case."""
    try:
        durations = parse_junit([junit_path], root)
    except (SystemExit, OSError, SyntaxError):
        return False
    modules = set(durations)
    return all(
        any(module == scope or module.startswith(scope + "/") for module in modules)
        for scope in scope_dirs
    )


def _is_affected_tree(path: str) -> bool:
    """Whether an otherwise unclassified path is scoped by the affected ladder."""
    return path.startswith("tests/")


def _keeps_full_gate(path: str) -> bool:
    """Whether one changed path cannot be scoped and keeps the full gate."""
    if path.startswith(("config/", "scripts/")) or is_package_manifest(path):
        return True
    if path_categories(path) == {"docs"}:
        return False
    if path.startswith(("packages/", "apps/backend/")):
        return not path.endswith(".py") and not (is_test(path) or "/src/" in path)
    if path.startswith(("apps/web/", "contracts/")) or path in CONTRACT_PROVIDER_PATHS:
        return False
    return not _is_affected_tree(path)


def _is_scopable(paths: Sequence[str], worktree: Path) -> bool:
    """Whether every changed path can be reasoned about module by module."""
    classes = path_classes(paths, root=worktree) - {"docs"}
    return (
        bool(classes)
        and (classes - {"unknown"}) <= _AFFECTED_CLASSES
        and not any(
            (path_categories(path) == {"unknown"} and not _is_affected_tree(path))
            or _keeps_full_gate(path)
            for path in paths
        )
    )


def _imports_changed(root: Path, base: str, paths: Sequence[str]) -> bool:
    """Whether a changed production module alters imports or touches ``tach-ignore``."""
    for path in paths:
        try:
            current_bytes = (root / path).read_bytes()
        except OSError:
            return True
        if b"tach-ignore" in current_bytes:
            return True
        current_imports = module_graph.import_statements(current_bytes)
        shown = subprocess.run(
            ["git", "show", f"{base}:{path}"],
            cwd=root,
            capture_output=True,
            check=False,
            timeout=30,
        )
        if (
            shown.returncode != 0
            or b"tach-ignore" in shown.stdout
            or module_graph.import_statements(shown.stdout) != current_imports
        ):
            return True
    return False


def _type_steps(
    selection: module_graph.AffectedTests,
) -> tuple[list[AffectedStep], str]:
    """Type-check the changed modules and every file that imports them."""
    source = sorted(
        path for path in selection.affected if module_graph.is_production_source(path)
    )
    tests = sorted(
        path for path in selection.affected if module_graph.is_test_side(path)
    )
    if not source and not tests:
        return [], ""
    if len(source) > _SCOPED_TYPE_LIMIT:
        return (
            [AffectedStep("types (whole repository)", ["task", "type-all"])],
            f"type scope of {len(source)} source files exceeds {_SCOPED_TYPE_LIMIT}",
        )
    steps = []
    if source:
        steps.append(
            AffectedStep(
                "types (source)",
                [
                    "uv",
                    "run",
                    "--no-sync",
                    "ty",
                    "check",
                    "--error-on-warning",
                    "--python",
                    ".venv",
                    *source,
                ],
            )
        )
    if tests:
        steps.append(
            AffectedStep(
                "types (tests)",
                [
                    "uv",
                    "run",
                    "--no-sync",
                    "ty",
                    "check",
                    "--config-file",
                    "ty.tests.toml",
                    "--error-on-warning",
                    "--python",
                    ".venv",
                    *tests,
                ],
            )
        )
    return steps, f"type scope: {len(source)} source and {len(tests)} test files"


def _code_steps(
    paths: Sequence[str],
    selection: module_graph.AffectedTests,
    root: Path,
    base: str,
) -> tuple[list[AffectedStep], list[str]]:
    """Lint, format, architecture and type checks for the changed Python."""
    if not any(path.endswith(".py") for path in paths):
        return [], []
    production = [path for path in paths if module_graph.is_production_source(path)]
    steps = [
        AffectedStep("lint", ["task", "lint"]),
        AffectedStep("format", ["task", "fmt-check"]),
    ]
    notes: list[str] = []
    if production:
        steps.append(AffectedStep("architecture smells", ["task", "arch-smells"]))
        steps.append(AffectedStep("package hygiene", ["task", "package-hygiene"]))
        if _imports_changed(root, base, production):
            steps.append(AffectedStep("import contracts", ["task", "tach-check"]))
        else:
            notes.append(
                "no import statement changed in production source: tach-check skipped"
            )
    type_steps, note = _type_steps(selection)
    steps.extend(type_steps)
    if note:
        notes.append(note)
    return steps, notes


def _widened_trees(paths: Sequence[str], root: Path) -> tuple[list[str], bool]:
    """Owner (plus downstream closure/usage) test trees for non-code backend assets."""
    trees: set[str] = set()
    non_py_prod: list[str] = []
    for path in paths:
        if path.endswith(".py") or path_categories(path) == {"docs"}:
            continue
        if owner := impact_scope.test_tree_owner(path):
            trees.add(f"{owner}/tests")
        elif impact_scope.backend_owner(path) is not None:
            non_py_prod.append(path)
    if non_py_prod:
        graph, usage = _workspace_facts(root)
        scope = impact_scope.plan_backend_scope(non_py_prod, graph=graph, usage=usage)
        if scope.escalation is not None:
            return [], True
        direct = set(scope.production_owners)
        for test_dir in scope.test_dirs:
            owner_name = test_dir.removesuffix("/tests")
            if owner_name in direct or (root / test_dir).is_dir():
                trees.add(test_dir)
    return sorted(trees), False


def _test_steps(
    selected: Sequence[str],
    graph: module_graph.ModuleGraph,
    expression: str,
) -> tuple[list[AffectedStep], list[str]]:
    """The test lanes over the selected files: tooling, fast, and the PIT cases."""
    if not selected:
        return [], ["no test imports the changed module(s): no test lane"]
    tooling = [path for path in selected if path.startswith("tooling/")]
    selected = [path for path in selected if not path.startswith("tooling/")]
    steps: list[AffectedStep] = []
    notes: list[str] = []
    if tooling:
        steps.append(
            AffectedStep(
                "tooling tests",
                [
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-m",
                    "pytest",
                    *tooling,
                    "-m",
                    f"({expression}) or pit",
                    "-q",
                    "-n0",
                    "--no-cov",
                ],
                lane="tooling",
            )
        )
    if not selected:
        return steps, ["only tooling tests were selected: fast lane skipped"]
    steps.append(
        AffectedStep(
            "fast tests",
            [
                "uv",
                "run",
                "--no-sync",
                "python",
                "scripts/test.py",
                "--fast",
                *selected,
            ],
            lane="fast",
        )
    )
    owed = any(path not in graph.test_files for path in selected) or any(
        graph.facts[path].pit for path in selected
    )
    if owed:
        steps.append(
            AffectedStep(
                "PIT tests",
                [
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-m",
                    "pytest",
                    *selected,
                    "-m",
                    f"pit and not ({expression})",
                    "-q",
                    "-n0",
                    "--no-cov",
                ],
                lane="pit",
            )
        )
    else:
        notes.append("no selected test file is marked pit: PIT lane skipped")
    return steps, notes


def _related_web_tests(root: Path, relative: Sequence[str]) -> list[str] | None:
    """Unit tests that import the changed Web files; None when that cannot be told."""
    if not (root / "apps/web/src/routeTree.gen.ts").is_file():
        return None
    try:
        result = subprocess.run(
            ["bun", "scripts/run-dependency-cruise.mjs", "--related", *relative],
            cwd=root / "apps/web",
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return sorted(
        {
            *result.stdout.split(),
            *[path for path in relative if _WEB_TEST.search(path)],
        }
    )


def _route_tree_needs_refresh(root: Path) -> bool:
    route_tree = root / "apps/web/src/routeTree.gen.ts"
    if not route_tree.is_file():
        return True
    routes_dir = root / "apps/web/src/routes"
    if not routes_dir.is_dir():
        return False
    tree_mtime = route_tree.stat().st_mtime
    if routes_dir.stat().st_mtime > tree_mtime:
        return True
    return any(
        candidate.stat().st_mtime > tree_mtime for candidate in routes_dir.rglob("*")
    )


def _stale_route_tree_step() -> AffectedStep:
    """Fail closed without mutating the lease-protected route tree."""
    return AffectedStep(
        "web route-tree freshness",
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "sys.stderr.write("
                "'routeTree.gen.ts is missing or older than apps/web/src/routes/; "
                "run `task web-type` while holding the integrator lease to "
                "regenerate it explicitly and retry.\\n'"
                "); sys.exit(1)"
            ),
        ],
        lane="prep",
    )


def _read_only_web_steps(related: Sequence[str] | None) -> list[AffectedStep]:
    """Build pure read-only Web verification steps (never invokes routes:generate)."""
    # Run pure read-only tsc -b during the concurrent check phase so verification
    # never mutates routeTree.gen.ts or races against web-lint / web-architecture.
    steps: list[AffectedStep] = [
        AffectedStep("web environment", ["task", "web-environment-check"]),
        AffectedStep("web lint", ["task", "web-lint"]),
        AffectedStep(
            "web types",
            [
                "node",
                "--import",
                "../../tooling/dev/node-runtime.mjs",
                "node_modules/typescript/bin/tsc",
                "-b",
            ],
            directory="apps/web",
        ),
        AffectedStep("web product audit", ["task", "web-product-check"]),
        AffectedStep("web token audit", ["task", "web-token-check"]),
        AffectedStep("web architecture", ["task", "web-architecture"]),
    ]
    if related is None:
        steps.append(AffectedStep("web tests", ["task", "web-test"], lane="web-test"))
    elif related:
        steps.append(
            AffectedStep(
                "web tests (related)",
                [
                    "node",
                    "--import",
                    "../../tooling/dev/node-runtime.mjs",
                    "node_modules/vitest/vitest.mjs",
                    "run",
                    *related,
                ],
                lane="web-test",
                directory="apps/web",
            )
        )
    return steps


def _web_steps(paths: Sequence[str], root: Path) -> list[AffectedStep]:
    """Read-only Web checks; wider changes run full unit tests without codegen."""
    web = [
        path
        for path in paths
        if path.startswith("apps/web/") and path_categories(path) != {"docs"}
    ]
    if not web:
        return []
    if _route_tree_needs_refresh(root):
        return [_stale_route_tree_step()]
    if any(
        not path.startswith("apps/web/src/") or path.startswith("apps/web/src/routes/")
        for path in web
    ):
        return _read_only_web_steps(None)
    related = _related_web_tests(root, [path.removeprefix("apps/web/") for path in web])
    return _read_only_web_steps(related)


def _scope_steps(
    level: str, paths: Sequence[str], classes: set[str], root: Path
) -> list[AffectedStep]:
    """Checks a change class owes whatever the import graph says."""
    steps: list[AffectedStep] = []
    if "contract" in classes:
        steps.append(AffectedStep("contract", ["task", "check-contract"]))
    steps.extend(_web_steps(paths, root))
    if (
        "contract" in classes
        or level == "cross-stack"
        or any(path.startswith("tests/") for path in paths)
    ):
        steps.append(AffectedStep("system end-to-end", ["task", "test-system"]))
    return steps


def affected_plan(
    level: str,
    paths: Sequence[str],
    *,
    root: Path,
    base: str = "HEAD",
    graph: module_graph.ModuleGraph | None = None,
    worktree: Path | None = None,
) -> AffectedPlan | None:
    """Plan the affected ladder, or None when the change set owes the full gate."""
    worktree = worktree or root
    if not _is_scopable(paths, worktree):
        return None
    expression = FAST_LANE_EXPR
    graph = graph or module_graph.load_module_graph(root)
    selection = module_graph.select_affected_tests(
        graph, [path for path in paths if path.endswith(".py")]
    )
    if selection.opaque:
        return None
    trees, widened_incomplete = _widened_trees(paths, root)
    if widened_incomplete:
        return None
    selected = [*selection.selected, *trees]
    code_steps, notes = _code_steps(paths, selection, root, base)
    test_steps, test_notes = _test_steps(selected, graph, expression)
    reached = len(selection.affected) - len(selection.changed)
    notes.append(
        f"{selection.changed_modules} changed module(s); {reached} file(s) reach "
        + f"the change; {len(selection.selected)} test file(s) selected "
        + f"({len(selection.changed)} changed, {len(selection.dependents)} importers, "
        + f"{len(selection.conftest)} under a changed conftest, "
        + f"{len(selection.always)} always selected: unreadable target)"
        + (f"; widened to {', '.join(trees)} for non-code input" if trees else "")
    )
    notes.extend(test_notes)
    notes.append("full gate before merge: CI; locally `task verify-push --full`")
    classes = path_classes(paths, root=worktree)
    return AffectedPlan(
        level=level,
        steps=(
            *code_steps,
            *test_steps,
            *_scope_steps(level, paths, classes, root),
        ),
        notes=tuple(notes),
        selected=tuple(selected),
    )


def _run_step(
    command: list[str], directory: Path, environment: dict[str, str]
) -> tuple[int, str, float]:
    started = time.monotonic()
    result = subprocess.run(
        command,
        cwd=directory,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        check=False,
    )
    return result.returncode, result.stdout, time.monotonic() - started


def _start_step(
    pool: ThreadPoolExecutor,
    root: Path,
    step: AffectedStep,
    environment: dict[str, str],
    junits: dict[str, Path],
) -> tuple[Future[tuple[int, str, float]], AffectedStep]:
    command = list(step.command)
    if step.lane in _EVIDENCE_LANES:
        descriptor, name = tempfile.mkstemp(
            suffix=".xml", prefix=f"affected-{step.lane}-"
        )
        os.close(descriptor)
        junits[step.lane] = Path(name)
        command += ["--junitxml", name]
    directory = root / step.directory if step.directory else root
    print(f"verify: start {step.label}", flush=True)
    return pool.submit(_run_step, command, directory, environment), step


def _start_steps(
    pool: ThreadPoolExecutor,
    root: Path,
    steps: list[AffectedStep],
    environment: dict[str, str],
    junits: dict[str, Path],
) -> dict[Future[tuple[int, str, float]], AffectedStep]:
    return dict(_start_step(pool, root, step, environment, junits) for step in steps)


def _settle(
    pending: dict[Future[tuple[int, str, float]], AffectedStep],
) -> list[StepOutcome]:
    """Wait for started steps; a failed step prints its own output."""
    outcomes: list[StepOutcome] = []
    for future in as_completed(pending):
        code, output, seconds = future.result()
        step = pending[future]
        outcomes.append(StepOutcome(step, code, output, seconds))
        verdict = "passed" if code == 0 else f"FAILED (exit {code})"
        print(f"verify: {step.label}: {verdict} in {seconds:.1f}s", flush=True)
        if code != 0:
            print("\n".join(output.splitlines()[-_FAILED_OUTPUT_LINES:]), flush=True)
    return outcomes


def _run_steps(
    root: Path,
    plan: AffectedPlan,
    environment: dict[str, str],
    junits: dict[str, Path],
) -> list[StepOutcome]:
    """Run prep steps first, then static checks alongside uncapped lanes, then tests."""

    def lanes(name: str) -> list[AffectedStep]:
        return [step for step in plan.steps if step.lane == name]

    outcomes: list[StepOutcome] = []
    with ThreadPoolExecutor(max_workers=_AFFECTED_WORKERS) as pool:
        if prep := lanes("prep"):
            prep_outcomes = _settle(_start_steps(pool, root, prep, environment, junits))
            outcomes.extend(prep_outcomes)
            if any(outcome.code != 0 for outcome in prep_outcomes):
                return outcomes
        uncapped = _start_steps(
            pool, root, [*lanes("pit"), *lanes("tooling")], environment, junits
        )
        checks = _start_steps(
            pool,
            root,
            [step for step in plan.steps if not step.lane],
            environment,
            junits,
        )
        outcomes.extend(_settle(checks))
        if fast := lanes("fast"):
            outcomes.extend(
                _settle(_start_steps(pool, root, fast, environment, junits))
            )
        if web_tests := lanes("web-test"):
            outcomes.extend(
                _settle(_start_steps(pool, root, web_tests, environment, junits))
            )
        outcomes.extend(_settle(uncapped))
    return outcomes


def _executed_modules(root: Path, junits: dict[str, Path]) -> set[str] | None:
    """Modules that ran a case, or None when a lane's evidence is unreadable."""
    executed: set[str] = set()
    for path in junits.values():
        try:
            executed |= set(parse_junit([path], root))
        except (SystemExit, OSError, SyntaxError, ValueError):
            return None
    return executed


def _full_check(root: Path, environment: dict[str, str], reason: str) -> int:
    print(f"verify: {reason}; running task check", flush=True)
    return subprocess.run(
        ["task", "check"], cwd=root, env=environment, check=False
    ).returncode


def _report_unexecuted(plan: AffectedPlan, executed: set[str]) -> None:
    silent = [
        path
        for path in plan.selected
        if not any(
            module == path or module.startswith(path.rstrip("/") + "/")
            for module in executed
        )
    ]
    if silent:
        print(
            f"verify: {len(silent)} selected test path(s) ran no test-lane case "
            + "here; slow, serial and end-to-end cases are left to CI",
            flush=True,
        )


def _is_empty_lane(outcome: StepOutcome) -> bool:
    """An uncapped lane that selected no case is legitimate: nothing there is owed."""
    return (
        outcome.step.lane in {"pit", "tooling"}
        and outcome.code == _PYTEST_NO_TESTS_COLLECTED
    )


def _verdict(
    root: Path,
    plan: AffectedPlan,
    environment: dict[str, str],
    junits: dict[str, Path],
    outcomes: list[StepOutcome],
    real_failed: list[StepOutcome],
) -> int:
    if real_failed:
        return 1
    passed_lanes = {
        outcome.step.lane
        for outcome in outcomes
        if outcome.step.lane in _EVIDENCE_LANES and outcome.code == 0
    }
    checked_junits = {
        lane: path for lane, path in junits.items() if lane in passed_lanes
    }
    if checked_junits:
        executed = _executed_modules(root, checked_junits)
        if executed is None:
            return _full_check(root, environment, "test evidence unreadable")
        _report_unexecuted(plan, executed)
    return 0


def run_affected(root: Path, plan: AffectedPlan, environment: dict[str, str]) -> int:
    """Run an affected plan and give the verdict."""
    started = time.monotonic()
    print(f"verify: affected ladder for scope '{plan.level}'", flush=True)
    for note in plan.notes:
        print(f"verify: {note}", flush=True)
    junits: dict[str, Path] = {}
    try:
        outcomes = _run_steps(root, plan, environment, junits)
        real_failed = [
            outcome
            for outcome in outcomes
            if outcome.code != 0 and not _is_empty_lane(outcome)
        ]
        if real_failed and all(
            outcome.step.lane == "fast" and outcome.code == _PYTEST_NO_TESTS_COLLECTED
            for outcome in real_failed
        ):
            code = _full_check(root, environment, "the fast lane selected no case")
        else:
            code = _verdict(root, plan, environment, junits, outcomes, real_failed)
        print(
            f"verify: affected ladder finished in {time.monotonic() - started:.0f}s: "
            + ", ".join(
                f"{outcome.step.label} {outcome.seconds:.0f}s"
                for outcome in sorted(outcomes, key=lambda outcome: -outcome.seconds)
            ),
            flush=True,
        )
        return code
    finally:
        for path in junits.values():
            path.unlink(missing_ok=True)


def run_affected_verification(
    root: Path, level: str, paths: Sequence[str]
) -> VerificationResult:
    """Verifier for the working tree: the affected ladder, else the full ladder."""
    plan = affected_plan(level, paths, root=root)
    if plan is None:
        return run_verification(root, level, paths)
    print(
        "\n".join(f"affected: {note}" for note in plan.notes)[-MAX_FEEDBACK:],
        flush=True,
    )
    code = run_affected(root, plan, sanitized_environment(root))
    if code == 0:
        return VerificationResult(True, "affected ladder passed")
    return VerificationResult(
        False, f"Affected ladder (scope '{level}') failed with exit code {code}."
    )


def prepare_fast_lane(
    command: Sequence[str],
) -> tuple[list[str], Path | None, list[str]]:
    """Attach a junit evidence file when the command is a fast-lane run."""
    scope_dirs = fast_lane_scope_dirs(command)
    if not scope_dirs:
        return list(command), None, scope_dirs
    descriptor, name = tempfile.mkstemp(suffix=".xml", prefix="fast-lane-")
    os.close(descriptor)
    return [*command, "--junitxml", name], Path(name), scope_dirs


def needs_full_check_fallback(
    command: Sequence[str],
    returncode: int,
    junit_path: Path | None,
    scope_dirs: Sequence[str],
    root: Path,
) -> bool:
    """Whether a completed command must escalate to the full check."""
    if returncode == _PYTEST_NO_TESTS_COLLECTED and list(command[:2]) == [
        "task",
        "test",
    ]:
        return True
    if junit_path is None or returncode != 0:
        return False
    return not fast_lane_evidence_complete(junit_path, scope_dirs, root)


def run_verification(
    root: Path, level: str, paths: Sequence[str]
) -> VerificationResult:
    commands = verification_commands(level, paths, root=root)
    if not commands:
        return VerificationResult(True, f"{level}: no Python verification required")

    environment = sanitized_environment(root)
    transcripts: list[str] = []
    for command in commands:
        run_command, junit_path, scope_dirs = prepare_fast_lane(command)
        print(f"$ {shlex.join(run_command)}", flush=True)
        result = subprocess.run(
            run_command,
            cwd=root,
            check=False,
            env=environment,
        )
        transcripts.append(
            f"$ {shlex.join(run_command)}\nexit code: {result.returncode}"
        )
        escalate = needs_full_check_fallback(
            command, result.returncode, junit_path, scope_dirs, root
        )
        if escalate and result.returncode == 0:
            transcripts.append(
                "fast-lane evidence incomplete: a scope owner contributed no "
                + "executed case; escalating to the full check"
            )
        if junit_path is not None:
            junit_path.unlink(missing_ok=True)
        if escalate:
            fallback = ["task", "check"]
            print(f"$ {shlex.join(fallback)}", flush=True)
            fallback_result = subprocess.run(
                fallback,
                cwd=root,
                check=False,
                env=environment,
            )
            transcripts.append(
                f"$ {shlex.join(fallback)}\nexit code: {fallback_result.returncode}"
            )
            if fallback_result.returncode != 0:
                return VerificationResult(
                    False, "\n\n".join(transcripts)[-MAX_FEEDBACK:]
                )
            continue
        if result.returncode != 0:
            return VerificationResult(False, "\n\n".join(transcripts)[-MAX_FEEDBACK:])
    return VerificationResult(True, "\n\n".join(transcripts)[-MAX_FEEDBACK:])


def verification_decision(
    root: Path,
    paths: Sequence[str],
    verifier: Callable[
        [Path, str, Sequence[str]], VerificationResult
    ] = run_verification,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Block policy violations, enforce the lease, then run the scope ladder."""
    violations = forbidden_package_manager_paths(root)
    if violations:
        reason = (
            "Bun-only repository policy failed; remove forbidden package-manager "
            + f"files: {', '.join(violations)}"
        )
        return {"decision": "block", "reason": reason[-MAX_FEEDBACK:]}
    if not paths:
        return {}
    lease_decision = authorize_paths(root, paths, now=now)
    if not lease_decision.allowed:
        return {
            "decision": "block",
            "reason": lease_decision.reason[-MAX_FEEDBACK:],
        }
    level = classify_diff(paths, root=root)
    result = verifier(root, level, paths)
    if result.ok:
        return {}
    reason = (
        f"Changed-scope verification ({level}) failed. Fix it and retry.\n\n"
        + f"{result.summary}"
    )
    return {"decision": "block", "reason": reason[-MAX_FEEDBACK:]}


def _capture_failure(error: Exception) -> int:
    print(f"Harness change capture failed closed: {error}"[-MAX_FEEDBACK:])
    return 1


def _run_check_changed(root: Path, paths: Sequence[str], *, full: bool = False) -> int:
    verifier = run_verification if full else run_affected_verification
    response = verification_decision(root, paths, verifier=verifier)
    if response.get("decision") == "block":
        print(response["reason"])
        return 1
    print(
        "Changed-scope verification passed; no pending changes."
        if not paths
        else "Changed-scope verification passed."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--event",
        choices=("check-changed",),
        default="check-changed",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="run the whole ladder instead of the tests a change can reach",
    )
    args = parser.parse_args(argv)
    try:
        root = git_root(Path.cwd())
        return _run_check_changed(root, changed_paths(root), full=args.full)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        return _capture_failure(error)


if __name__ == "__main__":
    raise SystemExit(main())
