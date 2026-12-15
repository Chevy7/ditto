"""Hypothesis property tests for cross-section and time-series expression invariants."""

from __future__ import annotations

import math

import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from packages.features.tests.unit._expression_helpers import cx
from polars.testing import assert_frame_equal

_ENTITIES = ("A", "B", "C", "D")


@st.composite
def _panel_frame(draw: st.DrawFn) -> pl.DataFrame:
    n_dates = draw(st.integers(min_value=3, max_value=6))
    rows_id: list[str] = []
    rows_dt: list[int] = []
    rows_val: list[float] = []
    for inst in _ENTITIES:
        for dt in range(1, n_dates + 1):
            rows_id.append(inst)
            rows_dt.append(dt)
            rows_val.append(
                draw(
                    st.floats(
                        min_value=-500.0,
                        max_value=500.0,
                        allow_nan=False,
                        allow_infinity=False,
                    )
                )
            )
    return pl.DataFrame(
        {"instrument_id": rows_id, "trade_date": rows_dt, "x": rows_val}
    ).sort(["instrument_id", "trade_date"])


@pytest.mark.pit
@settings(max_examples=35, deadline=None)
@given(
    df=_panel_frame(),
    seed=st.integers(min_value=0, max_value=10_000),
    future_extreme=st.floats(
        min_value=1_000_000.0,
        max_value=10_000_000.0,
        allow_nan=False,
        allow_infinity=False,
    ),
)
def test_cross_section_permutation_invariance_bounds_and_pit_isolation(
    df: pl.DataFrame, seed: int, future_extreme: float
) -> None:
    (rank_e,) = cx.compile_call("cs_rank", cx.col("x"))
    (demean_e,) = cx.compile_call("cs_demean", cx.col("x"))
    (scale_e,) = cx.compile_call("cs_scale", cx.col("x"))

    def _eval(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.select(
            "instrument_id",
            "trade_date",
            rank_e.alias("rank"),
            demean_e.alias("demean"),
            scale_e.alias("scale"),
        ).sort(["instrument_id", "trade_date"])

    base = _eval(df)
    shuffled = _eval(df.sample(fraction=1.0, shuffle=True, seed=seed))
    assert_frame_equal(base, shuffled, rel_tol=1e-9, abs_tol=1e-12)

    # cs_rank in (0, 1], cs_demean sums to ~0 per date, cs_scale L1 norm <= 1 + eps
    for dt_val in df["trade_date"].unique().to_list():
        grp = base.filter(pl.col("trade_date") == dt_val)
        ranks = [v for v in grp["rank"].to_list() if v is not None]
        assert all(0.0 < r <= 1.0 + 1e-12 for r in ranks)
        demean_sum = sum(v for v in grp["demean"].to_list() if v is not None)
        assert abs(demean_sum) <= 1e-7
        l1 = sum(abs(v) for v in grp["scale"].to_list() if v is not None)
        assert l1 <= 1.0 + 1e-9

    # PIT future isolation: appending extreme future dates leaves prior dates intact
    max_dt = max(int(v) for v in df["trade_date"].to_list())
    future_rows = pl.DataFrame(
        {
            "instrument_id": list(_ENTITIES),
            "trade_date": [max_dt + 1] * len(_ENTITIES),
            "x": [future_extreme, -future_extreme, future_extreme * 2.0, 0.0],
        }
    )
    with_future = _eval(pl.concat([df, future_rows])).filter(
        pl.col("trade_date") <= max_dt
    )
    assert base.equals(with_future, null_equal=True)


@pytest.mark.pit
@settings(max_examples=35, deadline=None)
@given(
    df=_panel_frame(),
    shift=st.floats(
        min_value=-200.0, max_value=200.0, allow_nan=False, allow_infinity=False
    ),
    future_shock=st.floats(
        min_value=10_000.0, max_value=1_000_000.0, allow_nan=False, allow_infinity=False
    ),
)
def test_time_series_causality_entity_isolation_and_shift_equivariance(
    df: pl.DataFrame, shift: float, future_shock: float
) -> None:
    (mean_e,) = cx.compile_call("ts_mean", cx.col("x"), cx.num(3))
    (delta_e,) = cx.compile_call("ts_delta", cx.col("x"), cx.num(2))

    def _eval(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.select(
            "instrument_id",
            "trade_date",
            mean_e.alias("m3"),
            delta_e.alias("d2"),
        ).sort(["instrument_id", "trade_date"])

    base = _eval(df)

    # Shift equivariance: ts_mean(x + c) == ts_mean(x) + c; ts_delta unchanged
    shifted = _eval(df.with_columns((pl.col("x") + shift).alias("x")))
    for b_m, s_m in zip(base["m3"].to_list(), shifted["m3"].to_list(), strict=True):
        if b_m is None:
            assert s_m is None
        else:
            assert s_m is not None
            assert math.isclose(s_m, b_m + shift, rel_tol=1e-7, abs_tol=1e-6)
    for b_d, s_d in zip(base["d2"].to_list(), shifted["d2"].to_list(), strict=True):
        if b_d is None:
            assert s_d is None
        else:
            assert s_d is not None
            assert math.isclose(s_d, b_d, rel_tol=1e-7, abs_tol=1e-6)

    # Cross-instrument isolation: mutating instrument B never affects instrument A
    mutated_b = df.with_columns(
        pl.when(pl.col("instrument_id") == "B")
        .then(pl.col("x") + future_shock)
        .otherwise(pl.col("x"))
        .alias("x")
    )
    a_base = base.filter(pl.col("instrument_id") == "A")
    a_mut = _eval(mutated_b).filter(pl.col("instrument_id") == "A")
    assert a_base.equals(a_mut, null_equal=True)

    # PIT strict temporal causality: mutating dates > cutoff leaves <= cutoff intact
    cutoff = 2
    mutated_future = df.with_columns(
        pl.when(pl.col("trade_date") > cutoff)
        .then(pl.col("x") + future_shock)
        .otherwise(pl.col("x"))
        .alias("x")
    )
    past_base = base.filter(pl.col("trade_date") <= cutoff)
    past_mut = _eval(mutated_future).filter(pl.col("trade_date") <= cutoff)
    assert past_base.equals(past_mut, null_equal=True)
