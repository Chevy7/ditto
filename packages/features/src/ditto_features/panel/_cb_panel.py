"""Causal convertible bond panel & 15/30 call-trigger counter for FactorPanelBuilder."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date

import polars as pl
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import CBProfileRow, ReferenceReaderPort

from ditto_features.panel.ports import FactorLakePort

__all__ = [
    "build_cb_base_panel",
    "compute_causal_cb_call_trigger_days",
]

_CALL_WINDOW_SESSIONS = 30
_CALL_LOOKBACK_CALENDAR_PAD_DAYS = 70
_DEFAULT_REDEEM_RATIO = 1.30
_CB_PAR_VALUE = 100.0


def _compute_instrument_call_triggers(
    rows: Sequence[Mapping[str, object]],
    *,
    profile: CBProfileRow | None,
) -> list[int]:
    """
    Compute strictly causal 30-session call trigger count for one convertible bond.

    Rules:
    1. ``trade_date < profile.convert_start_date`` -> count is ``0`` and does not
       contribute to the 30-session window.
    2. When causal ``active_call_waiver_until`` is non-null and
       ``trade_date <= active_call_waiver_until``, count resets to ``0`` and the
       rolling window clears completely (post-waiver sessions restart from 0).
    3. On eligible sessions, a day triggers when
       ``underlying_close >= redeem_trigger_ratio * current_convert_price``
       (or ``conversion_value >= par_value * redeem_trigger_ratio`` fallback).
    """
    convert_start = profile.convert_start_date if profile is not None else None
    redeem_ratio = (
        float(profile.redeem_trigger_ratio)
        if profile is not None and profile.redeem_trigger_ratio > 0.0
        else _DEFAULT_REDEEM_RATIO
    )
    par_val = (
        float(profile.par_value)
        if profile is not None and profile.par_value > 0.0
        else _CB_PAR_VALUE
    )

    counts: list[int] = []
    window: list[int] = []
    for row in rows:
        td = row.get("trade_date")
        if not isinstance(td, date):
            counts.append(0)
            continue
        if convert_start is not None and td < convert_start:
            window.clear()
            counts.append(0)
            continue
        waiver_until = row.get("active_call_waiver_until")
        call_status = str(row.get("call_status") or "").strip().lower()
        if (isinstance(waiver_until, date) and td <= waiver_until) or (
            call_status == "waived"
        ):
            window.clear()
            counts.append(0)
            continue

        und_close = row.get("underlying_close")
        conv_px = row.get("current_convert_price")
        conv_val = row.get("conversion_value")
        triggered = False
        if (
            isinstance(und_close, (int, float))
            and isinstance(conv_px, (int, float))
            and float(conv_px) > 0.0
            and float(und_close) > 0.0
        ):
            triggered = float(und_close) >= redeem_ratio * float(conv_px)
        elif isinstance(conv_val, (int, float)) and float(conv_val) > 0.0:
            triggered = float(conv_val) >= par_val * redeem_ratio

        window.append(1 if triggered else 0)
        if len(window) > _CALL_WINDOW_SESSIONS:
            window.pop(0)
        counts.append(sum(window))
    return counts


def compute_causal_cb_call_trigger_days(
    cb_frame: pl.DataFrame,
    *,
    profiles: Mapping[int, CBProfileRow],
) -> pl.DataFrame:
    """Attach strictly causal ``cb.call_trigger_days_30d`` onto a sorted CB panel."""
    if cb_frame.is_empty():
        return cb_frame.with_columns(
            pl.lit(None, dtype=pl.Int64).alias("cb.call_trigger_days_30d")
        )
    ordered = cb_frame.sort(["instrument_id", "trade_date"])
    rows_by_iid: dict[int, list[dict[str, object]]] = {}
    iid_order: list[int] = []
    for row in ordered.iter_rows(named=True):
        iid = int(row["instrument_id"])
        if iid not in rows_by_iid:
            rows_by_iid[iid] = []
            iid_order.append(iid)
        rows_by_iid[iid].append(row)

    all_counts: list[int] = []
    for iid in iid_order:
        all_counts.extend(
            _compute_instrument_call_triggers(
                rows_by_iid[iid], profile=profiles.get(iid)
            )
        )
    return ordered.with_columns(
        pl.Series("cb.call_trigger_days_30d", all_counts, dtype=pl.Int64)
    )


def build_cb_base_panel(
    *,
    lake: FactorLakePort,
    reference_store: ReferenceReaderPort,
    clock: QueryClock,
    start_date: date,
    end_date: date,
    instrument_ids: Sequence[int] | None = None,
) -> pl.DataFrame:
    """
    Assemble PIT-safe convertible bond panel from ``cb_bar_daily`` + ``cb_profile``.

    Exposes canonical DSL columns: ``cb.raw_close``, ``cb.conversion_value``,
    ``cb.conversion_premium_rate``, ``cb.pure_bond_value``,
    ``cb.pure_bond_premium_rate``, ``cb.double_low``, and
    ``cb.call_trigger_days_30d``.
    """
    padded_start = date.fromordinal(
        max(1, start_date.toordinal() - _CALL_LOOKBACK_CALENDAR_PAD_DAYS)
    )
    cb_df = lake.query_bar_spine(
        "cb_bar_daily",
        clock=clock,
        start_date=padded_start,
        end_date=end_date,
        instrument_ids=list(instrument_ids) if instrument_ids is not None else None,
    )
    if cb_df.is_empty():
        return pl.DataFrame()

    profiles = reference_store.list_cb_profiles()
    cb_iids = sorted({int(x) for x in cb_df.get_column("instrument_id").to_list()})
    underlying_map = {
        iid: profiles[iid].underlying_instrument_id
        for iid in cb_iids
        if iid in profiles
    }
    underlying_iids = sorted(set(underlying_map.values()))
    if underlying_iids:
        eq_df = lake.query_bar_spine(
            "eq_bar_daily",
            clock=clock,
            start_date=padded_start,
            end_date=end_date,
            instrument_ids=underlying_iids,
            columns=("instrument_id", "trade_date", "close"),
        )
    else:
        eq_df = pl.DataFrame()

    if not eq_df.is_empty():
        map_df = pl.DataFrame(
            {
                "instrument_id": list(underlying_map.keys()),
                "_underlying_iid": list(underlying_map.values()),
            },
            schema={"instrument_id": pl.Int64, "_underlying_iid": pl.Int64},
        )
        und_renamed = eq_df.select(
            pl.col("instrument_id").cast(pl.Int64).alias("_underlying_iid"),
            pl.col("trade_date"),
            pl.col("close").cast(pl.Float64).alias("underlying_close"),
        )
        enriched = (
            cb_df.join(map_df, on="instrument_id", how="left")
            .join(und_renamed, on=["_underlying_iid", "trade_date"], how="left")
            .drop("_underlying_iid")
        )
    else:
        enriched = cb_df.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("underlying_close")
        )

    with_call = compute_causal_cb_call_trigger_days(enriched, profiles=profiles)
    trimmed = with_call.filter(pl.col("trade_date") >= pl.lit(start_date))
    return trimmed.with_columns(
        pl.col("close").cast(pl.Float64).alias("cb.raw_close"),
        pl.col("conversion_value").cast(pl.Float64).alias("cb.conversion_value"),
        pl.col("conversion_premium_rate")
        .cast(pl.Float64)
        .alias("cb.conversion_premium_rate"),
        pl.col("pure_bond_value").cast(pl.Float64).alias("cb.pure_bond_value"),
        pl.col("pure_bond_premium_rate")
        .cast(pl.Float64)
        .alias("cb.pure_bond_premium_rate"),
        (
            pl.col("close").cast(pl.Float64)
            + pl.lit(100.0) * pl.col("conversion_premium_rate").cast(pl.Float64)
        ).alias("cb.double_low"),
    )
