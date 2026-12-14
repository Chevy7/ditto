from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import tooling.agent_harness.validate as validate_module
from tooling.agent_harness.validate import (
    _validate_skill,
    load_skill_registry,
    parse_frontmatter,
    validate,
)

ROOT = Path(__file__).resolve().parents[3]


def write_skill(
    directory: Path, name: str, *, description: str, body_lines: int = 3
) -> None:
    skill = directory / name
    skill.mkdir(parents=True)
    frontmatter = f"---\nname: {name}\ndescription: {description}\n---\n"
    body = "\n".join(f"line {index}" for index in range(body_lines))
    (skill / "SKILL.md").write_text(frontmatter + body + "\n", encoding="utf-8")


class AgentSkillsComplianceTests(unittest.TestCase):
    def test_compliant_skill_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            write_skill(
                source, "ditto-pit-safety", description="Use for x. Triggers on y."
            )
            errors: list[str] = []
            _validate_skill("ditto-pit-safety", source, errors)
            assert errors == []

    def test_noncompliant_name_is_rejected(self) -> None:
        for name in (
            "PIT_Safety",
            "pit--safety",
            "-pit-safety",
            "pit-safety-",
            "a" * 65,
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                source = Path(directory)
                write_skill(source, name, description="Use for x. Triggers on y.")
                errors: list[str] = []
                _validate_skill(name, source, errors)
                expected = (
                    f"{name}: name must be lowercase alphanumeric words joined by "
                    "single hyphens, at most 64 characters (agentskills.io)"
                )
                assert errors == [expected]

    def test_overlong_description_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            write_skill(source, "ditto-pit-safety", description="x" * 1025)
            errors: list[str] = []
            _validate_skill("ditto-pit-safety", source, errors)
            assert errors == [
                "ditto-pit-safety: description exceeds 1024 characters (agentskills.io)"
            ]

    def test_oversized_skill_body_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            write_skill(
                source, "ditto-pit-safety", description="Use for x.", body_lines=600
            )
            errors: list[str] = []
            _validate_skill("ditto-pit-safety", source, errors)
            assert errors == [
                "ditto-pit-safety: SKILL.md reaches 500 lines (agentskills.io)"
            ]


class SkillRegistryTests(unittest.TestCase):
    def test_registry_is_the_skill_inventory_source_of_truth(self) -> None:
        registry = load_skill_registry(ROOT / ".agents" / "skills" / "registry.toml")

        discovered = {
            path.parent.name for path in (ROOT / ".agents/skills").glob("*/SKILL.md")
        }
        assert set(registry) == discovered
        assert registry["ditto-pit-safety"] == "backend"


def _copy_harness_fixture(root: Path) -> None:
    for relative in (
        "AGENTS.md",
        "pyproject.toml",
        "bunfig.toml",
        "package.json",
        "apps/web/package.json",
        ".codex/hooks.json",
        ".zcode/config.json",
    ):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    (root / ".knowledge-policy.toml").write_text(
        'schema_version = 1\nmachine_inputs = ["AGENTS.md"]\n',
        encoding="utf-8",
    )
    for relative in (
        "tooling/agent_harness",
        ".agents/skills",
    ):
        shutil.copytree(ROOT / relative, root / relative)
    for path in [
        *(ROOT / "packages").glob("*/AGENTS.md"),
        ROOT / "apps/backend/AGENTS.md",
        ROOT / "apps/web/AGENTS.md",
        ROOT / "contracts/AGENTS.md",
    ]:
        target = root / path.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


class FormatFixtureTests(unittest.TestCase):
    def test_cli_accepts_supported_skill_and_host_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _copy_harness_fixture(root)
            skill = root / ".agents/skills/ditto-pit-safety/SKILL.md"
            skill.write_text(
                skill.read_text().replace(
                    "name: ditto-pit-safety",
                    "name: ditto-pit-safety\nlicense: MIT\n"
                    "metadata:\n  revision: 1\n  tags:\n    - pit",
                )
            )
            (root / ".agents/skills/ditto-pit-safety/agents/openai.yaml").unlink()
            research = root / "docs/research/skill-history.md"
            research.parent.mkdir(parents=True)
            research.write_text("Historical discussion of super" + "powers: usage.\n")
            result = subprocess.run(
                [sys.executable, str(root / "tooling/agent_harness/validate.py")],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            # Actual instruction sources remain subject to legacy dependency checks.
            instructions = root / "AGENTS.md"
            original_instructions = instructions.read_text()
            instructions.write_text(
                original_instructions + "\nUse super" + "powers:run\n"
            )
            legacy = subprocess.run(
                [sys.executable, str(root / "tooling/agent_harness/validate.py")],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            assert legacy.returncode != 0
            assert "legacy workflow dependency in AGENTS.md" in legacy.stdout
            instructions.write_text(original_instructions)
            for relative in (
                ".codex/hooks.json",
                ".zcode/config.json",
            ):
                config_path = root / relative
                original_text = config_path.read_text()
                broken = json.loads(original_text)
                container = broken["hooks"]
                if relative == ".zcode/config.json":
                    container = container["events"]
                for entry in container["PreToolUse"]:
                    for hook in entry["hooks"]:
                        hook["command"] = hook["command"].replace('"', "'")
                config_path.write_text(json.dumps(broken))
                rejected = subprocess.run(
                    [sys.executable, str(root / "tooling/agent_harness/validate.py")],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                assert rejected.returncode != 0, (
                    "single quotes disable required shell expansion"
                )
                config_path.write_text(original_text)
                for asynchronous in (True, False):
                    configured = json.loads(original_text)
                    events = configured["hooks"]
                    if relative == ".zcode/config.json":
                        events = events["events"]
                    entry = events["PreToolUse"][0]
                    entry["matcher"] = "^(" + entry["matcher"] + ")$"
                    entry["hooks"][0]["async"] = asynchronous
                    config_path.write_text(json.dumps(configured))
                    checked = subprocess.run(
                        [
                            sys.executable,
                            str(root / "tooling/agent_harness/validate.py"),
                        ],
                        cwd=root,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    assert (checked.returncode != 0) is asynchronous, checked.stdout
                config_path.write_text(original_text)

    def test_root_workspace_manifest_is_not_ignored(self) -> None:
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", "package.json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1, result.stdout

    def test_legacy_scan_uses_tracked_and_nonignored_untracked_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / ".gitignore").write_text("build/\nnode_modules/\n")
            for relative in (
                "build/results.json",
                "apps/web/node_modules/lib.js",
                "new.py",
                "tracked.py",
            ):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("super" + "powers: forbidden")
            subprocess.run(["git", "add", "tracked.py"], cwd=root, check=True)
            with patch.object(validate_module, "ROOT", root):
                errors: list[str] = []
                validate_module._validate_legacy_content(errors)
            assert sorted(errors) == [
                "legacy workflow dependency in new.py",
                "legacy workflow dependency in tracked.py",
            ]

    def test_frontmatter_json_and_toml_fixtures(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill = root / "SKILL.md"
            skill.write_text(
                (
                    "---\n"
                    "name: fixture-skill\n"
                    "description: fixture trigger\n"
                    "---\n\n"
                    "# Fixture\n"
                ),
                encoding="utf-8",
            )
            assert parse_frontmatter(skill) == {
                "name": "fixture-skill",
                "description": "fixture trigger",
            }
            assert json.loads('{"hooks": {}}') == {"hooks": {}}
            parsed = tomllib.loads('[tasks]\ncheck = "true"\n')
            assert parsed["tasks"]["check"] == "true"

    def test_repository_harness_configs_are_valid(self) -> None:
        assert validate() == []

    def test_codex_post_tool_hook_covers_apply_patch(self) -> None:
        config = json.loads(
            (ROOT / ".codex" / "hooks.json").read_text(encoding="utf-8")
        )
        matchers = {
            entry.get("matcher", "") for entry in config["hooks"]["PostToolUse"]
        }

        assert any("apply_patch" in matcher.split("|") for matcher in matchers)

    def test_all_hosts_pre_tool_hooks_cover_structured_writes(self) -> None:
        expected = {
            "codex": {"Bash", "Edit", "Write", "apply_patch"},
            "zcode": {"Bash", "Edit", "Write"},
        }
        paths = {
            "codex": ROOT / ".codex" / "hooks.json",
            "zcode": ROOT / ".zcode" / "config.json",
        }

        for host, path in paths.items():
            with self.subTest(host=host):
                config = json.loads(path.read_text(encoding="utf-8"))
                entries = validate_module._host_event_entries(
                    config["hooks"], host, "PreToolUse"
                )
                assert isinstance(entries, list)
                covered = {
                    tool
                    for entry in entries
                    if any(
                        f"--host {host} --event pre-tool" in hook["command"]
                        for hook in entry["hooks"]
                    )
                    for tool in entry["matcher"].split("|")
                }
                assert expected[host] <= covered

    def test_zcode_hook_contract_requires_enabled_and_nested_events(self) -> None:
        command = validate_module._HOST_COMMAND_BASE["zcode"]
        config: dict[str, object] = {
            "hooks": {
                "events": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash|Edit|Write",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": command
                                    + " --host zcode --event pre-tool",
                                    "timeout": 10,
                                }
                            ],
                        }
                    ],
                    "PostToolUse": [
                        {
                            "matcher": "Edit|Write",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": command
                                    + " --host zcode --event post-tool",
                                    "timeout": 10,
                                }
                            ],
                        }
                    ],
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": command + " --host zcode --event stop",
                                    "timeout": 3,
                                }
                            ]
                        }
                    ],
                }
            }
        }

        disabled: list[str] = []
        validate_module._validate_host_hook_contract(config, "zcode", disabled)
        assert any("enabled" in error for error in disabled)

        hooks_raw = config["hooks"]
        assert isinstance(hooks_raw, dict)
        hooks: dict[str, object] = dict(hooks_raw)
        hooks["enabled"] = True
        config["hooks"] = hooks
        enabled: list[str] = []
        validate_module._validate_host_hook_contract(config, "zcode", enabled)
        assert enabled == []

    def test_zcode_hooks_require_the_project_interpreter(self) -> None:
        config_text = (ROOT / ".zcode" / "config.json").read_text(encoding="utf-8")
        errors: list[str] = []
        validate_module._validate_host_hook_contract(
            json.loads(config_text), "zcode", errors
        )
        assert errors == []

        legacy_config = json.loads(
            config_text.replace(r"\"${ZCODE_PROJECT_DIR}/.venv/bin/python\"", "python3")
        )
        validate_module._validate_host_hook_contract(legacy_config, "zcode", errors)
        assert len(errors) == 3

    def test_inert_host_hook_entries_are_rejected(self) -> None:
        config: dict[str, object] = {
            "hooks": {
                "PreToolUse": [],
                "PostToolUse": [
                    {
                        "matcher": "Edit|Write|apply_patch",
                        "hooks": [{"type": "command", "command": "", "timeout": 0}],
                    }
                ],
                "Stop": [],
            }
        }
        errors: list[str] = []

        validate_module._validate_host_hook_contract(config, "codex", errors)

        assert any("PreToolUse" in error for error in errors)
        assert any("PostToolUse" in error for error in errors)
        assert any("Stop" in error for error in errors)

    def test_descriptive_text_cannot_masquerade_as_a_hook_command(self) -> None:
        config = json.loads(
            (ROOT / ".codex" / "hooks.json").read_text(encoding="utf-8")
        )
        config["hooks"]["PostToolUse"][0]["hooks"][0]["command"] = (
            "echo tooling/agent_harness/interactive.py --host codex --event post-tool"
        )
        errors: list[str] = []

        validate_module._validate_host_hook_contract(config, "codex", errors)

        assert any("PostToolUse" in error for error in errors)

    def test_capability_instruction_inventory_uses_exact_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            packages = root / "packages"
            packages.mkdir()
            for index in range(12):
                package = packages / f"wrong-{index}"
                package.mkdir()
                (package / "AGENTS.md").write_text("fixture\n", encoding="utf-8")
            errors: list[str] = []

            validate_module._validate_capability_inventory(root, errors)

            assert any("missing capability instructions" in error for error in errors)
            assert any(
                "unexpected capability instructions" in error for error in errors
            )

    def test_capability_inventory_rejects_package_without_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            packages = root / "packages"
            for name in validate_module.EXPECTED_CAPABILITIES:
                package = packages / name
                package.mkdir(parents=True)
                (package / "AGENTS.md").write_text("fixture\n", encoding="utf-8")
            rogue = packages / "rogue"
            rogue.mkdir()
            (rogue / "pyproject.toml").write_text(
                '[project]\nname = "rogue"\n', encoding="utf-8"
            )
            errors: list[str] = []

            validate_module._validate_capability_inventory(root, errors)

            assert any("rogue" in error for error in errors)

    def test_bun_only_policy_finds_nonignored_manager_files_anywhere(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "apps" / "web").mkdir(parents=True)
            (root / "apps" / "web" / "pnpm-workspace.yaml").write_text(
                "packages: []\n", encoding="utf-8"
            )
            errors: list[str] = []

            validate_module._validate_bun_only(root, errors)

            assert errors == [
                "forbidden package-manager file: apps/web/pnpm-workspace.yaml"
            ]

    def test_bun_only_policy_rejects_nested_or_legacy_bun_locks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "apps" / "web").mkdir(parents=True)
            (root / "apps" / "web" / "bun.lock").write_text(
                "fixture\n", encoding="utf-8"
            )
            (root / "bun.lockb").write_text("fixture\n", encoding="utf-8")
            errors: list[str] = []

            validate_module._validate_bun_only(root, errors)

            assert errors == [
                "forbidden package-manager file: apps/web/bun.lock",
                "forbidden package-manager file: bun.lockb",
            ]

    def test_bun_only_git_scan_excludes_ignored_untracked_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            (root / ".gitignore").write_text("ignored/\n", encoding="utf-8")
            (root / "ignored").mkdir()
            (root / "ignored" / "pnpm-lock.yaml").write_text(
                "ignored\n", encoding="utf-8"
            )
            errors: list[str] = []

            validate_module._validate_bun_only(root, errors)

            assert errors == []

    def test_bun_only_git_scan_keeps_unstaged_deletions_in_index_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            forbidden = root / "package-lock.json"
            forbidden.write_text("{}\n", encoding="utf-8")
            subprocess.run(["git", "add", "package-lock.json"], cwd=root, check=True)
            forbidden.unlink()
            errors: list[str] = []

            validate_module._validate_bun_only(root, errors)

            assert errors == ["forbidden package-manager file: package-lock.json"]
            subprocess.run(["git", "add", "-u"], cwd=root, check=True)
            errors.clear()
            validate_module._validate_bun_only(root, errors)
            assert errors == []


class Python39InteractiveHookCompatibilityTests(unittest.TestCase):
    """Guard Codex interactive hook modules against Python 3.10+ regressions."""

    _PY39_MODULES = (
        "tooling/agent_harness/interactive.py",
        "tooling/agent_harness/policy.py",
        "tooling/agent_harness/lease.py",
        "tooling/agent_harness/repository_policy.py",
    )

    @staticmethod
    def _has_bitor_union(node: ast.AST) -> bool:
        return any(
            isinstance(child, ast.BinOp) and isinstance(child.op, ast.BitOr)
            for child in ast.walk(node)
        )

    @classmethod
    def _assert_py39_call(cls, rel: str, node: ast.Call) -> None:
        func_name = (
            node.func.id
            if isinstance(node.func, ast.Name)
            else node.func.attr
            if isinstance(node.func, ast.Attribute)
            else None
        )
        if func_name in {"isinstance", "issubclass"} and len(node.args) >= 2:
            assert not cls._has_bitor_union(node.args[1]), (
                f"{rel}:{node.lineno} uses Py3.10+ X | Y in {func_name}"
            )
        if func_name == "zip":
            assert not any(kw.arg == "strict" for kw in node.keywords), (
                f"{rel}:{node.lineno} uses Py3.10+ zip(strict=...)"
            )
        if func_name == "dataclass":
            bad_kw = [
                kw.arg
                for kw in node.keywords
                if kw.arg in {"slots", "kw_only", "match_args"}
            ]
            assert not bad_kw, f"{rel}:{node.lineno} uses Py3.10+ dataclass({bad_kw})"

    @staticmethod
    def _assert_py39_import(
        rel: str,
        node: ast.Import | ast.ImportFrom,
        guarded_imports: set[int],
    ) -> None:
        if id(node) in guarded_imports:
            return
        if isinstance(node, ast.Import):
            bad = [a.name for a in node.names if a.name == "tomllib"]
            assert not bad, f"{rel}:{node.lineno} unconditionally imports {bad}"
            return
        if node.module == "tomllib":
            raise AssertionError(f"{rel}:{node.lineno} unconditionally imports tomllib")
        if node.module == "datetime" and any(a.name == "UTC" for a in node.names):
            raise AssertionError(
                f"{rel}:{node.lineno} unconditionally imports datetime.UTC"
            )

    @staticmethod
    def _catches_import_error(node: ast.Try) -> bool:
        for handler in node.handlers:
            if handler.type is None:
                return True
            names = {
                child.id
                for child in ast.walk(handler.type)
                if isinstance(child, ast.Name)
            }
            if names & {"ImportError", "ModuleNotFoundError", "Exception"}:
                return True
        return False

    def test_interactive_hook_modules_parse_and_avoid_py310_runtime_constructs(
        self,
    ) -> None:
        for rel in self._PY39_MODULES:
            source = (ROOT / rel).read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel, feature_version=(3, 9))
            has_future_annotations = any(
                isinstance(node, ast.ImportFrom)
                and node.module == "__future__"
                and any(alias.name == "annotations" for alias in node.names)
                for node in tree.body
            )
            assert has_future_annotations, f"{rel} missing future annotations import"

            guarded_imports = {
                id(stmt)
                for node in ast.walk(tree)
                if isinstance(node, ast.Try) and self._catches_import_error(node)
                for stmt in node.body
                if isinstance(stmt, (ast.Import, ast.ImportFrom))
            }

            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    self._assert_py39_call(rel, node)
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    self._assert_py39_import(rel, node, guarded_imports)
                elif (
                    isinstance(node, ast.Attribute)
                    and node.attr == "UTC"
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "datetime"
                ):
                    raise AssertionError(f"{rel}:{node.lineno} accesses datetime.UTC")

    def test_system_python3_can_import_interactive_hook_when_present(self) -> None:
        system_python = Path("/usr/bin/python3")
        if not system_python.is_file():
            self.skipTest("/usr/bin/python3 is not present on this host")
        completed = subprocess.run(
            [
                str(system_python),
                "-E",
                "-B",
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "import tooling.agent_harness.interactive, "
                "tooling.agent_harness.policy, "
                "tooling.agent_harness.lease, "
                "tooling.agent_harness.repository_policy",
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr


if __name__ == "__main__":
    unittest.main()
