"""BacktestRuntimeBuilder 单元测试。"""

from __future__ import annotations

from dataclasses import asdict, fields, replace
from unittest.mock import MagicMock

import pytest
from ditto_application.artifact_evidence import (
    ArtifactFileLayout,
)
from ditto_application.builders import (
    BacktestRuntimeBuilder,
)
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
)
from ditto_application.processes.execution.strategy_runtime import (
    PublishedStrategyRuntime,
)
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.data_feed import ProviderBackedDataFeed
from ditto_backtest.result import (
    BacktestAccountStateSnapshot,
    BacktestFrozenQuantitySnapshot,
    BacktestPendingOrderSnapshot,
    BacktestPositionSnapshot,
    BacktestRuntimeStateSnapshot,
    BacktestSettlementStateSnapshot,
)
from ditto_backtest.simulation.fill import AShareFillModel
from ditto_execution.planner import PlanContext, SimpleExecutionPlanner
from ditto_execution.reality import AShareFeeModel
from ditto_kernel.identity import InstrumentId
from ditto_risk.pre_trade import CompositePreTradeCheck
from ditto_strategy.alpha.node_registry import default_node_registry
from ditto_strategy.alpha.parameters import (
    CandidateParameter,
    ParameterBinder,
    canonical_parameter_hash,
)
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.spec_codec import adapt_legacy_strategy_spec
from ditto_strategy.alpha.specs import StrategySpec
from ditto_strategy.models import StrategyArtifactRecord, StrategySpecRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)

from .ordinary_catalog_support import (
    CatalogProvider,
    catalog_runtime_builder,
    make_metadata,
)


def _make_strategy_spec(
    *,
    strategy_id: str = "momentum-etf",
    name: str = "Momentum ETF",
    template: str = "etf_rotation",
    universe: str = "cn_etf",
    asset_class: str = "etf",
) -> StrategySpec:
    """构造测试用 StrategySpec。"""
    return StrategySpec(
        strategy_id=strategy_id,
        name=name,
        template=template,
        universe=universe,
        asset_class=asset_class,
        benchmark="000300.SH",
        params={"top_k": 3},
        tags=("momentum", asset_class),
    )


def _make_published_strategy_runtime(
    spec: StrategySpec,
    *,
    version: int,
    spec_hash: str | None = None,
) -> PublishedStrategyRuntime:
    binding = ParameterBinder(registry=default_node_registry()).bind(
        adapt_legacy_strategy_spec(spec),
        candidate_parameters=(),
    )
    return PublishedStrategyRuntime(
        record=StrategySpecRecord(
            strategy_id=spec.strategy_id,
            name=spec.name,
            spec_json=asdict(spec),
            version=version,
            tags=spec.tags,
        ),
        spec=spec,
        base_spec=binding.base_spec,
        resolved_spec=binding.resolved_spec,
        pipeline=MagicMock(spec=StrategyPipeline),
        base_spec_hash=binding.base_spec_hash,
        spec_hash=spec_hash or binding.resolved_spec_hash,
        parameter_hash=binding.parameter_hash,
        effective_parameters=binding.effective_parameters,
    )


class TestBacktestRuntimeBuilder:
    """published backtest runtime 装配测试。"""

    @pytest.mark.parametrize("gap", ["member", "warmup"])
    def test_catalog_entry_rejects_incomplete_inputs_before_execution(
        self, tmp_path, gap: str
    ) -> None:
        spec = _make_strategy_spec()
        strategy_builder = MagicMock()
        strategy_builder.build_published_runtime.return_value = (
            _make_published_strategy_runtime(spec, version=1)
        )
        metadata = make_metadata()
        provider = CatalogProvider()
        if gap == "member":
            provider.missing.add((2_000_002, "all"))
        else:
            provider.missing_before = "2026-01-10"
        builder = catalog_runtime_builder(
            tmp_path,
            asset_class=spec.asset_class,
            universe=spec.universe,
            strategy_runtime_builder=strategy_builder,
            metadata_service=metadata,
            data_provider=provider,
        )
        with pytest.raises(
            (ValueError, AppBuilderError),
            match=r"missing|incomplete|warmup|insufficient",
        ):
            builder.build_published_runtime(
                config=BacktestCatalogRequestConfig(
                    strategy_id=spec.strategy_id,
                    start_date="2026-01-10",
                    end_date="2026-01-13",
                ),
                version=1,
            )

    def test_catalog_stock_suspension_reaches_planner_and_fills(self, tmp_path) -> None:
        from datetime import UTC, datetime

        from ditto_execution.brokerage import ProcessInput
        from ditto_execution.orders.ids import ClientOrderId
        from ditto_execution.orders.model import Order
        from ditto_kernel.order import OrderSide, OrderType
        from ditto_strategy.alpha.models import TargetPortfolio

        spec = _make_strategy_spec(asset_class="stock", template="stock_selection")
        strategy_builder = MagicMock()
        strategy_builder.build_published_runtime.return_value = (
            _make_published_strategy_runtime(spec, version=1)
        )
        provider = CatalogProvider()
        provider.suspended = True
        runtime = catalog_runtime_builder(
            tmp_path,
            asset_class=spec.asset_class,
            universe=spec.universe,
            strategy_runtime_builder=strategy_builder,
            metadata_service=make_metadata("stock"),
            data_provider=provider,
        ).build_published_runtime(
            config=BacktestCatalogRequestConfig(
                strategy_id=spec.strategy_id,
                start_date="2026-01-12",
                end_date="2026-01-13",
            ),
            version=1,
        )
        iid = InstrumentId(1_000_001)
        bars = runtime.data_feed.get_slice("2026-01-12").bars
        assert bars[iid].is_suspended
        assert runtime.rule_provider is not None
        plan = runtime.planner.plan(
            TargetPortfolio(
                trade_date="2026-01-12",
                strategy_id=spec.strategy_id,
                run_id="suspension",
                positions={iid: 0.5},
            ),
            runtime.brokerage.get_account(),
            "2026-01-12",
            context=PlanContext(
                rules=runtime.rule_provider.get_rules("2026-01-12", [iid]),
                market_snapshots=bars,
            ),
        )
        assert not plan.orders
        assert plan.blocked_orders[0].reason == "suspended"
        runtime.brokerage.place_order(
            Order(
                client_id=ClientOrderId("suspended"),
                instrument_id=iid,
                direction=OrderSide.BUY,
                order_type=OrderType.MARKET,
                quantity=100,
            )
        )
        assert (
            runtime.brokerage.process_pending(
                ProcessInput(
                    step_time=datetime(2026, 1, 12, 15, tzinfo=UTC),
                    trade_date="2026-01-12",
                    bars=bars,
                )
            )
            == ()
        )

    @pytest.mark.parametrize("asset_class", ["stock", "etf"])
    def test_catalog_execution_uses_seed_costs_and_t1(
        self, tmp_path, asset_class: str
    ) -> None:
        from datetime import UTC, datetime
        from decimal import Decimal

        from ditto_execution.brokerage import ProcessInput
        from ditto_execution.orders.ids import ClientOrderId
        from ditto_execution.orders.model import Order
        from ditto_execution.reality.price import round_to_tick
        from ditto_kernel.order import OrderSide, OrderType
        from ditto_strategy.alpha.specs import CostModelSpec, ExecutionSpec

        spec = replace(
            _make_strategy_spec(asset_class=asset_class),
            execution=ExecutionSpec(
                cost_model=CostModelSpec(commission_rate=0.001, slippage_bps=17)
            ),
        )
        builder = MagicMock()
        builder.build_published_runtime.return_value = _make_published_strategy_runtime(
            spec, version=1
        )
        runtime = catalog_runtime_builder(
            tmp_path,
            asset_class=spec.asset_class,
            universe=spec.universe,
            strategy_runtime_builder=builder,
            metadata_service=make_metadata(asset_class),
            data_provider=CatalogProvider(),
        ).build_published_runtime(
            config=BacktestCatalogRequestConfig(
                strategy_id=spec.strategy_id,
                start_date="2026-01-09",
                end_date="2026-01-12",
            ),
            version=1,
        )
        iid = InstrumentId(1_000_001 if asset_class == "stock" else 2_000_001)
        stock = asset_class == "stock"

        def step(day: int) -> ProcessInput:
            date_string = f"2026-01-{day:02}"
            return ProcessInput(
                step_time=datetime(2026, 1, day, 15, tzinfo=UTC),
                trade_date=date_string,
                bars=runtime.data_feed.get_slice(date_string).bars,
            )

        buy = Order(
            client_id=ClientOrderId("buy"),
            instrument_id=iid,
            direction=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=1000,
        )
        runtime.brokerage.place_order(buy)
        fill = runtime.brokerage.process_pending(step(9))[0]
        assert fill.fill_price == round_to_tick(
            Decimal("10.017"), 0.01 if stock else 0.001
        )
        assert fill.fee == pytest.approx(
            fill.fill_price * 1000 * (0.00101 if stock else 0.001)
        )
        assert runtime.brokerage.get_account().positions[iid].available_quantity == 0
        sell = Order(
            client_id=ClientOrderId("sell"),
            instrument_id=iid,
            direction=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=1000,
        )
        runtime.brokerage.place_order(sell)
        assert runtime.brokerage.process_pending(step(9)) == ()
        fill = runtime.brokerage.process_pending(step(12))[0]
        assert fill.fee == pytest.approx(
            fill.fill_price * 1000 * (0.00151 if stock else 0.001)
        )

    def test_ordinary_catalog_cannot_claim_strict_snapshot_qualification(self) -> None:
        from ditto_application.exceptions import AppBuilderError

        builder = BacktestRuntimeBuilder(
            strategy_runtime_builder=MagicMock(),
            metadata_service=make_metadata(),
        )
        with pytest.raises(AppBuilderError, match="cannot certify"):
            builder.build_published_runtime(
                config=BacktestCatalogRequestConfig(
                    strategy_id="ordinary",
                    start_date="2026-10-08",
                    end_date="2026-11-06",
                    research_snapshot_id="strict-snapshot",
                    research_snapshot_manifest_hash="a" * 64,
                ),
                version=1,
            )

    def test_catalog_resolution_preserves_every_request_field(self) -> None:
        """Resolved config keeps the entire unresolved launch request intact."""
        from ditto_application.builders import service_factory
        from ditto_application.processes.execution import backtest_process

        request_type = getattr(
            backtest_process,
            "BacktestCatalogRequestConfig",
            None,
        )
        resolver = getattr(
            service_factory,
            "_resolve_backtest_catalog_request",
            None,
        )

        # getattr 探针只做存在性检查；调用走静态可解析的真实符号。
        assert request_type is BacktestCatalogRequestConfig
        assert callable(resolver)
        request = BacktestCatalogRequestConfig(
            strategy_id="momentum-etf",
            strategy_version="requested",
            run_id="run-request",
            parent_run_id="run-parent",
            start_date="2026-01-10",
            end_date="2026-01-13",
            initial_cash=2_000_000.0,
            candidate_parameters=(
                CandidateParameter(
                    path="/pipeline/nodes/legacy_factor_set/config/params/lookback",
                    value=20,
                ),
            ),
            random_seed=1729,
            knowledge_lag_days=3,
            data_catalog_identities=("dataset:snapshot",),
            recommendation_status="candidate",
            participation_rate=0.02,
            fill_mode="all_or_nothing",
            resume_from_run_id="resume-source",
        )

        resolved = service_factory._resolve_backtest_catalog_request(
            request,
            strategy_version="7",
            benchmark_id=InstrumentId(3_000_001),
            base_spec_hash="a" * 64,
            spec_hash="b" * 64,
            parameter_hash=canonical_parameter_hash(()),
            effective_parameters=(),
        )

        request_fields = {field.name for field in fields(request)}
        resolved_fields = {field.name for field in fields(resolved)}
        assert resolved_fields == request_fields | {
            "base_spec_hash",
            "spec_hash",
            "parameter_hash",
            "effective_parameters",
            "sample_pool",
            "requested_start_date",
            "requested_end_date",
        }
        for field_name in request_fields - {"strategy_version", "benchmark_id"}:
            assert getattr(resolved, field_name) == getattr(request, field_name)
        assert resolved.strategy_version == "7"
        assert resolved.benchmark_id == InstrumentId(3_000_001)
        assert resolved.spec_hash == "b" * 64
        assert resolved.requested_start_date is None
        assert resolved.requested_end_date is None

    def test_build_published_runtime_creates_minimal_backtest_components(
        self, tmp_path
    ) -> None:
        """builder 应从 published runtime 构造可跑的 backtest 依赖。"""
        canonical_spec_hash = "b" * 64
        spec = _make_strategy_spec()
        strategy_runtime_builder = MagicMock()
        strategy_runtime_builder.build_published_runtime.return_value = (
            _make_published_strategy_runtime(
                spec,
                version=2,
                spec_hash=canonical_spec_hash,
            )
        )
        metadata_service = make_metadata(spec.asset_class)
        metadata_service.resolve_instrument_id.return_value = 3_000_001
        metadata_service.get_universe.return_value = [2_000_001, 2_000_002]
        metadata_service.universe.get_universe_detail.return_value = {
            "universe_id": "cn_etf",
            "name": "Fixed research sample",
            "description": "Selected 2026-01-09; not historical membership",
            "source_ref": "instrument_registry:sha256:" + "c" * 64,
        }
        metadata_service.instrument.get_instrument.return_value = {
            "ticker": "510300",
            "exchange": "XSHG",
        }
        metadata_service.instrument.get_source_ticker.side_effect = (
            "510300.SH",
            "510500.SH",
            "000300.SH",
        )
        data_provider = CatalogProvider()
        builder = catalog_runtime_builder(
            tmp_path,
            asset_class=spec.asset_class,
            universe=spec.universe,
            strategy_runtime_builder=strategy_runtime_builder,
            metadata_service=metadata_service,
            data_provider=data_provider,
        )

        runtime = builder.build_published_runtime(
            config=BacktestCatalogRequestConfig(
                strategy_id="momentum-etf",
                start_date="2026-01-10",
                end_date="2026-01-13",
                initial_cash=2_000_000.0,
            ),
            version=2,
        )

        assert runtime.config.strategy_version == "2"
        assert runtime.config.spec_hash == canonical_spec_hash
        assert runtime.config.benchmark_id == 3_000_001
        assert runtime.config.sample_pool is not None
        assert runtime.config.sample_pool["universe_id"] == "cn_etf"
        assert runtime.config.sample_pool["name"] == "cn_etf"
        assert str(runtime.config.sample_pool["source_ref"]).startswith(
            "lake_v2:lake-v2:etf_daily:gen-"
        )
        # data_feed 是 ProviderBackedDataFeed 实例
        assert isinstance(runtime.data_feed, ProviderBackedDataFeed)
        assert hasattr(runtime.data_feed, "trading_days")
        assert hasattr(runtime.data_feed, "get_slice")
        # display_map 是 dict[InstrumentId, str]
        assert isinstance(runtime.display_map, dict)
        assert isinstance(runtime.planner, SimpleExecutionPlanner)
        assert isinstance(runtime.brokerage, BacktestBrokerage)
        assert isinstance(runtime.pre_trade_check, CompositePreTradeCheck)
        assert isinstance(runtime.fee_model, AShareFeeModel)
        assert runtime.brokerage.get_account().cash.available == 2_000_000.0
        assert runtime.data_feed._tickers == ("510300.SH", "510500.SH")
        metadata_service.instrument.get_source_ticker.assert_not_called()
        fill_model = runtime.brokerage._model.fill_model
        assert isinstance(fill_model, AShareFillModel)
        assert fill_model.participation_rate == pytest.approx(0.05)
        strategy_runtime_builder.build_published_runtime.assert_called_once_with(
            "momentum-etf",
            2,
            candidate_parameters=(),
        )

    def test_all_or_nothing_fill_mode_disables_participation_cap(
        self, tmp_path
    ) -> None:
        """fill_mode=all_or_nothing 应保留旧的不限流成交行为。"""
        spec = _make_strategy_spec()
        strategy_runtime_builder = MagicMock()
        strategy_runtime_builder.build_published_runtime.return_value = (
            _make_published_strategy_runtime(spec, version=2, spec_hash="b" * 64)
        )
        metadata_service = make_metadata(spec.asset_class)
        metadata_service.resolve_instrument_id.return_value = 3_000_001
        metadata_service.get_universe.return_value = [2_000_001, 2_000_002]
        metadata_service.instrument.get_instrument.return_value = {
            "ticker": "510300",
            "exchange": "XSHG",
        }
        data_provider = CatalogProvider()
        builder = catalog_runtime_builder(
            tmp_path,
            asset_class=spec.asset_class,
            universe=spec.universe,
            strategy_runtime_builder=strategy_runtime_builder,
            metadata_service=metadata_service,
            data_provider=data_provider,
        )

        runtime = builder.build_published_runtime(
            config=BacktestCatalogRequestConfig(
                strategy_id="momentum-etf",
                start_date="2026-01-10",
                end_date="2026-01-13",
                initial_cash=2_000_000.0,
                participation_rate=0.25,
                fill_mode="all_or_nothing",
            ),
            version=2,
        )

        fill_model = runtime.brokerage._model.fill_model
        assert isinstance(fill_model, AShareFillModel)
        assert fill_model.participation_rate == pytest.approx(0.0)

    def test_resumed_report_keeps_rules_for_a_member_that_left_before_restart(
        self, tmp_path
    ) -> None:
        spec = _make_strategy_spec()
        strategy = MagicMock()
        strategy.build_published_runtime.return_value = (
            _make_published_strategy_runtime(spec, version=1)
        )
        exited = InstrumentId(2_000_002)
        artifacts = MagicMock(spec=StrategyArtifactService)
        builder = catalog_runtime_builder(
            tmp_path,
            strategy_runtime_builder=strategy,
            metadata_service=make_metadata(),
            data_provider=CatalogProvider(),
            membership_ends={exited: "2025-12-19"},
            artifacts=artifacts,
        )
        assert builder._lake_market is not None
        version = builder._lake_market.version_id("etf_daily")
        source_runtime = strategy.build_published_runtime.return_value
        original = MagicMock(
            strategy_id=spec.strategy_id,
            metadata={
                "data_version_id": version,
                "input_status": "ready",
                "strategy_version": 1,
                "spec_hash": source_runtime.spec_hash,
                "parameter_hash": source_runtime.parameter_hash,
                "rebalance_freq": "monthly",
                "end_date": "2026-01-15",
                "rebalance_calendar_start": "2025-12-01",
            },
        )
        artifacts.get_artifact.side_effect = lambda key: (
            original if key == "original:historical_inputs" else None
        )
        checkpoint = BacktestRuntimeStateSnapshot(rebalance_calendar_start="2025-12-01")
        account = BacktestAccountStateSnapshot(100_000, 100_000, 0, 100_000, 100_000, 0)
        settlement = BacktestSettlementStateSnapshot()
        runtime = builder.build_published_runtime(
            config=BacktestCatalogRequestConfig(
                strategy_id=spec.strategy_id,
                start_date="2026-01-13",
                end_date="2026-01-15",
                resume_from_run_id="original",
                resume_checkpoint_trade_date="2026-01-12",
                resume_account_state_json=account.to_json(),
                resume_account_state_hash=account.state_hash,
                resume_settlement_state_json=settlement.to_json(),
                resume_settlement_state_hash=settlement.state_hash,
                resume_runtime_state_json=checkpoint.to_json(),
                resume_runtime_state_hash=checkpoint.state_hash,
            ),
            version=1,
        )
        assert runtime.rule_provider is not None
        assert runtime.rule_provider.get_fee_schedule(exited, "2025-12-09") is not None
        assert runtime.config.start_date == "2026-01-13"
        assert "2025-12-01" in runtime.data_feed.trading_days()

    @pytest.mark.parametrize(
        ("recorded", "expected"),
        [("0.1.0", "0.1.0"), ("0.2.0", "0.2.0"), ("0.3.0", "0.3.0"), (None, "0.1.0")],
    )
    def test_resumed_run_keeps_the_engine_version_of_its_parent(
        self, tmp_path, recorded, expected
    ) -> None:
        """续跑沿用父运行的引擎版本，前后两段按同一口径定量。

        版本入档之前冻结的运行一律是当时唯一的 0.1.0。
        """
        spec = _make_strategy_spec()
        strategy = MagicMock()
        strategy.build_published_runtime.return_value = (
            _make_published_strategy_runtime(spec, version=1)
        )
        artifacts = MagicMock(spec=StrategyArtifactService)
        builder = catalog_runtime_builder(
            tmp_path,
            strategy_runtime_builder=strategy,
            metadata_service=make_metadata(),
            data_provider=CatalogProvider(),
            artifacts=artifacts,
        )
        assert builder._lake_market is not None
        version = builder._lake_market.version_id("etf_daily")
        source_runtime = strategy.build_published_runtime.return_value
        metadata = {
            "data_version_id": version,
            "input_status": "ready",
            "strategy_version": 1,
            "spec_hash": source_runtime.spec_hash,
            "parameter_hash": source_runtime.parameter_hash,
            "rebalance_freq": "monthly",
            "end_date": "2026-01-15",
            "rebalance_calendar_start": "2025-12-01",
        }
        if recorded is not None:
            metadata["engine_version"] = recorded
        original = MagicMock(strategy_id=spec.strategy_id, metadata=metadata)
        artifacts.get_artifact.side_effect = lambda key: (
            original if key == "original:historical_inputs" else None
        )
        checkpoint = BacktestRuntimeStateSnapshot(rebalance_calendar_start="2025-12-01")
        account = BacktestAccountStateSnapshot(100_000, 100_000, 0, 100_000, 100_000, 0)
        settlement = BacktestSettlementStateSnapshot()

        runtime = builder.build_published_runtime(
            config=BacktestCatalogRequestConfig(
                strategy_id=spec.strategy_id,
                start_date="2026-01-13",
                end_date="2026-01-15",
                resume_from_run_id="original",
                resume_checkpoint_trade_date="2026-01-12",
                resume_account_state_json=account.to_json(),
                resume_account_state_hash=account.state_hash,
                resume_settlement_state_json=settlement.to_json(),
                resume_settlement_state_hash=settlement.state_hash,
                resume_runtime_state_json=checkpoint.to_json(),
                resume_runtime_state_hash=checkpoint.state_hash,
            ),
            version=1,
        )

        assert runtime.config.engine_version == expected

    @pytest.mark.parametrize(
        ("recorded", "expected"),
        [(None, "0.1.0"), ("0.2.0", "0.2.0"), ("0.3.0", "0.3.0")],
    )
    def test_takeover_keeps_the_engine_version_the_run_was_frozen_with(
        self, tmp_path, recorded, expected
    ) -> None:
        """接管重跑沿用该运行冻结时的引擎版本；版本入档之前的冻结一律是 0.1.0。"""
        spec = _make_strategy_spec()
        strategy = MagicMock()
        strategy.build_published_runtime.return_value = (
            _make_published_strategy_runtime(spec, version=1)
        )
        saved: dict[str, StrategyArtifactRecord] = {}
        artifacts = MagicMock(spec=StrategyArtifactService)
        artifacts.get_artifact.side_effect = saved.get
        artifacts.save_artifact.side_effect = lambda record: saved.setdefault(
            record.artifact_id, record
        )
        builder = catalog_runtime_builder(
            tmp_path,
            strategy_runtime_builder=strategy,
            metadata_service=make_metadata(),
            data_provider=CatalogProvider(),
            artifacts=artifacts,
        )
        config = BacktestCatalogRequestConfig(
            strategy_id=spec.strategy_id,
            run_id="takeover",
            start_date="2026-01-13",
            end_date="2026-01-15",
        )

        builder.build_published_runtime(config=config, version=1)
        key = "takeover:historical_inputs"
        assert saved[key].metadata["engine_version"] == "0.3.0"
        # 改写存档，模拟按旧版本冻结的运行：版本入档之前冻结的没有这个键。
        metadata = {
            name: value
            for name, value in saved[key].metadata.items()
            if name != "engine_version"
        }
        if recorded is not None:
            metadata["engine_version"] = recorded
        saved[key] = replace(saved[key], metadata=metadata)

        replay = builder.build_published_runtime(
            config=config, version=1, replay_frozen_inputs=True
        )

        assert replay.config.engine_version == expected

    def test_build_published_runtime_restores_checkpoint_state(self, tmp_path) -> None:
        """resume config 应恢复账户、结算冻结队列和 pending OMS orders。"""
        spec = _make_strategy_spec()
        strategy_runtime_builder = MagicMock()
        strategy_runtime_builder.build_published_runtime.return_value = (
            _make_published_strategy_runtime(spec, version=2, spec_hash="b" * 64)
        )
        metadata_service = make_metadata(spec.asset_class)
        metadata_service.resolve_instrument_id.return_value = 3_000_001
        metadata_service.get_universe.return_value = [2_000_001]
        metadata_service.instrument.get_instrument.return_value = {
            "ticker": "510300",
            "exchange": "XSHG",
        }
        data_provider = CatalogProvider()
        account_state = BacktestAccountStateSnapshot(
            cash_available=910_000.0,
            cash_settled=900_000.0,
            cash_frozen=10_000.0,
            total_value=1_110_000.0,
            nav=1_110_000.0,
            exposure=200_000.0,
            positions=(
                BacktestPositionSnapshot(
                    instrument_id=InstrumentId(2_000_001),
                    quantity=1000,
                    available_quantity=200,
                    average_cost=200.0,
                    market_value=200_000.0,
                    unrealized_pnl=0.0,
                    realized_pnl=1_500.0,
                    total_fees=23.5,
                ),
            ),
        )
        settlement_state = BacktestSettlementStateSnapshot(
            frozen_quantities=(
                BacktestFrozenQuantitySnapshot(
                    instrument_id=InstrumentId(2_000_001),
                    settle_date="2026-01-14",
                    quantity=800,
                ),
            )
        )
        runtime_state = BacktestRuntimeStateSnapshot(
            pending_orders=(
                BacktestPendingOrderSnapshot(
                    client_order_id="restore-order-1",
                    instrument_id=InstrumentId(2_000_001),
                    order_type="limit",
                    direction="buy",
                    quantity=300,
                    price=201.5,
                    stop_price=None,
                    trade_date="2026-01-13",
                    status="submitted",
                    filled_quantity=0,
                    leaves_quantity=300,
                    filled_price=None,
                    average_fill_price=None,
                ),
            )
        )
        builder = catalog_runtime_builder(
            tmp_path,
            asset_class=spec.asset_class,
            universe=spec.universe,
            strategy_runtime_builder=strategy_runtime_builder,
            metadata_service=metadata_service,
            data_provider=data_provider,
        )

        runtime = builder.build_published_runtime(
            config=BacktestCatalogRequestConfig(
                strategy_id="momentum-etf",
                start_date="2026-01-13",
                end_date="2026-01-15",
                initial_cash=2_000_000.0,
                resume_account_state_json=account_state.to_json(),
                resume_account_state_hash=account_state.state_hash,
                resume_settlement_state_json=settlement_state.to_json(),
                resume_settlement_state_hash=settlement_state.state_hash,
                resume_runtime_state_json=runtime_state.to_json(),
                resume_runtime_state_hash=runtime_state.state_hash,
            ),
            version=2,
        )

        account = runtime.brokerage.get_account()
        assert account.cash.available == 910_000.0
        assert account.cash.settled == 900_000.0
        assert account.cash.frozen == 10_000.0
        assert account.positions[InstrumentId(2_000_001)].quantity == 1000
        assert runtime.brokerage.get_settlement_state_snapshot() == settlement_state
        pending = runtime.brokerage.get_order_book().get_pending()
        assert len(pending) == 1
        assert pending[0].order.order_id == "restore-order-1"
        assert pending[0].leaves_quantity == 300

    def test_core_lane_stock_data_available_by_default(self, tmp_path) -> None:
        """核心市场 lane 静态为 initial-focus,默认回测入口可用。"""
        spec = _make_strategy_spec(
            strategy_id="stock-alpha",
            name="Stock Alpha",
            template="stock_selection",
            universe="cn_stock",
            asset_class="stock",
        )
        strategy_runtime_builder = MagicMock()
        strategy_runtime_builder.build_published_runtime.return_value = (
            _make_published_strategy_runtime(spec, version=1, spec_hash="b" * 64)
        )
        metadata_service = make_metadata(spec.asset_class)
        data_provider = CatalogProvider()
        builder = catalog_runtime_builder(
            tmp_path,
            asset_class=spec.asset_class,
            universe=spec.universe,
            strategy_runtime_builder=strategy_runtime_builder,
            metadata_service=metadata_service,
            data_provider=data_provider,
        )

        builder.build_published_runtime(
            config=BacktestCatalogRequestConfig(
                strategy_id="stock-alpha",
                start_date="2026-01-10",
                end_date="2026-01-13",
            ),
            version=1,
        )

    def test_allows_experimental_stock_data_when_explicit(self, tmp_path) -> None:
        """研究场景可显式 opt in 使用 experimental 股票数据集。"""
        spec = _make_strategy_spec(
            strategy_id="stock-alpha",
            name="Stock Alpha",
            template="stock_selection",
            universe="cn_stock",
            asset_class="stock",
        )
        strategy_runtime_builder = MagicMock()
        strategy_runtime_builder.build_published_runtime.return_value = (
            _make_published_strategy_runtime(spec, version=1, spec_hash="b" * 64)
        )
        metadata_service = make_metadata(spec.asset_class)
        metadata_service.resolve_instrument_id.return_value = 3_000_001
        metadata_service.get_universe.return_value = [1_000_001]
        metadata_service.instrument.get_instrument.return_value = {
            "ticker": "600000",
            "exchange": "XSHG",
        }
        data_provider = CatalogProvider()
        builder = catalog_runtime_builder(
            tmp_path,
            asset_class=spec.asset_class,
            universe=spec.universe,
            strategy_runtime_builder=strategy_runtime_builder,
            metadata_service=metadata_service,
            data_provider=data_provider,
        )

        runtime = builder.build_published_runtime(
            config=BacktestCatalogRequestConfig(
                strategy_id="stock-alpha",
                start_date="2026-01-10",
                end_date="2026-01-13",
            ),
            version=1,
            allow_experimental_data=True,
        )

        assert runtime.spec.asset_class == "stock"


def test_missing_lake_state_fails_closed(tmp_path):
    from packages.application.tests.lake_v2_test_support import build_lake_fixture

    spec = _make_strategy_spec()
    strategy_builder = MagicMock()
    strategy_builder.build_published_runtime.return_value = (
        _make_published_strategy_runtime(spec, version=1)
    )
    metadata = make_metadata()
    artifacts = MagicMock(spec=StrategyArtifactService)
    artifacts.get_artifact.return_value = None
    fx = build_lake_fixture(tmp_path, name="empty_lake")
    builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=strategy_builder,
        metadata_service=metadata,
        artifact_service=artifacts,
        lake_market=fx.lake_market,
        evidence_layout=ArtifactFileLayout(tmp_path / "evidence"),
    )
    request = BacktestCatalogRequestConfig(
        strategy_id=spec.strategy_id,
        run_id="missing",
        start_date="2026-01-10",
        end_date="2026-01-13",
    )
    with pytest.raises(AppBuilderError):
        builder.build_published_runtime(config=request)


@pytest.mark.unit
@pytest.mark.pit
def test_rebalanced_custom_universe_preserves_mid_window_exits_and_additions(
    tmp_path,
) -> None:
    """Custom universe intersects full membership history with listing bounds."""
    import orjson

    spec = _make_strategy_spec(
        strategy_id="custom-rebal-etf",
        universe="custom_rebal_pool",
        asset_class="etf",
    )
    strategy_builder = MagicMock()
    strategy_builder.build_published_runtime.return_value = (
        _make_published_strategy_runtime(spec, version=1)
    )
    metadata = make_metadata("etf")
    # 2_000_001 exits on 2026-01-13; 2_000_002 enters on 2026-01-13.
    # Neither is backdated/dropped when queried across [2026-01-09, 2026-01-15]!
    metadata.universe.get_constituent_history.side_effect = lambda _uid: [
        {
            "instrument_id": 2_000_001,
            "effective_from": "2026-01-01",
            "effective_to": "2026-01-13",
        },
        {
            "instrument_id": 2_000_002,
            "effective_from": "2026-01-13",
            "effective_to": None,
        },
    ]
    saved_artifacts: dict[str, StrategyArtifactRecord] = {}
    artifacts = MagicMock(spec=StrategyArtifactService)
    artifacts.get_artifact.side_effect = saved_artifacts.get
    artifacts.save_artifact.side_effect = lambda rec: saved_artifacts.setdefault(
        rec.artifact_id, rec
    )

    builder = catalog_runtime_builder(
        tmp_path,
        asset_class="etf",
        universe=spec.universe,
        strategy_runtime_builder=strategy_builder,
        metadata_service=metadata,
        data_provider=CatalogProvider(),
        artifacts=artifacts,
    )
    runtime = builder.build_published_runtime(
        config=BacktestCatalogRequestConfig(
            strategy_id=spec.strategy_id,
            run_id="custom-rebal-run",
            start_date="2026-01-09",
            end_date="2026-01-15",
        ),
        version=1,
    )

    # Both exited (2_000_001) and newly added (2_000_002) remain in the feed.
    assert set(runtime.display_map) == {
        InstrumentId(2_000_001),
        InstrumentId(2_000_002),
    }
    # Check persisted membership_intervals.json reflects true intersected intervals.
    hist_art = saved_artifacts["custom-rebal-run:historical_inputs"]
    intervals_path = (
        tmp_path / "evidence" / hist_art.file_path / "membership_intervals.json"
    )
    intervals = orjson.loads(intervals_path.read_bytes())
    assert intervals == [
        {
            "effective_from": "2026-01-01",
            "effective_to": "2026-01-13",
            "instrument_id": 2_000_001,
        },
        {
            "effective_from": "2026-01-13",
            "effective_to": None,
            "instrument_id": 2_000_002,
        },
    ]
    # Check participation status transitions cleanly on 2026-01-13!
    import polars as pl

    part = pl.read_parquet(
        tmp_path / "evidence" / hist_art.file_path / "participation.parquet"
    )
    status_map = {
        (row["instrument_id"], row["trade_date"]): row["status"]
        for row in part.to_dicts()
    }
    assert status_map[(2_000_001, "2026-01-12")] == "eligible"
    assert status_map[(2_000_001, "2026-01-13")] == "outside_universe"
    assert status_map[(2_000_002, "2026-01-12")] == "outside_universe"
    assert status_map[(2_000_002, "2026-01-13")] == "eligible"


@pytest.mark.unit
@pytest.mark.parametrize("failure_mode", ["empty", "error"])
def test_custom_universe_fails_closed_instead_of_widening_to_full_market(
    tmp_path,
    failure_mode: str,
) -> None:
    """Empty or errored custom universe must raise AppBuilderError, never widen."""
    spec = _make_strategy_spec(
        strategy_id="custom-fail-etf",
        universe="custom_empty_or_broken",
        asset_class="etf",
    )
    strategy_builder = MagicMock()
    strategy_builder.build_published_runtime.return_value = (
        _make_published_strategy_runtime(spec, version=1)
    )
    metadata = make_metadata("etf")
    builder = catalog_runtime_builder(
        tmp_path,
        asset_class="etf",
        universe=spec.universe,
        strategy_runtime_builder=strategy_builder,
        metadata_service=metadata,
        data_provider=CatalogProvider(),
    )
    if failure_mode == "empty":
        metadata.universe.get_constituent_history.side_effect = lambda _uid: []
    else:
        metadata.universe.get_constituent_history.side_effect = RuntimeError(
            "metadata sqlite unavailable"
        )

    with pytest.raises(AppBuilderError, match="custom universe"):
        builder.build_published_runtime(
            config=BacktestCatalogRequestConfig(
                strategy_id=spec.strategy_id,
                start_date="2026-01-09",
                end_date="2026-01-15",
            ),
            version=1,
        )


@pytest.mark.unit
@pytest.mark.pit
def test_qualify_publication_fails_closed_when_lake_missing_or_window_uncovered(
    tmp_path,
) -> None:
    """Missing primary dataset or uncovered window raises AppQueryError."""
    from datetime import date, timedelta

    import polars as pl
    from ditto_application.exceptions import AppQueryError
    from ditto_application.published_history import (
        BacktestPublicationRequest,
    )
    from packages.application.tests.lake_v2_test_support import (
        build_lake_fixture,
        seed_instruments,
        seed_weekday_calendar,
        write_etf_bars,
    )

    spec = _make_strategy_spec(
        strategy_id="seed_etf_trend_swing",
        universe="csi_etf_broad",
        asset_class="etf",
    )
    strategy_builder = MagicMock()
    strategy_builder.build_published_runtime.return_value = (
        _make_published_strategy_runtime(spec, version=1)
    )
    fx = build_lake_fixture(tmp_path, name="qualify_etf")
    builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=strategy_builder,
        metadata_service=make_metadata("etf"),
        lake_market=fx.lake_market,
    )

    # Empty store fails closed with exact canonical message.
    with pytest.raises(
        AppQueryError, match="no completed canonical data; prepare data first"
    ):
        builder.qualify_publication(
            BacktestPublicationRequest(
                strategy_id=spec.strategy_id,
                strategy_version=1,
                start_date=date(2025, 1, 2),
                end_date=date(2025, 1, 31),
                preview=True,
            )
        )

    # Seed calendar across 2025..2026 and ETF bars ONLY in 2025-09-01..2026-03-31.
    seed_weekday_calendar(fx.store, date(2025, 1, 1), date(2026, 5, 31))
    seed_instruments(fx.store, [2_000_001], asset_class="etf")
    bar_days = [
        d
        for d in (date(2025, 9, 1) + timedelta(days=i) for i in range(215))
        if d.weekday() < 5
    ]
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [2_000_001] * len(bar_days),
                "trade_date": bar_days,
                "close": [4.0] * len(bar_days),
            }
        ),
    )

    # Requesting 2025-01-02..2025-01-31 (no bars in window) fails closed!
    with pytest.raises(
        AppQueryError, match="no completed canonical data; prepare data first"
    ):
        builder.qualify_publication(
            BacktestPublicationRequest(
                strategy_id=spec.strategy_id,
                strategy_version=1,
                start_date=date(2025, 1, 2),
                end_date=date(2025, 1, 31),
                preview=True,
            )
        )

    # Covered window in 2026 qualifies with etf_daily version ID.
    cov = builder.qualify_publication(
        BacktestPublicationRequest(
            strategy_id=spec.strategy_id,
            strategy_version=1,
            start_date=date(2026, 2, 10),
            end_date=date(2026, 3, 20),
            preview=True,
        )
    )
    assert cov.eligible is True
    assert cov.data_version_id == fx.lake_market.version_id("etf_daily")
    assert cov.start_date is not None
    assert cov.start_date >= date(2025, 9, 1)


@pytest.mark.unit
@pytest.mark.pit
def test_qualify_publication_verifies_pit_financial_coverage_and_holiday_cutoffs(
    tmp_path,
) -> None:
    """Financial strategy allows preview, refuses early cutoff, allows post-holiday."""
    from datetime import date, timedelta

    import polars as pl
    from ditto_application.processes.execution.factor_bridge import FactorBridge
    from ditto_application.published_history import (
        BacktestPublicationRequest,
    )
    from packages.application.tests.lake_v2_test_support import (
        build_lake_fixture,
        seed_instruments,
        write_equity_bars,
    )

    spec = replace(
        _make_strategy_spec(
            strategy_id="fin-roe",
            universe="csi_a_share",
            asset_class="stock",
            template="stock_selection",
        ),
        signal_expressions=("quality_roe",),
        signal_weights=(1.0,),
    )
    bridge = FactorBridge()
    compiled = bridge.compile_and_validate(spec.signal_expressions, spec.signal_weights)
    runtime = replace(
        _make_published_strategy_runtime(spec, version=1),
        compiled_expressions=compiled,
    )
    strategy_builder = MagicMock()
    strategy_builder.build_published_runtime.return_value = runtime

    fx = build_lake_fixture(tmp_path, name="qualify_fin")
    all_days = [date(2026, 9, 1) + timedelta(days=i) for i in range(122)]
    cal_entries = [
        (d, d.weekday() < 5 and not (date(2026, 10, 1) <= d <= date(2026, 10, 7)))
        for d in all_days
    ]
    fx.store.upsert_trading_calendar("SSE", cal_entries)
    open_days = [d for d, is_open in cal_entries if is_open]
    seed_instruments(
        fx.store,
        [1_000_001],
        asset_class="stock",
        list_dates={1_000_001: date(2000, 1, 1)},
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1_000_001] * len(open_days),
                "trade_date": open_days,
                "close": [10.0] * len(open_days),
            }
        ),
    )
    # Announced on holiday 2026-10-07 + future sentinel on 2026-12-31.
    fx.writer.write_partition(
        "equity_financial_ttm",
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_001],
                "ts_code": ["000001.SH", "000001.SH"],
                "end_date": [date(2026, 6, 30), date(2026, 9, 30)],
                "ann_date": [date(2026, 10, 7), date(2026, 12, 31)],
                "f_ann_date": [date(2026, 10, 7), date(2026, 12, 31)],
                "available_date": [date(2026, 10, 7), date(2026, 12, 31)],
                "roe_ttm": [0.10, 9.99],
                "roe_q": [0.10, 9.99],
                "net_margin": [0.10, 0.99],
                "eps_ttm": [1.0, 99.0],
                "eps_q": [1.0, 99.0],
                "revenue_q": [100.0, 100.0],
                "net_profit_q": [10.0, 999.0],
                "revenue_ttm": [400.0, 400.0],
                "net_profit_ttm": [40.0, 3996.0],
                "profit_dedt_ttm": [40.0, 3996.0],
                "fcff_ttm": [30.0, 3000.0],
            }
        ),
    )

    builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=strategy_builder,
        metadata_service=make_metadata("stock"),
        lake_market=fx.lake_market,
    )

    # Preview skips strict financial refusal.
    preview_cov = builder.qualify_publication(
        BacktestPublicationRequest(
            strategy_id=spec.strategy_id,
            strategy_version=1,
            start_date=date(2026, 9, 29),
            end_date=date(2026, 11, 6),
            historical_reconstruction=True,
            preview=True,
        )
    )
    assert preview_cov.eligible is True
    assert preview_cov.preview_only is True

    # Non-preview refuses 2026-09-29 (cutoff 2026-09-28, before 10-07 announcement).
    refused = builder.qualify_publication(
        BacktestPublicationRequest(
            strategy_id=spec.strategy_id,
            strategy_version=1,
            start_date=date(2026, 9, 29),
            end_date=date(2026, 11, 6),
            historical_reconstruction=True,
            preview=False,
        )
    )
    assert refused.eligible is False
    assert refused.reason is not None
    assert "财务输入缺证" in refused.reason
    assert "信息截止 2026-09-28" in refused.reason

    # Non-preview starting 2026-10-08 (cutoff 2026-10-07 holiday) succeeds!
    accepted = builder.qualify_publication(
        BacktestPublicationRequest(
            strategy_id=spec.strategy_id,
            strategy_version=1,
            start_date=date(2026, 10, 8),
            end_date=date(2026, 11, 6),
            historical_reconstruction=True,
            preview=False,
        )
    )
    assert accepted.eligible is True
    assert len(accepted.financial_coverage) > 0
    assert accepted.financial_coverage[0]["common_count"] == 1
