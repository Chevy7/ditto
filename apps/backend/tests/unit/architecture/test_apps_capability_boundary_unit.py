"""Repository-level apps capability boundaries enforced by `tach.toml`."""

from __future__ import annotations

import tomllib
from pathlib import Path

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
    # Catalog internal leaves are split out so data_live_gate cannot import them
    for internal_leaf in (
        "ditto_data.catalog.metadata",
        "ditto_data.catalog.sqlite_store",
        "ditto_data.catalog.store",
    ):
        assert internal_leaf in deps
        assert internal_leaf not in deps["ditto_apps.scripts.data_live_gate"]

    # Umbrella registry has ZERO direct capability deps; adapters own exact leaves
    assert _capability_deps(deps["ditto_apps.registry"]) == set()
    assert _capability_deps(deps["ditto_apps.registry.fresh_runtime"]) == {
        "ditto_data.config.data_store",
        "ditto_execution.di",
    }
    assert _capability_deps(deps["ditto_apps.registry.infra.config"]) == {
        "ditto_data.config",
        "ditto_data.config.data_source_validation",
        "ditto_data.config.data_store",
        "ditto_data.quality.config",
        "ditto_features.config",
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
