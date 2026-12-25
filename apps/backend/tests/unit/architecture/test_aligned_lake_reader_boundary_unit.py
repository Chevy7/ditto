"""
Architecture boundary gate for AlignedLakeReader isolation (local-221 G5B-1).

Enforces that ``ditto_features.panel`` and ``ditto_backtest`` never bypass the
narrow ``AlignedLakeReader`` protocol to call raw ``LakeQueryService.query``,
``query_dataset``, or ``query_industry_history``.
"""

from __future__ import annotations

import ast
from pathlib import Path

from ditto_application.processes.backtest_lake import LakeBacktestMarketPort
from ditto_data.lake.protocols import AlignedLakeReader, RawLakeReader
from ditto_features.panel.ports import FactorLakePort

_GUARDED_DIRS: tuple[Path, ...] = (
    Path("packages/features/src/ditto_features/panel"),
    Path("packages/backtest/src/ditto_backtest"),
    Path("packages/application/src/ditto_application/processes/backtest_lake"),
)

_FORBIDDEN_ATTR_CALLS: frozenset[str] = frozenset(
    {"query", "query_dataset", "query_industry_history"}
)

_FORBIDDEN_IMPORT_NAMES: frozenset[str] = frozenset(
    {"RawLakeReader", "LakeQueryService"}
)


def _scan_guarded_directory(root: Path) -> list[str]:
    violations: list[str] = []
    for py_file in sorted(root.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in _FORBIDDEN_IMPORT_NAMES:
                        violations.append(
                            f"{py_file}:{node.lineno}: forbidden import {alias.name!r}"
                        )
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _FORBIDDEN_ATTR_CALLS
            ):
                violations.append(
                    f"{py_file}:{node.lineno}: forbidden raw lake call "
                    f"'.{node.func.attr}()'"
                )
    return violations


def test_features_panel_and_backtest_never_call_raw_lake_query() -> None:
    """AST gate: no raw query / query_dataset / query_industry_history calls."""
    violations: list[str] = []
    for directory in _GUARDED_DIRS:
        assert directory.is_dir(), f"Missing guarded directory {directory}"
        violations.extend(_scan_guarded_directory(directory))
    assert violations == [], "\n".join(violations)


def test_narrow_ports_exclude_raw_query_methods() -> None:
    """Protocol surface check for narrow aligned lake reader ports."""
    for proto in (AlignedLakeReader, FactorLakePort, LakeBacktestMarketPort):
        for forbidden in _FORBIDDEN_ATTR_CALLS:
            assert not hasattr(proto, forbidden), (
                f"{proto.__name__} must not expose raw method {forbidden!r}"
            )
    assert hasattr(RawLakeReader, "query")
    assert hasattr(AlignedLakeReader, "query_aligned")
    assert hasattr(AlignedLakeReader, "query_active_events")
