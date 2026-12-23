"""Ordinary backtest terms and checkpoint state for paid rights."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from ditto_kernel.identity import InstrumentId
from ditto_portfolio.accounting.paid_rights import PaidShareAllocation

from ditto_backtest._checkpoint_codec import payload_int, payload_mapping, payload_str


class PaidRightsPolicy(StrEnum):
    """Persisted strategy instruction for a paid offering."""

    SUBSCRIBE = "subscribe"
    SUBSCRIBE_AFFORDABLE = "subscribe_affordable"
    DECLINE = "decline"


@dataclass(frozen=True, slots=True)
class PaidRightsTerms:
    """Verified timetable and payment terms consumed by the broker."""

    identity: str
    instrument_id: InstrumentId
    record_date: date
    payment_date: date
    ex_date: date
    sellable_on: date
    subscription_price: Decimal
    share_ratio: Decimal
    issuer_sources: tuple[tuple[date, str], ...] = ()

    def allocation(
        self,
        registered_quantity: int,
        *,
        max_shares: int | None = None,
    ) -> PaidShareAllocation:
        """Calculate the whole shares available (optionally capped by cash)."""
        quota = int(registered_quantity * self.share_ratio)
        if max_shares is not None:
            quota = max(0, min(quota, int(max_shares)))
        return PaidShareAllocation(
            self.identity,
            self.instrument_id,
            quota,
            self.subscription_price,
            self.ex_date,
            self.sellable_on,
        )


class PaidRightsStage(StrEnum):
    """Account progress through one offer."""

    REGISTERED = "registered"
    DECLINED = "declined"
    NO_WHOLE_SHARES = "no_whole_shares"
    PAID = "paid"
    ALLOCATED = "allocated"


@dataclass(frozen=True, slots=True)
class PaidRightsDecision:
    """Saved account action and issuer evidence as of the report date."""

    issue_id: str
    instrument_id: InstrumentId
    record_date: str
    payment_date: str
    policy: PaidRightsPolicy | None
    stage: PaidRightsStage
    registered_quantity: int
    whole_share_quota: int
    subscription_price: float
    paid_cash: float
    allotted_quantity: int
    allocation_date: str | None
    sellable_on: str | None
    source_snapshot_ids: tuple[str, ...]
    forfeited_quantity: int = 0


@dataclass(frozen=True, slots=True)
class PaidRightsCheckpoint:
    """Account registration quantity and the last completed action."""

    issue_id: str
    registered_quantity: int
    stage: PaidRightsStage = PaidRightsStage.REGISTERED
    subscribed_quantity: int | None = None

    def to_payload(self) -> dict[str, str | int]:
        """Encode this event for the deterministic settlement checkpoint."""
        payload: dict[str, str | int] = {
            "issue_id": self.issue_id,
            "registered_quantity": self.registered_quantity,
            "stage": self.stage.value,
        }
        if self.subscribed_quantity is not None:
            payload["subscribed_quantity"] = self.subscribed_quantity
        return payload

    @classmethod
    def from_payload(cls, payload: object) -> PaidRightsCheckpoint:
        """Read one issue's checkpoint state."""
        data = payload_mapping(payload)
        sub_qty = (
            payload_int(data, "subscribed_quantity")
            if "subscribed_quantity" in data
            else None
        )
        return cls(
            payload_str(data, "issue_id"),
            payload_int(data, "registered_quantity"),
            PaidRightsStage(payload_str(data, "stage")),
            sub_qty,
        )
