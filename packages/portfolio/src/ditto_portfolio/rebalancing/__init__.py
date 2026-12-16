"""
Portfolio — 组合管理模块.

提供权重分配（WeightAllocator）、约束检查（ConstraintChecker）和策略对比（StrategyComparisonReport），
通过 AllocationStage / ConstraintStage 适配为 DecisionStage Protocol。
"""

from ditto_portfolio.rebalancing.allocation import (
    AllocationStage,
    EqualWeightAllocator,
    InverseVolAllocator,
    ScoreWeightAllocator,
    WeightAllocator,
)
from ditto_portfolio.rebalancing.comparison import (
    MetricsDelta,
    StrategyComparisonReport,
    compare_reports,
)
from ditto_portfolio.rebalancing.constraints import (
    Constraint,
    ConstraintAdjustment,
    ConstraintChecker,
    ConstraintStage,
    IndustryMaxWeightConstraint,
    LiquidityConstraint,
    MaxPositionsConstraint,
    MaxTurnoverConstraint,
    MaxWeightConstraint,
    MinWeightConstraint,
    TradabilityConstraint,
)
from ditto_portfolio.rebalancing.optimization import (
    CovarianceProvider,
    DiagonalVolCovariance,
    MeanVarianceAllocator,
)
from ditto_portfolio.rebalancing.report_views import (
    AggregatedTradeStatsView,
    AlphaStatsView,
    BacktestReportView,
)
from ditto_portfolio.rebalancing.turnover_optimizer import (
    TurnoverOptimizationInput,
    TurnoverOptimizationOutput,
    estimate_causal_covariance,
    solve_turnover_penalized_weights,
)

__all__ = [
    "AggregatedTradeStatsView",
    "AllocationStage",
    "AlphaStatsView",
    "BacktestReportView",
    "Constraint",
    "ConstraintAdjustment",
    "ConstraintChecker",
    "ConstraintStage",
    "CovarianceProvider",
    "DiagonalVolCovariance",
    "EqualWeightAllocator",
    "IndustryMaxWeightConstraint",
    "InverseVolAllocator",
    "LiquidityConstraint",
    "MaxPositionsConstraint",
    "MaxTurnoverConstraint",
    "MaxWeightConstraint",
    "MeanVarianceAllocator",
    "MetricsDelta",
    "MinWeightConstraint",
    "ScoreWeightAllocator",
    "StrategyComparisonReport",
    "TradabilityConstraint",
    "TurnoverOptimizationInput",
    "TurnoverOptimizationOutput",
    "WeightAllocator",
    "compare_reports",
    "estimate_causal_covariance",
    "solve_turnover_penalized_weights",
]
