"""Unit tests for backward-compatible StrategySpec Block 3 & 4 defense extensions."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from ditto_platform.foundation import SQLitePool
from ditto_strategy.specs.diff import compute_spec_diff
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    StrategySpecValidationError,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import SQLiteStrategySpecStore

_NOW = datetime(2026, 12, 13, 16, 0, tzinfo=UTC)
_LEGACY_ORJSON_BASELINE_HASH = (
    "strategy-spec-v3:sha256:"
    "a989e3938b2e5bd6cb45d55891cb5a6c39e5d5f34fa37769d999926f7025db7b"
)
_GOLDEN_BASELINE_HASH = (
    "strategy-spec-v3:sha256:"
    "30158e52d448e74998d091e8b8cd3c2e27ad8f2b1ff9fd718daf50d49ed4610e"
)


def _baseline_spec(
    *,
    regime: RegimeExitBlock | None = None,
    allocation: AllocationRebalanceBlock | None = None,
) -> StrategySpec:
    return StrategySpec(
        strategy_id="baseline-hash-check",
        version=1,
        name="Baseline Spec",
        universe=UniverseMaskBlock(asset_class="stock", min_listing_days=60),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="mom20",
                    expression="ts_pct_change(eq.close, 20)",
                ),
            ),
            top_k=10,
        ),
        regime=(
            regime
            if regime is not None
            else RegimeExitBlock(
                macro_regime_filter="risk_on_only",
                breadth_min_pct=30.0,
                trailing_stop_pct=0.08,
                april_small_cap_empty=True,
                benchmark_ma_window=20,
            )
        ),
        allocation=(
            allocation
            if allocation is not None
            else AllocationRebalanceBlock(
                allocation_method="risk_parity",
                rebalance_freq="weekly",
                cash_target=0.05,
                max_single_weight=0.20,
                min_weight=0.02,
                enter_rank=10,
                exit_rank=15,
            )
        ),
        execution=ExecutionAssumptionsBlock(),
        created_at=_NOW,
        updated_at=_NOW,
    )


def test_default_new_block3_and_block4_fields_preserve_exact_legacy_spec_hash() -> None:
    """Omitting or setting new optional fields to defaults keeps spec_hash identical."""
    implicit = _baseline_spec()
    explicit_defaults = _baseline_spec(
        regime=RegimeExitBlock(
            macro_regime_filter="risk_on_only",
            breadth_min_pct=30.0,
            trailing_stop_pct=0.08,
            april_small_cap_empty=True,
            benchmark_ma_window=20,
            trailing_stop_mode="none",
            trailing_stop_value=None,
            target_vol_annual=None,
            defensive_asset_instrument_id=None,
        ),
        allocation=AllocationRebalanceBlock(
            allocation_method="risk_parity",
            rebalance_freq="weekly",
            cash_target=0.05,
            max_single_weight=0.20,
            min_weight=0.02,
            enter_rank=10,
            exit_rank=15,
            turnover_penalty_lambda=None,
            max_industry_weight=None,
        ),
    )

    assert implicit.spec_hash == _GOLDEN_BASELINE_HASH
    assert explicit_defaults.spec_hash == _GOLDEN_BASELINE_HASH
    from ditto_strategy.specs.models import matches_spec_hash

    assert matches_spec_hash(implicit, _LEGACY_ORJSON_BASELINE_HASH)
    assert not matches_spec_hash(implicit, "strategy-spec-v3:sha256:0000")
    assert set(explicit_defaults.regime.to_canonical_dict()) == {
        "april_small_cap_empty",
        "benchmark_ma_window",
        "breadth_min_pct",
        "macro_regime_filter",
        "trailing_stop_pct",
    }
    assert set(explicit_defaults.allocation.to_canonical_dict()) == {
        "allocation_method",
        "cash_target",
        "enter_rank",
        "exit_rank",
        "max_single_weight",
        "min_weight",
        "rebalance_freq",
        "rebalance_interval_days",
    }


def test_non_default_block3_and_block4_fields_affect_hash_diff_and_sqlite_roundtrip(
    tmp_path: Path,
) -> None:
    """Setting Block 3/4 defense fields changes spec_hash, diffs, and round-trips."""
    base = _baseline_spec()
    enhanced = _baseline_spec(
        regime=RegimeExitBlock(
            macro_regime_filter="risk_on_only",
            breadth_min_pct=30.0,
            trailing_stop_pct=0.08,
            april_small_cap_empty=True,
            benchmark_ma_window=20,
            trailing_stop_mode="atr_multiple",
            trailing_stop_value=2.5,
            target_vol_annual=0.15,
            defensive_asset_instrument_id=511010,
        ),
        allocation=AllocationRebalanceBlock(
            allocation_method="cvxpy_turnover_penalized",
            rebalance_freq="weekly",
            cash_target=0.05,
            max_single_weight=0.20,
            min_weight=0.02,
            enter_rank=10,
            exit_rank=15,
            turnover_penalty_lambda=0.005,
            max_industry_weight=0.25,
        ),
    )

    assert enhanced.spec_hash != _GOLDEN_BASELINE_HASH
    diffs = {f"{d.block}.{d.path}": d for d in compute_spec_diff(base, enhanced)}
    assert diffs["regime.trailing_stop_mode"].after == "atr_multiple"
    assert diffs["regime.trailing_stop_value"].after == 2.5
    assert diffs["regime.target_vol_annual"].after == 0.15
    assert diffs["regime.defensive_asset_instrument_id"].after == 511010
    assert diffs["allocation.allocation_method"].after == "cvxpy_turnover_penalized"
    assert diffs["allocation.turnover_penalty_lambda"].after == 0.005
    assert diffs["allocation.max_industry_weight"].after == 0.25

    pool = SQLitePool(str(tmp_path / "spec_v3_defense.sqlite"))
    try:
        store = SQLiteStrategySpecStore(pool)
        store.init_schema()
        store.create_draft(enhanced)
        loaded = store.get(enhanced.strategy_id)
        assert loaded == enhanced
        assert loaded.regime.trailing_stop_mode == "atr_multiple"
        assert loaded.regime.trailing_stop_value == 2.5
        assert loaded.regime.target_vol_annual == 0.15
        assert loaded.regime.defensive_asset_instrument_id == 511010
        assert loaded.allocation.allocation_method == "cvxpy_turnover_penalized"
        assert loaded.allocation.turnover_penalty_lambda == 0.005
        assert loaded.allocation.max_industry_weight == 0.25
    finally:
        pool.close_all()


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"trailing_stop_mode": "invalid"}, "trailing_stop_mode"),
        (
            {"trailing_stop_mode": "none", "trailing_stop_value": 0.1},
            "trailing_stop_value",
        ),
        ({"trailing_stop_mode": "hwm_pct"}, "trailing_stop_value"),
        (
            {"trailing_stop_mode": "hwm_pct", "trailing_stop_value": 1.2},
            "trailing_stop_value",
        ),
        ({"trailing_stop_mode": "atr_multiple"}, "trailing_stop_value"),
        (
            {"trailing_stop_mode": "atr_multiple", "trailing_stop_value": 0.0},
            "trailing_stop_value",
        ),
        ({"target_vol_annual": 0.0}, "target_vol_annual"),
        ({"target_vol_annual": -0.1}, "target_vol_annual"),
        ({"defensive_asset_instrument_id": 0}, "defensive_asset_instrument_id"),
    ],
)
def test_regime_exit_block_validation_rejects_invalid_defense_fields(
    kwargs: dict[str, object],
    match: str,
) -> None:
    """Invalid Block 3 defense values raise StrategySpecValidationError."""
    with pytest.raises(StrategySpecValidationError, match=match):
        RegimeExitBlock(**cast(dict[str, Any], kwargs))


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"turnover_penalty_lambda": -0.001}, "turnover_penalty_lambda"),
        ({"max_industry_weight": 0.0}, "max_industry_weight"),
        ({"max_industry_weight": 1.05}, "max_industry_weight"),
    ],
)
def test_allocation_block_validation_rejects_invalid_cvxpy_fields(
    kwargs: dict[str, object],
    match: str,
) -> None:
    """Invalid Block 4 turnover/industry cap values raise validation error."""
    with pytest.raises(StrategySpecValidationError, match=match):
        AllocationRebalanceBlock(**cast(dict[str, Any], kwargs))
