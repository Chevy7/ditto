"""
Account-history risk derivation over delivered flow-adjusted TWR series.

One pure read-only derivation per account history (MANUAL/PAPER/MODEL share
the point/segment view shape): annualized volatility, max drawdown with its
peak/trough dates, and the interval TWR — each honest about estimation gaps,
segment breaks, and insufficient series.  A missing metric is ``None`` with a
machine reason, never a fabricated zero.

Formula authority: annualized volatility (sample standard deviation of daily
returns times ``sqrt(252)``) is delegated to
:func:`ditto_backtest.statistics_returns.annualized_volatility`, the
existing authority for that rule — no second implementation is written here.
Max drawdown with dates has no prior implementation anywhere (the backtest
one returns magnitude and duration only), so this module owns it.  The
interval/segment TWR reuses the calculator's own ``linked_return`` instead
of re-linking.

Gap honesty: valuation-gap days (rows with ``total_value`` null) are counted
and surfaced as ``gap_day_count``/``gap_day_ratio`` over the whole window;
they never enter a segment, so risk metrics cannot silently smooth over
them.  Within one segment, an unknown-timing flow breaks the known chain:
index-based metrics (drawdown, segment/window TWR) use only the initial
contiguous known chain, while volatility keeps every usable daily return
(each remains a valid TWR observation).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from ditto_backtest.statistics_returns import annualized_volatility

from ditto_application.queries.history_valuation import (
    HistoryPointView,
    HistorySegmentView,
)

__all__ = [
    "MIN_VOLATILITY_RETURNS",
    "RISK_POLICY_VERSION",
    "AccountRiskSegmentView",
    "AccountRiskView",
    "build_account_risk_view",
]

RISK_POLICY_VERSION = "account-history-risk-v1"

MIN_VOLATILITY_RETURNS = 2
"""Below this many usable daily returns volatility is not computable."""

MIN_DRAWDOWN_CHAIN_POINTS = 2
"""Below this many linked chain points drawdown is not computable."""

_ONE = Decimal("1")
_ZERO = Decimal("0")
_HUNDRED = Decimal("100")


@dataclass(frozen=True, kw_only=True)
class AccountRiskSegmentView:
    """
    Risk metrics for one continuous segment, or explicit ``None`` marks.

    ``annualized_volatility``/``max_drawdown`` are decimal fractions (0.05 =
    5%); ``max_drawdown`` is zero-or-negative with its peak/trough dates.
    Index metrics cover only the segment's initial contiguous known chain,
    whose length ``chain_point_count`` discloses against ``point_count``;
    ``window_return`` mirrors the calculator's own ``linked_return``.
    """

    segment_id: int
    start_date: str
    end_date: str
    point_count: int
    chain_point_count: int
    return_count: int
    annualized_volatility: Decimal | None
    max_drawdown: Decimal | None
    max_drawdown_peak_date: str | None
    max_drawdown_trough_date: str | None
    window_return: Decimal | None


@dataclass(frozen=True, kw_only=True)
class AccountRiskView:
    """
    Honest risk summary for one account history window.

    ``window_twr`` exists only when the whole window is one linkable segment
    with a known return; otherwise ``window_twr_reason`` names the blocker
    (``no_valued_points`` / ``segmented_window`` / ``return_unknown``).
    Per-segment metrics stay available for segmented windows.
    """

    risk_policy_version: str
    point_count: int
    valued_point_count: int
    gap_day_count: int
    gap_day_ratio: Decimal | None
    segment_count: int
    window_twr: Decimal | None
    window_twr_reason: str | None
    segments: tuple[AccountRiskSegmentView, ...]


def _segment_view(
    segment: HistorySegmentView,
    points: Sequence[HistoryPointView],
) -> AccountRiskSegmentView:
    segment_points = [
        point for point in points if point.segment_id == segment.segment_id
    ]
    returns = [
        point.period_return
        for point in segment_points
        if point.period_return is not None
    ]
    volatility = None if len(returns) < MIN_VOLATILITY_RETURNS else _volatility(returns)
    drawdown, peak_date, trough_date, chain_points = _max_drawdown(segment_points)
    return AccountRiskSegmentView(
        segment_id=segment.segment_id,
        start_date=segment.start_date,
        end_date=segment.end_date,
        point_count=len(segment_points),
        chain_point_count=chain_points,
        return_count=len(returns),
        annualized_volatility=volatility,
        max_drawdown=drawdown,
        max_drawdown_peak_date=peak_date,
        max_drawdown_trough_date=trough_date,
        window_return=segment.linked_return,
    )


def _volatility(returns: Sequence[Decimal]) -> Decimal:
    """Annualized volatility as a decimal fraction via the authority rule."""
    percent = annualized_volatility([float(value) for value in returns])
    return Decimal(str(percent)) / _HUNDRED


def _max_drawdown(
    segment_points: Sequence[HistoryPointView],
) -> tuple[Decimal | None, str | None, str | None, int]:
    """
    Max drawdown with dates over the initial contiguous known chain.

    The chain starts at the segment's first point and stops at the first
    unknown return, so an unknown-timing break never joins levels across it.
    A zero drawdown (monotonic chain) is a computed answer, reported at the
    chain's base date; fewer than two chain points are not computable.
    Returns the chain length alongside so the UI can disclose coverage.
    """
    if not segment_points:
        return None, None, None, 0
    chain: list[tuple[str, Decimal]] = [(segment_points[0].on_date, _ONE)]
    for point in segment_points[1:]:
        if point.period_return is None:
            break
        previous = chain[-1][1]
        chain.append((point.on_date, previous * (_ONE + point.period_return)))
    if len(chain) < MIN_DRAWDOWN_CHAIN_POINTS:
        return None, None, None, len(chain)
    peak = chain[0][1]
    peak_date = chain[0][0]
    best_drawdown = _ZERO
    best_peak_date = chain[0][0]
    best_trough_date = chain[0][0]
    for on_date, growth in chain[1:]:
        if growth > peak:
            peak = growth
            peak_date = on_date
            continue
        drawdown = growth / peak - _ONE
        if drawdown < best_drawdown:
            best_drawdown = drawdown
            best_peak_date = peak_date
            best_trough_date = on_date
    return best_drawdown, best_peak_date, best_trough_date, len(chain)


def build_account_risk_view(
    *,
    points: Sequence[HistoryPointView],
    segments: Sequence[HistorySegmentView],
) -> AccountRiskView:
    """Derive the honest risk summary from one delivered history view."""
    point_count = len(points)
    valued_point_count = sum(1 for point in points if point.total_value is not None)
    gap_day_count = point_count - valued_point_count
    if len(segments) == 1:
        window_twr = segments[0].linked_return
        window_twr_reason = None if window_twr is not None else "return_unknown"
    elif not segments:
        window_twr = None
        window_twr_reason = "no_valued_points"
    else:
        window_twr = None
        window_twr_reason = "segmented_window"
    return AccountRiskView(
        risk_policy_version=RISK_POLICY_VERSION,
        point_count=point_count,
        valued_point_count=valued_point_count,
        gap_day_count=gap_day_count,
        gap_day_ratio=(
            Decimal(gap_day_count) / Decimal(point_count) if point_count else None
        ),
        segment_count=len(segments),
        window_twr=window_twr,
        window_twr_reason=window_twr_reason,
        segments=tuple(_segment_view(segment, points) for segment in segments),
    )
