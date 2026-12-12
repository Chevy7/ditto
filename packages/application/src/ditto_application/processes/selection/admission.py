"""Bind server-derived consumed selection inputs to Lake v2 watermark evidence."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import date

from ditto_application.exceptions import AppProcessError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.research_dataset_inputs import parse_lake_version_id

__all__ = [
    "FieldRequirement",
    "SelectionFieldReadiness",
    "SelectionReadinessReport",
    "assess_lake_selection_readiness",
    "missing_field",
    "observed_fields",
]


@dataclass(frozen=True, slots=True)
class FieldRequirement:
    """One consumed selection input field bound to its Lake v2 dataset identity."""

    dataset_id: str
    field: str
    snapshot_id: str
    consumer_field: str = ""


@dataclass(frozen=True, slots=True)
class SelectionFieldReadiness:
    """Readiness verdict for one required selection input field."""

    dataset_id: str
    field: str
    snapshot_id: str
    consumer_field: str = ""
    reason_codes: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        """Whether this required input field has no blocking reason codes."""
        return not self.reason_codes


@dataclass(frozen=True, slots=True)
class SelectionReadinessReport:
    """Aggregate data-readiness gate outcome for a selection run request."""

    ready: bool
    fields: tuple[SelectionFieldReadiness, ...]
    rule_version: str = "lake-v2-readiness"


def missing_field(name: str, reason: str) -> SelectionFieldReadiness:
    """Represent an unmet input requirement alongside actual field findings."""
    return SelectionFieldReadiness(
        dataset_id="",
        field=name,
        snapshot_id="",
        consumer_field=name,
        reason_codes=(reason,),
    )


def _check_dataset_watermark(
    lake_market: LakeMarketReader,
    dataset_key: str,
    snapshot_id: str,
    required_to: date,
) -> tuple[str, ...]:
    reasons: list[str] = []
    parsed = parse_lake_version_id(snapshot_id)
    effective_key = parsed[0] if parsed is not None else dataset_key
    pinned_gen = parsed[1] if parsed is not None else 0
    wm = lake_market.control_store.get_watermark(effective_key)
    if wm is None:
        reasons.append("LAKE_WATERMARK_MISSING")
        return tuple(reasons)
    if wm.status == "failed":
        reasons.append("LAKE_WATERMARK_FAILED")
    if wm.latest_business_date is None or wm.latest_business_date < required_to:
        reasons.append("LAKE_COVERAGE_INCOMPLETE")
    current_gen = max(
        lake_market.control_store.latest_generation_id(effective_key),
        wm.lake_generation_id,
    )
    if pinned_gen > 0 and current_gen < pinned_gen:
        reasons.append("LAKE_GENERATION_MISSING")
    return tuple(reasons)


def assess_lake_selection_readiness(
    *,
    lake_market: LakeMarketReader,
    data_fields: tuple[FieldRequirement, ...],
    required_from: date,
    required_to: date,
    consumed_fields: frozenset[str],
    snapshot_bindings: Mapping[str, tuple[str, frozenset[str]]],
    qualified_selection_sources: frozenset[str] = frozenset(),
) -> SelectionReadinessReport:
    """
    Validate consumed selection inputs against Lake v2 watermarks and stage bindings.

    Each consumed input binds to its stage's identity and may only be served
    by that stage's declared sources.
    """
    if required_from > required_to:
        return SelectionReadinessReport(
            ready=False,
            fields=(missing_field("window", "INVALID_REQUIRED_WINDOW"),),
        )
    bound = tuple(
        item for item in data_fields if item.consumer_field in consumed_fields
    )
    missing = [
        missing_field(name, "CONSUMER_BINDING_MISSING")
        for name in sorted(consumed_fields - {item.consumer_field for item in bound})
    ]
    declared = dict(snapshot_bindings.values())
    referenced: dict[str, set[str]] = {}
    for item in bound:
        stage = snapshot_bindings[item.consumer_field][0]
        referenced.setdefault(stage, set()).add(item.snapshot_id)
    missing.extend(
        missing_field(snapshot_id, "SNAPSHOT_UNBOUND")
        for stage, sources in declared.items()
        if sources
        for snapshot_id in sorted(
            sources
            - referenced.get(stage, set())
            - (qualified_selection_sources if stage == "selection" else frozenset())
        )
    )
    if not bound:
        fallback = (missing_field("inputs", "FIELD_EVIDENCE_MISSING"),)
        return SelectionReadinessReport(
            ready=False,
            fields=tuple(missing) or fallback,
        )

    open_days = lake_market.open_trading_dates(required_from, required_to)
    calendar_reasons: tuple[str, ...] = () if open_days else ("CALENDAR_WINDOW_EMPTY",)

    watermark_cache: dict[tuple[str, str], tuple[str, ...]] = {}
    assessed_list: list[SelectionFieldReadiness] = []
    for item in bound:
        cache_key = (item.dataset_id, item.snapshot_id)
        if cache_key not in watermark_cache:
            watermark_cache[cache_key] = _check_dataset_watermark(
                lake_market,
                item.dataset_id,
                item.snapshot_id,
                required_to,
            )
        reasons = list(watermark_cache[cache_key])
        reasons.extend(calendar_reasons)
        allowed_sources = snapshot_bindings.get(item.consumer_field, ("", frozenset()))[
            1
        ]
        if item.snapshot_id not in allowed_sources:
            reasons.append("SNAPSHOT_CONFLICT")
        assessed_list.append(
            SelectionFieldReadiness(
                dataset_id=item.dataset_id,
                field=item.field,
                snapshot_id=item.snapshot_id,
                consumer_field=item.consumer_field,
                reason_codes=tuple(dict.fromkeys(reasons)),
            )
        )

    assessed = tuple(assessed_list) + tuple(missing)
    return replace(
        SelectionReadinessReport(
            ready=all(item.ready for item in assessed),
            fields=assessed,
        )
    )


def observed_fields(
    value: object, *, prefix: str, exclude: frozenset[str] = frozenset()
) -> set[str]:
    """
    List strategy-consumed input facts for one observation.

    A null on a required input is an explicitly consumed missing value, not
    an absent observation; its binding must stay.
    """
    if not is_dataclass(value) or isinstance(value, type):
        raise AppProcessError("selection observation must be a dataclass")
    return {
        f"{prefix}.{field.name}" for field in fields(value) if field.name not in exclude
    }
