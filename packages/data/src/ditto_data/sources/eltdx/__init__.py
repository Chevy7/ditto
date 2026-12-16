"""Isolated eltdx intraday microstructure adapter package."""

from __future__ import annotations

from ditto_data.sources.eltdx.adapter import EldtxIntradayAdapter
from ditto_data.sources.eltdx.client_pool import EldtxCircuitOpenError, EldtxClientPool
from ditto_data.sources.eltdx.guards import (
    SHANGHAI_TZ,
    calibrate_etf_price_scale,
    clean_trade_batch_to_df,
    empty_5m_bars_df,
    empty_ticks_df,
    from_eltdx_symbol,
    normalize_and_split_5m_bars,
    to_eltdx_symbol,
)

__all__ = [
    "SHANGHAI_TZ",
    "EldtxCircuitOpenError",
    "EldtxClientPool",
    "EldtxIntradayAdapter",
    "calibrate_etf_price_scale",
    "clean_trade_batch_to_df",
    "empty_5m_bars_df",
    "empty_ticks_df",
    "from_eltdx_symbol",
    "normalize_and_split_5m_bars",
    "to_eltdx_symbol",
]
