"""Unit tests for the local stdlib coverage gate engine."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tooling.quality import coverage_gate


def _write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _backend_payload(
    *,
    covered_lines: int = 92,
    num_statements: int = 100,
    covered_branches: int = 85,
    num_branches: int = 100,
    critical_covered: int = 90,
    critical_statements: int = 100,
    extra_files: dict[str, object] | None = None,
) -> dict[str, object]:
    files: dict[str, object] = {
        "packages/risk/src/ditto_risk/limits.py": {
            "executed_lines": list(range(1, critical_covered + 1)),
            "missing_lines": list(range(critical_covered + 1, critical_statements + 1)),
            "summary": {
                "covered_lines": critical_covered,
                "num_statements": critical_statements,
            },
        },
        **(extra_files or {}),
    }
    return {
        "totals": {
            "covered_lines": covered_lines,
            "num_statements": num_statements,
            "covered_branches": covered_branches,
            "num_branches": num_branches,
        },
        "files": files,
    }


def _web_payload(
    root: Path, rel_path: str, hits_by_line: dict[int, int]
) -> dict[str, object]:
    statement_map: dict[str, object] = {}
    counts: dict[str, int] = {}
    for index, (line_no, hit_count) in enumerate(sorted(hits_by_line.items())):
        stmt_id = str(index)
        statement_map[stmt_id] = {
            "start": {"line": line_no, "column": 0},
            "end": {"line": line_no, "column": 10},
        }
        counts[stmt_id] = hit_count
    return {
        str(root / rel_path): {
            "path": str(root / rel_path),
            "statementMap": statement_map,
            "s": counts,
        }
    }


def test_backend_line_floor_rejects_below_threshold_and_passes_at_threshold(
    tmp_path: Path,
) -> None:
    low = _write_json(tmp_path / "low.json", _backend_payload(covered_lines=89))
    baseline = _write_json(tmp_path / "baseline.json", {"backend_branch_pct": 85.0})
    assert (
        coverage_gate.main(
            [
                "--root",
                str(tmp_path),
                "--backend-json",
                str(low),
                "--branch-baseline",
                str(baseline),
            ]
        )
        == 1
    )

    ok = _write_json(tmp_path / "ok.json", _backend_payload(covered_lines=90))
    assert (
        coverage_gate.main(
            [
                "--root",
                str(tmp_path),
                "--backend-json",
                str(ok),
                "--branch-baseline",
                str(baseline),
            ]
        )
        == 0
    )


def test_backend_branch_ratchet_rejects_regression(tmp_path: Path) -> None:
    data = _write_json(tmp_path / "cov.json", _backend_payload(covered_branches=84))
    baseline = _write_json(tmp_path / "baseline.json", {"backend_branch_pct": 84.5})
    report = coverage_gate.evaluate_gate(
        root=tmp_path,
        backend_json=data,
        branch_baseline=baseline,
    )
    assert not report.passed
    branch_check = next(c for c in report.checks if c.name == "backend-branch")
    assert not branch_check.passed


def test_backend_critical_floor_rejects_below_90_even_if_total_passes(
    tmp_path: Path,
) -> None:
    data = _write_json(
        tmp_path / "cov.json",
        _backend_payload(
            covered_lines=95,
            num_statements=100,
            critical_covered=89,
            critical_statements=100,
        ),
    )
    report = coverage_gate.evaluate_gate(root=tmp_path, backend_json=data)
    assert not report.passed
    critical = next(c for c in report.checks if c.name == "backend-critical")
    assert not critical.passed
    assert "packages/risk/src/ditto_risk/limits.py:90" in critical.uncovered


def test_backend_patch_rejects_89_pct_and_accepts_90_pct(tmp_path: Path) -> None:
    # 100 changed lines in a non-critical module: 89 covered -> fail; 90 -> pass.
    for covered_count, expected_pass in ((89, False), (90, True)):
        cov_path = _write_json(
            tmp_path / f"cov-{covered_count}.json",
            _backend_payload(
                extra_files={
                    "packages/platform/src/ditto_platform/helper.py": {
                        "executed_lines": list(range(1, covered_count + 1)),
                        "missing_lines": list(range(covered_count + 1, 101)),
                        "summary": {
                            "covered_lines": covered_count,
                            "num_statements": 100,
                        },
                    }
                }
            ),
        )
        report = coverage_gate.evaluate_gate(
            root=tmp_path,
            backend_json=cov_path,
            diff_lines={
                "packages/platform/src/ditto_platform/helper.py": set(range(1, 101))
            },
        )
        assert report.passed is expected_pass
        patch_check = next(c for c in report.checks if c.name == "backend-patch")
        if not expected_pass:
            assert (
                "packages/platform/src/ditto_platform/helper.py:90"
                in patch_check.uncovered
            )


def test_web_patch_rejects_89_pct_and_accepts_90_pct(tmp_path: Path) -> None:
    rel = "apps/web/src/features/markets/view.tsx"
    for covered_count, expected_pass in ((89, False), (90, True)):
        hits = {line: (1 if line <= covered_count else 0) for line in range(1, 101)}
        web_json = _write_json(
            tmp_path / f"web-{covered_count}.json",
            _web_payload(tmp_path, rel, hits),
        )
        report = coverage_gate.evaluate_gate(
            root=tmp_path,
            web_json=web_json,
            diff_lines={rel: set(range(1, 101))},
        )
        assert report.passed is expected_pass
        patch_check = next(c for c in report.checks if c.name == "web-patch")
        if not expected_pass:
            assert f"{rel}:90" in patch_check.uncovered


def test_comments_blank_lines_and_ignored_files_pass_with_zero_executable_lines(
    tmp_path: Path,
) -> None:
    cov_path = _write_json(tmp_path / "cov.json", _backend_payload())
    web_path = _write_json(
        tmp_path / "web.json",
        _web_payload(tmp_path, "apps/web/src/app.tsx", {1: 1, 2: 1}),
    )
    report = coverage_gate.evaluate_gate(
        root=tmp_path,
        backend_json=cov_path,
        web_json=web_path,
        diff_lines={
            "packages/risk/tests/test_limits.py": {1, 2, 3},
            "packages/risk/src/ditto_risk/limits.py": {999, 1000},  # comments/blanks
            "apps/web/src/api/generated/schema.d.ts": {1, 2},
            "apps/web/src/routeTree.gen.ts": {1},
            "apps/web/src/api/transport.type-test.ts": {1, 2},
            "apps/web/src/app.tsx": {99},  # comment/blank outside statementMap
        },
    )
    assert report.passed
    assert any(
        c.name == "backend-patch" and "0 executable lines" in c.summary
        for c in report.checks
    )
    assert any(
        c.name == "web-patch" and "0 executable lines" in c.summary
        for c in report.checks
    )


def _git(root: Path, *args: str) -> str:
    git_bin = shutil.which("git")
    assert git_bin is not None
    return subprocess.check_output(  # noqa: S603 - fixed git invocation in test
        [git_bin, *args], cwd=root, text=True
    ).strip()


def test_real_git_diff_end_to_end_patch_gate(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "Test")
    src = tmp_path / "packages/risk/src/ditto_risk/limits.py"
    src.parent.mkdir(parents=True)
    src.write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    base_sha = _git(tmp_path, "rev-parse", "HEAD")

    src.write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "head")

    cov = _write_json(
        tmp_path / "cov.json",
        {
            "totals": {
                "covered_lines": 99,
                "num_statements": 100,
                "covered_branches": 90,
                "num_branches": 100,
            },
            "files": {
                "packages/risk/src/ditto_risk/limits.py": {
                    "executed_lines": [1, 2],
                    "missing_lines": [3],
                    "summary": {"covered_lines": 99, "num_statements": 100},
                }
            },
        },
    )
    # Changed lines are 2 and 3; only line 2 is covered -> 50% < 90% -> FAIL.
    assert (
        coverage_gate.main(
            [
                "--root",
                str(tmp_path),
                "--backend-json",
                str(cov),
                "--base",
                base_sha,
            ]
        )
        == 1
    )


def test_missing_or_corrupt_inputs_fail_closed(tmp_path: Path) -> None:
    assert coverage_gate.main(["--root", str(tmp_path)]) == 1
    assert (
        coverage_gate.main(
            ["--root", str(tmp_path), "--backend-json", str(tmp_path / "missing.json")]
        )
        == 1
    )
    broken = tmp_path / "broken.json"
    broken.write_text("{not-json", encoding="utf-8")
    assert (
        coverage_gate.main(["--root", str(tmp_path), "--backend-json", str(broken)])
        == 1
    )
    empty_critical = _write_json(
        tmp_path / "no-crit.json",
        {
            "totals": {"covered_lines": 95, "num_statements": 100},
            "files": {},
        },
    )
    with pytest.raises(coverage_gate.CoverageGateError, match="backend-critical"):
        coverage_gate.evaluate_gate(root=tmp_path, backend_json=empty_critical)


def test_parse_unified_diff_ignores_plus_prefixed_hunk_body_lines() -> None:
    diff_text = "\n".join(
        [
            "diff --git a/packages/risk/src/ditto_risk/limits.py "
            + "b/packages/risk/src/ditto_risk/limits.py",
            "--- a/packages/risk/src/ditto_risk/limits.py",
            "+++ b/packages/risk/src/ditto_risk/limits.py",
            "@@ -1,0 +2,3 @@",
            "+++ something",
            "+++ /dev/null",
            "+x = 1",
            "@@ -10,0 +22,2 @@",
            "+y = 2",
            "+z = 3",
        ]
    )
    parsed = coverage_gate.parse_unified_diff(diff_text)
    assert parsed == {"packages/risk/src/ditto_risk/limits.py": {2, 3, 4, 22, 23}}


def test_empty_or_flag_like_base_ref_fails_closed(tmp_path: Path) -> None:
    cov = _write_json(tmp_path / "cov.json", _backend_payload())
    for bad_base in ("", "   ", "--stat"):
        assert (
            coverage_gate.main(
                [
                    "--root",
                    str(tmp_path),
                    "--backend-json",
                    str(cov),
                    f"--base={bad_base}",
                ]
            )
            == 1
        )
        with pytest.raises(coverage_gate.CoverageGateError, match="invalid --base"):
            coverage_gate.collect_diff_lines(bad_base, tmp_path)


def test_empty_web_json_and_unmeasured_changed_source_files_fail_closed(
    tmp_path: Path,
) -> None:
    empty_web = _write_json(tmp_path / "empty-web.json", {})
    with pytest.raises(coverage_gate.CoverageGateError, match="no file entries"):
        coverage_gate.evaluate_gate(
            root=tmp_path,
            web_json=empty_web,
            diff_lines={"apps/web/src/app.tsx": {1, 2}},
        )

    cov_path = _write_json(tmp_path / "cov.json", _backend_payload())
    backend_report = coverage_gate.evaluate_gate(
        root=tmp_path,
        backend_json=cov_path,
        diff_lines={"packages/newpkg/src/ditto_newpkg/engine.py": {1, 2, 3}},
    )
    assert not backend_report.passed
    backend_patch = next(c for c in backend_report.checks if c.name == "backend-patch")
    assert not backend_patch.passed
    assert any("ditto_newpkg/engine.py" in item for item in backend_patch.uncovered)

    web_path = _write_json(
        tmp_path / "web.json",
        _web_payload(tmp_path, "apps/web/src/app.tsx", {1: 1}),
    )
    web_report = coverage_gate.evaluate_gate(
        root=tmp_path,
        web_json=web_path,
        diff_lines={"apps/web/src/features/risk/unmeasured.tsx": {1, 2}},
    )
    assert not web_report.passed
    web_patch = next(c for c in web_report.checks if c.name == "web-patch")
    assert not web_patch.passed
    assert any("unmeasured.tsx" in item for item in web_patch.uncovered)


def test_coverage_gate_policy_matches_codecov_and_vitest_config() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    codecov = (repo_root / ".github/codecov.yml").read_text(encoding="utf-8")
    vitest = (repo_root / "apps/web/vitest.config.ts").read_text(encoding="utf-8")
    for prefix in coverage_gate.CRITICAL_PREFIXES:
        assert prefix in codecov
    assert 'include: ["src/**/*.{ts,tsx}"]' in vitest
    assert coverage_gate._WEB_EXTENSIONS == (".ts", ".tsx")
    for ignored in (
        "packages/risk/tests/test_x.py",
        "conftest.py",
        "apps/web/src/api/generated/schema.d.ts",
        "apps/web/src/routeTree.gen.ts",
        "apps/web/src/api/generated-api-paths.type-test.ts",
    ):
        assert coverage_gate.is_ignored_path(ignored)


def test_pr_merge_head_parent_prevents_base_drift_dilution(tmp_path: Path) -> None:
    """When main advances M1->M2 before merge commit, HEAD^1 isolates PR patch."""
    git_bin = shutil.which("git")
    assert git_bin is not None

    def git(*args: str) -> str:
        return subprocess.check_output(  # noqa: S603 - fixed git command in temp repo
            [git_bin, *args], cwd=tmp_path, text=True
        ).strip()

    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    main_file = tmp_path / "packages/risk/src/ditto_risk/main_mod.py"
    pr_file = tmp_path / "packages/risk/src/ditto_risk/pr_mod.py"
    main_file.parent.mkdir(parents=True)
    main_file.write_text("base = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "m1")
    m1 = git("rev-parse", "HEAD")

    # PR branch adds 5 uncovered lines.
    git("checkout", "-b", "pr")
    pr_file.write_text(
        "".join(f"p{i} = {i}\n" for i in range(1, 6)),
        encoding="utf-8",
    )
    git("add", ".")
    git("commit", "-m", "pr untested")

    # Concurrently main advances to M2 with 100 covered lines.
    git("checkout", "main")
    main_file.write_text(
        "base = 1\n" + "".join(f"m{i} = {i}\n" for i in range(2, 102)),
        encoding="utf-8",
    )
    git("add", ".")
    git("commit", "-m", "m2 covered")
    git("merge", "--no-ff", "pr", "-m", "merge pr")

    cov_path = _write_json(
        tmp_path / "coverage.json",
        _backend_payload(
            extra_files={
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
            }
        ),
    )

    # Drifted base M1 is diluted by M2's 100 covered lines (100/105 = 95.24%).
    drifted = coverage_gate.evaluate_gate(root=tmp_path, backend_json=cov_path, base=m1)
    assert next(c for c in drifted.checks if c.name == "backend-patch").passed

    # Exact merge parent HEAD^1 isolates PR's 0/5 = 0.00% and fails closed.
    exact = coverage_gate.evaluate_gate(
        root=tmp_path, backend_json=cov_path, base="HEAD^1"
    )
    patch_check = next(c for c in exact.checks if c.name == "backend-patch")
    assert not patch_check.passed
    assert "0.00% (0/5)" in patch_check.summary


def test_normalize_repo_path_preserves_leading_dot_directories(tmp_path: Path) -> None:
    assert (
        coverage_gate.normalize_repo_path(".github/workflows/ci.yml", tmp_path)
        == ".github/workflows/ci.yml"
    )
    assert (
        coverage_gate.normalize_repo_path("./.github/workflows/ci.yml", tmp_path)
        == ".github/workflows/ci.yml"
    )
    assert (
        coverage_gate.normalize_repo_path("././packages/risk/src/limits.py", tmp_path)
        == "packages/risk/src/limits.py"
    )
    assert (
        coverage_gate.normalize_repo_path(".//packages/risk/src/limits.py", tmp_path)
        == "packages/risk/src/limits.py"
    )
    assert coverage_gate.is_ignored_path(".github/workflows/ci.yml") is False
