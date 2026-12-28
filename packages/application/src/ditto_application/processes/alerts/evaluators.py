"""PIT-safe evaluators for Q11 Wave 2, pre-open, and 3-day corporate event alerts."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

import polars as pl
from ditto_data.lake.corporate_events import (
    active_unlock_versions,
    aggregate_share_float_by_unlock_date,
)
from ditto_data.lake.dividends import resolve_implemented_dividends
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_portfolio.account_ledger import AccountEventJournalPort, AccountKind
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_strategy.specs.store import EodSignalStorePort

from ditto_application.contracts.markets_calendar import format_unlock_ratio
from ditto_application.processes.alerts.service import (
    IntradayStopBreachCandidate,
    PreopenAuctionAnomaly,
    UpcomingCorporateEvent,
    WatchlistBreakoutCandidate,
    Wave2SignalSummary,
)

type _CorporateEventType = Literal["share_unlock", "dividend_ex_date", "earnings_event"]


@dataclass(frozen=True, slots=True)
class SchedulerAlertEvaluators:
    """Bundled read-only Q11 alert evaluators wired into ``EmbeddedWaveScheduler``."""

    wave2_summary: Callable[[date], Wave2SignalSummary | None] | None = None
    preopen_auction: Callable[[date], Sequence[PreopenAuctionAnomaly]] | None = None
    corporate_events_3d: Callable[[date], Sequence[UpcomingCorporateEvent]] | None = (
        None
    )
    intraday_stop_breaches: (
        Callable[[date], Sequence[IntradayStopBreachCandidate]] | None
    ) = None
    watchlist_breakouts: (
        Callable[[date], Sequence[WatchlistBreakoutCandidate]] | None
    ) = None


def summarize_wave2_signals(
    *,
    signal_store: EodSignalStorePort,
    signal_date: date,
) -> Wave2SignalSummary | None:
    """Aggregate Wave 2 buy/sell/screened counts across active strategy packages."""
    packages = signal_store.list_by_date(signal_date)
    if not packages:
        return None
    buy_count = 0
    sell_count = 0
    screened_count = 0
    for pkg in packages:
        for item in pkg.items:
            if item.direction == "buy":
                buy_count += 1
            elif item.direction == "sell":
                sell_count += 1
            if (
                item.is_one_word_limit
                or item.is_suspended
                or item.has_recent_unlock_30d
            ):
                screened_count += 1
    return Wave2SignalSummary(
        signal_date=signal_date,
        buy_count=buy_count,
        sell_count=sell_count,
        screened_count=screened_count,
        strategy_count=len(packages),
    )


def evaluate_lake_preopen_signal_anomalies(
    *,
    signal_store: EodSignalStorePort,
    reference_store: ReferenceReaderPort,
    trade_date: date,
) -> tuple[PreopenAuctionAnomaly, ...]:
    """
    Baseline lake-backed pre-open anomaly check for signals targeting ``trade_date``.

    Designed to be replaced/augmented by N2B live auction microstructure evaluator
    with live ``Gap_ATR`` readings when available.
    """
    try:
        prev_day = reference_store.prev_trading_day(trade_date)
    except LookupError:
        prev_day = trade_date - timedelta(days=1)

    packages = signal_store.list_by_date(prev_day)
    anomalies: list[PreopenAuctionAnomaly] = []
    for pkg in packages:
        if pkg.intended_trade_date != trade_date:
            continue
        for item in pkg.items:
            if item.is_one_word_limit or item.is_suspended:
                anomalies.append(
                    PreopenAuctionAnomaly(
                        ticker=item.ticker,
                        name=item.name,
                        is_one_word_limit=item.is_one_word_limit,
                        is_suspended=item.is_suspended,
                    )
                )
    return tuple(anomalies)


def _active_manual_holding_ids(
    account_journal: AccountEventJournalPort,
    as_of_date: date,
) -> tuple[int, ...]:
    rebuilder = AccountLedgerRebuilder()
    as_of_iso = as_of_date.isoformat()
    holding_ids: set[int] = set()
    for account in account_journal.list_accounts():
        if account.kind is not AccountKind.MANUAL:
            continue
        events = account_journal.list_events(account.account_id)
        if not events:
            continue
        snapshot = rebuilder.rebuild(
            account=account,
            events=events,
            as_of=as_of_iso,
        )
        for pos in snapshot.positions:
            if pos.quantity > 0:
                holding_ids.add(int(pos.instrument_id))
    return tuple(sorted(holding_ids))


def _resolve_3_trading_day_window_end(
    reference_store: ReferenceReaderPort,
    trade_date: date,
) -> date:
    try:
        return reference_store.offset_trading_days(trade_date, 3)
    except LookupError:
        return trade_date + timedelta(days=5)


def _parse_date_value(raw: object) -> date | None:
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return date.fromisoformat(raw.strip()[:10])
        except ValueError:
            return None
    return None


def _query_pit_events_frame(
    lake_query: LakeQueryService,
    dataset_key: str,
    *,
    clock: QueryClock,
    instrument_ids: tuple[int, ...],
) -> pl.DataFrame:
    try:
        return lake_query.query(
            dataset_key,
            clock=clock,
            instrument_ids=instrument_ids,
        )
    except (FileNotFoundError, LookupError, OSError):
        return pl.DataFrame()


def _build_corporate_event(
    *,
    iid: int,
    event_type: _CorporateEventType,
    event_date: date,
    detail: str,
    meta_by_id: dict[int, InstrumentMasterRow],
) -> UpcomingCorporateEvent:
    meta = meta_by_id.get(iid)
    ts_code = meta.vendor_code if meta is not None else str(iid)
    name = meta.name if meta is not None else ts_code
    return UpcomingCorporateEvent(
        ticker=ts_code,
        name=name,
        event_type=event_type,
        event_date=event_date,
        detail=detail,
    )


def _extract_share_float_rows(
    frame: pl.DataFrame,
) -> list[tuple[int, _CorporateEventType, date, str]]:
    if frame.is_empty() or "unlock_date" not in frame.columns:
        return []
    aggregated = aggregate_share_float_by_unlock_date(frame)
    out: list[tuple[int, _CorporateEventType, date, str]] = []
    for row in aggregated.to_dicts():
        ev_date = _parse_date_value(row.get("unlock_date"))
        if ev_date is None:
            continue
        ratio = row.get("unlock_share_ratio")
        detail = (
            f"解禁占比 {format_unlock_ratio(float(ratio))}" if ratio is not None else ""
        )
        out.append((int(row["instrument_id"]), "share_unlock", ev_date, detail))
    return out


def _extract_dividend_rows(
    frame: pl.DataFrame,
    *,
    clock: QueryClock | None = None,
    reference_store: ReferenceReaderPort | None = None,
    instrument_ids: Sequence[int] | None = None,
) -> list[tuple[int, _CorporateEventType, date, str]]:
    if frame.is_empty() and reference_store is None:
        return []
    resolved = resolve_implemented_dividends(
        frame,
        clock=clock,
        reference_store=reference_store,
        instrument_ids=instrument_ids,
    ).frame
    if resolved.is_empty():
        return []
    out: list[tuple[int, _CorporateEventType, date, str]] = []
    for row in resolved.to_dicts():
        ev_date = _parse_date_value(row.get("ex_date"))
        if ev_date is None:
            continue
        cash_div = row.get("cash_div_per_share_pretax")
        detail = f"每股派息 {float(cash_div):.2f}" if cash_div is not None else ""
        out.append((int(row["instrument_id"]), "dividend_ex_date", ev_date, detail))
    return out


def _extract_earnings_rows(
    frame: pl.DataFrame,
) -> list[tuple[int, _CorporateEventType, date, str]]:
    if frame.is_empty():
        return []
    date_col = (
        "event_date"
        if "event_date" in frame.columns
        else ("period_end_date" if "period_end_date" in frame.columns else None)
    )
    if date_col is None:
        return []
    out: list[tuple[int, _CorporateEventType, date, str]] = []
    for row in frame.to_dicts():
        ev_date = _parse_date_value(row.get(date_col))
        if ev_date is None:
            continue
        out.append(
            (
                int(row["instrument_id"]),
                "earnings_event",
                ev_date,
                str(row.get("event_type") or ""),
            )
        )
    return out


def evaluate_upcoming_corporate_events_3d(
    *,
    reference_store: ReferenceReaderPort,
    lake_query: LakeQueryService,
    account_journal: AccountEventJournalPort,
    trade_date: date,
) -> tuple[UpcomingCorporateEvent, ...]:
    """Scan PIT-visible holding unlock/dividend/earnings events in +3 trading days."""
    holding_ids = _active_manual_holding_ids(account_journal, trade_date)
    if not holding_ids:
        return ()

    window_end = _resolve_3_trading_day_window_end(reference_store, trade_date)
    clock = QueryClock.pre_open(trade_date)
    meta_by_id = {row.instrument_id: row for row in reference_store.list_instruments()}

    raw_rows: list[tuple[int, _CorporateEventType, date, str]] = []
    unlocks = _query_pit_events_frame(
        lake_query,
        "corp_share_unlock_events",
        clock=clock,
        instrument_ids=holding_ids,
    )
    raw_rows.extend(
        _extract_share_float_rows(
            active_unlock_versions(unlocks, as_of=clock.as_of_date)
        )
    )
    raw_rows.extend(
        _extract_dividend_rows(
            _query_pit_events_frame(
                lake_query,
                "corp_dividend_events",
                clock=clock,
                instrument_ids=holding_ids,
            ),
            clock=clock,
            reference_store=reference_store,
            instrument_ids=holding_ids,
        )
    )
    raw_rows.extend(
        _extract_earnings_rows(
            _query_pit_events_frame(
                lake_query,
                "fin_earnings_events",
                clock=clock,
                instrument_ids=holding_ids,
            )
        )
    )

    collected: list[UpcomingCorporateEvent] = []
    seen_keys: set[tuple[str, str, date]] = set()
    for iid, event_type, event_date, detail in raw_rows:
        if not (trade_date <= event_date <= window_end):
            continue
        event = _build_corporate_event(
            iid=iid,
            event_type=event_type,
            event_date=event_date,
            detail=detail,
            meta_by_id=meta_by_id,
        )
        dedup_key = (event.ticker, event.event_type, event.event_date)
        if dedup_key not in seen_keys:
            seen_keys.add(dedup_key)
            collected.append(event)

    collected.sort(key=lambda item: (item.event_date, item.ticker, item.event_type))
    return tuple(collected)


__all__ = [
    "SchedulerAlertEvaluators",
    "evaluate_lake_preopen_signal_anomalies",
    "evaluate_upcoming_corporate_events_3d",
    "summarize_wave2_signals",
]
