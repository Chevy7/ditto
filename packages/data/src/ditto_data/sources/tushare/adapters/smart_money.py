"""
Tushare Smart Money v2 adapter (holder/industry/DC moneyflow endpoints).

Converts all upstream units strictly into canonical lake SI/decimal units:
- ``moneyflow_ind_ths`` amounts (亿元) -> yuan (``* 1e8``), pct -> decimal.
- ``moneyflow_dc`` amounts (万元) -> yuan (``* 1e4``), rates/pct -> decimal.
- ``stk_holdertrade`` ratios (``%``) -> decimal (``/ 100``).
- Respects ``optional_skip`` map from the M1 read-only proxy probe so unavailable
  endpoints make zero upstream HTTP calls and return typed empty DataFrames.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

import polars as pl
from ditto_platform.foundation import logger, traced

from ditto_data.config import DataSourceSettings
from ditto_data.sources.tushare.adapters.base import BaseTushareAdapter
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.processors.error_handler import (
    tushare_fetch_error_handler,
)

__all__ = ["SmartMoneyTushareAdapter"]

_YUAN_PER_YI: Final[float] = 1e8
_YUAN_PER_WAN: Final[float] = 1e4

_HOLDER_NUMBER_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "ts_code": pl.String,
    "ann_date": pl.Date,
    "end_date": pl.Date,
    "holder_num": pl.Float64,
    "source": pl.String,
}

_HOLDER_TRADE_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "ts_code": pl.String,
    "ann_date": pl.Date,
    "holder_name": pl.String,
    "holder_type": pl.String,
    "in_de": pl.String,
    "change_vol": pl.Float64,
    "change_ratio": pl.Float64,
    "after_share": pl.Float64,
    "after_ratio": pl.Float64,
    "avg_price": pl.Float64,
    "total_share": pl.Float64,
    "begin_date": pl.Date,
    "close_date": pl.Date,
    "cur_stage": pl.String,
    "source": pl.String,
}

_INDUSTRY_FLOW_THS_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "trade_date": pl.Date,
    "ts_code": pl.String,
    "industry": pl.String,
    "lead_stock": pl.String,
    "pct_change": pl.Float64,
    "company_num": pl.Int64,
    "net_buy_amount": pl.Float64,
    "net_sell_amount": pl.Float64,
    "net_amount": pl.Float64,
    "source": pl.String,
}

_MONEYFLOW_DC_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "trade_date": pl.Date,
    "ts_code": pl.String,
    "net_amount": pl.Float64,
    "net_amount_rate": pl.Float64,
    "buy_elg_amount": pl.Float64,
    "buy_lg_amount": pl.Float64,
    "buy_md_amount": pl.Float64,
    "buy_sm_amount": pl.Float64,
    "source": pl.String,
}


def _compact_date(value: str | None) -> str | None:
    if value is None:
        return None
    return value.replace("-", "").strip()


def _parse_yyyymmdd_expr(col_name: str) -> pl.Expr:
    return (
        pl.col(col_name)
        .cast(pl.String)
        .str.replace_all("-", "")
        .str.slice(0, 8)
        .str.to_date("%Y%m%d", strict=False)
        .alias(col_name)
    )


def _opt_float_expr(df: pl.DataFrame, col_name: str, *, scale: float = 1.0) -> pl.Expr:
    if col_name not in df.columns:
        return pl.lit(None, dtype=pl.Float64).alias(col_name)
    expr = pl.col(col_name).cast(pl.Float64, strict=False)
    if scale != 1.0:
        expr = expr * scale
    return expr.alias(col_name)


def _opt_str_expr(df: pl.DataFrame, col_name: str) -> pl.Expr:
    if col_name not in df.columns:
        return pl.lit(None, dtype=pl.String).alias(col_name)
    return pl.col(col_name).cast(pl.String).alias(col_name)


def _opt_date_expr(df: pl.DataFrame, col_name: str) -> pl.Expr:
    if col_name not in df.columns:
        return pl.lit(None, dtype=pl.Date).alias(col_name)
    return _parse_yyyymmdd_expr(col_name)


def _opt_int_expr(df: pl.DataFrame, col_name: str) -> pl.Expr:
    if col_name not in df.columns:
        return pl.lit(None, dtype=pl.Int64).alias(col_name)
    return pl.col(col_name).cast(pl.Int64, strict=False).alias(col_name)


class SmartMoneyTushareAdapter(BaseTushareAdapter):
    """Tushare Smart Money v2 endpoints with unit conversion and skip gating."""

    def __init__(
        self,
        token: str | None = None,
        settings: DataSourceSettings | None = None,
        *,
        _client: TushareClient | None = None,
        optional_skip: Mapping[str, bool] | None = None,
    ) -> None:
        super().__init__(token=token, settings=settings, _client=_client)
        self._optional_skip: dict[str, bool] = (
            {str(k): bool(v) for k, v in optional_skip.items()} if optional_skip else {}
        )

    def _is_skipped(self, *keys: str) -> bool:
        return any(self._optional_skip.get(k, False) for k in keys)

    @traced("source.tushare.fetch_holder_number")
    def fetch_holder_number(
        self,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        ts_code: str | None = None,
        limit: int | None = None,
    ) -> pl.DataFrame:
        """Fetch shareholder count disclosures (``stk_holdernumber``)."""
        if self._is_skipped("holder_number", "stk_holdernumber"):
            logger.info("Skipping stk_holdernumber per optional_skip map")
            return pl.DataFrame(schema=_HOLDER_NUMBER_SCHEMA)
        params: dict[str, str | int] = {}
        if ts_code:
            params["ts_code"] = ts_code
        if start_date:
            params["start_date"] = _compact_date(start_date) or ""
        if end_date:
            params["end_date"] = _compact_date(end_date) or ""
        if limit is not None:
            params["limit"] = limit

        with tushare_fetch_error_handler("holder_number", "stk_holdernumber"):
            raw = self._client.query(
                api_name="stk_holdernumber",
                fields="ts_code,ann_date,end_date,holder_num",
                **params,
            )
        if raw.is_empty():
            return pl.DataFrame(schema=_HOLDER_NUMBER_SCHEMA)
        return raw.select(
            _opt_str_expr(raw, "ts_code"),
            _parse_yyyymmdd_expr("ann_date"),
            _parse_yyyymmdd_expr("end_date"),
            _opt_float_expr(raw, "holder_num"),
            pl.lit("tushare", dtype=pl.String).alias("source"),
        )

    @traced("source.tushare.fetch_holder_trade")
    def fetch_holder_trade(
        self,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        ann_date: str | None = None,
        ts_code: str | None = None,
    ) -> pl.DataFrame:
        """Fetch insider/major-shareholder filings (``stk_holdertrade``)."""
        if self._is_skipped("holder_trade", "stk_holdertrade"):
            logger.info("Skipping stk_holdertrade per optional_skip map")
            return pl.DataFrame(schema=_HOLDER_TRADE_SCHEMA)
        params: dict[str, str] = {}
        if ts_code:
            params["ts_code"] = ts_code
        if ann_date:
            params["ann_date"] = _compact_date(ann_date) or ""
        if start_date:
            params["start_date"] = _compact_date(start_date) or ""
        if end_date:
            params["end_date"] = _compact_date(end_date) or ""

        with tushare_fetch_error_handler("holder_trade", "stk_holdertrade"):
            raw = self._client.query(
                api_name="stk_holdertrade",
                fields=(
                    "ts_code,ann_date,holder_name,holder_type,in_de,change_vol,"
                    + "change_ratio,after_share,after_ratio,avg_price,total_share,"
                    + "begin_date,close_date,cur_stage"
                ),
                **params,
            )
        if raw.is_empty():
            return pl.DataFrame(schema=_HOLDER_TRADE_SCHEMA)
        return raw.select(
            _opt_str_expr(raw, "ts_code"),
            _parse_yyyymmdd_expr("ann_date"),
            _opt_str_expr(raw, "holder_name"),
            _opt_str_expr(raw, "holder_type"),
            _opt_str_expr(raw, "in_de"),
            _opt_float_expr(raw, "change_vol"),
            _opt_float_expr(raw, "change_ratio", scale=0.01),
            _opt_float_expr(raw, "after_share"),
            _opt_float_expr(raw, "after_ratio", scale=0.01),
            _opt_float_expr(raw, "avg_price"),
            _opt_float_expr(raw, "total_share"),
            _opt_date_expr(raw, "begin_date"),
            _opt_date_expr(raw, "close_date"),
            _opt_str_expr(raw, "cur_stage"),
            pl.lit("tushare", dtype=pl.String).alias("source"),
        )

    @traced("source.tushare.fetch_industry_flow_ths")
    def fetch_industry_flow_ths(
        self,
        *,
        trade_date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pl.DataFrame:
        """Fetch THS industry flow (``moneyflow_ind_ths``), 亿元 -> RMB yuan."""
        if self._is_skipped("industry_flow_ths", "moneyflow_ind_ths"):
            logger.info("Skipping moneyflow_ind_ths per optional_skip map")
            return pl.DataFrame(schema=_INDUSTRY_FLOW_THS_SCHEMA)
        params: dict[str, str] = {}
        if trade_date:
            params["trade_date"] = _compact_date(trade_date) or ""
        if start_date:
            params["start_date"] = _compact_date(start_date) or ""
        if end_date:
            params["end_date"] = _compact_date(end_date) or ""

        with tushare_fetch_error_handler("industry_flow_ths", "moneyflow_ind_ths"):
            raw = self._client.query(
                api_name="moneyflow_ind_ths",
                fields=(
                    "trade_date,ts_code,industry,lead_stock,pct_change,company_num,"
                    + "net_buy_amount,net_sell_amount,net_amount"
                ),
                **params,
            )
        if raw.is_empty():
            return pl.DataFrame(schema=_INDUSTRY_FLOW_THS_SCHEMA)
        return raw.select(
            _parse_yyyymmdd_expr("trade_date"),
            _opt_str_expr(raw, "ts_code"),
            _opt_str_expr(raw, "industry"),
            _opt_str_expr(raw, "lead_stock"),
            _opt_float_expr(raw, "pct_change", scale=0.01),
            _opt_int_expr(raw, "company_num"),
            _opt_float_expr(raw, "net_buy_amount", scale=_YUAN_PER_YI),
            _opt_float_expr(raw, "net_sell_amount", scale=_YUAN_PER_YI),
            _opt_float_expr(raw, "net_amount", scale=_YUAN_PER_YI),
            pl.lit("tushare", dtype=pl.String).alias("source"),
        )

    @traced("source.tushare.fetch_moneyflow_dc")
    def fetch_moneyflow_dc(
        self,
        *,
        trade_date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        ts_code: str | None = None,
    ) -> pl.DataFrame:
        """Fetch Eastmoney flow (``moneyflow_dc``), 万元 -> RMB yuan."""
        if self._is_skipped("moneyflow_dc"):
            logger.info("Skipping moneyflow_dc per optional_skip map")
            return pl.DataFrame(schema=_MONEYFLOW_DC_SCHEMA)
        params: dict[str, str] = {}
        if trade_date:
            params["trade_date"] = _compact_date(trade_date) or ""
        if start_date:
            params["start_date"] = _compact_date(start_date) or ""
        if end_date:
            params["end_date"] = _compact_date(end_date) or ""
        if ts_code:
            params["ts_code"] = ts_code

        with tushare_fetch_error_handler("moneyflow_dc", "moneyflow_dc"):
            raw = self._client.query(
                api_name="moneyflow_dc",
                fields=(
                    "trade_date,ts_code,net_amount,net_amount_rate,"
                    + "buy_elg_amount,buy_lg_amount,buy_md_amount,buy_sm_amount"
                ),
                **params,
            )
        if raw.is_empty():
            return pl.DataFrame(schema=_MONEYFLOW_DC_SCHEMA)
        return raw.select(
            _parse_yyyymmdd_expr("trade_date"),
            _opt_str_expr(raw, "ts_code"),
            _opt_float_expr(raw, "net_amount", scale=_YUAN_PER_WAN),
            _opt_float_expr(raw, "net_amount_rate", scale=0.01),
            _opt_float_expr(raw, "buy_elg_amount", scale=_YUAN_PER_WAN),
            _opt_float_expr(raw, "buy_lg_amount", scale=_YUAN_PER_WAN),
            _opt_float_expr(raw, "buy_md_amount", scale=_YUAN_PER_WAN),
            _opt_float_expr(raw, "buy_sm_amount", scale=_YUAN_PER_WAN),
            pl.lit("tushare", dtype=pl.String).alias("source"),
        )
