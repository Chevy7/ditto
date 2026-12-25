"""
Single authoritative trade setup & discipline tag taxonomy.

Shared across ``portfolio`` (append-only ledger tag validation), ``analysis``
(review cockpit tag expectancy & calendar violation heatmaps), and
``application`` (4-leg execution alpha waterfall early-exit attribution).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

__all__ = [
    "DISCIPLINE_VIOLATION_TAG_PREFIX",
    "EARLY_EXIT_OVERRIDE_TAGS",
    "MAX_TAGS_PER_TRADE_EVENT",
    "MAX_TAG_LENGTH",
    "PRESET_TRADE_TAGS",
    "PRESET_TRADE_TAG_SET",
    "TRADE_TAG_TAXONOMY",
    "TradeTagTaxonomy",
    "is_discipline_violation_tag",
    "is_early_exit_override_tag",
    "is_preset_trade_tag",
    "normalize_trade_tags",
]

MAX_TAGS_PER_TRADE_EVENT: Final[int] = 20
MAX_TAG_LENGTH: Final[int] = 64
DISCIPLINE_VIOLATION_TAG_PREFIX: Final[str] = "违纪_"

PRESET_TRADE_TAGS: Final[tuple[str, ...]] = (
    "ICT_FVG",
    "ICT_LiquiditySweep",
    "Wyckoff_Spring",
    "Wyckoff_UTAD",
    "PA_BOS_Retest",
    "违纪_追高",
)
PRESET_TRADE_TAG_SET: Final[frozenset[str]] = frozenset(PRESET_TRADE_TAGS)
EARLY_EXIT_OVERRIDE_TAGS: Final[frozenset[str]] = frozenset(
    {
        "违纪_提前止盈",
        "违纪_扛单",
    }
)


@dataclass(frozen=True, slots=True)
class TradeTagTaxonomy:
    """Authoritative PA/ICT/Wyckoff setup & discipline-violation tag taxonomy."""

    preset_tags: tuple[str, ...] = PRESET_TRADE_TAGS
    discipline_violation_prefix: str = DISCIPLINE_VIOLATION_TAG_PREFIX
    early_exit_override_tags: frozenset[str] = EARLY_EXIT_OVERRIDE_TAGS
    max_tags_per_event: int = MAX_TAGS_PER_TRADE_EVENT
    max_tag_length: int = MAX_TAG_LENGTH


TRADE_TAG_TAXONOMY: Final[TradeTagTaxonomy] = TradeTagTaxonomy()


def is_preset_trade_tag(tag: str) -> bool:
    """Return True if ``tag`` belongs to the canonical preset setup/violation list."""
    return tag in PRESET_TRADE_TAG_SET


def is_discipline_violation_tag(tag: str) -> bool:
    """Return True if ``tag`` carries the canonical discipline-violation prefix."""
    return tag.startswith(DISCIPLINE_VIOLATION_TAG_PREFIX)


def is_early_exit_override_tag(tag: str) -> bool:
    """Return True if ``tag`` marks a discretionary early-exit / bag-hold override."""
    return tag in EARLY_EXIT_OVERRIDE_TAGS


def normalize_trade_tags(raw: Iterable[str]) -> tuple[str, ...]:
    """Deduplicate, strip, and validate trade tags preserving first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        cleaned = str(item).strip()
        if not cleaned:
            msg = "trade tags must be non-empty strings"
            raise ValueError(msg)
        if len(cleaned) > MAX_TAG_LENGTH:
            msg = f"trade tag length cannot exceed {MAX_TAG_LENGTH} characters"
            raise ValueError(msg)
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    if len(out) > MAX_TAGS_PER_TRADE_EVENT:
        msg = f"event cannot carry more than {MAX_TAGS_PER_TRADE_EVENT} tags"
        raise ValueError(msg)
    return tuple(out)
