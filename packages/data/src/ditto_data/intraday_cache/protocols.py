"""
Protocol contracts and canonical DTOs for Tier-2.5 intraday cache & Tier-3 live data.

This leaf module has zero dependency on Tier-1 lake, Tier-2 SQLite state, or any
concrete upstream source (`eltdx` / `tencent`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final, Literal, Protocol, runtime_checkable

import polars as pl

__all__ = [
    "AFTERNOON_CLOSE_MIN",
    "AFTERNOON_OPEN_MIN",
    "BARS_5M_SCHEMA",
    "BASE_PERIOD_MINUTES",
    "MORNING_CLOSE_MIN",
    "MORNING_OPEN_MIN",
    "TICKS_SCHEMA",
    "AdjFactorReaderPort",
    "CachePruneReport",
    "EphemeralLiveSourcePort",
    "IntradayAdjustment",
    "IntradayAdmissionContext",
    "IntradayBarFetchResult",
    "IntradayBarSourcePort",
    "IntradayBarsResponse",
    "IntradayCacheStats",
    "IntradayFallbackBarSourcePort",
    "IntradayFallbackPeriod",
    "IntradayFreshnessSemantics",
    "IntradayPeriod",
    "IntradayTickFetchResult",
    "IntradayTickSourcePort",
    "LiveAuctionData",
    "LiveAuctionPoint",
    "LiveBatchQuote",
    "LiveFullQuote",
    "LiveMarketStat",
    "LiveMarketStatusFlags",
    "LiveQuoteFallbackSourcePort",
    "LiveVolumeComparison",
    "LiveVolumeComparisonPoint",
    "OrderBookLevel",
    "align_5m_session_ends",
]

type IntradayPeriod = Literal["5m", "15m", "30m", "60m", "120m"]
type IntradayFallbackPeriod = Literal["15m", "60m"]
type IntradayAdjustment = Literal["none", "qfq"]
type IntradayFreshnessSemantics = Literal[
    "intraday_cached_closed",
    "intraday_live_overlay",
    "ephemeral_live",
    "degraded_tencent_fallback",
    "degraded_daily_fallback",
]
type IntradayAdmissionContext = Literal[
    "watchlist",
    "holding",
    "traded",
    "next_day_plan",
    "instrument_inspect",
]

BARS_5M_SCHEMA: Final[pl.Schema] = pl.Schema(
    {
        "bar_end": pl.Datetime("us", "Asia/Shanghai"),
        "trade_date": pl.Date(),
        "open": pl.Float64(),
        "high": pl.Float64(),
        "low": pl.Float64(),
        "close": pl.Float64(),
        "volume": pl.Float64(),
        "amount": pl.Float64(),
    }
)

MORNING_OPEN_MIN: Final = 9 * 60 + 30  # 570
MORNING_CLOSE_MIN: Final = 11 * 60 + 30  # 690
AFTERNOON_OPEN_MIN: Final = 13 * 60  # 780
AFTERNOON_CLOSE_MIN: Final = 15 * 60  # 900
BASE_PERIOD_MINUTES: Final = 5


def on_session_grid() -> pl.Expr:
    """A five-minute close belongs to its dated morning or afternoon session."""
    end = pl.col("bar_end")
    minute = end.dt.hour().cast(pl.Int32) * 60 + end.dt.minute().cast(pl.Int32)
    return (
        (end == end.dt.truncate("5m"))
        & (pl.col("trade_date") == end.dt.date())
        & (
            minute.is_between(MORNING_OPEN_MIN, MORNING_CLOSE_MIN, closed="right")
            | minute.is_between(AFTERNOON_OPEN_MIN, AFTERNOON_CLOSE_MIN, closed="right")
        )
    )


def has_valid_turnover() -> pl.Expr:
    return (
        pl.col("volume").is_finite()
        & (pl.col("volume") >= 0)
        & pl.col("amount").is_finite()
        & (pl.col("amount") >= 0)
    ).fill_null(False)


def session_atoms(bars: pl.DataFrame) -> pl.DataFrame:
    """Reject damaged turnover before a sum can hide it or count it as zero."""
    return bars.filter(on_session_grid() & has_valid_turnover())


def align_5m_session_ends(bars: pl.DataFrame, *, one_feed: bool) -> pl.DataFrame:
    """
    Remove an extra five minutes only with evidence of a full shifted session.

    Some eltdx responses labelled 'end' already contained end timestamps on
    the wire. A 09:40–11:35 or 13:10–15:05 grid proves a duplicate offset.
    A missing open or one stray quote alone provides no such evidence.
    Stored days can come from separate fetches, so never carry evidence
    between cache days. Within one response only earlier evidence may apply.
    """
    if bars.is_empty():
        return bars
    end = pl.col("bar_end")
    step = BASE_PERIOD_MINUTES
    minute = end.dt.hour().cast(pl.Int32) * 60 + end.dt.minute().cast(pl.Int32)
    if not bars.select(
        minute.is_in([MORNING_CLOSE_MIN + step, AFTERNOON_CLOSE_MIN + step]).any()
    ).item():
        return bars
    candidate = minute - step
    am = candidate.is_between(MORNING_OPEN_MIN, MORNING_CLOSE_MIN, closed="right")
    pm = candidate.is_between(AFTERNOON_OPEN_MIN, AFTERNOON_CLOSE_MIN, closed="right")
    aligned = (end == end.dt.truncate("5m")) & (am | pm)
    count = (MORNING_CLOSE_MIN - MORNING_OPEN_MIN) // step
    days = (
        bars.group_by("trade_date")
        .agg(
            aligned.all().alias("eligible"),
            (
                (candidate.filter(am).n_unique() == count)
                | (candidate.filter(pm).n_unique() == count)
            ).alias("proved"),
            minute.min()
            .is_in([MORNING_OPEN_MIN + step * 2, AFTERNOON_OPEN_MIN + step * 2])
            .alias("first_shifted"),
        )
        .sort("trade_date")
    )
    proved = pl.col("proved")
    if one_feed:
        feed = (
            pl.when(~pl.col("eligible"))
            .then(False)
            .when(proved)
            .then(True)
            .otherwise(None)
            .forward_fill()
        )
        proved = proved | (feed & pl.col("first_shifted"))
    shifted = days.filter(pl.col("eligible") & proved).get_column("trade_date")
    if shifted.is_empty():
        return bars
    return bars.with_columns(
        pl.when(pl.col("trade_date").is_in(shifted.implode()))
        .then(end - pl.duration(minutes=step))
        .otherwise(end)
        .alias("bar_end")
    )


TICKS_SCHEMA: Final[pl.Schema] = pl.Schema(
    {
        "trade_date": pl.Date(),
        "time_label": pl.String(),
        "time_minutes": pl.Int32(),
        "price": pl.Float64(),
        "volume": pl.Float64(),
        "amount": pl.Float64(),
        "side": pl.String(),
        "order_count": pl.Int32(),
    }
)


@dataclass(frozen=True, slots=True)
class IntradayBarFetchResult:
    """Upstream bar fetch split strictly into closed bars and optional in-flight bar."""

    closed_bars: pl.DataFrame
    in_progress_bar: pl.DataFrame | None
    source: str
    fetched_at: datetime
    degraded_source: str | None = None
    is_partial_depth: bool = False


@dataclass(frozen=True, slots=True)
class IntradayBarsResponse:
    """Resolved intraday bar series returned from Tier-2.5 cache / live overlay."""

    instrument_id: int
    symbol: str
    period: IntradayPeriod
    adjustment: IntradayAdjustment
    bars: pl.DataFrame
    freshness_semantics: IntradayFreshnessSemantics
    source: str
    fetched_at: datetime
    degraded_source: str | None = None
    degraded_reason: str | None = None
    fallback_to_daily: bool = False
    is_partial_depth: bool = False
    cache_hit: bool = False


@dataclass(frozen=True, slots=True)
class IntradayTickFetchResult:
    """Cleaned single-day tick frame normalized to shares and CNY."""

    ticks: pl.DataFrame
    scale_normalized: float
    source: str
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class OrderBookLevel:
    """One price level of a 5-level order book normalized to shares and CNY."""

    price: float
    volume_shares: float
    amount_cny: float


@dataclass(frozen=True, slots=True)
class LiveBatchQuote:
    """Lightweight multi-symbol live quote snapshot (Tier-3 ephemeral memory)."""

    symbol: str
    last_price: float
    pre_close: float
    open_price: float
    high_price: float
    low_price: float
    change_rate: float | None
    volume_shares: float
    amount_cny: float
    inside_dish_shares: float
    outer_disc_shares: float
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class LiveFullQuote:
    """Full live quote with 5-level bid/ask depth (Tier-3 ephemeral memory)."""

    symbol: str
    last_price: float
    pre_close: float
    open_price: float
    high_price: float
    low_price: float
    change_rate: float | None
    volume_shares: float
    amount_cny: float
    inside_dish_shares: float
    outer_disc_shares: float
    buy_levels: tuple[OrderBookLevel, ...]
    sell_levels: tuple[OrderBookLevel, ...]
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class LiveAuctionPoint:
    """One timestamped sample in the 09:15-09:25 call-auction trajectory."""

    time_label: str
    time_seconds: int
    price: float
    matched_volume_shares: float
    unmatched_volume_shares: float
    unmatched_direction: int


@dataclass(frozen=True, slots=True)
class LiveAuctionData:
    """Pre-open call-auction summary with L1 ETF price-scale self-calibration."""

    symbol: str
    trade_date: date
    pre_close: float | None
    open_price: float | None
    open_volume_shares: float | None
    open_amount_cny: float | None
    open_change_rate: float | None
    series: tuple[LiveAuctionPoint, ...]
    scale_normalized: float
    frozen: bool
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class LiveMarketStat:
    """Whole-market breadth and limit-up/down snapshot."""

    up_count: int
    down_count: int
    neutral_count: int
    suspended_count: int
    total_count: int
    total_amount_cny: float
    total_volume_shares: float
    total_market_cap_cny: float
    limit_up_count: int
    limit_down_count: int
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class LiveVolumeComparisonPoint:
    """Current-vs-previous-day cumulative volume pacing sample."""

    index: int
    time_label: str
    prev_cum_volume_shares: float
    curr_cum_volume_shares: float


@dataclass(frozen=True, slots=True)
class LiveVolumeComparison:
    """Intraday cumulative volume comparison series for one symbol."""

    symbol: str
    points: tuple[LiveVolumeComparisonPoint, ...]
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class LiveMarketStatusFlags:
    """Cached sets of currently suspended and ST/*ST symbols."""

    suspended_codes: frozenset[str]
    st_codes: frozenset[str]
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class CachePruneReport:
    """Summary of one lazy or explicit LRU cache prune sweep."""

    scanned_files: int
    total_bytes_before: int
    total_bytes_after: int
    evicted_files: tuple[str, ...]
    skipped_due_to_lock: bool = False


@dataclass(frozen=True, slots=True)
class IntradayCacheStats:
    """Current disk usage and hit/miss counters for Tier-2.5 intraday cache."""

    total_bytes: int
    max_total_bytes: int
    bars_file_count: int
    ticks_file_count: int
    cache_hits: int
    cache_misses: int


@runtime_checkable
class IntradayBarSourcePort(Protocol):
    """Primary upstream source fetching unadjusted 5m bars."""

    def fetch_5m_bars(
        self,
        symbol: str,
        *,
        count: int = 800,
        now_cst: datetime | None = None,
    ) -> IntradayBarFetchResult:
        """Fetch raw unadjusted 5m bars split into closed and optional in-flight."""
        ...


@runtime_checkable
class IntradayFallbackBarSourcePort(Protocol):
    """Emergency fallback source providing lightweight 15m/60m bars."""

    def fetch_bars(
        self,
        symbol: str,
        *,
        period: IntradayFallbackPeriod,
        count: int = 320,
        now_cst: datetime | None = None,
    ) -> IntradayBarFetchResult:
        """Fetch fallback 15m or 60m bars marked with degraded_source."""
        ...


@runtime_checkable
class IntradayTickSourcePort(Protocol):
    """Upstream source fetching single-day L1 ticks normalized to shares & CNY."""

    def fetch_history_ticks(
        self,
        symbol: str,
        trade_date: date,
        *,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> IntradayTickFetchResult:
        """Fetch and clean historical single-day ticks."""
        ...

    def fetch_today_ticks(
        self,
        symbol: str,
        *,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> IntradayTickFetchResult:
        """Fetch and clean current-session ticks (never persisted pre-close)."""
        ...


@runtime_checkable
class EphemeralLiveSourcePort(Protocol):
    """Upstream source feeding Tier-3 pure-memory ephemeral live snapshots."""

    def fetch_batch_quotes(self, symbols: Sequence[str]) -> dict[str, LiveBatchQuote]:
        """Fetch lightweight batch snapshots for already-filtered listed symbols."""
        ...

    def fetch_full_quotes(self, symbols: Sequence[str]) -> dict[str, LiveFullQuote]:
        """Fetch 5-level depth quotes for already-filtered listed symbols."""
        ...

    def fetch_auction_data(
        self,
        symbol: str,
        *,
        trade_date: date | None = None,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> LiveAuctionData:
        """Fetch call-auction summary with L1 ETF price-scale self-calibration."""
        ...

    def fetch_market_stat(self) -> LiveMarketStat:
        """Fetch whole-market breadth and limit counts."""
        ...

    def fetch_volume_comparison(self, symbol: str) -> LiveVolumeComparison:
        """Fetch current-vs-previous-day cumulative volume pacing."""
        ...

    def fetch_suspended_codes(self) -> frozenset[str]:
        """Fetch currently suspended canonical A-share symbols."""
        ...

    def fetch_st_codes(self) -> frozenset[str]:
        """Fetch current ST/*ST canonical A-share symbols."""
        ...


@runtime_checkable
class LiveQuoteFallbackSourcePort(Protocol):
    """Emergency HTTP fallback source for live batch quotes when eltdx drops."""

    def fetch_live_quotes(
        self,
        symbols: Sequence[str],
        *,
        now_cst: datetime | None = None,
    ) -> dict[str, LiveBatchQuote]:
        """Fetch live batch quotes marked with degraded provenance."""
        ...


@runtime_checkable
class AdjFactorReaderPort(Protocol):
    """Read-only port supplying Tier-1 lake adjustment factors for optional qfq."""

    def read_adj_factors(
        self,
        instrument_id: int,
        *,
        start_date: date,
        end_date: date,
    ) -> Mapping[date, float]:
        """Return positive adjustment factors keyed by trade_date."""
        ...
