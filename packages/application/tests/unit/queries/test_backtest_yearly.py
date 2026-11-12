"""年度表现派生的手算样例测试 — derive_yearly_performance."""

from __future__ import annotations

from datetime import date

import pytest
from ditto_application.queries.backtest_yearly import derive_yearly_performance


def _nav(day: str, nav: float) -> dict[str, object]:
    return {"trade_date": date.fromisoformat(day), "nav": nav}


def _fill(day: str, fee: float) -> dict[str, object]:
    return {"trade_date": day, "total_fee": fee}


class TestDeriveYearlyPerformance:
    """手算小样本：两年净值 + 跨年费用账单."""

    def test_hand_computed_two_year_sample(self) -> None:
        rows = derive_yearly_performance(
            [
                _nav("2014-01-02", 1.0),
                _nav("2014-06-30", 1.2),
                _nav("2014-12-31", 1.1),
                _nav("2015-01-05", 1.05),
                _nav("2015-12-31", 1.26),
            ],
            [
                _fill("2014-03-10", 5.0),
                _fill("2014-11-20", 7.5),
                _fill("2015-02-02", 5.0),
            ],
            initial_cash=1.0,
        )
        assert rows == [
            {
                "year": 2014,
                "start_nav": 1.0,
                "end_nav": 1.1,
                # (1.1/1.0 - 1)*100
                "period_return_pct": 10.0,
                # 年内峰值 1.2 起算：1.1/1.2 - 1 = -1/12
                "max_drawdown_pct": round((-1 / 12) * 100, 6),
                "trade_count": 2,
                "total_fees": 12.5,
            },
            {
                # 锚点上一年收盘 1.1（跨年首会话 1.05 的盈亏计入 2015）
                "year": 2015,
                "start_nav": 1.1,
                "end_nav": 1.26,
                # (1.26/1.1 - 1)*100 = 14.545454...
                "period_return_pct": round((1.26 / 1.1 - 1.0) * 100.0, 6),
                # 年内起点 1.05 即峰值，之后持续上行 → 无回撤
                "max_drawdown_pct": 0.0,
                "trade_count": 1,
                "total_fees": 5.0,
            },
        ]

    def test_yearly_returns_chain_to_total_return(self) -> None:
        """年度收益连乘等于总收益：首年锚定 initial_cash，其后锚定上年收盘."""
        rows = derive_yearly_performance(
            [
                _nav("2014-01-02", 1.1),
                _nav("2014-12-31", 1.1),
                _nav("2015-01-05", 1.155),
                _nav("2015-12-31", 1.155),
                _nav("2016-01-04", 0.924),
                _nav("2016-12-30", 0.924),
            ],
            None,
            initial_cash=1.0,
        )
        assert [row["period_return_pct"] for row in rows] == [10.0, 5.0, -20.0]
        chained = 1.0
        for row in rows:
            chained *= 1.0 + row["period_return_pct"] / 100.0
        assert chained == pytest.approx(0.924, abs=1e-9)

    def test_first_year_falls_back_to_year_open_without_initial_cash(self) -> None:
        """旧报告缺 initial_cash：首年回落年内首个净值，其后仍锚定上年收盘."""
        rows = derive_yearly_performance(
            [
                _nav("2014-01-02", 1.0),
                _nav("2014-12-31", 1.1),
                _nav("2015-12-31", 1.155),
            ],
            None,
        )
        assert rows[0]["start_nav"] == 1.0
        assert rows[0]["period_return_pct"] == 10.0
        assert rows[1]["start_nav"] == 1.1
        assert rows[1]["period_return_pct"] == 5.0

    def test_drawdown_peak_resets_each_year(self) -> None:
        """回撤峰值按年重置：跨年下跌不把上年末回撤带进新年."""
        rows = derive_yearly_performance(
            [
                _nav("2016-12-30", 2.0),
                _nav("2017-01-03", 1.0),
                _nav("2017-06-30", 1.4),
            ],
            None,
        )
        assert len(rows) == 2
        # 2017 年内：峰值 1.0（起点）→ 全程 >= 1.0 → 年内最大回撤为 0。
        assert rows[1]["max_drawdown_pct"] == 0.0
        # 收益锚定上一年收盘 2.0：(1.4/2.0 - 1)*100 = -30
        assert rows[1]["period_return_pct"] == -30.0

    def test_fills_outside_nav_years_are_dropped(self) -> None:
        """费用账单的年份必须有净值行才出现；单独的账单年份不造行."""
        rows = derive_yearly_performance(
            [_nav("2014-01-02", 1.0)],
            [_fill("2016-01-04", 5.0)],
        )
        assert [row["year"] for row in rows] == [2014]
        assert rows[0]["trade_count"] == 0
        assert rows[0]["total_fees"] == 0.0

    def test_empty_and_malformed_inputs(self) -> None:
        assert derive_yearly_performance([], None) == []
        assert derive_yearly_performance([], [_fill("2014-01-02", 1.0)]) == []
        # 缺日期或缺净值的行被忽略，不让单行坏事实毁掉整份汇总。
        rows = derive_yearly_performance(
            [{"trade_date": None, "nav": 1.0}, {"trade_date": "2014-01-02"}],
            [{"trade_date": "2014-01-02", "total_fee": None}],
        )
        assert rows == []

    def test_unsorted_rows_are_deterministic(self) -> None:
        rows = derive_yearly_performance(
            [
                _nav("2014-12-31", 1.1),
                _nav("2014-01-02", 1.0),
            ],
            None,
        )
        assert rows[0]["start_nav"] == 1.0
        assert rows[0]["end_nav"] == 1.1
