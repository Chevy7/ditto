"""Verified market reads pinned to one canonical publication and cutoff."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

import polars as pl
from ditto_data.errors.integrity import AdjustmentFactorMissingError
from ditto_data.provider import BarQuery
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_data.services.market_adjustment import adjust_retained_bars
from ditto_data.services.market_status import etf_quote_history
from ditto_data.services.market_types import AdjType

from ditto_application.exceptions import AppProcessError
from ditto_application.published_history import (
    ETF_CHART_SCOPE,
    factor_dataset,
    open_trading_schedule,
    released_daily_facts,
    visible_daily_facts,
)


@dataclass(frozen=True)
class CanonicalMarket:
    """One immutable market publication bound to the consumer's time."""

    service: CanonicalDataService
    publication: BoundPublication
    cutoff: datetime
    asset_class: Literal["stock", "etf"]
    # Live display reads the sessions the release closed with. A decision leaves
    # it off and reads the knowledge clock.
    released: bool = False

    @classmethod
    def bind(
        cls,
        service: CanonicalDataService,
        cutoff: datetime,
        *,
        asset_class: Literal["stock", "etf"] = "stock",
        anchor: BoundPublication | None = None,
        released: bool = False,
    ) -> "CanonicalMarket":
        """Bind once and reject a release carrying later inputs."""
        if cutoff.utcoffset() is None:
            raise ValueError("market cutoff requires a timezone")
        scope = ETF_CHART_SCOPE if asset_class == "etf" else "csi_a_share"
        publication = anchor or (
            service.bind_workstation(scope_key=scope)
            if asset_class == "stock"
            else service.bind(scope_key=scope)
        )
        if publication.manifest.inputs.scope_key != scope:
            raise ValueError("market publication belongs to a different scope")
        if publication.manifest.inputs.source_cutoff > cutoff:
            retained = service.iter_usable_publications(
                scope, historical_valuation=False, exclude=publication.version_id
            )
            for earlier in retained:
                if earlier.manifest.inputs.source_cutoff <= cutoff:
                    return cls(service, earlier, cutoff, asset_class, released)
            raise ValueError(
                "market publication is not visible at the requested cutoff"
            )
        return cls(service, publication, cutoff, asset_class, released)

    def read(self, dataset: str, query: CanonicalRead) -> pl.DataFrame:
        """Read raw standard rows from the bound publication."""
        return self.service.read(self.publication, dataset, query)

    def source_observations(self) -> dict[str, datetime]:
        """Return verified receipts bound to this publication."""
        records = self.publication.manifest.inputs.context.get("sources")
        if not isinstance(records, list):
            raise ValueError("canonical market source evidence is missing")
        observed: dict[str, datetime] = {}
        for row in records:
            if not isinstance(row, dict) or not row.get("verified"):
                continue
            identity, receipt = row.get("snapshot_id"), row.get("received_at")
            if isinstance(identity, str) and isinstance(receipt, str):
                stamp = datetime.fromisoformat(receipt)
                if (
                    stamp.utcoffset() is not None
                    and stamp <= self.publication.manifest.inputs.source_cutoff
                ):
                    observed[identity] = max(stamp, observed.get(identity, stamp))
        return observed

    def _daily(self, dataset: str, query: CanonicalRead) -> pl.DataFrame:
        """Read one daily dataset under this reader's clock."""
        if not self.released:
            return visible_daily_facts(self.read(dataset, query), self.cutoff)
        # bind() has already proved the release was built no later than the cutoff.
        return released_daily_facts(
            self.read(dataset, query),
            self.publication.manifest.inputs.source_cutoff,
            cutoff=self.cutoff,
        )

    def prices(self, query: CanonicalRead) -> pl.DataFrame:
        """Enforce the market close and publication clocks on price rows."""
        prices = self._daily(f"{self.asset_class}_daily", query)
        return etf_quote_history(prices) if self.asset_class == "etf" else prices

    def factors(self, query: CanonicalRead) -> pl.DataFrame:
        """Read each key's latest adjustment factor, known at its own session."""
        return self._daily(factor_dataset(self.asset_class), query)

    def adjusted_prices(
        self, query: CanonicalRead, adjustment: AdjType
    ) -> pl.DataFrame:
        """Adjust quotes using the factors of the same publication."""
        prices = self.prices(query)
        if prices.is_empty() or adjustment == AdjType.NONE:
            return prices
        factors = self.factors(query)
        if self.asset_class == "etf":
            keys = ["instrument_id", "trade_date"]
            factors = factors.join(prices.select(keys), on=keys, how="semi")
        return adjust_retained_bars(prices, factors, adj=adjustment, asof=None)

    def dates(self, first: date, last: date) -> pl.DataFrame:
        """Read the bound market calendar including closed days."""
        return self.read("calendar", CanonicalRead(start=first, end=last))

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        """Return open sessions from the pinned calendar."""
        return open_trading_schedule(
            self.dates(date.fromisoformat(start), date.fromisoformat(end)), start, end
        )

    def require_price_sessions(
        self, prices: pl.DataFrame, first: date, last: date
    ) -> None:
        """Require a published price observation for each open session."""
        seen = {day.isoformat() for day in prices["trade_date"].unique()}
        schedule = self.get_schedule(first.isoformat(), last.isoformat())
        if set(schedule["trade_date"]) - seen:
            raise AppProcessError(
                "published selection prices omit an open session",
                details={"reason": "ASSEMBLY_SNAPSHOT_COVERAGE_MISSING"},
            )

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        """Read the same raw and adjusted rows for a stock selection request."""
        if self.released:
            # Selection decides with the knowledge clock, never the display one.
            raise ValueError("stock selection cannot read released sessions")
        if (
            self.asset_class != "stock"
            or query.dataset_id not in (None, "stock_daily")
            or query.with_execution_state
        ):
            raise ValueError("unsupported selection market dataset")
        mapping = self.publication.manifest.inputs.context.get("ticker_ids")
        if not isinstance(mapping, dict):
            raise ValueError("published stock ticker identities are missing")
        ids = tuple(
            iid
            for ticker in query.instruments
            if isinstance(iid := mapping.get(ticker), int)
        )
        window = CanonicalRead(
            start=date.fromisoformat(query.start),
            end=date.fromisoformat(min(query.end, query.asof or query.end)),
            instrument_ids=ids,
        )
        try:
            return self.adjusted_prices(window, AdjType(query.adj))
        except (AdjustmentFactorMissingError, ValueError) as exc:
            raise AppProcessError(
                "stock selection lacks verified market input for the requested window",
                details={
                    "reason": "ASSEMBLY_STOCK_MARKET_UNAVAILABLE",
                    "data_version_id": self.publication.version_id,
                    "start": query.start,
                    "end": query.end,
                },
            ) from exc
