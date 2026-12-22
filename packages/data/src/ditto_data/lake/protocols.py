"""
Dual-protocol read views over Tier 1 Parquet Lake (local-221 G5B-1).

- :class:`AlignedLakeReader`: narrow read-only protocol injected into feature panels,
  backtest engines, and research exports. Physically blocks raw ``query()`` bypasses
  and enforces 1:1 spine isomorphism, dual-clock bounds, and right-clamped events.
- :class:`RawLakeReader`: raw PIT-truncated row reader reserved exclusively for
  ``DataLakeDoctor``, ops audits, and single-instrument raw disclosure views.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Literal, Protocol, runtime_checkable

import polars as pl
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    EventWindowSpec,
    VintageAlignSpec,
)
from ditto_kernel.query_clock import QueryClock

__all__ = [
    "AlignedLakeReader",
    "BarSpineDatasetKey",
    "RawLakeReader",
]

type BarSpineDatasetKey = Literal[
    "eq_bars_daily",
    "etf_bars_nav_daily",
    "eq_bar_daily",
    "etf_bar_daily",
]


@runtime_checkable
class AlignedLakeReader(Protocol):
    """Narrow PIT-aligned lake protocol injected into feature panels & backtests."""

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
        dataset_key: BarSpineDatasetKey,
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


@runtime_checkable
class RawLakeReader(Protocol):
    """Raw PIT-truncated lake reader reserved for Doctor, ops audit & detail UIs."""

    def query(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        include_quarantined: bool = False,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        """Read raw PIT-visible rows of ``dataset_key`` truncated at ``clock``."""
        ...
