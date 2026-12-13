"""PA/ICT/Wyckoff/discipline tag expectancy matrix with exact risk_1r denominator."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ditto_analysis.review_cockpit.trade_replay import TradeReplayMetrics

__all__ = [
    "PRESET_REVIEW_TAGS",
    "TagExpectancyRow",
    "compute_tag_expectancy",
]

PRESET_REVIEW_TAGS: frozenset[str] = frozenset(
    {
        "ICT_FVG",
        "ICT_LiquiditySweep",
        "Wyckoff_Spring",
        "Wyckoff_UTAD",
        "PA_BOS_Retest",
        "违纪_追高",
    }
)


@dataclass(frozen=True, slots=True)
class TagExpectancyRow:
    """Aggregated trade statistics per PA/ICT/Wyckoff/custom tag."""

    tag: str
    is_preset: bool
    is_discipline_violation: bool
    trade_count: int
    win_count: int
    loss_count: int
    win_rate: float
    avg_win_pnl: float
    avg_loss_pnl: float
    payoff_ratio: float | None
    total_net_pnl: float
    r_sample_count: int
    expectancy_r: float | None
    avg_mae_r: float | None
    avg_mfe_r: float | None


def compute_tag_expectancy(
    trades: Sequence[TradeReplayMetrics],
) -> tuple[TagExpectancyRow, ...]:
    """
    Aggregate trade expectancy by tag.

    Strictly separates ``r_sample_count`` (trades with ``risk_1r > 0``) from
    total ``trade_count`` so trades lacking ``risk_1r`` NEVER dilute or bias
    ``expectancy_r``, ``avg_mae_r``, or ``avg_mfe_r``.
    """
    by_tag: dict[str, list[TradeReplayMetrics]] = {}
    for trade in trades:
        for raw_tag in trade.tags:
            tag = raw_tag.strip()
            if tag:
                by_tag.setdefault(tag, []).append(trade)

    rows: list[TagExpectancyRow] = []
    for tag, bucket in sorted(by_tag.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        count = len(bucket)
        wins = [t for t in bucket if t.net_pnl > 0.0]
        losses = [t for t in bucket if t.net_pnl < 0.0]
        win_count = len(wins)
        loss_count = len(losses)
        win_rate = win_count / float(count) if count > 0 else 0.0
        avg_win = (
            sum(t.net_pnl for t in wins) / float(win_count) if win_count > 0 else 0.0
        )
        avg_loss = (
            sum(t.net_pnl for t in losses) / float(loss_count)
            if loss_count > 0
            else 0.0
        )
        payoff_ratio = (
            (avg_win / abs(avg_loss))
            if (loss_count > 0 and abs(avg_loss) > 0.0)
            else None
        )
        total_pnl = sum(t.net_pnl for t in bucket)

        r_samples = [t for t in bucket if t.realized_r is not None]
        r_count = len(r_samples)
        if r_count > 0:
            exp_r: float | None = sum(
                t.realized_r for t in r_samples if t.realized_r is not None
            ) / float(r_count)
            mae_r_vals = [t.mae_r for t in r_samples if t.mae_r is not None]
            mfe_r_vals = [t.mfe_r for t in r_samples if t.mfe_r is not None]
            avg_mae_r: float | None = (
                sum(mae_r_vals) / float(len(mae_r_vals)) if mae_r_vals else None
            )
            avg_mfe_r: float | None = (
                sum(mfe_r_vals) / float(len(mfe_r_vals)) if mfe_r_vals else None
            )
        else:
            exp_r = None
            avg_mae_r = None
            avg_mfe_r = None

        rows.append(
            TagExpectancyRow(
                tag=tag,
                is_preset=tag in PRESET_REVIEW_TAGS,
                is_discipline_violation=tag.startswith("违纪_"),
                trade_count=count,
                win_count=win_count,
                loss_count=loss_count,
                win_rate=win_rate,
                avg_win_pnl=avg_win,
                avg_loss_pnl=avg_loss,
                payoff_ratio=payoff_ratio,
                total_net_pnl=total_pnl,
                r_sample_count=r_count,
                expectancy_r=exp_r,
                avg_mae_r=avg_mae_r,
                avg_mfe_r=avg_mfe_r,
            )
        )
    return tuple(rows)
