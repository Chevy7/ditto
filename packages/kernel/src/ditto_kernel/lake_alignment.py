"""
Zero-dependency temporal alignment contracts for ``AlignedLakeReader`` (local-221).

All types here use pure Python stdlib so ``ditto_kernel`` remains free of third-party
dependencies (no Polars import) while providing a single canonical class identity across
``ditto_data``, ``ditto_features``, ``ditto_backtest``, and ``ditto_application``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Final, Literal

from ditto_kernel.exceptions import DataError
from ditto_kernel.query_clock import ClockPhase

__all__ = [
    "VALID_EVENT_AGG_OPS",
    "ClockBoundError",
    "EvaluationSpine",
    "EventAggOp",
    "EventWindowSpec",
    "LakeAlignmentContractError",
    "VintageAlignSpec",
]


class ClockBoundError(DataError):
    """EvaluationSpine 评估边界越过外部 QueryClock 截断边界."""


class LakeAlignmentContractError(DataError):
    """AlignedLakeReader 入参契约、唯一分区过滤或 1:1 行同构不变量违例."""


type EventAggOp = Literal["count", "any", "sum", "min", "max"]

VALID_EVENT_AGG_OPS: Final[frozenset[str]] = frozenset(
    {"count", "any", "sum", "min", "max"}
)


@dataclass(frozen=True, slots=True)
class EvaluationSpine[FrameT]:
    """Target evaluation grid keyed by ``(instrument_id, trade_date)`` or date."""

    frame: FrameT
    decision_phase: ClockPhase

    def __post_init__(self) -> None:
        """Fail closed when ``decision_phase`` is not a ``ClockPhase`` enum."""
        if not isinstance(self.decision_phase, ClockPhase):
            msg = (
                "EvaluationSpine.decision_phase must be a ClockPhase enum, "
                + f"got {type(self.decision_phase).__name__}"
            )
            raise LakeAlignmentContractError(msg)


@dataclass(frozen=True, slots=True)
class VintageAlignSpec:
    """Pre-folding alignment contract for ``_vintages`` datasets."""

    fiscal_lags: tuple[int, ...] = (0,)
    prevent_period_regression: bool = True
    dual_ttm_anchor: bool = True
    max_announcement_date: date | None = None

    def __post_init__(self) -> None:
        """Validate non-empty, non-negative, duplicate-free fiscal quarter lags."""
        if (
            self.max_announcement_date is not None
            and type(self.max_announcement_date) is not date
        ):
            msg = (
                "VintageAlignSpec.max_announcement_date must be an exact date or None, "
                + f"got {type(self.max_announcement_date).__name__}"
            )
            raise LakeAlignmentContractError(msg)
        if not self.fiscal_lags:
            msg = "VintageAlignSpec.fiscal_lags must be non-empty"
            raise LakeAlignmentContractError(msg)
        seen: set[int] = set()
        for lag in self.fiscal_lags:
            if isinstance(lag, bool) or not isinstance(lag, int) or lag < 0:
                msg = (
                    "VintageAlignSpec.fiscal_lags entries must be non-negative ints, "
                    + f"got {lag!r}"
                )
                raise LakeAlignmentContractError(msg)
            if lag in seen:
                msg = f"VintageAlignSpec.fiscal_lags contains duplicate lag {lag}"
                raise LakeAlignmentContractError(msg)
            seen.add(lag)


@dataclass(frozen=True, slots=True)
class EventWindowSpec[ExprT = Any]:
    """Event-side pre-intersection sliding-window aggregation contract."""

    anchor_col: str = "available_date"
    offset_start: int = -30
    offset_end: int = 0
    aggs: tuple[tuple[str, EventAggOp, str], ...] = ()
    filter_expr: ExprT | None = None

    def __post_init__(self) -> None:
        """Validate window bounds, aggregation ops, and unique output aliases."""
        if not self.anchor_col or not self.anchor_col.strip():
            msg = "EventWindowSpec.anchor_col must be a non-empty column name"
            raise LakeAlignmentContractError(msg)
        if (
            isinstance(self.offset_start, bool)
            or isinstance(self.offset_end, bool)
            or not isinstance(self.offset_start, int)
            or not isinstance(self.offset_end, int)
        ):
            msg = "EventWindowSpec offsets must be integers"
            raise LakeAlignmentContractError(msg)
        if self.offset_start > self.offset_end:
            msg = (
                "EventWindowSpec requires offset_start <= offset_end, "
                + f"got [{self.offset_start}, {self.offset_end}]"
            )
            raise LakeAlignmentContractError(msg)
        if not self.aggs:
            msg = "EventWindowSpec.aggs must declare at least one aggregation"
            raise LakeAlignmentContractError(msg)
        aliases: set[str] = set()
        for src_col, op, alias in self.aggs:
            if op not in VALID_EVENT_AGG_OPS:
                msg = f"Unsupported EventWindowSpec aggregation op {op!r}"
                raise LakeAlignmentContractError(msg)
            if not alias or not alias.strip():
                msg = "EventWindowSpec aggregation output alias must be non-empty"
                raise LakeAlignmentContractError(msg)
            if alias in aliases:
                msg = f"Duplicate EventWindowSpec output alias {alias!r}"
                raise LakeAlignmentContractError(msg)
            aliases.add(alias)
            if op in {"sum", "min", "max"} and (not src_col or src_col == "*"):
                msg = (
                    f"EventWindowSpec op {op!r} requires a concrete source column, "
                    + f"got {src_col!r}"
                )
                raise LakeAlignmentContractError(msg)
