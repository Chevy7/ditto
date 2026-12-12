"""
Three-level Data Layer v2 DQ disposition gate.

Maps write-time and batch checks onto the ADR 0021 three-tier contract:
- ``L1_REJECT_WRITE``: schema/PK/null/EMPTY_SUSPECT fatal violations block write.
- ``L2_QUARANTINE_ROW``: per-instrument/row anomalies (e.g. unexplained
  ``adj_factor`` jumps) are quarantined in-place and recorded in ``dq_anomalies``
  without aborting healthy rows.
- ``L3_DEGRADE_WITH_BADGE``: business warnings or degraded fallback sources allow
  commit while flagging watermark degradation and recording ``dq_anomalies``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

import polars as pl

from ditto_data.lake.schemas import validate_and_align_frame
from ditto_data.quality.adj_quarantine import (
    AdjJumpAnomaly,
    quarantine_adj_factor_jumps,
)
from ditto_data.quality.checkers.business import BusinessChecker
from ditto_data.quality.quality_types import DQIssue
from ditto_data.state.control_store import DQAnomalyInput, StateControlStore

__all__ = [
    "LakeDQGateError",
    "LakeDQGateOutcome",
    "LakeDQGateService",
]


class LakeDQGateError(ValueError):
    """Raised when L1_REJECT_WRITE aborts a Lake v2 partition commit."""

    def __init__(self, dataset_key: str, reason: str) -> None:
        self.dataset_key = dataset_key
        self.reason = reason
        super().__init__(f"L1_REJECT_WRITE for {dataset_key!r}: {reason}")


@dataclass(frozen=True, slots=True)
class LakeDQGateOutcome:
    """Structured disposition result after running L1/L2/L3 DQ gates."""

    frame: pl.DataFrame
    status: str  # "ready" | "degraded"
    degraded_reason: str | None
    quarantined_anomalies: tuple[AdjJumpAnomaly, ...]
    business_issues: tuple[DQIssue, ...]


class LakeDQGateService:
    """Evaluate L1/L2/L3 DQ rules before atomic Tier 1 Parquet commits."""

    def __init__(
        self,
        *,
        control_store: StateControlStore | None = None,
        business_checker: BusinessChecker | None = None,
    ) -> None:
        self._store = control_store
        self._business = business_checker or BusinessChecker()

    def evaluate(
        self,
        dataset_key: str,
        frame: pl.DataFrame,
        *,
        business_rules: list[dict[str, Any]] | None = None,
        dividend_ex_dates: pl.DataFrame | Iterable[tuple[int, date]] | None = None,
        refetch_instrument: Callable[[str], pl.DataFrame] | None = None,
        target_date: date | None = None,
        source_degraded_reason: str | None = None,
    ) -> LakeDQGateOutcome:
        """
        Execute L1 -> L2 -> L3 checks for ``dataset_key``.

        Raises :class:`LakeDQGateError` on L1 rejection after recording an
        ``L1_REJECT_WRITE`` anomaly in ``dq_anomalies``.
        """
        # L1: Schema + PK + required non-null gate (fail closed -> REJECT_WRITE)
        try:
            aligned = validate_and_align_frame(dataset_key, frame)
        except ValueError as exc:
            if self._store is not None:
                self._store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        trade_date=target_date,
                        severity="L1_REJECT_WRITE",
                        rule_code="L1_SCHEMA_OR_PK_REJECT",
                        reason=str(exc),
                        disposition="open",
                    )
                )
            raise LakeDQGateError(dataset_key, str(exc)) from exc

        # L2: Row-level quarantine for unexplained adj_factor / fund_adj jumps
        quarantined: tuple[AdjJumpAnomaly, ...] = ()
        if dataset_key in {"equity_daily", "etf_daily"}:
            adj_col = "adj_factor" if dataset_key == "equity_daily" else "fund_adj"
            q_result = quarantine_adj_factor_jumps(
                aligned,
                dataset_key=dataset_key,
                dividend_ex_dates=dividend_ex_dates,
                adj_col=adj_col,
                refetch_instrument=refetch_instrument,
                control_store=self._store,
            )
            aligned = q_result.frame
            quarantined = q_result.anomalies

        # L2/L3: Business rules (activated expression & range_check rules)
        business_issues: list[DQIssue] = []
        if business_rules and not aligned.is_empty():
            business_issues = self._business.check(aligned, business_rules)
            if self._store is not None:
                for issue in business_issues:
                    self._store.record_dq_anomaly(
                        DQAnomalyInput(
                            dataset_key=dataset_key,
                            trade_date=target_date,
                            severity="L3_DEGRADE_WITH_BADGE",
                            rule_code=f"L2_BUSINESS_{issue.rule_name.upper()}",
                            reason=(
                                f"{issue.message} (affected_rows={issue.affected_rows})"
                            ),
                            disposition="open",
                        )
                    )

        degraded_parts: list[str] = []
        if source_degraded_reason:
            degraded_parts.append(source_degraded_reason)
            if self._store is not None:
                self._store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        trade_date=target_date,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="SOURCE_DEGRADED",
                        reason=source_degraded_reason,
                        disposition="open",
                    )
                )
        if business_issues:
            degraded_parts.append(
                "; ".join(
                    f"{issue.rule_name}({issue.affected_rows})"
                    for issue in business_issues
                )
            )

        degraded_reason = "; ".join(degraded_parts) if degraded_parts else None
        status = "degraded" if degraded_reason else "ready"
        return LakeDQGateOutcome(
            frame=aligned,
            status=status,
            degraded_reason=degraded_reason,
            quarantined_anomalies=quarantined,
            business_issues=tuple(business_issues),
        )
