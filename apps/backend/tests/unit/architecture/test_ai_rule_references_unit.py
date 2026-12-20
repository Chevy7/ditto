"""Authoritative tach.toml configuration and transitive architecture invariants."""

from __future__ import annotations

import tomllib
from collections import deque
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[5]
_TACH_TOML = _REPO_ROOT / "tach.toml"


def _load_tach_graph() -> tuple[
    dict[str, object], dict[str, set[str]], dict[str, set[str]]
]:
    cfg = tomllib.loads(_TACH_TOML.read_text(encoding="utf-8"))
    direct: dict[str, set[str]] = {}
    for mod in cfg["modules"]:
        path = str(mod["path"])
        deps = {
            str(dep["path"]) if isinstance(dep, dict) else str(dep)
            for dep in (mod.get("depends_on") or [])
        }
        direct[path] = deps

    reachable: dict[str, set[str]] = {}
    for start, initial_deps in direct.items():
        visited: set[str] = set()
        queue: deque[str] = deque(initial_deps)
        while queue:
            node = queue.popleft()
            if node in visited:
                continue
            visited.add(node)
            for nxt in direct.get(node, ()):
                if nxt not in visited:
                    queue.append(nxt)
        reachable[start] = visited
    return cfg, direct, reachable


def _matches(node: str, prefix: str) -> bool:
    return node == prefix or node.startswith(f"{prefix}.")


def _workspace_src_roots() -> set[str]:
    roots = {
        path.relative_to(_REPO_ROOT).as_posix()
        for path in (_REPO_ROOT / "packages").glob("*/src")
        if path.is_dir()
    }
    roots.add("apps/backend/src")
    return roots


def test_tach_toml_replaces_importlinter_with_strict_global_invariants() -> None:
    assert _TACH_TOML.is_file()
    assert not (_REPO_ROOT / ".importlinter").exists()

    cfg, _, reachable = _load_tach_graph()
    assert cfg["exact"] is True
    assert cfg["ignore_type_checking_imports"] is False
    assert cfg["forbid_circular_dependencies"] is True
    assert cfg["root_module"] == "ignore"
    source_roots = cfg["source_roots"]
    assert isinstance(source_roots, list)
    assert set(source_roots) == _workspace_src_roots()

    rules = cfg["rules"]
    assert isinstance(rules, dict)
    assert rules["unused_ignore_directives"] == "error"
    assert rules["require_ignore_directive_reasons"] == "error"

    interfaces = cfg["interfaces"]
    assert isinstance(interfaces, list)
    assert not any(".*" in (iface.get("from") or ()) for iface in interfaces), (
        "Global from=['.*'] interface must use explicit per-package interfaces"
    )
    public_private_guarded_roots = {
        entry.split(".", 1)[0]
        for iface in interfaces
        if "visibility" not in iface
        and any("^[A-Za-z]" in pat for pat in iface.get("expose", []))
        for entry in (iface.get("from") or ())
    }
    assert public_private_guarded_roots >= {
        "ditto_kernel",
        "ditto_platform",
        "ditto_portfolio",
        "ditto_risk",
        "ditto_analysis",
        "ditto_features",
        "ditto_strategy",
        "ditto_execution",
        "ditto_data",
        "ditto_backtest",
        "ditto_application",
        "ditto_apps",
    }, "Every workspace package must have an explicit public _private interface guard"

    # Every explicit non-regex module in [[interfaces]] must exist in [[modules]]
    _, direct, _ = _load_tach_graph()
    for iface in interfaces:
        for field in ("from", "visibility"):
            for entry in iface.get(field) or []:
                if entry != ".*":
                    assert entry in direct, (
                        f"Dead interface module {entry!r} in {field}"
                    )

    # Acyclic across all declared modules
    cycles = [mod for mod, reach in reachable.items() if mod in reach]
    assert cycles == []


def test_tach_toml_closes_foundation_and_backtest_transitive_bridges() -> None:
    _, direct, reachable = _load_tach_graph()

    # Bridge #1: kernel is isolated; platform reaches ONLY ditto_kernel.exceptions
    for mod in (m for m in direct if _matches(m, "ditto_kernel")):
        assert all(_matches(t, "ditto_kernel") for t in reachable[mod]), (
            mod,
            reachable[mod],
        )

    plat_kernel_direct = {
        mod: sorted(d for d in deps if _matches(d, "ditto_kernel"))
        for mod, deps in direct.items()
        if _matches(mod, "ditto_platform")
        and any(_matches(d, "ditto_kernel") for d in deps)
    }
    assert plat_kernel_direct == {
        "ditto_platform.exceptions": ["ditto_kernel.exceptions"]
    }

    for mod in (m for m in direct if _matches(m, "ditto_platform")):
        non_plat = {t for t in reachable[mod] if not _matches(t, "ditto_platform")}
        assert non_plat <= {"ditto_kernel.exceptions"}, (mod, non_plat)

    # Bridge #2: backtest has ZERO transitive reach to forbidden layers/broker
    bt_forbidden = (
        "ditto_platform",
        "ditto_analysis",
        "ditto_features",
        "ditto_apps",
        "ditto_application",
        "ditto_execution.broker",
    )
    for mod in (m for m in direct if _matches(m, "ditto_backtest")):
        leaked = [
            t for t in reachable[mod] if any(_matches(t, f) for f in bt_forbidden)
        ]
        assert leaked == [], (mod, leaked)


def test_tach_toml_enforces_parallel_planes_and_application_boundaries() -> None:
    _, direct, reachable = _load_tach_graph()

    # Production packages never reach analysis; analysis never reaches production
    prod_pkgs = (
        "ditto_data",
        "ditto_features",
        "ditto_strategy",
        "ditto_portfolio",
        "ditto_risk",
        "ditto_execution",
        "ditto_backtest",
    )
    for pkg in prod_pkgs:
        for mod in (m for m in direct if _matches(m, pkg)):
            assert not any(_matches(t, "ditto_analysis") for t in reachable[mod]), mod
    for mod in (m for m in direct if _matches(m, "ditto_analysis")):
        leaked = [
            t
            for t in reachable[mod]
            if any(
                _matches(t, p) for p in (*prod_pkgs, "ditto_application", "ditto_apps")
            )
        ]
        assert leaked == [], (mod, leaked)

    # features.expression -X-> features.materialization; strategy.storage -X-> execution
    for mod in (m for m in direct if _matches(m, "ditto_features.expression")):
        assert not any(
            _matches(t, "ditto_features.materialization") for t in reachable[mod]
        ), mod
    for mod in (m for m in direct if _matches(m, "ditto_strategy.storage")):
        assert not any(_matches(t, "ditto_execution") for t in reachable[mod]), mod

    # Application boundaries: no apps, no direct platform config, no concrete sources
    # (ditto_platform.foundation.__init__ is a pre-existing barrel; direct[mod] guards
    # against any direct application import of foundation.config.)
    for mod in (m for m in direct if _matches(m, "ditto_application")):
        assert not any(_matches(t, "ditto_apps") for t in reachable[mod]), mod
        assert not any(
            _matches(t, "ditto_platform.foundation.config") for t in direct[mod]
        ), mod
        for concrete_src in (
            "ditto_data.sources.tushare",
            "ditto_data.sources.fred",
            "ditto_data.sources.fuyao",
        ):
            assert not any(_matches(t, concrete_src) for t in direct[mod]), (
                mod,
                concrete_src,
            )


def test_tach_toml_enforces_r8_cqrs_and_data_internal_isolation() -> None:
    _, direct, reachable = _load_tach_graph()

    # R8 CQRS matrix
    for mod in (m for m in direct if _matches(m, "ditto_application.queries")):
        for forb in (
            "ditto_application.processes",
            "ditto_application.builders",
            "ditto_application.commands",
        ):
            assert not any(_matches(t, forb) for t in reachable[mod]), (mod, forb)
    for mod in (m for m in direct if _matches(m, "ditto_application.builders")):
        assert not any(
            _matches(t, "ditto_application.queries") for t in reachable[mod]
        ), mod
    for mod in (m for m in direct if _matches(m, "ditto_application.commands")):
        for forb in ("ditto_application.queries", "ditto_application.builders"):
            assert not any(_matches(t, forb) for t in reachable[mod]), (mod, forb)

    # Data internal 7-contract isolation matrix
    for mod in (
        m
        for m in direct
        if _matches(m, "ditto_data.lake")
        or _matches(m, "ditto_data.reference")
        or _matches(m, "ditto_data.catalog.lake_catalog_store")
    ):
        assert not any(_matches(t, "ditto_data.sources") for t in reachable[mod]), mod
    for mod in (m for m in direct if _matches(m, "ditto_data.sources")):
        assert not any(
            _matches(t, "ditto_data.lake")
            or _matches(t, "ditto_data.reference")
            or _matches(t, "ditto_data.catalog.lake_catalog_store")
            for t in reachable[mod]
        ), mod
    providers = (
        "ditto_data.sources.tushare",
        "ditto_data.sources.fred",
        "ditto_data.sources.fuyao",
        "ditto_data.sources.bond",
    )
    for src_provider in providers:
        others = [p for p in providers if p != src_provider]
        for mod in (m for m in direct if _matches(m, src_provider)):
            leaked = [t for t in reachable[mod] if any(_matches(t, o) for o in others)]
            assert leaked == [], (mod, leaked)
