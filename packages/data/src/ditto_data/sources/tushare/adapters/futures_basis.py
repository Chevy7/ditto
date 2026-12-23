"""
CFFEX equity-index futures basis adapter (IF / IC / IM / IH via ``fut_daily``).

Important verified Tushare/proxy contract detail:
``fut_daily`` returns 0 rows when ``exchange="CFFEX"`` is passed; dominant
continuous contracts MUST be queried by explicit ``ts_code`` (``IF.CFX``,
``IC.CFX``, ``IM.CFX``, ``IH.CFX``).

Per ``local-214`` D3 / T2.4:
- Joins ``fut_mapping.mapping_ts_code`` to resolve the real underlying
  ``dominant_contract`` per session and compute ``is_roll_day``.
- Joins ``fut_basic(exchange="CFFEX").delist_date`` to compute exact remaining
  open trading days ``days_to_expiry`` using the trading calendar.
- Protects against delivery-day zero-division: when ``days_to_expiry <= 0``,
  ``annualized_basis_rate`` is strictly ``None`` (never divides by zero or
  multiplies by 252).
- Preserves ``pre_settle`` and falls back ``futures_settle`` to ``close`` when
  ``settle`` is null.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

import polars as pl

from ditto_data.sources.tushare.adapters.base import BaseTushareAdapter
from ditto_data.sources.tushare.processors.error_handler import (
    tushare_fetch_error_handler,
)

__all__ = [
    "CFFEX_BASIS_PRODUCTS",
    "CffexBasisProductSpec",
    "FuturesBasisTushareAdapter",
]


_WEEKDAY_SATURDAY: Final[int] = 5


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
    "pre_settle": pl.Float64,
    "spot_close": pl.Float64,
    "basis": pl.Float64,
    "basis_rate": pl.Float64,
    "annualized_basis_rate": pl.Float64,
    "days_to_expiry": pl.Int32,
    "is_roll_day": pl.Boolean,
    "open_interest": pl.Float64,
    "volume": pl.Float64,
    "source": pl.String,
}


def _parse_tushare_date_expr(col: str) -> pl.Expr:
    return (
        pl.col(col)
        .cast(pl.String)
        .str.replace_all("-", "")
        .str.slice(0, 8)
        .str.to_date("%Y%m%d", strict=False)
    )


def _count_remaining_trading_days(
    trade_date: date,
    delist_date: date,
    *,
    sorted_open_dates: Sequence[date] | None,
) -> int:
    """Count open trading days strictly after ``trade_date`` up to ``delist_date``."""
    if delist_date <= trade_date:
        return 0
    if sorted_open_dates:
        hi_open = sorted_open_dates[-1]
        if delist_date <= hi_open:
            left = bisect_right(sorted_open_dates, trade_date)
            right = bisect_right(sorted_open_dates, delist_date)
            return max(0, right - left)
    # Weekday fallback when calendar does not cover delist_date.
    cur = trade_date + timedelta(days=1)
    count = 0
    while cur <= delist_date:
        if cur.weekday() < _WEEKDAY_SATURDAY:
            count += 1
        cur += timedelta(days=1)
    return count


def _attach_roll_day_flag(
    joined: pl.DataFrame,
    prior_dominant_contracts: Mapping[str, str] | None,
) -> pl.DataFrame:
    """Attach boolean ``is_roll_day`` using batch shift and optional prior contract."""
    prior_map = {
        str(k).strip().upper(): str(v).strip().upper()
        for k, v in (prior_dominant_contracts or {}).items()
        if k and v
    }
    prev_in_batch = pl.col("dominant_contract").shift(1).over("product")
    working = joined
    if prior_map:
        prior_series = pl.Series(
            "_prior_dom",
            [
                prior_map.get(str(prod).strip().upper())
                for prod in joined.get_column("product").to_list()
            ],
            dtype=pl.String,
        )
        working = working.with_columns(prior_series)
        prev_contract = pl.coalesce(prev_in_batch, pl.col("_prior_dom"))
    else:
        prev_contract = prev_in_batch
    is_roll_expr = (
        prev_contract.is_not_null()
        & pl.col("dominant_contract").is_not_null()
        & (pl.col("dominant_contract") != prev_contract)
    ).fill_null(False)
    out = working.with_columns(is_roll_expr.cast(pl.Boolean).alias("is_roll_day"))
    return out.drop("_prior_dom") if "_prior_dom" in out.columns else out


def _compute_dte_series(
    joined: pl.DataFrame,
    *,
    delist_by_contract: Mapping[str, date],
    sorted_open_dates: Sequence[date] | None,
    fallback_days: int,
) -> pl.Series:
    dte_values: list[int] = []
    for row in joined.select("trade_date", "dominant_contract").iter_rows(named=True):
        td = row["trade_date"]
        contract = str(row["dominant_contract"] or "").strip().upper()
        delist = delist_by_contract.get(contract)
        if isinstance(td, date) and isinstance(delist, date):
            dte_values.append(
                _count_remaining_trading_days(
                    td, delist, sorted_open_dates=sorted_open_dates
                )
            )
        else:
            dte_values.append(fallback_days)
    return pl.Series("days_to_expiry", dte_values, dtype=pl.Int32)


class FuturesBasisTushareAdapter(BaseTushareAdapter):
    """Fetch CFFEX IF/IC/IM/IH continuous contracts and derive annualized spot basis."""

    def _fetch_cffex_delist_dates(self) -> dict[str, date]:
        """Query ``fut_basic(exchange='CFFEX')`` for contract ``delist_date`` map."""
        with tushare_fetch_error_handler("futures_basis:delist", "fut_basic"):
            raw = self._client.query(
                api_name="fut_basic",
                fields="ts_code,delist_date",
                exchange="CFFEX",
            )
        if raw.is_empty() or not {"ts_code", "delist_date"}.issubset(raw.columns):
            return {}
        parsed = raw.select(
            pl.col("ts_code").cast(pl.String).str.strip_chars().str.to_uppercase(),
            _parse_tushare_date_expr("delist_date").alias("delist_date"),
        ).drop_nulls(subset=["ts_code", "delist_date"])
        return {
            str(row["ts_code"]): row["delist_date"]
            for row in parsed.iter_rows(named=True)
            if isinstance(row["delist_date"], date)
        }

    def _fetch_dominant_mapping(
        self,
        *,
        continuous_ts_code: str,
        compact_start: str,
        compact_end: str,
    ) -> pl.DataFrame:
        """Query ``fut_mapping`` for real underlying dominant contract per date."""
        empty = pl.DataFrame(
            schema={"trade_date": pl.Date, "_mapping_contract": pl.String}
        )
        with tushare_fetch_error_handler(
            f"futures_basis:{continuous_ts_code}", "fut_mapping"
        ):
            raw = self._client.query(
                api_name="fut_mapping",
                fields="ts_code,trade_date,mapping_ts_code",
                ts_code=continuous_ts_code,
                start_date=compact_start,
                end_date=compact_end,
            )
        if raw.is_empty() or not {"trade_date", "mapping_ts_code"}.issubset(
            raw.columns
        ):
            return empty
        return (
            raw.select(
                _parse_tushare_date_expr("trade_date").alias("trade_date"),
                pl.col("mapping_ts_code")
                .cast(pl.String)
                .str.strip_chars()
                .str.to_uppercase()
                .alias("_mapping_contract"),
            )
            .drop_nulls(subset=["trade_date", "_mapping_contract"])
            .unique(subset=["trade_date"], keep="last")
        )

    def derive_basis_from_cn_bars(
        self,
        *,
        fut_cn_bars: pl.DataFrame,
        product_by_instrument_id: Mapping[int, str],
        spot_index_daily: pl.DataFrame,
        days_to_expiry: int = _DEFAULT_TRADING_DAYS_TO_EXPIRY,
        open_dates: Sequence[date] | None = None,
        prior_dominant_contracts: Mapping[str, str] | None = None,
    ) -> pl.DataFrame:
        """
        Derive CFFEX IF/IC/IM/IH spot basis directly from ``fut_cn_bar_daily``.

        Avoids re-fetching ``fut_daily`` and ``fut_mapping`` from Tushare when
        ``fut_cn_bar_daily`` is already materialized in Wave 1 or bootstrap.
        """
        if days_to_expiry <= 0:
            msg = f"days_to_expiry must be positive, got {days_to_expiry}"
            raise ValueError(msg)
        if fut_cn_bars.is_empty() or spot_index_daily.is_empty():
            return pl.DataFrame(schema=_FUTURES_BASIS_SCHEMA)

        spec_by_product = {s.product: s for s in CFFEX_BASIS_PRODUCTS}
        cffex_id_rows = [
            (
                int(iid),
                prod,
                spec_by_product[prod].continuous_ts_code,
                spec_by_product[prod].spot_index_code,
            )
            for iid, raw_prod in product_by_instrument_id.items()
            if (prod := str(raw_prod).strip().upper()) in spec_by_product
        ]
        if not cffex_id_rows:
            return pl.DataFrame(schema=_FUTURES_BASIS_SCHEMA)

        id_map_df = pl.DataFrame(
            {
                "instrument_id": [r[0] for r in cffex_id_rows],
                "product": [r[1] for r in cffex_id_rows],
                "ts_code": [r[2] for r in cffex_id_rows],
                "spot_index_code": [r[3] for r in cffex_id_rows],
            },
            schema={
                "instrument_id": pl.Int64,
                "product": pl.String,
                "ts_code": pl.String,
                "spot_index_code": pl.String,
            },
        )
        futures_df = fut_cn_bars.join(id_map_df, on="instrument_id", how="inner")
        if futures_df.is_empty():
            return pl.DataFrame(schema=_FUTURES_BASIS_SCHEMA)

        dom_expr = (
            pl.coalesce(
                pl.col("dominant_contract").cast(pl.String),
                pl.col("ts_code"),
            )
            if "dominant_contract" in futures_df.columns
            else pl.col("ts_code")
        )
        settle_expr = (
            pl.coalesce(
                pl.col("settle").cast(pl.Float64, strict=False),
                pl.col("close").cast(pl.Float64, strict=False),
            )
            if "settle" in futures_df.columns
            else pl.col("close").cast(pl.Float64, strict=False)
        )
        pre_settle_expr = (
            pl.col("pre_settle").cast(pl.Float64, strict=False)
            if "pre_settle" in futures_df.columns
            else pl.lit(None, dtype=pl.Float64)
        )
        has_roll_col = "is_roll_day" in futures_df.columns
        select_exprs: list[pl.Expr] = [
            pl.col("product"),
            pl.col("trade_date").cast(pl.Date),
            pl.col("ts_code"),
            dom_expr.alias("dominant_contract"),
            pl.col("spot_index_code"),
            pl.col("close").cast(pl.Float64, strict=False).alias("futures_close"),
            settle_expr.alias("futures_settle"),
            pre_settle_expr.alias("pre_settle"),
            pl.col("open_interest")
            .cast(pl.Float64, strict=False)
            .alias("open_interest"),
            pl.col("volume").cast(pl.Float64, strict=False).alias("volume"),
        ]
        if has_roll_col:
            select_exprs.append(pl.col("is_roll_day").cast(pl.Boolean))
        normalized = futures_df.select(select_exprs)

        spot_code_col = (
            "index_code" if "index_code" in spot_index_daily.columns else "ts_code"
        )
        spot_lookup = spot_index_daily.select(
            pl.col(spot_code_col).cast(pl.String).alias("spot_index_code"),
            pl.col("trade_date").cast(pl.Date).alias("trade_date"),
            pl.col("close").cast(pl.Float64, strict=False).alias("spot_close"),
        )
        joined = normalized.join(
            spot_lookup,
            on=["spot_index_code", "trade_date"],
            how="inner",
        ).sort(["product", "trade_date"])
        if joined.is_empty():
            return pl.DataFrame(schema=_FUTURES_BASIS_SCHEMA)

        delist_by_contract = self._fetch_cffex_delist_dates()
        sorted_open_dates = sorted(set(open_dates)) if open_dates else None
        dte_series = _compute_dte_series(
            joined,
            delist_by_contract=delist_by_contract,
            sorted_open_dates=sorted_open_dates,
            fallback_days=days_to_expiry,
        )
        with_roll = (
            joined
            if has_roll_col and joined.get_column("is_roll_day").null_count() == 0
            else _attach_roll_day_flag(joined, prior_dominant_contracts)
        )
        return (
            with_roll.with_columns(
                dte_series,
                (pl.col("futures_close") - pl.col("spot_close")).alias("basis"),
            )
            .with_columns(
                pl.when(pl.col("spot_close") > 0.0)
                .then(pl.col("basis") / pl.col("spot_close"))
                .otherwise(pl.lit(None, dtype=pl.Float64))
                .alias("basis_rate"),
            )
            .with_columns(
                pl.when(
                    pl.col("basis_rate").is_not_null() & (pl.col("days_to_expiry") > 0)
                )
                .then(
                    pl.col("basis_rate")
                    * (
                        _TRADING_DAYS_PER_YEAR
                        / pl.col("days_to_expiry").cast(pl.Float64)
                    )
                )
                .otherwise(pl.lit(None, dtype=pl.Float64))
                .alias("annualized_basis_rate"),
                pl.lit("fut_cn_bar_daily", dtype=pl.String).alias("source"),
            )
            .select(list(_FUTURES_BASIS_SCHEMA))
            .sort(["product", "trade_date"])
        )

    def fetch_basis(
        self,
        *,
        start_date: date,
        end_date: date,
        spot_index_daily: pl.DataFrame,
        days_to_expiry: int = _DEFAULT_TRADING_DAYS_TO_EXPIRY,
        open_dates: Sequence[date] | None = None,
        prior_dominant_contracts: Mapping[str, str] | None = None,
    ) -> pl.DataFrame:
        """Fetch dominant continuous futures quotes and join with spot index closes."""
        if days_to_expiry <= 0:
            msg = f"days_to_expiry must be positive, got {days_to_expiry}"
            raise ValueError(msg)

        compact_start = start_date.strftime("%Y%m%d")
        compact_end = end_date.strftime("%Y%m%d")
        delist_by_contract = self._fetch_cffex_delist_dates()
        sorted_open_dates = sorted(set(open_dates)) if open_dates else None

        frames: list[pl.DataFrame] = []
        for spec in CFFEX_BASIS_PRODUCTS:
            with tushare_fetch_error_handler(
                f"futures_basis:{spec.product}", "fut_daily"
            ):
                raw = self._client.query(
                    api_name="fut_daily",
                    fields="ts_code,trade_date,close,settle,pre_settle,vol,oi",
                    ts_code=spec.continuous_ts_code,
                    start_date=compact_start,
                    end_date=compact_end,
                )
            if raw.is_empty():
                continue
            close_expr = pl.col("close").cast(pl.Float64, strict=False)
            settle_expr = (
                pl.coalesce(
                    pl.col("settle").cast(pl.Float64, strict=False),
                    close_expr,
                )
                if "settle" in raw.columns
                else close_expr
            )
            pre_settle_expr = (
                pl.col("pre_settle").cast(pl.Float64, strict=False)
                if "pre_settle" in raw.columns
                else pl.lit(None, dtype=pl.Float64)
            )
            normalized = raw.select(
                pl.lit(spec.product, dtype=pl.String).alias("product"),
                _parse_tushare_date_expr("trade_date").alias("trade_date"),
                pl.col("ts_code").cast(pl.String).alias("ts_code"),
                pl.lit(spec.spot_index_code, dtype=pl.String).alias("spot_index_code"),
                close_expr.alias("futures_close"),
                settle_expr.alias("futures_settle"),
                pre_settle_expr.alias("pre_settle"),
                pl.col("oi").cast(pl.Float64, strict=False).alias("open_interest"),
                pl.col("vol").cast(pl.Float64, strict=False).alias("volume"),
            )
            mapping_df = self._fetch_dominant_mapping(
                continuous_ts_code=spec.continuous_ts_code,
                compact_start=compact_start,
                compact_end=compact_end,
            )
            if not mapping_df.is_empty():
                normalized = (
                    normalized.join(mapping_df, on="trade_date", how="left")
                    .with_columns(
                        pl.coalesce("_mapping_contract", "ts_code").alias(
                            "dominant_contract"
                        )
                    )
                    .drop("_mapping_contract")
                )
            else:
                normalized = normalized.with_columns(
                    pl.col("ts_code").alias("dominant_contract")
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
        ).sort(["product", "trade_date"])
        if joined.is_empty():
            return pl.DataFrame(schema=_FUTURES_BASIS_SCHEMA)

        dte_series = _compute_dte_series(
            joined,
            delist_by_contract=delist_by_contract,
            sorted_open_dates=sorted_open_dates,
            fallback_days=days_to_expiry,
        )
        with_roll = _attach_roll_day_flag(joined, prior_dominant_contracts)

        return (
            with_roll.with_columns(
                dte_series,
                (pl.col("futures_close") - pl.col("spot_close")).alias("basis"),
            )
            .with_columns(
                pl.when(pl.col("spot_close") > 0.0)
                .then(pl.col("basis") / pl.col("spot_close"))
                .otherwise(pl.lit(None, dtype=pl.Float64))
                .alias("basis_rate"),
            )
            .with_columns(
                # Zero-division & delivery-day distortion protection (local-214 D3):
                # days_to_expiry <= 0 -> annualized_basis_rate = None.
                pl.when(
                    pl.col("basis_rate").is_not_null() & (pl.col("days_to_expiry") > 0)
                )
                .then(
                    pl.col("basis_rate")
                    * (
                        _TRADING_DAYS_PER_YEAR
                        / pl.col("days_to_expiry").cast(pl.Float64)
                    )
                )
                .otherwise(pl.lit(None, dtype=pl.Float64))
                .alias("annualized_basis_rate"),
                pl.lit("tushare", dtype=pl.String).alias("source"),
            )
            .select(list(_FUTURES_BASIS_SCHEMA))
            .sort(["product", "trade_date"])
        )
