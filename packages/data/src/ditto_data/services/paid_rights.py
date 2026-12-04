"""Issuer terms for successful, separately paid stock rights issues."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from importlib.resources import files
from typing import Self

import polars as pl
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from ditto_data.config.data_source import IssuerNotice, SuspendedStockReference

RETAINED_FUYAO_PREFIX = "snapshot:fuyao:adjustment_events:sha256:"


@dataclass(frozen=True, slots=True)
class RetainedPaidRightsSnapshot:
    """A verified market-wide event dump and its actual observation time."""

    checksum: str
    observed_at: datetime
    events: pl.DataFrame

    @property
    def source_snapshot_id(self) -> str:
        """Use the exact retained observation bytes as lineage."""
        return RETAINED_FUYAO_PREFIX + self.checksum


def matches_paid_rights_quote(
    close: float, reference: float, subscription_price: float, offered_ratio: float
) -> bool:
    """Verify the reference lies in the range of actual uptake, rounded to a tick."""
    previous, observed, price, offered = (
        Decimal(str(value))
        for value in (close, reference, subscription_price, offered_ratio)
    )
    if not all(
        value.is_finite() and value > 0
        for value in (previous, observed, price, offered)
    ):
        return False
    try:
        full_take_up = ((previous + price * offered) / (1 + offered)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except InvalidOperation:
        return False
    return observed != previous and min(previous, full_take_up) <= observed <= max(
        previous, full_take_up
    )


class PaidRightsIssue(BaseModel):
    """Separate terms visible at the offer, ex-rights and listing boundaries."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    instrument_id: int = Field(gt=0)
    source_ticker: str = Field(pattern=r"^[0-9]{6}\.(?:SH|SZ|BJ)$")
    offer: IssuerNotice
    outcome: IssuerNotice
    listing: IssuerNotice
    supplemental_outcome: IssuerNotice | None = None
    suspension_reference: SuspendedStockReference | None = None
    resumed_on: date | None = None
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
        if self.supplemental_outcome and not (
            self.ex_date
            < self.supplemental_outcome.notice_date
            <= self.listing.notice_date
        ):
            raise ValueError("supplemental paid rights result is out of order")
        if (reference := self.suspension_reference) and (
            reference.source_snapshot_id != self.outcome.source_snapshot_id
            or reference.observed_at != self.outcome.observed_at
            or reference.notice_date != self.ex_date
            or not reference.anchor_date
            <= self.record_date
            <= reference.prior_session
            < self.ex_date
        ):
            raise ValueError(
                "suspended paid rights reference must match the ex-date original"
            )
        if self.suspension_reference is not None and (
            self.supplemental_outcome is None
            or (
                self.resumed_on is not None
                and self.resumed_on != self.supplemental_outcome.notice_date
            )
        ):
            raise ValueError(
                "suspended paid rights require the confirmed resumption date"
            )
        return self

    @property
    def notices_by_stage(self) -> tuple[tuple[str, IssuerNotice], ...]:
        """Return the issuer evidence in the order in which it became public."""
        offer_and_result = (("offer", self.offer), ("outcome", self.outcome))
        if self.supplemental_outcome is not None:
            offer_and_result += (("supplemental_outcome", self.supplemental_outcome),)
        return (*offer_and_result, ("listing", self.listing))

    @property
    def notices(self) -> tuple[IssuerNotice, ...]:
        """Return the original documents in market-event order."""
        return tuple(notice for _, notice in self.notices_by_stage)

    @property
    def identity(self) -> str:
        """Identify an offering by its symbol and ex-rights date."""
        return f"{self.source_ticker}:{self.ex_date}"

    def verify_at(self, cutoff: datetime) -> bool:
        """Authenticate every original under the frozen receipt cutoff."""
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
