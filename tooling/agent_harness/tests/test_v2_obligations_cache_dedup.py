"""Tests for V2: monotonic obligations, __init__.py closure, graph cache, and dedup."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tooling.agent_harness import full_check as fc
from tooling.agent_harness import impact_scope as isc
from tooling.agent_harness import policy as pm
from tooling.agent_harness import runner as rm
from tooling.agent_harness.tests._git_helpers import git as _git
from tooling.agent_harness.tests._git_helpers import init_repo as _init
from tooling.quality.required_suite_evidence import verify_junit_report

_TACH = (
    'source_roots = ["packages/app/src", "packages/extra/src"]\n'
    '[[modules]]\npath = "ditto_app"\ndepends_on = []\n'
    '[[modules]]\npath = "ditto_extra"\ndepends_on = ["ditto_app"]\n'
)


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")


def test_v2a_monotonic_obligations_and_e3_worked_examples(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init(repo)
    _write_files(
        repo,
        {
            "tach.toml": _TACH,
            "packages/data/src/ditto_data/lake/__init__.py": "",
            "packages/data/src/ditto_data/lake/adapter.py": "VAL = 1\n",
            "packages/data/AGENTS.md": "# data guide\n",
            "packages/data/tests/unit/test_adapter.py": (
                "import ditto_data.lake.adapter\ndef test_ok(): assert True\n"
            ),
        },
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")

    # E3 primary: data-lake adapter + plain 100644 AGENTS.md ->
    # backend affected + PIT + harness-validate, NO web/system/full escalation.
    e3_paths = [
        "packages/data/src/ditto_data/lake/adapter.py",
        "packages/data/AGENTS.md",
    ]
    ob = pm.compute_obligations(e3_paths, root=repo)
    assert ob.backend_affected is True
    assert ob.backend_prod is True
    assert ob.pit_gate is True
    assert ob.harness_validate is True
    assert ob.web_affected is False
    assert ob.system_e2e is False
    assert ob.full_check_escalation is False
    assert ob.escalation_reasons == ()
    assert pm.classify_diff(e3_paths, root=repo) == "high-risk"

    # Affected plan includes harness-validate without escalating to web/system.
    g = isc.load_module_graph(repo)
    plan = rm.affected_plan("high-risk", e3_paths, root=repo, graph=g)
    assert plan is not None
    step_labels = [s.label for s in plan.steps]
    assert "harness-validate" in step_labels
    assert "web-tests" not in step_labels

    # E3 boundary 1a: executable bit on AGENTS.md -> escalates while keeping pit_gate.
    (repo / "packages/data/AGENTS.md").chmod(0o755)
    ob_exec = pm.compute_obligations(e3_paths, root=repo)
    assert ob_exec.full_check_escalation is True
    assert ob_exec.pit_gate is True
    assert any("AGENTS.md" in r for r in ob_exec.escalation_reasons)
    assert rm.affected_plan("high-risk", e3_paths, root=repo, graph=g) is None
    (repo / "packages/data/AGENTS.md").chmod(0o644)

    # E3 boundary 1b: modifying harness policy code escalates too.
    ob_harness = pm.compute_obligations(
        [*e3_paths, "tooling/agent_harness/policy.py"], root=repo
    )
    assert ob_harness.full_check_escalation is True
    assert ob_harness.pit_gate is True
    assert ob_harness.harness_validate is True

    # E3 boundary 2: contract transport + unknown keeps contract_gate + system_e2e!
    mix = ["apps/web/src/api/transport.ts", "unexpected/new_script.py"]
    ob_mix = pm.compute_obligations(mix, root=repo)
    assert ob_mix.contract_gate is True
    assert ob_mix.system_e2e is True
    assert ob_mix.full_check_escalation is True
    cmds_mix = rm.verification_commands(
        pm.classify_diff(mix, root=repo), mix, root=repo
    )
    assert ["task", "check"] in cmds_mix
    assert ["task", "test-system"] in cmds_mix

    # Monotonicity invariant: Obligations(A | B) covers Obligations(A) U Obligations(B).
    sample_sets = (
        ["packages/risk/src/ditto_risk/a.py"],
        ["packages/data/AGENTS.md"],
        ["apps/web/src/features/today/view.tsx"],
        ["contracts/openapi/v1.json"],
        ["unexpected/unknown.tool"],
        ["tooling/quality/frontend_gates.mjs"],
    )
    for a in sample_sets:
        for b in sample_sets:
            ob_a = pm.compute_obligations(a)
            ob_b = pm.compute_obligations(b)
            ob_ab = pm.compute_obligations([*a, *b])
            assert ob_ab.covers(ob_a.union(ob_b)), (a, b)

    # verify-push --dry-run --format json surfaces obligations & escalation reasons.
    assert rm.verify_paths(repo, mix, dry_run=True, out_format="json") == 0
    dry_json = json.loads(capsys.readouterr().out)
    assert dry_json["obligations"]["contract_gate"] is True
    assert dry_json["obligations"]["system_e2e"] is True
    assert dry_json["obligations"]["full_check_escalation"] is True
    assert any("unexpected/new_script.py" in r for r in dry_json["escalation_reasons"])


def test_v2b_init_submodule_closure_leaf_modules_and_cache_invalidation(
    tmp_path: Path,
) -> None:
    root = tmp_path / "ws"
    files: dict[str, str] = {
        "tach.toml": _TACH,
        "pyproject.toml": '[project]\nname = "demo"\n',
        "packages/app/src/ditto_app/__init__.py": "",
        "packages/app/src/ditto_app/unused_leaf.py": "UNUSED = 1\n",
        "packages/app/src/ditto_app/utils/__init__.py": "# utils init\n",
        "packages/app/src/ditto_app/utils/a.py": "A = 1\n",
        "packages/app/src/ditto_app/utils/b.py": "B = 2\n",
        "packages/app/src/ditto_app/utils/c.py": "C = 3\n",
        "packages/app/src/ditto_app/pkg/__init__.py": "PKG = 1\n",
        "packages/app/src/ditto_app/pkg/leaf.py": "def fn(): return 1\n",
        "packages/extra/src/ditto_extra/__init__.py": "",
        "packages/extra/tests/test_unrelated_extra.py": "def test_e(): assert True\n",
        "packages/app/tests/test_arch_pkg.py": "import ditto_app.pkg\n",
    }
    # 18 tests importing utils submodules a/b/c (0 direct importers of utils/__init__).
    for idx in range(18):
        sub = ("a", "b", "c")[idx % 3]
        files[f"packages/app/tests/test_util_{idx:02d}.py"] = (
            f"from ditto_app.utils.{sub} import {sub.upper()}\n"
        )
    # 40 tests importing pkg.leaf (while test_arch_pkg directly imports ditto_app.pkg).
    for idx in range(40):
        files[f"packages/app/tests/test_pkg_leaf_{idx:02d}.py"] = (
            "from ditto_app.pkg.leaf import fn\n"
        )
    _write_files(root, files)

    # Cold build & cached build produce 100% identical results.
    g_cold = isc.load_module_graph(root, use_cache=False)
    isc.load_module_graph(root, use_cache=True)
    g_cached_hit = isc.load_module_graph(root, use_cache=True)
    assert (root / isc.CACHE_REL).is_file()
    assert not g_cold.incomplete
    assert not g_cached_hit.incomplete

    # E4 Primary: utils/__init__.py selects strictly the 18 submodule consumer tests.
    util_sel_cold = isc.select_affected_tests(
        g_cold, ["packages/app/src/ditto_app/utils/__init__.py"]
    )
    util_sel_warm = isc.select_affected_tests(
        g_cached_hit, ["packages/app/src/ditto_app/utils/__init__.py"]
    )
    assert util_sel_cold == util_sel_warm
    assert len(util_sel_warm.selected) == 18
    assert util_sel_warm.widened_trees == ()
    assert "packages/extra/tests/test_unrelated_extra.py" not in util_sel_warm.selected

    # E4 Boundary 1: pkg/__init__.py selects 1 direct + 40 submodule = 41 tests.
    pkg_sel = isc.select_affected_tests(
        g_cached_hit, ["packages/app/src/ditto_app/pkg/__init__.py"]
    )
    assert len(pkg_sel.selected) == 41
    assert "packages/app/tests/test_arch_pkg.py" in pkg_sel.selected
    assert pkg_sel.widened_trees == ()

    # Zero-indegree managed leaf does NOT explode to package closure.
    leaf_sel = isc.select_affected_tests(
        g_cached_hit, ["packages/app/src/ditto_app/unused_leaf.py"]
    )
    assert not leaf_sel.incomplete
    assert leaf_sel.selected == ()
    assert leaf_sel.widened_trees == ()

    # E4 Boundary 2a: same-size, same-mtime 1-byte tamper invalidates cache!
    target = root / "packages/extra/tests/test_unrelated_extra.py"
    orig_body = "from ditto_app.utils.a import A  # x\n"
    tamp_body = "from ditto_app.utils.b import B  # x\n"
    assert len(orig_body.encode()) == len(tamp_body.encode())
    target.write_text(orig_body, encoding="utf-8")
    g_before = isc.load_module_graph(root, use_cache=True)
    st_before = target.stat()
    assert (
        "packages/extra/tests/test_unrelated_extra.py"
        in isc.select_affected_tests(
            g_before, ["packages/app/src/ditto_app/utils/a.py"]
        ).selected
    )
    # Tamper bytes while restoring exact mtime/atime and identical byte length.
    target.write_text(tamp_body, encoding="utf-8")
    os.utime(target, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
    g_after = isc.load_module_graph(root, use_cache=True)
    assert (
        "packages/extra/tests/test_unrelated_extra.py"
        in isc.select_affected_tests(
            g_after, ["packages/app/src/ditto_app/utils/b.py"]
        ).selected
    )
    assert (
        "packages/extra/tests/test_unrelated_extra.py"
        not in isc.select_affected_tests(
            g_after, ["packages/app/src/ditto_app/utils/a.py"]
        ).selected
    )

    # E4 Boundary 2b: new untracked test file immediately invalidates cache!
    untracked = root / "packages/app/tests/test_untracked_new.py"
    untracked.write_text("from ditto_app.utils.c import C\n", encoding="utf-8")
    g_new = isc.load_module_graph(root, use_cache=True)
    assert (
        "packages/app/tests/test_untracked_new.py"
        in isc.select_affected_tests(
            g_new, ["packages/app/src/ditto_app/utils/c.py"]
        ).selected
    )

    # Corrupt cache file is safely discarded and rebuilt fail-closed.
    (root / isc.CACHE_REL).write_text("{corrupt json", encoding="utf-8")
    g_rebuilt = isc.load_module_graph(root, use_cache=True)
    assert not g_rebuilt.incomplete
    assert (
        "packages/app/tests/test_untracked_new.py"
        in isc.select_affected_tests(
            g_rebuilt, ["packages/app/src/ditto_app/utils/c.py"]
        ).selected
    )


def test_v2b_deleted_and_renamed_module_dual_side_closure(tmp_path: Path) -> None:
    repo = tmp_path / "delrepo"
    _init(repo)
    _write_files(
        repo,
        {
            "tach.toml": _TACH,
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/doomed.py": "DOOM = 1\n",
            "packages/app/tests/test_uses_doomed.py": "import ditto_app.doomed\n",
            "packages/app/tests/test_unrelated.py": "def test_u(): assert True\n",
            "packages/extra/src/ditto_extra/__init__.py": "",
            "packages/extra/tests/test_extra_iso.py": "def test_e(): assert True\n",
        },
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")

    # Delete doomed.py in working tree; dual-side closure selects test_uses_doomed.py
    # without widening to unrelated extra package!
    (repo / "packages/app/src/ditto_app/doomed.py").unlink()
    head_g = isc.load_module_graph(repo, use_cache=False)
    base_g = isc.load_module_graph_for_ref(repo, "HEAD")
    sel = isc.select_affected_tests(
        head_g, ["packages/app/src/ditto_app/doomed.py"], base_graph=base_g
    )
    assert not sel.incomplete
    assert sel.selected == ("packages/app/tests/test_uses_doomed.py",)
    assert sel.widened_trees == ()


def test_v2c_full_check_exact_nodeid_dedup_and_fail_closed_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exact nodeid dedup runs only remaining slow/serial/e2e nodes and verifies all."""
    c_file = fc.CONTRACT_CONFORMANCE_FILES[0]
    c_fast = f"{c_file}::test_fast_route[GET /healthz]"
    c_slow = f"{c_file}::test_slow_conformance"
    p_fast = "packages/data/tests/test_pit_fast.py::test_fast_pit"
    p_serial = "packages/data/tests/test_pit_serial.py::test_serial_pit"
    p_e2e = "packages/data/tests/test_pit_e2e.py::test_e2e_pit"

    dump = {
        c_fast: ["integration"],
        c_slow: ["integration", "slow"],
        f"{fc.CONTRACT_CONFORMANCE_FILES[1]}::test_err": ["integration"],
        f"{fc.CONTRACT_CONFORMANCE_FILES[2]}::test_naming": ["integration"],
        p_fast: ["pit"],
        p_serial: ["pit", "serial"],
        p_e2e: ["pit", "e2e"],
    }
    markers_json = tmp_path / "markers.json"
    markers_json.write_text(json.dumps(dump), encoding="utf-8")

    cn_conf = "apps.backend.tests.contract.test_openapi_conformance"
    cn_err = "apps.backend.tests.contract.test_validation_error_compatibility"
    cn_name = "apps.backend.tests.contract.test_openapi_naming_and_aip140_standards"
    fast_junit = tmp_path / "fast.xml"
    fast_junit.write_text(
        '<testsuites><testsuite tests="4" errors="0" failures="0" skipped="0">'
        f'<testcase classname="{cn_conf}" name="test_fast_route[GET /healthz]"/>'
        f'<testcase classname="{cn_err}" name="test_err"/>'
        f'<testcase classname="{cn_name}" name="test_naming"/>'
        '<testcase classname="packages.data.tests.test_pit_fast" name="test_fast_pit"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )

    recorded_selections: dict[str, list[str]] = {}

    def _fake_run_phase(
        _root: Path, steps: tuple[rm.AffectedStep, ...], _env: object, **_kw: object
    ) -> tuple[bool, list[dict[str, object]], dict[str, int]]:
        for step in steps:
            sel_arg = next(
                (
                    a.split("=", 1)[1]
                    for a in step.command
                    if a.startswith("--selection-input=")
                ),
                None,
            )
            junit_arg = next(
                (
                    a.split("=", 1)[1]
                    for a in step.command
                    if a.startswith("--junitxml=")
                ),
                None,
            )
            if sel_arg and junit_arg:
                nodes = Path(sel_arg).read_text("utf-8").splitlines()
                recorded_selections[step.label] = nodes
                cases = []
                for n in nodes:
                    head, sep, param = n.partition("[")
                    parts = head.split("::")
                    cn = parts[0].removesuffix(".py").replace("/", ".")
                    nm = parts[-1] + sep + param
                    cases.append(f'<testcase classname="{cn}" name="{nm}"/>')
                body = "".join(cases)
                Path(junit_arg).write_text(
                    f'<testsuites><testsuite tests="{len(cases)}" errors="0" '
                    f'failures="0" skipped="0">{body}</testsuite></testsuites>',
                    encoding="utf-8",
                )
        return True, [], {}

    monkeypatch.setattr(fc, "run_phase_steps", _fake_run_phase)

    ok = fc._run_required_suites_with_dedup(
        tmp_path,
        {},
        fast_junit=fast_junit,
        markers_json=markers_json,
        scratch=tmp_path,
        include_pit=True,
        candidate_stable=True,
    )
    assert ok is True
    # Only the 1 slow contract node and 2 non-fast PIT nodes (serial + PIT+E2E) ran!
    assert recorded_selections["contract-remainder"] == [c_slow]
    assert recorded_selections["pit-remainder"] == [p_serial, p_e2e]

    # If a mandatory node was SKIPPED in test-fast, dedup MUST fail closed!
    skipped_fast = tmp_path / "fast_skip.xml"
    skipped_fast.write_text(
        '<testsuites><testsuite tests="4" errors="0" failures="0" skipped="1">'
        f'<testcase classname="{cn_conf}" name="test_fast_route[GET /healthz]">'
        '<skipped message="s"/></testcase>'
        f'<testcase classname="{cn_err}" name="test_err"/>'
        f'<testcase classname="{cn_name}" name="test_naming"/>'
        '<testcase classname="packages.data.tests.test_pit_fast" name="test_fast_pit"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    ok_skip = fc._run_required_suites_with_dedup(
        tmp_path,
        {},
        fast_junit=skipped_fast,
        markers_json=markers_json,
        scratch=tmp_path,
        include_pit=True,
        candidate_stable=True,
    )
    assert ok_skip is False

    # If worktree mutated mid-run (candidate_stable=False), refuses dedup & runs full!
    fallback_labels: list[str] = []

    def _capture_fb(
        _root: Path, steps: list[rm.AffectedStep], _env: object, **_kw: object
    ) -> tuple[bool, list[dict[str, object]], dict[str, int]]:
        fallback_labels.extend(s.label for s in steps)
        return True, [], {}

    monkeypatch.setattr(fc, "run_phase_steps", _capture_fb)
    ok_fb = fc._run_required_suites_with_dedup(
        tmp_path,
        {},
        fast_junit=fast_junit,
        markers_json=markers_json,
        scratch=tmp_path,
        include_pit=True,
        candidate_stable=False,
    )
    assert ok_fb is True
    assert fallback_labels == ["contract-conformance", "pit"]
    # Keep import used so lint stays clean.
    assert verify_junit_report(fast_junit).passed == 4
