"""Data 层 DI Provider 工厂 (Data Layer v2)."""

from __future__ import annotations

from dishka import Provider

from .lake_v2 import LakeV2DataProvider
from .quality import QualityProvider
from .runtime import RuntimeProvider
from .sources import SourcesProvider

__all__ = ["get_data_providers"]


def get_data_providers(*, read_only_metadata: bool = False) -> list[Provider]:
    """返回 Data Layer v2 精简后的 4 个 Dishka Provider."""
    return [
        SourcesProvider(),
        RuntimeProvider(read_only_metadata=read_only_metadata),
        LakeV2DataProvider(),
        QualityProvider(),
    ]
