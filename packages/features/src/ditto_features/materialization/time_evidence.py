"""Interpretation versions and row evidence of canonical derived publications."""

from collections.abc import Collection, Mapping

import polars as pl

DECISION_MEMBERSHIP_VERSION = "time-v5-decision-membership"
CANONICAL_AVAILABILITY_VERSION = "time-v4-canonical-availability"

MEMBERSHIP_EXPIRES_AT = "membership_expires_at"
REFUSED_MEMBERSHIP_INPUT = "__ditto_refused_membership_input"


def requires_membership_evidence(manifest: Mapping[str, object]) -> bool:
    """Refuse legacy canonical inputs for a new qualified computation."""
    version = manifest.get("time_semantics_version")
    if version == DECISION_MEMBERSHIP_VERSION:
        return True
    if version == CANONICAL_AVAILABILITY_VERSION:
        return False
    raise ValueError("factor requires rebuilt membership and availability evidence")


def section_availability(clock: pl.Expr) -> pl.Expr:
    """A section's clock is known after all its observed rows are clocked."""
    return pl.when(clock.null_count() == 0).then(clock.max())


def section_membership_refused(columns: Collection[str]) -> pl.Expr:
    """Refuse a complete section if any row carries unqualified lineage."""
    if REFUSED_MEMBERSHIP_INPUT in columns:
        return pl.col(REFUSED_MEMBERSHIP_INPUT).fill_null(True).any()
    return pl.lit(False)


def available_at(
    availability: pl.Expr, cutoff: pl.Expr, *, cross_section: bool
) -> pl.Expr:
    """Keep the source section usable only while its cohort remains valid."""
    if cross_section:
        expires = pl.col(MEMBERSHIP_EXPIRES_AT)
        return (availability < cutoff) & (expires.is_null() | (cutoff < expires))
    return availability <= cutoff
