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

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.fetchers._common import (
    _COMPACT_DATE_LEN,
    _PCT_TO_DECIMAL,
    _date_expr,
    _opt_float,
    _query_range_with_bisection,
    _safe_query,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "CN_MACRO_INDICATOR_METADATA",
    "CnMacroIndicatorMeta",
    "fetch_cn_macro_series_range",
]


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
) -> pl.DataFrame:
    """Resolve ``available_date`` and ``source`` from ``cn_schedule`` or lag."""
    avail_dates: list[date] = []
    sources: list[str] = []
    for row in parsed.select("obs_date", "period_end").iter_rows(named=True):
        obs_d = row["obs_date"]
        per_end = row["period_end"]
        scheduled = schedule_map.get((indicator_code, (per_end.year, per_end.month)))
        if scheduled is not None:
            avail_dates.append(scheduled)
            sources.append("tushare:cn_schedule")
        else:
            grace = (
                _CN_MACRO_SPRING_FESTIVAL_GRACE_DAYS
                if (
                    obs_d.month in (1, 2)
                    and release_lag_days >= _SPRING_FESTIVAL_MIN_LAG_DAYS
                )
                else 0
            )
            avail_dates.append(per_end + timedelta(days=release_lag_days + grace))
            sources.append("tushare")
    return parsed.with_columns(
        pl.Series("available_date", avail_dates, dtype=pl.Date),
        pl.Series("source", sources, dtype=pl.String),
    )


def _parse_cn_monthly_frame(
    raw: pl.DataFrame,
    spec: _CnMonthlySeriesSpec,
    *,
    schedule_map: dict[tuple[str, tuple[int, int]], date] | None = None,
) -> pl.DataFrame:
    if raw.is_empty() or "month" not in raw.columns or spec.field not in raw.columns:
        return empty_lake_frame("macro_cn_indicators_pit")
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
        return empty_lake_frame("macro_cn_indicators_pit")
    with_end = parsed.with_columns(
        pl.col("obs_date").dt.month_end().alias("period_end")
    )
    with_avail = _apply_schedule_or_empirical_avail_dates(
        with_end,
        indicator_code=spec.indicator_code,
        release_lag_days=spec.release_lag_days,
        schedule_map=schedule_map or {},
    )
    return with_avail.with_columns(
        pl.lit("monthly", dtype=pl.String).alias("frequency"),
        pl.lit(spec.unit, dtype=pl.String).alias("unit"),
    ).select(
        "indicator_code",
        "obs_date",
        "period_end",
        "available_date",
        "value",
        "frequency",
        "unit",
        "source",
    )


def _parse_cn_gdp_frame(
    raw: pl.DataFrame,
    *,
    schedule_map: dict[tuple[str, tuple[int, int]], date],
) -> pl.DataFrame:
    if raw.is_empty() or "quarter" not in raw.columns or "gdp_yoy" not in raw.columns:
        return empty_lake_frame("macro_cn_indicators_pit")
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
        avail_d = scheduled if scheduled is not None else per_end + timedelta(days=20)
        src_tag = "tushare:cn_schedule" if scheduled is not None else "tushare"
        rows.append(
            {
                "indicator_code": "CN_GDP_YOY",
                "obs_date": obs_d,
                "period_end": per_end,
                "available_date": avail_d,
                "value": val,
                "frequency": "quarterly",
                "unit": "decimal_rate",
                "source": src_tag,
            }
        )
    if not rows:
        return empty_lake_frame("macro_cn_indicators_pit")
    return pl.DataFrame(rows, schema=empty_lake_frame("macro_cn_indicators_pit").schema)


def _parse_cn_exchange_margin_frame(
    raw: pl.DataFrame,
    *,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """Aggregate SSE/SZSE/BSE ``margin`` daily balance into ``CN_MARGIN_BALANCE``."""
    _ = catalog_store
    if raw.is_empty() or "trade_date" not in raw.columns:
        return empty_lake_frame("macro_cn_indicators_pit")
    bal_col = (
        "rzrqye"
        if "rzrqye" in raw.columns
        else ("rzye" if "rzye" in raw.columns else None)
    )
    if bal_col is None:
        return empty_lake_frame("macro_cn_indicators_pit")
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
        return empty_lake_frame("macro_cn_indicators_pit")
    # Store obs_date as available_date; LakeQueryService._apply_cn_macro_visibility
    # enforces PRE_OPEN(next_trading_day(available_date)) for CN_MARGIN_BALANCE.
    return agg.with_columns(
        pl.lit("CN_MARGIN_BALANCE", dtype=pl.String).alias("indicator_code"),
        pl.col("obs_date").alias("period_end"),
        pl.col("obs_date").alias("available_date"),
        pl.lit("daily", dtype=pl.String).alias("frequency"),
        pl.lit("currency_cny", dtype=pl.String).alias("unit"),
        pl.lit("tushare", dtype=pl.String).alias("source"),
    ).select(
        "indicator_code",
        "obs_date",
        "period_end",
        "available_date",
        "value",
        "frequency",
        "unit",
        "source",
    )


def _parse_daily_rate_series(
    raw: pl.DataFrame,
    *,
    indicator_code: str,
    candidate_fields: Sequence[str],
    frequency: str,
    unit: str = "decimal_rate",
) -> pl.DataFrame:
    if raw.is_empty() or "date" not in raw.columns:
        return empty_lake_frame("macro_cn_indicators_pit")
    field = next((col for col in candidate_fields if col in raw.columns), None)
    if field is None:
        return empty_lake_frame("macro_cn_indicators_pit")
    parsed = raw.select(
        pl.lit(indicator_code, dtype=pl.String).alias("indicator_code"),
        _date_expr("date").alias("obs_date"),
        (pl.col(field).cast(pl.Float64, strict=False) * _PCT_TO_DECIMAL).alias("value"),
    ).drop_nulls(subset=["obs_date", "value"])
    if parsed.is_empty():
        return empty_lake_frame("macro_cn_indicators_pit")
    return parsed.with_columns(
        pl.col("obs_date").alias("period_end"),
        # SHIBOR and LPR publish on the observation date (+0d lag).
        pl.col("obs_date").alias("available_date"),
        pl.lit(frequency, dtype=pl.String).alias("frequency"),
        pl.lit(unit, dtype=pl.String).alias("unit"),
        pl.lit("tushare", dtype=pl.String).alias("source"),
    ).select(
        "indicator_code",
        "obs_date",
        "period_end",
        "available_date",
        "value",
        "frequency",
        "unit",
        "source",
    )


def _derive_cn_tsf_yoy_from_stock(
    stk_frame: pl.DataFrame,
    *,
    min_obs_date: date,
) -> pl.DataFrame:
    """Causally derive ``CN_TSF_YOY`` from 12-month prior ``CN_TSF_STK``."""
    if stk_frame.is_empty():
        return empty_lake_frame("macro_cn_indicators_pit")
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
                "period_end": row["period_end"],
                "available_date": row["available_date"],
                "value": float(val) / prev - 1.0,
                "frequency": "monthly",
                "unit": "decimal_rate",
                "source": row["source"],
            }
        )
    if not rows:
        return empty_lake_frame("macro_cn_indicators_pit")
    return pl.DataFrame(
        rows,
        schema={
            "indicator_code": pl.String,
            "obs_date": pl.Date,
            "period_end": pl.Date,
            "available_date": pl.Date,
            "value": pl.Float64,
            "frequency": pl.String,
            "unit": pl.String,
            "source": pl.String,
        },
    )


def _fetch_cn_tsf_frames(
    client: TushareClient,
    *,
    monthly_start: date,
    end_m: str,
    schedule_map: dict[tuple[str, tuple[int, int]], date],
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
    margin_df = _parse_cn_exchange_margin_frame(margin_raw, catalog_store=catalog_store)
    if not margin_df.is_empty():
        frames.append(margin_df)
    return frames


def fetch_cn_macro_series_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """
    Fetch CN macro series with ``cn_schedule`` official release dates & explicit units.

    Covers CPI/PPI/PMI, single-call ``cn_m`` (both ``CN_M1`` with 2025-01 break
    metadata and ``CN_M2``), ``sf_month`` (TSF), ``cn_gdp``, SHIBOR, LPR, and
    3-exchange aggregate ``margin`` balance (``CN_MARGIN_BALANCE``).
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
        parsed = _parse_cn_monthly_frame(raw, spec, schedule_map=schedule_map)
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
        m_df = _parse_cn_monthly_frame(cn_m_raw, m_spec, schedule_map=schedule_map)
        if not m_df.is_empty():
            frames.append(m_df)

    # TSF (Total Social Financing): monthly increment (CNY) + stock + causal YoY.
    frames.extend(
        _fetch_cn_tsf_frames(
            client,
            monthly_start=monthly_start,
            end_m=end_m,
            schedule_map=schedule_map,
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
    gdp_df = _parse_cn_gdp_frame(gdp_raw, schedule_map=schedule_map)
    if not gdp_df.is_empty():
        frames.append(gdp_df)

    frames.extend(
        _fetch_cn_daily_rates_and_margin(
            client,
            daily_start=daily_start,
            end_date=end_date,
            catalog_store=catalog_store,
        )
    )

    if not frames:
        return empty_lake_frame("macro_cn_indicators_pit")
    return pl.concat(frames, how="diagonal_relaxed").unique(
        subset=["indicator_code", "obs_date"], keep="last"
    )
