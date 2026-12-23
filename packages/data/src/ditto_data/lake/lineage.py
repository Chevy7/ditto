"""Single-authority AST-scoped dataset lineage & credibility summary builder."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

from ditto_data.catalog.lake_catalog_store import DatasetWatermarkRow
from ditto_data.lake.layout import LAKE_DATASET_SPECS, AuthorityTier

__all__ = [
    "EMERGENCY_PROVENANCE_SOURCES",
    "DataLineageSummary",
    "build_dataset_lineage_summary",
    "expand_dataset_hard_dependencies",
    "merge_data_lineage_summaries",
    "snapshot_dataset_generations",
]

EMERGENCY_PROVENANCE_SOURCES: Final[frozenset[str]] = frozenset(
    {"eltdx_emergency", "fuyao_fallback"}
)

_DEGRADED_WATERMARK_STATUSES: Final[frozenset[str]] = frozenset(
    {"degraded", "failed", "empty_suspect", "optional_skip", "pending"}
)

_CORE_CRITICALITY_TIERS: Final[frozenset[str]] = frozenset({"C0", "C1"})

_AUTHORITY_TIER_ORDER: Final[dict[AuthorityTier, int]] = {
    "statutory_exchange": 0,
    "official_macro": 1,
    "vendor_modeled": 2,
}


@dataclass(frozen=True, slots=True)
class DataLineageSummary:
    """AST-scoped data credibility and provenance summary for decision surfaces."""

    aligned_business_date: date | None
    max_lake_generation_id: int
    referenced_dataset_count: int
    authority_tiers: tuple[AuthorityTier, ...] = ()
    emergency_provenance_datasets: tuple[str, ...] = ()
    emergency_provenance_sources: tuple[str, ...] = ()
    degraded_datasets: tuple[str, ...] = ()
    has_core_degradation: bool = False
    macro_carry_forward_days: int | None = None


@dataclass(frozen=True, slots=True)
class _DatasetLineageEval:
    authority_tier: AuthorityTier | None
    business_date: date | None
    missing_business_date: bool
    generation_id: int
    macro_lag_days: int | None
    emergency_sources: tuple[str, ...]
    is_degraded: bool
    is_core_degraded: bool


def expand_dataset_hard_dependencies(
    required_datasets: Sequence[str],
) -> tuple[str, ...]:
    """Return sorted transitive ``hard_dependencies`` from ``LAKE_DATASET_SPECS``."""
    visited: set[str] = set()
    stack = [str(ds) for ds in required_datasets if ds]
    while stack:
        ds = stack.pop()
        if ds in visited:
            continue
        visited.add(ds)
        spec = LAKE_DATASET_SPECS.get(ds)
        if spec is not None:
            for dep in spec.hard_dependencies:
                if dep not in visited:
                    stack.append(dep)
    return tuple(sorted(visited))


def snapshot_dataset_generations(
    required_datasets: Sequence[str],
    watermarks: Mapping[str, DatasetWatermarkRow],
) -> tuple[tuple[str, int], ...]:
    """Snapshot sorted ``(dataset_key, lake_generation_id)`` pairs for ``Req(S)``."""
    unique_keys = sorted({str(ds) for ds in required_datasets if ds})
    return tuple(
        (
            ds,
            int(wm.lake_generation_id) if (wm := watermarks.get(ds)) is not None else 0,
        )
        for ds in unique_keys
    )


def _normalize_provenance_map(
    extra_provenance: Mapping[str, str] | Sequence[tuple[str, str]],
    req_set: frozenset[str],
) -> dict[str, str]:
    provenance_map: dict[str, str] = {}
    pairs = (
        extra_provenance.items()
        if isinstance(extra_provenance, Mapping)
        else extra_provenance
    )
    for raw_k, raw_v in pairs:
        key = str(raw_k)
        val = str(raw_v)
        if key not in req_set:
            continue
        if (
            key in provenance_map
            and provenance_map[key] in EMERGENCY_PROVENANCE_SOURCES
            and val not in EMERGENCY_PROVENANCE_SOURCES
        ):
            continue
        provenance_map[key] = val
    return provenance_map


def _evaluate_dataset_entry(
    ds: str,
    *,
    wm: DatasetWatermarkRow | None,
    as_of_date: date,
    extra_degraded: bool,
    prov_source: str | None,
    clamp_future_watermarks: bool,
) -> _DatasetLineageEval:
    spec = LAKE_DATASET_SPECS.get(ds)
    is_core = spec is None or spec.criticality_tier in _CORE_CRITICALITY_TIERS
    authority_tier = spec.authority_tier if spec is not None else None
    emergency_sources: list[str] = []
    if prov_source in EMERGENCY_PROVENANCE_SOURCES:
        emergency_sources.append(prov_source)

    if wm is None:
        return _DatasetLineageEval(
            authority_tier=authority_tier,
            business_date=None,
            missing_business_date=True,
            generation_id=0,
            macro_lag_days=None,
            emergency_sources=tuple(emergency_sources),
            is_degraded=True,
            is_core_degraded=is_core,
        )

    is_future = (
        clamp_future_watermarks
        and wm.latest_business_date is not None
        and wm.latest_business_date > as_of_date
    )
    missing_date = wm.latest_business_date is None
    eff_date = (
        None
        if wm.latest_business_date is None
        else (
            min(wm.latest_business_date, as_of_date)
            if clamp_future_watermarks
            else wm.latest_business_date
        )
    )
    macro_lag = (
        max((as_of_date - eff_date).days, 0)
        if (
            eff_date is not None
            and authority_tier == "official_macro"
            and not is_future
        )
        else None
    )
    wm_degraded = False
    if not is_future:
        if wm.source in EMERGENCY_PROVENANCE_SOURCES:
            emergency_sources.append(wm.source)
        wm_degraded = wm.status in _DEGRADED_WATERMARK_STATUSES or wm.optional_skip
    is_degraded = extra_degraded or missing_date or wm_degraded
    return _DatasetLineageEval(
        authority_tier=authority_tier,
        business_date=eff_date,
        missing_business_date=missing_date,
        generation_id=int(wm.lake_generation_id),
        macro_lag_days=macro_lag,
        emergency_sources=tuple(sorted(set(emergency_sources))),
        is_degraded=is_degraded,
        is_core_degraded=is_degraded and is_core,
    )


def build_dataset_lineage_summary(
    required_datasets: Sequence[str],
    watermarks: Mapping[str, DatasetWatermarkRow],
    *,
    as_of_date: date,
    extra_degraded_datasets: Sequence[str] = (),
    extra_provenance: Mapping[str, str] | Sequence[tuple[str, str]] = (),
    clamp_future_watermarks: bool = False,
) -> DataLineageSummary:
    """
    Build strategy-scoped data credibility and provenance summary.

    Evaluates strictly over ``required_datasets`` so unrelated lake tables never
    pollute a strategy's decision capsule. Missing or ``pending`` watermarks
    fail closed into ``degraded_datasets`` and invalidate ``aligned_business_date``.
    """
    unique_keys = sorted({str(ds) for ds in required_datasets if ds})
    req_set = frozenset(unique_keys)
    provenance_map = _normalize_provenance_map(extra_provenance, req_set)
    extra_degraded_set = {
        str(ds) for ds in extra_degraded_datasets if str(ds) in req_set
    }

    evals = [
        (
            ds,
            _evaluate_dataset_entry(
                ds,
                wm=watermarks.get(ds),
                as_of_date=as_of_date,
                extra_degraded=ds in extra_degraded_set,
                prov_source=provenance_map.get(ds),
                clamp_future_watermarks=clamp_future_watermarks,
            ),
        )
        for ds in unique_keys
    ]

    business_dates = [
        ev.business_date for _, ev in evals if ev.business_date is not None
    ]
    any_missing = any(ev.missing_business_date for _, ev in evals)
    authority_tiers = tuple(
        sorted(
            {ev.authority_tier for _, ev in evals if ev.authority_tier is not None},
            key=lambda tier: _AUTHORITY_TIER_ORDER[tier],
        )
    )
    emergency_datasets = tuple(sorted(ds for ds, ev in evals if ev.emergency_sources))
    emergency_sources = tuple(
        sorted({src for _, ev in evals for src in ev.emergency_sources})
    )
    degraded_datasets = tuple(sorted(ds for ds, ev in evals if ev.is_degraded))
    macro_lags = [ev.macro_lag_days for _, ev in evals if ev.macro_lag_days is not None]

    return DataLineageSummary(
        aligned_business_date=(
            None if (not business_dates or any_missing) else min(business_dates)
        ),
        max_lake_generation_id=max((ev.generation_id for _, ev in evals), default=0),
        referenced_dataset_count=len(unique_keys),
        authority_tiers=authority_tiers,
        emergency_provenance_datasets=emergency_datasets,
        emergency_provenance_sources=emergency_sources,
        degraded_datasets=degraded_datasets,
        has_core_degradation=any(ev.is_core_degraded for _, ev in evals),
        macro_carry_forward_days=max(macro_lags) if macro_lags else None,
    )


def merge_data_lineage_summaries(
    summaries: Sequence[DataLineageSummary],
    *,
    referenced_dataset_count: int | None = None,
) -> DataLineageSummary | None:
    """Conservatively aggregate multiple strategy-scoped lineage summaries."""
    if not summaries:
        return None
    if len(summaries) == 1 and referenced_dataset_count is None:
        return summaries[0]

    dates = [
        s.aligned_business_date
        for s in summaries
        if s.aligned_business_date is not None
    ]
    any_missing_date = any(s.aligned_business_date is None for s in summaries)
    tiers = sorted(
        {tier for s in summaries for tier in s.authority_tiers},
        key=lambda tier: _AUTHORITY_TIER_ORDER[tier],
    )
    emergency_datasets = sorted(
        {ds for s in summaries for ds in s.emergency_provenance_datasets}
    )
    emergency_sources = sorted(
        {src for s in summaries for src in s.emergency_provenance_sources}
    )
    degraded_datasets = sorted({ds for s in summaries for ds in s.degraded_datasets})
    macro_lags = [
        s.macro_carry_forward_days
        for s in summaries
        if s.macro_carry_forward_days is not None
    ]
    resolved_count = (
        referenced_dataset_count
        if referenced_dataset_count is not None
        else max(s.referenced_dataset_count for s in summaries)
    )
    return DataLineageSummary(
        aligned_business_date=(None if (any_missing_date or not dates) else min(dates)),
        max_lake_generation_id=max(s.max_lake_generation_id for s in summaries),
        referenced_dataset_count=resolved_count,
        authority_tiers=tuple(tiers),
        emergency_provenance_datasets=tuple(emergency_datasets),
        emergency_provenance_sources=tuple(emergency_sources),
        degraded_datasets=tuple(degraded_datasets),
        has_core_degradation=any(s.has_core_degradation for s in summaries),
        macro_carry_forward_days=max(macro_lags) if macro_lags else None,
    )
