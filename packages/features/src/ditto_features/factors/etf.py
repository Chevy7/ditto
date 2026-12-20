"""Built-in ETF and industry flow factor specs."""

from __future__ import annotations

from ditto_features.factors.spec import FactorSpec

__all__ = ["ETF_FACTORS"]

ETF_FACTORS: dict[str, FactorSpec] = {
    "etf_slope_r2_momentum_20d": FactorSpec(
        id="etf_slope_r2_momentum_20d",
        expression="ts_slope(log(etf.close), 20) * ts_r2(log(etf.close), 20)",
        dependencies=("etf.close",),
        description="20-day ETF log-price OLS slope times R-squared trend quality",
        price_adjustment="qfq",
    ),
    "etf_slope_r2_momentum_60d": FactorSpec(
        id="etf_slope_r2_momentum_60d",
        expression="ts_slope(log(etf.close), 60) * ts_r2(log(etf.close), 60)",
        dependencies=("etf.close",),
        description="60-day ETF log-price OLS slope times R-squared trend quality",
        price_adjustment="qfq",
    ),
    "etf_inv_vol_20d": FactorSpec(
        id="etf_inv_vol_20d",
        expression="1 / (ts_std(ts_pct_change(etf.close, 1), 20) + 1e-6)",
        dependencies=("etf.close",),
        description="20-day ETF inverse daily return volatility",
        price_adjustment="qfq",
    ),
    "etf_premium_discount": FactorSpec(
        id="etf_premium_discount",
        expression="coalesce(etf.nav_premium_rate, etf.lagged_premium_rate)",
        dependencies=("etf.nav_premium_rate", "etf.lagged_premium_rate"),
        description="ETF secondary-market premium/discount rate (QDII lagged fallback)",
    ),
    "etf_share_flow_accel_5d": FactorSpec(
        id="etf_share_flow_accel_5d",
        expression=(
            "base = ts_mean(etf.fund_shares, 20) + 1e-6; "
            "(ts_mean(etf.share_change_1d, 5) - ts_mean(etf.share_change_1d, 20))"
            " / base"
        ),
        dependencies=("etf.share_change_1d", "etf.fund_shares"),
        description="5-day vs 20-day ETF share creation/redemption acceleration ratio",
    ),
    "industry_flow_strength_5d": FactorSpec(
        id="industry_flow_strength_5d",
        expression="ts_mean(eq.industry_net_amount, 5)",
        dependencies=("eq.industry_net_amount",),
        description="5-day Shenwan industry net capital inflow strength",
    ),
}
