"""Pure zero-I/O data models for intraday microstructure, precheck, and T+1 TCA."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

__all__ = [
    "DailyReferenceBar",
    "FairValueGap",
    "IntradayBar",
    "IntradayStructureEvents",
    "IntradayTick",
    "LiquiditySweep",
    "SessionReferenceLevels",
    "SessionVolumeProfile",
    "VolumeProfileBin",
    "VwapBandPoint",
    "WyckoffVolumeEvent",
]

type VwapCaliber = Literal["tick_exact", "bar_5m_typical"]
type MitigationStatus = Literal["unmitigated", "partial", "mitigated"]
type WyckoffKind = Literal["climax_expansion", "absorption_narrow"]


@dataclass(frozen=True, slots=True)
class IntradayBar:
    """One A-share intraday OHLCV bar (unadjusted or QFQ, shares & CNY)."""

    bar_end: datetime
    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    amount: float
    is_complete: bool = True


@dataclass(frozen=True, slots=True)
class DailyReferenceBar:
    """Prior-day daily OHLC bar supplying PDH/PDL/PDC for the earliest session."""

    trade_date: date
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True, slots=True)
class IntradayTick:
    """One cleaned single-day L1 tick normalized to shares and CNY."""

    trade_date: date
    time_label: str
    time_minutes: int
    price: float
    volume: float
    amount: float
    side: str = "neutral"


@dataclass(frozen=True, slots=True)
class SessionReferenceLevels:
    """Non-repainting per-session reference lines (PDH/PDL/PDC & ORB-15/30)."""

    trade_date: date
    pdh: float | None
    pdl: float | None
    pdc: float | None
    orb15_high: float | None
    orb15_low: float | None
    orb15_confirmed_at: datetime | None
    orb30_high: float | None
    orb30_low: float | None
    orb30_confirmed_at: datetime | None


@dataclass(frozen=True, slots=True)
class VwapBandPoint:
    """One causal daily-reset VWAP ±1σ/2σ observation aligned to a bar endpoint."""

    bar_end: datetime
    trade_date: date
    vwap: float
    std: float
    upper_1s: float
    lower_1s: float
    upper_2s: float
    lower_2s: float
    cumulative_volume: float
    caliber: VwapCaliber


@dataclass(frozen=True, slots=True)
class VolumeProfileBin:
    """One equal-width price bin of a real-tick single-day volume profile."""

    bin_index: int
    price_low: float
    price_high: float
    price_mid: float
    total_volume: float
    buy_volume_est: float
    sell_volume_est: float
    volume_share: float


@dataclass(frozen=True, slots=True)
class SessionVolumeProfile:
    """Real-tick 32-bin 70% value area (VPOC/VAH/VAL) and exact tick VWAP."""

    trade_date: date
    num_bins: int
    total_volume: float
    total_amount: float
    tick_vwap: float | None
    vpoc_price: float | None
    vah_price: float | None
    val_price: float | None
    value_area_pct: float
    bins: tuple[VolumeProfileBin, ...]
    tick_count: int


@dataclass(frozen=True, slots=True)
class LiquiditySweep:
    """Non-repainting swing liquidity sweep confirmed at bar close."""

    event_time: datetime
    confirmed_time: datetime
    direction: Literal["bullish", "bearish"]
    swept_level: float
    extreme_price: float
    close_price: float
    reference_time: datetime


@dataclass(frozen=True, slots=True)
class FairValueGap:
    """Non-repainting 3-bar ICT FVG with causal fill/mitigation status."""

    start_time: datetime
    confirmed_time: datetime
    direction: Literal["bullish", "bearish"]
    low_price: float
    high_price: float
    midpoint: float
    mitigation_status: MitigationStatus
    mitigated_at: datetime | None


@dataclass(frozen=True, slots=True)
class WyckoffVolumeEvent:
    """Causal relative-volume anomaly distinguishing climax expansion vs absorption."""

    bar_end: datetime
    confirmed_time: datetime
    kind: WyckoffKind
    direction: Literal["up", "down", "neutral"]
    relative_volume: float
    spread_ratio: float
    close_position: float


@dataclass(frozen=True, slots=True)
class IntradayStructureEvents:
    """Bundled non-repainting intraday structure events."""

    sweeps: tuple[LiquiditySweep, ...]
    fvgs: tuple[FairValueGap, ...]
    wyckoff_events: tuple[WyckoffVolumeEvent, ...]
