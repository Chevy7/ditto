"""Source-bound market candles for the instrument chart."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from functools import cache, partial
from typing import Literal, NamedTuple
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.provider_payload import ProviderPayloadReader
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotReader
from ditto_data.query.contracts import DatasetSnapshot, PITQueryContext
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead
from ditto_data.services.market_status import is_full_day_suspension
from ditto_features.technical_analysis.contracts import TechnicalBar
from ditto_kernel.identity import InstrumentId

from ditto_application.canonical_market import CanonicalMarket
from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import factor_dataset
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.retained_calendar import (
    RetainedCalendarAbsent,
    RetainedCalendarWindow,
    calendar_has_complete_authority,
    calendar_has_single_source,
    retained_calendar_window,
    snapshot_observed_by,
)
from ditto_application.queries.technical_analysis_source import (
    AdjustmentFactor,
    ProviderPayloadTechnicalAnalysisSource,
    SuspensionEvidence,
)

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
    # Set on the published path: the bars come from a release built before the
    # cutoff, so a live chart's latest session is final.
    released: bool = False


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
    """One calendar-bound price period with exact source revisions."""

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
    """Chart result and the complete cutoff and calendar identity."""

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


class _ChartRows(NamedTuple):
    bars: tuple[MarketChartBar, ...]
    missing: tuple[str, ...]
    latest_price_date: str | None
    missing_adjustments: tuple[str, ...]
    anchor: str | None
    provisional_adjustment: bool


def _empty_chart(request: MarketChartRequest, cutoff: datetime) -> MarketChartView:
    return MarketChartView(
        instrument_id=request.instrument_id,
        period=request.period,
        adjustment=request.adjustment,
        as_of=cutoff,
        knowledge_cutoff=cutoff,
        publication_cutoff=cutoff,
        timezone="Asia/Shanghai",
        calendar_snapshot_ids=(),
        source_snapshot_ids=(),
        sources=(),
        latest_price_date=None,
        stale_reason=None,
        missing_sessions=(),
        bars=(),
    )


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


def _snapshot_range(value: str) -> str:
    return value.replace("-", "")


def _require_chart_ticker(value: str | None) -> str:
    if value is None:
        raise AppQueryError("effective chart ticker mapping is unavailable")
    return value


def _snapshot_observed_at(
    snapshots: ProviderSnapshotReader, snapshot_id: str, cutoff: datetime
) -> datetime:
    snapshot = snapshots.get_snapshot(snapshot_id)
    if snapshot is None:
        raise AppQueryError("contributing chart snapshot is unavailable")
    return snapshot_observed_by(snapshot, cutoff)


def _observed_at_reader(
    snapshots: ProviderSnapshotReader, as_of: datetime
) -> Callable[[str], datetime]:
    """
    Resolve each snapshot's observation time once per request.

    Candles share the same contributing snapshot set, so resolving per bar
    and per candle would re-read every snapshot from the reader thousands
    of times on a long daily range.
    """
    resolved: dict[str, datetime] = {}

    def observed_at(snapshot_id: str) -> datetime:
        if snapshot_id not in resolved:
            resolved[snapshot_id] = _snapshot_observed_at(snapshots, snapshot_id, as_of)
        return resolved[snapshot_id]

    return observed_at


class _SnapshotIndex(NamedTuple):
    """Per-request snapshot lookups resolved once for all candles."""

    observed_at: Callable[[str], datetime]
    absence_sources: tuple[ProviderSnapshot, ...]


def _published_chart_calendar(
    market: CanonicalMarket, first: date, last: date
) -> RetainedCalendarWindow:
    sessions = market.dates(first, last)
    if sessions["is_open"].null_count():
        raise AppQueryError("canonical chart calendar contains an unknown session")
    return RetainedCalendarWindow(
        days=sorted(
            day.isoformat() for day in sessions.filter(pl.col("is_open"))["trade_date"]
        ),
        authority={
            day.isoformat(): sid
            for day, sid in sessions.select(
                "trade_date", "source_snapshot_id"
            ).iter_rows()
        },
        shard_sources=dict(sessions.select("source_snapshot_id", "source").iter_rows()),
        revision_gaps=frozenset(),
        gap_sources={},
    )


def _published_chart_lifecycle(
    request: MarketChartRequest, market: CanonicalMarket
) -> MarketChartRequest:
    if not request.historical_cutoff:
        return request
    roster = market.publication.manifest.inputs.context.get("roster")
    if not isinstance(roster, list):
        return request
    # Only dates carried by the publication visible at this cutoff may change
    # which market sessions the security was expected to cover.
    bounds = {
        (str(row.get("list_date") or ""), str(row.get("delist_date") or ""))
        for row in roster
        if isinstance(row, dict)
        and str(row.get("instrument_id")) == str(request.instrument_id)
    }
    if len(bounds) != 1:
        return request
    listed, delisted = bounds.pop()
    bounded, _ = _bounded_chart_request(
        replace(
            request,
            listed_on=date.fromisoformat(listed) if listed else None,
            delisted_on=date.fromisoformat(delisted) if delisted else None,
        )
    )
    return bounded


def _published_chart_suspensions(
    market: CanonicalMarket,
    query: CanonicalRead,
    first: date,
    last: date,
    observed: dict[str, datetime],
) -> dict[str, SuspensionEvidence]:
    rows = market.read("stock_status", replace(query, start=first, end=last))
    return {
        day.isoformat(): SuspensionEvidence(sid, observed[sid], observed[sid])
        for day, sid, suspended, timing in rows.select(
            "trade_date", "source_snapshot_id", "is_suspended", "suspend_timing"
        ).iter_rows()
        if is_full_day_suspension(suspended, timing)
    }


def _published_chart_factors(
    market: CanonicalMarket, query: CanonicalRead, observed: dict[str, datetime]
) -> dict[str, AdjustmentFactor]:
    return {
        day.isoformat(): AdjustmentFactor(value, sid, available, observed[sid])
        for day, value, sid, available in market.factors(query)
        .select("trade_date", "adj_factor", "source_snapshot_id", "availability_time")
        .iter_rows()
    }


def _bounded_chart_request(
    request: MarketChartRequest,
) -> tuple[MarketChartRequest, datetime]:
    start_date, end_date = request.start_date, request.end_date
    period, adjustment = request.period, request.adjustment
    asset_class, now = request.asset_class, request.now
    if period not in {"daily", "weekly", "monthly"}:
        raise AppQueryError("unsupported chart period")
    if adjustment not in {"none", "qfq", "hfq"}:
        raise AppQueryError("unsupported source-bound chart adjustment")
    if asset_class not in {"stock", "etf"}:
        raise AppQueryError("source-bound chart supports stock and ETF only")
    if start_date > end_date or (end_date - start_date).days > _MAX_CHART_RANGE_DAYS:
        raise AppQueryError("invalid chart date range")
    if now.tzinfo is None:
        raise AppQueryError("chart decision time must include UTC offset")
    as_of = now.astimezone(UTC)
    start_date = max(start_date, request.listed_on or start_date)
    end_date = min(
        end_date,
        as_of.astimezone(_SHANGHAI).date(),
        request.delisted_on - timedelta(days=1) if request.delisted_on else end_date,
    )
    # Only the published path binds a release and sets this again; a caller
    # cannot claim one.
    return (
        replace(request, start_date=start_date, end_date=end_date, released=False),
        as_of,
    )


def _stale_chart_reason(missing: tuple[str, ...], latest: str | None) -> str | None:
    if latest is None and missing:
        return "no_visible_price"
    if latest and any(day > latest for day in missing):
        return "missing_expected_session"
    return None


def _qfq_baseline_day(
    request: MarketChartRequest,
    days: set[str],
    as_of: datetime,
    priced_days: frozenset[str] = frozenset(),
) -> str | None:
    """Return the latest eligible open session for the requested QFQ basis."""
    if request.adjustment != "qfq":
        return None
    return max(
        (
            day
            for day in days
            if day
            <= min(
                request.end_date,
                request.delisted_on - timedelta(days=1)
                if request.delisted_on
                else request.end_date,
            ).isoformat()
            and (
                day in priced_days
                or _daily_knowledge_at(date.fromisoformat(day)) <= as_of
            )
        ),
        default=None,
    )


def _adjustment_basis(
    request: MarketChartRequest,
    calendar: RetainedCalendarWindow,
    prices: dict[str, TechnicalBar],
    factors: dict[str, AdjustmentFactor],
    suspensions: dict[str, SuspensionEvidence],
) -> tuple[str | None, bool]:
    if request.adjustment != "qfq" or not prices:
        return None, False
    weekly = request.period == "weekly"
    day = (
        max(prices)
        # A released chart anchors on its latest session; its bars are not
        # waiting for a knowledge time the anchor has to outrank.
        if request.asset_class == "etf" or request.released
        else _qfq_baseline_day(
            request,
            set(calendar.days) - suspensions.keys(),
            request.now,
            priced_days=frozenset(prices) if weekly else frozenset(),
        )
    )
    if day is not None and day in factors:
        return day, False
    if not weekly:
        raise AppQueryError(
            "exact adjustment factor missing for the chart anchor session"
        )
    earlier = max(
        (price_day for price_day in prices if price_day in factors), default=None
    )
    return earlier, True


def _status_window(request: MarketChartRequest) -> tuple[date, date]:
    """
    The natural-period window suspension authority spans.

    A weekly or monthly request ending mid-period still consumes later
    sessions when deciding candle completeness, clipped by delisting.
    """
    period_start = _period_bounds(request.start_date, request.period)[0]
    natural_end = _period_bounds(request.end_date, request.period)[1]
    period_end = min(
        natural_end,
        request.delisted_on - timedelta(days=1) if request.delisted_on else natural_end,
    )
    return period_start, period_end


def _tied_price_conflicts(
    observed_at: Callable[[str], datetime], bar: TechnicalBar, previous: TechnicalBar
) -> bool:
    """
    Equal observation timestamps do not establish revision order.

    Distinct tied shards for one session leave the chosen bar lineage and
    its knowledge/publication metadata dependent on catalog ordering even
    when the numeric values agree, so any distinct tie fails closed.
    """
    return (
        observed_at(bar.source_snapshot_id) == observed_at(previous.source_snapshot_id)
        and bar.source_snapshot_id != previous.source_snapshot_id
    )


def _row_pit_stamps(bar: TechnicalBar) -> tuple[datetime, datetime]:
    """Availability then publication clocks order same-snapshot duplicate rows."""
    return bar.knowledge_at, bar.publication_at


def _require_price_source_factor_basis(
    adjustment: str,
    price_source_snapshot: ProviderSnapshot,
    factor_shards: tuple[ProviderSnapshot, ...],
) -> None:
    """
    Reject factor shards that change the HFQ normalization basis.

    HFQ multiplies the provider's absolute factor, so a factor shard from
    another provider applies a different normalization basis; QFQ ratios stay
    within the factor dataset's own single-source selection and keep the
    fallback-source contract.
    """
    if adjustment == "hfq" and any(
        item.source != price_source_snapshot.source for item in factor_shards
    ):
        raise AppQueryError("hfq factors require the price source basis")


def _visible_bars(
    raw: tuple[TechnicalBar, ...],
    calendar: RetainedCalendarWindow,
    request: MarketChartRequest,
    suspensions: dict[str, SuspensionEvidence],
    observed_at: Callable[[str], datetime],
) -> dict[str, TechnicalBar]:
    """Pick each session's newest observed bar inside the clipped window."""
    days = set(calendar.days)
    by_day: dict[str, TechnicalBar] = {}
    for bar in raw:
        day = bar.occurred_at.astimezone(_SHANGHAI).date().isoformat()
        if (
            day
            < max(
                request.start_date, request.listed_on or request.start_date
            ).isoformat()
            or day
            > min(
                request.end_date,
                request.delisted_on - timedelta(days=1)
                if request.delisted_on
                else request.end_date,
            ).isoformat()
        ):
            continue
        if day not in days or day in suspensions:
            raise AppQueryError(
                "chart price conflicts with retained full-day suspension"
                if day in suspensions
                else "chart bar is outside the retained trading calendar"
            )
        previous = by_day.get(day)
        if previous is None or observed_at(bar.source_snapshot_id) > observed_at(
            previous.source_snapshot_id
        ):
            by_day[day] = bar
        elif _tied_price_conflicts(observed_at, bar, previous):
            raise AppQueryError("tied price revisions conflict for a chart session")
        elif bar.source_snapshot_id == previous.source_snapshot_id:
            # Duplicate rows inside one snapshot share its observation event;
            # their own PIT stamps are the only revision order they carry, and
            # a full stamp tie over differing payloads has no order at all.
            if _row_pit_stamps(bar) > _row_pit_stamps(previous):
                by_day[day] = bar
            elif _row_pit_stamps(bar) == _row_pit_stamps(previous) and bar != previous:
                raise AppQueryError(
                    "duplicate price rows tie with conflicting payloads"
                )
    return by_day


def _weekly_evidence(
    sessions: list[str],
    group: list[tuple[str, TechnicalBar]],
    no_trade: tuple[str, ...],
    uncovered: tuple[str, ...],
    missing_adjustments: set[str],
    complete_calendar: bool,
    as_of: datetime,
) -> MarketChartWeek:
    missing_factors = tuple(day for day in uncovered if day in missing_adjustments)
    mature_gap = any(
        _daily_knowledge_at(date.fromisoformat(day)) <= as_of for day in uncovered
    )
    status: Literal["closed", "forming", "incomplete", "no_trades"]
    if not complete_calendar or mature_gap or missing_factors:
        status = "incomplete"
    elif uncovered:
        status = "forming"
    else:
        status = "closed" if group else "no_trades"
    return MarketChartWeek(
        status=status,
        last_open_session=sessions[-1] if complete_calendar and sessions else None,
        price_sessions=tuple(day for day, _ in group),
        no_trade_sessions=no_trade,
        uncovered_sessions=uncovered,
        missing_adjustment_sessions=missing_factors,
    )


def _latest_week_evidence(
    request: MarketChartRequest,
    calendar: RetainedCalendarWindow,
    bars: tuple[MarketChartBar, ...] = (),
    suspensions: dict[str, SuspensionEvidence] | None = None,
    missing_adjustments: tuple[str, ...] = (),
) -> MarketChartWeek | None:
    if request.period != "weekly":
        return None
    first, last = _period_bounds(request.end_date, "weekly")
    if bars and first.isoformat() <= bars[-1].trade_date <= last.isoformat():
        return bars[-1].week
    start = max(first, request.listed_on or first).isoformat()
    end = _status_window(request)[1].isoformat()
    sessions = _window_days(calendar.days, start, end)
    no_trade = tuple(
        day
        for day in sessions
        if suspensions
        and day in suspensions
        and datetime.combine(date.fromisoformat(day), time(15), _SHANGHAI)
        <= request.now
    )
    return _weekly_evidence(
        sessions,
        [],
        no_trade,
        tuple(day for day in sessions if day not in no_trade),
        set(missing_adjustments),
        calendar_has_complete_authority(calendar, start, end),
        request.now,
    )


def _chart_rows(
    raw: tuple[TechnicalBar, ...],
    index: _SnapshotIndex,
    calendar: RetainedCalendarWindow,
    request: MarketChartRequest,
    factors: dict[str, AdjustmentFactor],
    suspensions: dict[str, SuspensionEvidence],
    ticker: Callable[[date], str | None],
) -> _ChartRows:
    """Select visible sessions, then aggregate complete or partial periods."""
    as_of = request.now.astimezone(UTC)
    snapshot_observed_at = index.observed_at
    by_day = _visible_bars(raw, calendar, request, suspensions, snapshot_observed_at)
    visible_days = [
        day
        for day in calendar.days
        if max(request.start_date, request.listed_on or request.start_date).isoformat()
        <= day
        <= min(
            request.end_date.isoformat(),
            as_of.astimezone(_SHANGHAI).date().isoformat(),
            (
                request.delisted_on - timedelta(days=1)
                if request.delisted_on
                else request.end_date
            ).isoformat(),
        )
    ]
    missing = tuple(
        day
        for day in visible_days
        if day not in by_day
        and day not in suspensions
        and _daily_knowledge_at(date.fromisoformat(day)) <= as_of
    )
    missing_adjustments: set[str] = (
        by_day.keys() - factors.keys() if request.adjustment != "none" else set()
    )
    if missing_adjustments and request.period != "weekly":
        raise AppQueryError("exact adjustment factor missing for a chart price day")
    baseline_day, provisional = _adjustment_basis(
        request, calendar, by_day, factors, suspensions
    )
    if missing_adjustments:
        by_day = {day: bar for day, bar in by_day.items() if day in factors}
    grouped: dict[tuple[int, int], list[tuple[str, TechnicalBar]]] = {}
    for day, bar in sorted(by_day.items()):
        grouped.setdefault(
            _period_key(date.fromisoformat(day), request.period), []
        ).append((day, bar))
    baseline = factors[baseline_day].value if baseline_day else 1.0

    def multiplier(day: str) -> float:
        if request.adjustment == "none":
            return 1.0
        factor = factors[day].value
        return factor / baseline if request.adjustment == "qfq" else factor

    result: list[MarketChartBar] = []
    absence_sources = index.absence_sources
    for group in grouped.values():
        first_day, first = group[0]
        last_day, last = group[-1]
        period_start, period_end = _period_bounds(
            date.fromisoformat(first_day), request.period
        )
        start = max(period_start, request.listed_on or period_start).isoformat()
        end = min(
            period_end,
            request.delisted_on - timedelta(days=1)
            if request.delisted_on
            else period_end,
        ).isoformat()
        sessions = _window_days(calendar.days, start, end)
        no_trade = tuple(
            day
            for day in sessions
            if day in suspensions
            and (
                request.period != "weekly"
                or datetime.combine(date.fromisoformat(day), time(15), _SHANGHAI)
                <= as_of
            )
        )
        contributing_suspensions = [suspensions[day] for day in no_trade]
        expected = [day for day in sessions if day not in no_trade]
        complete_calendar = calendar_has_complete_authority(calendar, start, end)
        uncovered = tuple(day for day in expected if day not in by_day)
        waiting = (
            _daily_knowledge_at(date.fromisoformat(expected[-1])) > as_of
            if expected
            else True
        )
        # A released bar is final once its session closed. Every other chart
        # keeps waiting for the session's T+1 knowledge time.
        partial = (
            not complete_calendar
            or bool(uncovered)
            or (waiting and not request.released)
        )
        week = (
            _weekly_evidence(
                sessions,
                group,
                no_trade,
                uncovered,
                missing_adjustments,
                complete_calendar,
                as_of,
            )
            if request.period == "weekly"
            else None
        )
        if provisional and week and week.status == "closed":
            week = replace(week, status="incomplete")
        contributing_factors = (
            [factors[day] for day, _ in group]
            + (
                [factors[baseline_day]]
                if request.adjustment == "qfq" and baseline_day
                else []
            )
            if request.adjustment != "none"
            else []
        )
        absence_snapshot_ids = {
            item.snapshot_id
            for item in absence_sources
            if any(
                period_start.isoformat() <= day <= period_end.isoformat()
                and _snapshot_range(item.request_start)
                <= day.replace("-", "")
                <= _snapshot_range(item.request_end)
                # Absence lineage must hold for the instrument's effective
                # ticker on the missing day; an old-ticker shard across a
                # rename cannot establish that absence.
                and _absence_scope_matches(item, day, ticker)
                for day in missing
            )
        }
        bar_snapshot_ids = (
            {bar.source_snapshot_id for _, bar in group}
            | {item.snapshot_id for item in contributing_suspensions}
            | {item.snapshot_id for item in contributing_factors}
            | absence_snapshot_ids
        )
        calendar_ids = {
            snapshot_id
            for day, snapshot_id in calendar.authority.items()
            if max(period_start, request.listed_on or period_start).isoformat()
            <= day
            <= min(
                period_end,
                request.delisted_on - timedelta(days=1)
                if request.delisted_on
                else period_end,
            ).isoformat()
        }
        result.append(
            MarketChartBar(
                trade_date=last_day,
                first_trade_date=first_day,
                last_trade_date=last_day,
                open=first.open * multiplier(first_day),
                high=max(bar.high * multiplier(day) for day, bar in group),
                low=min(bar.low * multiplier(day) for day, bar in group),
                close=last.close * multiplier(last_day),
                volume=sum(bar.volume for _, bar in group),
                amount=sum(bar.turnover for _, bar in group),
                source_snapshot_ids=tuple(sorted(bar_snapshot_ids)),
                available_at=max(
                    [bar.knowledge_at for _, bar in group]
                    + [
                        snapshot_observed_at(item)
                        for item in bar_snapshot_ids | calendar_ids
                    ]
                    + [item.available_at for item in contributing_suspensions]
                    + [item.available_at for item in contributing_factors]
                    # A missing session's effect on this candle is knowable
                    # no earlier than its T+1 knowledge time.
                    + [
                        _daily_knowledge_at(date.fromisoformat(day))
                        for day in missing
                        if period_start.isoformat() <= day <= period_end.isoformat()
                    ]
                ),
                published_at=max(
                    [bar.publication_at for _, bar in group]
                    + [item.published_at for item in contributing_suspensions]
                    + [item.published_at for item in contributing_factors]
                ),
                partial=week.status != "closed" if week else partial,
                week=week,
            )
        )
    return _ChartRows(
        tuple(result),
        missing,
        max(by_day, default=None),
        tuple(sorted(missing_adjustments)),
        baseline_day,
        provisional,
    )


def _date_keys(start: date, end: date) -> list[str]:
    return [
        (start + timedelta(days=offset)).isoformat()
        for offset in range((end - start).days + 1)
    ]


def _window_hits(sorted_days: list[str], start: str, end: str) -> bool:
    """Whether any sorted compact day falls inside [start, end]."""
    index = bisect_left(sorted_days, start)
    return index < len(sorted_days) and sorted_days[index] <= end


def _window_days(sorted_days: list[str], start: str, end: str) -> list[str]:
    """Sorted compact days inside [start, end] (inclusive)."""
    lo = bisect_left(sorted_days, start)
    hi = bisect_right(sorted_days, end)
    return sorted_days[lo:hi]


def _absence_scope_matches(
    item: ProviderSnapshot, day: str, ticker: Callable[[date], str | None]
) -> bool:
    tickers = item.source_ticker_scope
    return not tickers or ticker(date.fromisoformat(day)) in tickers


def _snapshot_matches_instrument(
    item: ProviderSnapshot,
    sorted_days: list[str],
    ticker_at: Callable[[str, date], str | None],
) -> bool:
    """
    Match the partition ticker on consumable sessions only.

    A rename visible only on an unclosed day must not admit or require
    mapping for the shard. Sessions are bisected to the shard's own
    request window so scoped shards never walk the full consumable set.
    """
    tickers = item.source_ticker_scope
    if not tickers:
        return True  # Market-wide requests are filtered at the row boundary.
    return any(
        ticker_at(item.source, date.fromisoformat(day)) in tickers
        for day in _window_days(
            sorted_days,
            _snapshot_range(item.request_start),
            _snapshot_range(item.request_end),
        )
    )


def _daily_knowledge_at(day: date) -> datetime:
    """
    Retained daily datasets are knowable at T+1 15:00 Asia/Shanghai.

    The provider contract stamps knowledge_date = trade_date + 1, so a
    session becomes consumable (and its absence mature) only after that
    knowledge time, not at the market close.
    """
    return datetime.combine(day + timedelta(days=1), time(15), _SHANGHAI).astimezone(
        UTC
    )


def _consumable_sessions(
    calendar: RetainedCalendarWindow, start_date: date, end_date: date, as_of: datetime
) -> frozenset[str]:
    """
    Open sessions in the clipped window whose knowledge time passed as_of.

    A session whose daily bar is not yet knowable cannot consume evidence at
    this cutoff.
    """
    return frozenset(
        day
        for day in calendar.days
        if start_date.isoformat() <= day <= end_date.isoformat()
        and _daily_knowledge_at(date.fromisoformat(day)) <= as_of
    )


class MarketChartQueryFacade:
    """Read exact retained bars and calendar under one server-owned cutoff."""

    def __init__(
        self,
        snapshots: ProviderSnapshotReader,
        payloads: ProviderPayloadReader,
        metadata: MetadataQueryFacade,
        market: MarketQueryFacade,
        *,
        canonical: CanonicalDataService | None = None,
    ) -> None:
        self._snapshots = snapshots
        self._payloads = payloads
        self._metadata = metadata
        self._market = market
        self._canonical = canonical
        self._bars = ProviderPayloadTechnicalAnalysisSource(
            snapshot_reader=snapshots, payload_reader=payloads
        )

    def _published_market_chart(
        self,
        service: CanonicalDataService,
        request: MarketChartRequest,
        cutoff: datetime,
    ) -> MarketChartView:
        self._market.assert_bars_allowed(
            asset_class=request.asset_class,
            instrument_id=request.instrument_id,
            allow_experimental_data=request.allow_experimental_data,
        )
        # A live chart shows what the latest release closed with; a chart read at
        # a chosen cutoff keeps the knowledge clock.
        released = not request.historical_cutoff
        market = CanonicalMarket.bind(
            service,
            cutoff,
            asset_class="etf" if request.asset_class == "etf" else "stock",
            released=released,
        )
        request = replace(
            _published_chart_lifecycle(request, market), released=released
        )
        if request.start_date > request.end_date:
            return replace(
                _empty_chart(request, cutoff),
                data_version_id=market.publication.version_id,
            )
        first, last = _status_window(request)
        calendar = _published_chart_calendar(market, first, last)
        if not calendar_has_complete_authority(
            calendar, first.isoformat(), min(last, request.end_date).isoformat()
        ):
            raise AppQueryError("canonical chart calendar has incomplete authority")
        observed = market.source_observations()
        query = CanonicalRead(
            start=request.start_date,
            end=request.end_date,
            instrument_ids=(request.instrument_id,),
        )
        prices = market.prices(query)
        raw = tuple(
            TechnicalBar(
                occurred_at=datetime.combine(row["trade_date"], time(15), _SHANGHAI),
                knowledge_at=row["availability_time"],
                publication_at=observed[row["source_snapshot_id"]],
                source_snapshot_id=row["source_snapshot_id"],
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=row["volume"],
                turnover=row["amount"],
                adjustment_factor=1.0,
                suspended=False,
            )
            for row in prices.iter_rows(named=True)
        )
        suspensions = (
            _published_chart_suspensions(market, query, first, last, observed)
            if request.asset_class == "stock"
            else {}
        )
        factor_name = factor_dataset(request.asset_class)
        factors = (
            _published_chart_factors(market, query, observed)
            if raw
            and request.adjustment != "none"
            and (
                request.period != "weekly"
                or factor_name in market.publication.manifest.datasets
            )
            else {}
        )
        if factors:
            self._market.assert_adjustment_allowed(
                allow_experimental_data=request.allow_experimental_data,
                datasets=(factor_name,),
            )
        rows = _chart_rows(
            raw,
            _SnapshotIndex(observed.__getitem__, ()),
            calendar,
            request if raw else replace(request, adjustment="none"),
            factors,
            suspensions,
            lambda _: None,
        )
        return MarketChartView(
            instrument_id=request.instrument_id,
            period=request.period,
            adjustment=request.adjustment,
            as_of=cutoff,
            knowledge_cutoff=cutoff,
            publication_cutoff=cutoff,
            timezone="Asia/Shanghai",
            calendar_snapshot_ids=tuple(sorted(set(calendar.authority.values()))),
            source_snapshot_ids=tuple(
                sorted(
                    {
                        *(item.snapshot_id for item in suspensions.values()),
                        *(
                            identity
                            for bar in rows.bars
                            for identity in bar.source_snapshot_ids
                        ),
                    }
                )
            ),
            sources=tuple(
                sorted(
                    {
                        "tushare",
                        *prices.get_column("source", default=pl.Series()).drop_nulls(),
                    }
                )
            ),
            latest_price_date=rows.latest_price_date,
            stale_reason=_stale_chart_reason(rows.missing, rows.latest_price_date),
            missing_sessions=rows.missing,
            bars=rows.bars,
            data_version_id=market.publication.version_id,
            latest_week=_latest_week_evidence(
                request, calendar, rows.bars, suspensions, rows.missing_adjustments
            ),
            missing_adjustment_sessions=rows.missing_adjustments,
            adjustment_anchor_date=rows.anchor,
            provisional_adjustment=rows.provisional_adjustment,
        )

    def _collapse_revisions(
        self, candidates: list[ProviderSnapshot], cutoff: datetime
    ) -> tuple[ProviderSnapshot, ...]:
        """
        Keep each exact-request key's newest observed revision.

        Tied observation with a distinct snapshot has no PIT revision order;
        catalog iteration must not pick the winning payload. Snapshot
        identity covers source, dataset, bounds, schema version, and
        checksum, so a distinct tied ID always hides a content or schema
        difference even when the payload checksum alone matches.
        """
        revisions: dict[tuple[str, str, str, str], ProviderSnapshot] = {}
        for item in candidates:
            key = (
                item.source,
                item.request_start,
                item.request_end,
                item.request_parameters_hash,
            )
            prior = revisions.get(key)
            if prior is None:
                revisions[key] = item
                continue
            item_observed = snapshot_observed_by(item, cutoff)
            prior_observed = snapshot_observed_by(prior, cutoff)
            if (
                item_observed == prior_observed
                and item.snapshot_id != prior.snapshot_id
            ):
                raise AppQueryError("tied exact-request chart revisions conflict")
            if item_observed > prior_observed:
                revisions[key] = item
        return tuple(revisions.values())

    def _select_snapshots(
        self,
        dataset_id: str,
        start_date: date,
        end_date: date,
        cutoff: datetime,
        *,
        instrument_id: int,
        consumable_days: frozenset[str],
        allow_absent: bool = False,
    ) -> tuple[ProviderSnapshot, ...]:
        tickers_for = cache(
            partial(
                self._metadata.get_source_tickers,
                instrument_id,
                asofs=_date_keys(start_date, end_date),
                cutoff=cutoff.isoformat(),
            )
        )

        def ticker_at(source_name: str, day: date) -> str:
            return _require_chart_ticker(
                tickers_for(source=source_name).get(day.isoformat())
            )

        # Only sessions the chart can consume — open inside the request
        # window and already closed by the cutoff — may require evidence;
        # shards scoped to closed days or to today's unclosed session must
        # not join source/schema authority decisions.
        consumable_window_iso = frozenset(
            day
            for day in consumable_days
            if start_date.isoformat() <= day <= end_date.isoformat()
        )
        # Sorted compact sessions let each candidate's bounds intersect the
        # consumable set in O(log n) instead of rescanning every session.
        sorted_window_days = sorted(
            day.replace("-", "") for day in consumable_window_iso
        )
        candidates = [
            item
            for item in self._snapshots.list_snapshots(dataset_id=dataset_id)
            if item.created_at <= cutoff
            and _snapshot_range(item.request_start) <= end_date.strftime("%Y%m%d")
            and _snapshot_range(item.request_end) >= start_date.strftime("%Y%m%d")
            and _window_hits(
                sorted_window_days,
                _snapshot_range(item.request_start),
                _snapshot_range(item.request_end),
            )
            and _snapshot_matches_instrument(item, sorted_window_days, ticker_at)
        ]
        if not candidates:
            if dataset_id == "stock_status" or allow_absent:
                return ()
            raise AppQueryError(
                f"retained chart {dataset_id} snapshots are unavailable at cutoff"
            )
        selected = self._collapse_revisions(candidates, cutoff)
        if len({item.source for item in selected}) > 1:
            raise AppQueryError("retained chart shards have incompatible sources")
        versions = {item.schema_version for item in selected}
        # The ETF adjustment version changed the completion proof, not the
        # factor payload. The reader still checks each exact version separately.
        same_fund_adj_payload = dataset_id == "fund_adj" and versions == {
            "market.fund_adj.v1",
            "market.fund_adj.v2",
        }
        if len(versions) > 1 and not same_fund_adj_payload:
            raise AppQueryError("retained chart shards have incompatible schemas")
        for item in selected:
            if not (item.payload_retained and item.payload_uri) and not (
                item.row_count == 0
                and dict(item.response_metadata).get("snapshot_layer")
                == "verified_empty_provider_observation"
            ):
                raise AppQueryError(
                    "authoritative chart revision has no retained payload"
                )
        return selected

    def _instrument_code(
        self,
        request: MarketChartRequest,
        source: str,
        cutoff: datetime,
        calendar: RetainedCalendarWindow,
        consumable_days: frozenset[str],
        *,
        window: tuple[date, date],
    ) -> Callable[[date], str | None]:
        identities = self._metadata.get_source_tickers(
            request.instrument_id,
            source=source,
            asofs=list(calendar.days),
            cutoff=cutoff.isoformat(),
        )

        @cache
        def ticker(day: date) -> str | None:
            day_key = day.isoformat()
            value = (
                identities[day_key]
                if day_key in identities
                else self._metadata.get_source_ticker(
                    request.instrument_id,
                    source=source,
                    asof=day_key,
                    cutoff=cutoff.isoformat(),
                )
            )
            # Fail closed exactly over the authority window the caller reads:
            # a silent None outside the raw request dates would let row
            # filtering drop evidence the chart still consumes.
            if window[0] <= day <= window[1]:
                return _require_chart_ticker(value)
            return value

        # Eager validation covers only consumable sessions; an unclosed
        # session has no readable bar, so a not-yet-visible same-day rename
        # must not fail the valid closed-session history.
        for day in consumable_days:
            ticker(date.fromisoformat(day))
        return ticker

    def _load_suspensions(
        self,
        request: MarketChartRequest,
        cutoff: datetime,
        calendar: RetainedCalendarWindow,
    ) -> tuple[dict[str, SuspensionEvidence], tuple[ProviderSnapshot, ...]]:
        suspensions: dict[str, SuspensionEvidence] = {}
        status_snapshots: tuple[ProviderSnapshot, ...] = ()
        if request.asset_class == "stock" and self._market.allows_suspension_evidence(
            allow_experimental_data=request.allow_experimental_data
        ):
            # Suspension evidence bounds the aggregated periods' expected
            # sessions, which span the natural period and lifecycle bounds
            # rather than the raw request dates; select status authority over
            # that same window so day-scoped suspension shards beyond the
            # requested dates still join, and validate ticker identity over
            # that window so a cutoff-visible mapping gap on a post-request
            # suspension day fails closed instead of silently dropping rows.
            period_start, period_end = _status_window(request)
            consumable_days = _consumable_sessions(
                calendar, period_start, period_end, cutoff
            )
            status_snapshots = self._select_snapshots(
                "stock_status",
                period_start,
                period_end,
                cutoff,
                instrument_id=request.instrument_id,
                consumable_days=consumable_days,
            )
            if not status_snapshots:
                return {}, status_snapshots
            instrument_code = self._instrument_code(
                request,
                status_snapshots[0].source,
                cutoff,
                calendar,
                consumable_days,
                window=(
                    max(period_start, request.listed_on or period_start),
                    period_end,
                ),
            )
            status_context = PITQueryContext(
                as_of=cutoff,
                knowledge_cutoff=cutoff,
                publication_cutoff=cutoff,
                source_snapshots=(
                    DatasetSnapshot(
                        dataset_id="stock_status",
                        dataset_version=status_snapshots[0].schema_version,
                        source_snapshot_ids=tuple(
                            item.snapshot_id for item in status_snapshots
                        ),
                        created_at=max(item.created_at for item in status_snapshots),
                    ),
                ),
            )
            if any(item.payload_retained for item in status_snapshots):
                suspensions = self._bars.load_suspensions(
                    status_context,
                    instrument_id=InstrumentId(request.instrument_id),
                    instrument_code=instrument_code,
                    window=(period_start, period_end),
                )
        return suspensions, status_snapshots

    def _load_factors(
        self,
        request: MarketChartRequest,
        cutoff: datetime,
        calendar: RetainedCalendarWindow,
        suspensions: dict[str, SuspensionEvidence],
        priced_days: frozenset[str],
    ) -> tuple[dict[str, AdjustmentFactor], tuple[ProviderSnapshot, ...]]:
        factor_snapshots: tuple[ProviderSnapshot, ...] = ()
        factors: dict[str, AdjustmentFactor] = {}
        factor_name = factor_dataset(request.asset_class)
        if request.adjustment != "none":
            self._market.assert_adjustment_allowed(
                allow_experimental_data=request.allow_experimental_data,
                datasets=(factor_name,),
            )
            # Factors are consumed only for dates with price bars, so a
            # shard scoped solely to a suspended or authoritatively missing
            # session — from another source or schema — cannot join factor
            # authority, mirroring price authority. QFQ additionally needs
            # the anchor session's factor, so its authority spans the
            # nonsuspended consumable sessions.
            if request.adjustment == "hfq":
                consumable_days = priced_days
            else:
                consumable_days = (
                    _consumable_sessions(
                        calendar, request.start_date, request.end_date, cutoff
                    )
                    - suspensions.keys()
                )
            factor_snapshots = self._select_snapshots(
                factor_name,
                request.start_date,
                request.end_date,
                cutoff,
                instrument_id=request.instrument_id,
                consumable_days=consumable_days,
                allow_absent=request.period == "weekly",
            )
            if not factor_snapshots:
                return {}, ()
            instrument_code = self._instrument_code(
                request,
                factor_snapshots[0].source,
                cutoff,
                calendar,
                consumable_days,
                window=(request.start_date, request.end_date),
            )
            factors = (
                self._bars.load_adjustment_factors(
                    factor_snapshots,
                    cutoff=cutoff,
                    instrument_id=InstrumentId(request.instrument_id),
                    instrument_code=instrument_code,
                    window=(request.start_date, request.end_date),
                    dataset_id=factor_name,
                )
                if any(item.payload_retained for item in factor_snapshots)
                else {}
            )
        return factors, factor_snapshots

    def _reject_suspended_price_conflicts(
        self,
        request: MarketChartRequest,
        cutoff: datetime,
        calendar: RetainedCalendarWindow,
        consumable_days: frozenset[str],
        suspensions: dict[str, SuspensionEvidence],
        window: tuple[date, date],
    ) -> None:
        """
        Fail closed when retained price rows contradict full-day suspensions.

        Runs over the same natural-period window as the suspension authority,
        so a price row on a post-request suspended session — which the
        truncated candle's completeness decision still consumes — reaches the
        suspension-conflict guard. Absence-only polls carry no rows and stay
        outside price authority, so they cannot turn this into a mixed-source
        rejection. No eager ticker mapping is demanded; identity resolves
        lazily per row and per provider source.
        """
        suspended = consumable_days & suspensions.keys()
        if not suspended:
            return
        validation_request = replace(request, start_date=window[0], end_date=window[1])
        dataset = f"{request.asset_class}_daily"
        sorted_suspended = sorted(day.replace("-", "") for day in suspended)
        # Mirror selection's instrument-scope filter with a non-raising
        # resolver: ticker-scoped backfill shards for unrelated instruments
        # cover the dates but prove nothing about this one, and loading
        # their payloads would fail the request on foreign schemas.
        tickers_for = cache(
            partial(
                self._metadata.get_source_tickers,
                request.instrument_id,
                asofs=_date_keys(window[0], window[1]),
                cutoff=cutoff.isoformat(),
            )
        )

        def ticker_at(source_name: str, day: date) -> str | None:
            return tickers_for(source=source_name).get(day.isoformat())

        candidates = [
            item
            for item in self._snapshots.list_snapshots(dataset_id=dataset)
            if item.created_at <= cutoff
            and (
                item.payload_retained
                or (
                    item.row_count == 0
                    and dict(item.response_metadata).get("snapshot_layer")
                    == "verified_empty_provider_observation"
                )
            )
            and _window_hits(
                sorted_suspended,
                _snapshot_range(item.request_start),
                _snapshot_range(item.request_end),
            )
            and _snapshot_matches_instrument(item, sorted_suspended, ticker_at)
        ]
        if not candidates:
            return
        selected = self._collapse_revisions(candidates, cutoff)
        by_source: dict[str, list[ProviderSnapshot]] = {}
        for item in selected:
            by_source.setdefault(item.source, []).append(item)
        for source, group in by_source.items():
            if not any(item.payload_retained for item in group):
                continue
            # Identity resolves per provider: one source's mapping must not
            # silently filter another source's contradictory rows.
            instrument_code = self._instrument_code(
                validation_request,
                source,
                cutoff,
                calendar,
                frozenset(),
                window=window,
            )
            context = PITQueryContext(
                as_of=cutoff,
                knowledge_cutoff=cutoff,
                publication_cutoff=cutoff,
                source_snapshots=(
                    DatasetSnapshot(
                        dataset_id=dataset,
                        dataset_version=group[0].schema_version,
                        source_snapshot_ids=tuple(item.snapshot_id for item in group),
                        created_at=max(item.created_at for item in group),
                    ),
                ),
            )
            raw = self._bars.load(
                context,
                instrument_id=InstrumentId(request.instrument_id),
                instrument_code=instrument_code,
                window=window,
            )
            _visible_bars(
                raw,
                calendar,
                validation_request,
                suspensions,
                _observed_at_reader(self._snapshots, cutoff),
            )

    def _load_visible_factors(
        self,
        request: MarketChartRequest,
        cutoff: datetime,
        calendar: RetainedCalendarWindow,
        suspensions: dict[str, SuspensionEvidence],
        latest: ProviderSnapshot,
        raw: tuple[TechnicalBar, ...],
    ) -> tuple[
        dict[str, AdjustmentFactor], tuple[ProviderSnapshot, ...], MarketChartRequest
    ]:
        """
        Load adjustment factors only when price bars are visible.

        Authoritative price absence leaves nothing to adjust, so the empty
        result never demands factor evidence or a QFQ anchor factor — the
        same behavior as adjustment="none" and the all-suspended branch.
        """
        if raw:
            priced_days = frozenset(
                bar.occurred_at.astimezone(_SHANGHAI).date().isoformat() for bar in raw
            )
            factors, shards = self._load_factors(
                request, cutoff, calendar, suspensions, priced_days
            )
            _require_price_source_factor_basis(request.adjustment, latest, shards)
            return factors, shards, request
        return {}, (), replace(request, adjustment="none")

    def _load_calendar(
        self, request: MarketChartRequest, cutoff: datetime
    ) -> tuple[RetainedCalendarWindow, tuple[str, ...]]:
        first_period_start = max(
            _period_bounds(request.start_date, request.period)[0],
            request.listed_on or _period_bounds(request.start_date, request.period)[0],
        )
        last_period_end = min(
            _period_bounds(request.end_date, request.period)[1],
            request.delisted_on - timedelta(days=1)
            if request.delisted_on
            else _period_bounds(request.end_date, request.period)[1],
        )
        try:
            calendar = retained_calendar_window(
                snapshots=self._snapshots,
                payloads=self._payloads,
                cutoff=cutoff,
                first_day=first_period_start.isoformat(),
                last_day=last_period_end.isoformat(),
                allow_closed_window=True,
                exchange=request.exchange,
            )
        except RetainedCalendarAbsent as error:
            raise AppQueryError(
                "retained chart calendar is unavailable at cutoff"
            ) from error
        if not calendar_has_complete_authority(
            calendar,
            first_period_start.isoformat(),
            min(request.end_date, last_period_end).isoformat(),
        ):
            raise AppQueryError("retained chart calendar has incomplete authority")
        if not calendar_has_single_source(
            calendar, first_period_start.isoformat(), last_period_end.isoformat()
        ):
            raise AppQueryError("retained chart calendar has incompatible sources")
        used_versions: set[str] = set()
        for day, snapshot_id in calendar.authority.items():
            if not (
                first_period_start.isoformat() <= day <= last_period_end.isoformat()
            ):
                continue
            snapshot = self._snapshots.get_snapshot(snapshot_id)
            if snapshot is not None:
                used_versions.add(snapshot.schema_version)
        if len(used_versions) > 1:
            # Same-source shards under different calendar contracts cannot
            # define one window's expected sessions and completeness.
            raise AppQueryError("retained chart calendar mixes schema versions")
        used_calendar_ids = tuple(
            sorted(
                {
                    calendar.authority[day]
                    for day in calendar.authority
                    if first_period_start.isoformat()
                    <= day
                    <= last_period_end.isoformat()
                }
                | {
                    calendar.gap_sources[day]
                    for day in calendar.revision_gaps
                    if first_period_start.isoformat()
                    <= day
                    <= last_period_end.isoformat()
                    and day in calendar.gap_sources
                }
            )
        )
        return calendar, used_calendar_ids

    def get_chart(self, request: MarketChartRequest) -> MarketChartView:
        """Return only bars visible at the chart cutoff."""
        request, as_of = _bounded_chart_request(request)
        cutoff = as_of
        instrument_id = request.instrument_id
        asset_class = request.asset_class
        start_date = request.start_date
        end_date = request.end_date
        period = request.period
        adjustment = request.adjustment
        allow_experimental_data = request.allow_experimental_data
        if start_date > end_date:
            return _empty_chart(request, cutoff)
        if self._canonical is not None:
            try:
                return self._published_market_chart(self._canonical, request, cutoff)
            except KeyError as exc:
                raise AppQueryError(
                    "canonical chart has unbound source evidence"
                ) from exc
            except ValueError as exc:
                raise AppQueryError(str(exc)) from exc
        calendar, used_calendar_ids = self._load_calendar(request, cutoff)
        if not any(
            max(start_date, request.listed_on or start_date).isoformat()
            <= day
            <= min(
                end_date,
                request.delisted_on - timedelta(days=1)
                if request.delisted_on
                else end_date,
            ).isoformat()
            for day in calendar.days
        ):
            return replace(
                _empty_chart(request, cutoff),
                calendar_snapshot_ids=used_calendar_ids,
                latest_week=_latest_week_evidence(request, calendar),
            )
        # No in-range session has closed yet, so no daily bar is knowable:
        # return the calendar-bound empty result before the maturity gate or
        # any retained-price requirement can reject a still-valid request.
        consumable_days = _consumable_sessions(calendar, start_date, end_date, as_of)
        if not consumable_days:
            return replace(
                _empty_chart(request, cutoff),
                calendar_snapshot_ids=used_calendar_ids,
                latest_week=_latest_week_evidence(request, calendar),
            )
        self._market.assert_bars_allowed(
            asset_class=asset_class,
            instrument_id=instrument_id,
            allow_experimental_data=allow_experimental_data,
        )
        # Authoritative suspensions load before price selection: a full-day
        # suspension has no readable bar, so its dates leave price authority
        # coverage and an irrelevant price poll scoped to that day cannot
        # turn a complete candle into a mixed-source rejection.
        status_window = _status_window(request)
        suspensions, status_shards = self._load_suspensions(request, cutoff, calendar)
        price_consumable_days = consumable_days - suspensions.keys()
        # A retained nonempty price artifact over suspended sessions still
        # contradicts the status authority in any window — mixed or fully
        # suspended — because a shard scoped only to the suspended day never
        # joins price selection; its rows route through the
        # suspension-conflict guard here, over the same natural-period
        # window the suspension authority itself consumes.
        self._reject_suspended_price_conflicts(
            request,
            cutoff,
            calendar,
            _consumable_sessions(calendar, *status_window, cutoff),
            suspensions,
            status_window,
        )
        if not price_consumable_days:
            # Every consumable session is a full-day suspension: no price bar
            # is knowable or required, and the suspension evidence carries
            # the lineage.
            return replace(
                _empty_chart(request, cutoff),
                calendar_snapshot_ids=used_calendar_ids,
                source_snapshot_ids=tuple(item.snapshot_id for item in status_shards),
                sources=tuple(sorted({item.source for item in status_shards})),
                latest_week=_latest_week_evidence(
                    request, calendar, suspensions=suspensions
                ),
            )
        selected = self._select_snapshots(
            f"{asset_class}_daily",
            start_date,
            end_date,
            cutoff,
            instrument_id=instrument_id,
            consumable_days=price_consumable_days,
        )
        latest = max(selected, key=lambda item: item.created_at)
        queried_snapshot_ids = {item.snapshot_id for item in selected}

        instrument_code = self._instrument_code(
            request,
            latest.source,
            cutoff,
            calendar,
            price_consumable_days,
            window=(start_date, end_date),
        )

        context = PITQueryContext(
            as_of=as_of,
            knowledge_cutoff=cutoff,
            publication_cutoff=cutoff,
            source_snapshots=(
                DatasetSnapshot(
                    dataset_id=f"{asset_class}_daily",
                    dataset_version=latest.schema_version,
                    source_snapshot_ids=tuple(item.snapshot_id for item in selected),
                    created_at=max(item.created_at for item in selected),
                ),
            ),
        )
        raw = (
            self._bars.load(
                context,
                instrument_id=InstrumentId(instrument_id),
                instrument_code=instrument_code,
                window=(start_date, end_date),
            )
            if any(item.payload_retained for item in selected)
            else ()
        )
        factors, factor_shards, factor_request = self._load_visible_factors(
            request, cutoff, calendar, suspensions, latest, raw
        )
        queried_snapshot_ids.update(item.snapshot_id for item in factor_shards)
        queried_snapshot_ids.update(item.snapshot_id for item in status_shards)
        rows = _chart_rows(
            raw,
            _SnapshotIndex(
                observed_at=_observed_at_reader(self._snapshots, as_of),
                # Only the selected price shards can evidence a missing
                # price session; factor/status shards neither prove price
                # absence nor necessarily contributed to the candle.
                absence_sources=selected,
            ),
            calendar,
            factor_request,
            factors,
            suspensions,
            instrument_code,
        )
        return MarketChartView(
            instrument_id=instrument_id,
            period=period,
            adjustment=adjustment,
            as_of=as_of,
            knowledge_cutoff=cutoff,
            publication_cutoff=cutoff,
            timezone="Asia/Shanghai",
            calendar_snapshot_ids=used_calendar_ids,
            source_snapshot_ids=tuple(sorted(queried_snapshot_ids)),
            sources=tuple(
                sorted(
                    {
                        item.source
                        for item in (*selected, *factor_shards, *status_shards)
                    }
                )
            ),
            latest_price_date=rows.latest_price_date,
            stale_reason=_stale_chart_reason(rows.missing, rows.latest_price_date),
            missing_sessions=rows.missing,
            bars=rows.bars,
            latest_week=_latest_week_evidence(
                request, calendar, rows.bars, suspensions, rows.missing_adjustments
            ),
            missing_adjustment_sessions=rows.missing_adjustments,
            adjustment_anchor_date=rows.anchor,
            provisional_adjustment=rows.provisional_adjustment,
        )
