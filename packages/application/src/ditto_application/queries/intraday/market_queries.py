"""Isolated intraday market query service (live quotes, bars, VPOC, microstructure)."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final, Literal

from ditto_analysis.intraday import (
    DepthLevel,
    IntradayBar,
    IntradayStructureEvents,
    OrderBookSnapshotInput,
    SessionReferenceLevels,
    SessionVolumeProfile,
    VwapBandPoint,
    compute_intraday_vwap_bands,
    compute_order_book_metrics,
    compute_session_reference_levels,
    compute_session_volume_profile,
    detect_non_repainting_intraday_events,
)
from ditto_data.errors import AdjustmentFactorMissingError, SourceFetchError
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    IntradayAdjustment,
    IntradayBarCacheStore,
    IntradayPeriod,
    IntradayTickCacheStore,
    LiveAuctionData,
    LiveBatchQuote,
    LiveFullQuote,
    LiveQuoteFallbackSourcePort,
    LiveVolumeComparison,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort

from ditto_application.exceptions import AppQueryError
from ditto_application.queries.intraday.session import (
    ApiIntradayFreshness,
    ClockMode,
    MarketSessionState,
    bars_df_to_domain,
    default_cst_now,
    evaluate_live_session_gate,
    map_bar_freshness,
    read_daily_reference_metrics,
    read_day_ohlc_from_lake,
    resolve_instruments_by_ids_or_symbols,
    ticks_df_to_domain,
    to_cst,
)

__all__ = [
    "IntradayBarsQueryRequest",
    "IntradayBarsView",
    "IntradayMarketQueryService",
    "IntradayOverlayName",
    "IntradayVolumeProfileView",
    "LiveMicrostructureAuctionSummary",
    "LiveMicrostructureItemView",
    "LiveMicrostructureView",
    "LiveQuoteItemView",
    "LiveQuotesView",
    "fetch_live_batch_quotes",
    "fetch_live_full_quotes",
    "quote_only_full_quote",
]

type IntradayOverlayName = Literal["reference_lines", "vwap", "structure_events"]

_MAX_LIVE_QUOTE_SYMBOLS: Final = 120
_MAX_MICROSTRUCTURE_SYMBOLS: Final = 30
_LIMIT_EPSILON: Final = 0.002
_MARKET_CLOSE_HOUR_CST: Final = 15


@dataclass(frozen=True, slots=True)
class LiveQuoteItemView:
    """One symbol's lightweight Tier-3 live quote snapshot."""

    instrument_id: int | None
    ticker: str
    name: str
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
    inside_outer_ratio: float | None
    is_limit_up: bool
    is_limit_down: bool
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class LiveQuotesView:
    """Response DTO for ``POST /api/v1/market/live/quotes``."""

    freshness_semantics: ApiIntradayFreshness
    market_session: MarketSessionState
    short_circuited: bool
    short_circuit_reason: str | None
    fetched_at: datetime
    degraded_reason: str | None
    items: tuple[LiveQuoteItemView, ...]


@dataclass(frozen=True, slots=True)
class IntradayBarsQueryRequest:
    """Input parameters for ``POST /api/v1/market/intraday/bars``."""

    instrument_id: int
    period: IntradayPeriod = "15m"
    adjustment: IntradayAdjustment = "none"
    as_of_date: date | None = None
    clock_mode: ClockMode = "live"
    lookback_days: int = 10
    overlays: tuple[IntradayOverlayName, ...] = ()
    refresh: bool = True


def _live_quotes_with_fallback[QuoteT](
    primary: Callable[[Sequence[str]], dict[str, QuoteT]],
    fallback_quote_source: LiveQuoteFallbackSourcePort | None,
    symbols: Sequence[str],
    *,
    now_cst: datetime | None,
    convert: Callable[[LiveBatchQuote], QuoteT],
    note: str,
) -> tuple[dict[str, QuoteT] | None, ApiIntradayFreshness, str | None]:
    """``primary`` quotes, else the fallback mapped by ``convert``, else ``None``."""
    # A primary that answers nothing for the symbols asked is down, not live and
    # empty: an open circuit makes the live store return ``{}`` without raising.
    failure: SourceFetchError = SourceFetchError(
        "no quote for any requested symbol", source="eltdx"
    )
    try:
        quotes = primary(symbols)
        if quotes or not symbols:
            return quotes, "intraday_live_ephemeral", None
    except SourceFetchError as primary_exc:
        failure = primary_exc
    if fallback_quote_source is None:
        return None, "degraded_daily_fallback", str(failure)
    try:
        fallback_quotes = fallback_quote_source.fetch_live_quotes(
            symbols, now_cst=now_cst
        )
    except SourceFetchError as fb_exc:
        return None, "degraded_daily_fallback", f"eltdx={failure}; fallback={fb_exc}"
    return (
        {symbol: convert(quote) for symbol, quote in fallback_quotes.items()},
        "degraded_tencent_fallback",
        f"eltdx unavailable ({failure}); {note}",
    )


def fetch_live_batch_quotes(
    live_store: EphemeralLiveStore,
    fallback_quote_source: LiveQuoteFallbackSourcePort | None,
    ordered_symbols: Sequence[str],
    *,
    now_cst: datetime | None = None,
) -> tuple[dict[str, LiveBatchQuote] | None, ApiIntradayFreshness, str | None]:
    """Tier-3 live quotes, else the HTTP fallback, else ``None`` with a reason."""
    return _live_quotes_with_fallback(
        live_store.get_batch_quotes,
        fallback_quote_source,
        ordered_symbols,
        now_cst=now_cst,
        convert=lambda quote: quote,
        note="served via degraded_tencent_live HTTP fallback",
    )


def quote_only_full_quote(quote: LiveBatchQuote) -> LiveFullQuote:
    """The quote's prices without depth: the HTTP fallback carries no order book."""
    return LiveFullQuote(
        symbol=quote.symbol,
        last_price=quote.last_price,
        pre_close=quote.pre_close,
        open_price=quote.open_price,
        high_price=quote.high_price,
        low_price=quote.low_price,
        change_rate=quote.change_rate,
        volume_shares=quote.volume_shares,
        amount_cny=quote.amount_cny,
        inside_dish_shares=quote.inside_dish_shares,
        outer_disc_shares=quote.outer_disc_shares,
        buy_levels=(),
        sell_levels=(),
        fetched_at=quote.fetched_at,
    )


def fetch_live_full_quotes(
    live_store: EphemeralLiveStore,
    fallback_quote_source: LiveQuoteFallbackSourcePort | None,
    ordered_symbols: Sequence[str],
    *,
    now_cst: datetime | None = None,
) -> tuple[dict[str, LiveFullQuote] | None, ApiIntradayFreshness, str | None]:
    """5-level quotes, else quote-only prices from the HTTP fallback, else ``None``."""
    return _live_quotes_with_fallback(
        live_store.get_full_quotes,
        fallback_quote_source,
        ordered_symbols,
        now_cst=now_cst,
        convert=quote_only_full_quote,
        note=(
            "5-level depth unavailable; prices via degraded_tencent_live HTTP fallback"
        ),
    )


@dataclass(frozen=True, slots=True)
class IntradayBarsView:
    """Response DTO for ``POST /api/v1/market/intraday/bars``."""

    instrument_id: int
    ticker: str
    name: str
    period: IntradayPeriod
    adjustment: IntradayAdjustment
    as_of_date: date | None
    freshness_semantics: ApiIntradayFreshness
    source: str
    fetched_at: datetime
    cache_hit: bool
    degraded_source: str | None
    degraded_reason: str | None
    fallback_to_daily: bool
    is_partial_depth: bool
    bars: tuple[IntradayBar, ...]
    session_reference_levels: tuple[SessionReferenceLevels, ...]
    vwap_bands: tuple[VwapBandPoint, ...]
    structure_events: IntradayStructureEvents | None


@dataclass(frozen=True, slots=True)
class IntradayVolumeProfileView:
    """Response DTO for ``POST /api/v1/market/intraday/volume-profile``."""

    instrument_id: int
    ticker: str
    name: str
    trade_date: date
    freshness_semantics: ApiIntradayFreshness
    fetched_at: datetime
    degraded_reason: str | None
    profile: SessionVolumeProfile


@dataclass(frozen=True, slots=True)
class LiveMicrostructureAuctionSummary:
    """Compact call-auction summary attached to live microstructure response."""

    trade_date: date
    pre_close: float | None
    open_price: float | None
    open_volume_shares: float | None
    open_amount_cny: float | None
    open_change_rate: float | None
    scale_normalized: float
    frozen: bool


@dataclass(frozen=True, slots=True)
class LiveMicrostructureItemView:
    """One symbol's 5-level depth, spread, OBI_5, volume ratio, and auction summary."""

    instrument_id: int
    ticker: str
    name: str
    last_price: float
    pre_close: float
    change_rate: float | None
    buy_levels: tuple[DepthLevel, ...]
    sell_levels: tuple[DepthLevel, ...]
    spread_bps: float | None
    obi_5: float | None
    bid_depth_5_cny: float
    ask_depth_5_cny: float
    same_side_depth_5_cny: float
    order_to_depth_ratio: float | None
    liquidity_warning: bool
    warning_reasons: tuple[str, ...]
    volume_ratio: float | None
    volume_comparison_points: tuple[tuple[str, float, float], ...]
    auction_summary: LiveMicrostructureAuctionSummary | None
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class LiveMicrostructureView:
    """Response DTO for ``POST /api/v1/market/live/microstructure``."""

    freshness_semantics: ApiIntradayFreshness
    market_session: MarketSessionState
    short_circuited: bool
    short_circuit_reason: str | None
    fetched_at: datetime
    degraded_reason: str | None
    items: tuple[LiveMicrostructureItemView, ...]


def _compute_limit_flags(
    *,
    last_price: float,
    pre_close: float,
    limit_pct: float | None,
) -> tuple[bool, bool]:
    if pre_close <= 0.0 or last_price <= 0.0:
        return False, False
    pct = limit_pct if limit_pct is not None and limit_pct > 0.0 else 0.10
    up_bound = pre_close * (1.0 + pct - _LIMIT_EPSILON)
    down_bound = pre_close * (1.0 - pct + _LIMIT_EPSILON)
    return last_price >= up_bound, last_price <= down_bound


def _latest_volume_ratio(cmp_data: LiveVolumeComparison | None) -> float | None:
    if cmp_data is None or not cmp_data.points:
        return None
    last = cmp_data.points[-1]
    if last.prev_cum_volume_shares <= 0.0:
        return None
    ratio = last.curr_cum_volume_shares / last.prev_cum_volume_shares
    return ratio if math.isfinite(ratio) else None


class IntradayMarketQueryService:
    """Isolated orchestration over Tier-2.5 cache, Tier-3 live store, and pure math."""

    def __init__(
        self,
        *,
        bar_store: IntradayBarCacheStore,
        tick_store: IntradayTickCacheStore,
        live_store: EphemeralLiveStore,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
        fallback_quote_source: LiveQuoteFallbackSourcePort | None = None,
        cst_clock: Callable[[], datetime] = default_cst_now,
    ) -> None:
        self._bar_store = bar_store
        self._tick_store = tick_store
        self._live_store = live_store
        self._store = reference_store
        self._lake = lake_query
        self._fallback_quote_source = fallback_quote_source
        self._cst_clock = cst_clock

    def _fetch_quotes_with_fallback(
        self,
        ordered_symbols: Sequence[str],
        *,
        now_cst: datetime,
    ) -> tuple[dict[str, LiveBatchQuote] | None, ApiIntradayFreshness, str | None]:
        return fetch_live_batch_quotes(
            self._live_store,
            self._fallback_quote_source,
            ordered_symbols,
            now_cst=now_cst,
        )

    def get_live_quotes(
        self,
        *,
        instrument_ids: Sequence[int] = (),
        symbols: Sequence[str] = (),
        clock_mode: ClockMode = "live",
        as_of_date: date | None = None,
    ) -> LiveQuotesView:
        """Fetch <=120 live quotes; short-circuits with zero network when closed."""
        total_requested = len(instrument_ids) + len(symbols)
        if total_requested == 0:
            raise AppQueryError(
                "At least one instrument_id or symbol is required",
                code="INTRADAY_LIVE_QUOTES_EMPTY",
            )
        if total_requested > _MAX_LIVE_QUOTE_SYMBOLS:
            raise AppQueryError(
                f"Maximum {_MAX_LIVE_QUOTE_SYMBOLS} symbols allowed for live quotes",
                code="INTRADAY_LIVE_QUOTES_LIMIT_EXCEEDED",
            )

        now_cst = to_cst(self._cst_clock())
        gate = evaluate_live_session_gate(
            self._store,
            now_cst=now_cst,
            clock_mode=clock_mode,
            as_of_date=as_of_date,
        )
        if not gate.allow_live_network:
            return LiveQuotesView(
                freshness_semantics="intraday_live_ephemeral",
                market_session=gate.market_session,
                short_circuited=True,
                short_circuit_reason=gate.short_circuit_reason,
                fetched_at=now_cst,
                degraded_reason=None,
                items=(),
            )

        metas = resolve_instruments_by_ids_or_symbols(
            self._store,
            instrument_ids=instrument_ids,
            symbols=symbols,
        )
        meta_by_code: dict[str, InstrumentMasterRow] = {
            m.vendor_code.upper(): m for m in metas
        }
        ordered_symbols: list[str] = [m.vendor_code.upper() for m in metas]
        for raw_sym in symbols:
            up = raw_sym.strip().upper()
            if up and up not in meta_by_code and up not in ordered_symbols:
                ordered_symbols.append(up)
        ordered_symbols = ordered_symbols[:_MAX_LIVE_QUOTE_SYMBOLS]
        if not ordered_symbols:
            return LiveQuotesView(
                freshness_semantics="intraday_live_ephemeral",
                market_session=gate.market_session,
                short_circuited=False,
                short_circuit_reason=None,
                fetched_at=now_cst,
                degraded_reason=None,
                items=(),
            )

        fetched, freshness, degraded_reason = self._fetch_quotes_with_fallback(
            ordered_symbols,
            now_cst=now_cst,
        )
        if fetched is None:
            return LiveQuotesView(
                freshness_semantics=freshness,
                market_session=gate.market_session,
                short_circuited=False,
                short_circuit_reason=None,
                fetched_at=now_cst,
                degraded_reason=degraded_reason,
                items=(),
            )

        items: list[LiveQuoteItemView] = []
        for sym in ordered_symbols:
            quote = fetched.get(sym)
            if quote is None:
                continue
            meta = meta_by_code.get(sym)
            total_disc = quote.inside_dish_shares + quote.outer_disc_shares
            io_ratio = (
                quote.outer_disc_shares / total_disc if total_disc > 0.0 else None
            )
            lim_up, lim_down = _compute_limit_flags(
                last_price=quote.last_price,
                pre_close=quote.pre_close,
                limit_pct=meta.price_limit_rate if meta is not None else None,
            )
            items.append(
                LiveQuoteItemView(
                    instrument_id=meta.instrument_id if meta is not None else None,
                    ticker=sym,
                    name=meta.name if meta is not None else sym,
                    last_price=quote.last_price,
                    pre_close=quote.pre_close,
                    open_price=quote.open_price,
                    high_price=quote.high_price,
                    low_price=quote.low_price,
                    change_rate=quote.change_rate,
                    volume_shares=quote.volume_shares,
                    amount_cny=quote.amount_cny,
                    inside_dish_shares=quote.inside_dish_shares,
                    outer_disc_shares=quote.outer_disc_shares,
                    inside_outer_ratio=io_ratio,
                    is_limit_up=lim_up,
                    is_limit_down=lim_down,
                    fetched_at=to_cst(quote.fetched_at),
                )
            )

        return LiveQuotesView(
            freshness_semantics=freshness,
            market_session=gate.market_session,
            short_circuited=False,
            short_circuit_reason=None,
            fetched_at=now_cst,
            degraded_reason=degraded_reason,
            items=tuple(items),
        )

    def _compute_bar_overlays(
        self,
        meta: InstrumentMasterRow,
        bars: tuple[IntradayBar, ...],
        overlay_names: Sequence[IntradayOverlayName],
        *,
        orb_source_bars: tuple[IntradayBar, ...] | None = None,
    ) -> tuple[
        tuple[SessionReferenceLevels, ...],
        tuple[VwapBandPoint, ...],
        IntradayStructureEvents | None,
    ]:
        if not bars or not overlay_names:
            return (), (), None
        overlay_set = set(overlay_names)
        ref_levels: tuple[SessionReferenceLevels, ...] = ()
        if "reference_lines" in overlay_set:
            daily_ref = read_daily_reference_metrics(
                self._lake,
                instrument_id=meta.instrument_id,
                asset_class=meta.asset_class,
                as_of_date=bars[0].trade_date,
            )
            ref_levels = compute_session_reference_levels(
                orb_source_bars if orb_source_bars else bars,
                prev_day_ohlc=daily_ref.prev_day_ohlc,
            )
        vwap_bands = compute_intraday_vwap_bands(bars) if "vwap" in overlay_set else ()
        events = (
            detect_non_repainting_intraday_events(bars)
            if "structure_events" in overlay_set
            else None
        )
        return ref_levels, vwap_bands, events

    def get_intraday_bars(self, req: IntradayBarsQueryRequest) -> IntradayBarsView:
        """Read/resample intraday bars with historical truncation and overlays."""
        meta = self._store.get_instrument(req.instrument_id)
        if meta is None:
            raise AppQueryError(
                f"Instrument {req.instrument_id} not found",
                code="INSTRUMENT_NOT_FOUND",
            )

        now_cst = to_cst(self._cst_clock())
        effective_as_of = (
            now_cst.date()
            if req.clock_mode == "historical" and req.as_of_date is None
            else req.as_of_date
        )
        if effective_as_of is not None and effective_as_of > now_cst.date():
            raise AppQueryError(
                f"as_of_date {effective_as_of.isoformat()} cannot be in the future",
                code="INTRADAY_FUTURE_AS_OF",
            )

        is_historical = req.clock_mode == "historical" or (
            effective_as_of is not None and effective_as_of < now_cst.date()
        )
        try:
            bar_resp = self._bar_store.get_bars(
                instrument_id=meta.instrument_id,
                symbol=meta.vendor_code,
                period=req.period,
                adjustment=req.adjustment,
                as_of_date=effective_as_of,
                refresh=req.refresh,
            )
        except AdjustmentFactorMissingError as exc:
            raise AppQueryError(str(exc), code="INTRADAY_ADJ_FACTOR_MISSING") from exc

        all_bars = bars_df_to_domain(bar_resp.bars)
        if is_historical:
            all_bars = tuple(b for b in all_bars if b.is_complete)

        if all_bars and req.lookback_days > 0:
            unique_days = sorted({b.trade_date for b in all_bars})
            keep_days = set(unique_days[-req.lookback_days :])
            bars = tuple(b for b in all_bars if b.trade_date in keep_days)
        else:
            bars = all_bars

        orb_source_bars: tuple[IntradayBar, ...] | None = None
        if (
            bars
            and "reference_lines" in req.overlays
            and req.period in {"30m", "60m", "120m"}
        ):
            try:
                atomic_5m = self._bar_store.get_bars(
                    instrument_id=meta.instrument_id,
                    symbol=meta.vendor_code,
                    period="5m",
                    adjustment=req.adjustment,
                    as_of_date=effective_as_of,
                    refresh=False,
                )
                bar_days = {b.trade_date for b in bars}
                candidate_5m = tuple(
                    b
                    for b in bars_df_to_domain(atomic_5m.bars)
                    if b.trade_date in bar_days and (not is_historical or b.is_complete)
                )
                if candidate_5m:
                    orb_source_bars = candidate_5m
            except (AdjustmentFactorMissingError, SourceFetchError, ValueError):
                orb_source_bars = None

        ref_levels, vwap_bands, events = self._compute_bar_overlays(
            meta, bars, req.overlays, orb_source_bars=orb_source_bars
        )
        freshness = map_bar_freshness(bar_resp.freshness_semantics)
        if is_historical and freshness == "intraday_live_overlay":
            freshness = "intraday_cached_non_pit"

        return IntradayBarsView(
            instrument_id=meta.instrument_id,
            ticker=meta.vendor_code,
            name=meta.name,
            period=req.period,
            adjustment=req.adjustment,
            as_of_date=effective_as_of,
            freshness_semantics=freshness,
            source=bar_resp.source,
            fetched_at=to_cst(bar_resp.fetched_at),
            cache_hit=bar_resp.cache_hit,
            degraded_source=bar_resp.degraded_source,
            degraded_reason=bar_resp.degraded_reason,
            fallback_to_daily=bar_resp.fallback_to_daily,
            is_partial_depth=bar_resp.is_partial_depth,
            bars=bars,
            session_reference_levels=ref_levels,
            vwap_bands=vwap_bands,
            structure_events=events,
        )

    def get_volume_profile(
        self,
        *,
        instrument_id: int,
        trade_date: date,
        num_bins: int = 32,
        as_of_date: date | None = None,
    ) -> IntradayVolumeProfileView:
        """Compute single-day real-tick 32-bin 70% VPOC/VAH/VAL & exact VWAP."""
        meta = self._store.get_instrument(instrument_id)
        if meta is None:
            raise AppQueryError(
                f"Instrument {instrument_id} not found",
                code="INSTRUMENT_NOT_FOUND",
            )
        now_cst = to_cst(self._cst_clock())
        if as_of_date is not None and trade_date > as_of_date:
            raise AppQueryError(
                "Requested volume-profile trade_date exceeds as_of_date",
                code="INTRADAY_FUTURE_TRADE_DATE",
            )
        if trade_date > now_cst.date():
            raise AppQueryError(
                "Requested volume-profile trade_date cannot be in the future",
                code="INTRADAY_FUTURE_TRADE_DATE",
            )

        pre_close, _o, _h, _l, day_close = read_day_ohlc_from_lake(
            self._lake,
            instrument_id=meta.instrument_id,
            asset_class=meta.asset_class,
            trade_date=trade_date,
        )
        ref_price = day_close or pre_close
        is_closed_day = (
            trade_date < now_cst.date() or now_cst.hour >= _MARKET_CLOSE_HOUR_CST
        )
        freshness: ApiIntradayFreshness = (
            "intraday_cached_non_pit" if is_closed_day else "intraday_live_ephemeral"
        )
        try:
            ticks_df = self._tick_store.get_ticks(
                meta.instrument_id,
                meta.vendor_code,
                trade_date,
                asset_class=meta.asset_class,
                ref_price=ref_price,
            )
        except (SourceFetchError, ValueError) as exc:
            empty_profile = compute_session_volume_profile(
                (),
                trade_date=trade_date,
                num_bins=num_bins,
            )
            return IntradayVolumeProfileView(
                instrument_id=meta.instrument_id,
                ticker=meta.vendor_code,
                name=meta.name,
                trade_date=trade_date,
                freshness_semantics="degraded_daily_fallback",
                fetched_at=now_cst,
                degraded_reason=str(exc),
                profile=empty_profile,
            )

        ticks = ticks_df_to_domain(ticks_df)
        profile = compute_session_volume_profile(
            ticks,
            trade_date=trade_date,
            num_bins=num_bins,
        )
        return IntradayVolumeProfileView(
            instrument_id=meta.instrument_id,
            ticker=meta.vendor_code,
            name=meta.name,
            trade_date=trade_date,
            freshness_semantics=freshness,
            fetched_at=now_cst,
            degraded_reason=None,
            profile=profile,
        )

    def _volume_and_auction(
        self,
        *,
        symbol: str,
        asset_class: str,
        pre_close: float,
        last_price: float,
        trade_date: date,
    ) -> tuple[LiveVolumeComparison | None, LiveAuctionData | None, list[str]]:
        """Volume pacing and auction data; eltdx-only, so a failure is only noted."""
        errors: list[str] = []
        vol_cmp: LiveVolumeComparison | None = None
        auction_data: LiveAuctionData | None = None
        try:
            vol_cmp = self._live_store.get_volume_comparison(symbol)
        except SourceFetchError as exc:
            errors.append(f"volume_comparison({symbol}): {exc}")
        try:
            ref_px = pre_close if pre_close > 0.0 else last_price
            auction_data = self._live_store.get_auction_data(
                symbol,
                trade_date=trade_date,
                asset_class=asset_class,
                ref_price=ref_px if ref_px > 0.0 else None,
            )
        except (SourceFetchError, ValueError) as exc:
            errors.append(f"auction({symbol}): {exc}")
        return vol_cmp, auction_data, errors

    def get_live_microstructure(
        self,
        *,
        instrument_ids: Sequence[int],
        planned_order_cny_by_id: Mapping[int, float] | None = None,
        side_by_id: Mapping[int, Literal["buy", "sell"]] | None = None,
        clock_mode: ClockMode = "live",
        as_of_date: date | None = None,
    ) -> LiveMicrostructureView:
        """Fetch <=30 symbols' 5-level depth, spread bps, OBI_5, vol ratio, auction."""
        if not instrument_ids:
            raise AppQueryError(
                "At least one instrument_id is required",
                code="INTRADAY_MICROSTRUCTURE_EMPTY",
            )
        if len(instrument_ids) > _MAX_MICROSTRUCTURE_SYMBOLS:
            raise AppQueryError(
                f"Maximum {_MAX_MICROSTRUCTURE_SYMBOLS} symbols allowed",
                code="INTRADAY_MICROSTRUCTURE_LIMIT_EXCEEDED",
            )

        now_cst = to_cst(self._cst_clock())
        gate = evaluate_live_session_gate(
            self._store,
            now_cst=now_cst,
            clock_mode=clock_mode,
            as_of_date=as_of_date,
        )
        if not gate.allow_live_network:
            return LiveMicrostructureView(
                freshness_semantics="intraday_live_ephemeral",
                market_session=gate.market_session,
                short_circuited=True,
                short_circuit_reason=gate.short_circuit_reason,
                fetched_at=now_cst,
                degraded_reason=None,
                items=(),
            )

        metas = resolve_instruments_by_ids_or_symbols(
            self._store,
            instrument_ids=instrument_ids,
        )
        if not metas:
            return LiveMicrostructureView(
                freshness_semantics="intraday_live_ephemeral",
                market_session=gate.market_session,
                short_circuited=False,
                short_circuit_reason=None,
                fetched_at=now_cst,
                degraded_reason=None,
                items=(),
            )

        symbols = [m.vendor_code.upper() for m in metas]
        full_quotes, freshness, quote_degraded = fetch_live_full_quotes(
            self._live_store, self._fallback_quote_source, symbols, now_cst=now_cst
        )
        if full_quotes is None:
            return LiveMicrostructureView(
                freshness_semantics="degraded_daily_fallback",
                market_session=gate.market_session,
                short_circuited=False,
                short_circuit_reason=None,
                fetched_at=now_cst,
                degraded_reason=quote_degraded,
                items=(),
            )

        items: list[LiveMicrostructureItemView] = []
        partial_errors: list[str] = []
        if quote_degraded is not None:
            partial_errors.append(quote_degraded)
        for meta in metas:
            sym = meta.vendor_code.upper()
            quote = full_quotes.get(sym)
            if quote is None:
                continue
            buys = tuple(
                DepthLevel(lvl.price, lvl.volume_shares, lvl.amount_cny)
                for lvl in quote.buy_levels[:5]
            )
            sells = tuple(
                DepthLevel(lvl.price, lvl.volume_shares, lvl.amount_cny)
                for lvl in quote.sell_levels[:5]
            )
            planned = (
                planned_order_cny_by_id.get(meta.instrument_id)
                if planned_order_cny_by_id is not None
                else None
            )
            side: Literal["buy", "sell"] = (
                side_by_id.get(meta.instrument_id, "buy")
                if side_by_id is not None
                else "buy"
            )
            metrics = compute_order_book_metrics(
                OrderBookSnapshotInput(
                    last_price=quote.last_price,
                    pre_close=quote.pre_close,
                    buy_levels=buys,
                    sell_levels=sells,
                ),
                side=side,
                planned_order_cny=planned,
            )

            # Quote-only fallback prices come without volume pacing or auction.
            vol_cmp: LiveVolumeComparison | None = None
            auction_data: LiveAuctionData | None = None
            if quote_degraded is None:
                vol_cmp, auction_data, item_errors = self._volume_and_auction(
                    symbol=sym,
                    asset_class=meta.asset_class,
                    pre_close=quote.pre_close,
                    last_price=quote.last_price,
                    trade_date=now_cst.date(),
                )
                partial_errors.extend(item_errors)

            auction_summary = (
                LiveMicrostructureAuctionSummary(
                    trade_date=auction_data.trade_date,
                    pre_close=auction_data.pre_close,
                    open_price=auction_data.open_price,
                    open_volume_shares=auction_data.open_volume_shares,
                    open_amount_cny=auction_data.open_amount_cny,
                    open_change_rate=auction_data.open_change_rate,
                    scale_normalized=auction_data.scale_normalized,
                    frozen=auction_data.frozen,
                )
                if auction_data is not None
                else None
            )
            vol_points = (
                tuple(
                    (
                        pt.time_label,
                        pt.prev_cum_volume_shares,
                        pt.curr_cum_volume_shares,
                    )
                    for pt in vol_cmp.points
                )
                if vol_cmp is not None
                else ()
            )
            items.append(
                LiveMicrostructureItemView(
                    instrument_id=meta.instrument_id,
                    ticker=sym,
                    name=meta.name,
                    last_price=quote.last_price,
                    pre_close=quote.pre_close,
                    change_rate=quote.change_rate,
                    buy_levels=buys,
                    sell_levels=sells,
                    spread_bps=metrics.spread_bps,
                    obi_5=metrics.obi_5,
                    bid_depth_5_cny=metrics.bid_depth_5_cny,
                    ask_depth_5_cny=metrics.ask_depth_5_cny,
                    same_side_depth_5_cny=metrics.same_side_depth_5_cny,
                    order_to_depth_ratio=metrics.order_to_depth_ratio,
                    liquidity_warning=metrics.liquidity_warning,
                    warning_reasons=metrics.warning_reasons,
                    volume_ratio=_latest_volume_ratio(vol_cmp),
                    volume_comparison_points=vol_points,
                    auction_summary=auction_summary,
                    fetched_at=to_cst(quote.fetched_at),
                )
            )

        return LiveMicrostructureView(
            freshness_semantics=freshness,
            market_session=gate.market_session,
            short_circuited=False,
            short_circuit_reason=None,
            fetched_at=now_cst,
            degraded_reason="; ".join(partial_errors) or None,
            items=tuple(items),
        )
