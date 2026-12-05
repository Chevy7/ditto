"""Verified stock reads pinned to one market publication and cutoff."""

from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.errors.integrity import AdjustmentFactorMissingError
from ditto_data.provider import BarQuery
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_data.services.market_adjustment import adjust_retained_bars
from ditto_data.services.market_types import AdjType

from ditto_application.exceptions import AppProcessError
from ditto_application.published_history import (
    STOCK_FACTOR_VERSIONS,
    open_trading_schedule,
    visible_daily_facts,
    visible_stock_factor_versions,
)


@dataclass(frozen=True)
class CanonicalStockMarket:
    """One immutable stock publication bound to the consumer's time."""

    service: CanonicalDataService
    publication: BoundPublication
    cutoff: datetime

    @classmethod
    def bind(
        cls, service: CanonicalDataService, cutoff: datetime
    ) -> "CanonicalStockMarket":
        """Bind once and reject a release carrying later inputs."""
        publication = service.bind(scope_key="csi_a_share")
        if (
            cutoff.utcoffset() is None
            or publication.manifest.inputs.source_cutoff > cutoff
        ):
            raise ValueError("stock publication is not visible at the requested cutoff")
        return cls(service, publication, cutoff)

    def read(self, dataset: str, query: CanonicalRead) -> pl.DataFrame:
        """Read raw standard rows from the bound publication."""
        return self.service.read(self.publication, dataset, query)

    def source_observations(self) -> dict[str, datetime]:
        """Return verified receipts bound to this publication."""
        records = self.publication.manifest.inputs.context.get("sources")
        if not isinstance(records, list):
            raise ValueError("canonical stock source evidence is missing")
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

    def prices(self, query: CanonicalRead) -> pl.DataFrame:
        """Enforce the market close and publication clocks on price rows."""
        return visible_daily_facts(self.read("stock_daily", query), self.cutoff)

    def factors(self, query: CanonicalRead) -> pl.DataFrame:
        """Read the latest qualified adjustment factor for each key."""
        return visible_stock_factor_versions(
            self.read(STOCK_FACTOR_VERSIONS, query),
            knowledge_date=self.cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date(),
            publication_cutoff=self.cutoff,
            inclusive=True,
        )

    def dates(self, first: date, last: date) -> pl.DataFrame:
        """Read the bound market calendar including closed days."""
        return self.read("calendar", CanonicalRead(start=first, end=last))

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        """Return open sessions from the pinned calendar."""
        return open_trading_schedule(
            self.dates(date.fromisoformat(start), date.fromisoformat(end)), start, end
        )

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        """Read the same raw and adjusted rows for a stock selection request."""
        if query.dataset_id not in (None, "stock_daily") or query.with_execution_state:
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
            prices = self.prices(window)
            if prices.is_empty() or query.adj == "none":
                return prices
            factors = self.factors(window).rename({"available_at": "availability_time"})
            return adjust_retained_bars(
                prices, factors, adj=AdjType(query.adj), asof=None
            )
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
