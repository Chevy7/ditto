"""Shared bar-continuity and companion-anchor loaders for ingestion gates."""

from __future__ import annotations

from datetime import date

import polars as pl

from ditto_data.lake.corporate_events import filter_implemented_etf_dividends
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.quality.adj_quarantine import ADJ_STATUS_SUSPECT_JUMP

__all__ = [
    "all_bars_quarantined",
    "incoming_instrument_ids",
    "latest_prior_in_partition",
    "load_companion_anchor_frame",
    "load_dividend_ex_dates",
    "load_prior_bar_frame",
    "min_incoming_trade_date",
]


def all_bars_quarantined(dataset_key: str, frame: pl.DataFrame) -> bool:
    """L2 retains isolated rows alongside usable bars, never as the only output."""
    column = LAKE_DATASET_SPECS[dataset_key].quarantine_column
    if not column or frame.is_empty() or column not in frame.columns:
        return False
    return (frame.get_column(column) == ADJ_STATUS_SUSPECT_JUMP).fill_null(False).all()


def min_incoming_trade_date(incoming: pl.DataFrame) -> date | None:
    """Return earliest non-null ``trade_date`` in ``incoming`` or ``None``."""
    if incoming.is_empty() or "trade_date" not in incoming.columns:
        return None
    dates_series = incoming.get_column("trade_date")
    if dates_series.dtype == pl.String:
        dates_series = dates_series.str.to_date(strict=False)
    non_null = dates_series.drop_nulls()
    if non_null.len() == 0:
        return None
    min_raw = non_null.min()
    return min_raw if isinstance(min_raw, date) else None


def incoming_instrument_ids(incoming: pl.DataFrame) -> set[int] | None:
    """Return distinct non-null ``instrument_id`` values from ``incoming``."""
    if "instrument_id" not in incoming.columns:
        return None
    return {
        int(iid)
        for iid in incoming.get_column("instrument_id").drop_nulls().unique().to_list()
    }


def latest_prior_in_partition(
    part_df: pl.DataFrame,
    *,
    cutoff_date: date,
    target_ids: set[int] | None,
) -> pl.DataFrame | None:
    """Extract the latest valid bar strictly before ``cutoff_date`` per instrument."""
    if part_df.is_empty() or "trade_date" not in part_df.columns:
        return None
    filtered = part_df.filter(pl.col("trade_date") < cutoff_date)
    if target_ids is not None and "instrument_id" in filtered.columns:
        filtered = filtered.filter(pl.col("instrument_id").is_in(list(target_ids)))
    if "close" in filtered.columns:
        filtered = filtered.filter(
            pl.col("close").is_not_null() & (pl.col("close") > 0.0)
        )
    if "adj_factor" in filtered.columns:
        filtered = filtered.filter(
            pl.col("adj_factor").is_not_null() & (pl.col("adj_factor") > 0.0)
        )
    if filtered.is_empty():
        return None
    return (
        filtered.sort(["instrument_id", "trade_date"])
        .group_by("instrument_id", maintain_order=True)
        .tail(1)
    )


def load_prior_bar_frame(
    reader: LakePartitionReader | None,
    dataset_key: str,
    incoming: pl.DataFrame,
) -> pl.DataFrame | None:
    """Load the latest prior valid bar per instrument across year boundaries."""
    if dataset_key not in {"eq_bar_daily", "etf_bar_daily"}:
        return None
    min_date = min_incoming_trade_date(incoming)
    if min_date is None or reader is None:
        return None

    candidate_parts = [
        part
        for part in reversed(reader.list_partitions(dataset_key))
        if part.isdigit() and int(part) <= min_date.year
    ]
    remaining_ids = incoming_instrument_ids(incoming)
    prior_frames: list[pl.DataFrame] = []
    for part_key in candidate_parts[:2]:
        latest_part = latest_prior_in_partition(
            reader.read_partition(dataset_key, part_key),
            cutoff_date=min_date,
            target_ids=remaining_ids,
        )
        if latest_part is None:
            continue
        prior_frames.append(latest_part)
        if remaining_ids is None:
            break
        remaining_ids -= {
            int(iid) for iid in latest_part.get_column("instrument_id").to_list()
        }
        if not remaining_ids:
            break

    if not prior_frames:
        return None
    combined = prior_frames[0] if len(prior_frames) == 1 else pl.concat(prior_frames)
    return (
        combined.sort(["instrument_id", "trade_date"])
        .group_by("instrument_id", maintain_order=True)
        .tail(1)
    )


def load_dividend_ex_dates(
    reader: LakePartitionReader | None,
    dataset_key: str,
) -> pl.DataFrame | None:
    """Load materialized dividend ex-dates for equity/ETF adj-factor validation."""
    div_key = (
        "corp_dividend_events"
        if dataset_key == "eq_bar_daily"
        else ("etf_dividend_events" if dataset_key == "etf_bar_daily" else None)
    )
    if div_key is None or reader is None:
        return None
    if "all" not in reader.list_partitions(div_key):
        return None
    part = reader.read_partition(div_key, "all")
    if part.is_empty() or not {"instrument_id", "ex_date"}.issubset(part.columns):
        return None
    if div_key == "etf_dividend_events" and (
        "stage" in part.columns or "div_proc" in part.columns
    ):
        part = filter_implemented_etf_dividends(part)
    return part.select("instrument_id", "ex_date").drop_nulls()


def load_companion_anchor_frame(
    reader: LakePartitionReader | None,
    dataset_key: str,
    incoming: pl.DataFrame,
) -> pl.DataFrame | None:
    """Load anchor rows for ``trade_date`` values present in ``incoming``."""
    spec = LAKE_DATASET_SPECS.get(dataset_key)
    if (
        spec is None
        or spec.companion_coverage_anchor is None
        or reader is None
        or incoming.is_empty()
        or "trade_date" not in incoming.columns
    ):
        return None

    anchor_key, _ = spec.companion_coverage_anchor
    dates_col = incoming.get_column("trade_date")
    if dates_col.dtype == pl.String:
        dates_col = dates_col.str.to_date(strict=False)
    target_dates = sorted(
        d for d in dates_col.drop_nulls().unique().to_list() if isinstance(d, date)
    )
    if not target_dates:
        return None

    anchor_spec = LAKE_DATASET_SPECS[anchor_key]
    available_parts = set(reader.list_partitions(anchor_key))
    if not available_parts:
        return None

    if anchor_spec.partitioned_by_year:
        part_keys = sorted({str(d.year) for d in target_dates} & available_parts)
    else:
        part_keys = ["all"] if "all" in available_parts else []
    if not part_keys:
        return None

    needed_cols = ["instrument_id", "trade_date", "volume"]
    if anchor_key == "eq_bar_daily":
        needed_cols.append("is_suspended")

    lf = reader.scan_dataset(anchor_key, partition_keys=part_keys, columns=needed_cols)
    result = lf.filter(pl.col("trade_date").is_in(target_dates)).collect()
    return result if not result.is_empty() else None
