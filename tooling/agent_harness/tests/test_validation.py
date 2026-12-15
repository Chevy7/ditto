"""Agent harness validation, pnpm-only policy, and Py3.9 hook compatibility tests."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest

import tooling.agent_harness.validate as vm
from tooling.agent_harness.policy import forbidden_package_manager_paths

ROOT = Path(__file__).resolve().parents[3]


def _write_skill(d: Path, name: str, *, desc: str, lines: int = 3) -> None:
    s = d / name
    s.mkdir(parents=True)
    body = "\n".join(f"line {i}" for i in range(lines))
    (s / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\n---\n{body}\n", "utf-8"
    )


def _copy_fixture(root: Path) -> None:
    rel_s = (
        "pyproject.toml pnpm-workspace.yaml package.json "
        "apps/web/package.json .codex/hooks.json .zcode/config.json"
    )
    for rel in rel_s.split():
        (t := root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, t)
    guides = (
        "AGENTS.md",
        "apps/backend/AGENTS.md",
        "apps/web/AGENTS.md",
        "contracts/AGENTS.md",
        *(f"packages/{c}/AGENTS.md" for c in vm.EXPECTED_CAPABILITIES),
    )
    for rel in guides:
        (t := root / rel).parent.mkdir(parents=True, exist_ok=True)
        t.write_text("# Guide\n\n## Section\n", "utf-8")
    (root / ".knowledge-policy.toml").write_text(
        'schema_version = 1\nmachine_inputs = ["AGENTS.md"]\n', "utf-8"
    )
    shutil.copytree(ROOT / "tooling/agent_harness", root / "tooling/agent_harness")
    _write_skill(sk := root / ".agents/skills", "ditto-pit-safety", desc="PIT checks.")
    reg = 'schema_version = 1\n[[skills]]\nname = "ditto-pit-safety"\nowner = "backend"'
    (sk / "registry.toml").write_text(f"{reg}\n", "utf-8")
    exact, prefixes = vm.policy_liveness_targets()
    for p in (*exact, *(f"{pr}stub.py" for pr in prefixes)):
        if not (fp := root / p).exists():
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text("# stub\n", "utf-8")


def test_skill_compliance_and_registry_source_of_truth(tmp_path: Path) -> None:
    def _chk(sub: str, name: str, *, desc: str = "ok", lines: int = 3) -> list[str]:
        d = tmp_path / sub
        _write_skill(d, name, desc=desc, lines=lines)
        errs: list[str] = []
        vm._check_skill(d, name, errs)
        return errs

    assert _chk("good", "ditto-pit-safety", desc="Use for x.") == []
    for bad in ("PIT_Safety", "pit--safety", "-pit", "a" * 65):
        assert any(
            "invalid agentskills.io name" in m for m in _chk(f"b-{bad[:8]}", bad)
        )
    assert any("description" in m for m in _chk("desc", "ok-skill", desc="x" * 1025))
    assert any("500 lines" in m for m in _chk("body", "ok-body", lines=510))

    reg = vm.load_skill_registry(ROOT / ".agents/skills/registry.toml")
    assert set(reg) == {
        p.parent.name for p in (ROOT / ".agents/skills").glob("*/SKILL.md")
    }
    assert reg == {
        "ditto-pit-safety": "backend",
        "ditto-contract-pipeline": "cross-stack",
        "ditto-data-lake-v2": "backend",
    }
    assert (
        vm.parse_frontmatter(ROOT / ".agents/skills/ditto-pit-safety/SKILL.md")["name"]
        == "ditto-pit-safety"
    )


def test_repo_validate_cli_host_hooks_and_legacy_checks(tmp_path: Path) -> None:
    assert vm.validate() == []
    r = subprocess.run(
        ["git", "check-ignore", "--no-index", "package.json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 1

    fx = tmp_path / "fx"
    _copy_fixture(fx)
    (fx / "docs/research").mkdir(parents=True)
    (fx / "docs/research/history.md").write_text(
        "Historical super" + "powers: note.\n", "utf-8"
    )

    def run_v() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(fx / "tooling/agent_harness/validate.py")],
            cwd=fx,
            capture_output=True,
            text=True,
            check=False,
        )

    res = run_v()
    assert res.returncode == 0, res.stdout + res.stderr

    ag = fx / "AGENTS.md"
    orig_ag = ag.read_text("utf-8")
    ag.write_text(orig_ag + "\nUse super" + "powers:run\n", "utf-8")
    bad = run_v()
    assert bad.returncode != 0
    assert "legacy workflow dependency in AGENTS.md" in bad.stdout
    ag.write_text(orig_ag, "utf-8")

    nested = fx / "packages/kernel/pyproject.toml"
    nested.write_text('[project]\nname="x"\n', "utf-8")
    assert run_v().returncode != 0
    nested.unlink()
    pyp_f = fx / "pyproject.toml"
    orig_pyp = pyp_f.read_text("utf-8")
    pyp_f.write_text(orig_pyp.replace('version = "', 'version = "9.', 1), "utf-8")
    ver_r = run_v()
    assert (ver_r.returncode != 0, "versions must match" in ver_r.stdout) == (
        True,
        True,
    )
    pyp_f.write_text(orig_pyp, "utf-8")

    for rel in (".codex/hooks.json", ".zcode/config.json"):
        cp = fx / rel
        orig = cp.read_text("utf-8")
        doc = json.loads(orig)
        ev = doc["hooks"]["events"] if rel == ".zcode/config.json" else doc["hooks"]
        ev["PreToolUse"][0]["hooks"][0]["async"] = True
        cp.write_text(json.dumps(doc), "utf-8")
        assert run_v().returncode != 0
        cp.write_text(orig, "utf-8")

    for suffix, expected in (
        ("\nSee [dead](docs/missing-file.md)\n", "broken doc link in AGENTS.md"),
        ("\nSee [bad](AGENTS.md#no-such-heading)\n", "broken doc anchor in AGENTS.md"),
    ):
        ag.write_text(orig_ag + suffix, "utf-8")
        pr = run_v()
        assert (pr.returncode != 0, expected in pr.stdout) == (True, True)
    ag.write_text(orig_ag, "utf-8")
    (fx / ".redocly.yaml").unlink()
    dp = run_v()
    assert (
        dp.returncode != 0,
        "dead policy exact path: .redocly.yaml" in dp.stdout,
    ) == (True, True)


def test_validate_host_and_git_legacy_helpers(tmp_path: Path) -> None:
    zcfg = json.loads((ROOT / ".zcode/config.json").read_text("utf-8"))
    zcfg["hooks"]["enabled"] = False
    z_err: list[str] = []
    with patch.object(
        vm,
        "_load_json",
        side_effect=[json.loads((ROOT / ".codex/hooks.json").read_text("utf-8")), zcfg],
    ):
        vm._validate_hosts(z_err)
    assert any("enabled" in e for e in z_err)

    inert: dict[object, object] = {
        "PreToolUse": [],
        "PostToolUse": [
            {
                "matcher": "Edit",
                "hooks": [
                    {"type": "command", "command": "echo interactive.py", "timeout": 0}
                ],
            }
        ],
        "Stop": [],
    }
    i_err: list[str] = []
    for ev_n in ("PreToolUse", "PostToolUse", "Stop"):
        vm._validate_host_event(inert, "codex", ev_n, i_err)
    assert len(i_err) >= 3

    gr = tmp_path / "gitscan"
    subprocess.run(["git", "init", "-q", str(gr)], check=True)
    (gr / ".gitignore").write_text("build/\n", "utf-8")
    for rel in ("build/x.json", "new.py", "tracked.py"):
        p = gr / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("super" + "powers: bad", "utf-8")
    subprocess.run(["git", "add", "tracked.py"], cwd=gr, check=True)
    l_err: list[str] = []
    with patch.object(vm, "ROOT", gr):
        vm._validate_legacy(l_err)
    exp_l = [f"legacy workflow dependency in {n}" for n in ("new.py", "tracked.py")]
    assert sorted(l_err) == exp_l


def test_pnpm_only_package_manager_policy(tmp_path: Path) -> None:
    (tmp_path / "apps/web").mkdir(parents=True)
    (tmp_path / "apps/web/pnpm-workspace.yaml").write_text("packages: []\n", "utf-8")
    for f in ("bun.lock", "bunfig.toml"):
        (tmp_path / f).write_text("x\n", "utf-8")
    exp_pm = ("apps/web/pnpm-workspace.yaml", "bun.lock", "bunfig.toml")
    assert forbidden_package_manager_paths(tmp_path) == exp_pm

    gr = tmp_path / "gitpm"
    gr.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=gr, check=True)
    (gr / ".gitignore").write_text("ignored/\n", "utf-8")
    (gr / "ignored").mkdir()
    (gr / "ignored/bun.lock").write_text("x\n", "utf-8")
    assert forbidden_package_manager_paths(gr) == ()
    pl = gr / "package-lock.json"
    pl.write_text("{}\n", "utf-8")
    subprocess.run(["git", "add", "package-lock.json"], cwd=gr, check=True)
    pl.unlink()
    assert forbidden_package_manager_paths(gr) == ("package-lock.json",)
    subprocess.run(["git", "add", "-u"], cwd=gr, check=True)
    assert forbidden_package_manager_paths(gr) == ()


def test_interactive_hook_modules_stay_python39_stdlib_compatible() -> None:
    mods = tuple(
        f"tooling/agent_harness/{n}.py" for n in ("interactive", "policy", "lease")
    )
    exc_names = {"ImportError", "ModuleNotFoundError", "Exception"}
    for rel in mods:
        tree = ast.parse(
            (ROOT / rel).read_text("utf-8"), filename=rel, feature_version=(3, 9)
        )
        assert any(
            isinstance(n, ast.ImportFrom)
            and n.module == "__future__"
            and any(a.name == "annotations" for a in n.names)
            for n in tree.body
        ), rel
        guarded = {
            id(st)
            for n in ast.walk(tree)
            if isinstance(n, ast.Try)
            and any(
                h.type is None
                or any(
                    isinstance(c, ast.Name) and c.id in exc_names
                    for c in ast.walk(h.type)
                )
                for h in n.handlers
            )
            for st in n.body
            if isinstance(st, (ast.Import, ast.ImportFrom))
        }
        for n in ast.walk(tree):
            if isinstance(n, ast.Call):
                fn = (
                    n.func.id
                    if isinstance(n.func, ast.Name)
                    else getattr(n.func, "attr", None)
                )
                if fn in {"isinstance", "issubclass"} and len(n.args) >= 2:
                    has_or = any(
                        isinstance(c, ast.BinOp) and isinstance(c.op, ast.BitOr)
                        for c in ast.walk(n.args[1])
                    )
                    assert not has_or, f"{rel}:{n.lineno}"
                if fn == "zip":
                    assert not any(kw.arg == "strict" for kw in n.keywords), (
                        f"{rel}:{n.lineno}"
                    )
            elif isinstance(n, (ast.Import, ast.ImportFrom)) and id(n) not in guarded:
                if isinstance(n, ast.Import):
                    assert all(a.name != "tomllib" for a in n.names), (
                        f"{rel}:{n.lineno}"
                    )
                else:
                    assert n.module != "tomllib", f"{rel}:{n.lineno}"
                    is_utc = n.module == "datetime" and any(
                        a.name == "UTC" for a in n.names
                    )
                    assert not is_utc, f"{rel}:{n.lineno}"

    sys_py = Path("/usr/bin/python3")
    if not sys_py.is_file():
        pytest.skip("/usr/bin/python3 absent")
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import tooling.agent_harness.interactive, "
        "tooling.agent_harness.policy, tooling.agent_harness.lease"
    )
    cmd = [str(sys_py), "-E", "-B", "-c", code, str(ROOT)]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
    assert tomllib.loads('[t]\nx = "1"\n')["t"]["x"] == "1"
