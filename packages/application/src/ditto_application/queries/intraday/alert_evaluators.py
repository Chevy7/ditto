"""Isolated live pre-open auction, 1R stop-loss, and watchlist alert evaluators."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Literal

from ditto_analysis.intraday import (
    AuctionPointInput,
    AuctionSnapshotInput,
    DepthLevel,
    OrderBookSnapshotInput,
    PreOpenEvaluationInput,
    evaluate_pre_open_and_liquidity,
)
from ditto_data.errors import SourceFetchError
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    LiveAuctionData,
    LiveBatchQuote,
    LiveFullQuote,
    LiveQuoteFallbackSourcePort,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import logger
from ditto_portfolio.account_ledger import (
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
    AccountKind,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    resolve_effective_events,
)
from ditto_strategy.specs.store import EodSignalStorePort

from ditto_application.exceptions import IntradayQuotesUnavailableError
from ditto_application.queries.intraday.market_queries import (
    fetch_live_batch_quotes,
    fetch_live_full_quotes,
)
from ditto_application.queries.intraday.session import read_daily_reference_metrics

__all__ = [
    "LivePreopenAnomalyFinding",
    "LiveStopBreachFinding",
    "LiveWatchlistBreakoutFinding",
    "WatchlistEntryTarget",
    "evaluate_live_intraday_stop_breaches",
    "evaluate_live_preopen_anomalies",
    "evaluate_live_watchlist_breakouts",
]

_QTY_EPS: Final[float] = 1e-9

_PREOPEN_GAP_ATR_ALERT_THRESHOLD: Final = 1.5


@dataclass(frozen=True, slots=True)
class LivePreopenAnomalyFinding:
    """Protocol-neutral pre-open anomaly mapped into SchedulerAlertEvaluators."""

    ticker: str
    name: str
    is_one_word_limit: bool = False
    is_suspended: bool = False
    gap_atr: float | None = None
    reason: str = ""
    # Set when the quotes came from the HTTP fallback instead of eltdx.
    degraded_source: str | None = None
    degraded_reason: str | None = None


@dataclass(frozen=True, slots=True)
class LiveStopBreachFinding:
    """Protocol-neutral intraday 1R stop-loss breach finding."""

    ticker: str
    name: str
    last_price: float
    stop_price: float
    account_id: str | None = None
    # Set when the quotes came from the HTTP fallback instead of eltdx.
    degraded_source: str | None = None
    degraded_reason: str | None = None


@dataclass(frozen=True, slots=True)
class WatchlistEntryTarget:
    """One watchlist/plan trigger price monitored during trading hours."""

    instrument_id: int
    ticker: str
    name: str
    entry_price: float
    direction: Literal["above", "below"] = "above"


@dataclass(frozen=True, slots=True)
class LiveWatchlistBreakoutFinding:
    """Protocol-neutral intraday watchlist breakout trigger finding."""

    ticker: str
    name: str
    last_price: float
    entry_price: float
    direction: Literal["above", "below"] = "above"
    degraded_source: str | None = None
    degraded_reason: str | None = None


def _quotes_with_fallback(
    live_store: EphemeralLiveStore,
    fallback_quote_source: LiveQuoteFallbackSourcePort | None,
    symbols: Sequence[str],
) -> tuple[Mapping[str, LiveBatchQuote], tuple[str, str] | None]:
    """
    Live batch quotes for ``symbols`` with ``(source, reason)`` when degraded.

    Raises when neither source can quote: returning no findings would read as
    "nothing breached" while the evaluators were in fact blind. A fallback that
    returns nothing for every symbol counts as blind too.
    """
    quotes, freshness, degraded_reason = fetch_live_batch_quotes(
        live_store, fallback_quote_source, symbols
    )
    if quotes is None or (degraded_reason is not None and not quotes):
        raise IntradayQuotesUnavailableError(
            f"live quotes unavailable for intraday alerts: "
            f"{degraded_reason or 'fallback returned no quotes'}"
        )
    if degraded_reason is None:
        return quotes, None
    # Symbols the fallback could not quote stay unassessed: name them in the note
    # and in the log, the only trace when nothing else triggers.
    missing = [symbol for symbol in symbols if symbol not in quotes]
    if missing:
        degraded_reason = f"{degraded_reason}; no quote for {', '.join(missing)}"
        logger.warning(
            "Intraday alerts ran without a quote for missing symbols",
            event="intraday_alerts_missing_quotes",
            missing_count=len(missing),
            missing_symbols=", ".join(missing),
        )
    return quotes, (freshness, degraded_reason)


def _full_quotes_with_fallback(
    live_store: EphemeralLiveStore,
    fallback_quote_source: LiveQuoteFallbackSourcePort | None,
    symbols: Sequence[str],
) -> tuple[dict[str, LiveFullQuote], str | None, str | None]:
    """
    Fallback-served full quotes as ``(quotes, degraded source, reason)``.

    Fallback quotes carry no depth, so the assessment says so in its reasons.
    Raises when neither source can quote, like ``_quotes_with_fallback``.
    """
    quotes, freshness, degraded_reason = fetch_live_full_quotes(
        live_store, fallback_quote_source, symbols
    )
    if quotes is None or (degraded_reason is not None and not quotes):
        raise IntradayQuotesUnavailableError(
            f"live quotes unavailable for the pre-open check: {degraded_reason}"
        )
    return quotes or {}, (freshness if degraded_reason else None), degraded_reason


def _primary_codes(
    live_store: EphemeralLiveStore | None,
) -> tuple[frozenset[str], frozenset[str]]:
    """``(suspended, ST)`` codes from eltdx; a down source reads as none known."""
    if live_store is None:
        return frozenset(), frozenset()
    try:
        suspended: frozenset[str] = live_store.get_suspended_codes()
    except SourceFetchError:
        suspended = frozenset()
    try:
        st: frozenset[str] = live_store.get_st_codes()
    except SourceFetchError:
        st = frozenset()
    return suspended, st


def _primary_auction(
    live_store: EphemeralLiveStore | None,
    symbol: str,
    *,
    trade_date: date,
    asset_class: str,
    ref_price: float | None,
) -> LiveAuctionData | None:
    """Auction data from eltdx; ``None`` when the fallback serves the prices."""
    if live_store is None:
        return None
    try:
        return live_store.get_auction_data(
            symbol, trade_date=trade_date, asset_class=asset_class, ref_price=ref_price
        )
    except (SourceFetchError, ValueError):
        return None


def _effective_type(event: AccountEvent) -> AccountEventType:
    if (
        event.event_type is AccountEventType.CORRECTION
        and event.replacement_event_type is not None
    ):
        return event.replacement_event_type
    return event.event_type


def _to_auction_input(data: LiveAuctionData | None) -> AuctionSnapshotInput | None:
    if data is None:
        return None
    return AuctionSnapshotInput(
        pre_close=data.pre_close,
        open_price=data.open_price,
        open_volume_shares=data.open_volume_shares,
        open_amount_cny=data.open_amount_cny,
        series=tuple(
            AuctionPointInput(
                time_label=p.time_label,
                time_seconds=p.time_seconds,
                price=p.price,
                matched_volume_shares=p.matched_volume_shares,
                unmatched_volume_shares=p.unmatched_volume_shares,
                unmatched_direction=p.unmatched_direction,
            )
            for p in data.series
        ),
    )


def _to_book_input(quote: LiveFullQuote | None) -> OrderBookSnapshotInput | None:
    if quote is None:
        return None
    return OrderBookSnapshotInput(
        last_price=quote.last_price,
        pre_close=quote.pre_close,
        buy_levels=tuple(
            DepthLevel(lvl.price, lvl.volume_shares, lvl.amount_cny)
            for lvl in quote.buy_levels[:5]
        ),
        sell_levels=tuple(
            DepthLevel(lvl.price, lvl.volume_shares, lvl.amount_cny)
            for lvl in quote.sell_levels[:5]
        ),
    )


def evaluate_live_preopen_anomalies(
    *,
    signal_store: EodSignalStorePort,
    reference_store: ReferenceReaderPort,
    lake_query: LakeQueryService,
    live_store: EphemeralLiveStore,
    trade_date: date,
    fallback_quote_source: LiveQuoteFallbackSourcePort | None = None,
) -> tuple[LivePreopenAnomalyFinding, ...]:
    """
    Evaluate 09:24 live call-auction anomalies for pending signals on ``trade_date``.

    Flags any signal that is suspended, one-word limit locked, or has
    ``|Gap_ATR| > 1.5``. Quotes fall back to the HTTP source without depth;
    findings raised from it are marked degraded.
    """
    try:
        prev_day = reference_store.prev_trading_day(trade_date)
    except LookupError:
        prev_day = trade_date - timedelta(days=1)

    packages = signal_store.list_by_date(prev_day)
    target_items = [
        item
        for pkg in packages
        if pkg.intended_trade_date == trade_date
        for item in pkg.items
    ]
    if not target_items:
        return ()

    symbols = list(dict.fromkeys(item.ticker.upper() for item in target_items))
    full_quotes, degraded_source, degraded_reason = _full_quotes_with_fallback(
        live_store, fallback_quote_source, symbols
    )
    # Asking a dead primary source again would only add one failure per symbol.
    primary = live_store if degraded_reason is None else None
    suspended_codes, st_codes = _primary_codes(primary)

    findings: list[LivePreopenAnomalyFinding] = []
    seen_codes: set[str] = set()
    for item in target_items:
        sym = item.ticker.upper()
        if sym in seen_codes:
            continue
        meta = reference_store.get_instrument(item.instrument_id)
        asset_class = meta.asset_class if meta is not None else "stock"
        limit_pct = meta.price_limit_rate if meta is not None else None

        ref = read_daily_reference_metrics(
            lake_query,
            instrument_id=item.instrument_id,
            asset_class=asset_class,
            as_of_date=trade_date,
        )
        quote = full_quotes.get(sym)
        auction = _primary_auction(
            primary,
            sym,
            trade_date=trade_date,
            asset_class=asset_class,
            ref_price=ref.pre_close or item.reference_price,
        )

        is_suspended = item.is_suspended or (sym in suspended_codes)
        is_st = (sym in st_codes) or ("ST" in item.name.upper())
        side: Literal["buy", "sell"] = "sell" if item.direction == "sell" else "buy"
        assessment = evaluate_pre_open_and_liquidity(
            PreOpenEvaluationInput(
                side=side,
                auction=_to_auction_input(auction),
                depth_quote=_to_book_input(quote),
                prev_close=ref.pre_close or item.reference_price,
                atr_20=ref.atr_20,
                adv_20_shares=ref.adv_20_shares,
                is_suspended=is_suspended,
                is_st=is_st,
                limit_pct=limit_pct,
            )
        )
        is_one_word = (
            item.is_one_word_limit
            or assessment.is_one_word_limit
            or assessment.is_limit_up_blocked
            or assessment.is_limit_down_blocked
        )
        gap_atr = assessment.gap_atr
        is_gap_anomaly = (
            gap_atr is not None and abs(gap_atr) > _PREOPEN_GAP_ATR_ALERT_THRESHOLD
        )
        if is_suspended or is_one_word or is_gap_anomaly:
            seen_codes.add(sym)
            findings.append(
                LivePreopenAnomalyFinding(
                    ticker=sym,
                    name=item.name,
                    is_one_word_limit=is_one_word,
                    is_suspended=is_suspended,
                    gap_atr=gap_atr,
                    reason="; ".join(assessment.reasons),
                    degraded_source=degraded_source,
                    degraded_reason=degraded_reason,
                )
            )
    return tuple(findings)


def _collect_account_stop_targets(
    *,
    account_journal: AccountEventJournalPort,
    reference_store: ReferenceReaderPort,
    as_of_iso: str,
) -> list[tuple[str, int, str, str, float]]:
    rebuilder = AccountLedgerRebuilder()
    monitored: list[tuple[str, int, str, str, float]] = []
    for account in account_journal.list_accounts():
        if account.kind is not AccountKind.MANUAL:
            continue
        events = account_journal.list_events(account.account_id)
        if not events:
            continue
        snapshot = rebuilder.rebuild(account=account, events=events, as_of=as_of_iso)
        active_ids = {
            int(pos.instrument_id) for pos in snapshot.positions if pos.quantity > 0
        }
        if not active_ids:
            continue
        stop_by_iid = _latest_planned_stops(events, active_ids)
        for iid, stop_px in sorted(stop_by_iid.items()):
            meta = reference_store.get_instrument(iid)
            if meta is not None:
                monitored.append(
                    (
                        account.account_id,
                        iid,
                        meta.vendor_code.upper(),
                        meta.name,
                        stop_px,
                    )
                )
    return monitored


def _latest_planned_stops(
    events: Sequence[AccountEvent],
    active_ids: set[int],
) -> dict[int, float]:
    """Return latest planned_stop strictly within each instrument's open round-trip."""
    stop_by_iid: dict[int, float] = {}
    qty_by_iid: dict[int, float] = {}
    for ev in resolve_effective_events(events):
        if ev.instrument_id is None:
            continue
        iid = int(ev.instrument_id)
        if iid not in active_ids:
            continue
        eff_type = _effective_type(ev)
        if eff_type is AccountEventType.BUY:
            qty_by_iid[iid] = qty_by_iid.get(iid, 0.0) + max(0.0, float(ev.quantity))
            if ev.planned_stop is not None and ev.planned_stop > 0:
                stop_by_iid[iid] = float(ev.planned_stop)
        elif eff_type is AccountEventType.SELL:
            remaining = qty_by_iid.get(iid, 0.0) - max(0.0, float(ev.quantity))
            if remaining <= _QTY_EPS:
                qty_by_iid[iid] = 0.0
                stop_by_iid.pop(iid, None)
            else:
                qty_by_iid[iid] = remaining
        elif eff_type is AccountEventType.SPLIT:
            qty_by_iid[iid] = qty_by_iid.get(iid, 0.0) + float(ev.quantity)
    return stop_by_iid


def evaluate_live_intraday_stop_breaches(
    *,
    account_journal: AccountEventJournalPort,
    reference_store: ReferenceReaderPort,
    live_store: EphemeralLiveStore,
    trade_date: date,
    fallback_quote_source: LiveQuoteFallbackSourcePort | None = None,
) -> tuple[LiveStopBreachFinding, ...]:
    """Scan open MANUAL holdings with preset ``planned_stop`` against live quotes."""
    monitored = _collect_account_stop_targets(
        account_journal=account_journal,
        reference_store=reference_store,
        as_of_iso=trade_date.isoformat(),
    )
    if not monitored:
        return ()

    symbols = list(dict.fromkeys(item[2] for item in monitored))
    quotes, degraded = _quotes_with_fallback(live_store, fallback_quote_source, symbols)
    degraded_source, degraded_reason = degraded or (None, None)

    breaches: list[LiveStopBreachFinding] = []
    for account_id, _iid, sym, name, stop_px in monitored:
        quote = quotes.get(sym)
        if quote is not None and 0.0 < quote.last_price <= stop_px:
            breaches.append(
                LiveStopBreachFinding(
                    ticker=sym,
                    name=name,
                    last_price=quote.last_price,
                    stop_price=stop_px,
                    account_id=account_id,
                    degraded_source=degraded_source,
                    degraded_reason=degraded_reason,
                )
            )
    return tuple(breaches)


def evaluate_live_watchlist_breakouts(
    *,
    live_store: EphemeralLiveStore,
    targets: Sequence[WatchlistEntryTarget],
    fallback_quote_source: LiveQuoteFallbackSourcePort | None = None,
) -> tuple[LiveWatchlistBreakoutFinding, ...]:
    """Check watchlist planned entry triggers against Tier-3 live batch quotes."""
    valid_targets = [t for t in targets if t.entry_price > 0.0 and t.ticker.strip()]
    if not valid_targets:
        return ()
    symbols = list(dict.fromkeys(t.ticker.strip().upper() for t in valid_targets))
    quotes, degraded = _quotes_with_fallback(live_store, fallback_quote_source, symbols)
    degraded_source, degraded_reason = degraded or (None, None)

    triggered: list[LiveWatchlistBreakoutFinding] = []
    seen: set[tuple[str, str]] = set()
    for target in valid_targets:
        sym = target.ticker.strip().upper()
        dedup_key = (sym, target.direction)
        if dedup_key in seen:
            continue
        quote = quotes.get(sym)
        if quote is None or quote.last_price <= 0.0:
            continue
        crossed = (
            quote.last_price >= target.entry_price
            if target.direction == "above"
            else quote.last_price <= target.entry_price
        )
        if crossed:
            seen.add(dedup_key)
            triggered.append(
                LiveWatchlistBreakoutFinding(
                    ticker=sym,
                    name=target.name,
                    last_price=quote.last_price,
                    entry_price=target.entry_price,
                    direction=target.direction,
                    degraded_source=degraded_source,
                    degraded_reason=degraded_reason,
                )
            )
    return tuple(triggered)
