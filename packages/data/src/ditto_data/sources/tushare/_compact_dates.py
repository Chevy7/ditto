"""Tushare YYYYMMDD 紧凑日期格式转换."""

from __future__ import annotations


def to_compact_date(trade_date: str) -> str:
    """Convert YYYY-MM-DD to YYYYMMDD for Tushare APIs."""
    return trade_date.replace("-", "")
