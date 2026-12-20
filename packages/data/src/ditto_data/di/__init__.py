"""Data 层 DI Provider 聚合 (Data Layer v2)."""

from ._factory import get_data_providers
from .lake import LakeDataProvider
from .quality import QualityProvider
from .runtime import RuntimeProvider
from .sources import SourcesProvider

__all__ = [
    "LakeDataProvider",
    "QualityProvider",
    "RuntimeProvider",
    "SourcesProvider",
    "get_data_providers",
]
