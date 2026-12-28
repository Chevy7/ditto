"""Consumer-defined narrow ports for the in-memory factor panel engine."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Literal, Protocol

import polars as pl
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    EventWindowSpec,
    VintageAlignSpec,
)
from ditto_kernel.query_clock import QueryClock

__all__ = [
    "FactorBarSpineDatasetKey",
    "FactorCatalogPort",
    "FactorLakePort",
    "FactorWatermarkLike",
    "FieldDimensionLookup",
]

type FieldDimensionLookup = Callable[[str, str], str]
type FactorBarSpineDatasetKey = Literal["eq_bar_daily", "etf_bar_daily", "cb_bar_daily"]


class FactorWatermarkLike(Protocol):
    """Minimal dataset watermark view required by minefield readiness guards."""

    @property
    def status(self) -> str:
        """Return current dataset watermark status string."""
        ...

    @property
    def row_count(self) -> int:
        """Return persisted row count for this dataset."""
        ...


class FactorCatalogPort(Protocol):
    """Read-only catalog port for checking lake dataset readiness watermarks."""

    def latest_generation_id(self) -> int:
        """Return the global lake publication generation, or zero for an empty lake."""
        ...

    def get_watermark(self, dataset_key: str) -> FactorWatermarkLike | None:
        """Return the latest watermark for ``dataset_key``, or ``None``."""
        ...


class FactorLakePort(Protocol):
    """
    Read-only PIT lake query port constrained by an explicit ``QueryClock``.

    Every method enforces fail-closed point-in-time visibility at
    ``clock(as_of_date, phase)`` and preserves 1:1 row parity with the caller's
    evaluation spine.
    """

    def query_aligned(
        self,
        dataset_key: str,
        *,
        spine: EvaluationSpine[pl.DataFrame],
        clock: QueryClock,
        columns: Sequence[str] | None = None,
        partition_filter: Mapping[str, str] | None = None,
        vintage_spec: VintageAlignSpec | None = None,
        event_window: EventWindowSpec[pl.Expr] | None = None,
    ) -> pl.DataFrame:
        """Align ``dataset_key`` onto ``spine`` under ``clock`` with 1:1 row parity."""
        ...

    def query_active_events(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        """Read PIT-visible event rows with ``superseded_date`` clamped at ``clock``."""
        ...

    def query_bar_spine(
        self,
        dataset_key: FactorBarSpineDatasetKey,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        include_quarantined: bool = False,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        """Read canonical equity/ETF bar grid to construct an ``EvaluationSpine``."""
        ...
