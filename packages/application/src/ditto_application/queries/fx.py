"""FX query facade — 封装基于 ReferenceReaderPort 的 FX 代码解析和行情查询."""

from __future__ import annotations

from ditto_data.services.market_service import MarketService
from ditto_kernel.reference import ReferenceReaderPort

from ditto_application.exceptions import AppQueryError
from ditto_application.queries._instrument_code_facade import InstrumentCodeQueryFacade

__all__ = ["FXQueryFacade"]


class FXQueryFacade(InstrumentCodeQueryFacade):
    """FX 域查询 facade（由 ``reference.sqlite`` 驱动，零硬编码 ID）."""

    def __init__(
        self,
        market_service: MarketService,
        *,
        reference_store: ReferenceReaderPort | None = None,
    ) -> None:
        super().__init__(
            market_service,
            asset_class="fx",
            reference_store=reference_store,
        )

    def get_valid_pairs(self) -> set[str]:
        """获取参考主档内所有有效的汇率品种代码."""
        return self.get_valid_codes()

    def pair_to_instrument_id(self, pair: str) -> int:
        """将汇率品种代码或外部源别名转换为 ``instrument_id``."""
        instrument_id = self._resolve_code(pair)
        if instrument_id is None:
            raise AppQueryError(
                f"unknown fx instrument pair: {pair}",
                asset_class="fx",
                pair=pair,
            )
        return instrument_id

    def instrument_id_to_pair(self, instrument_id: int) -> str | None:
        """将 ``instrument_id`` 转换为汇率品种规范代码，不存在返回 None."""
        return self.instrument_id_to_code(instrument_id)
