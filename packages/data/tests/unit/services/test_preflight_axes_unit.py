"""preflight_axes 三轴探针单测（票 local-044）."""

from __future__ import annotations

from datetime import date
from typing import cast

import polars as pl
from ditto_data.services.preflight_axes import preflight_axes


def _bars(rows: list[tuple[str, date]]) -> pl.DataFrame:
    return pl.DataFrame(
        {"source_ticker": [r[0] for r in rows], "trade_date": [r[1] for r in rows]}
    )


def _status(rows: list[tuple[str, date, bool]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "source_ticker": [r[0] for r in rows],
            "trade_date": [r[1] for r in rows],
            "is_suspended": [r[2] for r in rows],
        }
    )


def _first_bars(rows: list[tuple[str, date]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "source_ticker": [r[0] for r in rows],
            "first_bar": [r[1] for r in rows],
        }
    )


def test_consistent_frames_report_zero_on_all_axes() -> None:
    bars = _bars([("000001.SZ", date(2014, 1, 2)), ("000001.SZ", date(2014, 1, 3))])
    status = _status(
        [("000001.SZ", date(2014, 1, 2), False), ("000001.SZ", date(2014, 1, 3), False)]
    )
    limits = _bars([("000001.SZ", date(2014, 1, 2)), ("000001.SZ", date(2014, 1, 3))])
    first = _first_bars([("000001.SZ", date(2014, 1, 2))])
    report = preflight_axes(bars, status, limits, first)
    assert report["axis_unknown_status"]["cells"] == 0
    assert report["axis_invalid_limits"]["trading_cells"] == 0
    assert report["axis_no_anchor"]["cells"] == 0


def test_missing_status_cell_reported_with_ticker_top() -> None:
    bars = _bars([("000002.SZ", date(2016, 1, 4)), ("000002.SZ", date(2016, 1, 5))])
    status = _status([("000002.SZ", date(2016, 1, 5), False)])
    limits = bars
    first = _first_bars([("000002.SZ", date(2016, 1, 4))])
    report = preflight_axes(bars, status, limits, first)
    assert report["axis_unknown_status"]["cells"] == 1
    assert report["axis_unknown_status"]["tickers"] == 1
    top = cast(list[dict[str, object]], report["axis_unknown_status"]["top"])
    assert top[0]["ticker"] == "000002.SZ"


def test_invalid_limits_split_by_trading_from() -> None:
    """lookback 缺口单列，交易窗缺口独立计数（票 local-043 语义）."""
    bars = _bars([("001914.SZ", date(2013, 6, 3)), ("000003.SZ", date(2014, 1, 2))])
    status = _status(
        [("001914.SZ", date(2013, 6, 3), False), ("000003.SZ", date(2014, 1, 2), False)]
    )
    limits = _bars([("001914.SZ", date(2013, 6, 3))])  # 交易窗那格缺 limit
    first = _first_bars(
        [("001914.SZ", date(2013, 6, 3)), ("000003.SZ", date(2014, 1, 2))]
    )
    report = preflight_axes(bars, status, limits, first, trading_from="2014-01-01")
    assert report["axis_invalid_limits"]["trading_cells"] == 1
    assert report["axis_invalid_limits"]["lookback_cells"] == 0


def test_no_anchor_flags_suspended_without_any_earlier_bar() -> None:
    bars = _bars([("000017.SZ", date(2013, 12, 31))])
    status = _status(
        [
            ("000017.SZ", date(2013, 1, 4), True),
            ("000017.SZ", date(2013, 12, 31), False),
        ]
    )
    limits = bars
    first = _first_bars([("000017.SZ", date(2013, 12, 31))])  # 首根=复牌日，锚缺失
    report = preflight_axes(bars, status, limits, first)
    assert report["axis_no_anchor"]["cells"] == 1


def test_anchor_from_earlier_bar_not_flagged() -> None:
    bars = _bars([("000557.SZ", date(2014, 6, 2))])
    status = _status([("000557.SZ", date(2014, 6, 2), True)])
    limits = bars
    first = _first_bars([("000557.SZ", date(2010, 11, 3))])  # 2010 锚在库
    report = preflight_axes(bars, status, limits, first)
    assert report["axis_no_anchor"]["cells"] == 0
