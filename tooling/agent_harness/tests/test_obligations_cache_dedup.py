"""Tests for monotonic obligations, __init__ closure, graph cache, and nodeid dedup."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path

import pytest

from tooling.agent_harness import full_check as fc
from tooling.agent_harness import impact_scope as isc
from tooling.agent_harness import policy as pm
from tooling.agent_harness import runner as rm
from tooling.agent_harness.tests._git_helpers import git as _git
from tooling.agent_harness.tests._git_helpers import git_output, isolate_git_env
from tooling.agent_harness.tests._git_helpers import init_repo as _init

_TACH = (
    'source_roots = ["packages/app/src", "packages/extra/src", "packages/data/src"]\n'
    '[[modules]]\npath = "ditto_app"\ndepends_on = []\n'
    '[[modules]]\npath = "ditto_extra"\ndepends_on = ["ditto_app"]\n'
    '[[modules]]\npath = "ditto_data"\ndepends_on = []\n'
    '[[modules]]\npath = "ditto_nosrc"\ndepends_on = []\n'
)


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")


def test_monotonic_obligations_composition_and_escalation_invariants(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init(repo)
    _write_files(
        repo,
        {
            "tach.toml": _TACH,
            "packages/data/src/ditto_data/__init__.py": "",
            "packages/data/src/ditto_data/lake/__init__.py": "",
            "packages/data/src/ditto_data/lake/adapter.py": "VAL = 1\n",
            "packages/data/AGENTS.md": "# data guide\n",
            "packages/data/tests/unit/test_adapter.py": (
                "import pytest, ditto_data.lake.adapter\n"
                "@pytest.mark.pit\n"
                "def test_ok(): assert True\n"
            ),
            "apps/web/DESIGN.md": "# design\n",
            "apps/web/src/main.tsx": "export const x = 1;\n",
        },
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")

    # Data-lake adapter + plain 100644 AGENTS.md -> backend affected + PIT +
    # harness-validate, NO web/system/full escalation.
    be_paths = [
        "packages/data/src/ditto_data/lake/adapter.py",
        "packages/data/AGENTS.md",
    ]
    ob = pm.compute_obligations(be_paths, root=repo)
    assert ob.backend_affected is True
    assert ob.backend_prod is True
    assert ob.pit_gate is True
    assert ob.harness_validate is True
    assert ob.web_affected is False
    assert ob.system_e2e is False
    assert ob.full_check_escalation is False
    assert ob.escalation_reasons == ()
    assert pm.classify_diff(be_paths, root=repo) == "high-risk"

    g = isc.load_module_graph(repo)
    plan = rm.affected_plan("high-risk", be_paths, root=repo, graph=g)
    assert plan is not None
    assert "packages/data/tests/unit/test_adapter.py" in plan.selected
    assert "packages/data/tests/unit/test_adapter.py" in plan.pit_files
    assert "harness-validate" in [s.label for s in plan.steps]
    assert "web-tests" not in [s.label for s in plan.steps]

    # Executable bit and symlink on AGENTS.md escalate while preserving pit_gate.
    agents_file = repo / "packages/data/AGENTS.md"
    agents_file.chmod(0o755)
    ob_exec = pm.compute_obligations(be_paths, root=repo)
    assert ob_exec.full_check_escalation is True
    assert ob_exec.pit_gate is True
    assert any("AGENTS.md" in r for r in ob_exec.escalation_reasons)
    assert rm.affected_plan("high-risk", be_paths, root=repo, graph=g) is None
    agents_file.chmod(0o644)

    agents_file.unlink()
    agents_file.symlink_to("target.md")
    ob_sym = pm.compute_obligations(be_paths, root=repo)
    assert ob_sym.full_check_escalation is True
    assert ob_sym.pit_gate is True
    assert rm.affected_plan("high-risk", be_paths, root=repo, graph=g) is None
    agents_file.unlink()
    agents_file.write_text("# data guide\n", encoding="utf-8")

    # Harness policy code escalates too.
    ob_harness = pm.compute_obligations(
        [*be_paths, "tooling/agent_harness/policy.py"], root=repo
    )
    assert ob_harness.full_check_escalation is True
    assert ob_harness.pit_gate is True
    assert ob_harness.harness_validate is True

    # Contract transport + unknown preserves contract_gate + system_e2e.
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

    # Root tests/system/* ALWAYS preserves system_e2e and task test-system.
    for sys_paths in (
        ["tests/system/outage.spec.ts"],
        ["tests/system/outage.spec.ts", "apps/web/src/main.tsx"],
    ):
        ob_sys = pm.compute_obligations(sys_paths, root=repo)
        assert ob_sys.system_e2e is True
        assert ob_sys.full_check_escalation is True
        cmds_sys = rm.verification_commands(
            pm.classify_diff(sys_paths, root=repo), sys_paths, root=repo
        )
        assert ["task", "test-system"] in cmds_sys

    # apps/web/DESIGN.md is NOT stripped as prose in _web_plan (monotonicity).
    assert (
        rm.affected_plan(
            "web", ["apps/web/DESIGN.md", "apps/web/src/main.tsx"], root=repo
        )
        is None
    )


def test_obligations_frontend_gates_cumulative_merge_base_and_dry_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo_cum"
    _init(repo)
    _write_files(
        repo,
        {
            "tach.toml": _TACH,
            "packages/data/src/ditto_data/lake/adapter.py": "VAL = 1\n",
            "packages/data/AGENTS.md": "# data guide\n",
            "packages/data/tests/unit/test_adapter.py": "def test_ok(): assert True\n",
        },
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    be_paths = [
        "packages/data/src/ditto_data/lake/adapter.py",
        "packages/data/AGENTS.md",
    ]
    mix = ["apps/web/src/api/transport.ts", "unexpected/new_script.py"]

    # Frontend gate scripts stay consistent across classifier, obligations, & liveness.
    fg_path = "tooling/quality/frontend_gates.mjs"
    assert pm.path_categories(fg_path) == {"web"}
    assert pm.classify_diff([fg_path]) == "web"
    ob_fg = pm.compute_obligations([fg_path])
    assert ob_fg.web_affected is True
    assert ob_fg.full_check_escalation is False
    assert "frontend-gates" in ob_fg.tooling_tests
    assert fg_path in pm.policy_liveness_targets()[0]

    # Multi-commit merge-base cumulative obligations preserve earlier contract commit.
    _git(repo, "checkout", "-qb", "feat")
    _write_files(repo, {"contracts/openapi/v1.json": '{"openapi":"3.1.0"}\n'})
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "c1 contract")
    (repo / "packages/data/tests/unit/test_adapter.py").write_text(
        "import pytest, ditto_data.lake.adapter\n"
        "@pytest.mark.pit\ndef test_ok(): assert 1 == 1\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "c2 test tweak")
    cum_paths = rm.branch_changed_paths(repo, "main")
    ob_cum = pm.compute_obligations(cum_paths, root=repo)
    assert ob_cum.contract_gate is True
    assert ob_cum.system_e2e is True

    # Monotonicity invariant: Obligations(A | B) covers Obligations(A) U Obligations(B).
    sample_sets = (
        ["packages/risk/src/ditto_risk/a.py"],
        ["packages/data/AGENTS.md"],
        ["apps/web/src/features/today/view.tsx"],
        ["contracts/openapi/v1.json"],
        ["tests/system/outage.spec.ts"],
        ["unexpected/unknown.tool"],
        [fg_path],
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

    # --full --dry-run on non-empty paths still marks explicit --full escalation.
    assert (
        rm.verify_paths(repo, be_paths, full=True, dry_run=True, out_format="json") == 0
    )
    full_json = json.loads(capsys.readouterr().out)
    assert full_json["obligations"]["full_check_escalation"] is True
    assert "explicit --full flag" in full_json["escalation_reasons"]


def test_verify_push_dry_run_and_execution_cover_branch_and_pending_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    isolate_git_env(monkeypatch)
    repo = tmp_path / "repo"
    _init(repo)
    old, new = "apps/web/src/old.ts", "apps/web/src/new.ts"
    risk = "packages/risk/src/ditto_risk/limits.py"
    _write_files(repo, {old: "export const n = 1;", risk: "LIMIT = 1"})
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    base = git_output(repo, "rev-parse", "HEAD")
    # A caller in another worktree at the same base must not hide the branch.
    other = tmp_path / "other"
    _git(repo, "worktree", "add", "--detach", str(other), base)
    _git(repo, "checkout", "-qb", "feature")
    service = "packages/app/src/ditto_app/service.py"
    _git(repo, "config", "core.quotePath", "true")
    view = "apps/web/src/行情.ts"
    _write_files(repo, {service: "X = 1", view: "export const x = 1;"})
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "cross-stack")
    _write_files(repo, {"README.md": "notes"})
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "docs only")

    # Capture the actual task boundary, including the frozen paths passed to check.
    task = tmp_path / "task"
    task.write_text(
        '#!/bin/sh\n[ "$1" = --version ] && exit 0\n'
        'echo "$@" >> ../commands\n'
        'if [ "$1" = check ]; then\n'
        '  echo "$DITTO_VERIFICATION_FROZEN_PATHS" > ../paths\nfi\n',
        encoding="utf-8",
    )
    task.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.chdir(repo)
    foreign = Path(git_output(other, "rev-parse", "--absolute-git-dir"))
    monkeypatch.setenv("GIT_DIR", str(foreign))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_INDEX_FILE", str(foreign / "index"))
    commands = tmp_path / "commands"
    assert rm.main(["--event", "check-changed", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["scope"] == "none"
    push = ["--event", "verify-push", "--base", base, "--format", "json"]
    assert rm.main([*push, "--dry-run"]) == 0
    clean = json.loads(capsys.readouterr().out)
    assert clean["scope"] == "cross-stack"
    assert clean["obligations"]["system_e2e"]
    assert [s["command"][1] for s in clean["steps"]] == ["check", "test-system"]

    assert fc._resolve_changed_paths(repo, base) == sorted([service, view, "README.md"])
    assert rm._candidate_identity(repo) == (
        git_output(repo, "rev-parse", "--short=12", "HEAD"),
        False,
    )

    _git(repo, "mv", old, new)
    (repo / risk).unlink()
    contract = "apps/web/src/api/transport.ts"
    _write_files(repo, {contract: "export const send = 1;"})
    assert pm.changed_paths(repo) == sorted([old, new, risk, contract])
    assert rm.main([*push, "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert set(plan["trigger_paths"]) == {service, view, old, new, risk, contract}
    for gate in ("pit_gate", "contract_gate", "system_e2e"):
        assert plan["obligations"][gate]
    expected = [
        ["task", "check", "--", "--include-pit", "--base", base],
        ["task", "test-system"],
    ]
    assert [s["command"] for s in plan["steps"]] == expected
    assert not commands.exists()
    assert rm.main(push) == 0
    assert commands.read_text().splitlines() == [" ".join(c[1:]) for c in expected]
    assert set(json.loads((tmp_path / "paths").read_text())) == {
        service,
        view,
        "README.md",
        old,
        new,
        risk,
        contract,
    }


def test_init_submodule_closure_leaf_modules_and_content_verified_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "ws"
    files: dict[str, str] = {
        "tach.toml": _TACH,
        "pyproject.toml": '[project]\nname = "demo"\n',
        "packages/app/src/ditto_app/__init__.py": "",
        "packages/app/src/ditto_app/unused_leaf.py": "UNUSED = 1\n",
        "packages/app/src/ditto_app/base_dep.py": "BASE = 1\n",
        "packages/app/src/ditto_app/utils/__init__.py": "# utils init\n",
        "packages/app/src/ditto_app/utils/a.py": "A = 1\n",
        "packages/app/src/ditto_app/utils/b.py": "B = 2\n",
        "packages/app/src/ditto_app/utils/c.py": "C = 3\n",
        "packages/app/src/ditto_app/pkg/__init__.py": (
            "from ditto_app.base_dep import BASE\n"
        ),
        "packages/app/src/ditto_app/pkg/leaf.py": "def fn(): return 1\n",
        "packages/extra/src/ditto_extra/__init__.py": "",
        "packages/extra/tests/test_unrelated_extra.py": "def test_e(): assert True\n",
        "packages/app/tests/test_arch_pkg.py": "import ditto_app.pkg\n",
        # Package in [[modules]] but omitted from source_roots -> widens to its tests;
        # package omitted from both [[modules]] and source_roots -> fails closed!
        "packages/nosrc/src/ditto_nosrc/__init__.py": "",
        "packages/nosrc/src/ditto_nosrc/mod.py": "N = 1\n",
        "packages/nosrc/tests/test_nosrc.py": "import ditto_nosrc.mod\n",
        "packages/unreg/src/ditto_unreg/__init__.py": "",
        "packages/unreg/src/ditto_unreg/mod.py": "U = 1\n",
        "packages/unreg/tests/test_unreg.py": "import ditto_unreg.mod\n",
    }
    for idx in range(18):
        sub = ("a", "b", "c")[idx % 3]
        files[f"packages/app/tests/test_util_{idx:02d}.py"] = (
            f"from ditto_app.utils.{sub} import {sub.upper()}\n"
        )
    for idx in range(40):
        files[f"packages/app/tests/test_pkg_leaf_{idx:02d}.py"] = (
            "from ditto_app.pkg.leaf import fn\n"
        )
    _write_files(root, files)

    # Cold build vs cached build: assert warm call ACTUALLY hits cache (0 rebuilds).
    build_calls = 0
    real_build = isc._build_tach_dependents

    def _spy_build(r: Path, cfs: Iterable[str]):
        nonlocal build_calls
        build_calls += 1
        return real_build(r, cfs)

    monkeypatch.setattr(isc, "_build_tach_dependents", _spy_build)
    g_cold = isc.load_module_graph(root, use_cache=False)
    assert build_calls == 1
    isc.load_module_graph(root, use_cache=True)
    assert build_calls == 2
    g_cached_hit = isc.load_module_graph(root, use_cache=True)
    assert build_calls == 2  # Proof of real cache hit!
    assert (root / isc.CACHE_REL).is_file()
    assert not g_cold.incomplete
    assert not g_cached_hit.incomplete

    # utils/__init__.py selects strictly the 18 submodule consumer tests.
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

    # pkg/__init__.py selects 1 direct + 40 submodule = 41 tests.
    pkg_sel = isc.select_affected_tests(
        g_cached_hit, ["packages/app/src/ditto_app/pkg/__init__.py"]
    )
    assert len(pkg_sel.selected) == 41
    assert "packages/app/tests/test_arch_pkg.py" in pkg_sel.selected
    assert pkg_sel.widened_trees == ()

    # Transitive __init__.py expansion: editing base_dep.py (imported by pkg/__init__)
    # reaches all 41 consumers of pkg and pkg.leaf!
    trans_sel = isc.select_affected_tests(
        g_cached_hit, ["packages/app/src/ditto_app/base_dep.py"]
    )
    assert len(trans_sel.selected) == 41

    # Zero-indegree managed leaf in source_roots does NOT explode.
    leaf_sel = isc.select_affected_tests(
        g_cached_hit, ["packages/app/src/ditto_app/unused_leaf.py"]
    )
    assert not leaf_sel.incomplete
    assert leaf_sel.selected == ()
    assert leaf_sel.widened_trees == ()

    # Module in [[modules]] outside source_roots widens; completely unregistered
    # package fails closed (incomplete=True).
    nosrc_sel = isc.select_affected_tests(
        g_cached_hit, ["packages/nosrc/src/ditto_nosrc/mod.py"]
    )
    assert "packages/nosrc/tests/test_nosrc.py" in nosrc_sel.selected
    assert "packages/nosrc/tests" in nosrc_sel.widened_trees

    unreg_sel = isc.select_affected_tests(
        g_cached_hit, ["packages/unreg/src/ditto_unreg/mod.py"]
    )
    assert unreg_sel.incomplete is True

    # Same-size, same-mtime 1-byte tamper invalidates cache immediately!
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

    # New untracked test file immediately invalidates cache!
    untracked = root / "packages/app/tests/test_untracked_new.py"
    untracked.write_text("from ditto_app.utils.c import C\n", encoding="utf-8")
    g_new = isc.load_module_graph(root, use_cache=True)
    assert (
        "packages/app/tests/test_untracked_new.py"
        in isc.select_affected_tests(
            g_new, ["packages/app/src/ditto_app/utils/c.py"]
        ).selected
    )

    # Corrupt cache file (invalid JSON or wrong container type) is safely discarded.
    for bad_cache in (
        "{corrupt json",
        json.dumps({"schema_version": 2, "files": "oops"}),
    ):
        (root / isc.CACHE_REL).write_text(bad_cache, encoding="utf-8")
        g_rebuilt = isc.load_module_graph(root, use_cache=True)
        assert not g_rebuilt.incomplete

    # Git repo without .cache/ ignored does NOT write cache; once ignored, it DOES.
    git_ws = tmp_path / "git_ws"
    _init(git_ws)
    _write_files(
        git_ws,
        {
            "tach.toml": _TACH,
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/m.py": "M = 1\n",
        },
    )
    _git(git_ws, "add", ".")
    _git(git_ws, "commit", "-qm", "init")
    isc.load_module_graph(git_ws, use_cache=True)
    assert not (git_ws / isc.CACHE_REL).exists()
    (git_ws / ".gitignore").write_text(".cache/\n", encoding="utf-8")
    isc.load_module_graph(git_ws, use_cache=True)
    assert (git_ws / isc.CACHE_REL).is_file()


def test_cached_graph_rejects_payload_tampering_and_referential_drift(
    tmp_path: Path,
) -> None:
    """Payload checksum and referential subset checks rebuild on any tampering."""
    root = tmp_path / "tamper_ws"
    _write_files(
        root,
        {
            "tach.toml": _TACH,
            "pyproject.toml": '[project]\nname = "demo"\n',
            "packages/app/src/ditto_app/__init__.py": (
                "from ditto_app.account import Account\n__all__ = ['Account']\n"
            ),
            "packages/app/src/ditto_app/identity.py": "IDENT = 1\n",
            "packages/app/src/ditto_app/cf_only.py": "CF = 1\n",
            "packages/app/src/ditto_app/account.py": "class Account: pass\n",
            "packages/app/tests/conftest.py": ("from ditto_app.cf_only import CF\n"),
            "packages/app/tests/test_identity.py": (
                "from ditto_app.identity import IDENT\n"
            ),
            "packages/app/tests/test_account.py": (
                "from ditto_app import Account\n"
                "def test_acc(): assert Account is not None\n"
            ),
            "packages/app/tests/test_other.py": "def test_o(): assert True\n",
            "packages/app/src/ditto_app/services/__init__.py": (
                "class Notification: pass\n"
            ),
            "packages/app/src/ditto_app/services/notification/__init__.py": "X = 1\n",
            "packages/app/tests/test_notification.py": (
                "from ditto_app.services import Notification\n"
                "def test_n(): assert Notification is not None\n"
            ),
        },
    )
    # Symlink and hardlink under tests/ (sorting after packages/app/) sharing target
    # inode with account.py MUST NOT hijack APFS case-alias resolution!
    fixtures_dir = root / "tests/fixtures"
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    acc_target = root / "packages/app/src/ditto_app/account.py"
    (fixtures_dir / "sym_account.py").symlink_to(acc_target)
    os.link(acc_target, fixtures_dir / "hard_account.py")

    g_cold = isc.load_module_graph(root, use_cache=False)
    cold_sel = isc.select_affected_tests(
        g_cold, ["packages/app/src/ditto_app/identity.py"]
    )
    assert cold_sel.selected == ("packages/app/tests/test_identity.py",)
    # Case-insensitive APFS regression: `from ditto_app import Account` where
    # `account.py` shares class name `Account` must BOTH select `test_account.py`
    # when `account.py` changes AND hit the v3 cache on warm reload!
    acc_sel = isc.select_affected_tests(
        g_cold, ["packages/app/src/ditto_app/account.py"]
    )
    assert "packages/app/tests/test_account.py" in acc_sel.selected
    # Subpackage directory case alias (`.../services/Notification/__init__.py` vs
    # `.../services/notification/__init__.py`) wires parent `services/__init__.py`.
    svc_sel = isc.select_affected_tests(
        g_cold, ["packages/app/src/ditto_app/services/__init__.py"]
    )
    assert svc_sel.incomplete is False
    assert "packages/app/tests/test_notification.py" in svc_sel.selected
    isc.load_module_graph(root, use_cache=True)
    good_doc = json.loads((root / isc.CACHE_REL).read_text("utf-8"))
    assert set(good_doc["dependents"]) <= set(good_doc["files"])
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            isc,
            "_build_tach_dependents",
            lambda *_a, **_k: (_ for _ in ()).throw(
                AssertionError("warm v3 cache must hit without rebuilding tach graph")
            ),
        )
        g_warm = isc.load_module_graph(root, use_cache=True)
    assert (
        isc.select_affected_tests(g_warm, ["packages/app/src/ditto_app/account.py"])
        == acc_sel
    )
    assert (
        isc.select_affected_tests(
            g_warm, ["packages/app/src/ditto_app/services/__init__.py"]
        )
        == svc_sel
    )

    # Out-of-SCAN_ROOTS root-level intermediate Python module (`bridge.py`) must
    # fail closed (`incomplete=True`) rather than silently dropping transitive tests.
    out_root = tmp_path / "out_of_scan_ws"
    _write_files(
        out_root,
        {
            "tach.toml": _TACH,
            "pyproject.toml": '[project]\nname = "demo"\n',
            "bridge.py": "from ditto_app.identity import IDENT\n",
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/identity.py": "IDENT = 1\n",
            "packages/app/tests/test_bridge.py": (
                "from bridge import IDENT\ndef test_b(): assert IDENT == 1\n"
            ),
        },
    )
    g_out = isc.load_module_graph(out_root, use_cache=False)
    assert g_out.incomplete is True
    assert (
        isc.select_affected_tests(
            g_out, ["packages/app/src/ditto_app/identity.py"]
        ).incomplete
        is True
    )

    # 1. Valid JSON with 1-char corrupt dependents key (identity.py -> identitx.py).
    bad_key_doc = json.loads(json.dumps(good_doc))
    id_deps = bad_key_doc["dependents"].pop("packages/app/src/ditto_app/identity.py")
    bad_key_doc["dependents"]["packages/app/src/ditto_app/identitx.py"] = id_deps

    # 1b. Same corrupt key EVEN WITH forged payload_sha256 -> referential check rejects.
    forged_key_doc = json.loads(json.dumps(bad_key_doc))
    forged_body = {k: v for k, v in forged_key_doc.items() if k != "payload_sha256"}
    forged_key_doc["payload_sha256"] = isc._canonical_cache_digest(forged_body)

    # 2. Dropped dependents entry (all remaining keys in files; caught by payload SHA).
    dropped_dep_doc = json.loads(json.dumps(good_doc))
    dropped_dep_doc["dependents"].pop("packages/app/src/ditto_app/identity.py")

    # 3. Ghost test reference in dependents value list (even forged).
    ghost_val_doc = json.loads(json.dumps(good_doc))
    ghost_val_doc["dependents"]["packages/app/src/ditto_app/identity.py"].append(
        "packages/app/tests/test_ghost.py"
    )
    ghost_body = {k: v for k, v in ghost_val_doc.items() if k != "payload_sha256"}
    ghost_val_doc["payload_sha256"] = isc._canonical_cache_digest(ghost_body)

    # 4. Truncated files list / drifted source_roots (even forged).
    trunc_files_doc = json.loads(json.dumps(good_doc))
    trunc_files_doc["files"] = trunc_files_doc["files"][:-1]
    trunc_body = {k: v for k, v in trunc_files_doc.items() if k != "payload_sha256"}
    trunc_files_doc["payload_sha256"] = isc._canonical_cache_digest(trunc_body)
    drifted_sr_doc = json.loads(json.dumps(good_doc))
    drifted_sr_doc["source_roots"] = ["packages/drifted/src"]
    sr_body = {k: v for k, v in drifted_sr_doc.items() if k != "payload_sha256"}
    drifted_sr_doc["payload_sha256"] = isc._canonical_cache_digest(sr_body)

    # 5. Forged conftests=[] (subset of files, but missing existing conftest.py).
    dropped_cf_doc = json.loads(json.dumps(good_doc))
    dropped_cf_doc["conftests"] = []
    cf_body = {k: v for k, v in dropped_cf_doc.items() if k != "payload_sha256"}
    dropped_cf_doc["payload_sha256"] = isc._canonical_cache_digest(cf_body)

    cold_cf_sel = isc.select_affected_tests(
        g_cold, ["packages/app/src/ditto_app/cf_only.py"]
    )
    assert "packages/app/tests/test_identity.py" in cold_cf_sel.selected

    for tampered_doc in (
        bad_key_doc,
        forged_key_doc,
        dropped_dep_doc,
        ghost_val_doc,
        trunc_files_doc,
        drifted_sr_doc,
        dropped_cf_doc,
    ):
        (root / isc.CACHE_REL).write_text(
            json.dumps(tampered_doc, separators=(",", ":")), encoding="utf-8"
        )
        g_recovered = isc.load_module_graph(root, use_cache=True)
        rec_sel = isc.select_affected_tests(
            g_recovered, ["packages/app/src/ditto_app/identity.py"]
        )
        assert rec_sel == cold_sel
        assert (
            isc.select_affected_tests(
                g_recovered, ["packages/app/src/ditto_app/cf_only.py"]
            )
            == cold_cf_sel
        )


def test_deleted_and_renamed_module_dual_side_and_transitive_init_closure(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "delrepo"
    _init(repo)
    _write_files(
        repo,
        {
            "tach.toml": _TACH,
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/doomed.py": "DOOM = 1\n",
            "packages/app/src/ditto_app/pkg/__init__.py": (
                "from ditto_app.doomed import DOOM\n"
            ),
            "packages/app/src/ditto_app/pkg/leaf.py": "def fn(): return 1\n",
            "packages/app/tests/helper.py": "H = 1\n",
            "packages/app/tests/test_uses_leaf.py": (
                "from ditto_app.pkg.leaf import fn\n"
            ),
            "packages/app/tests/test_unrelated.py": "def test_u(): assert True\n",
            "packages/extra/src/ditto_extra/__init__.py": "",
            "packages/extra/tests/test_extra_iso.py": "def test_e(): assert True\n",
        },
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")

    # 1. Delete doomed.py imported by surviving pkg/__init__.py -> transitive init
    #    expansion catches test_uses_leaf.py (which imports pkg.leaf)!
    (repo / "packages/app/src/ditto_app/doomed.py").unlink()
    head_g = isc.load_module_graph(repo, use_cache=False)
    base_g = isc.load_module_graph_for_ref(repo, "HEAD")
    sel = isc.select_affected_tests(
        head_g, ["packages/app/src/ditto_app/doomed.py"], base_graph=base_g
    )
    assert not sel.incomplete
    assert sel.selected == ("packages/app/tests/test_uses_leaf.py",)
    assert sel.widened_trees == ()

    # 2. Delete unmapped owned helper.py -> base_fb merges back and widens app/tests!
    (repo / "packages/app/tests/helper.py").unlink()
    head_g2 = isc.load_module_graph(repo, use_cache=False)
    sel_helper = isc.select_affected_tests(
        head_g2, ["packages/app/tests/helper.py"], base_graph=base_g
    )
    assert "packages/app/tests" in sel_helper.widened_trees
    assert "packages/app/tests/test_unrelated.py" in sel_helper.selected

    # 3. Staged rename in _worktree_signature does not mis-parse NUL records.
    _git(repo, "checkout", "--", ".")
    sig_clean = fc._worktree_signature(repo)
    assert sig_clean is not None
    _git(
        repo,
        "mv",
        "packages/app/src/ditto_app/doomed.py",
        "packages/app/src/ditto_app/renamed.py",
    )
    sig_renamed = fc._worktree_signature(repo)
    assert sig_renamed is not None
    assert sig_renamed != sig_clean


def test_exact_nodeid_dedup_fail_closed_on_missing_corrupt_or_skipped_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exact nodeid dedup runs only remaining nodes and fails closed on any defect."""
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
    seen_envs: list[dict[str, str]] = []
    seen_cmds: list[list[str]] = []

    def _fake_run_phase(
        _root: Path,
        steps: tuple[rm.AffectedStep, ...],
        env: dict[str, str],
        **_kw: object,
    ) -> tuple[bool, list[dict[str, object]], dict[str, int]]:
        seen_envs.append(dict(env))
        for step in steps:
            seen_cmds.append(list(step.command))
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

    ev = fc.EvidencePaths(fast_junit=fast_junit, markers_json=markers_json)
    ok = fc._run_required_suites_with_dedup(
        tmp_path,
        {"MARKER_DUMP": "/should/be/stripped.json"},
        evidence=ev,
        scratch=tmp_path,
        include_pit=True,
        candidate_stable=True,
    )
    assert ok is True
    assert recorded_selections["contract-remainder"] == [c_slow]
    assert recorded_selections["pit-remainder"] == [p_serial, p_e2e]
    assert all("MARKER_DUMP" not in e for e in seen_envs)
    assert all("--strict-markers" in c and "--strict-config" in c for c in seen_cmds)

    # 1. Missing fast_junit or markers_json MUST fail closed (never silently pass).
    assert (
        fc._run_required_suites_with_dedup(
            tmp_path,
            {},
            evidence=fc.EvidencePaths(
                fast_junit=tmp_path / "missing.xml", markers_json=markers_json
            ),
            scratch=tmp_path,
            include_pit=True,
            candidate_stable=True,
        )
        is False
    )

    # 2. Corrupt fast_junit fails closed.
    bad_xml = tmp_path / "corrupt.xml"
    bad_xml.write_text("<not-xml", encoding="utf-8")
    assert (
        fc._run_required_suites_with_dedup(
            tmp_path,
            {},
            evidence=fc.EvidencePaths(fast_junit=bad_xml, markers_json=markers_json),
            scratch=tmp_path,
            include_pit=True,
            candidate_stable=True,
        )
        is False
    )

    # 3. Skipped mandatory node in test-fast fails closed immediately WITHOUT launching
    #    a wasted remainder pytest subprocess.
    seen_cmds.clear()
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
    assert (
        fc._run_required_suites_with_dedup(
            tmp_path,
            {},
            evidence=fc.EvidencePaths(
                fast_junit=skipped_fast, markers_json=markers_json
            ),
            scratch=tmp_path,
            include_pit=True,
            candidate_stable=True,
        )
        is False
    )
    assert seen_cmds == []

    # 4. Candidate drift (candidate_stable=False) runs full fallback WITH junit proof.
    fallback_labels: list[str] = []

    def _capture_fb(
        _root: Path, steps: list[rm.AffectedStep], _env: object, **_kw: object
    ) -> tuple[bool, list[dict[str, object]], dict[str, int]]:
        for s in steps:
            fallback_labels.append(s.label)
            j_arg = next(
                a.split("=", 1)[1] for a in s.command if a.startswith("--junitxml=")
            )
            Path(j_arg).write_text(
                '<testsuites><testsuite tests="1" errors="0" failures="0" skipped="0">'
                '<testcase classname="x.t" name="test_ok"/></testsuite></testsuites>',
                encoding="utf-8",
            )
        return True, [], {}

    monkeypatch.setattr(fc, "run_phase_steps", _capture_fb)
    assert (
        fc._run_required_suites_with_dedup(
            tmp_path,
            {},
            evidence=ev,
            scratch=tmp_path,
            include_pit=True,
            candidate_stable=False,
        )
        is True
    )
    assert fallback_labels == ["contract-conformance", "pit"]


def test_upfront_serial_disjoint_expr_junit_dedup_and_exit5_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upfront serial JUnit folds into PIT dedup and rejects unexpected exit-5/skips."""
    from tooling.quality.test_selection import (
        FAST_LANE_EXPR,
        UPFRONT_SERIAL_EXPR,
        expected_upfront_serial_nodes,
    )

    assert UPFRONT_SERIAL_EXPR.startswith("(serial or e2e) and ")
    assert "not serial" in FAST_LANE_EXPR
    assert "not e2e" in FAST_LANE_EXPR

    int_pit = "apps/backend/tests/integration/api/test_etf_api.py::test_pit_ser"
    int_plain = "apps/backend/tests/integration/storage/test_schema.py::test_schema_ser"
    int_slow = "apps/backend/tests/integration/test_snap.py::test_slow_ser"
    pkg_pit_ser = "packages/data/tests/test_pit_serial.py::test_pkg_pit_ser"
    pit_fast = "packages/data/tests/test_pit_fast.py::test_fast_pit"
    pit_e2e_nodes = [
        f"tests/e2e/test_pit_journey.py::test_pit_e2e_{idx}" for idx in (1, 2, 3)
    ]
    c0, c1, c2 = (
        f"{fc.CONTRACT_CONFORMANCE_FILES[0]}::test_c0",
        f"{fc.CONTRACT_CONFORMANCE_FILES[1]}::test_c1",
        f"{fc.CONTRACT_CONFORMANCE_FILES[2]}::test_c2",
    )

    dump = {
        c0: ["integration"],
        c1: ["integration"],
        c2: ["integration"],
        int_pit: ["integration", "serial", "pit"],
        int_plain: ["integration", "serial"],
        int_slow: ["integration", "serial", "slow"],
        pkg_pit_ser: ["integration", "serial", "pit"],
        pit_fast: ["unit", "pit"],
        **{n: ["e2e", "pit"] for n in pit_e2e_nodes},
    }
    markers_json = tmp_path / "markers.json"
    markers_json.write_text(json.dumps(dump), encoding="utf-8")

    serial_targets = (
        "apps/backend/tests/integration/api/test_etf_api.py",
        "apps/backend/tests/integration/storage/test_schema.py",
        "apps/backend/tests/integration/test_snap.py",
    )
    assert expected_upfront_serial_nodes(dump, serial_targets) == [int_pit, int_plain]

    def _write_junit(
        dest: Path, nodeids: list[str], *, skipped: set[str] | None = None
    ) -> None:
        sk = skipped or set()
        cases = []
        for n in nodeids:
            head, sep, param = n.partition("[")
            parts = head.split("::")
            cn = parts[0].removesuffix(".py").replace("/", ".")
            nm = parts[-1] + sep + param
            inner = "<skipped/>" if n in sk else ""
            cases.append(f'<testcase classname="{cn}" name="{nm}">{inner}</testcase>')
        joined = "".join(cases)
        dest.write_text(
            f'<testsuites><testsuite tests="{len(cases)}" errors="0" '
            f'failures="0" skipped="{len(sk)}">{joined}</testsuite></testsuites>',
            encoding="utf-8",
        )

    upfront_junit = tmp_path / "upfront.xml"
    fast_junit = tmp_path / "fast.xml"
    _write_junit(upfront_junit, [int_pit, int_plain])
    _write_junit(fast_junit, [c0, c1, c2, pit_fast])

    recorded_rem: dict[str, list[str]] = {}

    def _fake_run_phase(
        _root: Path,
        steps: tuple[rm.AffectedStep, ...],
        _env: dict[str, str],
        **_kw: object,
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
                recorded_rem[step.label] = nodes
                _write_junit(Path(junit_arg), nodes)
        return True, [], {}

    monkeypatch.setattr(fc, "run_phase_steps", _fake_run_phase)

    ev = fc.EvidencePaths(
        fast_junit=fast_junit,
        markers_json=markers_json,
        upfront_junit=upfront_junit,
    )
    assert (
        fc._run_required_suites_with_dedup(
            tmp_path,
            {},
            evidence=ev,
            scratch=tmp_path,
            include_pit=True,
            candidate_stable=True,
            serial_targets=serial_targets,
        )
        is True
    )
    # int_pit already passed in upfront_junit -> NEVER re-run in pit-remainder;
    # pkg_pit_ser + all 3 PIT+E2E nodes ARE run once in pit-remainder!
    assert recorded_rem["pit-remainder"] == [pkg_pit_ser, *pit_e2e_nodes]
    assert "contract-remainder" not in recorded_rem

    # Counterexample A: exit-code 5 (missing or tests="0" upfront_junit) when
    # marker-dump proves serial tests exist MUST fail closed!
    empty_upfront = tmp_path / "empty-upfront.xml"
    _write_junit(empty_upfront, [])
    for bad_upfront in (tmp_path / "nonexistent-upfront.xml", empty_upfront):
        assert (
            fc._run_required_suites_with_dedup(
                tmp_path,
                {},
                evidence=fc.EvidencePaths(
                    fast_junit=fast_junit,
                    markers_json=markers_json,
                    upfront_junit=bad_upfront,
                ),
                scratch=tmp_path,
                include_pit=True,
                candidate_stable=True,
                serial_targets=serial_targets,
            )
            is False
        )

    # Counterexample B: skipped non-PIT serial test in upfront_junit fails closed.
    skipped_upfront = tmp_path / "skipped-upfront.xml"
    _write_junit(skipped_upfront, [int_pit, int_plain], skipped={int_plain})
    assert (
        fc._run_required_suites_with_dedup(
            tmp_path,
            {},
            evidence=fc.EvidencePaths(
                fast_junit=fast_junit,
                markers_json=markers_json,
                upfront_junit=skipped_upfront,
            ),
            scratch=tmp_path,
            include_pit=True,
            candidate_stable=True,
            serial_targets=serial_targets,
        )
        is False
    )

    # Counterexample C: duplicate execution across upfront_junit and fast_junit fails.
    dup_fast = tmp_path / "dup-fast.xml"
    _write_junit(dup_fast, [c0, c1, c2, pit_fast, int_pit])
    assert (
        fc._run_required_suites_with_dedup(
            tmp_path,
            {},
            evidence=fc.EvidencePaths(
                fast_junit=dup_fast,
                markers_json=markers_json,
                upfront_junit=upfront_junit,
            ),
            scratch=tmp_path,
            include_pit=True,
            candidate_stable=True,
            serial_targets=serial_targets,
        )
        is False
    )

    # Adjacent boundary: slow-only target file has expected_upfront == [] in dump ->
    # pytest exit-5 (tests="0" upfront_junit) is legitimately accepted!
    slow_only_targets = ("apps/backend/tests/integration/test_snap.py",)
    assert expected_upfront_serial_nodes(dump, slow_only_targets) == []
    recorded_rem.clear()
    _write_junit(fast_junit, [c0, c1, c2, pit_fast])
    assert (
        fc._run_required_suites_with_dedup(
            tmp_path,
            {},
            evidence=fc.EvidencePaths(
                fast_junit=fast_junit,
                markers_json=markers_json,
                upfront_junit=empty_upfront,
            ),
            scratch=tmp_path,
            include_pit=True,
            candidate_stable=True,
            serial_targets=slow_only_targets,
        )
        is True
    )
    assert recorded_rem["pit-remainder"] == [int_pit, pkg_pit_ser, *pit_e2e_nodes]
