"""Single authoritative directory-to-layer rule and tach plugin guard for pytest."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

_LAYER_BY_COMPONENT: dict[str, tuple[str, ...]] = {
    "integration": ("integration", "serial"),
    "contract": ("integration",),
    "e2e": ("e2e",),
    "unit": ("unit",),
}
_DEFAULT_LAYER: tuple[str, ...] = ("unit",)
_SERIAL_OPT_OUT_TREES: frozenset[str] = frozenset(
    {
        "packages/application/tests/integration",
        "packages/backtest/tests/integration",
        "packages/data/tests/integration",
        "packages/execution/tests/integration",
        "packages/platform/tests/integration",
        "packages/strategy/tests/integration",
    }
)
_ImportBracket = tuple[Path, Callable[[], None], Callable[[], None]]
_import_brackets: list[_ImportBracket] = []


def register_import_bracket(
    scope: Path, apply: Callable[[], None], restore: Callable[[], None]
) -> None:
    """Scope an import-time replacement to one test tree."""
    _import_brackets.append((scope.resolve(), apply, restore))


def _under_serial_opt_out(parts: tuple[str, ...]) -> bool:
    return any(
        parts[: len(c := tuple(t.split("/")))] == c for t in _SERIAL_OPT_OUT_TREES
    )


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
                    if "serial" in markers and _under_serial_opt_out(parts):
                        return tuple(m for m in markers if m != "serial")
                    return markers
            break
    return _DEFAULT_LAYER


def _disable_tach_plugin(pluginmanager: pytest.PytestPluginManager) -> None:
    if (plugin := pluginmanager.get_plugin("tach")) is not None:
        pluginmanager.unregister(plugin, name="tach")
        pluginmanager.set_blocked("tach")


def pytest_addoption(
    parser: pytest.Parser, pluginmanager: pytest.PytestPluginManager
) -> None:
    """Unregister tach's pytest11 plugin before configure snapshots hooks."""
    _ = parser
    _disable_tach_plugin(pluginmanager)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Ensure tach's pytest11 plugin stays unregistered if loaded late."""
    _disable_tach_plugin(config.pluginmanager)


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
