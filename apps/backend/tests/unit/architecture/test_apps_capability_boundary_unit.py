"""Apps capability boundaries and synthetic tach violation probe tests."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
from tooling.quality.tach_check import main as tach_check_main
from tooling.quality.tach_check import run_tach_check

_REPO_ROOT = Path(__file__).resolve().parents[5]
_TACH_TOML = _REPO_ROOT / "tach.toml"
_CAPABILITY_ROOTS = (
    "ditto_analysis",
    "ditto_backtest",
    "ditto_data",
    "ditto_execution",
    "ditto_features",
    "ditto_portfolio",
    "ditto_risk",
    "ditto_strategy",
)


def _dep_map() -> dict[str, set[str]]:
    cfg = tomllib.loads(_TACH_TOML.read_text(encoding="utf-8"))
    return {
        str(mod["path"]): {
            str(d["path"]) if isinstance(d, dict) else str(d)
            for d in (mod.get("depends_on") or [])
        }
        for mod in cfg["modules"]
    }


def _capability_deps(deps: set[str]) -> set[str]:
    return {
        dep
        for dep in deps
        if any(dep == root or dep.startswith(f"{root}.") for root in _CAPABILITY_ROOTS)
    }


def _seed_workspace(
    root: Path,
    files: dict[str, str],
    tach_toml: str,
    packages: tuple[str, ...] = ("kernel", "platform", "data", "strategy", "apps"),
) -> None:
    """Create a realistic multi-pyproject uv workspace fixture for tach probes."""
    for pkg in packages:
        pkg_dir = root / ("apps/backend" if pkg == "apps" else f"packages/{pkg}")
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "pyproject.toml").write_text(
            f'[project]\nname = "ditto-{pkg}"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (root / "tach.toml").write_text(tach_toml, encoding="utf-8")


_PROBE_BASE_TOML = """\
exact = true
ignore_type_checking_imports = false
forbid_circular_dependencies = true
root_module = "ignore"

source_roots = [
  "packages/kernel/src",
  "packages/platform/src",
  "packages/data/src",
  "packages/strategy/src",
  "apps/backend/src",
]

[rules]
unused_ignore_directives = "error"
require_ignore_directive_reasons = "error"

[[modules]]
path = "ditto_kernel"
depends_on = []

[[modules]]
path = "ditto_platform"
depends_on = ["ditto_kernel"]

[[modules]]
path = "ditto_data"
depends_on = ["ditto_kernel", "ditto_platform"]

[[modules]]
path = "ditto_strategy"
depends_on = ["ditto_kernel", "ditto_platform"]

[[modules]]
path = "ditto_apps.registry.universe"
depends_on = ["ditto_data"]

[[modules]]
path = "ditto_apps.registry"
depends_on = []

[[modules]]
path = "ditto_apps"
depends_on = ["ditto_apps.registry"]

[[interfaces]]
from = [".*"]
expose = ["^[A-Za-z][A-Za-z0-9_]*(\\\\.[A-Za-z][A-Za-z0-9_]*)*$"]
"""

_CLEAN_WS_FILES = {
    "packages/kernel/src/ditto_kernel/__init__.py": "PUB = 1\n",
    "packages/kernel/src/ditto_kernel/_secret.py": "SECRET = 42\n",
    "packages/platform/src/ditto_platform/__init__.py": (
        "from ditto_kernel import PUB\n"
    ),
    "packages/data/src/ditto_data/__init__.py": (
        "from ditto_kernel import PUB\nimport ditto_platform\nDATA = 1\n"
    ),
    "packages/strategy/src/ditto_strategy/__init__.py": (
        "from ditto_kernel import PUB\nimport ditto_platform\n"
    ),
    "apps/backend/src/ditto_apps/__init__.py": "import ditto_apps.registry\n",
    "apps/backend/src/ditto_apps/registry/__init__.py": "REG = 1\n",
    "apps/backend/src/ditto_apps/registry/universe.py": "from ditto_data import DATA\n",
}


def test_tach_toml_enforces_exact_apps_host_and_registry_composition_boundaries() -> (
    None
):
    deps = _dep_map()

    # Non-registry umbrella ditto_apps has ZERO direct capability dependencies
    assert _capability_deps(deps["ditto_apps"]) == set()

    # Only the 2 explicit host composition exceptions carry non-registry capability deps
    host_cap_mods = {
        mod: _capability_deps(mod_deps)
        for mod, mod_deps in deps.items()
        if mod.startswith("ditto_apps.")
        and not mod.startswith("ditto_apps.registry")
        and _capability_deps(mod_deps)
    }
    assert host_cap_mods == {
        "ditto_apps.jobs.tasks.monitoring": {"ditto_data.quality.quality_types"},
        "ditto_apps.scripts.data_live_gate": {"ditto_data.catalog"},
    }

    # Umbrella registry has ZERO direct capability deps; adapters own exact leaves
    assert _capability_deps(deps["ditto_apps.registry"]) == set()
    assert _capability_deps(deps["ditto_apps.registry.fresh_runtime"]) == {
        "ditto_data.config.data_store",
        "ditto_execution.di",
    }
    assert _capability_deps(deps["ditto_apps.registry.infra.protocol_adapters"]) == {
        "ditto_data.lake.query_service",
        "ditto_data.quality.protocols",
        "ditto_data.services.source_accessor",
        "ditto_data.sources.fuyao.source",
        "ditto_data.state.control_store",
    }
    assert _capability_deps(deps["ditto_apps.registry.infra.risk_persistence"]) == {
        "ditto_risk.continuous_gate",
    }
    assert _capability_deps(
        deps["ditto_apps.registry.live.q4_live_account_acceptance_store"]
    ) == {"ditto_execution.storage.sqlite.account_journal"}


def test_repo_tach_check_passes_with_zero_violations_and_non_empty_scan() -> None:
    result = run_tach_check(_REPO_ROOT)
    assert result.exit_code == 0, result.formatted_output
    assert result.empty_scan is False
    assert result.unused_dependencies == ()
    assert result.circular_dependencies == ()


def test_tach_probe_rejects_kernel_reverse_import(tmp_path: Path) -> None:
    files = {
        **_CLEAN_WS_FILES,
        "packages/kernel/src/ditto_kernel/bad.py": "import ditto_platform\n",
    }
    _seed_workspace(tmp_path, files, _PROBE_BASE_TOML)

    result = run_tach_check(tmp_path)
    assert result.exit_code == 1
    assert any(d.code == "UndeclaredDependency" for d in result.diagnostics)


def test_tach_probe_rejects_cross_capability_import(tmp_path: Path) -> None:
    files = {
        **_CLEAN_WS_FILES,
        "packages/strategy/src/ditto_strategy/bad.py": "import ditto_data\n",
    }
    _seed_workspace(tmp_path, files, _PROBE_BASE_TOML)

    result = run_tach_check(tmp_path)
    assert result.exit_code == 1
    assert any(d.code == "UndeclaredDependency" for d in result.diagnostics)


def test_tach_probe_rejects_type_checking_hidden_import_with_negative_control(
    tmp_path: Path,
) -> None:
    files = {
        **_CLEAN_WS_FILES,
        "packages/strategy/src/ditto_strategy/tc_bad.py": (
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    import ditto_data\n"
        ),
    }
    _seed_workspace(tmp_path, files, _PROBE_BASE_TOML)

    strict_result = run_tach_check(tmp_path)
    assert strict_result.exit_code == 1
    assert any(d.code == "UndeclaredDependency" for d in strict_result.diagnostics)

    # Negative control: flipping ignore_type_checking_imports = true lets it slip
    relaxed_toml = _PROBE_BASE_TOML.replace(
        "ignore_type_checking_imports = false",
        "ignore_type_checking_imports = true",
    )
    (tmp_path / "tach.toml").write_text(relaxed_toml, encoding="utf-8")
    relaxed_result = run_tach_check(tmp_path)
    assert relaxed_result.exit_code == 0


def test_tach_probe_rejects_apps_non_registry_and_unowned_registry_capability_imports(
    tmp_path: Path,
) -> None:
    # 1. Non-registry route importing capability directly
    non_reg_dir = tmp_path / "non_reg"
    _seed_workspace(
        non_reg_dir,
        {
            **_CLEAN_WS_FILES,
            "apps/backend/src/ditto_apps/api_route.py": "from ditto_data import DATA\n",
        },
        _PROBE_BASE_TOML,
    )
    res_non_reg = run_tach_check(non_reg_dir)
    assert res_non_reg.exit_code == 1
    assert any(d.code == "UndeclaredDependency" for d in res_non_reg.diagnostics)

    # 2. Unowned registry file importing capability directly
    unowned_reg_dir = tmp_path / "unowned_reg"
    _seed_workspace(
        unowned_reg_dir,
        {
            **_CLEAN_WS_FILES,
            "apps/backend/src/ditto_apps/registry/future.py": "import ditto_strategy\n",
        },
        _PROBE_BASE_TOML,
    )
    res_reg = run_tach_check(unowned_reg_dir)
    assert res_reg.exit_code == 1
    assert any(d.code == "UndeclaredDependency" for d in res_reg.diagnostics)


def test_tach_probe_rejects_cross_package_private_symbol_bypass(tmp_path: Path) -> None:
    files = {
        **_CLEAN_WS_FILES,
        "packages/platform/src/ditto_platform/leak.py": (
            "from ditto_kernel._secret import SECRET\n"
        ),
    }
    _seed_workspace(tmp_path, files, _PROBE_BASE_TOML)

    result = run_tach_check(tmp_path)
    assert result.exit_code == 1
    assert any(d.code == "PrivateDependency" for d in result.diagnostics)


def test_tach_probe_rejects_exact_idle_dependency_and_unreasoned_ignore(
    tmp_path: Path,
) -> None:
    # 1. exact = true catches idle declared dependency
    idle_dir = tmp_path / "idle"
    _seed_workspace(
        idle_dir,
        {
            **_CLEAN_WS_FILES,
            "packages/strategy/src/ditto_strategy/__init__.py": (
                "from ditto_kernel import PUB\n"
            ),
        },
        _PROBE_BASE_TOML,
    )
    idle_result = run_tach_check(idle_dir)
    assert idle_result.exit_code == 1
    assert ("ditto_strategy", ("ditto_platform",)) in idle_result.unused_dependencies

    # 2. tach-ignore without reason is rejected
    ignore_dir = tmp_path / "ignore_no_reason"
    _seed_workspace(
        ignore_dir,
        {
            **_CLEAN_WS_FILES,
            "packages/strategy/src/ditto_strategy/bad.py": (
                "# tach-ignore\nimport ditto_data\n"
            ),
        },
        _PROBE_BASE_TOML,
    )
    ignore_result = run_tach_check(ignore_dir)
    assert ignore_result.exit_code == 1
    assert any(
        d.code == "MissingIgnoreDirectiveReason" for d in ignore_result.diagnostics
    )


def test_tach_probe_rejects_circular_dependencies(tmp_path: Path) -> None:
    cyclic_toml = _PROBE_BASE_TOML.replace(
        'path = "ditto_kernel"\ndepends_on = []',
        'path = "ditto_kernel"\ndepends_on = ["ditto_platform"]',
    )
    _seed_workspace(
        tmp_path,
        {
            **_CLEAN_WS_FILES,
            "packages/kernel/src/ditto_kernel/__init__.py": (
                "import ditto_platform\nPUB = 1\n"
            ),
        },
        cyclic_toml,
    )
    result = run_tach_check(tmp_path)
    assert result.exit_code == 1
    assert set(result.circular_dependencies) >= {"ditto_kernel", "ditto_platform"}


def test_tach_check_fails_closed_on_empty_scan_and_emits_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seed_workspace(
        tmp_path,
        {
            "packages/kernel/src/ditto_kernel/__init__.py": "PUB = 1\n",
        },
        "\n".join(
            [
                "exact = true",
                "ignore_type_checking_imports = false",
                "forbid_circular_dependencies = true",
                'root_module = "ignore"',
                'source_roots = ["packages/kernel/src"]',
                "",
                "[[modules]]",
                'path = "ditto_kernel"',
                "depends_on = []",
                "",
            ]
        ),
        packages=("kernel",),
    )

    rc = tach_check_main(["--root", str(tmp_path), "--output", "json"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["empty_scan"] is True
    assert payload["exit_code"] == 1
