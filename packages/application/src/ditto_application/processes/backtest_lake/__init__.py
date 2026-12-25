"""Data Layer v2 QueryClock market adapter & rule builders for Track 2 backtests."""

from __future__ import annotations

from ditto_application.processes.backtest_lake.lake_market_adapter import (
    LakeBacktestDataProvider,
    financial_knowledge_clock,
)
from ditto_application.processes.backtest_lake.lake_rules_and_actions import (
    FULL_MARKET_UNIVERSES,
    LakeBacktestMarketPort,
    ShareConversionsSourceMeta,
    assert_lake_version_usable,
    attach_ordinary_rule_descriptions,
    build_lake_etf_instrument_rules,
    build_lake_instrument_rules,
    build_lake_market_transform,
    build_lake_mixed_instrument_rules,
    load_lake_announced_halts,
    load_lake_cash_dividends,
    load_lake_etf_reference,
    load_lake_etf_share_conversions,
    load_lake_stock_status,
    ordinary_rule_description,
    resolve_lake_benchmark,
    resolve_lake_roster,
)

__all__ = [
    "FULL_MARKET_UNIVERSES",
    "LakeBacktestDataProvider",
    "LakeBacktestMarketPort",
    "ShareConversionsSourceMeta",
    "assert_lake_version_usable",
    "attach_ordinary_rule_descriptions",
    "build_lake_etf_instrument_rules",
    "build_lake_instrument_rules",
    "build_lake_market_transform",
    "build_lake_mixed_instrument_rules",
    "financial_knowledge_clock",
    "load_lake_announced_halts",
    "load_lake_cash_dividends",
    "load_lake_etf_reference",
    "load_lake_etf_share_conversions",
    "load_lake_stock_status",
    "ordinary_rule_description",
    "resolve_lake_benchmark",
    "resolve_lake_roster",
]
