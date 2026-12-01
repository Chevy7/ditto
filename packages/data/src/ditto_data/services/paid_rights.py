"""Issuer terms for successful, separately paid stock rights issues."""

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from importlib.resources import files
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from ditto_data.config.data_source import IssuerNotice


class PaidRightsIssue(BaseModel):
    """Separate terms visible at the offer, ex-rights and listing boundaries."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    instrument_id: int = Field(gt=0)
    source_ticker: str = Field(pattern=r"^[0-9]{6}\.(?:SH|SZ|BJ)$")
    offer: IssuerNotice
    outcome: IssuerNotice
    listing: IssuerNotice
    record_date: date
    payment_date: date
    ex_date: date
    sellable_on: date
    subscription_price: Decimal = Field(gt=0, decimal_places=2)
    share_ratio: Decimal = Field(gt=0)
    shares_before: int = Field(gt=0)
    issued_shares: int = Field(gt=0)

    @model_validator(mode="after")
    def _validate_timing_and_share_count(self) -> Self:
        if not (
            self.offer.notice_date
            < self.record_date
            < self.payment_date
            < self.outcome.notice_date
            <= self.ex_date
            <= self.listing.notice_date
            < self.sellable_on
        ):
            raise ValueError("paid rights notices are out of order")
        if self.issued_shares > self.shares_before * self.share_ratio:
            raise ValueError("issued rights exceed disclosed quotas")
        return self

    @property
    def notices(self) -> tuple[IssuerNotice, ...]:
        """Return the three original documents in market-event order."""
        return self.offer, self.outcome, self.listing

    @property
    def identity(self) -> str:
        """Identify an offering by its symbol and ex-rights date."""
        return f"{self.source_ticker}:{self.ex_date}"

    def verify_at(self, cutoff: datetime) -> bool:
        """Authenticate all three originals under the frozen receipt cutoff."""
        if cutoff.utcoffset() is None:
            raise ValueError("paid rights cutoff requires a timezone")
        if any(current.observed_at > cutoff for current in self.notices):
            return False
        for current in self.notices:
            current.verify_notice()
        return True

    def preparation_references(self, cutoff: datetime) -> tuple[str, ...]:
        """Change cache identity when a new original or full ruling becomes usable."""
        visible = tuple(
            current.source_snapshot_id
            for current in self.notices
            if current.observed_at <= cutoff
        )
        if len(visible) == len(self.notices):
            return (*visible, self.model_dump_json())
        return visible

    def reference_price(self, previous_close: float) -> Decimal:
        """Price the exchange reference using actual market-wide allotment."""
        prior = Decimal(str(previous_close))
        amount = (
            prior * self.shares_before + self.subscription_price * self.issued_shares
        )
        return (amount / (self.shares_before + self.issued_shares)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )


def retained_paid_rights() -> tuple[PaidRightsIssue, ...]:
    """Read reviewed normalized facts backed by bundled issuer originals."""
    source = files("ditto_data.services").joinpath("paid_rights.json").read_bytes()
    issues = TypeAdapter(tuple[PaidRightsIssue, ...]).validate_json(source)
    if len({issue.identity for issue in issues}) != len(issues):
        raise ValueError("duplicate retained paid rights identity")
    return issues
