"""Instrument code query facade 基类。"""

from __future__ import annotations

import polars as pl
from ditto_data.services.market_service import MarketService

from ditto_application.exceptions import AppQueryError


class InstrumentCodeQueryFacade:
    """
    通过 code 映射查询行情数据的基类。

    子类通过 ``_code_to_instrument_id`` 和 ``_instrument_id_to_code``
    属性提供具体的映射表。
    """

    def __init__(self, market_service: MarketService, *, asset_class: str) -> None:
        self._service = market_service
        self._asset_class = asset_class

    def get_valid_codes(self) -> set[str]:
        """获取所有有效的品种代码集合。"""
        return set(self._code_to_instrument_id.keys())

    def get_all_instrument_ids(self) -> list[int]:
        """获取所有品种的 instrument_id 列表。"""
        return list(self._code_to_instrument_id.values())

    def code_to_instrument_id(self, code: str) -> int:
        """将品种代码转换为 instrument_id。"""
        instrument_id = self._code_to_instrument_id.get(code)
        if instrument_id is None:
            raise AppQueryError(
                f"unknown {self._asset_class} instrument code: {code}",
                asset_class=self._asset_class,
                code=code,
            )
        return instrument_id

    def instrument_id_to_code(self, instrument_id: int) -> str | None:
        """将 instrument_id 转换为品种代码，不存在返回 None。"""
        return self._instrument_id_to_code.get(instrument_id)

    def list_bars(
        self,
        *,
        instrument_ids: list[int],
        start: str | None = None,
        end: str | None = None,
        limit: int | None = None,
    ) -> pl.DataFrame:
        """查询 K 线数据（经 Tier 1 ``macro_fx_commodity``）."""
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
                mapping = self._code_to_instrument_id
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

    @property
    def _code_to_instrument_id(self) -> dict[str, int]:
        raise NotImplementedError

    @property
    def _instrument_id_to_code(self) -> dict[int, str]:
        raise NotImplementedError
