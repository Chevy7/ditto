"""Quality factor definitions — profitability and earnings quality."""

from __future__ import annotations

from ditto_features.factors.spec import FactorSpec

__all__ = ["QUALITIES"]

QUALITIES: dict[str, FactorSpec] = {
    "roa": FactorSpec(
        id="roa",
        expression="fundamentals.net_income / fundamentals.total_assets",
        dependencies=("fundamentals.net_income", "fundamentals.total_assets"),
        description="Return on Assets",
    ),
    "accruals": FactorSpec(
        id="accruals",
        expression=(
            "(fundamentals.net_income - fundamentals.ocf) / fundamentals.total_assets"
        ),
        dependencies=(
            "fundamentals.net_income",
            "fundamentals.ocf",
            "fundamentals.total_assets",
        ),
        description="Accruals ratio: (NI - OCF) / total assets (lower = better)",
    ),
    "delta_roe": FactorSpec(
        id="delta_roe",
        expression="fundamentals.roe_delta_yoy",
        dependencies=("fundamentals.roe_delta_yoy",),
        description="ROE marginal YoY change over 4 quarters (from PIT financial_ttm)",
    ),
    "roe_stability": FactorSpec(
        id="roe_stability",
        expression="fundamentals.roe_stability_8q",
        dependencies=("fundamentals.roe_stability_8q",),
        description=(
            "ROE stability: negative rolling std over 8 quarters "
            + "(from PIT financial_ttm)"
        ),
    ),
    "cash_ratio": FactorSpec(
        id="cash_ratio",
        expression="fundamentals.ocf / fundamentals.net_income",
        dependencies=("fundamentals.ocf", "fundamentals.net_income"),
        description="Cash earnings ratio: operating cash flow / net income",
    ),
    "gross_margin": FactorSpec(
        id="gross_margin",
        expression="(fundamentals.revenue - fundamentals.cogs) / fundamentals.revenue",
        dependencies=("fundamentals.revenue", "fundamentals.cogs"),
        description="Gross profit margin",
    ),
    "operating_leverage": FactorSpec(
        id="operating_leverage",
        expression="fundamentals.operating_leverage_yoy",
        dependencies=("fundamentals.operating_leverage_yoy",),
        description=(
            "Operating leverage: 4-quarter op_profit vs revenue delta "
            + "(from PIT financial_ttm)"
        ),
    ),
    "earnings_smoothness": FactorSpec(
        id="earnings_smoothness",
        expression="fundamentals.earnings_smoothness_8q",
        dependencies=("fundamentals.earnings_smoothness_8q",),
        description=(
            "Earnings smoothness: neg. 8-quarter corr of ROE vs delta ROE "
            + "(from PIT financial_ttm)"
        ),
    ),
}
