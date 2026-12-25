"""
App 层 DI Provider — 应用编排服务注册。

八个 Provider 按职责分离：
- AppAccountLedgerProvider: 账户账本命令与精确查询
- AppPaperProvider: Paper 账户、会话、撮合、恢复与对账用例
- AppCommandProvider: Command Handler 注册
- AppLakeProvider: 数据湖、内存因子与双速回测服务
- AppMarketQueryProvider: 市场数据查询服务
- AppStrategyQueryProvider: 回测运行与产物查询服务
- AppPortfolioQueryProvider: 组合/交易查询服务
- AppProcessProvider: 编排/持久化选项/质量服务
"""

from __future__ import annotations

from dishka import Provider

from ditto_application.config.settings import TradingSettings
from ditto_application.providers.account_ledger import AppAccountLedgerProvider
from ditto_application.providers.command import AppCommandProvider
from ditto_application.providers.lake import AppLakeProvider
from ditto_application.providers.market import AppMarketQueryProvider
from ditto_application.providers.paper import AppPaperProvider
from ditto_application.providers.portfolio import AppPortfolioQueryProvider
from ditto_application.providers.process import AppProcessProvider
from ditto_application.providers.strategy import AppStrategyQueryProvider

__all__ = [
    "AppAccountLedgerProvider",
    "AppCommandProvider",
    "AppLakeProvider",
    "AppMarketQueryProvider",
    "AppPaperProvider",
    "AppPortfolioQueryProvider",
    "AppProcessProvider",
    "AppStrategyQueryProvider",
    "get_app_providers",
    "get_trading_calendar_range",
]


def get_trading_calendar_range(
    trading_settings: TradingSettings,
) -> tuple[str, str]:
    """获取交易日历查询的日期范围。"""
    return (
        trading_settings.trading_calendar_start,
        trading_settings.trading_calendar_end,
    )


def get_app_providers() -> list[Provider]:
    """返回 App 层所有 Provider。"""
    return [
        AppAccountLedgerProvider(),
        AppPaperProvider(),
        AppCommandProvider(),
        AppLakeProvider(),
        AppMarketQueryProvider(),
        AppStrategyQueryProvider(),
        AppPortfolioQueryProvider(),
        AppProcessProvider(),
    ]
