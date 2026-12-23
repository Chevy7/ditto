"""Trading-session schedule and per-symbol quote freshness classification."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, time
from typing import Final
from zoneinfo import ZoneInfo

from ditto_data.live.catalog import LiveQuoteFreshnessState, TradingSessionKind

__all__ = [
    "CLOSED_MAX_AGE_SECONDS",
    "DELAYED_10M_MAX_AGE_SECONDS",
    "DELAYED_APAC_MAX_AGE_SECONDS",
    "LIVE_MAX_AGE_SECONDS",
    "classify_quote_freshness",
    "is_expect_active_trading",
]

LIVE_MAX_AGE_SECONDS: Final[float] = 180.0
DELAYED_10M_MAX_AGE_SECONDS: Final[float] = 1200.0
# APAC cash exchanges (HKEX/TSE/KRX) carry 15-20m free public delays; allow 25m ceiling.
DELAYED_APAC_MAX_AGE_SECONDS: Final[float] = 1500.0
MAX_FUTURE_DRIFT_SECONDS: Final[float] = 300.0
# Even when markets are closed (weekends / long holidays), quotes older than 10 days
# indicate a silently frozen upstream feed (e.g. Tencent DXY) rather than normal close.
CLOSED_MAX_AGE_SECONDS: Final[float] = 10 * 86_400.0

_TZ_NY: Final[ZoneInfo] = ZoneInfo("America/New_York")
_TZ_HK: Final[ZoneInfo] = ZoneInfo("Asia/Hong_Kong")
_TZ_TOKYO: Final[ZoneInfo] = ZoneInfo("Asia/Tokyo")
_TZ_BERLIN: Final[ZoneInfo] = ZoneInfo("Europe/Berlin")
_TZ_SHANGHAI: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")

_CLOSED_MARKET_STATES: Final[frozenset[str]] = frozenset(
    {"CLOSED", "CLOSE", "POST_MKT", "POSTPOST", "POST"}
)

_MONDAY = 0
_FRIDAY = 4
_SATURDAY = 5
_SUNDAY = 6


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _is_crypto_active(utc_dt: datetime, *, is_realtime: bool) -> bool:
    del utc_dt, is_realtime
    return True


def _is_cme_23x5_active(utc_dt: datetime, *, is_realtime: bool) -> bool:
    del is_realtime
    # CME Globex / global OTC FX & metals: Sun 18:00 ET -> Fri 17:00 ET
    # with daily 17:00-18:00 ET maintenance break.
    ny = utc_dt.astimezone(_TZ_NY)
    wd = ny.weekday()
    t = ny.time()
    if wd == _SATURDAY:
        return False
    if wd == _SUNDAY:
        return t >= time(18, 0)
    if wd == _FRIDAY:
        return t < time(17, 0)
    return not (time(17, 0) <= t < time(18, 0))


def _is_cn_sge_fx_active(utc_dt: datetime, *, is_realtime: bool) -> bool:
    del is_realtime
    # SGE / CFETS / SGX A50: Mon-Fri day + night sessions; Tue-Sat 00:00-05:00 overnight
    # tail. Monday 00:00-05:00 CST has NO prior Sunday night session!
    cn = utc_dt.astimezone(_TZ_SHANGHAI)
    wd = cn.weekday()
    t = cn.time()
    if wd == _SUNDAY:
        return False
    if wd == _MONDAY:
        return t >= time(9, 0)
    if wd == _SATURDAY:
        return t < time(5, 0)
    return t >= time(9, 0) or t < time(5, 0)


def _is_us_cash_active(utc_dt: datetime, *, is_realtime: bool) -> bool:
    ny = utc_dt.astimezone(_TZ_NY)
    open_t = time(9, 30) if is_realtime else time(9, 45)
    return ny.weekday() <= _FRIDAY and open_t <= ny.time() <= time(16, 15)


def _is_hk_cash_active(utc_dt: datetime, *, is_realtime: bool) -> bool:
    hk = utc_dt.astimezone(_TZ_HK)
    t = hk.time()
    # Pad morning & afternoon open by 20m when feed is delayed so yesterday's close
    # does not trigger a false stale storm before the first delayed tick arrives.
    morning_open = time(9, 30) if is_realtime else time(9, 50)
    afternoon_open = time(13, 0) if is_realtime else time(13, 20)
    in_session = (morning_open <= t <= time(12, 15)) or (
        afternoon_open <= t <= time(16, 15)
    )
    return hk.weekday() <= _FRIDAY and in_session


def _is_jp_cash_active(utc_dt: datetime, *, is_realtime: bool) -> bool:
    jp = utc_dt.astimezone(_TZ_TOKYO)
    t = jp.time()
    morning_open = time(9, 0) if is_realtime else time(9, 25)
    afternoon_open = time(12, 30) if is_realtime else time(12, 55)
    in_session = (morning_open <= t <= time(11, 35)) or (
        afternoon_open <= t <= time(15, 45)
    )
    return jp.weekday() <= _FRIDAY and in_session


def _is_kr_cash_active(utc_dt: datetime, *, is_realtime: bool) -> bool:
    kr = utc_dt.astimezone(_TZ_TOKYO)  # KST == JST (UTC+9, no DST)
    morning_open = time(9, 0) if is_realtime else time(9, 25)
    return kr.weekday() <= _FRIDAY and morning_open <= kr.time() <= time(15, 45)


def _is_eu_cash_active(utc_dt: datetime, *, is_realtime: bool) -> bool:
    eu = utc_dt.astimezone(_TZ_BERLIN)
    morning_open = time(9, 0) if is_realtime else time(9, 20)
    return eu.weekday() <= _FRIDAY and morning_open <= eu.time() <= time(17, 45)


_SESSION_CHECKERS: Final[dict[TradingSessionKind, Callable[..., bool]]] = {
    "crypto_24x7": _is_crypto_active,
    "cme_23x5": _is_cme_23x5_active,
    "cn_sge_fx": _is_cn_sge_fx_active,
    "us_cash": _is_us_cash_active,
    "hk_cash": _is_hk_cash_active,
    "jp_cash": _is_jp_cash_active,
    "kr_cash": _is_kr_cash_active,
    "eu_cash": _is_eu_cash_active,
}

_APAC_DELAYED_SESSIONS: Final[frozenset[TradingSessionKind]] = frozenset(
    {"hk_cash", "jp_cash", "kr_cash"}
)


def is_expect_active_trading(
    session_kind: TradingSessionKind,
    now_utc: datetime,
    *,
    is_realtime: bool = True,
) -> bool:
    """Return True when ``session_kind`` is expected to emit active ticks."""
    checker = _SESSION_CHECKERS.get(session_kind)
    return (
        checker(_to_utc(now_utc), is_realtime=is_realtime)
        if checker is not None
        else False
    )


def _classify_active_age(
    *,
    session_kind: TradingSessionKind,
    age_seconds: float,
    is_realtime: bool,
    explicitly_closed: bool,
) -> tuple[LiveQuoteFreshnessState, bool]:
    if is_realtime:
        max_age = LIVE_MAX_AGE_SECONDS
    elif session_kind in _APAC_DELAYED_SESSIONS:
        max_age = DELAYED_APAC_MAX_AGE_SECONDS
    else:
        max_age = DELAYED_10M_MAX_AGE_SECONDS
    if age_seconds <= max_age:
        return ("live" if is_realtime else "delayed_10m"), False
    if explicitly_closed and age_seconds <= CLOSED_MAX_AGE_SECONDS:
        return "market_closed", False
    return "stale", True


def classify_quote_freshness(
    *,
    session_kind: TradingSessionKind,
    quote_time: datetime | None,
    is_realtime: bool,
    market_state: str | None,
    now_utc: datetime,
) -> tuple[LiveQuoteFreshnessState, bool]:
    """
    Classify quote freshness and whether per-symbol failover should run.

    Fails closed (`stale`) whenever ``quote_time`` is missing, future-drifted,
    or older than ``CLOSED_MAX_AGE_SECONDS`` even outside active trading hours.
    """
    utc_now = _to_utc(now_utc)
    if quote_time is None:
        return "stale", True

    age_seconds = (utc_now - _to_utc(quote_time)).total_seconds()
    if age_seconds < -MAX_FUTURE_DRIFT_SECONDS or age_seconds > CLOSED_MAX_AGE_SECONDS:
        return "stale", True

    if not is_expect_active_trading(session_kind, utc_now, is_realtime=is_realtime):
        return "market_closed", False

    explicitly_closed = (market_state or "").strip().upper() in _CLOSED_MARKET_STATES
    return _classify_active_age(
        session_kind=session_kind,
        age_seconds=age_seconds,
        is_realtime=is_realtime,
        explicitly_closed=explicitly_closed,
    )
