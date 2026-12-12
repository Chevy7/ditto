"""Value factor definitions — valuation ratios and yields."""

from __future__ import annotations

from ditto_features.factors.spec import FactorSpec

__all__ = ["VALUES"]

VALUES: dict[str, FactorSpec] = {
    "value_ps": FactorSpec(
        id="value_ps",
        expression="fundamentals.rvps / market.close",
        dependencies=("fundamentals.rvps", "market.close"),
        description=(
            "Sales-to-Price yield (revenue per share / close; higher = cheaper)"
        ),
    ),
    "value_pcf": FactorSpec(
        id="value_pcf",
        expression="fundamentals.ocf_ttm / (market.close * fundamentals.total_shares)",
        dependencies=(
            "fundamentals.ocf_ttm",
            "market.close",
            "fundamentals.total_shares",
        ),
        description="Cash-Flow-to-Price yield (OCF TTM / market cap; higher = cheaper)",
    ),
    "value_evebitda": FactorSpec(
        id="value_evebitda",
        expression=(
            "fundamentals.ebitda / "
            "(market.close * fundamentals.total_shares "
            "+ fundamentals.total_debt - fundamentals.cash)"
        ),
        dependencies=(
            "fundamentals.ebitda",
            "market.close",
            "fundamentals.total_shares",
            "fundamentals.total_debt",
            "fundamentals.cash",
        ),
        description="EBITDA-to-EV yield (EBITDA / enterprise value; higher = cheaper)",
    ),
    "dividend_yield": FactorSpec(
        id="dividend_yield",
        expression="fundamentals.dps_ttm / market.close",
        dependencies=("fundamentals.dps_ttm", "market.close"),
        description="Trailing twelve-month dividend yield",
    ),
    "bp_ratio": FactorSpec(
        id="bp_ratio",
        expression=(
            "fundamentals.total_equity / (market.close * fundamentals.total_shares)"
        ),
        dependencies=(
            "fundamentals.total_equity",
            "market.close",
            "fundamentals.total_shares",
        ),
        description="Book-to-Price ratio (Barra BP)",
    ),
    "ep_ttm": FactorSpec(
        id="ep_ttm",
        expression=(
            "fundamentals.net_income_ttm / (market.close * fundamentals.total_shares)"
        ),
        dependencies=(
            "fundamentals.net_income_ttm",
            "market.close",
            "fundamentals.total_shares",
        ),
        description="Trailing twelve-month earnings yield",
    ),
    "ev_to_sales": FactorSpec(
        id="ev_to_sales",
        expression=(
            "fundamentals.revenue_ttm / "
            "(market.close * fundamentals.total_shares "
            "+ fundamentals.total_debt - fundamentals.cash)"
        ),
        dependencies=(
            "fundamentals.revenue_ttm",
            "market.close",
            "fundamentals.total_shares",
            "fundamentals.total_debt",
            "fundamentals.cash",
        ),
        description=(
            "Sales-to-EV yield (TTM revenue / enterprise value; higher = cheaper)"
        ),
    ),
    "pcf_ttm": FactorSpec(
        id="pcf_ttm",
        expression=(
            "fundamentals.ocf_ttm / (market.close * fundamentals.total_shares)"
        ),
        dependencies=(
            "fundamentals.ocf_ttm",
            "market.close",
            "fundamentals.total_shares",
        ),
        description="TTM cash flow yield (OCF / market cap)",
    ),
}
