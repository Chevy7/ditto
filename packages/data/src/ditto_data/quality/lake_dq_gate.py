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
from pathlib import Path
from typing import Any, Final, cast

import polars as pl
import yaml

from ditto_data.lake.schemas import validate_and_align_frame
from ditto_data.quality.adj_quarantine import (
    AdjJumpAnomaly,
    quarantine_adj_factor_jumps,
)
from ditto_data.quality.checkers.business import BusinessChecker
from ditto_data.quality.quality_types import DQIssue
from ditto_data.state.control_store import DQAnomalyInput, StateControlStore

__all__ = [
    "LAKE_DQ_RULE_FILES",
    "LakeDQGateError",
    "LakeDQGateOutcome",
    "LakeDQGateService",
]

LAKE_DQ_RULE_FILES: Final[dict[str, str]] = {
    "equity_daily": "stock_daily.yml",
    "equity_daily_basic": "valuation_metrics.yml",
    "equity_moneyflow": "moneyflow.yml",
    "equity_cyq_perf": "cyq_perf.yml",
    "etf_daily": "etf_daily.yml",
    "index_daily": "index_daily.yml",
    "index_weights": "index_weight.yml",
    "macro_us_fred": "macro_indicators.yml",
    "macro_cn_macro": "macro_indicators.yml",
    "smart_limit_list": "limit_list.yml",
    "smart_top_list_inst": "top_list.yml",
    "smart_pledge_margin": "pledge_ratio.yml",
    "ref_dividend": "dividend.yml",
}


def _find_default_dq_rules_dir() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "config" / "default" / "dq_rules"
        if candidate.is_dir():
            return candidate
    return None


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
        rules_dir: Path | None = None,
        refetch_instrument: Callable[[str], pl.DataFrame] | None = None,
    ) -> None:
        self._store = control_store
        self._business = business_checker or BusinessChecker()
        self._rules_dir = rules_dir
        self._refetch_instrument = refetch_instrument
        self._default_rules_cache: dict[str, list[dict[str, Any]]] = {}

    def _load_default_business_rules(self, dataset_key: str) -> list[dict[str, Any]]:
        if dataset_key in self._default_rules_cache:
            return self._default_rules_cache[dataset_key]
        filename = LAKE_DQ_RULE_FILES.get(dataset_key)
        rules_dir = (
            self._rules_dir
            if self._rules_dir is not None
            else _find_default_dq_rules_dir()
        )
        rules: list[dict[str, Any]] = []
        if filename is not None and rules_dir is not None:
            path = rules_dir / filename
            if path.is_file():
                parsed: object = yaml.safe_load(path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    parsed_map = cast(dict[str, Any], parsed)
                    raw_biz = parsed_map.get("business")
                    if isinstance(raw_biz, list):
                        for item in cast(list[object], raw_biz):
                            if isinstance(item, dict):
                                rule_dict = cast(dict[str, Any], item)
                                if rule_dict.get("enabled", True):
                                    rules.append(rule_dict)
        self._default_rules_cache[dataset_key] = rules
        return rules

    @staticmethod
    def _select_business_check_frame(
        dataset_key: str,
        aligned: pl.DataFrame,
    ) -> pl.DataFrame:
        if dataset_key == "equity_daily" and "is_suspended" in aligned.columns:
            return aligned.filter(~pl.col("is_suspended").fill_null(False))
        return aligned

    def _evaluate_business_rules(
        self,
        dataset_key: str,
        aligned: pl.DataFrame,
        *,
        effective_rules: list[dict[str, Any]],
        target_date: date | None,
    ) -> list[DQIssue]:
        if not effective_rules or aligned.is_empty():
            return []
        biz_target = self._select_business_check_frame(dataset_key, aligned)
        if biz_target.is_empty():
            return []
        issues = self._business.check(biz_target, effective_rules)
        if self._store is not None:
            for issue in issues:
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
        return issues

    def evaluate(
        self,
        dataset_key: str,
        frame: pl.DataFrame,
        *,
        prior_frame: pl.DataFrame | None = None,
        business_rules: list[dict[str, Any]] | None = None,
        dividend_ex_dates: pl.DataFrame | Iterable[tuple[int, date]] | None = None,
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

        # L2: Row-level quarantine for unexplained adj_factor / fund_adj jumps.
        # Emergency fallback raw OHLCV bars (``fuyao_fallback``) intentionally
        # carry ``adj_factor=None`` / ``adj_status="MISSING"`` as L3 degraded
        # market bars and must NOT be hidden as ``SUSPECT_JUMP``.
        quarantined: tuple[AdjJumpAnomaly, ...] = ()
        is_fuyao_equity = (
            dataset_key == "equity_daily"
            and not aligned.is_empty()
            and "source" in aligned.columns
            and bool((aligned["source"] == "fuyao_fallback").all())
        )
        if dataset_key in {"equity_daily", "etf_daily"} and not is_fuyao_equity:
            adj_col = "adj_factor" if dataset_key == "equity_daily" else "fund_adj"
            q_result = quarantine_adj_factor_jumps(
                aligned,
                dataset_key=dataset_key,
                prior_frame=prior_frame,
                dividend_ex_dates=dividend_ex_dates,
                adj_col=adj_col,
                refetch_instrument=self._refetch_instrument,
                control_store=self._store,
            )
            aligned = q_result.frame
            quarantined = q_result.anomalies

        # L2/L3: Business rules (activated expression & range_check rules)
        effective_rules = (
            self._load_default_business_rules(dataset_key)
            if business_rules is None
            else business_rules
        )
        business_issues = self._evaluate_business_rules(
            dataset_key,
            aligned,
            effective_rules=effective_rules,
            target_date=target_date,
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
