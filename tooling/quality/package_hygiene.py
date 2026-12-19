"""Single-package dependency isolation and cross-package re-export guards."""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Final, NamedTuple

ROOT = Path(__file__).resolve().parents[2]
# Fail-closed pure-stdlib allowlist for ditto_kernel: zero third-party deps and
# zero I/O, filesystem, network, process, dynamic-import, or host-state modules.
_KERNEL_ALLOWED_IMPORTS: Final = frozenset(
    {
        "__future__",
        "abc",
        "bisect",
        "collections",
        "dataclasses",
        "datetime",
        "decimal",
        "ditto_kernel",
        "enum",
        "fractions",
        "functools",
        "itertools",
        "math",
        "numbers",
        "operator",
        "re",
        "statistics",
        "string",
        "types",
        "typing",
    }
)
_KERNEL_FORBIDDEN_CALLS: Final = frozenset({"open", "__import__"})
_STRICT = (
    "packages/execution/src/ditto_execution/reality/",
    "packages/features/src/ditto_features/models/",
)

# Phase G0 anti-regression ratchets (local-213 D3):
# Legacy direct-stdlib exception classes and *_v2/*_v3 modules may only shrink,
# never grow. New domain errors must inherit from DittoError (or a package subclass);
# new modules must not carry version suffixes.
_STDLIB_EXCEPTION_BASES: Final = frozenset(
    {
        "BaseException",
        "Exception",
        "KeyError",
        "LookupError",
        "OSError",
        "RuntimeError",
        "TypeError",
        "ValueError",
    }
)
_LEGACY_NON_DITTO_EXCEPTIONS: Final = frozenset(
    {
        "apps/backend/src/ditto_apps/cli/commands/fresh_bootstrap.py:FreshBootstrapTargetError",
        "apps/backend/src/ditto_apps/config/runtime.py:RuntimeConfigurationError",
        "apps/backend/src/ditto_apps/operations/workstation_performance.py:PerformanceBudgetError",
        "apps/backend/src/ditto_apps/operations/workstation_trace.py:WorkstationTraceError",
        "apps/backend/src/ditto_apps/registry/fresh_runtime.py:FreshRuntimeNotEmptyError",
        "apps/backend/src/ditto_apps/registry/storage_migration_v2.py:StorageMigrationError",
        "packages/application/src/ditto_application/processes/execution/eod_failure.py:RunLifecycleTransitionError",
        "packages/data/src/ditto_data/ingestion/guards.py:EmptySuspectError",
        "packages/data/src/ditto_data/quality/checkers/business.py:_ExprParseError",
        "packages/data/src/ditto_data/quality/lake_dq_gate.py:LakeDQGateError",
        "packages/data/src/ditto_data/sources/bond/cn_bond_yield.py:EmptyLakeBondCurveUnavailableError",
        "packages/execution/src/ditto_execution/storage/attachments.py:AttachmentValidationError",
        "packages/features/src/ditto_features/risk_estimation/covariance.py:RiskEstimationError",
        "packages/platform/src/ditto_platform/foundation/db/sqlite_migrator.py:SQLiteMigrationError",
        "packages/platform/src/ditto_platform/foundation/storage/payload_backup.py:PayloadBackupError",
        "packages/platform/src/ditto_platform/foundation/storage/sqlite_backup.py:SQLiteBackupError",
        "packages/platform/src/ditto_platform/foundation/storage/workstation_backup.py:WorkstationBackupError",
        "packages/portfolio/src/ditto_portfolio/portfolio_comparison.py:PortfolioComparisonError",
        "packages/portfolio/src/ditto_portfolio/rebalancing/_optimization_input.py:OptimizationInputError",
        "packages/risk/src/ditto_risk/continuous_gate.py:RiskStateError",
        "packages/strategy/src/ditto_strategy/spec_v3/models.py:StrategySpecV3Error",
        "packages/strategy/src/ditto_strategy/spec_v3/portfolio_store.py:StrategyPortfolioError",
    }
)
_LEGACY_VERSIONED_MODULES: Final = frozenset(
    {
        "apps/backend/src/ditto_apps/api/routes/markets_v2.py",
        "apps/backend/src/ditto_apps/api/routes/system_v2.py",
        "apps/backend/src/ditto_apps/models/markets_v2.py",
        "apps/backend/src/ditto_apps/models/signals_v2.py",
        "apps/backend/src/ditto_apps/models/strategy_v3.py",
        "apps/backend/src/ditto_apps/models/system_v2.py",
        "apps/backend/src/ditto_apps/models/today_v2.py",
        "apps/backend/src/ditto_apps/registry/storage_migration_v2.py",
        "packages/application/src/ditto_application/commands/signals_v2.py",
        "packages/application/src/ditto_application/processes/ingestion/bootstrap_v2.py",
        "packages/application/src/ditto_application/processes/ingestion/doctor_v2.py",
        "packages/application/src/ditto_application/providers_lake_v2.py",
        "packages/application/src/ditto_application/queries/markets_v2.py",
        "packages/application/src/ditto_application/queries/portfolio_risk_v2.py",
        "packages/application/src/ditto_application/queries/signals_v2.py",
        "packages/data/src/ditto_data/di/lake_v2.py",
        "packages/data/src/ditto_data/sources/tushare/adapters/smart_money_v2.py",
    }
)


class CrossPackageExport(NamedTuple):
    """Cross-package public re-export violation record."""

    path: str
    exported_name: str
    imported_from: str
    owner_package: str
    source_package: str


def _src_trees(root: Path) -> Iterator[tuple[str, str, ast.Module | Exception]]:
    dirs = [*(root / "packages").glob("*/src"), root / "apps/backend/src"]
    for src in sorted(d for d in dirs if d.is_dir()):
        own = "apps" if src.parent.name == "backend" else src.parent.name
        for p in sorted(src.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = p.relative_to(root).as_posix()
            try:
                yield rel, own, ast.parse(p.read_text("utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError) as exc:
                yield rel, own, exc


def find_cross_package_exports(root: Path = ROOT) -> list[CrossPackageExport]:
    """Find cross-package public re-exports across capability sources."""
    out: list[CrossPackageExport] = []
    for rel, own, tree in _src_trees(root):
        if not isinstance(tree, ast.Module):
            continue
        vals = [
            n.value
            for n in tree.body
            if isinstance(n, (ast.Assign, ast.AnnAssign))
            and n.value is not None
            and any(
                isinstance(t, ast.Name) and t.id == "__all__"
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
            )
        ]
        exp = {
            e.value
            for v in vals
            if isinstance(v, (ast.List, ast.Tuple))
            for e in v.elts
            if isinstance(e, ast.Constant) and isinstance(e.value, str)
        }
        shim = all(
            isinstance(n, (ast.Import, ast.ImportFrom))
            or getattr(n, "value", None) in vals
            or (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
            for n in tree.body
        )
        strict = rel.startswith(_STRICT)
        for n in tree.body:
            if not (isinstance(n, ast.ImportFrom) and n.level == 0 and n.module):
                continue
            top = n.module.split(".")[0]
            if top.startswith("ditto_") and (src := top[6:]) != own:
                out.extend(
                    CrossPackageExport(rel, nm, n.module, own, src)
                    for a in n.names
                    if a.name != "*"
                    and not (nm := a.asname or a.name).startswith("_")
                    and (nm in exp or shim or strict)
                )
    return sorted(out)


def _forbidden_kernel_calls(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in _KERNEL_FORBIDDEN_CALLS:
            found.add(func.id)
        elif (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in {"builtins", "__builtins__"}
            and func.attr in _KERNEL_FORBIDDEN_CALLS
        ):
            found.add(func.attr)
    return found


def check_dependency_isolation(root: Path = ROOT) -> list[str]:
    """Enforce ditto_kernel zero-I/O pure-stdlib allowlist and cvxpy isolation."""
    errs: list[str] = []
    for rel, own, tree in _src_trees(root):
        if not isinstance(tree, ast.Module):
            errs.append(f"{rel}: unparseable Python source ({tree})")
            continue
        mods: set[str] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                mods.update(a.name.split(".")[0] for a in n.names)
            elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                mods.add(n.module.split(".")[0])
        for m in sorted(mods):
            if own == "kernel" and m not in _KERNEL_ALLOWED_IMPORTS:
                errs.append(
                    f"{rel}: ditto_kernel must not import {m!r} "
                    "(outside pure-stdlib allowlist)"
                )
            if m == "cvxpy" and own != "portfolio":
                errs.append(f"{rel}: cvxpy only allowed in ditto_portfolio (in {own})")
        if own == "kernel":
            errs.extend(
                f"{rel}: ditto_kernel must not call builtin {name!r}"
                for name in sorted(_forbidden_kernel_calls(tree))
            )
    return errs


def check_cross_package_exports(root: Path = ROOT) -> list[str]:
    """Format cross-package public re-export violations."""
    return [
        f"{e.path}: re-exports {e.exported_name!r} from {e.imported_from}"
        f" ({e.source_package} -> {e.owner_package})"
        for e in find_cross_package_exports(root)
    ]


def check_exception_hierarchy(root: Path = ROOT) -> list[str]:
    """Fail if any new *Error/*Exception inherits from stdlib instead of DittoError."""
    errs: list[str] = []
    for rel, _own, tree in _src_trees(root):
        if not isinstance(tree, ast.Module):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            if node.name == "DittoError" or not node.name.endswith(
                ("Error", "Exception")
            ):
                continue
            bases = [ast.unparse(b) for b in node.bases]
            if any(b in _STDLIB_EXCEPTION_BASES for b in bases):
                key = f"{rel}:{node.name}"
                if key not in _LEGACY_NON_DITTO_EXCEPTIONS:
                    errs.append(
                        f"{key}: new exception inherits from {bases} "
                        "instead of DittoError"
                    )
    return sorted(errs)


def check_versioned_module_names(root: Path = ROOT) -> list[str]:
    """Fail if any new *_v2.py or *_v3.py module is added outside legacy baseline."""
    errs: list[str] = []
    for rel, _own, _tree in _src_trees(root):
        stem = Path(rel).stem
        if stem.endswith(("_v2", "_v3")) and rel not in _LEGACY_VERSIONED_MODULES:
            errs.append(f"{rel}: new version-suffixed module (*_v2/*_v3) is forbidden")
    return sorted(errs)


def main() -> int:
    """CLI entrypoint for dependency, re-export, and G0 ratchet hygiene."""
    errs = [
        *check_dependency_isolation(ROOT),
        *check_cross_package_exports(ROOT),
        *check_exception_hierarchy(ROOT),
        *check_versioned_module_names(ROOT),
    ]
    print(
        "\n".join(errs) or "Package hygiene passed.",
        file=sys.stderr if errs else sys.stdout,
    )
    return int(bool(errs))


if __name__ == "__main__":
    raise SystemExit(main())
