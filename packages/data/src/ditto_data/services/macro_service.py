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
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.sources.fred.indicators import FRED_INDICATORS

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
        for key in ("macro_cn_indicators_pit", "macro_us_indicators_pit"):
            wm = self._store.get_watermark(key)
            if wm is not None and wm.latest_business_date is not None:
                return QueryClock.post_close(wm.latest_business_date)
        msg = (
            "Cannot resolve QueryClock for macro queries without watermark or "
            "explicit clock"
        )
        raise ValueError(msg)

    def find_indicators(
        self,
        *,
        codes: Sequence[str] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
        clock: QueryClock | None = None,
        asof: date | str | None = None,
    ) -> pl.DataFrame:
        """Query CN + US FRED/ALFRED macro observations truncated at ``clock``."""
        resolved = self._resolve_clock(clock, asof or end)
        start_d = _parse_date_opt(start)
        end_d = _parse_date_opt(end)
        frames: list[pl.DataFrame] = []

        cn_df = self._lake.query(
            "macro_cn_indicators_pit",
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

        us_df = self._lake.query(
            "macro_us_indicators_pit",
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
        df = pl.DataFrame(rows)
        if category is not None:
            df = df.filter(pl.col("category") == category)
        return df.sort("code")

    def close(self) -> None:
        """No-op compatibility close hook."""
