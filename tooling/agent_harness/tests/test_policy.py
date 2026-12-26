"""Git-visible changes, verification scope and local telemetry."""

from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import tooling.agent_harness.policy as pm
import tooling.agent_harness.runner as rm
from tooling.agent_harness.tests._git_helpers import git as _git
from tooling.agent_harness.tests._git_helpers import init_repo as _init

ROOT = Path(__file__).resolve().parents[3]


def _commit(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, "utf-8")
    _git(root, "add", rel)
    _git(root, "commit", "-qm", "f")
    return p


def test_changed_paths_tracks_untracked_deletions_and_renames(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init(repo)
    f = _commit(repo, "old.py", "X = 1\n")
    (repo / "new.ts").write_text("export const x = 1;\n", "utf-8")
    assert pm.changed_paths(repo) == ["new.ts"]
    (repo / "new.ts").unlink()
    f.unlink()
    assert pm.changed_paths(repo) == ["old.py"]
    _git(repo, "checkout", "--", "old.py")
    _git(repo, "mv", "old.py", "moved.py")
    assert pm.changed_paths(repo) == ["moved.py", "old.py"]


def test_diff_classification_handles_scopes_and_executable_prose(
    tmp_path: Path,
) -> None:
    api_r = "apps/backend/src/ditto_apps/api/routes"
    cases = {
        "docs": ["docs/architecture/overview.md"],
        "skills": [
            ".agents/skills/ditto-pit-safety/SKILL.md",
            "AGENTS.md",
            "packages/data/AGENTS.md",
            "docs/guide.md",
        ],
        "backend-tests": ["packages/data/tests/test_query.py"],
        "backend": ["apps/backend/src/ditto_apps/cli/main.py"],
        "web": ["apps/web/src/features/markets/index.ts"],
        "contract": ["contracts/openapi/v1.json"],
        "high-risk": ["packages/risk/src/ditto_risk/test_helper.py"],
        "contract-high-risk": [f"{api_r}/signals_routes.py"],
        "cross-stack": [
            f"{api_r}/system.py",
            "apps/web/src/features/system/api/status.ts",
        ],
        "root": ["pyproject.toml"],
        "harness": ["tooling/agent_harness/runner.py"],
        "unknown": ["unexpected/new-tool.conf"],
    }
    for exp, paths in cases.items():
        assert pm.classify_diff(paths) == exp, paths

    repo = tmp_path / "execprose"
    _init(repo)
    doc = _commit(repo, "packages/data/README.md", "prose\n")
    doc.write_text("v2\n", "utf-8")
    assert pm.classify_diff(pm.changed_paths(repo), root=repo) == "docs"
    doc.chmod(0o755)
    assert pm.classify_diff(pm.changed_paths(repo), root=repo) == "root"


def test_verification_commands_match_changed_scope(tmp_path: Path) -> None:

    vc = rm.verification_commands
    ct = [["task", "check"], ["task", "test-system"]]
    for lvl, paths, exp_cmds in (
        ("docs", ["README.md"], []),
        ("skills", [".agents/skills/registry.toml"], [["task", "harness-validate"]]),
        (
            "web",
            ["apps/web/src/a.ts"],
            [["task", "web-static-check"], ["task", "web-test"]],
        ),
        ("contract", ["contracts/openapi/v1.json"], ct),
    ):
        assert vc(lvl, paths, root=ROOT) == exp_cmds
    hr_p = [
        "packages/strategy/src/ditto_strategy/alpha/pipeline.py",
        "packages/data/README.md",
    ]
    hr = vc("high-risk", hr_p, root=ROOT)
    assert ["task", "pit"] in hr
    assert ["task", "backend-static"] in hr
    fast_c = next(c for c in hr if c[:3] == ["task", "test", "--"])
    assert "packages/strategy/tests" in fast_c
    assert "packages/data/tests" not in fast_c
    del_c = vc("backend-tests", ["packages/data/tests/test_gone.py"], root=tmp_path)
    assert any(
        "packages/data/tests" in " ".join(c) and "test_gone.py" not in " ".join(c)
        for c in del_c
    )
    fix_c = vc("backend-tests", ["apps/backend/tests/fixtures/x.json"], root=ROOT)
    assert any("apps/backend/tests" in " ".join(c) for c in fix_c)
    mix = ["packages/risk/src/ditto_risk/checks.py", "unexpected/x.conf"]
    assert ["task", "check", "--", "--include-pit"] in vc(
        pm.classify_diff(mix), mix, root=ROOT
    )
    assert ["task", "pit"] not in vc(pm.classify_diff(mix), mix, root=ROOT)


def test_managed_docs_require_skill_validation() -> None:
    for doc_path in (
        "CONTEXT.md",
        "docs/engineering/agent-harness.md",
        "docs/engineering/toolchain.md",
        "docs/engineering/testing.md",
    ):
        assert pm.path_categories(doc_path) == {"skills"}, doc_path
        assert pm.classify_diff([doc_path]) == "skills", doc_path


def test_isolated_null_keyring_in_verification_children(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_environment.py").write_text(
        "def test_ok(): pass\n", "utf-8"
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("uv", "task"):
        script = bin_dir / name
        script.write_text(
            f"#!{sys.executable}\nimport os, subprocess, sys\n"
            "assert os.environ['PYTHON_KEYRING_BACKEND'] == "
            "'keyring.backends.null.Keyring'\n"
            "subprocess.run([sys.executable, '-c', "
            "\"import keyring; assert keyring.get_password('fixture', "
            "'fixture') is None\"], check=True)\n",
            "utf-8",
        )
        script.chmod(0o755)
    with patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}):
        result = rm.run_verification(
            tmp_path, "backend-tests", ["tests/test_environment.py"]
        )
    assert result.ok, result.summary


def test_verification_telemetry_redacts_and_compacts_concurrent_records(
    tmp_path: Path,
) -> None:
    path = tmp_path / pm.TELEMETRY_REL
    entry = {"source": "runner", "event": "verify-push", "outcome": "ok"}
    pm.record_telemetry(tmp_path, {**entry, "payload": "sensitive argument"})
    raw = path.read_text("utf-8")
    assert "sensitive argument" not in raw
    assert json.loads(raw).items() >= entry.items()

    for i in range(15):
        pm.record_telemetry(
            tmp_path, {**entry, "duration_ms": i}, max_lines=10, max_bytes=260
        )
    assert 0 < path.stat().st_size <= 260
    assert json.loads(path.read_text("utf-8").splitlines()[-1])["duration_ms"] == 14

    def emit(idx: int) -> None:
        pm.record_telemetry(
            tmp_path, {**entry, "duration_ms": idx}, max_lines=12, max_bytes=1024
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(emit, range(24)))
    lines = path.read_text("utf-8").splitlines()
    assert 0 < len(lines) <= 12
    assert path.stat().st_size <= 1024
    assert all(json.loads(line).items() >= entry.items() for line in lines)
