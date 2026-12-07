"""BacktestRuntimeBuilder 单元测试。"""

from __future__ import annotations

from dataclasses import asdict, fields, replace
from datetime import date
from unittest.mock import MagicMock

import pytest
from ditto_application.artifact_evidence import (
    ArtifactFileLayout,
)
from ditto_application.builders import (
    BacktestRuntimeBuilder,
)
from ditto_application.builders.service_factory import _data_window_start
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
from ditto_data.catalog.snapshot_reader import SnapshotReadService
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
    LISTINGS,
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

    @pytest.mark.parametrize("gap", ["member", "warmup", "benchmark", "rule", "exit"])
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
        elif gap == "warmup":
            provider.missing_before = "2026-01-10"
        elif gap == "benchmark":
            provider.missing.add((3_000_001, "all"))
        else:
            records = {iid: dict(record) for iid, record in LISTINGS.items()}
            if gap == "rule":
                records[2_000_001]["ticker"] = "999999"
            else:
                records[2_000_001]["delist_date"] = "2026-01-12"
            metadata.instrument.get_instrument.side_effect = records.get
        builder = catalog_runtime_builder(
            tmp_path,
            asset_class=spec.asset_class,
            universe=spec.universe,
            strategy_runtime_builder=strategy_builder,
            metadata_service=metadata,
            data_provider=provider,
        )
        expected = "index_daily" if gap == "benchmark" else r"missing|incomplete|exit"
        with pytest.raises((ValueError, AppBuilderError), match=expected):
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

    def test_etf_half_tick_limit_matches_observed_exchange_price(self) -> None:
        import polars as pl
        from ditto_application.processes.ingestion.ordinary_market import (
            build_ordinary_rules,
            ordinary_market_transform,
        )
        from ditto_data.provider import BarQuery

        provider = CatalogProvider()
        frame = provider.get_bars(
            BarQuery(instruments=["510300.SH"], start="2026-10-22", end="2026-10-22")
        ).with_columns(
            pl.lit(4.185).alias("pre_close"),
            pl.lit(4.185).alias("open"),
            pl.lit(4.604).alias("high"),
            pl.lit(4.180).alias("low"),
            pl.lit(4.601).alias("close"),
        )
        rules = build_ordinary_rules(
            make_metadata(),
            [2_000_001],
            asset_class="etf",
            commission_rate=0.0003,
            period=("2026-10-22", "2026-10-22"),
        )
        result = ordinary_market_transform(rules, start_date="2026-10-22")(frame)
        assert result["limit_up"].item() == 4.604
        assert result["limit_down"].item() == 3.767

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
        assert {
            key: value
            for key, value in runtime.config.sample_pool.items()
            if key != "description"
        } == {
            "universe_id": "cn_etf",
            "name": "Fixed research sample",
            "source_ref": "instrument_registry:sha256:" + "c" * 64,
        }
        assert "Selected 2026-01-09" in str(runtime.config.sample_pool["description"])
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

    def test_execution_coverage_begins_at_the_first_open_session(self, tmp_path):
        spec = _make_strategy_spec()
        strategy = MagicMock()
        strategy.build_published_runtime.return_value = (
            _make_published_strategy_runtime(spec, version=1)
        )
        builder = catalog_runtime_builder(
            tmp_path,
            strategy_runtime_builder=strategy,
            metadata_service=make_metadata(),
            data_provider=CatalogProvider(),
            execution_start="2026-01-12",
        )

        def build(start):
            return builder.build_published_runtime(
                config=BacktestCatalogRequestConfig(
                    strategy_id=spec.strategy_id,
                    start_date=start,
                    end_date="2026-01-14",
                ),
                version=1,
            )

        assert build("2026-01-10").data_feed.get_slice("2026-01-12").bars
        with pytest.raises(AppBuilderError, match="execution checks"):
            build("2026-01-09")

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
        version = next((tmp_path / "canonical/versions").glob("*.json")).stem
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
        version = next((tmp_path / "canonical/versions").glob("*.json")).stem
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


def test_missing_publication_requires_explicit_preparation(tmp_path):
    from ditto_data.services.canonical_data import CanonicalDataService

    spec = _make_strategy_spec()
    strategy_builder = MagicMock()
    strategy_builder.build_published_runtime.return_value = (
        _make_published_strategy_runtime(spec, version=1)
    )
    metadata = make_metadata()
    artifacts = MagicMock(spec=StrategyArtifactService)
    artifacts.get_artifact.return_value = None
    builder = BacktestRuntimeBuilder(
        strategy_runtime_builder=strategy_builder,
        metadata_service=metadata,
        artifact_service=artifacts,
        canonical_data=CanonicalDataService(tmp_path / "canonical"),
        evidence_layout=ArtifactFileLayout(tmp_path / "evidence"),
    )
    request = BacktestCatalogRequestConfig(
        strategy_id=spec.strategy_id,
        run_id="missing",
        start_date="2014-10-13",
        end_date="2014-10-24",
        historical_reconstruction=True,
    )
    with pytest.raises(AppBuilderError, match="prepare data first"):
        builder.build_published_runtime(config=request)
    metadata.universe.get_constituent_history.assert_not_called()
    metadata.instrument.get_instrument.assert_not_called()
    artifacts.save_artifact.assert_not_called()


@pytest.mark.parametrize("missing", ["listing", "provider_identity"])
def test_identity_failure_rejects_explicit_preparation_without_publication(
    missing, tmp_path
):
    from ditto_application.processes.ingestion.frozen_history import FreezeScratchLayout
    from ditto_application.processes.ingestion.prepare_history import (
        HistoryPreparationRequest,
        PrepareCanonicalHistory,
    )
    from ditto_application.settings import ResearchExecutionSettings
    from ditto_data.config.data_source import DataSourceSettings
    from ditto_data.services.canonical_data import CanonicalDataService

    metadata = make_metadata()
    metadata.universe.get_constituent_history.return_value = [
        {"instrument_id": iid, "effective_from": "2014-01-01", "effective_to": None}
        for iid in [2000001, 2000002]
    ]
    if missing == "listing":
        metadata.instrument.get_instrument.side_effect = lambda iid: (
            None if iid == 2000002 else LISTINGS.get(iid)
        )
    else:
        metadata.instrument.get_source_ticker.side_effect = lambda iid, *_: (
            None if iid == 2000002 else "510300.SH"
        )
    canonical = CanonicalDataService(tmp_path / "canonical")
    snapshots = MagicMock(spec=SnapshotReadService)
    prepare = PrepareCanonicalHistory(
        metadata,
        snapshots,
        canonical,
        DataSourceSettings(),
        FreezeScratchLayout(tmp_path / "scratch"),
        ResearchExecutionSettings(
            code_version="a" * 40, environment_lock_hash="b" * 64
        ),
    )
    with pytest.raises(AppBuilderError, match="missing historical"):
        prepare.run(
            HistoryPreparationRequest(
                "cn_etf", "etf", "2014-10-13", "2014-10-24", "2014-10-13"
            )
        )
    snapshots.list_snapshots.assert_not_called()
    with pytest.raises(ValueError, match="prepare data first"):
        canonical.bind(scope_key="cn_etf")


class TestShareConversionTransform:
    """ordinary_market_transform 的折算声明消费（#762）。"""

    @staticmethod
    def _split_frame():
        import polars as pl

        return pl.DataFrame(
            {
                "instrument_id": [2_000_001, 2_000_001],
                "trade_date": ["2024-07-04", "2024-07-05"],
                "knowledge_date": ["2024-07-05", "2024-07-06"],
                "open": [2.384, 0.6],
                "high": [2.4, 0.61],
                "low": [2.37, 0.59],
                "close": [2.384, 0.6],
                "pre_close": [2.37, 0.596],
                "volume": [1_000_000.0, 5_390_000.0],
                "amount": [100_000.0, 200_000.0],
                "adj_factor": [1.0, 4.0],
                "source": ["tushare", "tushare"],
                "source_ticker": ["510300.SH", "510300.SH"],
                "source_snapshot_id": ["synthetic:1", "synthetic:1"],
            }
        )

    def test_declared_conversion_session_passes_the_factor_guard(self) -> None:
        from ditto_application.processes.ingestion.ordinary_market import (
            build_ordinary_rules,
            ordinary_market_transform,
        )
        from ditto_portfolio.accounting.conversions import ShareConversion

        rules = build_ordinary_rules(
            make_metadata(),
            [2_000_001],
            asset_class="etf",
            commission_rate=0.0003,
            period=("2024-07-04", "2024-07-05"),
        )
        conversion = ShareConversion(
            InstrumentId(2_000_001),
            date(2024, 7, 5),
            4.0,
            date(2024, 6, 29),
            "config:etf-share-conversions:synthetic",
        )
        result = ordinary_market_transform(
            rules,
            start_date="2024-07-04",
            share_conversions=(conversion,),
        )(self._split_frame())
        assert result["limit_up"].to_list() == [2.607, 0.656]
        assert result["limit_down"].to_list() == [2.133, 0.536]

    def test_undeclared_conversion_session_still_fails_closed(self) -> None:
        from ditto_application.processes.ingestion.ordinary_market import (
            build_ordinary_rules,
            ordinary_market_transform,
        )

        rules = build_ordinary_rules(
            make_metadata(),
            [2_000_001],
            asset_class="etf",
            commission_rate=0.0003,
            period=("2024-07-04", "2024-07-05"),
        )
        with pytest.raises(AppBuilderError, match="corporate action"):
            ordinary_market_transform(rules, start_date="2024-07-04")(
                self._split_frame()
            )

    def test_zero_volume_rows_keep_valuation_without_inventing_bands(self) -> None:
        import polars as pl
        from ditto_application.processes.ingestion.ordinary_market import (
            build_ordinary_rules,
            ordinary_market_transform,
        )

        rules = build_ordinary_rules(
            make_metadata(),
            [2_000_001],
            asset_class="etf",
            commission_rate=0.0003,
            period=("2024-07-04", "2024-07-05"),
        )
        frame = self._split_frame().with_columns(
            pl.when(pl.col("trade_date") == "2024-07-05")
            .then(0.0)
            .otherwise(pl.col("volume"))
            .alias("volume"),
            pl.when(pl.col("trade_date") == "2024-07-05")
            .then(0.596)
            .otherwise(pl.col("close"))
            .alias("close"),
            pl.lit(1.0).alias("adj_factor"),
        )
        result = ordinary_market_transform(rules, start_date="2024-07-04")(frame)
        assert result["limit_up"].to_list()[1] is None
        assert result["volume"].to_list()[1] == 0.0


class TestResumeMergesDeclarations:
    """Checkpoint views are PIT-filtered; resume must re-union declarations."""

    def test_resume_account_remerges_conversions_dropped_by_pit_view(self) -> None:
        from datetime import date

        from ditto_application.builders.service_factory import _build_account
        from ditto_portfolio.accounting.conversions import ShareConversion
        from ditto_portfolio.accounting.dividends import DividendBook

        conversion = ShareConversion(
            InstrumentId(2_000_941),
            date(2022, 7, 5),
            4.0,
            date(2022, 6, 29),
            "config:etf-share-conversions:snap1",
        )
        # Checkpoint captured on the announcement day: the view book never
        # saw the conversion, and without a merge resume would drop it forever.
        state = BacktestAccountStateSnapshot(
            cash_available=1_000_000.0,
            cash_settled=1_000_000.0,
            cash_frozen=0.0,
            total_value=1_000_000.0,
            nav=1_000_000.0,
            exposure=0.0,
            dividends=DividendBook(closed_day="2022-06-29", settled_day="2022-06-29"),
        )
        account = _build_account(
            initial_cash=1_000_000.0,
            account_state=state,
            conversions=(conversion,),
        )
        # The next session makes the merged declaration visible and effective
        # instead of silently losing the rescale forever; the restored clock
        # (closed/settled day) is preserved verbatim through the merge.
        account.settle_dividends("2022-06-30")
        view = account.get_view().dividends
        assert view.conversions == (conversion,)
        assert view.closed_day == "2022-06-29"
        assert view.settled_day == "2022-06-30"


def test_data_window_start_clamps_to_data_baseline():
    """票 local-043: lookback 回推不得早于数据基线(2013 纯 lookback)。"""
    assert _data_window_start("2012-07-03") == "2013-01-01"
    assert _data_window_start("2015-06-02") == "2015-06-02"


@pytest.mark.parametrize("bad_boundary", [False, True])
def test_prepared_execution_retains_limits_and_cross_batch_previous_values(
    tmp_path,
    bad_boundary,
):
    """Long warmup and the 50,000th row cannot erase the execution price gate."""
    import polars as pl
    from ditto_application.processes.ingestion.ordinary_market import (
        build_ordinary_rules,
        ordinary_market_transform,
    )
    from ditto_data.provider import BarQuery
    from ditto_execution.rules import InMemoryRuleProvider

    base = (
        CatalogProvider()
        .get_bars(
            BarQuery(
                instruments=["510300.SH"],
                start="2026-01-01",
                end="2026-09-01",
            )
        )
        .head(160)
        .drop("limit_up", "limit_down", "is_suspended")
    )
    first = base["trade_date"][60 if bad_boundary else 130]
    original = build_ordinary_rules(
        make_metadata(),
        [2_000_001],
        asset_class="etf",
        commission_rate=0.0003,
        period=(first, base["trade_date"][-1]),
    ).get_rules(first, [InstrumentId(2_000_001)])[InstrumentId(2_000_001)]
    ids = tuple(InstrumentId(2_000_001 + i) for i in range(320))
    rules = InMemoryRuleProvider(
        definitions={iid: replace(original[0], instrument_id=iid) for iid in ids},
        trading_rules={iid: [original[1]] for iid in ids},
        fee_schedules={iid: [original[2]] for iid in ids},
    )
    frame = pl.concat(
        [
            base.with_columns(pl.lit(int(iid), dtype=pl.Int64).alias("instrument_id"))
            for iid in ids
        ]
    )
    if bad_boundary:
        frame = (
            frame.with_row_index("_row")
            .with_columns(
                pl.when(pl.col("_row") == 50_000)
                .then(2.0)
                .otherwise(1.0)
                .alias("adj_factor")
            )
            .drop("_row")
        )
        with pytest.raises(AppBuilderError, match="corporate action requires"):
            ordinary_market_transform(rules, start_date=first)(frame)
        return
    execution = ordinary_market_transform(rules, start_date=first)(frame)
    from datetime import UTC, datetime

    from ditto_data.services.canonical_data import (
        CanonicalDataService,
        CanonicalDataset,
        PublicationInputs,
    )

    canonical = CanonicalDataService(tmp_path / "canonical")
    version = canonical.publish(
        {
            "etf_execution": CanonicalDataset(
                execution.with_columns(
                    pl.col("trade_date", "knowledge_date").str.to_date()
                ),
                "trade_date",
                ("instrument_id", "trade_date"),
                "execution",
            )
        },
        PublicationInputs(
            source_observations=("synthetic:2000001",),
            source_cutoff=datetime(2026, 11, 17, tzinfo=UTC),
            mapping_hash="a" * 64,
            rules_hash="b" * 64,
            code_hash="c" * 64,
            environment_hash="d" * 64,
            limitations=("synthetic execution boundary",),
        ),
    )
    execution = canonical.read(canonical.bind(version), "etf_execution")
    tradable = execution.filter(pl.col("trade_date") >= date.fromisoformat(first))
    assert tradable.height == 9_600
    assert tradable["limit_up"].unique().to_list() == [11.0]
    assert tradable["limit_down"].unique().to_list() == [9.0]
    assert tradable["is_suspended"].unique().to_list() == [False]


def test_rule_labels_follow_listing_and_rule_and_fee_change_dates():
    import polars as pl
    from ditto_application.processes.ingestion.ordinary_market import (
        attach_ordinary_rule_descriptions,
        build_ordinary_rules,
    )
    from ditto_execution.rules import InMemoryRuleProvider

    iid = InstrumentId(2_000_001)
    definition, trading, fee = build_ordinary_rules(
        make_metadata(),
        [int(iid)],
        asset_class="etf",
        commission_rate=0.0003,
        period=("2026-01-05", "2026-01-09"),
    ).get_rules("2026-01-05", [iid])[iid]
    provider = InMemoryRuleProvider(
        definitions={iid: replace(definition, ipo_date="2026-01-03")},
        trading_rules={
            iid: [
                replace(
                    trading,
                    as_of_date="2026-01-01",
                    price_limit_pct=0.1,
                ),
                replace(
                    trading,
                    as_of_date="2026-01-04",
                    price_limit_pct=0.2,
                ),
                replace(trading, as_of_date="2026-01-06", price_limit_pct=0.3),
            ]
        },
        fee_schedules={
            iid: [
                replace(fee, as_of_date="2026-01-02"),
                replace(fee, as_of_date="2026-01-07"),
            ]
        },
    )
    grid = pl.DataFrame(
        {
            "instrument_id": [int(iid)] * 7 + [2_000_002],
            "trade_date": [f"2026-01-0{day}" for day in range(1, 8)] + ["2026-01-03"],
        }
    )
    labeled = attach_ordinary_rule_descriptions(provider, grid)
    selected = labeled.filter(pl.col("instrument_id") == int(iid))[
        "execution_rule"
    ].to_list()
    assert selected[:2] == [None, None]
    assert "涨跌幅 10%" in selected[2]
    assert all("涨跌幅 20%" in label for label in selected[3:5])
    assert all("涨跌幅 30%" in label for label in selected[5:])
    assert (
        labeled.filter(pl.col("instrument_id") == 2_000_002)["execution_rule"].item()
        is None
    )
