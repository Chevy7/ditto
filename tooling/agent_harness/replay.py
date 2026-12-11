"""Replay merged commits through the affected ladder (ADR 0011 acceptance).

    python -m tooling.agent_harness.replay --since <sha> [--limit N]

Each of the newest ``limit`` first-parent commits after ``since`` that changed
backend production source is planned at its own tree. What is checked is what
the import graph alone reaches: the ladder always runs a test that changed
together with the source, so a test its author changed is compared with a
selection made from the source changes only. A test the graph does not reach
would have been skipped had it been left as it was. Each is reported, and the
exit code is 1 when there are any.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from tooling.agent_harness import module_graph
from tooling.agent_harness.impact_scope import diff_paths
from tooling.agent_harness.policy import classify_diff
from tooling.agent_harness.runner import affected_plan


@dataclass(frozen=True)
class ReplayRow:
    """One merged commit as the affected ladder would have planned it."""

    sha: str
    subject: str
    level: str
    # test files the commit changed; the system journey is owed as a whole
    changed_tests: list[str]
    # None: the change keeps the full gate
    selected_tests: int | None
    # changed tests the import graph does not reach from the source changes
    unreached: list[str]


def _git(root: Path, *arguments: str) -> list[str]:
    output = subprocess.check_output(
        ["git", *arguments], cwd=root, text=True, encoding="utf-8"
    )
    return output.splitlines()


def _extract(root: Path, sha: str, scratch: Path, tree: Path) -> None:
    """Unpack a commit's Python trees, asking only for the ones it has."""
    roots = _git(
        root,
        "ls-tree",
        "--name-only",
        sha,
        "--",
        *module_graph.SCAN_ROOTS,
        "apps/backend/pyproject.toml",
    )
    archive = scratch / "tree.tar"
    subprocess.run(
        ["git", "archive", f"--output={archive}", sha, *roots],
        cwd=root,
        check=True,
    )
    with tarfile.open(archive) as tar:
        tar.extractall(tree, filter="data")
    archive.unlink()


def _replay_commit(
    root: Path, sha: str, paths: list[str], scratch: Path, cache: Path
) -> ReplayRow:
    tree = scratch / "tree"
    tree.mkdir()
    _extract(root, sha, scratch, tree)
    graph = module_graph.load_module_graph(tree, cache=cache)
    level = classify_diff(paths, root=root)
    plan = affected_plan(level, paths, root=tree, graph=graph, worktree=root)
    source = [
        path
        for path in paths
        if path.endswith(".py")
        and not module_graph.is_test_path(path)
        and not path.startswith("tests/")
    ]
    reached = set(module_graph.select_affected_tests(graph, source).selected)
    shutil.rmtree(tree)
    kept = _git(
        root, "diff", "--name-only", "--no-renames", "--diff-filter=d", f"{sha}^", sha
    )
    tests = [
        path
        for path in kept
        if module_graph.is_test_path(path) and not path.startswith("tests/")
    ]
    return ReplayRow(
        sha=sha[:9],
        subject=_git(root, "log", "-1", "--format=%s", sha)[0][:72],
        level=level,
        changed_tests=tests,
        selected_tests=None if plan is None else len(plan.selected),
        unreached=[path for path in tests if path not in reached],
    )


def replay(root: Path, since: str, limit: int) -> list[ReplayRow]:
    """Replay the newest ``limit`` merged commits after ``since``, oldest first."""
    rows: list[ReplayRow] = []
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        cache = scratch / "module-graph.json"
        for sha in _git(root, "rev-list", "--first-parent", f"{since}..HEAD"):
            paths = diff_paths(root, f"{sha}^", sha)
            if any(module_graph.is_production_source(path) for path in paths):
                rows.append(_replay_commit(root, sha, paths, scratch, cache))
            if len(rows) == limit:
                break
    rows.reverse()
    return rows


def _print_replay(rows: list[ReplayRow]) -> int:
    for row in rows:
        plan = (
            "full gate"
            if row.selected_tests is None
            else f"{row.selected_tests} test files"
        )
        print(
            f"{row.sha}  {row.level:<12} {plan:<15} tests changed "
            + f"{len(row.changed_tests)}, unreached {len(row.unreached)}  "
            + f"{row.subject}"
        )
        for path in row.unreached:
            print(f"    unreached: {path}")
    affected = sorted(
        row.selected_tests for row in rows if row.selected_tests is not None
    )
    spread = (
        f"selected files min {affected[0]} / median "
        + f"{affected[len(affected) // 2]} / max {affected[-1]}"
        if affected
        else "no affected plan"
    )
    unreached = sum(len(row.unreached) for row in rows)
    changed = sum(len(row.changed_tests) for row in rows)
    print(
        f"replayed {len(rows)} commits: {len(affected)} affected, "
        + f"{len(rows) - len(affected)} full gate; {spread}; "
        + f"of {changed} changed test files the import graph does not reach "
        + f"{unreached}"
    )
    return 1 if unreached else 0


def main(argv: list[str] | None = None) -> int:
    """Print the replay table; exit 1 when the graph misses a changed test."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", required=True)
    parser.add_argument("--limit", type=int, default=30)
    arguments = parser.parse_args(argv)
    root = Path(
        subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"], text=True
        ).strip()
    ).resolve()
    return _print_replay(replay(root, arguments.since, arguments.limit))


if __name__ == "__main__":
    raise SystemExit(main())
