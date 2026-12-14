"""The affected ladder: module-level selection, planning and execution."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tooling.agent_harness import runner as runner_module
from tooling.agent_harness.module_graph import (
    ModuleGraph,
    load_module_graph,
    module_names,
    select_affected_tests,
)
from tooling.agent_harness.replay import replay
from tooling.agent_harness.runner import (
    AffectedPlan,
    AffectedStep,
    affected_plan,
    run_affected,
)

_APP = "packages/app/src/ditto_app"
_SERVICE = f"{_APP}/service.py"
_PROCESS = "packages/application/src/ditto_application/commands/strategy.py"
_TREE = {
    "packages/app/pyproject.toml": (
        '[project]\nname = "ditto-app"\nversion = "0.1.0"\ndependencies = []\n'
    ),
    f"{_APP}/__init__.py": "",
    f"{_SERVICE}": "VALUE = 1\n",
    f"{_APP}/other.py": "from .service import VALUE as ALIAS\n",
    f"{_APP}/wiring.py": (
        "import ditto_app.other\nfrom ditto_app.service import VALUE\n"
    ),
    "packages/app/tests/__init__.py": "",
    "packages/app/tests/conftest.py": "",
    "packages/app/tests/test_direct.py": "import ditto_app.service\n",
    "packages/app/tests/test_indirect.py": "from ditto_app.wiring import VALUE\n",
    "packages/app/tests/test_isolated.py": "def test_nothing():\n    assert True\n",
    "packages/app/tests/test_other.py": "import ditto_app.other\n",
    "packages/app/tests/test_mention.py": (
        'SCRIPT = "packages/app/src/ditto_app/other.py"\n'
    ),
    "packages/app/tests/test_code.py": (
        "import subprocess, sys\n"
        'subprocess.run([sys.executable, "-c", '
        '"import sys; import ditto_app.wiring"])\n'
    ),
    "packages/app/tests/test_named_code.py": (
        'import subprocess, sys\nCODE = "import ditto_app.other"\n\n\n'
        'def test_x():\n    subprocess.run([sys.executable, "-c", CODE])\n'
    ),
    "packages/app/tests/test_scan.py": (
        "SCRIPT = 'run.py'\n\n\ndef test_x():\n    importlib.import_module(NAME)\n"
    ),
    "packages/app/tests/test_spawn.py": (
        "import subprocess, sys\n\n\n"
        'def test_x(module):\n    subprocess.run([sys.executable, "-m", module])\n'
    ),
    "packages/app/tests/helper.py": "from ditto_app.service import VALUE\n",
    "packages/app/tests/unit/test_via_helper.py": (
        "from packages.app.tests.helper import VALUE\n"
    ),
    "packages/app/tests/test_by_path.py": (
        "import importlib.util\nfrom pathlib import Path\n"
        "_spec = importlib.util.spec_from_file_location(\n"
        "    'helper', Path(__file__).with_name('helper.py')\n)\n"
    ),
    "packages/app/tests/test_tool_by_path.py": (
        "import importlib.util\n"
        "_spec = importlib.util.spec_from_file_location('t', _SCRIPT)\n"
    ),
    "packages/app/tests/test_dynamic.py": (
        "import importlib\nNAME = 'ditto_app'\n"
        "def test_x():\n    importlib.import_module(NAME)\n"
    ),
    "apps/backend/pyproject.toml": (
        '[project]\nname = "ditto-apps"\nversion = "0.1.0"\n'
        'dependencies = ["ditto-app"]\n'
    ),
    "apps/backend/src/ditto_apps/__init__.py": "",
    "apps/backend/src/ditto_apps/api/__init__.py": "",
    "apps/backend/src/ditto_apps/api/route.py": "from ditto_app import service\n",
    "apps/backend/tests/test_route.py": "import ditto_apps.api.route\n",
    "tests/system/fixtures/app.py": "import ditto_apps.api.route\n",
    "tooling/x/__init__.py": "",
    "tooling/x/base.py": "READY = True\n",
    "tooling/x/tool.py": (
        "from tooling.x import base\n\n\ndef load(name):\n    return __import__(name)\n"
    ),
    "tooling/x/tests/test_tool.py": "from tooling.x import tool\n",
}
# Tests whose target no literal names run with every change outside the tests.
_OPAQUE = {
    "packages/app/tests/test_dynamic.py",
    "packages/app/tests/test_scan.py",
    "packages/app/tests/test_tool_by_path.py",
    "packages/app/tests/test_spawn.py",
}
_PIT = "packages/app/tests/test_pit.py"
_PIT_SOURCE = (
    "import pytest\n\nimport ditto_app.service\n\n\n"
    "@pytest.mark.pit\ndef test_case() -> None:\n    assert True\n"
)
_REACHED_BY_SERVICE = {
    "packages/app/tests/test_direct.py",
    "packages/app/tests/test_indirect.py",
    "packages/app/tests/test_other.py",
    "packages/app/tests/unit/test_via_helper.py",
    "packages/app/tests/test_by_path.py",
    "apps/backend/tests/test_route.py",
    # An unreadable dynamic target or started code keeps a test always selected.
    "packages/app/tests/test_dynamic.py",
    "packages/app/tests/test_scan.py",
    "packages/app/tests/test_spawn.py",
    # A module or file a test only names, or imports in started code, is read.
    "packages/app/tests/test_mention.py",
    "packages/app/tests/test_code.py",
    "packages/app/tests/test_named_code.py",
    # A target outside the tested trees is a repository-wide tool.
    "packages/app/tests/test_tool_by_path.py",
}


def _workspace(tmp_path: Path, tree: dict[str, str] | None = None) -> Path:
    for relative, source in (_TREE if tree is None else tree).items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return tmp_path


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def _commit(root: Path) -> str:
    _git(root, "init", "--quiet")
    _git(root, "add", ".")
    _git(
        root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=t@e.invalid",
        "commit",
        "--quiet",
        "-m",
        "fixture",
    )
    return _git(root, "rev-parse", "HEAD")


def _labels(plan: AffectedPlan) -> list[str]:
    return [step.label for step in plan.steps]


def _step(label: str, script: str, lane: str = "") -> AffectedStep:
    return AffectedStep(label, [sys.executable, "-c", script], lane=lane)


_JUNIT = (
    "import sys; open(sys.argv[-1], 'w').write("
    '\'<testsuites><testsuite><testcase classname="a.test_x" '
    'name="test_y" time="0.01"/></testsuite></testsuites>\')'
)


def test_module_names_follow_the_test_path() -> None:
    assert module_names(_SERVICE) == ("ditto_app.service",)
    assert module_names(f"{_APP}/__init__.py") == ("ditto_app",)
    assert module_names("apps/backend/src/ditto_apps/api/__init__.py") == (
        "ditto_apps.api",
    )
    assert module_names("packages/app/tests/unit/test_x.py") == (
        "packages.app.tests.unit.test_x",
    )


def test_a_change_reaches_every_importer_however_indirect(tmp_path: Path) -> None:
    graph = load_module_graph(_workspace(tmp_path))

    selection = select_affected_tests(graph, [_SERVICE])

    assert set(selection.selected) == _REACHED_BY_SERVICE
    # Non-test importers are reached too, so a type scope can cover them.
    assert "tests/system/fixtures/app.py" in selection.affected
    assert selection.opaque is False
    assert selection.changed_modules == 1


def test_a_named_or_started_dependency_counts(tmp_path: Path) -> None:
    graph = load_module_graph(_workspace(tmp_path))

    selection = select_affected_tests(graph, [f"{_APP}/other.py"])

    assert set(selection.selected) == {
        "packages/app/tests/test_other.py",
        "packages/app/tests/test_indirect.py",
        "packages/app/tests/test_mention.py",
        "packages/app/tests/test_code.py",
        "packages/app/tests/test_named_code.py",
        *_OPAQUE,
    }
    assert graph.always_selected == frozenset(_OPAQUE)
    # A test-only change reaches nothing an opaque test reads or starts.
    alone = select_affected_tests(graph, ["packages/app/tests/test_isolated.py"])
    assert alone.selected == ("packages/app/tests/test_isolated.py",)


def test_a_package_init_reaches_the_importers_of_its_submodules(
    tmp_path: Path,
) -> None:
    graph = load_module_graph(_workspace(tmp_path))

    selection = select_affected_tests(graph, [f"{_APP}/__init__.py"])

    # Importing ditto_app.other runs ditto_app/__init__.py first.
    assert "packages/app/tests/test_other.py" in selection.selected
    assert "packages/app/tests/test_isolated.py" not in selection.selected


def test_a_test_depends_on_what_its_conftests_import(tmp_path: Path) -> None:
    root = _workspace(
        tmp_path,
        {**_TREE, "packages/app/tests/unit/conftest.py": "import ditto_app.other\n"},
    )

    graph = load_module_graph(root)
    selection = select_affected_tests(graph, [f"{_APP}/other.py"])

    # Nothing under unit/ imports other.py; the conftest that builds its
    # fixtures does.
    assert "packages/app/tests/unit/test_via_helper.py" in selection.selected


def test_a_conftest_change_selects_its_whole_tree(tmp_path: Path) -> None:
    graph = load_module_graph(_workspace(tmp_path))

    selection = select_affected_tests(graph, ["packages/app/tests/conftest.py"])

    # Every test under it runs, whether through the tree rule or the edge.
    under = {path for path in graph.test_files if path.startswith("packages/app/")}
    assert {
        path for path in selection.selected if path.startswith("packages/app/")
    } == under


def test_an_opaque_file_on_the_path_forces_a_wider_gate(tmp_path: Path) -> None:
    graph = load_module_graph(_workspace(tmp_path))

    # base.py reaches tool.py, a bare __import__ the AST cannot follow.
    assert select_affected_tests(graph, ["tooling/x/base.py"]).opaque is True
    # Changing an opaque non-test file directly flags opaque even without importers.
    assert select_affected_tests(graph, ["tooling/x/tool.py"]).opaque is True
    opaque_leaf_root = _workspace(
        tmp_path / "leaf",
        {
            **_TREE,
            f"{_APP}/opaque_leaf.py": (
                "def load(name):\n    return __import__(name)\n"
            ),
        },
    )
    leaf_graph = load_module_graph(opaque_leaf_root)
    assert select_affected_tests(leaf_graph, [f"{_APP}/opaque_leaf.py"]).opaque is True
    assert (
        affected_plan("backend", [f"{_APP}/opaque_leaf.py"], root=opaque_leaf_root)
        is None
    )


def test_a_deleted_module_still_selects_its_importers(tmp_path: Path) -> None:
    root = _workspace(
        tmp_path,
        {
            **_TREE,
            f"{_APP}/legacy.py": "OLD = 1\n",
            "packages/app/tests/test_legacy.py": "from ditto_app.legacy import OLD\n",
            "packages/app/tests/test_legacy_dynamic.py": (
                "import importlib\n"
                'def test_x():\n    importlib.import_module("ditto_app.legacy")\n'
            ),
            "packages/app/tests/test_legacy_path.py": (
                "import importlib.util\n"
                "spec = importlib.util.spec_from_file_location(\n"
                '    "legacy", "packages/app/src/ditto_app/legacy.py"\n)\n'
            ),
        },
    )
    (root / f"{_APP}/legacy.py").unlink()
    graph = load_module_graph(root)

    selection = select_affected_tests(graph, [f"{_APP}/legacy.py"])

    # Every kind of reference to the deleted module still has to run.
    assert {
        "packages/app/tests/test_legacy.py",
        "packages/app/tests/test_legacy_dynamic.py",
        "packages/app/tests/test_legacy_path.py",
    } <= set(selection.selected)
    assert selection.changed == ()


def test_embedded_imports_dynamic_targets_and_syspath_helpers(tmp_path: Path) -> None:
    root = _workspace(
        tmp_path,
        {
            **_TREE,
            "conftest.py": "pytest_plugins = ['tooling.x.base']\n",
            "packages/app/tests/test_embedded_from.py": (
                "import subprocess, sys\n"
                'CODE = "from ditto_app.service import (\\n    VALUE,\\n)\\n'
                'import sys, ditto_app.other\\n"\n'
                'def test_x():\n    subprocess.run([sys.executable, "-c", CODE])\n'
            ),
            "packages/app/tests/test_single_dynamic.py": (
                "import importlib\n"
                'def test_x():\n    importlib.import_module("ditto_app")\n'
            ),
            f"{_APP}/rel_dyn.py": (
                "import importlib\n"
                'mod = importlib.import_module(".service", __package__)\n'
            ),
            "packages/app/tests/test_rel_dyn.py": "import ditto_app.rel_dyn\n",
            "packages/app/tests/test_suffix_opaque.py": (
                "import importlib\n"
                'def test_x(p):\n    mod = p.name.removesuffix(".py")\n'
                "    importlib.import_module(mod)\n"
            ),
            "packages/app/tests/test_fstring_c.py": (
                "import subprocess, sys\n"
                "def test_x(mod):\n"
                '    subprocess.run([sys.executable, "-c", f"import {mod}"])\n'
            ),
            "packages/app/tests/test_fstring_m.py": (
                "import subprocess, sys\n"
                "def test_x(sub):\n"
                '    subprocess.run([sys.executable, "-m", f"ditto_app.{sub}"])\n'
            ),
            "packages/app/tests/test_script_arg.py": (
                "import subprocess, sys\n"
                "def test_x(script_path):\n"
                "    subprocess.run([sys.executable, str(script_path)])\n"
            ),
            "packages/app/tests/unit/_local_helper.py": "X = 1\n",
            "packages/app/tests/unit/test_uses_local.py": (
                "from _local_helper import X\n"
            ),
        },
    )
    graph = load_module_graph(root)

    # Embedded from-import and comma-separated import are read cleanly.
    svc = select_affected_tests(graph, [_SERVICE])
    assert "packages/app/tests/test_embedded_from.py" in svc.selected
    assert graph.facts["packages/app/tests/test_embedded_from.py"].opaque is False
    assert "packages/app/tests/test_rel_dyn.py" in svc.selected
    assert graph.facts[f"{_APP}/rel_dyn.py"].opaque is False
    other = select_affected_tests(graph, [f"{_APP}/other.py"])
    assert "packages/app/tests/test_embedded_from.py" in other.selected

    # Single-segment literal import_module links the package without marking opaque.
    pkg = select_affected_tests(graph, [f"{_APP}/__init__.py"])
    assert "packages/app/tests/test_single_dynamic.py" in pkg.selected
    assert graph.facts["packages/app/tests/test_single_dynamic.py"].opaque is False

    # Unreadable dynamic targets and spawned commands fail closed as opaque.
    for path in (
        "packages/app/tests/test_suffix_opaque.py",
        "packages/app/tests/test_fstring_c.py",
        "packages/app/tests/test_fstring_m.py",
        "packages/app/tests/test_script_arg.py",
    ):
        assert graph.facts[path].opaque is True, path
        assert path in graph.always_selected, path

    # Local helper imported via conftest sys.path resolves before and after deletion.
    local = select_affected_tests(graph, ["packages/app/tests/unit/_local_helper.py"])
    assert "packages/app/tests/unit/test_uses_local.py" in local.selected
    (root / "packages/app/tests/unit/_local_helper.py").unlink()
    after_delete = select_affected_tests(
        load_module_graph(root, cache=tmp_path / "c2.json"),
        ["packages/app/tests/unit/_local_helper.py"],
    )
    assert "packages/app/tests/unit/test_uses_local.py" in after_delete.selected

    # Root conftest links every test to its plugins.
    assert (
        "packages/app/tests/test_isolated.py"
        in select_affected_tests(graph, ["tooling/x/base.py"]).selected
    )


def test_unparseable_files_fail_closed(tmp_path: Path) -> None:
    root = _workspace(
        tmp_path,
        {
            **_TREE,
            f"{_APP}/broken.py": "def broken(:\n",
            "packages/app/tests/test_broken.py": "def bad(:\n",
        },
    )
    graph = load_module_graph(root)

    assert graph.incomplete is True
    selection = select_affected_tests(graph, [_SERVICE])
    assert selection.opaque is True
    assert affected_plan("backend", [_SERVICE], root=root) is None
    # A broken changed test file stays in changed and affected rather than vanishing.
    broken_test = select_affected_tests(graph, ["packages/app/tests/test_broken.py"])
    assert broken_test.changed == ("packages/app/tests/test_broken.py",)
    assert "packages/app/tests/test_broken.py" in broken_test.affected
    assert broken_test.opaque is True


def test_a_corrupt_cache_record_is_parsed_again(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    load_module_graph(root)
    cache = root / ".cache/ditto-agent-harness/module-graph.json"
    payload = json.loads(cache.read_text(encoding="utf-8"))
    payload["files"][_SERVICE] = ["broken"]
    cache.write_text(json.dumps(payload), encoding="utf-8")

    graph = load_module_graph(root)

    assert graph.facts[_SERVICE].names == ("ditto_app.service",)


def test_the_cache_follows_file_content(tmp_path: Path) -> None:
    root = _workspace(tmp_path)

    first = load_module_graph(root)
    assert load_module_graph(root) == first
    (root / _SERVICE).write_text("import ditto_app.other\n", encoding="utf-8")

    second = load_module_graph(root)
    # A plain import also executes the ancestor package.
    assert second.facts[_SERVICE].imports == frozenset({"ditto_app", "ditto_app.other"})
    assert first.facts[_SERVICE].imports == frozenset()


def test_the_pit_marker_is_read_from_the_file(tmp_path: Path) -> None:
    graph = load_module_graph(_workspace(tmp_path, {**_TREE, _PIT: _PIT_SOURCE}))

    assert graph.facts[_PIT].pit is True
    assert graph.facts["packages/app/tests/test_direct.py"].pit is False


def test_plan_runs_what_the_change_reaches(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    base = _commit(root)

    plan = affected_plan("backend", [_SERVICE], root=root, base=base)

    assert plan is not None
    assert plan.selected == tuple(sorted(_REACHED_BY_SERVICE))
    assert _labels(plan) == [
        "lint",
        "format",
        "architecture smells",
        "package hygiene",
        "types (source)",
        "types (tests)",
        "fast tests",
    ]
    assert any("tach-check skipped" in note for note in plan.notes)
    assert any("no selected test file is marked pit" in note for note in plan.notes)
    # Types cover the change and every file that imports it via Astral ty.
    types = next(step for step in plan.steps if step.label == "types (source)")
    assert types.command[:6] == [
        "uv",
        "run",
        "--no-sync",
        "ty",
        "check",
        "--error-on-warning",
    ]
    assert _SERVICE in types.command
    assert f"{_APP}/wiring.py" in types.command
    fast = next(step for step in plan.steps if step.label == "fast tests")
    assert fast.lane == "fast"


def test_plan_adds_import_contracts_pit_and_trees_when_owed(tmp_path: Path) -> None:
    root = _workspace(tmp_path, {**_TREE, _PIT: _PIT_SOURCE})
    _commit(root)
    (root / f"{_APP}/schema.sql").write_text(
        "create table t (x int);\n", encoding="utf-8"
    )

    plan = affected_plan(
        "high-risk", [_SERVICE, f"{_APP}/schema.sql"], root=root, base="HEAD"
    )

    assert plan is not None
    # service.py is unchanged against HEAD: no import contract run is owed.
    assert "import contracts" not in _labels(plan)
    pit = next(step for step in plan.steps if step.label == "PIT tests")
    assert pit.lane == "pit"
    assert "-n0" in pit.command
    # A non-code production input widens to its own and downstream consumer test trees.
    assert "packages/app/tests" in plan.selected
    assert "apps/backend/tests" in plan.selected
    assert any(
        "widened to" in note and "packages/app/tests" in note for note in plan.notes
    )


_TOOLING_OPAQUE = "tooling/x/tests/test_spawned.py"
_TOOLING_PIT = "tooling/x/tests/test_pit_spawned.py"
_TOOLING_PIT_SOURCE = (
    "import importlib\nimport pytest\n\n\n"
    "@pytest.mark.pit\n@pytest.mark.serial\n"
    "def test_x() -> None:\n    importlib.import_module(NAME)\n"
)


def test_tooling_tests_run_serial_and_uncapped_outside_the_fast_lane(
    tmp_path: Path,
) -> None:
    root = _workspace(
        tmp_path,
        {
            **_TREE,
            _PIT: _PIT_SOURCE,
            # A started module the graph cannot read keeps the test always selected.
            _TOOLING_OPAQUE: _TREE["packages/app/tests/test_spawn.py"],
            _TOOLING_PIT: _TOOLING_PIT_SOURCE,
        },
    )
    _commit(root)

    plan = affected_plan("backend", [_SERVICE], root=root, base="HEAD")

    assert plan is not None
    assert _TOOLING_OPAQUE in plan.selected
    tooling = next(step for step in plan.steps if step.label == "tooling tests")
    assert tooling.lane == "tooling"
    assert _TOOLING_OPAQUE in tooling.command
    assert "-n0" in tooling.command
    assert "--timeout=10" not in tooling.command
    # Same cases the fast and PIT lanes would select; only the cap and the
    # parallelism differ, so a PIT case outside the fast lane still runs once.
    expression = runner_module.FAST_LANE_EXPR
    assert tooling.command[-5:-3] == ["-m", f"({expression}) or pit"]
    assert [step.label for step in plan.steps if _TOOLING_PIT in step.command] == [
        "tooling tests"
    ]
    for label in ("fast tests", "PIT tests"):
        assert (
            _TOOLING_OPAQUE
            not in next(step for step in plan.steps if step.label == label).command
        )


def test_a_change_only_tooling_tests_reach_owes_no_fast_lane(tmp_path: Path) -> None:
    lonely = f"{_APP}/lonely.py"
    root = _workspace(
        tmp_path,
        {
            **{path: source for path, source in _TREE.items() if path not in _OPAQUE},
            lonely: "LONELY = 1\n",
            _TOOLING_OPAQUE: _TREE["packages/app/tests/test_spawn.py"],
        },
    )
    base = _commit(root)

    plan = affected_plan("backend", [lonely], root=root, base=base)

    assert plan is not None
    assert plan.selected == (_TOOLING_OPAQUE,)
    assert "tooling tests" in _labels(plan)
    assert not {"fast tests", "PIT tests"} & set(_labels(plan))
    assert "only tooling tests were selected: fast lane skipped" in plan.notes


def test_a_test_only_change_types_the_changed_tests_and_their_importers(
    tmp_path: Path,
) -> None:
    root = _workspace(tmp_path)
    _commit(root)

    alone = affected_plan(
        "backend-tests", ["packages/app/tests/helper.py"], root=root, base="HEAD"
    )
    helper_changed = affected_plan(
        "backend-tests", ["packages/app/tests/test_other.py"], root=root, base="HEAD"
    )
    conftest_changed = affected_plan(
        "backend-tests", ["packages/app/tests/conftest.py"], root=root, base="HEAD"
    )
    fixture_changed = affected_plan(
        "unknown", ["tests/system/fixtures/app.py"], root=root, base="HEAD"
    )

    assert alone is not None
    assert [step.label for step in alone.steps] == [
        "lint",
        "format",
        "types (tests)",
        "fast tests",
    ]
    assert "packages/app/tests/unit/test_via_helper.py" in alone.selected
    alone_types = next(step for step in alone.steps if step.label == "types (tests)")
    assert "ty.tests.toml" in alone_types.command
    assert "packages/app/tests/helper.py" in alone_types.command
    assert "packages/app/tests/unit/test_via_helper.py" in alone_types.command
    assert helper_changed is not None
    types = next(step for step in helper_changed.steps if step.label == "types (tests)")
    assert "packages/app/tests/test_other.py" in types.command
    assert conftest_changed is not None
    conftest_types = next(
        step for step in conftest_changed.steps if step.label == "types (tests)"
    )
    assert "packages/app/tests/conftest.py" in conftest_types.command
    assert fixture_changed is not None
    fixture_types = next(
        step for step in fixture_changed.steps if step.label == "types (tests)"
    )
    assert "tests/system/fixtures/app.py" in fixture_types.command


def test_plan_adds_import_contracts_when_an_import_statement_changed(
    tmp_path: Path,
) -> None:
    root = _workspace(tmp_path)
    _commit(root)
    (root / _SERVICE).write_text(
        "VALUE = 1\nimport ditto_app.other\n", encoding="utf-8"
    )

    plan = affected_plan("backend", [_SERVICE], root=root, base="HEAD")

    assert plan is not None
    assert "import contracts" in _labels(plan)


def test_plan_adds_import_contracts_when_tach_ignore_comment_changed(
    tmp_path: Path,
) -> None:
    root = _workspace(tmp_path)
    _commit(root)
    existing = (root / _SERVICE).read_text(encoding="utf-8")
    (root / _SERVICE).write_text(f"# tach-ignore\n{existing}", encoding="utf-8")

    plan = affected_plan("backend", [_SERVICE], root=root, base="HEAD")

    assert plan is not None
    assert "import contracts" in _labels(plan)


def test_plan_adds_import_contracts_when_imports_shift_under_tach_ignore(
    tmp_path: Path,
) -> None:
    root = _workspace(tmp_path)
    (root / _SERVICE).write_text(
        "# tach-ignore(legacy)\nimport os\nimport sys\nVALUE = 1\n",
        encoding="utf-8",
    )
    _commit(root)

    # 1. Reordering imports under an unchanged tach-ignore directive
    (root / _SERVICE).write_text(
        "# tach-ignore(legacy)\nimport sys\nimport os\nVALUE = 1\n",
        encoding="utf-8",
    )
    reordered = affected_plan("backend", [_SERVICE], root=root, base="HEAD")
    assert reordered is not None
    assert "import contracts" in _labels(reordered)

    # 2. Detaching tach-ignore with a blank line
    (root / _SERVICE).write_text(
        "# tach-ignore(legacy)\n\nimport os\nimport sys\nVALUE = 1\n",
        encoding="utf-8",
    )
    detached = affected_plan("backend", [_SERVICE], root=root, base="HEAD")
    assert detached is not None
    assert "import contracts" in _labels(detached)


def test_plan_keeps_the_full_gate_for_what_it_cannot_scope(tmp_path: Path) -> None:
    root = _workspace(
        tmp_path,
        {
            **_TREE,
            f"{_APP}/opaque_user.py": (
                "from .service import VALUE\n\n\n"
                "def load(name):\n    return __import__(name)\n"
            ),
        },
    )
    (root / "pyproject.toml").write_text("", encoding="utf-8")

    for path in (
        "pyproject.toml",
        "packages/app/pyproject.toml",
        "config/settings.yaml",
        "scripts/run.py",
        "somewhere/else/x.py",
        "tooling/quality/pytest_layering.py",
        "tooling/quality/test_selection.py",
        "tooling/dev/toolchain.py",
    ):
        level = "root" if path == "pyproject.toml" else "unknown"
        assert affected_plan(level, [path], root=root) is None, path
    # An opaque non-test file on the path from a change widens to the full gate.
    assert affected_plan("backend", [_SERVICE], root=root) is None
    # Harness material keeps the whole ladder, alone or mixed with backend code.
    harness = ["tooling/agent_harness/interactive.py"]
    assert affected_plan("harness", harness, root=root) is None
    assert affected_plan("root", [*harness, _SERVICE], root=root) is None


def test_docs_paths_do_not_trigger_code_or_web_checks(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    _commit(root)

    assert affected_plan("docs", ["packages/data/AGENTS.md"], root=root) is None
    assert affected_plan("docs", ["apps/web/README.md"], root=root) is None
    mixed = affected_plan(
        "backend",
        [_SERVICE, "packages/data/AGENTS.md", "apps/web/README.md"],
        root=root,
        base="HEAD",
    )
    assert mixed is not None
    assert "packages/data/tests" not in mixed.selected
    assert "web checks" not in _labels(mixed)


def test_plan_types_the_whole_repository_when_the_scope_is_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _workspace(tmp_path)
    _commit(root)
    monkeypatch.setattr(runner_module, "_SCOPED_TYPE_LIMIT", 1)

    plan = affected_plan("backend", [_SERVICE], root=root, base="HEAD")

    assert plan is not None
    assert "types (whole repository)" in _labels(plan)
    assert "types (tests)" not in _labels(plan)


def test_plan_scopes_web_checks_and_keeps_the_system_journey(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _workspace(tmp_path)
    route_tree = root / "apps/web/src/routeTree.gen.ts"
    route_tree.parent.mkdir(parents=True, exist_ok=True)
    route_tree.write_text("export const routeTree = {};\n", encoding="utf-8")
    monkeypatch.setattr(
        runner_module, "_related_web_tests", lambda root, files: ["src/app.test.tsx"]
    )

    scoped = affected_plan(
        "cross-stack",
        ["tests/system/fixtures/app.py", "apps/web/src/app.tsx"],
        root=root,
    )
    inside = affected_plan("web", ["apps/web/src/app.tsx"], root=root)
    route_edit = affected_plan("web", ["apps/web/src/routes/index.tsx"], root=root)
    # A file outside the Web dependency graph keeps the whole check-web.
    monkeypatch.setattr(runner_module, "_related_web_tests", lambda root, files: None)
    unknown = affected_plan("web", ["apps/web/src/styles/unknown.css"], root=root)
    outside = affected_plan("web", ["apps/web/vite.config.ts"], root=root)

    assert scoped is not None
    assert "system end-to-end" in _labels(scoped)
    assert inside is not None
    assert "web-routes-generate" not in _labels(inside)
    assert all("routes:generate" not in " ".join(s.command) for s in inside.steps)
    web_types = next(step for step in inside.steps if step.label == "web types")
    assert "tsc" in " ".join(web_types.command)
    assert "routes:generate" not in " ".join(web_types.command)
    step = next(step for step in inside.steps if step.label == "web tests (related)")
    assert step.command[-1] == "src/app.test.tsx"
    assert step.lane == "web-test"
    assert route_edit is not None
    assert "web tests" in _labels(route_edit)
    assert all("check-web" not in " ".join(s.command) for s in route_edit.steps)
    assert all("routes:generate" not in " ".join(s.command) for s in route_edit.steps)
    assert unknown is not None
    assert "web tests" in _labels(unknown)
    assert all("check-web" not in " ".join(s.command) for s in unknown.steps)
    assert outside is not None
    assert "web tests" in _labels(outside)
    assert all("check-web" not in " ".join(s.command) for s in outside.steps)


def test_stale_route_tree_fails_closed_without_mutating_generated_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只读 check-changed/verify-push 绝不执行 routes:generate 写入 routeTree.gen.ts."""
    root = _workspace(tmp_path)
    route_tree = root / "apps/web/src/routeTree.gen.ts"
    route_tree.parent.mkdir(parents=True, exist_ok=True)
    original_content = "// original routeTree sentinel\n"
    route_tree.write_text(original_content, encoding="utf-8")
    route_file = root / "apps/web/src/routes/index.tsx"
    route_file.parent.mkdir(parents=True, exist_ok=True)
    route_file.write_text("export const Route = {};\n", encoding="utf-8")
    # Force route_file mtime strictly newer than route_tree.
    old_mtime = route_tree.stat().st_mtime - 60.0
    os.utime(route_tree, (old_mtime, old_mtime))

    monkeypatch.setattr(
        runner_module, "_related_web_tests", lambda root, files: ["src/app.test.tsx"]
    )
    plan = affected_plan("web", ["apps/web/src/app.tsx"], root=root)
    assert plan is not None
    assert all("routes:generate" not in " ".join(step.command) for step in plan.steps)
    assert any("route-tree" in step.label for step in plan.steps)
    exit_code = run_affected(root, plan, dict(os.environ))
    assert exit_code != 0
    assert route_tree.read_text(encoding="utf-8") == original_content

    # Deleting a route file updates routes/ directory mtime and must also fail closed.
    fresh_mtime = route_file.stat().st_mtime + 10.0
    os.utime(route_tree, (fresh_mtime, fresh_mtime))
    os.utime(route_file.parent, (fresh_mtime - 5.0, fresh_mtime - 5.0))
    assert runner_module._route_tree_needs_refresh(root) is False
    route_file.unlink()
    os.utime(route_file.parent, (fresh_mtime + 20.0, fresh_mtime + 20.0))
    assert runner_module._route_tree_needs_refresh(root) is True


def test_ladder_runs_steps_together_and_reports_each(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = AffectedPlan(
        level="backend",
        steps=(
            _step("fast tests", _JUNIT, lane="fast"),
            _step("types", "import sys; sys.exit(3)"),
        ),
        notes=("a note",),
        selected=("packages/app/tests/test_direct.py",),
    )

    assert run_affected(tmp_path, plan, dict(os.environ)) == 1

    output = capsys.readouterr().out
    assert "a note" in output
    assert "affected ladder finished in" in output
    assert "types 0s" in output
    assert "fast tests: passed in" in output
    assert "types: FAILED (exit 3)" in output


def test_ladder_escalates_only_when_the_fast_lane_selects_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_run = subprocess.run

    def _run(command, *args, **kwargs):
        if command == ["task", "check"]:
            return subprocess.CompletedProcess(command, 7)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(runner_module.subprocess, "run", _run)
    empty = _step("fast tests", "import sys; sys.exit(5)", lane="fast")
    empty_pit = _step("PIT tests", "import sys; sys.exit(5)", lane="pit")
    corrupt_fast = _step("fast tests", "pass", lane="fast")

    assert run_affected(tmp_path, AffectedPlan("backend", (empty,), (), ()), {}) == 7
    # Both fast and PIT selecting 0 cases still escalates on the empty fast lane.
    assert (
        run_affected(tmp_path, AffectedPlan("backend", (empty, empty_pit), (), ()), {})
        == 7
    )
    # An empty PIT lane must not mask corrupt/empty junit from a passing fast lane.
    assert (
        run_affected(
            tmp_path, AffectedPlan("backend", (corrupt_fast, empty_pit), (), ()), {}
        )
        == 7
    )
    # An empty PIT lane alone is a legitimate outcome, not a failure.
    assert (
        run_affected(tmp_path, AffectedPlan("backend", (empty_pit,), (), ()), {}) == 0
    )
    empty_tooling = _step("tooling tests", "import sys; sys.exit(5)", lane="tooling")
    ran_tooling = _step("tooling tests", "pass", lane="tooling")
    # An empty tooling lane is legitimate too, alone or beside an empty fast lane.
    assert (
        run_affected(tmp_path, AffectedPlan("backend", (empty_tooling,), (), ()), {})
        == 0
    )
    assert (
        run_affected(
            tmp_path, AffectedPlan("backend", (empty, empty_tooling), (), ()), {}
        )
        == 7
    )
    # Cases that ran in the tooling lane do not stand in for an empty fast lane.
    assert (
        run_affected(
            tmp_path, AffectedPlan("backend", (empty, ran_tooling), (), ()), {}
        )
        == 7
    )


def test_the_fast_lane_waits_for_the_checks_but_not_the_pit_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    tooling_ran = threading.Event()
    started: dict[str, float] = {}
    ended: dict[str, float] = {}
    commands: dict[str, list[str]] = {}

    def fake(command, directory, environment):
        label = command[2]
        commands[label] = list(command)
        started[label] = time.monotonic()
        if label == "pit":
            release.wait(5)
        if label == "fast":
            release.set()
        if label == "tooling":
            tooling_ran.set()
        # Four checks fill the pool once PIT holds a worker, so a tooling step
        # queued behind them could never release them.
        if label.startswith("check"):
            assert tooling_ran.wait(5)
        ended[label] = time.monotonic()
        if len(command) > 3 and command[-2] == "--junitxml":
            Path(command[-1]).write_text(
                '<testsuites><testsuite><testcase classname="a.t" name="x" '
                'time="0.01"/></testsuite></testsuites>',
                encoding="utf-8",
            )
        return 0, "", 0.0

    monkeypatch.setattr(runner_module, "_run_step", fake)
    checks = [f"check-{number}" for number in range(4)]
    plan = AffectedPlan(
        "high-risk",
        (
            _step("pit", "pit", lane="pit"),
            *(_step(label, label) for label in checks),
            _step("tooling", "tooling", lane="tooling"),
            _step("fast", "fast", lane="fast"),
            _step("web tests (related)", "web", lane="web-test"),
        ),
        (),
        (),
    )

    assert run_affected(tmp_path, plan, {}) == 0

    # The PIT lane only ends once the fast lane is under way; web tests wait for checks.
    assert max(started[label] for label in checks) <= started["fast"] < ended["pit"]
    assert max(ended[label] for label in checks) <= started["web"]
    # The uncapped tooling lane runs beside PIT, ahead of the checks, with evidence.
    assert started["tooling"] < min(ended[label] for label in checks)
    assert commands["tooling"][-2] == "--junitxml"


def test_run_affected_cleans_junit_temp_files_on_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[Path] = []
    real_mkstemp = runner_module.tempfile.mkstemp

    def track_mkstemp(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        created.append(Path(name))
        return fd, name

    def fail_step(*args, **kwargs):
        raise FileNotFoundError("missing binary")

    monkeypatch.setattr(runner_module.tempfile, "mkstemp", track_mkstemp)
    monkeypatch.setattr(runner_module, "_run_step", fail_step)
    plan = AffectedPlan("backend", (_step("fast tests", "pass", lane="fast"),), (), ())

    with pytest.raises(FileNotFoundError):
        run_affected(tmp_path, plan, {})

    assert created
    assert all(not path.exists() for path in created)


def test_ladder_names_selected_paths_that_ran_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = AffectedPlan(
        level="backend",
        steps=(_step("fast tests", _JUNIT, lane="fast"),),
        notes=(),
        selected=("packages/app/tests/test_direct.py", "packages/app/tests"),
    )

    assert run_affected(tmp_path, plan, {}) == 0

    output = capsys.readouterr().out
    assert "2 selected test path(s) ran no test-lane case" in output


def test_tooling_evidence_counts_toward_the_completeness_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A junit classname only resolves to a module that exists on disk.
    for module in ("a/test_x.py", "b/test_y.py"):
        (tmp_path / module).parent.mkdir(parents=True)
        (tmp_path / module).write_text("", encoding="utf-8")
    plan = AffectedPlan(
        level="backend",
        steps=(
            _step("tooling tests", _JUNIT, lane="tooling"),
            _step("fast tests", _JUNIT.replace("a.test_x", "b.test_y"), lane="fast"),
        ),
        notes=(),
        selected=("a/test_x.py", "b/test_y.py"),
    )

    assert run_affected(tmp_path, plan, {}) == 0

    # Without the tooling lane's evidence a/test_x.py would be named as unexecuted.
    assert "ran no " not in capsys.readouterr().out


def test_replay_reports_the_tests_the_import_graph_cannot_reach(
    tmp_path: Path,
) -> None:
    root = _workspace(tmp_path)
    base = _commit(root)

    def change(files: dict[str, str]) -> None:
        for relative, source in files.items():
            (root / relative).write_text(source, encoding="utf-8")
        _git(root, "add", ".")
        _git(
            root,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=t@e.invalid",
            "commit",
            "--quiet",
            "-m",
            "change",
        )

    change(
        {
            _SERVICE: "VALUE = 2\n",
            "packages/app/tests/test_new.py": "import ditto_app.service\n",
        }
    )
    change(
        {
            f"{_APP}/other.py": "from .service import VALUE as ALIAS\nX = 1\n",
            "packages/app/tests/test_alone.py": (
                "def test_nothing():\n    assert True\n"
            ),
        }
    )

    rows = replay(root, base, limit=10)

    # The second test imports nothing that changed: only the fact that its
    # author changed it makes the ladder run it.
    assert [row.unreached for row in rows] == [[], ["packages/app/tests/test_alone.py"]]
    assert all(row.selected_tests is not None for row in rows)


def test_check_changed_full_flag_runs_the_whole_ladder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def decision(root, paths, verifier=runner_module.run_verification, *, now=None):
        seen.append(verifier.__name__)
        return {}

    monkeypatch.setattr(runner_module, "changed_paths", lambda root: ["x.py"])
    monkeypatch.setattr(runner_module, "verification_decision", decision)

    def check_changed(*flags: str) -> int:
        monkeypatch.setattr(
            sys, "argv", ["runner.py", "--event", "check-changed", *flags]
        )
        return runner_module.main()

    assert check_changed("--full") == 0
    assert check_changed() == 0

    assert seen == ["run_verification", "run_affected_verification"]


@pytest.mark.slow
class TestRealRepository:
    """
    Facts pinned against the current tree; they follow real imports.

    The tree is read, except for the generated Web route tree (see the web
    graph test).
    """

    @pytest.fixture(scope="class")
    @classmethod
    def graph(cls, tmp_path_factory: pytest.TempPathFactory) -> ModuleGraph:
        # The real tree is only read; the parse cache goes to the test's.
        return load_module_graph(
            Path(__file__).resolve().parents[3],
            cache=tmp_path_factory.mktemp("graph") / "module-graph.json",
        )

    def test_the_graph_covers_the_workspace(self, graph: ModuleGraph) -> None:
        assert graph.incomplete is False
        assert len(graph.facts) > 2_000
        assert len(graph.test_files) > 800
        # A test that runs the exporter by path follows it, not an always-run.
        exporter = "tooling/contracts/export_openapi.py"
        assert exporter not in graph.always_selected
        assert (
            "apps/backend/tests/unit/api/test_openapi_snapshot_unit.py"
            in select_affected_tests(graph, [exporter]).selected
        )
        assert 0 < len(graph.always_selected) < 30

    def test_a_process_change_reaches_routes_fixtures_and_its_own_tests(
        self, graph: ModuleGraph
    ) -> None:
        selection = select_affected_tests(graph, [_PROCESS])

        assert (
            "packages/application/tests/unit/commands/test_strategy_unit.py"
            in selection.selected
        )
        assert (
            "apps/backend/tests/unit/api/routes/test_strategy_routes_unit.py"
            in selection.selected
        )
        assert "tests/system/fixtures/backtest_nav_app.py" in selection.affected
        assert selection.opaque is False

    def test_syspath_test_helpers_and_embedded_imports_reach_real_tests(
        self, graph: ModuleGraph
    ) -> None:
        recon = select_affected_tests(
            graph,
            ["packages/execution/tests/unit/_reconciliation_executor_helpers.py"],
        )
        assert len(recon.dependents) >= 6
        assert (
            "packages/execution/tests/unit/test_reconciliation_executor_amend_unit.py"
            in recon.selected
        )
        reporter = select_affected_tests(graph, ["apps/backend/tests/e2e/reporter.py"])
        assert "apps/backend/tests/e2e/test_reporter_unit.py" in reporter.selected
        # Embedded from-import inside spawned Python -c code.
        logger_sel = select_affected_tests(
            graph, ["packages/platform/src/ditto_platform/foundation/logger.py"]
        )
        assert (
            "apps/backend/tests/integration/test_worker_launcher.py"
            in logger_sel.selected
        )

    def test_the_web_graph_names_the_tests_that_import_a_file(self) -> None:
        root = Path(__file__).resolve().parents[3]
        # The graph follows the generated route tree. The Web build and checks
        # generate it; the CI harness job runs none of them, so generate it here.
        # Its output is left visible: a failure there is the thing to read.
        # shortcut: the tree stays behind, as after `task web-type`; a route
        # step in that job would keep this test read-only.
        if not (root / "apps/web/src/routeTree.gen.ts").is_file():
            subprocess.run(
                ["bun", "run", "routes:generate"],
                cwd=root / "apps/web",
                check=True,
                timeout=300,
            )

        assert runner_module._related_web_tests(root, ["src/bootstrap-failure.ts"]) == [
            "src/bootstrap-failure.test.ts"
        ]
        assert runner_module._related_web_tests(
            root, ["src/api/generated-api-paths.type-test.ts"]
        ) == ["src/api/generated-api-paths.type-test.ts"]
        assert runner_module._related_web_tests(root, ["src/not-there.ts"]) is None
        # Setup files and anything they import run before every unit test.
        for path in (
            "src/test/setup.ts",
            "src/mocks/server.ts",
            "src/api/runtime-config.ts",
        ):
            assert runner_module._related_web_tests(root, [path]) is None, path

    def test_a_kernel_change_reaches_every_layer(self, graph: ModuleGraph) -> None:
        selection = select_affected_tests(
            graph, ["packages/kernel/src/ditto_kernel/identity.py"]
        )

        assert "packages/kernel/tests/unit/test_identity.py" in selection.selected
        assert "apps/backend/tests/unit/test_main_unit.py" in selection.selected


def test_widened_trees_does_not_cache_stale_workspace_graph(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    (root / "packages/a/src/ditto_a").mkdir(parents=True)
    (root / "packages/a/tests").mkdir(parents=True)
    (root / "packages/a/pyproject.toml").write_text(
        '[project]\nname = "ditto-a"\nversion = "0.1.0"\ndependencies = []\n',
        encoding="utf-8",
    )
    (root / "packages/a/src/ditto_a/schema.sql").write_text(
        "SELECT 1;\n", encoding="utf-8"
    )
    (root / "packages/a/tests/test_a.py").write_text(
        "def test_ok(): pass\n", encoding="utf-8"
    )

    trees_before, incomplete_before = runner_module._widened_trees(
        ["packages/a/src/ditto_a/schema.sql"], root
    )
    assert not incomplete_before
    assert trees_before == ["packages/a/tests"]

    # Mutate the same directory (mimicking replay reusing a scratch path) by adding a
    # downstream consumer package depending on ditto-a.
    (root / "packages/b/src/ditto_b").mkdir(parents=True)
    (root / "packages/b/tests").mkdir(parents=True)
    (root / "packages/b/pyproject.toml").write_text(
        '[project]\nname = "ditto-b"\nversion = "0.1.0"\ndependencies = ["ditto-a"]\n',
        encoding="utf-8",
    )
    (root / "packages/b/tests/test_b.py").write_text(
        "def test_ok(): pass\n", encoding="utf-8"
    )

    trees_after, incomplete_after = runner_module._widened_trees(
        ["packages/a/src/ditto_a/schema.sql"], root
    )
    assert not incomplete_after
    assert trees_after == ["packages/a/tests", "packages/b/tests"]


def test_web_steps_selects_type_test_files_when_edited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _workspace(tmp_path)
    (root / "apps/web/src/routeTree.gen.ts").parent.mkdir(parents=True, exist_ok=True)
    (root / "apps/web/src/routeTree.gen.ts").write_text(
        "export const routeTree = {};\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        runner_module.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [], 0, stdout="", stderr=""
        ),
    )
    steps = runner_module._web_steps(
        ["apps/web/src/api/generated-api-paths.type-test.ts"], root
    )
    test_step = next(step for step in steps if step.label == "web tests (related)")
    assert test_step.command[-1] == "src/api/generated-api-paths.type-test.ts"
