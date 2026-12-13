#!/usr/bin/env python3
"""Read-only architecture smell checks for Ditto.

Enforces dependency, package metadata and runtime ownership boundaries.
Naming, line counts and wording belong in review, not the machine gate.

Usage:
    python scripts/architecture/check_architecture_smells.py
    python scripts/architecture/check_architecture_smells.py --verbose
"""

import argparse
import ast
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SRC_ROOTS = [
    ROOT / "packages",
    ROOT / "apps" / "backend",
]

MIN_PACKAGE_SOURCE_PATH_PARTS = 5
MIN_BACKEND_SOURCE_PATH_PARTS = 4

# Logger methods that should NOT use f-strings (lazy formatting is preferred).

# Business table prefixes that must not appear in platform source files.

# Known safe metric/config names in platform that contain business prefixes.

# The production-package ditto_analysis ban (data/features/strategy/portfolio/
# risk/execution/backtest) is owned solely by the import-linter contract
# `production-no-analysis`; this script only polices the application wiring
# allowlist below.


@dataclass(frozen=True)
class CompositionImportAllowance:
    path: str
    allowed_modules: frozenset[str]
    owner: str
    reason: str


@dataclass(frozen=True)
class ApplicationAnalysisWiringAllowance:
    path: str
    owner: str
    reason: str


EXECUTION_SIMULATION_OWNERSHIP_TERMS = (
    "BacktestBrokerage",
    "BrokerageModel",
    "AShareFillModel",
    "SimpleFillModel",
    "ClosingAuctionFillModel",
    "AShareSettlementModel",
    "SimpleSettlementModel",
    "FixedBpsSlippage",
    "VolumeShareSlippage",
)

EXECUTION_SQLITE_LEGACY_STORAGE_PREFIX = (
    "packages/execution/src/ditto_execution/storage/sqlite/legacy/"
)

APPS_REGISTRY_SOURCE_PREFIX = "apps/backend/src/ditto_apps/registry/"

APPS_CAPABILITY_IMPORT_ROOTS = frozenset(
    {
        "ditto_analysis",
        "ditto_backtest",
        "ditto_data",
        "ditto_execution",
        "ditto_features",
        "ditto_portfolio",
        "ditto_risk",
        "ditto_strategy",
    }
)


# Exact semantic ownership exceptions only. Each entry must be tied to a
# design-boundary reason before being added here.


APPS_HOST_COMPOSITION_ALLOWANCES = (
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/jobs/tasks/monitoring.py",
        allowed_modules=frozenset({"ditto_data.quality.quality_types"}),
        owner="apps ingestion monitoring task",
        reason=(
            "Ingestion monitoring task uses DQResult type annotations for "
            "task signatures; types are frozen dataclasses from the quality "
            "migration (B8.1)."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/scripts/data_live_gate.py",
        allowed_modules=frozenset({"ditto_data.catalog"}),
        owner="apps #630 LIVE gate matrix composition",
        reason=(
            "The operator-run gate probe attaches registry schedule/SLA "
            "metadata to ledger facts it reads via read-only SQL; ordinary "
            "API, CLI, and job modules remain behind application facades."
        ),
    ),
)

APPS_HOST_COMPOSITION_IMPORT_ALLOWLIST: dict[str, frozenset[str]] = {
    allowance.path: allowance.allowed_modules
    for allowance in APPS_HOST_COMPOSITION_ALLOWANCES
}

APPS_REGISTRY_COMPOSITION_ALLOWANCES = (
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/next_day_plan.py",
        allowed_modules=frozenset(
            {
                "ditto_analysis.research.plans",
                "ditto_analysis.storage.sqlite.research",
            }
        ),
        owner="apps NextDayPlan composition adapter",
        reason=(
            "The composition root converts an Application-owned post-market "
            + "record contract into the isolated Analysis NextDayPlan domain "
            + "and binds the Analysis-owned append-only plan store to the "
            + "Application persistence ports; ordinary application processes "
            + "never import Analysis."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/research_judgment.py",
        allowed_modules=frozenset(
            {
                "ditto_analysis.research.judgments",
                "ditto_analysis.storage.sqlite.research",
            }
        ),
        owner="apps ResearchJudgment composition adapter",
        reason=(
            "The composition root converts an Application-owned research "
            + "record contract into the isolated Analysis ResearchJudgment "
            + "domain and binds the Analysis-owned append-only judgment store "
            + "to the Application persistence ports; ordinary application "
            + "processes never import Analysis."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/validation.py",
        allowed_modules=frozenset(
            {
                "ditto_analysis.validation.cscv_pbo",
                "ditto_analysis.validation.deflated_sharpe",
                "ditto_analysis.validation.walk_forward",
            }
        ),
        owner="apps validation statistics composition adapter",
        reason=(
            "The composition root binds isolated Analysis validation math "
            + "(DSR, CSCV PBO, Purge/Embargo Walk-Forward) to the "
            + "Application ValidationToolsPort; ordinary application "
            + "processes never import Analysis."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/review_cockpit.py",
        allowed_modules=frozenset(
            {
                "ditto_analysis.review_cockpit.alpha_waterfall",
                "ditto_analysis.review_cockpit.brinson",
                "ditto_analysis.review_cockpit.calendar_heatmap",
                "ditto_analysis.review_cockpit.factor_health",
                "ditto_analysis.review_cockpit.tag_expectancy",
                "ditto_analysis.review_cockpit.trade_replay",
            }
        ),
        owner="apps review cockpit math composition adapter",
        reason=(
            "The composition root binds isolated Analysis review_cockpit math "
            + "(Brinson-Fachler, 4-leg Execution Alpha Waterfall, MAE/MFE & "
            + "PA/ICT overlays, 1R tag expectancy, calendar heatmap, factor IC "
            + "health) to Application ReviewCockpitMathPort; ordinary "
            + "application processes never import Analysis."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/manual_attachments.py",
        allowed_modules=frozenset(
            {
                "ditto_data.state.control_store",
                "ditto_execution.storage.attachments",
                "ditto_portfolio.account_ledger",
            }
        ),
        owner="apps safe local attachment composition adapter",
        reason=(
            "The composition root binds Execution SafeAttachmentStore to "
            + "Application AttachmentStorePort using state_root and injects it "
            + "into ManualAccountCommandHandler; application providers never "
            + "construct concrete Execution storage adapters."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/account_review.py",
        allowed_modules=frozenset(
            {
                "ditto_analysis.errors",
                "ditto_analysis.research.reviews",
                "ditto_analysis.storage.sqlite.research",
            }
        ),
        owner="apps AccountPeriodReview composition adapter",
        reason=(
            "The composition root converts an Application-owned post-period "
            + "review contract into the isolated Analysis AccountPeriodReview "
            + "domain and binds the Analysis-owned append-only review store to "
            + "the Application persistence ports; ordinary application "
            + "processes never import Analysis."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/fresh_runtime.py",
        allowed_modules=frozenset(
            {
                "ditto_data.config.data_store",
                "ditto_execution.di",
            }
        ),
        owner="apps greenfield runtime composition root",
        reason=(
            "The pre-launch fresh-runtime builder composes authenticated "
            "current-schema "
            "storage owners into one empty isolated data root; ordinary API, CLI, and "
            "job modules remain behind application facades."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/infra/trading_storage.py",
        allowed_modules=frozenset(
            {
                "ditto_data.config.data_store",
                "ditto_execution.di",
            }
        ),
        owner="apps trading recovery-unit composition",
        reason=(
            "The composition adapter owns the dedicated trading SQLite pool and "
            "binds execution storage to it; ordinary Apps consumers remain behind "
            "Application contracts."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/performance_probes.py",
        allowed_modules=frozenset(
            {
                "ditto_features.technical_analysis.contracts",
                "ditto_features.technical_analysis.service",
                "ditto_portfolio.portfolio_comparison",
                "ditto_strategy.selection.contracts",
                "ditto_strategy.selection.pipeline",
            }
        ),
        owner="apps OPS-09 performance probe composition",
        reason=(
            "The evidence-only composition probe invokes exact deterministic "
            "capability paths under explicit p95 budgets; the generic benchmark "
            "harness contains no capability imports."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/container.py",
        allowed_modules=frozenset(
            {
                "ditto_analysis.di",
                "ditto_data.di",
                "ditto_execution.di",
                "ditto_features.di",
                "ditto_strategy.di",
            }
        ),
        owner="apps registry root container",
        reason=(
            "The registry container is the host composition root for capability "
            "provider sets; ordinary apps modules must use application facades."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/contexts/bundle.py",
        allowed_modules=frozenset({"ditto_strategy.contracts"}),
        owner="apps registry context bundle",
        reason=(
            "The context bundle owns typed composition references shared across "
            "registry context factories only."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/contexts/universe.py",
        allowed_modules=frozenset(
            {
                "ditto_data.services.metadata_service",
            }
        ),
        owner="apps universe registry context",
        reason=(
            "Universe registry context exposes MetadataService universe-domain "
            "writes for ops entrypoints (#196 csi_a_share materialization) "
            "behind the apps/data barrel boundary."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/contexts/strategy.py",
        allowed_modules=frozenset(
            {
                "ditto_strategy.storage.sqlite.services.strategy_catalog_service",
                "ditto_strategy.storage.sqlite.services.strategy_run_service",
                "ditto_strategy.governance.service",
                "ditto_strategy.models",
            }
        ),
        owner="apps strategy registry context",
        reason=(
            "Strategy registry context owns concrete strategy storage and "
            "governance wiring (seed draft/publish via GovernanceService plus "
            "StrategySpecRecord construction) for application execution facades."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/infra/protocol_adapters.py",
        allowed_modules=frozenset(
            {
                "ditto_data.lake.query_service",
                "ditto_data.quality.protocols",
                "ditto_data.services.source_accessor",
                "ditto_data.sources.fuyao.source",
                "ditto_data.state.control_store",
            }
        ),
        owner="apps registry Protocol adapter provider",
        reason=(
            "ProtocolAdapterProvider bridges concrete infrastructure types "
            "to Protocol interfaces for DI resolution. This is the composition "
            "root's responsibility — concrete imports are intentional."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/infra/config.py",
        allowed_modules=frozenset(
            {
                "ditto_data.config",
                "ditto_data.config.data_source_validation",
                "ditto_data.config.data_store",
                "ditto_data.quality.config",
                "ditto_features.config",
            }
        ),
        owner="apps registry infrastructure config",
        reason=(
            "Host config initialization owns capability config object assembly; "
            "runtime apps code must consume the resulting settings."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/infra/observability.py",
        allowed_modules=frozenset(
            {
                "ditto_backtest.observability.metrics",
                "ditto_data.config.data_store",
                "ditto_data.observability.metrics",
                "ditto_execution.observability.metrics",
                "ditto_features.observability.metrics",
                "ditto_portfolio.observability",
                "ditto_risk.observability.metrics",
                "ditto_strategy.observability.metrics",
            }
        ),
        owner="apps registry observability bootstrap",
        reason=(
            "Host observability bootstrap owns capability metric definition "
            "registration before runtime services start."
        ),
    ),
    CompositionImportAllowance(
        path="apps/backend/src/ditto_apps/registry/infra/risk_persistence.py",
        allowed_modules=frozenset({"ditto_risk.continuous_gate"}),
        owner="apps R4 risk persistence composition adapter",
        reason=(
            "The SQLite composition adapter reconstructs the risk-owned canonical "
            "snapshot type behind the application persistence port; schema and "
            "runtime consumers remain isolated from risk implementation modules."
        ),
    ),
    CompositionImportAllowance(
        path=(
            "apps/backend/src/ditto_apps/registry/live/"
            "q4_live_account_acceptance_runtime.py"
        ),
        allowed_modules=frozenset(
            {
                "ditto_execution.paper.session",
                "ditto_execution.paper.sqlite_store",
                "ditto_execution.storage.sqlite.account_journal",
                "ditto_portfolio.account_ledger",
                "ditto_portfolio.account_projection",
            }
        ),
        owner="apps Q4/PAP-09 account acceptance composition",
        reason=(
            "The exact-approval acceptance runtime composes canonical Manual and "
            "Paper storage with Application handlers for an isolated, Paper-only "
            "evidence root; the CLI and ordinary Apps paths stay on Application "
            "contracts and the registry-owned runtime."
        ),
    ),
    CompositionImportAllowance(
        path=(
            "apps/backend/src/ditto_apps/registry/live/"
            "q4_accelerated_paper_acceptance_runtime.py"
        ),
        allowed_modules=frozenset({"ditto_execution.storage.sqlite.account_journal"}),
        owner="apps PAP-09 accelerated acceptance composition",
        reason=(
            "The exact-approval replay runtime creates its isolated Paper account "
            "against the canonical execution journal before delegating every day "
            "to the shared Q4 production Paper path."
        ),
    ),
    CompositionImportAllowance(
        path=(
            "apps/backend/src/ditto_apps/registry/live/"
            "q5_live_portfolio_acceptance_runtime.py"
        ),
        allowed_modules=frozenset(
            {
                "ditto_backtest.data_feed",
                "ditto_execution.paper.session",
                "ditto_portfolio.account_projection",
                "ditto_strategy.storage.sqlite.services.strategy_run_service",
            }
        ),
        owner="apps Q5 live portfolio acceptance composition",
        reason=(
            "The exact-approval acceptance runtime binds Lake v2 market frames "
            "to the published strategy, canonical Paper and Manual projections, "
            "EOD lifecycle, and read-only comparison evidence; the approved "
            "valuation is preflighted through Application before writes; ordinary "
            "API and CLI paths remain behind Application contracts."
        ),
    ),
    CompositionImportAllowance(
        path=(
            "apps/backend/src/ditto_apps/registry/live/q5_live_portfolio_proposal.py"
        ),
        allowed_modules=frozenset(
            {
                "ditto_backtest.data_feed",
                "ditto_data.services.metadata_service",
            }
        ),
        owner="apps Q5 live portfolio proposal composition",
        reason=(
            "The read-only proposal boundary resolves the published universe "
            "through canonical metadata and evaluates its exact provider slice "
            "before freezing the operator approval request."
        ),
    ),
    CompositionImportAllowance(
        path=(
            "apps/backend/src/ditto_apps/registry/live/"
            "q4_live_account_acceptance_store.py"
        ),
        allowed_modules=frozenset({"ditto_execution.storage.sqlite.account_journal"}),
        owner="apps Q4/PAP-09 acceptance recovery storage composition",
        reason=(
            "The restart-safe acceptance helper inspects the same isolated "
            "Manual journal composed by the Q4 runtime so interrupted receipt "
            "writes recover immutable account identity without replay drift."
        ),
    ),
)

APPS_REGISTRY_COMPOSITION_IMPORT_ALLOWLIST: dict[str, frozenset[str]] = {
    allowance.path: allowance.allowed_modules
    for allowance in APPS_REGISTRY_COMPOSITION_ALLOWANCES
}

APPLICATION_ANALYSIS_WIRING_ALLOWANCES = (
    ApplicationAnalysisWiringAllowance(
        path="packages/application/src/ditto_application/providers_market.py",
        owner="application DI providers",
        reason=(
            "Application market providers wire analysis dependencies into the "
            "host container; ordinary application services and queries must "
            "not directly depend on analysis."
        ),
    ),
    ApplicationAnalysisWiringAllowance(
        path="packages/application/src/ditto_application/providers_process.py",
        owner="application research process DI provider",
        reason=(
            "The process composition root wires research dataset catalog and "
            "artifact ports into the application build process."
        ),
    ),
    ApplicationAnalysisWiringAllowance(
        path="packages/application/src/ditto_application/processes/research_dataset.py",
        owner="application research build process",
        reason="Explicit research write use case; no production capability dependency.",
    ),
    ApplicationAnalysisWiringAllowance(
        path="packages/application/src/ditto_application/processes/research_dataset_helpers.py",
        owner="application research query facade (extracted helpers)",
        reason=(
            "Extracted helper functions for the research query facade; same "
            "analysis import allowance as the parent facade module."
        ),
    ),
    ApplicationAnalysisWiringAllowance(
        path="packages/application/src/ditto_application/queries/research.py",
        owner="application research query facade",
        reason=(
            "The research query facade is the production-facing boundary for "
            "analysis reads; other application query paths must use that facade "
            "instead of importing analysis directly."
        ),
    ),
)


# AI rule files that should use current package names.

# Active package docs (CLAUDE.md, README.md under packages/) roots.

# Stale package references that should not appear in active AI rules.

# Stale package references that should not appear in active package docs
# (CLAUDE.md, README.md under packages/).


EXPERIMENT_APPLICATION_SOURCE_PREFIX = (
    "packages/application/src/ditto_application/processes/experiments/"
)
EXPERIMENT_APPLICATION_SOURCE_PATHS = frozenset(
    {
        "packages/application/src/ditto_application/commands/experiments.py",
        "packages/application/src/ditto_application/queries/experiments.py",
    }
)
TASK8_VALIDATION_AUTHORITY_SOURCE_PATHS = frozenset(
    {
        (
            "packages/application/src/ditto_application/builders/"
            "research_executor_probe.py"
        ),
        (
            "packages/application/src/ditto_application/builders/"
            "research_validation_authority.py"
        ),
        (
            "packages/application/src/ditto_application/"
            "research_certification_contracts.py"
        ),
        ("packages/application/src/ditto_application/research_validation_contracts.py"),
        ("packages/application/src/ditto_application/research_validation_calendar.py"),
        (
            "packages/application/src/ditto_application/"
            "research_validation_eligibility.py"
        ),
        ("packages/application/src/ditto_application/research_validation_protocol.py"),
        ("packages/application/src/ditto_application/research_validation_windows.py"),
    }
)
TYPE_CHECKING_MODULES = frozenset({"typing", "typing_extensions"})
PROCESS_PROVIDER_SOURCE_PATH = (
    "packages/application/src/ditto_application/providers_process.py"
)


PLACEHOLDER_MISLEADING_AVAILABILITY_PHRASES = (
    "提供",
    "支持",
    "负责",
    "生成",
    "管理",
    "工具",
    "筛选器",
    "available",
    "contains",
    "handles",
    "provides",
    "responsible for",
    "supports",
)

PLACEHOLDER_REQUIRED_RESERVED_PHRASES = (
    "Reserved namespace",
    "future analysis product work",
    "No public runtime API is exported yet",
    "Production code must not import this namespace for behavior",
)


@dataclass(frozen=True)
class CrossPackageExport:
    """A public symbol exported from a package that does not own it."""

    path: str
    exported_name: str
    imported_from: str
    owner_package: str
    source_package: str


def iter_source_files() -> list[Path]:
    """Collect all Python source files under SRC_ROOTS."""
    files: list[Path] = []
    for root in SRC_ROOTS:
        files.extend(root.glob("**/src/**/*.py"))
    return sorted(files)


def _is_package_source(rel_path: str, *packages: str) -> bool:
    if "/tests/" in rel_path:
        return False
    return any(pkg in rel_path for pkg in packages)


def _has_import(source: str, module: str) -> bool:
    return any(
        imported == module or imported.startswith(f"{module}.")
        for imported in _imported_modules_from_source(source)
    )


def check_missing_init_py() -> list[str]:
    """Check for Python directories under src/ that lack __init__.py."""
    errors: list[str] = []
    for root in SRC_ROOTS:
        src_dirs = root.glob("**/src")
        for src_dir in src_dirs:
            for py_dir in src_dir.rglob("*"):
                if not py_dir.is_dir():
                    continue
                if any(
                    skip in py_dir.name
                    for skip in (
                        "__pycache__",
                        ".pixi",
                        ".venv",
                        ".egg-info",
                        "egg-info",
                    )
                ):
                    continue
                init_file = py_dir / "__init__.py"
                if not init_file.exists():
                    has_py = any(py_dir.glob("*.py"))
                    if has_py:
                        errors.append(
                            f"{py_dir.relative_to(ROOT)}: missing __init__.py"
                        )
    return errors


def _iter_repo_pkg_dirs(root: Path = ROOT) -> list[tuple[Path, str]]:
    """Return ``(pkg_dir, logical_pkg_name)`` for all workspace Python packages.

    Covers both ``packages/*`` and ``apps/backend`` (``ditto-apps``) so no check
    silently skips the host composition root.
    """
    result: list[tuple[Path, str]] = []
    packages_root = root / "packages"
    if packages_root.is_dir():
        for pkg_dir in sorted(packages_root.iterdir()):
            if pkg_dir.is_dir():
                result.append((pkg_dir, pkg_dir.name))
    backend_dir = root / "apps" / "backend"
    if backend_dir.is_dir():
        result.append((backend_dir, "apps"))
    return result


def check_missing_dunder_all(root: Path = ROOT) -> list[str]:
    """Check that every src ``__init__.py`` declares an explicit ``__all__``.

    Forces package surface to be explicit (CLAUDE.md: consumers must import from
    leaf modules; an ``__init__.py`` must not mix re-export with inline
    definitions). Both ``__all__ = [...]`` and ``__all__: list[str] = [...]``
    satisfy this check. Covers both ``packages/*`` and ``apps/backend``.
    """
    errors: list[str] = []
    for pkg_dir, _ in _iter_repo_pkg_dirs(root):
        src_dir = pkg_dir / "src"
        if not src_dir.is_dir():
            continue
        for init_file in sorted(src_dir.rglob("__init__.py")):
            if "__pycache__" in init_file.parts:
                continue
            try:
                tree = ast.parse(init_file.read_text(encoding="utf-8"))
            except SyntaxError:
                errors.append(f"{init_file.relative_to(root)}: cannot parse module")
                continue
            if not any(_is_all_assignment(node) for node in tree.body):
                errors.append(
                    f"{init_file.relative_to(root)}: missing __all__ declaration"
                )
    return errors


def _matches_application_analysis_wiring_allowance(rel_path: str) -> bool:
    return any(
        rel_path == allowance.path
        for allowance in APPLICATION_ANALYSIS_WIRING_ALLOWANCES
    )


def check_application_analysis_import_allowlist(
    source: str, rel_path: str
) -> list[str]:
    """Check application imports ditto_analysis only at approved wiring paths."""
    if not _is_package_source(rel_path, "ditto_application"):
        return []
    if _matches_application_analysis_wiring_allowance(rel_path):
        return []
    if _has_import(source, "ditto_analysis"):
        msg = (
            f"{rel_path}: application imports ditto_analysis "
            "outside the wiring allowlist"
        )
        return [msg]
    return []


def check_execution_no_simulation_ownership(source: str, rel_path: str) -> list[str]:
    """Check execution source does not own backtest simulation names."""
    if not _is_package_source(rel_path, "ditto_execution"):
        return []
    return [
        f"{rel_path}: execution owns backtest simulation term {term!r}"
        for term in EXECUTION_SIMULATION_OWNERSHIP_TERMS
        if term in source
    ]


def check_execution_sqlite_legacy_not_extension_point(rel_path: str) -> list[str]:
    """Check execution sqlite legacy storage does not grow permanent modules."""
    if not rel_path.startswith(EXECUTION_SQLITE_LEGACY_STORAGE_PREFIX):
        return []
    return [
        f"{rel_path}: execution sqlite legacy storage is not a permanent "
        + "extension point; use ditto_execution.storage.sqlite.trade"
    ]


def _imported_modules_from_source(source: str) -> set[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()

    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            for alias in node.names:
                candidate = f"{node.module}.{alias.name}"
                if _repo_python_module_exists(candidate):
                    modules.add(candidate)
                else:
                    modules.add(node.module)
    return modules


def _wildcard_import_modules_from_source(source: str) -> set[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()

    return {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and any(alias.name == "*" for alias in node.names)
    }


def _repo_python_module_exists(module: str, root: Path = ROOT) -> bool:
    module_path = Path(*module.split("."))
    for pkg_dir, _ in _iter_repo_pkg_dirs(root):
        src_root = pkg_dir / "src"
        if not src_root.is_dir():
            continue
        if (src_root / module_path).with_suffix(".py").is_file():
            return True
        if (src_root / module_path / "__init__.py").is_file():
            return True
    return False


def check_apps_non_registry_capability_imports(source: str, rel_path: str) -> list[str]:
    """Check apps source imports capability internals only from owned composition."""
    if not _is_package_source(rel_path, "ditto_apps"):
        return []

    is_registry = rel_path.startswith(APPS_REGISTRY_SOURCE_PREFIX)
    allowed_modules = (
        APPS_REGISTRY_COMPOSITION_IMPORT_ALLOWLIST.get(rel_path, frozenset())
        if is_registry
        else APPS_HOST_COMPOSITION_IMPORT_ALLOWLIST.get(rel_path, frozenset())
    )
    errors: list[str] = []
    for module in sorted(_wildcard_import_modules_from_source(source)):
        root = module.split(".")[0]
        if root not in APPS_CAPABILITY_IMPORT_ROOTS or module not in allowed_modules:
            continue
        if is_registry:
            errors.append(
                f"{rel_path}: apps registry composition allowance cannot use "
                + f"wildcard import from {module!r}; import explicit owned "
                + "symbols or protocols"
            )
        else:
            errors.append(
                f"{rel_path}: apps host composition allowance cannot use "
                + f"wildcard import from {module!r}; import explicit owned "
                + "symbols or protocols"
            )
    for module in sorted(_imported_modules_from_source(source)):
        root = module.split(".")[0]
        if root not in APPS_CAPABILITY_IMPORT_ROOTS or module in allowed_modules:
            continue
        if is_registry:
            errors.append(
                f"{rel_path}: apps registry module imports unowned capability "
                + f"package {module!r}; add an owned exact registry composition "
                + "allowance or use application facades"
            )
            continue
        errors.append(
            f"{rel_path}: apps non-registry module imports capability package "
            + f"{module!r}; use application facades or registry composition"
        )
    return errors


def _is_os_environ_expr(node: ast.AST, os_names: set[str]) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "environ"
        and isinstance(node.value, ast.Name)
        and node.value.id in os_names
    )


def _is_imported_environ_expr(node: ast.AST, environ_names: set[str]) -> bool:
    return (
        isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in environ_names
    )


def _environment_expr_kind(
    node: ast.AST,
    os_names: set[str],
    environ_names: set[str],
) -> str | None:
    if _is_os_environ_expr(node, os_names):
        return "os.environ"
    if _is_imported_environ_expr(node, environ_names):
        return "environ"
    return None


def _is_environment_expr_consumed_by_parent(
    node: ast.AST,
    parent_by_node: dict[ast.AST, ast.AST],
) -> bool:
    parent = parent_by_node.get(node)
    return (isinstance(parent, ast.Subscript) and parent.value is node) or (
        isinstance(parent, ast.Attribute) and parent.value is node
    )


def _environment_subscript_read_kind(
    node: ast.Subscript,
    os_names: set[str],
    environ_names: set[str],
) -> str | None:
    return _environment_expr_kind(node.value, os_names, environ_names)


def _environment_attribute_call_read_kind(
    func: ast.Attribute,
    os_names: set[str],
    environ_names: set[str],
) -> str | None:
    if func.attr == "get" and _is_os_environ_expr(func.value, os_names):
        return "os.environ.get"
    if (
        func.attr == "get"
        and isinstance(func.value, ast.Name)
        and func.value.id in environ_names
    ):
        return "environ.get"
    if (
        func.attr == "getenv"
        and isinstance(func.value, ast.Name)
        and func.value.id in os_names
    ):
        return "os.getenv"
    return _environment_expr_kind(func.value, os_names, environ_names)


def _environment_call_read_kind(
    node: ast.Call,
    os_names: set[str],
    environ_names: set[str],
    getenv_names: set[str],
) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute):
        return _environment_attribute_call_read_kind(
            func,
            os_names,
            environ_names,
        )
    if isinstance(func, ast.Name) and func.id in getenv_names:
        return "getenv"
    return None


def _environment_read_kind(
    node: ast.AST,
    os_names: set[str],
    environ_names: set[str],
    getenv_names: set[str],
    parent_by_node: dict[ast.AST, ast.AST],
) -> str | None:
    if isinstance(node, ast.Subscript):
        return _environment_subscript_read_kind(node, os_names, environ_names)
    if isinstance(node, ast.Call):
        return _environment_call_read_kind(
            node,
            os_names,
            environ_names,
            getenv_names,
        )
    if _is_environment_expr_consumed_by_parent(node, parent_by_node):
        return None
    return _environment_expr_kind(node, os_names, environ_names)


def _os_environment_import_names(
    tree: ast.AST,
) -> tuple[set[str], set[str], set[str]]:
    os_names: set[str] = set()
    environ_names: set[str] = set()
    getenv_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "os":
                    os_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            for alias in node.names:
                imported_name = alias.asname or alias.name
                if alias.name == "environ":
                    environ_names.add(imported_name)
                elif alias.name == "getenv":
                    getenv_names.add(imported_name)
    return os_names, environ_names, getenv_names


def is_application_provider_module_path(rel_path: str) -> bool:
    """Return whether a source path is an application provider module."""
    path = Path(rel_path)
    return (
        path.parent.as_posix() == "packages/application/src/ditto_application"
        and path.suffix == ".py"
        and (path.name == "providers.py" or path.name.startswith("providers_"))
    )


def check_application_provider_no_environment_reads(
    source: str,
    rel_path: str,
) -> list[str]:
    """Check application provider modules do not read process environment."""
    if not is_application_provider_module_path(rel_path):
        return []

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    os_names, environ_names, getenv_names = _os_environment_import_names(tree)
    parent_by_node = {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    errors: list[str] = []
    for node in ast.walk(tree):
        kind = _environment_read_kind(
            node,
            os_names,
            environ_names,
            getenv_names,
            parent_by_node,
        )
        if kind is None:
            continue
        errors.append(
            f"{rel_path}: application provider reads environment via {kind}; "
            + "route configuration through apps/platform settings"
        )
    return errors


def check_experiment_source_no_type_checking(
    source: str,
    rel_path: str,
) -> list[str]:
    """Reject TYPE_CHECKING imports across the Task 8 planning boundary."""
    if not (
        rel_path.startswith(EXPERIMENT_APPLICATION_SOURCE_PREFIX)
        or rel_path in EXPERIMENT_APPLICATION_SOURCE_PATHS
        or rel_path in TASK8_VALIDATION_AUTHORITY_SOURCE_PATHS
    ):
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    imports_type_checking_directly = any(
        isinstance(node, ast.ImportFrom)
        and node.module in TYPE_CHECKING_MODULES
        and any(alias.name == "TYPE_CHECKING" for alias in node.names)
        for node in ast.walk(tree)
    )
    type_checking_module_aliases = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name in TYPE_CHECKING_MODULES
    }
    simple_name_aliases = {
        (target.id, node.value.id)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign | ast.AnnAssign)
        and isinstance(node.value, ast.Name)
        for target in (node.targets if isinstance(node, ast.Assign) else (node.target,))
        if isinstance(target, ast.Name)
    }
    aliases_changed = True
    while aliases_changed:
        aliases_changed = False
        for alias_name, source_name in simple_name_aliases:
            if (
                source_name in type_checking_module_aliases
                and alias_name not in type_checking_module_aliases
            ):
                type_checking_module_aliases.add(alias_name)
                aliases_changed = True
    accesses_type_checking_attribute = any(
        isinstance(node, ast.Attribute)
        and node.attr == "TYPE_CHECKING"
        and isinstance(node.value, ast.Name)
        and node.value.id in type_checking_module_aliases
        for node in ast.walk(tree)
    )
    if not (imports_type_checking_directly or accesses_type_checking_attribute):
        return []
    return [
        f"{rel_path}: experiment source imports TYPE_CHECKING; extract a neutral "
        + "contract instead of hiding an import cycle"
    ]


def check_process_provider_wiring_only(
    source: str,
    rel_path: str,
) -> list[str]:
    """Reject public behavior classes declared in the process DI provider."""
    if rel_path != PROCESS_PROVIDER_SOURCE_PATH:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    behavior_classes = (
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and not node.name.startswith("_")
        and node.name != "AppProcessProvider"
    )
    return [
        f"{rel_path}: application process provider declares behavior class "
        + f"{class_name!r}; move behavior to its owning query, builder, or process "
        + "adapter module"
        for class_name in behavior_classes
    ]


def _check_per_file() -> list[str]:
    """Run executable source and runtime boundary checks."""
    errors: list[str] = []

    for path in iter_source_files():
        if any(part in path.parts for part in ("__pycache__", ".pixi", ".venv")):
            continue

        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        rel_path = str(path.relative_to(ROOT))
        errors.extend(check_application_analysis_import_allowlist(source, rel_path))
        errors.extend(check_execution_no_simulation_ownership(source, rel_path))
        errors.extend(check_execution_sqlite_legacy_not_extension_point(rel_path))
        errors.extend(check_apps_non_registry_capability_imports(source, rel_path))
        errors.extend(check_application_provider_no_environment_reads(source, rel_path))
        errors.extend(check_experiment_source_no_type_checking(source, rel_path))
        errors.extend(check_process_provider_wiring_only(source, rel_path))

    return errors


_IMPORT_TO_PKG: dict[str, str] = {
    "ditto_kernel": "kernel",
    "ditto_platform": "platform",
    "ditto_data": "data",
    "ditto_features": "features",
    "ditto_strategy": "strategy",
    "ditto_portfolio": "portfolio",
    "ditto_risk": "risk",
    "ditto_execution": "execution",
    "ditto_backtest": "backtest",
    "ditto_analysis": "analysis",
    "ditto_application": "application",
    "ditto_apps": "apps",
}

_PKG_TO_DEP = {v: f"ditto-{v}" for v in _IMPORT_TO_PKG.values()}
_PKG_TO_IMPORT = {v: k for k, v in _IMPORT_TO_PKG.items()}

_EXTERNAL_IMPORT_TO_DEP: dict[str, str] = {
    "cachebox": "cachebox",
    "click": "click",
    "cvxpy": "cvxpy",
    "dishka": "dishka",
    "dotenv": "python-dotenv",
    "filelock": "filelock",
    "fastapi": "fastapi",
    "granian": "granian",
    "httpx": "httpx",
    "jinja2": "jinja2",
    "keyring": "keyring",
    "limits": "limits",
    "loguru": "loguru",
    "numpy": "numpy",
    "opentelemetry": "opentelemetry-api",
    "orjson": "orjson",
    "pandas": "pandas",
    "polars": "polars",
    "prefect": "prefect",
    "pydantic": "pydantic",
    "pydantic_settings": "pydantic-settings",
    "rich": "rich",
    "scipy": "scipy",
    "starlette": "starlette",
    "structlog": "structlog",
    "tenacity": "tenacity",
    "typer": "typer",
    "typing_extensions": "typing-extensions",
    "xxhash": "xxhash",
    "yaml": "PyYAML",
}

_EXTERNAL_IMPORT_PREFIX_TO_DEP: tuple[tuple[str, str], ...] = (
    (
        "opentelemetry.exporter.otlp.proto.http",
        "opentelemetry-exporter-otlp-proto-http",
    ),
    ("opentelemetry.sdk", "opentelemetry-sdk"),
    ("opentelemetry", "opentelemetry-api"),
)

_STDLIB_MODULES = frozenset(sys.stdlib_module_names) | frozenset(
    sys.builtin_module_names
)
_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)")

# Exact cross-package export exceptions only. Every entry must include a
# design-boundary reason in the value before it is added here.
ALLOWED_CROSS_PACKAGE_EXPORTS: dict[tuple[str, str, str], str] = {}
_MIN_PACKAGE_SOURCE_PARTS = 4

# Leaf public surfaces that have been hardened to expose only local symbols.
# Cross-package dependencies in these files must be imported as private
# implementation aliases, even when they are not listed in __all__.
STRICT_PRIVATE_CROSS_IMPORT_PREFIXES = (
    "packages/execution/src/ditto_execution/reality/",
    "packages/features/src/ditto_features/models/",
)


def _owner_package_for_source(path: Path, root: Path) -> str | None:
    try:
        rel_path = path.relative_to(root)
    except ValueError:
        return None
    if len(rel_path.parts) < _MIN_PACKAGE_SOURCE_PARTS:
        return None
    if rel_path.parts[0] == "packages" and rel_path.parts[2] == "src":
        return rel_path.parts[1]
    if (
        rel_path.parts[0] == "apps"
        and rel_path.parts[1] == "backend"
        and rel_path.parts[2] == "src"
    ):
        return "apps"
    return None


def _is_all_target(target: ast.expr) -> bool:
    return isinstance(target, ast.Name) and target.id == "__all__"


def _literal_all_names(value: ast.expr) -> set[str]:
    if not isinstance(value, (ast.List, ast.Tuple)):
        return set()
    names: set[str] = set()
    for elt in value.elts:
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
            names.add(elt.value)
    return names


def _all_assignment_value(node: ast.stmt) -> ast.expr | None:
    if isinstance(node, ast.Assign) and any(
        _is_all_target(target) for target in node.targets
    ):
        return node.value
    if isinstance(node, ast.AnnAssign) and _is_all_target(node.target):
        return node.value
    return None


def _collect_literal_all_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        value = _all_assignment_value(node)
        if value is not None:
            names.update(_literal_all_names(value))
    return names


def _is_all_assignment(node: ast.stmt) -> bool:
    if isinstance(node, ast.Assign):
        return any(_is_all_target(target) for target in node.targets)
    if isinstance(node, ast.AnnAssign):
        return _is_all_target(node.target)
    return False


def _is_module_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _is_pure_import_export_shim(tree: ast.Module) -> bool:
    for node in tree.body:
        if _is_module_docstring(node):
            continue
        if isinstance(node, ast.Import | ast.ImportFrom):
            continue
        if _is_all_assignment(node):
            continue
        return False
    return True


def _cross_package_imports(
    tree: ast.Module,
    owner_package: str,
) -> list[tuple[str, str, str]]:
    imports: list[tuple[str, str, str]] = []
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom) or node.module is None:
            continue
        source_package = _IMPORT_TO_PKG.get(node.module.split(".")[0])
        if source_package is None or source_package == owner_package:
            continue
        for alias in node.names:
            if alias.name == "*":
                continue
            imports.append((alias.asname or alias.name, node.module, source_package))
    return imports


def _find_cross_package_exports_in_file(
    path: Path,
    root: Path,
) -> list[CrossPackageExport]:
    owner_package = _owner_package_for_source(path, root)
    if owner_package is None:
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return []

    rel_path = path.relative_to(root).as_posix()
    exported_names = _collect_literal_all_names(tree)
    cross_imports = _cross_package_imports(tree, owner_package)
    if not cross_imports:
        return []
    if not exported_names and _is_pure_import_export_shim(tree):
        exported_names = {name for name, _, _ in cross_imports}
    strict_private_imports = rel_path.startswith(STRICT_PRIVATE_CROSS_IMPORT_PREFIXES)

    exports: list[CrossPackageExport] = []
    for exported_name, imported_from, source_package in cross_imports:
        is_explicit_export = exported_name in exported_names
        is_public_strict_import = (
            strict_private_imports and not exported_name.startswith("_")
        )
        if not is_explicit_export and not is_public_strict_import:
            continue
        allow_key = (rel_path, exported_name, imported_from)
        if allow_key in ALLOWED_CROSS_PACKAGE_EXPORTS:
            continue
        exports.append(
            CrossPackageExport(
                path=rel_path,
                exported_name=exported_name,
                imported_from=imported_from,
                owner_package=owner_package,
                source_package=source_package,
            )
        )
    return exports


def find_cross_package_exports(root: Path = ROOT) -> list[CrossPackageExport]:
    """Find unapproved symbols re-exported from other Ditto packages."""
    exports: list[CrossPackageExport] = []
    for pkg_dir, _ in _iter_repo_pkg_dirs(root):
        src_dir = pkg_dir / "src"
        if not src_dir.is_dir():
            continue
        for path in sorted(src_dir.rglob("*.py")):
            if "__pycache__" in path.parts or "tests" in path.parts:
                continue
            exports.extend(_find_cross_package_exports_in_file(path, root))

    return sorted(
        exports,
        key=lambda item: (
            item.path,
            item.exported_name,
            item.imported_from,
            item.owner_package,
            item.source_package,
        ),
    )


def check_cross_package_exports(root: Path = ROOT) -> list[str]:
    """Check for unapproved cross-package re-exports."""
    return [
        (
            f"{export.path}: cross-package re-export {export.exported_name!r} "
            f"from {export.imported_from!r} "
            f"({export.owner_package} re-exports {export.source_package})"
        )
        for export in find_cross_package_exports(root)
    ]


def _scan_pkg_imports(src_dir: Path, pkg_name: str) -> set[str]:
    """Scan actual internal ditto-* imports from a package's src/."""
    actual: set[str] = set()
    for py_file in src_dir.rglob("*.py"):
        if "__pycache__" in py_file.parts:
            continue
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            for mod in mods:
                dep = _IMPORT_TO_PKG.get(mod.split(".")[0])
                if dep and dep != pkg_name:
                    actual.add(_PKG_TO_DEP[dep])
    return actual


def _normalize_dep_name(name: str) -> str:
    """Normalize distribution names for dependency metadata comparisons."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared_dependency_names(pyproject: Path) -> set[str]:
    """Read normalized project dependency names from pyproject.toml."""
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    declared: set[str] = set()
    for dependency in data.get("project", {}).get("dependencies", []):
        match = _DEP_NAME_RE.match(str(dependency))
        if match:
            declared.add(_normalize_dep_name(match.group(1)))
    return declared


def _package_local_top_level_modules(src_dir: Path) -> set[str]:
    """Collect import roots owned by a package's own src/ tree."""
    modules: set[str] = set()
    for child in src_dir.iterdir():
        if child.name == "__pycache__":
            continue
        if child.is_file() and child.suffix == ".py" and child.stem != "__init__":
            modules.add(child.stem)
        elif child.is_dir() and (child / "__init__.py").exists():
            modules.add(child.name)
    return modules


def _external_dependency_for_module(module: str) -> str:
    """Map an import module name to its distribution dependency name."""
    for prefix, dependency in _EXTERNAL_IMPORT_PREFIX_TO_DEP:
        if module == prefix or module.startswith(f"{prefix}."):
            return dependency
    root = module.split(".", maxsplit=1)[0]
    return _EXTERNAL_IMPORT_TO_DEP.get(root, root)


def _is_optional_import_guard(handler: ast.ExceptHandler) -> bool:
    """Return True when an except handler catches missing optional imports."""
    if any(isinstance(node, ast.Raise) for node in ast.walk(handler)):
        return False
    error = handler.type
    if error is None:
        return False
    if isinstance(error, ast.Name):
        return error.id in {"ImportError", "ModuleNotFoundError"}
    if isinstance(error, ast.Tuple):
        return any(
            isinstance(elt, ast.Name)
            and elt.id in {"ImportError", "ModuleNotFoundError"}
            for elt in error.elts
        )
    return False


def _child_stmt_suites(
    stmt: ast.stmt,
    *,
    in_optional: bool,
) -> list[tuple[list[ast.stmt], bool]]:
    """Return ``(statement_list, is_optional)`` child suites for compound statements."""
    if isinstance(stmt, ast.Try | ast.TryStar):
        body_optional = in_optional or any(
            _is_optional_import_guard(handler) for handler in stmt.handlers
        )
        suites: list[tuple[list[ast.stmt], bool]] = [(stmt.body, body_optional)]
        suites.extend((handler.body, in_optional) for handler in stmt.handlers)
        suites.append((stmt.orelse, in_optional))
        suites.append((stmt.finalbody, in_optional))
        return suites
    if isinstance(stmt, ast.Match):
        return [(case.body, in_optional) for case in stmt.cases]
    return [
        (nested, in_optional)
        for attr in ("body", "orelse")
        if isinstance(nested := getattr(stmt, attr, None), list)
    ]


def _collect_stmt_imports(
    stmts: list[ast.stmt],
    local_modules: set[str],
    required: set[str],
    all_used: set[str],
    *,
    in_optional: bool = False,
) -> None:
    """Walk only statement suites (never expression subtrees) in one pass."""
    for stmt in stmts:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                _record_external_module(
                    alias.name,
                    local_modules,
                    required,
                    all_used,
                    in_optional=in_optional,
                )
        elif isinstance(stmt, ast.ImportFrom):
            if stmt.level == 0 and stmt.module is not None:
                _record_external_module(
                    stmt.module,
                    local_modules,
                    required,
                    all_used,
                    in_optional=in_optional,
                )
        else:
            for child_stmts, child_optional in _child_stmt_suites(
                stmt, in_optional=in_optional
            ):
                _collect_stmt_imports(
                    child_stmts,
                    local_modules,
                    required,
                    all_used,
                    in_optional=child_optional,
                )


def _record_external_module(
    module: str,
    local_modules: set[str],
    required: set[str],
    all_used: set[str],
    *,
    in_optional: bool,
) -> None:
    root = module.split(".", maxsplit=1)[0]
    if (
        root in local_modules
        or root in _STDLIB_MODULES
        or root == "__future__"
        or root.startswith("ditto_")
    ):
        return
    dep = _external_dependency_for_module(module)
    all_used.add(dep)
    if not in_optional:
        required.add(dep)


def _external_imports_pair_in_file(
    path: Path,
    local_modules: set[str],
) -> tuple[set[str], set[str]]:
    """Return ``(required_deps, all_deps)`` from one Python source file in one pass."""
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return set(), set()
    if "import" not in source:
        return set(), set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set(), set()
    required: set[str] = set()
    all_used: set[str] = set()
    _collect_stmt_imports(tree.body, local_modules, required, all_used)
    return required, all_used


def _external_imports_in_file(
    path: Path,
    local_modules: set[str],
    *,
    include_optional: bool = False,
) -> set[str]:
    """Scan direct external import roots from one Python source file."""
    required, all_used = _external_imports_pair_in_file(path, local_modules)
    return all_used if include_optional else required


def _is_external_runtime_import_source(path: Path) -> bool:
    """Return whether a source file should contribute runtime dependencies."""
    return (
        "__pycache__" not in path.parts
        and "tests" not in path.parts
        and (path.name != "testing.py")
    )


def _scan_external_pkg_imports_pair(src_dir: Path) -> tuple[set[str], set[str]]:
    """Scan ``(required, all_used)`` external runtime dependencies in one pass."""
    local_modules = _package_local_top_level_modules(src_dir)
    required: set[str] = set()
    all_used: set[str] = set()
    for py_file in sorted(src_dir.rglob("*.py")):
        if not _is_external_runtime_import_source(py_file):
            continue
        file_req, file_all = _external_imports_pair_in_file(py_file, local_modules)
        required.update(file_req)
        all_used.update(file_all)
    return required, all_used


def _scan_external_pkg_imports(
    src_dir: Path,
    *,
    include_optional: bool = False,
) -> set[str]:
    """Scan direct runtime external dependencies imported from a package's src/."""
    required, all_used = _scan_external_pkg_imports_pair(src_dir)
    return all_used if include_optional else required


def check_external_package_metadata(root: Path) -> list[str]:
    """Check package pyproject.toml external deps bidirectionally.

    Covers both ``packages/*`` and ``apps/backend``:
    - flags required runtime imports missing from ``project.dependencies``;
    - flags declared external ``project.dependencies`` not imported anywhere in
      ``src/`` (including optional-guarded imports).
    """
    errors: list[str] = []
    for pkg_dir, _ in _iter_repo_pkg_dirs(root):
        pyproject = pkg_dir / "pyproject.toml"
        src_dir = pkg_dir / "src"
        if not pyproject.exists() or not src_dir.is_dir():
            continue

        required, raw_all_imported = _scan_external_pkg_imports_pair(src_dir)
        all_imported = {_normalize_dep_name(dep) for dep in raw_all_imported}
        declared_all = _declared_dependency_names(pyproject)
        declared_ext = {dep for dep in declared_all if not dep.startswith("ditto-")}

        missing = [
            dep
            for dep in sorted(required)
            if _normalize_dep_name(dep) not in declared_ext
        ]
        unused = [dep for dep in sorted(declared_ext) if dep not in all_imported]
        if missing:
            errors.append(
                f"{pyproject.relative_to(root)}: "
                + f"missing external runtime dependencies {missing}"
            )
        if unused:
            errors.append(
                f"{pyproject.relative_to(root)}: "
                + f"unused external runtime dependencies {unused}"
            )
    return errors


def _check_version_mismatch(
    pyproject: Path,
    src_dir: Path,
    pkg_dir_name: str,
    pyproject_version: str | None,
    root: Path,
) -> list[str]:
    """Check _version.py matches pyproject.toml version."""
    if not pyproject_version:
        return []
    import_pkg = _PKG_TO_IMPORT.get(pkg_dir_name, pkg_dir_name.replace("-", "_"))
    version_file = src_dir / import_pkg / "_version.py"
    if not version_file.exists():
        return []
    for line in version_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__"):
            src_ver = line.split("=")[1].strip().strip("\"'")
            if src_ver != pyproject_version:
                msg = (
                    f"{pyproject.relative_to(root)}:"
                    f" version {pyproject_version}"
                    f" != {version_file.relative_to(root)} {src_ver}"
                )
                return [msg]
            break
    return []


def check_runtime_package_versions_removed(root: Path) -> list[str]:
    """Check package roots do not duplicate package metadata as __version__."""
    errors: list[str] = []
    for pkg_dir, pkg_name in _iter_repo_pkg_dirs(root):
        src_dir = pkg_dir / "src"
        import_pkg = _PKG_TO_IMPORT.get(pkg_name, pkg_name.replace("-", "_"))
        pkg_root = src_dir / import_pkg
        if not pkg_root.is_dir():
            continue
        version_file = pkg_root / "_version.py"
        if version_file.exists():
            errors.append(
                f"{version_file.relative_to(root)}: remove runtime _version.py; "
                + "use package metadata instead"
            )
        init_file = pkg_root / "__init__.py"
        if init_file.exists() and "__version__" in init_file.read_text(
            encoding="utf-8"
        ):
            errors.append(
                f"{init_file.relative_to(root)}: remove runtime __version__; "
                + "use package metadata instead"
            )

    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        version_files = (
            data.get("tool", {}).get("commitizen", {}).get("version_files", [])
        )
        bad_entries = [
            str(entry)
            for entry in version_files
            if "__version__" in str(entry) or "_version.py" in str(entry)
        ]
        if bad_entries:
            errors.append(
                "pyproject.toml: commitizen version_files must not manage "
                + f"runtime package versions {bad_entries}"
            )
    return errors


def check_package_metadata(root: Path) -> list[str]:
    """Check pyproject.toml deps match actual source imports."""
    errors: list[str] = []
    for pkg_dir, pkg_name in _iter_repo_pkg_dirs(root):
        pyproject = pkg_dir / "pyproject.toml"
        src_dir = pkg_dir / "src"
        if not pyproject.exists() or not src_dir.is_dir():
            continue

        actual = _scan_pkg_imports(src_dir, pkg_name)
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        declared = set(data.get("project", {}).get("dependencies", []))

        missing = actual - declared
        stale = declared - actual - {d for d in declared if not d.startswith("ditto-")}
        if missing:
            errors.append(
                f"{pyproject.relative_to(root)}: missing dependencies {sorted(missing)}"
            )
        if stale:
            errors.append(
                f"{pyproject.relative_to(root)}: stale dependencies {sorted(stale)}"
            )

        pv = data.get("project", {}).get("version")
        errors.extend(_check_version_mismatch(pyproject, src_dir, pkg_name, pv, root))
    return errors


def _check_composition_allowance_group(
    allowances: tuple[CompositionImportAllowance, ...],
    *,
    group_name: str,
    expect_registry: bool,
    root: Path,
) -> list[str]:
    """Verify every composition allowance targets an active file & used modules."""
    errors: list[str] = []
    seen_paths: set[str] = set()
    for allowance in allowances:
        if allowance.path in seen_paths:
            errors.append(f"{group_name}: duplicate allowance path {allowance.path!r}")
            continue
        seen_paths.add(allowance.path)
        is_registry = allowance.path.startswith(APPS_REGISTRY_SOURCE_PREFIX)
        if is_registry != expect_registry:
            errors.append(
                f"{group_name}: {allowance.path!r} belongs in the "
                + ("registry" if is_registry else "host")
                + " allowance list"
            )
        if not allowance.allowed_modules:
            errors.append(
                f"{group_name}: {allowance.path!r} declares empty allowed_modules"
            )
        file_path = root / allowance.path
        if not file_path.is_file():
            errors.append(
                f"{group_name}: stale allowance for missing file {allowance.path!r}"
            )
            continue
        actual_cap_imports = {
            mod
            for mod in _imported_modules_from_source(
                file_path.read_text(encoding="utf-8")
            )
            if mod.split(".")[0] in APPS_CAPABILITY_IMPORT_ROOTS
        }
        unused = sorted(allowance.allowed_modules - actual_cap_imports)
        if unused:
            errors.append(
                f"{group_name}: {allowance.path!r} has idle allowed_modules {unused}"
            )
    return errors


def check_stale_architecture_allowlists(root: Path = ROOT) -> list[str]:
    """Fail closed when any architecture allowlist entry is stale, missing, or idle."""
    errors: list[str] = []
    errors.extend(
        _check_composition_allowance_group(
            APPS_HOST_COMPOSITION_ALLOWANCES,
            group_name="APPS_HOST_COMPOSITION_ALLOWANCES",
            expect_registry=False,
            root=root,
        )
    )
    errors.extend(
        _check_composition_allowance_group(
            APPS_REGISTRY_COMPOSITION_ALLOWANCES,
            group_name="APPS_REGISTRY_COMPOSITION_ALLOWANCES",
            expect_registry=True,
            root=root,
        )
    )

    seen_analysis_paths: set[str] = set()
    for allowance in APPLICATION_ANALYSIS_WIRING_ALLOWANCES:
        if allowance.path in seen_analysis_paths:
            errors.append(
                "APPLICATION_ANALYSIS_WIRING_ALLOWANCES: duplicate path "
                + f"{allowance.path!r}"
            )
            continue
        seen_analysis_paths.add(allowance.path)
        file_path = root / allowance.path
        if not file_path.is_file():
            errors.append(
                "APPLICATION_ANALYSIS_WIRING_ALLOWANCES: stale allowance for missing "
                + f"file {allowance.path!r}"
            )
            continue
        if not _has_import(file_path.read_text(encoding="utf-8"), "ditto_analysis"):
            errors.append(
                "APPLICATION_ANALYSIS_WIRING_ALLOWANCES: idle allowance for "
                + f"{allowance.path!r} (no ditto_analysis import)"
            )

    for rel_path, exported_name, imported_from in sorted(ALLOWED_CROSS_PACKAGE_EXPORTS):
        file_path = root / rel_path
        if not file_path.is_file():
            errors.append(
                f"ALLOWED_CROSS_PACKAGE_EXPORTS: missing file {rel_path!r} "
                + f"for {exported_name!r}"
            )
            continue
        owner_package = _owner_package_for_source(file_path, root)
        if owner_package is None:
            errors.append(
                f"ALLOWED_CROSS_PACKAGE_EXPORTS: invalid source path {rel_path!r}"
            )
            continue
        tree = ast.parse(file_path.read_text(encoding="utf-8"))
        exported = _collect_literal_all_names(tree)
        cross = {
            (name, mod) for name, mod, _ in _cross_package_imports(tree, owner_package)
        }
        if not exported and _is_pure_import_export_shim(tree):
            exported = {name for name, _ in cross}
        strict_private = rel_path.startswith(STRICT_PRIVATE_CROSS_IMPORT_PREFIXES)
        still_used = (exported_name, imported_from) in cross and (
            exported_name in exported
            or (strict_private and not exported_name.startswith("_"))
        )
        if not still_used:
            errors.append(
                "ALLOWED_CROSS_PACKAGE_EXPORTS: idle exception "
                + f"({rel_path!r}, {exported_name!r}, {imported_from!r})"
            )

    return errors


def _collect(errors: list[str], new: list[str], ok_msg: str, verbose: bool) -> None:
    if new:
        errors.extend(new)
    elif verbose:
        print(ok_msg)


# ============ Route Maturity Annotations ============


# Non-initial-focus routes must declare maturity in their module docstring.
def main() -> int:
    parser = argparse.ArgumentParser(description="Architecture smell checks for Ditto")
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print verbose output including passing checks",
    )
    args = parser.parse_args()

    errors: list[str] = []

    # Check 1: Missing __init__.py
    _collect(
        errors,
        check_missing_init_py(),
        "[OK] All package directories have __init__.py",
        args.verbose,
    )

    # Check 2: src __init__.py must declare an explicit __all__
    _collect(
        errors,
        check_missing_dunder_all(ROOT),
        "[OK] All src __init__.py declare an explicit __all__",
        args.verbose,
    )

    # Check 2: Per-file checks
    errors.extend(_check_per_file())

    # Check: Cross-package re-exports
    _collect(
        errors,
        check_cross_package_exports(ROOT),
        "[OK] No cross-package re-exports found",
        args.verbose,
    )

    # Check: Runtime package __version__ removed
    _collect(
        errors,
        check_runtime_package_versions_removed(ROOT),
        "[OK] Runtime package __version__ constants are absent",
        args.verbose,
    )

    # Check: Package metadata matches source imports
    _collect(
        errors,
        check_package_metadata(ROOT),
        "[OK] Package metadata matches source imports",
        args.verbose,
    )
    _collect(
        errors,
        check_external_package_metadata(ROOT),
        "[OK] Package metadata declares external runtime imports",
        args.verbose,
    )
    _collect(
        errors,
        check_stale_architecture_allowlists(ROOT),
        "[OK] All architecture allowlist entries are active and non-idle",
        args.verbose,
    )

    if errors:
        print("\nArchitecture smell check failed:\n")
        for error in errors:
            print(f"  {error}")
        print(f"\nTotal issues: {len(errors)}")
        return 1

    print("Architecture smell check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
