"""Read-only structural watermark contract for pre-open Wave 4 checks."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Protocol

__all__ = [
    "DatasetWatermarkLike",
    "Wave4WatermarkReaderPort",
]


class DatasetWatermarkLike(Protocol):
    """Minimal structural watermark shape needed for Wave 4 readiness checks."""

    @property
    def dataset_key(self) -> str:
        """Canonical lake dataset identifier."""
        ...

    @property
    def status(self) -> str:
        """Watermark readiness state (ready/pending/degraded/failed)."""
        ...

    @property
    def latest_business_date(self) -> date | None:
        """Latest business date persisted for this dataset."""
        ...

    @property
    def lake_generation_id(self) -> int | None:
        """Monotonic generation identifier for this dataset."""
        ...


class Wave4WatermarkReaderPort(Protocol):
    """Read-only port over dataset watermarks (keeps intraday decoupled)."""

    def list_watermarks(self) -> Sequence[DatasetWatermarkLike]:
        """Return all persisted dataset watermarks."""
        ...
