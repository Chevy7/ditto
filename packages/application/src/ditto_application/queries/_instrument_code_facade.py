"""Instrument code query facade 基类（由 ReferenceReaderPort 驱动，零硬编码 ID）."""

from __future__ import annotations

import polars as pl
from ditto_data.reference.cross_market_seed import CROSS_MARKET_ALIAS_SOURCES
from ditto_data.services.market_service import MarketService
from ditto_kernel.reference import ReferenceAssetClass, ReferenceReaderPort

from ditto_application.exceptions import AppQueryError


class InstrumentCodeQueryFacade:
    """通过 ``ReferenceReaderPort`` 解析代码/别名并查询 Tier 1 行情的基类."""

    def __init__(
        self,
        market_service: MarketService,
        *,
        asset_class: ReferenceAssetClass,
        reference_store: ReferenceReaderPort | None = None,
        extra_allowed_vendor_codes: frozenset[str] = frozenset(),
    ) -> None:
        self._service = market_service
        self._asset_class = asset_class
        self._reference_store = reference_store or getattr(
            market_service, "reference_store", None
        )
        self._extra_allowed_vendor_codes = extra_allowed_vendor_codes

    def _require_reference_store(self) -> ReferenceReaderPort:
        if self._reference_store is None:
            raise AppQueryError(
                f"reference_store is required for {self._asset_class} code resolution",
                asset_class=self._asset_class,
            )
        return self._reference_store

    def _is_in_domain(self, instrument_id: int) -> bool:
        ref = self._require_reference_store()
        summary = ref.get_instrument_summary(instrument_id)
        if summary is None:
            return False
        return (
            summary.asset_class == self._asset_class
            or summary.vendor_code in self._extra_allowed_vendor_codes
        )

    def get_valid_codes(self) -> set[str]:
        """获取当前参考主档内该资产类别的全部规范代码."""
        ref = self._require_reference_store()
        return {
            row.vendor_code
            for row in ref.list_instruments(asset_class=self._asset_class)
        }

    def get_all_instrument_ids(self) -> list[int]:
        """获取当前参考主档内该资产类别的全部 ``instrument_id``."""
        ref = self._require_reference_store()
        return [
            row.instrument_id
            for row in ref.list_instruments(asset_class=self._asset_class)
        ]

    def _resolve_code(self, code: str) -> int | None:
        ref = self._require_reference_store()
        for source in CROSS_MARKET_ALIAS_SOURCES:
            iid = ref.resolve_instrument_id(code, source=source)
            if iid is not None and self._is_in_domain(iid):
                return iid
        return None

    def code_to_instrument_id(self, code: str) -> int:
        """将规范代码或外部源别名转换为 ``instrument_id``."""
        instrument_id = self._resolve_code(code)
        if instrument_id is None:
            raise AppQueryError(
                f"unknown {self._asset_class} instrument code: {code}",
                asset_class=self._asset_class,
                code=code,
            )
        return instrument_id

    def instrument_id_to_code(self, instrument_id: int) -> str | None:
        """将 ``instrument_id`` 转换为规范 ``vendor_code``，不存在返回 None."""
        ref = self._require_reference_store()
        summary = ref.get_instrument_summary(instrument_id)
        if summary is None or not self._is_in_domain(instrument_id):
            return None
        return summary.vendor_code

    def list_bars(
        self,
        *,
        instrument_ids: list[int],
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> pl.DataFrame:
        """查询 Tier 1 外汇与现货商品日线数据."""
        if not instrument_ids:
            return pl.DataFrame()
        symbols = [
            code
            for iid in instrument_ids
            if (code := self.instrument_id_to_code(iid)) is not None
        ]
        if not symbols:
            return pl.DataFrame()
        frame = self._service.get_fx_commodity_bars(
            symbols=symbols,
            start=start,
            end=end,
        )
        if not frame.is_empty():
            if "instrument_id" not in frame.columns and "symbol" in frame.columns:
                unique_syms = frame.get_column("symbol").drop_nulls().unique().to_list()
                mapping = {
                    sym: iid
                    for sym in unique_syms
                    if (iid := self._resolve_code(str(sym))) is not None
                }
                frame = frame.with_columns(
                    pl.col("symbol")
                    .replace_strict(mapping, default=None, return_dtype=pl.Int64)
                    .alias("instrument_id")
                )
            if "trade_date_utc" not in frame.columns and "trade_date" in frame.columns:
                frame = frame.with_columns(
                    pl.col("trade_date").cast(pl.String).alias("trade_date_utc")
                )
            if limit is not None:
                frame = frame.head(limit)
        return frame
