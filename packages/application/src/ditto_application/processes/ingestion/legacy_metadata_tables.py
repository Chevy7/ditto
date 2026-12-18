"""Retired v1 tables left behind in a pre-ADR 0021 workstation ``metadata.sqlite``."""

from typing import Final

__all__ = ["RETIRED_V1_TABLES"]

# v1 series moved to the Lake v2 Parquet tables by ADR 0021. Every name here has
# no SQL reference left in production code; tables still referenced (strategies,
# backtest runs, risk snapshots, lineage, the legacy ``instrument`` master, ...)
# stay out. ``industry_basic`` also stays out: the retained ``industry_mapping``
# still declares a foreign key onto it.
RETIRED_V1_TABLES: Final[tuple[str, ...]] = (
    "valuation_metrics",  # -> equity_daily_basic
    "margin_trading",  # -> smart_pledge_margin
    "pledge_ratio",  # -> smart_pledge_margin
    "index_weight",  # -> index_weights
    "balance_sheet",  # -> equity_financial_raw
    "income_statement",  # -> equity_financial_raw
    "cash_flow",  # -> equity_financial_raw
    "income_statement_receipts",
    "corporate_actions",  # -> ref_dividend
    "dividend",  # -> ref_dividend
    "fund_holder",
    "fund_report_evidence",  # report PDF blobs, retired with FundPortfolio
    "etf_reference_observation",  # -> fixture_meta/etf_reference.parquet
    "macro_indicators",  # -> macro_cn_macro / macro_us_fred / macro_fx_commodity
    "macro_indicator_data",
    "st_change_history",
)
