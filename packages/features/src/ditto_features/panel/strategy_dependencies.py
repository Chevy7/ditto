"""
Single-authority AST-driven strategy dataset dependency resolver.

Replaces hand-maintained regex prefix tables with deterministic expression AST
analysis (``ditto_features.expression``) resolved exclusively against the
authoritative ``schema_dictionary`` field-to-dataset registry plus explicit
``UniverseBlock`` / ``RegimeBlock`` structural switches.

Shared by:
- Per-strategy EOD signal gating (zero cross-strategy collateral blocking)
- System data-health strategy promotion attribution
- Downstream credibility provenance & generation diff attribution
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
from typing import Protocol

from ditto_features.errors import FeaturesError
from ditto_features.expression.aliases import normalize_dsl_column_name
from ditto_features.expression.analyzer import analyze_expression
from ditto_features.expression.lexer import tokenize
from ditto_features.expression.parser import ExpressionParser
from ditto_features.panel.schema_dictionary import build_field_to_dataset_map

__all__ = [
    "StrategySpecLike",
    "extract_expression_ast_datasets",
    "extract_strategies_ast_datasets",
    "extract_strategy_ast_datasets",
]


class _FactorTermLike(Protocol):
    @property
    def expression(self) -> str: ...

    @property
    def name(self) -> str: ...


class _FilterRuleLike(Protocol):
    @property
    def column(self) -> str: ...


class _AlphaBlockLike(Protocol):
    @property
    def factors(self) -> Sequence[_FactorTermLike]: ...

    @property
    def filter_rules(self) -> Sequence[_FilterRuleLike]: ...

    @property
    def composite_expression(self) -> str | None: ...


class _RegimeBlockLike(Protocol):
    @property
    def macro_regime_filter(self) -> str: ...

    @property
    def benchmark_ma_window(self) -> int | None: ...


class _UniverseBlockLike(Protocol):
    @property
    def asset_class(self) -> str: ...

    @property
    def exclude_recent_unlock_30d(self) -> bool: ...

    @property
    def exclude_recent_holder_reduce_30d(self) -> bool: ...

    @property
    def exclude_recent_earnings_loss_30d(self) -> bool: ...

    @property
    def exclude_non_standard_audit(self) -> bool: ...


class StrategySpecLike(Protocol):
    """Structural contract for a StrategySpec inspected by AST dependency resolver."""

    @property
    def universe(self) -> _UniverseBlockLike:
        """Return universe eligibility and corporate-action exclusion switches."""
        ...

    @property
    def alpha(self) -> _AlphaBlockLike:
        """Return alpha factor expressions and screener filter rules."""
        ...

    @property
    def regime(self) -> _RegimeBlockLike:
        """Return macro and benchmark regime filter switches."""
        ...


# Additional FactorPanelBuilder-materialized columns that are valid DSL targets
# (including normalized targets of LEGACY_DSL_COLUMN_ALIASES) outside the
# Factor Lab summary subset in schema_dictionary.
_SUPPLEMENTAL_PANEL_FIELD_DATASETS: dict[str, str] = {
    "eq.buy_elg_amount": "eq_moneyflow_daily",
    "eq.sell_elg_amount": "eq_moneyflow_daily",
    "eq.buy_lg_amount": "eq_moneyflow_daily",
    "eq.sell_lg_amount": "eq_moneyflow_daily",
    "eq.hist_low_price": "eq_chip_distribution_daily",
    "eq.hist_high_price": "eq_chip_distribution_daily",
    "eq.chip_cost_p05": "eq_chip_distribution_daily",
    "eq.chip_cost_p15": "eq_chip_distribution_daily",
    "eq.chip_cost_p85": "eq_chip_distribution_daily",
    "eq.chip_cost_p95": "eq_chip_distribution_daily",
    "eq.short_sell_balance": "eq_margin_daily",
    "eq.margin_buy_amount": "eq_margin_daily",
    "eq.short_sell_volume": "eq_margin_daily",
    "eq.is_margin_eligible": "ref_margin_eligibility_intervals",
    "fut.annualized_basis_rate": "fut_index_basis_daily",
}


@lru_cache(maxsize=1)
def _schema_lookup_tables() -> tuple[dict[str, str], dict[str, str]]:
    """Build ``(canonical_field -> dataset, unique_bare_column -> dataset)``."""
    canonical = {**_SUPPLEMENTAL_PANEL_FIELD_DATASETS, **build_field_to_dataset_map()}
    bare_candidates: dict[str, set[str]] = {}
    for field_name, dataset_key in canonical.items():
        if "." in field_name:
            _, bare = field_name.split(".", maxsplit=1)
            bare_candidates.setdefault(bare, set()).add(dataset_key)
    unique_bare = {
        bare: next(iter(ds_set))
        for bare, ds_set in bare_candidates.items()
        if len(ds_set) == 1
    }
    return canonical, unique_bare


def _resolve_field_dataset(
    raw_ref: str,
    *,
    asset_class: str,
) -> str | None:
    """Resolve one normalized AST column/identifier reference to a lake dataset."""
    trimmed = raw_ref.strip()
    if not trimmed:
        return None
    canonical_map, unique_bare_map = _schema_lookup_tables()
    normalized = normalize_dsl_column_name(trimmed)
    direct = canonical_map.get(normalized)
    if direct is not None:
        return direct
    if "." not in normalized:
        default_ns = (
            "etf" if asset_class == "etf" else ("cb" if asset_class == "cb" else "eq")
        )
        scoped = normalize_dsl_column_name(f"{default_ns}.{normalized}")
        scoped_hit = canonical_map.get(scoped)
        if scoped_hit is not None:
            return scoped_hit
        return unique_bare_map.get(normalized)
    return None


def extract_expression_ast_datasets(
    expression: str,
    *,
    asset_class: str = "stock",
) -> frozenset[str]:
    """Parse a single DSL expression via AST and map references to lake datasets."""
    trimmed = expression.strip()
    if not trimmed:
        return frozenset()
    try:
        tokens = tokenize(trimmed)
        ast_node = ExpressionParser(tokens, trimmed).parse()
        analysis = analyze_expression(ast_node)
    except FeaturesError:
        resolved = _resolve_field_dataset(trimmed, asset_class=asset_class)
        return frozenset({resolved}) if resolved is not None else frozenset()

    datasets: set[str] = set()
    for ref in analysis.dependencies:
        dataset_key = _resolve_field_dataset(ref, asset_class=asset_class)
        if dataset_key is not None:
            datasets.add(dataset_key)
    return frozenset(datasets)


def _extract_universe_and_regime_datasets(
    spec: StrategySpecLike, *, asset_class: str
) -> set[str]:
    """Derive structural datasets required by universe switches and regime filters."""
    deps: set[str] = (
        {"etf_bar_daily"}
        if asset_class == "etf"
        else (
            {"cb_bar_daily"}
            if asset_class == "cb"
            else {"eq_bar_daily", "eq_valuation_daily"}
        )
    )
    universe = spec.universe
    if universe.exclude_recent_unlock_30d:
        deps.add("corp_share_unlock_events")
    if universe.exclude_recent_holder_reduce_30d:
        deps.add("corp_insider_trade_events")
    if universe.exclude_recent_earnings_loss_30d or universe.exclude_non_standard_audit:
        deps.add("fin_earnings_events")
    if spec.regime.macro_regime_filter != "none":
        deps.add("macro_cn_indicator_vintages")
        deps.add("idx_valuation_daily")
        deps.add("rate_cn_yield_daily")
    if (
        spec.regime.benchmark_ma_window is not None
        or spec.regime.macro_regime_filter == "risk_on_only"
    ):
        deps.add("idx_bar_daily")
    return deps


def extract_strategy_ast_datasets(spec: StrategySpecLike) -> frozenset[str]:
    """Derive exact physical lake datasets required by one ``StrategySpec`` via AST."""
    asset_class = str(spec.universe.asset_class or "stock")
    deps = _extract_universe_and_regime_datasets(spec, asset_class=asset_class)

    for term in spec.alpha.factors:
        deps.update(
            extract_expression_ast_datasets(term.expression, asset_class=asset_class)
        )
    composite_expr = getattr(spec.alpha, "composite_expression", None)
    if isinstance(composite_expr, str) and composite_expr.strip():
        deps.update(
            extract_expression_ast_datasets(composite_expr, asset_class=asset_class)
        )
    for rule in spec.alpha.filter_rules:
        resolved = _resolve_field_dataset(rule.column, asset_class=asset_class)
        if resolved is not None:
            deps.add(resolved)

    return frozenset(deps)


def extract_strategies_ast_datasets(
    specs: Sequence[StrategySpecLike],
) -> frozenset[str]:
    """Return union of AST-resolved physical lake datasets across active strategies."""
    deps: set[str] = set()
    for spec in specs:
        deps.update(extract_strategy_ast_datasets(spec))
    return frozenset(deps)
