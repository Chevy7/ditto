"""
Decision-time holds for independently disputed unlock days.

Keep the vendor measures in the physical file. Its receipt also binds the
review, so a cached view and a replay do not depend on a mutable exception list.
"""

from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from datetime import date
from typing import Final, Literal

import polars as pl
from ditto_kernel.lake_alignment import LakeAlignmentContractError
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_platform.foundation import json_dumps
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ditto_data.lake.corporate_events import (
    UNLOCK_DAY_DISPUTED,
    active_unlock_versions,
    aggregate_share_float_by_unlock_date,
)

UNLOCK_REVIEW_KEY: Final = "ditto.unlock_review"


class UnlockHold(BaseModel):
    """Business clock of the decision and the next open of its last input, if later."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    instrument_id: int = Field(strict=True, gt=0, le=2**63 - 1)
    unlock_date: date
    effective: QueryClock
    reason: Literal["quantity", "denominator"]


class UnlockReview(BaseModel):
    """Unresolved measures are ineligible for aggregates from their effective clock."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    holds: tuple[UnlockHold, ...]

    def visible_at(self, clock: QueryClock) -> UnlockReview | None:
        holds = tuple(h for h in self.holds if h.effective <= clock)
        return UnlockReview(holds=holds) if holds else None

    def encode(self) -> str:
        return json_dumps(self.model_dump(mode="json"), sort_keys=True)

    @classmethod
    def decode(cls, payload: str | None) -> UnlockReview | None:
        if payload is None:
            return None
        try:
            review = cls.model_validate(json.loads(payload))
            if review.encode() == payload:
                return review
        except (ValidationError, json.JSONDecodeError):
            pass
        raise LakeAlignmentContractError(
            "解禁复核记录无效。请核实分区及更正依据。",
            dataset="corp_share_unlock_events",
        )

    def apply(self, frame: pl.DataFrame, *, as_of: date | None = None) -> pl.DataFrame:
        """Keep events. A quantity hold blocks both measures."""

        def matches(reason: str) -> pl.Expr:
            keys = [
                (h.instrument_id, h.unlock_date)
                for h in self.holds
                if h.reason == reason
            ]
            if not keys:
                return pl.lit(False)
            days = pl.DataFrame(
                keys,
                schema={"instrument_id": pl.Int64, "unlock_date": pl.Date},
                orient="row",
            )
            return pl.struct("instrument_id", "unlock_date").is_in(
                days.to_struct().implode()
            )

        quantity = matches("quantity")
        denominator = matches("denominator")
        affected = frame.filter(denominator)
        if not affected.is_empty():
            # Decide on the complete visible day before withholding ratios. Never
            # pass an original ratio through to downstream readers as a sidecar.
            if as_of is not None:
                affected = active_unlock_versions(affected, as_of=as_of)
            totals = aggregate_share_float_by_unlock_date(affected)
            blocked = totals.filter(pl.col("unlock_shares").is_null()).select(
                "instrument_id", "unlock_date"
            )
            frame = frame.with_columns(
                pl.when(denominator)
                .then(
                    pl.struct("instrument_id", "unlock_date").is_in(
                        blocked.to_struct().implode()
                    )
                )
                .alias(UNLOCK_DAY_DISPUTED)
            )
        return frame.with_columns(
            pl.when(quantity)
            .then(None)
            .otherwise(pl.col("unlock_shares"))
            .alias("unlock_shares"),
            pl.when(quantity | denominator)
            .then(None)
            .otherwise(pl.col("unlock_share_ratio"))
            .alias("unlock_share_ratio"),
        )

    def apply_to_windows(
        self, events: pl.DataFrame, dates: list[date], phase: ClockPhase
    ) -> pl.DataFrame:
        """Split affected intervals, preserving event dates and counts."""
        keys = ["instrument_id", "unlock_date"]
        for reason in ("quantity", "denominator"):
            changes: dict[tuple[int, date], int] = {}
            for hold in self.holds:
                if hold.reason != reason:
                    continue
                locate = (
                    bisect_left if phase >= hold.effective.clock_phase else bisect_right
                )
                start = locate(dates, hold.effective.as_of_date)
                key = (hold.instrument_id, hold.unlock_date)
                if start < len(dates):
                    changes[key] = min(start, changes.get(key, start))
            if not changes:
                continue
            cuts = pl.DataFrame(
                [(*k, v) for k, v in changes.items()],
                schema={
                    "instrument_id": pl.Int64,
                    "unlock_date": pl.Date,
                    "_cut": pl.Int64,
                },
                orient="row",
            )
            split = events.join(cuts, on=keys, how="left")
            before = split.with_columns(
                pl.min_horizontal("_cut", "_hi").alias("_hi")
            ).filter(pl.col("_lo") < pl.col("_hi"))
            blocked = ["unlock_share_ratio"]
            if reason == "quantity":
                blocked.append("unlock_shares")
            after = split.filter(pl.col("_cut") < pl.col("_hi")).with_columns(
                pl.max_horizontal("_cut", "_lo").alias("_lo"),
                *(pl.lit(None, dtype=events.schema[col]).alias(col) for col in blocked),
            )
            events = pl.concat([before, after]).drop("_cut")
        return events
