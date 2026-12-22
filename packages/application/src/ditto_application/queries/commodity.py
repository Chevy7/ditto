"""Commodity query facade — 基于 ReferenceReaderPort 的商品/贵金属代码解析和行情查询."""

from __future__ import annotations

from ditto_data.services.market_service import MarketService
from ditto_kernel.reference import ReferenceReaderPort

from ditto_application.queries._instrument_code_facade import InstrumentCodeQueryFacade

__all__ = ["CommodityQueryFacade"]

# Legacy FRED commodity / VIX series now mapped to canonical futures / index benchmarks.
_LEGACY_FRED_COMMODITY_VENDORS: frozenset[str] = frozenset({"CL", "BZ", "VIX"})


class CommodityQueryFacade(InstrumentCodeQueryFacade):
    """Commodity 域查询 facade（由 ``reference.sqlite`` 驱动，零硬编码 ID）."""

    def __init__(
        self,
        market_service: MarketService,
        *,
        reference_store: ReferenceReaderPort | None = None,
    ) -> None:
        super().__init__(
            market_service,
            asset_class="commodity",
            reference_store=reference_store,
            extra_allowed_vendor_codes=_LEGACY_FRED_COMMODITY_VENDORS,
        )
