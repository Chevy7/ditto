"""Application read-only query service for the Tier 2 6-group live global board."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ditto_data.live import (
    LiveMarketGroupKey,
    LiveMarketOverviewSnapshot,
    LiveQuoteFreshnessState,
    PairedSpreadUnit,
)

__all__ = [
    "LiveMarketGroupView",
    "LiveMarketOverviewPort",
    "LiveMarketOverviewQueryService",
    "LiveMarketOverviewView",
    "LiveMarketQuoteView",
]


class LiveMarketOverviewPort(Protocol):
    """
    Read-only async port returning the 6-group Tier 2 live market snapshot.

    Implementations must stay purely in-memory on demand without mutating Lake
    Parquet files or SQLite state.
    """

    async def get_overview(self) -> LiveMarketOverviewSnapshot:
        """Return the cached or refreshed 6-group Tier 2 live market snapshot."""
        ...


@dataclass(frozen=True, slots=True)
class LiveMarketQuoteView:
    """Application-layer projection of one Tier 2 live quote item."""

    instrument_id: int | None
    ticker: str
    name: str
    asset_class: str
    group_key: LiveMarketGroupKey
    last_price: float | None
    change_amount: float | None
    change_rate: float | None
    day_high: float | None
    day_low: float | None
    quote_time: datetime | None
    freshness_state: LiveQuoteFreshnessState
    source_badge: str
    currency: str
    is_yield_rate: bool = False
    paired_spread_bps_or_points: float | None = None
    paired_spread_unit: PairedSpreadUnit | None = None
    paired_spread_label: str | None = None


@dataclass(frozen=True, slots=True)
class LiveMarketGroupView:
    """Application-layer projection of one ordered live market group."""

    group_key: LiveMarketGroupKey
    title: str
    items: tuple[LiveMarketQuoteView, ...]


@dataclass(frozen=True, slots=True)
class LiveMarketOverviewView:
    """Application-layer response view for ``GET /api/v1/markets/live-overview``."""

    fetched_at: datetime
    degraded_sources: tuple[str, ...]
    groups: tuple[LiveMarketGroupView, ...]


class LiveMarketOverviewQueryService:
    """Pure read-only application facade for Tier 2 live global market quotes."""

    def __init__(self, *, live_service: LiveMarketOverviewPort) -> None:
        self._live_service = live_service

    async def get_live_overview(self) -> LiveMarketOverviewView:
        """Fetch the cached or refreshed 6-group live market overview."""
        snap = await self._live_service.get_overview()
        return LiveMarketOverviewView(
            fetched_at=snap.fetched_at,
            degraded_sources=snap.degraded_sources,
            groups=tuple(
                LiveMarketGroupView(
                    group_key=group.group_key,
                    title=group.title,
                    items=tuple(
                        LiveMarketQuoteView(
                            instrument_id=item.instrument_id,
                            ticker=item.ticker,
                            name=item.name,
                            asset_class=item.asset_class,
                            group_key=item.group_key,
                            last_price=item.last_price,
                            change_amount=item.change_amount,
                            change_rate=item.change_rate,
                            day_high=item.day_high,
                            day_low=item.day_low,
                            quote_time=item.quote_time,
                            freshness_state=item.freshness_state,
                            source_badge=item.source_badge,
                            currency=item.currency,
                            is_yield_rate=item.is_yield_rate,
                            paired_spread_bps_or_points=(
                                item.paired_spread_bps_or_points
                            ),
                            paired_spread_unit=item.paired_spread_unit,
                            paired_spread_label=item.paired_spread_label,
                        )
                        for item in group.items
                    ),
                )
                for group in snap.groups
            ),
        )
