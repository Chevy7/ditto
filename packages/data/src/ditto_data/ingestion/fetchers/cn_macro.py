"""China macroeconomic indicator & exchange margin series fetchers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import (
    date,
    timedelta,
)
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _COMPACT_DATE_LEN,
    _PCT_TO_DECIMAL,
    _attach_available_date_next_open,
    _date_expr,
    _opt_float,
    _query_range_with_bisection,
    _resolve_or_register_instruments,
    _safe_query,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.reference.store import InstrumentRegistrationSpec
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "CN_BOND_CODE_TO_RATE_VENDOR_CODE",
    "CN_MACRO_INDICATOR_METADATA",
    "US_BOND_CODE_TO_RATE_VENDOR_CODE",
    "CnMacroIndicatorMeta",
    "fetch_cn_macro_series_range",
    "shape_cn_bond_yield_to_rate_daily",
    "split_us_macro_and_rate_yields",
]

CN_BOND_CODE_TO_RATE_VENDOR_CODE: Final[dict[str, str]] = {
    "CN_BOND_YIELD_1Y": "CN1Y",
    "CN_BOND_YIELD_2Y": "CN2Y",
    "CN_BOND_YIELD_5Y": "CN5Y",
    "CN_BOND_YIELD_10Y": "CN10Y",
    "CN_BOND_YIELD_30Y": "CN30Y",
}

US_BOND_CODE_TO_RATE_VENDOR_CODE: Final[dict[str, str]] = {
    "US_BOND_YIELD_3M": "US3M",
    "US_BOND_YIELD_2Y": "US2Y",
    "US_BOND_YIELD_5Y": "US5Y",
    "US_BOND_YIELD_10Y": "US10Y",
    "US_BOND_YIELD_30Y": "US30Y",
    "DGS3MO": "US3M",
    "DGS2": "US2Y",
    "DGS5": "US5Y",
    "DGS10": "US10Y",
    "DGS30": "US30Y",
}


_CN_MACRO_DAILY_LOOKBACK_DAYS: Final[int] = 45

_CN_MACRO_MONTHLY_LOOKBACK_DAYS: Final[int] = 95

_CN_MACRO_SPRING_FESTIVAL_GRACE_DAYS: Final[int] = 5

_YYYYMM_LEN: Final[int] = 6

_YUAN_PER_YI: Final[float] = 1e8

_YUAN_PER_WAN_YI: Final[float] = 1e12


@dataclass(frozen=True, slots=True)
class CnMacroIndicatorMeta:
    """Explicit dimension & statistical-regime metadata for CN macro indicators."""

    indicator_code: str
    unit: str  # "decimal_rate" | "diffusion_index" | "currency_cny"
    frequency: str  # "daily" | "monthly" | "quarterly"
    regime_break_date: date | None = None
    regime_break_note: str | None = None


CN_MACRO_INDICATOR_METADATA: Final[dict[str, CnMacroIndicatorMeta]] = {
    "CN_CPI": CnMacroIndicatorMeta("CN_CPI", "decimal_rate", "monthly"),
    "CN_PPI": CnMacroIndicatorMeta("CN_PPI", "decimal_rate", "monthly"),
    "CN_PMI": CnMacroIndicatorMeta("CN_PMI", "diffusion_index", "monthly"),
    "CN_M1": CnMacroIndicatorMeta(
        "CN_M1",
        "decimal_rate",
        "monthly",
        regime_break_date=date(2025, 1, 1),
        regime_break_note=(
            "PBoC 2025-01 M1 redefinition including personal demand deposits "
            "and non-bank payment institution customer reserves"
        ),
    ),
    "CN_M2": CnMacroIndicatorMeta("CN_M2", "decimal_rate", "monthly"),
    "CN_TSF_INC": CnMacroIndicatorMeta("CN_TSF_INC", "currency_cny", "monthly"),
    "CN_TSF_YOY": CnMacroIndicatorMeta("CN_TSF_YOY", "decimal_rate", "monthly"),
    "CN_TSF_STK": CnMacroIndicatorMeta("CN_TSF_STK", "currency_cny", "monthly"),
    "CN_GDP_YOY": CnMacroIndicatorMeta("CN_GDP_YOY", "decimal_rate", "quarterly"),
    "SHIBOR_ON": CnMacroIndicatorMeta("SHIBOR_ON", "decimal_rate", "daily"),
    "LPR_1Y": CnMacroIndicatorMeta("LPR_1Y", "decimal_rate", "monthly"),
    "LPR_5Y": CnMacroIndicatorMeta("LPR_5Y", "decimal_rate", "monthly"),
    "CN_MARGIN_BALANCE": CnMacroIndicatorMeta(
        "CN_MARGIN_BALANCE", "currency_cny", "daily"
    ),
    "CN_BOND_YIELD_1Y": CnMacroIndicatorMeta(
        "CN_BOND_YIELD_1Y", "decimal_rate", "daily"
    ),
    "CN_BOND_YIELD_2Y": CnMacroIndicatorMeta(
        "CN_BOND_YIELD_2Y", "decimal_rate", "daily"
    ),
    "CN_BOND_YIELD_5Y": CnMacroIndicatorMeta(
        "CN_BOND_YIELD_5Y", "decimal_rate", "daily"
    ),
    "CN_BOND_YIELD_10Y": CnMacroIndicatorMeta(
        "CN_BOND_YIELD_10Y", "decimal_rate", "daily"
    ),
}


@dataclass(frozen=True, slots=True)
class _CnMonthlySeriesSpec:
    indicator_code: str
    api_name: str
    field: str
    release_lag_days: int
    scale: float
    unit: str


# Empirical publication lag table (fallback when cn_schedule has no entry):
# PMI +1d, CPI/PPI +12d, M1/M2/TSF +15d, GDP +20d; Jan/Feb add +5d Spring Festival
# grace when cn_schedule is unavailable.
_CN_MONTHLY_SPECS: Final[tuple[_CnMonthlySeriesSpec, ...]] = (
    _CnMonthlySeriesSpec(
        "CN_CPI", "cn_cpi", "nt_yoy", 12, _PCT_TO_DECIMAL, "decimal_rate"
    ),
    _CnMonthlySeriesSpec(
        "CN_PPI", "cn_ppi", "ppi_yoy", 12, _PCT_TO_DECIMAL, "decimal_rate"
    ),
    _CnMonthlySeriesSpec("CN_PMI", "cn_pmi", "pmi010000", 1, 1.0, "diffusion_index"),
)

_CN_SCHEDULE_KEYWORDS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("CN_CPI", ("CPI", "居民消费价格")),
    ("CN_PPI", ("PPI", "工业生产者")),
    ("CN_PMI", ("PMI", "采购经理")),
    ("CN_M1", ("M1", "M2", "货币供应")),
    ("CN_M2", ("M2", "货币供应")),
    ("CN_TSF_INC", ("社会融资", "社融", "TSF")),
    ("CN_TSF_YOY", ("社会融资", "社融", "TSF")),
    ("CN_TSF_STK", ("社会融资", "社融", "TSF")),
    ("CN_GDP_YOY", ("GDP", "国内生产总值")),
)

_SPRING_FESTIVAL_MIN_LAG_DAYS: Final[int] = 10

_CN_PMI_SAME_MONTH_DAY_MIN: Final[int] = 25


def _parse_iso_or_compact_date(raw: object) -> date | None:
    if isinstance(raw, date):
        return raw
    if raw is None:
        return None
    cleaned = str(raw).strip().replace("-", "")[:_COMPACT_DATE_LEN]
    if len(cleaned) == _COMPACT_DATE_LEN and cleaned.isdigit():
        try:
            return date(int(cleaned[:4]), int(cleaned[4:6]), int(cleaned[6:8]))
        except ValueError:
            return None
    return None


def _register_schedule_row(
    row: dict[str, object],
    *,
    cols: set[str],
    publish_map: dict[tuple[str, tuple[int, int]], date],
) -> None:
    country = str(row.get("country") or "").strip().upper()
    if country and country not in {"CN", "CHINA", "中国"}:
        return
    pub_d = _parse_iso_or_compact_date(
        row.get("publish_date") if "publish_date" in cols else row.get("date")
    )
    if pub_d is None and "date" in cols:
        pub_d = _parse_iso_or_compact_date(row.get("date"))
    if pub_d is None:
        return
    text = " ".join(
        str(row.get(k) or "") for k in ("indicator", "event", "title") if k in cols
    ).upper()
    if not text.strip():
        return
    explicit_period = (
        _parse_iso_or_compact_date(row.get("period_end"))
        if "period_end" in cols
        else None
    )
    ref_ym = (
        (explicit_period.year, explicit_period.month)
        if explicit_period is not None
        else (
            (pub_d.year - 1, 12) if pub_d.month == 1 else (pub_d.year, pub_d.month - 1)
        )
    )
    for ind_code, keywords in _CN_SCHEDULE_KEYWORDS:
        if not any(kw.upper() in text for kw in keywords):
            continue
        if ind_code == "CN_GDP_YOY" and explicit_period is None:
            q_month = {1: 12, 4: 3, 7: 6, 10: 9}.get(pub_d.month)
            if q_month is None:
                continue
            q_year = pub_d.year - 1 if pub_d.month == 1 else pub_d.year
            publish_map[(ind_code, (q_year, q_month))] = pub_d
        elif (
            ind_code == "CN_PMI"
            and explicit_period is None
            and pub_d.day >= _CN_PMI_SAME_MONTH_DAY_MIN
        ):
            publish_map[(ind_code, (pub_d.year, pub_d.month))] = pub_d
        else:
            publish_map[(ind_code, ref_ym)] = pub_d


def _fetch_cn_schedule_publish_map(
    client: TushareClient,
    *,
    start_date: date,
    end_date: date,
) -> dict[tuple[str, tuple[int, int]], date]:
    """
    Fetch ``cn_schedule`` official release dates by ``(indicator, (year, month))``.

    Maps a release event published in month ``(pub_y, pub_m)`` to the preceding
    reference period ``(ref_y, ref_m)`` (or explicit period_end column when
    provided), preferring official publish dates over empirical lags (especially
    for Spring Festival months).
    """
    raw = _safe_query(
        client,
        "cn_schedule",
        "date,publish_date,period_end,indicator,event,title,country",
        start_date=start_date.strftime("%Y%m%d"),
        end_date=(end_date + timedelta(days=45)).strftime("%Y%m%d"),
    )
    if raw.is_empty():
        return {}
    publish_map: dict[tuple[str, tuple[int, int]], date] = {}
    cols = set(raw.columns)
    for row in raw.iter_rows(named=True):
        _register_schedule_row(row, cols=cols, publish_map=publish_map)
    return publish_map


def _apply_schedule_or_empirical_avail_dates(
    parsed: pl.DataFrame,
    *,
    indicator_code: str,
    release_lag_days: int,
    schedule_map: dict[tuple[str, tuple[int, int]], date],
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """Resolve ``ann_date`` and next-open ``available_date`` from schedule or lag."""
    ann_dates: list[date] = []
    for row in parsed.select("obs_date", "period_end_date").iter_rows(named=True):
        obs_d = row["obs_date"]
        per_end = row["period_end_date"]
        scheduled = schedule_map.get((indicator_code, (per_end.year, per_end.month)))
        if scheduled is not None:
            ann_dates.append(scheduled)
        else:
            grace = (
                _CN_MACRO_SPRING_FESTIVAL_GRACE_DAYS
                if (
                    obs_d.month in (1, 2)
                    and release_lag_days >= _SPRING_FESTIVAL_MIN_LAG_DAYS
                )
                else 0
            )
            ann_dates.append(per_end + timedelta(days=release_lag_days + grace))
    with_ann = parsed.with_columns(pl.Series("ann_date", ann_dates, dtype=pl.Date))
    return _attach_available_date_next_open(
        with_ann, date_col="ann_date", reference_store=reference_store
    )


def _parse_cn_monthly_frame(
    raw: pl.DataFrame,
    spec: _CnMonthlySeriesSpec,
    *,
    schedule_map: dict[tuple[str, tuple[int, int]], date] | None = None,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    if raw.is_empty() or "month" not in raw.columns or spec.field not in raw.columns:
        return empty_lake_frame("macro_cn_indicator_vintages")
    digits = (
        pl.col("month")
        .cast(pl.String)
        .str.replace_all(r"[^0-9]", "")
        .str.slice(0, _YYYYMM_LEN)
    )
    obs_date_expr = (
        pl.when(digits.str.len_chars() == _YYYYMM_LEN)
        .then((digits + pl.lit("01")).str.to_date("%Y%m%d", strict=False))
        .otherwise(None)
    )
    value_expr = pl.col(spec.field).cast(pl.Float64, strict=False) * spec.scale
    parsed = raw.select(
        pl.lit(spec.indicator_code, dtype=pl.String).alias("indicator_code"),
        obs_date_expr.alias("obs_date"),
        value_expr.alias("value"),
    ).drop_nulls(subset=["obs_date", "value"])
    if parsed.is_empty():
        return empty_lake_frame("macro_cn_indicator_vintages")
    with_end = parsed.with_columns(
        pl.col("obs_date").dt.month_end().alias("period_end_date")
    )
    with_avail = _apply_schedule_or_empirical_avail_dates(
        with_end,
        indicator_code=spec.indicator_code,
        release_lag_days=spec.release_lag_days,
        schedule_map=schedule_map or {},
        reference_store=reference_store,
    )
    return with_avail.with_columns(
        pl.lit("monthly", dtype=pl.String).alias("frequency"),
        pl.lit(spec.unit, dtype=pl.String).alias("unit"),
    ).select(
        "indicator_code",
        "obs_date",
        "period_end_date",
        "ann_date",
        "available_date",
        "value",
        "frequency",
        "unit",
    )


def _parse_cn_gdp_frame(
    raw: pl.DataFrame,
    *,
    schedule_map: dict[tuple[str, tuple[int, int]], date],
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    if raw.is_empty() or "quarter" not in raw.columns or "gdp_yoy" not in raw.columns:
        return empty_lake_frame("macro_cn_indicator_vintages")
    q_end_month_day = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
    rows: list[dict[str, object]] = []
    for row in raw.select("quarter", "gdp_yoy").iter_rows(named=True):
        q_str = str(row.get("quarter") or "").strip().upper()
        val_raw = row.get("gdp_yoy")
        if not q_str or val_raw is None:
            continue
        try:
            val = float(val_raw) * _PCT_TO_DECIMAL
        except (TypeError, ValueError):
            continue
        if "Q" not in q_str:
            continue
        year_s, q_s = q_str.split("Q", maxsplit=1)
        if not (year_s.isdigit() and q_s.isdigit()):
            continue
        yr, qn = int(year_s), int(q_s)
        md = q_end_month_day.get(qn)
        if md is None:
            continue
        per_end = date(yr, md[0], md[1])
        obs_d = date(yr, md[0], 1)
        scheduled = schedule_map.get(("CN_GDP_YOY", (yr, md[0])))
        ann_d = scheduled if scheduled is not None else per_end + timedelta(days=20)
        rows.append(
            {
                "indicator_code": "CN_GDP_YOY",
                "obs_date": obs_d,
                "period_end_date": per_end,
                "ann_date": ann_d,
                "value": val,
                "frequency": "quarterly",
                "unit": "decimal_rate",
            }
        )
    if not rows:
        return empty_lake_frame("macro_cn_indicator_vintages")
    df = pl.DataFrame(
        rows,
        schema={
            "indicator_code": pl.String,
            "obs_date": pl.Date,
            "period_end_date": pl.Date,
            "ann_date": pl.Date,
            "value": pl.Float64,
            "frequency": pl.String,
            "unit": pl.String,
        },
    )
    return _attach_available_date_next_open(
        df, date_col="ann_date", reference_store=reference_store
    ).select(
        "indicator_code",
        "obs_date",
        "period_end_date",
        "ann_date",
        "available_date",
        "value",
        "frequency",
        "unit",
    )


def _parse_cn_exchange_margin_frame(
    raw: pl.DataFrame,
    *,
    catalog_store: LakeCatalogStore | None = None,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """Aggregate SSE/SZSE/BSE ``margin`` daily balance into ``CN_MARGIN_BALANCE``."""
    _ = catalog_store
    if raw.is_empty() or "trade_date" not in raw.columns:
        return empty_lake_frame("macro_cn_indicator_vintages")
    bal_col = (
        "rzrqye"
        if "rzrqye" in raw.columns
        else ("rzye" if "rzye" in raw.columns else None)
    )
    if bal_col is None:
        return empty_lake_frame("macro_cn_indicator_vintages")
    agg = (
        raw.select(
            _date_expr("trade_date").alias("obs_date"),
            _opt_float(raw, bal_col).alias("_bal"),
        )
        .drop_nulls(subset=["obs_date", "_bal"])
        .group_by("obs_date")
        .agg(pl.col("_bal").sum().alias("value"))
        .sort("obs_date")
    )
    if agg.is_empty():
        return empty_lake_frame("macro_cn_indicator_vintages")
    base = agg.with_columns(
        pl.lit("CN_MARGIN_BALANCE", dtype=pl.String).alias("indicator_code"),
        pl.col("obs_date").alias("period_end_date"),
        pl.col("obs_date").alias("ann_date"),
        pl.lit("daily", dtype=pl.String).alias("frequency"),
        pl.lit("currency_cny", dtype=pl.String).alias("unit"),
    )
    return _attach_available_date_next_open(
        base, date_col="ann_date", reference_store=reference_store
    ).select(
        "indicator_code",
        "obs_date",
        "period_end_date",
        "ann_date",
        "available_date",
        "value",
        "frequency",
        "unit",
    )


def _parse_daily_rate_series(
    raw: pl.DataFrame,
    *,
    indicator_code: str,
    candidate_fields: Sequence[str],
    frequency: str,
    unit: str = "decimal_rate",
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    if raw.is_empty() or "date" not in raw.columns:
        return empty_lake_frame("macro_cn_indicator_vintages")
    field = next((col for col in candidate_fields if col in raw.columns), None)
    if field is None:
        return empty_lake_frame("macro_cn_indicator_vintages")
    parsed = raw.select(
        pl.lit(indicator_code, dtype=pl.String).alias("indicator_code"),
        _date_expr("date").alias("obs_date"),
        (pl.col(field).cast(pl.Float64, strict=False) * _PCT_TO_DECIMAL).alias("value"),
    ).drop_nulls(subset=["obs_date", "value"])
    if parsed.is_empty():
        return empty_lake_frame("macro_cn_indicator_vintages")
    base = parsed.with_columns(
        pl.col("obs_date").alias("period_end_date"),
        pl.col("obs_date").alias("ann_date"),
        pl.lit(frequency, dtype=pl.String).alias("frequency"),
        pl.lit(unit, dtype=pl.String).alias("unit"),
    )
    return _attach_available_date_next_open(
        base, date_col="ann_date", reference_store=reference_store
    ).select(
        "indicator_code",
        "obs_date",
        "period_end_date",
        "ann_date",
        "available_date",
        "value",
        "frequency",
        "unit",
    )


def _derive_cn_tsf_yoy_from_stock(
    stk_frame: pl.DataFrame,
    *,
    min_obs_date: date,
) -> pl.DataFrame:
    """Causally derive ``CN_TSF_YOY`` from 12-month prior ``CN_TSF_STK``."""
    if stk_frame.is_empty():
        return empty_lake_frame("macro_cn_indicator_vintages")
    by_ym: dict[tuple[int, int], float] = {}
    for row in stk_frame.select("obs_date", "value").iter_rows(named=True):
        obs = row["obs_date"]
        val = row["value"]
        if isinstance(obs, date) and val is not None:
            by_ym[(obs.year, obs.month)] = float(val)
    rows: list[dict[str, object]] = []
    for row in stk_frame.iter_rows(named=True):
        obs = row["obs_date"]
        val = row["value"]
        if not isinstance(obs, date) or val is None or obs < min_obs_date:
            continue
        prev = by_ym.get((obs.year - 1, obs.month))
        if prev is None or prev <= 0.0:
            continue
        rows.append(
            {
                "indicator_code": "CN_TSF_YOY",
                "obs_date": obs,
                "period_end_date": row["period_end_date"],
                "ann_date": row["ann_date"],
                "available_date": row["available_date"],
                "value": float(val) / prev - 1.0,
                "frequency": "monthly",
                "unit": "decimal_rate",
            }
        )
    if not rows:
        return empty_lake_frame("macro_cn_indicator_vintages")
    return pl.DataFrame(
        rows, schema=empty_lake_frame("macro_cn_indicator_vintages").schema
    )


def _fetch_cn_tsf_frames(
    client: TushareClient,
    *,
    monthly_start: date,
    end_m: str,
    schedule_map: dict[tuple[str, tuple[int, int]], date],
    reference_store: ReferenceReaderPort | None = None,
) -> list[pl.DataFrame]:
    """Fetch ``sf_month`` (INC/STK) and derive ``CN_TSF_YOY`` causally."""
    min_monthly_obs = date(monthly_start.year, monthly_start.month, 1)
    tsf_start_m = date(monthly_start.year - 1, monthly_start.month, 1).strftime("%Y%m")
    sf_raw = _safe_query(
        client,
        "sf_month",
        "month,inc_month,stk_endval",
        start_m=tsf_start_m,
        end_m=end_m,
    )
    out: list[pl.DataFrame] = []
    tsf_inc = _parse_cn_monthly_frame(
        sf_raw,
        _CnMonthlySeriesSpec(
            "CN_TSF_INC", "sf_month", "inc_month", 15, _YUAN_PER_YI, "currency_cny"
        ),
        schedule_map=schedule_map,
        reference_store=reference_store,
    )
    if not tsf_inc.is_empty():
        inc_win = tsf_inc.filter(pl.col("obs_date") >= min_monthly_obs)
        if not inc_win.is_empty():
            out.append(inc_win)
    tsf_stk_full = _parse_cn_monthly_frame(
        sf_raw,
        _CnMonthlySeriesSpec(
            "CN_TSF_STK", "sf_month", "stk_endval", 15, _YUAN_PER_WAN_YI, "currency_cny"
        ),
        schedule_map=schedule_map,
        reference_store=reference_store,
    )
    if not tsf_stk_full.is_empty():
        stk_win = tsf_stk_full.filter(pl.col("obs_date") >= min_monthly_obs)
        if not stk_win.is_empty():
            out.append(stk_win)
    if "stk_yoy" in sf_raw.columns:
        tsf_yoy = _parse_cn_monthly_frame(
            sf_raw,
            _CnMonthlySeriesSpec(
                "CN_TSF_YOY", "sf_month", "stk_yoy", 15, _PCT_TO_DECIMAL, "decimal_rate"
            ),
            schedule_map=schedule_map,
            reference_store=reference_store,
        )
        if not tsf_yoy.is_empty():
            tsf_yoy = tsf_yoy.filter(pl.col("obs_date") >= min_monthly_obs)
    else:
        tsf_yoy = _derive_cn_tsf_yoy_from_stock(
            tsf_stk_full, min_obs_date=min_monthly_obs
        )
    if not tsf_yoy.is_empty():
        out.append(tsf_yoy)
    return out


def _fetch_cn_daily_rates_and_margin(
    client: TushareClient,
    *,
    daily_start: date,
    end_date: date,
    catalog_store: LakeCatalogStore | None,
    reference_store: ReferenceReaderPort | None = None,
) -> list[pl.DataFrame]:
    frames: list[pl.DataFrame] = []
    shibor_raw = _query_range_with_bisection(
        client,
        "shibor",
        "date,on",
        start_date=daily_start,
        end_date=end_date,
    )
    shibor_df = _parse_daily_rate_series(
        shibor_raw,
        indicator_code="SHIBOR_ON",
        candidate_fields=("on",),
        frequency="daily",
        reference_store=reference_store,
    )
    if not shibor_df.is_empty():
        frames.append(shibor_df)

    lpr_raw = _query_range_with_bisection(
        client,
        "shibor_lpr",
        "date,1y,5y",
        start_date=daily_start,
        end_date=end_date,
    )
    for code, candidates in (
        ("LPR_1Y", ("1y", "lpr_1y")),
        ("LPR_5Y", ("5y", "lpr_5y")),
    ):
        lpr_df = _parse_daily_rate_series(
            lpr_raw,
            indicator_code=code,
            candidate_fields=candidates,
            frequency="monthly",
            reference_store=reference_store,
        )
        if not lpr_df.is_empty():
            frames.append(lpr_df)

    margin_raw = _safe_query(
        client,
        "margin",
        "trade_date,exchange_id,rzye,rzmre,rzche,rqye,rqmcl,rzrqye",
        start_date=daily_start.strftime("%Y%m%d"),
        end_date=end_date.strftime("%Y%m%d"),
    )
    margin_df = _parse_cn_exchange_margin_frame(
        margin_raw, catalog_store=catalog_store, reference_store=reference_store
    )
    if not margin_df.is_empty():
        frames.append(margin_df)
    return frames


def fetch_cn_macro_series_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    catalog_store: LakeCatalogStore | None = None,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """
    Fetch CN macro series into canonical ``macro_cn_indicator_vintages``.

    Covers CPI/PPI/PMI, single-call ``cn_m`` (both ``CN_M1`` and ``CN_M2``),
    ``sf_month`` (TSF), ``cn_gdp``, SHIBOR, LPR, and 3-exchange aggregate
    ``margin`` balance (``CN_MARGIN_BALANCE``). China sovereign yields live
    separately in ``rate_cn_yield_daily``.
    """
    monthly_start = min(
        start_date, end_date - timedelta(days=_CN_MACRO_MONTHLY_LOOKBACK_DAYS)
    )
    daily_start = min(
        start_date, end_date - timedelta(days=_CN_MACRO_DAILY_LOOKBACK_DAYS)
    )
    start_m = monthly_start.strftime("%Y%m")
    end_m = end_date.strftime("%Y%m")
    schedule_map = _fetch_cn_schedule_publish_map(
        client, start_date=monthly_start, end_date=end_date
    )
    frames: list[pl.DataFrame] = []

    for spec in _CN_MONTHLY_SPECS:
        raw = client.query(
            api_name=spec.api_name,
            fields=f"month,{spec.field}",
            start_m=start_m,
            end_m=end_m,
        )
        parsed = _parse_cn_monthly_frame(
            raw, spec, schedule_map=schedule_map, reference_store=reference_store
        )
        if not parsed.is_empty():
            frames.append(parsed)

    # Zero extra request: extract BOTH CN_M1 and CN_M2 from one cn_m response.
    cn_m_raw = client.query(
        api_name="cn_m",
        fields="month,m1_yoy,m2_yoy",
        start_m=start_m,
        end_m=end_m,
    )
    for m_spec in (
        _CnMonthlySeriesSpec(
            "CN_M1", "cn_m", "m1_yoy", 15, _PCT_TO_DECIMAL, "decimal_rate"
        ),
        _CnMonthlySeriesSpec(
            "CN_M2", "cn_m", "m2_yoy", 15, _PCT_TO_DECIMAL, "decimal_rate"
        ),
    ):
        m_df = _parse_cn_monthly_frame(
            cn_m_raw, m_spec, schedule_map=schedule_map, reference_store=reference_store
        )
        if not m_df.is_empty():
            frames.append(m_df)

    # TSF (Total Social Financing): monthly increment (CNY) + stock + causal YoY.
    frames.extend(
        _fetch_cn_tsf_frames(
            client,
            monthly_start=monthly_start,
            end_m=end_m,
            schedule_map=schedule_map,
            reference_store=reference_store,
        )
    )

    # Quarterly CN GDP YoY.
    gdp_start_q = f"{monthly_start.year}Q{(monthly_start.month - 1) // 3 + 1}"
    gdp_end_q = f"{end_date.year}Q{(end_date.month - 1) // 3 + 1}"
    gdp_raw = _safe_query(
        client,
        "cn_gdp",
        "quarter,gdp,gdp_yoy",
        start_q=gdp_start_q,
        end_q=gdp_end_q,
    )
    gdp_df = _parse_cn_gdp_frame(
        gdp_raw, schedule_map=schedule_map, reference_store=reference_store
    )
    if not gdp_df.is_empty():
        frames.append(gdp_df)

    frames.extend(
        _fetch_cn_daily_rates_and_margin(
            client,
            daily_start=daily_start,
            end_date=end_date,
            catalog_store=catalog_store,
            reference_store=reference_store,
        )
    )

    if not frames:
        return empty_lake_frame("macro_cn_indicator_vintages")
    return pl.concat(frames, how="diagonal_relaxed").unique(
        subset=["indicator_code", "obs_date", "available_date"], keep="last"
    )


_MISSING_NUMERIC_TOKENS: Final[tuple[str, ...]] = ("", ".", "NA", "N/A", "NaN", "null")


def _strict_float_col(frame: pl.DataFrame, col_name: str) -> pl.Expr:
    dtype = frame.schema.get(col_name)
    if dtype == pl.String:
        return (
            pl.col(col_name)
            .str.strip_chars()
            .replace(list(_MISSING_NUMERIC_TOKENS), None)
            .cast(pl.Float64, strict=True)
        )
    return pl.col(col_name).cast(pl.Float64, strict=True)


def shape_cn_bond_yield_to_rate_daily(
    bond_frame: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None,
) -> pl.DataFrame:
    """Project CN sovereign yield curve rows into canonical ``rate_cn_yield_daily``."""
    if bond_frame.is_empty():
        return empty_lake_frame("rate_cn_yield_daily")
    if not {"indicator_code", "value"}.issubset(bond_frame.columns):
        return empty_lake_frame("rate_cn_yield_daily")
    date_col = "trade_date" if "trade_date" in bond_frame.columns else "obs_date"
    if date_col not in bond_frame.columns:
        return empty_lake_frame("rate_cn_yield_daily")
    mapped = bond_frame.with_columns(
        pl.col("indicator_code")
        .cast(pl.String)
        .replace(CN_BOND_CODE_TO_RATE_VENDOR_CODE)
        .alias("_vendor_code"),
        pl.col(date_col).cast(pl.Date).alias("trade_date"),
        _strict_float_col(bond_frame, "value").alias("yield_rate"),
    ).filter(
        pl.col("_vendor_code").is_in(list(CN_BOND_CODE_TO_RATE_VENDOR_CODE.values()))
        & pl.col("trade_date").is_not_null()
        & pl.col("yield_rate").is_not_null()
    )
    if mapped.is_empty():
        return empty_lake_frame("rate_cn_yield_daily")
    codes = [str(c) for c in mapped.get_column("_vendor_code").unique().to_list() if c]
    specs = [
        InstrumentRegistrationSpec(
            asset_class="rate",
            vendor_code=code,
            exchange="CHINABOND",
            ticker=code,
            name=f"China Sovereign Bond Yield {code.removeprefix('CN')}",
            market_region="CN",
            currency="CNY",
        )
        for code in codes
    ]
    id_map = _resolve_or_register_instruments(reference_store, specs)
    if not id_map:
        return empty_lake_frame("rate_cn_yield_daily")
    map_df = pl.DataFrame(
        {
            "_vendor_code": list(id_map.keys()),
            "instrument_id": list(id_map.values()),
        },
        schema={"_vendor_code": pl.String, "instrument_id": pl.Int64},
    )
    return (
        mapped.join(map_df, on="_vendor_code", how="inner")
        .select("instrument_id", "trade_date", "yield_rate")
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )


def split_us_macro_and_rate_yields(
    us_frame: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Split US FRED/ALFRED rows into macro vintages and US yield daily frames."""
    if us_frame.is_empty():
        return (
            empty_lake_frame("macro_us_indicator_vintages"),
            empty_lake_frame("rate_us_yield_daily"),
        )
    yield_codes = set(US_BOND_CODE_TO_RATE_VENDOR_CODE.keys())
    is_yield = pl.col("indicator_code").cast(pl.String).is_in(list(yield_codes))
    if "series_id" in us_frame.columns:
        is_yield = is_yield | pl.col("series_id").cast(pl.String).is_in(
            list(yield_codes)
        )

    yield_part = us_frame.filter(is_yield)
    macro_part = us_frame.filter(~is_yield)

    rate_df = empty_lake_frame("rate_us_yield_daily")
    if not yield_part.is_empty():
        vc_expr = (
            pl.col("indicator_code")
            .cast(pl.String)
            .replace(US_BOND_CODE_TO_RATE_VENDOR_CODE)
        )
        if "series_id" in yield_part.columns:
            vc_expr = (
                pl.when(vc_expr.is_in(list(US_BOND_CODE_TO_RATE_VENDOR_CODE.values())))
                .then(vc_expr)
                .otherwise(
                    pl.col("series_id")
                    .cast(pl.String)
                    .replace(US_BOND_CODE_TO_RATE_VENDOR_CODE)
                )
            )
        rt_y_expr = (
            pl.col("realtime_start").cast(pl.Date)
            if "realtime_start" in yield_part.columns
            else pl.col("obs_date").cast(pl.Date)
        )
        shaped_y = yield_part.with_columns(
            vc_expr.alias("_vendor_code"),
            pl.col("obs_date").cast(pl.Date).alias("trade_date"),
            rt_y_expr.alias("_realtime_start"),
            _strict_float_col(yield_part, "value").alias("yield_rate"),
        ).filter(
            pl.col("_vendor_code").is_in(
                list(US_BOND_CODE_TO_RATE_VENDOR_CODE.values())
            )
            & pl.col("trade_date").is_not_null()
            & pl.col("yield_rate").is_not_null()
        )
        if not shaped_y.is_empty():
            codes = [
                str(c) for c in shaped_y.get_column("_vendor_code").unique().to_list()
            ]
            specs = [
                InstrumentRegistrationSpec(
                    asset_class="rate",
                    vendor_code=code,
                    exchange="FRED",
                    ticker=code,
                    name=f"US Treasury Yield {code.removeprefix('US')}",
                    market_region="US",
                    currency="USD",
                )
                for code in codes
            ]
            id_map = _resolve_or_register_instruments(reference_store, specs)
            if id_map:
                map_df = pl.DataFrame(
                    {
                        "_vendor_code": list(id_map.keys()),
                        "instrument_id": list(id_map.values()),
                    },
                    schema={"_vendor_code": pl.String, "instrument_id": pl.Int64},
                )
                joined_y = (
                    shaped_y.join(map_df, on="_vendor_code", how="inner")
                    .with_columns(
                        pl.max_horizontal(
                            pl.col("trade_date"),
                            pl.col("_realtime_start").fill_null(pl.col("trade_date")),
                        ).alias("_avail_anchor")
                    )
                    .sort(["instrument_id", "trade_date", "_avail_anchor"])
                    .unique(subset=["instrument_id", "trade_date"], keep="last")
                    .select(
                        "instrument_id", "trade_date", "_avail_anchor", "yield_rate"
                    )
                )
                rate_df = _attach_available_date_next_open(
                    joined_y, date_col="_avail_anchor", reference_store=reference_store
                ).select("instrument_id", "trade_date", "available_date", "yield_rate")

    macro_df = empty_lake_frame("macro_us_indicator_vintages")
    if not macro_part.is_empty():
        rt_col = (
            pl.col("realtime_start").cast(pl.Date)
            if "realtime_start" in macro_part.columns
            else pl.col("obs_date").cast(pl.Date)
        )
        staged_m = macro_part.with_columns(
            pl.col("indicator_code").cast(pl.String),
            (
                pl.col("series_id").cast(pl.String)
                if "series_id" in macro_part.columns
                else pl.col("indicator_code").cast(pl.String).alias("series_id")
            ),
            pl.col("obs_date").cast(pl.Date),
            rt_col.alias("realtime_start"),
            _strict_float_col(macro_part, "value").alias("value"),
            (
                pl.col("is_pit_revised").cast(pl.Boolean).fill_null(False)
                if "is_pit_revised" in macro_part.columns
                else pl.lit(False, dtype=pl.Boolean).alias("is_pit_revised")
            ),
            (
                pl.col("frequency").cast(pl.String)
                if "frequency" in macro_part.columns
                else pl.lit(None, dtype=pl.String).alias("frequency")
            ),
            (
                pl.col("unit").cast(pl.String)
                if "unit" in macro_part.columns
                else pl.lit(None, dtype=pl.String).alias("unit")
            ),
        ).drop_nulls(subset=["indicator_code", "obs_date", "realtime_start"])
        if not staged_m.is_empty():
            anchored_m = staged_m.with_columns(
                pl.max_horizontal(pl.col("obs_date"), pl.col("realtime_start")).alias(
                    "_avail_anchor"
                )
            )
            macro_df = (
                _attach_available_date_next_open(
                    anchored_m,
                    date_col="_avail_anchor",
                    reference_store=reference_store,
                )
                .select(
                    "indicator_code",
                    "series_id",
                    "obs_date",
                    "available_date",
                    "realtime_start",
                    "value",
                    "is_pit_revised",
                    "frequency",
                    "unit",
                )
                .sort(
                    ["indicator_code", "obs_date", "available_date", "realtime_start"]
                )
                .unique(
                    subset=["indicator_code", "obs_date", "available_date"],
                    keep="last",
                )
            )

    return macro_df, rate_df
