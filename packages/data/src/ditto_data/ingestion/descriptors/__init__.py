"""Domain-grouped declarative 39-table ingestion descriptor registry."""

from __future__ import annotations

from typing import Final

from ditto_data.ingestion.descriptors.cross_market_macro import (
    CROSS_MARKET_MACRO_DESCRIPTORS,
)
from ditto_data.ingestion.descriptors.equities import (
    EQUITY_DESCRIPTORS,
    fetch_c0_bars_eltdx_emergency,
)
from ditto_data.ingestion.descriptors.etf_cb_index import ETF_CB_INDEX_DESCRIPTORS
from ditto_data.ingestion.descriptors.financials_events import (
    FINANCIALS_EVENTS_DESCRIPTORS,
    fetch_share_float_bootstrap,
)
from ditto_data.ingestion.descriptors.types import (
    AUXILIARY_PERMISSION_DATASETS,
    CROSS_MARKET_WAVE_LOOKBACK_DAYS,
    BootstrapRuntimeContext,
    DatasetDescriptorRegistry,
    DatasetIngestionDescriptor,
    IngestionRuntimeContext,
    WaveFetchBatch,
    clamped_dataset_range,
    make_descriptor,
)

__all__ = [
    "AUXILIARY_PERMISSION_DATASETS",
    "CROSS_MARKET_WAVE_LOOKBACK_DAYS",
    "DEFAULT_DESCRIPTOR_REGISTRY",
    "BootstrapRuntimeContext",
    "DatasetDescriptorRegistry",
    "DatasetIngestionDescriptor",
    "IngestionRuntimeContext",
    "WaveFetchBatch",
    "clamped_dataset_range",
    "fetch_c0_bars_eltdx_emergency",
    "fetch_share_float_bootstrap",
    "make_descriptor",
]

DEFAULT_DESCRIPTOR_REGISTRY: Final[DatasetDescriptorRegistry] = (
    DatasetDescriptorRegistry(
        (
            *EQUITY_DESCRIPTORS,
            *ETF_CB_INDEX_DESCRIPTORS,
            *FINANCIALS_EVENTS_DESCRIPTORS,
            *CROSS_MARKET_MACRO_DESCRIPTORS,
        )
    )
)
