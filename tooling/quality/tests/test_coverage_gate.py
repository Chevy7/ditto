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
    # Even on passing patch checks (>=90%), uncovered patch lines are surfaced as hints
    be_patch = next(c for c in rep.checks if c.name == "backend-patch")
    assert be_patch.uncovered == ()
    assert be_patch.hints == (f"{_RISK}:91",)
    web_patch = next(c for c in rep.checks if c.name == "web-patch")
    assert web_patch.uncovered == ()
    assert web_patch.hints == ("apps/web/src/app.ts:10",)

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


def test_coverage_gate_policy_matches_codecov_and_vitest_config() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    codecov = (repo_root / ".github/codecov.yml").read_text(encoding="utf-8")
    vitest = (repo_root / "apps/web/vitest.config.ts").read_text(encoding="utf-8")
    scope = (repo_root / "apps/web/vitest-coverage-scope.mjs").read_text(
        encoding="utf-8"
    )
    for prefix in cg.CRITICAL_PREFIXES:
        assert prefix in codecov
    assert 'WEB_COVERAGE_INCLUDE = ["src/**/*.{ts,tsx}"]' in scope
    assert "include: WEB_COVERAGE_INCLUDE" in vitest
    assert cg._WEB_EXTS == (".ts", ".tsx")
    for ignored in (
        "packages/risk/tests/test_x.py",
        "conftest.py",
        "apps/web/src/api/generated/schema.d.ts",
        "apps/web/src/routeTree.gen.ts",
        "apps/web/src/api/generated-api-paths.type-test.ts",
    ):
        assert cg.is_ignored_path(ignored)


def test_pr_merge_head_parent_prevents_base_drift_dilution(tmp_path: Path) -> None:
    """When main advances M1->M2 before merge commit, HEAD^1 isolates PR patch."""
    for a in (
        ("init", "-q", "-b", "main"),
        ("config", "user.name", "Test"),
        ("config", "user.email", "test@example.invalid"),
    ):
        _git(tmp_path, *a)
    main_file = tmp_path / "packages/risk/src/ditto_risk/main_mod.py"
    pr_file = tmp_path / "packages/risk/src/ditto_risk/pr_mod.py"
    main_file.parent.mkdir(parents=True)
    main_file.write_text("base = 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "m1")
    m1 = subprocess.check_output(  # noqa: S603
        [_GIT, "rev-parse", "HEAD"], cwd=tmp_path, text=True
    ).strip()

    # PR branch adds 5 uncovered lines.
    _git(tmp_path, "checkout", "-qb", "pr")
    pr_file.write_text("".join(f"p{i} = {i}\n" for i in range(1, 6)), encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "pr untested")

    # Concurrently main advances to M2 with 100 covered lines.
    _git(tmp_path, "checkout", "-q", "main")
    main_file.write_text(
        "base = 1\n" + "".join(f"m{i} = {i}\n" for i in range(2, 102)),
        encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "m2 covered")
    _git(tmp_path, "merge", "--no-ff", "pr", "-m", "merge pr")

    cov_path = tmp_path / "coverage.json"
    cov_path.write_text(
        json.dumps(
            {
                "totals": {
                    "covered_lines": 101,
                    "num_statements": 106,
                    "covered_branches": 90,
                    "num_branches": 100,
                },
                "files": {
                    "packages/risk/src/ditto_risk/main_mod.py": {
                        "executed_lines": list(range(1, 102)),
                        "missing_lines": [],
                        "summary": {"covered_lines": 101, "num_statements": 101},
                    },
                    "packages/risk/src/ditto_risk/pr_mod.py": {
                        "executed_lines": [],
                        "missing_lines": [1, 2, 3, 4, 5],
                        "summary": {"covered_lines": 0, "num_statements": 5},
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    drifted = cg.evaluate_gate(root=tmp_path, backend_json=cov_path, base=m1)
    assert next(c for c in drifted.checks if c.name == "backend-patch").passed

    exact = cg.evaluate_gate(root=tmp_path, backend_json=cov_path, base="HEAD^1")
    patch_check = next(c for c in exact.checks if c.name == "backend-patch")
    assert not patch_check.passed
    assert "0.00% (0/5)" in patch_check.summary


def test_normalize_repo_path_preserves_leading_dot_directories(tmp_path: Path) -> None:
    assert (
        cg.normalize_repo_path(".github/workflows/ci.yml", tmp_path)
        == ".github/workflows/ci.yml"
    )
    assert (
        cg.normalize_repo_path("./.github/workflows/ci.yml", tmp_path)
        == ".github/workflows/ci.yml"
    )
    assert (
        cg.normalize_repo_path("././packages/risk/src/limits.py", tmp_path)
        == "packages/risk/src/limits.py"
    )
    assert (
        cg.normalize_repo_path(".//packages/risk/src/limits.py", tmp_path)
        == "packages/risk/src/limits.py"
    )
    assert cg.is_ignored_path(".github/workflows/ci.yml") is False


def test_patch_branch_hints_printed_on_both_pass_and_fail_and_web(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Backend failing patch and Web patch both print actionable branch hints."""
    be_cov = tmp_path / "be.json"
    be_cov.write_text(
        json.dumps(
            {
                "totals": {
                    "covered_lines": 95,
                    "num_statements": 100,
                    "covered_branches": 90,
                    "num_branches": 100,
                },
                "files": {
                    _RISK: {
                        "executed_lines": [1, 2],
                        "missing_lines": [3, 4],
                        "missing_branches": [[2, 5]],
                        "summary": {"covered_lines": 95, "num_statements": 100},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    web_path = "apps/web/src/features/system/sample.ts"
    web_cov = tmp_path / "web.json"
    web_cov.write_text(
        json.dumps(
            {
                web_path: {
                    "statementMap": {"0": {"start": {"line": 10}}},
                    "s": {"0": 1},
                    "branchMap": {"0": {"loc": {"start": {"line": 10}}}},
                    "b": {"0": [1, 0]},
                }
            }
        ),
        encoding="utf-8",
    )
    rep = cg.evaluate_gate(
        root=tmp_path,
        backend_json=be_cov,
        web_json=web_cov,
        diff_lines={_RISK: {1, 2, 3, 4}, web_path: {10}},
    )
    be_patch = next(c for c in rep.checks if c.name == "backend-patch")
    assert not be_patch.passed
    assert any("uncovered branch -> 5" in h for h in be_patch.hints)
    web_patch = next(c for c in rep.checks if c.name == "web-patch")
    assert web_patch.passed
    assert any("uncovered branch arms [1]" in h for h in web_patch.hints)

    # Also verify CLI prints extra branch hints even when backend-patch fails
    for a in (
        ("init", "-q", "-b", "main"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _git(tmp_path, *a)
    src = tmp_path / _RISK
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("a = 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    src.write_text("a = 1\nif a:\n    b = 2\n    c = 3\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "patch")
    rc = cg.main(
        ["--backend-json", str(be_cov), "--root", str(tmp_path), "--base", "HEAD~1"]
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "uncovered (backend-patch)" in out
    assert "patch uncovered hint (backend-patch)" in out
    assert "uncovered branch -> 5" in out


def test_local_patch_coverage_preview_delta_unmeasured_and_working_tree_diff(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """E2 worked example: 16/20 covered -> 80% < 90%, need >= 2 more lines."""
    cov_path = tmp_path / "partial.json"
    cov_path.write_text(
        json.dumps(
            {
                "totals": {
                    "covered_lines": 16,
                    "num_statements": 20,
                    "covered_branches": 8,
                    "num_branches": 10,
                },
                "files": {
                    _RISK: {
                        "executed_lines": list(range(1, 17)),
                        "missing_lines": [17, 18, 19, 20],
                        "missing_branches": [[16, 17]],
                        "summary": {"covered_lines": 16, "num_statements": 20},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    diff = {
        _RISK: set(range(1, 21)),
        "packages/risk/src/ditto_risk/untouched_by_subset.py": {1, 2},
    }
    preview = cg.evaluate_local_patch_preview(
        root=tmp_path, backend_json=cov_path, diff_lines=diff, floor=0.90
    )
    assert preview.executable_lines == 20
    assert preview.covered_lines == 16
    assert preview.lines_needed_for_floor == 2
    assert preview.below_floor is True
    assert preview.uncovered_lines == (
        f"{_RISK}:17",
        f"{_RISK}:18",
        f"{_RISK}:19",
        f"{_RISK}:20",
    )
    assert preview.unmeasured_files == (
        "packages/risk/src/ditto_risk/untouched_by_subset.py",
    )
    rendered = cg.format_local_patch_preview(preview)
    assert "80.00% (16/20)" in rendered
    assert "2 more line" in rendered
    assert "untouched_by_subset.py" in rendered

    # Once 18/20 lines are covered (and no unmeasured files), warning clears.
    cov_ok = tmp_path / "partial_ok.json"
    cov_ok.write_text(
        json.dumps(
            {
                "totals": {"covered_lines": 18, "num_statements": 20},
                "files": {
                    _RISK: {
                        "executed_lines": list(range(1, 19)),
                        "missing_lines": [19, 20],
                        "summary": {"covered_lines": 18, "num_statements": 20},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    ok_prev = cg.evaluate_local_patch_preview(
        root=tmp_path,
        backend_json=cov_ok,
        diff_lines={_RISK: set(range(1, 21))},
        floor=0.90,
    )
    assert ok_prev.lines_needed_for_floor == 0
    assert ok_prev.below_floor is False

    # collect_working_tree_diff_lines captures uncommitted edits and untracked files,
    # and --preview-patch CLI exits 0 (advisory early warning, non-blocking).
    for a in (
        ("init", "-q", "-b", "main"),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _git(tmp_path, *a)
    src = tmp_path / _RISK
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    src.write_text("\n".join(f"v{i} = {i}" for i in range(1, 21)) + "\n", "utf-8")
    untracked = tmp_path / "packages/risk/src/ditto_risk/new_file.py"
    untracked.write_text("a = 1\nb = 2\n", encoding="utf-8")

    wt_diff = cg.collect_working_tree_diff_lines("main", tmp_path)
    assert _RISK in wt_diff
    assert wt_diff["packages/risk/src/ditto_risk/new_file.py"] == {1, 2}

    rc = cg.main(
        [
            "--preview-patch",
            "--backend-json",
            str(cov_path),
            "--root",
            str(tmp_path),
            "--base",
            "main",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "[patch-coverage-preview]" in out
    assert "WARN" in out
    assert "new_file.py" in out

    # 1. diff.mnemonicPrefix=true must NOT drop tracked edits.
    _git(tmp_path, "config", "diff.mnemonicPrefix", "true")
    mn_diff = cg.collect_working_tree_diff_lines("main", tmp_path)
    assert _RISK in mn_diff
    assert mn_diff["packages/risk/src/ditto_risk/new_file.py"] == {1, 2}

    # 2. Subdirectory --root resolves repo-root-relative tracked & untracked paths.
    subdir = tmp_path / "packages/risk"
    rc_sub = cg.main(
        [
            "--preview-patch",
            "--backend-json",
            str(cov_path),
            "--root",
            str(subdir),
            "--base",
            "main",
        ]
    )
    assert rc_sub == 0
    sub_out = capsys.readouterr().out
    assert "80.00% (16/20)" in sub_out
    assert "new_file.py" in sub_out

    # 3. Unmeasured-only preview (0/0 executable lines) must NOT render '>= 90.00%'.
    only_unm = cg.evaluate_local_patch_preview(
        root=tmp_path,
        backend_json=cov_path,
        diff_lines={"packages/risk/src/ditto_risk/untouched.py": {1, 2}},
    )
    unm_text = cg.format_local_patch_preview(only_unm)
    assert "unmeasured (0/0 executable lines measured" in unm_text
    assert ">=" not in unm_text

    # 4. Invalid --base fails closed with exit 1.
    assert (
        cg.main(
            [
                "--preview-patch",
                "--backend-json",
                str(cov_path),
                "--root",
                str(tmp_path),
                "--base",
                "nonexistent-ref-xyz",
            ]
        )
        == 1
    )
