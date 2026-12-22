"""
Unexplained adjustment-factor jump detection and L2 per-instrument auto-quarantine.

Closes ``local-154`` (BSE anchor resets to 1.0, alternating bases like
``920627.BJ``, and missing ex-dividend seams) without ever blocking market-wide
ingestion:

1. Scans adjacent trading-day ratios ``r_t = adj_t / adj_{t-1}`` per instrument.
2. Flags unexplained jumps where no ex-dividend event exists on ``trade_date``
   and ``|r_t - 1| > 0.005``, OR where consecutive alternating reverse jumps
   occur (e.g. ``r_t > 1.005`` immediately followed by ``r_{t+1} < 0.995`` or
   vice versa), OR where ``adj_factor`` is non-positive / non-finite.
3. For flagged instruments, attempts one full-history single-instrument refetch
   when ``refetch_instrument`` is supplied and re-validates.
4. Persistently anomalous rows are stamped ``adj_status = 'SUSPECT_JUMP'`` and
   logged into Tier 2 ``dq_anomalies`` with ``L2_QUARANTINE_ROW`` /
   ``rule_code = 'ADJ_SUSPECT_JUMP'`` / ``disposition = 'quarantined'``.
   Healthy instruments keep ``adj_status = 'OK'`` and proceed unimpeded.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Final

import polars as pl
from ditto_platform.foundation import failure_detail, logger

from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.quality.protocols import ReferenceCodeLookupProtocol

__all__ = [
    "ADJ_JUMP_TOLERANCE",
    "ADJ_STATUS_MISSING",
    "ADJ_STATUS_OK",
    "ADJ_STATUS_SUSPECT_JUMP",
    "AdjJumpAnomaly",
    "AdjQuarantineResult",
    "detect_unexplained_adj_jumps",
    "infer_exchange_ex_dividend_dates",
    "quarantine_adj_factor_jumps",
]

ADJ_JUMP_TOLERANCE: Final[float] = 0.005
ADJ_STATUS_OK: Final[str] = "OK"
ADJ_STATUS_SUSPECT_JUMP: Final[str] = "SUSPECT_JUMP"
ADJ_STATUS_MISSING: Final[str] = "MISSING"
_EX_PRICE_MATCH_TOLERANCE: Final[float] = 0.015


@dataclass(frozen=True, slots=True)
class AdjJumpAnomaly:
    """Single unexplained adjustment-factor jump or alternating-base anomaly."""

    instrument_id: int
    ts_code: str
    trade_date: date
    prev_adj: float | None
    curr_adj: float | None
    ratio: float | None
    reason: str


@dataclass(frozen=True, slots=True)
class AdjQuarantineResult:
    """Outcome of scanning, optional refetch, and L2 row quarantine."""

    frame: pl.DataFrame
    anomalies: tuple[AdjJumpAnomaly, ...]
    refetched_ts_codes: tuple[str, ...]
    healed_ts_codes: tuple[str, ...]
    quarantined_ts_codes: tuple[str, ...]


def _extract_ex_dividend_pairs(
    dividend_ex_dates: pl.DataFrame | Iterable[tuple[int, date]] | None,
) -> set[tuple[int, date]]:
    if dividend_ex_dates is None:
        return set()
    if isinstance(dividend_ex_dates, pl.DataFrame):
        if dividend_ex_dates.is_empty():
            return set()
        ex_col = (
            "ex_date"
            if "ex_date" in dividend_ex_dates.columns
            else "ex_dividend_date"
            if "ex_dividend_date" in dividend_ex_dates.columns
            else "trade_date"
        )
        if (
            "instrument_id" not in dividend_ex_dates.columns
            or ex_col not in dividend_ex_dates.columns
        ):
            return set()
        pairs: set[tuple[int, date]] = set()
        for row in (
            dividend_ex_dates.select("instrument_id", ex_col).drop_nulls().iter_rows()
        ):
            iid, ex_d = row
            if isinstance(ex_d, date):
                pairs.add((int(iid), ex_d))
        return pairs
    return {(int(iid), ex_d) for iid, ex_d in dividend_ex_dates}


_ADJ_STATUS_COL: Final[str] = "adj_status"


def infer_exchange_ex_dividend_dates(
    frame: pl.DataFrame,
    *,
    adj_col: str = "adj_factor",
    tolerance: float = ADJ_JUMP_TOLERANCE,
) -> set[tuple[int, date]]:
    """
    Infer exchange-verified ex-dividend dates from ``prev_close / pre_close``.

    On a genuine corporate-action ex-date, the exchange adjusts ``pre_close`` so
    ``prev_close / pre_close ≈ curr_adj / prev_adj``. On a corrupt non-dividend
    ``adj_factor`` jump or anchor reset to ``1.0``, ``pre_close == prev_close``
    (ratio ~ 1.0) so it is NOT suppressed and remains quarantined.
    """
    required = {"instrument_id", "trade_date", "close", "pre_close", adj_col}
    if frame.is_empty() or not required.issubset(frame.columns):
        return set()
    matched = (
        frame.select("instrument_id", "trade_date", "close", "pre_close", adj_col)
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            pl.col("close").shift(1).over("instrument_id").alias("_prev_close"),
            pl.col(adj_col).shift(1).over("instrument_id").alias("_prev_adj"),
        )
        .filter(
            pl.col("_prev_close").is_not_null()
            & (pl.col("_prev_close") > 0.0)
            & pl.col("pre_close").is_not_null()
            & (pl.col("pre_close") > 0.0)
            & pl.col("_prev_adj").is_not_null()
            & (pl.col("_prev_adj") > 0.0)
            & pl.col(adj_col).is_not_null()
            & (pl.col(adj_col) > 0.0)
        )
        .with_columns(
            (pl.col(adj_col) / pl.col("_prev_adj")).alias("_adj_ratio"),
            (pl.col("_prev_close") / pl.col("pre_close")).alias("_price_ratio"),
        )
        .filter(
            ((pl.col("_adj_ratio") - 1.0).abs() > tolerance)
            & ((pl.col("_price_ratio") - 1.0).abs() > tolerance)
            & (
                (pl.col("_adj_ratio") - pl.col("_price_ratio")).abs()
                / pl.col("_adj_ratio")
                <= _EX_PRICE_MATCH_TOLERANCE
            )
        )
        .select("instrument_id", "trade_date")
    )
    return {(int(iid), td) for iid, td in matched.iter_rows()}


def _build_scan_frame(
    frame: pl.DataFrame,
    prior_frame: pl.DataFrame | None,
    *,
    adj_col: str,
) -> tuple[pl.DataFrame, set[tuple[int, date]]]:
    """Combine optional prior history with incoming batch for cross-day ratio scan."""
    incoming_keys = {
        (int(row[0]), row[1])
        for row in frame.select("instrument_id", "trade_date").iter_rows()
        if row[0] is not None and isinstance(row[1], date)
    }
    if (
        prior_frame is None
        or prior_frame.is_empty()
        or not incoming_keys
        or "instrument_id" not in prior_frame.columns
        or "trade_date" not in prior_frame.columns
        or adj_col not in prior_frame.columns
    ):
        return frame, incoming_keys

    incoming_ids = sorted({k[0] for k in incoming_keys})
    scan_cols = [
        col
        for col in (
            "instrument_id",
            "trade_date",
            adj_col,
            "ticker",
            "ts_code",
            "close",
            "pre_close",
            "is_suspended",
        )
        if col in frame.columns
    ]
    incoming_key_df = frame.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
    ).unique()
    prior_subset = (
        prior_frame.with_columns(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
        )
        .filter(pl.col("instrument_id").is_in(incoming_ids))
        .join(incoming_key_df, on=["instrument_id", "trade_date"], how="anti")
    )
    if prior_subset.is_empty():
        return frame, incoming_keys

    prior_projected = prior_subset.select(
        [
            pl.col(col).cast(frame.schema[col], strict=False).alias(col)
            if col in prior_subset.columns
            else pl.lit(None, dtype=frame.schema[col]).alias(col)
            for col in scan_cols
        ]
    )
    combined = pl.concat([prior_projected, frame.select(scan_cols)])
    return combined, incoming_keys


def _group_adj_series_by_instrument(
    frame: pl.DataFrame,
    *,
    adj_col: str,
    id_to_code: Mapping[int, str] | None = None,
) -> dict[int, list[tuple[date, str, float | None, bool]]]:
    ordered = frame.sort(["instrument_id", "trade_date"])
    code_col = (
        "ticker"
        if "ticker" in ordered.columns
        else ("ts_code" if "ts_code" in ordered.columns else None)
    )
    has_code = code_col is not None
    has_suspended = "is_suspended" in ordered.columns
    has_close = "close" in ordered.columns
    cols = ["instrument_id", "trade_date", adj_col]
    if code_col is not None:
        cols.append(code_col)
    if has_suspended:
        cols.append("is_suspended")
    if has_close:
        cols.append("close")

    by_inst: dict[int, list[tuple[date, str, float | None, bool]]] = defaultdict(list)
    for row in ordered.select(cols).iter_rows():
        td = row[1]
        if not isinstance(td, date):
            continue
        iid = int(row[0])
        raw_adj = row[2]
        adj_val = (
            float(raw_adj)
            if raw_adj is not None and math.isfinite(float(raw_adj))
            else None
        )
        idx = 3
        if has_code and row[idx] is not None:
            code = str(row[idx])
        elif id_to_code is not None and iid in id_to_code:
            code = id_to_code[iid]
        else:
            code = str(iid)
        if has_code:
            idx += 1
        is_suspended = (
            bool(row[idx]) if has_suspended and row[idx] is not None else False
        )
        if has_suspended:
            idx += 1
        close_val = (
            float(row[idx])
            if has_close and row[idx] is not None and math.isfinite(float(row[idx]))
            else None
        )
        is_priced_active = not is_suspended and (
            not has_close or (close_val is not None and close_val > 0.0)
        )
        by_inst[iid].append((td, code, adj_val, is_priced_active))
    return by_inst


def _scan_instrument_ratios(
    iid: int,
    series: list[tuple[date, str, float | None, bool]],
    *,
    ex_pairs: set[tuple[int, date]],
    adj_col: str,
    tolerance: float,
) -> tuple[
    dict[date, AdjJumpAnomaly],
    list[tuple[date, str, float | None, float | None, float | None]],
]:
    flagged_by_date: dict[date, AdjJumpAnomaly] = {}
    ratios: list[tuple[date, str, float | None, float | None, float | None]] = []
    prev_adj: float | None = None

    for td, code, adj_val, is_priced_active in series:
        if adj_val is None:
            ratios.append((td, code, prev_adj, adj_val, None))
            if is_priced_active:
                flagged_by_date[td] = AdjJumpAnomaly(
                    instrument_id=iid,
                    ts_code=code,
                    trade_date=td,
                    prev_adj=prev_adj,
                    curr_adj=adj_val,
                    ratio=None,
                    reason=f"Missing {adj_col} on priced non-suspended bar",
                )
            continue

        if adj_val <= 0.0:
            ratios.append((td, code, prev_adj, adj_val, None))
            flagged_by_date[td] = AdjJumpAnomaly(
                instrument_id=iid,
                ts_code=code,
                trade_date=td,
                prev_adj=prev_adj,
                curr_adj=adj_val,
                ratio=None,
                reason=f"Invalid non-positive {adj_col}={adj_val}",
            )
            continue

        ratio = (
            (adj_val / prev_adj) if (prev_adj is not None and prev_adj > 0.0) else None
        )
        ratios.append((td, code, prev_adj, adj_val, ratio))

        if (
            ratio is not None
            and abs(ratio - 1.0) > tolerance
            and (iid, td) not in ex_pairs
        ):
            is_reset = math.isclose(adj_val, 1.0, abs_tol=1e-9) and not math.isclose(
                prev_adj or 1.0, 1.0, abs_tol=tolerance
            )
            prefix = (
                f"Unexplained {adj_col} anchor reset to 1.0"
                if is_reset
                else f"Unexplained non-dividend {adj_col} jump"
            )
            flagged_by_date[td] = AdjJumpAnomaly(
                instrument_id=iid,
                ts_code=code,
                trade_date=td,
                prev_adj=prev_adj,
                curr_adj=adj_val,
                ratio=ratio,
                reason=(
                    f"{prefix} ({prev_adj:.6f} -> {adj_val:.6f}, ratio={ratio:.6f})"
                ),
            )
        prev_adj = adj_val

    return flagged_by_date, ratios


def _flag_alternating_jumps(
    iid: int,
    ratios: list[tuple[date, str, float | None, float | None, float | None]],
    flagged_by_date: dict[date, AdjJumpAnomaly],
    *,
    adj_col: str,
    tolerance: float,
) -> None:
    for idx in range(1, len(ratios)):
        td_prev, code_prev, p_prev, c_prev, r_prev = ratios[idx - 1]
        td_curr, code_curr, p_curr, c_curr, r_curr = ratios[idx]
        if r_prev is None or r_curr is None:
            continue
        alternating = (r_prev > 1.0 + tolerance and r_curr < 1.0 - tolerance) or (
            r_prev < 1.0 - tolerance and r_curr > 1.0 + tolerance
        )
        if not alternating:
            continue
        if td_prev not in flagged_by_date:
            flagged_by_date[td_prev] = AdjJumpAnomaly(
                instrument_id=iid,
                ts_code=code_prev,
                trade_date=td_prev,
                prev_adj=p_prev,
                curr_adj=c_prev,
                ratio=r_prev,
                reason=(
                    f"Alternating reverse {adj_col} jump "
                    f"(ratio={r_prev:.6f} followed by {r_curr:.6f})"
                ),
            )
        if td_curr not in flagged_by_date:
            flagged_by_date[td_curr] = AdjJumpAnomaly(
                instrument_id=iid,
                ts_code=code_curr,
                trade_date=td_curr,
                prev_adj=p_curr,
                curr_adj=c_curr,
                ratio=r_curr,
                reason=(
                    f"Alternating reverse {adj_col} jump "
                    f"(ratio={r_curr:.6f} following {r_prev:.6f})"
                ),
            )


def detect_unexplained_adj_jumps(
    frame: pl.DataFrame,
    *,
    prior_frame: pl.DataFrame | None = None,
    dividend_ex_dates: pl.DataFrame | Iterable[tuple[int, date]] | None = None,
    adj_col: str = "adj_factor",
    tolerance: float = ADJ_JUMP_TOLERANCE,
    reference_store: ReferenceCodeLookupProtocol | None = None,
) -> list[AdjJumpAnomaly]:
    """Scan per-instrument adjacent trading-day ``adj_factor`` ratios for jumps."""
    if frame.is_empty() or adj_col not in frame.columns:
        return []

    scan_frame, incoming_keys = _build_scan_frame(frame, prior_frame, adj_col=adj_col)
    ex_pairs = (
        infer_exchange_ex_dividend_dates(
            scan_frame, adj_col=adj_col, tolerance=tolerance
        )
        if dividend_ex_dates is None
        else _extract_ex_dividend_pairs(dividend_ex_dates)
    )
    id_to_code: dict[int, str] | None = None
    if (
        reference_store is not None
        and "ticker" not in scan_frame.columns
        and "ts_code" not in scan_frame.columns
        and "instrument_id" in scan_frame.columns
    ):
        ids = [
            int(i)
            for i in scan_frame.get_column("instrument_id")
            .drop_nulls()
            .unique()
            .to_list()
        ]
        id_to_code = reference_store.get_ts_codes_by_ids(ids)
    by_inst = _group_adj_series_by_instrument(
        scan_frame, adj_col=adj_col, id_to_code=id_to_code
    )

    anomalies: list[AdjJumpAnomaly] = []
    for iid in sorted(by_inst):
        flagged_by_date, ratios = _scan_instrument_ratios(
            iid,
            by_inst[iid],
            ex_pairs=ex_pairs,
            adj_col=adj_col,
            tolerance=tolerance,
        )
        _flag_alternating_jumps(
            iid, ratios, flagged_by_date, adj_col=adj_col, tolerance=tolerance
        )
        anomalies.extend(
            flagged_by_date[d]
            for d in sorted(flagged_by_date)
            if (iid, d) in incoming_keys
        )
    return anomalies


def _merge_refetched_adj(
    frame: pl.DataFrame,
    iid: int,
    refetched: pl.DataFrame,
    *,
    adj_col: str,
) -> pl.DataFrame:
    """Replace ``adj_col`` values for ``iid`` with full-history refetched values."""
    if refetched.is_empty():
        return frame
    src_col = adj_col if adj_col in refetched.columns else "adj_factor"
    if src_col not in refetched.columns or "trade_date" not in refetched.columns:
        return frame
    ref_clean = refetched.select(
        pl.lit(iid, dtype=pl.Int64).alias("instrument_id"),
        pl.col("trade_date").cast(pl.Date),
        pl.col(src_col).cast(pl.Float64).alias("_refetched_adj"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")
    return (
        frame.join(ref_clean, on=["instrument_id", "trade_date"], how="left")
        .with_columns(
            pl.when(pl.col("_refetched_adj").is_not_null())
            .then(pl.col("_refetched_adj"))
            .otherwise(pl.col(adj_col))
            .alias(adj_col)
        )
        .drop("_refetched_adj")
    )


@dataclass(frozen=True, slots=True)
class _RefetchHealContext:
    prior_frame: pl.DataFrame | None
    refetch_instrument: Callable[[str], pl.DataFrame]
    dividend_ex_dates: pl.DataFrame | Iterable[tuple[int, date]] | None
    adj_col: str
    tolerance: float
    reference_store: ReferenceCodeLookupProtocol | None = None


def _run_batch_refetch(
    refetch_instrument: Callable[[str], pl.DataFrame],
    refetched_codes: list[str],
) -> dict[str, pl.DataFrame]:
    batch_fn = getattr(refetch_instrument, "refetch_batch", None)
    if not (callable(batch_fn) and len(refetched_codes) > 1):
        return {}
    try:
        batch_res = batch_fn(refetched_codes)
    except Exception as exc:
        logger.warning(
            "batch adj_factor refetch failed; falling back to per-symbol",
            event="adj_factor_batch_refetch_failed",
            symbol_count=len(refetched_codes),
            failure_detail=failure_detail(exc),
        )
        return {}
    if not isinstance(batch_res, Mapping):
        return {}
    return {
        str(code_k): df_v
        for code_k, df_v in batch_res.items()
        if isinstance(df_v, pl.DataFrame)
    }


def _fetch_single_refetch(
    refetch_instrument: Callable[[str], pl.DataFrame],
    ts_code: str,
    refetched_by_code: Mapping[str, pl.DataFrame],
) -> pl.DataFrame | None:
    if ts_code in refetched_by_code:
        return refetched_by_code[ts_code]
    try:
        return refetch_instrument(ts_code)
    except Exception as exc:
        logger.warning(
            "adj_factor refetch failed; keeping quarantine status",
            event="adj_factor_single_refetch_failed",
            ts_code=ts_code,
            failure_detail=failure_detail(exc),
        )
        return None


def _attempt_refetch_healing(
    frame: pl.DataFrame,
    initial: list[AdjJumpAnomaly],
    *,
    ctx: _RefetchHealContext,
) -> tuple[pl.DataFrame, list[AdjJumpAnomaly], list[str], list[str]]:
    working = frame
    prior_working = ctx.prior_frame
    suspect_by_inst: dict[int, str] = {}
    for item in initial:
        suspect_by_inst.setdefault(item.instrument_id, item.ts_code)

    sorted_suspects = sorted(suspect_by_inst.items())
    refetched_codes = [ts_code for _, ts_code in sorted_suspects]
    refetched_by_code = _run_batch_refetch(ctx.refetch_instrument, refetched_codes)

    for iid, ts_code in sorted_suspects:
        refetched = _fetch_single_refetch(
            ctx.refetch_instrument, ts_code, refetched_by_code
        )
        if refetched is None or refetched.is_empty():
            continue
        working = _merge_refetched_adj(working, iid, refetched, adj_col=ctx.adj_col)
        if (
            prior_working is not None
            and not prior_working.is_empty()
            and ctx.adj_col in prior_working.columns
        ):
            prior_working = _merge_refetched_adj(
                prior_working, iid, refetched, adj_col=ctx.adj_col
            )

    final_anomalies = detect_unexplained_adj_jumps(
        working,
        prior_frame=prior_working,
        dividend_ex_dates=ctx.dividend_ex_dates,
        adj_col=ctx.adj_col,
        tolerance=ctx.tolerance,
        reference_store=ctx.reference_store,
    )
    still_bad_ids = {item.instrument_id for item in final_anomalies}
    healed_codes = [
        ts_code for iid, ts_code in sorted_suspects if iid not in still_bad_ids
    ]
    return working, final_anomalies, refetched_codes, healed_codes


def quarantine_adj_factor_jumps(
    frame: pl.DataFrame,
    *,
    dataset_key: str = "eq_bar_daily",
    prior_frame: pl.DataFrame | None = None,
    dividend_ex_dates: pl.DataFrame | Iterable[tuple[int, date]] | None = None,
    refetch_instrument: Callable[[str], pl.DataFrame] | None = None,
    catalog_store: LakeCatalogStore | None = None,
    reference_store: ReferenceCodeLookupProtocol | None = None,
) -> AdjQuarantineResult:
    """
    Detect unexplained ``adj_factor`` jumps and quarantine persistent anomalies.

    Attempts one per-instrument full-history refetch when ``refetch_instrument``
    is supplied, then stamps persistent anomalies ``adj_status = 'SUSPECT_JUMP'``.
    When ``prior_frame`` is provided, incoming day ``D`` is compared against
    prior sessions while returning only the incoming ``frame`` rows.
    """
    adj_col = "adj_factor"
    tolerance = ADJ_JUMP_TOLERANCE
    status_col = _ADJ_STATUS_COL
    if frame.is_empty():
        out = (
            frame
            if status_col in frame.columns
            else frame.with_columns(
                pl.lit(ADJ_STATUS_OK, dtype=pl.String).alias(status_col)
            )
        )
        return AdjQuarantineResult(
            frame=out,
            anomalies=(),
            refetched_ts_codes=(),
            healed_ts_codes=(),
            quarantined_ts_codes=(),
        )

    working = frame
    initial = detect_unexplained_adj_jumps(
        working,
        prior_frame=prior_frame,
        dividend_ex_dates=dividend_ex_dates,
        adj_col=adj_col,
        tolerance=tolerance,
        reference_store=reference_store,
    )

    if initial and refetch_instrument is not None:
        working, final_anomalies, refetched_codes, healed_codes = (
            _attempt_refetch_healing(
                working,
                initial,
                ctx=_RefetchHealContext(
                    prior_frame=prior_frame,
                    refetch_instrument=refetch_instrument,
                    dividend_ex_dates=dividend_ex_dates,
                    adj_col=adj_col,
                    tolerance=tolerance,
                    reference_store=reference_store,
                ),
            )
        )
    else:
        final_anomalies = initial
        refetched_codes = []
        healed_codes = []

    quarantined_keys = {(a.instrument_id, a.trade_date) for a in final_anomalies}
    quarantined_codes = sorted({a.ts_code for a in final_anomalies})

    base_status = (
        pl.col(status_col).fill_null(ADJ_STATUS_OK)
        if status_col in working.columns
        else pl.lit(ADJ_STATUS_OK)
    )
    resolved_non_suspect = (
        pl.when(pl.col(adj_col).is_null())
        .then(pl.lit(ADJ_STATUS_MISSING))
        .when(base_status == ADJ_STATUS_SUSPECT_JUMP)
        .then(pl.lit(ADJ_STATUS_OK))
        .otherwise(base_status)
    )

    if quarantined_keys:
        flag_df = pl.DataFrame(
            {
                "instrument_id": [k[0] for k in sorted(quarantined_keys)],
                "trade_date": [k[1] for k in sorted(quarantined_keys)],
                "_is_suspect": [True] * len(quarantined_keys),
            },
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "_is_suspect": pl.Boolean,
            },
        )
        working = (
            working.join(flag_df, on=["instrument_id", "trade_date"], how="left")
            .with_columns(
                pl.when(pl.col("_is_suspect").fill_null(False))
                .then(pl.lit(ADJ_STATUS_SUSPECT_JUMP))
                .otherwise(resolved_non_suspect)
                .alias(status_col)
            )
            .drop("_is_suspect")
        )
    else:
        working = working.with_columns(resolved_non_suspect.alias(status_col))

    if catalog_store is not None:
        for anomaly in final_anomalies:
            catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key=dataset_key,
                    trade_date=anomaly.trade_date,
                    instrument_id=anomaly.instrument_id,
                    severity="L2_QUARANTINE_ROW",
                    rule_code="ADJ_SUSPECT_JUMP",
                    reason=anomaly.reason,
                    disposition="quarantined",
                )
            )

    return AdjQuarantineResult(
        frame=working,
        anomalies=tuple(final_anomalies),
        refetched_ts_codes=tuple(refetched_codes),
        healed_ts_codes=tuple(healed_codes),
        quarantined_ts_codes=tuple(quarantined_codes),
    )
