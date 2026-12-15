"""Unified native tach impact graph, affected ladder, pre-push, and replay tests."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tooling.agent_harness import impact_scope as isc
from tooling.agent_harness import replay as rep
from tooling.agent_harness import runner as rm

REPO_ROOT = Path(__file__).resolve().parents[3]
_APP = "packages/app/src/ditto_app"
_SVC = f"{_APP}/service.py"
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
    "packages/app/tests/__init__.py": "",
    "packages/app/tests/conftest.py": "",
    "packages/app/tests/test_direct.py": "import ditto_app.service\n",
    "packages/app/tests/test_indirect.py": "from ditto_app.wiring import VALUE\n",
    "packages/app/tests/test_isolated.py": "def test_ok():\n    assert True\n",
    "packages/app/tests/test_other.py": "import ditto_app.other\n",
    "packages/app/tests/test_dynamic.py": (
        "import importlib\nN='x'\ndef test_x(): importlib.import_module(N)\n"
    ),
    "packages/app/tests/test_spawn.py": (
        "import subprocess,sys\n"
        "def test_x(m): subprocess.run([sys.executable,'-m',m])\n"
    ),
    "packages/app/tests/helper.py": "from ditto_app.service import VALUE\n",
    "packages/app/tests/unit/test_via_helper.py": (
        "from packages.app.tests.helper import VALUE\n"
    ),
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
    '\'<testsuites><testsuite><testcase classname="a.t" name="x" '
    'time="0.01"/></testsuite></testsuites>\')'
)


def _ws(tmp_path: Path, extra: dict[str, str] | None = None) -> Path:
    for rel, src in {**_TREE, **(extra or {})}.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, "utf-8")
    return tmp_path


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def _commit(root: Path, msg: str = "fx") -> str:
    if not (root / ".git").exists():
        for a in (
            ("init", "-q", "-b", "main"),
            ("config", "user.name", "T"),
            ("config", "user.email", "t@e"),
        ):
            _git(root, *a)
    _git(root, "add", ".")
    _git(root, "commit", "-qm", msg)
    return _git(root, "rev-parse", "HEAD")


def test_native_tach_impact_selection_conftest_opaque_deleted_and_pit(
    tmp_path: Path,
) -> None:
    pit_t = "packages/app/tests/test_pit.py"
    root = _ws(
        tmp_path,
        {
            "packages/app/tests/unit/conftest.py": "import ditto_app.other\n",
            pit_t: (
                "import pytest, ditto_app.service\n"
                "@pytest.mark.pit\ndef test_p(): pass\n"
            ),
        },
    )
    g = isc.load_module_graph(root)
    assert not g.incomplete
    sel = isc.select_affected_tests(g, [_SVC])
    assert not sel.incomplete
    assert {
        "packages/app/tests/test_direct.py",
        "packages/app/tests/test_indirect.py",
        "packages/app/tests/test_other.py",
        "packages/app/tests/unit/test_via_helper.py",
        "apps/backend/tests/test_route.py",
        "packages/app/tests/test_dynamic.py",
        "packages/app/tests/test_spawn.py",
        pit_t,
    } <= set(sel.selected)
    assert "packages/app/tests/test_isolated.py" not in sel.selected
    assert sel.pit_selected == (pit_t,)
    assert isc.select_affected_tests(
        g, ["packages/app/tests/test_isolated.py"]
    ).selected == ("packages/app/tests/test_isolated.py",)
    assert (
        "packages/app/tests/test_isolated.py"
        in isc.select_affected_tests(g, ["packages/app/tests/conftest.py"]).selected
    )
    assert (
        "packages/app/tests/unit/test_via_helper.py"
        in isc.select_affected_tests(g, [f"{_APP}/other.py"]).selected
    )
    assert isc.select_affected_tests(g, ["tooling/x/base.py"]).incomplete
    assert isc.select_affected_tests(g, ["tooling/x/tool.py"]).incomplete
    assert isc.select_affected_tests(g, [f"{_APP}/schema.sql"]).widened_trees == (
        "apps/backend/tests",
        "packages/app/tests",
    )
    assert isc.select_affected_tests(g, ["config/default.yaml"]).incomplete
    (root / "scripts").mkdir()
    (root / "scripts/orphan.py").write_text("X = 1\n", "utf-8")
    (root / f"{_APP}/rel_dyn.py").write_text(
        "import importlib\n"
        "def f(): return importlib.import_module('.service', __package__)\n",
        "utf-8",
    )
    g2 = isc.load_module_graph(root)
    assert isc.select_affected_tests(g2, [f"{_APP}/rel_dyn.py"]).incomplete
    assert isc.select_affected_tests(
        g2._replace(tach_map=g.tach_map), ["scripts/orphan.py"]
    ).incomplete
    (root / f"{_APP}/broken.py").write_text("def broken(:\n", "utf-8")
    assert isc.load_module_graph(root).incomplete


def test_affected_plan_backend_web_stale_route_tree_and_ladder_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _ws(tmp_path)
    p_be = rm.affected_plan("backend", [_SVC], root=root)
    assert p_be is not None
    assert {"format", "lint", "types", "arch", "fast-tests"} <= {
        s.label for s in p_be.steps
    }
    assert next(s for s in p_be.steps if s.label == "types").command == [
        "task",
        "type-all",
    ]

    p_t = rm.affected_plan(
        "backend-tests", ["packages/app/tests/test_isolated.py"], root=root
    )
    assert p_t is not None
    assert next(s for s in p_t.steps if s.label == "types").command == [
        "task",
        "type",
        "--",
        "--tests",
    ]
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
    stale = rm.affected_plan("web", ["apps/web/src/app.tsx"], root=root)
    assert stale is not None
    assert stale.steps[0].label == "route-tree-freshness"
    assert rm.run_affected(root, stale, dict(os.environ)) != 0
    assert rt.read_text("utf-8") == "// original\n"

    fresh = rf.stat().st_mtime + 10.0
    os.utime(rt, (fresh, fresh))
    os.utime(rf.parent, (fresh - 5.0, fresh - 5.0))
    monkeypatch.setattr(
        rm.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess([], 0, "src/app.test.tsx\n", ""),
    )
    wp = rm.affected_plan("web", ["apps/web/src/app.tsx"], root=root)
    assert wp is not None
    assert wp.selected == ("src/app.test.tsx",)
    assert any(
        s.label == "web-tests" and s.command[:3] == ["pnpm", "exec", "vitest"]
        for s in wp.steps
    )

    monkeypatch.undo()

    def step(lbl: str, code: str, lane: str = "") -> rm.AffectedStep:
        return rm.AffectedStep(lbl, [sys.executable, "-c", code], lane=lane)

    fail_p = rm.AffectedPlan(
        "backend",
        (step("fast", _JUNIT, "fast"), step("types", "import sys; sys.exit(3)")),
        ("note-1",),
        (),
    )
    assert rm.run_affected(root, fail_p, dict(os.environ)) == 1
    out = capsys.readouterr().out
    assert "note-1" in out
    assert "FAILED (3)" in out

    real_run = subprocess.run
    monkeypatch.setattr(
        rm.subprocess,
        "run",
        lambda cmd, *a, **kw: (
            subprocess.CompletedProcess(cmd, 7)
            if cmd == ["task", "check"]
            else real_run(cmd, *a, **kw)
        ),
    )
    for lane, exp in (("fast", 7), ("pit", 0), ("tooling", 0)):
        plan = rm.AffectedPlan(
            "backend", (step(lane[0], "import sys; sys.exit(5)", lane),), (), ()
        )
        assert rm.run_affected(root, plan, {}) == exp


def test_structured_failure_summary_json_and_runner_telemetry(tmp_path: Path) -> None:
    root = _ws(tmp_path)
    py_out = (
        "FAILED packages/app/tests/test_direct.py::test_boom - AssertionError: bad\n"
        "E       AssertionError: bad value\n"
    )
    py_s = rm.summarize_failure(
        rm.AffectedStep("fast-tests", ["pytest"], "fast"), 1, py_out
    )
    assert py_s["targets"] == ["packages/app/tests/test_direct.py::test_boom"]
    assert (
        "AssertionError" in py_s["root_cause"],
        "repro:" in rm.format_failure_summary(py_s),
    ) == (True, True)
    st_out = "error[invalid-return-type]: bad\n  --> packages/app/src/a.py:12:4\n"
    st_s = rm.summarize_failure(
        rm.AffectedStep("types", ["task", "type-all"]), 1, st_out
    )
    assert (st_s["targets"], st_s["repro_cmd"]) == (
        ["packages/app/src/a.py:12:4"],
        "task type-all",
    )
    assert "invalid-return-type" in st_s["root_cause"]
    fails_j: list[dict[str, object]] = []
    cmd = [sys.executable, "-c", f"print({py_out!r}); import sys; sys.exit(1)"]
    jp = rm.AffectedPlan(
        "backend",
        (rm.AffectedStep("fast-tests", cmd, "fast"),),
        (),
        ("packages/app/tests/test_direct.py",),
        10,
    )
    assert (
        rm.run_affected(
            root,
            jp,
            dict(os.environ),
            out_format="json",
            event="verify-push",
            failures_out=fails_j,
        )
        == 1
    )
    assert [f["targets"] for f in fails_j] == [
        ["packages/app/tests/test_direct.py::test_boom"]
    ]
    tel = (root / ".cache/ditto-agent-harness/telemetry.jsonl").read_text("utf-8")
    assert ('"source": "runner"' in tel, '"selection_ratio": 0.1' in tel) == (
        True,
        True,
    )


def test_pre_push_verify_push_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _ws(tmp_path)
    base = _commit(root, "base")
    _git(root, "checkout", "-q", "-b", "feat")
    (root / _SVC).write_text("VALUE = 2\n", "utf-8")
    (root / "packages/app/tests/test_new.py").write_text(
        "import ditto_app.service\n", "utf-8"
    )
    _commit(root, "c1")
    (root / f"{_APP}/other.py").write_text(
        "from .service import VALUE\nX = 1\n", "utf-8"
    )
    (root / "packages/app/tests/test_alone.py").write_text(
        "def test_x(): pass\n", "utf-8"
    )
    _commit(root, "c2")

    assert rm.default_base_ref(root) == "main"
    assert _SVC in rm.branch_changed_paths(root, "main")
    assert [r.unreached for r in rep.replay(root, base, limit=10)] == [
        [],
        ["packages/app/tests/test_alone.py"],
    ]

    monkeypatch.chdir(root)
    assert isc.main(["report", "--base", base, "--head", "HEAD"]) == 0
    assert "packages/app/tests" in capsys.readouterr().out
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
    monkeypatch.setattr(
        rm,
        "verification_decision",
        lambda _r, _p, verifier=rm.run_verification, *, now=None: (
            seen.append(verifier.__name__),
            {},
        )[1],
    )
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
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", base)
    monkeypatch.setenv("PRE_COMMIT_TO_REF", head)
    assert rm.main(["--event", "pre-push"]) == 0
    pp_err = capsys.readouterr().err
    assert ("task backend-static" in pp_err, "task verify-push" in pp_err) == (
        True,
        True,
    )
    monkeypatch.setenv("PRE_COMMIT_TO_REF", base)
    assert rm.main(["--event", "pre-push"]) == 1
    assert "checked out" in capsys.readouterr().err
    monkeypatch.setenv("PRE_COMMIT_TO_REF", rm.ZERO_SHA)
    assert rm.main(["--event", "pre-push"]) == 0
    assert "branch deletion" in capsys.readouterr().err
    monkeypatch.delenv("PRE_COMMIT_FROM_REF")
    monkeypatch.delenv("PRE_COMMIT_TO_REF")
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(f"refs/heads/feat {head} refs/heads/feat {base}\n")
    )
    assert rm.main(["--event", "pre-push"]) == 0
    assert "task backend-static" in capsys.readouterr().err
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", base)
    monkeypatch.setenv("PRE_COMMIT_TO_REF", head)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    (root / "dirty.txt").write_text("x\n", "utf-8")
    assert rm.main(["--event", "pre-push"]) == 1
    assert "clean worktree" in capsys.readouterr().err
    (root / "dirty.txt").unlink()
    ex = root / "packages/app/exec.sh"
    ex.write_text("#!/bin/sh\n", "utf-8")
    ex.chmod(0o755)
    monkeypatch.setenv("PRE_COMMIT_TO_REF", _commit(root, "exec"))
    assert rm.main(["--event", "pre-push"]) == 0
    err_ex = capsys.readouterr().err
    assert ("non-plain file mode" in err_ex, "task check" in err_ex) == (True, True)


@pytest.mark.slow
def test_real_repository_unified_tach_graph_and_web_related_tests() -> None:
    g = isc.load_module_graph(REPO_ROOT)
    assert not g.incomplete
    assert len(g.files) > 1500
    assert 0 < len(g.always_selected) < 40
    k_src = "packages/kernel/src/ditto_kernel/identity.py"
    s_src = "packages/application/src/ditto_application/commands/strategy.py"
    cases = (
        (
            k_src,
            (
                "packages/kernel/tests/unit/test_identity.py",
                "apps/backend/tests/unit/test_main_unit.py",
            ),
        ),
        (
            s_src,
            (
                "packages/application/tests/unit/commands/test_strategy_unit.py",
                "apps/backend/tests/unit/api/routes/test_strategy_routes_unit.py",
            ),
        ),
        (
            "tooling/contracts/export_openapi.py",
            ("apps/backend/tests/unit/api/test_openapi_snapshot_unit.py",),
        ),
    )
    for src, targets in cases:
        res = isc.select_affected_tests(g, [src])
        assert set(targets) <= set(res.selected)
    # Package edits do not pull unrelated tooling subprocess tests; tooling edits do.
    p_sel = isc.select_affected_tests(g, [k_src])
    assert "tooling/agent_harness/tests/test_hook.py" not in p_sel.tooling_selected
    t_sel = isc.select_affected_tests(g, ["tooling/agent_harness/policy.py"])
    assert "tooling/agent_harness/tests/test_hook.py" in t_sel.tooling_selected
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
