"""Narrow I/O and isolated-runner contracts for review export and drift checks."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from ditto_analysis.review_cockpit.alpha_waterfall import (
    DriftBlockedOrder,
    DriftTradeFill,
)

__all__ = [
    "IntradayTcaBucketLike",
    "IntradayTcaLoaderPort",
    "IntradayTcaReportLike",
    "IsolatedTrack2Snapshot",
]


@dataclass(frozen=True, slots=True)
class IsolatedTrack2Snapshot:
    """Zero-side-effect Track 2 backtest output used for drift reconciliation."""

    run_id: str
    nav_series: tuple[tuple[str, float], ...]
    fills: tuple[DriftTradeFill, ...]
    blocked_orders: tuple[DriftBlockedOrder, ...]


class IntradayTcaBucketLike(Protocol):
    """Structural view of one intraday TCA session time bucket."""

    @property
    def label(self) -> str:
        """Return display label of the intraday time bucket."""
        ...

    @property
    def trade_count(self) -> int:
        """Return trade count inside this intraday time bucket."""
        ...

    @property
    def win_rate(self) -> float | None:
        """Return fraction of trades outperforming session VWAP."""
        ...

    @property
    def equal_weighted_vs_vwap_bps(self) -> float | None:
        """Return equal-weighted execution edge vs VWAP in bps."""
        ...

    @property
    def value_weighted_vs_vwap_bps(self) -> float | None:
        """Return value-weighted execution edge vs VWAP in bps."""
        ...


class IntradayTcaReportLike(Protocol):
    """Structural view of an Intraday TCA report (avoids queries->intraday edge)."""

    @property
    def total_trades(self) -> int:
        """Return total evaluated trades in the window."""
        ...

    @property
    def with_executed_at_count(self) -> int:
        """Return count of trades carrying exact executed_at timestamps."""
        ...

    @property
    def executed_at_coverage_ratio(self) -> float:
        """Return share of trades with exact intraday timestamps."""
        ...

    @property
    def equal_weighted_vs_vwap_bps(self) -> float | None:
        """Return overall equal-weighted execution edge vs VWAP in bps."""
        ...

    @property
    def value_weighted_vs_vwap_bps(self) -> float | None:
        """Return overall value-weighted execution edge vs VWAP in bps."""
        ...

    @property
    def total_net_excess_cny(self) -> float:
        """Return cumulative net execution excess in CNY."""
        ...

    @property
    def time_buckets(self) -> Sequence[IntradayTcaBucketLike]:
        """Return per-session intraday TCA bucket summaries."""
        ...


class IntradayTcaLoaderPort(Protocol):
    """Read-only callback loading period intraday TCA for Markdown review export."""

    def __call__(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        as_of_date: date,
    ) -> IntradayTcaReportLike | None:
        """Return period intraday TCA report or None when unavailable."""
        ...
