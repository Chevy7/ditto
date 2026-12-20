"""Lake v2 QueryClock-enforced market candles for the instrument chart."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_data.services.market_types import AdjType
from ditto_kernel.query_clock import POST_CLOSE, QueryClock

from ditto_application.contracts.catalog_maturity import blocked_catalog_datasets
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade

__all__ = [
    "MarketChartBar",
    "MarketChartQueryFacade",
    "MarketChartRequest",
    "MarketChartView",
    "MarketChartWeek",
]

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_MAX_CHART_RANGE_DAYS = 3660


@dataclass(frozen=True)
class MarketChartRequest:
    """One chart identity and its server-supplied decision clock."""

    instrument_id: int
    asset_class: str
    start_date: date
    end_date: date
    period: str
    adjustment: str
    allow_experimental_data: bool
    now: datetime
    listed_on: date | None = None
    delisted_on: date | None = None
    exchange: str = "SSE"
    historical_cutoff: bool = False
    clock: QueryClock | None = None


@dataclass(frozen=True)
class MarketChartWeek:
    """Exchange sessions and the observations actually used for a weekly candle."""

    status: Literal["closed", "forming", "incomplete", "no_trades"]
    last_open_session: str | None
    price_sessions: tuple[str, ...]
    no_trade_sessions: tuple[str, ...]
    uncovered_sessions: tuple[str, ...]
    missing_adjustment_sessions: tuple[str, ...]


@dataclass(frozen=True)
class MarketChartBar:
    """One calendar-bound price period with Lake v2 generation provenance."""

    trade_date: str
    first_trade_date: str
    last_trade_date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    amount: float
    source_snapshot_ids: tuple[str, ...]
    available_at: datetime
    published_at: datetime
    partial: bool
    week: MarketChartWeek | None = None


@dataclass(frozen=True)
class MarketChartView:
    """Chart result and complete cutoff, calendar, and generation provenance."""

    instrument_id: int
    period: str
    adjustment: str
    as_of: datetime
    knowledge_cutoff: datetime
    publication_cutoff: datetime
    timezone: str
    calendar_snapshot_ids: tuple[str, ...]
    source_snapshot_ids: tuple[str, ...]
    sources: tuple[str, ...]
    latest_price_date: str | None
    stale_reason: str | None
    missing_sessions: tuple[str, ...]
    bars: tuple[MarketChartBar, ...]
    data_version_id: str | None = None
    latest_week: MarketChartWeek | None = None
    missing_adjustment_sessions: tuple[str, ...] = ()
    adjustment_anchor_date: str | None = None
    provisional_adjustment: bool = False


@dataclass(frozen=True, slots=True)
class _DailyRow:
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    amount: float
    source: str
    is_suspended: bool
    has_adj_factor: bool


def _period_key(day: date, period: str) -> tuple[int, int]:
    if period == "weekly":
        iso = day.isocalendar()
        return iso.year, iso.week
    if period == "monthly":
        return day.year, day.month
    return day.year, day.toordinal()


def _period_bounds(day: date, period: str) -> tuple[date, date]:
    if period == "weekly":
        start = day - timedelta(days=day.weekday())
        return start, start + timedelta(days=6)
    if period == "monthly":
        start = day.replace(day=1)
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return start, next_month - timedelta(days=1)
    return day, day


def _window_days(sorted_days: list[str], start: str, end: str) -> list[str]:
    lo = bisect_left(sorted_days, start)
    hi = bisect_right(sorted_days, end)
    return sorted_days[lo:hi]


def _is_visible_session(day: date, clock: QueryClock) -> bool:
    if clock.phase == POST_CLOSE:
        return day <= clock.as_of_date
    return day < clock.as_of_date


def _session_close_utc(day_iso: str) -> datetime:
    day = date.fromisoformat(day_iso)
    return datetime.combine(day, time(15), tzinfo=_SHANGHAI).astimezone(UTC)


def _stale_chart_reason(missing: tuple[str, ...], latest: str | None) -> str | None:
    if latest is None and missing:
        return "no_visible_price"
    if latest and any(day > latest for day in missing):
        return "missing_expected_session"
    return None


def _empty_chart(
    request: MarketChartRequest,
    cutoff: datetime,
    *,
    data_version_id: str | None = None,
    calendar_ids: tuple[str, ...] = (),
    latest_week: MarketChartWeek | None = None,
) -> MarketChartView:
    return MarketChartView(
        instrument_id=request.instrument_id,
        period=request.period,
        adjustment=request.adjustment,
        as_of=cutoff,
        knowledge_cutoff=cutoff,
        publication_cutoff=cutoff,
        timezone="Asia/Shanghai",
        calendar_snapshot_ids=calendar_ids,
        source_snapshot_ids=(data_version_id,) if data_version_id else (),
        sources=(),
        latest_price_date=None,
        stale_reason=None,
        missing_sessions=(),
        bars=(),
        data_version_id=data_version_id,
        latest_week=latest_week,
    )


def _bounded_chart_request(
    request: MarketChartRequest,
) -> tuple[MarketChartRequest, datetime, QueryClock]:
    if request.period not in {"daily", "weekly", "monthly"}:
        raise AppQueryError("unsupported chart period")
    if request.adjustment not in {"none", "qfq", "hfq"}:
        raise AppQueryError("unsupported chart adjustment")
    if request.asset_class not in {"stock", "etf"}:
        raise AppQueryError("market chart supports stock and ETF only")
    if (
        request.start_date > request.end_date
        or (request.end_date - request.start_date).days > _MAX_CHART_RANGE_DAYS
    ):
        raise AppQueryError("invalid chart date range")
    if request.now.tzinfo is None:
        raise AppQueryError("chart decision time must include UTC offset")

    as_of = request.now.astimezone(UTC)
    clock = request.clock if request.clock is not None else clock_from_cutoff(as_of)
    max_visible_day = (
        clock.as_of_date
        if clock.phase == POST_CLOSE
        else clock.as_of_date - timedelta(days=1)
    )
    start_date = max(request.start_date, request.listed_on or request.start_date)
    end_date = min(
        request.end_date,
        max_visible_day,
        request.delisted_on - timedelta(days=1)
        if request.delisted_on
        else request.end_date,
    )
    return (
        replace(request, start_date=start_date, end_date=end_date),
        as_of,
        clock,
    )


def _weekly_evidence(
    sessions: list[str],
    group: list[tuple[str, _DailyRow]],
    no_trade: tuple[str, ...],
    uncovered: tuple[str, ...],
    missing_adjustments: set[str],
    clock: QueryClock,
) -> MarketChartWeek:
    missing_factors = tuple(day for day in uncovered if day in missing_adjustments)
    mature_gap = any(
        _is_visible_session(date.fromisoformat(day), clock) for day in uncovered
    )
    status: Literal["closed", "forming", "incomplete", "no_trades"]
    if mature_gap or missing_factors:
        status = "incomplete"
    elif uncovered:
        status = "forming"
    else:
        status = "closed" if group else "no_trades"
    return MarketChartWeek(
        status=status,
        last_open_session=sessions[-1] if sessions else None,
        price_sessions=tuple(day for day, _ in group),
        no_trade_sessions=no_trade,
        uncovered_sessions=uncovered,
        missing_adjustment_sessions=missing_factors,
    )


def _latest_week_evidence(
    request: MarketChartRequest,
    open_days: list[str],
    clock: QueryClock,
    bars: tuple[MarketChartBar, ...] = (),
    suspensions: set[str] | None = None,
    missing_adjustments: tuple[str, ...] = (),
) -> MarketChartWeek | None:
    if request.period != "weekly":
        return None
    first, last = _period_bounds(request.end_date, "weekly")
    if bars and first.isoformat() <= bars[-1].trade_date <= last.isoformat():
        return bars[-1].week
    start = max(first, request.listed_on or first).isoformat()
    end = min(
        last,
        request.delisted_on - timedelta(days=1) if request.delisted_on else last,
    ).isoformat()
    sessions = _window_days(open_days, start, end)
    no_trade = tuple(
        day
        for day in sessions
        if suspensions
        and day in suspensions
        and _is_visible_session(date.fromisoformat(day), clock)
    )
    return _weekly_evidence(
        sessions,
        [],
        no_trade,
        tuple(day for day in sessions if day not in no_trade),
        set(missing_adjustments),
        clock,
    )


def _extract_daily_rows(
    frame: pl.DataFrame,
    *,
    adj_col: str,
) -> tuple[dict[str, _DailyRow], set[str], set[str]]:
    by_day: dict[str, _DailyRow] = {}
    suspensions: set[str] = set()
    sources_seen: set[str] = set()
    for row in frame.iter_rows(named=True):
        raw_day = row["trade_date"]
        day_iso = (
            raw_day.isoformat() if isinstance(raw_day, date) else str(raw_day)[:10]
        )
        vol = float(row["volume"]) if row.get("volume") is not None else 0.0
        suspended = (
            bool(row["is_suspended"])
            if "is_suspended" in row and row["is_suspended"] is not None
            else vol <= 0.0
        )
        source = str(row.get("source") or "tushare")
        sources_seen.add(source)
        if suspended:
            suspensions.add(day_iso)
            continue
        if (
            row.get("open") is None
            or row.get("high") is None
            or row.get("low") is None
            or row.get("close") is None
        ):
            continue
        adj_val = row.get(adj_col)
        by_day[day_iso] = _DailyRow(
            trade_date=day_iso,
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=vol,
            amount=float(row["amount"]) if row.get("amount") is not None else 0.0,
            source=source,
            is_suspended=False,
            has_adj_factor=adj_val is not None and float(adj_val) > 0.0,
        )
    return by_day, suspensions, sources_seen


class MarketChartQueryFacade:
    """Read PIT-visible chart candles directly from Lake v2 under QueryClock."""

    def __init__(
        self,
        lake_market: LakeMarketReader,
        metadata: MetadataQueryFacade | None = None,
        market: MarketQueryFacade | None = None,
    ) -> None:
        self._lake_market = lake_market
        self._metadata = metadata
        self._market = market

    def get_chart(self, request: MarketChartRequest) -> MarketChartView:
        """Return candles visible at the request's QueryClock / cutoff."""
        bounded, as_of, clock = _bounded_chart_request(request)
        dataset_key = (
            "etf_bars_nav_daily" if bounded.asset_class == "etf" else "eq_bars_daily"
        )
        version_id = self._lake_market.version_id(dataset_key)
        calendar_id = f"lake-v2:trading_calendar:{bounded.exchange}"

        if bounded.start_date > bounded.end_date:
            return _empty_chart(
                bounded,
                as_of,
                data_version_id=version_id,
                calendar_ids=(calendar_id,),
            )

        self._assert_allowed(bounded)

        period_start = _period_bounds(bounded.start_date, bounded.period)[0]
        period_end = _period_bounds(bounded.end_date, bounded.period)[1]
        open_days = [
            d.isoformat()
            for d in self._lake_market.open_trading_dates(
                period_start,
                period_end,
                exchange=bounded.exchange,
            )
        ]

        in_range_open = _window_days(
            open_days,
            bounded.start_date.isoformat(),
            bounded.end_date.isoformat(),
        )
        if not in_range_open:
            return _empty_chart(
                bounded,
                as_of,
                data_version_id=version_id,
                calendar_ids=(calendar_id,),
                latest_week=_latest_week_evidence(bounded, open_days, clock),
            )

        asset_literal: Literal["stock", "etf"] = (
            "etf" if bounded.asset_class == "etf" else "stock"
        )
        try:
            frame = self._lake_market.bars(
                asset_class=asset_literal,
                clock=clock,
                start=bounded.start_date,
                end=bounded.end_date,
                instrument_ids=[bounded.instrument_id],
                adj=AdjType(bounded.adjustment),
            ).sort("trade_date")
        except (ValueError, OSError, pl.exceptions.PolarsError) as exc:
            raise AppQueryError(f"lake chart query failed: {exc}") from exc

        adj_col = "adj_factor"
        by_day, suspensions, sources_seen = _extract_daily_rows(frame, adj_col=adj_col)

        missing_sessions = tuple(
            day
            for day in in_range_open
            if day not in by_day
            and day not in suspensions
            and _is_visible_session(date.fromisoformat(day), clock)
        )
        missing_adjustments = (
            tuple(
                sorted(day for day, item in by_day.items() if not item.has_adj_factor)
            )
            if bounded.adjustment != "none"
            else ()
        )
        missing_adj_set = set(missing_adjustments)

        grouped: dict[tuple[int, int], list[tuple[str, _DailyRow]]] = {}
        for day_iso, daily_row in sorted(by_day.items()):
            grouped.setdefault(
                _period_key(date.fromisoformat(day_iso), bounded.period), []
            ).append((day_iso, daily_row))

        bars: list[MarketChartBar] = []
        for group in grouped.values():
            first_day, first = group[0]
            last_day, last = group[-1]
            p_start, p_end = _period_bounds(
                date.fromisoformat(first_day), bounded.period
            )
            w_start = max(p_start, bounded.listed_on or p_start).isoformat()
            w_end = min(
                p_end,
                bounded.delisted_on - timedelta(days=1)
                if bounded.delisted_on
                else p_end,
            ).isoformat()
            sessions = _window_days(open_days, w_start, w_end)
            no_trade = tuple(day for day in sessions if day in suspensions)
            expected = [day for day in sessions if day not in suspensions]
            uncovered = tuple(day for day in expected if day not in by_day)
            week = (
                _weekly_evidence(
                    sessions,
                    group,
                    no_trade,
                    uncovered,
                    missing_adj_set,
                    clock,
                )
                if bounded.period == "weekly"
                else None
            )
            partial = week.status != "closed" if week is not None else bool(uncovered)
            close_ts = _session_close_utc(last_day)
            bars.append(
                MarketChartBar(
                    trade_date=last_day,
                    first_trade_date=first_day,
                    last_trade_date=last_day,
                    open=first.open,
                    high=max(item.high for _, item in group),
                    low=min(item.low for _, item in group),
                    close=last.close,
                    volume=sum(item.volume for _, item in group),
                    amount=sum(item.amount for _, item in group),
                    source_snapshot_ids=(version_id,),
                    available_at=close_ts,
                    published_at=close_ts,
                    partial=partial,
                    week=week,
                )
            )

        bars_tuple = tuple(bars)
        latest_price_date = max(by_day, default=None)
        anchor = (
            latest_price_date
            if bounded.adjustment == "qfq" and latest_price_date is not None
            else None
        )
        return MarketChartView(
            instrument_id=bounded.instrument_id,
            period=bounded.period,
            adjustment=bounded.adjustment,
            as_of=as_of,
            knowledge_cutoff=as_of,
            publication_cutoff=as_of,
            timezone="Asia/Shanghai",
            calendar_snapshot_ids=(calendar_id,),
            source_snapshot_ids=(version_id,),
            sources=tuple(sorted(sources_seen)),
            latest_price_date=latest_price_date,
            stale_reason=_stale_chart_reason(missing_sessions, latest_price_date),
            missing_sessions=missing_sessions,
            bars=bars_tuple,
            data_version_id=version_id,
            latest_week=_latest_week_evidence(
                bounded,
                open_days,
                clock,
                bars_tuple,
                suspensions,
                missing_adjustments,
            ),
            missing_adjustment_sessions=missing_adjustments,
            adjustment_anchor_date=anchor,
            provisional_adjustment=False,
        )

    def _assert_allowed(self, request: MarketChartRequest) -> None:
        if self._market is not None:
            self._market.assert_bars_allowed(
                asset_class=request.asset_class,
                instrument_id=request.instrument_id,
                allow_experimental_data=request.allow_experimental_data,
            )
            if request.adjustment != "none":
                factor_ds = "fund_adj" if request.asset_class == "etf" else "adj_factor"
                self._market.assert_adjustment_allowed(
                    allow_experimental_data=request.allow_experimental_data,
                    datasets=(factor_ds,),
                )
            return
        datasets = [
            "etf_daily" if request.asset_class == "etf" else "stock_daily",
        ]
        if request.adjustment != "none":
            datasets.append(
                "fund_adj" if request.asset_class == "etf" else "adj_factor"
            )
        blocked = blocked_catalog_datasets(
            datasets,
            allow_experimental_data=request.allow_experimental_data,
        )
        if blocked:
            raise AppQueryError(
                "chart query requires experimental dataset maturity: "
                + ", ".join(blocked)
            )
