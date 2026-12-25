"""Pure zero-I/O Top-K monthly concentration ablation, Q4/Q5 inversion & scope math."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "ConcentrationAblationCurvePoint",
    "ConcentrationAblationResult",
    "MonthlyReturnPoint",
    "Q4Q5InversionPair",
    "StudyMonthObservationInput",
    "StudyValidationScope",
    "StudyValidationScopeEvaluation",
    "StudyValidationScopeRow",
    "compute_top_k_concentration_ablation",
    "detect_q4_q5_inversions",
    "evaluate_study_validation_scope",
]

_ZERO_TOL = 1e-9

type StudyValidationScope = Literal[
    "all_crash_3of3",
    "failed_only_2of3",
    "inversion_pair",
    "full",
]


@dataclass(frozen=True, slots=True)
class MonthlyReturnPoint:
    """One monthly quantile return & Rank IC observation (decimal returns)."""

    month: str
    q5_return: float
    q4_return: float | None = None
    benchmark_return: float | None = None
    rank_ic: float | None = None
    regime: str | None = None


@dataclass(frozen=True, slots=True)
class ConcentrationAblationCurvePoint:
    """Aligned full-sample vs ablated Q5 NAV point for one month."""

    month: str
    full_q5_nav: float
    ablated_q5_nav: float
    q5_return_rate: float
    is_ablated: bool


@dataclass(frozen=True, slots=True)
class ConcentrationAblationResult:
    """Top-K monthly concentration ablation result comparing full vs ablated Q5."""

    top_k: int
    ablated_months: tuple[str, ...]
    full_total_return_rate: float
    ablated_total_return_rate: float
    return_reduction_pp: float
    concentration_share_ratio: float | None
    curve_points: tuple[ConcentrationAblationCurvePoint, ...]


@dataclass(frozen=True, slots=True)
class Q4Q5InversionPair:
    """One month where Q4 strictly outperformed Q5 (inversion anomaly)."""

    month: str
    q4_return_rate: float
    q5_return_rate: float
    inversion_gap_pp: float
    rank_ic: float | None = None
    regime: str | None = None


@dataclass(frozen=True, slots=True)
class StudyMonthObservationInput:
    """Monthly IC observation passed into study validation scope evaluation."""

    month: str
    raw_ic: float
    post_filter_ic: float | None = None
    regime: str | None = None
    q4_return: float | None = None
    q5_return: float | None = None


@dataclass(frozen=True, slots=True)
class StudyValidationScopeRow:
    """Evaluated scope row preserving excluded rows in-place with explicit reason."""

    month: str
    raw_ic: float
    post_filter_ic: float | None
    regime: str | None
    included: bool
    exclusion_reason: str | None


@dataclass(frozen=True, slots=True)
class StudyValidationScopeEvaluation:
    """Evaluated validation scope summary (e.g. ``3 / 3`` vs ``2 / 3``)."""

    validation_scope: StudyValidationScope
    total_count: int
    included_count: int
    scope_ratio_label: str
    mean_included_ic: float | None
    mean_post_filter_ic: float | None
    rows: tuple[StudyValidationScopeRow, ...]


def compute_top_k_concentration_ablation(
    points: Sequence[MonthlyReturnPoint],
    *,
    top_k: int = 2,
    explicit_ablated_months: Sequence[str] | None = None,
) -> ConcentrationAblationResult:
    """Compute full-sample vs Top-K ablated Q5 NAV curves and pp reduction."""
    if top_k < 0:
        raise ValueError("top_k must be >= 0")

    ordered = tuple(sorted(points, key=lambda p: p.month))
    if not ordered:
        return ConcentrationAblationResult(
            top_k=top_k,
            ablated_months=(),
            full_total_return_rate=0.0,
            ablated_total_return_rate=0.0,
            return_reduction_pp=0.0,
            concentration_share_ratio=None,
            curve_points=(),
        )

    if explicit_ablated_months is not None:
        valid_months = {p.month for p in ordered}
        ablated_set = {m for m in explicit_ablated_months if m in valid_months}
    else:
        ranked = sorted(
            (p for p in ordered if math.isfinite(p.q5_return)),
            key=lambda p: (-p.q5_return, p.month),
        )
        ablated_set = {p.month for p in ranked[:top_k]}

    ablated_months = tuple(p.month for p in ordered if p.month in ablated_set)

    full_nav = 1.0
    ablated_nav = 1.0
    curve_points: list[ConcentrationAblationCurvePoint] = []
    for p in ordered:
        ret = p.q5_return if math.isfinite(p.q5_return) else 0.0
        is_ablated = p.month in ablated_set
        full_nav *= 1.0 + ret
        if not is_ablated:
            ablated_nav *= 1.0 + ret
        curve_points.append(
            ConcentrationAblationCurvePoint(
                month=p.month,
                full_q5_nav=round(full_nav, 8),
                ablated_q5_nav=round(ablated_nav, 8),
                q5_return_rate=round(ret, 8),
                is_ablated=is_ablated,
            )
        )

    full_ret_rate = full_nav - 1.0
    ablated_ret_rate = ablated_nav - 1.0
    reduction_pp = (full_ret_rate - ablated_ret_rate) * 100.0
    share_ratio: float | None = (
        round((full_ret_rate - ablated_ret_rate) / full_ret_rate, 6)
        if abs(full_ret_rate * 100.0) > _ZERO_TOL
        else None
    )

    return ConcentrationAblationResult(
        top_k=len(ablated_months) if explicit_ablated_months is not None else top_k,
        ablated_months=ablated_months,
        full_total_return_rate=round(full_ret_rate, 8),
        ablated_total_return_rate=round(ablated_ret_rate, 8),
        return_reduction_pp=round(reduction_pp, 6),
        concentration_share_ratio=share_ratio,
        curve_points=tuple(curve_points),
    )


def detect_q4_q5_inversions(
    points: Sequence[MonthlyReturnPoint],
    *,
    min_inversion_gap: float = 0.0,
) -> tuple[Q4Q5InversionPair, ...]:
    """Detect all months where Q4 return strictly exceeds Q5 return."""
    inversions: list[Q4Q5InversionPair] = []
    for p in sorted(points, key=lambda item: item.month):
        if p.q4_return is None:
            continue
        if not (math.isfinite(p.q4_return) and math.isfinite(p.q5_return)):
            continue
        gap = p.q4_return - p.q5_return
        if gap > min_inversion_gap:
            inversions.append(
                Q4Q5InversionPair(
                    month=p.month,
                    q4_return_rate=round(p.q4_return, 8),
                    q5_return_rate=round(p.q5_return, 8),
                    inversion_gap_pp=round(gap * 100.0, 6),
                    rank_ic=p.rank_ic,
                    regime=p.regime,
                )
            )
    return tuple(inversions)


def evaluate_study_validation_scope(
    observations: Sequence[StudyMonthObservationInput],
    *,
    validation_scope: StudyValidationScope,
    ablated_months: Sequence[str] = (),
) -> StudyValidationScopeEvaluation:
    """
    Evaluate 3/3 vs 2/3 validation scope preserving excluded rows in-place.

    Rules:
    - Never drops excluded months from the returned ``rows`` tuple.
    - Under ``failed_only_2of3``, positive-IC months remain in-place with
      ``included=False``, explicit ``exclusion_reason``, and ``post_filter_ic=None``.
    - Missing ``post_filter_ic`` stays ``None`` (never zero-filled).
    """
    ablated_set = set(ablated_months)
    rows: list[StudyValidationScopeRow] = []
    included_raw_ics: list[float] = []
    included_post_ics: list[float] = []

    for obs in observations:
        included = True
        exclusion_reason: str | None = None
        post_ic: float | None = obs.post_filter_ic

        if obs.month in ablated_set:
            included = False
            exclusion_reason = "本次未纳入 · 收益集中度消融剔除月"
            post_ic = None
        elif validation_scope == "failed_only_2of3" and obs.raw_ic > 0.0:
            included = False
            exclusion_reason = "本次未纳入 · 原读数为正"
            post_ic = None
        elif validation_scope == "inversion_pair":
            is_inverted = (
                obs.q4_return is not None
                and obs.q5_return is not None
                and obs.q4_return > obs.q5_return
            )
            if not is_inverted:
                included = False
                exclusion_reason = "本次未纳入 · 非 Q4/Q5 倒挂月"
                post_ic = None

        if included:
            included_raw_ics.append(obs.raw_ic)
            if post_ic is not None:
                included_post_ics.append(post_ic)

        rows.append(
            StudyValidationScopeRow(
                month=obs.month,
                raw_ic=obs.raw_ic,
                post_filter_ic=post_ic,
                regime=obs.regime,
                included=included,
                exclusion_reason=exclusion_reason,
            )
        )

    total = len(rows)
    included_count = len(included_raw_ics)
    mean_raw = (
        round(sum(included_raw_ics) / included_count, 6) if included_count > 0 else None
    )
    mean_post = (
        round(sum(included_post_ics) / len(included_post_ics), 6)
        if included_post_ics
        else None
    )
    return StudyValidationScopeEvaluation(
        validation_scope=validation_scope,
        total_count=total,
        included_count=included_count,
        scope_ratio_label=f"{included_count} / {total}",
        mean_included_ic=mean_raw,
        mean_post_filter_ic=mean_post,
        rows=tuple(rows),
    )
