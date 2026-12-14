"""Tests for local fail-closed coverage gate (line, branch, critical, patch)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tooling.quality import coverage_gate as cg

_GIT = shutil.which("git") or "git"
_RISK = "packages/risk/src/ditto_risk/m.py"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run([_GIT, *args], cwd=cwd, check=True, capture_output=True)  # noqa: S603


def _write_backend(
    path: Path, *, cov: int = 90, stmts: int = 100, cb: int = 80, nb: int = 100
) -> Path:
    files = {
        _RISK: {
            "summary": {"covered_lines": cov, "num_statements": stmts},
            "executed_lines": list(range(1, cov + 1)),
            "missing_lines": list(range(cov + 1, stmts + 1)),
        }
    }
    data = {
        "totals": {
            "covered_lines": cov,
            "num_statements": stmts,
            "covered_branches": cb,
            "num_branches": nb,
        },
        "files": files,
    }
    path.write_text(json.dumps(data), "utf-8")
    return path


def _write_web(path: Path, root: Path, covered: int, total: int) -> Path:
    smap = {str(i): {"start": {"line": i + 1}} for i in range(total)}
    s = {str(i): (1 if i < covered else 0) for i in range(total)}
    path.write_text(
        json.dumps({str(root / "apps/web/src/app.ts"): {"statementMap": smap, "s": s}}),
        "utf-8",
    )
    return path


def test_ignored_paths_normalization_and_diff_parsing(tmp_path: Path) -> None:
    for p in (
        "tests/test_x.py",
        "packages/a/tests/unit/test_y.py",
        "conftest.py",
        "apps/web/src/api/generated/schema.d.ts",
        "apps/web/src/routeTree.gen.ts",
        "apps/web/src/main.tsx",
        "apps/web/src/a.test.tsx",
    ):
        assert cg.is_ignored_path(p), p
    assert not cg.is_ignored_path(_RISK)
    assert not cg.is_ignored_path("apps/web/src/app.ts")
    assert (
        cg.normalize_repo_path("/other/apps/web/src/x.ts", tmp_path)
        == "apps/web/src/x.ts"
    )
    diff = (
        f"diff --git a/{_RISK} b/{_RISK}\n--- a/{_RISK}\n+++ b/{_RISK}\n"
        "@@ -1,0 +1,2 @@\n++++ fake header\n+x = 1\n"
    )
    assert cg.parse_unified_diff(diff) == {_RISK: {1, 2}}


def test_floors_merge_base_diff_and_fail_closed_cli(tmp_path: Path) -> None:
    base = tmp_path / "baseline.json"
    base.write_text('{"backend_branch_pct": 80.0}', "utf-8")
    ok_be, ok_web = (
        _write_backend(tmp_path / "be_ok.json"),
        _write_web(tmp_path / "web_ok.json", tmp_path, 9, 10),
    )
    diff = {_RISK: set(range(82, 92)), "apps/web/src/app.ts": set(range(1, 11))}
    rep = cg.evaluate_gate(
        root=tmp_path,
        backend_json=ok_be,
        web_json=ok_web,
        branch_baseline=base,
        diff_lines=diff,
    )
    assert rep.passed
    assert [c.name for c in rep.checks] == [
        "backend-line",
        "backend-branch",
        "backend-critical",
        "backend-patch",
        "web-patch",
    ]

    bad_be = _write_backend(tmp_path / "be_bad.json", cov=89, cb=79)
    bad = cg.evaluate_gate(
        root=tmp_path,
        backend_json=bad_be,
        web_json=_write_web(tmp_path / "wb.json", tmp_path, 8, 10),
        branch_baseline=base,
        diff_lines=diff,
    )
    assert not bad.passed
    assert all(not c.passed for c in bad.checks)
    assert cg.evaluate_gate(
        root=tmp_path, backend_json=ok_be, diff_lines={_RISK: {999}}
    ).passed
    miss = cg.evaluate_gate(
        root=tmp_path,
        backend_json=ok_be,
        diff_lines={"packages/risk/src/ditto_risk/new.py": {1}},
    )
    assert not miss.passed
    assert any("missing" in u for c in miss.checks for u in c.uncovered)

    for a in (
        ("init", "-q", "-b", "main"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _git(tmp_path, *a)
    for fn, body, msg, br in (
        ("a.py", "x=1\n", "base", None),
        ("feat.py", "y=2\n", "feat", "feat"),
        ("main_only.py", "z=3\n", "main", "main"),
    ):
        if br == "feat":
            _git(tmp_path, "checkout", "-qb", "feat")
        elif br == "main":
            _git(tmp_path, "checkout", "-q", "main")
        (tmp_path / fn).write_text(body, "utf-8")
        _git(tmp_path, "add", ".")
        _git(tmp_path, "commit", "-qm", msg)
    _git(tmp_path, "checkout", "-q", "feat")
    assert cg.collect_diff_lines("main", tmp_path) == {"feat.py": {1}}

    with pytest.raises(cg.CoverageGateError):
        cg.evaluate_gate(root=tmp_path)
    with pytest.raises(cg.CoverageGateError):
        cg.evaluate_gate(
            root=tmp_path,
            backend_json=_write_backend(tmp_path / "z.json", cov=0, stmts=0),
        )
    corrupt = tmp_path / "bad.json"
    corrupt.write_text("{bad", "utf-8")
    assert cg.main(["--backend-json", str(corrupt)]) == 1
    assert cg.main(["--backend-json", str(ok_be), "--root", str(tmp_path)]) == 0
    with pytest.raises(cg.CoverageGateError):
        cg.evaluate_gate(root=tmp_path, backend_json=ok_be, base="")
    assert (
        cg.main(["--backend-json", str(ok_be), "--root", str(tmp_path), "--base", ""])
        == 1
    )
