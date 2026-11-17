"""Exact published signal-day and execution-day facts for ETF Paper fills."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from ditto_data.services.canonical_data import CanonicalDataService
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import ledger_hash
from ditto_portfolio.account_projection import PortfolioPositionSnapshot

from ditto_application.etf_paper_contracts import (
    ETFPaperExecutionRequest,
    ETFPaperOrderFacts,
)
from ditto_application.exceptions import AppProcessError
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.published_paper_inputs import PublishedPaperInputs


class PublishedETFPaperExecutionFacts:
    """Value and execute from two explicitly fixed publications and the PAPER ledger."""

    def __init__(
        self, *, canonical: CanonicalDataService, ledger: AccountLedgerQuery
    ) -> None:
        self._canonical = canonical
        self._ledger = ledger

    def assert_usable(self, data_version_ids: tuple[str, ...]) -> None:
        """Recheck both versions immediately before a new execution is submitted."""
        for identity in data_version_ids:
            self._canonical.assert_usable(identity)

    def resolve(
        self,
        request: ETFPaperExecutionRequest,
        *,
        instrument_id: int,
        signal_data_version_id: str,
        signal_cutoff: datetime,
        valuation_cutoff: datetime,
    ) -> ETFPaperOrderFacts:
        """The signal ledger and valuation retain their separately declared cutoffs."""
        signal = PublishedPaperInputs(
            self._canonical,
            signal_data_version_id,
            day=request.signal_date,
            cutoff=valuation_cutoff,
        )
        execution = PublishedPaperInputs(
            self._canonical,
            request.data_version_id,
            day=request.intended_trade_date,
            cutoff=request.execution_cutoff,
        )
        signal_prices = signal.prices()
        signal_account = self._ledger.get_paper(
            account_id=request.account_id,
            as_of=request.signal_date,
            valuation_prices=signal_prices,
            recorded_through=signal_cutoff,
        )
        if (
            not signal_account.snapshot.valuation_complete
            or signal_account.snapshot.total_value <= 0
            or InstrumentId(instrument_id) not in signal_prices
        ):
            raise AppProcessError("ETF signal account valuation is incomplete")
        market = execution.market(instrument_id)
        if market.is_suspended:
            raise AppProcessError("ETF execution instrument is suspended")
        execution_rules = execution.rules(instrument_id)
        execution_account = self._ledger.get_paper(
            account_id=request.account_id,
            as_of=request.intended_trade_date,
            recorded_through=request.execution_cutoff,
        )
        signal_position = _position(signal_account.snapshot.positions, instrument_id)
        execution_position = _position(
            execution_account.snapshot.positions, instrument_id
        )
        facts = ETFPaperOrderFacts(
            signal_nav=float(signal_account.snapshot.total_value),
            signal_cash_available=float(signal_account.snapshot.cash.available),
            signal_current_quantity=_whole(signal_position[0]),
            signal_available_quantity=_whole(signal_position[1]),
            signal_reference_price=float(signal_prices[InstrumentId(instrument_id)]),
            signal_rules=signal.rules(instrument_id),
            signal_ledger_hash=ledger_hash(signal_account.events),
            execution_cash_available=float(execution_account.snapshot.cash.available),
            execution_position_quantity=_whole(execution_position[0]),
            execution_available_quantity=_whole(execution_position[1]),
            execution_rules=execution_rules,
            execution_market=market,
            settlement_date=execution.settlement_date(execution_rules.settlement_cycle),
            execution_ledger_hash=execution_account.ledger_revision.ledger_hash,
        )
        self.assert_usable((signal.data_version_id, execution.data_version_id))
        return facts


def _position(
    positions: Sequence[PortfolioPositionSnapshot], instrument_id: int
) -> tuple[Decimal, Decimal]:
    for item in positions:
        if int(item.instrument_id) == instrument_id:
            return item.quantity, item.available_quantity
    return Decimal(0), Decimal(0)


def _whole(value: Decimal) -> int:
    result = int(value)
    if value != result or result < 0:
        raise AppProcessError("ETF Paper position quantity is invalid")
    return result
