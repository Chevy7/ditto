"""
MacroService - Data Layer v2 PIT macro query facade.

Reads CN sovereign yields & empirical-lag CN macro (``macro_cn_macro``),
US FRED + ALFRED vintage series (``macro_us_fred``), and FX/commodity reference
series (``macro_fx_commodity``) strictly via :class:`LakeQueryService` and
:class:`QueryClock`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import polars as pl
from ditto_kernel.query_clock import QueryClock

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.catalog.macro_indicators import FRED_INDICATORS
from ditto_data.lake.query_service import LakeQueryService

__all__ = ["MacroService"]

_CN_SERIES_META: tuple[dict[str, object], ...] = (
    {
        "code": "CN_BOND_YIELD_1Y",
        "name": "中债1年期国债收益率",
        "category": "rates",
        "frequency": "daily",
        "need_pit": False,
        "source": "cn_bond",
    },
    {
        "code": "CN_BOND_YIELD_2Y",
        "name": "中债2年期国债收益率",
        "category": "rates",
        "frequency": "daily",
        "need_pit": False,
        "source": "cn_bond",
    },
    {
        "code": "CN_BOND_YIELD_5Y",
        "name": "中债5年期国债收益率",
        "category": "rates",
        "frequency": "daily",
        "need_pit": False,
        "source": "cn_bond",
    },
    {
        "code": "CN_BOND_YIELD_10Y",
        "name": "中债10年期国债收益率",
        "category": "rates",
        "frequency": "daily",
        "need_pit": False,
        "source": "cn_bond",
    },
    {
        "code": "CN_BOND_YIELD_30Y",
        "name": "中债30年期国债收益率",
        "category": "rates",
        "frequency": "daily",
        "need_pit": False,
        "source": "cn_bond",
    },
    {
        "code": "CN_PMI",
        "name": "中国制造业PMI",
        "category": "growth",
        "frequency": "monthly",
        "need_pit": True,
        "source": "tushare",
    },
    {
        "code": "CN_CPI",
        "name": "中国CPI同比",
        "category": "inflation",
        "frequency": "monthly",
        "need_pit": True,
        "source": "tushare",
    },
    {
        "code": "CN_PPI",
        "name": "中国PPI同比",
        "category": "inflation",
        "frequency": "monthly",
        "need_pit": True,
        "source": "tushare",
    },
    {
        "code": "CN_M2",
        "name": "中国M2同比",
        "category": "liquidity",
        "frequency": "monthly",
        "need_pit": True,
        "source": "tushare",
    },
    {
        "code": "CN_GDP",
        "name": "中国GDP同比",
        "category": "growth",
        "frequency": "quarterly",
        "need_pit": True,
        "source": "tushare",
    },
    {
        "code": "LPR_1Y",
        "name": "1年期LPR",
        "category": "rates",
        "frequency": "monthly",
        "need_pit": False,
        "source": "tushare",
    },
    {
        "code": "LPR_5Y",
        "name": "5年期LPR",
        "category": "rates",
        "frequency": "monthly",
        "need_pit": False,
        "source": "tushare",
    },
    {
        "code": "SHIBOR_ON",
        "name": "隔夜SHIBOR",
        "category": "rates",
        "frequency": "daily",
        "need_pit": False,
        "source": "tushare",
    },
)


_CN_RATE_VENDOR_TO_CODE: dict[str, str] = {
    "CN1Y": "CN_BOND_YIELD_1Y",
    "CN2Y": "CN_BOND_YIELD_2Y",
    "CN5Y": "CN_BOND_YIELD_5Y",
    "CN10Y": "CN_BOND_YIELD_10Y",
    "CN30Y": "CN_BOND_YIELD_30Y",
}

_US_RATE_VENDOR_TO_CODE: dict[str, str] = {
    "US3M": "US_BOND_YIELD_3M",
    "US2Y": "US_BOND_YIELD_2Y",
    "US5Y": "US_BOND_YIELD_5Y",
    "US10Y": "US_BOND_YIELD_10Y",
    "US30Y": "US_BOND_YIELD_30Y",
}


def _parse_date_opt(value: date | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


class MacroService:
    """Tier 1 Parquet Lake macro query facade enforcing ``QueryClock``."""

    def __init__(
        self,
        *,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
    ) -> None:
        self._lake = lake_query
        self._store = catalog_store

    def _resolve_clock(
        self,
        clock: QueryClock | None,
        asof: date | str | None = None,
    ) -> QueryClock:
        if clock is not None:
            return clock
        asof_d = _parse_date_opt(asof)
        if asof_d is not None:
            return QueryClock.post_close(asof_d)
        for key in (
            "macro_cn_indicator_vintages",
            "rate_cn_yield_daily",
            "macro_us_indicator_vintages",
            "rate_us_yield_daily",
        ):
            wm = self._store.get_watermark(key)
            if wm is not None and wm.latest_business_date is not None:
                return QueryClock.post_close(wm.latest_business_date)
        msg = (
            "Cannot resolve QueryClock for macro queries without watermark or "
            "explicit clock"
        )
        raise ValueError(msg)

    def _rate_rows_as_macro(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_d: date | None,
        end_d: date | None,
        region: str,
        vendor_to_code: dict[str, str],
    ) -> pl.DataFrame | None:
        df = self._lake.query(
            dataset_key,
            clock=clock,
            start_date=start_d,
            end_date=end_d,
        )
        if df.is_empty():
            return None
        ref = self._lake.reference_store
        if ref is None or "instrument_id" not in df.columns:
            return None
        ids = [
            int(i)
            for i in df.get_column("instrument_id").drop_nulls().unique().to_list()
        ]
        id_to_vc = ref.get_ts_codes_by_ids(ids)
        if not id_to_vc:
            return None
        map_df = pl.DataFrame(
            {
                "instrument_id": list(id_to_vc.keys()),
                "code": [
                    vendor_to_code.get(vc.upper(), vc.upper())
                    for vc in id_to_vc.values()
                ],
            },
            schema={"instrument_id": pl.Int64, "code": pl.String},
        )
        return df.join(map_df, on="instrument_id", how="inner").select(
            pl.col("code").cast(pl.String),
            pl.col("trade_date").cast(pl.Date).alias("date"),
            pl.col("yield_rate").cast(pl.Float64).alias("value"),
            pl.lit(region, dtype=pl.String).alias("region"),
        )

    def find_indicators(
        self,
        *,
        codes: Sequence[str] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
        clock: QueryClock | None = None,
        asof: date | str | None = None,
    ) -> pl.DataFrame:
        """Query CN + US FRED/ALFRED macro & rate rows truncated at ``clock``."""
        resolved = self._resolve_clock(clock, asof or end)
        start_d = _parse_date_opt(start)
        end_d = _parse_date_opt(end)
        frames: list[pl.DataFrame] = []

        cn_df = self._lake.query(
            "macro_cn_indicator_vintages",
            clock=resolved,
            start_date=start_d,
            end_date=end_d,
        )
        if not cn_df.is_empty():
            cn_code_col = (
                "indicator_code" if "indicator_code" in cn_df.columns else "series_id"
            )
            frames.append(
                cn_df.select(
                    pl.col(cn_code_col).cast(pl.String).alias("code"),
                    pl.col("obs_date").cast(pl.Date).alias("date"),
                    pl.col("value").cast(pl.Float64),
                    pl.lit("cn").alias("region"),
                )
            )
        cn_rates = self._rate_rows_as_macro(
            "rate_cn_yield_daily",
            clock=resolved,
            start_d=start_d,
            end_d=end_d,
            region="cn",
            vendor_to_code=_CN_RATE_VENDOR_TO_CODE,
        )
        if cn_rates is not None and not cn_rates.is_empty():
            frames.append(cn_rates)

        us_df = self._lake.query(
            "macro_us_indicator_vintages",
            clock=resolved,
            start_date=start_d,
            end_date=end_d,
        )
        if not us_df.is_empty():
            us_code_col = (
                "indicator_code" if "indicator_code" in us_df.columns else "series_id"
            )
            frames.append(
                us_df.select(
                    pl.col(us_code_col).cast(pl.String).alias("code"),
                    pl.col("obs_date").cast(pl.Date).alias("date"),
                    pl.col("value").cast(pl.Float64),
                    pl.lit("us").alias("region"),
                )
            )
        us_rates = self._rate_rows_as_macro(
            "rate_us_yield_daily",
            clock=resolved,
            start_d=start_d,
            end_d=end_d,
            region="us",
            vendor_to_code=_US_RATE_VENDOR_TO_CODE,
        )
        if us_rates is not None and not us_rates.is_empty():
            frames.append(us_rates)

        if not frames:
            return pl.DataFrame(
                schema={
                    "code": pl.String,
                    "date": pl.Date,
                    "value": pl.Float64,
                    "region": pl.String,
                }
            )

        combined = pl.concat(frames, how="vertical")
        if codes is not None:
            combined = combined.filter(pl.col("code").is_in(list(codes)))
        return combined.sort(["code", "date"])

    def list_indicators(self, category: str | None = None) -> pl.DataFrame:
        """Return metadata catalog for all supported CN + US FRED macro series."""
        rows: list[dict[str, object]] = list(_CN_SERIES_META)
        for code, meta in FRED_INDICATORS.items():
            rows.append(
                {
                    "code": code,
                    "name": meta.name,
                    "category": meta.category,
                    "frequency": meta.frequency,
                    "need_pit": meta.need_pit,
                    "source": "fred_alfred" if meta.need_pit else "fred",
                }
            )
        df = pl.DataFrame(rows, infer_schema_length=None)
        if category is not None:
            df = df.filter(pl.col("category") == category)
        return df.sort("code")

    def close(self) -> None:
        """No-op compatibility close hook."""
