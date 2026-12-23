"""Isolated pre-open auction & 5-level liquidity check query service (<=50 symbols)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final, Literal

from ditto_analysis.intraday import (
    AuctionPointInput,
    AuctionSnapshotInput,
    DepthLevel,
    OrderBookSnapshotInput,
    PreOpenEvaluationInput,
    PreOpenLiquidityAssessment,
    evaluate_pre_open_and_liquidity,
)
from ditto_data.errors import SourceFetchError
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    LiveAuctionData,
    LiveFullQuote,
    LiveQuoteFallbackSourcePort,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.reference import ReferenceReaderPort
from ditto_strategy.specs.store import EodSignalStorePort

from ditto_application.exceptions import AppQueryError
from ditto_application.queries.intraday._overnight_diff import (
    OvernightCrossMarketAlert,
    OvernightDiffRequest,
    OvernightMinefieldItem,
    Wave4Status,
    Wave4WatermarkReaderPort,
    evaluate_wave4_overnight_diff,
)
from ditto_application.queries.intraday.market_queries import fetch_live_full_quotes
from ditto_application.queries.intraday.session import (
    ApiIntradayFreshness,
    ClockMode,
    MarketSessionState,
    default_cst_now,
    evaluate_live_session_gate,
    read_daily_reference_metrics,
    to_cst,
)

__all__ = [
    "OvernightCrossMarketAlert",
    "OvernightMinefieldItem",
    "PreOpenCheckItemInput",
    "PreOpenCheckItemView",
    "PreOpenCheckQueryService",
    "PreOpenCheckView",
    "PreOpenPlanCheckService",
    "Wave4Status",
    "Wave4WatermarkReaderPort",
]

_MAX_PREOPEN_ITEMS: Final = 50


@dataclass(frozen=True, slots=True)
class PreOpenCheckItemInput:
    """One target instrument requested for pre-open & 5-level depth precheck."""

    instrument_id: int
    side: Literal["buy", "sell"] = "buy"
    planned_order_cny: float | None = None
    stop_loss_price: float | None = None


@dataclass(frozen=True, slots=True)
class PreOpenCheckItemView:
    """Evaluated 4-level traffic-light precheck row for one instrument."""

    instrument_id: int
    ts_code: str
    name: str
    side: Literal["buy", "sell"]
    planned_order_cny: float | None
    pre_close: float | None
    open_price: float | None
    last_price: float | None
    atr_20: float | None
    adv_20_shares: float | None
    assessment: PreOpenLiquidityAssessment
    overnight_minefields: tuple[OvernightMinefieldItem, ...] = ()


@dataclass(frozen=True, slots=True)
class PreOpenCheckView:
    """Response DTO for ``POST /api/v1/portfolio/signals/pre-open-check``."""

    as_of_date: date
    account_id: str | None
    freshness_semantics: ApiIntradayFreshness
    market_session: MarketSessionState
    short_circuited: bool
    short_circuit_reason: str | None
    fetched_at: datetime
    degraded_reason: str | None
    executable_count: int
    chase_warning_count: int
    tight_liquidity_count: int
    blocked_count: int
    items: tuple[PreOpenCheckItemView, ...]
    wave4_status: Wave4Status = "unavailable"
    wave4_ready_datasets: tuple[str, ...] = ()
    wave4_pending_datasets: tuple[str, ...] = ()
    signal_package_date: date | None = None
    signal_package_lake_generation_id: int | None = None
    current_lake_generation_id: int | None = None
    cross_market_overnight_alerts: tuple[OvernightCrossMarketAlert, ...] = ()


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
                time_label=pt.time_label,
                time_seconds=pt.time_seconds,
                price=pt.price,
                matched_volume_shares=pt.matched_volume_shares,
                unmatched_volume_shares=pt.unmatched_volume_shares,
                unmatched_direction=pt.unmatched_direction,
            )
            for pt in data.series
        ),
    )


def _to_orderbook_input(quote: LiveFullQuote | None) -> OrderBookSnapshotInput | None:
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


class PreOpenCheckQueryService:
    """Combine live auction/5-level depth with PIT ``PRE_OPEN`` ATR_20/ADV_20."""

    def __init__(
        self,
        *,
        live_store: EphemeralLiveStore,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
        fallback_quote_source: LiveQuoteFallbackSourcePort | None = None,
        catalog_store: Wave4WatermarkReaderPort | None = None,
        signal_store: EodSignalStorePort | None = None,
        cst_clock: Callable[[], datetime] = default_cst_now,
    ) -> None:
        self._live_store = live_store
        self._store = reference_store
        self._lake = lake_query
        self._fallback_quote_source = fallback_quote_source
        self._catalog_store = catalog_store
        self._signal_store = signal_store
        self._cst_clock = cst_clock

    def _fetch_live_batch_context(
        self,
        symbols: Sequence[str],
    ) -> tuple[
        dict[str, LiveFullQuote],
        ApiIntradayFreshness,
        str | None,
        frozenset[str],
        frozenset[str],
        list[str],
    ]:
        """Quotes with their freshness, plus the suspended/ST sets and failure notes."""
        notes: list[str] = []
        full_quotes, freshness, quote_degraded = fetch_live_full_quotes(
            self._live_store, self._fallback_quote_source, symbols
        )
        if full_quotes is None:
            full_quotes = {}
        if quote_degraded is not None:
            notes.append(f"full_quotes: {quote_degraded}")
        suspended_codes: frozenset[str] = frozenset()
        st_codes: frozenset[str] = frozenset()
        try:
            suspended_codes = self._live_store.get_suspended_codes()
        except SourceFetchError as exc:
            notes.append(f"suspended: {exc}")
        try:
            st_codes = self._live_store.get_st_codes()
        except SourceFetchError as exc:
            notes.append(f"st: {exc}")
        return (
            full_quotes,
            freshness,
            quote_degraded,
            suspended_codes,
            st_codes,
            notes,
        )

    def run_pre_open_check(
        self,
        *,
        as_of_date: date,
        items: Sequence[PreOpenCheckItemInput],
        account_id: str | None = None,
        strategy_id: str | None = None,
        clock_mode: ClockMode = "live",
    ) -> PreOpenCheckView:
        """Evaluate <=50 symbols into 4-level traffic lights & Wave 4 overnight diff."""
        if not items:
            raise AppQueryError(
                "At least one item is required for pre-open check",
                code="PREOPEN_CHECK_EMPTY",
            )
        if len(items) > _MAX_PREOPEN_ITEMS:
            raise AppQueryError(
                f"Maximum {_MAX_PREOPEN_ITEMS} symbols allowed per pre-open check",
                code="PREOPEN_CHECK_LIMIT_EXCEEDED",
            )

        resolved_pairs = [
            (req_item, meta)
            for req_item in items
            if (meta := self._store.get_instrument(req_item.instrument_id)) is not None
        ]
        all_iids = [meta.instrument_id for _, meta in resolved_pairs]
        etf_iids = [
            meta.instrument_id
            for _, meta in resolved_pairs
            if meta.asset_class.lower() == "etf"
        ]
        overnight = evaluate_wave4_overnight_diff(
            lake_query=self._lake,
            reference_store=self._store,
            catalog_store=self._catalog_store,
            signal_store=self._signal_store,
            request=OvernightDiffRequest(
                as_of_date=as_of_date,
                instrument_ids=all_iids,
                etf_instrument_ids=etf_iids,
                strategy_id=strategy_id,
            ),
        )

        now_cst = to_cst(self._cst_clock())
        gate = evaluate_live_session_gate(
            self._store,
            now_cst=now_cst,
            clock_mode=clock_mode,
            as_of_date=as_of_date,
        )
        if not gate.allow_live_network:
            return PreOpenCheckView(
                as_of_date=as_of_date,
                account_id=account_id,
                freshness_semantics="intraday_live_ephemeral",
                market_session=gate.market_session,
                short_circuited=True,
                short_circuit_reason=gate.short_circuit_reason,
                fetched_at=now_cst,
                degraded_reason=None,
                executable_count=0,
                chase_warning_count=0,
                tight_liquidity_count=0,
                blocked_count=0,
                items=(),
                wave4_status=overnight.wave4_status,
                wave4_ready_datasets=overnight.wave4_ready_datasets,
                wave4_pending_datasets=overnight.wave4_pending_datasets,
                signal_package_date=overnight.signal_package_date,
                signal_package_lake_generation_id=(
                    overnight.signal_package_lake_generation_id
                ),
                current_lake_generation_id=overnight.current_lake_generation_id,
                cross_market_overnight_alerts=overnight.cross_market_alerts,
            )

        if not resolved_pairs:
            return PreOpenCheckView(
                as_of_date=as_of_date,
                account_id=account_id,
                freshness_semantics="intraday_live_ephemeral",
                market_session=gate.market_session,
                short_circuited=False,
                short_circuit_reason=None,
                fetched_at=now_cst,
                degraded_reason=None,
                executable_count=0,
                chase_warning_count=0,
                tight_liquidity_count=0,
                blocked_count=0,
                items=(),
                wave4_status=overnight.wave4_status,
                wave4_ready_datasets=overnight.wave4_ready_datasets,
                wave4_pending_datasets=overnight.wave4_pending_datasets,
                signal_package_date=overnight.signal_package_date,
                signal_package_lake_generation_id=(
                    overnight.signal_package_lake_generation_id
                ),
                current_lake_generation_id=overnight.current_lake_generation_id,
                cross_market_overnight_alerts=overnight.cross_market_alerts,
            )

        symbols = list(
            dict.fromkeys(meta.ts_code.upper() for _, meta in resolved_pairs)
        )
        (
            full_quotes,
            quote_freshness,
            quote_degraded,
            suspended_codes,
            st_codes,
            degraded_notes,
        ) = self._fetch_live_batch_context(symbols)

        results: list[PreOpenCheckItemView] = []
        for req_item, meta in resolved_pairs:
            sym = meta.ts_code.upper()
            ref = read_daily_reference_metrics(
                self._lake,
                instrument_id=meta.instrument_id,
                asset_class=meta.asset_class,
                as_of_date=as_of_date,
            )
            quote = full_quotes.get(sym)
            ref_price = ref.pre_close or (
                quote.pre_close if quote is not None and quote.pre_close > 0.0 else None
            )
            auction: LiveAuctionData | None = None
            # Only eltdx serves the auction; asking a dead source once per symbol
            # would only add one failure note per symbol.
            if quote_degraded is None:
                try:
                    auction = self._live_store.get_auction_data(
                        sym,
                        trade_date=as_of_date,
                        asset_class=meta.asset_class,
                        ref_price=ref_price,
                    )
                except (SourceFetchError, ValueError) as exc:
                    degraded_notes.append(f"auction({sym}): {exc}")

            item_minefields = overnight.minefields_by_instrument.get(
                meta.instrument_id, ()
            )
            assessment = evaluate_pre_open_and_liquidity(
                PreOpenEvaluationInput(
                    side=req_item.side,
                    auction=_to_auction_input(auction),
                    depth_quote=_to_orderbook_input(quote),
                    prev_close=ref.pre_close,
                    atr_20=ref.atr_20,
                    adv_20_shares=ref.adv_20_shares,
                    planned_order_cny=req_item.planned_order_cny,
                    is_suspended=sym in suspended_codes,
                    is_st=(sym in st_codes) or ("ST" in meta.name.upper()),
                    limit_pct=meta.price_limit_rate,
                    stop_loss_price=req_item.stop_loss_price,
                    etf_unit_nav=overnight.etf_unit_nav_by_instrument.get(
                        meta.instrument_id
                    ),
                )
            )
            if item_minefields:
                extra_reasons = tuple(m.summary for m in item_minefields)
                elevated_verdict = (
                    "chase_warning"
                    if assessment.verdict == "executable" and req_item.side == "buy"
                    else assessment.verdict
                )
                assessment = PreOpenLiquidityAssessment(
                    verdict=elevated_verdict,
                    gap_pct=assessment.gap_pct,
                    gap_atr=assessment.gap_atr,
                    auction_vol_ratio=assessment.auction_vol_ratio,
                    auction_trend_0920_0925=assessment.auction_trend_0920_0925,
                    auction_price_change_0920_0925_pct=(
                        assessment.auction_price_change_0920_0925_pct
                    ),
                    auction_unmatched_bias=assessment.auction_unmatched_bias,
                    spread_bps=assessment.spread_bps,
                    obi_5=assessment.obi_5,
                    bid_depth_5_cny=assessment.bid_depth_5_cny,
                    ask_depth_5_cny=assessment.ask_depth_5_cny,
                    same_side_depth_5_cny=assessment.same_side_depth_5_cny,
                    order_to_depth_ratio=assessment.order_to_depth_ratio,
                    is_suspended=assessment.is_suspended,
                    is_st=assessment.is_st,
                    is_limit_up_blocked=assessment.is_limit_up_blocked,
                    is_limit_down_blocked=assessment.is_limit_down_blocked,
                    is_one_word_limit=assessment.is_one_word_limit,
                    reasons=assessment.reasons + extra_reasons,
                    near_up_limit_warning=assessment.near_up_limit_warning,
                    etf_nav_premium_rate=assessment.etf_nav_premium_rate,
                    etf_nav_premium_warning=assessment.etf_nav_premium_warning,
                    gap_below_stop_loss_warning=assessment.gap_below_stop_loss_warning,
                )
            results.append(
                PreOpenCheckItemView(
                    instrument_id=meta.instrument_id,
                    ts_code=sym,
                    name=meta.name,
                    side=req_item.side,
                    planned_order_cny=req_item.planned_order_cny,
                    pre_close=ref.pre_close
                    or (quote.pre_close if quote is not None else None),
                    open_price=(
                        auction.open_price
                        if auction is not None and auction.open_price is not None
                        else (quote.open_price if quote is not None else None)
                    ),
                    last_price=quote.last_price if quote is not None else None,
                    atr_20=ref.atr_20,
                    adv_20_shares=ref.adv_20_shares,
                    assessment=assessment,
                    overnight_minefields=item_minefields,
                )
            )

        exec_n = sum(1 for r in results if r.assessment.verdict == "executable")
        chase_n = sum(1 for r in results if r.assessment.verdict == "chase_warning")
        tight_n = sum(1 for r in results if r.assessment.verdict == "tight_liquidity")
        blocked_n = sum(
            1 for r in results if r.assessment.verdict == "halted_or_limit_blocked"
        )
        freshness: ApiIntradayFreshness = (
            quote_freshness
            if full_quotes
            else (
                "degraded_daily_fallback"
                if degraded_notes
                else "intraday_live_ephemeral"
            )
        )
        return PreOpenCheckView(
            as_of_date=as_of_date,
            account_id=account_id,
            freshness_semantics=freshness,
            market_session=gate.market_session,
            short_circuited=False,
            short_circuit_reason=None,
            fetched_at=now_cst,
            degraded_reason="; ".join(degraded_notes) if degraded_notes else None,
            executable_count=exec_n,
            chase_warning_count=chase_n,
            tight_liquidity_count=tight_n,
            blocked_count=blocked_n,
            items=tuple(results),
            wave4_status=overnight.wave4_status,
            wave4_ready_datasets=overnight.wave4_ready_datasets,
            wave4_pending_datasets=overnight.wave4_pending_datasets,
            signal_package_date=overnight.signal_package_date,
            signal_package_lake_generation_id=(
                overnight.signal_package_lake_generation_id
            ),
            current_lake_generation_id=overnight.current_lake_generation_id,
            cross_market_overnight_alerts=overnight.cross_market_alerts,
        )


PreOpenPlanCheckService = PreOpenCheckQueryService
