"""Offline unit tests and config-drift guards for Phase 5A toolchain shadow suite."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
import yaml

from tooling.quality.shadow.common import (
    REPO_ROOT,
    Diagnostic,
    TrackReport,
    diff_diagnostics,
    is_exact_pin_version,
    load_pins,
    render_markdown_summary,
)
from tooling.quality.shadow.tach_shadow import (
    TACH_SHADOW_CONFIG,
    audit_transitive_contracts,
    parse_tach_json,
)
from tooling.quality.shadow.tsgo_shadow import parse_tsc_output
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
    assert set(pins) == {"ty", "tach", "tsgo"}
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
    for legacy_dir in (
        "scripts/evidence",
        "scripts/ops",
        "scripts/benchmarks",
        "scripts/acceptance",
    ):
        assert legacy_dir in excluded

    rules = ty_cfg["rules"]
    assert rules["unused-ignore-comment"] == "error"
    assert rules["unused-type-ignore-comment"] == "error"


def test_ty_shadow_reads_authoritative_pyright_tests_roots() -> None:
    roots = load_test_roots(REPO_ROOT)
    pyright_tests = json.loads(
        (REPO_ROOT / "pyright.tests.json").read_text(encoding="utf-8")
    )
    assert roots == pyright_tests["include"]
    assert len(roots) >= 19


def test_tach_shadow_config_enforces_type_checking_and_acyclic_invariants() -> None:
    tach_cfg = tomllib.loads(TACH_SHADOW_CONFIG.read_text(encoding="utf-8"))
    assert tach_cfg["ignore_type_checking_imports"] is False
    assert tach_cfg["forbid_circular_dependencies"] is True
    assert set(tach_cfg["source_roots"]) == _workspace_src_roots()
    assert tach_cfg.get("interfaces"), "must prove [[interfaces]] surface check"


def test_diagnostic_parsers_and_parity_diff() -> None:
    pyright_raw = json.dumps(
        {
            "generalDiagnostics": [
                {
                    "file": str(REPO_ROOT / "packages/kernel/src/ditto_kernel/math.py"),
                    "severity": "error",
                    "message": "Type mismatch",
                    "rule": "reportArgumentType",
                    "range": {"start": {"line": 9, "character": 4}},
                },
                {
                    "file": str(REPO_ROOT / "packages/risk/src/ditto_risk/limits.py"),
                    "severity": "error",
                    "message": "Missed by ty",
                    "rule": "reportReturnType",
                    "range": {"start": {"line": 20, "character": 0}},
                },
            ]
        }
    )
    ty_raw = json.dumps(
        [
            {
                "check_name": "invalid-argument-type",
                "description": "Type mismatch",
                "severity": "major",
                "location": {
                    "path": "packages/kernel/src/ditto_kernel/math.py",
                    "lines": {"begin": 10},
                },
            },
            {
                "check_name": "redundant-cast",
                "description": "Extra ty catch",
                "severity": "minor",
                "location": {
                    "path": "packages/data/src/ditto_data/demo.py",
                    "lines": {"begin": 5},
                },
            },
        ]
    )

    base = parse_basedpyright_json(pyright_raw, REPO_ROOT)
    cand = parse_ty_gitlab_json(ty_raw, REPO_ROOT)
    assert len(base) == 2
    assert len(cand) == 2

    parity = diff_diagnostics(base, cand)
    assert parity.status == "drift"
    assert parity.matched_count == 1
    assert parity.candidate_only_count == 1
    assert parity.baseline_only_count == 1

    tool_err = diff_diagnostics(base, [], candidate_tool_error=True)
    assert tool_err.status == "tool_error"


def test_parse_tsc_output_and_tach_json() -> None:
    web_dir = REPO_ROOT / "apps" / "web"
    tsc_stdout = "\n".join(
        [
            "src/features/home/demo.ts(12,5): error TS2322: "
            + "Type 'string' is not assignable to type 'number'.",
            "src/lib/oklch.ts(3,1): warning TS6133: Unused variable.",
            "",
        ]
    )
    diags = parse_tsc_output(tsc_stdout, web_dir, REPO_ROOT)
    assert len(diags) == 2
    assert diags[0] == Diagnostic(
        path="apps/web/src/features/home/demo.ts",
        line=12,
        column=5,
        code="TS2322",
        severity="error",
        message="Type 'string' is not assignable to type 'number'.",
    )

    tach_stdout = json.dumps(
        [
            {
                "Located": {
                    "file_path": "packages/kernel/src/ditto_kernel/a.py",
                    "line_number": 4,
                    "severity": "Error",
                    "details": {
                        "Code": {
                            "UndeclaredDependency": {
                                "dependency": "ditto_platform",
                                "usage_module": "ditto_kernel",
                                "definition_module": "ditto_platform",
                            }
                        }
                    },
                }
            }
        ]
    )
    tach_diags, empty_scan = parse_tach_json(tach_stdout, REPO_ROOT)
    assert not empty_scan
    assert len(tach_diags) == 1
    assert tach_diags[0].code == "UndeclaredDependency"
    assert tach_diags[0].line == 4

    empty_scan_stdout = json.dumps(
        [
            {
                "Global": {
                    "severity": "Warning",
                    "details": {"Configuration": {"NoFirstPartyImportsFound": []}},
                }
            }
        ]
    )
    _, flagged_empty = parse_tach_json(empty_scan_stdout, REPO_ROOT)
    assert flagged_empty is True


def test_transitive_closure_audit_detects_intermediate_bridge_gap(
    tmp_path: Path,
) -> None:
    importlinter = tmp_path / ".importlinter"
    importlinter.write_text(
        "[importlinter]\nroot_packages = mod_a\n\n"
        "[importlinter:contract:a-no-c]\n"
        "name = A must not transitively depend on C\n"
        "type = forbidden\n"
        "source_modules = mod_a.**\n"
        "forbidden_modules = mod_c.**\n",
        encoding="utf-8",
    )
    tach_toml = tmp_path / "tach.toml"
    tach_toml.write_text(
        "ignore_type_checking_imports = false\n"
        "forbid_circular_dependencies = true\n"
        'source_roots = ["src"]\n\n'
        '[[modules]]\npath = "mod_a"\ndepends_on = ["mod_b"]\n\n'
        '[[modules]]\npath = "mod_b"\ndepends_on = ["mod_c"]\n\n'
        '[[modules]]\npath = "mod_c"\ndepends_on = []\n',
        encoding="utf-8",
    )
    result = audit_transitive_contracts(importlinter, tach_toml)
    assert result["total_importlinter_contracts"] == 1
    assert len(result["transitive_bridge_gaps"]) == 1
    assert result["transitive_bridge_gaps"][0]["contract"] == "a-no-c"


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
        TrackReport(
            schema_version=1,
            track="tsgo",
            commit_sha="abc1234",
            timestamp_utc="2026-12-11T00:00:00Z",
            platform="Linux-x86_64",
            tool_pin={"package": "typescript", "version": "7.0.2"},
            baseline={"duration_ms": 30000},
            candidate={"duration_ms": 3000},
            speedup_ratio=10.0,
            parity={
                "status": "drift",
                "candidate_only_count": 2,
                "baseline_only_count": 1,
            },
            fault_probes=[],
            notes=[],
        ),
    ]
    md = render_markdown_summary(reports)
    assert (
        "| `ty` | `ty==1.4.0` | 15000 | 1500 | 10.00x | `pass` | +0 / -0 | 1/1 |" in md
    )
    expected_tsgo_row = (
        "| `tsgo` | `typescript==7.0.2` | 30000 | 3000 | 10.00x "
        + "| `drift` | +2 / -1 | skipped |"
    )
    assert expected_tsgo_row in md
    assert "stub check ok" in md


def test_shadow_workflow_is_isolated_and_non_blocking() -> None:
    workflows_dir = REPO_ROOT / ".github" / "workflows"
    shadow_path = workflows_dir / "toolchain-shadow.yml"
    assert shadow_path.is_file()

    shadow_text = shadow_path.read_text(encoding="utf-8")
    shadow_doc = yaml.safe_load(shadow_text)
    assert shadow_doc["permissions"] == {"contents": "read"}
    assert "DEEP_LAYER_MERGE_FREEZE" not in shadow_text
    assert "bun run" not in shadow_text
    assert "bun install" not in shadow_text

    for protected_name in ("ci.yml", "deep-ci.yml", "release.yml", "security.yml"):
        protected_text = (workflows_dir / protected_name).read_text(encoding="utf-8")
        assert "toolchain-shadow" not in protected_text, protected_name


def test_tach_shadow_closure_audit_runs_on_repo_configs() -> None:
    result = audit_transitive_contracts(
        REPO_ROOT / ".importlinter",
        TACH_SHADOW_CONFIG,
    )
    assert result["total_importlinter_contracts"] >= 43
    assert result["ignore_type_checking_imports"] is False
    assert result["forbid_circular_dependencies"] is True
    assert result["verified_in_shadow_graph"] > 0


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
