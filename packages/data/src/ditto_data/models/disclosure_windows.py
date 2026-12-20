"""Report-period request windows for market-wide disclosure ingestion."""

from datetime import date

# ponytail: 8 季度窗口覆盖正常披露滞后与常见更正；实测极端更正可滞后
# 9 年（2016 年报 2025 年更正），超出窗口的老期更正不在增量可见范围，
# 需扩大窗口或按 period 全量重建。
DISCLOSURE_PERIOD_WINDOW = 8
_QUARTER_END_DAY = {3: 31, 6: 30, 9: 30, 12: 31}


def recent_quarter_ends(
    trade_date: str,
    count: int = DISCLOSURE_PERIOD_WINDOW,
) -> list[str]:
    """Trailing quarter-end periods (compact dates) at or before trade_date."""
    d = date.fromisoformat(trade_date)
    year, quarter_idx = d.year, (d.month - 1) // 3 - 1  # 最近已完结季度
    if quarter_idx < 0:  # 当季首月仍处上一年 Q4 之后
        year, quarter_idx = d.year - 1, 3
    ends: list[str] = []
    for _ in range(count):
        end_month = quarter_idx * 3 + 3  # 季度末月 3/6/9/12
        quarter_end = date(year, end_month, _QUARTER_END_DAY[end_month])
        ends.append(quarter_end.strftime("%Y%m%d"))
        quarter_idx -= 1
        if quarter_idx < 0:
            year -= 1
            quarter_idx = 3
    return ends


def max_quarters_in_range(start_date: str, end_date: str) -> int:
    """
    报告期窗口大小：区间覆盖的季度数 + 2（两端边界季度）.

    区间起点前的季末报告期可能仍在区间内晚披露（correctness review
    #9：-s 2025-12-01 -e 2026-01-31 需覆盖 20250930 期的区间内更正），
    两端各留一个边界季度。
    """
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    quarters = (end.year - start.year) * 4 + (end.month - start.month) // 3
    return max(quarters + 2, 2)
