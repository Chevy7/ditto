"""Unified native tach impact graph, affected ladder, pre-push, and replay tests."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tooling.agent_harness import impact_scope as isc
from tooling.agent_harness import replay as rep
from tooling.agent_harness import runner as rm
from tooling.agent_harness.tests._git_helpers import git_output as _git
from tooling.agent_harness.tests._git_helpers import init_repo, isolate_git_env

REPO_ROOT = Path(__file__).resolve().parents[3]
_APP = "packages/app/src/ditto_app"
_SVC, _PT = f"{_APP}/service.py", "packages/app/tests"
_TREE = {
    "tach.toml": (
        'source_roots = ["packages/app/src", "apps/backend/src"]\n'
        '[[modules]]\npath = "ditto_app"\ndepends_on = []\n'
        '[[modules]]\npath = "ditto_apps"\ndepends_on = ["ditto_app"]\n'
    ),
    f"{_APP}/__init__.py": "",
    _SVC: "VALUE = 1\n",
    f"{_APP}/other.py": "from .service import VALUE as ALIAS\n",
    f"{_APP}/wiring.py": (
        "import ditto_app.other\nfrom ditto_app.service import VALUE\n"
    ),
    f"{_PT}/__init__.py": "",
    f"{_PT}/conftest.py": "",
    f"{_PT}/test_direct.py": "import ditto_app.service\n",
    f"{_PT}/test_indirect.py": "from ditto_app.wiring import VALUE\n",
    f"{_PT}/test_isolated.py": "def test_ok():\n    assert True\n",
    f"{_PT}/test_other.py": "import ditto_app.other\n",
    f"{_PT}/test_dynamic.py": (
        "import importlib\nN='x'\ndef test_x(): importlib.import_module(N)\n"
    ),
    f"{_PT}/test_spawn.py": (
        "import subprocess,sys\n"
        "def test_x(m): subprocess.run([sys.executable,'-m',m])\n"
    ),
    f"{_PT}/helper.py": "from ditto_app.service import VALUE\n",
    f"{_PT}/unit/test_via_helper.py": "from packages.app.tests.helper import VALUE\n",
    "apps/backend/src/ditto_apps/__init__.py": "",
    "apps/backend/src/ditto_apps/api/__init__.py": "",
    "apps/backend/src/ditto_apps/api/route.py": "from ditto_app import service\n",
    "apps/backend/tests/test_route.py": "import ditto_apps.api.route\n",
    "tooling/x/__init__.py": "",
    "tooling/x/base.py": "READY = True\n",
    "tooling/x/tool.py": (
        "from tooling.x import base\ndef load(n): return __import__(n)\n"
    ),
    "tooling/x/tests/test_tool.py": "from tooling.x import tool\n",
}
_JUNIT = (
    "import sys; p=next(a.split('=',1)[1] for a in sys.argv"
    " if a.startswith('--junitxml=')); open(p,'w').write("
    '\'<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
    '<testcase classname="a.t" name="x" time="0.01"/></testsuite></testsuites>\')'
)


def _ws(tmp_path: Path, extra: dict[str, str] | None = None) -> Path:
    for rel, src in {**_TREE, **(extra or {})}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, "utf-8")
    return tmp_path


def _commit(root: Path, msg: str = "fx") -> str:
    if not (root / ".git").exists():
        init_repo(root)
    _git(root, "add", ".")
    _git(root, "commit", "-qm", msg)
    return _git(root, "rev-parse", "HEAD")


def _step(lbl: str, code: str, lane: str = "") -> rm.AffectedStep:
    return rm.AffectedStep(lbl, [sys.executable, "-c", code], lane=lane)


def _plan(
    steps: tuple[rm.AffectedStep, ...], sel: tuple[str, ...] = (), tot: int = 0
) -> rm.AffectedPlan:
    return rm.AffectedPlan("backend", steps, (), sel, tot)


def test_native_tach_impact_selection_conftest_opaque_deleted_and_pit(
    tmp_path: Path,
) -> None:
    pit_t = f"{_PT}/test_pit.py"
    pit_src = "import pytest, ditto_app.service\n@pytest.mark.pit\ndef test_p(): pass\n"
    root = _ws(
        tmp_path,
        {f"{_PT}/unit/conftest.py": "import ditto_app.other\n", pit_t: pit_src},
    )
    g = isc.load_module_graph(root)
    assert not g.incomplete
    sel = isc.select_affected_tests(g, [_SVC])
    assert not sel.incomplete
    names = (
        "test_direct.py",
        "test_indirect.py",
        "test_other.py",
        "unit/test_via_helper.py",
        "test_dynamic.py",
        "test_spawn.py",
    )
    expected = {
        *(f"{_PT}/{n}" for n in names),
        "apps/backend/tests/test_route.py",
        pit_t,
    }
    assert expected <= set(sel.selected)
    assert f"{_PT}/test_isolated.py" not in sel.selected
    assert sel.pit_selected == (pit_t,)

    def pick(*ps: str) -> isc.AffectedSelection:
        return isc.select_affected_tests(g, ps)

    assert pick(f"{_PT}/test_isolated.py").selected == (f"{_PT}/test_isolated.py",)
    assert f"{_PT}/test_isolated.py" in pick(f"{_PT}/conftest.py").selected
    assert f"{_PT}/unit/test_via_helper.py" in pick(f"{_APP}/other.py").selected
    assert [pick(p).incomplete for p in ("tooling/x/base.py", "tooling/x/tool.py")] == [
        True,
        True,
    ]
    assert pick(f"{_APP}/schema.sql").widened_trees == ("apps/backend/tests", _PT)
    assert pick("config/default.yaml").incomplete
    (root / "scripts").mkdir()
    (root / "scripts/orphan.py").write_text("X = 1\n", "utf-8")
    dyn = (
        "import importlib\n"
        "def f(): return importlib.import_module('.service', __package__)\n"
    )
    (root / f"{_APP}/rel_dyn.py").write_text(dyn, "utf-8")
    g2 = isc.load_module_graph(root)
    assert isc.select_affected_tests(g2, [f"{_APP}/rel_dyn.py"]).incomplete
    assert isc.select_affected_tests(
        g2._replace(tach_map=g.tach_map), ["scripts/orphan.py"]
    ).incomplete
    (root / f"{_APP}/broken.py").write_text("def broken(:\n", "utf-8")
    assert isc.load_module_graph(root).incomplete


def _emit_junit_script(xml_body: str) -> str:
    return (
        "import sys; p=next(a.split('=',1)[1] for a in sys.argv "
        f"if a.startswith('--junitxml=')); open(p,'w').write({xml_body!r})"
    )


def test_affected_plan_scopes_backend_and_delegates_web_route_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ws(tmp_path)

    def step_cmd(plan: rm.AffectedPlan, label: str) -> list[str]:
        return list(next(s for s in plan.steps if s.label == label).command)

    p_be = rm.affected_plan("backend", [_SVC], root=root)
    assert p_be is not None
    assert {"format", "lint", "types", "arch", "fast-tests"} <= {
        s.label for s in p_be.steps
    }
    assert step_cmd(p_be, "types") == ["task", "type-all"]

    p_t = rm.affected_plan("backend-tests", [f"{_PT}/test_isolated.py"], root=root)
    assert p_t is not None
    assert step_cmd(p_t, "types") == ["task", "type", "--", "--tests"]
    assert "arch" not in [s.label for s in p_t.steps]
    for lvl, path in (
        ("root", "pyproject.toml"),
        ("harness", "tooling/agent_harness/policy.py"),
        ("docs", "README.md"),
        ("contract", "contracts/openapi/v1.json"),
        ("contract", "apps/web/src/api/transport.ts"),
        ("backend", "config/default.yaml"),
        ("backend", "scripts/analyze_slow_tests.py"),
    ):
        assert rm.affected_plan(lvl, [path], root=root) is None

    rt, rf = (
        root / "apps/web/src/routeTree.gen.ts",
        root / "apps/web/src/routes/index.tsx",
    )
    rf.parent.mkdir(parents=True, exist_ok=True)
    rt.write_text("// original\n", "utf-8")
    rf.write_text("export const Route = {};\n", "utf-8")
    os.utime(rt, (rt.stat().st_mtime - 60, rt.stat().st_mtime - 60))
    res_web = subprocess.CompletedProcess([], 0, "src/app.test.tsx\n", "")
    monkeypatch.setattr(rm.subprocess, "run", lambda *_a, **_kw: res_web)
    wp = rm.affected_plan("web", ["apps/web/src/app.tsx"], root=root)
    assert wp is not None
    assert wp.selected == ("src/app.test.tsx",)
    assert any(
        s.label == "route-tree-freshness"
        and list(s.command) == ["pnpm", "run", "routes:check"]
        and s.directory == "apps/web"
        for s in wp.steps
    )
    assert any(
        s.label == "web-tests" and s.command[:3] == ["pnpm", "exec", "vitest"]
        for s in wp.steps
    )
    assert rt.read_text("utf-8") == "// original\n"


def test_run_affected_reports_step_failures_and_handles_exit_5_lanes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _ws(tmp_path)
    steps = (_step("fast", _JUNIT, "fast"), _step("types", "import sys; sys.exit(3)"))
    assert (
        rm.run_affected(
            root, rm.AffectedPlan("backend", steps, ("note-1",), ()), dict(os.environ)
        )
        == 1
    )
    out = capsys.readouterr().out
    assert all(tok in out for tok in ("note-1", "FAILED (3)"))

    real_run = subprocess.run
    monkeypatch.setattr(
        rm.subprocess,
        "run",
        lambda c, *a, **kw: (
            subprocess.CompletedProcess(c, 7)
            if c == ["task", "check"]
            else real_run(c, *a, **kw)
        ),
    )
    for lane, exp in (("fast", 7), ("pit", 0), ("contract", 0), ("tooling", 0)):
        assert (
            rm.run_affected(
                root, _plan((_step(lane[0], "import sys; sys.exit(5)", lane),)), {}
            )
            == exp
        )


def test_run_affected_rejects_empty_skipped_and_duplicate_junit(tmp_path: Path) -> None:
    root = _ws(tmp_path)

    # 1. Empty JUnit report fails closed.
    fails: list[dict[str, Any]] = []
    empty_plan = _plan(
        (_step("fast-tests", _emit_junit_script("<testsuites/>"), "fast"),)
    )
    assert rm.run_affected(root, empty_plan, {}, failures_out=fails) == 1
    assert fails
    assert fails[0]["step"] == "junit-evidence"

    # 2. Skipped test in pit lane fails closed.
    pit_skip_xml = (
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="1">'
        '<testcase classname="packages.app.tests.test_pit" name="test_p">'
        '<skipped message="skip"/></testcase></testsuite></testsuites>'
    )
    fails.clear()
    pit_plan = _plan((_step("pit-tests", _emit_junit_script(pit_skip_xml), "pit"),))
    assert rm.run_affected(root, pit_plan, {}, failures_out=fails) == 1
    assert fails
    assert "skipped" in str(fails[0]["root_cause"]).lower()

    # 3. Duplicate testcase identity fails closed.
    dup_xml = (
        '<testsuites><testsuite tests="2" errors="0" failures="0" skipped="0">'
        '<testcase classname="packages.app.tests.test_pit" name="test_p"/>'
        '<testcase classname="packages.app.tests.test_pit" name="test_p"/>'
        "</testsuite></testsuites>"
    )
    fails.clear()
    dup_plan = _plan((_step("pit-tests", _emit_junit_script(dup_xml), "pit"),))
    assert rm.run_affected(root, dup_plan, {}, failures_out=fails) == 1
    assert fails
    assert "duplicate" in str(fails[0]["root_cause"]).lower()


def test_run_affected_enforces_mandatory_skips_and_optional_skips(
    tmp_path: Path,
) -> None:
    root = _ws(tmp_path)
    fast_skip_pit_xml = (
        '<testsuites><testsuite tests="2" errors="0" failures="0" skipped="1">'
        '<testcase classname="packages.app.tests.test_direct" name="test_ok"/>'
        '<testcase classname="packages.app.tests.test_pit" name="test_p">'
        '<skipped message="skip"/></testcase></testsuite></testsuites>'
    )
    fails: list[dict[str, Any]] = []
    plan_with_pit = rm.AffectedPlan(
        "high-risk",
        (_step("fast-tests", _emit_junit_script(fast_skip_pit_xml), "fast"),),
        (),
        ("packages/app/tests/test_direct.py", "packages/app/tests/test_pit.py"),
        2,
        pit_files=("packages/app/tests/test_pit.py",),
    )
    assert rm.run_affected(root, plan_with_pit, {}, failures_out=fails) == 1
    assert fails
    assert "skipped" in str(fails[0]["root_cause"]).lower()

    fast_skip_contract_xml = (
        '<testsuites><testsuite tests="2" errors="0" failures="0" skipped="1">'
        '<testcase classname="packages.app.tests.test_direct" name="test_ok"/>'
        '<testcase classname="apps.backend.tests.contract.test_openapi_conformance" '
        'name="test_c">'
        '<skipped message="skip"/></testcase></testsuite></testsuites>'
    )
    fails.clear()
    plan_with_contract = rm.AffectedPlan(
        "backend",
        (_step("fast-tests", _emit_junit_script(fast_skip_contract_xml), "fast"),),
        (),
        (
            "packages/app/tests/test_direct.py",
            "apps/backend/tests/contract/test_openapi_conformance.py",
        ),
        2,
    )
    assert rm.run_affected(root, plan_with_contract, {}, failures_out=fails) == 1

    fast_non_mandatory_skip = (
        '<testsuites><testsuite tests="2" errors="0" failures="0" skipped="1">'
        '<testcase classname="packages.app.tests.test_direct" name="test_ok"/>'
        '<testcase classname="packages.app.tests.test_other" name="test_opt">'
        '<skipped message="platform"/></testcase></testsuite></testsuites>'
    )
    plan_non_mand = _plan(
        (_step("fast-tests", _emit_junit_script(fast_non_mandatory_skip), "fast"),),
        ("packages/app/tests/test_direct.py", "packages/app/tests/test_other.py"),
    )
    assert rm.run_affected(root, plan_non_mand, {}) == 0


def test_fast_exit_5_verifies_passed_lanes_before_escalating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ws(tmp_path)
    escalated = False
    real_run = subprocess.run

    def _spy_run(cmd: Any, *a: Any, **kw: Any) -> Any:
        nonlocal escalated
        if cmd == ["task", "check"]:
            escalated = True
            return subprocess.CompletedProcess(cmd, 0)
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(rm.subprocess, "run", _spy_run)
    pit_skip_xml = (
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="1">'
        '<testcase classname="packages.app.tests.test_pit" name="test_p">'
        '<skipped message="skip"/></testcase></testsuite></testsuites>'
    )
    for bad_xml in (pit_skip_xml, "<testsuites/>"):
        escalated = False
        fails: list[dict[str, Any]] = []
        plan = rm.AffectedPlan(
            "high-risk",
            (
                _step("fast-tests", "import sys; sys.exit(5)", "fast"),
                _step("pit-tests", _emit_junit_script(bad_xml), "pit"),
            ),
            (),
            ("packages/app/tests/test_pit.py",),
            1,
            pit_files=("packages/app/tests/test_pit.py",),
        )
        assert rm.run_affected(root, plan, {}, failures_out=fails) == 1
        assert fails
        assert fails[0]["step"] == "junit-evidence"
        assert not escalated

    # When pit-tests genuinely passes and covers plan.pit_files, fast exit 5 escalates.
    good_pit_xml = (
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        '<testcase classname="packages.app.tests.test_pit" name="test_p"/>'
        "</testsuite></testsuites>"
    )
    escalated = False
    ok_plan = rm.AffectedPlan(
        "high-risk",
        (
            _step("fast-tests", "import sys; sys.exit(5)", "fast"),
            _step("pit-tests", _emit_junit_script(good_pit_xml), "pit"),
        ),
        (),
        ("packages/app/tests/test_pit.py",),
        1,
        pit_files=("packages/app/tests/test_pit.py",),
    )
    assert rm.run_affected(root, ok_plan, {}) == 0
    assert escalated


def test_run_affected_requires_every_planned_pit_and_contract_file_executed(
    tmp_path: Path,
) -> None:
    root = _ws(tmp_path)
    only_direct_xml = (
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        '<testcase classname="packages.app.tests.test_direct" name="test_ok"/>'
        "</testsuite></testsuites>"
    )
    only_one_pit_xml = (
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        '<testcase classname="packages.app.tests.test_pit_a.TestPit" name="test_a"/>'
        "</testsuite></testsuites>"
    )
    # 1. Missing mandatory PIT file in pit-tests JUnit fails closed.
    fails: list[dict[str, Any]] = []
    pit_missing_plan = rm.AffectedPlan(
        "high-risk",
        (_step("pit-tests", _emit_junit_script(only_one_pit_xml), "pit"),),
        (),
        ("packages/app/tests/test_pit_a.py", "packages/app/tests/test_pit_b.py"),
        2,
        pit_files=(
            "packages/app/tests/test_pit_a.py",
            "packages/app/tests/test_pit_b.py",
        ),
    )
    assert rm.run_affected(root, pit_missing_plan, {}, failures_out=fails) == 1
    assert fails
    assert fails[0]["step"] == "junit-evidence"
    assert "test_pit_b" in str(fails[0]["root_cause"])

    # 2. Missing planned contract file in fast-tests JUnit fails closed.
    fails.clear()
    contract_missing_plan = rm.AffectedPlan(
        "backend",
        (_step("fast-tests", _emit_junit_script(only_direct_xml), "fast"),),
        (),
        (
            "packages/app/tests/test_direct.py",
            "apps/backend/tests/contract/test_openapi_conformance.py",
        ),
        2,
    )
    assert rm.run_affected(root, contract_missing_plan, {}, failures_out=fails) == 1
    assert fails
    assert fails[0]["step"] == "junit-evidence"
    assert "test_openapi_conformance" in str(fails[0]["root_cause"])

    # 3. Union across fast + pit + contract lanes satisfies all mandatory files.
    fast_ok_xml = (
        '<testsuites><testsuite tests="2" errors="0" failures="0" skipped="0">'
        '<testcase classname="packages.app.tests.test_pit_a.TestPit" name="test_a"/>'
        '<testcase classname="apps.backend.tests.contract.test_openapi_conformance" '
        'name="test_get"/>'
        "</testsuite></testsuites>"
    )
    pit_ok_xml = (
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        '<testcase classname="packages.app.tests.test_pit_b" name="test_b"/>'
        "</testsuite></testsuites>"
    )
    contract_ok_xml = (
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        "<testcase classname="
        '"apps.backend.tests.contract.test_validation_error_compatibility" '
        'name="test_err"/>'
        "</testsuite></testsuites>"
    )
    union_plan = rm.AffectedPlan(
        "high-risk",
        (
            _step("fast-tests", _emit_junit_script(fast_ok_xml), "fast"),
            _step("pit-tests", _emit_junit_script(pit_ok_xml), "pit"),
            _step("contract-tests", _emit_junit_script(contract_ok_xml), "contract"),
        ),
        (),
        (
            "packages/app/tests/test_pit_a.py",
            "packages/app/tests/test_pit_b.py",
            "apps/backend/tests/contract/test_openapi_conformance.py",
            "apps/backend/tests/contract/test_validation_error_compatibility.py",
        ),
        4,
        pit_files=(
            "packages/app/tests/test_pit_a.py",
            "packages/app/tests/test_pit_b.py",
        ),
    )
    assert rm.run_affected(root, union_plan, {}) == 0


def test_run_affected_preserves_contract_and_pit_lane_failures_over_coverage(
    tmp_path: Path,
) -> None:
    root = _ws(tmp_path)
    only_direct_xml = (
        '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        '<testcase classname="packages.app.tests.test_direct" name="test_ok"/>'
        "</testsuite></testsuites>"
    )

    # 1. fast-tests passes + contract-tests exits 1 -> preserve real contract failure.
    contract_fail_msg = (
        "FAILED apps/backend/tests/contract/test_openapi_conformance.py::test_err"
        " - AssertionError: bad"
    )
    fails: list[dict[str, Any]] = []
    contract_fail_plan = rm.AffectedPlan(
        "backend",
        (
            _step("fast-tests", _emit_junit_script(only_direct_xml), "fast"),
            _step(
                "contract-tests",
                f"print({contract_fail_msg!r}); import sys; sys.exit(1)",
                "contract",
            ),
        ),
        (),
        (
            "packages/app/tests/test_direct.py",
            "apps/backend/tests/contract/test_openapi_conformance.py",
        ),
        2,
    )
    assert rm.run_affected(root, contract_fail_plan, {}, failures_out=fails) == 1
    assert fails
    assert fails[0]["step"] == "contract-tests"
    assert (
        "apps/backend/tests/contract/test_openapi_conformance.py::test_err"
        in fails[0]["targets"]
    )

    # 2. fast-tests passes + pit-tests exits 1 -> preserve real pit failure.
    pit_fail_msg = (
        "FAILED packages/app/tests/test_pit_b.py::test_leak - AssertionError: leak"
    )
    fails.clear()
    pit_fail_plan = rm.AffectedPlan(
        "high-risk",
        (
            _step("fast-tests", _emit_junit_script(only_direct_xml), "fast"),
            _step(
                "pit-tests",
                f"print({pit_fail_msg!r}); import sys; sys.exit(1)",
                "pit",
            ),
        ),
        (),
        ("packages/app/tests/test_direct.py", "packages/app/tests/test_pit_b.py"),
        2,
        pit_files=("packages/app/tests/test_pit_b.py",),
    )
    assert rm.run_affected(root, pit_fail_plan, {}, failures_out=fails) == 1
    assert fails
    assert fails[0]["step"] == "pit-tests"
    assert "packages/app/tests/test_pit_b.py::test_leak" in fails[0]["targets"]

    # 3. Per-lane JUnit validation still rejects invalid JUnit on every passed lane.
    fails.clear()
    bad_fast_plan = rm.AffectedPlan(
        "backend",
        (
            _step("fast-tests", _emit_junit_script("<testsuites/>"), "fast"),
            _step(
                "contract-tests",
                f"print({contract_fail_msg!r}); import sys; sys.exit(1)",
                "contract",
            ),
        ),
        (),
        (
            "packages/app/tests/test_direct.py",
            "apps/backend/tests/contract/test_openapi_conformance.py",
        ),
        2,
    )
    assert rm.run_affected(root, bad_fast_plan, {}, failures_out=fails) == 1
    assert fails
    assert fails[0]["step"] == "junit-evidence"


def test_impact_scope_pit_detection_ignores_comments_and_substring_capital(
    tmp_path: Path,
) -> None:
    non_pit = f"{_PT}/test_capital_cli.py"
    dyn_pit = f"{_PT}/test_dynamic_collection_hook.py"
    root = _ws(
        tmp_path,
        {
            non_pit: (
                "# query capital command\n"
                "import pytest, ditto_app.service\n"
                "pytestmark = [pytest.mark.serial]\n"
                "def test_capital(): pass\n"
            ),
            dyn_pit: (
                "def pytest_collection_modifyitems(items):\n"
                "    return items\n"
                "def test_dynamic(): pass\n"
            ),
        },
    )
    g = isc.load_module_graph(root)
    assert non_pit not in g.pit_tests
    assert dyn_pit in g.pit_tests


def test_structured_failure_summary_json_and_runner_telemetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, env = _ws(tmp_path), dict(os.environ)
    rglob_src = (
        "from pathlib import Path\n"
        'def test_r(): return list(Path(".").rglob("packages/*/src/**/*.py"))\n'
    )
    (root / f"{_PT}/test_rglob.py").write_text(rglob_src, "utf-8")
    assert f"{_PT}/test_rglob.py" in isc.load_module_graph(root).always_selected

    nid = f"{_PT}/test_direct.py::test_x[industry weights]"
    py_out = (
        f"FAILED {nid} - AssertionError: bad\n"
        f"ERROR {_PT}/test_broken.py\nE       AssertionError: bad value\n"
    )
    py_s = rm.summarize_failure(
        rm.AffectedStep("fast-tests", ["pytest"], "fast"), 1, py_out
    )
    assert py_s["targets"] == [nid, f"{_PT}/test_broken.py"]
    assert f"'{nid}'" in py_s["repro_cmd"]
    assert "AssertionError" in py_s["root_cause"]
    assert "repro:" in rm.format_failure_summary(py_s)
    st_s = rm.summarize_failure(
        rm.AffectedStep("types", ["task", "type-all"]),
        1,
        "error[invalid-return-type]: bad\n  --> packages/app/src/a.py:12:4\n",
    )
    assert [st_s["targets"], st_s["repro_cmd"]] == [
        ["packages/app/src/a.py:12:4"],
        "task type-all",
    ]
    assert "invalid-return-type" in st_s["root_cause"]
    fails_j: list[dict[str, object]] = []
    f_step = _step("fast-tests", f"print({py_out!r}); import sys; sys.exit(1)", "fast")
    jp = _plan((f_step,), (f"{_PT}/test_direct.py",), 10)
    rc = rm.run_affected(
        root, jp, env, out_format="json", event="verify-push", failures_out=fails_j
    )
    assert rc == 1
    assert fails_j[0]["targets"] == py_s["targets"]
    miss = _plan((rm.AffectedStep("miss", ["__no_such_bin__"]),))
    with pytest.raises(FileNotFoundError):
        rm.run_affected(root, miss, env, out_format="json", event="abort-test")
    tel = (root / ".cache/ditto-agent-harness/telemetry.jsonl").read_text("utf-8")
    rows = [json.loads(ln) for ln in tel.splitlines()]
    vp_row = next(r for r in rows if r.get("event") == "verify-push")
    assert vp_row.get("selection_ratio") == 0.1
    assert vp_row.get("failed_stage") == "fast-tests"
    assert isinstance(vp_row.get("first_actionable_ms"), int)
    assert isinstance(vp_row.get("first_actionable_at"), str)
    assert isinstance(vp_row.get("candidate_frozen_at"), str)
    assert "evidence_ready_at" not in vp_row
    assert isinstance(vp_row.get("stage_durations_ms"), dict)
    assert "fast-tests" in vp_row["stage_durations_ms"]
    assert any(
        r.get("event") == "abort-test" and r.get("outcome") == "fail" for r in rows
    )

    # Passing git-backed verification sanitizes stage labels (no raw paths/args).
    _commit(root, "tel-base")
    (root / _SVC).write_text("VALUE = 7\n", "utf-8")
    monkeypatch.setattr(
        rm,
        "verification_commands",
        lambda *_a, **_kw: [[sys.executable, "-c", "print('ok')", "/secret/path.py"]],
    )
    ok_res = rm.run_verification(
        root, "backend", [_SVC], event="check-changed", full=True
    )
    assert ok_res.ok is True
    tel2 = (root / ".cache/ditto-agent-harness/telemetry.jsonl").read_text("utf-8")
    last = json.loads(tel2.splitlines()[-1])
    assert last["command"] == "check-changed --full"
    assert isinstance(last.get("head_sha"), str)
    assert len(last["head_sha"]) >= 7
    assert last.get("dirty") is True
    assert isinstance(last.get("candidate_frozen_at"), str)
    assert isinstance(last.get("evidence_ready_at"), str)
    assert isinstance(last.get("stage_durations_ms"), dict)
    assert "/secret/path.py" not in json.dumps(last)
    assert "failed_stage" not in last

    # Fast exit-5 escalation passing must NOT pollute telemetry with failed_stage;
    # escalation failing must attribute failed_stage to escalate:check.
    real_run = subprocess.run
    esc_plan = _plan((_step("fast-tests", "import sys; sys.exit(5)", "fast"),))
    for esc_rc, exp_out, exp_stage in ((0, "ok", None), (2, "fail", "escalate:check")):
        esc_p = subprocess.CompletedProcess(["task", "check"], esc_rc, "", "")
        monkeypatch.setattr(
            rm.subprocess,
            "run",
            lambda c, *a, _p=esc_p, **kw: (
                _p if c == ["task", "check"] else real_run(c, *a, **kw)
            ),
        )
        assert rm.run_affected(root, esc_plan, env, event="esc-tel") == esc_rc
        row = json.loads(
            (root / ".cache/ditto-agent-harness/telemetry.jsonl")
            .read_text("utf-8")
            .splitlines()[-1]
        )
        assert row["outcome"] == exp_out
        if exp_stage is None:
            assert "failed_stage" not in row
            assert "first_actionable_ms" not in row
            assert isinstance(row.get("evidence_ready_at"), str)
        else:
            assert row["failed_stage"] == exp_stage
            assert "evidence_ready_at" not in row


def test_runner_json_contract_all_modes_escalation_and_large_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, env = _ws(tmp_path), dict(os.environ)
    _commit(root, "base")
    _git(root, "checkout", "-q", "-b", "feat")
    (root / _SVC).write_text("VALUE = 9\n", "utf-8")
    _commit(root, "chg")
    monkeypatch.chdir(root)
    capsys.readouterr()

    def run_j(argv: list[str], exp_rc: int) -> dict[str, Any]:
        assert rm.main([*argv, "--format", "json"]) == exp_rc
        return json.loads(capsys.readouterr().out)

    dry = run_j(["--event", "verify-push", "--dry-run"], 0)
    assert [dry["ok"], dry["dry_run"], bool(dry["steps"])] == [True, True, True]
    fail_cmd = [[sys.executable, "-c", "print('noisy'); import sys; sys.exit(2)"]]
    monkeypatch.setattr(rm, "verification_commands", lambda *_a, **_kw: fail_cmd)
    full = run_j(["--event", "verify-push", "--full"], 1)
    assert [full["ok"], len(full["failures"])] == [False, 1]

    esc_fails: list[dict[str, object]] = []
    real_run = subprocess.run
    esc_p = subprocess.CompletedProcess(["task", "check"], 2, "FAILED a.py::t\n", "")
    monkeypatch.setattr(
        rm.subprocess,
        "run",
        lambda c, *a, **kw: esc_p if c == ["task", "check"] else real_run(c, *a, **kw),
    )
    ep = _plan((_step("f", "import sys; sys.exit(5)", "fast"),))
    rc_e = rm.run_affected(root, ep, env, out_format="json", failures_out=esc_fails)
    assert [rc_e, len(esc_fails), esc_fails[0]["step"]] == [2, 1, "check"]

    s0 = rm.AffectedStep("s", ["pytest"])
    big_f = tuple(rm.summarize_failure(s0, 1, "x" * 200) for _ in range(40))
    monkeypatch.setattr(rm.pm, "changed_paths", lambda _r: [_SVC])
    res_big = rm.VerificationResult(False, "x" * 8000, big_f, "backend", 1.2, 3, 10)
    monkeypatch.setattr(rm, "run_affected_verification", lambda *_a, **_kw: res_big)
    big = run_j(["--event", "check-changed"], 1)
    assert [big["ok"], len(big["failures"]), big["scope"]] == [False, 40, "backend"]
    res_ok = rm.VerificationResult(True, "ok", (), "backend", 0.5, 2, 10)
    monkeypatch.setattr(rm, "run_affected_verification", lambda *_a, **_kw: res_ok)
    ok = run_j(["--event", "check-changed"], 0)
    ok_keys = ("ok", "scope", "selected_count", "total_tests")
    assert [ok[k] for k in ok_keys] == [True, "backend", 2, 10]
    monkeypatch.setattr(
        rm.pm, "git_root", lambda _p: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    err = run_j(["--event", "check-changed"], 1)
    assert [err["ok"], len(err["failures"])] == [False, 1]
    assert "boom" in str(err["error"])


@pytest.mark.parametrize("event", ["check-changed", "pre-push"])
def test_dry_run_rejects_non_preview_events_before_work_or_stdin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    event: str,
) -> None:
    isolate_git_env(monkeypatch)
    root = _ws(tmp_path / "repo", {"apps/web/src/view.ts": ""})
    _commit(root)
    (root / _SVC).write_text("VALUE = 2\n", encoding="utf-8")
    (root / "apps/web/src/view.ts").write_text(
        "export const v = 2;\n", encoding="utf-8"
    )
    task = tmp_path / "task"
    task.write_text('#!/bin/sh\necho "$@" >> tasks.log\n', encoding="utf-8")
    task.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.chdir(root)
    push = io.StringIO("refs/heads/feat source refs/heads/feat target\n")
    monkeypatch.setattr(sys, "stdin", push)
    with pytest.raises(SystemExit) as error:
        rm.main(["--event", event, "--dry-run"])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert "task verify-push -- --dry-run" in output.err
    assert "branch" in output.err
    assert "worktree" in output.err
    assert not output.out
    assert push.tell() == 0
    assert not (root / "tasks.log").exists()
    assert not (root / ".cache/ditto-agent-harness").exists()


def test_pre_push_verify_push_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _ws(tmp_path)
    base = _commit(root, "base")
    _git(root, "checkout", "-q", "-b", "feat")
    (root / _SVC).write_text("VALUE = 2\n", "utf-8")
    (root / f"{_PT}/test_new.py").write_text("import ditto_app.service\n", "utf-8")
    _commit(root, "c1")
    (root / f"{_APP}/other.py").write_text(
        "from .service import VALUE\nX = 1\n", "utf-8"
    )
    (root / f"{_PT}/test_alone.py").write_text("def test_x(): pass\n", "utf-8")
    _commit(root, "c2")

    assert rm.default_base_ref(root) == "main"
    assert _SVC in rm.branch_changed_paths(root, "main")
    assert [r.unreached for r in rep.replay(root, base, limit=10)] == [
        [],
        [f"{_PT}/test_alone.py"],
    ]

    monkeypatch.chdir(root)
    assert isc.main(["report", "--base", base, "--head", "HEAD"]) == 0
    assert _PT in capsys.readouterr().out
    assert rm.main(["--event", "verify-push", "--dry-run"]) == 0
    assert "pre-push dry-run (backend, affected)" in capsys.readouterr().out
    assert rm.main(["--event", "verify-push", "--full", "--dry-run"]) == 0
    assert "pre-push dry-run (backend, full)" in capsys.readouterr().out
    monkeypatch.setenv("DITTO_SKIP_PRE_PUSH", "1")
    assert rm.main(["--event", "pre-push"]) == 0
    assert "DITTO_SKIP_PRE_PUSH=1" in capsys.readouterr().err

    monkeypatch.delenv("DITTO_SKIP_PRE_PUSH")
    seen: list[str] = []
    monkeypatch.setattr(rm.pm, "changed_paths", lambda _r: ["x.py"])

    def _rec(_r: Path, _p: list[str], verifier=rm.run_verification, *, now=None):
        seen.append(verifier.__name__)
        return {}

    monkeypatch.setattr(rm, "verification_decision", _rec)
    assert rm.main(["--event", "check-changed", "--full"]) == 0
    assert rm.main(["--event", "check-changed"]) == 0
    assert seen == ["run_verification", "run_affected_verification"]


def test_pre_push_enforces_clean_worktree_head_identity_deletion_and_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _ws(tmp_path)
    base = _commit(root, "base")
    _git(root, "checkout", "-q", "-b", "feat")
    (root / _SVC).write_text("VALUE = 2\n", "utf-8")
    head = _commit(root, "c1")

    def check_pp(exp_rc: int, *need: str) -> None:
        assert rm.main(["--event", "pre-push"]) == exp_rc
        err = capsys.readouterr().err
        assert all(tok in err for tok in need), err

    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", base)
    monkeypatch.setenv("PRE_COMMIT_TO_REF", head)
    check_pp(0, "task backend-static", "task verify-push")
    # A hook must still honor its actual index, even if the default one is clean.
    with monkeypatch.context() as hook:
        hook.setenv("GIT_INDEX_FILE", str(root / ".git" / "empty-index"))
        check_pp(1, "clean worktree")
        assert rm._candidate_identity(root) == (head[:12], False)
    check_pp(0, "task backend-static", "task verify-push")
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", "f" * 40)
    check_pp(0, "full gate required", "task check", "task verify-push")
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", base)
    monkeypatch.setenv("PRE_COMMIT_TO_REF", base)
    check_pp(1, "checked out")
    monkeypatch.setenv("PRE_COMMIT_TO_REF", rm.ZERO_SHA)
    check_pp(0, "branch deletion")
    monkeypatch.delenv("PRE_COMMIT_FROM_REF")
    monkeypatch.delenv("PRE_COMMIT_TO_REF")
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(f"refs/heads/feat {head} refs/heads/feat {base}\n")
    )
    check_pp(0, "task backend-static")
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", base)
    monkeypatch.setenv("PRE_COMMIT_TO_REF", head)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    (root / "dirty.txt").write_text("x\n", "utf-8")
    check_pp(1, "clean worktree")
    (root / "dirty.txt").unlink()
    ex = root / "packages/app/exec.sh"
    ex.write_text("#!/bin/sh\n", "utf-8")
    ex.chmod(0o755)
    monkeypatch.setenv("PRE_COMMIT_TO_REF", _commit(root, "exec"))
    check_pp(0, "non-plain file mode", "task check")


def test_verify_push_full_runs_complete_ladder_on_detached_empty_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    isolate_git_env(monkeypatch)
    root = _ws(tmp_path)
    base = _commit(root, "base")
    # Simulate a detached release checkout directly on main (zero diff against main).
    _git(root, "checkout", "-q", "--detach", base)
    monkeypatch.chdir(root)
    capsys.readouterr()

    # 1. Empty range without --full must explicitly state that no checks were run
    #    and provide the copy-pasteable `task verify-push -- --full` command.
    assert rm.main(["--event", "verify-push"]) == 0
    out_empty = capsys.readouterr().out
    assert "no checks were run" in out_empty
    assert "task verify-push -- --full" in out_empty

    # Empty range dry-run without --full reports 0 steps in JSON.
    assert rm.main(["--event", "verify-push", "--dry-run", "--format", "json"]) == 0
    dry_empty = json.loads(capsys.readouterr().out)
    assert [dry_empty["ok"], dry_empty["mode"], dry_empty["steps"]] == [
        True,
        "skipped",
        [],
    ]

    # The Git hook's environment must never skip explicit plans or execution.
    monkeypatch.setenv("DITTO_SKIP_PRE_PUSH", "1")
    # An explicit invalid base must not turn into a successful empty/full preview.
    assert (
        rm.main(["--event", "verify-push", "--dry-run", "--full", "--base", "bad-ref"])
        == 1
    )
    assert "cannot resolve git commit ref" in capsys.readouterr().out

    # 2. Detached checkout + empty range + --full --dry-run lists the complete ladder.
    assert rm.main(["--event", "verify-push", "--full", "--dry-run"]) == 0
    dry_full_out = capsys.readouterr().out
    assert "pre-push dry-run (full, full): 3 step(s)" in dry_full_out
    assert "task check-static" in dry_full_out
    assert "task check-tests -- --include-pit" in dry_full_out
    assert "task test-system" in dry_full_out

    # 3. Detached checkout + empty range + --full actually executes all 3 commands.
    executed: list[list[str]] = []

    def _fake_exec(
        commands: list[list[str]],
        _root: Path,
        _env: dict[str, str],
        *,
        out_format: str = "text",
    ) -> rm.VerificationResult:
        _ = out_format
        executed.extend(list(c) for c in commands)
        return rm.VerificationResult(True, "", (), "full")

    monkeypatch.setattr(rm, "execute_commands", _fake_exec)
    expected_full = [
        ["task", "check-static"],
        ["task", "check-tests", "--", "--include-pit"],
        ["task", "test-system"],
    ]
    assert rm.main(["--event", "verify-push", "--full"]) == 0
    assert executed == expected_full

    monkeypatch.delenv("DITTO_SKIP_PRE_PUSH")

    # 4. Detached release checkout with NO local main/origin/main ref still runs --full.
    _git(root, "branch", "-D", "main")
    executed.clear()
    assert rm.main(["--event", "verify-push", "--full"]) == 0
    assert executed == expected_full

    # 5. Docs-only diff + --full also escalates to the full ladder.
    _git(root, "checkout", "-q", "-b", "main", base)
    _git(root, "checkout", "-q", "-b", "docs-only")
    (root / "README.md").write_text("# updated\n", "utf-8")
    _commit(root, "docs")
    executed.clear()
    assert rm.main(["--event", "verify-push", "--full"]) == 0
    assert executed == expected_full


@pytest.mark.slow
def test_real_repository_unified_tach_graph_and_web_related_tests() -> None:
    g = isc.load_module_graph(REPO_ROOT)
    assert not g.incomplete
    assert len(g.files) > 1500
    assert 0 < len(g.always_selected) < 40
    k_src = "packages/kernel/src/ditto_kernel/identity.py"
    s_src = "packages/application/src/ditto_application/commands/account_ledger.py"
    u = "apps/backend/tests/unit"
    k_t = {"packages/kernel/tests/unit/test_identity.py", f"{u}/test_main_unit.py"}
    s_t = {
        "packages/application/tests/unit/commands/test_account_ledger_unit.py",
        f"{u}/api/routes/test_account_ledger_route_unit.py",
    }
    o_t = {f"{u}/api/test_openapi_snapshot_unit.py"}
    for src, targets in (
        (k_src, k_t),
        (s_src, s_t),
        ("tooling/contracts/export_openapi.py", o_t),
    ):
        assert targets <= set(isc.select_affected_tests(g, [src]).selected)
    # Package edits do not pull unrelated tooling subprocess tests; tooling edits do.
    policy_test = "tooling/agent_harness/tests/test_policy.py"
    assert policy_test not in isc.select_affected_tests(g, [k_src]).tooling_selected
    t_sel = isc.select_affected_tests(g, ["tooling/agent_harness/policy.py"])
    assert policy_test in t_sel.tooling_selected
    cmd = [
        "node",
        "scripts/related-unit-tests.mjs",
        "--related",
        "src/bootstrap-failure.ts",
    ]
    r = subprocess.run(
        cmd, cwd=REPO_ROOT / "apps/web", capture_output=True, text=True, check=False
    )
    assert r.returncode == 0, r.stderr
    assert "src/bootstrap-failure.test.ts" in r.stdout.splitlines()


def test_routes_check_is_read_only_and_content_deterministic(tmp_path: Path) -> None:
    """`generate-route-tree.mjs --check` compares content without writing disk."""
    script = REPO_ROOT / "apps/web/scripts/generate-route-tree.mjs"
    web_copy = tmp_path / "web"
    (web_copy / "src").mkdir(parents=True)
    # Symlink node_modules and copy routes + routeTree.gen.ts into isolated tmp copy.
    (web_copy / "node_modules").symlink_to(REPO_ROOT / "apps/web/node_modules")
    src_routes = REPO_ROOT / "apps/web/src/routes"
    dst_routes = web_copy / "src/routes"
    import shutil

    shutil.copytree(src_routes, dst_routes)
    gen_file = web_copy / "src/routeTree.gen.ts"
    # Generate routeTree.gen.ts inside isolated tmp copy (repo file is gitignored).
    gen = subprocess.run(
        ["node", str(script)],
        cwd=web_copy,
        capture_output=True,
        text=True,
        check=False,
    )
    assert gen.returncode == 0, gen.stdout + gen.stderr
    assert gen_file.is_file()
    shutil.rmtree(web_copy / ".tanstack", ignore_errors=True)

    # Even when route files have newer mtime, matching content passes!
    os.utime(gen_file, (gen_file.stat().st_mtime - 120, gen_file.stat().st_mtime - 120))
    mtime_before = gen_file.stat().st_mtime_ns
    ok = subprocess.run(
        ["node", str(script), "--check"],
        cwd=web_copy,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert gen_file.stat().st_mtime_ns == mtime_before
    assert not (web_copy / ".tanstack").exists()

    # Stale content must fail non-zero and NEVER mutate routeTree.gen.ts on disk!
    stale_text = "// intentionally stale\n"
    gen_file.write_text(stale_text, "utf-8")
    stale_mtime = gen_file.stat().st_mtime_ns
    bad = subprocess.run(
        ["node", str(script), "--check"],
        cwd=web_copy,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0
    assert "out of date" in (bad.stdout + bad.stderr).lower()
    assert gen_file.read_text("utf-8") == stale_text
    assert gen_file.stat().st_mtime_ns == stale_mtime
    assert not (web_copy / ".tanstack").exists()

    # Missing routeTree.gen.ts must fail non-zero without creating the file.
    gen_file.unlink()
    missing = subprocess.run(
        ["node", str(script), "--check"],
        cwd=web_copy,
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode != 0
    assert not gen_file.exists()


def test_replay_uses_historical_tree_for_classify_diff_and_prose_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    isolate_git_env(monkeypatch)
    root = _ws(tmp_path / "repo", {"docs/note.md": "# base\n"})
    base = _commit(root, "base")

    # 1. Plain 100644 prose + backend edit stays "backend" (not "unknown" or "root")
    (root / _SVC).write_text("VALUE = 2\n", "utf-8")
    _git(root, "config", "core.quotePath", "true")
    (root / f"{_PT}/test_行情.py").write_text(
        "import ditto_app.service\n# c1\n", "utf-8"
    )
    (root / "docs/note.md").write_text("# updated\n", "utf-8")
    _commit(root, "c1-plain-prose")

    # 2. Historical 100755 prose classifies as "root" even after HEAD fixes mode
    (root / _SVC).write_text("VALUE = 3\n", "utf-8")
    (root / "docs/note.md").write_text("# exec\n", "utf-8")
    (root / "docs/note.md").chmod(0o755)
    _commit(root, "c2-exec-prose")

    # 3. Restore docs/note.md to 100644 at HEAD (must NOT mask c2's historical mode!)
    (root / "docs/note.md").chmod(0o644)
    (root / "docs/note.md").write_text("# fixed mode\n", "utf-8")
    _commit(root, "c3-restore-mode")

    # 4. Deleting prose alongside backend edit still classifies cleanly as "backend"
    (root / _SVC).write_text("VALUE = 4\n", "utf-8")
    (root / "docs/note.md").unlink()
    (root / f"{_PT}/test_行情.py").unlink()
    _commit(root, "c4-del-prose")

    other = tmp_path / "other"
    init_repo(other, empty_commit=True)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.chdir(root)
    assert isc.main(["report", "--base", base, "--head", "HEAD"]) == 0
    assert "changed_paths: 2" in capsys.readouterr().out
    assert rep.main(["--since", base, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["replayed"] == 3
    rows = rep.replay(root, base, limit=10)
    assert rows[0].changed_tests == [f"{_PT}/test_行情.py"]
    assert rows[0].unreached == []
    assert rows[-1].changed_tests == []
    assert [(r.subject, r.level, r.category) for r in rows] == [
        ("c1-plain-prose", "backend", "affected_verified"),
        ("c2-exec-prose", "root", "full_complete"),
        ("c4-del-prose", "backend", "affected_verified"),
    ]


def test_replay_splits_three_categories_and_excludes_incomplete_from_denominator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _ws(tmp_path, {"pyproject.toml": '[project]\nname = "demo"\n'})
    base = _commit(root, "base")

    # 1. affected_verified: backend edit + direct test (1 changed test, 0 unreached)
    (root / _SVC).write_text("VALUE = 10\n", "utf-8")
    (root / f"{_PT}/test_direct.py").write_text(
        "import ditto_app.service\n# t1\n", "utf-8"
    )
    _commit(root, "c1-aff")

    # 2. full_complete: pyproject.toml escalates to full, graph still complete
    (root / "pyproject.toml").write_text('[project]\nname = "demo2"\n', "utf-8")
    (root / _SVC).write_text("VALUE = 11\n", "utf-8")
    (root / f"{_PT}/test_direct.py").write_text(
        "import ditto_app.service\n# t2\n", "utf-8"
    )
    _commit(root, "c2-full")

    # 3. incomplete_escalated: unowned python file forces sel.incomplete=True
    (root / "scripts").mkdir(exist_ok=True)
    (root / "scripts/orphan.py").write_text("X = 1\n", "utf-8")
    (root / _SVC).write_text("VALUE = 12\n", "utf-8")
    (root / f"{_PT}/test_isolated.py").write_text(
        "def test_ok():\n    assert 1 == 1\n", "utf-8"
    )
    _commit(root, "c3-inc")

    rows = rep.replay(root, base, limit=10)
    assert [r.category for r in rows] == [
        "affected_verified",
        "full_complete",
        "incomplete_escalated",
    ]
    assert rows[2].incomplete_reason != ""
    assert rows[2].unreached == []
    assert rows[2].selected_tests is None

    monkeypatch.chdir(root)
    assert rep.main(["--since", base, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    summary = payload["summary"]
    assert summary["replayed"] == 3
    assert summary["affected_verified"]["commits"] == 1
    assert summary["affected_verified"]["changed_tests"] == 1
    assert summary["affected_verified"]["unreached_tests"] == 0
    assert summary["full_complete"] == {
        "commits": 1,
        "changed_tests": 1,
        "unreached_tests": 0,
    }
    assert summary["incomplete_escalated"] == {
        "commits": 1,
        "changed_tests_excluded": 1,
    }

    assert rep.main(["--since", base]) == 0
    text_out = capsys.readouterr().out
    assert "1 affected_verified, 1 full_complete, 1 incomplete_escalated" in text_out
    assert "affected_verified 0/1" in text_out
    assert "full_complete 0/1" in text_out
    assert "incomplete_escalated N/A (1 tests excluded)" in text_out
    assert "unreached N/A (incomplete:" in text_out

    # --limit without --since also works cleanly
    assert rep.main(["--limit", "3", "--format", "json"]) == 0
    payload_no_since = json.loads(capsys.readouterr().out)
    assert payload_no_since["summary"]["replayed"] == 3


def test_replay_limit_zero_orphan_since_fixture_widening_and_git_dir_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ws(tmp_path, {"docs/note.md": "# base\n"})
    # Root commit already tracks production source; orphan --since must skip it safely
    base = _commit(root, "root-commit")

    # 1. Prod .py + non-.py fixture + test_fix.py (no direct import of _SVC) ->
    #    affected_plan widens apps/backend/tests via fixture, so unreached == []
    (root / _SVC).write_text("VALUE = 20\n", "utf-8")
    fix_data = root / "apps/backend/tests/fixtures/data.json"
    fix_data.parent.mkdir(parents=True, exist_ok=True)
    fix_data.write_text('{"k": 1}\n', "utf-8")
    (root / "apps/backend/tests/test_fix.py").write_text(
        "def test_fixture_only():\n    assert True\n", "utf-8"
    )
    (root / "docs/note.md").write_text("# plain 100644 prose\n", "utf-8")
    _commit(root, "c1-fixture-and-plain-prose")

    # 2. Make docs/note.md 100755 at HEAD so leaked GIT_DIR would poison c1
    (root / "docs/note.md").chmod(0o755)
    (root / "docs/note.md").write_text("# exec at head\n", "utf-8")
    _commit(root, "c2-head-exec-prose")

    # Create an unrelated orphan branch commit to use as orphan --since
    _git(root, "checkout", "-q", "--orphan", "orphan-base")
    _git(root, "rm", "-rfq", ".")
    (root / "orphan.txt").write_text("orphan\n", "utf-8")
    orphan_sha = _commit(root, "orphan-root")
    _git(root, "checkout", "-q", "main")

    # limit <= 0 returns [] immediately without running rev-list
    assert rep.replay(root, base, limit=0) == []
    assert rep.replay(root, base, limit=-5) == []
    with pytest.raises(SystemExit) as exc_info:
        rep.main(["--limit", "0"])
    assert exc_info.value.code == 2

    # Orphan --since includes root-commit in rev-list unless --min-parents=1 is passed
    orphan_rows = rep.replay(root, orphan_sha, limit=10)
    assert len(orphan_rows) == 1
    assert orphan_rows[0].subject == "c1-fixture-and-plain-prose"
    assert orphan_rows[0].category == "affected_verified"
    assert orphan_rows[0].unreached == []
    assert "apps/backend/tests/test_fix.py" in orphan_rows[0].changed_tests

    # GIT_DIR pointing to host repo (where HEAD has 100755 prose) must NOT poison c1
    monkeypatch.setenv("GIT_DIR", str(root / ".git"))
    rows_with_git_dir = rep.replay(root, base, limit=10)
    assert len(rows_with_git_dir) == 1
    assert rows_with_git_dir[0].level == "backend"
    assert rows_with_git_dir[0].category == "affected_verified"
    assert rows_with_git_dir[0].unreached == []


def test_high_risk_dual_exit5_escalates_check_and_pit_and_solo_pit_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """High-risk exit-5 must never skip task pit; solo pit exit-5 must fail closed."""
    pit_file = "packages/data/tests/unit/test_pit_guard.py"
    plan = rm.AffectedPlan(
        "high-risk",
        (
            rm.AffectedStep("fast-tests", ["pytest", "fast"], lane="fast"),
            rm.AffectedStep("pit-tests", ["pytest", "pit"], lane="pit"),
        ),
        (),
        (pit_file,),
        1,
        pit_files=(pit_file,),
    )

    # Case 1: fast + pit both exit 5 -> escalate to both `task check` and `task pit`.
    executed_cmds: list[list[str]] = []

    def _fake_run_cmd(
        cmd: Any, _root: Path, _env: dict[str, str], _quiet: bool
    ) -> tuple[int, str]:
        cmd_list = list(cmd)
        executed_cmds.append(cmd_list)
        if cmd_list[:2] == ["pytest", "fast"] or cmd_list[:2] == ["pytest", "pit"]:
            return 5, "no tests ran"
        return 0, "ok"

    monkeypatch.setattr(rm, "_run_cmd", _fake_run_cmd)
    rc = rm.run_affected(tmp_path, plan, {}, out_format="text")
    assert rc == 0
    assert ["task", "check", "--", "--include-pit"] in executed_cmds
    assert ["task", "pit"] not in executed_cmds

    # Case 2: Solo pit lane exits 5 (no fast escalation) -> fail closed on evidence.
    solo_plan = rm.AffectedPlan(
        "high-risk",
        (rm.AffectedStep("pit-tests", ["pytest", "pit"], lane="pit"),),
        (),
        (pit_file,),
        1,
        pit_files=(pit_file,),
    )
    executed_cmds.clear()
    failures: list[dict[str, object]] = []
    rc_solo = rm.run_affected(
        tmp_path, solo_plan, {}, out_format="text", failures_out=failures
    )
    assert rc_solo == 1
    assert len(executed_cmds) == 1
    assert executed_cmds[0][:2] == ["pytest", "pit"]
    assert any(
        "mandatory planned file(s) missing" in str(f.get("root_cause", ""))
        for f in failures
    )

    # Case 3: fast exits 5 while pit passes with only 1 of 2 planned PIT files ->
    # escalation MUST still run `task pit` (never trust incomplete pit pass).
    pit_a = "packages/data/tests/unit/test_pit_a.py"
    pit_b = "packages/data/tests/unit/test_pit_b.py"
    partial_plan = rm.AffectedPlan(
        "high-risk",
        (
            rm.AffectedStep("fast-tests", ["pytest", "fast"], lane="fast"),
            rm.AffectedStep("pit-tests", ["pytest", "pit"], lane="pit"),
        ),
        (),
        (pit_a, pit_b),
        2,
        pit_files=(pit_a, pit_b),
    )
    executed_cmds.clear()

    def _fake_partial_pit(
        cmd: Any, _root: Path, _env: dict[str, str], _quiet: bool
    ) -> tuple[int, str]:
        cmd_list = list(cmd)
        executed_cmds.append(cmd_list)
        if cmd_list[:2] == ["pytest", "fast"]:
            return 5, "no tests ran"
        if cmd_list[:2] == ["pytest", "pit"]:
            junit = next(
                a.split("=", 1)[1] for a in cmd_list if a.startswith("--junitxml=")
            )
            Path(junit).write_text(
                '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
                '<testcase classname="packages.data.tests.unit.test_pit_b"'
                ' name="test_b"/></testsuite></testsuites>',
                encoding="utf-8",
            )
            return 0, "1 passed"
        return 0, "ok"

    monkeypatch.setattr(rm, "_run_cmd", _fake_partial_pit)
    rc_partial = rm.run_affected(tmp_path, partial_plan, {}, out_format="text")
    assert rc_partial == 0
    assert ["task", "check", "--", "--include-pit"] in executed_cmds
    assert ["task", "pit"] not in executed_cmds


def test_run_affected_emits_advisory_patch_coverage_preview_without_failing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Backend affected runs pass --cov flags and emit advisory patch coverage gap."""
    root = _ws(tmp_path)
    _commit(root, "base")
    # Add 10 executable lines to _SVC; fake fast lane covers 8/10 (80% < 90%).
    (root / _SVC).write_text(
        "\n".join(f"X_{i} = {i}" for i in range(1, 11)) + "\n", encoding="utf-8"
    )

    cov_and_junit_script = (
        "import json, pathlib, sys; "
        "jp = next(a.split('=',1)[1] for a in sys.argv "
        "if a.startswith('--junitxml=')); "
        "cp = next(a.split(':',1)[1] for a in sys.argv "
        "if a.startswith('--cov-report=json:')); "
        "assert any(a.startswith('--cov=packages/app/src/ditto_app') "
        "for a in sys.argv); "
        "pathlib.Path(jp).write_text("
        '\'<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
        '<testcase classname="packages.app.tests.test_direct" name="test_ok"/>'
        "</testsuite></testsuites>', encoding='utf-8'); "
        "pathlib.Path(cp).write_text(json.dumps({'files': {"
        "'packages/app/src/ditto_app/service.py': {"
        "'executed_lines': [1, 2, 3, 4, 5, 6, 7, 8], 'missing_lines': [9, 10], "
        "'missing_branches': []}}}), encoding='utf-8')"
    )
    plan = rm.AffectedPlan(
        "backend",
        (
            _step("lint", "import sys; sys.exit(0)"),
            _step("fast-tests", cov_and_junit_script, "fast"),
        ),
        (),
        (f"{_PT}/test_direct.py",),
        1,
        cov_targets=("packages/app/src/ditto_app",),
    )
    rc = rm.run_affected(root, plan, {})
    assert rc == 0
    out = capsys.readouterr().out
    assert "[patch-coverage-preview] WARN" in out
    assert "8/10" in out
    assert "80.00%" in out
    assert "need >= 1 more" in out
    assert "packages/app/src/ditto_app/service.py:9" in out
    assert "packages/app/src/ditto_app/service.py:10" in out


def test_run_affected_static_fail_fast_skips_heavy_test_lanes(
    tmp_path: Path,
) -> None:
    """When any Phase 1 static step fails, Phase 2 test lanes must not launch."""
    root = _ws(tmp_path)
    marker = root / "test-lane-ran.txt"
    plan = rm.AffectedPlan(
        "backend",
        (
            _step("types", "import sys; sys.exit(2)"),
            _step(
                "fast-tests",
                f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')",
                "fast",
            ),
        ),
        (),
        (f"{_PT}/test_direct.py",),
        1,
    )
    rc = rm.run_affected(root, plan, {})
    assert rc == 1
    assert not marker.exists()


def test_runner_import_isolation_nested_json_repro_and_web_scripts_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Runner stays decoupled from ditto_* packages and propagates inner failures."""
    # 1. Importing runner must NOT load ditto_* runtime packages.
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, tooling.agent_harness.runner; "
            "bad = sorted(m for m in sys.modules if m.startswith('ditto_')); "
            "assert not bad, bad",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr

    # 2. Nested full_check failure block is recovered verbatim for JSON consumers.
    nested_output = (
        "verify: start type-all: task type-all\n"
        "verify: type-all: FAILED (1) in 4.2s\n"
        "verify: FAILURE [type-all] (exit 1)\n"
        "  targets: packages/risk/src/ditto_risk/limits.py:12:4\n"
        "  cause: error[invalid-assignment]: bad type\n"
        "  repro: task type-all\n"
    )
    recovered = rm.summarize_failure(
        rm.AffectedStep("task check-static", ["task", "check-static"]), 1, nested_output
    )
    assert recovered["step"] == "type-all"
    assert recovered["targets"] == ["packages/risk/src/ditto_risk/limits.py:12:4"]
    assert recovered["repro_cmd"] == "task type-all"
    assert "invalid-assignment" in recovered["root_cause"]

    # 3. Web script/config edits include web-scripts-test; plain src edits do not.
    for p in (
        "apps/web/scripts/related-unit-tests.mjs",
        "apps/web/package.json",
        "apps/web/tsconfig.json",
        "apps/web/dependency-cruiser.config.mjs",
    ):
        assert ["task", "web-scripts-test"] in rm.verification_commands(
            "web", [p], root=REPO_ROOT
        )
    assert ["task", "web-scripts-test"] not in rm.verification_commands(
        "web", ["apps/web/src/app.tsx"], root=REPO_ROOT
    )

    # 4. execute_commands sets DITTO_REUSE_WEB_BUILD=auto without overriding '0'.
    seen_envs: list[dict[str, str]] = []

    def fake_run_cmd(
        _cmd: Any, _root: Path, env: dict[str, str], _cap: bool
    ) -> tuple[int, str]:
        seen_envs.append(dict(env))
        return 0, "ok"

    monkeypatch.setattr(rm, "_run_cmd", fake_run_cmd)
    rm.execute_commands([["task", "test-system"]], tmp_path, {})
    rm.execute_commands(
        [["task", "test-system"]], tmp_path, {"DITTO_REUSE_WEB_BUILD": "0"}
    )
    assert seen_envs[0]["DITTO_REUSE_WEB_BUILD"] == "auto"
    assert seen_envs[1]["DITTO_REUSE_WEB_BUILD"] == "0"

    # 5. DITTO_LOCAL_PATCH_COV_PREVIEW=0 disables --cov instrumentation.
    _, cfg_off = rm._make_patch_cov(
        rm.AffectedPlan("backend", (), (), (), cov_targets=("packages/app/src/a",)),
        {"DITTO_LOCAL_PATCH_COV_PREVIEW": "0"},
    )
    assert cfg_off is None
