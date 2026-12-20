"""Shareholder count and insider trade event fetchers."""

from __future__ import annotations

from datetime import (
    date,
    timedelta,
)
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
)
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers._common import (
    _LOGGER,
    _instrument_lookup_df,
    _normalize_ts_codes_with_aliases,
    _opt_date,
    _opt_float,
    _opt_str,
)
from ditto_data.ingestion.guards import (
    DEFAULT_PROVIDER_PAGE_CAPS,
    fetch_with_bisection_guard,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.tushare.adapters.smart_money import (
    SmartMoneyTushareAdapter,
)
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "fetch_smart_holder_window",
]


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


def _normalize_trade_direction_expr(df: pl.DataFrame) -> pl.Expr:
    src_col = (
        "trade_direction"
        if "trade_direction" in df.columns
        else ("in_de" if "in_de" in df.columns else None)
    )
    if src_col is None:
        return pl.lit(None, dtype=pl.String).alias("trade_direction")
    norm = pl.col(src_col).cast(pl.String).str.strip_chars().str.to_uppercase()
    return (
        pl.when(norm.is_in(["IN", "INCREASE"]))
        .then(pl.lit("increase", dtype=pl.String))
        .when(norm.is_in(["DE", "DECREASE"]))
        .then(pl.lit("decrease", dtype=pl.String))
        .otherwise(None)
        .alias("trade_direction")
    )


def _clean_smart_holder_frame(
    joined: pl.DataFrame,
    *,
    dataset_key: str,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
) -> pl.DataFrame:
    if dataset_key == "corp_insider_trade_events":
        shaped = joined.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("ts_code").cast(pl.String).alias("ticker"),
            pl.col("ann_date").cast(pl.Date),
            _opt_str(joined, "holder_name").alias("holder_name"),
            _opt_str(joined, "holder_type").alias("holder_type"),
            _normalize_trade_direction_expr(joined),
            _opt_float(joined, "change_vol").alias("change_shares"),
            _opt_float(joined, "change_ratio").alias("change_ratio"),
            _opt_float(joined, "after_share").alias("post_trade_shares"),
            _opt_float(joined, "after_ratio").alias("post_trade_holding_ratio"),
            _opt_float(joined, "avg_price").alias("avg_price"),
            _opt_float(joined, "total_share").alias("total_shares"),
            _opt_date(joined, "begin_date").alias("begin_date"),
            _opt_date(joined, "close_date").alias("close_date"),
            _opt_str(joined, "cur_stage").alias("disclosure_stage"),
        )
        required_pk = (
            "instrument_id",
            "ann_date",
            "holder_name",
            "trade_direction",
            "close_date",
        )
        cleaned, dropped_count = _filter_required_columns(shaped, required_pk)
        if dropped_count > 0:
            _LOGGER.warning(
                "Dropped %d corp_insider_trade_events rows missing PK columns %s",
                dropped_count,
                required_pk,
            )
            if catalog_store is not None:
                catalog_store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        trade_date=target_date,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="HOLDER_TRADE_MISSING_PK_DROPPED",
                        reason=(
                            f"Dropped {dropped_count} corp_insider_trade_events rows "
                            f"missing required primary key fields {required_pk}"
                        ),
                    )
                )
        if cleaned.is_empty():
            return empty_lake_frame(dataset_key)
        # Only drop verbatim full-row duplicates (same-page upstream echoes);
        # never collapse distinct events on a narrower key.
        return cleaned.unique(maintain_order=True)
    if dataset_key == "corp_holder_count_events":
        required_cols = ("instrument_id", "ann_date", "end_date", "holder_num")
        cleaned, dropped_count = _filter_required_columns(
            joined, required_cols, finite_cols=("holder_num",)
        )
        if dropped_count > 0:
            drop_ratio = dropped_count / joined.height
            _LOGGER.warning(
                "Dropped %d/%d (%.2f%%) corp_holder_count_events rows missing %s",
                dropped_count,
                joined.height,
                drop_ratio * 100.0,
                required_cols,
            )
            if (
                cleaned.is_empty() or drop_ratio > _HOLDER_NUMBER_MAX_SILENT_NULL_RATIO
            ) and catalog_store is not None:
                catalog_store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        trade_date=target_date,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="HOLDER_NUMBER_EXCESSIVE_NULL_DROPPED",
                        reason=(
                            f"Dropped {dropped_count}/{joined.height} "
                            f"({drop_ratio:.1%}) corp_holder_count_events rows "
                            f"missing required columns {required_cols}"
                        ),
                    )
                )
        if cleaned.is_empty():
            return empty_lake_frame(dataset_key)
        return cleaned.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("ts_code").cast(pl.String).alias("ticker"),
            pl.col("ann_date").cast(pl.Date),
            pl.col("end_date").cast(pl.Date).alias("record_date"),
            pl.col("holder_num")
            .cast(pl.Float64)
            .round(0)
            .cast(pl.Int64)
            .alias("holder_count"),
        ).unique(
            subset=["instrument_id", "ann_date", "record_date"],
            keep="last",
            maintain_order=True,
        )
    return joined


def fetch_smart_holder_window(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
    kind: str,
    lookback_days: int = 7,
) -> pl.DataFrame:
    """Fetch holder number or holder trade disclosures over a short lookback window."""
    dataset_key = (
        "corp_holder_count_events" if kind == "number" else "corp_insider_trade_events"
    )
    adapter = SmartMoneyTushareAdapter(settings=settings, _client=client)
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
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame(dataset_key)
    normalized, _ = _normalize_ts_codes_with_aliases(
        raw,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key=dataset_key,
    )
    joined = normalized.join(inst_df, on="ts_code", how="inner")
    if joined.is_empty():
        return empty_lake_frame(dataset_key)
    return _clean_smart_holder_frame(
        joined,
        dataset_key=dataset_key,
        catalog_store=catalog_store,
        target_date=target_date,
    )
