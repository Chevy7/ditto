"""Internal orthogonal temporal-topology alignment modules for ``LakeQueryService``."""

from __future__ import annotations

from ditto_data.lake._align.common import (
    CN_INDEX_MARKETS,
    OPEN_ENDED_SENTINEL,
    AlignmentContext,
    financial_effective_ann_expr,
    validate_spine_and_clock,
)
from ditto_data.lake._align.events import align_events_to_spine, prepare_active_events
from ditto_data.lake._align.grid import align_grid_to_spine
from ditto_data.lake._align.intervals import align_intervals_to_spine
from ditto_data.lake._align.loader import (
    AlignmentLoadRequest,
    load_raw_for_alignment,
    resolve_alignment_load_bounds,
    resolve_cold_projection,
)
from ditto_data.lake._align.vintages import (
    align_macro_vintages_to_spine,
    align_vintages_to_spine,
)

__all__ = [
    "CN_INDEX_MARKETS",
    "OPEN_ENDED_SENTINEL",
    "AlignmentContext",
    "AlignmentLoadRequest",
    "align_events_to_spine",
    "align_grid_to_spine",
    "align_intervals_to_spine",
    "align_macro_vintages_to_spine",
    "align_vintages_to_spine",
    "financial_effective_ann_expr",
    "load_raw_for_alignment",
    "prepare_active_events",
    "resolve_alignment_load_bounds",
    "resolve_cold_projection",
    "validate_spine_and_clock",
]
