"""
Historical universe projection over Tier 1 Parquet Lake + Tier 2 Control Store.

Unified on :class:`ditto_kernel.query_clock.QueryClock` (closing ``local-161``):
visibility is strictly governed by business-time ``QueryClock(as_of_date, phase)``
rather than local ingestion receipt timestamps.
"""

from __future__ import annotations

from collections.abc import Sequence

import polars as pl
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort

from ditto_data.lake.query_service import LakeQueryService

__all__ = [
    "MASTER_FIELDS",
    "MEMBERSHIP_FIELDS",
    "STATUS_FIELDS",
    "project_historical_universe",
    "project_historical_universe_from_lake",
]

MASTER_FIELDS = ("instrument_id", "list_date", "delist_date")
STATUS_FIELDS = ("instrument_id", "is_suspended")
MEMBERSHIP_FIELDS = ("instrument_id", "index_code")


def _require_clock(clock: object) -> QueryClock:
    if not isinstance(clock, QueryClock):
        msg = (
            "project_historical_universe requires an explicit "
            + f"QueryClock(as_of_date, phase), got {type(clock).__name__}"
        )
        raise TypeError(msg)
    return clock


def _validate_universe_frames(master: pl.DataFrame, status: pl.DataFrame) -> None:
    if not set(MASTER_FIELDS).issubset(master.columns):
        raise ValueError("HISTORY_FIELDS_MISSING")
    if master.schema["instrument_id"] != pl.Int64:
        raise ValueError("HISTORY_INSTRUMENT_INVALID")
    if master.select("list_date", "delist_date").dtypes != [pl.Date, pl.Date]:
        raise ValueError("HISTORY_DATE_PRECISION_INVALID")
    if master.filter(pl.col("delist_date") <= pl.col("list_date")).height:
        raise ValueError("LISTING_INTERVAL_INVALID")
    if master["list_date"].null_count():
        raise ValueError("LISTING_HISTORY_MISSING")
    if master["instrument_id"].is_duplicated().any():
        raise ValueError("HISTORY_INTERVAL_CONFLICT")
    if not set(STATUS_FIELDS).issubset(status.columns):
        raise ValueError("HISTORY_FIELDS_MISSING")
    if status.schema["is_suspended"] != pl.Boolean:
        raise ValueError("TRADING_STATUS_INVALID")
    if status["instrument_id"].is_duplicated().any():
        raise ValueError("HISTORY_INTERVAL_CONFLICT")


def _scope_exclusion_reasons(
    result: pl.DataFrame,
    *,
    membership: pl.DataFrame | None,
    index_id: str | None,
) -> list[pl.Expr]:
    if index_id is not None and membership is None:
        if "tracking_index" not in result.columns:
            raise ValueError("TRACKING_RELATION_MISSING")
        return [
            pl.when(pl.col("tracking_index").is_null()).then(
                pl.lit("TRACKING_RELATION_MISSING")
            ),
            pl.when(pl.col("tracking_index") != index_id).then(
                pl.lit("OTHER_TRACKING_INDEX")
            ),
        ]
    if index_id is not None and membership is not None:
        idx_col = (
            "index_code"
            if "index_code" in membership.columns
            else "index_id"
            if "index_id" in membership.columns
            else None
        )
        if idx_col is None:
            raise ValueError("MEMBERSHIP_HISTORY_MISSING")
        members = membership.filter(pl.col(idx_col) == index_id)[
            "instrument_id"
        ].unique()
        return [
            pl.when(~pl.col("instrument_id").is_in(members.implode())).then(
                pl.lit("NOT_INDEX_MEMBER")
            )
        ]
    if index_id is None and membership is not None:
        raise ValueError("MEMBERSHIP_SCOPE_MISSING")
    return []


def project_historical_universe(
    master: pl.DataFrame,
    status: pl.DataFrame,
    *,
    clock: QueryClock,
    membership: pl.DataFrame | None = None,
    index_id: str | None = None,
) -> pl.DataFrame:
    """
    Retain the observation roster at ``clock`` and attach fail-closed exclusion reasons.

    Parameters
    ----------
    master:
        Instrument master table with ``instrument_id``, ``list_date``, ``delist_date``
        (and optional ``tracking_index`` / ``etf_category``).
    status:
        PIT-visible trading status frame for ``clock`` with ``instrument_id`` and
        ``is_suspended`` (boolean).
    clock:
        Explicit :class:`QueryClock` determining the business-time cutoff.
    membership:
        Optional PIT-visible index weight/membership frame with ``instrument_id``
        and ``index_code`` (or ``index_id``).
    index_id:
        Optional benchmark/index identifier to filter membership or ETF tracking.

    """
    validated_clock = _require_clock(clock)
    as_of = validated_clock.as_of_date
    _validate_universe_frames(master, status)

    identity_fields = ["instrument_id", "list_date", "delist_date"]
    if "tracking_index" in master.columns:
        identity_fields.append("tracking_index")
    result = master.select(identity_fields).join(
        status.select("instrument_id", "is_suspended"),
        on="instrument_id",
        how="left",
    )

    reasons = [
        pl.when(pl.col("list_date") > as_of).then(pl.lit("NOT_YET_LISTED")),
        pl.when(
            pl.col("delist_date").is_not_null() & (pl.col("delist_date") <= as_of)
        ).then(pl.lit("DELISTED")),
        pl.when(pl.col("is_suspended").is_null()).then(
            pl.lit("TRADING_STATUS_MISSING")
        ),
        pl.when(pl.col("is_suspended")).then(pl.lit("SUSPENDED")),
        *_scope_exclusion_reasons(result, membership=membership, index_id=index_id),
    ]

    return (
        result.with_columns(
            pl.concat_list(reasons).list.drop_nulls().alias("exclusion_reasons")
        )
        .with_columns((pl.col("exclusion_reasons").list.len() == 0).alias("investable"))
        .sort("instrument_id")
    )


def _master_frame_from_rows(rows: Sequence[InstrumentMasterRow]) -> pl.DataFrame:
    if not rows:
        return pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "list_date": pl.Date,
                "delist_date": pl.Date,
            }
        )
    return pl.DataFrame(
        {
            "instrument_id": [r.instrument_id for r in rows],
            "list_date": [r.list_date for r in rows],
            "delist_date": [r.delist_date for r in rows],
        },
        schema={
            "instrument_id": pl.Int64,
            "list_date": pl.Date,
            "delist_date": pl.Date,
        },
    )


def _load_latest_index_membership(
    lake_query: LakeQueryService,
    reference_store: ReferenceReaderPort,
    clock: QueryClock,
    index_id: str,
) -> pl.DataFrame:
    empty = pl.DataFrame(schema={"instrument_id": pl.Int64, "index_code": pl.String})
    weights = lake_query.query("idx_constituent_weight_monthly", clock=clock)
    if weights.is_empty():
        return empty
    if "index_code" in weights.columns:
        weights_for_idx = weights.filter(pl.col("index_code") == index_id)
    elif "index_instrument_id" in weights.columns:
        idx_iid = reference_store.resolve_instrument_id(index_id)
        if idx_iid is None:
            return empty
        weights_for_idx = weights.filter(
            pl.col("index_instrument_id") == idx_iid
        ).with_columns(pl.lit(index_id, dtype=pl.String).alias("index_code"))
    else:
        return empty
    if weights_for_idx.is_empty():
        return empty
    latest_obs = weights_for_idx["obs_date"].max()
    return weights_for_idx.filter(pl.col("obs_date") == latest_obs).select(
        "instrument_id", "index_code"
    )


def project_historical_universe_from_lake(
    *,
    lake_query: LakeQueryService,
    reference_store: ReferenceReaderPort,
    clock: QueryClock,
    asset_class: str = "stock",
    index_id: str | None = None,
) -> pl.DataFrame:
    """
    Project the investable universe at ``clock`` from Tier 1 Lake + Tier 2 Store.

    Uses ``QueryClock`` visibility exclusively:
    - Listing intervals from ``instrument_master`` (filtered by ``list_date <= as_of``)
    - Trading/suspension status from ``eq_bar_daily`` or ``etf_bar_daily`` at ``clock``
    - Index constituents from ``idx_constituent_weight_monthly`` at ``clock``
    """
    validated_clock = _require_clock(clock)
    instruments = reference_store.list_instruments(asset_class=asset_class)
    master = _master_frame_from_rows(
        [r for r in instruments if r.list_date is not None]
    )
    if master.is_empty():
        return pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "list_date": pl.Date,
                "delist_date": pl.Date,
                "is_suspended": pl.Boolean,
                "exclusion_reasons": pl.List(pl.String),
                "investable": pl.Boolean,
            }
        )

    dataset_key = "etf_bar_daily" if asset_class == "etf" else "eq_bar_daily"
    bars = lake_query.query(dataset_key, clock=validated_clock)
    if bars.is_empty():
        status = pl.DataFrame(
            schema={"instrument_id": pl.Int64, "is_suspended": pl.Boolean}
        )
    else:
        latest_day = bars["trade_date"].max()
        day_bars = bars.filter(pl.col("trade_date") == latest_day)
        susp_expr = (
            pl.col("is_suspended").fill_null(False).cast(pl.Boolean)
            if "is_suspended" in day_bars.columns
            else (pl.col("volume").fill_null(0.0) <= 0.0).alias("is_suspended")
        )
        status = day_bars.select(
            pl.col("instrument_id").cast(pl.Int64),
            susp_expr,
        ).unique(subset=["instrument_id"], keep="last")

    membership = (
        _load_latest_index_membership(
            lake_query, reference_store, validated_clock, index_id
        )
        if index_id is not None
        else None
    )

    return project_historical_universe(
        master,
        status,
        clock=validated_clock,
        membership=membership,
        index_id=index_id,
    )
