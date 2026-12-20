"""Shared HTTP DTO -> Application input mappers for Strategy v3 & Screener v2."""

from __future__ import annotations

from ditto_application.processes.strategy.inputs import (
    AlphaFactorInput,
    AlphaRankingInput,
    ScreenerFilterRuleInput,
    UniverseMaskInput,
)

from ditto_apps.models.strategy_v3 import (
    AlphaRankingBlockRequest,
    UniverseMaskBlockRequest,
)

__all__ = [
    "to_alpha_input",
    "to_universe_input",
]


def to_universe_input(body: UniverseMaskBlockRequest) -> UniverseMaskInput:
    """Convert Block 1 HTTP request payload into Application input DTO."""
    return UniverseMaskInput(
        asset_class=body.asset_class,
        universe_id=body.universe_id,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        exclude_st=body.exclude_st,
        exclude_suspended=body.exclude_suspended,
        min_listing_days=body.min_listing_days,
        exclude_one_word_limit=body.exclude_one_word_limit,
        allowed_boards=(
            tuple(body.allowed_boards) if body.allowed_boards is not None else None
        ),
        min_adv_20d=body.min_adv_20d,
        exclude_recent_unlock_30d=body.exclude_recent_unlock_30d,
        exclude_recent_holder_reduce_30d=body.exclude_recent_holder_reduce_30d,
        exclude_recent_earnings_loss_30d=body.exclude_recent_earnings_loss_30d,
        min_market_cap=body.min_market_cap,
        max_market_cap=body.max_market_cap,
    )


def to_alpha_input(body: AlphaRankingBlockRequest) -> AlphaRankingInput:
    """Convert Block 2 HTTP request payload into Application input DTO."""
    return AlphaRankingInput(
        factors=tuple(
            AlphaFactorInput(
                name=f.name,
                expression=f.expression,
                weight=f.weight,
                direction=f.direction,
            )
            for f in body.factors
        ),
        composite_expression=body.composite_expression,
        combine_method=body.combine_method,
        holding_period=body.holding_period,
        winsorize_mad=body.winsorize_mad,
        standardize=body.standardize,
        neutralize_industry=body.neutralize_industry,
        neutralize_size=body.neutralize_size,
        top_k=body.top_k,
        filter_rules=tuple(
            ScreenerFilterRuleInput(
                column=r.column,
                operator=r.operator,
                threshold=r.threshold,
                label=r.label,
            )
            for r in (body.filter_rules or ())
        ),
    )
