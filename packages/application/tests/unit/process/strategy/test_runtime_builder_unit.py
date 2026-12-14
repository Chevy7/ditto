"""StrategyRuntimeBuilder 单元测试。"""

from __future__ import annotations

from dataclasses import asdict, replace
from inspect import Parameter, signature
from unittest.mock import MagicMock

import ditto_application.builders as strategy_services
import pytest
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.strategy_runtime import (
    PublishedStrategyRuntime,
)
from ditto_kernel.order import OrderType
from ditto_kernel.strategy import ImpactModel
from ditto_strategy.alpha.builtins.scoring import ScoringStage
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.seeds import SEED_STRATEGY_SPECS
from ditto_strategy.alpha.selection_evidence import SelectionEvidenceCollector
from ditto_strategy.alpha.specs import (
    CostModelSpec,
    ExecutionSpec,
    ScorerSpec,
    SelectorSpec,
    StrategySpec,
)
from ditto_strategy.models import StrategySpecRecord
from ditto_strategy.storage.sqlite.services.strategy_catalog_service import (
    StrategyCatalogService,
)


def _obj(value: object) -> dict[str, object]:
    """窄化 JSON 节点为可变 dict（asdict 产物运行时必为 dict，静态为 object）."""
    assert isinstance(value, dict)
    return value


def _make_rotation_spec(
    *,
    default_order_type: OrderType = OrderType.MARKET,
) -> StrategySpec:
    """构造测试用 etf_rotation StrategySpec。"""
    return StrategySpec(
        strategy_id="momentum-etf",
        name="Momentum ETF",
        template="etf_rotation",
        universe="cn_etf",
        asset_class="etf",
        scorer=ScorerSpec(method="rank"),
        selector=SelectorSpec(method="top_k", params={"k": 3}),
        execution=ExecutionSpec(
            frequency="M",
            method="calendar",
            cost_model=CostModelSpec(
                commission_rate=0.0005,
                slippage_bps=7.5,
                impact_model=ImpactModel.VOLUME_SHARE,
            ),
            default_order_type=default_order_type,
        ),
        params={
            "top_k": 3,
            "allocation_method": "score_weight",
            "cash_target": 0.05,
            "signal_column": "momentum_20d",
            "max_weight": 0.4,
            "max_positions": 3,
            "scoring_method": "rank",
            "scoring_ascending": True,
        },
        tags=("momentum", "etf"),
    )


def _make_spec_record(
    spec: StrategySpec,
    *,
    version: int = 3,
) -> StrategySpecRecord:
    """构造测试用 StrategySpecRecord。"""
    return StrategySpecRecord(
        strategy_id=spec.strategy_id,
        name=spec.name,
        spec_json=asdict(spec),
        version=version,
        tags=spec.tags,
    )


class TestStrategyRuntimeBuilder:
    """Published strategy runtime 解析测试。"""

    def test_published_runtime_requires_canonical_spec_hash(self) -> None:
        """运行时值对象不得以空 hash 作为隐式 fallback。"""
        runtime_signature = signature(PublishedStrategyRuntime)

        assert runtime_signature.parameters["spec_hash"].default is Parameter.empty

    def test_build_published_runtime_returns_spec_and_pipeline(self) -> None:
        """builder 应从 published spec 恢复 StrategySpec 并构造 Pipeline。"""
        spec = _make_rotation_spec()
        record = _make_spec_record(spec, version=7)
        catalog_service = MagicMock(spec=StrategyCatalogService)
        catalog_service.get_spec.return_value = record

        builder_cls = strategy_services.StrategyRuntimeBuilder
        builder = builder_cls(catalog_service=catalog_service)

        runtime = builder.build_published_runtime("momentum-etf", 7)

        assert runtime.record is record
        assert runtime.spec.strategy_id == "momentum-etf"
        assert runtime.spec.template == "etf_rotation"
        assert runtime.spec.execution.cost_model.commission_rate == 0.0005
        assert runtime.spec.selector.params == {"k": 3}
        assert isinstance(runtime.pipeline, StrategyPipeline)
        assert len(runtime.pipeline._stages) == 6
        from ditto_strategy.alpha.spec_codec import canonical_spec_hash

        assert runtime.spec_hash == canonical_spec_hash(runtime.spec)
        assert len(runtime.spec_hash) == 64
        catalog_service.get_spec.assert_called_once_with("momentum-etf", 7)

    def test_published_stock_runtime_preserves_one_evidence_sink_identity(
        self,
    ) -> None:
        """The public builder passes one caller-owned sink through the real runner."""
        from ditto_strategy.alpha.builtins.filtering import (
            RiskLockFilter,
            TrendFilterStage,
        )
        from ditto_strategy.alpha.builtins.selection import SelectionStage

        spec = SEED_STRATEGY_SPECS["seed_stock_selection_rotation"]
        record = _make_spec_record(spec, version=7)
        catalog_service = MagicMock(spec=StrategyCatalogService)
        catalog_service.get_spec.return_value = record
        collector = SelectionEvidenceCollector()

        runtime = strategy_services.StrategyRuntimeBuilder(
            catalog_service=catalog_service,
        ).build_published_runtime(
            spec.strategy_id,
            7,
            evidence_sink=collector,
        )

        assert runtime.pipeline._evidence_sink is collector
        evidence_stages = tuple(
            stage
            for stage in runtime.pipeline._stages
            if isinstance(stage, TrendFilterStage | RiskLockFilter | SelectionStage)
        )
        assert evidence_stages
        assert all(stage.evidence_sink is collector for stage in evidence_stages)

    def test_published_runtime_without_evidence_accepts_duplicate_expressions(
        self,
    ) -> None:
        source = SEED_STRATEGY_SPECS["seed_stock_selection_rotation"]
        spec = replace(
            source,
            signal_expressions=("momentum_1m", "momentum_1m"),
            signal_weights=(0.25, 0.75),
        )
        record = _make_spec_record(spec, version=7)
        catalog_service = MagicMock(spec=StrategyCatalogService)
        catalog_service.get_spec.return_value = record

        runtime = strategy_services.StrategyRuntimeBuilder(
            catalog_service=catalog_service,
        ).build_published_runtime(spec.strategy_id, 7)

        assert runtime.compiled_expressions is not None
        assert len(runtime.compiled_expressions.expressions) == 2
        scoring = next(
            stage
            for stage in runtime.pipeline.stages
            if isinstance(stage, ScoringStage)
        )
        assert scoring.factor_bindings == ()

    def test_evidence_runtime_aggregates_duplicate_expression_weights(
        self,
    ) -> None:
        source = SEED_STRATEGY_SPECS["seed_stock_selection_rotation"]
        spec = replace(
            source,
            signal_expressions=("momentum_1m", "momentum_1m"),
            signal_weights=(0.25, 0.75),
        )
        record = _make_spec_record(spec, version=7)
        catalog_service = MagicMock(spec=StrategyCatalogService)
        catalog_service.get_spec.return_value = record

        runtime = strategy_services.StrategyRuntimeBuilder(
            catalog_service=catalog_service,
        ).build_published_runtime(
            spec.strategy_id,
            7,
            evidence_sink=SelectionEvidenceCollector(),
        )

        scoring = next(
            stage
            for stage in runtime.pipeline.stages
            if isinstance(stage, ScoringStage)
        )
        assert len(scoring.factor_bindings) == 1
        assert scoring.factor_bindings[0].factor_id == "momentum_1m"
        assert scoring.factor_bindings[0].weight == pytest.approx(1.0)
        assert scoring.factor_bindings[0].normalized_column == "rank_factor_0"

    def test_catalog_restores_default_order_type_into_canonical_identity(
        self,
    ) -> None:
        """持久化订单类型必须经真实 catalog 接缝进入 canonical identity。"""
        catalog_service = MagicMock(spec=StrategyCatalogService)
        builder = strategy_services.StrategyRuntimeBuilder(
            catalog_service=catalog_service,
        )

        market_record = _make_spec_record(
            _make_rotation_spec(default_order_type=OrderType.MARKET), version=7
        )
        catalog_service.get_spec.return_value = market_record
        market_runtime = builder.build_published_runtime("momentum-etf", 7)

        limit_record = _make_spec_record(
            _make_rotation_spec(default_order_type=OrderType.LIMIT), version=7
        )
        catalog_service.get_spec.return_value = limit_record
        limit_runtime = builder.build_published_runtime("momentum-etf", 7)

        assert market_runtime.spec.execution.default_order_type is OrderType.MARKET
        assert limit_runtime.spec.execution.default_order_type is OrderType.LIMIT
        assert market_runtime.spec_hash != limit_runtime.spec_hash
        assert len(market_runtime.spec_hash) == 64
        assert len(limit_runtime.spec_hash) == 64

    @pytest.mark.parametrize(
        "invalid_value",
        [
            pytest.param("iceberg", id="unknown"),
            pytest.param("", id="empty"),
            pytest.param(None, id="null"),
            pytest.param(42, id="non-string"),
        ],
    )
    def test_catalog_rejects_invalid_default_order_type(
        self,
        invalid_value: object,
    ) -> None:
        """显式非法订单类型不得静默回落到 market。"""
        record = _make_spec_record(_make_rotation_spec(), version=7)
        spec_json = dict(record.spec_json)
        execution = dict(_obj(spec_json["execution"]))
        execution["default_order_type"] = invalid_value
        spec_json["execution"] = execution
        invalid_record = StrategySpecRecord(
            strategy_id=record.strategy_id,
            name=record.name,
            spec_json=spec_json,
            version=record.version,
            tags=record.tags,
        )
        catalog_service = MagicMock(spec=StrategyCatalogService)
        catalog_service.get_spec.return_value = invalid_record
        builder = strategy_services.StrategyRuntimeBuilder(
            catalog_service=catalog_service,
        )

        with pytest.raises(AppBuilderError, match="default_order_type"):
            builder.build_published_runtime("momentum-etf", 7)

    def test_catalog_missing_default_order_type_keeps_market_compatibility(
        self,
    ) -> None:
        """旧 record 缺字段时保持既有 market 默认兼容。"""
        record = _make_spec_record(_make_rotation_spec(), version=7)
        spec_json = dict(record.spec_json)
        execution = dict(_obj(spec_json["execution"]))
        execution.pop("default_order_type")
        spec_json["execution"] = execution
        legacy_record = StrategySpecRecord(
            strategy_id=record.strategy_id,
            name=record.name,
            spec_json=spec_json,
            version=record.version,
            tags=record.tags,
        )
        catalog_service = MagicMock(spec=StrategyCatalogService)
        catalog_service.get_spec.return_value = legacy_record
        builder = strategy_services.StrategyRuntimeBuilder(
            catalog_service=catalog_service,
        )

        runtime = builder.build_published_runtime("momentum-etf", 7)

        explicit_record = _make_spec_record(
            _make_rotation_spec(default_order_type=OrderType.MARKET), version=7
        )
        catalog_service.get_spec.return_value = explicit_record
        explicit_runtime = builder.build_published_runtime("momentum-etf", 7)

        assert runtime.spec.execution.default_order_type is OrderType.MARKET
        assert runtime.spec_hash == explicit_runtime.spec_hash

    def test_build_published_runtime_defaults_to_latest_published_version(
        self,
    ) -> None:
        """未指定版本时应忽略更新的 draft。"""
        spec = _make_rotation_spec()
        published_v1 = _make_spec_record(spec, version=1)
        draft_v2 = _make_spec_record(spec, version=2)
        catalog_service = MagicMock(spec=StrategyCatalogService)
        catalog_service.get_spec.return_value = draft_v2
        catalog_service.get_active_published.return_value = published_v1
        builder = strategy_services.StrategyRuntimeBuilder(
            catalog_service=catalog_service,
        )

        runtime = builder.build_published_runtime("momentum-etf")

        assert runtime.record is published_v1
        catalog_service.get_active_published.assert_called_once_with("momentum-etf")
        catalog_service.get_spec.assert_not_called()

    def test_default_slippage_bps_is_1(self) -> None:
        """反序列化时若 spec_json 缺失 slippage_bps，默认值应为 1.0 bps。"""
        spec = _make_rotation_spec()
        record = _make_spec_record(spec)
        # 从 spec_json 中移除 slippage_bps，模拟旧数据无此字段
        spec_json: dict[str, object] = dict(record.spec_json)
        raw_exec = spec_json.get("execution", {})
        assert isinstance(raw_exec, dict)
        exec_payload: dict[str, object] = dict(raw_exec)
        raw_cost = exec_payload.get("cost_model", {})
        assert isinstance(raw_cost, dict)
        cost_payload: dict[str, object] = dict(raw_cost)
        cost_payload.pop("slippage_bps", None)
        exec_payload["cost_model"] = cost_payload
        spec_json["execution"] = exec_payload
        record = StrategySpecRecord(
            strategy_id=record.strategy_id,
            name=record.name,
            spec_json=spec_json,
            version=record.version,
            tags=record.tags,
        )

        catalog_service = MagicMock(spec=StrategyCatalogService)
        catalog_service.get_active_published.return_value = record
        builder = strategy_services.StrategyRuntimeBuilder(
            catalog_service=catalog_service,
        )

        runtime = builder.build_published_runtime("momentum-etf")
        assert runtime.spec.execution.cost_model.slippage_bps == 1.0
