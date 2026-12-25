"""质量巡检服务 — L3 批量统计检查."""

from __future__ import annotations

__all__ = [
    "QualityPatrolService",
]

from datetime import datetime, timedelta

import polars as pl
import polars.exceptions as pl_exceptions
from ditto_data.quality.protocols import QualityEngineProtocol
from ditto_data.quality.quality_types import DQIssue, DQResult
from ditto_platform.foundation import logger
from ditto_platform.services import AlertManager, NotificationLevel

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.quality.batch_policy import QualityAssetClass
from ditto_application.processes.quality.types import L3CheckResult
from ditto_application.queries.capital import CapitalQueryFacade
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade

_CALENDAR_BUFFER_MULTIPLIER = 2
_MARKET_BAR_L3_DATASETS = frozenset(
    {
        "stock_daily",
        "etf_daily",
        "index_daily",
        "fx_daily",
        "commodity_daily",
    }
)
_LAKE_KEY_TO_L3_RULE: dict[str, tuple[str, QualityAssetClass | None]] = {
    "eq_bar_daily": ("stock_daily", "stock"),
    "etf_bar_daily": ("etf_daily", "etf"),
    "idx_bar_daily": ("index_daily", "index"),
    "fx_bar_daily": ("fx_daily", "fx"),
    "commodity_spot_bar_daily": ("commodity_daily", "commodity"),
    "eq_moneyflow_daily": ("moneyflow", None),
    "eq_chip_distribution_daily": ("cyq_perf", None),
}
# 全市场日频参考帧（非 bars）：L3 统计检查按 facade 专读方法取数；
# 数据集 → MarketQueryFacade 方法名（#517 起 stock_limit 加入）
_FACTOR_L3_READERS: dict[str, str] = {
    "adj_factor": "get_adj_factors",
    "stock_limit": "get_stock_limits",
}
_FACTOR_L3_DATASETS = frozenset(_FACTOR_L3_READERS)
# #518/#523：capital 域日频资金面帧走 CapitalQueryFacade（域读取器分离）
_CAPITAL_L3_READERS: dict[str, str] = {
    "moneyflow": "get_moneyflows",
    "cyq_perf": "get_cyq_perfs",
}
_CAPITAL_L3_DATASETS = frozenset(_CAPITAL_L3_READERS)


class QualityPatrolService:
    """
    质量巡检服务（原 L3BatchService）.

    应用层：编排 L3 统计异常检查。
    通过 facade 获取历史数据并注入核心引擎。
    """

    def __init__(
        self,
        engine: QualityEngineProtocol,
        market_facade: MarketQueryFacade,
        metadata_facade: MetadataQueryFacade,
        alert_manager: AlertManager | None = None,
        capital_facade: CapitalQueryFacade | None = None,
    ) -> None:
        """
        初始化质量巡检服务.

        Args:
            engine: 质量引擎实例
            market_facade: 行情查询 facade，用于数据访问
            metadata_facade: 元数据查询 facade，用于数据访问
            alert_manager: 告警管理器，可选。未配置时退化为日志告警。
            capital_facade: capital 域查询 facade，可选。缺省时 moneyflow/
                cyq_perf 的 L3 检查显式失败（不静默跳过）。

        """
        self._engine = engine
        self._market_facade = market_facade
        self._metadata_facade = metadata_facade
        self._alert_manager = alert_manager
        self._capital_facade = capital_facade

    def check_dataset(
        self,
        dataset: str,
        trade_date: str,
        asset_class: QualityAssetClass | None = None,
        market_wide: bool = False,
    ) -> L3CheckResult:
        """
        对数据集执行 L3 检查.

        Args:
            dataset: 数据集标识
            trade_date: 待检查的交易日期（YYYY-MM-DD）
            asset_class: 资产类别，用于全市场查询
            market_wide: 是否使用全市场查询模式

        Returns:
            检查结果摘要

        """
        requested_dataset = dataset
        rule_dataset, inferred_asset_class = _LAKE_KEY_TO_L3_RULE.get(
            dataset, (dataset, None)
        )
        effective_asset_class = (
            asset_class if asset_class is not None else inferred_asset_class
        )
        effective_market_wide = market_wide or inferred_asset_class is not None

        logger.info(
            "Starting L3 batch check",
            event="l3_batch_start",
            dataset=requested_dataset,
            trade_date=trade_date,
        )

        if not self._engine.has_statistical_rules(rule_dataset):
            return L3CheckResult(
                dataset=requested_dataset,
                trade_date=trade_date,
                passed=None,
                issue_count=0,
                applicable=False,
            )
        if rule_dataset in _CAPITAL_L3_DATASETS and self._capital_facade is None:
            return L3CheckResult(
                dataset=requested_dataset,
                trade_date=trade_date,
                passed=False,
                issue_count=0,
                error="L3_CAPITAL_FACADE_UNAVAILABLE",
            )
        if rule_dataset not in (
            _MARKET_BAR_L3_DATASETS | _FACTOR_L3_DATASETS | _CAPITAL_L3_DATASETS
        ):
            return L3CheckResult(
                dataset=requested_dataset,
                trade_date=trade_date,
                passed=False,
                issue_count=0,
                error="L3_UNSUPPORTED_READER",
            )

        try:
            historical, current, calendar = self._fetch_check_data(
                rule_dataset,
                trade_date,
                effective_asset_class,
                effective_market_wide,
            )
            reference = self._fetch_consistency_reference(rule_dataset, trade_date)
            result = self._engine.check_statistical(
                dataset=rule_dataset,
                current=current,
                historical=historical,
                calendar=calendar,
                reference=reference,
            )
            return self._format_check_result(requested_dataset, trade_date, result)
        except (pl_exceptions.ComputeError, pl_exceptions.SchemaError, ValueError) as e:
            return self._handle_check_error(
                requested_dataset, trade_date, e, is_data_error=True
            )
        except Exception as e:
            return self._handle_check_error(
                requested_dataset, trade_date, e, is_data_error=False
            )

    def _handle_check_error(
        self,
        dataset: str,
        trade_date: str,
        error: Exception,
        *,
        is_data_error: bool,
    ) -> L3CheckResult:
        """统一处理 L3 检查异常，记录日志并返回错误结果."""
        event_name = (
            "l3_batch_check_data_processing_failed"
            if is_data_error
            else "l3_batch_check_unknown_error"
        )
        logger.exception(
            event_name,
            event="l3_batch_error",
            dataset=dataset,
            trade_date=trade_date,
            error_type=type(error).__name__,
        )
        return L3CheckResult(
            dataset=dataset,
            trade_date=trade_date,
            passed=False,
            issue_count=0,
            error=f"{type(error).__name__}: {error!s}",
        )

    def _fetch_check_data(
        self,
        dataset: str,
        trade_date: str,
        asset_class: QualityAssetClass | None,
        market_wide: bool,
    ) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
        """获取 L3 检查所需的历史、当前和日历数据."""
        historical, current = self._fetch_data(
            trade_date=trade_date,
            dataset=dataset,
            asset_class=asset_class,
            market_wide=market_wide,
        )
        calendar = self._fetch_calendar(trade_date=trade_date)
        return historical, current, calendar

    def _format_check_result(
        self,
        dataset: str,
        trade_date: str,
        result: DQResult,
    ) -> L3CheckResult:
        """格式化 L3 检查结果."""
        if result.issues:
            logger.warning(
                "L3 issues found",
                event="l3_batch_issues",
                dataset=dataset,
                count=len(result.issues),
            )
            if result.has_alerts:
                self._send_alert(trade_date, dataset, result.issues)
        else:
            logger.info(
                "L3 check passed",
                event="l3_batch_passed",
                dataset=dataset,
            )

        return L3CheckResult(
            dataset=dataset,
            trade_date=trade_date,
            passed=result.passed is True,
            issue_count=len(result.issues),
            alert_count=result.alert_count,
            issues=tuple(result.issues),
        )

    def _fetch_data(
        self,
        trade_date: str,
        *,
        dataset: str,
        window: int = 120,
        asset_class: QualityAssetClass | None = None,
        market_wide: bool = False,
    ) -> tuple[pl.DataFrame, pl.DataFrame]:
        """
        通过 MarketQueryFacade 获取历史和当前数据.

        Args:
            trade_date: 交易日期（YYYY-MM-DD）
            dataset: 与 reader 匹配的数据集标识
            window: 历史数据的回溯窗口（天）
            asset_class: 资产类别过滤
            market_wide: 全市场查询模式

        Returns:
            元组 (historical_df, current_df)

        """
        # 计算包含周末/假日缓冲的起始日期
        trade_dt = datetime.fromisoformat(trade_date)
        start_dt = trade_dt - timedelta(days=window * _CALENDAR_BUFFER_MULTIPLIER)
        start_date = start_dt.strftime("%Y-%m-%d")

        if dataset in _FACTOR_L3_DATASETS:
            reader = getattr(self._market_facade, _FACTOR_L3_READERS[dataset])
            historical = reader(start=start_date, end=trade_date)
            current = reader(start=trade_date, end=trade_date)
            return historical, current

        if dataset in _CAPITAL_L3_DATASETS:
            if self._capital_facade is None:
                raise AppProcessError(
                    f"capital L3 reader requires capital_facade; dataset={dataset}"
                )
            reader = getattr(self._capital_facade, _CAPITAL_L3_READERS[dataset])
            historical = reader(start=start_date, end=trade_date)
            current = reader(start=trade_date, end=trade_date)
            return historical, current

        historical = self._market_facade.find_bars(
            instrument_ids=None,
            start=start_date,
            end=trade_date,
            market_wide=market_wide,
            asset_class=asset_class,
        )

        current = self._market_facade.find_bars(
            instrument_ids=None,
            start=trade_date,
            end=trade_date,
            market_wide=market_wide,
            asset_class=asset_class,
        )

        return historical, current

    def _fetch_calendar(self, trade_date: str, lookback_days: int = 10) -> pl.DataFrame:
        """
        通过 MetadataQueryFacade 获取交易日历.

        Args:
            trade_date: 交易日期
            lookback_days: 回溯天数

        Returns:
            交易日历 DataFrame

        """
        # 计算起始日期
        trade_dt = datetime.fromisoformat(trade_date)
        start_dt = trade_dt - timedelta(
            days=lookback_days * _CALENDAR_BUFFER_MULTIPLIER,
        )
        start_date = start_dt.strftime("%Y-%m-%d")

        return self._metadata_facade.list_calendar_range(
            start=start_date,
            end=trade_date,
            only_open=True,
        )

    def _fetch_consistency_reference(
        self,
        dataset: str,
        trade_date: str,
    ) -> pl.DataFrame | None:
        """
        跨数据集一致性规则的伴生帧（#507 C1）.

        stock_daily 的 suspension_contradiction 规则需要同日 stock_status
        （is_suspended）作对照；其余数据集无伴生帧。规则是否启用由
        stock_daily.yml 决定，这里只负责取数——伴生数据缺失/读取失败时
        返回 None（该检查跳过，不阻塞其他 L3 规则），并留日志可查。
        """
        if dataset != "stock_daily":
            return None
        try:
            return self._market_facade.get_stock_status(
                start=trade_date,
                end=trade_date,
            )
        except Exception as error:
            logger.warning(
                "L3 consistency reference fetch failed; "
                + "suspension_contradiction skipped",
                event="l3_reference_fetch_failed",
                dataset=dataset,
                reference_dataset="stock_status",
                trade_date=trade_date,
                error_type=type(error).__name__,
            )
            return None

    def _send_alert(
        self,
        trade_date: str,
        dataset: str,
        issues: list[DQIssue],
    ) -> None:
        """
        发送 DQ 告警通知.

        通过 AlertManager 发送多渠道告警；未配置时退化为日志记录。

        Args:
            trade_date: 交易日期
            dataset: 数据集名称
            issues: DQ 问题列表

        """
        failed_rules = [i.rule_name for i in issues]
        logger.warning(
            "DQ alert notification",
            event="dq_alert",
            trade_date=trade_date,
            dataset=dataset,
            issue_count=len(issues),
        )
        if self._alert_manager is None:
            return
        level = NotificationLevel.ERROR if issues else NotificationLevel.WARNING
        self._alert_manager.send_direct(
            title=f"[Ditto DQ] {dataset} ({trade_date})",
            body=f"Failed rules ({len(issues)}): {', '.join(failed_rules)}",
            level=level,
        )
