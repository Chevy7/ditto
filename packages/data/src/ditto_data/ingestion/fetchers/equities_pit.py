"""A-share equity PIT helpers (ST, suspension, namechange, price limits)."""

from __future__ import annotations

import threading
import weakref
from collections.abc import Sequence
from datetime import date
from typing import Final

import polars as pl
from ditto_platform.foundation import logger

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
)
from ditto_data.errors.integrity import CompanionCoverageError
from ditto_data.ingestion.fetchers._common import (
    _collect_daily_parts,
    _collect_sparse_daily_range,
    _DailyCollectOptions,
    _date_expr,
    _opt_float,
    _query_each,
    _safe_query,
)
from ditto_data.lake.corporate_events import filter_implemented_etf_dividends
from ditto_data.lake.price_limits import (
    BSE_LAUNCH_DATE,
    MAIN_ST_10PCT_START,
    STK_LIMIT_AVAILABLE_FROM,
    PriceLimitDivergence,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.sources.tushare.client import TushareClient

_CHINEXT_20PCT_START: Final[date] = date(2020, 8, 24)

_STOCK_ST_AVAILABLE_FROM: Final[date] = date(2016, 1, 1)

_COMPANION_MIN_COVERAGE: Final[float] = 0.99

_NAMECHANGE_CACHE_LOCK: Final[threading.Lock] = threading.Lock()
_NAMECHANGE_CACHE: weakref.WeakKeyDictionary[TushareClient, pl.DataFrame] = (
    weakref.WeakKeyDictionary()
)


def _fetch_namechange_cached(client: TushareClient) -> pl.DataFrame:
    """Fetch ``namechange`` once per ``TushareClient`` instance (caching non-empty)."""
    if isinstance(client, TushareClient):
        with _NAMECHANGE_CACHE_LOCK:
            cached = _NAMECHANGE_CACHE.get(client)
        if cached is not None:
            return cached
    nc_raw = _safe_query(
        client, "namechange", "ts_code,name,start_date,end_date,change_reason"
    )
    if isinstance(client, TushareClient) and not nc_raw.is_empty():
        with _NAMECHANGE_CACHE_LOCK:
            _NAMECHANGE_CACHE[client] = nc_raw
    return nc_raw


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
    *,
    catalog_store: LakeCatalogStore | None = None,
) -> tuple[pl.DataFrame, set[date]]:
    """Query Tushare ``stock_st`` per trade date instead of full ``namechange``."""
    empty = pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "_is_st_listed": pl.Boolean,
        }
    )
    raw = _collect_sparse_daily_range(
        client,
        "stock_st",
        "ts_code,trade_date,name",
        trade_dates,
        max_window_days=7,
        options=_DailyCollectOptions(
            auxiliary_permission_degradable=True,
            catalog_store=catalog_store,
            dataset_key="eq_bar_daily",
        ),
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
    *,
    catalog_store: LakeCatalogStore | None = None,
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
        options=_DailyCollectOptions(
            auxiliary_permission_degradable=True,
            catalog_store=catalog_store,
            dataset_key="eq_bar_daily",
        ),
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
    catalog_store: LakeCatalogStore | None,
) -> tuple[pl.DataFrame, set[date]]:
    """Tier 2 ST fallback: fill 2016+ missing dates from ``bak_basic`` + L3 alert."""
    eff_st_keys = st_keys
    eff_covered = set(covered_dates)
    missing_2016_plus = [d for d in uncovered_dates if d >= _STOCK_ST_AVAILABLE_FROM]
    if not missing_2016_plus or client is None:
        return eff_st_keys, eff_covered
    bak_keys, bak_covered = _fetch_bak_basic_st_keys(
        client, missing_2016_plus, catalog_store=catalog_store
    )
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
    if catalog_store is not None:
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="eq_bar_daily",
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
    catalog_store: LakeCatalogStore | None = None,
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
        catalog_store=catalog_store,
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
            _fetch_namechange_cached(client) if client is not None else pl.DataFrame()
        )
        if nc_raw.is_empty() and catalog_store is not None and still_uncovered:
            catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="eq_bar_daily",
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


def _count_covered_price_limits(restricted: pl.DataFrame, trade_date: date) -> int:
    """Count restricted rows with valid price limits for ``trade_date``."""
    is_exchange = pl.col("limit_source").fill_null("") == "exchange"
    if trade_date < BSE_LAUNCH_DATE and "board" in restricted.columns:
        # Prior to BSE's formal launch (2021-11-15), migrated NEEQ Select Tier
        # (.BJ) stocks had no Tushare ``stk_limit`` exchange rows; their ±30%
        # limits come from ``rule_fallback`` while SSE/SZSE require ``exchange``.
        is_bse = (
            pl.col("board").cast(pl.String).str.to_lowercase().fill_null("") == "bse"
        )
        valid_source = is_exchange | (
            is_bse & (pl.col("limit_source").fill_null("") == "rule_fallback")
        )
    else:
        valid_source = is_exchange
    return restricted.filter(pl.col("up_limit").is_not_null() & valid_source).height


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
    for (t_date,), day_df in active.sort("trade_date").group_by(
        ["trade_date"], maintain_order=True
    ):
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
                f"eq_bar_daily companion coverage fail-closed on "
                f"{t_date.isoformat()}: "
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
            covered = _count_covered_price_limits(restricted, t_date)
            lim_cov = covered / r_total
            if lim_cov < _COMPANION_MIN_COVERAGE:
                msg = (
                    "eq_bar_daily companion coverage fail-closed on "
                    f"{t_date.isoformat()}: "
                    f"up_limit coverage {lim_cov:.2%} ({covered}/{r_total}) < 99%"
                )
                raise CompanionCoverageError(msg)


def _fetch_suspended_keys(
    client: TushareClient,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Query Tushare ``suspend_d`` for ``suspend_type='S'`` halts (with timing)."""
    empty = pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "_is_suspend_announced": pl.Boolean,
            "suspend_timing": pl.String,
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
    timing_expr = (
        pl.col("suspend_timing")
        .cast(pl.String)
        .str.strip_chars()
        .replace("", None)
        .alias("suspend_timing")
        if "suspend_timing" in combined.columns
        else pl.lit(None, dtype=pl.String).alias("suspend_timing")
    )
    return (
        combined.select(
            pl.col("ts_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("trade_date"),
            timing_expr,
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .group_by(["ts_code", "trade_date"], maintain_order=True)
        .agg(pl.col("suspend_timing").drop_nulls().first().alias("suspend_timing"))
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
            pl.lit(False, dtype=pl.Boolean).alias("_is_suspend_announced"),
            pl.lit(None, dtype=pl.String).alias("suspend_timing"),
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
    catalog_store: LakeCatalogStore | None,
    dataset_key: str,
    divergences: Sequence[PriceLimitDivergence],
) -> None:
    if not divergences or catalog_store is None:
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
        logger.warning(
            "Price limit rule divergence detected",
            event="price_limit_rule_divergence",
            dataset_key=dataset_key,
            trade_date=t_date.isoformat(),
            row_count=len(items),
            sample=sample,
        )
        catalog_store.record_dq_anomaly(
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
    if "stage" in part.columns or "div_proc" in part.columns:
        part = filter_implemented_etf_dividends(part)
    if part.is_empty():
        return None
    return part.select("instrument_id", "ex_date").drop_nulls()
