"""Macro query facade — 封装 MacroService，隐藏 MacroQuery 和枚举类型."""

from __future__ import annotations

from datetime import UTC, date, datetime

import polars as pl
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead
from ditto_data.services.macro_service import MacroQuery, MacroService
from ditto_kernel.market import MacroCategory, MacroFrequency

from ditto_application.exceptions import AppQueryError
from ditto_application.queries._maturity_gate import assert_query_datasets_allowed

__all__ = ["H10_DISPLAY_SCOPE", "MacroQueryFacade", "read_h10_display"]

_MACRO_INDICATORS_DATASET = "macro_indicators"
H10_DISPLAY_SCOPE = "h10_display"


def read_h10_display(
    canonical: CanonicalDataService, *, window: CanonicalRead, cutoff: datetime
) -> pl.DataFrame:
    """Read the verified Board supplement from its actual availability time."""
    if cutoff.utcoffset() is None:
        raise AppQueryError("H.10 display requires an aware publication cutoff")
    version = canonical.current_version_id(H10_DISPLAY_SCOPE)
    if version is None:
        return pl.DataFrame()
    publication = canonical.bind(version, scope_key=H10_DISPLAY_SCOPE)
    dataset = publication.manifest.datasets[H10_DISPLAY_SCOPE]
    if not dataset.files_for_window(window.start, window.end):
        canonical.assert_usable(version)
        return pl.DataFrame()
    return canonical.read(publication, H10_DISPLAY_SCOPE, window).filter(
        pl.col("available_at") <= cutoff.astimezone(UTC)
    )


class MacroQueryFacade:
    """
    Macro 域查询 facade.

    封装 MacroService，隐藏 MacroQuery / MacroCategory / MacroFrequency 等内部类型，
    对外只暴露字符串参数和 pl.DataFrame 返回值。
    """

    def __init__(
        self,
        macro_service: MacroService,
        canonical: CanonicalDataService | None = None,
    ) -> None:
        self._service = macro_service
        self._canonical = canonical

    def find_indicators(
        self,
        *,
        indicators: list[int] | list[str] | None = None,
        start: str | None = None,
        end: str | None = None,
        category: str | None = None,
        frequency: str | None = None,
        allow_experimental_data: bool = False,
    ) -> pl.DataFrame:
        """
        查询宏观指标数据.

        Args:
            indicators: 指标 ID 或代码列表，None 表示全部
            start: 开始日期 (YYYY-MM-DD)
            end: 结束日期 (YYYY-MM-DD)
            category: 类别字符串，内部转换为 MacroCategory
            frequency: 频率字符串，内部转换为 MacroFrequency
            allow_experimental_data: 显式允许 experimental 数据集进入研究态查询

        Returns:
            宏观指标 DataFrame

        """
        self._assert_macro_indicators_allowed(
            allow_experimental_data=allow_experimental_data,
        )
        query = MacroQuery(
            indicators=indicators,
            start=start,
            end=end,
            category=MacroCategory(category) if category is not None else None,
            frequency=MacroFrequency(frequency) if frequency is not None else None,
        )
        return self._with_h10_display(self._service.find_indicators(query), query)

    def list_indicators(
        self,
        start: str,
        end: str,
        category: str | None = None,
        *,
        allow_experimental_data: bool = False,
    ) -> pl.DataFrame:
        """
        按日期范围列出宏观指标.

        Args:
            start: 开始日期 (YYYY-MM-DD)
            end: 结束日期 (YYYY-MM-DD)
            category: 类别字符串，内部转换为 MacroCategory
            allow_experimental_data: 显式允许 experimental 数据集进入研究态查询

        Returns:
            宏观指标 DataFrame

        """
        self._assert_macro_indicators_allowed(
            allow_experimental_data=allow_experimental_data,
        )
        macro_category = MacroCategory(category) if category is not None else None
        frame = self._service.list_indicators(
            start=start, end=end, category=macro_category
        )
        return self._with_h10_display(
            frame, MacroQuery(start=start, end=end, category=macro_category)
        )

    def _with_h10_display(
        self, primary: pl.DataFrame, query: MacroQuery
    ) -> pl.DataFrame:
        if (
            self._canonical is None
            or query.category not in (None, MacroCategory.EXCHANGE_RATE)
            or query.frequency not in (None, MacroFrequency.DAILY)
        ):
            return primary
        supplement = read_h10_display(
            self._canonical,
            window=CanonicalRead(
                start=date.fromisoformat(query.start) if query.start else None,
                end=date.fromisoformat(query.end) if query.end else None,
            ),
            cutoff=datetime.now(UTC),
        )
        if supplement.is_empty():
            return primary
        if query.indicators is not None:
            identity = (
                "code"
                if query.indicators and isinstance(query.indicators[0], str)
                else "indicator_id"
            )
            supplement = supplement.filter(pl.col(identity).is_in(query.indicators))
        if supplement.is_empty():
            return primary
        if primary.is_empty():
            return supplement.sort("date", "indicator_id")
        missing = supplement.join(primary, on=("indicator_id", "date"), how="anti")
        if missing.is_empty():
            return primary
        return pl.concat((primary, missing), how="diagonal_relaxed").sort(
            "date", "indicator_id"
        )

    def _assert_macro_indicators_allowed(
        self,
        *,
        allow_experimental_data: bool,
    ) -> None:
        assert_query_datasets_allowed(
            (_MACRO_INDICATORS_DATASET,),
            allow_experimental_data=allow_experimental_data,
            context="macro query macro_indicators",
        )
