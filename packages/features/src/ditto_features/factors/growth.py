"""Growth factor definitions — revenue and earnings growth."""

from __future__ import annotations

from ditto_features.factors.spec import FactorSpec

__all__ = ["GROWTHS"]

GROWTHS: dict[str, FactorSpec] = {
    "revenue_growth": FactorSpec(
        id="revenue_growth",
        expression="fundamentals.revenue_yoy_q",
        dependencies=("fundamentals.revenue_yoy_q",),
        description=(
            "Year-over-year single-quarter revenue growth (from PIT financial_ttm)"
        ),
    ),
    "net_profit_growth": FactorSpec(
        id="net_profit_growth",
        expression="fundamentals.net_profit_yoy_q",
        dependencies=("fundamentals.net_profit_yoy_q",),
        description=(
            "Year-over-year single-quarter net profit growth (from PIT financial_ttm)"
        ),
    ),
    "op_profit_growth": FactorSpec(
        id="op_profit_growth",
        expression="fundamentals.op_profit_yoy_q",
        dependencies=("fundamentals.op_profit_yoy_q",),
        description=(
            "Year-over-year single-quarter operating profit growth "
            + "(from PIT financial_ttm)"
        ),
    ),
    "growth_stability": FactorSpec(
        id="growth_stability",
        expression="fundamentals.growth_stability_8q",
        dependencies=("fundamentals.growth_stability_8q",),
        description=(
            "8-quarter correlation of single-quarter revenue and profit growth "
            + "(from PIT financial_ttm)"
        ),
    ),
    "sustainable_growth": FactorSpec(
        id="sustainable_growth",
        expression="",
        dependencies=("roe",),
        description="Sustainable growth rate: ROE * (1 - dividend payout ratio)",
        computation_type="python",
    ),
}
