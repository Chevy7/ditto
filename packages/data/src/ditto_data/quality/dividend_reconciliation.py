"""Weekly cross-source dividend reconciliation against TDX/eltdx (local-208 D6)."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Protocol

import polars as pl

from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.lake.dividends import (
    AMOUNT_DEDUP_TOLERANCE,
    DIVIDEND_RULINGS,
    IMPLEMENTED_DIV_PROCS,
    resolve_implemented_dividends,
)

__all__ = [
    "DEFAULT_CASH_PER_10_TOLERANCE",
    "KNOWN_DIFFERENTIAL_DIVIDEND_EXEMPTIONS",
    "CapitalChangeFetcherProtocol",
    "CapitalChangeRecordLike",
    "DividendReconciliationDiscrepancy",
    "DividendReconciliationOptions",
    "DividendReconciliationReport",
    "reconcile_dividends_with_eltdx",
]

DEFAULT_CASH_PER_10_TOLERANCE: Final[float] = 1e-4

# Known share-class differential / treasury-share dilution events documented in
# docs/evidence/local-208-dividend-variants/README.md where Tushare reports the
# ordinary shareholder tier while TDX reports the exchange diluted reference rate.
KNOWN_DIFFERENTIAL_DIVIDEND_EXEMPTIONS: Final[frozenset[tuple[str, date]]] = frozenset(
    {
        ("600025.SH", date(2020, 6, 19)),
        ("600989.SH", date(2021, 5, 20)),
        ("600989.SH", date(2022, 5, 12)),
        ("600989.SH", date(2022, 12, 27)),
        ("600989.SH", date(2024, 7, 24)),
        ("600989.SH", date(2025, 5, 13)),
        ("600989.SH", date(2026, 4, 28)),
        ("002206.SZ", date(2020, 7, 3)),
        ("002353.SZ", date(2020, 7, 3)),
        ("002375.SZ", date(2020, 7, 3)),
    }
)


class CapitalChangeRecordLike(Protocol):
    """Structural protocol for one category-1 dividend record from TDX/eltdx."""

    @property
    def ts_code(self) -> str:
        """Canonical Tushare symbol code."""
        ...

    @property
    def ex_date(self) -> date:
        """Ex-dividend date."""
        ...

    @property
    def cash_per_10_shares(self) -> float:
        """Cash dividend per 10 shares (pre-tax)."""
        ...


class CapitalChangeFetcherProtocol(Protocol):
    """Structural port for fetching category-1 capital change records."""

    def fetch_capital_changes(
        self,
        symbols: Sequence[str],
    ) -> Sequence[CapitalChangeRecordLike]:
        """Return category-1 capital change records for ``symbols``."""
        ...


@dataclass(frozen=True, slots=True)
class DividendReconciliationOptions:
    """Optional tolerance and exemption overrides for dividend reconciliation."""

    tolerance_per_10_shares: float = DEFAULT_CASH_PER_10_TOLERANCE
    exemptions: frozenset[tuple[str, date]] = KNOWN_DIFFERENTIAL_DIVIDEND_EXEMPTIONS


@dataclass(frozen=True, slots=True)
class DividendReconciliationDiscrepancy:
    """One unexempt cash-dividend mismatch between Tushare and eltdx."""

    ts_code: str
    ex_date: date
    tushare_cash_per_10: tuple[float, ...]
    tushare_sum_per_10: float
    eltdx_cash_per_10: float
    kind: str  # "cash_mismatch" | "missing_in_tushare"


@dataclass(frozen=True, slots=True)
class DividendReconciliationReport:
    """Structured summary of one Tushare vs eltdx dividend reconciliation run."""

    events_checked: int
    matched_count: int
    exempted_count: int
    discrepancies: tuple[DividendReconciliationDiscrepancy, ...]

    @property
    def passed(self) -> bool:
        """Return True when zero unexempt discrepancies were detected."""
        return len(self.discrepancies) == 0


def _dedup_cash_values(values: list[float]) -> tuple[float, ...]:
    unique_vals: list[float] = []
    for val in sorted(values):
        is_dup = any(
            abs(val - existing) <= AMOUNT_DEDUP_TOLERANCE for existing in unique_vals
        )
        if not is_dup:
            unique_vals.append(val)
    return tuple(unique_vals)


def _as_finite_float(val: object) -> float:
    if val is None or isinstance(val, bool):
        return 0.0
    if isinstance(val, (int, float)):
        num = float(val)
        return num if math.isfinite(num) else 0.0
    try:
        num = float(str(val))
    except ValueError:
        return 0.0
    return num if math.isfinite(num) else 0.0


def _index_primary_dividends(
    primary_frame: pl.DataFrame,
    *,
    min_ex_date: date | None,
    max_ex_date: date | None,
) -> dict[tuple[str, date], list[float]]:
    primary_by_key: dict[tuple[str, date], list[float]] = defaultdict(list)
    code_col = (
        "ticker"
        if "ticker" in primary_frame.columns
        else ("ts_code" if "ts_code" in primary_frame.columns else None)
    )
    if (
        primary_frame.is_empty()
        or code_col is None
        or "ex_date" not in primary_frame.columns
    ):
        return primary_by_key
    working = primary_frame
    stage_col = (
        "stage"
        if "stage" in working.columns
        else ("div_proc" if "div_proc" in working.columns else None)
    )
    if stage_col is not None:
        working = working.filter(
            pl.col(stage_col)
            .cast(pl.String)
            .fill_null("")
            .str.strip_chars()
            .is_in(list(IMPLEMENTED_DIV_PROCS))
        )
    cash_col = (
        "cash_div_per_share_pretax"
        if "cash_div_per_share_pretax" in working.columns
        else "cash_div_tax"
    )
    for row in working.to_dicts():
        raw_ex = row.get("ex_date")
        if not isinstance(raw_ex, date):
            continue
        if (min_ex_date is not None and raw_ex < min_ex_date) or (
            max_ex_date is not None and raw_ex > max_ex_date
        ):
            continue
        ticker = str(row.get(code_col) or "").strip().upper()
        if ticker:
            cash_per_10 = _as_finite_float(row.get(cash_col)) * 10.0
            primary_by_key[(ticker, raw_ex)].append(cash_per_10)
    return primary_by_key


def _compare_primary_events(
    *,
    primary_by_key: dict[tuple[str, date], list[float]],
    tdx_by_key: dict[tuple[str, date], float],
    tolerance: float,
    exemptions: frozenset[tuple[str, date]],
) -> tuple[int, int, int, list[DividendReconciliationDiscrepancy]]:
    checked = 0
    matched = 0
    exempted = 0
    discrepancies: list[DividendReconciliationDiscrepancy] = []
    for key, raw_cash_list in sorted(primary_by_key.items()):
        if key not in tdx_by_key:
            continue
        ts_code, ex_d = key
        checked += 1
        tdx_cash = tdx_by_key[key]
        deduped = _dedup_cash_values(raw_cash_list)
        sum_cash = sum(deduped)
        matches_sum = abs(tdx_cash - sum_cash) <= tolerance
        matches_any = any(abs(tdx_cash - val) <= tolerance for val in deduped)
        if matches_sum or matches_any:
            matched += 1
        elif key in exemptions or key in DIVIDEND_RULINGS:
            exempted += 1
        else:
            discrepancies.append(
                DividendReconciliationDiscrepancy(
                    ts_code=ts_code,
                    ex_date=ex_d,
                    tushare_cash_per_10=deduped,
                    tushare_sum_per_10=sum_cash,
                    eltdx_cash_per_10=tdx_cash,
                    kind="cash_mismatch",
                )
            )
    return checked, matched, exempted, discrepancies


def _is_within_instrument_lifecycle(
    ts_code: str,
    ex_date: date,
    instrument_lifecycles: Mapping[str, tuple[date | None, date | None]] | None,
) -> bool:
    if instrument_lifecycles is None or ts_code not in instrument_lifecycles:
        return True
    list_date, delist_date = instrument_lifecycles[ts_code]
    if list_date is not None and ex_date < list_date:
        return False
    return not (delist_date is not None and ex_date > delist_date)


def _compare_missing_in_primary(
    *,
    primary_by_key: dict[tuple[str, date], list[float]],
    tdx_by_key: dict[tuple[str, date], float],
    tolerance: float,
    exemptions: frozenset[tuple[str, date]],
    min_ex_date: date | None,
    max_ex_date: date | None,
    instrument_lifecycles: Mapping[str, tuple[date | None, date | None]] | None = None,
) -> tuple[int, int, list[DividendReconciliationDiscrepancy]]:
    span_min = min_ex_date or (
        min(ex_d for _, ex_d in primary_by_key) if primary_by_key else None
    )
    span_max = max_ex_date or (
        max(ex_d for _, ex_d in primary_by_key) if primary_by_key else None
    )
    if span_min is None or span_max is None:
        return 0, 0, []
    checked = 0
    exempted = 0
    discrepancies: list[DividendReconciliationDiscrepancy] = []
    for key, tdx_cash in sorted(tdx_by_key.items()):
        ts_code, ex_d = key
        if (
            tdx_cash <= tolerance
            or key in primary_by_key
            or not (span_min <= ex_d <= span_max)
            or not _is_within_instrument_lifecycle(ts_code, ex_d, instrument_lifecycles)
        ):
            continue
        checked += 1
        if key in exemptions or key in DIVIDEND_RULINGS:
            exempted += 1
            continue
        discrepancies.append(
            DividendReconciliationDiscrepancy(
                ts_code=ts_code,
                ex_date=ex_d,
                tushare_cash_per_10=(),
                tushare_sum_per_10=0.0,
                eltdx_cash_per_10=tdx_cash,
                kind="missing_in_tushare",
            )
        )
    return checked, exempted, discrepancies


def _record_reconcile_anomalies(
    catalog_store: LakeCatalogStore | None,
    discrepancies: Sequence[DividendReconciliationDiscrepancy],
) -> None:
    if catalog_store is None or not discrepancies:
        return
    for diff in discrepancies:
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="corp_dividend_events",
                trade_date=diff.ex_date,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="DIVIDEND_ELTDX_RECONCILE_DIFF",
                reason=(
                    f"{diff.ts_code} {diff.kind}: "
                    f"Tushare={diff.tushare_sum_per_10:.4f}/10sh "
                    f"vs eltdx={diff.eltdx_cash_per_10:.4f}/10sh"
                ),
                disposition="open",
            )
        )


def _record_unresolved_conflict_anomalies(
    catalog_store: LakeCatalogStore | None,
    primary_frame: pl.DataFrame,
) -> None:
    if catalog_store is None or primary_frame.is_empty():
        return
    if "instrument_id" not in primary_frame.columns:
        return
    resolved = resolve_implemented_dividends(primary_frame)
    for conflict in resolved.unresolved_conflicts:
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="corp_dividend_events",
                trade_date=conflict.ex_date,
                instrument_id=conflict.instrument_id,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="DIVIDEND_UNRESOLVED_CONFLICT",
                reason=(
                    f"{conflict.ts_code}: {conflict.reason} (rows={conflict.row_count})"
                ),
                disposition="open",
            )
        )


def reconcile_dividends_with_eltdx(
    *,
    primary_frame: pl.DataFrame,
    eltdx_records: Sequence[CapitalChangeRecordLike],
    catalog_store: LakeCatalogStore | None = None,
    min_ex_date: date | None = None,
    max_ex_date: date | None = None,
    instrument_lifecycles: Mapping[str, tuple[date | None, date | None]] | None = None,
    options: DividendReconciliationOptions | None = None,
) -> DividendReconciliationReport:
    """
    Reconcile Tushare ``ref_dividend`` against TDX ``eltdx`` category-1 records.

    Per ``local-208`` D6:
    - Keyed by ``(ts_code, ex_date)`` comparing cash per 10 shares with
      tolerance ``1e-4``.
    - Multi-row Tushare events pass if TDX matches either the deduplicated sum
      or any individual row (e.g. component + total).
    - Known share-class differential exemptions and already-ruled events in
      :data:`DIVIDEND_RULINGS` are counted as exempted.
    - TDX events outside ``[list_date, delist_date]`` (e.g. pre-IPO NEEQ or
      post-transfer delisted successor history) are excluded from reverse check.
    - Unexempt discrepancies and unruled D2 conflicts are recorded as L3 DQ
      anomalies in ``catalog_store`` so they appear in System Data Health.
    """
    opts = options or DividendReconciliationOptions()
    tdx_by_key: dict[tuple[str, date], float] = {
        (rec.ts_code.strip().upper(), rec.ex_date): float(rec.cash_per_10_shares)
        for rec in eltdx_records
    }
    primary_by_key = _index_primary_dividends(
        primary_frame, min_ex_date=min_ex_date, max_ex_date=max_ex_date
    )
    checked, matched, exempted, discrepancies = _compare_primary_events(
        primary_by_key=primary_by_key,
        tdx_by_key=tdx_by_key,
        tolerance=opts.tolerance_per_10_shares,
        exemptions=opts.exemptions,
    )
    rev_checked, rev_exempted, rev_diffs = _compare_missing_in_primary(
        primary_by_key=primary_by_key,
        tdx_by_key=tdx_by_key,
        tolerance=opts.tolerance_per_10_shares,
        exemptions=opts.exemptions,
        min_ex_date=min_ex_date,
        max_ex_date=max_ex_date,
        instrument_lifecycles=instrument_lifecycles,
    )
    all_diffs = [*discrepancies, *rev_diffs]
    _record_reconcile_anomalies(catalog_store, all_diffs)
    _record_unresolved_conflict_anomalies(catalog_store, primary_frame)
    return DividendReconciliationReport(
        events_checked=checked + rev_checked,
        matched_count=matched,
        exempted_count=exempted + rev_exempted,
        discrepancies=tuple(all_diffs),
    )
