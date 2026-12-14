"""Replay merged commits through the unified tach impact graph (ADR 0011)."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import NamedTuple

from tooling.agent_harness import impact_scope
from tooling.agent_harness.policy import classify_diff, git_root
from tooling.agent_harness.runner import _git_out, affected_plan


class ReplayRow(NamedTuple):
    sha: str
    subject: str
    level: str
    changed_tests: list[str]
    selected_tests: int | None
    unreached: list[str]


def _replay_commit(root: Path, sha: str, paths: list[str], scratch: Path) -> ReplayRow:
    tree, archive = scratch / sha, scratch / "tree.tar"
    tree.mkdir()
    names = (*impact_scope.SCAN_ROOTS, "conftest.py", "tach.toml")
    roots = _git_out(root, "ls-tree", "--name-only", sha, "--", *names)
    subprocess.run(
        ["git", "archive", f"--output={archive}", sha, *roots], cwd=root, check=True
    )
    with tarfile.open(archive) as tar:
        tar.extractall(tree, filter="data")
    archive.unlink()
    for p in (
        *tree.glob("packages/*/pyproject.toml"),
        tree / "apps/backend/pyproject.toml",
    ):
        p.unlink(missing_ok=True)
    if not (tree / "tach.toml").is_file() and (root / "tach.toml").is_file():
        shutil.copy2(root / "tach.toml", tree / "tach.toml")
    graph = impact_scope.load_module_graph(tree)
    level = classify_diff(paths, root=root)
    plan = affected_plan(level, paths, root=tree, graph=graph, worktree=root)
    src = [
        p
        for p in paths
        if p.endswith(".py")
        and not impact_scope.is_test_path(p)
        and not p.startswith("tests/")
    ]
    sel = impact_scope.select_affected_tests(graph, src)
    reached = set(sel.selected) | set(sel.tooling_selected)
    shutil.rmtree(tree)
    kept = _git_out(
        root, "diff", "--name-only", "--no-renames", "--diff-filter=d", f"{sha}^", sha
    )
    tests = [
        p
        for p in kept
        if impact_scope.is_test_path(p)
        and not p.startswith("tests/")
        and (plan is not None or not p.startswith("tooling/"))
    ]
    subj = _git_out(root, "log", "-1", "--format=%s", sha)[0][:72]
    unr = [] if sel.incomplete else [p for p in tests if p not in reached]
    return ReplayRow(
        sha[:9], subj, level, tests, None if plan is None else len(plan.selected), unr
    )


def replay(root: Path, since: str, limit: int) -> list[ReplayRow]:
    rows: list[ReplayRow] = []
    with tempfile.TemporaryDirectory() as td:
        scratch = Path(td)
        for sha in _git_out(root, "rev-list", "--first-parent", f"{since}..HEAD"):
            paths = impact_scope.diff_paths(root, f"{sha}^", sha)
            if any(impact_scope.is_production_source(p) for p in paths):
                rows.append(_replay_commit(root, sha, paths, scratch))
            if len(rows) == limit:
                break
    rows.reverse()
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--since", required=True)
    p.add_argument("--limit", type=int, default=30)
    a = p.parse_args(argv)
    rows = replay(git_root(), a.since, a.limit)
    for r in rows:
        ps = "full gate" if r.selected_tests is None else f"{r.selected_tests} files"
        tc, uc = len(r.changed_tests), len(r.unreached)
        print(
            f"{r.sha}  {r.level:<12} {ps:<15} tests {tc}, unreached {uc}  {r.subject}"
        )
        for path in r.unreached:
            print(f"    unreached: {path}")
    aff = sorted(r.selected_tests for r in rows if r.selected_tests is not None)
    spread = (
        f"min {aff[0]} / median {aff[len(aff) // 2]} / max {aff[-1]}"
        if aff
        else "no affected plan"
    )
    unr = sum(len(r.unreached) for r in rows)
    chg = sum(len(r.changed_tests) for r in rows)
    nr, na = len(rows), len(aff)
    print(f"replayed {nr}: {na} aff, {nr - na} full; {spread}; unreached {unr}/{chg}")
    return int(bool(unr))


if __name__ == "__main__":
    raise SystemExit(main())
