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

from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.errors.persistence import ValidationError
from ditto_data.lake.corporate_events import filter_implemented_etf_dividends
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.schemas import validate_and_align_frame
from ditto_data.quality.adj_quarantine import (
    AdjJumpAnomaly,
    quarantine_adj_factor_jumps,
)
from ditto_data.quality.checkers.business import BusinessChecker
from ditto_data.quality.protocols import ReferenceCodeLookupProtocol
from ditto_data.quality.quality_types import DQIssue

__all__ = [
    "EXPECTED_NON_NULL_SLAS",
    "LAKE_DQ_RULE_FILES",
    "ColumnNonNullSla",
    "CompanionCoverageBreach",
    "CompanionCoverageDeficitError",
    "LakeDQEvaluationOptions",
    "LakeDQGateError",
    "LakeDQGateOutcome",
    "LakeDQGateService",
    "NonNullSlaViolation",
    "evaluate_companion_join_coverage",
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


def _margin_detail_rows(df: pl.DataFrame) -> pl.DataFrame:
    """Exclude pure ``margin_secs`` eligibility-only rows without hiding corruption."""
    if "is_margin_eligible" not in df.columns:
        return df
    is_pure_eligibility_only = pl.col("is_margin_eligible").fill_null(False)
    for col_name in (
        "margin_buy_balance",
        "margin_buy_amount",
        "margin_repay_amount",
        "short_sell_balance",
        "short_sell_volume",
        "short_sell_balance_shares",
        "total_margin_short_balance",
    ):
        if col_name in df.columns:
            is_pure_eligibility_only = (
                is_pure_eligibility_only & pl.col(col_name).is_null()
            )
    return df.filter(~is_pure_eligibility_only)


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
    if "period_end_date" not in df.columns or df.is_empty():
        return df
    counts_df = (
        df.select(pl.col("period_end_date").dt.year().alias("_yr"))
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
        return df.filter(pl.col("period_end_date").dt.year().is_in(post_warmup_years))
    return df


def _col_eq(col: str, value: str) -> Callable[[pl.DataFrame], pl.DataFrame]:
    def _filt(df: pl.DataFrame) -> pl.DataFrame:
        if col not in df.columns:
            return df.head(0)
        return df.filter(pl.col(col) == value)

    return _filt


EXPECTED_NON_NULL_SLAS: Final[dict[str, tuple[ColumnNonNullSla, ...]]] = {
    "eq_bar_daily": (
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
    ),
    "eq_valuation_daily": (
        ColumnNonNullSla("total_market_cap", 0.99),
        ColumnNonNullSla("float_market_cap", 0.99),
        ColumnNonNullSla("free_float_turnover_rate", 0.99),
    ),
    "eq_moneyflow_daily": (
        ColumnNonNullSla("net_amount", 0.99),
        ColumnNonNullSla("net_amount_rate", 0.99),
    ),
    "eq_chip_distribution_daily": (
        ColumnNonNullSla("winner_rate", 0.99),
        ColumnNonNullSla("chip_cost_p50", 0.99),
        ColumnNonNullSla("weighted_avg_cost", 0.99),
    ),
    "fin_statement_vintages": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("total_revenue", 0.98, _eq_stmt("income")),
        ColumnNonNullSla("net_profit_parent", 0.98, _eq_stmt("income")),
        ColumnNonNullSla("total_assets", 0.98, _eq_stmt("balance")),
        ColumnNonNullSla("parent_equity", 0.98, _eq_stmt("balance")),
        ColumnNonNullSla("operating_cash_flow", 0.95, _eq_stmt("cashflow")),
    ),
    "fin_metric_vintages": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla(
            "revenue_ttm", 0.85, _post_warmup_ttm_rows, "post-warmup revenue_ttm"
        ),
        ColumnNonNullSla(
            "net_profit_ttm", 0.85, _post_warmup_ttm_rows, "post-warmup net_profit_ttm"
        ),
    ),
    "fin_earnings_events": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("event_key", 1.0),
        ColumnNonNullSla("net_profit_yoy_min", 0.90, _col_eq("event_type", "forecast")),
        ColumnNonNullSla("net_profit_yoy_max", 0.90, _col_eq("event_type", "forecast")),
    ),
    "eq_limit_hit_daily": (
        ColumnNonNullSla("limit_type", 1.0),
        ColumnNonNullSla(
            "seal_order_amount",
            0.95,
            lambda df: (
                _col_eq("limit_type", "U")(df)
                if "seal_order_amount" in df.columns
                else df.head(0)
            ),
            "limit-up seal_order_amount",
        ),
    ),
    "eq_dragon_tiger_seat_daily": (
        ColumnNonNullSla("side", 1.0),
        ColumnNonNullSla("seat_name", 1.0),
        ColumnNonNullSla("net_buy_amount", 0.99),
    ),
    "idx_sector_moneyflow_daily": (
        ColumnNonNullSla("taxonomy", 1.0),
        ColumnNonNullSla("net_amount", 0.99),
        ColumnNonNullSla("change_rate", 0.99),
    ),
    "eq_margin_daily": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("margin_buy_balance", 0.99, _margin_detail_rows),
        ColumnNonNullSla("margin_buy_amount", 0.99, _margin_detail_rows),
    ),
    "corp_equity_pledge_weekly": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("pledge_ratio", 0.99),
    ),
    "corp_share_unlock_events": (
        ColumnNonNullSla("ann_date", 0.99),
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("unlock_date", 0.99),
        ColumnNonNullSla("unlock_shares", 0.99),
    ),
    "corp_repurchase_events": (
        ColumnNonNullSla("ann_date", 1.0),
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("event_key", 1.0),
        ColumnNonNullSla("stage", 1.0),
    ),
    "corp_holder_count_events": (
        ColumnNonNullSla("ann_date", 1.0),
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("record_date", 1.0),
        ColumnNonNullSla("holder_count", 1.0),
    ),
    "corp_insider_trade_events": (
        ColumnNonNullSla("ann_date", 1.0),
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("holder_name", 1.0),
        ColumnNonNullSla("trade_direction", 1.0),
        ColumnNonNullSla("close_date", 1.0),
        ColumnNonNullSla("change_shares", 0.95),
    ),
    "corp_dividend_events": (
        ColumnNonNullSla("ann_date", 1.0),
        ColumnNonNullSla("available_date", 1.0),
    ),
    "etf_bar_daily": (
        ColumnNonNullSla("close", 0.995, _active_etf_rows),
        ColumnNonNullSla("adj_factor", 0.995, _active_etf_rows),
        ColumnNonNullSla("up_limit", 0.995, _active_etf_rows),
        ColumnNonNullSla("down_limit", 0.995, _active_etf_rows),
        ColumnNonNullSla("limit_source", 0.995, _active_etf_rows),
    ),
    "etf_nav_daily": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("unit_nav", 0.90),
    ),
    "etf_dividend_events": (
        ColumnNonNullSla("ann_date", 0.95),
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla(
            "ex_date",
            0.95,
            filter_implemented_etf_dividends,
            "implemented etf_dividend_events ex_date (proposals allow null ex_date)",
        ),
        ColumnNonNullSla("cash_div_per_unit", 0.95),
    ),
    "idx_bar_daily": (ColumnNonNullSla("close", 0.999),),
    "idx_global_bar_daily": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("close", 0.999),
    ),
    "idx_constituent_weight_monthly": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("weight", 1.0),
    ),
    "idx_valuation_daily": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("pb", 0.98),
    ),
    "rate_cn_yield_daily": (ColumnNonNullSla("yield_rate", 1.0),),
    "rate_exchange_repo_daily": (
        ColumnNonNullSla("close_rate", 0.99),
        ColumnNonNullSla("weighted_avg_rate", 0.99),
    ),
    "cb_bar_daily": (
        ColumnNonNullSla("close", 0.99),
        ColumnNonNullSla("conversion_value", 0.95),
    ),
    "rate_us_yield_daily": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("yield_rate", 1.0),
    ),
    "fx_bar_daily": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("close", 1.0),
    ),
    "commodity_spot_bar_daily": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("close", 1.0),
    ),
    "crypto_bar_daily": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("close", 1.0),
    ),
    "fut_global_bar_daily": (
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("close", 1.0),
    ),
    "fut_cn_bar_daily": (
        ColumnNonNullSla("close", 0.999),
        ColumnNonNullSla("settle", 0.99),
    ),
    "macro_us_indicator_vintages": (
        ColumnNonNullSla("obs_date", 1.0),
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("realtime_start", 1.0),
    ),
    "macro_cn_indicator_vintages": (
        ColumnNonNullSla("obs_date", 1.0),
        ColumnNonNullSla("available_date", 1.0),
        ColumnNonNullSla("value", 1.0),
    ),
    "ref_industry_intervals": (
        ColumnNonNullSla("taxonomy", 1.0),
        ColumnNonNullSla("l1_code", 1.0),
        ColumnNonNullSla("effective_from", 1.0),
        ColumnNonNullSla("effective_to", 1.0),
        ColumnNonNullSla("available_date", 1.0),
    ),
    "ref_security_status_intervals": (
        ColumnNonNullSla("is_st", 1.0),
        ColumnNonNullSla("effective_from", 1.0),
        ColumnNonNullSla("effective_to", 1.0),
        ColumnNonNullSla("available_date", 1.0),
    ),
    "ref_margin_eligibility_intervals": (
        ColumnNonNullSla("is_margin_buy_eligible", 1.0),
        ColumnNonNullSla("effective_from", 1.0),
        ColumnNonNullSla("effective_to", 1.0),
        ColumnNonNullSla("available_date", 1.0),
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
    "eq_bar_daily": "stock_daily.yml",
    "eq_valuation_daily": "valuation_metrics.yml",
    "eq_moneyflow_daily": "moneyflow.yml",
    "eq_chip_distribution_daily": "cyq_perf.yml",
    "etf_bar_daily": "etf_daily.yml",
    "etf_nav_daily": "etf_nav.yml",
    "idx_bar_daily": "index_daily.yml",
    "idx_global_bar_daily": "index_daily.yml",
    "idx_valuation_daily": "index_valuation.yml",
    "idx_constituent_weight_monthly": "index_weight.yml",
    "fx_bar_daily": "fx_daily.yml",
    "commodity_spot_bar_daily": "commodity_daily.yml",
    "crypto_bar_daily": "crypto_daily.yml",
    "fut_global_bar_daily": "futures_daily.yml",
    "fut_cn_bar_daily": "futures_daily.yml",
    "macro_us_indicator_vintages": "macro_indicators.yml",
    "macro_cn_indicator_vintages": "macro_indicators.yml",
    "eq_limit_hit_daily": "limit_list.yml",
    "eq_dragon_tiger_seat_daily": "top_inst.yml",
    "corp_equity_pledge_weekly": "pledge_ratio.yml",
    "corp_dividend_events": "dividend.yml",
}

_INDEX_WEIGHT_SUM_MIN: Final[float] = 0.95
_INDEX_WEIGHT_SUM_MAX: Final[float] = 1.05
_ETF_NAV_QDII_MATURITY_LAG_DAYS: Final[int] = 2


def _find_default_dq_rules_dir() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "config" / "default" / "dq_rules"
        if candidate.is_dir():
            return candidate
    return None


class LakeDQGateError(ValidationError):
    """Raised when L1_REJECT_WRITE aborts a Lake v2 partition commit."""

    def __init__(self, dataset_key: str, reason: str) -> None:
        self.dataset_key = dataset_key
        self.reason = reason
        super().__init__(f"L1_REJECT_WRITE for {dataset_key!r}: {reason}")


@dataclass(frozen=True, slots=True)
class CompanionCoverageBreach:
    """Observed cross-table join-coverage shortfall against companion anchor."""

    dataset_key: str
    anchor_dataset_key: str
    trade_date: date
    matched_count: int
    anchor_count: int
    observed_ratio: float
    min_ratio: float


class CompanionCoverageDeficitError(LakeDQGateError):
    """Raised when a companion table covers fewer active anchor IDs than required."""

    def __init__(self, breach: CompanionCoverageBreach) -> None:
        self.breach = breach
        reason = (
            f"COMPANION_COVERAGE_DEFICIT vs {breach.anchor_dataset_key} on "
            f"{breach.trade_date.isoformat()}: "
            f"{breach.matched_count}/{breach.anchor_count} "
            f"({breach.observed_ratio:.2%} < {breach.min_ratio:.1%})"
        )
        super().__init__(breach.dataset_key, reason)


def evaluate_companion_join_coverage(
    dataset_key: str,
    frame: pl.DataFrame,
    anchor_frame: pl.DataFrame | None,
    *,
    target_date: date | None = None,
) -> list[CompanionCoverageBreach]:
    """
    Verify companion-table ID overlap against active rows of its anchor table.

    - ``eq_valuation_daily`` vs ``eq_bar_daily`` (active equity rows): >= 99%
    - ``etf_nav_daily`` vs ``etf_bar_daily`` (``volume > 0``): >= 98%
    """
    spec = LAKE_DATASET_SPECS.get(dataset_key)
    if (
        spec is None
        or spec.companion_coverage_anchor is None
        or anchor_frame is None
        or anchor_frame.is_empty()
        or frame.is_empty()
        or not {"instrument_id", "trade_date"}.issubset(frame.columns)
        or not {"instrument_id", "trade_date"}.issubset(anchor_frame.columns)
    ):
        return []

    anchor_key, min_ratio = spec.companion_coverage_anchor
    normalized_frame = (
        frame.with_columns(pl.col("trade_date").str.to_date(strict=False))
        if frame.schema.get("trade_date") == pl.String
        else frame
    )
    normalized_anchor = (
        anchor_frame.with_columns(pl.col("trade_date").str.to_date(strict=False))
        if anchor_frame.schema.get("trade_date") == pl.String
        else anchor_frame
    )
    if anchor_key == "eq_bar_daily":
        active_anchor = _active_equity_rows(normalized_anchor)
    elif anchor_key == "etf_bar_daily":
        active_anchor = _active_etf_rows(normalized_anchor)
    else:
        active_anchor = normalized_anchor
    if active_anchor.is_empty():
        return []

    frame_dates = {
        d
        for d in normalized_frame.get_column("trade_date")
        .drop_nulls()
        .unique()
        .to_list()
        if isinstance(d, date)
    }
    anchor_dates = {
        d
        for d in active_anchor.get_column("trade_date").drop_nulls().unique().to_list()
        if isinstance(d, date)
    }
    eval_dates = sorted(frame_dates & anchor_dates)
    if not eval_dates and target_date is not None and target_date in anchor_dates:
        eval_dates = [target_date]

    # etf_nav_daily multi-day wave3/wave4 lookback batches include immature T / T-1
    # dates where QDII ETFs (nav_lag_days=2) have not yet published NAV. Enforce the
    # 98% gate strictly on matured sessions (<= target_date - 2d) for multi-day batches
    # while always evaluating single-day frames directly.
    if (
        dataset_key == "etf_nav_daily"
        and len(eval_dates) > 1
        and target_date is not None
    ):
        matured = [
            d
            for d in eval_dates
            if (target_date - d).days >= _ETF_NAV_QDII_MATURITY_LAG_DAYS
        ]
        eval_dates = matured

    breaches: list[CompanionCoverageBreach] = []
    for eval_day in eval_dates:
        anchor_ids = {
            int(iid)
            for iid in active_anchor.filter(pl.col("trade_date") == eval_day)
            .get_column("instrument_id")
            .drop_nulls()
            .unique()
            .to_list()
        }
        if not anchor_ids:
            continue
        comp_ids = {
            int(iid)
            for iid in normalized_frame.filter(pl.col("trade_date") == eval_day)
            .get_column("instrument_id")
            .drop_nulls()
            .unique()
            .to_list()
        }
        matched = len(comp_ids & anchor_ids)
        ratio = matched / float(len(anchor_ids))
        if ratio + 1e-12 < min_ratio:
            breaches.append(
                CompanionCoverageBreach(
                    dataset_key=dataset_key,
                    anchor_dataset_key=anchor_key,
                    trade_date=eval_day,
                    matched_count=matched,
                    anchor_count=len(anchor_ids),
                    observed_ratio=ratio,
                    min_ratio=min_ratio,
                )
            )
    return breaches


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

    source: str = "tushare"
    source_degraded_reason: str | None = None
    incremental_merge: bool = False
    companion_anchor_frame: pl.DataFrame | None = None


class LakeDQGateService:
    """Evaluate L1/L2/L3 DQ rules before atomic Tier 1 Parquet commits."""

    def __init__(
        self,
        *,
        catalog_store: LakeCatalogStore | None = None,
        reference_store: ReferenceCodeLookupProtocol | None = None,
        business_checker: BusinessChecker | None = None,
        rules_dir: Path | None = None,
        refetch_instrument: Callable[[str], pl.DataFrame] | None = None,
        etf_refetch_instrument: Callable[[str], pl.DataFrame] | None = None,
    ) -> None:
        self._store = catalog_store
        self._reference_store = reference_store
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
        if dataset_key == "eq_bar_daily" and "is_suspended" in aligned.columns:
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

        eval_opts = options or LakeDQEvaluationOptions()
        # L1: Companion join-coverage gate (fail closed -> COMPANION_COVERAGE_DEFICIT)
        if eval_opts.companion_anchor_frame is not None:
            coverage_breaches = evaluate_companion_join_coverage(
                dataset_key,
                aligned,
                eval_opts.companion_anchor_frame,
                target_date=target_date,
            )
            if coverage_breaches:
                first_breach = coverage_breaches[0]
                err = CompanionCoverageDeficitError(first_breach)
                if self._store is not None:
                    self._store.record_dq_anomaly(
                        DQAnomalyInput(
                            dataset_key=dataset_key,
                            trade_date=first_breach.trade_date,
                            severity="L1_REJECT_WRITE",
                            rule_code="COMPANION_COVERAGE_DEFICIT",
                            reason=err.reason,
                            disposition="open",
                        )
                    )
                raise err
        # L2: Row-level quarantine for unexplained adj_factor / fund_adj jumps.
        # Emergency fallback raw OHLCV bars (``fuyao_fallback``) intentionally
        # carry ``adj_factor=None`` / ``adj_status="MISSING"`` as L3 degraded
        # market bars and must NOT be hidden as ``SUSPECT_JUMP``.
        quarantined: tuple[AdjJumpAnomaly, ...] = ()
        is_fuyao_equity = (
            dataset_key == "eq_bar_daily"
            and not aligned.is_empty()
            and (
                eval_opts.source == "fuyao_fallback"
                or (
                    "source" in frame.columns
                    and bool((frame["source"] == "fuyao_fallback").all())
                )
                or (
                    "adj_status" in aligned.columns
                    and bool((aligned["adj_status"] == "MISSING").all())
                    and eval_opts.source_degraded_reason is not None
                    and "fuyao" in eval_opts.source_degraded_reason.lower()
                )
            )
        )
        if dataset_key in {"eq_bar_daily", "etf_bar_daily"} and not is_fuyao_equity:
            effective_refetch = (
                self._refetch_instrument
                if dataset_key == "eq_bar_daily"
                else self._etf_refetch_instrument
            )
            q_result = quarantine_adj_factor_jumps(
                aligned,
                dataset_key=dataset_key,
                prior_frame=prior_frame,
                dividend_ex_dates=dividend_ex_dates,
                refetch_instrument=effective_refetch,
                catalog_store=self._store,
                reference_store=self._reference_store,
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
            eval_opts=eval_opts,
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
        if dataset_key == "idx_constituent_weight_monthly" and not aligned.is_empty():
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
        key_col = (
            "index_instrument_id"
            if "index_instrument_id" in aligned.columns
            else "index_code"
        )
        if not {key_col, "obs_date", "weight"}.issubset(aligned.columns):
            return []
        grouped = aligned.group_by([key_col, "obs_date"]).agg(
            pl.col("weight").sum().alias("_weight_sum")
        )
        bad = grouped.filter(
            pl.col("_weight_sum").is_null()
            | (pl.col("_weight_sum") < _INDEX_WEIGHT_SUM_MIN)
            | (pl.col("_weight_sum") > _INDEX_WEIGHT_SUM_MAX)
        )
        breaches: list[tuple[str, date, float]] = []
        for row in bad.iter_rows(named=True):
            idx_code = str(row[key_col])
            obs_d = row["obs_date"]
            w_sum = float(row["_weight_sum"] or 0.0)
            breaches.append((idx_code, obs_d, w_sum))
            if self._store is not None:
                self._store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key="idx_constituent_weight_monthly",
                        trade_date=obs_d if isinstance(obs_d, date) else target_date,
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
