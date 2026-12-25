"""Shareholder count and insider trade event fetchers."""

from __future__ import annotations

from collections.abc import Callable
from datetime import (
    date,
    timedelta,
)
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import logger

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
)
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import (
    NetworkError,
    PaginationCorruptionError,
    SourceFetchError,
)
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _bisect_date_range,
    _concat_non_empty_parts,
    _instrument_lookup_df,
    _is_bisectable_range_error,
    _normalize_ts_codes_with_aliases,
    _opt_date,
    _opt_float,
    _opt_str,
    _query_each,
    _split_date_windows,
)
from ditto_data.ingestion.guards import DEFAULT_PROVIDER_PAGE_CAPS
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.tushare.adapters.smart_money import (
    SmartMoneyTushareAdapter,
)
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "fetch_smart_holder_window",
]


_HOLDER_NUMBER_MAX_SILENT_NULL_RATIO: Final[float] = 0.02
_HOLDER_NUMBER_BATCH_LOOKBACK_DAYS: Final[int] = 30
_HOLDER_NUMBER_CODES_PER_BATCH: Final[int] = 15
_HOLDER_NUMBER_SINGLE_PAGE_LIMIT: Final[int] = 3000
_HOLDER_NUMBER_BATCH_BISECT_THRESHOLD: Final[int] = 2800
_HOLDER_NUMBER_SINGLE_CODE_MAX_WINDOW_DAYS: Final[int] = 365
_HOLDER_TRADE_MAX_WINDOW_DAYS: Final[int] = 30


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
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
) -> pl.DataFrame:
    if dataset_key == "corp_insider_trade_events":
        shaped = joined.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("ann_date").cast(pl.Date),
            _opt_str(joined, "holder_name").alias("holder_name"),
            _opt_str(joined, "holder_type").alias("holder_type"),
            _normalize_trade_direction_expr(joined),
            _opt_float(joined, "change_vol").alias("change_shares"),
            _opt_float(joined, "change_ratio").alias("change_ratio"),
            _opt_float(joined, "after_share").alias("post_trade_shares"),
            _opt_float(joined, "after_ratio").alias("post_trade_holding_ratio"),
            _opt_float(joined, "avg_price").alias("avg_price"),
            _opt_date(joined, "begin_date").alias("begin_date"),
            _opt_date(joined, "close_date").alias("close_date"),
            _opt_str(joined, "cur_stage").alias("event_stage"),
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
            logger.warning(
                "Dropped corp_insider_trade_events rows missing PK columns",
                event="insider_trade_missing_pk_dropped",
                dropped_row_count=dropped_count,
                required_pk=required_pk,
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
        deduped = cleaned.unique(
            subset=[
                "instrument_id",
                "ann_date",
                "holder_name",
                "trade_direction",
                "begin_date",
                "close_date",
            ],
            keep="last",
            maintain_order=True,
        )
        return enrich_event_lifecycle_columns(
            dataset_key, deduped, reference_store=reference_store
        )
    if dataset_key == "corp_holder_count_events":
        required_cols = ("instrument_id", "ann_date", "end_date", "holder_num")
        cleaned, dropped_count = _filter_required_columns(
            joined, required_cols, finite_cols=("holder_num",)
        )
        if dropped_count > 0:
            drop_ratio = dropped_count / joined.height
            logger.warning(
                "Dropped corp_holder_count_events rows missing required columns",
                event="holder_count_missing_cols_dropped",
                dropped_row_count=dropped_count,
                total_row_count=joined.height,
                drop_ratio=round(drop_ratio, 4),
                required_cols=required_cols,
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
        deduped = cleaned.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("ann_date").cast(pl.Date),
            pl.col("end_date").cast(pl.Date).alias("record_date"),
            pl.col("holder_num")
            .cast(pl.Float64)
            .round(0)
            .cast(pl.Int64)
            .alias("holder_count"),
        ).unique(
            subset=["instrument_id", "record_date", "ann_date"],
            keep="last",
            maintain_order=True,
        )
        return enrich_event_lifecycle_columns(
            dataset_key, deduped, reference_store=reference_store
        )
    return joined


def _fetch_holder_range_resilient(
    fetch_slice: Callable[[date, date], pl.DataFrame],
    *,
    start_date: date,
    end_date: date,
    page_cap: int,
    max_window_days: int | None = None,
) -> pl.DataFrame:
    """Fetch a holder date range with proactive slicing and single-frame bisection."""
    if (
        max_window_days is not None
        and start_date < end_date
        and (end_date - start_date).days + 1 > max_window_days
    ):
        return _concat_non_empty_parts(
            [
                _fetch_holder_range_resilient(
                    fetch_slice,
                    start_date=win_start,
                    end_date=win_end,
                    page_cap=page_cap,
                )
                for win_start, win_end in _split_date_windows(
                    start_date, end_date, max_window_days
                )
            ]
        )

    def _fetch_guarded(win_start: date, win_end: date) -> pl.DataFrame:
        try:
            frame = fetch_slice(win_start, win_end)
        except (
            PaginationCorruptionError,
            SourceFetchError,
            NetworkError,
            TimeoutError,
        ) as exc:
            if win_start >= win_end or not _is_bisectable_range_error(exc):
                raise
            return _bisect_date_range(_fetch_guarded, win_start, win_end)
        if frame.height < page_cap:
            return frame
        if win_start >= win_end:
            logger.warning(
                "Single-day holder fetch reached page cap",
                event="holder_single_day_page_cap",
                trade_date=win_start.isoformat(),
                page_cap=page_cap,
                row_count=frame.height,
            )
            return frame
        return _bisect_date_range(_fetch_guarded, win_start, win_end)

    return _fetch_guarded(start_date, end_date)


def _collect_holder_number_target_codes(
    reference_store: ReferenceReaderPort,
    inst_df: pl.DataFrame,
) -> list[str]:
    """Return canonical stock ts_codes plus valid historical aliases (e.g. BSE)."""
    master_codes = {
        str(code).strip().upper()
        for code in inst_df.get_column("ts_code").drop_nulls().to_list()
        if str(code).strip()
    }
    alias_map = reference_store.list_alias_map(source="tushare")
    alias_codes = {
        old.strip().upper()
        for old, new in alias_map.items()
        if old.strip() and new.strip().upper() in master_codes
    }
    return sorted(master_codes | alias_codes)


def _fetch_holder_number_batched(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    target_codes: list[str],
    start_date: date,
    end_date: date,
    page_cap: int,
) -> pl.DataFrame:
    """
    Fetch multi-month/multi-year ``stk_holdernumber`` in 15-code single-page batches.

    Per ``local-220``: querying 15 stocks at once with ``limit=3000`` keeps
    responses on a single page (``offset=0``), eliminating deep-offset failures
    and unstable-sort cross-page skips. Dense batches (>= 2800 rows) bisect
    the code list recursively; a single dense code falls back to date slicing.
    """
    c_start = start_date.strftime("%Y%m%d")
    c_end = end_date.strftime("%Y%m%d")
    batches = [
        target_codes[idx : idx + _HOLDER_NUMBER_CODES_PER_BATCH]
        for idx in range(0, len(target_codes), _HOLDER_NUMBER_CODES_PER_BATCH)
    ]

    def _fetch_code_batch(
        worker: TushareClient,
        batch_codes: list[str],
    ) -> pl.DataFrame:
        adapter = SmartMoneyTushareAdapter(settings=settings, _client=worker)
        try:
            frame = adapter.fetch_holder_number(
                ticker=",".join(batch_codes),
                start_date=c_start,
                end_date=c_end,
                limit=_HOLDER_NUMBER_SINGLE_PAGE_LIMIT,
            )
            needs_split = frame.height >= _HOLDER_NUMBER_BATCH_BISECT_THRESHOLD
        except (
            PaginationCorruptionError,
            SourceFetchError,
            NetworkError,
            TimeoutError,
        ) as exc:
            if not _is_bisectable_range_error(exc):
                raise
            frame = pl.DataFrame()
            needs_split = True

        if not needs_split:
            return frame

        if len(batch_codes) > 1:
            mid = len(batch_codes) // 2
            left = _fetch_code_batch(worker, batch_codes[:mid])
            right = _fetch_code_batch(worker, batch_codes[mid:])
            return _concat_non_empty_parts((left, right))

        single_code = batch_codes[0]
        return _fetch_holder_range_resilient(
            lambda s, e: adapter.fetch_holder_number(
                ticker=single_code,
                start_date=s.strftime("%Y%m%d"),
                end_date=e.strftime("%Y%m%d"),
            ),
            start_date=start_date,
            end_date=end_date,
            page_cap=page_cap,
            max_window_days=_HOLDER_NUMBER_SINGLE_CODE_MAX_WINDOW_DAYS,
        )

    parts = [
        part
        for part in _query_each(client, batches, _fetch_code_batch)
        if not part.is_empty()
    ]
    return pl.concat(parts, how="diagonal_relaxed") if parts else pl.DataFrame()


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
    """Fetch holder number or holder trade disclosures over a short or full window."""
    dataset_key = (
        "corp_holder_count_events" if kind == "number" else "corp_insider_trade_events"
    )
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame(dataset_key)

    win_start = target_date - timedelta(days=lookback_days)
    api_name = "stk_holdernumber" if kind == "number" else "stk_holdertrade"
    cap = DEFAULT_PROVIDER_PAGE_CAPS.get(
        api_name, DEFAULT_PROVIDER_PAGE_CAPS["default"]
    )

    if kind == "number" and lookback_days > _HOLDER_NUMBER_BATCH_LOOKBACK_DAYS:
        target_codes = _collect_holder_number_target_codes(reference_store, inst_df)
        raw = _fetch_holder_number_batched(
            settings=settings,
            client=client,
            target_codes=target_codes,
            start_date=win_start,
            end_date=target_date,
            page_cap=cap,
        )
    else:
        adapter = SmartMoneyTushareAdapter(settings=settings, _client=client)

        def _fetch_slice(s: date, e: date) -> pl.DataFrame:
            c_start = s.strftime("%Y%m%d")
            c_end = e.strftime("%Y%m%d")
            return (
                adapter.fetch_holder_number(start_date=c_start, end_date=c_end)
                if kind == "number"
                else adapter.fetch_holder_trade(start_date=c_start, end_date=c_end)
            )

        raw = _fetch_holder_range_resilient(
            _fetch_slice,
            start_date=win_start,
            end_date=target_date,
            page_cap=cap,
            max_window_days=(
                _HOLDER_TRADE_MAX_WINDOW_DAYS if kind != "number" else None
            ),
        )
    if raw.is_empty() or "ts_code" not in raw.columns:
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
        reference_store=reference_store,
        catalog_store=catalog_store,
        target_date=target_date,
    )
