"""
日历年度表现派生 — 从已保存的运行产物按年汇总，读取时计算、不落盘.

输入全部来自既有报告读取路径的同一真相：
- ``nav.parquet`` 的 (trade_date, nav) 逐会话行；
- 报告 JSON 中已保存的 ``fee_statement.fills``（逐笔实际费用账单）；
- 报告 JSON 中已保存的 ``initial_cash``（首年收益锚点）。

本模块是应用层的唯一年度汇总实现：Web 不重算任何财务规则，
表、CSV 与 JSON 导出消费同一派生结果（同值保证）。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["derive_yearly_performance"]

# ISO 日历日 YYYY-MM-DD 的最小长度；更短的行视为日期事实缺失。
_ISO_DAY_LENGTH = 10


def _iso_day(value: object) -> str:
    """归一化日期事实（date/str 均可能来自 parquet 或 JSON）."""
    text = str(value)
    return text[:10]


def derive_yearly_performance(
    nav_rows: Sequence[Mapping[str, Any]],
    fee_fills: Sequence[Mapping[str, Any]] | None,
    initial_cash: float | None = None,
) -> list[dict[str, float | int]]:
    """
    按日历年度派生表现行；无净值行时返回空列表.

    年度收益按基金年报口径锚定：首年锚定报告 ``initial_cash``（初始净值单位），
    其后各年锚定上一年最后一个净值点，使逐年收益连乘等于全程总收益，
    不丢每个年度首个会话的盈亏。``initial_cash`` 缺失或非正时（旧报告），
    首年回落到年内首个净值点。

    每行字段：
    - ``year``：交易日历年份；
    - ``start_nav``：该年收益锚点（首年为 ``initial_cash`` 或年内首个净值，
      其后为上一年最后净值点）；``end_nav`` 为该年最后一个净值点；
    - ``period_return_pct``：``(end/锚点 - 1) * 100``；
    - ``max_drawdown_pct``：年内滚动峰值（起点为年内首个净值）下的
      最深回撤百分比（<= 0）；
    - ``trade_count``：费用账单中该年成交笔数（账单缺失时为 0）；
    - ``total_fees``：该年 ``total_fee`` 合计（元，保留两位）。
    """
    fills = fee_fills or []
    rows_by_year: dict[int, list[tuple[str, float]]] = {}
    for row in nav_rows:
        day = _iso_day(row.get("trade_date"))
        nav = row.get("nav")
        if len(day) < _ISO_DAY_LENGTH or day[:4] == "null" or nav is None:
            continue
        rows_by_year.setdefault(int(day[:4]), []).append((day, float(nav)))
    if not rows_by_year:
        return []
    fill_count: dict[int, int] = {}
    fill_fees: dict[int, float] = {}
    for fill in fills:
        day = _iso_day(fill.get("trade_date"))
        fee = fill.get("total_fee")
        if len(day) < _ISO_DAY_LENGTH or day[:4] == "null" or fee is None:
            continue
        year = int(day[:4])
        fill_count[year] = fill_count.get(year, 0) + 1
        fill_fees[year] = fill_fees.get(year, 0.0) + float(fee)
    results: list[dict[str, float | int]] = []
    prior_year_close: float | None = None
    for year in sorted(rows_by_year):
        # parquet 读取保持行序；仍按日期排序保证确定性行序。
        points = sorted(rows_by_year[year], key=lambda item: item[0])
        year_open = points[0][1]
        end_nav = points[-1][1]
        if prior_year_close is None:
            # 首年锚定报告 initial_cash；缺失/非正时回落年内首个净值（旧口径）。
            anchor = (
                float(initial_cash)
                if initial_cash is not None
                and math.isfinite(initial_cash)
                and initial_cash > 0
                else year_open
            )
        else:
            # 其后各年锚定上一年收盘：逐年收益连乘等于总收益。
            anchor = prior_year_close
        prior_year_close = end_nav
        peak = year_open
        max_drawdown = 0.0
        for _, nav in points:
            peak = max(peak, nav)
            if peak > 0:
                max_drawdown = min(max_drawdown, nav / peak - 1.0)
        results.append(
            {
                "year": year,
                "start_nav": round(anchor, 6),
                "end_nav": round(end_nav, 6),
                "period_return_pct": round((end_nav / anchor - 1.0) * 100.0, 6)
                if anchor != 0
                else 0.0,
                "max_drawdown_pct": round(max_drawdown * 100.0, 6),
                "trade_count": fill_count.get(year, 0),
                "total_fees": round(fill_fees.get(year, 0.0), 2),
            }
        )
    return results
