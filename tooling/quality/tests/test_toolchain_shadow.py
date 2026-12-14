"""Offline unit tests and config-drift guards for Phase 5A toolchain shadow suite."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
import yaml

from tooling.quality.shadow import cli
from tooling.quality.shadow.common import (
    REPO_ROOT,
    TrackReport,
    diff_diagnostics,
    is_exact_pin_version,
    load_pins,
    render_markdown_summary,
)
from tooling.quality.shadow.ty_shadow import (
    TY_SHADOW_CONFIG,
    load_test_roots,
    parse_basedpyright_json,
    parse_ty_gitlab_json,
)


def _workspace_src_roots() -> set[str]:
    roots = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in (REPO_ROOT / "packages").glob("*/src")
        if path.is_dir()
    }
    roots.add("apps/backend/src")
    return roots


def test_pins_manifest_has_exact_non_floating_versions() -> None:
    pins = load_pins()
    assert set(pins) == {"ty"}
    for name, pin in pins.items():
        assert is_exact_pin_version(pin.version), f"{name}: {pin.version}"
        for bad_prefix in ("^", "~", ">=", "<=", "*"):
            assert not pin.version.startswith(bad_prefix)
        assert pin.version.lower() != "latest"


def test_is_exact_pin_version_rejects_floating_specifiers() -> None:
    assert is_exact_pin_version("1.4.0")
    assert is_exact_pin_version("7.0.2-dev.20261210.1")
    for invalid in ("latest", "^1.4.0", "~7.0.2", ">=0.35.0", "1.4.*", ""):
        assert not is_exact_pin_version(invalid)


def test_ty_shadow_config_matches_pyproject_paths_and_exclusions() -> None:
    ty_cfg = tomllib.loads(TY_SHADOW_CONFIG.read_text(encoding="utf-8"))
    pyproject = tomllib.loads(
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    pyright = pyproject["tool"]["basedpyright"]

    env = ty_cfg["environment"]
    assert env["python-version"] == pyright["pythonVersion"]
    extra_paths = set(env["extra-paths"])
    assert "typings" in extra_paths
    assert set(pyright["extraPaths"]).issubset(extra_paths)
    assert _workspace_src_roots().issubset(extra_paths)

    excluded = set(ty_cfg["src"]["exclude"])
    assert excluded == set(pyright["exclude"])
    for non_prod_dir in ("scripts/ops", "scripts/benchmarks"):
        assert non_prod_dir in excluded
    for retired_dir in ("scripts/evidence", "scripts/acceptance"):
        assert retired_dir not in excluded

    rules = ty_cfg["rules"]
    assert rules["unused-ignore-comment"] == "error"
    assert rules["unused-type-ignore-comment"] == "error"


def test_ty_shadow_reads_authoritative_pyright_tests_roots() -> None:
    roots = load_test_roots(REPO_ROOT)
    pyright_tests = json.loads(
        (REPO_ROOT / "pyright.tests.json").read_text(encoding="utf-8")
    )
    assert roots == pyright_tests["include"]
    assert len(roots) >= 18


def test_diagnostic_parsers_are_fail_closed_on_empty_or_invalid_stdout() -> None:
    base_diags, base_valid = parse_basedpyright_json("", REPO_ROOT)
    assert base_diags == []
    assert base_valid is False

    ty_diags, ty_valid = parse_ty_gitlab_json("", REPO_ROOT)
    assert ty_diags == []
    assert ty_valid is False

    clean_ty, clean_valid = parse_ty_gitlab_json("[]", REPO_ROOT)
    assert clean_ty == []
    assert clean_valid is True


def test_diagnostic_parsers_and_multiset_parity_diff() -> None:
    pyright_raw = json.dumps(
        {
            "generalDiagnostics": [
                {
                    "file": str(REPO_ROOT / "packages/kernel/src/ditto_kernel/math.py"),
                    "severity": "error",
                    "message": "Type mismatch 1",
                    "rule": "reportArgumentType",
                    "range": {"start": {"line": 9, "character": 4}},
                },
                {
                    "file": str(REPO_ROOT / "packages/kernel/src/ditto_kernel/math.py"),
                    "severity": "error",
                    "message": "Type mismatch 2 on same line",
                    "rule": "reportArgumentType",
                    "range": {"start": {"line": 9, "character": 12}},
                },
            ]
        }
    )
    ty_raw = json.dumps(
        [
            {
                "check_name": "invalid-argument-type",
                "description": "Type mismatch 1",
                "severity": "major",
                "location": {
                    "path": "packages/kernel/src/ditto_kernel/math.py",
                    "lines": {"begin": 10},
                },
            },
            {
                "check_name": "redundant-cast",
                "description": "Warning on same line cannot mask error",
                "severity": "minor",
                "location": {
                    "path": "packages/kernel/src/ditto_kernel/math.py",
                    "lines": {"begin": 10},
                },
            },
        ]
    )

    base, base_valid = parse_basedpyright_json(pyright_raw, REPO_ROOT)
    cand, cand_valid = parse_ty_gitlab_json(ty_raw, REPO_ROOT)
    assert base_valid is True
    assert cand_valid is True
    assert len(base) == 2
    assert len(cand) == 2

    parity = diff_diagnostics(base, cand)
    assert parity.status == "drift"
    assert parity.matched_count == 1
    assert parity.candidate_only_count == 1
    assert parity.baseline_only_count == 1

    tool_err = diff_diagnostics(base, [], candidate_tool_error=True)
    assert tool_err.status == "tool_error"


def test_markdown_summary_renderer_handles_all_statuses() -> None:
    reports = [
        TrackReport(
            schema_version=1,
            track="ty",
            commit_sha="abc1234",
            timestamp_utc="2026-12-11T00:00:00Z",
            platform="Linux-x86_64",
            tool_pin={"package": "ty", "version": "1.4.0"},
            baseline={"duration_ms": 15000},
            candidate={"duration_ms": 1500},
            speedup_ratio=10.0,
            parity={
                "status": "pass",
                "candidate_only_count": 0,
                "baseline_only_count": 0,
            },
            fault_probes=[{"id": "p1", "passed": True}],
            notes=["stub check ok"],
        ),
    ]
    md = render_markdown_summary(reports)
    assert (
        "| `ty` | `ty==1.4.0` | 15000 | 1500 | 10.00x | `pass` | +0 / -0 | 1/1 |" in md
    )
    assert "stub check ok" in md


def test_cli_isolates_track_exceptions_and_writes_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*_args: object, **_kwargs: object) -> TrackReport:
        msg = "simulated crash"
        raise RuntimeError(msg)

    monkeypatch.setattr(cli, "run_ty_shadow", _boom)

    rc = cli.main(["--track", "all", "--output-dir", str(tmp_path), "--strict"])
    assert rc == 1
    assert (tmp_path / "shadow-report-ty.json").is_file()
    assert (tmp_path / "shadow-summary-all.md").is_file()
    ty_report = json.loads(
        (tmp_path / "shadow-report-ty.json").read_text(encoding="utf-8")
    )
    assert ty_report["parity"]["status"] == "tool_error"


def test_shadow_workflow_is_isolated_and_non_blocking() -> None:
    workflows_dir = REPO_ROOT / ".github" / "workflows"
    shadow_path = workflows_dir / "toolchain-shadow.yml"
    assert shadow_path.is_file()

    shadow_text = shadow_path.read_text(encoding="utf-8")
    shadow_doc = yaml.safe_load(shadow_text)
    assert shadow_doc["permissions"] == {"contents": "read"}
    assert shadow_doc["concurrency"]["cancel-in-progress"] is False
    assert "github.run_id" in shadow_doc["concurrency"]["group"]
    assert "DEEP_LAYER_MERGE_FREEZE" not in shadow_text
    assert "web-shadow" not in shadow_doc["jobs"]
    assert "--track tach" not in shadow_text
    assert "bun run" not in shadow_text
    assert "bun install" not in shadow_text
    assert "${{ inputs." not in "\n".join(
        str(step.get("run", ""))
        for job in shadow_doc["jobs"].values()
        for step in job.get("steps", [])
    )

    for protected_name in ("ci.yml", "deep-ci.yml", "release.yml", "security.yml"):
        protected_text = (workflows_dir / protected_name).read_text(encoding="utf-8")
        assert "toolchain-shadow" not in protected_text, protected_name


@pytest.mark.parametrize("bad_version", ["^1.0.0", "latest", ""])
def test_load_pins_rejects_non_exact_manifest(tmp_path: Path, bad_version: str) -> None:
    bad_file = tmp_path / "pins.json"
    bad_file.write_text(
        json.dumps(
            {
                "tools": {
                    "ty": {
                        "package": "ty",
                        "version": bad_version,
                        "binary": "ty",
                        "runner": "uvx",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="exact pin"):
        load_pins(bad_file)
