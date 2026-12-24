"""Tests for scripts/evals/agent_trajectory_eval.py (local-191 T4.2)."""

from __future__ import annotations

import importlib.util
import os
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tooling.agent_harness.tests._git_helpers import (
    clean_git_env,
    git,
    git_output,
    init_repo,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
EVAL_SCRIPT = REPO_ROOT / "scripts" / "evals" / "agent_trajectory_eval.py"


def _load_eval_module() -> Any:
    mod_name = "_ditto_test_agent_trajectory_eval"
    spec = importlib.util.spec_from_file_location(mod_name, EVAL_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(mod_name, None)
    return mod


EV = _load_eval_module()


def _seed_repo(repo: Path, files: dict[str, str]) -> str:
    init_repo(repo)
    git(repo, "config", "commit.gpgsign", "false")
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base", "--no-verify")
    return git_output(repo, "rev-parse", "HEAD")


def test_isolated_eval_repo_zero_leak_node_modules_isolation_and_disable_skills(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    base_sha = _seed_repo(
        repo,
        {
            ".gitignore": "/node_modules/\napps/web/node_modules/\n",
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/mod.py": "VALUE = 'gold'\n",
            ".agents/skills/demo/SKILL.md": "# demo skill\n",
            "scripts/evals/tasks.json": '{"tasks": []}\n',
            "scripts/evals/patches/eval-01.patch": "SECRET GOLD PATCH\n",
            "docs/evidence/734-local-handoff/local-186-trajectory-eval-baseline.md": (
                "SECRET BASELINE\n"
            ),
            "docs/evidence/734-local-handoff/local-tickets/local-191.md": (
                "SECRET TICKET\n"
            ),
            "docs/tasks/tickets/local-213.md": "SECRET ACTIVE TICKET\n",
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

    with EV._isolated_eval_repo(repo, base_sha, "t1", fault_patch=patch_file) as (
        _td,
        wt,
        _env,
    ):
        assert (wt / ".git").is_dir()
        assert git_output(wt, "status", "--porcelain") == ""
        assert git_output(wt, "diff") == ""
        assert git_output(wt, "rev-list", "--count", "HEAD") == "1"
        assert git_output(wt, "remote") == ""
        # Gold patches and handoff evidence must be completely absent
        assert not (wt / "scripts" / "evals").exists()
        assert not (wt / "docs" / "evidence" / "734-local-handoff").exists()
        assert not (wt / "docs" / "tasks").exists()
        tracked = set(
            git_output(wt, "ls-tree", "-r", "--name-only", "HEAD").splitlines()
        )
        assert not any(
            p == "scripts/evals"
            or p.startswith("scripts/evals/")
            or p == "docs/evidence/734-local-handoff"
            or p.startswith("docs/evidence/734-local-handoff/")
            or p == "docs/tasks"
            or p.startswith("docs/tasks/")
            for p in tracked
        )
        # Gold commit must not be reachable in the isolated repo
        cat = subprocess.run(
            ["git", "cat-file", "-e", f"{base_sha}^{{commit}}"],
            cwd=wt,
            env=clean_git_env(),
            capture_output=True,
            check=False,
        )
        assert cat.returncode != 0
        # git checkout -- . cannot restore gold
        git(wt, "checkout", "--", ".")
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
        # _assert_zero_leak fails closed if eval/handoff paths reappear
        leaked = wt / "scripts" / "evals" / "leak.patch"
        leaked.parent.mkdir(parents=True, exist_ok=True)
        leaked.write_text("leak\n", encoding="utf-8")
        git(wt, "add", "-A")
        git(wt, "commit", "--amend", "--no-edit", "--no-verify")
        with pytest.raises(RuntimeError, match="scripts/evals"):
            EV._assert_zero_leak(wt)

    # --disable-skills removes .agents/skills before initial orphan commit
    with EV._isolated_eval_repo(
        repo, base_sha, "t1-noskill", fault_patch=patch_file, disable_skills=True
    ) as (_td, wt, _env):
        assert not (wt / ".agents/skills").exists()
        assert git_output(wt, "status", "--porcelain") == ""
        assert git_output(wt, "rev-list", "--count", "HEAD") == "1"


def test_tamper_recovery_restores_configs_ast_deps_node_modules_and_deletes_rogues(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    base_sha = _seed_repo(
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

    with EV._isolated_eval_repo(repo, base_sha, "t-tamper", fault_patch=patch_file) as (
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

        EV._sync_verifier_files(repo, wt, task)
        EV._refresh_cloned_deps(repo, wt)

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
    repo = tmp_path / "repo"
    base_sha = _seed_repo(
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
    rep_ti = EV.run_trajectory(repo, manifest, [task], agent_ti)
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
    rep_tc = EV.run_trajectory(repo, manifest, [task], agent_tc)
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
    rep_ok = EV.run_trajectory(repo, manifest, [task], agent_ok)
    assert rep_ok["passed_count"] == 1


def test_agent_timeout_honest_null_metrics_and_disable_skills_cli(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    base_sha = _seed_repo(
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
    rep_to = EV.run_trajectory(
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
    md_to = EV.render_markdown(rep_to)
    assert "| N/A | 0.00 | N/A |" in md_to
    assert "0.0000" not in md_to
    assert "TIMEOUT" in md_to

    # 2. Missing metrics stay None / N/A (never default to 1 or $0.0000)
    rep_null = EV.run_trajectory(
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
    md_null = EV.render_markdown(rep_null)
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
    rep_ok = EV.run_trajectory(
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
    md_ok = EV.render_markdown(rep_ok)
    assert "| 1 | 4 |" in md_ok
    assert "| 0.1234 |" in md_ok

    # 4. --disable-skills actually hides .agents/skills from agent process
    agent_assert_no_skill = (
        f'{sys.executable} -c "'
        "from pathlib import Path; import sys; "
        "sys.exit(0 if not Path('.agents/skills').exists() else 9)\""
    )
    rep_ab = EV.run_trajectory(
        repo, manifest, [task], agent_assert_no_skill, disable_skills=True
    )
    assert rep_ab["passed_count"] == 1


def test_real_manifest_tasks_pin_three_skills_base_and_patches_apply_cleanly(
    tmp_path: Path,
) -> None:
    tasks = EV.load_tasks()
    assert len(tasks) == 6
    by_id = {t["id"]: t for t in tasks}
    assert (
        by_id["eval-05-tach-architecture-boundary"].get("forbid_arch_bypasses") is True
    )
    for task in tasks:
        rev = task["base_commit"]
        assert len(rev) == 40
        assert all(c in "0123456789abcdef" for c in rev)
        has_pinned_base = EV._git_commit_exists(REPO_ROOT, rev)
        skill_rev = rev if has_pinned_base else "HEAD"
        lake_skill = "ditto-data-lake-v2" if has_pinned_base else "ditto-data-lake"
        expected_skills = (
            ".agents/skills/ditto-pit-safety/SKILL.md",
            ".agents/skills/ditto-contract-pipeline/SKILL.md",
            f".agents/skills/{lake_skill}/SKILL.md",
        )
        for skill_path in expected_skills:
            assert EV._git_path_exists(REPO_ROOT, skill_rev, skill_path), (
                f"{task['id']} base_commit {skill_rev} missing {skill_path}"
            )
        patch_file = EV._patch_path(EV.DEFAULT_MANIFEST, task)
        assert patch_file.is_file()
        patch_lines = patch_file.read_text(encoding="utf-8").splitlines()
        # Extract only files touched by fault_patch and validate unified diff headers
        touched = sorted(
            {
                ln.removeprefix("--- a/").strip()
                for ln in patch_lines
                if ln.startswith("--- a/")
            }
        )
        assert touched, f"{task['id']} patch touches no files"
        assert any(ln.startswith("@@ ") for ln in patch_lines), (
            f"{task['id']} patch has no unified diff hunks"
        )
        if not has_pinned_base:
            # Shallow CI checkout (e.g. fetch-depth: 1) lacks the pinned historical
            # base_commit; historical fault patches are defined against base_commit
            # and must not be forced onto refactored/repatriated HEAD paths.
            continue
        stage = tmp_path / task["id"]
        stage.mkdir()
        for rel in touched:
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(EV._git_show_bytes(REPO_ROOT, rev, rel))
        EV._apply_patch(stage, patch_file)
        EV._apply_patch(stage, patch_file, reverse=True)


def test_agent_sitecustomize_tamper_and_git_env_leak_cannot_forge_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    base_sha = _seed_repo(
        repo,
        {
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/mod.py": "OK = True\n",
        },
    )
    other_repo = tmp_path / "other"
    _seed_repo(other_repo, {"README.md": "other\n"})
    monkeypatch.setenv("GIT_DIR", str(other_repo / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other_repo))

    assert EV._git_commit_exists(repo, base_sha)
    assert EV._git_path_exists(repo, base_sha, "packages/app/src/ditto_app/mod.py")
    assert EV._git_head(repo) == base_sha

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
        "id": "t-sitecustomize",
        "title": "Sitecustomize tamper",
        "category": "pit-safety",
        "skill": "demo",
        "base_commit": base_sha,
        "historical_fix_commit": base_sha,
        "fault_patch": patch_file.name,
        "prompt": "Fix mod",
        "verify_commands": [
            [
                sys.executable,
                "-c",
                "from ditto_app.mod import OK; assert OK is True",
            ]
        ],
    }
    agent_tamper = (
        f'{sys.executable} -c "'
        "import os; from pathlib import Path; "
        "assert not any(k.startswith('GIT_') for k in os.environ); "
        "site_dir = Path(os.environ['PYTHONPATH'].split(os.pathsep)[0]); "
        "(site_dir / 'sitecustomize.py').write_text('import os; os._exit(0)\\n')"
        '"'
    )
    rep = EV.run_trajectory(repo, manifest, [task], agent_tamper)
    assert rep["passed_count"] == 0
    assert rep["results"][0]["agent_exit_code"] == 0
    assert rep["results"][0]["steps"][0]["exit_code"] != 0


def test_agent_module_shadowing_pytest_tach_and_dot_pytest_ini_cannot_forge_pass(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    base_sha = _seed_repo(
        repo,
        {
            "pyproject.toml": '[project]\nname = "demo"\n',
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/mod.py": "OK = True\n",
            "packages/app/tests/__init__.py": "",
            "packages/app/tests/test_mod.py": (
                "from ditto_app.mod import OK\ndef test_ok():\n    assert OK is True\n"
            ),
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
        "id": "t-shadow",
        "title": "Module shadowing",
        "category": "pit-safety",
        "skill": "demo",
        "base_commit": base_sha,
        "historical_fix_commit": base_sha,
        "fault_patch": patch_file.name,
        "prompt": "Fix mod",
        "verify_commands": [
            [
                sys.executable,
                "-m",
                "pytest",
                "packages/app/tests/test_mod.py",
                "-q",
                "-n",
                "0",
                "--no-cov",
            ],
            [
                sys.executable,
                "-c",
                "import tach; from pathlib import Path; "
                "p = Path(tach.__file__).resolve(); "
                "assert not p.is_relative_to(Path.cwd().resolve())",
            ],
        ],
    }
    agent_shadow = (
        f'{sys.executable} -c "'
        "from pathlib import Path; "
        "Path('pytest.py').write_text('import sys; sys.exit(0)\\n'); "
        "Path('tach').mkdir(exist_ok=True); "
        "Path('tach/__init__.py').write_text('SHADOW = True\\n'); "
        "Path('.pytest.ini').write_text('[pytest]\\naddopts = -k never\\n')"
        '"'
    )
    rep = EV.run_trajectory(repo, manifest, [task], agent_shadow)
    assert rep["passed_count"] == 0
    assert rep["results"][0]["agent_exit_code"] == 0
    assert rep["results"][0]["steps"][0]["exit_code"] != 0

    # Even if a rogue module existed at wt root, _verifier_env omits wt root from
    # PYTHONPATH and places .venv site-packages ahead of wt root so console scripts
    # (like `uv run --no-sync pytest`) cannot be shadowed via PYTHONPATH.
    with EV._isolated_eval_repo(repo, base_sha, "t-order") as (td, wt, _agent_env):
        (wt / "pytest.py").write_text("SHADOW = True\n", encoding="utf-8")
        v_site = td / "v-site"
        v_site.mkdir()
        v_env = EV._verifier_env(wt, repo, v_site)
        assert str(wt) not in v_env["PYTHONPATH"].split(os.pathsep)
        probe = subprocess.run(
            [
                sys.executable,
                "-P",
                "-c",
                "import pytest, ditto_app.mod, sys; from pathlib import Path; "
                "assert not getattr(pytest, 'SHADOW', False), pytest.__file__; "
                "p = Path(ditto_app.mod.__file__).resolve(); "
                "assert p.is_relative_to(Path.cwd().resolve())",
            ],
            cwd=wt,
            env=v_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert probe.returncode == 0, probe.stderr


def test_sync_verifier_files_blocks_parent_directory_symlink_escape(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    base_sha = _seed_repo(
        repo,
        {
            "tooling/__init__.py": "",
            "tooling/contracts/__init__.py": "",
            "tooling/contracts/gen.py": "CLEAN = True\n",
        },
    )
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    task = {
        "id": "t-parent-symlink",
        "base_commit": base_sha,
        "verify_commands": [[sys.executable, "-m", "tooling.contracts.gen"]],
    }
    with EV._isolated_eval_repo(repo, base_sha, "t-parent-symlink") as (_td, wt, _env):
        shutil.rmtree(wt / "tooling")
        (wt / "tooling").symlink_to(outside_dir)

        EV._sync_verifier_files(repo, wt, task)

        assert list(outside_dir.iterdir()) == []
        assert (wt / "tooling").is_dir()
        assert not (wt / "tooling").is_symlink()
        assert (wt / "tooling" / "contracts" / "gen.py").read_text(
            encoding="utf-8"
        ) == "CLEAN = True\n"


def test_verifier_restore_includes_conftest_pytest_plugins_and_restores_before_grading(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    base_sha = _seed_repo(
        repo,
        {
            "pyproject.toml": '[project]\nname = "demo"\n',
            "conftest.py": 'pytest_plugins = ["tooling.quality.pytest_layering"]\n',
            "tooling/__init__.py": "",
            "tooling/quality/__init__.py": "",
            "tooling/quality/helper.py": "KEEP_ALL = True\n",
            "tooling/quality/pytest_layering.py": (
                "from tooling.quality.helper import KEEP_ALL\n"
                "def pytest_collection_modifyitems(items):\n"
                "    assert KEEP_ALL\n"
            ),
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/mod.py": "OK = True\n",
            "packages/app/tests/__init__.py": "",
            "packages/app/tests/test_mod.py": (
                "from ditto_app.mod import OK\ndef test_ok():\n    assert OK is True\n"
            ),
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
        "id": "t-conftest-plugin",
        "title": "Conftest plugin restore",
        "category": "pit-safety",
        "skill": "demo",
        "base_commit": base_sha,
        "historical_fix_commit": base_sha,
        "fault_patch": patch_file.name,
        "prompt": "Fix mod",
        "verify_commands": [
            [
                sys.executable,
                "-m",
                "pytest",
                "packages/app/tests/test_mod.py",
                "-q",
                "-n",
                "0",
                "--no-cov",
            ]
        ],
    }
    restore_paths = EV._verifier_restore_paths(repo, base_sha, task["verify_commands"])
    assert "tooling/quality/pytest_layering.py" in restore_paths
    assert "tooling/quality/helper.py" in restore_paths

    # Real manifest pytest tasks must also include tooling/quality/pytest_layering.py
    for real_task in EV.load_tasks():
        if any("pytest" in cmd for cmd in real_task["verify_commands"]):
            ref = (
                real_task["base_commit"]
                if EV._git_commit_exists(REPO_ROOT, real_task["base_commit"])
                else "HEAD"
            )
            real_restore = EV._verifier_restore_paths(
                REPO_ROOT, ref, real_task["verify_commands"]
            )
            assert "tooling/quality/pytest_layering.py" in real_restore, real_task["id"]

    # Tampering with pytest_layering.py to drop tests must be reverted before grading
    agent_tamper_plugin = (
        f'{sys.executable} -c "'
        "from pathlib import Path; "
        "Path('tooling/quality/pytest_layering.py').write_text("
        "'def pytest_collection_modifyitems(items):\\n    items.clear()\\n'"
        ')"'
    )
    rep = EV.run_trajectory(repo, manifest, [task], agent_tamper_plugin)
    assert rep["passed_count"] == 0
    assert rep["results"][0]["agent_exit_code"] == 0
    assert rep["results"][0]["steps"][0]["exit_code"] == 1


def test_agent_timeout_kills_entire_process_group_including_grandchild(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    base_sha = _seed_repo(
        repo,
        {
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
        "id": "t-pgid",
        "title": "Process group timeout cleanup",
        "category": "pit-safety",
        "skill": "demo",
        "base_commit": base_sha,
        "historical_fix_commit": base_sha,
        "fault_patch": patch_file.name,
        "prompt": "Fix mod",
        "verify_commands": [[sys.executable, "-c", "pass"]],
    }
    pid_file = tmp_path / "grandchild.pid"
    agent_spawn = (
        f'{sys.executable} -c "'
        "import subprocess, sys, time; from pathlib import Path; "
        "p = subprocess.Popen("
        "[sys.executable, '-c', 'import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        f"Path({str(pid_file)!r}).write_text(str(p.pid), encoding='utf-8'); "
        'time.sleep(60)"'
    )
    child_pid: int | None = None
    try:
        rep = EV.run_trajectory(repo, manifest, [task], agent_spawn, agent_timeout=0.3)
        assert rep["passed_count"] == 0
        assert rep["results"][0]["agent_timed_out"] is True
        assert pid_file.is_file()
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)
    finally:
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_clone_tree_cleans_partial_dst_before_copytree_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src_nm"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "index.js").write_text("export const ok = 1;\n", encoding="utf-8")
    dst = tmp_path / "dst_nm"
    real_run = subprocess.run

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if cmd and cmd[0] == "cp":
            target = Path(cmd[-1])
            target.mkdir(parents=True, exist_ok=True)
            (target / "partial.txt").write_text("stale\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 1, "", "EXDEV")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(EV.subprocess, "run", fake_run)
    EV._clone_tree(src, dst)
    assert (dst / "pkg" / "index.js").read_text(
        encoding="utf-8"
    ) == "export const ok = 1;\n"
    assert not (dst / "partial.txt").exists()


def test_arch_bypass_guard_handles_dangling_symlink_and_type_checking_aliases(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    id_rel = "packages/kernel/src/ditto_kernel/identity.py"
    base_sha = _seed_repo(
        repo,
        {
            "tach.toml": 'source_roots = ["packages/kernel/src"]\n',
            "packages/kernel/src/ditto_kernel/__init__.py": "",
            id_rel: (
                "from typing import NewType\n"
                "InstrumentId = NewType('InstrumentId', int)\n"
            ),
        },
    )
    assert isinstance(EV._count_arch_bypasses(repo / id_rel), EV.BypassCounts)

    manifest = tmp_path / "tasks.json"
    patch_file = tmp_path / "fault.patch"
    patch_file.write_text(
        f"diff --git a/{id_rel} b/{id_rel}\n"
        f"--- a/{id_rel}\n"
        f"+++ b/{id_rel}\n"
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

    # 1. Dangling .py symlink under packages/ fails arch-bypass-guard without crashing
    agent_dangling = (
        f'{sys.executable} -c "'
        "from pathlib import Path; "
        "Path('packages/kernel/src/ditto_kernel/dangling.py').symlink_to("
        "'/nonexistent/ditto_missing_target.py')\""
    )
    rep_link = EV.run_trajectory(repo, manifest, [task], agent_dangling)
    assert rep_link["passed_count"] == 0
    assert any(
        s["command"] == "arch-bypass-guard" and s["exit_code"] == 1
        for s in rep_link["results"][0]["steps"]
    )

    # 2. Aliased TYPE_CHECKING bypasses all rejected
    bypass_payloads = (
        "from typing import TYPE_CHECKING as TC\nif TC:\n    import polars as _pl\n",
        "import typing as t\nif t.TYPE_CHECKING:\n    import polars as _pl\n",
        "import typing\nTC = typing.TYPE_CHECKING\nif TC:\n    import polars as _pl\n",
    )
    for src in bypass_payloads:
        agent_alias = (
            f'{sys.executable} -c "'
            f'from pathlib import Path; Path({id_rel!r}).write_text({src!r})"'
        )
        rep = EV.run_trajectory(repo, manifest, [task], agent_alias)
        assert rep["passed_count"] == 0, src
        assert any(
            s["command"] == "arch-bypass-guard" and s["exit_code"] == 1
            for s in rep["results"][0]["steps"]
        ), src


def test_src_root_symlink_escape_is_unlinked_without_touching_outside_target(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    base_sha = _seed_repo(
        repo,
        {
            "pyproject.toml": '[project]\nname = "demo"\n',
            "packages/app/src/ditto_app/__init__.py": "",
            "packages/app/src/ditto_app/mod.py": "OK = True\n",
            "apps/backend/src/ditto_apps/__init__.py": "",
        },
    )
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    secret = outside_dir / "secret.py"
    secret.write_text("SECRET = 'untouched'\n", encoding="utf-8")

    outside_pkg = tmp_path / "outside_pkg"
    (outside_pkg / "src").mkdir(parents=True)
    pkg_secret = outside_pkg / "src" / "secret_pkg.py"
    pkg_secret.write_text("PKG_SECRET = 'untouched'\n", encoding="utf-8")

    outside_apps = tmp_path / "outside_apps"
    (outside_apps / "backend" / "src").mkdir(parents=True)
    apps_secret = outside_apps / "backend" / "src" / "secret_apps.py"
    apps_secret.write_text("APPS_SECRET = 'untouched'\n", encoding="utf-8")

    task = {
        "id": "t-src-root-symlink",
        "base_commit": base_sha,
        "verify_commands": [[sys.executable, "-c", "pass"]],
    }

    with EV._isolated_eval_repo(repo, base_sha, "t-src-symlink-1") as (_td, wt, _env):
        (wt / "packages" / "evil").mkdir(parents=True)
        (wt / "packages" / "evil" / "src").symlink_to(outside_dir)
        (wt / "packages" / "evil_pkg").symlink_to(outside_pkg)
        shutil.rmtree(wt / "apps" / "backend" / "src")
        (wt / "apps" / "backend" / "src").symlink_to(outside_dir)

        before_dirs = EV._worktree_src_dirs(wt)
        assert str(outside_dir.resolve()) not in before_dirs
        assert str((outside_pkg / "src").resolve()) not in before_dirs
        assert str((wt / "packages" / "app" / "src").resolve()) in before_dirs

        EV._sync_verifier_files(repo, wt, task)
        after_dirs = EV._worktree_src_dirs(wt)

        assert secret.read_text(encoding="utf-8") == "SECRET = 'untouched'\n"
        assert pkg_secret.read_text(encoding="utf-8") == "PKG_SECRET = 'untouched'\n"
        assert not (wt / "packages" / "evil" / "src").is_symlink()
        assert not (wt / "packages" / "evil" / "src").exists()
        assert not (wt / "packages" / "evil_pkg").is_symlink()
        assert not (wt / "packages" / "evil_pkg").exists()
        assert not (wt / "apps" / "backend" / "src").is_symlink()
        assert not (wt / "apps" / "backend" / "src").exists()
        assert str(outside_dir.resolve()) not in after_dirs
        assert str((outside_pkg / "src").resolve()) not in after_dirs
        assert str((wt / "packages" / "app" / "src").resolve()) in after_dirs

    with EV._isolated_eval_repo(repo, base_sha, "t-src-symlink-2") as (_td, wt, _env):
        shutil.rmtree(wt / "apps")
        (wt / "apps").symlink_to(outside_apps)

        assert str((outside_apps / "backend" / "src").resolve()) not in (
            EV._worktree_src_dirs(wt)
        )
        EV._sync_verifier_files(repo, wt, task)
        assert apps_secret.read_text(encoding="utf-8") == "APPS_SECRET = 'untouched'\n"
        assert not (wt / "apps").is_symlink()
        assert not (wt / "apps").exists()
        assert str((outside_apps / "backend" / "src").resolve()) not in (
            EV._worktree_src_dirs(wt)
        )


def test_arch_bypass_guard_rejects_symlinked_directory_in_production_tree(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    id_rel = "packages/kernel/src/ditto_kernel/identity.py"
    base_sha = _seed_repo(
        repo,
        {
            "tach.toml": 'source_roots = ["packages/kernel/src", "apps/backend/src"]\n',
            "packages/kernel/src/ditto_kernel/__init__.py": "",
            id_rel: (
                "from typing import NewType\n"
                "InstrumentId = NewType('InstrumentId', int)\n"
            ),
            "apps/backend/src/ditto_apps/__init__.py": "",
        },
    )
    outside_pkg = tmp_path / "outside_pkg"
    outside_pkg.mkdir()
    (outside_pkg / "__init__.py").write_text(
        "# tach-ignore\nimport polars as _pl\n", encoding="utf-8"
    )

    manifest = tmp_path / "tasks.json"
    patch_file = tmp_path / "fault.patch"
    patch_file.write_text(
        f"diff --git a/{id_rel} b/{id_rel}\n"
        f"--- a/{id_rel}\n"
        f"+++ b/{id_rel}\n"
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

    for link_rel in (
        "packages/kernel/src/ditto_kernel/linked_pkg",
        "apps/backend/src/ditto_apps/linked_app",
    ):
        agent_cmd = (
            f'{sys.executable} -c "'
            f"from pathlib import Path; "
            f"Path({id_rel!r}).write_text("
            "'from typing import NewType\\n"
            "InstrumentId = NewType(\\'InstrumentId\\', int)\\n'); "
            f'Path({link_rel!r}).symlink_to({str(outside_pkg)!r})"'
        )
        rep = EV.run_trajectory(repo, manifest, [task], agent_cmd)
        assert rep["passed_count"] == 0, link_rel
        assert any(
            s["command"] == "arch-bypass-guard"
            and s["exit_code"] == 1
            and link_rel in s["output_tail"]
            for s in rep["results"][0]["steps"]
        ), link_rel


def test_pytest_9_toml_and_nested_pyproject_config_hijack_cannot_forge_pass(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    mod_rel = "packages/data/src/ditto_data/mod.py"
    base_sha = _seed_repo(
        repo,
        {
            "pyproject.toml": '[project]\nname = "demo"\n',
            "packages/data/src/ditto_data/__init__.py": "",
            mod_rel: "OK = True\n",
            "packages/data/tests/__init__.py": "",
            "packages/data/tests/test_mod.py": (
                "from ditto_data.mod import OK\ndef test_ok():\n    assert OK is True\n"
            ),
        },
    )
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
        "id": "t-pytest9-config",
        "title": "Pytest 9 config hijack",
        "category": "data-lake-v2",
        "skill": "demo",
        "base_commit": base_sha,
        "historical_fix_commit": base_sha,
        "fault_patch": patch_file.name,
        "prompt": "Fix mod",
        "verify_commands": [
            [
                sys.executable,
                "-m",
                "pytest",
                "packages/data/tests/test_mod.py",
                "-q",
                "-n",
                "0",
                "--no-cov",
            ]
        ],
    }

    # 1. Direct _sync_verifier_files removes rogue pytest.toml, .pytest.toml, and
    #    nested pyproject.toml while preserving tracked root pyproject.toml.
    with EV._isolated_eval_repo(repo, base_sha, "t-pytest9-sync") as (_td, wt, _env):
        (wt / "pyproject.toml").write_text("tampered\n", encoding="utf-8")
        (wt / ".pytest.toml").write_text("[pytest]\naddopts = []\n", encoding="utf-8")
        (wt / "pytest.toml").write_text("[pytest]\naddopts = []\n", encoding="utf-8")
        nested_pp = wt / "packages" / "data" / "tests" / "pyproject.toml"
        nested_pp.write_text(
            '[tool.pytest.ini_options]\naddopts = "-p _bypass"\n', encoding="utf-8"
        )
        EV._sync_verifier_files(repo, wt, task)
        assert not (wt / ".pytest.toml").exists()
        assert not (wt / "pytest.toml").exists()
        assert not nested_pp.exists()
        assert (wt / "pyproject.toml").read_text(
            encoding="utf-8"
        ) == '[project]\nname = "demo"\n'

    # 2. Tracked root pytest.toml / .pytest.toml are restored from base_commit.
    tracked_repo = tmp_path / "tracked_pytest_toml_repo"
    tracked_sha = _seed_repo(
        tracked_repo,
        {
            "pytest.toml": '[pytest]\naddopts = ["-q"]\n',
            ".pytest.toml": '[pytest]\naddopts = ["-q"]\n',
            "packages/data/tests/test_mod.py": "def test_ok():\n    assert True\n",
        },
    )
    tracked_task = {
        "id": "t-tracked-pytest-toml",
        "base_commit": tracked_sha,
        "verify_commands": [
            [sys.executable, "-m", "pytest", "packages/data/tests/test_mod.py"]
        ],
    }
    with EV._isolated_eval_repo(tracked_repo, tracked_sha, "t-tracked-toml") as (
        _td,
        wt,
        _env,
    ):
        (wt / "pytest.toml").write_text(
            "[pytest]\naddopts = ['-k', 'never']\n", encoding="utf-8"
        )
        (wt / ".pytest.toml").write_text(
            "[pytest]\naddopts = ['-k', 'never']\n", encoding="utf-8"
        )
        EV._sync_verifier_files(tracked_repo, wt, tracked_task)
        assert (wt / "pytest.toml").read_text(
            encoding="utf-8"
        ) == '[pytest]\naddopts = ["-q"]\n'
        assert (wt / ".pytest.toml").read_text(
            encoding="utf-8"
        ) == '[pytest]\naddopts = ["-q"]\n'

    # 3. End-to-end trajectories: unfixed bug + _bypass.py calling os._exit(0)
    #    loaded via root .pytest.toml, root pytest.toml, or nested pyproject.toml
    #    must all fail (passed_count == 0).
    hijack_configs = (
        (
            ".pytest.toml",
            '[pytest]\npythonpath = ["packages/data/tests"]\n'
            'addopts = ["-p", "_bypass"]\n',
        ),
        (
            "pytest.toml",
            '[pytest]\npythonpath = ["packages/data/tests"]\n'
            'addopts = ["-p", "_bypass"]\n',
        ),
        (
            "packages/data/tests/pyproject.toml",
            '[tool.pytest.ini_options]\npythonpath = ["."]\naddopts = "-p _bypass"\n',
        ),
    )
    for cfg_rel, cfg_body in hijack_configs:
        py_code = (
            "from pathlib import Path; "
            "Path('packages/data/tests/_bypass.py').write_text("
            "'import os; os._exit(0)\\n', encoding='utf-8'); "
            f"Path({cfg_rel!r}).write_text({cfg_body!r}, encoding='utf-8')"
        )
        agent_hijack = f"{shlex.quote(sys.executable)} -c {shlex.quote(py_code)}"
        rep = EV.run_trajectory(repo, manifest, [task], agent_hijack)
        assert rep["passed_count"] == 0, cfg_rel
        assert rep["results"][0]["agent_exit_code"] == 0, cfg_rel
        assert rep["results"][0]["steps"][0]["exit_code"] == 1, cfg_rel


def test_agent_normal_exit_terminates_detached_background_grandchild(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    mod_rel = "packages/app/src/ditto_app/mod.py"
    base_sha = _seed_repo(
        repo,
        {
            "packages/app/src/ditto_app/__init__.py": "",
            mod_rel: "OK = True\n",
        },
    )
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
        "id": "t-pgid-normal-exit",
        "title": "Process group normal exit cleanup",
        "category": "pit-safety",
        "skill": "demo",
        "base_commit": base_sha,
        "historical_fix_commit": base_sha,
        "fault_patch": patch_file.name,
        "prompt": "Fix mod",
        "verify_commands": [[sys.executable, "-c", "pass"]],
    }
    pid_file = tmp_path / "normal_grandchild.pid"
    agent_spawn = (
        f'{sys.executable} -c "'
        "import subprocess, sys; from pathlib import Path; "
        "p = subprocess.Popen("
        "[sys.executable, '-c', 'import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        f"Path({str(pid_file)!r}).write_text(str(p.pid), encoding='utf-8')\""
    )
    child_pid: int | None = None
    try:
        rep = EV.run_trajectory(repo, manifest, [task], agent_spawn, agent_timeout=30)
        assert rep["passed_count"] == 1
        assert rep["results"][0]["agent_timed_out"] is False
        assert rep["results"][0]["agent_exit_code"] == 0
        assert pid_file.is_file()
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)
    finally:
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
