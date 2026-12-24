"""Isolated zero-side-effect Track 2 backtest snapshot contract for drift checks."""

from __future__ import annotations

from dataclasses import dataclass

from ditto_analysis.review_cockpit.alpha_waterfall import (
    DriftBlockedOrder,
    DriftTradeFill,
)

__all__ = ["IsolatedTrack2Snapshot"]


@dataclass(frozen=True, slots=True)
class IsolatedTrack2Snapshot:
    """Zero-side-effect Track 2 backtest output used for drift reconciliation."""

    run_id: str
    nav_series: tuple[tuple[str, float], ...]
    fills: tuple[DriftTradeFill, ...]
    blocked_orders: tuple[DriftBlockedOrder, ...]
