"""
Alpha — 策略决策层（因子 Alpha 生成）.

公共 API:
- StrategyPipeline, StrategyRun, TargetPortfolio, StrategyContext
- StrategyInputBundle, DecisionStage

其余类型请直接从叶模块导入。
"""

from ditto_strategy.alpha.context import StrategyContext
from ditto_strategy.alpha.models import StrategyRun, TargetPortfolio
from ditto_strategy.alpha.pipeline import StrategyInputBundle, StrategyPipeline
from ditto_strategy.alpha.protocols import DecisionStage

__all__ = [
    "DecisionStage",
    "StrategyContext",
    "StrategyInputBundle",
    "StrategyPipeline",
    "StrategyRun",
    "TargetPortfolio",
]
