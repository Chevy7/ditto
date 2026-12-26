"""Pure zero-I/O Top-K monthly concentration ablation, Q4/Q5 inversion & scope math."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from ditto_analysis.research.benchmark_regime import (
    MIN_VALID_TRADING_DAYS,
    REGIME_RULE_VERSION,
    normalize_regime_label,
)

__all__ = [
    "ConcentrationAblationCurvePoint",
    "ConcentrationAblationResult",
    "MonthlyReturnPoint",
    "Q4Q5InversionPair",
    "StudyFailureStatus",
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
    "all_target_regime",
    "failed_only",
    "inversion_pair",
    "full",
]
type StudyFailureStatus = Literal[
    "failed",
    "non_failed_zero",
    "passed",
    "pending",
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
    """One month where Q4 return strictly exceeds Q5 return (inversion anomaly)."""

    month: str
    q4_return_rate: float
    q5_return_rate: float
    inversion_gap_pp: float
    rank_ic: float | None = None
    regime: str | None = None


@dataclass(frozen=True, slots=True)
class StudyMonthObservationInput:
    """Monthly IC & independent regime observation for scope evaluation."""

    month: str
    raw_ic: float | None
    post_filter_ic: float | None = None
    regime: str | None = None
    regime_reason: str | None = None
    trading_days: int | None = None
    benchmark_return: float | None = None
    benchmark_max_drawdown: float | None = None
    q4_return: float | None = None
    q5_return: float | None = None
    is_unclosed: bool = False


@dataclass(frozen=True, slots=True)
class StudyValidationScopeRow:
    """Evaluated scope row preserving excluded rows in-place with explicit reason."""

    month: str
    raw_ic: float | None
    calibrated_ic: float | None
    post_filter_ic: float | None
    regime: str | None
    regime_reason: str | None
    trading_days: int | None
    benchmark_return: float | None
    benchmark_max_drawdown: float | None
    q4_return: float | None
    q5_return: float | None
    is_inverted: bool | None
    failure_status: StudyFailureStatus
    included: bool
    exclusion_reason: str | None


@dataclass(frozen=True, slots=True)
class StudyValidationScopeEvaluation:
    """Evaluated validation scope summary with dynamic ``N / E / K / L`` counts."""

    validation_scope: StudyValidationScope
    target_regime: str
    rule_version: str | None
    direction_sign: Literal[1, -1]
    total_month_count: int
    eligible_regime_month_count: int
    included_month_count: int
    paired_post_filter_month_count: int
    undetermined_count: int
    is_empty_scope: bool
    coverage_ratio_label: str
    scope_ratio_label: str
    paired_ratio_label: str
    mean_included_ic: float | None
    mean_post_filter_ic: float | None
    mean_ic_delta: float | None
    rows: tuple[StudyValidationScopeRow, ...]

    @property
    def total_count(self) -> int:
        """Backward-compatible alias for ``total_month_count`` (``N``)."""
        return self.total_month_count

    @property
    def included_count(self) -> int:
        """Backward-compatible alias for ``included_month_count`` (``K``)."""
        return self.included_month_count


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


def _classify_failure_status(
    calibrated_ic: float | None,
) -> StudyFailureStatus:
    if calibrated_ic is None or not math.isfinite(calibrated_ic):
        return "pending"
    if calibrated_ic < 0.0:
        return "failed"
    if calibrated_ic == 0.0:
        return "non_failed_zero"
    return "passed"


def _is_observation_incomplete_for_inversion(obs: StudyMonthObservationInput) -> bool:
    return (
        obs.is_unclosed
        or (obs.regime_reason is not None and "当月未完结" in obs.regime_reason)
        or (obs.trading_days is not None and obs.trading_days < MIN_VALID_TRADING_DAYS)
    )


def _evaluate_row_inclusion(
    *,
    obs: StudyMonthObservationInput,
    normalized_regime: str,
    failure_status: StudyFailureStatus,
    is_inverted: bool | None,
    validation_scope: StudyValidationScope,
    target_regime: str,
    ablated_set: frozenset[str],
) -> tuple[bool, bool, str | None]:
    """Return ``(is_eligible, included, exclusion_reason)`` for one month."""
    if validation_scope == "inversion_pair":
        if _is_observation_incomplete_for_inversion(obs):
            return (
                False,
                False,
                f"本次未纳入 · 当月未完结或有效交易日不足 {MIN_VALID_TRADING_DAYS} 日",
            )
        if is_inverted is not True:
            reason = (
                "本次未纳入 · Q4/Q5 数据缺失待判"
                if is_inverted is None
                else "本次未纳入 · 非 Q4/Q5 倒挂月"
            )
            return False, False, reason
    elif validation_scope != "full" and normalized_regime != target_regime:
        reason = (
            (obs.regime_reason or "环境未判定 · 未纳入目标环境分母")
            if normalized_regime == "undetermined"
            else "非目标环境月 · 未纳入专项分母"
        )
        return False, False, reason

    if obs.month in ablated_set:
        return True, False, "本次未纳入 · 收益集中度消融剔除月"

    if validation_scope == "failed_only":
        if failure_status == "pending":
            return True, False, "本次未纳入 · IC 缺失待测"
        if failure_status == "non_failed_zero":
            return True, False, "本次未纳入 · 方向校正后 IC 为零(非失效)"
        if failure_status == "passed":
            return True, False, "本次未纳入 · 方向校正后读数为正"

    return True, True, None


def evaluate_study_validation_scope(
    observations: Sequence[StudyMonthObservationInput],
    *,
    validation_scope: StudyValidationScope,
    ablated_months: Sequence[str] = (),
    target_regime: str = "crash",
    direction_sign: Literal[1, -1] = 1,
    rule_version: str | None = REGIME_RULE_VERSION,
) -> StudyValidationScopeEvaluation:
    """
    Evaluate study validation scope with dynamic ``N / E / K / L`` denominators.

    Invariants:
    - Rejects duplicate ``month`` keys (fail closed against forged repeats).
    - Sorts chronologically by ``month`` and keeps excluded months in-place.
    - Enforces ``0 <= L <= K <= E <= N`` across target-regime scopes.
    - ``calibrated_ic = direction_sign * raw_ic``: ``< 0`` is failed, ``== 0`` is
      non-failed, missing IC stays pending.
    - Zero denominators never produce percentages or fabricated improvement deltas.
    """
    seen_months: set[str] = set()
    for obs in observations:
        if obs.month in seen_months:
            msg = f"Duplicate observation month rejected: {obs.month}"
            raise ValueError(msg)
        seen_months.add(obs.month)

    ordered = sorted(observations, key=lambda item: item.month)
    norm_target = normalize_regime_label(target_regime)
    ablated_set = frozenset(ablated_months)

    rows: list[StudyValidationScopeRow] = []
    eligible_count = 0
    undetermined_count = 0
    included_calibrated_ics: list[float] = []
    paired_post_ics: list[float] = []
    paired_deltas: list[float] = []

    for obs in ordered:
        norm_regime = normalize_regime_label(obs.regime)
        if norm_regime == "undetermined":
            undetermined_count += 1

        raw_ic = (
            float(obs.raw_ic)
            if obs.raw_ic is not None and math.isfinite(obs.raw_ic)
            else None
        )
        calibrated_ic = (
            round(direction_sign * raw_ic, 8) if raw_ic is not None else None
        )
        failure_status = _classify_failure_status(calibrated_ic)

        is_inverted: bool | None
        if (
            obs.q4_return is not None
            and obs.q5_return is not None
            and math.isfinite(obs.q4_return)
            and math.isfinite(obs.q5_return)
        ):
            is_inverted = obs.q4_return > obs.q5_return
        else:
            is_inverted = None

        is_eligible, included, exclusion_reason = _evaluate_row_inclusion(
            obs=obs,
            normalized_regime=norm_regime,
            failure_status=failure_status,
            is_inverted=is_inverted,
            validation_scope=validation_scope,
            target_regime=norm_target,
            ablated_set=ablated_set,
        )
        if is_eligible:
            eligible_count += 1

        post_ic: float | None = (
            float(obs.post_filter_ic)
            if included
            and obs.post_filter_ic is not None
            and math.isfinite(obs.post_filter_ic)
            else None
        )
        if included:
            if calibrated_ic is not None:
                included_calibrated_ics.append(calibrated_ic)
            if calibrated_ic is not None and post_ic is not None:
                paired_post_ics.append(post_ic)
                paired_deltas.append(post_ic - calibrated_ic)

        rows.append(
            StudyValidationScopeRow(
                month=obs.month,
                raw_ic=raw_ic,
                calibrated_ic=calibrated_ic,
                post_filter_ic=post_ic,
                regime=norm_regime,
                regime_reason=obs.regime_reason,
                trading_days=obs.trading_days,
                benchmark_return=obs.benchmark_return,
                benchmark_max_drawdown=obs.benchmark_max_drawdown,
                q4_return=obs.q4_return,
                q5_return=obs.q5_return,
                is_inverted=is_inverted,
                failure_status=failure_status,
                included=included,
                exclusion_reason=exclusion_reason,
            )
        )

    total_n = len(rows)
    included_k = sum(1 for row in rows if row.included)
    paired_l = len(paired_post_ics)
    is_empty = eligible_count == 0 and (
        validation_scope in {"full", "inversion_pair"} or undetermined_count == 0
    )

    coverage_label = f"{eligible_count} / {total_n}" if total_n > 0 else "—"
    scope_label = f"{included_k} / {eligible_count}" if eligible_count > 0 else "—"
    paired_label = f"{paired_l} / {included_k}" if included_k > 0 else "—"

    mean_raw = (
        round(sum(included_calibrated_ics) / len(included_calibrated_ics), 6)
        if included_calibrated_ics
        else None
    )
    mean_post = round(sum(paired_post_ics) / paired_l, 6) if paired_l > 0 else None
    mean_delta = round(sum(paired_deltas) / paired_l, 6) if paired_l > 0 else None
    return StudyValidationScopeEvaluation(
        validation_scope=validation_scope,
        target_regime=norm_target,
        rule_version=rule_version,
        direction_sign=direction_sign,
        total_month_count=total_n,
        eligible_regime_month_count=eligible_count,
        included_month_count=included_k,
        paired_post_filter_month_count=paired_l,
        undetermined_count=undetermined_count,
        is_empty_scope=is_empty,
        coverage_ratio_label=coverage_label,
        scope_ratio_label=scope_label,
        paired_ratio_label=paired_label,
        mean_included_ic=mean_raw,
        mean_post_filter_ic=mean_post,
        mean_ic_delta=mean_delta,
        rows=tuple(rows),
    )
