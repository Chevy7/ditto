"""stock_execution_bars 停牌估值门单测（票 local-040 事实归一化）."""

from __future__ import annotations

from datetime import date

import polars as pl
import pytest
from ditto_data.services.market_status import (
    StockExecutionCoverage,
    reconcile_bse_status_events,
    stock_execution_bars,
    stock_quote_history,
)

_SNAP = "synthetic:status-unit"


def _bars(rows: list[tuple[int, date, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [r[0] for r in rows],
            "trade_date": [r[1] for r in rows],
            "open": [r[2] for r in rows],
            "high": [r[2] * 1.01 for r in rows],
            "low": [r[2] * 0.99 for r in rows],
            "close": [r[2] for r in rows],
            "pre_close": [r[2] for r in rows],
            "volume": [1000.0 for _ in rows],
            "amount": [r[2] * 1000.0 for r in rows],
            "source_snapshot_id": [_SNAP for _ in rows],
        },
        schema_overrides={"instrument_id": pl.Int64, "trade_date": pl.Date},
    )


def _status(rows: list[tuple[int, date, bool, str]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [r[0] for r in rows],
            "trade_date": [r[1] for r in rows],
            "is_suspended": [r[2] for r in rows],
            "suspend_timing": [r[3] for r in rows],
            "is_st": [False for _ in rows],
            "list_status": ["L" for _ in rows],
            "source_snapshot_id": [_SNAP for _ in rows],
        },
        schema_overrides={"instrument_id": pl.Int64, "trade_date": pl.Date},
    )


def _limits(rows: list[tuple[int, date]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [r[0] for r in rows],
            "trade_date": [r[1] for r in rows],
            "up_limit": [11.0 for _ in rows],
            "down_limit": [9.0 for _ in rows],
            "source_snapshot_id": [_SNAP for _ in rows],
        },
        schema_overrides={"instrument_id": pl.Int64, "trade_date": pl.Date},
    )


def test_suspended_day_without_bar_valuates_from_prior_close() -> None:
    """suspended ∧ 无 bar 按停牌前收盘估值；timing 编码不作判据（local-040）."""
    iid = 1_003_673
    d0, d1 = date(2026, 1, 15), date(2026, 1, 16)
    result = stock_execution_bars(
        _bars([(iid, d0, 10.0)]).with_columns(pl.lit(1.6327).alias("pct_change")),
        _status(
            [
                (iid, d0, False, ""),
                # 09:30-09:30（开盘即停）与空 timing 同为事实全天停牌。
                (iid, d1, True, "09:30-09:30"),
            ]
        ),
        _limits([(iid, d0), (iid, d1)]),
    ).sort("trade_date")
    assert result["pct_change"].to_list() == [1.6327, None]
    suspended = result.filter(pl.col("trade_date") == d1)
    assert suspended["close"].to_list() == [10.0]
    assert suspended["volume"].to_list() == [0.0]
    assert suspended["is_valuation_only"].to_list() == [True]
    assert suspended["valuation_date"].to_list() == [d0]


def test_all_suspended_window_keeps_nullable_return_from_valuation_history():
    prior, day = date(2026, 1, 15), date(2026, 1, 16)
    history = _bars([(1, prior, 10.0)]).with_columns(pl.lit(1.6327).alias("pct_change"))
    marks = stock_execution_bars(
        pl.DataFrame(),
        _status([(1, day, True, "")]),
        _limits([(1, day)]),
        valuation_history=history,
    )
    assert marks["pct_change"].dtype == history["pct_change"].dtype
    assert marks["pct_change"].to_list() == [None]


@pytest.mark.parametrize(("close", "extreme"), [(0.0, 0.0), (8.0, 0.0), (8.0, 8.0)])
@pytest.mark.parametrize("prior", [False, True])
def test_confirmed_suspension_print_requires_a_real_prior_quote(prior, close, extreme):
    d0, d1 = date(2026, 1, 15), date(2026, 1, 16)
    placeholder = _bars([(1, d1, 0.0)]).with_columns(
        pl.lit(0.0).alias("volume"),
        pl.lit(close).alias("close"),
        pl.lit(close).alias("pre_close"),
        pl.lit(extreme).alias("high"),
        pl.lit(extreme).alias("low"),
    )
    bars = pl.concat([_bars([(1, d0, 10.0)]), placeholder]) if prior else placeholder
    status = _status([(1, d0, False, ""), (1, d1, True, "")])
    if not prior:
        with pytest.raises(ValueError, match="missing prior suspension valuation"):
            stock_execution_bars(bars, status, _limits([(1, d0), (1, d1)]))
        return
    result = stock_execution_bars(bars, status, _limits([(1, d0), (1, d1)]))
    assert result["close"].to_list() == [10.0, 10.0]
    assert result["is_valuation_only"].to_list() == [False, True]
    assert result["valuation_date"].to_list() == [d0, d0]


@pytest.mark.parametrize(
    "unproved",
    ["active", "missing", "lineage", "volume", "amount", "high", "pre_close", "open"],
)
def test_zero_print_is_not_dropped_without_complete_suspension_evidence(unproved):
    day = date(2026, 1, 16)
    bars = _bars([(1, day, 0.0)]).with_columns(
        pl.lit(0.0).alias("volume"),
        pl.lit(8.0).alias("close"),
        pl.lit(8.0).alias("pre_close"),
    )
    status = _status([(1, day, unproved != "active", "")])
    if unproved == "missing":
        status = status.clear()
    elif unproved == "lineage":
        status = status.with_columns(
            pl.lit(None, dtype=pl.String).alias("source_snapshot_id")
        )
    elif unproved in {"volume", "amount", "high", "pre_close", "open"}:
        bars = bars.with_columns(pl.lit(1.0).alias(unproved))
    assert stock_quote_history(bars.lazy(), status.lazy()).collect().equals(bars)


def test_suspended_day_without_prior_quote_fails_closed() -> None:
    """无前值（上市首日停牌等）不得虚构估值（既有 invalid 兜底不变）."""
    iid = 9_201_62
    d1 = date(2026, 10, 15)
    with pytest.raises(ValueError, match="missing prior suspension valuation"):
        stock_execution_bars(
            _bars([]),
            _status([(iid, d1, True, "9:32-9:42")]),
            _limits([(iid, d1)]),
        )


def test_zero_column_quotes_and_no_status_return_an_empty_execution_window():
    day = date(2019, 5, 13)
    status = _status([(1, day, False, "")]).clear()
    history = _bars([(1, date(2019, 5, 10), 7.47)]).with_columns(
        pl.lit(1.6327, dtype=pl.Float32).alias("pct_change")
    )
    result = stock_execution_bars(
        pl.DataFrame(), status, _limits([(1, day)]).clear(), valuation_history=history
    )
    assert result.is_empty()
    assert result.select("pct_change").schema == {"pct_change": pl.Float32}


def test_suspended_day_with_zero_column_bars_fails_closed() -> None:
    """零列空报价帧（ServiceBacked 空窗形态）：命名错误而非裸列缺失."""
    iid = 1_000_001
    d1 = date(2026, 10, 8)
    with pytest.raises(ValueError, match="missing prior suspension valuation"):
        stock_execution_bars(
            pl.DataFrame(),
            _status([(iid, d1, True, "")]),
            _limits([(iid, d1)]),
        )


def test_trading_days_pass_through_unvalued() -> None:
    """正常交易日不进估值通道（原行为回归锚）."""
    iid = 1_004_389
    d0, d1 = date(2025, 11, 25), date(2025, 11, 27)
    result = stock_execution_bars(
        _bars([(iid, d0, 12.0), (iid, d1, 12.5)]),
        _status([(iid, d0, False, ""), (iid, d1, False, "")]),
        _limits([(iid, d0), (iid, d1)]),
    ).sort("trade_date")
    assert result["close"].to_list() == [12.0, 12.5]
    assert result["is_valuation_only"].to_list() == [False, False]


def test_duplicate_status_rows_raise_named_error() -> None:
    """跨快照双行若泄入同一帧：命名 ValueError 而非裸 join ComputeError（F1）."""
    iid = 1_003_673
    d1 = date(2026, 1, 16)
    twin = _status([(iid, d1, True, "09:30-09:30"), (iid, d1, False, "")])
    with pytest.raises(ValueError, match="duplicate stock status rows"):
        stock_execution_bars(
            _bars([(iid, date(2026, 1, 15), 10.0)]),
            twin,
            _limits([(iid, date(2026, 1, 15)), (iid, d1)]),
        )


def test_lookback_rows_tolerate_missing_limits_before_required_from() -> None:
    """票 local-043: lookback 段(迁码史/NEEQ 史)源端无 limit 行,不要求."""
    iid = 1_000_031
    warmup, trading = date(2013, 6, 3), date(2014, 1, 2)
    result = stock_execution_bars(
        _bars([(iid, warmup, 8.0), (iid, trading, 9.0)]),
        _status([(iid, warmup, False, ""), (iid, trading, False, "")]),
        _limits([(iid, trading)]),
        coverage=StockExecutionCoverage(limits_required_from="2014-01-01"),
    )
    assert result["close"].to_list() == [8.0, 9.0]
    assert result.filter(pl.col("trade_date") == warmup)["limit_up"].to_list() == [None]


def test_trading_window_missing_limits_still_fails_closed() -> None:
    """交易窗内缺 limit 仍 fail-closed(同一批 warmup 行不受影响)."""
    iid = 1_000_031
    warmup, trading = date(2013, 6, 3), date(2014, 1, 2)
    with pytest.raises(ValueError, match="missing stock price limits"):
        stock_execution_bars(
            _bars([(iid, warmup, 8.0), (iid, trading, 9.0)]),
            _status([(iid, warmup, False, ""), (iid, trading, False, "")]),
            _limits([(iid, warmup)]),
            coverage=StockExecutionCoverage(limits_required_from="2014-01-01"),
        )


def _list_dates(rows: list[tuple[int, date]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [r[0] for r in rows],
            "list_date": [r[1] for r in rows],
        },
        schema={"instrument_id": pl.Int64, "list_date": pl.Date},
    )


def test_pre_listing_rows_exempt_from_status_and_limit_checks() -> None:
    """票 local-043 第六层: NEEQ 史(上市前 bars 无 status/limits)不要求交易所事实."""
    iid = 1_005_149
    neeq, listed = date(2015, 3, 18), date(2022, 10, 28)
    result = stock_execution_bars(
        _bars([(iid, neeq, 5.0), (iid, listed, 6.0)]),
        _status([(iid, listed, False, "")]),
        _limits([(iid, listed)]),
        coverage=StockExecutionCoverage(
            list_dates=_list_dates([(iid, date(2022, 10, 28))])
        ),
    )
    assert result["close"].to_list() == [5.0, 6.0]
    assert result.filter(pl.col("trade_date") == neeq)["limit_up"].to_list() == [None]


def test_post_listing_missing_status_still_fails_closed() -> None:
    """上市后行缺 status 仍 fail-closed(豁免只对 list_date 前)."""
    iid = 1_005_149
    pre, listed = date(2015, 3, 18), date(2022, 10, 28)
    with pytest.raises(ValueError, match="unknown stock status"):
        stock_execution_bars(
            _bars([(iid, pre, 5.0), (iid, listed, 6.0)]),
            _status([(iid, pre, False, "")]),
            _limits([(iid, pre), (iid, listed)]),
            coverage=StockExecutionCoverage(
                list_dates=_list_dates([(iid, date(2022, 10, 28))])
            ),
        )


def test_effective_list_bound_clamps_bse_to_exchange_open() -> None:
    """精选层史(2020-07 起)不是北交所挂牌事实, 钳到开市日 2021-11-15."""
    from ditto_data.services.market_status import effective_list_bound

    assert effective_list_bound("2020-07-27", "BSE") == "2021-11-15"
    assert effective_list_bound("2022-10-28", "BSE") == "2022-10-28"
    assert effective_list_bound("2014-01-02", "SZSE") == "2014-01-02"


def test_pre_listing_suspended_without_anchor_exempted_paired_with_probe() -> None:
    """对抗轴 F3：上市前停牌无锚行，引擎锚门与探针 no_anchor 轴同语义豁免."""
    iid = 1_004_866
    neeq, listed = date(2015, 3, 18), date(2020, 11, 24)
    result = stock_execution_bars(
        _bars([(iid, neeq, 5.0), (iid, listed, 6.0)]),
        _status([(iid, neeq, True, ""), (iid, listed, False, "")]),
        _limits([(iid, listed)]),
        coverage=StockExecutionCoverage(list_dates=_list_dates([(iid, listed)])),
    )
    assert result.sort("trade_date")["close"].to_list() == [5.0, 6.0]


def test_declared_status_gap_synthesizes_non_suspended_with_marker() -> None:
    """票 local-043 第七层：清单内覆盖前缺口按「有 bar⇒非停牌」合成."""
    iid = 1_004_820
    gap_day, covered = date(2022, 6, 1), date(2023, 6, 1)
    coverage = pl.DataFrame(
        {"instrument_id": [iid], "coverage_from": ["2023-06-01"]},
        schema={"instrument_id": pl.Int64, "coverage_from": pl.String},
    )
    result = stock_execution_bars(
        _bars([(iid, gap_day, 5.0), (iid, covered, 6.0)]),
        _status([(iid, covered, False, "")]),
        _limits([(iid, gap_day), (iid, covered)]),
        coverage=StockExecutionCoverage(
            list_dates=_list_dates([(iid, date(2021, 11, 15))]),
            limits_required_from="2022-01-01",
            status_coverage=coverage,
        ),
    )
    gap_row = result.filter(pl.col("trade_date") == gap_day)
    assert gap_row["is_suspended"].to_list() == [False]
    assert gap_row["status_source_snapshot_id"].to_list() == [
        "synthesized:status-coverage-ruling"
    ]
    assert gap_row["limit_up"].to_list() == [11.0]


def test_status_gap_outside_declared_coverage_still_fails() -> None:
    """coverage_from 起仍缺 status=fail-closed（清单不放松期外）."""
    iid = 1_004_820
    with pytest.raises(ValueError, match="unknown stock status"):
        stock_execution_bars(
            _bars([(iid, date(2023, 6, 2), 6.0)]),
            _status([(iid, date(2023, 6, 1), False, "")]),
            _limits([(iid, date(2023, 6, 2))]),
            coverage=StockExecutionCoverage(
                list_dates=_list_dates([(iid, date(2021, 11, 15))]),
                status_coverage=pl.DataFrame(
                    {"instrument_id": [iid], "coverage_from": ["2023-06-01"]},
                    schema={"instrument_id": pl.Int64, "coverage_from": pl.String},
                ),
            ),
        )


def test_registration_ipo_band_tolerates_missing_limits() -> None:
    """票 local-043：注册制新股前 5 交易日（上市 7 日历日内）无涨跌幅."""
    iid = 1_003_731
    ipo, settled = date(2019, 7, 22), date(2019, 8, 1)
    list_dates = pl.DataFrame(
        {
            "instrument_id": [iid],
            "list_date": [date(2019, 7, 22)],
            "no_limit_until": [date(2019, 7, 29)],
        },
        schema={
            "instrument_id": pl.Int64,
            "list_date": pl.Date,
            "no_limit_until": pl.Date,
        },
    )
    result = stock_execution_bars(
        _bars([(iid, ipo, 30.0), (iid, settled, 33.0)]),
        _status([(iid, ipo, False, ""), (iid, settled, False, "")]),
        _limits([(iid, settled)]),
        coverage=StockExecutionCoverage(list_dates=list_dates),
    )
    ipo_row = result.filter(pl.col("trade_date") == ipo)
    assert ipo_row["limit_up"].to_list() == [None]


def test_limits_required_after_ipo_band() -> None:
    """无涨跌幅段过后缺 limit 仍 fail-closed."""
    iid = 1_003_731
    after_band = date(2019, 7, 30)
    list_dates = pl.DataFrame(
        {
            "instrument_id": [iid],
            "list_date": [date(2019, 7, 22)],
            "no_limit_until": [date(2019, 7, 29)],
        },
        schema={
            "instrument_id": pl.Int64,
            "list_date": pl.Date,
            "no_limit_until": pl.Date,
        },
    )
    with pytest.raises(ValueError, match="missing stock price limits"):
        stock_execution_bars(
            _bars([(iid, after_band, 33.0)]),
            _status([(iid, after_band, False, "")]),
            _limits([]).clear(),
            coverage=StockExecutionCoverage(list_dates=list_dates),
        )


@pytest.mark.pit
def test_bse_status_preserves_independent_native_alias_events() -> None:
    first, halted, intraday, revised = (date(2025, 9, day) for day in (15, 16, 17, 18))
    current = _status(
        [(1, day, False, "") for day in (first, halted, intraday, revised)]
    )
    current = current.with_columns(
        pl.lit("920680.BJ").alias("source_ticker"),
        pl.lit("").alias("st_type"),
        (pl.col("trade_date") == halted).alias("is_st"),
    ).with_columns(
        pl.when("is_st").then(pl.lit("*ST")).otherwise(pl.lit("")).alias("st_type")
    )
    old = current.filter(pl.col("trade_date") != first).with_columns(
        pl.lit("839680.BJ").alias("source_ticker"),
        pl.lit(True).alias("is_suspended"),
        (pl.col("trade_date") == intraday).alias("is_st"),
        pl.lit("*ST").alias("st_type"),
        pl.when(pl.col("trade_date") == intraday)
        .then(pl.lit("10:03:24-10:13:24"))
        .otherwise(pl.lit(""))
        .alias("suspend_timing"),
        pl.when(pl.col("trade_date") == revised)
        .then(pl.lit("older-observation"))
        .otherwise(pl.col("source_snapshot_id"))
        .alias("source_snapshot_id"),
    )
    raw = pl.concat([current, old, old.filter(pl.col("trade_date") == halted)])
    status = (
        reconcile_bse_status_events(raw.lazy(), current.lazy())
        .collect()
        .sort("trade_date")
    )
    assert status["is_suspended"].to_list() == [False, True, True, False]
    assert status["is_st"].to_list() == [False, True, True, False]
    assert status["risk_warning_alias_ticker"].to_list() == [
        None,
        None,
        "839680.BJ",
        None,
    ]
    assert status["st_type"][2] == "*ST"
    assert status["suspension_alias_ticker"].to_list() == [
        None,
        "839680.BJ",
        "839680.BJ",
        None,
    ]
    result = stock_execution_bars(
        _bars([(1, first, 10.0), (1, intraday, 10.5), (1, revised, 10.0)]),
        status,
        _limits([(1, day) for day in (first, halted, intraday, revised)]),
    ).sort("trade_date")
    assert result["is_suspended"].to_list() == [False, True, True, False]
    assert result["is_valuation_only"].to_list() == [False, True, False, False]
    assert result["valuation_date"].to_list() == [first, first, intraday, revised]
    assert result["suspend_timing"][2] == "10:03:24-10:13:24"
    assert result["volume"][2] > 0

    conflicting = old.filter(pl.col("trade_date") == intraday).with_columns(
        pl.lit("13:01-13:11").alias("suspend_timing")
    )
    ambiguous = (
        reconcile_bse_status_events(
            pl.concat([raw, conflicting]).lazy(), current.lazy()
        )
        .filter(pl.col("trade_date") == intraday)
        .collect()
    )
    assert ambiguous["is_suspended"].item() is None
    assert ambiguous["is_st"].item() is True
