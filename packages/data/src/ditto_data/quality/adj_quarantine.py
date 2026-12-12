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
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from typing import Final

import polars as pl
from ditto_platform.foundation import logger

from ditto_data.state.control_store import DQAnomalyInput, StateControlStore

__all__ = [
    "ADJ_JUMP_TOLERANCE",
    "ADJ_STATUS_MISSING",
    "ADJ_STATUS_OK",
    "ADJ_STATUS_SUSPECT_JUMP",
    "AdjJumpAnomaly",
    "AdjQuarantineResult",
    "detect_unexplained_adj_jumps",
    "quarantine_adj_factor_jumps",
]

ADJ_JUMP_TOLERANCE: Final[float] = 0.005
ADJ_STATUS_OK: Final[str] = "OK"
ADJ_STATUS_SUSPECT_JUMP: Final[str] = "SUSPECT_JUMP"
ADJ_STATUS_MISSING: Final[str] = "MISSING"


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


def _group_adj_series_by_instrument(
    frame: pl.DataFrame, *, adj_col: str
) -> dict[int, list[tuple[date, str, float | None]]]:
    ordered = frame.sort(["instrument_id", "trade_date"])
    has_ts_code = "ts_code" in ordered.columns
    cols = ["instrument_id", "trade_date", adj_col]
    if has_ts_code:
        cols.append("ts_code")

    by_inst: dict[int, list[tuple[date, str, float | None]]] = defaultdict(list)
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
        code = str(row[3]) if has_ts_code and row[3] is not None else str(iid)
        by_inst[iid].append((td, code, adj_val))
    return by_inst


def _scan_instrument_ratios(
    iid: int,
    series: list[tuple[date, str, float | None]],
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

    for td, code, adj_val in series:
        if adj_val is None or adj_val <= 0.0:
            ratios.append((td, code, prev_adj, adj_val, None))
            flagged_by_date[td] = AdjJumpAnomaly(
                instrument_id=iid,
                ts_code=code,
                trade_date=td,
                prev_adj=prev_adj,
                curr_adj=adj_val,
                ratio=None,
                reason=f"Invalid non-positive/missing {adj_col}={adj_val}",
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
    dividend_ex_dates: pl.DataFrame | Iterable[tuple[int, date]] | None = None,
    adj_col: str = "adj_factor",
    tolerance: float = ADJ_JUMP_TOLERANCE,
) -> list[AdjJumpAnomaly]:
    """Scan per-instrument adjacent trading-day ``adj_factor`` ratios for jumps."""
    if frame.is_empty() or adj_col not in frame.columns:
        return []

    ex_pairs = _extract_ex_dividend_pairs(dividend_ex_dates)
    by_inst = _group_adj_series_by_instrument(frame, adj_col=adj_col)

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
        anomalies.extend(flagged_by_date[d] for d in sorted(flagged_by_date))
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


def _attempt_refetch_healing(
    frame: pl.DataFrame,
    initial: list[AdjJumpAnomaly],
    *,
    refetch_instrument: Callable[[str], pl.DataFrame],
    dividend_ex_dates: pl.DataFrame | Iterable[tuple[int, date]] | None,
    adj_col: str,
    tolerance: float,
) -> tuple[pl.DataFrame, list[AdjJumpAnomaly], list[str], list[str]]:
    working = frame
    suspect_by_inst: dict[int, str] = {}
    for item in initial:
        suspect_by_inst.setdefault(item.instrument_id, item.ts_code)

    refetched_codes: list[str] = []
    for iid, ts_code in sorted(suspect_by_inst.items()):
        refetched_codes.append(ts_code)
        try:
            refetched = refetch_instrument(ts_code)
        except Exception as exc:
            logger.warning(
                "adj_factor refetch failed; keeping quarantine status",
                ts_code=ts_code,
                error=str(exc),
            )
            continue
        if not refetched.is_empty():
            working = _merge_refetched_adj(working, iid, refetched, adj_col=adj_col)

    final_anomalies = detect_unexplained_adj_jumps(
        working,
        dividend_ex_dates=dividend_ex_dates,
        adj_col=adj_col,
        tolerance=tolerance,
    )
    still_bad_ids = {item.instrument_id for item in final_anomalies}
    healed_codes = [
        ts_code
        for iid, ts_code in sorted(suspect_by_inst.items())
        if iid not in still_bad_ids
    ]
    return working, final_anomalies, refetched_codes, healed_codes


def quarantine_adj_factor_jumps(
    frame: pl.DataFrame,
    *,
    dataset_key: str = "equity_daily",
    dividend_ex_dates: pl.DataFrame | Iterable[tuple[int, date]] | None = None,
    adj_col: str = "adj_factor",
    refetch_instrument: Callable[[str], pl.DataFrame] | None = None,
    control_store: StateControlStore | None = None,
    tolerance: float = ADJ_JUMP_TOLERANCE,
) -> AdjQuarantineResult:
    """
    Detect unexplained ``adj_factor`` jumps and quarantine persistent anomalies.

    Attempts one per-instrument full-history refetch when ``refetch_instrument``
    is supplied, then stamps persistent anomalies ``adj_status = 'SUSPECT_JUMP'``.
    """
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
        dividend_ex_dates=dividend_ex_dates,
        adj_col=adj_col,
        tolerance=tolerance,
    )

    if initial and refetch_instrument is not None:
        working, final_anomalies, refetched_codes, healed_codes = (
            _attempt_refetch_healing(
                working,
                initial,
                refetch_instrument=refetch_instrument,
                dividend_ex_dates=dividend_ex_dates,
                adj_col=adj_col,
                tolerance=tolerance,
            )
        )
    else:
        final_anomalies = initial
        refetched_codes = []
        healed_codes = []

    quarantined_keys = {(a.instrument_id, a.trade_date) for a in final_anomalies}
    quarantined_codes = sorted({a.ts_code for a in final_anomalies})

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
        base_status = (
            pl.col(status_col).fill_null(ADJ_STATUS_OK)
            if status_col in working.columns
            else pl.lit(ADJ_STATUS_OK)
        )
        working = (
            working.join(flag_df, on=["instrument_id", "trade_date"], how="left")
            .with_columns(
                pl.when(pl.col("_is_suspect").fill_null(False))
                .then(pl.lit(ADJ_STATUS_SUSPECT_JUMP))
                .when(pl.col(adj_col).is_null())
                .then(pl.lit(ADJ_STATUS_MISSING))
                .otherwise(
                    pl.when(base_status == ADJ_STATUS_SUSPECT_JUMP)
                    .then(pl.lit(ADJ_STATUS_OK))
                    .otherwise(base_status)
                )
                .alias(status_col)
            )
            .drop("_is_suspect")
        )
    else:
        base_status = (
            pl.col(status_col).fill_null(ADJ_STATUS_OK)
            if status_col in working.columns
            else pl.lit(ADJ_STATUS_OK)
        )
        working = working.with_columns(
            pl.when(pl.col(adj_col).is_null())
            .then(pl.lit(ADJ_STATUS_MISSING))
            .otherwise(
                pl.when(base_status == ADJ_STATUS_SUSPECT_JUMP)
                .then(pl.lit(ADJ_STATUS_OK))
                .otherwise(base_status)
            )
            .alias(status_col)
        )

    if control_store is not None:
        for anomaly in final_anomalies:
            control_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key=dataset_key,
                    trade_date=anomaly.trade_date,
                    instrument_id=anomaly.instrument_id,
                    ts_code=anomaly.ts_code,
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
