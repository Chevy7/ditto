"""SourceAccessor - 外部数据源访问服务 (Data Layer v2)."""

from __future__ import annotations

from ditto_data.models.taxonomy import Source
from ditto_data.sources.fred.fred_source import FredSource
from ditto_data.sources.source import DataSources
from ditto_data.sources.tushare.tushare_source import TushareSource

__all__ = ["SourceAccessor"]


class SourceAccessor:
    """外部数据源统一访问门面（Tushare + FRED）."""

    def __init__(self, sources: DataSources) -> None:
        self._sources = sources

    def get_source(self, name: str | Source) -> TushareSource | FredSource:
        """按数据源名称返回对应的外部数据源实例."""
        return self._sources.get(name)

    @property
    def tushare(self) -> TushareSource:
        """返回 Tushare 数据源."""
        return self._sources.tushare

    @property
    def fred(self) -> FredSource | None:
        """返回 FRED 数据源（未配置时为 None）."""
        return self._sources.fred
