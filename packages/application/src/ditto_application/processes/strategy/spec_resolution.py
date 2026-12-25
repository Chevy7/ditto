"""5-block StrategySpec resolution, alpha precompilation, and PIT clock cutoff."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from typing import Literal

from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_features.panel.pipeline import wrap_compile_error
from ditto_features.panel.tradable_mask import TRADABLE_MASK_COL
from ditto_kernel.query_clock import QueryClock
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.store import (
    StrategySpecStorePort,
    deserialize_strategy_spec,
)

from ditto_application.exceptions import (
    AppFieldError,
    AppNotFoundError,
    AppProcessError,
    AppValidationError,
)

__all__ = [
    "canonical_spec_hex64",
    "precompile_strategy_spec_alpha",
    "resolve_backtest_clock_cutoff",
    "resolve_strategy_spec",
]

_SHA256_HEX_LEN = 64


def canonical_spec_hex64(spec_hash: str) -> str:
    """Return a 64-character lowercase hex digest for a StrategySpec spec_hash."""
    candidate = spec_hash.rsplit(":", 1)[-1].lower()
    if len(candidate) == _SHA256_HEX_LEN and all(
        c in "0123456789abcdef" for c in candidate
    ):
        return candidate
    return hashlib.sha256(spec_hash.encode("utf-8")).hexdigest()


def resolve_backtest_clock_cutoff(
    start_date: date,
    end_date: date,
    *,
    as_of_date: date | None = None,
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
) -> tuple[QueryClock, date]:
    """Resolve PIT QueryClock and visible trading cutoff without date underflow."""
    if phase not in {"PRE_OPEN", "POST_CLOSE"}:
        raise AppValidationError(
            f"Invalid phase: {phase!r}",
            error_code="INVALID_QUERY_PHASE",
            field_errors=(
                AppFieldError(
                    pointer="/phase",
                    code="INVALID_QUERY_PHASE",
                    detail="Expected PRE_OPEN or POST_CLOSE",
                ),
            ),
        )
    if start_date > end_date:
        raise AppValidationError(
            f"日期范围无效: start_date={start_date} > end_date={end_date}",
            error_code="INVALID_DATE_RANGE",
            field_errors=(
                AppFieldError(
                    pointer="/end_date",
                    code="INVALID_DATE_RANGE",
                    detail="end_date must be on or after start_date",
                ),
            ),
        )
    effective_as_of = as_of_date or end_date
    if phase == "PRE_OPEN":
        if effective_as_of == date.min:
            raise AppValidationError(
                "as_of_date/phase cutoff cannot precede start_date",
                error_code="INVALID_DATE_RANGE",
                field_errors=(
                    AppFieldError(
                        pointer="/as_of_date",
                        code="INVALID_DATE_RANGE",
                        detail="PRE_OPEN cutoff precedes minimum representable date",
                    ),
                ),
            )
        clock = QueryClock.pre_open(effective_as_of)
        max_visible = effective_as_of - timedelta(days=1)
    else:
        clock = QueryClock.post_close(effective_as_of)
        max_visible = effective_as_of
    cutoff = min(end_date, max_visible)
    if cutoff < start_date:
        raise AppValidationError(
            "as_of_date/phase cutoff cannot precede start_date",
            error_code="INVALID_DATE_RANGE",
            field_errors=(
                AppFieldError(
                    pointer="/as_of_date",
                    code="INVALID_DATE_RANGE",
                    detail="Visible QueryClock cutoff precedes start_date",
                ),
            ),
        )
    return clock, cutoff


def resolve_strategy_spec(
    store: StrategySpecStorePort,
    *,
    strategy_id: str,
    strategy_version: int | None = None,
    strategy_spec_json: str | None = None,
    expected_spec_hash: str | None = None,
) -> StrategySpec:
    """Resolve an active/latest, version-pinned, or snapshotted 5-block StrategySpec."""
    if strategy_spec_json is not None:
        spec = deserialize_strategy_spec(strategy_spec_json)
    elif strategy_version is not None:
        if type(strategy_version) is not int or strategy_version <= 0:
            raise AppValidationError(
                "strategy_version must be a positive integer",
                error_code="INVALID_STRATEGY_VERSION",
                details={"field": "strategy_version"},
            )
        found = store.get(strategy_id, version=strategy_version)
        if found is None:
            raise AppNotFoundError(
                f"Strategy version not found: {strategy_id} v{strategy_version}",
                error_code="STRATEGY_VERSION_NOT_FOUND",
                details={
                    "strategy_id": strategy_id,
                    "strategy_version": strategy_version,
                },
            )
        spec = found
    else:
        found = store.get_active(strategy_id) or store.get(strategy_id)
        if found is None:
            raise AppNotFoundError(
                f"Strategy not found: {strategy_id}",
                error_code="STRATEGY_NOT_FOUND",
                details={"strategy_id": strategy_id},
            )
        spec = found

    if expected_spec_hash is not None and expected_spec_hash not in {
        spec.spec_hash,
        canonical_spec_hex64(spec.spec_hash),
    }:
        raise AppProcessError(
            f"Pinned strategy spec_hash mismatch for {strategy_id}: "
            f"expected {expected_spec_hash}, got {spec.spec_hash}"
        )
    return spec


def precompile_strategy_spec_alpha(
    spec: StrategySpec,
    *,
    compiler: ExpressionCompiler | None = None,
) -> None:
    """Validate and precompile a 5-block StrategySpec composite factor expression."""
    active_compiler = compiler if compiler is not None else ExpressionCompiler()
    try:
        active_compiler.get_or_compile(
            DerivedSpec(
                id=f"strategy_v3_track2.{spec.strategy_id}",
                version=spec.version,
                role=DerivedRole.FACTOR,
                materialization_profile=MaterializationProfile.SERIES,
                expression=spec.alpha.composite_expression,
            ),
            membership_column=TRADABLE_MASK_COL,
        )
    except ExpressionCompileError as exc:
        err = wrap_compile_error(exc)
        raise AppValidationError(
            str(err),
            error_code=err.error_code,
            details=err.details,
        ) from exc
