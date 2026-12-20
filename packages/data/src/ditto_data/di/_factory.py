"""Data 层 DI Provider 工厂 (ADR 0024)."""

from __future__ import annotations

from dishka import Provider

from .lake_v2 import LakeV2DataProvider
from .quality import QualityProvider
from .runtime import RuntimeProvider
from .sources import SourcesProvider

__all__ = ["get_data_providers"]


def get_data_providers() -> list[Provider]:
    """返回 Data 层 4 个 Dishka Provider（不含 shadowed SQLitePool）."""
    return [
        SourcesProvider(),
        RuntimeProvider(),
        LakeV2DataProvider(),
        QualityProvider(),
    ]
