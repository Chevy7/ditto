"""Shared route helpers for Factor Lab and Dual-Speed Backtest HTTP endpoints."""

from __future__ import annotations

from datetime import date
from typing import Never

from ditto_application.exceptions import AppValidationError
from ditto_application.factor_engine.pipeline import PreprocessConfig
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_kernel.query_clock import QueryClock

from ditto_apps.api.errors import UnprocessableEntityError
from ditto_apps.models.factor_lab import (
    FactorMaskConfigRequest,
    FactorPreprocessConfigRequest,
)


def to_mask_config(req: FactorMaskConfigRequest) -> TradableMaskConfig:
    """Convert API mask request DTO into application TradableMaskConfig."""
    return TradableMaskConfig(
        exclude_st=req.exclude_st,
        exclude_suspended=req.exclude_suspended,
        min_listing_days=req.min_listing_days,
        exclude_one_word_limit=req.exclude_one_word_limit,
        allowed_boards=req.allowed_boards,
        min_adv_20d=req.min_adv_20d,
        exclude_recent_unlock_30d=req.exclude_recent_unlock_30d,
        exclude_recent_holder_reduce_30d=req.exclude_recent_holder_reduce_30d,
        exclude_recent_earnings_loss_30d=req.exclude_recent_earnings_loss_30d,
    )


def to_preprocess_config(req: FactorPreprocessConfigRequest) -> PreprocessConfig:
    """Convert API preprocessing request DTO into application PreprocessConfig."""
    return PreprocessConfig(
        winsorize_mad=req.winsorize_mad,
        mad_multiplier=req.mad_multiplier,
        fill_industry_median=req.fill_industry_median,
        neutralize_industry_size=req.neutralize_industry_size,
        neutralization_mode=req.neutralization_mode,
        standardize=req.standardize,
    )


def resolve_window_clock(
    start_date: date,
    end_date: date,
    as_of_date: date | None,
) -> QueryClock:
    """Validate ``start_date <= end_date`` and build the PIT QueryClock."""
    if start_date > end_date:
        raise UnprocessableEntityError(
            "start_date must be on or before end_date",
            error_code="INVALID_DATE_RANGE",
        )
    return QueryClock.post_close(as_of_date or end_date)


def raise_factor_validation_error(exc: AppValidationError) -> Never:
    """Translate ``AppValidationError`` preserving its exact structured error_code."""
    raise UnprocessableEntityError(str(exc), error_code=exc.error_code) from exc


__all__ = [
    "raise_factor_validation_error",
    "resolve_window_clock",
    "to_mask_config",
    "to_preprocess_config",
]
