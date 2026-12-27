"""Isolated A-share T+1 intraday TCA query over Manual ledger & Tier-2.5 cache."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from ditto_analysis.intraday import (
    IntradayBar,
    IntradayTcaTradeInput,
    IntradayTradeMarketData,
    PeriodIntradayTcaReport,
    aggregate_period_intraday_tca,
    compute_session_volume_profile,
    compute_trade_intraday_tca,
)
from ditto_data.errors import SourceFetchError
from ditto_data.intraday_cache import IntradayBarCacheStore, IntradayTickCacheStore
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_portfolio.account_ledger import (
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
)
from ditto_portfolio.account_projection import dated_business_events

from ditto_application.exceptions import AppQueryError
from ditto_application.queries.intraday.session import (
    ApiIntradayFreshness,
    bars_df_to_domain,
    default_cst_now,
    read_day_ohlc_from_lake,
    ticks_df_to_domain,
    to_cst,
)

__all__ = ["IntradayTcaQueryService", "IntradayTcaView"]


@dataclass(frozen=True, slots=True)
class IntradayTcaView:
    """Response DTO for ``GET /api/v1/portfolio/review/intraday-tca``."""

    account_id: str
    start_date: date
    end_date: date
    as_of_date: date | None
    freshness_semantics: ApiIntradayFreshness
    generated_at: datetime
    degraded_trade_count: int
    report: PeriodIntradayTcaReport


def _effective_business_type(event: AccountEvent) -> AccountEventType:
    if (
        event.event_type is AccountEventType.CORRECTION
        and event.replacement_event_type is not None
    ):
        return event.replacement_event_type
    return event.event_type


def _compute_bar_typical_vwap(bars: tuple[IntradayBar, ...]) -> float | None:
    cum_pv = 0.0
    cum_v = 0.0
    for b in bars:
        if b.volume > 0.0:
            tp = (b.high + b.low + b.close) / 3.0
            cum_pv += tp * b.volume
            cum_v += b.volume
    return (cum_pv / cum_v) if cum_v > 0.0 else None


_QTY_EPS = 1e-9


def _resolve_event_risk_1r(
    ev: AccountEvent,
    *,
    eff_type: AccountEventType,
    px: float,
    qty: float,
) -> float | None:
    if ev.risk_1r is not None and float(ev.risk_1r) > 0.0:
        return float(ev.risk_1r)
    if (
        eff_type is AccountEventType.BUY
        and ev.planned_stop is not None
        and float(ev.planned_stop) > 0.0
        and px > float(ev.planned_stop)
    ):
        return (px - float(ev.planned_stop)) * qty
    return None


def _match_fifo_sell_lots(
    *,
    lots: list[dict[str, float | str | None]],
    qty: float,
    price: float,
    costs: float,
    buy_pnl_accum: dict[str, float],
    buy_matched_qty: dict[str, float],
) -> tuple[bool, float, float]:
    rem_sell = qty
    sell_realized_pnl = 0.0
    sell_risk_1r_accum = 0.0
    matched_any = False
    while rem_sell > _QTY_EPS and lots:
        lot = lots[0]
        lot_rem = float(lot["remaining"] or 0.0)
        take = min(rem_sell, lot_rem)
        if take <= _QTY_EPS:
            lots.pop(0)
            continue
        matched_any = True
        lot_orig = float(lot["orig_qty"] or take)
        buy_px = float(lot["price"] or 0.0)
        buy_cost_share = float(lot["costs"] or 0.0) * (take / lot_orig)
        sell_cost_share = costs * (take / qty)
        leg_pnl = (price - buy_px) * take - buy_cost_share - sell_cost_share
        sell_realized_pnl += leg_pnl

        lot_eid = str(lot["event_id"])
        buy_pnl_accum[lot_eid] = buy_pnl_accum.get(lot_eid, 0.0) + leg_pnl
        buy_matched_qty[lot_eid] = buy_matched_qty.get(lot_eid, 0.0) + take
        lot_r = lot["risk_1r"]
        if isinstance(lot_r, float) and lot_r > 0.0:
            sell_risk_1r_accum += lot_r * (take / lot_orig)

        rem_sell -= take
        lot["remaining"] = lot_rem - take
        if float(lot["remaining"] or 0.0) <= _QTY_EPS:
            lots.pop(0)
    return matched_any, sell_realized_pnl, sell_risk_1r_accum


def _finalize_buy_outcomes(
    *,
    buy_matched_qty: dict[str, float],
    buy_pnl_accum: dict[str, float],
    buy_orig_qty: dict[str, float],
    buy_risk_1r: dict[str, float | None],
    outcomes: dict[str, tuple[float | None, bool | None]],
) -> None:
    for eid, matched_q in buy_matched_qty.items():
        if matched_q <= _QTY_EPS:
            continue
        pnl = buy_pnl_accum.get(eid, 0.0)
        orig_q = buy_orig_qty.get(eid, matched_q)
        r1 = buy_risk_1r.get(eid)
        scaled_r1 = (
            r1 * (matched_q / orig_q)
            if r1 is not None and r1 > 0.0 and orig_q > 0.0
            else None
        )
        outcomes[eid] = (
            pnl / scaled_r1 if scaled_r1 is not None and scaled_r1 > 0.0 else None,
            pnl > 0.0,
        )


class IntradayTcaQueryService:
    """Link Manual ledger fills with Tier-2.5 ticks/5m bars and Tier-1 pre_close."""

    def __init__(
        self,
        *,
        account_journal: AccountEventJournalPort,
        bar_store: IntradayBarCacheStore,
        tick_store: IntradayTickCacheStore,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
        cst_clock: Callable[[], datetime] = default_cst_now,
    ) -> None:
        self._journal = account_journal
        self._bar_store = bar_store
        self._tick_store = tick_store
        self._store = reference_store
        self._lake = lake_query
        self._cst_clock = cst_clock

    def _collect_effective_trades_and_outcomes(
        self,
        *,
        account_id: str,
        start_date: date,
        effective_end: date,
        as_of_date: date | None,
        recorded_through: datetime | None,
    ) -> tuple[
        list[tuple[AccountEvent, int, Literal["buy", "sell"], date]],
        dict[str, tuple[float | None, bool | None]],
    ]:
        """Collect period fills and FIFO closed (realized_r, is_winner) outcomes."""
        raw_events = self._journal.list_events(account_id)
        collected: list[tuple[AccountEvent, int, Literal["buy", "sell"], date]] = []
        open_lots: dict[int, list[dict[str, float | str | None]]] = {}
        buy_pnl_accum: dict[str, float] = {}
        buy_matched_qty: dict[str, float] = {}
        buy_orig_qty: dict[str, float] = {}
        buy_risk_1r: dict[str, float | None] = {}
        outcomes: dict[str, tuple[float | None, bool | None]] = {}

        visible = (
            event
            for event in raw_events
            if (
                event.recorded_at <= recorded_through
                if recorded_through is not None
                else as_of_date is None
                or to_cst(event.recorded_at).date() <= as_of_date
            )
        )
        for day, ev in dated_business_events(
            visible, through=effective_end.isoformat()
        ):
            eff_type = _effective_business_type(ev)
            if eff_type not in (AccountEventType.BUY, AccountEventType.SELL):
                continue
            if ev.instrument_id is None or ev.quantity <= 0 or ev.price <= 0:
                continue
            td = date.fromisoformat(day)
            iid = int(ev.instrument_id)
            qty = float(ev.quantity)
            px = float(ev.price)
            costs = max(0.0, float(ev.fees)) + max(0.0, float(ev.tax))
            ev_risk_1r = _resolve_event_risk_1r(ev, eff_type=eff_type, px=px, qty=qty)
            if eff_type is AccountEventType.BUY:
                open_lots.setdefault(iid, []).append(
                    {
                        "event_id": ev.event_id,
                        "remaining": qty,
                        "orig_qty": qty,
                        "price": px,
                        "costs": costs,
                        "risk_1r": ev_risk_1r,
                    }
                )
                buy_orig_qty[ev.event_id] = qty
                buy_risk_1r[ev.event_id] = ev_risk_1r
                if td >= start_date:
                    collected.append((ev, iid, "buy", td))
            else:
                matched_any, sell_pnl, sell_r = _match_fifo_sell_lots(
                    lots=open_lots.get(iid, []),
                    qty=qty,
                    price=px,
                    costs=costs,
                    buy_pnl_accum=buy_pnl_accum,
                    buy_matched_qty=buy_matched_qty,
                )
                if matched_any:
                    denom_r = (
                        ev_risk_1r
                        if ev_risk_1r is not None
                        else (sell_r if sell_r > 0.0 else None)
                    )
                    outcomes[ev.event_id] = (
                        sell_pnl / denom_r if denom_r is not None else None,
                        sell_pnl > 0.0,
                    )
                if td >= start_date:
                    collected.append((ev, iid, "sell", td))

        _finalize_buy_outcomes(
            buy_matched_qty=buy_matched_qty,
            buy_pnl_accum=buy_pnl_accum,
            buy_orig_qty=buy_orig_qty,
            buy_risk_1r=buy_risk_1r,
            outcomes=outcomes,
        )
        return collected, outcomes

    def get_period_tca(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        as_of_date: date | None = None,
        recorded_through: datetime | None = None,
        bootstrap_iters: int = 1000,
        seed: int = 42,
    ) -> IntradayTcaView:
        """Compute period dual-caliber TCA without ever imputing missing executed_at."""
        if end_date < start_date:
            raise AppQueryError(
                "end_date cannot precede start_date",
                code="INTRADAY_TCA_DATE_RANGE_INVALID",
            )
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppQueryError(
                f"Account {account_id!r} not found",
                code="ACCOUNT_NOT_FOUND",
            )

        effective_end = (
            min(end_date, as_of_date) if as_of_date is not None else end_date
        )
        now_cst = to_cst(self._cst_clock())
        trade_events, trade_outcomes = self._collect_effective_trades_and_outcomes(
            account_id=account_id,
            start_date=start_date,
            effective_end=effective_end,
            as_of_date=as_of_date,
            recorded_through=recorded_through,
        )

        meta_cache: dict[int, InstrumentMasterRow | None] = {}
        day_market_cache: dict[tuple[int, date], IntradayTradeMarketData] = {}
        degraded_count = 0

        tca_results = []
        for ev, iid, side, td in trade_events:
            if iid not in meta_cache:
                meta_cache[iid] = self._store.get_instrument(iid)
            meta = meta_cache[iid]
            ts_code = meta.vendor_code if meta is not None else str(iid)
            name = meta.name if meta is not None else ts_code
            asset_class = meta.asset_class if meta is not None else "stock"

            key = (iid, td)
            if key not in day_market_cache:
                day_market_cache[key] = self._load_day_market_data(
                    instrument_id=iid,
                    ticker=ts_code,
                    asset_class=asset_class,
                    trade_date=td,
                    today_cst=now_cst.date(),
                )
            market_data = day_market_cache[key]
            if market_data.day_vwap is None:
                degraded_count += 1

            # CRITICAL: pass ev.executed_at verbatim; NEVER impute from recorded_at!
            realized_r, is_winner = trade_outcomes.get(ev.event_id, (None, None))
            trade_input = IntradayTcaTradeInput(
                trade_id=ev.event_id,
                instrument_id=iid,
                ticker=ts_code,
                name=name,
                trade_date=td,
                side=side,
                quantity=float(ev.quantity),
                fill_price=float(ev.price),
                fees=float(ev.fees),
                tax=float(ev.tax),
                executed_at=ev.executed_at,
                risk_1r=float(ev.risk_1r) if ev.risk_1r is not None else None,
                realized_r=realized_r,
                is_winner=is_winner,
            )
            tca_results.append(compute_trade_intraday_tca(trade_input, market_data))

        report = aggregate_period_intraday_tca(
            tca_results,
            bootstrap_iters=bootstrap_iters,
            seed=seed,
        )
        return IntradayTcaView(
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            as_of_date=as_of_date,
            freshness_semantics="intraday_cached_non_pit",
            generated_at=now_cst,
            degraded_trade_count=degraded_count,
            report=report,
        )

    def _load_day_market_data(
        self,
        *,
        instrument_id: int,
        ticker: str,
        asset_class: str,
        trade_date: date,
        today_cst: date,
    ) -> IntradayTradeMarketData:
        pre_close, lake_open, lake_high, lake_low, lake_close = read_day_ohlc_from_lake(
            self._lake,
            instrument_id=instrument_id,
            asset_class=asset_class,
            trade_date=trade_date,
        )
        ref_price = lake_close or pre_close

        day_vwap: float | None = None
        vwap_caliber: Literal["tick_exact", "bar_5m_typical", "unavailable"] = (
            "unavailable"
        )
        val_price: float | None = None
        vah_price: float | None = None
        tick_open: float | None = None
        tick_high: float | None = None
        tick_low: float | None = None

        if trade_date <= today_cst:
            try:
                ticks_df = self._tick_store.get_ticks(
                    instrument_id,
                    ticker,
                    trade_date,
                    asset_class=asset_class,
                    ref_price=ref_price,
                )
                ticks = ticks_df_to_domain(ticks_df)
                if ticks:
                    profile = compute_session_volume_profile(
                        ticks,
                        trade_date=trade_date,
                        num_bins=32,
                    )
                    day_vwap = profile.tick_vwap
                    if day_vwap is not None:
                        vwap_caliber = "tick_exact"
                    val_price = profile.val_price
                    vah_price = profile.vah_price
                    ordered_ticks = sorted(
                        ticks, key=lambda t: (t.time_minutes, t.time_label)
                    )
                    tick_open = ordered_ticks[0].price
                    tick_high = max(t.price for t in ordered_ticks)
                    tick_low = min(t.price for t in ordered_ticks)
            except (SourceFetchError, ValueError):
                pass

        day_bars_5m: tuple[IntradayBar, ...] = ()
        if trade_date <= today_cst:
            try:
                bars_resp = self._bar_store.get_bars(
                    instrument_id=instrument_id,
                    symbol=ticker,
                    period="5m",
                    adjustment="none",
                    as_of_date=trade_date,
                    refresh=True,
                )
                all_bars = bars_df_to_domain(bars_resp.bars)
                day_bars_5m = tuple(b for b in all_bars if b.trade_date == trade_date)
            except SourceFetchError:
                day_bars_5m = ()

        if day_vwap is None and day_bars_5m:
            bar_vwap = _compute_bar_typical_vwap(day_bars_5m)
            if bar_vwap is not None:
                day_vwap = bar_vwap
                vwap_caliber = "bar_5m_typical"

        open_price = (
            lake_open or tick_open or (day_bars_5m[0].open if day_bars_5m else None)
        )
        day_high = (
            lake_high
            or tick_high
            or (max(b.high for b in day_bars_5m) if day_bars_5m else None)
        )
        day_low = (
            lake_low
            or tick_low
            or (min(b.low for b in day_bars_5m) if day_bars_5m else None)
        )

        return IntradayTradeMarketData(
            prev_close=pre_close,
            open_price=open_price,
            day_high=day_high,
            day_low=day_low,
            day_vwap=day_vwap,
            vwap_caliber=vwap_caliber,
            val_price=val_price,
            vah_price=vah_price,
            bars_5m=day_bars_5m,
        )
