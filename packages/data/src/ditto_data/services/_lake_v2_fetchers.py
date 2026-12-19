"""
Tushare & multi-source dataset fetchers for Data Layer v2 bootstrap and daily waves.

All physical outputs conform strictly to ``ditto_data.lake.schemas.LAKE_SCHEMAS``:
- Monetary amounts / market values in RMB yuan (Float64)
- Share / fund quantities in shares/units (Float64)
- Ratios, yields, returns, turnover rates as decimal fractions (Float64)
- Stable ``instrument_id: Int64`` joined from Tier 2 ``StateControlStore``
"""

from __future__ import annotations

import logging
from bisect import bisect_right
from calendar import FRIDAY
from collections.abc import Callable, Iterable, Sequence
from datetime import date, timedelta
from typing import Final

import polars as pl

from ditto_data.config import DataSourceSettings
from ditto_data.errors.integrity import CompanionCoverageError
from ditto_data.errors.network import (
    SourceAuthenticationError,
    SourceRateLimitError,
)
from ditto_data.ingestion.guards import (
    DEFAULT_PROVIDER_PAGE_CAPS,
    fetch_with_bisection_guard,
)
from ditto_data.lake.financial_ttm import (
    build_financial_ttm,
    deduplicate_financial_disclosures,
)
from ditto_data.lake.price_limits import (
    ETF_LIMIT_AVAILABLE_FROM,
    MAIN_ST_10PCT_START,
    STK_LIMIT_AVAILABLE_FROM,
    PriceLimitDivergence,
    apply_etf_price_limits,
    apply_stock_price_limits,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.quality.adj_quarantine import (
    ADJ_STATUS_OK,
    quarantine_adj_factor_jumps,
)
from ditto_data.sources.tushare.adapters.futures_basis import (
    FuturesBasisTushareAdapter,
)
from ditto_data.sources.tushare.adapters.smart_money_v2 import (
    SmartMoneyV2TushareAdapter,
)
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error
from ditto_data.state.control_store import (
    DQAnomalyInput,
    InstrumentMasterRow,
    StateControlStore,
)

_LOGGER: Final = logging.getLogger(__name__)

__all__ = [
    "CORE_CN_INDICES",
    "CORE_INDEX_VALUATION_CODES",
    "fetch_equity_daily_basic_dates",
    "fetch_equity_daily_dates",
    "fetch_equity_earnings_events_range",
    "fetch_equity_fina_indicator_year",
    "fetch_equity_financial_raw_year",
    "fetch_equity_financial_ttm_from_raw",
    "fetch_equity_moneyflow_dates",
    "fetch_etf_daily_dates",
    "fetch_index_daily_range",
    "fetch_index_futures_basis_range",
    "fetch_index_valuation_range",
    "fetch_ref_dividend_history",
    "fetch_ref_dividend_range",
    "fetch_ref_industry_member",
    "fetch_smart_holder_window",
    "fetch_smart_industry_flow_dates",
    "fetch_smart_industry_flow_day",
    "fetch_smart_limit_list_dates",
    "fetch_smart_pledge_margin_dates",
    "fetch_smart_repurchase_range",
    "fetch_smart_share_float_range",
    "ref_dividend_window_start",
]

CORE_CN_INDICES: Final[tuple[str, ...]] = (
    "000300.SH",  # 沪深300
    "000905.SH",  # 中证500
    "000852.SH",  # 中证1000
    "399006.SZ",  # 创业板指
    "000001.SH",  # 上证指数
    "399001.SZ",  # 深证成指
    "000016.SH",  # 上证50
    "000688.SH",  # 科创50
    "000922.CSI",  # 中证红利
)

CORE_INDEX_VALUATION_CODES: Final[tuple[str, ...]] = (
    "000300.SH",
    "000905.SH",
    "000016.SH",
    "000001.SH",
    "399001.SZ",
    "399006.SZ",
)

_COMPACT_DATE_LEN: Final[int] = 8
_LIMIT_EPSILON: Final[float] = 1e-6


def _date_expr(col_name: str) -> pl.Expr:
    return (
        pl.col(col_name)
        .cast(pl.String)
        .str.replace_all("-", "")
        .str.slice(0, _COMPACT_DATE_LEN)
        .str.to_date("%Y%m%d", strict=False)
    )


def _opt_float(df: pl.DataFrame, col_name: str, scale: float = 1.0) -> pl.Expr:
    if col_name not in df.columns:
        return pl.lit(None, dtype=pl.Float64)
    expr = pl.col(col_name).cast(pl.Float64, strict=False)
    return expr * scale if scale != 1.0 else expr


def _opt_str(df: pl.DataFrame, col_name: str, default: str | None = None) -> pl.Expr:
    if col_name not in df.columns:
        return pl.lit(default, dtype=pl.String)
    expr = pl.col(col_name).cast(pl.String)
    return expr.fill_null(default) if default is not None else expr


def _instrument_lookup_df(
    control_store: StateControlStore,
    *,
    asset_class: str | None = None,
) -> pl.DataFrame:
    rows: list[InstrumentMasterRow] = control_store.list_instruments(
        asset_class=asset_class
    )
    schema = {
        "ts_code": pl.String,
        "instrument_id": pl.Int64,
        "name": pl.String,
        "board": pl.String,
        "list_date": pl.Date,
        "etf_category": pl.String,
        "settlement_cycle": pl.Int64,
        "limit_pct": pl.Float64,
        "nav_lag_days": pl.Int64,
    }
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(
        {
            "ts_code": [r.ts_code for r in rows],
            "instrument_id": [r.instrument_id for r in rows],
            "name": [r.name for r in rows],
            "board": [r.board for r in rows],
            "list_date": [r.list_date for r in rows],
            "etf_category": [r.etf_category for r in rows],
            "settlement_cycle": [r.settlement_cycle for r in rows],
            "limit_pct": [r.limit_pct for r in rows],
            "nav_lag_days": [r.nav_lag_days for r in rows],
        },
        schema=schema,
    )


def _is_b_share_ts_code(ts_code: str) -> bool:
    """Return True for Shanghai/Shenzhen B-shares outside the A-share master."""
    return (ts_code.startswith("900") and ts_code.endswith(".SH")) or (
        ts_code.startswith("200") and ts_code.endswith(".SZ")
    )


def _normalize_ts_codes_with_aliases(
    frame: pl.DataFrame,
    *,
    control_store: StateControlStore,
    inst_df: pl.DataFrame,
    dataset_key: str,
) -> tuple[pl.DataFrame, int]:
    """
    Resolve old ticker aliases (e.g. BSE 43/83/87 -> 920) before master join.

    Per ``local-209`` D1:
    - Codes already in ``instrument_master`` keep their direct identity
      (transfer and delist-then-relist instruments stay distinct).
    - Codes missing from ``instrument_master`` are rewritten using
      ``instrument_alias`` (populated from ``bse_mapping``).
    - Any remaining non-B-share unmapped codes are counted, logged, and
      recorded as an L3 DQ anomaly rather than silently dropped.
    """
    if frame.is_empty() or "ts_code" not in frame.columns:
        return frame, 0
    master_codes = set(inst_df.get_column("ts_code").to_list())
    alias_map = control_store.list_alias_map(source="tushare")
    # Only apply alias mapping to codes not directly registered in master.
    effective_alias_map = {
        old: new
        for old, new in alias_map.items()
        if old not in master_codes and new in master_codes
    }
    normalized = frame.with_columns(
        pl.col("ts_code").cast(pl.String).str.strip_chars().str.to_uppercase()
    )
    if effective_alias_map:
        normalized = normalized.with_columns(
            pl.col("ts_code").replace(effective_alias_map).alias("ts_code")
        )
    unmapped_df = normalized.filter(~pl.col("ts_code").is_in(list(master_codes)))
    unmapped_rows = unmapped_df.height
    if unmapped_rows > 0:
        unmapped_codes = sorted(
            set(unmapped_df.get_column("ts_code").drop_nulls().to_list())
        )
        non_b_codes = [c for c in unmapped_codes if not _is_b_share_ts_code(c)]
        if non_b_codes:
            non_b_rows = unmapped_df.filter(pl.col("ts_code").is_in(non_b_codes)).height
            sample = ", ".join(non_b_codes[:10])
            _LOGGER.warning(
                "Unmapped %s ts_code rows dropped after alias normalization: "
                "%d rows across %d non-B-share codes (sample: %s)",
                dataset_key,
                non_b_rows,
                len(non_b_codes),
                sample,
            )
            control_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key=dataset_key,
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code="UNMAPPED_TS_CODE_DROPPED",
                    reason=(
                        f"{non_b_rows} row(s) across {len(non_b_codes)} unmapped "
                        f"code(s) not in instrument_master/instrument_alias "
                        f"(sample: {sample})"
                    ),
                    disposition="open",
                )
            )
            return normalized, non_b_rows
    return normalized, 0


def _safe_query(
    client: TushareClient,
    api_name: str,
    fields: str,
    *,
    propagate_permission: bool = False,
    **params: str,
) -> pl.DataFrame:
    try:
        return client.query(api_name=api_name, fields=fields, **params)
    except (SourceAuthenticationError, SourceRateLimitError):
        raise
    except Exception as exc:
        if propagate_permission and is_permission_denied_error(exc):
            raise
        return pl.DataFrame()


def _query_range_with_bisection(
    client: TushareClient,
    api_name: str,
    fields: str,
    *,
    start_date: date,
    end_date: date,
    extra_params: dict[str, str] | None = None,
    propagate_permission: bool = True,
) -> pl.DataFrame:
    """Fetch a date-range Tushare endpoint fail-closed with page-cap bisection."""
    _ = propagate_permission
    cap = DEFAULT_PROVIDER_PAGE_CAPS.get(
        api_name, DEFAULT_PROVIDER_PAGE_CAPS["default"]
    )
    extra = extra_params or {}

    def _fetch_window(win_start: date, win_end: date) -> pl.DataFrame:
        return client.query(
            api_name=api_name,
            fields=fields,
            start_date=win_start.strftime("%Y%m%d"),
            end_date=win_end.strftime("%Y%m%d"),
            **extra,
        )

    return fetch_with_bisection_guard(
        _fetch_window,
        start_date=start_date,
        end_date=end_date,
        page_cap=cap,
    )


def _query_each[T](
    client: TushareClient,
    items: Sequence[T],
    query_one: Callable[[TushareClient, T], pl.DataFrame],
) -> list[pl.DataFrame]:
    """``query_one`` once per item; the client spreads several items over lanes."""
    if len(items) <= 1:
        return [query_one(client, item) for item in items]
    return client.query_each(items, query_one)


def _collect_daily_parts(
    client: TushareClient,
    api_name: str,
    fields: str,
    trade_dates: Sequence[date],
    *,
    date_param: str = "trade_date",
    propagate_permission: bool = False,
    fail_closed: bool = False,
) -> pl.DataFrame:
    def query_one(worker: TushareClient, day: date) -> pl.DataFrame:
        params = {date_param: day.strftime("%Y%m%d")}
        if fail_closed:
            return worker.query(api_name=api_name, fields=fields, **params)
        return _safe_query(
            worker,
            api_name,
            fields,
            propagate_permission=propagate_permission,
            **params,
        )

    parts = [
        part
        for part in _query_each(client, list(trade_dates), query_one)
        if not part.is_empty()
    ]
    if not parts:
        return pl.DataFrame()
    return pl.concat(parts, how="diagonal_relaxed")


_CHINEXT_20PCT_START: Final[date] = date(2020, 8, 24)
_TUSHARE_INDEX_MEMBER_PAGE_CAP: Final[int] = 2000
_TUSHARE_INDEX_MEMBER_MAX_OFFSET: Final[int] = 50_000


_STOCK_ST_AVAILABLE_FROM: Final[date] = date(2016, 1, 1)
_COMPANION_MIN_COVERAGE: Final[float] = 0.99


def _price_limit_rule_expr(is_st_expr: pl.Expr) -> pl.Expr:
    is_bse = pl.col("ts_code").str.ends_with(".BJ")
    is_star = pl.col("ts_code").str.starts_with("688") | pl.col(
        "ts_code"
    ).str.starts_with("689")
    is_chinext = (
        pl.col("ts_code").str.starts_with("300")
        | pl.col("ts_code").str.starts_with("301")
        | pl.col("ts_code").str.starts_with("302")
    )
    is_chinext_20pct = is_chinext & (pl.col("trade_date") >= _CHINEXT_20PCT_START)
    is_main_st_10pct = is_st_expr & (pl.col("trade_date") >= MAIN_ST_10PCT_START)
    return (
        pl.when(is_bse)
        .then(pl.lit("bse_30pct"))
        .when(is_star)
        .then(pl.lit("star_20pct"))
        .when(is_chinext_20pct)
        .then(pl.lit("chinext_20pct"))
        .when(is_chinext & is_st_expr)
        .then(pl.lit("st_5pct"))
        .when(is_chinext)
        .then(pl.lit("chinext_10pct"))
        .when(is_main_st_10pct)
        .then(pl.lit("main_st_10pct"))
        .when(is_st_expr)
        .then(pl.lit("st_5pct"))
        .otherwise(pl.lit("main_10pct"))
    )


def _left_join_ts_date(
    base: pl.DataFrame,
    addon: pl.DataFrame,
    *,
    select_exprs: Sequence[pl.Expr],
    fallback_exprs: Sequence[pl.Expr],
) -> pl.DataFrame:
    if addon.is_empty():
        return base.with_columns(list(fallback_exprs))
    clean = (
        addon.select(list(select_exprs))
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"], keep="last")
    )
    return base.join(clean, on=["ts_code", "trade_date"], how="left")


def _attach_pit_names(
    joined: pl.DataFrame,
    namechange_raw: pl.DataFrame,
) -> pl.DataFrame:
    """Resolve PIT stock names per ``(ts_code, trade_date)`` from ``namechange``."""
    fallback = joined.with_columns(
        pl.col("name").cast(pl.String).fill_null("").alias("_pit_name")
    )
    required = {"ts_code", "name", "start_date"}
    if namechange_raw.is_empty() or not required.issubset(namechange_raw.columns):
        return fallback

    end_expr = (
        _date_expr("end_date").alias("_nc_end")
        if "end_date" in namechange_raw.columns
        else pl.lit(None, dtype=pl.Date).alias("_nc_end")
    )
    nc = (
        namechange_raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            pl.col("name").cast(pl.String).alias("_nc_name"),
            _date_expr("start_date").alias("_nc_start"),
            end_expr,
        )
        .drop_nulls(subset=["ts_code", "_nc_start"])
        .sort(
            [
                pl.col("ts_code"),
                pl.col("_nc_start"),
                pl.col("_nc_end").is_null(),
            ]
        )
        .unique(subset=["ts_code", "_nc_start"], keep="first")
        .sort(["_nc_start", "ts_code"])
    )
    if nc.is_empty():
        return fallback

    codes_with_nc = (
        nc.select("ts_code").unique().with_columns(pl.lit(True).alias("_has_nc"))
    )
    asof = (
        joined.sort(["trade_date", "ts_code"])
        .join_asof(
            nc,
            left_on="trade_date",
            right_on="_nc_start",
            by="ts_code",
            strategy="backward",
        )
        .join(codes_with_nc, on="ts_code", how="left")
    )
    interval_active = pl.col("_nc_name").is_not_null() & (
        pl.col("_nc_end").is_null() | (pl.col("trade_date") <= pl.col("_nc_end"))
    )
    # When namechange is present for other stocks but absent for a stock, never
    # retroactively copy today's live ST/*ST status into historical bars.
    non_st_fallback = (
        pl.when(
            pl.col("name")
            .cast(pl.String)
            .fill_null("")
            .str.to_uppercase()
            .str.contains("ST")
        )
        .then(pl.lit(""))
        .otherwise(pl.col("name").cast(pl.String).fill_null(""))
    )
    pit_name = (
        pl.when(pl.col("_has_nc").fill_null(False))
        .then(pl.when(interval_active).then(pl.col("_nc_name")).otherwise(pl.lit("")))
        .otherwise(non_st_fallback)
        .alias("_pit_name")
    )
    return asof.with_columns(pit_name).drop(
        ["_nc_name", "_nc_start", "_nc_end", "_has_nc"]
    )


def _fetch_stock_st_keys(
    client: TushareClient,
    trade_dates: Sequence[date],
) -> tuple[pl.DataFrame, set[date]]:
    """Query Tushare ``stock_st`` per trade date instead of full ``namechange``."""
    empty = pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "_is_st_listed": pl.Boolean,
        }
    )
    raw = _collect_daily_parts(
        client,
        "stock_st",
        "ts_code,trade_date,name",
        trade_dates,
    )
    if raw.is_empty() or not {"ts_code", "trade_date"}.issubset(raw.columns):
        return empty, set()
    cleaned = (
        raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"])
        .with_columns(pl.lit(True, dtype=pl.Boolean).alias("_is_st_listed"))
    )
    if cleaned.is_empty():
        return empty, set()
    covered_dates = {
        d
        for d in cleaned.get_column("trade_date").drop_nulls().unique().to_list()
        if isinstance(d, date)
    }
    return cleaned, covered_dates


def _fetch_bak_basic_st_keys(
    client: TushareClient,
    trade_dates: Sequence[date],
) -> tuple[pl.DataFrame, set[date]]:
    """Tier-2 ST fallback: query ``bak_basic(trade_date)`` and check snapshot name."""
    empty = pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "_is_st_listed": pl.Boolean,
        }
    )
    if not trade_dates:
        return empty, set()
    raw = _collect_daily_parts(
        client,
        "bak_basic",
        "ts_code,trade_date,name",
        trade_dates,
    )
    if raw.is_empty() or not {"ts_code", "trade_date", "name"}.issubset(raw.columns):
        return empty, set()
    parsed = (
        raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("name")
            .cast(pl.String)
            .fill_null("")
            .str.to_uppercase()
            .str.contains("ST")
            .alias("_is_st_listed"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"], keep="last")
    )
    if parsed.is_empty():
        return empty, set()
    covered = {
        d
        for d in parsed.get_column("trade_date").drop_nulls().unique().to_list()
        if isinstance(d, date)
    }
    return parsed.filter(pl.col("_is_st_listed")), covered


def _attach_namechange_st_half_open(
    uncovered: pl.DataFrame,
    namechange_raw: pl.DataFrame,
) -> pl.DataFrame:
    """Tier-3 ST fallback: half-open ``[start_date, end_date)`` PIT namechange."""
    required = {"ts_code", "name", "start_date"}
    if namechange_raw.is_empty() or not required.issubset(namechange_raw.columns):
        return uncovered.with_columns(
            pl.lit(False, dtype=pl.Boolean).alias("_is_st_flag")
        )
    end_expr = (
        _date_expr("end_date").alias("_nc_end")
        if "end_date" in namechange_raw.columns
        else pl.lit(None, dtype=pl.Date).alias("_nc_end")
    )
    nc = (
        namechange_raw.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            pl.col("name").cast(pl.String).alias("_nc_name"),
            _date_expr("start_date").alias("_nc_start"),
            end_expr,
        )
        .drop_nulls(subset=["ts_code", "_nc_start"])
        .sort([pl.col("ts_code"), pl.col("_nc_start"), pl.col("_nc_end").is_null()])
        .unique(subset=["ts_code", "_nc_start"], keep="first")
        .sort(["_nc_start", "ts_code"])
    )
    if nc.is_empty():
        return uncovered.with_columns(
            pl.lit(False, dtype=pl.Boolean).alias("_is_st_flag")
        )
    asof = uncovered.sort(["trade_date", "ts_code"]).join_asof(
        nc,
        left_on="trade_date",
        right_on="_nc_start",
        by="ts_code",
        strategy="backward",
    )
    # Half-open interval [start_date, end_date): end_date itself is excluded.
    in_interval = pl.col("_nc_name").is_not_null() & (
        pl.col("_nc_end").is_null() | (pl.col("trade_date") < pl.col("_nc_end"))
    )
    is_st = (
        pl.when(in_interval)
        .then(pl.col("_nc_name").cast(pl.String).str.to_uppercase().str.contains("ST"))
        .otherwise(pl.lit(False, dtype=pl.Boolean))
        .fill_null(False)
        .alias("_is_st_flag")
    )
    return asof.with_columns(is_st).drop(["_nc_name", "_nc_start", "_nc_end"])


def _apply_bak_basic_st_tier(
    *,
    uncovered_dates: list[date],
    st_keys: pl.DataFrame,
    covered_dates: set[date],
    client: TushareClient | None,
    control_store: StateControlStore | None,
) -> tuple[pl.DataFrame, set[date]]:
    """Tier 2 ST fallback: fill 2016+ missing dates from ``bak_basic`` + L3 alert."""
    eff_st_keys = st_keys
    eff_covered = set(covered_dates)
    missing_2016_plus = [d for d in uncovered_dates if d >= _STOCK_ST_AVAILABLE_FROM]
    if not missing_2016_plus or client is None:
        return eff_st_keys, eff_covered
    bak_keys, bak_covered = _fetch_bak_basic_st_keys(client, missing_2016_plus)
    if not bak_covered:
        return eff_st_keys, eff_covered
    eff_covered |= bak_covered
    if not bak_keys.is_empty():
        eff_st_keys = (
            pl.concat([eff_st_keys, bak_keys], how="vertical").unique(
                subset=["ts_code", "trade_date"]
            )
            if not eff_st_keys.is_empty()
            else bak_keys
        )
    if control_store is not None:
        control_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="equity_daily",
                trade_date=max(bak_covered),
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="STOCK_ST_FALLBACK_ACTIVATED",
                reason=(
                    f"stock_st uncovered on {len(bak_covered)} date(s); "
                    f"fell back to bak_basic snapshot names"
                ),
            )
        )
    return eff_st_keys, eff_covered


def _attach_stock_st_flags(
    joined: pl.DataFrame,
    st_keys: pl.DataFrame,
    covered_dates: set[date],
    *,
    client: TushareClient | None = None,
    control_store: StateControlStore | None = None,
) -> pl.DataFrame:
    """Attach PIT ``_is_st_flag`` via 3-tier fallback (stock_st/bak_basic/name)."""
    all_dates = {
        d
        for d in joined.get_column("trade_date").drop_nulls().unique().to_list()
        if isinstance(d, date)
    }
    uncovered_dates = sorted(all_dates - covered_dates)
    eff_st_keys, eff_covered = _apply_bak_basic_st_tier(
        uncovered_dates=uncovered_dates,
        st_keys=st_keys,
        covered_dates=covered_dates,
        client=client,
        control_store=control_store,
    )

    still_uncovered = sorted(all_dates - eff_covered)
    covered_part = joined.filter(pl.col("trade_date").is_in(list(eff_covered)))
    uncovered_part = joined.filter(pl.col("trade_date").is_in(still_uncovered))

    parts: list[pl.DataFrame] = []
    if not covered_part.is_empty():
        if eff_st_keys.is_empty():
            parts.append(
                covered_part.with_columns(
                    pl.lit(False, dtype=pl.Boolean).alias("_is_st_flag")
                )
            )
        else:
            parts.append(
                covered_part.join(eff_st_keys, on=["ts_code", "trade_date"], how="left")
                .with_columns(
                    pl.col("_is_st_listed").fill_null(False).alias("_is_st_flag")
                )
                .drop("_is_st_listed")
            )

    if not uncovered_part.is_empty():
        # Tier 3: pre-2016 or bak_basic-uncovered dates -> namechange half-open PIT
        nc_raw = (
            _safe_query(client, "namechange", "ts_code,name,start_date,end_date")
            if client is not None
            else pl.DataFrame()
        )
        if nc_raw.is_empty() and control_store is not None and still_uncovered:
            control_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="equity_daily",
                    trade_date=max(still_uncovered),
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code="ST_SOURCE_UNCOVERED",
                    reason=(
                        f"All 3 ST tiers (stock_st/bak_basic/namechange) returned "
                        f"empty on {len(still_uncovered)} date(s); is_st defaulted "
                        f"to False"
                    ),
                )
            )
        parts.append(_attach_namechange_st_half_open(uncovered_part, nc_raw))

    if not parts:
        return joined.with_columns(pl.lit(False, dtype=pl.Boolean).alias("_is_st_flag"))
    if len(parts) == 1:
        return parts[0]
    return pl.concat(parts, how="vertical")


def _assert_equity_companion_coverage(normalized: pl.DataFrame) -> None:
    """Fail-closed per-day companion coverage gate (>= 99% on active trading rows)."""
    if normalized.is_empty():
        return
    susp = (
        pl.col("is_suspended").fill_null(False)
        if "is_suspended" in normalized.columns
        else pl.lit(False)
    )
    active = normalized.filter(
        (_opt_float(normalized, "volume").fill_null(0.0) > 0.0) & (~susp)
    )
    if active.is_empty():
        return
    for (t_date,), day_df in active.group_by(["trade_date"]):
        if not isinstance(t_date, date):
            continue
        total = day_df.height
        if total == 0:
            continue
        adj_non_null = (
            day_df.get_column("adj_factor").drop_nulls().len()
            if "adj_factor" in day_df.columns
            else 0
        )
        adj_cov = adj_non_null / total
        if adj_cov < _COMPANION_MIN_COVERAGE:
            msg = (
                f"equity_daily companion coverage fail-closed on {t_date.isoformat()}: "
                f"adj_factor coverage {adj_cov:.2%} ({adj_non_null}/{total}) < 99%"
            )
            raise CompanionCoverageError(msg)

        if t_date >= STK_LIMIT_AVAILABLE_FROM:
            restricted = (
                day_df.filter(pl.col("limit_rule").fill_null("") != "unrestricted")
                if "limit_rule" in day_df.columns
                else day_df
            )
            r_total = restricted.height
            if r_total == 0:
                continue
            covered = restricted.filter(
                pl.col("up_limit").is_not_null()
                & (pl.col("limit_source").fill_null("") == "exchange")
            ).height
            lim_cov = covered / r_total
            if lim_cov < _COMPANION_MIN_COVERAGE:
                msg = (
                    "equity_daily companion coverage fail-closed on "
                    f"{t_date.isoformat()}: "
                    f"up_limit coverage {lim_cov:.2%} ({covered}/{r_total}) < 99%"
                )
                raise CompanionCoverageError(msg)


def _fetch_suspended_keys(
    client: TushareClient,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Query Tushare ``suspend_d`` for ``suspend_type='S'`` halts on ``trade_dates``."""
    empty = pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "_is_suspend_announced": pl.Boolean,
        }
    )
    parts = [
        part
        for part in _query_each(
            client,
            list(trade_dates),
            lambda worker, day: _safe_query(
                worker,
                "suspend_d",
                "ts_code,trade_date,suspend_type,suspend_timing",
                trade_date=day.strftime("%Y%m%d"),
                suspend_type="S",
            ),
        )
        if not part.is_empty()
    ]
    combined = pl.concat(parts, how="diagonal_relaxed") if parts else empty
    if combined.is_empty():
        return empty
    if "ts_code" not in combined.columns or "trade_date" not in combined.columns:
        return empty
    if "suspend_type" in combined.columns:
        combined = combined.filter(
            pl.col("suspend_type").cast(pl.String).str.strip_chars().str.to_uppercase()
            == "S"
        )
    if combined.is_empty():
        return empty
    return (
        combined.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"])
        .with_columns(pl.lit(True, dtype=pl.Boolean).alias("_is_suspend_announced"))
    )


def _merge_suspended_equity_rows(
    bars_all: pl.DataFrame,
    suspended_keys: pl.DataFrame,
    inst_df: pl.DataFrame,
) -> pl.DataFrame:
    """Combine ``daily`` bars with intraday & full-day ``suspend_d`` halt records."""
    if suspended_keys.is_empty():
        return bars_all.with_columns(
            pl.lit(False, dtype=pl.Boolean).alias("_is_suspend_announced")
        )
    missing_full_day = (
        suspended_keys.select("ts_code", "trade_date")
        .join(inst_df.select("ts_code"), on="ts_code", how="inner")
        .join(
            bars_all.select("ts_code", "trade_date"),
            on=["ts_code", "trade_date"],
            how="anti",
        )
    )
    merged_bars = bars_all
    if not missing_full_day.is_empty():
        full_day_rows = missing_full_day.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("open"),
            pl.lit(None, dtype=pl.Float64).alias("high"),
            pl.lit(None, dtype=pl.Float64).alias("low"),
            pl.lit(None, dtype=pl.Float64).alias("close"),
            pl.lit(None, dtype=pl.Float64).alias("pre_close"),
            pl.lit(0.0, dtype=pl.Float64).alias("vol"),
            pl.lit(0.0, dtype=pl.Float64).alias("amount"),
        )
        merged_bars = pl.concat([bars_all, full_day_rows], how="diagonal_relaxed")
    return merged_bars.join(
        suspended_keys,
        on=["ts_code", "trade_date"],
        how="left",
    ).with_columns(pl.col("_is_suspend_announced").fill_null(False))


def _record_price_limit_divergences(
    control_store: StateControlStore,
    dataset_key: str,
    divergences: Sequence[PriceLimitDivergence],
) -> None:
    if not divergences:
        return
    by_day: dict[date, list[PriceLimitDivergence]] = {}
    for item in divergences:
        by_day.setdefault(item.trade_date, []).append(item)
    for t_date, items in sorted(by_day.items()):
        sample = ", ".join(
            f"{d.ts_code}({d.limit_rule}: ex={d.exchange_up_limit} "
            f"vs rule={d.rule_up_limit})"
            for d in items[:5]
        )
        _LOGGER.warning(
            "Price limit rule divergence on %s %s: %d rows (sample: %s)",
            dataset_key,
            t_date.isoformat(),
            len(items),
            sample,
        )
        control_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key=dataset_key,
                instrument_id=items[0].instrument_id if len(items) == 1 else None,
                trade_date=t_date,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="PRICE_LIMIT_RULE_DIVERGENCE",
                reason=(
                    f"{len(items)} rows diverged >1 tick between exchange limit and "
                    f"deterministic rule (sample: {sample})"
                ),
            )
        )


def _load_dividend_ex_dates(
    lake_reader: LakePartitionReader | None,
    dataset_key: str,
) -> pl.DataFrame | None:
    if lake_reader is None:
        return None
    if "all" not in set(lake_reader.list_partitions(dataset_key)):
        return None
    part = lake_reader.read_partition(dataset_key, "all")
    if part.is_empty() or not {"instrument_id", "ex_date"}.issubset(part.columns):
        return None
    return part.select("instrument_id", "ex_date").drop_nulls()


def fetch_equity_daily_dates(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    trade_dates: Sequence[date],
    dividend_ex_dates: pl.DataFrame | None = None,
    namechange: pl.DataFrame | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> pl.DataFrame:
    """Fetch A-share daily OHLCV + suspend_d + adj_factor + stk_limit with L2 gate."""
    if not trade_dates:
        return empty_lake_frame("equity_daily")
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id", "name", "board", "list_date"
    )
    if inst_df.is_empty():
        return empty_lake_frame("equity_daily")

    bars_raw = _collect_daily_parts(
        client,
        "daily",
        "ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
        trade_dates,
    )
    if bars_raw.is_empty():
        return empty_lake_frame("equity_daily")

    bars_all = (
        bars_raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"], keep="last")
    )
    suspended_keys = _fetch_suspended_keys(client, trade_dates)
    bars_all = _merge_suspended_equity_rows(bars_all, suspended_keys, inst_df)
    adj_raw = _collect_daily_parts(
        client, "adj_factor", "ts_code,trade_date,adj_factor", trade_dates
    )
    bars_all = _left_join_ts_date(
        bars_all,
        adj_raw,
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("adj_factor").cast(pl.Float64, strict=False),
        ),
        fallback_exprs=(pl.lit(None, dtype=pl.Float64).alias("adj_factor"),),
    )
    lim_raw = _collect_daily_parts(
        client, "stk_limit", "ts_code,trade_date,up_limit,down_limit", trade_dates
    )
    bars_all = _left_join_ts_date(
        bars_all,
        lim_raw,
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("up_limit").cast(pl.Float64, strict=False),
            pl.col("down_limit").cast(pl.Float64, strict=False),
        ),
        fallback_exprs=(
            pl.lit(None, dtype=pl.Float64).alias("up_limit"),
            pl.lit(None, dtype=pl.Float64).alias("down_limit"),
        ),
    )
    joined = bars_all.join(inst_df, on="ts_code", how="inner")
    if joined.is_empty():
        return empty_lake_frame("equity_daily")

    if namechange is not None:
        joined = _attach_pit_names(joined, namechange)
    else:
        st_dates = [d for d in trade_dates if d >= _STOCK_ST_AVAILABLE_FROM]
        st_keys, st_covered_dates = (
            _fetch_stock_st_keys(client, st_dates)
            if st_dates
            else (
                pl.DataFrame(
                    schema={
                        "ts_code": pl.String,
                        "trade_date": pl.Date,
                        "_is_st_listed": pl.Boolean,
                    }
                ),
                set(),
            )
        )
        joined = _attach_stock_st_flags(
            joined,
            st_keys,
            st_covered_dates,
            client=client,
            control_store=control_store,
        )
    eff_div_ex = (
        dividend_ex_dates
        if dividend_ex_dates is not None
        else _load_dividend_ex_dates(lake_reader, "ref_dividend")
    )
    open_dates = control_store.list_trading_days(
        min(trade_dates) - timedelta(days=30),
        max(trade_dates),
    )
    normalized, limit_divergences = _normalize_equity_daily(
        joined,
        dividend_ex_dates=eff_div_ex,
        open_dates=open_dates or None,
    )
    _assert_equity_companion_coverage(normalized)
    _record_price_limit_divergences(control_store, "equity_daily", limit_divergences)

    def _refetch_adj(ts_code: str) -> pl.DataFrame:
        raw_ref = _safe_query(
            client, "adj_factor", "ts_code,trade_date,adj_factor", ts_code=ts_code
        )
        if raw_ref.is_empty():
            return pl.DataFrame()
        return raw_ref.select(
            _date_expr("trade_date").alias("trade_date"),
            pl.col("adj_factor").cast(pl.Float64, strict=False),
        ).drop_nulls(subset=["trade_date"])

    return quarantine_adj_factor_jumps(
        normalized,
        dataset_key="equity_daily",
        dividend_ex_dates=dividend_ex_dates,
        adj_col="adj_factor",
        refetch_instrument=_refetch_adj,
        control_store=control_store,
    ).frame


def _normalize_equity_daily(
    joined: pl.DataFrame,
    *,
    dividend_ex_dates: pl.DataFrame | None = None,
    open_dates: Sequence[date] | None = None,
) -> tuple[pl.DataFrame, list[PriceLimitDivergence]]:
    close_col = _opt_float(joined, "close")
    high_col = _opt_float(joined, "high")
    low_col = _opt_float(joined, "low")
    up_col = _opt_float(joined, "up_limit")
    down_col = _opt_float(joined, "down_limit")
    vol_shares = _opt_float(joined, "vol", 100.0)
    amt_yuan = _opt_float(joined, "amount", 1000.0)
    if "_is_st_flag" in joined.columns:
        is_st_expr = pl.col("_is_st_flag").cast(pl.Boolean).fill_null(False)
    else:
        name_col = "_pit_name" if "_pit_name" in joined.columns else "name"
        is_st_expr = (
            pl.col(name_col)
            .cast(pl.String)
            .fill_null("")
            .str.to_uppercase()
            .str.contains("ST")
        )
    susp_announced = (
        pl.col("_is_suspend_announced").fill_null(False)
        if "_is_suspend_announced" in joined.columns
        else pl.lit(False)
    )
    list_date_expr = (
        pl.col("list_date").cast(pl.Date)
        if "list_date" in joined.columns
        else pl.lit(None, dtype=pl.Date).alias("list_date")
    )
    staged = joined.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String),
        pl.col("board").cast(pl.String).alias("board"),
        list_date_expr,
        _opt_float(joined, "open").alias("open"),
        high_col.alias("high"),
        low_col.alias("low"),
        close_col.alias("close"),
        _opt_float(joined, "pre_close").alias("pre_close"),
        vol_shares.alias("volume"),
        amt_yuan.alias("amount"),
        _opt_float(joined, "adj_factor").alias("adj_factor"),
        up_col.alias("up_limit"),
        down_col.alias("down_limit"),
        ((vol_shares.fill_null(0.0) <= 0.0) | susp_announced).alias("is_suspended"),
        is_st_expr.alias("is_st"),
        pl.lit(ADJ_STATUS_OK, dtype=pl.String).alias("adj_status"),
        pl.lit("tushare", dtype=pl.String).alias("source"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")
    applied, divergences = apply_stock_price_limits(
        staged,
        dividend_ex_dates=dividend_ex_dates,
        open_dates=open_dates,
    )
    return (
        applied.select(
            "instrument_id",
            "trade_date",
            "ts_code",
            "board",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "volume",
            "amount",
            "adj_factor",
            "up_limit",
            "down_limit",
            "limit_rule",
            "limit_source",
            "is_suspended",
            "is_st",
            "is_limit_up",
            "is_limit_down",
            "is_one_word_limit",
            "adj_status",
            "source",
        ),
        divergences,
    )


def fetch_equity_daily_basic_dates(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch A-share daily_basic valuation & turnover metrics (RMB yuan / decimal)."""
    if not trade_dates:
        return empty_lake_frame("equity_daily_basic")
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("equity_daily_basic")

    fields = (
        "ts_code,trade_date,pe,pe_ttm,pb,ps,ps_ttm,dv_ratio,dv_ttm,"
        "total_mv,circ_mv,free_share,turnover_rate_f,volume_ratio"
    )
    raw = _collect_daily_parts(client, "daily_basic", fields, trade_dates)
    if raw.is_empty():
        return empty_lake_frame("equity_daily_basic")

    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("equity_daily_basic")
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String),
        _opt_float(merged, "pe").alias("pe"),
        _opt_float(merged, "pe_ttm").alias("pe_ttm"),
        _opt_float(merged, "pb").alias("pb"),
        _opt_float(merged, "ps").alias("ps"),
        _opt_float(merged, "ps_ttm").alias("ps_ttm"),
        _opt_float(merged, "dv_ratio", 0.01).alias("dv_ratio"),
        _opt_float(merged, "dv_ttm", 0.01).alias("dv_ttm"),
        _opt_float(merged, "total_mv", 10_000.0).alias("total_mv"),
        _opt_float(merged, "circ_mv", 10_000.0).alias("circ_mv"),
        _opt_float(merged, "free_share", 10_000.0).alias("free_share"),
        _opt_float(merged, "turnover_rate_f", 0.01).alias("turnover_rate_f"),
        _opt_float(merged, "volume_ratio").alias("volume_ratio"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


def fetch_equity_moneyflow_dates(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch A-share daily moneyflow (converted from 万元 to RMB yuan)."""
    if not trade_dates:
        return empty_lake_frame("equity_moneyflow")
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("equity_moneyflow")
    fields = (
        "ts_code,trade_date,buy_sm_amount,sell_sm_amount,buy_md_amount,"
        "sell_md_amount,buy_lg_amount,sell_lg_amount,buy_elg_amount,"
        "sell_elg_amount,net_mf_amount"
    )
    raw = _collect_daily_parts(
        client,
        "moneyflow",
        fields,
        trade_dates,
        propagate_permission=True,
    )
    if raw.is_empty():
        return empty_lake_frame("equity_moneyflow")
    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("equity_moneyflow")
    net_amt = _opt_float(merged, "net_mf_amount", 10_000.0)
    buy_elg = _opt_float(merged, "buy_elg_amount", 10_000.0)
    sell_elg = _opt_float(merged, "sell_elg_amount", 10_000.0)
    buy_lg = _opt_float(merged, "buy_lg_amount", 10_000.0)
    sell_lg = _opt_float(merged, "sell_lg_amount", 10_000.0)
    buy_md = _opt_float(merged, "buy_md_amount", 10_000.0)
    sell_md = _opt_float(merged, "sell_md_amount", 10_000.0)
    buy_sm = _opt_float(merged, "buy_sm_amount", 10_000.0)
    sell_sm = _opt_float(merged, "sell_sm_amount", 10_000.0)
    total_turnover = 0.5 * (
        buy_elg.fill_null(0.0)
        + sell_elg.fill_null(0.0)
        + buy_lg.fill_null(0.0)
        + sell_lg.fill_null(0.0)
        + buy_md.fill_null(0.0)
        + sell_md.fill_null(0.0)
        + buy_sm.fill_null(0.0)
        + sell_sm.fill_null(0.0)
    )
    net_rate = (
        pl.when(net_amt.is_not_null() & (total_turnover > 0.0))
        .then(net_amt / total_turnover)
        .otherwise(None)
        .cast(pl.Float64)
    )
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String),
        pl.lit("tushare_standard", dtype=pl.String).alias("source_caliber"),
        net_amt.alias("net_amount"),
        buy_elg.alias("buy_elg_amount"),
        sell_elg.alias("sell_elg_amount"),
        buy_lg.alias("buy_lg_amount"),
        sell_lg.alias("sell_lg_amount"),
        buy_md.alias("buy_md_amount"),
        sell_md.alias("sell_md_amount"),
        buy_sm.alias("buy_sm_amount"),
        sell_sm.alias("sell_sm_amount"),
        net_rate.alias("net_amount_rate"),
    ).unique(subset=["instrument_id", "trade_date", "source_caliber"], keep="last")


def _load_prior_etf_shares(
    lake_reader: LakePartitionReader | None,
    *,
    before_date: date,
) -> pl.DataFrame:
    """Load the latest persisted ``fund_share`` prior to ``before_date`` per ETF."""
    if lake_reader is None:
        return pl.DataFrame(
            schema={"instrument_id": pl.Int64, "_prior_share": pl.Float64}
        )
    parts: list[pl.DataFrame] = []
    available = set(lake_reader.list_partitions("etf_daily"))
    for yr in (before_date.year - 1, before_date.year):
        key = str(yr)
        if key not in available:
            continue
        part = lake_reader.read_partition("etf_daily", key)
        if not part.is_empty() and {
            "instrument_id",
            "trade_date",
            "fund_share",
        }.issubset(part.columns):
            filtered = part.filter(
                (pl.col("trade_date") < before_date)
                & pl.col("fund_share").is_not_null()
            ).select(
                pl.col("instrument_id").cast(pl.Int64),
                pl.col("trade_date").cast(pl.Date),
                pl.col("fund_share")
                .cast(pl.Float64, strict=False)
                .alias("_prior_share"),
            )
            if not filtered.is_empty():
                parts.append(filtered)
    if not parts:
        return pl.DataFrame(
            schema={"instrument_id": pl.Int64, "_prior_share": pl.Float64}
        )
    return (
        pl.concat(parts, how="diagonal_relaxed")
        .sort(["instrument_id", "trade_date"])
        .group_by("instrument_id")
        .agg(pl.col("_prior_share").last().alias("_prior_share"))
    )


_ETF_FALLBACK_CODES_PER_CALL: Final[int] = 100
_FUND_NAV_FIELDS: Final[str] = "ts_code,nav_date,ann_date,unit_nav"
_FUND_SHARE_FIELDS: Final[str] = "ts_code,trade_date,fd_share"
_ETF_KEYS: Final[list[str]] = ["ts_code", "trade_date"]


def _empty_nav_rows() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "nav_as_of_date": pl.Date,
            "unit_nav": pl.Float64,
        }
    )


def _empty_share_rows() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "fund_share": pl.Float64,
            "share_as_of_date": pl.Date,
        }
    )


def _shape_fund_nav_rows(raw: pl.DataFrame) -> pl.DataFrame:
    """Shape ``fund_nav``-like rows; the NAV's own ``nav_date`` is its as-of date."""
    if raw.is_empty():
        return _empty_nav_rows()
    ann_expr = (
        _date_expr("ann_date").alias("_ann_date")
        if "ann_date" in raw.columns
        else pl.lit(None, dtype=pl.Date).alias("_ann_date")
    )
    return (
        raw.select(
            pl.col("ts_code").cast(pl.String),
            _date_expr("nav_date").alias("trade_date"),
            ann_expr,
            pl.col("unit_nav").cast(pl.Float64, strict=False),
        )
        .drop_nulls(subset=[*_ETF_KEYS, "unit_nav"])
        .sort(["ts_code", "trade_date", "_ann_date"], nulls_last=False)
        .unique(subset=_ETF_KEYS, keep="last", maintain_order=True)
        .select(
            "ts_code",
            "trade_date",
            pl.col("trade_date").alias("nav_as_of_date"),
            "unit_nav",
        )
    )


def _shape_fund_share_rows(raw: pl.DataFrame) -> pl.DataFrame:
    """Shape ``fund_share``-like rows; shares arrive in 万份, the lake holds 份."""
    if raw.is_empty():
        return _empty_share_rows()
    return (
        raw.select(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("_day"),
            (pl.col("fd_share").cast(pl.Float64, strict=False) * 10_000.0).alias(
                "fund_share"
            ),
        )
        .drop_nulls(subset=["ts_code", "_day", "fund_share"])
        .unique(subset=["ts_code", "_day"], keep="last", maintain_order=True)
        .select(
            "ts_code",
            pl.col("_day").alias("trade_date"),
            "fund_share",
            pl.col("_day").alias("share_as_of_date"),
        )
    )


def _shape_etf_zone_rows(zone: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    Split ``etf_share_size`` rows into the fund NAV and share shapes.

    The zone table is keyed by trading day and its ``nav`` is that day's fund NAV
    (2026-06-12: equal to ``fund_nav.unit_nav`` for all 1,518 shared instruments),
    so the trading day is the NAV's as-of date. Rows without a value are dropped:
    the fund fallback only fills the pairs the zone left without one.
    """
    if zone.is_empty():
        return _empty_nav_rows(), _empty_share_rows()
    dated = (
        zone.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("_day"),
        )
        .drop_nulls(subset=["ts_code", "_day"])
        .unique(subset=["ts_code", "_day"], keep="last", maintain_order=True)
    )
    nav_rows = _shape_fund_nav_rows(
        dated.filter(pl.col("nav").is_not_null()).select(
            "ts_code",
            pl.col("_day").alias("nav_date"),
            pl.col("nav").alias("unit_nav"),
        )
    )
    share_rows = _shape_fund_share_rows(
        dated.filter(pl.col("total_share").is_not_null()).select(
            "ts_code",
            pl.col("_day").alias("trade_date"),
            pl.col("total_share").alias("fd_share"),
        )
    )
    return nav_rows, share_rows


def _published_days(zone: pl.DataFrame) -> list[date]:
    if zone.is_empty():
        return []
    return sorted(
        set(zone.select(_date_expr("trade_date"))["trade_date"].drop_nulls().to_list())
    )


def _etf_zone_gap_codes(
    bars: pl.DataFrame,
    zone_nav: pl.DataFrame,
    zone_share: pl.DataFrame,
    published: Sequence[date],
) -> list[str]:
    """Codes with a bar on a zone-published day but no zone NAV or no zone share."""
    pairs = bars.select(_ETF_KEYS).filter(pl.col("trade_date").is_in(list(published)))
    lacking = pl.concat(
        [
            pairs.join(zone_nav, on=_ETF_KEYS, how="anti"),
            pairs.join(zone_share, on=_ETF_KEYS, how="anti"),
        ]
    )
    return lacking["ts_code"].unique().sort().to_list()


def _fetch_fund_rows_by_code(
    client: TushareClient,
    api_name: str,
    fields: str,
    codes: Sequence[str],
    *,
    start: date,
    end: date,
) -> pl.DataFrame:
    parts = [
        _query_range_with_bisection(
            client,
            api_name,
            fields,
            start_date=start,
            end_date=end,
            extra_params={
                "ts_code": ",".join(codes[index : index + _ETF_FALLBACK_CODES_PER_CALL])
            },
        )
        for index in range(0, len(codes), _ETF_FALLBACK_CODES_PER_CALL)
    ]
    return pl.concat(parts, how="diagonal_relaxed")


def _collect_etf_nav_and_shares(
    client: TushareClient,
    *,
    bars: pl.DataFrame,
    trade_dates: Sequence[date],
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    NAV and shares from the ETF zone; the generic fund interfaces fill the gaps.

    Exchanges publish a session's ``etf_share_size`` rows the next morning, so a
    session with no rows yet (the evening wave fetching today) keeps the by-date
    ``fund_nav``/``fund_share`` path. On published sessions, instruments the zone
    left without a NAV (cross-border ETFs) or without shares (REITs, LOF feeders)
    are filled per code over the batch's date range. The fallback only fills the
    pairs the zone left without a value, so the zone wins wherever it has one and
    the frames carry no duplicates.
    """
    zone = _collect_daily_parts(
        client,
        "etf_share_size",
        "trade_date,ts_code,total_share,nav",
        trade_dates,
        propagate_permission=True,
    )
    zone_nav, zone_share = _shape_etf_zone_rows(zone)
    published = _published_days(zone)
    pending = [day for day in trade_dates if day not in published]

    nav_parts = [zone_nav]
    share_parts = [zone_share]
    gap_codes = _etf_zone_gap_codes(bars, zone_nav, zone_share, published)
    if gap_codes:
        start = min(trade_dates)
        end = max(trade_dates)
        on_published = pl.col("trade_date").is_in(published)
        nav_parts.append(
            _shape_fund_nav_rows(
                _fetch_fund_rows_by_code(
                    client,
                    "fund_nav",
                    _FUND_NAV_FIELDS,
                    gap_codes,
                    start=start,
                    end=end,
                )
            )
            .filter(on_published)
            .join(zone_nav, on=_ETF_KEYS, how="anti")
        )
        share_parts.append(
            _shape_fund_share_rows(
                _fetch_fund_rows_by_code(
                    client,
                    "fund_share",
                    _FUND_SHARE_FIELDS,
                    gap_codes,
                    start=start,
                    end=end,
                )
            )
            .filter(on_published)
            .join(zone_share, on=_ETF_KEYS, how="anti")
        )
    if pending:
        on_pending = pl.col("trade_date").is_in(pending)
        nav_parts.append(
            _shape_fund_nav_rows(
                _collect_daily_parts(
                    client,
                    "fund_nav",
                    _FUND_NAV_FIELDS,
                    pending,
                    date_param="nav_date",
                    propagate_permission=True,
                )
            )
            .filter(on_pending)
            .join(zone_nav, on=_ETF_KEYS, how="anti")
        )
        share_parts.append(
            _shape_fund_share_rows(
                _collect_daily_parts(
                    client,
                    "fund_share",
                    _FUND_SHARE_FIELDS,
                    pending,
                    propagate_permission=True,
                )
            )
            .filter(on_pending)
            .join(zone_share, on=_ETF_KEYS, how="anti")
        )
    nav_all = pl.concat(nav_parts).unique(
        subset=_ETF_KEYS, keep="first", maintain_order=True
    )
    share_all = pl.concat(share_parts).unique(
        subset=_ETF_KEYS, keep="first", maintain_order=True
    )
    return nav_all, share_all


def fetch_etf_daily_dates(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    trade_dates: Sequence[date],
    lake_reader: LakePartitionReader | None = None,
) -> pl.DataFrame:
    """Fetch ETF daily bars, adj, NAV, and shares with L2 adj quarantine."""
    if not trade_dates:
        return empty_lake_frame("etf_daily")
    inst_df = _instrument_lookup_df(control_store, asset_class="etf").select(
        "ts_code",
        "instrument_id",
        "etf_category",
        "settlement_cycle",
        "limit_pct",
        "nav_lag_days",
    )
    if inst_df.is_empty():
        return empty_lake_frame("etf_daily")

    bars_raw = _collect_daily_parts(
        client,
        "fund_daily",
        "ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
        trade_dates,
    )
    if bars_raw.is_empty():
        return empty_lake_frame("etf_daily")

    bars_all = (
        bars_raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"], keep="last")
    )
    bars_all = _left_join_ts_date(
        bars_all,
        _collect_daily_parts(
            client, "fund_adj", "ts_code,trade_date,adj_factor", trade_dates
        ),
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("adj_factor").cast(pl.Float64, strict=False).alias("fund_adj"),
        ),
        fallback_exprs=(pl.lit(None, dtype=pl.Float64).alias("fund_adj"),),
    )
    etf_limit_dates = [d for d in trade_dates if d >= ETF_LIMIT_AVAILABLE_FROM]
    etf_lim_raw = (
        _collect_daily_parts(
            client,
            "etf_limit",
            "ts_code,trade_date,up_limit,down_limit",
            etf_limit_dates,
        )
        if etf_limit_dates
        else pl.DataFrame()
    )
    bars_all = _left_join_ts_date(
        bars_all,
        etf_lim_raw,
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("up_limit").cast(pl.Float64, strict=False),
            pl.col("down_limit").cast(pl.Float64, strict=False),
        ),
        fallback_exprs=(
            pl.lit(None, dtype=pl.Float64).alias("up_limit"),
            pl.lit(None, dtype=pl.Float64).alias("down_limit"),
        ),
    )
    nav_rows, share_rows = _collect_etf_nav_and_shares(
        client,
        bars=bars_all.join(inst_df.select("ts_code"), on="ts_code", how="semi"),
        trade_dates=trade_dates,
    )
    bars_all = bars_all.join(nav_rows, on=_ETF_KEYS, how="left").join(
        share_rows, on=_ETF_KEYS, how="left"
    )

    joined = bars_all.join(inst_df, on="ts_code", how="inner")
    if joined.is_empty():
        return empty_lake_frame("etf_daily")

    normalized, etf_divergences = _normalize_etf_daily(
        joined, lake_reader=lake_reader, min_trade_date=min(trade_dates)
    )
    _record_price_limit_divergences(control_store, "etf_daily", etf_divergences)
    return quarantine_adj_factor_jumps(
        normalized,
        dataset_key="etf_daily",
        adj_col="fund_adj",
        control_store=control_store,
    ).frame


def _load_prior_qdii_navs(
    lake_reader: LakePartitionReader | None,
    *,
    before_date: date,
) -> pl.DataFrame:
    """Load persisted QDII NAVs whose nav_available_date <= recent window."""
    empty = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "_known_nav_date": pl.Date,
            "_known_unit_nav": pl.Float64,
        }
    )
    if lake_reader is None:
        return empty
    parts: list[pl.DataFrame] = []
    available = set(lake_reader.list_partitions("etf_daily"))
    for yr in (before_date.year - 1, before_date.year):
        key = str(yr)
        if key not in available:
            continue
        part = lake_reader.read_partition("etf_daily", key)
        if not part.is_empty() and {
            "instrument_id",
            "trade_date",
            "nav_available_date",
            "unit_nav",
        }.issubset(part.columns):
            filtered = part.filter(
                (pl.col("trade_date") < before_date)
                & pl.col("nav_available_date").is_not_null()
                & pl.col("unit_nav").is_not_null()
                & (pl.col("unit_nav") > 0.0)
            ).select(
                pl.col("instrument_id").cast(pl.Int64),
                pl.col("nav_available_date").cast(pl.Date).alias("_known_nav_date"),
                pl.col("unit_nav").cast(pl.Float64).alias("_known_unit_nav"),
            )
            if not filtered.is_empty():
                parts.append(filtered)
    if not parts:
        return empty
    return pl.concat(parts, how="vertical")


def _normalize_etf_daily(
    joined: pl.DataFrame,
    *,
    lake_reader: LakePartitionReader | None = None,
    min_trade_date: date | None = None,
) -> tuple[pl.DataFrame, list[PriceLimitDivergence]]:
    close_col = _opt_float(joined, "close")
    nav_col = _opt_float(joined, "unit_nav")
    cat_col = pl.col("etf_category").cast(pl.String).fill_null("broad_index")
    is_mm_quote = (cat_col == "money_market") | (
        close_col.is_between(50.0, 150.0) & nav_col.is_between(0.5, 2.0)
    )
    mm_tol = 0.05
    scaled_nav = nav_col * 100.0
    mm_prem = (
        pl.when(((scaled_nav - close_col).abs() / scaled_nav) < mm_tol)
        .then(close_col / scaled_nav - 1.0)
        .when(((nav_col - close_col).abs() / nav_col) < mm_tol)
        .then(close_col / nav_col - 1.0)
        .otherwise(None)
    )
    prem_expr = (
        pl.when(nav_col.is_not_null() & (nav_col > 0.0) & close_col.is_not_null())
        .then(
            pl.when(is_mm_quote)
            .then(mm_prem)
            .otherwise((close_col - nav_col) / nav_col)
        )
        .otherwise(None)
    )
    lag_days = pl.col("nav_lag_days").cast(pl.Int64).fill_null(0)
    nav_avail = (
        pl.when(pl.col("nav_as_of_date").is_not_null())
        .then(pl.col("nav_as_of_date") + pl.duration(days=lag_days))
        .otherwise(None)
        .cast(pl.Date)
    )
    base = (
        joined.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("ts_code").cast(pl.String),
            pl.col("etf_category").cast(pl.String).fill_null("broad_index"),
            _opt_float(joined, "open").alias("open"),
            _opt_float(joined, "high").alias("high"),
            _opt_float(joined, "low").alias("low"),
            close_col.alias("close"),
            _opt_float(joined, "pre_close").alias("pre_close"),
            _opt_float(joined, "vol", 100.0).alias("volume"),
            _opt_float(joined, "amount", 1000.0).alias("amount"),
            _opt_float(joined, "fund_adj").alias("fund_adj"),
            pl.lit(ADJ_STATUS_OK, dtype=pl.String).alias("adj_status"),
            nav_col.alias("unit_nav"),
            _opt_float(joined, "accum_nav").alias("accum_nav"),
            pl.col("nav_as_of_date").cast(pl.Date),
            nav_avail.alias("nav_available_date"),
            lag_days.alias("_nav_lag_days"),
            pl.when(lag_days == 0)
            .then(prem_expr)
            .otherwise(None)
            .alias("nav_premium_rate"),
            _opt_float(joined, "fund_share").alias("fund_share"),
            pl.col("share_as_of_date").cast(pl.Date),
            pl.col("settlement_cycle").cast(pl.Int64).fill_null(1),
            pl.col("limit_pct").cast(pl.Float64).fill_null(0.10),
            _opt_float(joined, "up_limit").alias("up_limit"),
            _opt_float(joined, "down_limit").alias("down_limit"),
            pl.lit("tushare", dtype=pl.String).alias("source"),
        )
        .unique(
            subset=["instrument_id", "trade_date"],
            keep="last",
            maintain_order=True,
        )
        .sort(["instrument_id", "trade_date"])
    )
    # Causal QDII lagged_premium_rate: join only NAVs whose
    # nav_available_date <= trade_date so day D never peeks at D's QDII NAV.
    # Include persisted prior QDII NAVs so single-day Wave 2 runs resolve
    # causal lagged premiums consistently with multi-day bootstrap.
    batch_avail_navs = base.filter(
        (pl.col("_nav_lag_days") > 0)
        & pl.col("nav_available_date").is_not_null()
        & pl.col("unit_nav").is_not_null()
        & (pl.col("unit_nav") > 0.0)
    ).select(
        pl.col("instrument_id"),
        pl.col("nav_available_date").alias("_known_nav_date"),
        pl.col("unit_nav").alias("_known_unit_nav"),
    )
    prior_avail_navs = (
        _load_prior_qdii_navs(lake_reader, before_date=min_trade_date)
        if min_trade_date is not None
        else pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "_known_nav_date": pl.Date,
                "_known_unit_nav": pl.Float64,
            }
        )
    )
    avail_navs = (
        pl.concat([prior_avail_navs, batch_avail_navs], how="vertical")
        .unique(subset=["instrument_id", "_known_nav_date"], keep="last")
        .sort(["_known_nav_date", "instrument_id"])
    )
    if not avail_navs.is_empty():
        base = (
            base.sort(["trade_date", "instrument_id"])
            .join_asof(
                avail_navs,
                left_on="trade_date",
                right_on="_known_nav_date",
                by="instrument_id",
                strategy="backward",
                allow_exact_matches=False,
            )
            .with_columns(
                pl.when(
                    (pl.col("_nav_lag_days") > 0)
                    & pl.col("_known_unit_nav").is_not_null()
                    & (pl.col("_known_unit_nav") > 0.0)
                    & pl.col("close").is_not_null()
                )
                .then(
                    (pl.col("close") - pl.col("_known_unit_nav"))
                    / pl.col("_known_unit_nav")
                )
                .otherwise(None)
                .cast(pl.Float64)
                .alias("lagged_premium_rate")
            )
            .drop("_known_nav_date")
            .sort(["instrument_id", "trade_date"])
        )
    else:
        base = base.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("lagged_premium_rate"),
            pl.lit(None, dtype=pl.Float64).alias("_known_unit_nav"),
        )

    prior_shares = (
        _load_prior_etf_shares(lake_reader, before_date=min_trade_date)
        if min_trade_date is not None
        else pl.DataFrame(
            schema={"instrument_id": pl.Int64, "_prior_share": pl.Float64}
        )
    )
    if not prior_shares.is_empty():
        base = base.join(prior_shares, on="instrument_id", how="left")
    else:
        base = base.with_columns(pl.lit(None, dtype=pl.Float64).alias("_prior_share"))
    # Only use persisted _prior_share on the first row per instrument so internal
    # missing sessions never fall back to a stale pre-batch snapshot.
    prev_share = (
        pl.when(pl.int_range(pl.len()).over("instrument_id") == 0)
        .then(pl.col("_prior_share"))
        .otherwise(pl.col("fund_share").shift(1).over("instrument_id"))
    )
    causal_flow_nav = (
        pl.when(pl.col("_nav_lag_days") > 0)
        .then(pl.col("_known_unit_nav"))
        .otherwise(pl.col("unit_nav"))
    )
    with_delta = (
        base.with_columns(
            pl.when(pl.col("fund_share").is_not_null() & prev_share.is_not_null())
            .then(pl.col("fund_share") - prev_share)
            .otherwise(None)
            .cast(pl.Float64)
            .alias("share_change_1d")
        )
        .with_columns(
            pl.when(
                pl.col("share_change_1d").is_not_null()
                & causal_flow_nav.is_not_null()
                & (causal_flow_nav > 0.0)
            )
            .then(pl.col("share_change_1d") * causal_flow_nav)
            .otherwise(None)
            .cast(pl.Float64)
            .alias("est_net_flow_cny")
        )
        .drop(["_prior_share", "_nav_lag_days", "_known_unit_nav"])
    )
    etf_div_ex = _load_dividend_ex_dates(lake_reader, "etf_dividend")
    with_limits, divergences = apply_etf_price_limits(
        with_delta, dividend_ex_dates=etf_div_ex
    )
    return (
        with_limits.select(
            "instrument_id",
            "trade_date",
            "ts_code",
            "etf_category",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "volume",
            "amount",
            "fund_adj",
            "adj_status",
            "unit_nav",
            "accum_nav",
            "nav_as_of_date",
            "nav_available_date",
            "nav_premium_rate",
            "lagged_premium_rate",
            "fund_share",
            "share_as_of_date",
            "share_change_1d",
            "est_net_flow_cny",
            "settlement_cycle",
            "limit_pct",
            "up_limit",
            "down_limit",
            "limit_rule",
            "limit_source",
            "is_limit_up",
            "is_limit_down",
            "source",
        ),
        divergences,
    )


def fetch_index_daily_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
) -> pl.DataFrame:
    """Fetch CN core benchmark index daily OHLCV with bisection guard."""
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_daily",
            "ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg",
            start_date=start_date,
            end_date=end_date,
            extra_params={"ts_code": code},
        )
        if not raw.is_empty():
            parts.append(raw)
    if not parts:
        return empty_lake_frame("index_daily")
    merged = pl.concat(parts, how="diagonal_relaxed")
    return (
        merged.select(
            pl.col("ts_code").cast(pl.String).alias("index_code"),
            _date_expr("trade_date").alias("trade_date"),
            pl.lit("CN", dtype=pl.String).alias("market"),
            _opt_float(merged, "open").alias("open"),
            _opt_float(merged, "high").alias("high"),
            _opt_float(merged, "low").alias("low"),
            _opt_float(merged, "close").alias("close"),
            _opt_float(merged, "pre_close").alias("pre_close"),
            _opt_float(merged, "vol", 100.0).alias("volume"),
            _opt_float(merged, "amount", 1000.0).alias("amount"),
            _opt_float(merged, "pct_chg", 0.01).alias("pct_change"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )


def fetch_index_valuation_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_INDEX_VALUATION_CODES,
) -> pl.DataFrame:
    """Fetch index_dailybasic valuation (PE, PE_TTM, PB, total_mv, float_mv)."""
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_dailybasic",
            "ts_code,trade_date,total_mv,float_mv,pe,pe_ttm,pb,turnover_rate",
            start_date=start_date,
            end_date=end_date,
            extra_params={"ts_code": code},
        )
        if not raw.is_empty():
            parts.append(raw)
    if not parts:
        return empty_lake_frame("index_valuation")
    merged = pl.concat(parts, how="diagonal_relaxed")
    return (
        merged.select(
            pl.col("ts_code").cast(pl.String).alias("index_code"),
            _date_expr("trade_date").alias("trade_date"),
            _opt_float(merged, "total_mv").alias("total_mv"),
            _opt_float(merged, "float_mv").alias("float_mv"),
            _opt_float(merged, "pe").alias("pe"),
            _opt_float(merged, "pe_ttm").alias("pe_ttm"),
            _opt_float(merged, "pb").alias("pb"),
            _opt_float(merged, "turnover_rate", 0.01).alias("turnover_rate"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )


def fetch_index_futures_basis_range(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    start_date: date,
    end_date: date,
    spot_index_daily: pl.DataFrame,
) -> pl.DataFrame:
    """Fetch CFFEX IF/IC/IM/IH continuous futures basis against spot index closes."""
    adapter = FuturesBasisTushareAdapter(settings=settings, _client=client)
    raw = adapter.fetch_basis(
        start_date=start_date,
        end_date=end_date,
        spot_index_daily=spot_index_daily,
    )
    if raw.is_empty():
        return empty_lake_frame("index_futures_basis")
    return raw.select(
        pl.col("trade_date").cast(pl.Date),
        pl.col("product").cast(pl.String),
        pl.col("ts_code").cast(pl.String),
        pl.col("spot_index_code").cast(pl.String),
        pl.col("futures_close").cast(pl.Float64),
        pl.col("futures_settle").cast(pl.Float64),
        pl.col("spot_close").cast(pl.Float64),
        pl.col("basis").cast(pl.Float64),
        pl.col("basis_rate").cast(pl.Float64),
        pl.col("annualized_basis_rate").cast(pl.Float64),
        pl.col("volume").cast(pl.Float64),
        pl.col("open_interest").cast(pl.Float64),
    ).unique(subset=["product", "trade_date"], keep="last")


def _statement_frame(
    raw: pl.DataFrame,
    statement_type: str,
    *,
    value_map: dict[str, str],
) -> pl.DataFrame:
    numeric_cols = (
        "total_revenue",
        "operate_profit",
        "n_income",
        "basic_eps",
        "total_assets",
        "total_liab",
        "total_hldr_eqy_exc_min_int",
        "n_cashflow_act",
    )
    exprs: list[pl.Expr] = [
        pl.col("ts_code").cast(pl.String),
        _date_expr("end_date").alias("end_date"),
        _date_expr("f_ann_date").alias("f_ann_date"),
        _date_expr("ann_date").alias("ann_date"),
        pl.lit(statement_type, dtype=pl.String).alias("statement_type"),
        pl.col("report_type").cast(pl.Int64, strict=False).fill_null(1),
        pl.col("update_flag").cast(pl.Int64, strict=False).fill_null(0),
    ]
    for col in numeric_cols:
        src = value_map.get(col)
        exprs.append(
            _opt_float(raw, src).alias(col)
            if src is not None
            else pl.lit(None, dtype=pl.Float64).alias(col)
        )
    return raw.select(exprs)


_FINA_INDICATOR_VIP_FIELDS: Final[str] = (
    "ts_code,ann_date,end_date,update_flag,profit_dedt,fcff,q_roe,q_dtprofit_yoy,"
    "q_sales_yoy,q_profit_yoy,roe,roa,grossprofit_margin,netprofit_margin,"
    "debt_to_assets,current_ratio,eps,bps,ocfps"
)


def _normalize_fina_indicator_parts(
    fina_parts: Sequence[pl.DataFrame],
    inst_df: pl.DataFrame,
) -> pl.DataFrame:
    if not fina_parts:
        return pl.DataFrame()
    combined = pl.concat(fina_parts, how="diagonal_relaxed")
    update_expr = (
        pl.col("update_flag")
        .cast(pl.Int64, strict=False)
        .fill_null(0)
        .alias("update_flag")
        if "update_flag" in combined.columns
        else pl.lit(0, dtype=pl.Int64).alias("update_flag")
    )
    return combined.with_columns(
        pl.col("ts_code").cast(pl.String),
        _date_expr("end_date").alias("end_date"),
        _date_expr("ann_date").alias("ann_date"),
        update_expr,
    ).join(inst_df, on="ts_code", how="inner")


def fetch_equity_fina_indicator_year(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    year: int,
) -> pl.DataFrame:
    """Fetch VIP ``fina_indicator`` for all 4 reporting quarters of ``year``."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return pl.DataFrame()
    quarters = (f"{year}0331", f"{year}0630", f"{year}0930", f"{year}1231")
    fina_parts: list[pl.DataFrame] = []
    for period in quarters:
        fi = _safe_query(
            client,
            "fina_indicator_vip",
            _FINA_INDICATOR_VIP_FIELDS,
            period=period,
        )
        if not fi.is_empty():
            fina_parts.append(fi)
    return _normalize_fina_indicator_parts(fina_parts, inst_df)


def fetch_equity_financial_raw_year(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    year: int,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Fetch VIP income/balance/cashflow + fina_indicator for 4 reporting quarters."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("equity_financial_raw"), pl.DataFrame()

    quarters = (f"{year}0331", f"{year}0630", f"{year}0930", f"{year}1231")
    raw_parts: list[pl.DataFrame] = []
    fina_parts: list[pl.DataFrame] = []

    for period in quarters:
        inc = _safe_query(
            client,
            "income_vip",
            "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
            + "total_revenue,operate_profit,n_income_attr_p,basic_eps",
            period=period,
            report_type="1",
        )
        if not inc.is_empty():
            raw_parts.append(
                _statement_frame(
                    inc,
                    "income",
                    value_map={
                        "total_revenue": "total_revenue",
                        "operate_profit": "operate_profit",
                        "n_income": "n_income_attr_p",
                        "basic_eps": "basic_eps",
                    },
                )
            )
        bs = _safe_query(
            client,
            "balancesheet_vip",
            "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
            + "total_assets,total_liab,total_hldr_eqy_exc_min_int",
            period=period,
            report_type="1",
        )
        if not bs.is_empty():
            raw_parts.append(
                _statement_frame(
                    bs,
                    "balance",
                    value_map={
                        "total_assets": "total_assets",
                        "total_liab": "total_liab",
                        "total_hldr_eqy_exc_min_int": "total_hldr_eqy_exc_min_int",
                    },
                )
            )
        cf = _safe_query(
            client,
            "cashflow_vip",
            "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
            + "n_cashflow_act",
            period=period,
            report_type="1",
        )
        if not cf.is_empty():
            raw_parts.append(
                _statement_frame(
                    cf,
                    "cashflow",
                    value_map={"n_cashflow_act": "n_cashflow_act"},
                )
            )
        fi = _safe_query(
            client,
            "fina_indicator_vip",
            _FINA_INDICATOR_VIP_FIELDS,
            period=period,
        )
        if not fi.is_empty():
            fina_parts.append(fi)

    fina_df = _normalize_fina_indicator_parts(fina_parts, inst_df)
    if not raw_parts:
        return empty_lake_frame("equity_financial_raw"), fina_df

    raw_joined = (
        pl.concat(raw_parts, how="diagonal_relaxed")
        .with_columns(
            pl.coalesce("f_ann_date", "ann_date").alias("f_ann_date"),
            pl.coalesce("ann_date", "f_ann_date").alias("ann_date"),
        )
        .drop_nulls(subset=["ts_code", "end_date", "f_ann_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if raw_joined.is_empty():
        return empty_lake_frame("equity_financial_raw"), fina_df

    # Field-level non-null coalescing respecting report_type (1 > 4/5 > 11) before
    # update_flag so late partial NULL receipts never defeat local-162.
    raw_df = deduplicate_financial_disclosures(
        raw_joined,
        control_store=control_store,
        dataset_key="equity_financial_raw",
        include_statement_type=True,
    ).frame
    return raw_df, fina_df


def fetch_equity_financial_ttm_from_raw(
    *,
    raw_frames: Iterable[pl.DataFrame],
    fina_frames: Iterable[pl.DataFrame],
    control_store: StateControlStore,
) -> pl.DataFrame:
    """Build causal PIT ``equity_financial_ttm`` from accumulated raw disclosures."""
    non_empty_raw = [f for f in raw_frames if not f.is_empty()]
    if not non_empty_raw:
        return empty_lake_frame("equity_financial_ttm")
    raw_all = pl.concat(non_empty_raw, how="diagonal_relaxed")
    non_empty_fina = [f for f in fina_frames if not f.is_empty()]
    fina_all = (
        pl.concat(non_empty_fina, how="diagonal_relaxed") if non_empty_fina else None
    )
    return build_financial_ttm(
        raw_all, fina_indicator=fina_all, control_store=control_store
    ).frame


def fetch_equity_earnings_events_range(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """Fetch earnings forecast & express disclosures with ann_date business anchor."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("equity_earnings_events")
    parts: list[pl.DataFrame] = []
    fc = _query_range_with_bisection(
        client,
        "forecast_vip",
        "ts_code,ann_date,end_date,p_change_min,p_change_max,"
        + "net_profit_min,net_profit_max,summary",
        start_date=start_date,
        end_date=end_date,
        propagate_permission=True,
    )
    if not fc.is_empty():
        parts.append(
            fc.select(
                pl.col("ts_code").cast(pl.String),
                pl.lit("forecast", dtype=pl.String).alias("event_type"),
                _date_expr("end_date").alias("end_date"),
                _date_expr("ann_date").alias("ann_date"),
                _opt_float(fc, "p_change_min", 0.01).alias("p_change_min"),
                _opt_float(fc, "p_change_max", 0.01).alias("p_change_max"),
                _opt_float(fc, "net_profit_min", 10_000.0).alias("net_profit_min"),
                _opt_float(fc, "net_profit_max", 10_000.0).alias("net_profit_max"),
                pl.lit(None, dtype=pl.Float64).alias("revenue"),
                pl.lit(None, dtype=pl.Float64).alias("n_income"),
                _opt_str(fc, "summary").alias("summary"),
            )
        )
    ex = _query_range_with_bisection(
        client,
        "express_vip",
        "ts_code,ann_date,end_date,revenue,n_income,perf_summary",
        start_date=start_date,
        end_date=end_date,
        propagate_permission=True,
    )
    if not ex.is_empty():
        parts.append(
            ex.select(
                pl.col("ts_code").cast(pl.String),
                pl.lit("express", dtype=pl.String).alias("event_type"),
                _date_expr("end_date").alias("end_date"),
                _date_expr("ann_date").alias("ann_date"),
                pl.lit(None, dtype=pl.Float64).alias("p_change_min"),
                pl.lit(None, dtype=pl.Float64).alias("p_change_max"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_min"),
                pl.lit(None, dtype=pl.Float64).alias("net_profit_max"),
                _opt_float(ex, "revenue").alias("revenue"),
                _opt_float(ex, "n_income").alias("n_income"),
                _opt_str(ex, "perf_summary").alias("summary"),
            )
        )
    if not parts:
        return empty_lake_frame("equity_earnings_events")
    return (
        pl.concat(parts, how="diagonal_relaxed")
        .drop_nulls(subset=["ts_code", "end_date", "ann_date"])
        .join(inst_df, on="ts_code", how="inner")
        .unique(
            subset=["instrument_id", "event_type", "end_date", "ann_date"],
            keep="last",
        )
    )


def fetch_smart_limit_list_dates(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch limit_list_d (limit-up / limit-down / broken-limit events)."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("smart_limit_list")
    raw = _collect_daily_parts(
        client,
        "limit_list_d",
        "ts_code,trade_date,limit,close,pct_chg,amount,limit_amount,"
        + "open_times,limit_times",
        trade_dates,
        propagate_permission=True,
    )
    if raw.is_empty():
        return empty_lake_frame("smart_limit_list")
    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("smart_limit_list")
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String),
        _opt_str(merged, "limit", "U").alias("limit_type"),
        _opt_float(merged, "close").alias("close"),
        _opt_float(merged, "pct_chg", 0.01).alias("pct_change"),
        _opt_float(merged, "amount").alias("amount"),
        _opt_float(merged, "limit_amount").alias("limit_amount"),
        pl.col("open_times").cast(pl.Int64, strict=False)
        if "open_times" in merged.columns
        else pl.lit(None, dtype=pl.Int64).alias("open_times"),
        pl.col("limit_times").cast(pl.Int64, strict=False)
        if "limit_times" in merged.columns
        else pl.lit(None, dtype=pl.Int64).alias("limit_times"),
    ).unique(subset=["instrument_id", "trade_date", "limit_type"], keep="last")


def _weekly_snapshot_dates(
    control_store: StateControlStore, trade_dates: Sequence[date]
) -> list[date]:
    """
    Days ``pledge_stat`` may hold a snapshot for.

    Fridays, plus the last open day of a week whose Friday is a holiday: the
    snapshot before Spring Festival 2025 is dated Monday 2025-01-27, the last
    open day, so ``pledge_report_date`` and its Friday rule would miss it.
    """
    days = sorted(set(trade_dates))
    open_days = control_store.list_trading_days(days[0], days[-1] + timedelta(days=7))
    if not open_days:
        return days
    keep: list[date] = []
    for day in days:
        if day.weekday() == FRIDAY:
            keep.append(day)
            continue
        index = bisect_right(open_days, day)
        closes_the_week = day in open_days and (
            index == len(open_days)
            or open_days[index].isocalendar()[:2] != day.isocalendar()[:2]
        )
        if closes_the_week:
            keep.append(day)
    return keep


def _fetch_pledge_stat_rows(
    *,
    client: TushareClient,
    inst_df: pl.DataFrame,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Best-effort fetch of weekly ``pledge_stat`` disclosures for requested window."""
    if not trade_dates:
        return empty_lake_frame("smart_pledge_margin")
    raw_all = _collect_daily_parts(
        client,
        "pledge_stat",
        "ts_code,end_date,pledge_ratio,total_share",
        sorted(set(trade_dates)),
        date_param="end_date",
        propagate_permission=False,
    )
    if raw_all.is_empty():
        return empty_lake_frame("smart_pledge_margin")
    if not {"ts_code", "end_date"}.issubset(raw_all.columns):
        return empty_lake_frame("smart_pledge_margin")
    merged = (
        raw_all.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("end_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("smart_pledge_margin")
    # Tushare pledge_stat.pledge_ratio is in percentage points (0..100);
    # canonical Lake v2 unit is decimal fraction (0..1) per local-213 T1.6.
    raw_ratio = _opt_float(merged, "pledge_ratio", 0.01)
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String),
        pl.lit("pledge", dtype=pl.String).alias("record_type"),
        pl.lit(None, dtype=pl.Float64).alias("margin_buy_balance"),
        pl.lit(None, dtype=pl.Float64).alias("short_sell_balance"),
        pl.lit(None, dtype=pl.Float64).alias("margin_buy_amount"),
        pl.lit(None, dtype=pl.Float64).alias("short_sell_volume"),
        raw_ratio.alias("pledge_ratio"),
        _opt_float(merged, "total_share", 10_000.0).alias("total_shares"),
    ).unique(subset=["instrument_id", "trade_date", "record_type"], keep="last")


def fetch_smart_pledge_margin_dates(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch ``margin_detail`` and ``pledge_stat`` into ``smart_pledge_margin``."""
    inst_df = _instrument_lookup_df(control_store).select("ts_code", "instrument_id")
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("smart_pledge_margin")
    frames: list[pl.DataFrame] = []
    raw = _collect_daily_parts(
        client,
        "margin_detail",
        "ts_code,trade_date,rzye,rqye,rzmre,rqmcl",
        trade_dates,
        propagate_permission=True,
    )
    if not raw.is_empty():
        merged = (
            raw.with_columns(
                pl.col("ts_code").cast(pl.String),
                _date_expr("trade_date").alias("trade_date"),
            )
            .drop_nulls(subset=["ts_code", "trade_date"])
            .join(inst_df, on="ts_code", how="inner")
        )
        if not merged.is_empty():
            frames.append(
                merged.select(
                    pl.col("instrument_id").cast(pl.Int64),
                    pl.col("trade_date").cast(pl.Date),
                    pl.col("ts_code").cast(pl.String),
                    pl.lit("margin", dtype=pl.String).alias("record_type"),
                    _opt_float(merged, "rzye").alias("margin_buy_balance"),
                    _opt_float(merged, "rqye").alias("short_sell_balance"),
                    _opt_float(merged, "rzmre").alias("margin_buy_amount"),
                    _opt_float(merged, "rqmcl").alias("short_sell_volume"),
                    pl.lit(None, dtype=pl.Float64).alias("pledge_ratio"),
                    pl.lit(None, dtype=pl.Float64).alias("total_shares"),
                )
            )
    pledge_rows = _fetch_pledge_stat_rows(
        client=client,
        inst_df=inst_df,
        trade_dates=_weekly_snapshot_dates(control_store, trade_dates),
    )
    if not pledge_rows.is_empty():
        frames.append(pledge_rows)
    if not frames:
        return empty_lake_frame("smart_pledge_margin")
    return pl.concat(frames, how="diagonal_relaxed").unique(
        subset=["instrument_id", "trade_date", "record_type"], keep="last"
    )


def fetch_smart_share_float_range(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    start_date: date,
    end_date: date,
    by_ann_date: bool = False,
) -> pl.DataFrame:
    """
    Fetch unlock events over ``[start_date, end_date]`` (one natural day per call).

    - Historical backfill (``by_ann_date=False``) walks unlock dates
      (``start_date=day, end_date=day``) to stay below the proxy pagination echo
      threshold (``local-207``).
    - Daily Wave 2 incremental fetch (``by_ann_date=True``) walks announcement
      dates (``ann_date=day``) so newly announced future unlocks become visible
      immediately on their PIT announcement date.
    """
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("smart_share_float")
    days = [
        start_date + timedelta(days=offset)
        for offset in range(max((end_date - start_date).days + 1, 0))
    ]
    fields = (
        "ts_code,ann_date,float_date,float_share,float_ratio,holder_name,share_type"
    )
    parts = _query_each(
        client,
        days,
        (
            lambda worker, day: worker.query(
                api_name="share_float",
                fields=fields,
                ann_date=day.strftime("%Y%m%d"),
            )
        )
        if by_ann_date
        else (
            lambda worker, day: worker.query(
                api_name="share_float",
                fields=fields,
                start_date=day.strftime("%Y%m%d"),
                end_date=day.strftime("%Y%m%d"),
            )
        ),
    )
    raw = pl.concat(parts, how="diagonal_relaxed") if parts else pl.DataFrame()
    if raw.is_empty():
        return empty_lake_frame("smart_share_float")
    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("ann_date").alias("ann_date"),
            _date_expr("float_date").alias("float_date"),
        )
        .drop_nulls(subset=["ts_code", "ann_date", "float_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("smart_share_float")
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String),
        pl.col("ann_date").cast(pl.Date),
        pl.col("float_date").cast(pl.Date),
        _opt_float(merged, "float_share").alias("float_share"),
        _opt_float(merged, "float_ratio", 0.01).alias("float_ratio"),
        _opt_str(merged, "holder_name", "").alias("holder_name"),
        _opt_str(merged, "share_type", "").alias("share_type"),
    ).unique(
        subset=["instrument_id", "ann_date", "float_date", "holder_name"], keep="last"
    )


def fetch_smart_repurchase_range(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """Fetch structured share repurchase events (repurchase)."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("smart_repurchase")
    raw = _query_range_with_bisection(
        client,
        "repurchase",
        "ts_code,ann_date,end_date,exp_date,proc,vol,amount",
        start_date=start_date,
        end_date=end_date,
        propagate_permission=True,
    )
    if raw.is_empty():
        return empty_lake_frame("smart_repurchase")
    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("ann_date").alias("ann_date"),
            _date_expr("end_date").alias("end_date"),
            _date_expr("exp_date").alias("exp_date"),
        )
        .drop_nulls(subset=["ts_code", "ann_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("smart_repurchase")
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String),
        pl.col("ann_date").cast(pl.Date),
        pl.col("end_date").cast(pl.Date),
        pl.col("exp_date").cast(pl.Date),
        _opt_str(merged, "proc", "").alias("proc"),
        _opt_float(merged, "vol").alias("vol"),
        _opt_float(merged, "amount").alias("amount"),
    ).unique(subset=["instrument_id", "ann_date", "proc"], keep="last")


_REF_DIVIDEND_FIELDS: Final[str] = (
    "ts_code,end_date,ann_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,"
    "cash_div_tax,record_date,ex_date,pay_date,div_listdate,"
    "imp_ann_date,base_date,base_share,update_flag"
)
# local-208 D4(a): daily incremental fetch reads a rolling natural-day window
# of implementation announcement dates (imp_ann_date) so upcoming ex-dividend
# events enter the lake before ex_date and rescheduled events are replaced.
_DIVIDEND_IMP_LOOKBACK_DAYS: Final[int] = 30
# Kept for compatibility with callers inspecting historical window defaults.
_DIVIDEND_LOOKBACK_DAYS: Final[int] = _DIVIDEND_IMP_LOOKBACK_DAYS
_DIVIDEND_REREAD_DAYS: Final[int] = 3


def _shape_ref_dividend(
    raw: pl.DataFrame,
    inst_df: pl.DataFrame,
    *,
    control_store: StateControlStore | None = None,
) -> pl.DataFrame:
    """
    Align raw ``dividend`` rows to the 17-column / 10-PK lake schema (local-208 D1).

    - Normalizes legacy BSE codes (43/83/87 -> 920) via ``instrument_alias``
      before joining ``instrument_master`` (``local-209`` D1).
    - Retains all distinct upstream rows including stage rows (``div_proc`` as-is)
      and only drops rows missing core dates ``(ts_code, ann_date, ex_date)`` or
      exact 10-column PK duplicates.
    """
    if raw.is_empty():
        return empty_lake_frame("ref_dividend")
    working = raw
    if control_store is not None:
        working, _ = _normalize_ts_codes_with_aliases(
            working,
            control_store=control_store,
            inst_df=inst_df,
            dataset_key="ref_dividend",
        )
    opt_date_cols = (
        ("imp_ann_date", "imp_ann_date"),
        ("end_date", "end_date"),
        ("base_date", "base_date"),
        ("record_date", "record_date"),
        ("pay_date", "pay_date"),
        ("share_listing_date", "div_listdate"),
    )
    date_exprs: list[pl.Expr] = [
        pl.col("ts_code").cast(pl.String),
        _date_expr("ann_date").alias("ann_date"),
        _date_expr("ex_date").alias("ex_date"),
    ]
    for dst_col, src_col in opt_date_cols:
        if src_col in working.columns:
            date_exprs.append(_date_expr(src_col).alias(dst_col))
        elif dst_col in working.columns:
            date_exprs.append(_date_expr(dst_col).alias(dst_col))
        else:
            date_exprs.append(pl.lit(None, dtype=pl.Date).alias(dst_col))
    merged = (
        working.with_columns(date_exprs)
        .drop_nulls(subset=["ts_code", "ann_date", "ex_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("ref_dividend")
    shaped = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String),
        pl.col("ann_date").cast(pl.Date),
        pl.col("imp_ann_date").cast(pl.Date),
        pl.col("ex_date").cast(pl.Date),
        pl.col("end_date").cast(pl.Date),
        pl.col("base_date").cast(pl.Date),
        pl.col("record_date").cast(pl.Date),
        pl.col("pay_date").cast(pl.Date),
        _opt_float(merged, "cash_div_tax").alias("cash_div_tax"),
        _opt_float(merged, "stk_div").alias("stk_div"),
        _opt_float(merged, "stk_bo_rate").alias("stk_bo_rate"),
        _opt_float(merged, "stk_co_rate").alias("stk_co_rate"),
        _opt_float(merged, "base_share", 10_000.0).alias("base_share"),
        pl.col("share_listing_date").cast(pl.Date),
        _opt_str(merged, "div_proc", "").alias("div_proc"),
        _opt_str(merged, "update_flag").alias("update_flag"),
    )
    return shaped.unique(
        subset=[
            "instrument_id",
            "ann_date",
            "imp_ann_date",
            "ex_date",
            "end_date",
            "base_date",
            "div_proc",
            "cash_div_tax",
            "stk_div",
            "base_share",
        ],
        keep="last",
        maintain_order=True,
    )


def ref_dividend_window_start(
    control_store: StateControlStore, target_date: date
) -> date:
    """
    First natural ``imp_ann_date`` the daily dividend fetch reads for ``target_date``.

    Decoupled from ``dataset_watermarks.latest_business_date`` (which lags during
    off-season months with zero dividends and caused runaway full-history rescans):
    anchors on a 30-day rolling natural window for reschedule coverage and extends
    further back only when the latest successful ``ingestion_runs.target_date``
    predates that rolling window.
    """
    rolling_start = target_date - timedelta(days=_DIVIDEND_IMP_LOOKBACK_DAYS - 1)
    last_success_target: date | None = None
    for run in control_store.list_ingestion_runs(dataset_key="ref_dividend", limit=50):
        if (
            run.status in {"success", "degraded"}
            and run.target_date is not None
            and run.target_date < target_date
            and (last_success_target is None or run.target_date > last_success_target)
        ):
            last_success_target = run.target_date
    if last_success_target is not None:
        catchup_start = last_success_target + timedelta(days=1)
        return min(rolling_start, catchup_start)
    return rolling_start


def fetch_ref_dividend_range(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    target_date: date,
    since: date | None = None,
) -> pl.DataFrame:
    """
    Fetch stock dividends announced for implementation in ``[since, target_date]``.

    Per ``local-208`` D4(a), daily incremental fetches query Tushare ``dividend``
    by ``imp_ann_date`` over natural days so upcoming ex-dividend events enter
    the lake before ``ex_date`` (powering 3-day ex-dividend alerts and Markets
    Calendar) while the partition writer replaces the fetched ``imp_ann_date``
    window to prevent rescheduled ghost rows.
    """
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("ref_dividend")
    window_start = (
        target_date - timedelta(days=_DIVIDEND_IMP_LOOKBACK_DAYS - 1)
        if since is None
        else min(since, target_date)
    )
    days = [
        window_start + timedelta(days=offset)
        for offset in range((target_date - window_start).days + 1)
    ]
    raw = _collect_daily_parts(
        client,
        "dividend",
        _REF_DIVIDEND_FIELDS,
        days,
        date_param="imp_ann_date",
        fail_closed=True,
    )
    return _shape_ref_dividend(raw, inst_df, control_store=control_store)


def fetch_ref_dividend_history(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """
    Fetch every dividend that went ex in ``[start_date, end_date]``.

    Tushare ``dividend`` answers one ``ex_date`` per call, so the window is
    walked open day by open day: one call per session against one per stock,
    and every returned row is a dated event. Without a calendar the window
    would read as having no dividends, so it raises, and so does a failed day:
    the dataset never checkpoints with partial coverage.
    """
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("ref_dividend")
    days = control_store.list_trading_days(start_date, end_date)
    if not days:
        raise LookupError(
            f"Trading calendar has no open day in [{start_date}, {end_date}]"
        )
    raw = _collect_daily_parts(
        client,
        "dividend",
        _REF_DIVIDEND_FIELDS,
        days,
        date_param="ex_date",
        fail_closed=True,
    )
    return _shape_ref_dividend(raw, inst_df, control_store=control_store)


def _query_index_member_paginated(
    client: TushareClient,
    *,
    is_new: str,
) -> list[pl.DataFrame]:
    """Fetch all pages of Tushare ``index_member_all`` for a given ``is_new`` flag."""
    pages: list[pl.DataFrame] = []
    offset = 0
    while True:
        params: dict[str, object] = {"is_new": is_new}
        if offset > 0:
            params["offset"] = offset
            params["limit"] = _TUSHARE_INDEX_MEMBER_PAGE_CAP
        page = _safe_query(
            client,
            "index_member_all",
            "l1_code,l1_name,ts_code,in_date,out_date",
            propagate_permission=True,
            **params,
        )
        if page.is_empty():
            break
        pages.append(page)
        if page.height < _TUSHARE_INDEX_MEMBER_PAGE_CAP:
            break
        offset += page.height
        if offset >= _TUSHARE_INDEX_MEMBER_MAX_OFFSET:
            break
    return pages


def fetch_ref_industry_member(
    *,
    client: TushareClient,
    control_store: StateControlStore,
) -> pl.DataFrame:
    """Fetch full historical + current SW L1 industry membership (PIT half-open)."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("ref_industry_member")
    parts: list[pl.DataFrame] = []
    for flag in ("Y", "N"):
        parts.extend(_query_index_member_paginated(client, is_new=flag))
    if not parts:
        return empty_lake_frame("ref_industry_member")
    raw = pl.concat(parts, how="diagonal_relaxed")
    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("in_date").alias("effective_from"),
            _date_expr("out_date").alias("effective_to"),
        )
        .drop_nulls(subset=["ts_code", "effective_from"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("ref_industry_member")
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String),
        _opt_str(merged, "l1_code", "UNKNOWN").alias("industry_code"),
        _opt_str(merged, "l1_name", "未分类").alias("industry_name"),
        pl.col("effective_from").cast(pl.Date),
        pl.col("effective_to").cast(pl.Date),
    ).unique(subset=["instrument_id", "industry_code", "effective_from"], keep="last")


def fetch_smart_industry_flow_day(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    target_date: date,
) -> pl.DataFrame:
    """Fetch daily THS industry capital flow."""
    adapter = SmartMoneyV2TushareAdapter(settings=settings, _client=client)
    return adapter.fetch_industry_flow_ths(trade_date=target_date.strftime("%Y%m%d"))


def fetch_smart_industry_flow_dates(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch THS industry capital flow across ``trade_dates`` via 2-way fan-out."""
    if not trade_dates:
        return empty_lake_frame("smart_industry_flow")
    parts = [
        part
        for part in _query_each(
            client,
            list(trade_dates),
            lambda worker, day: fetch_smart_industry_flow_day(
                settings=settings, client=worker, target_date=day
            ),
        )
        if not part.is_empty()
    ]
    if not parts:
        return empty_lake_frame("smart_industry_flow")
    return pl.concat(parts, how="diagonal_relaxed").unique(
        subset=["ts_code", "trade_date"], keep="last"
    )


_HOLDER_NUMBER_MAX_SILENT_NULL_RATIO: Final[float] = 0.02


def _filter_required_columns(
    frame: pl.DataFrame,
    required_cols: tuple[str, ...],
    *,
    finite_cols: tuple[str, ...] = (),
) -> tuple[pl.DataFrame, int]:
    checks: list[pl.Expr] = []
    for col in required_cols:
        if col not in frame.columns:
            checks.append(pl.lit(False))
        elif col in finite_cols:
            checks.append(pl.col(col).is_not_null() & pl.col(col).is_finite())
        else:
            checks.append(pl.col(col).is_not_null())
    valid_mask = pl.all_horizontal(checks)
    cleaned = frame.filter(valid_mask)
    return cleaned, frame.height - cleaned.height


def _clean_smart_holder_frame(
    joined: pl.DataFrame,
    *,
    dataset_key: str,
    control_store: StateControlStore,
    target_date: date,
) -> pl.DataFrame:
    if dataset_key == "smart_holder_trade":
        required_pk = (
            "instrument_id",
            "ann_date",
            "holder_name",
            "in_de",
            "close_date",
        )
        cleaned, dropped_count = _filter_required_columns(joined, required_pk)
        if dropped_count > 0:
            _LOGGER.warning(
                "Dropped %d smart_holder_trade rows missing required PK columns %s",
                dropped_count,
                required_pk,
            )
            control_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key=dataset_key,
                    trade_date=target_date,
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code="HOLDER_TRADE_MISSING_PK_DROPPED",
                    reason=(
                        f"Dropped {dropped_count} smart_holder_trade rows missing "
                        f"required primary key fields {required_pk}"
                    ),
                )
            )
        if cleaned.is_empty():
            return empty_lake_frame(dataset_key)
        # Only drop verbatim full-row duplicates (same-page upstream echoes);
        # never collapse distinct events on a narrower key.
        return cleaned.unique(maintain_order=True)
    if dataset_key == "smart_holder_number":
        required_cols = ("instrument_id", "ann_date", "end_date", "holder_num")
        cleaned, dropped_count = _filter_required_columns(
            joined, required_cols, finite_cols=("holder_num",)
        )
        if dropped_count > 0:
            drop_ratio = dropped_count / joined.height
            _LOGGER.warning(
                "Dropped %d/%d (%.2f%%) smart_holder_number rows missing %s",
                dropped_count,
                joined.height,
                drop_ratio * 100.0,
                required_cols,
            )
            if cleaned.is_empty() or drop_ratio > _HOLDER_NUMBER_MAX_SILENT_NULL_RATIO:
                control_store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        trade_date=target_date,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="HOLDER_NUMBER_EXCESSIVE_NULL_DROPPED",
                        reason=(
                            f"Dropped {dropped_count}/{joined.height} "
                            f"({drop_ratio:.1%}) smart_holder_number rows missing "
                            f"required columns {required_cols}"
                        ),
                    )
                )
        if cleaned.is_empty():
            return empty_lake_frame(dataset_key)
        return cleaned.unique(
            subset=["instrument_id", "ann_date", "end_date"],
            keep="last",
            maintain_order=True,
        )
    return joined


def fetch_smart_holder_window(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    control_store: StateControlStore,
    target_date: date,
    kind: str,
    lookback_days: int = 7,
) -> pl.DataFrame:
    """Fetch holder number or holder trade disclosures over a short lookback window."""
    dataset_key = "smart_holder_number" if kind == "number" else "smart_holder_trade"
    adapter = SmartMoneyV2TushareAdapter(settings=settings, _client=client)
    win_start = target_date - timedelta(days=lookback_days)
    api_name = "stk_holdernumber" if kind == "number" else "stk_holdertrade"
    cap = DEFAULT_PROVIDER_PAGE_CAPS.get(
        api_name, DEFAULT_PROVIDER_PAGE_CAPS["default"]
    )

    def _fetch_slice(s: date, e: date) -> pl.DataFrame:
        c_start = s.strftime("%Y%m%d")
        c_end = e.strftime("%Y%m%d")
        return (
            adapter.fetch_holder_number(start_date=c_start, end_date=c_end)
            if kind == "number"
            else adapter.fetch_holder_trade(start_date=c_start, end_date=c_end)
        )

    raw = fetch_with_bisection_guard(
        _fetch_slice,
        start_date=win_start,
        end_date=target_date,
        page_cap=cap,
    )
    if raw.is_empty() or "ts_code" not in raw.columns:
        return empty_lake_frame(dataset_key)
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame(dataset_key)
    normalized, _ = _normalize_ts_codes_with_aliases(
        raw,
        control_store=control_store,
        inst_df=inst_df,
        dataset_key=dataset_key,
    )
    joined = normalized.join(inst_df, on="ts_code", how="inner")
    if joined.is_empty():
        return empty_lake_frame(dataset_key)
    return _clean_smart_holder_frame(
        joined,
        dataset_key=dataset_key,
        control_store=control_store,
        target_date=target_date,
    )
