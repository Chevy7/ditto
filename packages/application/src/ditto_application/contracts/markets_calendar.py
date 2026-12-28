"""Calendar coverage and publication states shared with HTTP readers."""

from typing import Literal

type CorporateCategory = Literal[
    "dividend", "share_unlock", "earnings", "repurchase", "holder_trade"
]
type CalendarGap = (
    CorporateCategory | Literal["holdings", "prices", "personal", "instruments"]
)
type DisclosureStatus = Literal["disclosure", "revision", "superseded", "unresolved"]
