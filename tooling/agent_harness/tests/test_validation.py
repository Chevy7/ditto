"""Project guidance, skill registry, policy paths and package manager checks."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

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
    rel_s = "pyproject.toml pnpm-workspace.yaml package.json apps/web/package.json"
    for rel in rel_s.split():
        (t := root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, t)
    guides = (
        "AGENTS.md",
        *(f"{d}/AGENTS.md" for d in vm._LOCAL_GUIDE_DIRS),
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

    skills_dir = ROOT / ".agents/skills"
    reg = vm.load_skill_registry(skills_dir / "registry.toml")
    assert set(reg) == {p.parent.name for p in skills_dir.glob("*/SKILL.md")}
    assert reg == {
        "ditto-pit-safety": "backend",
        "ditto-contract-pipeline": "cross-stack",
        "ditto-data-lake": "backend",
    }
    pit_fm = vm.parse_frontmatter(skills_dir / "ditto-pit-safety/SKILL.md")
    assert pit_fm["name"] == "ditto-pit-safety"


def test_repo_validate_cli_and_legacy_checks(tmp_path: Path) -> None:
    assert vm.validate() == []
    chk_cmd = ["git", "check-ignore", "--no-index", "package.json"]
    assert subprocess.run(chk_cmd, cwd=ROOT, check=False).returncode == 1

    fx = tmp_path / "fx"
    _copy_fixture(fx)
    (fx / "docs/research").mkdir(parents=True)
    (fx / "docs/research/history.md").write_text(
        "Historical super" + "powers: note.\n", "utf-8"
    )
    v_cmd = [sys.executable, str(fx / "tooling/agent_harness/validate.py")]

    def run_v() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            v_cmd, cwd=fx, capture_output=True, text=True, check=False
        )

    def assert_fails(expected: str) -> None:
        r = run_v()
        assert r.returncode != 0
        assert expected in r.stdout

    res = run_v()
    assert res.returncode == 0, res.stdout + res.stderr

    ag = fx / "AGENTS.md"
    orig_ag = ag.read_text("utf-8")
    ag.write_text(orig_ag + "\nUse super" + "powers:run\n", "utf-8")
    assert_fails("legacy workflow dependency in AGENTS.md")
    ag.write_text(orig_ag, "utf-8")

    nested = fx / "packages/kernel/pyproject.toml"
    nested.write_text('[project]\nname="x"\n', "utf-8")
    assert run_v().returncode != 0
    nested.unlink()
    pyp_f = fx / "pyproject.toml"
    orig_pyp = pyp_f.read_text("utf-8")
    pyp_f.write_text(orig_pyp.replace('version = "', 'version = "9.', 1), "utf-8")
    assert_fails("versions must match")
    pyp_f.write_text(orig_pyp, "utf-8")

    metadata = fx / ".agents/skills/ditto-pit-safety/agents/openai.yaml"
    metadata.parent.mkdir()
    metadata.write_text("[]\n", "utf-8")
    assert_fails("openai.yaml must be a mapping")
    metadata.unlink()

    for suffix, expected in (
        ("\nSee [dead](docs/missing-file.md)\n", "broken doc link in AGENTS.md"),
        ("\nSee [`dead.py`](docs/missing-file.md)\n", "broken doc link in AGENTS.md"),
        ("\nSee [bad](AGENTS.md#no-such-heading)\n", "broken doc anchor in AGENTS.md"),
        (
            "\nSee [`bad`](AGENTS.md#no-such-heading)\n",
            "broken doc anchor in AGENTS.md",
        ),
    ):
        ag.write_text(orig_ag + suffix, "utf-8")
        assert_fails(expected)
    ag.write_text(orig_ag + "\nExample: `[ignored](docs/missing-file.md)`\n", "utf-8")
    assert run_v().returncode == 0
    ag.write_text(orig_ag, "utf-8")

    (fx / ".redocly.yaml").unlink()
    assert_fails("dead policy exact path: .redocly.yaml")


def test_validate_scans_context_and_engineering_docs(tmp_path: Path) -> None:
    fx = tmp_path / "fx"
    _copy_fixture(fx)
    v_cmd = [sys.executable, str(fx / "tooling/agent_harness/validate.py")]

    def run_v() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            v_cmd, cwd=fx, capture_output=True, text=True, check=False
        )

    for extra_doc in (
        "CONTEXT.md",
        "docs/engineering/agent-harness.md",
        "docs/engineering/toolchain.md",
        "docs/engineering/testing.md",
    ):
        dp = fx / extra_doc
        dp.parent.mkdir(parents=True, exist_ok=True)
        dp.write_text("# Doc\n\nSee [broken](missing-target.md)\n", "utf-8")
        bad_link = run_v()
        assert bad_link.returncode != 0
        assert f"broken doc link in {extra_doc}" in bad_link.stdout
        dp.write_text("# Doc\n\n## Live\n\nSee [bad](#missing-anchor)\n", "utf-8")
        bad_anchor = run_v()
        assert bad_anchor.returncode != 0
        assert f"broken doc anchor in {extra_doc}" in bad_anchor.stdout
        dp.write_text("# Doc\n\n## Live\n\nSee [ok](#live)\n", "utf-8")
    assert run_v().returncode == 0


def test_legacy_check_scans_git_visible_files(tmp_path: Path) -> None:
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
