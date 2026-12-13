"""Risk — 风险管理子域（PreTrade 逐单校验 + PostTrade 组合风控扫描）。"""

from __future__ import annotations

from ditto_risk.drawdown.rules import MaxDrawdownRule, SingleLossLimitRule
from ditto_risk.exposure.rules import ConcentrationLimitRule, MarketAnomalyRule
from ditto_risk.models import (
    BenchmarkActiveWeight,
    ConcentrationMetrics,
    DrawdownMetrics,
    LaunchRiskReport,
    RiskPosition,
    StressScenario,
    TailRiskMetrics,
    build_launch_risk_report,
)
from ditto_risk.portfolio_risk import (
    MarketCapBucketThresholds,
    PortfolioConcentrationSummary,
    PortfolioExposureBar,
    PortfolioRiskSnapshotMetrics,
    PortfolioTailRiskSummary,
    PositionRiskInput,
    classify_market_cap_cny,
    compute_exposure_bars,
    compute_portfolio_concentration,
    compute_portfolio_tail_risk,
)
from ditto_risk.post_trade import (
    CompositePostTradeGuard,
    PostTradeRiskGuard,
    RiskAction,
    RiskActionType,
    RiskSeverity,
)
from ditto_risk.pre_trade import (
    BuyingPowerCheck,
    CompositePreTradeCheck,
    ConcentrationPreCheck,
    DailyTurnoverPreCheck,
    Decision,
    LotSizeCheck,
    NoShortSellCheck,
    OrderCheckResult,
    PreTradeContext,
    PreTradeRiskCheck,
    PriceValidityCheck,
)

__all__ = [
    "BenchmarkActiveWeight",
    "BuyingPowerCheck",
    "CompositePostTradeGuard",
    "CompositePreTradeCheck",
    "ConcentrationLimitRule",
    "ConcentrationMetrics",
    "ConcentrationPreCheck",
    "DailyTurnoverPreCheck",
    "Decision",
    "DrawdownMetrics",
    "LaunchRiskReport",
    "LotSizeCheck",
    "MarketAnomalyRule",
    "MarketCapBucketThresholds",
    "MaxDrawdownRule",
    "NoShortSellCheck",
    "OrderCheckResult",
    "PortfolioConcentrationSummary",
    "PortfolioExposureBar",
    "PortfolioRiskSnapshotMetrics",
    "PortfolioTailRiskSummary",
    "PositionRiskInput",
    "PostTradeRiskGuard",
    "PreTradeContext",
    "PreTradeRiskCheck",
    "PriceValidityCheck",
    "RiskAction",
    "RiskActionType",
    "RiskPosition",
    "RiskSeverity",
    "SingleLossLimitRule",
    "StressScenario",
    "TailRiskMetrics",
    "build_launch_risk_report",
    "classify_market_cap_cny",
    "compute_exposure_bars",
    "compute_portfolio_concentration",
    "compute_portfolio_tail_risk",
]
