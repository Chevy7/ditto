"""
CFFEX equity-index futures basis adapter (IF / IC / IM / IH via ``fut_daily``).

Important verified Tushare/proxy contract detail:
``fut_daily`` returns 0 rows when ``exchange="CFFEX"`` is passed; dominant
continuous contracts MUST be queried by explicit ``ts_code`` (``IF.CFX``,
``IC.CFX``, ``IM.CFX``, ``IH.CFX``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Final

import polars as pl
from ditto_platform.foundation import traced

from ditto_data.sources.tushare.adapters.base import BaseTushareAdapter
from ditto_data.sources.tushare.processors.error_handler import (
    tushare_fetch_error_handler,
)

__all__ = [
    "CFFEX_BASIS_PRODUCTS",
    "CffexBasisProductSpec",
    "FuturesBasisTushareAdapter",
]


@dataclass(frozen=True, slots=True)
class CffexBasisProductSpec:
    """Mapping from CFFEX equity-index futures product to its spot index."""

    product: str
    continuous_ts_code: str
    spot_index_code: str
    name: str


CFFEX_BASIS_PRODUCTS: Final[tuple[CffexBasisProductSpec, ...]] = (
    CffexBasisProductSpec("IF", "IF.CFX", "000300.SH", "沪深300股指期货"),
    CffexBasisProductSpec("IC", "IC.CFX", "000905.SH", "中证500股指期货"),
    CffexBasisProductSpec("IM", "IM.CFX", "000852.SH", "中证1000股指期货"),
    CffexBasisProductSpec("IH", "IH.CFX", "000016.SH", "上证50股指期货"),
)

_DEFAULT_TRADING_DAYS_TO_EXPIRY: Final[int] = 21
_TRADING_DAYS_PER_YEAR: Final[float] = 252.0

_FUTURES_BASIS_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "product": pl.String,
    "trade_date": pl.Date,
    "ts_code": pl.String,
    "dominant_contract": pl.String,
    "spot_index_code": pl.String,
    "futures_close": pl.Float64,
    "futures_settle": pl.Float64,
    "spot_close": pl.Float64,
    "basis": pl.Float64,
    "basis_rate": pl.Float64,
    "annualized_basis_rate": pl.Float64,
    "days_to_expiry": pl.Int32,
    "open_interest": pl.Float64,
    "volume": pl.Float64,
    "source": pl.String,
}


class FuturesBasisTushareAdapter(BaseTushareAdapter):
    """Fetch CFFEX IF/IC/IM/IH continuous contracts and derive annualized spot basis."""

    @traced("source.tushare.fetch_futures_basis")
    def fetch_basis(
        self,
        *,
        start_date: date,
        end_date: date,
        spot_index_daily: pl.DataFrame,
        days_to_expiry: int = _DEFAULT_TRADING_DAYS_TO_EXPIRY,
    ) -> pl.DataFrame:
        """Fetch dominant continuous futures quotes and join with spot index closes."""
        if days_to_expiry <= 0:
            msg = f"days_to_expiry must be positive, got {days_to_expiry}"
            raise ValueError(msg)

        compact_start = start_date.strftime("%Y%m%d")
        compact_end = end_date.strftime("%Y%m%d")

        frames: list[pl.DataFrame] = []
        for spec in CFFEX_BASIS_PRODUCTS:
            with tushare_fetch_error_handler(
                f"futures_basis:{spec.product}", "fut_daily"
            ):
                raw = self._client.query(
                    api_name="fut_daily",
                    fields="ts_code,trade_date,close,settle,vol,oi",
                    ts_code=spec.continuous_ts_code,
                    start_date=compact_start,
                    end_date=compact_end,
                )
            if raw.is_empty():
                continue
            settle_expr = (
                pl.col("settle").cast(pl.Float64, strict=False)
                if "settle" in raw.columns
                else pl.col("close").cast(pl.Float64, strict=False)
            )
            normalized = raw.select(
                pl.lit(spec.product, dtype=pl.String).alias("product"),
                pl.col("trade_date")
                .cast(pl.String)
                .str.replace_all("-", "")
                .str.slice(0, 8)
                .str.to_date("%Y%m%d", strict=False)
                .alias("trade_date"),
                pl.col("ts_code").cast(pl.String).alias("ts_code"),
                pl.col("ts_code").cast(pl.String).alias("dominant_contract"),
                pl.lit(spec.spot_index_code, dtype=pl.String).alias("spot_index_code"),
                pl.col("close").cast(pl.Float64, strict=False).alias("futures_close"),
                settle_expr.alias("futures_settle"),
                pl.col("oi").cast(pl.Float64, strict=False).alias("open_interest"),
                pl.col("vol").cast(pl.Float64, strict=False).alias("volume"),
            )
            frames.append(normalized)

        if not frames:
            return pl.DataFrame(schema=_FUTURES_BASIS_SCHEMA)

        futures_df = pl.concat(frames, how="vertical")
        if spot_index_daily.is_empty():
            return pl.DataFrame(schema=_FUTURES_BASIS_SCHEMA)

        spot_code_col = (
            "index_code" if "index_code" in spot_index_daily.columns else "ts_code"
        )
        spot_lookup = spot_index_daily.select(
            pl.col(spot_code_col).cast(pl.String).alias("spot_index_code"),
            pl.col("trade_date").cast(pl.Date).alias("trade_date"),
            pl.col("close").cast(pl.Float64, strict=False).alias("spot_close"),
        )

        joined = futures_df.join(
            spot_lookup,
            on=["spot_index_code", "trade_date"],
            how="inner",
        )
        if joined.is_empty():
            return pl.DataFrame(schema=_FUTURES_BASIS_SCHEMA)

        annualization = _TRADING_DAYS_PER_YEAR / float(days_to_expiry)
        return (
            joined.with_columns(
                (pl.col("futures_close") - pl.col("spot_close")).alias("basis"),
            )
            .with_columns(
                pl.when(pl.col("spot_close") > 0.0)
                .then(pl.col("basis") / pl.col("spot_close"))
                .otherwise(pl.lit(None, dtype=pl.Float64))
                .alias("basis_rate"),
            )
            .with_columns(
                (pl.col("basis_rate") * annualization).alias("annualized_basis_rate"),
                pl.lit(days_to_expiry, dtype=pl.Int32).alias("days_to_expiry"),
                pl.lit("tushare", dtype=pl.String).alias("source"),
            )
            .select(list(_FUTURES_BASIS_SCHEMA))
            .sort(["product", "trade_date"])
        )
