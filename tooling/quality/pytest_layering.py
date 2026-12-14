"""Single authoritative directory-to-layer rule and tach plugin guard for pytest."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

_LAYER_BY_COMPONENT = {
    "integration": ("integration", "serial"),
    "contract": ("integration",),
    "e2e": ("e2e",),
    "unit": ("unit",),
}
_DEFAULT_LAYER = ("unit",)
_OPT_OUT_PKGS = "application,backtest,data,execution,platform,strategy"
_SERIAL_OPT_OUT = frozenset(
    ("packages", p, "tests", "integration") for p in _OPT_OUT_PKGS.split(",")
)
_import_brackets: list[tuple[Path, Callable[[], None], Callable[[], None]]] = []


def register_import_bracket(
    scope: Path, apply: Callable[[], None], restore: Callable[[], None]
) -> None:
    """Scope an import-time replacement to one test tree."""
    _import_brackets.append((scope.resolve(), apply, restore))


def layer_markers_for(path: Path, root: Path) -> tuple[str, ...]:
    """Return layer markers implied by path components below the last ``tests`` dir."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return _DEFAULT_LAYER
    for idx in range(len(parts) - 1, -1, -1):
        if parts[idx] == "tests":
            inner = parts[idx + 1 :]
            for comp, markers in _LAYER_BY_COMPONENT.items():
                if comp in inner:
                    if "serial" in markers and parts[:4] in _SERIAL_OPT_OUT:
                        return tuple(m for m in markers if m != "serial")
                    return markers
            break
    return _DEFAULT_LAYER


def _disable_tach(pm: pytest.PytestPluginManager) -> None:
    if (plugin := pm.get_plugin("tach")) is not None:
        pm.unregister(plugin, name="tach")
        pm.set_blocked("tach")


def pytest_addoption(
    parser: pytest.Parser, pluginmanager: pytest.PytestPluginManager
) -> None:
    """Unregister tach's pytest11 plugin before configure snapshots hooks."""
    _ = parser
    _disable_tach(pluginmanager)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Ensure tach's pytest11 plugin stays unregistered if loaded late."""
    _disable_tach(config.pluginmanager)


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Apply directory layer markers to every collected item."""
    root = Path(config.rootpath)
    for item in items:
        for name in layer_markers_for(item.path, root):
            item.add_marker(getattr(pytest.mark, name))


def pytest_collectstart(collector: pytest.Collector) -> None:
    """Apply tree-scoped import brackets around each collector's import phase."""
    if not _import_brackets or (path := getattr(collector, "path", None)) is None:
        return
    resolved = Path(path).resolve()
    for scope, apply, restore in _import_brackets:
        (apply if scope in resolved.parents else restore)()


def pytest_collection_finish(session: pytest.Session) -> None:
    """Restore every registered import replacement after collection."""
    _ = session
    for _scope, _apply, restore in _import_brackets:
        restore()
