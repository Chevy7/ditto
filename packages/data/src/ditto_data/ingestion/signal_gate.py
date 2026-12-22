"""Cross-wave & per-strategy EOD signal gate (zero cross-strategy collateral)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Literal

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.layout import LAKE_DATASET_SPECS

__all__ = [
    "BASE_TIER1_SIGNAL_DATASETS",
    "C0_CORE_DATASETS_BY_ASSET_CLASS",
    "PerStrategyGateDecision",
    "SignalGateDecision",
    "StrategyDatasetRequirement",
    "StrategyGateStatus",
    "evaluate_cross_wave_signal_gate",
    "evaluate_per_strategy_signal_gate",
]

type StrategyGateStatus = Literal["emitted", "held_pending_recovery", "blocked_c0"]

# Core Wave 1 market tables + Wave 2 limit-hit list for aggregate signal gate.
BASE_TIER1_SIGNAL_DATASETS: Final[frozenset[str]] = frozenset(
    {
        "eq_bar_daily",
        "eq_valuation_daily",
        "etf_bar_daily",
        "idx_bar_daily",
        "eq_limit_hit_daily",
    }
)

# Minimum C0 core bars required by asset class for per-strategy gating.
C0_CORE_DATASETS_BY_ASSET_CLASS: Final[dict[str, frozenset[str]]] = {
    "stock": frozenset({"eq_bar_daily"}),
    "etf": frozenset({"etf_bar_daily"}),
    "index": frozenset({"idx_bar_daily"}),
}

_DAILY_RUN_SCAN_LIMIT: Final[int] = 40
_CADENCE_FRESHNESS_DAYS: Final[dict[str, int]] = {
    "weekly": 14,
    "monthly": 45,
}


@dataclass(frozen=True, slots=True)
class SignalGateDecision:
    """Structured aggregate Tier 1 / Tier 2 readiness decision for one trade date."""

    can_trigger: bool
    tier1_datasets: tuple[str, ...]
    blocked_tier1_datasets: tuple[str, ...]
    degraded_tier2_datasets: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class StrategyDatasetRequirement:
    """AST-resolved dataset requirement vector for one active strategy."""

    strategy_id: str
    strategy_name: str
    asset_class: str
    required_datasets: frozenset[str]


@dataclass(frozen=True, slots=True)
class PerStrategyGateDecision:
    """Independent per-strategy EOD signal readiness verdict."""

    strategy_id: str
    strategy_name: str
    asset_class: str
    status: StrategyGateStatus
    required_datasets: tuple[str, ...]
    blocked_by_datasets: tuple[str, ...]
    degraded_datasets: tuple[str, ...]


def _is_dataset_ready_on_date(
    *,
    dataset_key: str,
    target_date: date,
    current_wave_statuses: Mapping[str, str],
    catalog_store: LakeCatalogStore,
) -> bool:
    """
    Determine whether a required dataset succeeded for ``target_date``.

    - Both transient failures (``failed``, ``empty_suspect``) AND permission
      denials / skips (``skipped``, ``optional_skip``) return False (hard block).
    - Morning Wave 4 pre-open refresh runs (``run.wave == "wave4"``) never
      satisfy post-close day-D readiness for non-Wave-4 datasets.
    - Weekly/monthly datasets check watermark health within their cadence window
      instead of requiring a daily run.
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
    for run in catalog_store.list_ingestion_runs(
        dataset_key=dataset_key, limit=_DAILY_RUN_SCAN_LIMIT
    ):
        if run.target_date != target_date:
            continue
        if is_post_close_dataset and run.wave == "wave4":
            continue
        return run.status in {"success", "degraded"}

    return (
        wm is not None
        and wm.status in {"ready", "degraded"}
        and not wm.optional_skip
        and wm.latest_business_date is not None
        and wm.latest_business_date >= target_date
    )


def _collect_degraded_datasets(
    *,
    excluded_datasets: frozenset[str],
    registered_datasets: frozenset[str],
    current_wave_statuses: Mapping[str, str],
    catalog_store: LakeCatalogStore,
) -> tuple[str, ...]:
    degraded: set[str] = set()
    for ds, st in current_wave_statuses.items():
        if ds in excluded_datasets or ds not in registered_datasets:
            continue
        if st in {"failed", "empty_suspect", "degraded", "skipped"}:
            degraded.add(ds)

    for wm in catalog_store.list_watermarks():
        if wm.dataset_key in excluded_datasets:
            continue
        if wm.dataset_key in current_wave_statuses:
            continue
        if wm.status in {"failed", "empty_suspect", "optional_skip", "degraded"}:
            degraded.add(wm.dataset_key)
    return tuple(sorted(degraded))


def evaluate_cross_wave_signal_gate(
    *,
    target_date: date,
    catalog_store: LakeCatalogStore,
    registered_datasets: frozenset[str],
    current_wave_statuses: Mapping[str, str],
    active_strategy_datasets: frozenset[str] = frozenset(),
) -> SignalGateDecision:
    """
    Evaluate aggregate cross-wave Tier 1 hard-blocking and Tier 2 disclosure.

    - Tier 1 = ``(BASE_TIER1_SIGNAL_DATASETS & registered_datasets)`` union
      ``active_strategy_datasets``.
    - Any missing/failed/skipped Tier 1 dataset blocks aggregate triggering.
    - Non-Tier-1 degraded/failed datasets do not block; they are disclosed in
      ``degraded_tier2_datasets``.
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

    degraded_tier2 = _collect_degraded_datasets(
        excluded_datasets=frozenset(active_tier1),
        registered_datasets=registered_datasets,
        current_wave_statuses=current_wave_statuses,
        catalog_store=catalog_store,
    )

    return SignalGateDecision(
        can_trigger=len(blocked_tier1) == 0,
        tier1_datasets=tuple(active_tier1),
        blocked_tier1_datasets=tuple(blocked_tier1),
        degraded_tier2_datasets=degraded_tier2,
    )


def evaluate_per_strategy_signal_gate(
    *,
    target_date: date,
    catalog_store: LakeCatalogStore,
    registered_datasets: frozenset[str],
    current_wave_statuses: Mapping[str, str],
    strategy_requirements: Sequence[StrategyDatasetRequirement],
) -> tuple[PerStrategyGateDecision, ...]:
    """
    Evaluate independent per-strategy EOD signal readiness (zero collateral).

    For each strategy ``S_k``:
    - ``Req(S_k) = C0_Core(S_k.asset_class) | S_k.required_datasets``
      (filtered to datasets that are either explicitly required by ``S_k`` or
      registered in the scheduler).
    - If any ``C0`` dataset in ``Req(S_k)`` is not ready -> ``blocked_c0``.
    - Else if any non-``C0`` dataset in ``Req(S_k)`` is not ready ->
      ``held_pending_recovery`` (with exact ``blocked_by_datasets``).
    - Else -> ``emitted`` (even when unrelated ``C2/C3`` datasets failed).
    """
    watermarks_by_key = {wm.dataset_key: wm for wm in catalog_store.list_watermarks()}
    decisions: list[PerStrategyGateDecision] = []
    for req in strategy_requirements:
        c0_core = C0_CORE_DATASETS_BY_ASSET_CLASS.get(
            req.asset_class, frozenset({"eq_bar_daily"})
        )
        effective_required = sorted(
            (c0_core & registered_datasets) | req.required_datasets
        )
        blocked: list[str] = []
        blocked_has_c0 = False
        degraded_required: set[str] = set()
        for ds in effective_required:
            if not _is_dataset_ready_on_date(
                dataset_key=ds,
                target_date=target_date,
                current_wave_statuses=current_wave_statuses,
                catalog_store=catalog_store,
            ):
                blocked.append(ds)
                spec = LAKE_DATASET_SPECS.get(ds)
                if spec is not None and spec.criticality_tier == "C0":
                    blocked_has_c0 = True
                continue
            cur_st = current_wave_statuses.get(ds)
            wm = watermarks_by_key.get(ds)
            if cur_st == "degraded" or (
                wm is not None
                and (
                    wm.status == "degraded"
                    or wm.source in {"eltdx_emergency", "fuyao_fallback"}
                )
            ):
                degraded_required.add(ds)

        if blocked_has_c0:
            status: StrategyGateStatus = "blocked_c0"
        elif blocked:
            status = "held_pending_recovery"
        else:
            status = "emitted"

        ambient_degraded = _collect_degraded_datasets(
            excluded_datasets=frozenset(effective_required),
            registered_datasets=registered_datasets,
            current_wave_statuses=current_wave_statuses,
            catalog_store=catalog_store,
        )
        combined_degraded = tuple(sorted(set(ambient_degraded) | degraded_required))
        decisions.append(
            PerStrategyGateDecision(
                strategy_id=req.strategy_id,
                strategy_name=req.strategy_name,
                asset_class=req.asset_class,
                status=status,
                required_datasets=tuple(effective_required),
                blocked_by_datasets=tuple(blocked),
                degraded_datasets=combined_degraded,
            )
        )
    return tuple(decisions)
