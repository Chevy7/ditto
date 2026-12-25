"""Unit tests for C2.1 ``regime_rule_v1`` and C2.2 dynamic N/E/K/L scope math."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from ditto_analysis.research.benchmark_regime import (
    REGIME_RULE_VERSION,
    classify_monthly_benchmark_regimes,
)
from ditto_analysis.research.concentration_ablation import (
    StudyMonthObservationInput,
    evaluate_study_validation_scope,
)


def _month_bars(
    year: int,
    month: int,
    start_close: float,
    end_close: float,
    *,
    count: int = 12,
    dip_close: float | None = None,
) -> list[tuple[date, float]]:
    out: list[tuple[date, float]] = []
    d = date(year, month, 1)
    for i in range(count):
        if i == 0:
            val = start_close
        elif dip_close is not None and i == count // 2:
            val = dip_close
        elif i == count - 1:
            val = end_close
        else:
            frac = i / max(1, count - 1)
            val = start_close + (end_close - start_close) * frac
        out.append((d, round(val, 4)))
        d += timedelta(days=1)
    return out


def test_regime_rule_v1_thresholds_carry_forward_and_undetermined() -> None:
    """Verify frozen D1 v1.0 thresholds, <10d, unclosed month, and carry-forward."""
    bars = [
        # 2025-12 anchor month (missing prev-month anchor -> undetermined)
        *_month_bars(2025, 12, 100.0, 100.0, count=12),
        # 2026-01 crash via R_m = -7% <= -6%
        *_month_bars(2026, 1, 99.0, 93.0, count=12),
        # 2026-02 sparse (<10 days -> undetermined; does NOT erase prev crash flag)
        *_month_bars(2026, 2, 93.5, 94.0, count=5),
        # 2026-03 recovery (prev determined month was crash, R_m = +2.13% >= +2%)
        *_month_bars(2026, 3, 94.0, 96.0, count=12),
        # 2026-04 uptrend (R_m = +5.2% >= +4%, DD > -5%)
        *_month_bars(2026, 4, 96.5, 101.0, count=12),
        # 2026-05 oscillation (R_m = +1.0%)
        *_month_bars(2026, 5, 101.0, 102.0, count=12),
        # 2026-06 crash via intra-month DD <= -8% even though R_m = -1%
        *_month_bars(2026, 6, 102.0, 101.0, count=12, dip_close=93.0),
        # 2026-07 unclosed current month at mid-month POST_CLOSE
        *_month_bars(2026, 7, 101.0, 105.0, count=11),
    ]
    res = classify_monthly_benchmark_regimes(
        bars,
        benchmark_code="000300.SH",
        as_of_date=date(2026, 7, 15),
        phase="POST_CLOSE",
    )
    by_m = {r.month: r for r in res}
    assert by_m["2025-12"].regime == "undetermined"
    assert by_m["2025-12"].rule_version == REGIME_RULE_VERSION
    assert by_m["2026-01"].regime == "crash"
    assert by_m["2026-02"].regime == "undetermined"
    assert by_m["2026-03"].regime == "recovery"
    assert by_m["2026-04"].regime == "uptrend"
    assert by_m["2026-05"].regime == "oscillation"
    assert by_m["2026-06"].regime == "crash"
    assert by_m["2026-07"].regime == "undetermined"
    assert "未完结" in by_m["2026-07"].regime_reason


def test_regime_rule_v1_strictly_respects_pre_open_truncation() -> None:
    """PRE_OPEN(D) must exclude bar D so future crash sentinel does not leak."""
    bars = [
        *_month_bars(2026, 1, 100.0, 100.0, count=12),
        *_month_bars(2026, 2, 100.0, 105.0, count=12),
    ]
    # Add future bar on 2026-02-28 with -30% crash
    bars_with_sentinel = [*bars, (date(2026, 2, 28), 70.0)]
    at_pre_open = classify_monthly_benchmark_regimes(
        bars_with_sentinel,
        as_of_date=date(2026, 2, 28),
        phase="PRE_OPEN",
        closed_months=frozenset({"2026-01", "2026-02"}),
    )
    assert at_pre_open[-1].regime == "uptrend"
    at_post_close = classify_monthly_benchmark_regimes(
        bars_with_sentinel,
        as_of_date=date(2026, 2, 28),
        phase="POST_CLOSE",
        closed_months=frozenset({"2026-01", "2026-02"}),
    )
    assert at_post_close[-1].regime == "crash"


def test_scope_evaluation_all_six_synthetic_cases_and_invariants() -> None:
    """Verify all 6 synthetic C2.2 table cases plus duplicate rejection & sign."""
    # Case 1: 7 determined months, 0 crash months -> E/N = 0/7, empty scope, no ratio
    no_crash = [
        StudyMonthObservationInput(
            month=f"2026-{m:02d}", raw_ic=0.03, regime="oscillation"
        )
        for m in range(1, 8)
    ]
    ev1 = evaluate_study_validation_scope(
        no_crash, validation_scope="all_target_regime"
    )
    assert (ev1.total_month_count, ev1.eligible_regime_month_count) == (7, 0)
    assert (ev1.included_month_count, ev1.paired_post_filter_month_count) == (0, 0)
    assert ev1.is_empty_scope is True
    assert ev1.coverage_ratio_label == "0 / 7"
    assert ev1.scope_ratio_label == "—"
    assert ev1.mean_ic_delta is None

    # Case 2: 7 months with 2 crash months, all positive IC -> E/N=2/7, failed=0/2
    two_crash_pos = [
        StudyMonthObservationInput(
            month=f"2026-{m:02d}",
            raw_ic=0.04,
            regime="crash" if m in {3, 6} else "uptrend",
        )
        for m in range(1, 8)
    ]
    ev2_all = evaluate_study_validation_scope(
        two_crash_pos, validation_scope="all_target_regime"
    )
    ev2_fail = evaluate_study_validation_scope(
        two_crash_pos, validation_scope="failed_only"
    )
    assert ev2_all.coverage_ratio_label == "2 / 7"
    assert ev2_all.scope_ratio_label == "2 / 2"
    assert ev2_fail.scope_ratio_label == "0 / 2"
    assert ev2_fail.included_month_count == 0

    # Case 3 & 4: V15 3 target months (-0.02, -0.03, +0.10), paired L=1 then L=0
    v15_obs = [
        StudyMonthObservationInput(
            month="2025-09", raw_ic=-0.02, post_filter_ic=0.01, regime="crash"
        ),
        StudyMonthObservationInput(
            month="2026-03", raw_ic=-0.03, post_filter_ic=None, regime="crash"
        ),
        StudyMonthObservationInput(
            month="2026-09", raw_ic=0.10, post_filter_ic=None, regime="crash"
        ),
    ]
    ev3_all = evaluate_study_validation_scope(
        v15_obs, validation_scope="all_target_regime"
    )
    ev3_fail = evaluate_study_validation_scope(v15_obs, validation_scope="failed_only")
    assert ev3_all.scope_ratio_label == "3 / 3"
    assert ev3_fail.scope_ratio_label == "2 / 3"
    assert ev3_fail.paired_post_filter_month_count == 1
    assert ev3_fail.mean_ic_delta == pytest.approx(0.03, abs=1e-6)
    assert ev3_fail.rows[2].included is False
    assert ev3_fail.rows[2].month == "2026-09"

    # Drop post_filter_ic -> L=0, improvement blank
    v15_unpaired = [
        StudyMonthObservationInput(month="2025-09", raw_ic=-0.02, regime="crash"),
        StudyMonthObservationInput(month="2026-03", raw_ic=-0.03, regime="crash"),
        StudyMonthObservationInput(month="2026-09", raw_ic=0.10, regime="crash"),
    ]
    ev4 = evaluate_study_validation_scope(v15_unpaired, validation_scope="failed_only")
    assert (ev4.included_month_count, ev4.paired_post_filter_month_count) == (2, 0)
    assert ev4.mean_ic_delta is None

    # Case 5: undetermined, calibrated zero IC (non-failed), missing IC (pending)
    edge_obs = [
        StudyMonthObservationInput(month="2026-01", raw_ic=0.0, regime="crash"),
        StudyMonthObservationInput(month="2026-02", raw_ic=None, regime="crash"),
        StudyMonthObservationInput(
            month="2026-03", raw_ic=-0.05, regime="undetermined"
        ),
    ]
    ev5 = evaluate_study_validation_scope(edge_obs, validation_scope="failed_only")
    assert ev5.undetermined_count == 1
    assert ev5.is_empty_scope is False
    assert ev5.rows[0].failure_status == "non_failed_zero"
    assert ev5.rows[0].included is False
    assert ev5.rows[1].failure_status == "pending"
    assert ev5.rows[1].included is False
    assert ev5.rows[0].is_inverted is None

    # Case 6: explicit ablation updates K and L; duplicate month rejected
    ev6 = evaluate_study_validation_scope(
        v15_obs,
        validation_scope="failed_only",
        ablated_months=("2025-09",),
    )
    assert (ev6.included_month_count, ev6.paired_post_filter_month_count) == (1, 0)
    assert 0 <= ev6.paired_post_filter_month_count <= ev6.included_month_count
    assert ev6.included_month_count <= ev6.eligible_regime_month_count
    assert ev6.eligible_regime_month_count <= ev6.total_month_count

    with pytest.raises(ValueError, match="Duplicate observation month"):
        evaluate_study_validation_scope(
            [v15_obs[0], v15_obs[0]], validation_scope="full"
        )

    # Direction sign -1 flips positive raw_ic into negative calibrated failure
    ev_neg = evaluate_study_validation_scope(
        [StudyMonthObservationInput(month="2026-01", raw_ic=0.05, regime="crash")],
        validation_scope="failed_only",
        direction_sign=-1,
    )
    assert ev_neg.rows[0].calibrated_ic == pytest.approx(-0.05)
    assert ev_neg.rows[0].failure_status == "failed"
    assert ev_neg.rows[0].included is True

    with pytest.raises(ValueError, match="duplicate benchmark trade_date"):
        classify_monthly_benchmark_regimes(
            [(date(2026, 1, 15), 100.0), (date(2026, 1, 15), 101.0)],
            benchmark_code="000300.SH",
        )
