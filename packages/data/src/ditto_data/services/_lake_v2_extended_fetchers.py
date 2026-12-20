"""Extended Data Layer v2 wave fetchers (CN macro, 7 added tables, Fuyao fallback)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.ingestion.disclosure_windows import (
    DISCLOSURE_PERIOD_WINDOW,
    recent_quarter_ends,
)
from ditto_data.lake.financial_ttm import (
    build_financial_ttm,
    deduplicate_financial_disclosures,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.quality.adj_quarantine import ADJ_STATUS_MISSING
from ditto_data.services._lake_v2_fetchers import (
    _BALANCESHEET_VALUE_MAP,
    _BALANCESHEET_VIP_FIELDS,
    _CASHFLOW_VALUE_MAP,
    _CASHFLOW_VIP_FIELDS,
    _FINA_INDICATOR_VIP_FIELDS,
    _FINANCIAL_RAW_NUMERIC_COLS,
    _FINANCIAL_REPORT_TYPES,
    _INCOME_VALUE_MAP,
    _INCOME_VIP_FIELDS,
    CORE_CN_INDICES,
    _collect_daily_parts,
    _DailyCollectOptions,
    _date_expr,
    _instrument_lookup_df,
    _normalize_fina_indicator_parts,
    _opt_float,
    _opt_str,
    _price_limit_rule_expr,
    _query_range_with_bisection,
    _safe_query,
    _statement_frame,
    resolve_equity_instrument_ids,
)
from ditto_data.sources.fuyao.source import FuyaoSource
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "CN_MACRO_INDICATOR_METADATA",
    "CORE_COMMODITY_CODES",
    "CORE_FX_CODES",
    "CnMacroIndicatorMeta",
    "TtmIncrementalOptions",
    "fetch_cn_macro_series_range",
    "fetch_equity_cyq_perf_dates",
    "fetch_equity_daily_fuyao",
    "fetch_equity_financial_raw_recent_periods",
    "fetch_equity_financial_raw_window",
    "fetch_equity_financial_ttm_incremental",
    "fetch_etf_dividend_range",
    "fetch_index_daily_fuyao",
    "fetch_index_weights_range",
    "fetch_macro_fx_commodity_range",
    "fetch_smart_top_list_inst_dates",
]

CORE_FX_CODES: Final[tuple[str, ...]] = (
    "USDCNH.FXCM",
    "EURUSD.FXCM",
    "GBPUSD.FXCM",
    "USDJPY.FXCM",
    "AUDUSD.FXCM",
    "USDCAD.FXCM",
)
CORE_COMMODITY_CODES: Final[tuple[str, ...]] = (
    "XAUUSD.FXCM",
    "XAGUSD.FXCM",
)

_PCT_TO_DECIMAL: Final[float] = 0.01
_LOTS_TO_SHARES: Final[float] = 100.0
_THOUSANDS_TO_YUAN: Final[float] = 1000.0
_FX_PCT_CHANGE_WARMUP_DAYS: Final[int] = 10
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


_COMPACT_DATE_LEN: Final[int] = 8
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


def _record_backfilled_null_erasures(
    joined: pl.DataFrame,
    *,
    numeric_cols: Sequence[str],
    catalog_store: LakeCatalogStore | None,
) -> None:
    if catalog_store is None:
        return
    erased_mask = pl.any_horizontal(
        [
            pl.col(f"{col}_new").is_null() & pl.col(f"{col}_old").is_not_null()
            for col in numeric_cols
        ]
    )
    erased_rows = joined.filter(erased_mask)
    if erased_rows.is_empty():
        return
    for row in erased_rows.iter_rows(named=True):
        backfilled_cols = [
            col
            for col in numeric_cols
            if row.get(f"{col}_new") is None and row.get(f"{col}_old") is not None
        ]
        iid = row.get("instrument_id")
        td = row.get("first_ann_date")
        ticker = row.get("ticker")
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="fin_statements_pit",
                trade_date=td if isinstance(td, date) else None,
                instrument_id=int(iid) if isinstance(iid, int) else None,
                ts_code=str(ticker) if ticker is not None else None,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="FINANCIAL_NULL_ERASE_BACKFILLED",
                reason=(
                    "Restatement NULL fields backfilled from persisted lake "
                    f"disclosure: {', '.join(backfilled_cols)}"
                ),
                disposition="open",
            )
        )


def _coalesce_incoming_financial_raw_with_lake(
    lake_reader: LakePartitionReader | None,
    incoming: pl.DataFrame,
    *,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """
    Backfill NULL numeric columns on incoming disclosures from persisted lake rows.

    Per ``local-215`` D1.1:
    1. ``incoming`` MUST already have ``first_ann_date`` aligned to the effective
       disclosure anchor ``eff_ann_date``.
    2. Loads overlapping persisted partitions covering ``eff_ann_date.dt.year()``
       (and prior partitions up to ``max(year)`` for cross-year restatements of
       the same ``(instrument_id, period_end_date, statement_type, report_type)``).
    3. Applies causal field-level ``pl.coalesce(col_new, col_old)`` against the
       latest persisted row with ``old.first_ann_date <= new.first_ann_date`` so a
       single-column restatement never erases unchanged columns to ``NULL``.
    """
    if lake_reader is None or incoming.is_empty():
        return incoming
    incoming_years = {
        int(y)
        for y in incoming.get_column("first_ann_date")
        .dt.year()
        .drop_nulls()
        .unique()
        .to_list()
    }
    if not incoming_years:
        return incoming
    max_year = max(incoming_years)
    available_years = [
        part
        for part in lake_reader.list_partitions("fin_statements_pit")
        if part.isdigit() and int(part) <= max_year
    ]
    if not available_years:
        return incoming

    group_cols = ["instrument_id", "period_end_date", "statement_type", "report_type"]
    incoming_groups = incoming.select(group_cols).unique()
    parts: list[pl.DataFrame] = []
    for year_key in sorted(available_years):
        part = lake_reader.read_partition("fin_statements_pit", year_key)
        if part.is_empty():
            continue
        if "report_type" not in part.columns:
            part = part.with_columns(pl.lit(1, dtype=pl.Int64).alias("report_type"))
        matched = part.join(incoming_groups, on=group_cols, how="semi")
        if not matched.is_empty():
            parts.append(matched)
    if not parts:
        return incoming

    old_all = pl.concat(parts, how="diagonal_relaxed").with_columns(
        pl.coalesce(["first_ann_date", "ann_date"]).alias("_old_eff_ann")
    )
    numeric_cols = [
        col
        for col in _FINANCIAL_RAW_NUMERIC_COLS
        if col in incoming.columns and col in old_all.columns
    ]
    if not numeric_cols:
        return incoming

    old_ffilled = (
        old_all.sort([*group_cols, "_old_eff_ann", "update_flag"])
        .with_columns(
            *(
                pl.col(col).forward_fill().over(group_cols).alias(col)
                for col in numeric_cols
            )
        )
        .unique(subset=[*group_cols, "_old_eff_ann"], keep="last")
        .select(
            *group_cols,
            "_old_eff_ann",
            *(pl.col(col).alias(f"{col}_old") for col in numeric_cols),
        )
        .sort([*group_cols, "_old_eff_ann"])
    )

    staged_new = incoming.sort([*group_cols, "first_ann_date"]).rename(
        {col: f"{col}_new" for col in numeric_cols}
    )
    joined = staged_new.join_asof(
        old_ffilled,
        left_on="first_ann_date",
        right_on="_old_eff_ann",
        by=group_cols,
        strategy="backward",
    )
    _record_backfilled_null_erasures(
        joined, numeric_cols=numeric_cols, catalog_store=catalog_store
    )
    coalesce_exprs = [
        pl.coalesce(pl.col(f"{col}_new"), pl.col(f"{col}_old")).alias(col)
        for col in numeric_cols
    ]
    drop_cols = [
        "_old_eff_ann",
        *(f"{col}_new" for col in numeric_cols),
        *(f"{col}_old" for col in numeric_cols),
    ]
    return joined.with_columns(coalesce_exprs).drop(drop_cols)


def _align_and_dedup_financial_raw(
    raw_parts: list[pl.DataFrame],
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    inst_df: pl.DataFrame,
    end_date: date,
    lake_reader: LakePartitionReader | None,
) -> pl.DataFrame:
    if not raw_parts:
        return empty_lake_frame("fin_statements_pit")

    raw_joined = pl.concat(raw_parts, how="diagonal_relaxed").with_columns(
        pl.coalesce("first_ann_date", "ann_date").alias("first_ann_date"),
        pl.coalesce("ann_date", "first_ann_date").alias("ann_date"),
    )
    eff_ann = (
        pl.when(
            (pl.col("update_flag").cast(pl.Int64, strict=False) == 1)
            & pl.col("first_ann_date").is_not_null()
            & pl.col("ann_date").is_not_null()
            & (pl.col("ann_date") > pl.col("first_ann_date"))
        )
        .then(pl.col("ann_date"))
        .otherwise(pl.coalesce("first_ann_date", "ann_date"))
    )
    aligned_dates = (
        raw_joined.with_columns(eff_ann.alias("first_ann_date"))
        .drop_nulls(subset=["ts_code", "period_end_date", "first_ann_date"])
        .filter(pl.col("first_ann_date") <= end_date)
    )
    joined = resolve_equity_instrument_ids(
        aligned_dates,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key="fin_statements_pit",
    )
    if joined.is_empty():
        return empty_lake_frame("fin_statements_pit")
    joined = joined.rename({"ts_code": "ticker"})

    incoming_dedup = deduplicate_financial_disclosures(
        joined,
        catalog_store=catalog_store,
        dataset_key="fin_statements_pit",
        include_statement_type=True,
        include_report_type=True,
    ).frame
    return _coalesce_incoming_financial_raw_with_lake(
        lake_reader, incoming_dedup, catalog_store=catalog_store
    )


def fetch_equity_financial_raw_window(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
    lake_reader: LakePartitionReader | None = None,
    report_types: Sequence[str] = _FINANCIAL_REPORT_TYPES,
) -> pl.DataFrame:
    """Fetch VIP income/balance/cashflow (report_type 1/5/4) in ``[start, end]``."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("fin_statements_pit")

    raw_parts: list[pl.DataFrame] = []
    for report_type in report_types:
        inc = _query_range_with_bisection(
            client,
            "income_vip",
            _INCOME_VIP_FIELDS,
            start_date=start_date,
            end_date=end_date,
            extra_params={"report_type": report_type},
        )
        if not inc.is_empty():
            if "report_type" not in inc.columns:
                inc = inc.with_columns(
                    pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                )
            raw_parts.append(
                _statement_frame(inc, "income", value_map=_INCOME_VALUE_MAP)
            )
        bs = _query_range_with_bisection(
            client,
            "balancesheet_vip",
            _BALANCESHEET_VIP_FIELDS,
            start_date=start_date,
            end_date=end_date,
            extra_params={"report_type": report_type},
        )
        if not bs.is_empty():
            if "report_type" not in bs.columns:
                bs = bs.with_columns(
                    pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                )
            raw_parts.append(
                _statement_frame(bs, "balance", value_map=_BALANCESHEET_VALUE_MAP)
            )
        cf = _query_range_with_bisection(
            client,
            "cashflow_vip",
            _CASHFLOW_VIP_FIELDS,
            start_date=start_date,
            end_date=end_date,
            extra_params={"report_type": report_type},
        )
        if not cf.is_empty():
            if "report_type" not in cf.columns:
                cf = cf.with_columns(
                    pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                )
            raw_parts.append(
                _statement_frame(cf, "cashflow", value_map=_CASHFLOW_VALUE_MAP)
            )

    return _align_and_dedup_financial_raw(
        raw_parts,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        end_date=end_date,
        lake_reader=lake_reader,
    )


def fetch_equity_financial_raw_recent_periods(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
    period_count: int = DISCLOSURE_PERIOD_WINDOW,
    lake_reader: LakePartitionReader | None = None,
    report_types: Sequence[str] = _FINANCIAL_REPORT_TYPES,
) -> pl.DataFrame:
    """
    Monthly wave 8-period rescan capturing cross-year retroactive restatements.

    Per ``local-215`` D1.1: queries ``income_vip``, ``balancesheet_vip``, and
    ``cashflow_vip`` explicitly by the trailing ``period_count`` (default 8)
    quarter-end ``period`` values across ``report_type`` in ``("1", "5", "4")``.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("fin_statements_pit")

    periods = recent_quarter_ends(target_date.isoformat(), count=max(1, period_count))
    raw_parts: list[pl.DataFrame] = []
    for period in periods:
        for report_type in report_types:
            inc = _safe_query(
                client,
                "income_vip",
                _INCOME_VIP_FIELDS,
                period=period,
                report_type=report_type,
            )
            if not inc.is_empty():
                if "report_type" not in inc.columns:
                    inc = inc.with_columns(
                        pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                    )
                raw_parts.append(
                    _statement_frame(inc, "income", value_map=_INCOME_VALUE_MAP)
                )
            bs = _safe_query(
                client,
                "balancesheet_vip",
                _BALANCESHEET_VIP_FIELDS,
                period=period,
                report_type=report_type,
            )
            if not bs.is_empty():
                if "report_type" not in bs.columns:
                    bs = bs.with_columns(
                        pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                    )
                raw_parts.append(
                    _statement_frame(bs, "balance", value_map=_BALANCESHEET_VALUE_MAP)
                )
            cf = _safe_query(
                client,
                "cashflow_vip",
                _CASHFLOW_VIP_FIELDS,
                period=period,
                report_type=report_type,
            )
            if not cf.is_empty():
                if "report_type" not in cf.columns:
                    cf = cf.with_columns(
                        pl.lit(int(report_type), dtype=pl.Int64).alias("report_type")
                    )
                raw_parts.append(
                    _statement_frame(cf, "cashflow", value_map=_CASHFLOW_VALUE_MAP)
                )

    return _align_and_dedup_financial_raw(
        raw_parts,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        end_date=target_date,
        lake_reader=lake_reader,
    )


def _load_all_financial_raw_from_lake(
    lake_reader: LakePartitionReader | None,
) -> pl.DataFrame:
    if lake_reader is None:
        return pl.DataFrame()
    parts = [
        lake_reader.read_partition("fin_statements_pit", part_key)
        for part_key in lake_reader.list_partitions("fin_statements_pit")
    ]
    non_empty = [df for df in parts if not df.is_empty()]
    if not non_empty:
        return pl.DataFrame()
    return pl.concat(non_empty, how="diagonal_relaxed")


def _load_existing_ttm_prior_ids(
    lake_reader: LakePartitionReader | None,
    *,
    window_start: date,
) -> set[int]:
    if lake_reader is None:
        return set()
    if "all" not in lake_reader.list_partitions("fin_metrics_ttm"):
        return set()
    existing = lake_reader.read_partition("fin_metrics_ttm", "all")
    if existing.is_empty() or "instrument_id" not in existing.columns:
        return set()
    eff_ann = pl.coalesce("first_ann_date", "ann_date")
    prior = existing.filter(eff_ann < window_start)
    if prior.is_empty():
        return set()
    return {int(iid) for iid in prior["instrument_id"].drop_nulls().unique().to_list()}


_FINA_INDICATOR_INCREMENTAL_PERIODS: Final[int] = 12


def _fetch_trailing_fina_indicator(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    inst_df: pl.DataFrame,
    target_date: date,
    period_count: int = _FINA_INDICATOR_INCREMENTAL_PERIODS,
) -> pl.DataFrame:
    """Fetch >=12 trailing report periods of VIP fina_indicator (PIT <= target)."""
    periods = recent_quarter_ends(
        target_date.isoformat(),
        count=max(_FINA_INDICATOR_INCREMENTAL_PERIODS, period_count),
    )
    parts: list[pl.DataFrame] = []
    for period in periods:
        raw = client.query(
            api_name="fina_indicator_vip",
            fields=_FINA_INDICATOR_VIP_FIELDS,
            period=period,
        )
        if not raw.is_empty():
            parts.append(raw)
    fina_df = _normalize_fina_indicator_parts(
        parts, inst_df, reference_store=reference_store, catalog_store=catalog_store
    )
    if fina_df.is_empty():
        return fina_df
    return fina_df.filter(pl.col("ann_date") <= target_date)


def _filter_affected_financial_raw(
    lake_raw: pl.DataFrame,
    fina_df: pl.DataFrame,
    *,
    window_start: date,
    target_date: date,
) -> tuple[pl.DataFrame, set[int]]:
    eff_ann = (
        pl.when(
            (pl.col("update_flag").cast(pl.Int64, strict=False) == 1)
            & pl.col("first_ann_date").is_not_null()
            & pl.col("ann_date").is_not_null()
            & (pl.col("ann_date") > pl.col("first_ann_date"))
        )
        .then(pl.col("ann_date"))
        .otherwise(pl.coalesce("first_ann_date", "ann_date"))
        if "update_flag" in lake_raw.columns
        else pl.coalesce("first_ann_date", "ann_date")
    )
    asof_raw = lake_raw.filter(eff_ann <= target_date)
    in_win = asof_raw.filter(eff_ann >= window_start)
    affected_ids: set[int] = {
        int(iid) for iid in in_win["instrument_id"].drop_nulls().unique().to_list()
    }
    if not fina_df.is_empty():
        fina_in_win = fina_df.filter(
            (pl.col("ann_date") >= window_start) & (pl.col("ann_date") <= target_date)
        )
        affected_ids.update(
            int(iid)
            for iid in fina_in_win["instrument_id"].drop_nulls().unique().to_list()
        )
    if not affected_ids:
        return asof_raw.head(0), set()
    return (
        asof_raw.filter(pl.col("instrument_id").is_in(list(affected_ids))),
        affected_ids,
    )


@dataclass(frozen=True, slots=True)
class TtmIncrementalOptions:
    """Lookback and rebuild scope options for incremental TTM computation."""

    lookback_days: int = 14
    period_count: int = _FINA_INDICATOR_INCREMENTAL_PERIODS
    rebuild_all: bool = False


def fetch_equity_financial_ttm_incremental(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
    lake_reader: LakePartitionReader | None = None,
    options: TtmIncrementalOptions | None = None,
) -> pl.DataFrame:
    """Incrementally rebuild causal PIT TTM rows for recently announced instruments."""
    opts = options or TtmIncrementalOptions()
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("fin_metrics_ttm")

    window_start = target_date - timedelta(days=opts.lookback_days)
    fina_df = _fetch_trailing_fina_indicator(
        client=client,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        target_date=target_date,
        period_count=opts.period_count,
    )

    lake_raw = _load_all_financial_raw_from_lake(lake_reader)
    if lake_raw.is_empty():
        lake_raw = fetch_equity_financial_raw_window(
            client=client,
            reference_store=reference_store,
            catalog_store=catalog_store,
            start_date=window_start,
            end_date=target_date,
            lake_reader=lake_reader,
        )
    if lake_raw.is_empty():
        return empty_lake_frame("fin_metrics_ttm")

    if opts.rebuild_all:
        eff_ann = (
            pl.when(
                (pl.col("update_flag") == 1)
                & pl.col("first_ann_date").is_not_null()
                & pl.col("ann_date").is_not_null()
                & (pl.col("ann_date") > pl.col("first_ann_date"))
            )
            .then(pl.col("ann_date"))
            .otherwise(pl.coalesce("first_ann_date", "ann_date"))
            if "update_flag" in lake_raw.columns
            else pl.coalesce("first_ann_date", "ann_date")
        )
        raw_subset = lake_raw.filter(eff_ann <= target_date)
        affected_ids = {
            int(iid)
            for iid in raw_subset["instrument_id"].drop_nulls().unique().to_list()
        }
    else:
        raw_subset, affected_ids = _filter_affected_financial_raw(
            lake_raw,
            fina_df,
            window_start=window_start,
            target_date=target_date,
        )
    if raw_subset.is_empty():
        return empty_lake_frame("fin_metrics_ttm")

    fina_subset = (
        fina_df.filter(pl.col("instrument_id").is_in(list(affected_ids)))
        if not fina_df.is_empty()
        else pl.DataFrame()
    )
    rebuilt = build_financial_ttm(
        raw_subset,
        fina_indicator=fina_subset if not fina_subset.is_empty() else None,
        reference_store=reference_store,
    ).frame
    if rebuilt.is_empty():
        return empty_lake_frame("fin_metrics_ttm")

    if opts.rebuild_all:
        return rebuilt

    prior_ttm_ids = _load_existing_ttm_prior_ids(lake_reader, window_start=window_start)
    if prior_ttm_ids:
        eff_ann = pl.coalesce("first_ann_date", "ann_date")
        rebuilt = rebuilt.filter(
            (~pl.col("instrument_id").is_in(list(prior_ttm_ids)))
            | (eff_ann >= window_start)
        )
    return rebuilt


def _null_preserving_sum(col_name: str, alias: str) -> pl.Expr:
    return (
        pl.when(pl.col(col_name).is_not_null().any())
        .then(pl.col(col_name).sum())
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias(alias)
    )


def fetch_smart_top_list_inst_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch ``top_inst`` institutional seat rows aggregated by Lake v2 PK."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("eq_dragon_tiger_inst_daily")

    raw = _collect_daily_parts(
        client,
        "top_inst",
        "trade_date,ts_code,exalter,side,buy,sell,net_buy,reason",
        trade_dates,
    )
    if raw.is_empty():
        return empty_lake_frame("eq_dragon_tiger_inst_daily")

    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_dragon_tiger_inst_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_dragon_tiger_inst_daily")

    prepared = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        _opt_str(merged, "side", "").alias("side"),
        _opt_str(merged, "exalter", "").alias("seat_name"),
        _opt_str(merged, "reason", "").alias("reason"),
        _opt_float(merged, "buy").alias("_buy"),
        _opt_float(merged, "sell").alias("_sell"),
        _opt_float(merged, "net_buy").alias("_net_buy"),
    )
    pk_group = ["instrument_id", "trade_date", "ticker", "side", "seat_name", "reason"]
    return prepared.group_by(pk_group, maintain_order=True).agg(
        _null_preserving_sum("_buy", "buy_amount"),
        _null_preserving_sum("_sell", "sell_amount"),
        _null_preserving_sum("_net_buy", "net_buy_amount"),
    )


def fetch_equity_cyq_perf_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch daily chip distribution ``cyq_perf`` with ``winner_rate`` as decimal."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("eq_chip_dist_daily")

    raw = _collect_daily_parts(
        client,
        "cyq_perf",
        "ts_code,trade_date,his_low,his_high,cost_5pct,cost_15pct,"
        + "cost_50pct,cost_85pct,cost_95pct,weight_avg,winner_rate",
        trade_dates,
    )
    if raw.is_empty():
        return empty_lake_frame("eq_chip_dist_daily")

    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_chip_dist_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_chip_dist_daily")

    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        _opt_float(merged, "his_low").alias("hist_low_price"),
        _opt_float(merged, "his_high").alias("hist_high_price"),
        _opt_float(merged, "cost_5pct").alias("chip_cost_p05"),
        _opt_float(merged, "cost_15pct").alias("chip_cost_p15"),
        _opt_float(merged, "cost_50pct").alias("chip_cost_p50"),
        _opt_float(merged, "cost_85pct").alias("chip_cost_p85"),
        _opt_float(merged, "cost_95pct").alias("chip_cost_p95"),
        _opt_float(merged, "weight_avg").alias("weighted_avg_cost"),
        _opt_float(merged, "winner_rate", _PCT_TO_DECIMAL).alias("winner_rate"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


_FUND_DIV_OFFICIAL_FIELDS: Final[str] = (
    "ts_code,ann_date,imp_anndate,base_date,div_proc,record_date,ex_date,"
    "pay_date,earpay_date,net_ex_date,div_cash,base_unit,ear_distr,"
    "ear_amount,account_date,base_year"
)


def fetch_etf_dividend_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """
    Fetch ``fund_div`` announcements aligned to Tushare's 16 official fields.

    Per ``local-214`` D3:
    - Explicitly requests official fields (no phantom ``ex_base``/``baseline_year``).
    - Preserves proposal rows where ``ex_date`` may be null; consumers filter
      strictly on ``stage == '实施'`` for ex-date/backtest payout logic.
    - Deduplicates on ``(instrument_id, ann_date, ex_date, stage)``.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="etf").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or end_date < start_date:
        return empty_lake_frame("etf_dividend_events")

    dates: list[date] = []
    cur = start_date
    while cur <= end_date:
        dates.append(cur)
        cur += timedelta(days=1)

    raw = _collect_daily_parts(
        client,
        "fund_div",
        _FUND_DIV_OFFICIAL_FIELDS,
        dates,
        options=_DailyCollectOptions(
            date_param="ann_date",
            check_single_date=False,
        ),
    )
    if raw.is_empty():
        return empty_lake_frame("etf_dividend_events")

    def _opt_date(col_name: str) -> pl.Expr:
        return (
            _date_expr(col_name)
            if col_name in raw.columns
            else pl.lit(None, dtype=pl.Date)
        )

    imp_expr = _opt_date("imp_anndate")
    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            pl.max_horizontal(_date_expr("ann_date"), imp_expr).alias("ann_date"),
            imp_expr.alias("imp_ann_date"),
            _opt_date("base_date").alias("base_date"),
            _opt_str(raw, "div_proc")
            .str.strip_chars()
            .replace("", None)
            .alias("stage"),
            _opt_date("ex_date").alias("ex_date"),
            _opt_date("record_date").alias("record_date"),
            _opt_date("pay_date").alias("pay_date"),
            _opt_date("earpay_date").alias("earnings_pay_date"),
            _opt_date("net_ex_date").alias("net_ex_date"),
            _opt_date("account_date").alias("account_date"),
        )
        .drop_nulls(subset=["ts_code", "ann_date"])
        .filter(pl.col("ann_date") <= end_date)
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("etf_dividend_events")

    prioritized = merged.sort(
        ["net_ex_date", "base_unit"]
        if {"net_ex_date", "base_unit"}.issubset(merged.columns)
        else ["ann_date"],
        descending=True,
        nulls_last=True,
    ).unique(
        subset=["instrument_id", "ann_date", "ex_date", "stage"],
        keep="first",
        maintain_order=True,
    )
    return prioritized.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("ann_date").cast(pl.Date),
        pl.col("imp_ann_date").cast(pl.Date),
        pl.col("base_date").cast(pl.Date),
        pl.col("stage").cast(pl.String),
        pl.col("ex_date").cast(pl.Date),
        pl.col("record_date").cast(pl.Date),
        pl.col("pay_date").cast(pl.Date),
        pl.col("earnings_pay_date").cast(pl.Date),
        pl.col("net_ex_date").cast(pl.Date),
        _opt_float(prioritized, "div_cash").alias("cash_div_per_unit"),
        _opt_float(prioritized, "base_unit").alias("base_unit"),
        _opt_float(prioritized, "ear_distr").alias("distributable_earnings"),
        _opt_float(prioritized, "ear_amount").alias("distributed_amount"),
        pl.col("account_date").cast(pl.Date),
        _opt_str(prioritized, "base_year").alias("base_year"),
    )


def fetch_index_weights_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
) -> pl.DataFrame:
    """Fetch monthly index constituent weights (normalized to decimal ``[0, 1]``)."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("idx_constituent_weights_monthly")

    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_weight",
            "index_code,con_code,trade_date,weight",
            start_date=start_date,
            end_date=end_date,
            extra_params={"index_code": code},
            propagate_permission=True,
        )
        if raw.is_empty():
            continue
        if "index_code" not in raw.columns:
            raw = raw.with_columns(pl.lit(code, dtype=pl.String).alias("index_code"))
        parts.append(raw)

    if not parts:
        return empty_lake_frame("idx_constituent_weights_monthly")

    combined = pl.concat(parts, how="diagonal_relaxed")
    if "con_code" not in combined.columns or "trade_date" not in combined.columns:
        return empty_lake_frame("idx_constituent_weights_monthly")

    merged = resolve_equity_instrument_ids(
        combined.select(
            pl.col("index_code").cast(pl.String),
            pl.col("con_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("obs_date"),
            _opt_float(combined, "weight", _PCT_TO_DECIMAL).alias("weight"),
        ).drop_nulls(subset=["index_code", "ts_code", "obs_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="idx_constituent_weights_monthly",
    )
    if merged.is_empty():
        return empty_lake_frame("idx_constituent_weights_monthly")

    return merged.select(
        "index_code",
        "instrument_id",
        pl.col("ts_code").alias("ticker"),
        "obs_date",
        "weight",
    ).unique(subset=["index_code", "instrument_id", "obs_date"], keep="last")


def fetch_macro_fx_commodity_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    fx_codes: Sequence[str] = CORE_FX_CODES,
    commodity_codes: Sequence[str] = CORE_COMMODITY_CODES,
) -> pl.DataFrame:
    """Fetch FX pairs and metal proxies via ``fx_daily`` with ``change_rate``."""
    fetch_start = start_date - timedelta(days=_FX_PCT_CHANGE_WARMUP_DAYS)
    symbol_specs: list[tuple[str, str]] = [
        *((code, "fx") for code in fx_codes),
        *((code, "commodity") for code in commodity_codes),
    ]
    parts: list[pl.DataFrame] = []
    for raw_code, category in symbol_specs:
        raw = _query_range_with_bisection(
            client,
            "fx_daily",
            "ts_code,trade_date,bid_close",
            start_date=fetch_start,
            end_date=end_date,
            extra_params={"ts_code": raw_code},
            propagate_permission=True,
        )
        if raw.is_empty() or "trade_date" not in raw.columns:
            continue
        close_col = "bid_close" if "bid_close" in raw.columns else "close"
        clean_symbol = raw_code.split(".", maxsplit=1)[0].upper()
        parts.append(
            raw.select(
                pl.lit(clean_symbol, dtype=pl.String).alias("symbol"),
                _date_expr("trade_date").alias("trade_date"),
                pl.lit(category, dtype=pl.String).alias("category"),
                _opt_float(raw, close_col).alias("close"),
            ).drop_nulls(subset=["symbol", "trade_date"])
        )

    if not parts:
        return empty_lake_frame("mkt_fx_commodity_bars_daily")

    merged = (
        pl.concat(parts, how="diagonal_relaxed")
        .unique(subset=["symbol", "trade_date"], keep="last")
        .sort(["symbol", "trade_date"])
    )
    prev_close = pl.col("close").shift(1).over("symbol")
    with_pct = merged.with_columns(
        pl.when(
            pl.col("close").is_not_null()
            & prev_close.is_not_null()
            & (prev_close > 0.0)
        )
        .then((pl.col("close") - prev_close) / prev_close)
        .otherwise(None)
        .cast(pl.Float64)
        .alias("change_rate"),
        pl.lit("tushare_fxcm", dtype=pl.String).alias("source"),
    )
    return with_pct.filter(
        (pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= end_date)
    ).select("symbol", "trade_date", "category", "close", "change_rate", "source")


def fetch_equity_daily_fuyao(
    *,
    fuyao_source: FuyaoSource,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
) -> pl.DataFrame:
    """Emergency fallback fetcher for ``eq_bars_daily`` via ``FuyaoSource``."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id", "name", "board"
    )
    if inst_df.is_empty():
        return empty_lake_frame("eq_bars_daily")

    raw = fuyao_source.fetch_stock_daily(trade_date=target_date.isoformat())
    if raw.is_empty():
        return empty_lake_frame("eq_bars_daily")

    code_col = "source_ticker" if "source_ticker" in raw.columns else "ts_code"
    joined = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col(code_col).cast(pl.String).alias("ts_code"),
            pl.col("trade_date").cast(pl.Date),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_bars_daily",
    )
    if joined.is_empty():
        return empty_lake_frame("eq_bars_daily")

    vol_shares = _opt_float(joined, "volume", _LOTS_TO_SHARES)
    amt_yuan = _opt_float(joined, "amount", _THOUSANDS_TO_YUAN)
    is_st_expr = (
        pl.col("name")
        .cast(pl.String)
        .fill_null("")
        .str.to_uppercase()
        .str.contains("ST")
    )
    return joined.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("board").cast(pl.String).fill_null("main").alias("board"),
        _opt_float(joined, "open").alias("open"),
        _opt_float(joined, "high").alias("high"),
        _opt_float(joined, "low").alias("low"),
        _opt_float(joined, "close").alias("close"),
        _opt_float(joined, "pre_close").alias("pre_close"),
        vol_shares.alias("volume"),
        amt_yuan.alias("amount"),
        pl.lit(None, dtype=pl.Float64).alias("adj_factor"),
        pl.lit(None, dtype=pl.Float64).alias("up_limit"),
        pl.lit(None, dtype=pl.Float64).alias("down_limit"),
        _price_limit_rule_expr(is_st_expr).alias("limit_rule"),
        (vol_shares.fill_null(0.0) <= 0.0).alias("is_suspended"),
        is_st_expr.alias("is_st"),
        pl.lit(False, dtype=pl.Boolean).alias("is_limit_up"),
        pl.lit(False, dtype=pl.Boolean).alias("is_limit_down"),
        pl.lit(False, dtype=pl.Boolean).alias("is_one_word_limit"),
        pl.lit(ADJ_STATUS_MISSING, dtype=pl.String).alias("adj_status"),
        pl.lit("fuyao_fallback", dtype=pl.String).alias("source"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


def fetch_index_daily_fuyao(
    *,
    fuyao_source: FuyaoSource,
    target_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
) -> pl.DataFrame:
    """Emergency fallback fetcher for ``idx_bars_daily`` via ``FuyaoSource``."""
    raw = fuyao_source.fetch_index_daily_bars(
        list(index_codes), target_date.isoformat()
    )
    if raw.is_empty():
        return empty_lake_frame("idx_bars_daily")
    code_col = "ticker" if "ticker" in raw.columns else "index_code"
    return (
        raw.select(
            pl.col(code_col).cast(pl.String).alias("index_code"),
            pl.col("trade_date").cast(pl.Date),
            pl.lit("CN", dtype=pl.String).alias("market"),
            _opt_float(raw, "open").alias("open"),
            _opt_float(raw, "high").alias("high"),
            _opt_float(raw, "low").alias("low"),
            _opt_float(raw, "close").alias("close"),
            pl.lit(None, dtype=pl.Float64).alias("pre_close"),
            _opt_float(raw, "volume", _LOTS_TO_SHARES).alias("volume"),
            _opt_float(raw, "amount", _THOUSANDS_TO_YUAN).alias("amount"),
            pl.lit(None, dtype=pl.Float64).alias("change_rate"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )
