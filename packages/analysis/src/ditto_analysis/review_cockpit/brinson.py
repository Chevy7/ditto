"""Brinson-Fachler attribution (Carino linking), Top-10 & segment returns."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

__all__ = [
    "STYLE_ATTRIBUTION_ORDER",
    "BrinsonAttributionReport",
    "BrinsonBucketAttribution",
    "BrinsonBucketInput",
    "BrinsonPeriodInput",
    "ContributionInput",
    "ContributionItem",
    "SegmentReturnInput",
    "SegmentReturnSummary",
    "StyleAttributionPeriodInput",
    "StyleAttributionReport",
    "StyleContributionItem",
    "compute_brinson_attribution",
    "compute_segment_returns",
    "compute_style_attribution",
    "compute_top_contributors",
]

STYLE_ATTRIBUTION_ORDER: tuple[str, ...] = (
    "size",
    "beta",
    "momentum",
    "volatility",
    "value",
    "liquidity",
)

_WEIGHT_SUM_TOL = 1e-6
_IDENTITY_TOL = 1e-10
_DIFF_ZERO_TOL = 1e-12


@dataclass(frozen=True, slots=True)
class BrinsonBucketInput:
    """One SW L1 industry (or Cash/Unclassified) bucket weight and period return."""

    bucket: str
    weight: float
    period_return: float


@dataclass(frozen=True, slots=True)
class BrinsonPeriodInput:
    """Single-period portfolio and benchmark bucket weights & returns."""

    period_label: str
    portfolio: tuple[BrinsonBucketInput, ...]
    benchmark: tuple[BrinsonBucketInput, ...]


@dataclass(frozen=True, slots=True)
class BrinsonBucketAttribution:
    """Brinson-Fachler allocation, selection, and interaction for one bucket."""

    bucket: str
    avg_portfolio_weight: float
    avg_benchmark_weight: float
    portfolio_return: float
    benchmark_return: float
    allocation_effect: float
    selection_effect: float
    interaction_effect: float
    total_effect: float


@dataclass(frozen=True, slots=True)
class BrinsonAttributionReport:
    """Complete Brinson-Fachler report guaranteeing sum(A+S+I) == R_p - R_b."""

    portfolio_return: float
    benchmark_return: float
    excess_return: float
    total_allocation: float
    total_selection: float
    total_interaction: float
    residual_error: float
    periods_count: int
    buckets: tuple[BrinsonBucketAttribution, ...]
    benchmark_index_code: str = "000300.SH"
    benchmark_caliber: Literal["index_weights", "equal_weight_fallback"] = (
        "equal_weight_fallback"
    )
    benchmark_fallback_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ContributionInput:
    """One holding's PnL and weight-return contribution over the review period."""

    instrument_id: int
    ts_code: str
    name: str
    industry: str
    pnl_amount: float
    contribution_return: float


@dataclass(frozen=True, slots=True)
class ContributionItem:
    """Ranked Top-N contributor row."""

    instrument_id: int
    ts_code: str
    name: str
    industry: str
    pnl_amount: float
    contribution_return: float
    contribution_bps: float


@dataclass(frozen=True, slots=True)
class SegmentReturnInput:
    """One period observation tagged with market-cap / style / macro regime."""

    segment_key: str
    segment_type: str
    period_return: float
    benchmark_return: float = 0.0


@dataclass(frozen=True, slots=True)
class SegmentReturnSummary:
    """Compounded return statistics within one market-cap/style/macro segment."""

    segment_key: str
    segment_type: str
    observation_count: int
    compounded_return: float
    benchmark_compounded_return: float
    excess_return: float
    win_rate: float


def _normalize_side(
    items: Sequence[BrinsonBucketInput],
    *,
    side_name: str,
) -> dict[str, tuple[float, float]]:
    """Aggregate duplicate buckets, auto-fill Cash if <= 1, and assert sum == 1."""
    weights: dict[str, float] = {}
    weighted_ret: dict[str, float] = {}
    for item in items:
        if not math.isfinite(item.weight) or not math.isfinite(item.period_return):
            raise ValueError(
                f"{side_name} bucket {item.bucket!r} has non-finite values"
            )
        if item.weight < -_WEIGHT_SUM_TOL:
            raise ValueError(f"{side_name} bucket {item.bucket!r} weight must be >= 0")
        key = item.bucket.strip() or "Unclassified"
        w = max(0.0, float(item.weight))
        weights[key] = weights.get(key, 0.0) + w
        weighted_ret[key] = weighted_ret.get(key, 0.0) + w * float(item.period_return)

    total_w = sum(weights.values())
    if total_w > 1.0 + _WEIGHT_SUM_TOL:
        raise ValueError(f"{side_name} bucket weights sum to {total_w:.6f} > 1.0")
    residual = 1.0 - total_w
    if residual > _WEIGHT_SUM_TOL:
        # Allocate explicit Cash bucket so sum(w) == 1.0 strictly.
        weights["Cash"] = weights.get("Cash", 0.0) + residual
        weighted_ret["Cash"] = weighted_ret.get("Cash", 0.0)
    elif abs(total_w - 1.0) <= _WEIGHT_SUM_TOL and total_w > 0.0:
        # Snap floating-point dust onto exact 1.0 sum.
        scale = 1.0 / total_w
        for key in list(weights):
            weights[key] *= scale
            weighted_ret[key] *= scale

    out: dict[str, tuple[float, float]] = {}
    for key, w in weights.items():
        r = (weighted_ret[key] / w) if w > _DIFF_ZERO_TOL else 0.0
        out[key] = (w, r)
    return out


def _carino_k(r_p: float, r_b: float) -> float:
    if r_p <= -1.0 or r_b <= -1.0:
        raise ValueError("Carino linking requires period returns > -100%")
    diff = r_p - r_b
    if abs(diff) <= _DIFF_ZERO_TOL:
        return 1.0 / (1.0 + r_p)
    return (math.log1p(r_p) - math.log1p(r_b)) / diff


def _compute_period_effects(
    period: BrinsonPeriodInput,
) -> tuple[
    float,
    float,
    dict[str, tuple[float, float, float, float, float, float, float]],
]:
    p_map = _normalize_side(
        period.portfolio, side_name=f"portfolio[{period.period_label}]"
    )
    b_map = _normalize_side(
        period.benchmark, side_name=f"benchmark[{period.period_label}]"
    )
    keys = sorted(set(p_map) | set(b_map))
    rp = sum(w * r for w, r in p_map.values())
    rb = sum(w * r for w, r in b_map.values())
    bucket_rows: dict[str, tuple[float, float, float, float, float, float, float]] = {}
    for k in keys:
        wp, r_pi = p_map.get(k, (0.0, 0.0))
        wb, r_bi = b_map.get(k, (0.0, 0.0))
        alloc = (wp - wb) * (r_bi - rb)
        select = wb * (r_pi - r_bi)
        interact = (wp - wb) * (r_pi - r_bi)
        bucket_rows[k] = (wp, wb, r_pi, r_bi, alloc, select, interact)
    return rp, rb, bucket_rows


def _aggregate_bucket_across_periods(
    bucket_key: str,
    period_effects: list[
        dict[str, tuple[float, float, float, float, float, float, float]]
    ],
    scales: list[float],
    n_periods: float,
) -> BrinsonBucketAttribution:
    avg_wp = 0.0
    avg_wb = 0.0
    p_comp = 1.0
    b_comp = 1.0
    a_sum = 0.0
    s_sum = 0.0
    i_sum = 0.0
    for row_map, scale in zip(period_effects, scales, strict=True):
        wp, wb, r_pi, r_bi, alloc, select, interact = row_map.get(
            bucket_key, (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        )
        avg_wp += wp / n_periods
        avg_wb += wb / n_periods
        p_comp *= 1.0 + r_pi
        b_comp *= 1.0 + r_bi
        a_sum += scale * alloc
        s_sum += scale * select
        i_sum += scale * interact
    return BrinsonBucketAttribution(
        bucket=bucket_key,
        avg_portfolio_weight=avg_wp,
        avg_benchmark_weight=avg_wb,
        portfolio_return=p_comp - 1.0,
        benchmark_return=b_comp - 1.0,
        allocation_effect=a_sum,
        selection_effect=s_sum,
        interaction_effect=i_sum,
        total_effect=a_sum + s_sum + i_sum,
    )


def compute_brinson_attribution(
    periods: Sequence[BrinsonPeriodInput],
) -> BrinsonAttributionReport:
    """
    Compute Brinson-Fachler attribution with Carino multi-period linking.

    Asserts ``abs(sum(A + S + I) - (R_p - R_b)) <= 1e-10``.
    """
    if not periods:
        return BrinsonAttributionReport(
            portfolio_return=0.0,
            benchmark_return=0.0,
            excess_return=0.0,
            total_allocation=0.0,
            total_selection=0.0,
            total_interaction=0.0,
            residual_error=0.0,
            periods_count=0,
            buckets=(),
        )

    period_rp: list[float] = []
    period_rb: list[float] = []
    period_effects: list[
        dict[str, tuple[float, float, float, float, float, float, float]]
    ] = []
    all_buckets: set[str] = set()
    for period in periods:
        rp, rb, bucket_rows = _compute_period_effects(period)
        period_rp.append(rp)
        period_rb.append(rb)
        period_effects.append(bucket_rows)
        all_buckets.update(bucket_rows)

    comp_rp = math.prod(1.0 + r for r in period_rp) - 1.0
    comp_rb = math.prod(1.0 + r for r in period_rb) - 1.0
    excess = comp_rp - comp_rb
    scales = (
        [1.0]
        if len(periods) == 1
        else [
            _carino_k(rp, rb) / _carino_k(comp_rp, comp_rb)
            for rp, rb in zip(period_rp, period_rb, strict=True)
        ]
    )
    n_periods = float(len(periods))
    bucket_outputs = [
        _aggregate_bucket_across_periods(k, period_effects, scales, n_periods)
        for k in sorted(all_buckets)
    ]

    total_alloc = sum(b.allocation_effect for b in bucket_outputs)
    total_select = sum(b.selection_effect for b in bucket_outputs)
    total_interact = sum(b.interaction_effect for b in bucket_outputs)
    residual = abs((total_alloc + total_select + total_interact) - excess)
    if residual > _IDENTITY_TOL:
        msg = f"Brinson-Fachler residual={residual:.3e} exceeds {_IDENTITY_TOL}"
        raise AssertionError(msg)

    bucket_outputs.sort(key=lambda b: (-abs(b.total_effect), b.bucket))
    return BrinsonAttributionReport(
        portfolio_return=comp_rp,
        benchmark_return=comp_rb,
        excess_return=excess,
        total_allocation=total_alloc,
        total_selection=total_select,
        total_interaction=total_interact,
        residual_error=residual,
        periods_count=len(periods),
        buckets=tuple(bucket_outputs),
    )


def compute_top_contributors(
    items: Sequence[ContributionInput],
    *,
    top_n: int = 10,
) -> tuple[ContributionItem, ...]:
    """Return top-N absolute PnL/return contributors sorted by |contribution_return|."""
    if top_n <= 0 or not items:
        return ()
    ordered = sorted(
        items,
        key=lambda x: (
            -abs(x.contribution_return),
            -abs(x.pnl_amount),
            x.instrument_id,
        ),
    )
    return tuple(
        ContributionItem(
            instrument_id=item.instrument_id,
            ts_code=item.ts_code,
            name=item.name,
            industry=item.industry,
            pnl_amount=item.pnl_amount,
            contribution_return=item.contribution_return,
            contribution_bps=item.contribution_return * 10_000.0,
        )
        for item in ordered[:top_n]
    )


def _empty_float_map() -> dict[str, float]:
    return {}


@dataclass(frozen=True, slots=True)
class StyleAttributionPeriodInput:
    """Single-period active industry + 6-style contributions for Carino linking."""

    period_label: str
    portfolio_return: float
    benchmark_return: float
    industry_contribution: float
    style_contributions: Mapping[str, float]
    style_active_exposures: Mapping[str, float] = field(
        default_factory=_empty_float_map
    )


@dataclass(frozen=True, slots=True)
class StyleContributionItem:
    """Linked multi-period contribution and mean active exposure for one style."""

    style: str
    avg_active_exposure: float
    contribution: float


@dataclass(frozen=True, slots=True)
class StyleAttributionReport:
    """Complete Carino-linked industry + 6-style + specific residual attribution."""

    portfolio_return: float
    benchmark_return: float
    excess_return: float
    industry_contribution: float
    style_total_contribution: float
    specific_contribution: float
    residual_error: float
    periods_count: int
    styles: tuple[StyleContributionItem, ...]


def _parse_style_period(
    period: StyleAttributionPeriodInput,
) -> tuple[float, float, float, dict[str, float], dict[str, float], float]:
    rp = float(period.portfolio_return)
    rb = float(period.benchmark_return)
    ind_c = float(period.industry_contribution)
    if not (math.isfinite(rp) and math.isfinite(rb) and math.isfinite(ind_c)):
        msg = f"style attribution period {period.period_label!r} has non-finite values"
        raise ValueError(msg)
    if rp <= -1.0 or rb <= -1.0:
        raise ValueError("Carino linking requires period returns > -100%")
    s_map: dict[str, float] = {}
    for k, v in period.style_contributions.items():
        fv = float(v)
        if not math.isfinite(fv):
            msg = f"style {k!r} contribution in {period.period_label!r} is non-finite"
            raise ValueError(msg)
        s_map[k] = fv
    e_map = {
        k: float(v)
        for k, v in period.style_active_exposures.items()
        if math.isfinite(float(v))
    }
    spec_c = (rp - rb) - ind_c - sum(s_map.values())
    return rp, rb, ind_c, s_map, e_map, spec_c


def compute_style_attribution(
    periods: Sequence[StyleAttributionPeriodInput],
) -> StyleAttributionReport:
    """
    Compute multi-period Carino-linked industry + 6-style + specific attribution.

    Guarantees ``abs((industry + sum(styles) + specific) - (R_p - R_b)) <= 1e-10``.
    """
    if not periods:
        return StyleAttributionReport(
            portfolio_return=0.0,
            benchmark_return=0.0,
            excess_return=0.0,
            industry_contribution=0.0,
            style_total_contribution=0.0,
            specific_contribution=0.0,
            residual_error=0.0,
            periods_count=0,
            styles=(),
        )

    parsed = [_parse_style_period(p) for p in periods]
    period_rp = [row[0] for row in parsed]
    period_rb = [row[1] for row in parsed]
    period_ind = [row[2] for row in parsed]
    period_styles = [row[3] for row in parsed]
    period_exps = [row[4] for row in parsed]
    period_spec = [row[5] for row in parsed]
    discovered_styles: set[str] = set(STYLE_ATTRIBUTION_ORDER)
    for s_map, e_map in zip(period_styles, period_exps, strict=True):
        discovered_styles.update(s_map.keys())
        discovered_styles.update(e_map.keys())

    comp_rp = math.prod(1.0 + r for r in period_rp) - 1.0
    comp_rb = math.prod(1.0 + r for r in period_rb) - 1.0
    excess = comp_rp - comp_rb
    scales = (
        [1.0]
        if len(periods) == 1
        else [
            _carino_k(rp, rb) / _carino_k(comp_rp, comp_rb)
            for rp, rb in zip(period_rp, period_rb, strict=True)
        ]
    )

    ordered_styles = [
        *STYLE_ATTRIBUTION_ORDER,
        *sorted(s for s in discovered_styles if s not in STYLE_ATTRIBUTION_ORDER),
    ]
    n_periods = float(len(periods))
    ind_total = sum(
        scale * ind_c for scale, ind_c in zip(scales, period_ind, strict=True)
    )
    spec_total = sum(
        scale * spec_c for scale, spec_c in zip(scales, period_spec, strict=True)
    )
    style_items = [
        StyleContributionItem(
            style=style_name,
            avg_active_exposure=(
                sum(e_map.get(style_name, 0.0) for e_map in period_exps) / n_periods
            ),
            contribution=sum(
                scale * s_map.get(style_name, 0.0)
                for scale, s_map in zip(scales, period_styles, strict=True)
            ),
        )
        for style_name in ordered_styles
    ]
    style_total = sum(item.contribution for item in style_items)
    residual = abs((ind_total + style_total + spec_total) - excess)
    if residual > _IDENTITY_TOL:
        msg = f"Style attribution residual={residual:.3e} exceeds {_IDENTITY_TOL}"
        raise AssertionError(msg)

    return StyleAttributionReport(
        portfolio_return=comp_rp,
        benchmark_return=comp_rb,
        excess_return=excess,
        industry_contribution=ind_total,
        style_total_contribution=style_total,
        specific_contribution=spec_total,
        residual_error=residual,
        periods_count=len(periods),
        styles=tuple(style_items),
    )


def compute_segment_returns(
    observations: Sequence[SegmentReturnInput],
) -> tuple[SegmentReturnSummary, ...]:
    """Compute compounded returns segmented by market cap, style, or macro regime."""
    grouped: dict[tuple[str, str], list[SegmentReturnInput]] = {}
    for obs in observations:
        key = (obs.segment_type.strip(), obs.segment_key.strip())
        grouped.setdefault(key, []).append(obs)
    out: list[SegmentReturnSummary] = []
    for (seg_type, seg_key), rows in sorted(grouped.items()):
        comp_p = math.prod(1.0 + r.period_return for r in rows) - 1.0
        comp_b = math.prod(1.0 + r.benchmark_return for r in rows) - 1.0
        wins = sum(1 for r in rows if r.period_return > 0.0)
        out.append(
            SegmentReturnSummary(
                segment_key=seg_key,
                segment_type=seg_type,
                observation_count=len(rows),
                compounded_return=comp_p,
                benchmark_compounded_return=comp_b,
                excess_return=comp_p - comp_b,
                win_rate=wins / float(len(rows)),
            )
        )
    return tuple(out)
