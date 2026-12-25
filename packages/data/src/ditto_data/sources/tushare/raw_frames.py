"""Raw Tushare ``ts_code`` wire-frame and request parameter helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import polars as pl
from ditto_kernel.reference import InstrumentMasterRow

__all__ = [
    "build_tushare_instrument_lookup_df",
    "empty_tushare_code_frame",
    "tushare_code_params",
]


def tushare_code_params(code: str, **extra: str) -> dict[str, str]:
    """Build Tushare HTTP query params keyed by vendor ``ts_code``."""
    return {"ts_code": code, **extra}


def empty_tushare_code_frame(
    columns: Mapping[str, pl.DataType | type[pl.DataType]],
) -> pl.DataFrame:
    """Construct an empty raw Tushare fallback DataFrame starting with ``ts_code``."""
    return pl.DataFrame(schema={"ts_code": pl.String, **columns})


def build_tushare_instrument_lookup_df(
    rows: Sequence[InstrumentMasterRow],
) -> pl.DataFrame:
    """Project security master rows keyed by vendor ``ts_code`` for Tushare joins."""
    schema = {
        "ts_code": pl.String,
        "instrument_id": pl.Int64,
        "name": pl.String,
        "board": pl.String,
        "list_date": pl.Date,
        "delist_date": pl.Date,
        "etf_category": pl.String,
        "settlement_cycle": pl.Int64,
        "price_limit_rate": pl.Float64,
        "nav_lag_days": pl.Int64,
    }
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(
        {
            "ts_code": [r.vendor_code for r in rows],
            "instrument_id": [r.instrument_id for r in rows],
            "name": [r.name for r in rows],
            "board": [r.board for r in rows],
            "list_date": [r.list_date for r in rows],
            "delist_date": [r.delist_date for r in rows],
            "etf_category": [r.etf_category for r in rows],
            "settlement_cycle": [r.settlement_cycle for r in rows],
            "price_limit_rate": [r.price_limit_rate for r in rows],
            "nav_lag_days": [r.nav_lag_days for r in rows],
        },
        schema=schema,
    )
