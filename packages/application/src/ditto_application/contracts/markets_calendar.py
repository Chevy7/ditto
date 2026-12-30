"""Calendar coverage and publication states shared with HTTP readers."""

from typing import Literal

type CorporateCategory = Literal[
    "dividend", "share_unlock", "earnings", "repurchase", "holder_trade"
]
type CalendarGap = (
    CorporateCategory | Literal["holdings", "prices", "personal", "instruments"]
)
type DisclosureStatus = Literal["disclosure", "revision", "superseded", "unresolved"]


def format_repurchase_stage(stage: object) -> str:
    """The vendor also labels interim cumulative filings as 完成."""
    if not isinstance(stage, str) or not stage:
        return "股份回购公告"
    # Keep the raw label distinct in the risk view's disclosure identity.
    normalized = stage.strip()
    if not normalized:
        return f"股份回购公告 · 来源阶段“{stage}”待核"
    if normalized == "完成":
        return f"来源标注“{stage}” · 办结待核"
    return stage


def is_large_unlock(ratio: float | None) -> bool:
    """Compare one complete security-day total, before display rounding."""
    return ratio is not None and ratio >= 0.05


def format_unlock_ratio(ratio: float) -> str:
    """Keep the source precision around the 5% threshold, with at least two decimals."""
    whole, fraction = f"{ratio * 100:.6f}".split(".")
    return f"{whole}.{fraction.rstrip('0').ljust(2, '0')}%"
