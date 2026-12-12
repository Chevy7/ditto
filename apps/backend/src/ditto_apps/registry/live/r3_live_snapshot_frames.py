"""
Build exact live R3 frame inputs from Tier 1 Parquet Lake + Tier 2 Control Store.

Unified on :class:`ditto_kernel.query_clock.QueryClock` (closing ``local-161``):
eliminates raw ``metadata.sqlite`` queries against retired tables
(``trading_calendar``, ``instrument``, ``income_statement``, ``balance_sheet``,
``valuation_metrics``) and enforces ``PRE_OPEN(session)`` visibility across
calendar, index weights, PIT financial TTM, and valuation snapshots.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Literal

import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import StateControlStore
from ditto_kernel.query_clock import QueryClock

__all__ = [
    "LIVE_END",
    "LIVE_START",
    "LiveLane",
    "align_instrument_lifecycle",
    "build_calendar_frame",
    "build_etf_membership_frame",
    "build_fundamental_frame",
    "build_stock_membership_frame",
    "retain_complete_fundamental_membership",
]

type LiveLane = Literal["stock", "etf"]

LIVE_START = date(2015, 2, 1)
LIVE_END = date(2026, 7, 31)
_ETF_TICKERS = ("510050", "510300", "510500")


def build_calendar_frame(
    control_store: StateControlStore,
    *,
    authority_snapshot_id: str,
    start: date = LIVE_START,
    end: date = LIVE_END,
) -> tuple[pl.DataFrame, tuple[date, ...]]:
    """Build the complete natural-day calendar and ordered open sessions from Tier 2."""
    rows = control_store.list_calendar_range(start, end)
    expected_days = (end - start).days + 1
    if len(rows) != expected_days:
        raise ValueError("live calendar does not contain every natural day")
    dates = tuple(date.fromisoformat(str(row["trade_date"])) for row in rows)
    sessions = tuple(
        observed
        for observed, row in zip(dates, rows, strict=True)
        if bool(row["is_open"])
    )
    if not sessions:
        raise ValueError("live calendar contains no open sessions")
    return (
        pl.DataFrame(
            {
                "trade_date": dates,
                "is_open": tuple(bool(row["is_open"]) for row in rows),
                "source_snapshot_id": (authority_snapshot_id,) * len(rows),
            },
            schema={
                "trade_date": pl.Date,
                "is_open": pl.Boolean,
                "source_snapshot_id": pl.String,
            },
        ),
        sessions,
    )


def build_stock_membership_frame(
    lake_query: LakeQueryService,
    sessions: tuple[date, ...],
    *,
    authority_snapshot_id: str,
    index_code: str = "000300.SH",
) -> pl.DataFrame:
    """Project PIT CSI300 baskets at ``QueryClock.pre_open(session)``."""
    parts: list[pl.DataFrame] = []
    for session in sessions:
        clock = QueryClock.pre_open(session)
        weights = lake_query.query("index_weights", clock=clock)
        if weights.is_empty():
            raise ValueError(f"CSI300 PIT membership evidence is missing on {session}")
        if "index_code" in weights.columns:
            weights = weights.filter(pl.col("index_code") == index_code)
        if weights.is_empty():
            raise ValueError(
                f"{index_code} PIT membership evidence is missing on {session}"
            )
        latest_obs = weights["obs_date"].max()
        basket = weights.filter(pl.col("obs_date") == latest_obs).unique(
            subset=["instrument_id"], keep="last"
        )
        parts.append(
            basket.select(
                pl.lit(session).cast(pl.Date).alias("trade_date"),
                pl.col("instrument_id").cast(pl.Int64),
                pl.lit(True).alias("is_member"),
                pl.col("obs_date").cast(pl.Date).alias("known_at"),
                pl.lit(authority_snapshot_id).alias("source_snapshot_id"),
            )
        )
    return pl.concat(parts).sort(["trade_date", "instrument_id"])


def build_etf_membership_frame(
    control_store: StateControlStore,
    sessions: tuple[date, ...],
    *,
    authority_snapshot_id: str,
    tickers: tuple[str, ...] = _ETF_TICKERS,
) -> pl.DataFrame:
    """Resolve an exact portable ETF universe from Tier 2 ``instrument_master``."""
    if not tickers:
        raise ValueError("live ETF ticker selection is empty")
    if len(set(tickers)) != len(tickers):
        raise ValueError("live ETF ticker selection contains duplicates")
    etf_rows = control_store.list_instruments(asset_class="etf")
    by_ticker: dict[str, list[int]] = {}
    for row in etf_rows:
        if row.ticker in tickers:
            by_ticker.setdefault(row.ticker, []).append(row.instrument_id)
    missing_or_ambiguous = tuple(
        ticker for ticker in tickers if len(by_ticker.get(ticker, ())) != 1
    )
    if missing_or_ambiguous:
        rendered = ", ".join(missing_or_ambiguous)
        raise ValueError(f"live ETF metadata is incomplete: {rendered}")
    instrument_ids = tuple(sorted(by_ticker[ticker][0] for ticker in tickers))
    return pl.DataFrame(
        {
            "trade_date": tuple(day for day in sessions for _ in instrument_ids),
            "instrument_id": instrument_ids * len(sessions),
            "is_member": (True,) * (len(sessions) * len(instrument_ids)),
            "known_at": tuple(
                day - timedelta(days=1) for day in sessions for _ in instrument_ids
            ),
            "source_snapshot_id": (authority_snapshot_id,)
            * (len(sessions) * len(instrument_ids)),
        },
        schema={
            "trade_date": pl.Date,
            "instrument_id": pl.Int64,
            "is_member": pl.Boolean,
            "known_at": pl.Date,
            "source_snapshot_id": pl.String,
        },
    )


def build_fundamental_frame(
    lake_query: LakeQueryService,
    lane: LiveLane,
    instrument_ids: tuple[int, ...],
    *,
    authority_snapshot_id: str,
    clock: QueryClock | None = None,
) -> pl.DataFrame:
    """Build PIT factor leaves from ``equity_financial_ttm`` and daily basic."""
    if lane == "etf":
        return pl.DataFrame(
            {
                "instrument_id": instrument_ids,
                "known_at": (LIVE_START - timedelta(days=1),) * len(instrument_ids),
                "roe": (0.0,) * len(instrument_ids),
                "net_margin": (0.0,) * len(instrument_ids),
                "eps": (0.0,) * len(instrument_ids),
                "net_income": (0.0,) * len(instrument_ids),
                "equity": (0.0,) * len(instrument_ids),
                "earnings_per_share": (0.0,) * len(instrument_ids),
                "market_cap": (0.0,) * len(instrument_ids),
                "source_snapshot_id": (authority_snapshot_id,) * len(instrument_ids),
            },
            schema={
                "instrument_id": pl.Int64,
                "known_at": pl.Date,
                "roe": pl.Float64,
                "net_margin": pl.Float64,
                "eps": pl.Float64,
                "net_income": pl.Float64,
                "equity": pl.Float64,
                "earnings_per_share": pl.Float64,
                "market_cap": pl.Float64,
                "source_snapshot_id": pl.String,
            },
        )

    effective_clock = clock or QueryClock.post_close(LIVE_END)
    ttm = lake_query.query(
        "equity_financial_ttm",
        clock=effective_clock,
        instrument_ids=list(instrument_ids),
    )
    if ttm.is_empty():
        return pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "known_at": pl.Date,
                "roe": pl.Float64,
                "net_margin": pl.Float64,
                "eps": pl.Float64,
                "net_income": pl.Float64,
                "equity": pl.Float64,
                "earnings_per_share": pl.Float64,
                "market_cap": pl.Float64,
                "source_snapshot_id": pl.String,
            }
        )

    equity_col = (
        "total_equity"
        if "total_equity" in ttm.columns
        else "total_hldr_eqy_exc_min_int"
    )
    eps_col = "eps_ttm" if "eps_ttm" in ttm.columns else "basic_eps"
    financial = (
        ttm.with_columns(
            pl.col("available_date").cast(pl.Date).alias("known_at"),
            pl.col("net_profit_ttm").cast(pl.Float64).alias("net_income"),
            pl.col(equity_col).cast(pl.Float64).alias("equity")
            if equity_col in ttm.columns
            else pl.lit(None, dtype=pl.Float64).alias("equity"),
            pl.col("revenue_ttm").cast(pl.Float64).alias("_revenue_ttm"),
            pl.col(eps_col).cast(pl.Float64).alias("eps")
            if eps_col in ttm.columns
            else pl.lit(None, dtype=pl.Float64).alias("eps"),
            pl.col("roe_ttm").cast(pl.Float64).alias("roe")
            if "roe_ttm" in ttm.columns
            else (
                pl.col("net_profit_ttm").cast(pl.Float64)
                / pl.col(equity_col).cast(pl.Float64)
            ).alias("roe"),
        )
        .with_columns(
            pl.when(
                pl.col("_revenue_ttm").is_not_null() & (pl.col("_revenue_ttm") != 0.0)
            )
            .then(pl.col("net_income") / pl.col("_revenue_ttm"))
            .otherwise(None)
            .alias("net_margin"),
            pl.col("eps").alias("earnings_per_share"),
        )
        .filter(
            pl.col("roe").is_finite()
            & pl.col("net_margin").is_finite()
            & pl.col("eps").is_finite()
        )
        .sort(["instrument_id", "known_at", "end_date"])
        .unique(subset=("instrument_id", "known_at"), keep="last")
        .select(
            "instrument_id",
            "known_at",
            "roe",
            "net_margin",
            "eps",
            "net_income",
            "equity",
            "earnings_per_share",
        )
        .sort(["instrument_id", "known_at"])
    )

    valuation = lake_query.query(
        "equity_daily_basic",
        clock=effective_clock,
        instrument_ids=list(instrument_ids),
    )
    if valuation.is_empty():
        return financial.head(0).with_columns(
            pl.lit(None, dtype=pl.Float64).alias("market_cap"),
            pl.lit(authority_snapshot_id).alias("source_snapshot_id"),
        )
    mv_col = "total_mv" if "total_mv" in valuation.columns else "circ_mv"
    valuation = (
        valuation.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date).alias("known_at"),
            pl.col(mv_col).cast(pl.Float64).alias("market_cap"),
        )
        .filter(pl.col("market_cap").is_finite() & (pl.col("market_cap") > 0.0))
        .unique(subset=("instrument_id", "known_at"), keep="last")
        .sort(["instrument_id", "known_at"])
    )
    return (
        valuation.join_asof(
            financial,
            on="known_at",
            by="instrument_id",
            strategy="backward",
        )
        .drop_nulls(("roe", "net_margin", "eps", "market_cap"))
        .with_columns(pl.lit(authority_snapshot_id).alias("source_snapshot_id"))
        .select(
            "instrument_id",
            "known_at",
            "roe",
            "net_margin",
            "eps",
            "net_income",
            "equity",
            "earnings_per_share",
            "market_cap",
            "source_snapshot_id",
        )
        .sort(["instrument_id", "known_at"])
    )


def retain_complete_fundamental_membership(
    membership: pl.DataFrame,
    fundamental: pl.DataFrame,
) -> pl.DataFrame:
    """Start stock eligibility only after one complete PIT row is knowable."""
    first_known = fundamental.group_by("instrument_id").agg(
        pl.col("known_at").min().alias("first_fundamental_known_at")
    )
    return (
        membership.join(first_known, on="instrument_id", how="left")
        .filter(
            pl.col("first_fundamental_known_at").is_not_null()
            & (pl.col("first_fundamental_known_at") < pl.col("trade_date"))
        )
        .drop("first_fundamental_known_at")
        .sort(["trade_date", "instrument_id"])
    )


def align_instrument_lifecycle(
    control_store: StateControlStore,
    membership: pl.DataFrame,
) -> pl.DataFrame:
    """Remove index rows outside exact listed and delisted date boundaries."""
    instrument_ids = tuple(
        sorted(int(item) for item in membership["instrument_id"].unique())
    )
    if not instrument_ids:
        raise ValueError("live membership has no instrument identities")
    rows = control_store.list_instruments(instrument_ids=instrument_ids)
    observed_ids = {row.instrument_id for row in rows}
    missing = sorted(set(instrument_ids) - observed_ids)
    if missing:
        rendered = ", ".join(str(item) for item in missing)
        raise ValueError(f"live membership instrument metadata is missing: {rendered}")
    lifecycle = pl.DataFrame(
        {
            "instrument_id": tuple(row.instrument_id for row in rows),
            "_list_date": tuple(row.list_date for row in rows),
            "_delist_date": tuple(row.delist_date for row in rows),
        },
        schema={
            "instrument_id": pl.Int64,
            "_list_date": pl.Date,
            "_delist_date": pl.Date,
        },
    )
    aligned = (
        membership.join(lifecycle, on="instrument_id", how="inner")
        .filter(
            (
                pl.col("_list_date").is_null()
                | (pl.col("trade_date") >= pl.col("_list_date"))
            )
            & (
                pl.col("_delist_date").is_null()
                | (pl.col("trade_date") <= pl.col("_delist_date"))
            )
        )
        .drop("_list_date", "_delist_date")
        .sort(["trade_date", "instrument_id"])
    )
    if aligned.is_empty():
        raise ValueError("live membership is empty after lifecycle alignment")
    return aligned
