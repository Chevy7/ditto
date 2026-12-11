"""
Automated ETF classification rule engine built on ``etf_basic`` (Batch 1A-1 M4).

Replaces the legacy 12-ETF manual whitelist by deriving market-wide:
- ``etf_category`` (``broad_equity``, ``sector_theme``, ``dividend``, ``bond``,
  ``gold_commodity``, ``cross_border_qdii``, ``hk_connect``, ``money_market``)
- ``settlement_cycle`` (``0`` for bond/gold/cross-border/money-market/HK,
  ``1`` for A-share equity)
- ``limit_pct`` (``0.20`` for ChiNext/STAR/double-innovation ETFs, ``0.10`` default)
- ``nav_lag_days`` (``2`` conservative default for cross-border QDII, ``0`` domestic)
and filtering out non-ETF instruments such as LOFs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

import polars as pl

__all__ = [
    "DEFAULT_QDII_NAV_LAG_DAYS",
    "ETFCategory",
    "ETFRuleClassification",
    "classify_etf_record",
    "classify_etf_rules",
    "is_lof_instrument",
]

DEFAULT_QDII_NAV_LAG_DAYS: Final[int] = 2

type ETFCategory = Literal[
    "broad_equity",
    "sector_theme",
    "dividend",
    "bond",
    "gold_commodity",
    "cross_border_qdii",
    "hk_connect",
    "money_market",
]

_MONEY_MARKET_KEYWORDS = (
    "货币",
    "添益",
    "快线",
    "现金添益",
    "现金宝",
    "理财",
    "保证金",
    "银华日利",
)
_GOLD_EQUITY_EXCLUSIONS = ("黄金股", "黄金产业", "黄金采掘", "黄金矿")
_BOND_KEYWORDS = (
    "国债",
    "政金债",
    "城投债",
    "信用债",
    "可转债",
    "转债",
    "公司债",
    "债券",
    "短融",
    "利率债",
    "十年债",
    "五年债",
)
_GOLD_COMMODITY_KEYWORDS = (
    "黄金",
    "豆粕",
    "有色期货",
    "能源化工",
    "商品",
    "白银",
    "原油",
    "上海金",
    "AU99",
)
_QDII_KEYWORDS = (
    "QDII",
    "纳斯达克",
    "纳指",
    "标普",
    "道琼斯",
    "日经",
    "德国",
    "法国",
    "印度",
    "沙特",
    "东南亚",
    "海外",
    "美国",
    "亚太",
    "全球",
    "中概",
)
_HK_KEYWORDS = ("恒生", "港股", "香港", "H股", "红筹", "港科")
_DIVIDEND_KEYWORDS = ("红利", "高股息", "现金流")
_BROAD_KEYWORDS = (
    "沪深300",
    "中证500",
    "中证1000",
    "中证2000",
    "中证A50",
    "中证A500",
    "上证50",
    "上证180",
    "上证指数",
    "深证100",
    "深证成指",
    "创业板",
    "科创50",
    "科创100",
    "科创200",
    "双创50",
    "北证50",
    "MSCI中国",
    "富时A50",
    "央企",
)
_TWENTY_PCT_KEYWORDS = ("创业板", "科创", "双创")


@dataclass(frozen=True, slots=True)
class ETFRuleClassification:
    """Derived trading and NAV rules for a single ETF."""

    etf_category: ETFCategory
    settlement_cycle: Literal[0, 1]
    limit_pct: float
    nav_lag_days: int


def is_lof_instrument(
    *,
    ts_code: str,
    name: str,
    fund_type: str | None = None,
) -> bool:
    """Return True if an instrument record is an LOF or non-ETF fund."""
    upper_name = name.upper()
    upper_type = (fund_type or "").upper()
    if "LOF" in upper_name or upper_type == "LOF":
        return True
    if (
        upper_type
        and "ETF" not in upper_type
        and upper_type not in {"股票型", "债券型", "商品型", "货币型", "QDII"}
    ):
        return True
    return "ETF" not in upper_name and ts_code.startswith(("16", "50"))


def classify_etf_record(
    *,
    ts_code: str,
    name: str,
    index_name: str | None = None,
) -> ETFRuleClassification:
    """Derive category, T+0/T+1 settlement, limit_pct, and QDII NAV lag for one ETF."""
    combined = f"{name} {index_name or ''}".upper()

    if any(kw.upper() in combined for kw in _MONEY_MARKET_KEYWORDS):
        return ETFRuleClassification(
            etf_category="money_market",
            settlement_cycle=0,
            limit_pct=0.10,
            nav_lag_days=0,
        )

    if any(kw.upper() in combined for kw in _BOND_KEYWORDS):
        return ETFRuleClassification(
            etf_category="bond",
            settlement_cycle=0,
            limit_pct=0.10,
            nav_lag_days=0,
        )

    is_gold_equity = any(kw.upper() in combined for kw in _GOLD_EQUITY_EXCLUSIONS)
    if not is_gold_equity and any(
        kw.upper() in combined for kw in _GOLD_COMMODITY_KEYWORDS
    ):
        return ETFRuleClassification(
            etf_category="gold_commodity",
            settlement_cycle=0,
            limit_pct=0.10,
            nav_lag_days=0,
        )

    if any(kw.upper() in combined for kw in _QDII_KEYWORDS):
        return ETFRuleClassification(
            etf_category="cross_border_qdii",
            settlement_cycle=0,
            limit_pct=0.10,
            nav_lag_days=DEFAULT_QDII_NAV_LAG_DAYS,
        )

    if any(kw.upper() in combined for kw in _HK_KEYWORDS):
        return ETFRuleClassification(
            etf_category="hk_connect",
            settlement_cycle=0,
            limit_pct=0.10,
            nav_lag_days=0,
        )

    limit_pct = (
        0.20
        if (
            any(kw.upper() in combined for kw in _TWENTY_PCT_KEYWORDS)
            or ts_code.startswith("588")
        )
        else 0.10
    )

    if any(kw.upper() in combined for kw in _DIVIDEND_KEYWORDS):
        category: ETFCategory = "dividend"
    elif any(kw.upper() in combined for kw in _BROAD_KEYWORDS):
        category = "broad_equity"
    else:
        category = "sector_theme"

    return ETFRuleClassification(
        etf_category=category,
        settlement_cycle=1,
        limit_pct=limit_pct,
        nav_lag_days=0,
    )


def classify_etf_rules(etf_basic: pl.DataFrame) -> pl.DataFrame:
    """Filter LOFs and add etf_category, settlement_cycle, limit_pct, nav_lag_days."""
    if etf_basic.is_empty():
        return etf_basic.with_columns(
            pl.lit(None, dtype=pl.String).alias("etf_category"),
            pl.lit(None, dtype=pl.Int64).alias("settlement_cycle"),
            pl.lit(None, dtype=pl.Float64).alias("limit_pct"),
            pl.lit(None, dtype=pl.Int64).alias("nav_lag_days"),
        )

    has_fund_type = "fund_type" in etf_basic.columns
    has_index_name = "index_name" in etf_basic.columns

    keep_mask: list[bool] = []
    categories: list[str] = []
    cycles: list[int] = []
    limits: list[float] = []
    lags: list[int] = []
    for row in etf_basic.to_dicts():
        ts_code = str(row.get("ts_code") or "")
        name = str(row.get("name") or "")
        fund_type = (
            str(row["fund_type"]) if has_fund_type and row.get("fund_type") else None
        )
        index_name = (
            str(row["index_name"]) if has_index_name and row.get("index_name") else None
        )
        if is_lof_instrument(ts_code=ts_code, name=name, fund_type=fund_type):
            keep_mask.append(False)
            continue
        classified = classify_etf_record(
            ts_code=ts_code,
            name=name,
            index_name=index_name,
        )
        keep_mask.append(True)
        categories.append(classified.etf_category)
        cycles.append(classified.settlement_cycle)
        limits.append(classified.limit_pct)
        lags.append(classified.nav_lag_days)

    if not categories:
        return etf_basic.head(0).with_columns(
            pl.lit(None, dtype=pl.String).alias("etf_category"),
            pl.lit(None, dtype=pl.Int64).alias("settlement_cycle"),
            pl.lit(None, dtype=pl.Float64).alias("limit_pct"),
            pl.lit(None, dtype=pl.Int64).alias("nav_lag_days"),
        )

    return etf_basic.filter(pl.Series(keep_mask)).with_columns(
        pl.Series("etf_category", categories, dtype=pl.String),
        pl.Series("settlement_cycle", cycles, dtype=pl.Int64),
        pl.Series("limit_pct", limits, dtype=pl.Float64),
        pl.Series("nav_lag_days", lags, dtype=pl.Int64),
    )
