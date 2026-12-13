"""
App Query 模块 — 只读查询，零副作用.

公共 API（核心 Facade）:
- BacktestQueryFacade, StrategyQueryFacade

其余查询门面请直接从叶模块导入。
"""

from __future__ import annotations

from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_application.queries.strategy import StrategyQueryFacade

__all__ = [
    "BacktestQueryFacade",
    "StrategyQueryFacade",
]
