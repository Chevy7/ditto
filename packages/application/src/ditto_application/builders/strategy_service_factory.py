"""App 策略服务工厂 — StrategyServiceFactory."""

from __future__ import annotations

from dataclasses import replace

from ditto_backtest.data_feed import DataFeed
from ditto_data.services.lake_market import LakeMarketReader
from ditto_execution.brokerage import Brokerage
from ditto_execution.planner import ExecutionPlanner
from ditto_risk.pre_trade import CompositePreTradeCheck
from ditto_strategy.alpha.pipeline import StrategyPipeline

from ditto_application.builders.runtime_builder import StrategyRuntimeBuilder
from ditto_application.builders.service_factory import (
    BacktestCatalogRequestConfig,
    BacktestRuntimeBuilder,
)
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.backtest_process import (
    BacktestService,
    BacktestServiceConfig,
    BacktestServiceOptions,
)
from ditto_application.processes.execution.strategy_input import StrategyInputAssembler
from ditto_application.processes.execution.strategy_run_process import (
    StrategyRunService,
    StrategyRunServiceConfig,
)

__all__ = ["StrategyServiceFactory"]


class StrategyServiceFactory:
    """为 App 层策略服务预接控制面依赖的工厂。"""

    def __init__(
        self,
        *,
        services: BacktestServiceOptions,
        runtime_builder: StrategyRuntimeBuilder | None = None,
        backtest_runtime_builder: BacktestRuntimeBuilder | None = None,
        lake_market: LakeMarketReader | None = None,
    ) -> None:
        if (
            services.audit_service is None
            or services.artifact_service is None
            or services.run_service is None
        ):
            raise AppBuilderError(
                "strategy services require audit, artifact and run persistence"
            )
        self._audit_service = services.audit_service
        self._artifact_service = services.artifact_service
        self._run_service = services.run_service
        self._evidence_layout = services.evidence_layout
        self._runtime_builder = runtime_builder
        self._backtest_runtime_builder = backtest_runtime_builder
        self._lake_market = lake_market
        self._lineage_recorder = services.lineage_recorder
        self._checkpoint_writer = services.checkpoint_writer

    def build_strategy_run_service(
        self,
        *,
        config: StrategyRunServiceConfig,
        pipeline: StrategyPipeline,
        assembler: StrategyInputAssembler | None = None,
    ) -> StrategyRunService:
        """构造带控制面依赖的 StrategyRunService。"""
        resolved_assembler = assembler or self._build_input_assembler(config)
        return StrategyRunService(
            config=config,
            pipeline=pipeline,
            assembler=resolved_assembler,
            lake_market=self._lake_market,
            artifact_service=self._artifact_service,
            run_service=self._run_service,
        )

    def build_strategy_run_service_from_catalog(
        self,
        *,
        config: StrategyRunServiceConfig,
        version: int | None = None,
        assembler: StrategyInputAssembler | None = None,
    ) -> StrategyRunService:
        """从 published strategy catalog 直接构造 ``StrategyRunService``。"""
        if self._runtime_builder is None:
            raise AppBuilderError(
                "StrategyRuntimeBuilder 未配置, 无法从 catalog 构造运行服务"
            )
        resolved_version = version
        if resolved_version is None:
            resolved_version = self._parse_catalog_version(config.strategy_version)
        runtime = self._runtime_builder.build_published_runtime(
            config.strategy_id,
            resolved_version,
        )
        resolved_config = replace(
            config,
            strategy_version=str(runtime.record.version),
            spec=runtime.spec,
        )
        return self.build_strategy_run_service(
            config=resolved_config,
            pipeline=runtime.pipeline,
            assembler=assembler,
        )

    def build_backtest_service(
        self,
        *,
        config: BacktestServiceConfig,
        pipeline: StrategyPipeline,
        planner: ExecutionPlanner,
        brokerage: Brokerage,
        pre_trade_check: CompositePreTradeCheck,
        data_feed: DataFeed,
        options: BacktestServiceOptions | None = None,
    ) -> BacktestService:
        """构造带控制面依赖的 BacktestService。"""
        resolved_options = self._build_backtest_options(options)
        return BacktestService(
            config=config,
            pipeline=pipeline,
            planner=planner,
            brokerage=brokerage,
            pre_trade_check=pre_trade_check,
            data_feed=data_feed,
            options=resolved_options,
        )

    def build_backtest_service_from_catalog(
        self,
        *,
        config: BacktestCatalogRequestConfig,
        version: int | None = None,
        options: BacktestServiceOptions | None = None,
        source: str = "tushare",
    ) -> BacktestService:
        """从 published strategy catalog 直接构造 ``BacktestService``。"""
        if self._backtest_runtime_builder is None:
            raise AppBuilderError(
                "BacktestRuntimeBuilder 未配置, 无法从 catalog 构造回测服务"
            )
        resolved_version = version
        if resolved_version is None:
            resolved_version = self._parse_catalog_version(config.strategy_version)
        if resolved_version is None or resolved_version <= 0:
            raise AppBuilderError(
                "Backtest catalog execution requires an exact positive catalog version"
            )
        resolved_options = options or BacktestServiceOptions()
        runtime = self._backtest_runtime_builder.build_published_runtime(
            config=config,
            version=resolved_version,
            source=source,
            fee_model=resolved_options.fee_model,
            slippage_model=resolved_options.slippage_model,
            allow_experimental_data=resolved_options.allow_experimental_data,
            replay_frozen_inputs=resolved_options.replay_frozen_inputs,
        )
        resolved_options = replace(
            resolved_options,
            rule_provider=runtime.rule_provider,
            slippage_model=runtime.slippage_model or resolved_options.slippage_model,
            frozen_inputs_release=runtime.frozen_inputs_release,
            validate_inputs=runtime.validate_inputs,
            delisting_valuation=runtime.delisting_valuation,
        )
        if resolved_options.fee_model is None:
            resolved_options = replace(resolved_options, fee_model=runtime.fee_model)
        if resolved_options.display_map is None:
            resolved_options = replace(
                resolved_options, display_map=runtime.display_map
            )
        if resolved_options.compiled_expressions is None:
            resolved_options = replace(
                resolved_options,
                compiled_expressions=runtime.compiled_expressions,
            )
        return self.build_backtest_service(
            config=runtime.config,
            pipeline=runtime.pipeline,
            planner=runtime.planner,
            brokerage=runtime.brokerage,
            pre_trade_check=runtime.pre_trade_check,
            data_feed=runtime.data_feed,
            options=resolved_options,
        )

    def _build_input_assembler(
        self,
        config: StrategyRunServiceConfig,
    ) -> StrategyInputAssembler:
        parameters: dict[str, object] | None = None
        if config.spec is not None:
            parameters = dict(config.spec.params)
        return StrategyInputAssembler(
            strategy_id=config.strategy_id,
            run_id=config.run_id,
            parameters=parameters,
        )

    def _build_backtest_options(
        self,
        options: BacktestServiceOptions | None,
    ) -> BacktestServiceOptions:
        options = options or BacktestServiceOptions()
        return replace(
            options,
            audit_service=options.audit_service or self._audit_service,
            artifact_service=options.artifact_service or self._artifact_service,
            evidence_layout=options.evidence_layout or self._evidence_layout,
            run_service=options.run_service or self._run_service,
            checkpoint_writer=options.checkpoint_writer or self._checkpoint_writer,
            lineage_recorder=options.lineage_recorder or self._lineage_recorder,
        )

    @staticmethod
    def _parse_catalog_version(strategy_version: str) -> int | None:
        if strategy_version == "":
            return None
        try:
            return int(strategy_version)
        except ValueError:
            return None
