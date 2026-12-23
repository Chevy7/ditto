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
    "snapshot_dataset_generations",
]

EMERGENCY_PROVENANCE_SOURCES: Final[frozenset[str]] = frozenset(
    {"eltdx_emergency", "fuyao_fallback"}
)

_DEGRADED_WATERMARK_STATUSES: Final[frozenset[str]] = frozenset(
    {"degraded", "failed", "empty_suspect", "optional_skip"}
)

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
    degraded_datasets: tuple[str, ...] = ()
    macro_carry_forward_days: int | None = None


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


def build_dataset_lineage_summary(
    required_datasets: Sequence[str],
    watermarks: Mapping[str, DatasetWatermarkRow],
    *,
    as_of_date: date,
    extra_degraded_datasets: Sequence[str] = (),
    extra_provenance: Mapping[str, str] | Sequence[tuple[str, str]] = (),
) -> DataLineageSummary:
    """
    Build strategy-scoped data credibility and provenance summary.

    Evaluates strictly over ``required_datasets`` (for example,
    ``extract_strategy_ast_datasets(spec)``) so unrelated lake tables never
    pollute a strategy's decision capsule.
    """
    unique_keys = sorted({str(ds) for ds in required_datasets if ds})
    req_set = frozenset(unique_keys)
    provenance_map: dict[str, str] = (
        {str(k): str(v) for k, v in extra_provenance.items()}
        if isinstance(extra_provenance, Mapping)
        else {str(k): str(v) for k, v in extra_provenance}
    )
    extra_degraded_in_scope = {
        str(ds) for ds in extra_degraded_datasets if str(ds) in req_set
    }

    business_dates: list[date] = []
    max_gen_id = 0
    authority_tiers: set[AuthorityTier] = set()
    emergency_datasets: set[str] = set()
    degraded_datasets: set[str] = set(extra_degraded_in_scope)
    macro_lag_days: list[int] = []

    for ds in unique_keys:
        spec = LAKE_DATASET_SPECS.get(ds)
        wm = watermarks.get(ds)
        if spec is not None:
            authority_tiers.add(spec.authority_tier)

        if wm is not None:
            if wm.latest_business_date is not None:
                business_dates.append(wm.latest_business_date)
                if spec is not None and spec.authority_tier == "official_macro":
                    macro_lag_days.append(
                        max((as_of_date - wm.latest_business_date).days, 0)
                    )
            if wm.lake_generation_id > max_gen_id:
                max_gen_id = int(wm.lake_generation_id)
            if wm.source in EMERGENCY_PROVENANCE_SOURCES:
                emergency_datasets.add(ds)
            if wm.status in _DEGRADED_WATERMARK_STATUSES or wm.optional_skip:
                degraded_datasets.add(ds)

        prov_source = provenance_map.get(ds)
        if prov_source in EMERGENCY_PROVENANCE_SOURCES:
            emergency_datasets.add(ds)

    ordered_tiers = tuple(
        sorted(authority_tiers, key=lambda tier: _AUTHORITY_TIER_ORDER[tier])
    )
    aligned_date = min(business_dates) if business_dates else None
    macro_carry_forward = max(macro_lag_days) if macro_lag_days else None

    return DataLineageSummary(
        aligned_business_date=aligned_date,
        max_lake_generation_id=max_gen_id,
        referenced_dataset_count=len(unique_keys),
        authority_tiers=ordered_tiers,
        emergency_provenance_datasets=tuple(sorted(emergency_datasets)),
        degraded_datasets=tuple(sorted(degraded_datasets)),
        macro_carry_forward_days=macro_carry_forward,
    )
