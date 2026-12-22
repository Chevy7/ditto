"""Cross-wave Tier 1 / Tier 2 EOD signal gate (local-206 A1 upgraded + B20)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Protocol

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.layout import LAKE_DATASET_SPECS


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


class _StrategySpecLike(Protocol):
    @property
    def universe(self) -> _UniverseBlockLike: ...
    @property
    def alpha(self) -> _AlphaBlockLike: ...
    @property
    def regime(self) -> _RegimeBlockLike: ...


__all__ = [
    "BASE_TIER1_SIGNAL_DATASETS",
    "SignalGateDecision",
    "evaluate_cross_wave_signal_gate",
    "extract_strategy_dsl_datasets",
]

# local-206 A1 upgraded (local-211 PR-2):
# Wave 1 core market tables + Wave 2 smart_limit_list are always Tier 1
# (hard-blocking on both transient errors and permission denials).
BASE_TIER1_SIGNAL_DATASETS: Final[frozenset[str]] = frozenset(
    {
        "eq_bar_daily",
        "eq_valuation_daily",
        "etf_bar_daily",
        "idx_bar_daily",
        "eq_limit_hit_daily",
    }
)

_IDENTIFIER_RE: Final[re.Pattern[str]] = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")

# Token / column-name prefix hints mapping StrategySpec DSL expressions and
# screener filter rules onto their backing Lake v2 dataset keys.
_DSL_PREFIX_TO_DATASET: Final[tuple[tuple[str, str], ...]] = (
    ("net_amount", "eq_moneyflow_daily"),
    ("buy_elg", "eq_moneyflow_daily"),
    ("sell_elg", "eq_moneyflow_daily"),
    ("buy_lg", "eq_moneyflow_daily"),
    ("sell_lg", "eq_moneyflow_daily"),
    ("moneyflow", "eq_moneyflow_daily"),
    ("mf_", "eq_moneyflow_daily"),
    ("winner_rate", "eq_chip_distribution_daily"),
    ("chip_cost_", "eq_chip_distribution_daily"),
    ("weighted_avg_cost", "eq_chip_distribution_daily"),
    ("hist_low_price", "eq_chip_distribution_daily"),
    ("hist_high_price", "eq_chip_distribution_daily"),
    ("cost_50pct", "eq_chip_distribution_daily"),
    ("weight_avg", "eq_chip_distribution_daily"),
    ("cyq_", "eq_chip_distribution_daily"),
    ("roe_", "fin_metric_vintages"),
    ("roa_", "fin_metric_vintages"),
    ("revenue_", "fin_metric_vintages"),
    ("net_profit_", "fin_metric_vintages"),
    ("deducted_net_profit_", "fin_metric_vintages"),
    ("profit_dedt", "fin_metric_vintages"),
    ("fcff_", "fin_metric_vintages"),
    ("ocf_", "fin_metric_vintages"),
    ("op_profit_", "fin_metric_vintages"),
    ("eps_", "fin_metric_vintages"),
    ("gross_margin", "fin_metric_vintages"),
    ("net_margin", "fin_metric_vintages"),
    ("debt_to_assets", "fin_metric_vintages"),
    ("current_ratio", "fin_metric_vintages"),
    ("bps", "fin_metric_vintages"),
    ("ocfps", "fin_metric_vintages"),
    ("delayed_disclosure_flag", "fin_earnings_events"),
    ("has_non_standard_audit", "fin_earnings_events"),
    ("margin_buy", "eq_margin_daily"),
    ("short_sell", "eq_margin_daily"),
    ("is_margin_eligible", "ref_margin_eligibility_intervals"),
    ("pledge_ratio", "corp_equity_pledge_weekly"),
    ("holder_count", "corp_holder_count_events"),
    ("holder_num", "corp_holder_count_events"),
    ("limit_times", "eq_limit_hit_daily"),
    ("open_times", "eq_limit_hit_daily"),
    ("limit_turnover_amount", "eq_limit_hit_daily"),
    ("seal_order_amount", "eq_limit_hit_daily"),
    ("limit_amount", "eq_limit_hit_daily"),
    ("inst_net_buy", "eq_dragon_tiger_seat_daily"),
    ("top_list", "eq_dragon_tiger_seat_daily"),
    ("ind_net_amount", "idx_sector_moneyflow_daily"),
    ("industry_flow", "idx_sector_moneyflow_daily"),
    ("basis_rate", "fut_index_basis_daily"),
    ("futures_basis", "fut_index_basis_daily"),
    ("cn_cpi", "macro_cn_indicator_vintages"),
    ("cn_ppi", "macro_cn_indicator_vintages"),
    ("cn_pmi", "macro_cn_indicator_vintages"),
    ("cn_m2", "macro_cn_indicator_vintages"),
    ("cn_bond_yield", "rate_cn_yield_daily"),
    ("shibor", "macro_cn_indicator_vintages"),
    ("lpr_", "macro_cn_indicator_vintages"),
    ("us_bond_yield", "rate_us_yield_daily"),
    ("us_", "macro_us_indicator_vintages"),
    ("vix", "macro_us_indicator_vintages"),
    ("dxy", "macro_us_indicator_vintages"),
    ("fed_", "macro_us_indicator_vintages"),
)

_DAILY_RUN_SCAN_LIMIT: Final[int] = 40


@dataclass(frozen=True, slots=True)
class SignalGateDecision:
    """Structured Tier 1 / Tier 2 readiness decision for one target trade date."""

    can_trigger: bool
    tier1_datasets: tuple[str, ...]
    blocked_tier1_datasets: tuple[str, ...]
    degraded_tier2_datasets: tuple[str, ...]


def _infer_datasets_from_text(text: str) -> set[str]:
    inferred: set[str] = set()
    for token in _IDENTIFIER_RE.findall(text.lower()):
        for prefix, dataset_key in _DSL_PREFIX_TO_DATASET:
            if token == prefix or token.startswith(prefix):
                inferred.add(dataset_key)
                break
    return inferred


def extract_strategy_dsl_datasets(
    specs: Sequence[_StrategySpecLike],
) -> frozenset[str]:
    """Derive all Lake v2 dataset keys referenced by active StrategySpec DSLs."""
    deps: set[str] = set()
    for spec in specs:
        u = spec.universe
        if u.exclude_recent_unlock_30d:
            deps.add("corp_share_unlock_events")
        if u.exclude_recent_holder_reduce_30d:
            deps.add("corp_insider_trade_events")
        if u.exclude_recent_earnings_loss_30d or u.exclude_non_standard_audit:
            deps.add("fin_earnings_events")
        if u.asset_class == "etf":
            deps.add("etf_bar_daily")
        else:
            deps.add("eq_bar_daily")
            deps.add("eq_valuation_daily")

        for term in spec.alpha.factors:
            deps.update(_infer_datasets_from_text(term.expression))
            deps.update(_infer_datasets_from_text(term.name))
        for rule in spec.alpha.filter_rules:
            deps.update(_infer_datasets_from_text(rule.column))

        if spec.regime.macro_regime_filter != "none":
            deps.add("macro_cn_indicator_vintages")
        if spec.regime.benchmark_ma_window is not None:
            deps.add("idx_bar_daily")
    return frozenset(deps)


_CADENCE_FRESHNESS_DAYS: Final[dict[str, int]] = {
    "weekly": 14,
    "monthly": 45,
}


def _is_dataset_ready_on_date(
    *,
    dataset_key: str,
    target_date: date,
    current_wave_statuses: Mapping[str, str],
    catalog_store: LakeCatalogStore,
) -> bool:
    """
    Determine whether a Tier 1 dataset succeeded for ``target_date``.

    - Both transient failures (``failed``, ``empty_suspect``) AND permission
      denials / skips (``skipped``, ``optional_skip``) return False (hard block).
    - Morning Wave 4 pre-open refresh runs (``run.wave == "wave4"``) never
      satisfy post-close day-D readiness for non-Wave-4 datasets.
    - Weekly/monthly datasets (e.g. ``smart_holder_number``) check watermark
      health within their cadence window instead of requiring a daily run.
    """
    current_status = current_wave_statuses.get(dataset_key)
    if current_status is not None:
        return current_status in {"success", "degraded"}

    spec = LAKE_DATASET_SPECS.get(dataset_key)
    wm = catalog_store.get_watermark(dataset_key)

    if spec is not None and spec.wave in _CADENCE_FRESHNESS_DAYS:
        recent_runs = catalog_store.list_ingestion_runs(
            dataset_key=dataset_key, limit=1
        )
        if recent_runs and recent_runs[0].status in {
            "failed",
            "empty_suspect",
            "skipped",
        }:
            return False
        max_age = timedelta(days=_CADENCE_FRESHNESS_DAYS[spec.wave])
        return (
            wm is not None
            and wm.status in {"ready", "degraded"}
            and not wm.optional_skip
            and wm.latest_business_date is not None
            and wm.latest_business_date >= target_date - max_age
        )

    is_post_close_dataset = spec is not None and spec.wave != "wave4"
    # Check latest persisted ingestion run for target_date first.
    for run in catalog_store.list_ingestion_runs(
        dataset_key=dataset_key, limit=_DAILY_RUN_SCAN_LIMIT
    ):
        if run.target_date != target_date:
            continue
        if is_post_close_dataset and run.wave == "wave4":
            continue
        return run.status in {"success", "degraded"}

    # Fall back to watermark when prior writes did not pass target_date to
    # ingestion_runs (e.g. direct partition writes / bootstrap).
    return (
        wm is not None
        and wm.status in {"ready", "degraded"}
        and not wm.optional_skip
        and wm.latest_business_date is not None
        and wm.latest_business_date >= target_date
    )


def evaluate_cross_wave_signal_gate(
    *,
    target_date: date,
    catalog_store: LakeCatalogStore,
    registered_datasets: frozenset[str],
    current_wave_statuses: Mapping[str, str],
    active_strategy_datasets: frozenset[str] = frozenset(),
) -> SignalGateDecision:
    """
    Evaluate cross-wave Tier 1 hard-blocking and Tier 2 degradation disclosure.

    - Tier 1 = ``(BASE_TIER1_SIGNAL_DATASETS | active_strategy_datasets)``
      intersected with ``registered_datasets`` (plus any explicit Tier 1 outcome
      present in ``current_wave_statuses``).
    - If ANY Tier 1 dataset is missing, failed, ``empty_suspect``, or skipped
      (including permission denial) on ``target_date``, ``can_trigger=False``.
    - Non-Tier-1 (Tier 2) datasets that failed, are ``empty_suspect``, degraded,
      or skipped with degraded reason do NOT block signal emission, but are
      surfaced in ``degraded_tier2_datasets`` for explicit persistence on
      ``EodSignalPackage`` and operator alerting.
    """
    active_tier1 = sorted(
        (BASE_TIER1_SIGNAL_DATASETS & registered_datasets) | active_strategy_datasets
    )

    blocked_tier1: list[str] = []
    for ds in active_tier1:
        if not _is_dataset_ready_on_date(
            dataset_key=ds,
            target_date=target_date,
            current_wave_statuses=current_wave_statuses,
            catalog_store=catalog_store,
        ):
            blocked_tier1.append(ds)

    tier1_set = set(active_tier1)
    degraded_tier2_set: set[str] = set()

    # Any registered Tier 2 dataset that failed / empty_suspect / degraded / skipped
    for ds, st in current_wave_statuses.items():
        if ds in tier1_set or ds not in registered_datasets:
            continue
        if st in {"failed", "empty_suspect", "degraded", "skipped"}:
            degraded_tier2_set.add(ds)

    # Also include Tier 2 datasets with failed / empty_suspect / optional_skip watermark
    for wm in catalog_store.list_watermarks():
        if wm.dataset_key in tier1_set:
            continue
        if wm.dataset_key in current_wave_statuses:
            continue
        if wm.status in {"failed", "empty_suspect", "optional_skip"}:
            degraded_tier2_set.add(wm.dataset_key)

    return SignalGateDecision(
        can_trigger=len(blocked_tier1) == 0,
        tier1_datasets=tuple(active_tier1),
        blocked_tier1_datasets=tuple(blocked_tier1),
        degraded_tier2_datasets=tuple(sorted(degraded_tier2_set)),
    )
