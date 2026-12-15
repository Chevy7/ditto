"""Replay merged commits through the unified tach impact graph (ADR 0011)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Literal, NamedTuple

from tooling.agent_harness import impact_scope
from tooling.agent_harness.policy import classify_diff, git_root, is_prose_path
from tooling.agent_harness.runner import _git_out, affected_plan

ReplayCategory = Literal["affected_verified", "full_complete", "incomplete_escalated"]


class ReplayRow(NamedTuple):
    sha: str
    subject: str
    level: str
    changed_tests: list[str]
    selected_tests: int | None
    unreached: list[str]
    category: ReplayCategory = "affected_verified"
    incomplete_reason: str = ""


def _clean_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _stage_historical_prose(root: Path, sha: str, paths: list[str], tree: Path) -> None:
    """Populate a lightweight git index in `tree` with historical prose file modes."""
    prose = [p for p in paths if is_prose_path(p)]
    if not prose:
        return
    git_env = _clean_git_env()
    subprocess.run(
        ["git", "init", "-q"],
        cwd=tree,
        env=git_env,
        check=True,
        capture_output=True,
    )
    listed = subprocess.run(
        ["git", "ls-tree", "-r", "-z", sha, "--", *prose],
        cwd=root,
        env=git_env,
        check=True,
        capture_output=True,
    )
    staged: list[str] = []
    for raw_entry in listed.stdout.split(b"\0"):
        if not raw_entry or b"\t" not in raw_entry:
            continue
        header, rel_bytes = raw_entry.split(b"\t", 1)
        mode = header.split(b" ", 1)[0].decode("ascii")
        rel = rel_bytes.decode("utf-8")
        rel_path = Path(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            continue
        blob = subprocess.check_output(
            ["git", "show", f"{sha}:{rel}"], cwd=root, env=git_env
        )
        dst = tree / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        if mode == "120000":
            dst.symlink_to(blob.decode("utf-8", errors="surrogateescape"))
        else:
            dst.write_bytes(blob)
            dst.chmod(0o755 if mode == "100755" else 0o644)
        staged.append(rel)
    if staged:
        subprocess.run(
            ["git", "-c", "core.filemode=true", "add", "-f", "--", *staged],
            cwd=tree,
            env=git_env,
            check=True,
            capture_output=True,
        )


def _replay_commit(root: Path, sha: str, paths: list[str], scratch: Path) -> ReplayRow:
    tree, archive = scratch / sha, scratch / "tree.tar"
    tree.mkdir()
    names = (*impact_scope.SCAN_ROOTS, "conftest.py", "tach.toml")
    roots = _git_out(root, "ls-tree", "--name-only", sha, "--", *names)
    subprocess.run(
        ["git", "archive", f"--output={archive}", sha, *roots],
        cwd=root,
        env=_clean_git_env(),
        check=True,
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
    _stage_historical_prose(root, sha, paths, tree)
    graph = impact_scope.load_module_graph(tree)
    level = classify_diff(paths, root=tree)
    plan = affected_plan(level, paths, root=tree, graph=graph)
    src = [
        p
        for p in paths
        if not impact_scope.is_test_path(p)
        and not p.startswith("tests/")
        and (p.endswith(".py") or p.startswith(("packages/", "apps/backend/")))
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
    category: ReplayCategory
    if sel.incomplete:
        category = "incomplete_escalated"
        selected_tests: int | None = None
        unr: list[str] = []
        inc_reason = sel.reason
    elif plan is not None:
        category = "affected_verified"
        selected_tests = len(plan.selected)
        unr = [p for p in tests if p not in reached]
        inc_reason = ""
    else:
        category = "full_complete"
        selected_tests = None
        unr = [p for p in tests if p not in reached]
        inc_reason = ""
    return ReplayRow(
        sha[:9], subj, level, tests, selected_tests, unr, category, inc_reason
    )


def replay(root: Path, since: str | None = None, limit: int = 30) -> list[ReplayRow]:
    if limit <= 0:
        return []
    rows: list[ReplayRow] = []
    rev_args = (
        ("rev-list", "--first-parent", "--min-parents=1", f"{since}..HEAD")
        if since
        else ("rev-list", "--first-parent", "--min-parents=1", "HEAD")
    )
    with tempfile.TemporaryDirectory() as td:
        scratch = Path(td)
        for sha in _git_out(root, *rev_args):
            paths = impact_scope.diff_paths(root, f"{sha}^", sha)
            if any(impact_scope.is_production_source(p) for p in paths):
                rows.append(_replay_commit(root, sha, paths, scratch))
            if len(rows) == limit:
                break
    rows.reverse()
    return rows


def summarize(rows: list[ReplayRow]) -> dict[str, Any]:
    """Compute honest 3-way split stats excluding incomplete rows from denominators."""
    aff_rows = [r for r in rows if r.category == "affected_verified"]
    full_rows = [r for r in rows if r.category == "full_complete"]
    inc_rows = [r for r in rows if r.category == "incomplete_escalated"]
    aff_sel = sorted(r.selected_tests for r in aff_rows if r.selected_tests is not None)
    aff_chg = sum(len(r.changed_tests) for r in aff_rows)
    aff_unr = sum(len(r.unreached) for r in aff_rows)
    full_chg = sum(len(r.changed_tests) for r in full_rows)
    full_unr = sum(len(r.unreached) for r in full_rows)
    inc_chg = sum(len(r.changed_tests) for r in inc_rows)
    return {
        "replayed": len(rows),
        "affected_verified": {
            "commits": len(aff_rows),
            "changed_tests": aff_chg,
            "unreached_tests": aff_unr,
            "selected_min": aff_sel[0] if aff_sel else None,
            "selected_median": aff_sel[len(aff_sel) // 2] if aff_sel else None,
            "selected_max": aff_sel[-1] if aff_sel else None,
        },
        "full_complete": {
            "commits": len(full_rows),
            "changed_tests": full_chg,
            "unreached_tests": full_unr,
        },
        "incomplete_escalated": {
            "commits": len(inc_rows),
            "changed_tests_excluded": inc_chg,
        },
        "verified_total": {
            "commits": len(aff_rows) + len(full_rows),
            "changed_tests": aff_chg + full_chg,
            "unreached_tests": aff_unr + full_unr,
        },
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--since", default=None)
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--format", choices=("text", "json"), default="text")
    a = p.parse_args(argv)
    if a.limit < 1:
        p.error("--limit must be >= 1")
    rows = replay(git_root(), a.since, a.limit)
    stats = summarize(rows)
    if a.format == "json":
        payload = {
            "rows": [r._asdict() for r in rows],
            "summary": stats,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for r in rows:
            ps = (
                "full gate" if r.selected_tests is None else f"{r.selected_tests} files"
            )
            tc = len(r.changed_tests)
            if r.category == "incomplete_escalated":
                unr_s = f"unreached N/A (incomplete: {r.incomplete_reason})"
            else:
                unr_s = f"unreached {len(r.unreached)}"
            print(
                f"{r.sha}  {r.level:<12} {ps:<15} {r.category:<21} "
                f"tests {tc}, {unr_s}  {r.subject}"
            )
            for path in r.unreached:
                print(f"    unreached: {path}")
        aff_s = stats["affected_verified"]
        full_s = stats["full_complete"]
        inc_s = stats["incomplete_escalated"]
        spread = (
            f"min {aff_s['selected_min']} / median {aff_s['selected_median']} "
            f"/ max {aff_s['selected_max']}"
            if aff_s["selected_min"] is not None
            else "no affected plan"
        )
        print(
            f"replayed {stats['replayed']}: "
            f"{aff_s['commits']} affected_verified, "
            f"{full_s['commits']} full_complete, "
            f"{inc_s['commits']} incomplete_escalated; {spread}"
        )
        aff_u, aff_c = aff_s["unreached_tests"], aff_s["changed_tests"]
        full_u, full_c = full_s["unreached_tests"], full_s["changed_tests"]
        inc_ex = inc_s["changed_tests_excluded"]
        print(
            f"unreached: affected_verified {aff_u}/{aff_c}, "
            f"full_complete {full_u}/{full_c}, "
            f"incomplete_escalated N/A ({inc_ex} tests excluded)"
        )
    return int(bool(stats["verified_total"]["unreached_tests"]))


if __name__ == "__main__":
    raise SystemExit(main())
