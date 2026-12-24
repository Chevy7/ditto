"""Domain-grouped declarative 39-table ingestion descriptor registry."""

from __future__ import annotations

from typing import Final

from ditto_data.ingestion.descriptors.cross_market import CROSS_MARKET_DESCRIPTORS
from ditto_data.ingestion.descriptors.equities import (
    EQUITY_DESCRIPTORS,
    fetch_c0_bars_eltdx_emergency,
)
from ditto_data.ingestion.descriptors.etf_cb_index import ETF_CB_INDEX_DESCRIPTORS
from ditto_data.ingestion.descriptors.financials_events import (
    FINANCIALS_EVENTS_DESCRIPTORS,
    fetch_share_float_bootstrap,
)
from ditto_data.ingestion.descriptors.rates_macro import (
    RATES_MACRO_DESCRIPTORS,
    ingest_cn_rate_day,
)
from ditto_data.ingestion.descriptors.types import (
    AUXILIARY_PERMISSION_DATASETS,
    CROSS_MARKET_WAVE_LOOKBACK_DAYS,
    BootstrapRuntimeContext,
    DatasetDescriptorRegistry,
    DatasetIngestionDescriptor,
    IngestionRuntimeContext,
    WaveFetchBatch,
    bootstrap_bar_quarter,
    clamped_dataset_range,
    finalize_non_trading_index_batch,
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
    "bootstrap_bar_quarter",
    "clamped_dataset_range",
    "fetch_c0_bars_eltdx_emergency",
    "fetch_share_float_bootstrap",
    "finalize_non_trading_index_batch",
    "ingest_cn_rate_day",
    "make_descriptor",
]

DEFAULT_DESCRIPTOR_REGISTRY: Final[DatasetDescriptorRegistry] = (
    DatasetDescriptorRegistry(
        (
            *ETF_CB_INDEX_DESCRIPTORS,
            *CROSS_MARKET_DESCRIPTORS,
            *EQUITY_DESCRIPTORS,
            *FINANCIALS_EVENTS_DESCRIPTORS,
            *RATES_MACRO_DESCRIPTORS,
        )
    )
)
