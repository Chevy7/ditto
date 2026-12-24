"""template_builders 单元测试 — StockSelectionTrendConfig 反序列化.

F1-#1: 验证 ``StrategySpec.params`` 预处理开关(winsorize_sigma/zscore/neutralize_by)
正确反序列化到 ``StockSelectionTrendConfig``。
"""

from __future__ import annotations

import polars as pl
import pytest
from ditto_application.builders._typed_runtime import build_typed_legacy_runtime
from ditto_application.builders.template_builders import (
    build_alpha_stages,
    build_portfolio_stages,
)
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.rebalancing import AllocationStage, MeanVarianceAllocator
from ditto_strategy.alpha.builtins.filtering import (
    RiskLockFilter,
    TrailingStopStage,
    TrendFilterStage,
)
from ditto_strategy.alpha.builtins.regime_allocation import RegimeAwareAllocationStage
from ditto_strategy.alpha.builtins.regime_scoring import RegimeScoringStep
from ditto_strategy.alpha.builtins.scoring import ScoringStage
from ditto_strategy.alpha.builtins.selection import SelectionStage
from ditto_strategy.alpha.builtins.signal import SignalStage
from ditto_strategy.alpha.context import StrategyContext
from ditto_strategy.alpha.pipeline import StrategyInputBundle
from ditto_strategy.alpha.specs import ConstraintSpec, StrategySpec
from ditto_strategy.models import StrategySpecRecord


def _make_spec(
    *,
    template: str = "stock_selection",
    asset_class: str = "stock",
    constraints: tuple[ConstraintSpec, ...] = (),
    **params: object,
) -> StrategySpec:
    """构造最小合法 stock_selection StrategySpec(预处理字段可选注入)."""
    return StrategySpec(
        strategy_id="test_stock_selection",
        name="test",
        template=template,
        universe="test_universe",
        asset_class=asset_class,
        constraints=constraints,
        params=params,
    )


class TestBuildAlphaStagesDirectBuiltins:
    """Direct builtin stage assembly without legacy template wrappers."""

    def test_stock_selection_assembles_canonical_builtin_stages(self) -> None:
        stages = build_alpha_stages(_make_spec(top_k=5, trend_threshold=0.05))
        assert [type(stage) for stage in stages] == [
            SignalStage,
            TrendFilterStage,
            ScoringStage,
            RiskLockFilter,
            SelectionStage,
        ]
        assert isinstance(stages[1], TrendFilterStage)
        assert stages[1].threshold == pytest.approx(0.05)
        assert isinstance(stages[4], SelectionStage)
        assert stages[4].top_k == 5


class TestBuildPortfolioStagesLaunchConstraints:
    """Launch portfolio controls are wired from StrategySpec constraints."""

    def test_mean_variance_allocation_method_builds_optimizer_stage(self) -> None:
        spec = _make_spec(
            template="etf_rotation",
            asset_class="etf",
            allocation_method="mean_variance",
            cash_target=0.10,
            max_weight=0.30,
        )

        stages = build_portfolio_stages(spec)

        allocation_stage = stages[0]
        assert isinstance(allocation_stage, AllocationStage)
        assert isinstance(allocation_stage.allocator, MeanVarianceAllocator)
        assert allocation_stage.allocator.cash_target == pytest.approx(0.10)
        assert allocation_stage.allocator.max_weight == pytest.approx(0.30)

    def test_declared_launch_constraints_adjust_target_weights(self) -> None:
        spec = _make_spec(
            allocation_method="equal_weight",
            constraints=(
                ConstraintSpec(
                    type="max_weight_per_instrument",
                    params={"max_weight": 0.20},
                    priority=10,
                ),
                ConstraintSpec(
                    type="max_industry_weight",
                    params={
                        "max_industry_weight": 0.30,
                        "industry_column": "industry",
                    },
                    priority=20,
                ),
                ConstraintSpec(
                    type="min_liquidity",
                    params={
                        "min_liquidity": 5_000_000.0,
                        "liquidity_column": "avg_daily_turnover",
                    },
                    priority=30,
                ),
                ConstraintSpec(
                    type="tradability",
                    params={
                        "st_column": "is_st",
                        "suspended_column": "is_suspended",
                    },
                    priority=40,
                ),
            ),
        )
        frame = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3, 4],
                "industry": ["tech", "tech", "finance", "healthcare"],
                "avg_daily_turnover": [
                    20_000_000.0,
                    30_000_000.0,
                    2_000_000.0,
                    8_000_000.0,
                ],
                "is_st": [False, False, False, False],
                "is_suspended": [False, False, False, True],
            },
        )

        result = _run_portfolio_stages(spec, frame)
        weights = _weights_dict(result)

        assert weights[1] == pytest.approx(0.15)
        assert weights[2] == pytest.approx(0.15)
        assert weights[3] == pytest.approx(0.0)
        assert weights[4] == pytest.approx(0.0)
        reason_text = " ".join(result["reason_codes"][0])
        assert "max_weight_per_instrument" in reason_text
        assert "max_industry_weight" in reason_text
        assert "min_liquidity" in reason_text
        assert "suspended_exclusion" in reason_text

    def test_max_turnover_constraint_uses_supplied_previous_weights(self) -> None:
        spec = _make_spec(
            allocation_method="equal_weight",
            constraints=(
                ConstraintSpec(
                    type="max_turnover",
                    params={
                        "max_turnover": 0.20,
                        "previous_weights": {1: 0.20, 2: 0.80},
                    },
                ),
            ),
        )
        frame = pl.DataFrame({"instrument_id": [1, 2]})

        result = _run_portfolio_stages(spec, frame)
        weights = _weights_dict(result)

        assert weights[1] == pytest.approx(0.30)
        assert weights[2] == pytest.approx(0.70)
        assert "max_turnover" in " ".join(result["reason_codes"][0])

    def test_stock_sector_rotation_allocates_and_honors_max_weight_and_cash_target(
        self,
    ) -> None:
        record = StrategySpecRecord(
            strategy_id="s_ssr",
            name="SSR",
            version=1,
            spec_json={
                "strategy_id": "s_ssr",
                "name": "SSR",
                "template": "stock_sector_rotation",
                "universe": "csi300",
                "asset_class": "stock",
                "required_datasets": ["stock_daily", "adj_factor"],
                "params": {"max_weight": 0.35, "cash_target": 0.20},
            },
        )
        runtime = build_typed_legacy_runtime(record=record, candidate_parameters=())
        stage_types = [type(s) for s in runtime.pipeline.stages]
        assert AllocationStage in stage_types

        frame = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "signal_value": [0.9, 0.7],
            }
        )
        portfolio = runtime.pipeline.run(
            StrategyContext(),
            StrategyInputBundle(
                trade_date="2026-06-05",
                strategy_id="s_ssr",
                run_id="run-ssr",
                instruments=frame,
                market_data=pl.DataFrame(),
            ),
        )
        assert portfolio.positions[InstrumentId(1)] == pytest.approx(0.35)
        assert portfolio.positions[InstrumentId(2)] == pytest.approx(0.35)

    def test_etf_trend_swing_runs_trailing_stop_after_allocation(self) -> None:
        record = StrategySpecRecord(
            strategy_id="s_swing",
            name="Swing",
            version=1,
            spec_json={
                "strategy_id": "s_swing",
                "name": "Swing",
                "template": "etf_trend_swing",
                "universe": "etf_core",
                "asset_class": "etf",
                "required_datasets": ["etf_daily"],
                "params": {"trailing_stop_pct": 0.10, "trend_threshold": 0.0},
            },
        )
        runtime = build_typed_legacy_runtime(record=record, candidate_parameters=())
        stage_types = [type(s) for s in runtime.pipeline.stages]
        assert stage_types.index(AllocationStage) < stage_types.index(TrailingStopStage)

        frame = pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "signal_value": [0.8, 0.5],
                "close": [80.0, 20.0],
            }
        )
        portfolio = runtime.pipeline.run(
            StrategyContext(positions={InstrumentId(1): 100.0}),
            StrategyInputBundle(
                trade_date="2026-06-05",
                strategy_id="s_swing",
                run_id="run-swing",
                instruments=frame,
                market_data=pl.DataFrame(),
            ),
        )
        assert portfolio.positions.get(InstrumentId(1), 0.0) == pytest.approx(0.0)
        assert portfolio.positions[InstrumentId(2)] > 0.0

    def test_regime_stages_execute_after_allocation_stage(self) -> None:
        spec = _make_spec(
            template="etf_rotation",
            asset_class="etf",
            regime_config={"neutral_position": 0.6},
        )
        stages = [*build_alpha_stages(spec), *build_portfolio_stages(spec)]
        stage_types = [type(s) for s in stages]
        assert stage_types.index(AllocationStage) < stage_types.index(RegimeScoringStep)
        assert stage_types.index(RegimeScoringStep) < stage_types.index(
            RegimeAwareAllocationStage
        )

    def test_etf_trend_swing_candidate_override_and_dual_key_conflict_guard(
        self,
    ) -> None:
        from ditto_application.exceptions import AppBuilderError
        from ditto_strategy.alpha.parameters import (
            CandidateParameter,
            legacy_parameter_path,
        )
        from ditto_strategy.alpha.spec_deserialization import (
            matches_spec_hash_for_record,
        )
        from ditto_strategy.errors import StrategySpecError

        legacy_record = StrategySpecRecord(
            strategy_id="s_swing_override",
            name="Swing Override",
            version=1,
            spec_json={
                "strategy_id": "s_swing_override",
                "name": "Swing Override",
                "template": "etf_trend_swing",
                "universe": "etf_core",
                "asset_class": "etf",
                "required_datasets": ["etf_daily"],
                "params": {"trailing_stop_pct": 0.08, "trend_threshold": 0.0},
            },
        )
        runtime = build_typed_legacy_runtime(
            record=legacy_record,
            candidate_parameters=(
                CandidateParameter(
                    path=legacy_parameter_path("trailing_stop_rate"),
                    value=0.15,
                ),
            ),
        )
        stop_stages = [
            s for s in runtime.pipeline.stages if isinstance(s, TrailingStopStage)
        ]
        assert len(stop_stages) == 1
        assert stop_stages[0].trailing_stop_rate == pytest.approx(0.15)

        # Pre-local-226 digest computed when param & constraint used trailing_stop_pct
        from dataclasses import replace

        from ditto_strategy.alpha.spec_codec import canonical_spec_hash
        from ditto_strategy.alpha.spec_deserialization import deserialize_strategy_spec

        deserialized = deserialize_strategy_spec(legacy_record)
        old_pct_spec = replace(
            deserialized,
            params={
                k if k != "trailing_stop_rate" else "trailing_stop_pct": v
                for k, v in deserialized.params.items()
            },
            param_constraints=tuple(
                replace(c, name="trailing_stop_pct")
                if c.name == "trailing_stop_rate"
                else c
                for c in deserialized.param_constraints
            ),
        )
        assert matches_spec_hash_for_record(
            legacy_record, canonical_spec_hash(old_pct_spec)
        )

        # Dual conflicting keys rejected both at deserialization and direct builder
        conflict_record = StrategySpecRecord(
            strategy_id="s_conflict",
            name="Conflict",
            version=1,
            spec_json={
                "strategy_id": "s_conflict",
                "name": "Conflict",
                "template": "etf_trend_swing",
                "universe": "etf_core",
                "asset_class": "etf",
                "required_datasets": ["etf_daily"],
                "params": {"trailing_stop_rate": 0.12, "trailing_stop_pct": 0.08},
            },
        )
        with pytest.raises(StrategySpecError, match="conflicting"):
            deserialize_strategy_spec(conflict_record)

        with pytest.raises(AppBuilderError, match="conflicting"):
            build_portfolio_stages(
                _make_spec(
                    template="etf_trend_swing",
                    asset_class="etf",
                    trailing_stop_rate=0.12,
                    trailing_stop_pct=0.08,
                )
            )
        with pytest.raises(AppBuilderError, match="trailing_stop_rate"):
            build_portfolio_stages(
                _make_spec(
                    template="etf_trend_swing",
                    asset_class="etf",
                    trailing_stop_rate=-0.5,
                )
            )


def _run_portfolio_stages(spec: StrategySpec, frame: pl.DataFrame) -> pl.DataFrame:
    result = frame
    for stage in build_portfolio_stages(spec):
        result = stage.process(result, StrategyContext())
    return result


def _weights_dict(frame: pl.DataFrame) -> dict[int, float]:
    return dict(
        zip(
            frame["instrument_id"].to_list(),
            frame["weight"].to_list(),
            strict=True,
        )
    )
