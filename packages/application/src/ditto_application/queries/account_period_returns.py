"""Calculate money and time weighted returns from one immutable account stream."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ditto_data.services.lake_market_lookup import latest_series_value_on_or_before
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import ReferenceReaderPort
from ditto_portfolio.account_ledger import AccountDefinition, AccountEvent
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_portfolio.account_returns import (
    ExternalFlowKind,
    ValuationObservation,
    compute_return_series,
    compute_xirr_rate,
)
from ditto_portfolio.ledger_capital import CapitalChange

from ditto_application.queries.published_valuation import CalendarCloseSeries

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class PeriodReturnResult:
    """Linked TWR, MWR/XIRR, and exact calendar-aware valuation coverage."""

    twr_rate: float | None
    mwr_xirr_rate: float | None
    opening_valuation_complete: bool
    ending_valuation_complete: bool
    daily_valuation_complete: bool
    missing_quote_dates: tuple[date, ...] = ()


@dataclass(frozen=True, slots=True)
class PeriodReturnInputs:
    account: AccountDefinition
    visible: tuple[AccountEvent, ...]
    changes: Sequence[CapitalChange]
    raw_closes: Mapping[int, Sequence[tuple[date, Decimal]]]
    start_date: date
    end_date: date
    opening_equity: Decimal
    ending_equity: Decimal
    rebuilder: AccountLedgerRebuilder
    valuation_series: CalendarCloseSeries | None = None
    valuation_end_date: date | None = None
    opening_valuation_complete: bool | None = None
    ending_valuation_complete: bool | None = None


def prices_on_day(
    raw_closes: Mapping[int, Sequence[tuple[date, Decimal]]],
    target: date,
) -> dict[InstrumentId, Decimal]:
    return {
        InstrumentId(iid): px
        for iid, pts in raw_closes.items()
        if (px := latest_series_value_on_or_before(pts, target)) is not None
    }


def compute_period_xirr_rate(
    *,
    changes: Sequence[CapitalChange],
    start_date: date,
    end_date: date,
    opening_equity: Decimal,
    ending_equity: Decimal,
) -> float | None:
    """Compute annualized MWR/XIRR (0..1) over ``[start_date, end_date]``."""
    prior_day = start_date - timedelta(days=1)
    flows: list[tuple[date, Decimal]] = []
    if opening_equity > _ZERO:
        flows.append((prior_day, -opening_equity))
    flows.extend((date.fromisoformat(c.flow.on_date), -c.signed_value) for c in changes)
    if ending_equity > _ZERO:
        flows.append((end_date, ending_equity))
    xirr_dec = compute_xirr_rate(flows)
    return float(xirr_dec) if xirr_dec is not None else None


def period_returns_with_status(
    reference_store: ReferenceReaderPort,
    inputs: PeriodReturnInputs,
) -> PeriodReturnResult:
    if not inputs.visible:
        return PeriodReturnResult(
            twr_rate=None,
            mwr_xirr_rate=None,
            opening_valuation_complete=True,
            ending_valuation_complete=True,
            daily_valuation_complete=True,
        )
    changes = inputs.changes
    s_iso = inputs.start_date.isoformat()
    e_iso = inputs.end_date.isoformat()
    prior_day = inputs.start_date - timedelta(days=1)

    # When opening_equity == 0 on prior_day and OPENING_CASH occurs on start_date,
    # seed prior_day's base observation with that OPENING_CASH so Day-1 trading
    # P&L is linked into TWR rather than silently dropped.
    day1_opening_cash = sum(
        (c.signed_value for c in changes if c.flow.on_date == s_iso and c.opening),
        _ZERO,
    )
    seed_day1 = (
        inputs.opening_equity == _ZERO
        and day1_opening_cash > _ZERO
        and (inputs.opening_valuation_complete is not False)
    )
    flows = tuple(
        c.flow
        for c in changes
        if not (seed_day1 and c.opening and c.flow.on_date == s_iso)
    )

    cal_days = reference_store.list_trading_days(inputs.start_date, inputs.end_date)
    ev_days = {
        date.fromisoformat(ev.trade_date)
        for ev in inputs.visible
        if s_iso <= ev.trade_date <= e_iso
    }
    obs_days = sorted({prior_day, *cal_days, *ev_days, inputs.end_date})
    held_iids = sorted(
        {int(ev.instrument_id) for ev in inputs.visible if ev.instrument_id is not None}
    )
    valuations: list[ValuationObservation] = []
    missing_dates: list[date] = []
    opening_complete = (
        inputs.opening_valuation_complete
        if inputs.opening_valuation_complete is not None
        else True
    )
    ending_complete = (
        inputs.ending_valuation_complete
        if inputs.ending_valuation_complete is not None
        else True
    )
    for d in obs_days:
        if d == prior_day and seed_day1:
            val = day1_opening_cash
            if inputs.opening_valuation_complete is None:
                opening_complete = True
        else:
            px_day = (
                inputs.valuation_end_date
                if (d == inputs.end_date and inputs.valuation_end_date is not None)
                else d
            )
            if inputs.valuation_series is not None:
                res = inputs.valuation_series.prices_on(
                    px_day,
                    instrument_ids=held_iids,
                    include_reference=False,
                )
                day_prices = res.priced_map
            else:
                day_prices = prices_on_day(inputs.raw_closes, px_day)
            snap = inputs.rebuilder.rebuild(
                account=inputs.account,
                events=inputs.visible,
                as_of=d.isoformat(),
                valuation_prices=day_prices,
            )
            if d == prior_day and inputs.opening_valuation_complete is None:
                opening_complete = snap.valuation_complete
            if d == inputs.end_date and inputs.ending_valuation_complete is None:
                ending_complete = snap.valuation_complete
            if not snap.valuation_complete:
                missing_dates.append(d)
                continue
            val = snap.total_value
        valuations.append(ValuationObservation(on_date=d.isoformat(), total_value=val))

    daily_complete = len(missing_dates) == 0
    mwr_xirr_rate = (
        compute_period_xirr_rate(
            changes=changes,
            start_date=inputs.start_date,
            end_date=inputs.end_date,
            opening_equity=inputs.opening_equity,
            ending_equity=inputs.ending_equity,
        )
        if (opening_complete and ending_complete)
        else None
    )
    if not daily_complete or any(
        flow.kind is ExternalFlowKind.SECURITY_TRANSFER for flow in flows
    ):
        return PeriodReturnResult(
            twr_rate=None,
            mwr_xirr_rate=mwr_xirr_rate,
            opening_valuation_complete=opening_complete,
            ending_valuation_complete=ending_complete,
            daily_valuation_complete=daily_complete,
            missing_quote_dates=tuple(missing_dates),
        )

    series = compute_return_series(
        observations=tuple(valuations),
        flows=flows,
    )
    # Fail closed: only return linked TWR when the entire range is one
    # unbroken known segment (never mask a failed segment with another).
    twr_rate = (
        float(series.segments[0].linked_return)
        if len(series.segments) == 1 and series.segments[0].linked_return is not None
        else None
    )
    return PeriodReturnResult(
        twr_rate=twr_rate,
        mwr_xirr_rate=mwr_xirr_rate,
        opening_valuation_complete=opening_complete,
        ending_valuation_complete=ending_complete,
        daily_valuation_complete=daily_complete,
        missing_quote_dates=(),
    )


def period_returns(
    reference_store: ReferenceReaderPort,
    inputs: PeriodReturnInputs,
) -> tuple[float | None, float | None]:
    result = period_returns_with_status(reference_store, inputs)
    return result.twr_rate, result.mwr_xirr_rate
