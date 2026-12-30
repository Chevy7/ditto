"""Corporate event fetchers (equity pledge, share float, repurchase, dividends)."""

from __future__ import annotations

from bisect import bisect_right
from calendar import FRIDAY
from collections.abc import Sequence
from dataclasses import dataclass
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
from ditto_data.errors.network import DataValidationError, OffsetLimitExceededError
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _attach_available_date_offset,
    _collect_daily_parts,
    _DailyCollectOptions,
    _date_expr,
    _instrument_lookup_df,
    _is_offset_validation_error,
    _normalize_ts_codes_with_aliases,
    _opt_float,
    _opt_int,
    _opt_str,
    _query_each,
    _query_range_with_bisection,
    resolve_equity_instrument_ids,
)
from ditto_data.lake.contracts import get_lake_field_contract
from ditto_data.lake.corporate_events import (
    enrich_event_lifecycle_columns,
    known_unlock_ratio_exceeds_one,
    unlock_total,
)
from ditto_data.lake.schemas import (
    attach_dividend_terms_hash,
    empty_lake_frame,
    get_lake_schema,
)
from ditto_data.sources.tushare import tushare_code_params
from ditto_data.sources.tushare.adapters.capital_corporate import (
    parse_share_float_dates,
    share_float_measure,
)
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "ShareFloatFetchOptions",
    "fetch_corp_equity_pledge_weekly_dates",
    "fetch_ref_dividend_history",
    "fetch_ref_dividend_range",
    "fetch_smart_repurchase_range",
    "fetch_smart_share_float_range",
    "ref_dividend_window_start",
]


def _weekly_snapshot_dates(
    reference_store: ReferenceReaderPort, trade_dates: Sequence[date]
) -> list[date]:
    """
    Days ``pledge_stat`` may hold a snapshot for.

    Fridays, plus the last open day of a week whose Friday is a holiday: the
    snapshot before Spring Festival 2025 is dated Monday 2025-01-27, the last
    open day, so ``pledge_report_date`` and its Friday rule would miss it.
    """
    days = sorted(set(trade_dates))
    open_days = reference_store.list_trading_days(days[0], days[-1] + timedelta(days=7))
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


def fetch_corp_equity_pledge_weekly_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch weekly ``pledge_stat`` disclosures into ``corp_equity_pledge_weekly``."""
    inst_df = _instrument_lookup_df(reference_store).select("ts_code", "instrument_id")
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("corp_equity_pledge_weekly")
    snapshot_dates = _weekly_snapshot_dates(reference_store, trade_dates)
    if not snapshot_dates:
        return empty_lake_frame("corp_equity_pledge_weekly")
    raw_all = _collect_daily_parts(
        client,
        "pledge_stat",
        "ts_code,end_date,pledge_count,unrest_pledge,rest_pledge,"
        + "pledge_ratio,total_share",
        sorted(set(snapshot_dates)),
        options=_DailyCollectOptions(
            date_param="end_date",
            auxiliary_permission_degradable=True,
            catalog_store=catalog_store,
            dataset_key="corp_equity_pledge_weekly",
        ),
    )
    if raw_all.is_empty() or not {"ts_code", "end_date"}.issubset(raw_all.columns):
        return empty_lake_frame("corp_equity_pledge_weekly")
    merged = resolve_equity_instrument_ids(
        raw_all.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("end_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="corp_equity_pledge_weekly",
    )
    if merged.is_empty():
        return empty_lake_frame("corp_equity_pledge_weekly")
    raw_ratio = _opt_float(merged, "pledge_ratio", 0.01)
    base = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        _opt_int(merged, "pledge_count").alias("pledge_count"),
        _opt_float(merged, "unrest_pledge", 10_000.0).alias(
            "unrestricted_pledged_shares"
        ),
        _opt_float(merged, "rest_pledge", 10_000.0).alias("restricted_pledged_shares"),
        raw_ratio.alias("pledge_ratio"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")
    return _attach_available_date_offset(
        base,
        date_col="trade_date",
        offset_days=2,
        reference_store=reference_store,
    ).select(
        "instrument_id",
        "trade_date",
        "available_date",
        "pledge_count",
        "unrestricted_pledged_shares",
        "restricted_pledged_shares",
        "pledge_ratio",
    )


_SHARE_FLOAT_SINGLE_PAGE_LIMIT: Final[int] = 6000
_SHARE_FLOAT_BISECT_THRESHOLD: Final[int] = 5500

_SHARE_FLOAT_SINGLE_DAY_ALERT_ROWS: Final[int] = 8800
_SHARE_FLOAT_CODE_BATCH_SIZE: Final[int] = 50

_REPURCHASE_MAX_WINDOW_DAYS: Final[int] = 90

_SHARE_FLOAT_FIELDS: Final[str] = (
    "ts_code,ann_date,float_date,float_share,float_ratio,holder_name,share_type"
)


def _collect_share_float_target_codes(
    reference_store: ReferenceReaderPort,
    inst_df: pl.DataFrame,
) -> list[str]:
    """Return canonical stock ts_codes plus valid historical aliases."""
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


def _fetch_share_float_code_slice(
    worker: TushareClient,
    *,
    date_param: str,
    day_compact: str,
    codes: Sequence[str],
) -> pl.DataFrame:
    """Query ``share_float`` for one code batch, bisecting if offset cap is hit."""
    try:
        return worker.query(
            api_name="share_float",
            fields=_SHARE_FLOAT_FIELDS,
            **tushare_code_params(",".join(codes), **{date_param: day_compact}),
        )
    except Exception as exc:
        if len(codes) <= 1 or not (
            isinstance(exc, OffsetLimitExceededError)
            or _is_offset_validation_error(exc)
        ):
            raise
        mid = len(codes) // 2
        left = _fetch_share_float_code_slice(
            worker,
            date_param=date_param,
            day_compact=day_compact,
            codes=codes[:mid],
        )
        right = _fetch_share_float_code_slice(
            worker,
            date_param=date_param,
            day_compact=day_compact,
            codes=codes[mid:],
        )
        non_empty = [df for df in (left, right) if not df.is_empty()]
        return (
            pl.concat(non_empty, how="diagonal_relaxed")
            if non_empty
            else pl.DataFrame()
        )


def _fetch_share_float_by_code_batches(
    worker: TushareClient,
    *,
    date_param: str,
    day: date,
    target_codes: Sequence[str],
) -> pl.DataFrame:
    """Fallback single-day ``share_float`` fetch sharded by ``ts_code`` batches."""
    day_compact = day.strftime("%Y%m%d")
    logger.warning(
        "share_float single-day query exceeded offset cap; using code batches",
        event="share_float_offset_cap_fallback",
        date_param=date_param,
        trade_date=day.isoformat(),
        batch_size=_SHARE_FLOAT_CODE_BATCH_SIZE,
        symbol_count=len(target_codes),
    )
    parts: list[pl.DataFrame] = []
    for idx in range(0, len(target_codes), _SHARE_FLOAT_CODE_BATCH_SIZE):
        batch = target_codes[idx : idx + _SHARE_FLOAT_CODE_BATCH_SIZE]
        part = _fetch_share_float_code_slice(
            worker,
            date_param=date_param,
            day_compact=day_compact,
            codes=batch,
        )
        if not part.is_empty():
            parts.append(part)
    return pl.concat(parts, how="diagonal_relaxed") if parts else pl.DataFrame()


def _fetch_share_float_window_bisect(
    worker: TushareClient,
    *,
    win_start: date,
    win_end: date,
    catalog_store: LakeCatalogStore | None = None,
    target_codes: Sequence[str] | None = None,
) -> pl.DataFrame:
    """
    Fetch ``share_float`` range with recursive bisection on >= 5500-row cap.

    Multi-day windows pass explicit single-page ``limit=6000`` to bypass
    Tushare's broken multi-day offset pagination (``local-220``); single-day
    windows keep full pagination so mega unlock days (>6000 rows) never truncate,
    and fall back to ``ts_code`` batches if a single mega day still exceeds
    Tushare's gateway ``offset <= 100_000`` limit.
    """
    extra_query: dict[str, int] = (
        {"limit": _SHARE_FLOAT_SINGLE_PAGE_LIMIT} if win_start < win_end else {}
    )
    try:
        part = worker.query(
            api_name="share_float",
            fields=_SHARE_FLOAT_FIELDS,
            start_date=win_start.strftime("%Y%m%d"),
            end_date=win_end.strftime("%Y%m%d"),
            **extra_query,
        )
    except Exception as exc:
        if (
            win_start == win_end
            and target_codes
            and (
                isinstance(exc, OffsetLimitExceededError)
                or _is_offset_validation_error(exc)
            )
        ):
            part = _fetch_share_float_by_code_batches(
                worker,
                date_param="float_date",
                day=win_start,
                target_codes=target_codes,
            )
        else:
            raise
    if win_start < win_end and part.height >= _SHARE_FLOAT_BISECT_THRESHOLD:
        mid = win_start + timedelta(days=(win_end - win_start).days // 2)
        left = _fetch_share_float_window_bisect(
            worker,
            win_start=win_start,
            win_end=mid,
            catalog_store=catalog_store,
            target_codes=target_codes,
        )
        right = _fetch_share_float_window_bisect(
            worker,
            win_start=mid + timedelta(days=1),
            win_end=win_end,
            catalog_store=catalog_store,
            target_codes=target_codes,
        )
        non_empty = [df for df in (left, right) if not df.is_empty()]
        return (
            pl.concat(non_empty, how="diagonal_relaxed")
            if non_empty
            else pl.DataFrame()
        )
    if win_start == win_end and part.height >= _SHARE_FLOAT_SINGLE_DAY_ALERT_ROWS:
        logger.warning(
            "share_float single-day query reached cap threshold",
            event="share_float_single_day_cap_alert",
            trade_date=win_start.isoformat(),
            row_count=part.height,
            threshold=_SHARE_FLOAT_SINGLE_DAY_ALERT_ROWS,
        )
        if catalog_store is not None:
            catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="corp_share_unlock_events",
                    trade_date=win_start,
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code="SHARE_FLOAT_SINGLE_DAY_CAP_WARNING",
                    reason=(
                        f"share_float single-day response on {win_start.isoformat()} "
                        f"returned {part.height} rows "
                        f"(>= {_SHARE_FLOAT_SINGLE_DAY_ALERT_ROWS})"
                    ),
                    disposition="open",
                )
            )
    return part


def _collect_share_float_raw(
    *,
    client: TushareClient,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
    by_ann_date: bool,
    chunk_days: int,
    target_codes: Sequence[str] | None = None,
) -> pl.DataFrame:
    """Query raw ``share_float`` parts either by announcement day or float window."""
    if by_ann_date:
        days = [
            start_date + timedelta(days=offset)
            for offset in range(max((end_date - start_date).days + 1, 0))
        ]

        def _query_one_ann_day(worker: TushareClient, day: date) -> pl.DataFrame:
            try:
                part = worker.query(
                    api_name="share_float",
                    fields=_SHARE_FLOAT_FIELDS,
                    ann_date=day.strftime("%Y%m%d"),
                )
            except Exception as exc:
                if target_codes and (
                    isinstance(exc, OffsetLimitExceededError)
                    or _is_offset_validation_error(exc)
                ):
                    part = _fetch_share_float_by_code_batches(
                        worker,
                        date_param="ann_date",
                        day=day,
                        target_codes=target_codes,
                    )
                else:
                    raise
            if part.is_empty():
                return part
            # Keep invalid dates until the whole fetch can account for rejections.
            return parse_share_float_dates(part).filter(
                (pl.col("ann_date") == day).fill_null(True)
            )

        parts = _query_each(client, days, _query_one_ann_day)
    else:
        step = max(1, int(chunk_days))
        windows: list[tuple[date, date]] = []
        cur = start_date
        while cur <= end_date:
            w_end = min(end_date, cur + timedelta(days=step - 1))
            windows.append((cur, w_end))
            cur = w_end + timedelta(days=1)

        def _query_one_float_window(
            worker: TushareClient, win: tuple[date, date]
        ) -> pl.DataFrame:
            part = _fetch_share_float_window_bisect(
                worker,
                win_start=win[0],
                win_end=win[1],
                catalog_store=catalog_store,
                target_codes=target_codes,
            )
            if part.is_empty():
                return part
            return parse_share_float_dates(part).filter(
                pl.col("float_date").is_between(win[0], win[1]).fill_null(True)
            )

        parts = _query_each(client, windows, _query_one_float_window)
    non_empty_parts = [part for part in parts if not part.is_empty()]
    return (
        pl.concat(non_empty_parts, how="diagonal_relaxed")
        if non_empty_parts
        else pl.DataFrame()
    )


@dataclass(frozen=True, slots=True)
class ShareFloatFetchOptions:
    """Chunking and announcement-date filter options for share-unlock fetches."""

    by_ann_date: bool = False
    chunk_days: int = 1
    max_ann_date: date | None = None


def _unlock_measure(frame: pl.DataFrame, name: str) -> pl.Expr:
    contract = get_lake_field_contract("corp_share_unlock_events", name)
    field = contract.vendor_field
    return share_float_measure(frame, field, scale=contract.vendor_scale).alias(name)


def fetch_smart_share_float_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
    options: ShareFloatFetchOptions | None = None,
) -> pl.DataFrame:
    """
    Fetch unlock events over ``[start_date, end_date]`` with cap bisection & scaling.

    - Tushare share_float (doc 160) already reports shares, unlike daily_basic.
      Only the percentage needs conversion to a decimal rate.
    - Multi-day range chunks (``chunk_days > 1``) automatically bisect recursively
      when a response hits ``>= 5500`` rows down to single day (recording an L3
      warning if a single day still reaches ``>= 8800`` rows).
    - Same-PK split rows on ``(instrument_id, ann_date, float_date, holder_name,
      share_type)`` are summed unless a positive quantity repeats or a
      positive ratio with no quantity is duplicated.
    """
    opts = options or ShareFloatFetchOptions()
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or end_date < start_date:
        return empty_lake_frame("corp_share_unlock_events")
    target_codes = _collect_share_float_target_codes(reference_store, inst_df)
    raw = _collect_share_float_raw(
        client=client,
        catalog_store=catalog_store,
        start_date=start_date,
        end_date=end_date,
        by_ann_date=opts.by_ann_date,
        chunk_days=opts.chunk_days,
        target_codes=target_codes,
    )
    if raw.is_empty():
        return empty_lake_frame("corp_share_unlock_events")
    dated = raw.drop_nulls(["ann_date", "float_date"])
    if catalog_store is not None and dated.height < raw.height:
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="corp_share_unlock_events",
                trade_date=end_date,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="SHARE_FLOAT_INVALID_DATES",
                reason=(
                    f"Rejected {raw.height - dated.height} share_float row(s) with "
                    f"invalid dates: ann_date={raw['ann_date'].null_count()}, "
                    f"float_date={raw['float_date'].null_count()}"
                ),
                disposition="open",
            )
        )
    merged = resolve_equity_instrument_ids(
        dated.drop_nulls("ts_code").rename({"float_date": "unlock_date"}),
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key="corp_share_unlock_events",
    )
    if opts.max_ann_date is not None and not merged.is_empty():
        merged = merged.filter(pl.col("ann_date") <= opts.max_ann_date)
    if merged.is_empty():
        return empty_lake_frame("corp_share_unlock_events")
    shaped = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ann_date").cast(pl.Date),
        pl.col("unlock_date").cast(pl.Date),
        _unlock_measure(merged, "unlock_shares"),
        _unlock_measure(merged, "unlock_share_ratio"),
        _opt_str(merged, "holder_name", "").alias("holder_name"),
        _opt_str(merged, "share_type", "").alias("share_type"),
    )
    pk_cols = [
        "instrument_id",
        "ann_date",
        "unlock_date",
        "holder_name",
        "share_type",
    ]
    # Test across holders in the same disclosure before an incomplete split
    # loses its known contribution. Do not combine different revisions here.
    ratio = pl.col("unlock_share_ratio")
    excess = (
        known_unlock_ratio_exceeds_one().over(
            "instrument_id", "ann_date", "unlock_date"
        )
        if shaped["unlock_share_ratio"].null_count()
        else pl.lit(False)
    )
    # Within one holder/type/disclosure, a changed or missing ratio
    # does not prove a second grant of the same shares. Keep the event, but
    # withhold both totals. Without a positive quantity, match the ratio too.
    shares = pl.col("unlock_shares")
    lot = pl.struct(*pk_cols, shares, pl.when(shares > 0).then(None).otherwise(ratio))
    repeated = lot.is_duplicated() & ((shares > 0) | (ratio > 0))
    ambiguous = pl.col("_repeated").any()
    aggregated = (
        shaped.with_columns(excess.alias("_excess"), repeated.alias("_repeated"))
        .group_by(pk_cols, maintain_order=True)
        .agg(
            pl.when(
                ambiguous
                | (
                    ratio.is_null().any()
                    & (ratio > 0).any()
                    & pl.col("_excess").first()
                )
            )
            .then(None)
            .otherwise(unlock_total("unlock_shares"))
            .alias("unlock_shares"),
            pl.when(ambiguous)
            .then(None)
            .otherwise(unlock_total("unlock_share_ratio"))
            .alias("unlock_share_ratio"),
        )
        .select(
            "instrument_id",
            "ann_date",
            "unlock_date",
            "unlock_shares",
            "unlock_share_ratio",
            "holder_name",
            "share_type",
        )
    )
    return enrich_event_lifecycle_columns(
        "corp_share_unlock_events", aggregated, reference_store=reference_store
    ).select(*get_lake_schema("corp_share_unlock_events"))


def fetch_smart_repurchase_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """
    Fetch structured share repurchase events (``repurchase``).

    Per ``local-214`` D3:
    - Requests ``high_limit`` and ``low_limit`` alongside ``end_date``/``exp_date``.
    - Quarantines rows with upstream-corrupted future ``ann_date > end_date``,
      recording an L2/L3 ``REPURCHASE_FUTURE_ANN_DATE`` DQ anomaly.
    - Deduplicates on
      ``(instrument_id, ann_date, stage, cutoff_date, expiration_date)``.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("corp_repurchase_events")
    raw = _query_range_with_bisection(
        client,
        "repurchase",
        "ts_code,ann_date,end_date,exp_date,proc,vol,amount,high_limit,low_limit",
        start_date=start_date,
        end_date=end_date,
        max_window_days=_REPURCHASE_MAX_WINDOW_DAYS,
    )
    if raw.is_empty():
        return empty_lake_frame("corp_repurchase_events")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("ann_date").alias("ann_date"),
            _date_expr("end_date").alias("cutoff_date"),
            _date_expr("exp_date").alias("expiration_date"),
        ).drop_nulls(subset=["ts_code", "ann_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="corp_repurchase_events",
    )
    if merged.is_empty():
        return empty_lake_frame("corp_repurchase_events")
    future_rows = merged.filter(pl.col("ann_date") > end_date)
    if not future_rows.is_empty():
        logger.warning(
            "Quarantining corp_repurchase_events rows with future ann_date",
            event="repurchase_future_ann_date_quarantined",
            row_count=future_rows.height,
            end_date=end_date.isoformat(),
        )
        if catalog_store is not None:
            catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="corp_repurchase_events",
                    trade_date=end_date,
                    severity="L2_QUARANTINE_ROW",
                    rule_code="REPURCHASE_FUTURE_ANN_DATE",
                    reason=(
                        f"Quarantined {future_rows.height} repurchase row(s) with "
                        f"ann_date > fetch_date ({end_date.isoformat()})"
                    ),
                    disposition="open",
                )
            )
        merged = merged.filter(pl.col("ann_date") <= end_date)
    if merged.is_empty():
        return empty_lake_frame("corp_repurchase_events")
    deduped = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ann_date").cast(pl.Date),
        pl.col("cutoff_date").cast(pl.Date),
        pl.col("expiration_date").cast(pl.Date),
        _opt_str(merged, "proc", "").alias("stage"),
        _opt_float(merged, "vol").alias("repurchased_shares"),
        _opt_float(merged, "amount").alias("amount"),
        _opt_float(merged, "high_limit").alias("max_price_limit"),
        _opt_float(merged, "low_limit").alias("min_price_limit"),
    ).unique(maintain_order=True)
    key = ["instrument_id", "ann_date", "stage", "cutoff_date", "expiration_date"]
    if deduped.select(key).is_duplicated().any():
        raise DataValidationError(
            "repurchase disclosure conflict: same key with inconsistent values",
            source="tushare",
            dataset="corp_repurchase_events",
        )
    return enrich_event_lifecycle_columns(
        "corp_repurchase_events", deduped, reference_store=reference_store
    )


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
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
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
        return empty_lake_frame("corp_dividend_events")
    working = raw
    if reference_store is not None:
        working, _ = _normalize_ts_codes_with_aliases(
            working,
            reference_store=reference_store,
            catalog_store=catalog_store,
            inst_df=inst_df,
            dataset_key="corp_dividend_events",
        )
    opt_date_cols = (
        ("imp_ann_date", "imp_ann_date"),
        ("period_end_date", "end_date"),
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
        return empty_lake_frame("corp_dividend_events")
    shaped = attach_dividend_terms_hash(
        merged.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("ann_date").cast(pl.Date),
            pl.col("imp_ann_date").cast(pl.Date),
            pl.col("ex_date").cast(pl.Date),
            pl.col("period_end_date").cast(pl.Date),
            pl.col("base_date").cast(pl.Date),
            pl.col("record_date").cast(pl.Date),
            pl.col("pay_date").cast(pl.Date),
            _opt_float(merged, "cash_div_tax").alias("cash_div_per_share_pretax"),
            _opt_float(merged, "stk_div").alias("stock_div_per_share"),
            _opt_float(merged, "stk_bo_rate").alias("bonus_share_ratio"),
            _opt_float(merged, "stk_co_rate").alias("transfer_share_ratio"),
            _opt_float(merged, "base_share", 10_000.0).alias("base_shares"),
            pl.col("share_listing_date").cast(pl.Date),
            _opt_str(merged, "div_proc", "").alias("stage"),
            _opt_str(merged, "update_flag").alias("update_flag"),
        )
    )
    deduped = shaped.unique(
        subset=[
            "instrument_id",
            "ann_date",
            "imp_ann_date",
            "ex_date",
            "period_end_date",
            "base_date",
            "stage",
            "terms_hash",
        ],
        keep="last",
        maintain_order=True,
    )
    return enrich_event_lifecycle_columns(
        "corp_dividend_events", deduped, reference_store=reference_store
    )


def ref_dividend_window_start(
    catalog_store: LakeCatalogStore, target_date: date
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
    for run in catalog_store.list_ingestion_runs(
        dataset_key="corp_dividend_events", limit=50
    ):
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
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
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
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("corp_dividend_events")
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
        options=_DailyCollectOptions(
            date_param="imp_ann_date",
            check_single_date=False,
        ),
    )
    return _shape_ref_dividend(
        raw, inst_df, reference_store=reference_store, catalog_store=catalog_store
    )


def fetch_ref_dividend_history(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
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
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("corp_dividend_events")
    days = reference_store.list_trading_days(start_date, end_date)
    if not days:
        raise LookupError(
            f"Trading calendar has no open day in [{start_date}, {end_date}]"
        )
    raw = _collect_daily_parts(
        client,
        "dividend",
        _REF_DIVIDEND_FIELDS,
        days,
        options=_DailyCollectOptions(
            date_param="ex_date",
            check_single_date=False,
        ),
    )
    return _shape_ref_dividend(
        raw, inst_df, reference_store=reference_store, catalog_store=catalog_store
    )
