"""Unit tests for Top-K concentration ablation, Q4/Q5 inversion & 3/3 vs 2/3 scope."""

from __future__ import annotations

import pytest
from ditto_analysis.research.concentration_ablation import (
    MonthlyReturnPoint,
    StudyMonthObservationInput,
    compute_top_k_concentration_ablation,
    detect_q4_q5_inversions,
    evaluate_study_validation_scope,
)


@pytest.mark.unit
def test_top_2_concentration_ablation_returns_exact_curves_and_pp_reduction() -> None:
    """Ablating top-2 monthly returns produces exact compounded curves & pp drop."""
    points = (
        MonthlyReturnPoint(month="2026-01", q5_return=0.02, q4_return=0.01),
        MonthlyReturnPoint(month="2026-02", q5_return=0.20, q4_return=0.05),  # top 1
        MonthlyReturnPoint(month="2026-03", q5_return=-0.05, q4_return=-0.02),
        MonthlyReturnPoint(month="2026-04", q5_return=0.10, q4_return=0.04),  # top 2
        MonthlyReturnPoint(month="2026-05", q5_return=0.03, q4_return=0.02),
    )
    result = compute_top_k_concentration_ablation(points, top_k=2)

    assert result.ablated_months == ("2026-02", "2026-04")
    # Independent worked calculation:
    # Full NAV = 1.02 * 1.20 * 0.95 * 1.10 * 1.03 = 1.3174524 -> +31.74524%
    # Ablated NAV (2026-02 & 2026-04 set to 0%):
    # 1.02 * 1.0 * 0.95 * 1.0 * 1.03 = 0.99807 -> -0.193%
    assert result.full_total_return_rate == pytest.approx(0.3174524, abs=1e-6)
    assert result.ablated_total_return_rate == pytest.approx(-0.00193, abs=1e-6)
    assert result.return_reduction_pp == pytest.approx(31.93824, abs=1e-4)
    assert len(result.curve_points) == 5
    assert [p.is_ablated for p in result.curve_points] == [
        False,
        True,
        False,
        True,
        False,
    ]
    assert result.curve_points[-1].full_q5_nav == pytest.approx(1.3174524, abs=1e-6)
    assert result.curve_points[-1].ablated_q5_nav == pytest.approx(0.99807, abs=1e-6)


@pytest.mark.unit
def test_q4_q5_inversion_detector_identifies_exact_inverted_months() -> None:
    """Q4/Q5 inversion detector surfaces months where Q4 strictly beats Q5."""
    points = (
        MonthlyReturnPoint(
            month="2026-01", q5_return=0.05, q4_return=0.02, rank_ic=0.08
        ),
        MonthlyReturnPoint(
            month="2026-02",
            q5_return=-0.03,
            q4_return=0.015,
            rank_ic=-0.04,
            regime="crash",
        ),
        MonthlyReturnPoint(
            month="2026-03",
            q5_return=0.01,
            q4_return=0.022,
            rank_ic=0.01,
            regime="chop",
        ),
    )
    inversions = detect_q4_q5_inversions(points)
    assert len(inversions) == 2
    assert inversions[0].month == "2026-02"
    assert inversions[0].inversion_gap_pp == pytest.approx(4.5, abs=1e-6)
    assert inversions[1].month == "2026-03"
    assert inversions[1].inversion_gap_pp == pytest.approx(1.2, abs=1e-6)


@pytest.mark.unit
def test_study_validation_scope_2of3_keeps_positive_month_inplace() -> None:
    """Switching 3/3 -> 2/3 keeps positive month in-place with null post_filter_ic."""
    observations = (
        StudyMonthObservationInput(
            month="2026-03",
            raw_ic=-0.08,
            post_filter_ic=0.02,
            regime="crash",
        ),
        StudyMonthObservationInput(
            month="2026-06",
            raw_ic=-0.05,
            post_filter_ic=None,  # Unevaluated -> MUST stay None, never 0.0
            regime="crash",
        ),
        StudyMonthObservationInput(
            month="2026-09",
            raw_ic=0.10,
            post_filter_ic=0.11,
            regime="crash",
        ),
    )

    eval_3of3 = evaluate_study_validation_scope(
        observations, validation_scope="all_target_regime"
    )
    assert eval_3of3.included_count == 3
    assert eval_3of3.total_count == 3
    assert eval_3of3.scope_ratio_label == "3 / 3"
    assert [r.month for r in eval_3of3.rows] == ["2026-03", "2026-06", "2026-09"]
    assert all(r.included for r in eval_3of3.rows)
    assert eval_3of3.rows[1].post_filter_ic is None

    eval_2of3 = evaluate_study_validation_scope(
        observations, validation_scope="failed_only"
    )
    assert eval_2of3.included_count == 2
    assert eval_2of3.total_count == 3
    assert eval_2of3.scope_ratio_label == "2 / 3"
    # Positive month 2026-09 stays at index 2 in-place!
    assert [r.month for r in eval_2of3.rows] == ["2026-03", "2026-06", "2026-09"]
    assert eval_2of3.rows[0].included is True
    assert eval_2of3.rows[1].included is True
    assert eval_2of3.rows[1].post_filter_ic is None
    assert eval_2of3.rows[2].included is False
    assert eval_2of3.rows[2].exclusion_reason is not None
    assert "未纳入" in eval_2of3.rows[2].exclusion_reason
    assert eval_2of3.rows[2].post_filter_ic is None
    assert eval_2of3.mean_included_ic == pytest.approx((-0.08 - 0.05) / 2.0, abs=1e-6)


@pytest.mark.unit
def test_g1_inversion_pair_excludes_unclosed_or_short_months() -> None:
    """G1: closed >=10d missing-benchmark inversion joins E; <10d/unclosed excluded."""
    observations = (
        StudyMonthObservationInput(
            month="2026-04",
            raw_ic=-0.03,
            regime="undetermined",
            regime_reason="缺少独立宽基基准序列, 环境未判定",
            trading_days=15,
            q4_return=0.04,
            q5_return=0.01,
        ),
        StudyMonthObservationInput(
            month="2026-05",
            raw_ic=-0.05,
            regime="crash",
            trading_days=3,
            q4_return=0.05,
            q5_return=-0.02,
        ),
        StudyMonthObservationInput(
            month="2026-06",
            raw_ic=-0.02,
            regime="undetermined",
            regime_reason="当月未完结",
            trading_days=12,
            q4_return=0.03,
            q5_return=0.00,
        ),
        StudyMonthObservationInput(
            month="2026-07",
            raw_ic=-0.01,
            regime="undetermined",
            trading_days=14,
            q4_return=0.02,
            q5_return=-0.01,
            is_unclosed=True,
        ),
        StudyMonthObservationInput(
            month="2026-08",
            raw_ic=-0.02,
            regime="undetermined",
            trading_days=9,
            q4_return=0.03,
            q5_return=0.01,
        ),
        StudyMonthObservationInput(
            month="2026-09",
            raw_ic=-0.02,
            regime="undetermined",
            trading_days=10,
            q4_return=0.03,
            q5_return=0.01,
        ),
    )

    res = evaluate_study_validation_scope(
        observations, validation_scope="inversion_pair"
    )
    assert res.eligible_regime_month_count == 2
    assert res.included_month_count == 2
    assert res.scope_ratio_label == "2 / 2"
    by_month = {r.month: r for r in res.rows}
    assert by_month["2026-04"].included is True
    assert by_month["2026-09"].included is True
    for excluded_ym in ("2026-05", "2026-06", "2026-07", "2026-08"):
        row = by_month[excluded_ym]
        assert row.included is False
        assert row.exclusion_reason == "本次未纳入 · 当月未完结或有效交易日不足 10 日"


@pytest.mark.unit
def test_seven_month_holding_period_controls() -> None:
    for rates, omitted, full, stressed in [
        (
            [
                0.004265,
                0.01593671,
                0.01585535,
                0.01430443,
                0.03150379,
                0.0461286,
                0.02786027,
            ],
            ("2026-03", "2026-04"),
            16.60,
            8.06,
        ),
        (
            [
                0.00231152,
                0.00136725,
                0.00118202,
                0.00263124,
                0.0004784,
                0.02288393,
                0.02553877,
            ],
            ("2026-04", "2026-05"),
            5.74,
            0.80,
        ),
    ]:
        months = (
            "2025-11",
            "2025-12",
            "2026-01",
            "2026-02",
            "2026-03",
            "2026-04",
            "2026-05",
        )
        points = tuple(
            MonthlyReturnPoint(month=month, q5_return=rate)
            for month, rate in zip(months, rates, strict=True)
        )
        curve = compute_top_k_concentration_ablation(points, top_k=2)
        assert tuple(sorted(curve.ablated_months)) == omitted
        base = stress = 1.0
        for row, pt in zip(curve.curve_points, points, strict=True):
            base *= 1 + pt.q5_return
            stress *= 1 + (0 if pt.month in omitted else pt.q5_return)
            assert row.month == pt.month
            assert row.full_q5_nav == pytest.approx(base, abs=1e-8)
            assert row.ablated_q5_nav == pytest.approx(stress, abs=1e-8)
        assert round((base - 1) * 100, 2) == full
        assert round((stress - 1) * 100, 2) == stressed
