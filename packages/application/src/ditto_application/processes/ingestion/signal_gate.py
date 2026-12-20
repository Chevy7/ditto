"""Cross-wave Tier 1 / Tier 2 EOD signal gate (local-206 A1 upgraded + B20)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.state.control_store import StateControlStore
from ditto_strategy.spec_v3.models import StrategySpecV3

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
        "equity_daily",
        "equity_daily_basic",
        "etf_daily",
        "index_daily",
        "smart_limit_list",
    }
)

_IDENTIFIER_RE: Final[re.Pattern[str]] = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")

# Token / column-name prefix hints mapping StrategySpecV3 DSL expressions and
# screener filter rules onto their backing Lake v2 dataset keys.
_DSL_PREFIX_TO_DATASET: Final[tuple[tuple[str, str], ...]] = (
    ("net_amount", "equity_moneyflow"),
    ("buy_elg", "equity_moneyflow"),
    ("sell_elg", "equity_moneyflow"),
    ("buy_lg", "equity_moneyflow"),
    ("sell_lg", "equity_moneyflow"),
    ("moneyflow", "equity_moneyflow"),
    ("mf_", "equity_moneyflow"),
    ("winner_rate", "equity_cyq_perf"),
    ("cost_50pct", "equity_cyq_perf"),
    ("weight_avg", "equity_cyq_perf"),
    ("cyq_", "equity_cyq_perf"),
    ("roe_", "equity_financial_ttm"),
    ("roa_", "equity_financial_ttm"),
    ("revenue_", "equity_financial_ttm"),
    ("net_profit_", "equity_financial_ttm"),
    ("profit_dedt", "equity_financial_ttm"),
    ("fcff_", "equity_financial_ttm"),
    ("ocf_", "equity_financial_ttm"),
    ("op_profit_", "equity_financial_ttm"),
    ("eps_", "equity_financial_ttm"),
    ("gross_margin", "equity_financial_ttm"),
    ("net_margin", "equity_financial_ttm"),
    ("debt_to_assets", "equity_financial_ttm"),
    ("current_ratio", "equity_financial_ttm"),
    ("bps", "equity_financial_ttm"),
    ("ocfps", "equity_financial_ttm"),
    ("delayed_disclosure_flag", "equity_earnings_events"),
    ("has_non_standard_audit", "equity_earnings_events"),
    ("margin_buy", "smart_pledge_margin"),
    ("short_sell", "smart_pledge_margin"),
    ("pledge_ratio", "smart_pledge_margin"),
    ("holder_num", "smart_holder_number"),
    ("limit_times", "smart_limit_list"),
    ("open_times", "smart_limit_list"),
    ("limit_amount", "smart_limit_list"),
    ("inst_net_buy", "smart_top_list_inst"),
    ("top_list", "smart_top_list_inst"),
    ("ind_net_amount", "smart_industry_flow"),
    ("industry_flow", "smart_industry_flow"),
    ("basis_rate", "index_futures_basis"),
    ("futures_basis", "index_futures_basis"),
    ("cn_cpi", "macro_cn_macro"),
    ("cn_ppi", "macro_cn_macro"),
    ("cn_pmi", "macro_cn_macro"),
    ("cn_m2", "macro_cn_macro"),
    ("cn_bond_yield", "macro_cn_macro"),
    ("shibor", "macro_cn_macro"),
    ("lpr_", "macro_cn_macro"),
    ("us_", "macro_us_fred"),
    ("vix", "macro_us_fred"),
    ("dxy", "macro_us_fred"),
    ("fed_", "macro_us_fred"),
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
    specs: Sequence[StrategySpecV3],
) -> frozenset[str]:
    """Derive all Lake v2 dataset keys referenced by active StrategySpecV3 DSLs."""
    deps: set[str] = set()
    for spec in specs:
        u = spec.universe
        if u.exclude_recent_unlock_30d:
            deps.add("smart_share_float")
        if u.exclude_recent_holder_reduce_30d:
            deps.add("smart_holder_trade")
        if u.exclude_recent_earnings_loss_30d or u.exclude_non_standard_audit:
            deps.add("equity_earnings_events")
        if u.asset_class == "etf":
            deps.add("etf_daily")
        else:
            deps.add("equity_daily")
            deps.add("equity_daily_basic")

        for term in spec.alpha.factors:
            deps.update(_infer_datasets_from_text(term.expression))
            deps.update(_infer_datasets_from_text(term.name))
        for rule in spec.alpha.filter_rules:
            deps.update(_infer_datasets_from_text(rule.column))

        if spec.regime.macro_regime_filter != "none":
            deps.add("macro_cn_macro")
        if spec.regime.benchmark_ma_window is not None:
            deps.add("index_daily")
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
    control_store: StateControlStore,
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
    wm = control_store.get_watermark(dataset_key)

    if spec is not None and spec.wave in _CADENCE_FRESHNESS_DAYS:
        recent_runs = control_store.list_ingestion_runs(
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
    for run in control_store.list_ingestion_runs(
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
    control_store: StateControlStore,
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
      ``EodSignalPackageV3`` and operator alerting.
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
            control_store=control_store,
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
    for wm in control_store.list_watermarks():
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
