"""
Backtest window qualification contracts & calendar schedule helper (Data Layer v2).

Legacy canonical-publication ``released_daily_facts`` and manual ``paid_rights``
ruling bundles have been retired; all market reads use :class:`QueryClock` and
:class:`ditto_data.lake.query_service.LakeQueryService`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import polars as pl
from ditto_strategy.alpha.parameters import CandidateParameter

from ditto_application.exceptions import AppBuilderError

__all__ = [
    "BacktestPublicationCoverage",
    "BacktestPublicationRequest",
    "BacktestWindowSuggestion",
    "open_trading_schedule",
]


@dataclass(frozen=True, slots=True)
class BacktestPublicationRequest:
    """Exact strategy and optional window to qualify without running a backtest."""

    strategy_id: str
    strategy_version: int
    data_version_id: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    historical_reconstruction: bool = True
    allow_experimental_data: bool = False
    candidate_parameters: tuple[CandidateParameter, ...] = ()
    preview: bool = False
    confirmed_window: tuple[date, date] | None = None

    def __post_init__(self) -> None:
        """Accept an interval or an undated publication lookup."""
        if (self.start_date is None) != (self.end_date is None) or (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise AppBuilderError("请填写完整且顺序正确的起止日期。")
        if self.confirmed_window is not None:
            first, last = self.confirmed_window
            if (
                self.data_version_id is None
                or self.start_date is None
                or self.end_date is None
                or not self.start_date <= first <= last <= self.end_date
            ):
                raise AppBuilderError("确认缩窗需要同一固定版本及原请求内的连续区间。")


@dataclass(frozen=True, slots=True)
class BacktestWindowSuggestion:
    """A fully checked shorter interval on the same verified calendar."""

    start_date: date
    end_date: date
    discarded_sessions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BacktestPublicationCoverage:
    """Readiness of Lake v2 market coverage for a requested backtest."""

    data_version_id: str
    scope_key: str
    start_date: date | None
    end_date: date
    reason: str | None = None
    missing_datasets: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    alternatives: tuple[BacktestPublicationCoverage, ...] = ()
    rebalance_freq: str | None = None
    decision_dates: tuple[str, ...] = ()
    financial_coverage: tuple[dict[str, object], ...] = ()
    preview_only: bool = False
    effective_start_date: date | None = None
    effective_end_date: date | None = None
    warmup_sessions: int | None = None
    planned_trading_days: int | None = None
    suggested_window: BacktestWindowSuggestion | None = None
    discarded_sessions: tuple[str, ...] = ()

    @property
    def eligible(self) -> bool:
        """All checks for the requested preview or qualification passed."""
        return self.reason is None


def open_trading_schedule(
    frame: pl.DataFrame | pl.LazyFrame, start: str, end: str
) -> pl.DataFrame:
    """Check every calendar day, including closures, before selecting sessions."""
    frame = frame.filter(
        pl.col("trade_date").is_between(
            date.fromisoformat(start), date.fromisoformat(end)
        )
    )
    if isinstance(frame, pl.LazyFrame):
        frame = frame.collect()
    if (
        frame["trade_date"].n_unique()
        != (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        or "is_open" not in frame.columns
        or not set(frame["is_open"].unique()).issubset({0, 1})
    ):
        raise AppBuilderError(f"incomplete trading calendar: {start}..{end}")
    return (
        frame.filter(pl.col("is_open") == 1)
        .select(pl.col("trade_date").cast(pl.String))
        .sort("trade_date")
    )
