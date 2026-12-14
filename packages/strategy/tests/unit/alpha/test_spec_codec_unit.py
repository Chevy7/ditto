"""Canonical StrategySpec JSON codec and content-hash tests."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest
from ditto_kernel.order import OrderType
from ditto_kernel.strategy import ImpactModel
from ditto_strategy.alpha.spec_codec import (
    canonical_spec_bytes,
    canonical_spec_hash,
    canonical_spec_payload,
)
from ditto_strategy.alpha.specs import (
    ConstraintSpec,
    CostModelSpec,
    ExecutionSpec,
    ParamConstraint,
    ScorerSpec,
    SelectorSpec,
    StrategySpec,
)
from ditto_strategy.errors import StrategySpecError


def _make_spec(*, reversed_params: bool = False) -> StrategySpec:
    params: dict[str, object] = (
        {"lookback": 60, "cash_target": 0.05}
        if not reversed_params
        else {"cash_target": 0.05, "lookback": 60}
    )
    return StrategySpec(
        strategy_id="etf-alpha",
        name="ETF Alpha",
        template="etf_rotation",
        universe="csi_etf_broad",
        asset_class="etf",
        scorer=ScorerSpec(method="rank", params={"ascending": False}),
        selector=SelectorSpec(method="top_k", params={"k": 3}),
        execution=ExecutionSpec(
            frequency="W",
            method="calendar",
            cost_model=CostModelSpec(
                commission_rate=0.0003,
                slippage_bps=3.0,
                impact_model=ImpactModel.NONE,
            ),
            default_order_type=OrderType.MARKET,
        ),
        constraints=(
            ConstraintSpec(
                type="max_weight_per_instrument",
                params={"max_weight": 0.4},
                priority=1,
            ),
        ),
        benchmark="000300.SH",
        params=params,
        param_constraints=(
            ParamConstraint(
                name="lookback",
                dtype="int",
                min_value=20,
                max_value=120,
                step=20,
            ),
        ),
        tags=("baseline", "ui-tag"),
        signal_expressions=("momentum_1m", "volatility_factor"),
        signal_weights=(0.7, 0.3),
        required_datasets=("etf_daily",),
    )


def test_canonical_hash_is_64_char_lowercase_hex_and_key_order_invariant() -> None:
    a = _make_spec(reversed_params=False)
    b = _make_spec(reversed_params=True)

    digest = canonical_spec_hash(a)
    assert re.fullmatch(r"[0-9a-f]{64}", digest) is not None
    assert canonical_spec_bytes(a) == canonical_spec_bytes(b)
    assert digest == canonical_spec_hash(b)


def test_non_execution_metadata_does_not_affect_canonical_hash() -> None:
    base = _make_spec()
    renamed = replace(base, name="Renamed ETF Alpha", tags=("other",))
    assert canonical_spec_hash(base) == canonical_spec_hash(renamed)
    payload = canonical_spec_payload(base)
    assert "name" not in payload
    assert "tags" not in payload


def test_default_unit_signal_weights_match_explicit_unit_weights() -> None:
    implicit = replace(_make_spec(), signal_weights=())
    explicit = replace(_make_spec(), signal_weights=(1.0, 1.0))
    assert canonical_spec_hash(implicit) == canonical_spec_hash(explicit)


@pytest.mark.parametrize(
    ("label", "mutated"),
    [
        ("template", replace(_make_spec(), template="etf_trend_swing")),
        ("universe", replace(_make_spec(), universe="csi_300")),
        ("benchmark", replace(_make_spec(), benchmark="000905.SH")),
        ("params", replace(_make_spec(), params={"lookback": 40, "cash_target": 0.05})),
        ("selector", replace(_make_spec(), selector=SelectorSpec(params={"k": 5}))),
        (
            "execution",
            replace(
                _make_spec(),
                execution=ExecutionSpec(frequency="M"),
            ),
        ),
        (
            "required_datasets",
            replace(_make_spec(), required_datasets=("stock_daily",)),
        ),
    ],
)
def test_execution_field_mutation_changes_canonical_hash(
    label: str,
    mutated: StrategySpec,
) -> None:
    assert label
    assert canonical_spec_hash(_make_spec()) != canonical_spec_hash(mutated)


def test_codec_rejects_non_spec_and_non_finite_floats() -> None:
    with pytest.raises(StrategySpecError):
        canonical_spec_hash("not-a-spec")  # ty: ignore[invalid-argument-type]

    bad_float = replace(_make_spec(), params={"cash_target": float("nan")})
    with pytest.raises(StrategySpecError):
        canonical_spec_bytes(bad_float)
