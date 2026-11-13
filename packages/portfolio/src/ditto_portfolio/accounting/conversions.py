"""
Maintenance-declared exchange-traded fund share conversions (#762).

A conversion rescales existing holdings by a declared ratio (4.0 means one
old share becomes four new shares). It is not a distribution: there is no
cash leg, no tax and no independent listing date. The issuer announcement is
the only authority; adjustment-factor jumps can verify a declared event but
can never create one.

票 local-003 adds two announcement-sourced optional fields:

- ``factor_drift_quanta`` (default 0): per-declaration extra tolerance, in
  four-decimal source-factor quanta, for verified events whose provider
  factor sequence itself carries rounding drift (159901.SZ 2021-04-12,
  |2.0612 − 1.0307×2| = 2 quanta). The default keeps the strict
  one-quantum envelope for every other declaration.
- ``odd_lot_rounding``/``odd_lot_remainder`` (default ""/""): the issuer's
  announced rule for non-integer holder conversions. The only implemented
  rule is ``floor_to_integer`` + ``fund_property`` (510500.SH 2015-04-15
  result announcement: 折算后份额取整至整数位、小数部分舍去、舍去部分
  计入基金财产——no holder cash leg). Absent a rule, fractional
  conversions stay fail-closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from math import isfinite

from ditto_kernel.identity import InstrumentId

__all__ = ["ShareConversion", "validate_share_conversions"]

_ODD_LOT_ROUNDING_RULES = {"floor_to_integer"}
_ODD_LOT_REMAINDER_RULES = {"fund_property"}


@dataclass(frozen=True)
class ShareConversion:
    """Declared ETF share split or merge effective before the session open."""

    instrument_id: InstrumentId
    effective_date: date
    ratio: float
    announcement_date: date
    source_snapshot_id: str
    source_ticker: str = ""
    rounding_note: str = ""
    factor_drift_quanta: int = 0
    odd_lot_rounding: str = ""
    odd_lot_remainder: str = ""

    def __post_init__(self) -> None:
        """Require a declared, knowable and economically meaningful ratio."""
        if not (
            self.instrument_id > 0
            and date(2013, 1, 1) <= self.announcement_date
            and self.announcement_date < self.effective_date
            and isfinite(self.ratio)
            and self.ratio > 0
            and self.ratio != 1
            and self.source_snapshot_id
        ):
            raise ValueError("unknown/invalid share conversion")
        if type(self.factor_drift_quanta) is not int or (self.factor_drift_quanta < 0):
            raise ValueError(f"invalid factor_drift_quanta: {self.factor_drift_quanta}")
        if (self.odd_lot_rounding or self.odd_lot_remainder) and (
            self.odd_lot_rounding not in _ODD_LOT_ROUNDING_RULES
            or self.odd_lot_remainder not in _ODD_LOT_REMAINDER_RULES
        ):
            raise ValueError(
                "unknown/invalid odd-lot conversion rule: "
                + f"{self.odd_lot_rounding}/{self.odd_lot_remainder}"
            )
        object.__setattr__(self, "ratio", float(self.ratio))

    def exact_shares(self, quantity: int) -> Decimal:
        """Exact converted share count before any rounding rule applies."""
        return Decimal(str(self.ratio)) * Decimal(quantity)

    def converted(self, quantity: int) -> int:
        """Holder-level conversions follow the announced rounding rule."""
        shares = self.exact_shares(quantity)
        if self.odd_lot_rounding == "floor_to_integer":
            # 舍去部分按公告计入基金财产：持有人无现金腿，份额向下取整。
            return int(shares.to_integral_value(rounding=ROUND_FLOOR))
        if shares != shares.to_integral_value():
            raise ValueError(
                f"fractional conversion requires evidence: {self.identity} "
                + f"({quantity} held shares * {self.ratio})"
            )
        return int(shares)

    @property
    def floors_odd_lots(self) -> bool:
        """The holder's total floors to whole shares (announced odd-lot rule)."""
        return self.odd_lot_rounding in _ODD_LOT_ROUNDING_RULES

    @property
    def identity(self) -> str:
        """One conversion per security and effective date; conflicts rejected."""
        return f"{self.instrument_id}:{self.effective_date.isoformat()}"


def validate_share_conversions(
    conversions: tuple[ShareConversion, ...],
) -> tuple[ShareConversion, ...]:
    """Collapse identical declarations and reject conflicting identities."""
    unique: dict[str, ShareConversion] = {}
    for conversion in conversions:
        previous = unique.setdefault(conversion.identity, conversion)
        if previous != conversion:
            raise ValueError(f"conflicting conversion revision: {conversion.identity}")
    return tuple(sorted(unique.values(), key=lambda c: c.identity))
