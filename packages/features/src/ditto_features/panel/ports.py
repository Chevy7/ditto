"""Consumer-defined narrow ports for the in-memory factor panel engine."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date
from typing import Protocol

import polars as pl
from ditto_kernel.query_clock import QueryClock

__all__ = [
    "FactorCatalogPort",
    "FactorLakePort",
    "FactorWatermarkLike",
    "FieldDimensionLookup",
]

type FieldDimensionLookup = Callable[[str, str], str]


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

    def get_watermark(self, dataset_key: str) -> FactorWatermarkLike | None:
        """Return the latest watermark for ``dataset_key``, or ``None``."""
        ...


class FactorLakePort(Protocol):
    """Narrow PIT data-lake reader port injected into ``ditto_features.panel``."""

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
        """Run a PIT-visible lake query for ``dataset_key``."""
        ...

    def query_industry_history(
        self,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None = None,
    ) -> pl.DataFrame:
        """Query PIT-visible industry membership intervals."""
        ...

    def classify_holder_trade_stage(self, frame: pl.DataFrame) -> pl.DataFrame:
        """Annotate holder-trade rows with canonical execution stage labels."""
        ...
