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

from ditto_data.lake.corporate_events import filter_implemented_etf_dividends
from ditto_data.lake.schemas import validate_and_align_frame
from ditto_data.quality.adj_quarantine import (
    AdjJumpAnomaly,
    quarantine_adj_factor_jumps,
)
from ditto_data.quality.checkers.business import BusinessChecker
from ditto_data.quality.quality_types import DQIssue
from ditto_data.state.control_store import DQAnomalyInput, StateControlStore

__all__ = [
    "EXPECTED_NON_NULL_SLAS",
    "LAKE_DQ_RULE_FILES",
    "ColumnNonNullSla",
    "LakeDQEvaluationOptions",
    "LakeDQGateError",
    "LakeDQGateOutcome",
    "LakeDQGateService",
    "NonNullSlaViolation",
    "evaluate_non_null_slas",
]


@dataclass(frozen=True, slots=True)
class ColumnNonNullSla:
    """Declarative minimum non-null ratio contract for a critical lake column."""

    column: str
    min_non_null_ratio: float
    row_filter: Callable[[pl.DataFrame], pl.DataFrame] | None = None
    description: str = ""


@dataclass(frozen=True, slots=True)
class NonNullSlaViolation:
    """Observed non-null ratio breach against ``EXPECTED_NON_NULL_SLAS``."""

    dataset_key: str
    column: str
    observed_ratio: float
    min_ratio: float
    evaluated_rows: int
    non_null_rows: int


def _active_equity_rows(df: pl.DataFrame) -> pl.DataFrame:
    mask = pl.lit(True)
    if "is_suspended" in df.columns:
        mask = mask & (~pl.col("is_suspended").fill_null(False))
    if "volume" in df.columns:
        mask = mask & (pl.col("volume").fill_null(0.0) > 0.0)
    return df.filter(mask)


def _restricted_active_equity_rows(df: pl.DataFrame) -> pl.DataFrame:
    active = _active_equity_rows(df)
    if "limit_rule" in active.columns:
        return active.filter(
            pl.col("limit_rule").cast(pl.String).fill_null("") != "unrestricted"
        )
    return active


def _active_etf_rows(df: pl.DataFrame) -> pl.DataFrame:
    if "volume" in df.columns:
        return df.filter(pl.col("volume").fill_null(0.0) > 0.0)
    return df


def _eq_stmt(stmt_type: str) -> Callable[[pl.DataFrame], pl.DataFrame]:
    def _filt(df: pl.DataFrame) -> pl.DataFrame:
        if "statement_type" not in df.columns:
            return df.head(0)
        return df.filter(pl.col("statement_type") == stmt_type)

    return _filt


def _post_warmup_ttm_rows(df: pl.DataFrame) -> pl.DataFrame:
    """
    Evaluate TTM non-null SLA on post-warmup reporting years.

    A reporting year ``y`` can only compute 4-quarter TTM when ``y - 1`` is also
    materially present in the frame. Checking per-year predecessors handles both
    contiguous multi-year lakes (excluding only the earliest baseline year) and
    disjoint historical windows (e.g. ``2012-2015`` + ``2024-2026``), while
    single-year frames without warmup are checked in full so missing baselines
    still fail immediately.
    """
    if "end_date" not in df.columns or df.is_empty():
        return df
    counts_df = (
        df.select(pl.col("end_date").dt.year().alias("_yr"))
        .drop_nulls()
        .group_by("_yr")
        .len()
    )
    if counts_df.is_empty():
        return df
    yr_counts = {int(yr): int(n) for yr, n in counts_df.iter_rows()}
    post_warmup_years = [
        y
        for y, n in yr_counts.items()
        if yr_counts.get(y - 1, 0) >= max(1, int(n * 0.20))
    ]
    if post_warmup_years:
        return df.filter(pl.col("end_date").dt.year().is_in(post_warmup_years))
    return df


def _col_eq(col: str, value: str) -> Callable[[pl.DataFrame], pl.DataFrame]:
    def _filt(df: pl.DataFrame) -> pl.DataFrame:
        if col not in df.columns:
            return df.head(0)
        return df.filter(pl.col(col) == value)

    return _filt


EXPECTED_NON_NULL_SLAS: Final[dict[str, tuple[ColumnNonNullSla, ...]]] = {
    "equity_daily": (
        ColumnNonNullSla("close", 0.999, _active_equity_rows, "active bars close"),
        ColumnNonNullSla(
            "adj_factor", 0.99, _active_equity_rows, "active bars adj_factor"
        ),
        ColumnNonNullSla(
            "up_limit",
            0.99,
            _restricted_active_equity_rows,
            "restricted active bars up_limit",
        ),
        ColumnNonNullSla(
            "down_limit",
            0.99,
            _restricted_active_equity_rows,
            "restricted active bars down_limit",
        ),
        ColumnNonNullSla("board", 1.0, None, "canonical board enum"),
    ),
    "equity_daily_basic": (
        ColumnNonNullSla("total_mv", 0.99),
        ColumnNonNullSla("circ_mv", 0.99),
        ColumnNonNullSla("turnover_rate_f", 0.99),
    ),
    "equity_moneyflow": (
        ColumnNonNullSla("net_amount", 0.99),
        ColumnNonNullSla("net_amount_rate", 0.99),
    ),
    "equity_cyq_perf": (
        ColumnNonNullSla("winner_rate", 0.99),
        ColumnNonNullSla("cost_50pct", 0.99),
        ColumnNonNullSla("weight_avg", 0.99),
    ),
    "equity_financial_raw": (
        ColumnNonNullSla("total_revenue", 0.98, _eq_stmt("income")),
        ColumnNonNullSla("n_income", 0.98, _eq_stmt("income")),
        ColumnNonNullSla("total_assets", 0.98, _eq_stmt("balance")),
        ColumnNonNullSla("total_hldr_eqy_exc_min_int", 0.98, _eq_stmt("balance")),
        ColumnNonNullSla("n_cashflow_act", 0.95, _eq_stmt("cashflow")),
    ),
    "equity_financial_ttm": (
        ColumnNonNullSla(
            "revenue_ttm", 0.85, _post_warmup_ttm_rows, "post-warmup revenue_ttm"
        ),
        ColumnNonNullSla(
            "net_profit_ttm", 0.85, _post_warmup_ttm_rows, "post-warmup net_profit_ttm"
        ),
    ),
    "equity_earnings_events": (
        ColumnNonNullSla("p_change_min", 0.90, _col_eq("event_type", "forecast")),
        ColumnNonNullSla("p_change_max", 0.90, _col_eq("event_type", "forecast")),
    ),
    "smart_limit_list": (
        ColumnNonNullSla("limit_type", 1.0),
        ColumnNonNullSla(
            "fd_amount",
            0.95,
            lambda df: (
                _col_eq("limit_type", "U")(df)
                if "fd_amount" in df.columns
                else df.head(0)
            ),
            "limit-up fd_amount (active once local-214 adds fd_amount)",
        ),
    ),
    "smart_top_list_inst": (
        ColumnNonNullSla("side", 1.0),
        ColumnNonNullSla("exalter", 1.0),
        ColumnNonNullSla("net_buy_amount", 0.99),
    ),
    "smart_industry_flow": (
        ColumnNonNullSla("industry", 0.99),
        ColumnNonNullSla("net_amount", 0.99),
        ColumnNonNullSla("pct_change", 0.99),
    ),
    "smart_pledge_margin": (
        ColumnNonNullSla("margin_buy_balance", 0.99, _col_eq("record_type", "margin")),
        ColumnNonNullSla("margin_buy_amount", 0.99, _col_eq("record_type", "margin")),
        ColumnNonNullSla("pledge_ratio", 0.99, _col_eq("record_type", "pledge")),
    ),
    "smart_share_float": (
        ColumnNonNullSla("ann_date", 0.99),
        ColumnNonNullSla("float_date", 0.99),
        ColumnNonNullSla("float_share", 0.99),
    ),
    "smart_repurchase": (
        ColumnNonNullSla("ann_date", 1.0),
        ColumnNonNullSla("proc", 1.0),
    ),
    "smart_holder_number": (
        ColumnNonNullSla("ann_date", 1.0),
        ColumnNonNullSla("end_date", 1.0),
        ColumnNonNullSla("holder_num", 1.0),
    ),
    "smart_holder_trade": (
        ColumnNonNullSla("ann_date", 1.0),
        ColumnNonNullSla("holder_name", 1.0),
        ColumnNonNullSla("in_de", 1.0),
        ColumnNonNullSla("close_date", 1.0),
        ColumnNonNullSla("change_vol", 0.95),
    ),
    "etf_daily": (
        ColumnNonNullSla("close", 0.995, _active_etf_rows),
        ColumnNonNullSla("fund_adj", 0.995, _active_etf_rows),
        ColumnNonNullSla("up_limit", 0.995, _active_etf_rows),
        ColumnNonNullSla("down_limit", 0.995, _active_etf_rows),
        ColumnNonNullSla("limit_source", 0.995, _active_etf_rows),
    ),
    "etf_dividend": (
        ColumnNonNullSla("ann_date", 0.95),
        ColumnNonNullSla(
            "ex_date",
            0.95,
            filter_implemented_etf_dividends,
            "implemented etf_dividend ex_date (proposals allow null ex_date)",
        ),
        ColumnNonNullSla("div_cash", 0.95),
    ),
    "index_daily": (ColumnNonNullSla("close", 0.999),),
    "index_weights": (ColumnNonNullSla("weight", 1.0),),
    "index_valuation": (ColumnNonNullSla("pb", 0.98),),
    "macro_us_fred": (
        ColumnNonNullSla("obs_date", 1.0),
        ColumnNonNullSla("realtime_start", 1.0),
    ),
    "macro_cn_macro": (
        ColumnNonNullSla("obs_date", 1.0),
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("value", 1.0),
    ),
    "macro_fx_commodity": (ColumnNonNullSla("close", 1.0),),
    "ref_industry_member": (
        ColumnNonNullSla("industry_code", 1.0),
        ColumnNonNullSla("industry_name", 1.0),
        ColumnNonNullSla("effective_from", 1.0),
    ),
}


_INCREMENTAL_STATISTICAL_SLA_MIN_ROWS: Final[int] = 50


def evaluate_non_null_slas(
    dataset_key: str,
    frame: pl.DataFrame,
    *,
    skip_columns: frozenset[str] = frozenset(),
    min_statistical_sample_rows: int = 1,
) -> list[NonNullSlaViolation]:
    """
    Evaluate declarative Non-Null SLA thresholds for ``dataset_key``.

    When ``min_statistical_sample_rows > 1`` (used by incremental merge waves),
    population-ratio SLAs (``min_non_null_ratio < 1.0``) with at least one
    non-null observation and fewer than ``min_statistical_sample_rows`` rows
    are deferred to full-partition ``doctor`` verification so tiny daily deltas
    (e.g. 2 newly announced income rows or 27 newly listed IPO TTM rows) do not
    falsely degrade the whole dataset watermark. Strict ``100%`` SLAs and total
    all-null batches (``non_null == 0``) always trigger immediately.
    """
    slas = EXPECTED_NON_NULL_SLAS.get(dataset_key)
    if not slas or frame.is_empty():
        return []
    violations: list[NonNullSlaViolation] = []
    for sla in slas:
        if sla.column in skip_columns or sla.column not in frame.columns:
            continue
        target = sla.row_filter(frame) if sla.row_filter is not None else frame
        total = target.height
        if total == 0:
            continue
        non_null = target.get_column(sla.column).drop_nulls().len()
        if (
            min_statistical_sample_rows > 1
            and sla.min_non_null_ratio < 1.0
            and total < min_statistical_sample_rows
            and non_null > 0
        ):
            continue
        ratio = non_null / total
        if ratio + 1e-12 < sla.min_non_null_ratio:
            violations.append(
                NonNullSlaViolation(
                    dataset_key=dataset_key,
                    column=sla.column,
                    observed_ratio=ratio,
                    min_ratio=sla.min_non_null_ratio,
                    evaluated_rows=total,
                    non_null_rows=non_null,
                )
            )
    return violations


LAKE_DQ_RULE_FILES: Final[dict[str, str]] = {
    "equity_daily": "stock_daily.yml",
    "equity_daily_basic": "valuation_metrics.yml",
    "equity_moneyflow": "moneyflow.yml",
    "equity_cyq_perf": "cyq_perf.yml",
    "etf_daily": "etf_daily.yml",
    "index_daily": "index_daily.yml",
    "index_valuation": "index_valuation.yml",
    "index_weights": "index_weight.yml",
    "macro_us_fred": "macro_indicators.yml",
    "macro_cn_macro": "macro_indicators.yml",
    "smart_limit_list": "limit_list.yml",
    "smart_top_list_inst": "top_inst.yml",
    "smart_pledge_margin": "pledge_ratio.yml",
    "ref_dividend": "dividend.yml",
}

_INDEX_WEIGHT_SUM_MIN: Final[float] = 0.95
_INDEX_WEIGHT_SUM_MAX: Final[float] = 1.05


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


@dataclass(frozen=True, slots=True)
class LakeDQEvaluationOptions:
    """Optional wave-level evaluation context for :meth:`LakeDQGateService.evaluate`."""

    source_degraded_reason: str | None = None
    incremental_merge: bool = False


class LakeDQGateService:
    """Evaluate L1/L2/L3 DQ rules before atomic Tier 1 Parquet commits."""

    def __init__(
        self,
        *,
        control_store: StateControlStore | None = None,
        business_checker: BusinessChecker | None = None,
        rules_dir: Path | None = None,
        refetch_instrument: Callable[[str], pl.DataFrame] | None = None,
        etf_refetch_instrument: Callable[[str], pl.DataFrame] | None = None,
    ) -> None:
        self._store = control_store
        self._business = business_checker or BusinessChecker()
        self._rules_dir = rules_dir
        self._refetch_instrument = refetch_instrument
        self._etf_refetch_instrument = etf_refetch_instrument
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
        options: LakeDQEvaluationOptions | None = None,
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
            effective_refetch = (
                self._refetch_instrument
                if dataset_key == "equity_daily"
                else self._etf_refetch_instrument
            )
            q_result = quarantine_adj_factor_jumps(
                aligned,
                dataset_key=dataset_key,
                prior_frame=prior_frame,
                dividend_ex_dates=dividend_ex_dates,
                adj_col=adj_col,
                refetch_instrument=effective_refetch,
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

        degraded_parts = self._collect_degraded_reasons(
            dataset_key=dataset_key,
            aligned=aligned,
            business_issues=business_issues,
            eval_opts=options or LakeDQEvaluationOptions(),
            is_fuyao_equity=is_fuyao_equity,
            target_date=target_date,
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

    def _collect_degraded_reasons(
        self,
        *,
        dataset_key: str,
        aligned: pl.DataFrame,
        business_issues: list[DQIssue],
        eval_opts: LakeDQEvaluationOptions,
        is_fuyao_equity: bool,
        target_date: date | None,
    ) -> list[str]:
        degraded_parts: list[str] = []
        if eval_opts.source_degraded_reason:
            degraded_parts.append(eval_opts.source_degraded_reason)
            if self._store is not None:
                self._store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        trade_date=target_date,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="SOURCE_DEGRADED",
                        reason=eval_opts.source_degraded_reason,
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
        if dataset_key == "index_weights" and not aligned.is_empty():
            weight_sum_breaches = self._check_index_weight_sums(
                aligned, target_date=target_date
            )
            if weight_sum_breaches:
                degraded_parts.append(
                    f"index_weight_sum_out_of_range({len(weight_sum_breaches)})"
                )
        sla_skip = (
            frozenset({"adj_factor", "up_limit", "down_limit"})
            if is_fuyao_equity
            else frozenset()
        )
        sla_violations = evaluate_non_null_slas(
            dataset_key,
            aligned,
            skip_columns=sla_skip,
            min_statistical_sample_rows=(
                _INCREMENTAL_STATISTICAL_SLA_MIN_ROWS
                if eval_opts.incremental_merge
                else 1
            ),
        )
        for v in sla_violations:
            degraded_parts.append(
                f"non_null_sla:{v.column}({v.observed_ratio:.1%}<{v.min_ratio:.0%})"
            )
            if self._store is not None:
                self._store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        trade_date=target_date,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="NON_NULL_SLA_BREACH",
                        reason=(
                            f"Column {v.column!r} non-null {v.observed_ratio:.2%}"
                            f" ({v.non_null_rows}/{v.evaluated_rows}) < SLA"
                            f" {v.min_ratio:.0%}"
                        ),
                        disposition="open",
                    )
                )
        return degraded_parts

    def _check_index_weight_sums(
        self,
        aligned: pl.DataFrame,
        *,
        target_date: date | None,
    ) -> list[tuple[str, date, float]]:
        """Flag index-date groups whose weight sum falls outside [0.95, 1.05]."""
        if not {"index_code", "obs_date", "weight"}.issubset(aligned.columns):
            return []
        grouped = aligned.group_by(["index_code", "obs_date"]).agg(
            pl.col("weight").sum().alias("_weight_sum")
        )
        bad = grouped.filter(
            pl.col("_weight_sum").is_null()
            | (pl.col("_weight_sum") < _INDEX_WEIGHT_SUM_MIN)
            | (pl.col("_weight_sum") > _INDEX_WEIGHT_SUM_MAX)
        )
        breaches: list[tuple[str, date, float]] = []
        for row in bad.iter_rows(named=True):
            idx_code = str(row["index_code"])
            obs_d = row["obs_date"]
            w_sum = float(row["_weight_sum"] or 0.0)
            breaches.append((idx_code, obs_d, w_sum))
            if self._store is not None:
                self._store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key="index_weights",
                        trade_date=obs_d if isinstance(obs_d, date) else target_date,
                        ts_code=idx_code,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="INDEX_WEIGHT_SUM_OUT_OF_RANGE",
                        reason=(
                            f"Index {idx_code} weight sum on {obs_d} is {w_sum:.4f}, "
                            f"outside [{_INDEX_WEIGHT_SUM_MIN:.2f}, "
                            f"{_INDEX_WEIGHT_SUM_MAX:.2f}]"
                        ),
                        disposition="open",
                    )
                )
        return breaches
