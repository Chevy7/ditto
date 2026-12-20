"""Read-only legacy DSL column alias normalization (local-217)."""

from __future__ import annotations

from typing import Final

__all__ = [
    "LEGACY_DSL_COLUMN_ALIASES",
    "normalize_dsl_column_name",
    "normalize_dsl_column_ref",
]

# Read-only compatibility map translating pre-local-217 DSL column references
# into canonical Data Lake v2 financial English names at parse/dependency time.
LEGACY_DSL_COLUMN_ALIASES: Final[dict[tuple[str, str], tuple[str, str]]] = {
    ("eq", "circ_mv"): ("eq", "float_market_cap"),
    ("eq", "log_circ_mv"): ("eq", "log_float_market_cap"),
    ("eq", "total_mv"): ("eq", "total_market_cap"),
    ("eq", "dv_ratio"): ("eq", "dividend_yield"),
    ("eq", "dv_ttm"): ("eq", "dividend_yield_ttm"),
    ("eq", "turnover_rate_f"): ("eq", "free_float_turnover_rate"),
    ("eq", "total_share"): ("eq", "total_shares"),
    ("eq", "float_share"): ("eq", "float_shares"),
    ("eq", "free_share"): ("eq", "free_float_shares"),
    ("eq", "his_low"): ("eq", "hist_low_price"),
    ("eq", "his_high"): ("eq", "hist_high_price"),
    ("eq", "cost_5pct"): ("eq", "chip_cost_p05"),
    ("eq", "cost_15pct"): ("eq", "chip_cost_p15"),
    ("eq", "cost_50pct"): ("eq", "chip_cost_p50"),
    ("eq", "cost_85pct"): ("eq", "chip_cost_p85"),
    ("eq", "cost_95pct"): ("eq", "chip_cost_p95"),
    ("eq", "weight_avg"): ("eq", "weighted_avg_cost"),
    ("eq", "fd_amount"): ("eq", "seal_order_amount"),
    ("eq", "limit_amount"): ("eq", "limit_turnover_amount"),
    ("eq", "up_stat"): ("eq", "limit_streak_stat"),
    ("fin", "profit_dedt_q"): ("fin", "deducted_net_profit_q"),
    ("fin", "profit_dedt_ttm"): ("fin", "deducted_net_profit_ttm"),
    ("fin", "profit_dedt_yoy_q"): ("fin", "deducted_net_profit_yoy_q"),
    ("fin", "total_liab"): ("fin", "total_liabilities"),
    ("fin", "total_equity"): ("fin", "parent_equity"),
    ("fin", "total_hldr_eqy_exc_min_int"): ("fin", "parent_equity"),
    ("fin", "ocfps"): ("fin", "ocf_per_share"),
    ("etf", "fund_share"): ("etf", "fund_shares"),
    ("etf", "fund_adj"): ("etf", "adj_factor"),
    ("etf", "limit_pct"): ("etf", "price_limit_rate"),
}


def normalize_dsl_column_ref(dataset: str, column: str) -> tuple[str, str]:
    """Normalize a ``(dataset, column)`` DSL reference to its canonical target."""
    return LEGACY_DSL_COLUMN_ALIASES.get((dataset, column), (dataset, column))


def normalize_dsl_column_name(column_name: str) -> str:
    """Normalize a dotted ``dataset.column`` name (or pass bare names through)."""
    trimmed = column_name.strip()
    if "." not in trimmed:
        return trimmed
    dataset, column = trimmed.split(".", maxsplit=1)
    norm_ds, norm_col = normalize_dsl_column_ref(dataset, column)
    return f"{norm_ds}.{norm_col}"
