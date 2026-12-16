"""Session clock gates, non-PIT freshness mapping, and read-only Tier-1 lake helpers."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Final, Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_analysis.intraday import DailyReferenceBar, IntradayBar, IntradayTick
from ditto_data.intraday_cache.protocols import IntradayFreshnessSemantics
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_kernel.query_clock import QueryClock

__all__ = [
    "SHANGHAI_TZ",
    "ApiIntradayFreshness",
    "ClockMode",
    "DailyReferenceMetrics",
    "LakeAdjFactorReader",
    "LiveSessionGate",
    "MarketSessionState",
    "bars_df_to_domain",
    "default_cst_now",
    "evaluate_live_session_gate",
    "map_bar_freshness",
    "read_daily_reference_metrics",
    "read_day_ohlc_from_lake",
    "ticks_df_to_domain",
    "to_cst",
]

SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")

type ClockMode = Literal["live", "historical"]
type MarketSessionState = Literal[
    "PRE_OPEN",
    "LIVE",
    "LUNCH_BREAK",
    "CLOSED",
    "HISTORICAL",
]
type ApiIntradayFreshness = Literal[
    "intraday_live_ephemeral",
    "intraday_live_overlay",
    "intraday_cached_non_pit",
    "degraded_tencent_fallback",
    "degraded_daily_fallback",
]

_PRE_OPEN_START: Final = time(9, 15, 0)
_CONTINUOUS_OPEN: Final = time(9, 30, 0)
_MORNING_CLOSE: Final = time(11, 30, 0)
_AFTERNOON_OPEN: Final = time(13, 0, 0)
_LIVE_WINDOW_END: Final = time(15, 5, 0)
_WEEKEND_FIRST_DAY: Final = 5


@dataclass(frozen=True, slots=True)
class LiveSessionGate:
    """Decision whether live-only upstream calls are permitted right now."""

    allow_live_network: bool
    market_session: MarketSessionState
    short_circuit_reason: str | None


@dataclass(frozen=True, slots=True)
class DailyReferenceMetrics:
    """Read-only Tier-1 lake reference metrics strictly prior to ``as_of_date``."""

    pre_close: float | None
    prev_day_ohlc: DailyReferenceBar | None
    atr_20: float | None
    adv_20_shares: float | None


def default_cst_now() -> datetime:
    """Return current wall-clock timestamp in Asia/Shanghai."""
    return datetime.now(SHANGHAI_TZ)


def to_cst(dt: datetime) -> datetime:
    """Normalize naive or aware datetime into Asia/Shanghai."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI_TZ)
    return dt.astimezone(SHANGHAI_TZ)


def map_bar_freshness(raw: IntradayFreshnessSemantics) -> ApiIntradayFreshness:
    """Map Tier-2.5 cache freshness token into explicit non-PIT HTTP semantics."""
    if raw == "intraday_cached_closed":
        return "intraday_cached_non_pit"
    if raw == "ephemeral_live":
        return "intraday_live_ephemeral"
    return raw


def _is_trading_day(control_store: StateControlStore, day: date) -> bool:
    try:
        return bool(control_store.is_trading_day(day))
    except LookupError:
        return day.weekday() < _WEEKEND_FIRST_DAY


def _classify_open_session(now_t: time) -> LiveSessionGate:
    if _PRE_OPEN_START <= now_t < _CONTINUOUS_OPEN:
        return LiveSessionGate(True, "PRE_OPEN", None)
    if _CONTINUOUS_OPEN <= now_t <= _MORNING_CLOSE:
        return LiveSessionGate(True, "LIVE", None)
    if _MORNING_CLOSE < now_t < _AFTERNOON_OPEN:
        return LiveSessionGate(True, "LUNCH_BREAK", None)
    if _AFTERNOON_OPEN <= now_t <= _LIVE_WINDOW_END:
        return LiveSessionGate(True, "LIVE", None)
    return LiveSessionGate(
        allow_live_network=False,
        market_session="CLOSED",
        short_circuit_reason="market_closed",
    )


def evaluate_live_session_gate(
    control_store: StateControlStore,
    *,
    now_cst: datetime,
    clock_mode: ClockMode = "live",
    as_of_date: date | None = None,
) -> LiveSessionGate:
    """Fail-closed live gate: zero upstream calls in historical or closed sessions."""
    local = to_cst(now_cst)
    if clock_mode == "historical":
        return LiveSessionGate(
            allow_live_network=False,
            market_session="HISTORICAL",
            short_circuit_reason="historical_clock",
        )
    if as_of_date is not None and as_of_date < local.date():
        return LiveSessionGate(
            allow_live_network=False,
            market_session="HISTORICAL",
            short_circuit_reason="historical_as_of_date",
        )
    if not _is_trading_day(control_store, local.date()):
        return LiveSessionGate(
            allow_live_network=False,
            market_session="CLOSED",
            short_circuit_reason="non_trading_day",
        )
    return _classify_open_session(local.time())


class LakeAdjFactorReader:
    """Read-only ``AdjFactorReaderPort`` sourcing Tier-1 lake ``adj_factor``."""

    def __init__(
        self,
        lake_query: LakeQueryService,
        control_store: StateControlStore,
    ) -> None:
        self._lake = lake_query
        self._store = control_store

    def read_adj_factors(
        self,
        instrument_id: int,
        *,
        start_date: date,
        end_date: date,
    ) -> Mapping[date, float]:
        """Read positive adjustment factors on ``[start_date, end_date]`` read-only."""
        meta = self._store.get_instrument(instrument_id)
        dataset = (
            "etf_daily"
            if meta is not None and meta.asset_class == "etf"
            else "equity_daily"
        )
        try:
            frame = self._lake.query(
                dataset,
                clock=QueryClock.post_close(end_date),
                start_date=start_date,
                end_date=end_date,
                instrument_ids=(instrument_id,),
            )
        except (FileNotFoundError, LookupError, OSError):
            return {}
        if frame.is_empty():
            return {}
        factor_col = (
            "adj_factor"
            if "adj_factor" in frame.columns
            else ("fund_adj" if "fund_adj" in frame.columns else None)
        )
        if factor_col is None or "trade_date" not in frame.columns:
            return {}
        out: dict[date, float] = {}
        for row in frame.select("trade_date", factor_col).iter_rows(named=True):
            raw_d = row["trade_date"]
            raw_f = row[factor_col]
            if raw_d is None or raw_f is None:
                continue
            val = float(raw_f)
            if not math.isfinite(val) or val <= 0.0:
                continue
            day = raw_d if isinstance(raw_d, date) else date.fromisoformat(str(raw_d))
            out[day] = val
        return out


def _dataset_for_meta(meta: InstrumentMasterRow | None) -> str:
    if meta is not None and meta.asset_class == "etf":
        return "etf_daily"
    return "equity_daily"


def read_daily_reference_metrics(
    lake_query: LakeQueryService,
    *,
    instrument_id: int,
    asset_class: str,
    as_of_date: date,
    lookback_calendar_days: int = 50,
) -> DailyReferenceMetrics:
    """Read PIT-safe ``PRE_OPEN(as_of_date)`` prev OHLC, ATR_20, and ADV_20 (shares)."""
    dataset = "etf_daily" if asset_class == "etf" else "equity_daily"
    start = as_of_date - timedelta(days=lookback_calendar_days)
    try:
        frame = lake_query.query(
            dataset,
            clock=QueryClock.pre_open(as_of_date),
            start_date=start,
            end_date=as_of_date,
            instrument_ids=(instrument_id,),
        )
    except (FileNotFoundError, LookupError, OSError):
        return DailyReferenceMetrics(None, None, None, None)
    if frame.is_empty():
        return DailyReferenceMetrics(None, None, None, None)

    ordered = frame.sort("trade_date")
    rows = ordered.to_dicts()
    valid_rows = [
        r
        for r in rows
        if r.get("close") is not None
        and math.isfinite(float(r["close"]))
        and float(r["close"]) > 0.0
    ]
    if not valid_rows:
        return DailyReferenceMetrics(None, None, None, None)

    last = valid_rows[-1]
    last_day = last["trade_date"]
    parsed_day = (
        last_day if isinstance(last_day, date) else date.fromisoformat(str(last_day))
    )
    pre_close = float(last["close"])
    prev_ohlc = DailyReferenceBar(
        trade_date=parsed_day,
        open=float(last.get("open") or pre_close),
        high=float(last.get("high") or pre_close),
        low=float(last.get("low") or pre_close),
        close=pre_close,
    )

    true_ranges: list[float] = []
    volumes: list[float] = []
    prev_c: float | None = None
    for row in valid_rows:
        hi = float(row.get("high") or row["close"])
        lo = float(row.get("low") or row["close"])
        cl = float(row["close"])
        pc_raw = row.get("pre_close")
        pc = float(pc_raw) if pc_raw is not None and float(pc_raw) > 0.0 else prev_c
        if pc is not None:
            tr = max(hi - lo, abs(hi - pc), abs(lo - pc))
        else:
            tr = max(0.0, hi - lo)
        if math.isfinite(tr) and tr >= 0.0:
            true_ranges.append(tr)
        vol_raw = row.get("volume")
        if vol_raw is not None:
            vol = float(vol_raw)
            if math.isfinite(vol) and vol > 0.0:
                volumes.append(vol)
        prev_c = cl

    tail_tr = true_ranges[-20:]
    tail_vol = volumes[-20:]
    atr_20 = (sum(tail_tr) / len(tail_tr)) if tail_tr else None
    adv_20 = (sum(tail_vol) / len(tail_vol)) if tail_vol else None
    return DailyReferenceMetrics(
        pre_close=pre_close,
        prev_day_ohlc=prev_ohlc,
        atr_20=atr_20,
        adv_20_shares=adv_20,
    )


def read_day_ohlc_from_lake(
    lake_query: LakeQueryService,
    *,
    instrument_id: int,
    asset_class: str,
    trade_date: date,
) -> tuple[float | None, float | None, float | None, float | None, float | None]:
    """Return ``(pre_close, open, high, low, close)`` for ``trade_date`` from lake."""
    dataset = "etf_daily" if asset_class == "etf" else "equity_daily"
    try:
        frame = lake_query.query(
            dataset,
            clock=QueryClock.post_close(trade_date),
            start_date=trade_date - timedelta(days=10),
            end_date=trade_date,
            instrument_ids=(instrument_id,),
        )
    except (FileNotFoundError, LookupError, OSError):
        return None, None, None, None, None
    if frame.is_empty():
        return None, None, None, None, None

    ordered = frame.sort("trade_date")
    exact = ordered.filter(pl.col("trade_date") == trade_date)
    if not exact.is_empty():
        row = exact.to_dicts()[-1]
        pre_close = _opt_pos_float(row.get("pre_close"))
        if pre_close is None:
            prior = ordered.filter(pl.col("trade_date") < trade_date)
            if not prior.is_empty():
                pre_close = _opt_pos_float(prior.to_dicts()[-1].get("close"))
        return (
            pre_close,
            _opt_pos_float(row.get("open")),
            _opt_pos_float(row.get("high")),
            _opt_pos_float(row.get("low")),
            _opt_pos_float(row.get("close")),
        )
    # Fallback: prior close as pre_close
    prior = ordered.filter(pl.col("trade_date") < trade_date)
    if not prior.is_empty():
        return _opt_pos_float(prior.to_dicts()[-1].get("close")), None, None, None, None
    return None, None, None, None, None


def _opt_pos_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        return val if math.isfinite(val) and val > 0.0 else None
    return None


def bars_df_to_domain(frame: pl.DataFrame) -> tuple[IntradayBar, ...]:
    """Convert Polars intraday bar DataFrame into pure ``IntradayBar`` tuple."""
    if frame.is_empty():
        return ()
    has_complete = "is_complete" in frame.columns
    out: list[IntradayBar] = []
    for row in frame.iter_rows(named=True):
        bar_end = row["bar_end"]
        td = row["trade_date"]
        if not isinstance(bar_end, datetime) or not isinstance(td, date):
            continue
        out.append(
            IntradayBar(
                bar_end=to_cst(bar_end),
                trade_date=td,
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row["volume"]),
                amount=float(row["amount"]),
                is_complete=bool(row["is_complete"]) if has_complete else True,
            )
        )
    return tuple(out)


def ticks_df_to_domain(frame: pl.DataFrame) -> tuple[IntradayTick, ...]:
    """Convert Polars single-day tick DataFrame into pure ``IntradayTick`` tuple."""
    if frame.is_empty():
        return ()
    out: list[IntradayTick] = []
    for row in frame.iter_rows(named=True):
        td = row["trade_date"]
        if not isinstance(td, date):
            continue
        out.append(
            IntradayTick(
                trade_date=td,
                time_label=str(row["time_label"]),
                time_minutes=int(row["time_minutes"]),
                price=float(row["price"]),
                volume=float(row["volume"]),
                amount=float(row["amount"]),
                side=str(row.get("side") or "neutral"),
            )
        )
    return tuple(out)


def resolve_instruments_by_ids_or_symbols(
    control_store: StateControlStore,
    *,
    instrument_ids: Sequence[int] = (),
    symbols: Sequence[str] = (),
) -> list[InstrumentMasterRow]:
    """Resolve deduplicated ``InstrumentMasterRow`` entries in input order."""
    resolved: list[InstrumentMasterRow] = []
    seen: set[int] = set()
    for iid in instrument_ids:
        row = control_store.get_instrument(int(iid))
        if row is not None and row.instrument_id not in seen:
            seen.add(row.instrument_id)
            resolved.append(row)
    for sym in symbols:
        cleaned = sym.strip().upper()
        if not cleaned:
            continue
        resolved_id = control_store.resolve_instrument_id(cleaned)
        if resolved_id is None:
            continue
        row = control_store.get_instrument(resolved_id)
        if row is not None and row.instrument_id not in seen:
            seen.add(row.instrument_id)
            resolved.append(row)
    return resolved
