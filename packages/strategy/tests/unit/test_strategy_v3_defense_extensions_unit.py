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
                breadth_min_ratio=0.30,
                trailing_stop_rate=0.08,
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
            breadth_min_ratio=0.30,
            trailing_stop_rate=0.08,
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
    assert not matches_spec_hash(implicit, "")
    assert not matches_spec_hash(implicit, "strategy-spec-v3:sha256:0000")
    assert set(explicit_defaults.regime.to_canonical_dict()) == {
        "april_small_cap_empty",
        "benchmark_ma_window",
        "breadth_min_ratio",
        "macro_regime_filter",
        "trailing_stop_rate",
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


def test_legacy_orjson_spec_hash_and_artifact_metadata_replay() -> None:
    """String literals with 1e-05/1e-06 survive compat hashing and artifact replay."""
    from hashlib import sha256

    from ditto_platform.foundation import json_dumps, legacy_orjson_compat_bytes
    from ditto_strategy.specs.models import _canonical_spec_payload, matches_spec_hash

    spec_with_str_exp = StrategySpec(
        strategy_id="legacy-str-exp-check",
        version=1,
        name="Legacy Exp String",
        description="transfer fee 1e-05 tolerance",
        universe=UniverseMaskBlock(asset_class="stock", min_listing_days=60),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="f1",
                    expression="eq.close / (ts_std(eq.close, 20) + 1e-06)",
                ),
            ),
            top_k=10,
        ),
        execution=ExecutionAssumptionsBlock(),
        created_at=_NOW,
        updated_at=_NOW,
    )
    raw_payload = _canonical_spec_payload(
        name=spec_with_str_exp.name,
        description=spec_with_str_exp.description,
        universe=spec_with_str_exp.universe,
        alpha=spec_with_str_exp.alpha,
        regime=spec_with_str_exp.regime,
        allocation=spec_with_str_exp.allocation,
        execution=spec_with_str_exp.execution,
    )
    legacy_bytes = legacy_orjson_compat_bytes(raw_payload)
    assert b"1e-06" in legacy_bytes
    assert b"fee 1e-05" in legacy_bytes
    assert b'"transfer_fee_rate":0.00001' in legacy_bytes
    legacy_hash = f"strategy-spec-v3:sha256:{sha256(legacy_bytes).hexdigest()}"
    assert matches_spec_hash(spec_with_str_exp, legacy_hash)

    pool = SQLitePool(":memory:")
    store = SQLiteStrategySpecStore(pool)
    store.init_schema()
    saved = store.save(spec_with_str_exp)
    # Simulate a pre-H1 row storing legacy_hash in both column and payload_json
    conn = pool.get_connection()
    row = conn.execute(
        "SELECT payload_json FROM strategy_spec WHERE strategy_id = ?",
        (saved.strategy_id,),
    ).fetchone()
    assert row is not None
    payload_obj = json_dumps(
        {
            **__import__("json").loads(str(row[0])),
            "spec_hash": legacy_hash,
        }
    )
    conn.execute(
        "UPDATE strategy_spec SET spec_hash = ?, payload_json = ? "
        "WHERE strategy_id = ?",
        (legacy_hash, payload_obj, saved.strategy_id),
    )
    conn.commit()
    assert store.get_by_spec_hash(saved.strategy_id, legacy_hash) is not None
    assert store.get_by_spec_hash(saved.strategy_id, saved.spec_hash) is not None
    pool.close_all()

    # StrategyArtifactService._canonical_metadata matches SQLiteStrategyArtifactWriter
    from datetime import date
    from enum import Enum

    from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
    from ditto_strategy.services.strategy_artifact_service import (
        StrategyArtifactService,
    )
    from ditto_strategy.storage.sqlite.strategy_artifact_store import (
        SQLiteStrategyArtifactReader,
        SQLiteStrategyArtifactWriter,
    )

    class _Tag(Enum):
        ALPHA = "alpha"

    art_pool = SQLitePool(":memory:")
    art_writer = SQLiteStrategyArtifactWriter(art_pool)
    art_writer.init_schema()
    art_svc = StrategyArtifactService(
        reader=SQLiteStrategyArtifactReader(art_pool),
        writer=art_writer,
    )
    meta = cast(
        "dict[str, object]",
        {
            "as_of": date(2026, 12, 24),
            "score": float("nan"),
            _Tag.ALPHA: 1,
        },
    )
    art_record = StrategyArtifactRecord(
        artifact_id="art-replay-1",
        strategy_id="s1",
        run_id="r1",
        artifact_type=ArtifactKind.BACKTEST_REPORT,
        file_path="report.json",
        metadata=meta,
        created_at=_NOW.isoformat(),
    )
    first = art_svc.save_artifact(art_record)
    replay = art_svc.save_artifact(art_record)
    assert replay.artifact_id == first.artifact_id
    art_pool.close_all()


def test_non_default_block3_and_block4_fields_affect_hash_diff_and_sqlite_roundtrip(
    tmp_path: Path,
) -> None:
    """Setting Block 3/4 defense fields changes spec_hash, diffs, and round-trips."""
    base = _baseline_spec()
    enhanced = _baseline_spec(
        regime=RegimeExitBlock(
            macro_regime_filter="risk_on_only",
            breadth_min_ratio=0.30,
            trailing_stop_rate=0.08,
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
        ({"breadth_min_ratio": -0.01}, "breadth_min_ratio"),
        ({"breadth_min_ratio": 1.05}, "breadth_min_ratio"),
        ({"trailing_stop_rate": 0.0}, "trailing_stop_rate"),
        ({"trailing_stop_rate": 1.0}, "trailing_stop_rate"),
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


def test_legacy_persisted_regime_pct_json_deserializes_to_ratios_with_stable_hash(
    tmp_path: Path,
) -> None:
    """Persisted workstation v8 JSON with legacy *_pct keys loads losslessly."""
    from ditto_platform.foundation import SQLiteClient, json_dumps, json_loads

    spec = _baseline_spec()
    pool = SQLitePool(str(tmp_path / "legacy_regime.sqlite"))
    try:
        store = SQLiteStrategySpecStore(pool)
        store.init_schema()
        store.create_draft(spec)

        client = SQLiteClient(pool)
        row = client.fetchone(
            "SELECT payload_json FROM strategy_spec WHERE strategy_id = ?",
            (spec.strategy_id,),
        )
        assert row is not None
        legacy_payload = cast(dict[str, Any], json_loads(str(row["payload_json"])))
        legacy_reg = dict(legacy_payload["regime"])
        legacy_reg.pop("breadth_min_ratio", None)
        legacy_reg.pop("trailing_stop_rate", None)
        legacy_reg["breadth_min_pct"] = 30.0
        legacy_reg["trailing_stop_pct"] = 0.08
        legacy_payload["regime"] = legacy_reg
        client.execute(
            "UPDATE strategy_spec SET payload_json = ? WHERE strategy_id = ?",
            (json_dumps(legacy_payload, sort_keys=True), spec.strategy_id),
        )
        client.commit()

        reloaded = store.get(spec.strategy_id)
        assert reloaded == spec
        assert reloaded.regime.breadth_min_ratio == pytest.approx(0.30)
        assert reloaded.regime.trailing_stop_rate == pytest.approx(0.08)
        assert reloaded.spec_hash == _GOLDEN_BASELINE_HASH

        # Verify 8-decimal legacy pct (10-decimal ratio, e.g. 1/3 -> 33.33333333)
        # round-trips with bit-identical spec_hash and zero precision truncation.
        from dataclasses import replace

        high_prec_spec = replace(
            _baseline_spec(
                regime=RegimeExitBlock(
                    macro_regime_filter="risk_on_only",
                    breadth_min_ratio=1.0 / 3.0,
                    trailing_stop_rate=0.08,
                    april_small_cap_empty=True,
                    benchmark_ma_window=20,
                )
            ),
            strategy_id="high-prec-breadth-check",
        )
        store.create_draft(high_prec_spec)
        hp_row = client.fetchone(
            "SELECT payload_json FROM strategy_spec WHERE strategy_id = ?",
            (high_prec_spec.strategy_id,),
        )
        assert hp_row is not None
        hp_payload = cast(dict[str, Any], json_loads(str(hp_row["payload_json"])))
        hp_reg = dict(hp_payload["regime"])
        hp_reg.pop("breadth_min_ratio", None)
        hp_reg["breadth_min_pct"] = 33.33333333
        hp_payload["regime"] = hp_reg
        client.execute(
            "UPDATE strategy_spec SET payload_json = ? WHERE strategy_id = ?",
            (json_dumps(hp_payload, sort_keys=True), high_prec_spec.strategy_id),
        )
        client.commit()
        reloaded_hp = store.get(high_prec_spec.strategy_id)
        assert reloaded_hp == high_prec_spec
        assert reloaded_hp.regime.breadth_min_ratio == 0.3333333333
        assert reloaded_hp.spec_hash == high_prec_spec.spec_hash
    finally:
        pool.close_all()
