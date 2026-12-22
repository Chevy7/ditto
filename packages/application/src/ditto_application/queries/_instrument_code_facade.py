"""Instrument code query facade 基类（由 ReferenceReaderPort 驱动，零硬编码 ID）."""

from __future__ import annotations

import polars as pl
from ditto_data.services.market_service import MarketService
from ditto_kernel.reference import ReferenceAssetClass, ReferenceReaderPort

from ditto_application.exceptions import AppQueryError

_DEFAULT_ALIAS_SOURCES: tuple[str, ...] = (
    "tushare",
    "twelvedata",
    "yahoo",
    "fred",
    "cnbc",
    "eltdx",
    "binance",
)


class InstrumentCodeQueryFacade:
    """通过 ``ReferenceReaderPort`` 解析代码/别名并查询 Tier 1 行情的基类."""

    def __init__(
        self,
        market_service: MarketService,
        *,
        asset_class: ReferenceAssetClass,
        reference_store: ReferenceReaderPort | None = None,
        allowed_asset_classes: frozenset[str] | None = None,
    ) -> None:
        self._service = market_service
        self._asset_class = asset_class
        self._reference_store = reference_store or getattr(
            market_service, "reference_store", None
        )
        self._allowed_asset_classes = allowed_asset_classes or frozenset({asset_class})

    def _require_reference_store(self) -> ReferenceReaderPort:
        if self._reference_store is None:
            raise AppQueryError(
                f"reference_store is required for {self._asset_class} code resolution",
                asset_class=self._asset_class,
            )
        return self._reference_store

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
        for source in _DEFAULT_ALIAS_SOURCES:
            iid = ref.resolve_instrument_id(code, source=source)
            if iid is None:
                continue
            summary = ref.get_instrument_summary(iid)
            if summary is None or summary.asset_class in self._allowed_asset_classes:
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
        if summary is None or summary.asset_class not in self._allowed_asset_classes:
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
        symbols = [
            code
            for iid in instrument_ids
            if (code := self.instrument_id_to_code(iid)) is not None
        ]
        if instrument_ids and not symbols:
            return pl.DataFrame()
        frame = self._service.get_fx_commodity_bars(
            symbols=symbols or None,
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
