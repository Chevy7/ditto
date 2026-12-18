"""DI 容器工厂."""

from __future__ import annotations

from dishka import (
    AsyncContainer,
    Container,
    Provider,
    make_async_container,
    make_container,
)
from ditto_analysis.di import get_analysis_providers
from ditto_application.providers import get_app_providers
from ditto_data.di import get_data_providers
from ditto_execution.di import get_execution_providers
from ditto_features.di import get_features_providers
from ditto_strategy.di import get_strategy_providers

from .account_review import AccountPeriodReviewCompositionProvider
from .infra._factory import get_infra_providers
from .infra.intraday import IntradayCompositionProvider, IntradayProvider
from .infra.risk_persistence import RiskPersistenceProvider
from .infra.trading_storage import TradingStorageProvider
from .manual_attachments import (
    ManualAccountAttachmentWiringProvider,
    ManualAttachmentStorageProvider,
)
from .next_day_plan import NextDayPlanCompositionProvider
from .research_judgment import ResearchJudgmentCompositionProvider
from .review_cockpit import ReviewCockpitCompositionProvider
from .runtime_handles import RuntimeHandlesProvider
from .validation import ValidationCompositionProvider

__all__ = ["Container", "make_app_container", "make_async_app_container"]


def _get_base_providers(*, read_only_metadata: bool = False) -> tuple[Provider, ...]:
    """获取所有 Provider（按层级组装）."""
    return (
        *get_infra_providers(),  # Infrastructure 层
        *get_data_providers(
            read_only_metadata=read_only_metadata
        ),  # Data 层（含原 Core + Data DQ）
        *get_strategy_providers(),  # Strategy 存储层
        *get_features_providers(),  # Features 存储层
        *get_analysis_providers(),  # Analysis 存储层
        *get_execution_providers(),  # Execution 存储层
        TradingStorageProvider(
            read_only=read_only_metadata
        ),  # 将业务控制面与交易账本统一绑定到 RPO=0 workstation.sqlite
        IntradayProvider(),  # 绑定隔离的 eltdx/Tencent 源与 Tier-2.5/3 日内缓存
        NextDayPlanCompositionProvider(),  # Analysis→Application 计划记录适配
        ResearchJudgmentCompositionProvider(),  # Analysis→Application 研究判断适配
        ValidationCompositionProvider(),  # Analysis→Application 防过拟合校验适配
        # Analysis -> Application 复盘驾驶舱数学引擎适配
        ReviewCockpitCompositionProvider(),
        # Execution -> Application 本地安全附件存储适配
        ManualAttachmentStorageProvider(),
        # Analysis→Application 账户期间复盘适配
        AccountPeriodReviewCompositionProvider(),
        *get_app_providers(),  # App 层
        IntradayCompositionProvider(),  # 日内查询、复权保护与实盘告警评估器
        ManualAccountAttachmentWiringProvider(),  # 绑定磁盘附件安全校验到手工账本命令
        RiskPersistenceProvider(),  # 显式覆盖 V3 fail-closed reader
        RuntimeHandlesProvider(),  # 组合 3 库探针、补跑探针与通知管理器
    )


def make_app_container(*, read_only_metadata: bool = False) -> Container:
    """创建同步容器."""
    return make_container(*_get_base_providers(read_only_metadata=read_only_metadata))


def make_async_app_container() -> AsyncContainer:
    """创建异步容器."""
    return make_async_container(*_get_base_providers())
