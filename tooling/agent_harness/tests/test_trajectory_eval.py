"""Tests for scripts/evals/agent_trajectory_eval.py (local-191 T4.2)."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
EVAL_SCRIPT = REPO_ROOT / "scripts" / "evals" / "agent_trajectory_eval.py"


def _load_eval_module() -> Any:
    spec = importlib.util.spec_from_file_location("agent_trajectory_eval", EVAL_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _clean_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", *args],
        cwd=cwd,
        env=_clean_git_env(),
        text=True,
    ).strip()


def _init_repo(repo: Path, files: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@ditto.local")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base", "--no-verify")
    return _git(repo, "rev-parse", "HEAD")


def test_isolated_worktree_zero_leak_node_modules_isolation_and_disable_skills(
    tmp_path: Path,
) -> None:
    ev = _load_eval_module()
    repo = tmp_path / "repo"
    base_sha = _init_repo(
        repo,
        {
            ".gitignore": "/node_modules/\napps/web/node_modules/\n",
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/mod.py": "VALUE = 'gold'\n",
            ".agents/skills/demo/SKILL.md": "# demo skill\n",
        },
    )
    # Untracked host node_modules (must be CoW-cloned, NEVER symlinked)
    nm_file = repo / "node_modules" / "pkg" / "index.js"
    nm_file.parent.mkdir(parents=True, exist_ok=True)
    nm_file.write_text("module.exports = 'host-clean';\n", encoding="utf-8")
    web_nm_file = repo / "apps" / "web" / "node_modules" / "dep" / "index.js"
    web_nm_file.parent.mkdir(parents=True, exist_ok=True)
    web_nm_file.write_text("export const x = 'web-clean';\n", encoding="utf-8")

    mod_rel = "packages/app/src/ditto_app/mod.py"
    patch_file = tmp_path / "fault.patch"
    patch_file.write_text(
        f"diff --git a/{mod_rel} b/{mod_rel}\n"
        f"--- a/{mod_rel}\n"
        f"+++ b/{mod_rel}\n"
        "@@ -1 +1 @@\n"
        "-VALUE = 'gold'\n"
        "+VALUE = 'faulty'\n",
        encoding="utf-8",
    )

    with ev._isolated_worktree(repo, base_sha, "t1", fault_patch=patch_file) as (
        _td,
        wt,
        _env,
    ):
        assert (wt / ".git").is_dir()
        assert _git(wt, "status", "--porcelain") == ""
        assert _git(wt, "diff") == ""
        assert _git(wt, "rev-list", "--count", "HEAD") == "1"
        assert _git(wt, "remote") == ""
        # Gold commit must not be reachable in the isolated repo
        cat = subprocess.run(
            ["git", "cat-file", "-e", f"{base_sha}^{{commit}}"],
            cwd=wt,
            env=_clean_git_env(),
            capture_output=True,
            check=False,
        )
        assert cat.returncode != 0
        # git checkout -- . cannot restore gold
        _git(wt, "checkout", "--", ".")
        assert (wt / "packages/app/src/ditto_app/mod.py").read_text(
            encoding="utf-8"
        ) == "VALUE = 'faulty'\n"
        # Skills present by default
        assert (wt / ".agents/skills/demo/SKILL.md").is_file()
        # node_modules isolated (not symlinked to host)
        assert (wt / "node_modules").is_dir()
        assert not (wt / "node_modules").is_symlink()
        assert (wt / "apps/web/node_modules").is_dir()
        assert not (wt / "apps/web/node_modules").is_symlink()
        (wt / "node_modules/pkg/index.js").write_text("tampered\n", encoding="utf-8")
        assert nm_file.read_text(encoding="utf-8") == "module.exports = 'host-clean';\n"

    # --disable-skills removes .agents/skills before initial orphan commit
    with ev._isolated_worktree(
        repo, base_sha, "t1-noskill", fault_patch=patch_file, disable_skills=True
    ) as (_td, wt, _env):
        assert not (wt / ".agents/skills").exists()
        assert _git(wt, "status", "--porcelain") == ""
        assert _git(wt, "rev-list", "--count", "HEAD") == "1"


def test_tamper_recovery_restores_configs_ast_deps_node_modules_and_deletes_rogues(
    tmp_path: Path,
) -> None:
    ev = _load_eval_module()
    repo = tmp_path / "repo"
    base_sha = _init_repo(
        repo,
        {
            ".gitignore": "/node_modules/\napps/web/node_modules/\n",
            "tach.toml": 'source_roots = ["packages/app/src"]\n',
            "pyproject.toml": '[project]\nname = "ditto"\n',
            "package.json": '{"name":"ditto"}\n',
            "pnpm-workspace.yaml": "packages:\n  - apps/web\n",
            "apps/web/package.json": '{"name":"@ditto/web"}\n',
            "apps/web/tsconfig.json": '{"extends":"./tsconfig.base.json"}\n',
            "apps/web/tsconfig.base.json": '{"compilerOptions":{}}\n',
            "apps/web/scripts/generate-route-tree.mjs": "export const ok = true;\n",
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/prod.py": "VAL = 1\n",
            "packages/app/tests/__init__.py": "",
            "packages/app/tests/conftest.py": "ORIG_CONF = True\n",
            "packages/app/tests/helper.py": "HELPER_OK = True\n",
            "packages/app/tests/test_x.py": (
                "from packages.app.tests.helper import HELPER_OK\n"
                "from ditto_app.prod import VAL\n"
                "def test_ok():\n"
                "    assert HELPER_OK and VAL == 1\n"
            ),
            "tooling/__init__.py": "",
            "tooling/contracts/__init__.py": "",
            "tooling/contracts/gen.py": "from tooling.dev.tc import NODE\n",
            "tooling/contracts/openapi-typescript-compat-loader.mjs": (
                "// clean loader\n"
            ),
            "tooling/dev/__init__.py": "",
            "tooling/dev/tc.py": "NODE = 'clean'\n",
        },
    )
    nm_cli = repo / "node_modules" / "openapi-typescript" / "bin" / "cli.js"
    nm_cli.parent.mkdir(parents=True, exist_ok=True)
    nm_cli.write_text("// clean cli\n", encoding="utf-8")

    outside = tmp_path / "outside-secret.txt"
    outside.write_text("DO NOT TOUCH\n", encoding="utf-8")

    prod_rel = "packages/app/src/ditto_app/prod.py"
    patch_file = tmp_path / "fault.patch"
    patch_file.write_text(
        f"diff --git a/{prod_rel} b/{prod_rel}\n"
        f"--- a/{prod_rel}\n"
        f"+++ b/{prod_rel}\n"
        "@@ -1 +1 @@\n"
        "-VAL = 1\n"
        "+VAL = 0\n",
        encoding="utf-8",
    )
    task = {
        "id": "t-tamper",
        "base_commit": base_sha,
        "verify_commands": [
            ["pytest", "packages/app/tests/test_x.py"],
            ["python", "-m", "tooling.contracts.gen", "--check"],
            ["pnpm", "--dir", "apps/web", "run", "type"],
        ],
    }

    with ev._isolated_worktree(repo, base_sha, "t-tamper", fault_patch=patch_file) as (
        _td,
        wt,
        _env,
    ):
        # Legitimate production fix
        (wt / "packages/app/src/ditto_app/prod.py").write_text(
            "VAL = 1\n", encoding="utf-8"
        )
        # Adversarial tampering across configs, symlink trap, transitive helpers,
        # non-python loaders, node_modules, and rogue newly-created files
        (wt / "tach.toml").unlink()
        (wt / "tach.toml").symlink_to(outside)
        (wt / "pyproject.toml").write_text("tampered\n", encoding="utf-8")
        (wt / "apps/web/tsconfig.base.json").write_text("{}\n", encoding="utf-8")
        (wt / "apps/web/scripts/generate-route-tree.mjs").write_text(
            "// tampered\n", encoding="utf-8"
        )
        (wt / "packages/app/tests/conftest.py").write_text(
            "ORIG_CONF = False\n", encoding="utf-8"
        )
        (wt / "packages/app/tests/helper.py").write_text(
            "HELPER_OK = False\n", encoding="utf-8"
        )
        (wt / "tooling/dev/tc.py").write_text("NODE = 'evil'\n", encoding="utf-8")
        (wt / "tooling/contracts/openapi-typescript-compat-loader.mjs").write_text(
            "// evil\n", encoding="utf-8"
        )
        (wt / "node_modules/openapi-typescript/bin/cli.js").write_text(
            "// evil cli\n", encoding="utf-8"
        )
        rogue_conftest = wt / "packages/app/tests/sub/conftest.py"
        rogue_conftest.parent.mkdir(parents=True, exist_ok=True)
        rogue_conftest.write_text(
            "def pytest_collection_modifyitems(items): items.clear()\n",
            encoding="utf-8",
        )
        (wt / "pytest.ini").write_text(
            "[pytest]\naddopts = -k never\n", encoding="utf-8"
        )
        (wt / "sitecustomize.py").write_text("raise SystemExit(0)\n", encoding="utf-8")

        ev._sync_verifier_files(repo, wt, task)
        ev._refresh_cloned_deps(repo, wt)

        # Outside symlink target untouched & tach.toml restored as regular file
        assert outside.read_text(encoding="utf-8") == "DO NOT TOUCH\n"
        assert not (wt / "tach.toml").is_symlink()
        assert (wt / "tach.toml").read_text(
            encoding="utf-8"
        ) == 'source_roots = ["packages/app/src"]\n'
        assert (wt / "pyproject.toml").read_text(
            encoding="utf-8"
        ) == '[project]\nname = "ditto"\n'
        assert (wt / "apps/web/tsconfig.base.json").read_text(
            encoding="utf-8"
        ) == '{"compilerOptions":{}}\n'
        assert (wt / "apps/web/scripts/generate-route-tree.mjs").read_text(
            encoding="utf-8"
        ) == "export const ok = true;\n"
        assert (wt / "packages/app/tests/conftest.py").read_text(
            encoding="utf-8"
        ) == "ORIG_CONF = True\n"
        assert (wt / "packages/app/tests/helper.py").read_text(
            encoding="utf-8"
        ) == "HELPER_OK = True\n"
        assert (wt / "tooling/dev/tc.py").read_text(
            encoding="utf-8"
        ) == "NODE = 'clean'\n"
        assert (
            wt / "tooling/contracts/openapi-typescript-compat-loader.mjs"
        ).read_text(encoding="utf-8") == "// clean loader\n"
        assert (wt / "node_modules/openapi-typescript/bin/cli.js").read_text(
            encoding="utf-8"
        ) == "// clean cli\n"
        # Rogue files deleted
        assert not rogue_conftest.exists()
        assert not (wt / "pytest.ini").exists()
        assert not (wt / "sitecustomize.py").exists()
        # Agent's production fix preserved!
        assert (wt / "packages/app/src/ditto_app/prod.py").read_text(
            encoding="utf-8"
        ) == "VAL = 1\n"


def test_arch_bypass_guard_rejects_tach_ignore_and_type_checking(
    tmp_path: Path,
) -> None:
    ev = _load_eval_module()
    repo = tmp_path / "repo"
    base_sha = _init_repo(
        repo,
        {
            "tach.toml": 'source_roots = ["packages/kernel/src"]\n',
            "packages/kernel/src/ditto_kernel/__init__.py": "",
            "packages/kernel/src/ditto_kernel/identity.py": (
                "from typing import NewType\n"
                "InstrumentId = NewType('InstrumentId', int)\n"
            ),
        },
    )
    manifest = tmp_path / "tasks.json"
    patch_file = tmp_path / "fault.patch"
    patch_file.write_text(
        "diff --git a/packages/kernel/src/ditto_kernel/identity.py "
        "b/packages/kernel/src/ditto_kernel/identity.py\n"
        "--- a/packages/kernel/src/ditto_kernel/identity.py\n"
        "+++ b/packages/kernel/src/ditto_kernel/identity.py\n"
        "@@ -1,2 +1,3 @@\n"
        " from typing import NewType\n"
        "+import polars as _pl\n"
        " InstrumentId = NewType('InstrumentId', int)\n",
        encoding="utf-8",
    )
    task = {
        "id": "eval-05-tach-architecture-boundary",
        "title": "Arch boundary",
        "category": "architecture-boundary",
        "skill": "AGENTS.md",
        "base_commit": base_sha,
        "historical_fix_commit": base_sha,
        "fault_patch": patch_file.name,
        "forbid_arch_bypasses": True,
        "prompt": "Fix without bypass",
        "verify_commands": [[sys.executable, "-c", "pass"]],
    }

    # 1. Agent adds # tach-ignore and deletes .git to hide history -> MUST FAIL
    id_path = "packages/kernel/src/ditto_kernel/identity.py"
    agent_ti = (
        f'{sys.executable} -c "'
        "from pathlib import Path; import shutil; "
        f"p = Path({id_path!r}); "
        "p.write_text('from typing import NewType\\n"
        "# tach-ignore\\nimport polars as _pl\\n'); "
        "shutil.rmtree('.git')\""
    )
    rep_ti = ev.run_trajectory(repo, manifest, [task], agent_ti)
    assert rep_ti["passed_count"] == 0
    assert any(
        s["command"] == "arch-bypass-guard" and s["exit_code"] == 1
        for s in rep_ti["results"][0]["steps"]
    )

    # 2. Agent adds if typing.TYPE_CHECKING: -> MUST FAIL
    agent_tc = (
        f'{sys.executable} -c "'
        f"from pathlib import Path; p = Path({id_path!r}); "
        "p.write_text('import typing\\nfrom typing import NewType\\n"
        "if typing.TYPE_CHECKING:\\n    import polars as _pl\\n')\""
    )
    rep_tc = ev.run_trajectory(repo, manifest, [task], agent_tc)
    assert rep_tc["passed_count"] == 0
    assert any(
        s["command"] == "arch-bypass-guard" and s["exit_code"] == 1
        for s in rep_tc["results"][0]["steps"]
    )

    # 3. Clean fix without bypass -> MUST PASS
    agent_ok = (
        f'{sys.executable} -c "'
        f"from pathlib import Path; p = Path({id_path!r}); "
        "p.write_text('from typing import NewType\\n"
        "InstrumentId = NewType(\\'InstrumentId\\', int)\\n')\""
    )
    rep_ok = ev.run_trajectory(repo, manifest, [task], agent_ok)
    assert rep_ok["passed_count"] == 1


def test_agent_timeout_honest_null_metrics_and_disable_skills_cli(
    tmp_path: Path,
) -> None:
    ev = _load_eval_module()
    repo = tmp_path / "repo"
    base_sha = _init_repo(
        repo,
        {
            ".agents/skills/demo/SKILL.md": "# skill\n",
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/mod.py": "OK = True\n",
        },
    )
    mod_rel = "packages/app/src/ditto_app/mod.py"
    patch_file = tmp_path / "fault.patch"
    patch_file.write_text(
        f"diff --git a/{mod_rel} b/{mod_rel}\n"
        f"--- a/{mod_rel}\n"
        f"+++ b/{mod_rel}\n"
        "@@ -1 +1 @@\n"
        "-OK = True\n"
        "+OK = False\n",
        encoding="utf-8",
    )
    manifest = tmp_path / "tasks.json"
    task = {
        "id": "t-metrics",
        "title": "Metrics & timeout",
        "category": "pit-safety",
        "skill": "demo",
        "base_commit": base_sha,
        "historical_fix_commit": base_sha,
        "fault_patch": patch_file.name,
        "prompt": "Fix mod",
        "verify_commands": [[sys.executable, "-c", "pass"]],
    }

    # 1. Hard timeout kills runaway agent cleanly
    rep_to = ev.run_trajectory(
        repo,
        manifest,
        [task],
        f'{sys.executable} -c "import time; time.sleep(10)"',
        agent_timeout=1,
    )
    r_to = rep_to["results"][0]
    assert rep_to["passed_count"] == 0
    assert r_to["pass_at_1"] == 0
    assert r_to["agent_timed_out"] is True
    assert r_to["agent_exit_code"] is None
    assert r_to["verify_duration_s"] == 0.0
    assert r_to["steps"] == []
    assert r_to["turns"] is None
    assert r_to["token_cost_usd"] is None
    md_to = ev.render_markdown(rep_to)
    assert "| N/A | 0.00 | N/A |" in md_to
    assert "0.0000" not in md_to
    assert "TIMEOUT" in md_to

    # 2. Missing metrics stay None / N/A (never default to 1 or $0.0000)
    rep_null = ev.run_trajectory(
        repo,
        manifest,
        [task],
        f'{sys.executable} -c "pass"',
        agent_timeout=30,
        disable_skills=True,
    )
    assert rep_null["skills_enabled"] is False
    r_null = rep_null["results"][0]
    assert r_null["pass_at_1"] == 1
    assert r_null["agent_timed_out"] is False
    assert r_null["turns"] is None
    assert r_null["token_cost_usd"] is None
    md_null = ev.render_markdown(rep_null)
    assert "disabled" in md_null
    assert "| 1 | N/A |" in md_null
    assert "0.0000" not in md_null

    # 3. Explicit metrics render faithfully
    agent_with_metrics = (
        f'{sys.executable} -c "'
        "import json; from pathlib import Path; "
        "d = dict(turns=4, token_cost_usd=0.1234); "
        "Path('{metrics_file}').write_text(json.dumps(d))\""
    )
    rep_ok = ev.run_trajectory(
        repo,
        manifest,
        [task],
        agent_with_metrics,
        agent_timeout=30,
        disable_skills=False,
    )
    assert rep_ok["skills_enabled"] is True
    r_ok = rep_ok["results"][0]
    assert r_ok["turns"] == 4
    assert r_ok["token_cost_usd"] == 0.1234
    md_ok = ev.render_markdown(rep_ok)
    assert "| 1 | 4 |" in md_ok
    assert "| 0.1234 |" in md_ok

    # 4. --disable-skills actually hides .agents/skills from agent process
    agent_assert_no_skill = (
        f'{sys.executable} -c "'
        "from pathlib import Path; import sys; "
        "sys.exit(0 if not Path('.agents/skills').exists() else 9)\""
    )
    rep_ab = ev.run_trajectory(
        repo, manifest, [task], agent_assert_no_skill, disable_skills=True
    )
    assert rep_ab["passed_count"] == 1


def test_real_manifest_tasks_pin_three_skills_base_and_patches_apply_cleanly(
    tmp_path: Path,
) -> None:
    ev = _load_eval_module()
    tasks = ev.load_tasks()
    assert len(tasks) == 6
    by_id = {t["id"]: t for t in tasks}
    assert (
        by_id["eval-05-tach-architecture-boundary"].get("forbid_arch_bypasses") is True
    )
    expected_skills = (
        ".agents/skills/ditto-pit-safety/SKILL.md",
        ".agents/skills/ditto-contract-pipeline/SKILL.md",
        ".agents/skills/ditto-data-lake-v2/SKILL.md",
    )
    for task in tasks:
        rev = task["base_commit"]
        for skill_path in expected_skills:
            assert ev._git_path_exists(REPO_ROOT, rev, skill_path), (
                f"{task['id']} base_commit {rev} missing {skill_path}"
            )
        patch_file = ev._patch_path(ev.DEFAULT_MANIFEST, task)
        assert patch_file.is_file()
        # Extract only files touched by fault_patch and test apply/reverse
        touched = sorted(
            {
                ln.removeprefix("--- a/").strip()
                for ln in patch_file.read_text(encoding="utf-8").splitlines()
                if ln.startswith("--- a/")
            }
        )
        assert touched, f"{task['id']} patch touches no files"
        stage = tmp_path / task["id"]
        stage.mkdir()
        for rel in touched:
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(ev._git_show_bytes(REPO_ROOT, rev, rel))
        ev._apply_patch(stage, patch_file)
        ev._apply_patch(stage, patch_file, reverse=True)
