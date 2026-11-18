"""Current PIT ETF reference and PAPER ledger facts for fixed-target handoff."""

from __future__ import annotations

from ditto_data.services.canonical_data import CanonicalDataService
from ditto_portfolio.account_ledger import ledger_hash

from ditto_application.etf_paper_contracts import (
    ETFPaperHandoffFacts,
    ETFPaperHandoffRequest,
)
from ditto_application.exceptions import AppProcessError
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.published_paper_inputs import PublishedPaperInputs


class PublishedETFPaperHandoffFacts:
    """Value the PAPER ledger using the same fixed execution marks as backtests."""

    def __init__(
        self, *, canonical: CanonicalDataService, ledger: AccountLedgerQuery
    ) -> None:
        self._canonical = canonical
        self._ledger = ledger

    def resolve(self, request: ETFPaperHandoffRequest) -> ETFPaperHandoffFacts:
        """Check forward freshness and the separately fixed ledger cutoff."""
        inputs = PublishedPaperInputs(
            self._canonical,
            request.data_version_id,
            day=request.signal_date,
            cutoff=request.knowledge_cutoff,
        )
        unavailable: dict[int, tuple[str, ...]] = {}
        investable: set[int] = set()
        for iid in inputs.instrument_ids():
            try:
                inputs.rules(iid)
                if inputs.market(iid).is_suspended:
                    raise AppProcessError("instrument is suspended")
            except (AppProcessError, ValueError) as error:
                unavailable[iid] = (str(error),)
            else:
                investable.add(iid)
        account = self._ledger.get_paper(
            account_id=request.account_id,
            as_of=request.signal_date,
            valuation_prices=inputs.prices(),
            recorded_through=request.ledger_cutoff or request.knowledge_cutoff,
        )
        if not account.snapshot.valuation_complete or account.snapshot.total_value <= 0:
            raise AppProcessError("Paper account valuation is incomplete")
        inputs.assert_usable()
        return ETFPaperHandoffFacts(
            signal_date=request.signal_date,
            knowledge_cutoff=request.knowledge_cutoff,
            data_version_id=inputs.data_version_id,
            current_positions={
                int(position.instrument_id): float(
                    position.market_value / account.snapshot.total_value
                )
                for position in account.snapshot.positions
            },
            investable_instrument_ids=frozenset(investable),
            signal_ledger_hash=ledger_hash(account.events),
            next_trading_day=inputs.settlement_date(1),
            unavailable_reasons=unavailable,
            tickers={iid: inputs.ticker(iid) for iid in inputs.instrument_ids()},
        )
