"""ASGI integration tests for delisting, status, ETF history & financial factors.

Preserves all backend delisting exit-fact anchors, halt/ST/zero-volume status
semantics, six ETF category dated rules/ceilings, and financial disclosure PIT
announcement/revision/sentinel assertions without Chromium or Vite.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from apps.backend.tests.fixtures.lake_v2_seed import default_etf_reference_rows
from apps.backend.tests.integration.backtest._harness import (
    BacktestAsgiEnv,
    HistoryPreparation,
)
from ditto_data.models.metadata import InstrumentRegistration


def _trading_days(start: date, end: date) -> list[date]:
    return [
        day
        for day in (start + timedelta(days=i) for i in range((end - start).days + 1))
        if day.weekday() < 5
    ]


def _assert_exit_held(report: dict, instrument_id: int) -> dict:
    state = report["final_account_state"]
    assert state is not None
    positions = state.get("positions") or []
    held = next(p for p in positions if p["instrument_id"] == instrument_id)
    assert state["nav"] == pytest.approx(
        sum(p["market_value"] for p in positions) + state["cash_available"], abs=1e-6
    )
    return held


# ---------------------------------------------------------------------------
# 1. Stock delisting (backtest-delisting.spec.ts)
# ---------------------------------------------------------------------------


def _delisting_prices(ticker: str, days: list[date]) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    closes: dict[date, float] = {}
    for day in days:
        if ticker == "000033.SZ":
            price = {
                date(2017, 7, 3): 1.48,
                date(2017, 7, 4): 1.48,
                date(2017, 7, 5): 1.63,
                date(2017, 7, 6): 1.70,
            }.get(day, 1.40)
            volume = {
                date(2017, 7, 3): 1594.17,
                date(2017, 7, 4): 1942.62,
                date(2017, 7, 5): 2876.94,
                date(2017, 7, 6): 3880.43,
            }.get(day, 2000.0)
        elif ticker == "600656.SH":
            price, volume = 4.40, 3000.0
        else:
            price, volume = 10.0, 1_000_000.0
        rows.append(
            {
                "source_ticker": ticker,
                "trade_date": day,
                "knowledge_date": day + timedelta(days=1),
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "pre_close": closes.get(day - timedelta(days=1), price),
                "volume": volume,
                "amount": price * volume,
            }
        )
        closes[day] = price
    return pl.DataFrame(rows)


def _seed_stock_delisting_fixture(
    env: BacktestAsgiEnv,
) -> tuple[tuple[str, str], pl.DataFrame, Callable[[pl.DataFrame, bool], pl.DataFrame]]:
    period_a = ("2017-06-01", "2017-07-10")
    data_b = ("2016-04-01", "2016-05-12")
    status_gap = (date(2017, 7, 5), date(2017, 7, 6))
    stocks_a = (
        (1005603, "000033.SZ", "1994-01-03", "2017-07-07"),
        (1007561, "000001.SZ", "1991-04-03", None),
    )
    stock_b = (1005762, "600656.SH", "1990-12-19", None)

    env.retain_empty_dividends(period_a)
    for iid, ticker, listed, delisted in (*stocks_a, stock_b):
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="退市固定样例",
                exchange="SSE" if ticker.endswith(".SH") else "SZSE",
                asset_class="stock",
                list_date=listed,
                delist_date=delisted,
            ),
        )
    env.create_universe(
        "delisting_fixture",
        "退市固定样例",
        [
            {"instrument_id": iid, "effective_from": period_a[0], "source": "synthetic"}
            for iid, *_ in stocks_a
        ],
    )
    env.create_universe(
        "delisting_exit_fact_fixture",
        "退出事实缺证样例",
        [
            {
                "instrument_id": stock_b[0],
                "effective_from": data_b[0],
                "source": "synthetic",
            }
        ],
    )
    cal_days = [
        date(2016, 3, 1) + timedelta(days=i)
        for i in range((date(2017, 9, 30) - date(2016, 3, 1)).days + 1)
    ]
    env.retain_payload(
        "calendar",
        pl.DataFrame(
            {
                "trade_date": cal_days,
                "is_open": [day.weekday() < 5 for day in cal_days],
            }
        ),
        period=("2016-03-01", "2017-09-30"),
    )
    env.retain_payload(
        "index_daily",
        _delisting_prices("000300.SH", cal_days),
        period=("2016-03-01", "2017-07-31"),
    )
    days_a = _trading_days(date(2017, 6, 1), date(2017, 7, 10))
    bars_a = pl.concat(
        [_delisting_prices(t, days_a) for _, t, _, _ in stocks_a]
    ).filter(
        (pl.col("source_ticker") != "000033.SZ")
        | (pl.col("trade_date") <= date(2017, 7, 6))
    )
    days_b = _trading_days(date(2016, 4, 1), date(2016, 5, 12))
    bars_b = _delisting_prices("600656.SH", days_b)

    def _limits(bars: pl.DataFrame) -> pl.DataFrame:
        return bars.with_columns(
            (pl.col("pre_close") * 1.1).round(2).alias("up_limit"),
            (pl.col("pre_close") * 0.9).round(2).alias("down_limit"),
            (pl.col("trade_date") + timedelta(days=1)).alias("knowledge_date"),
        ).select(
            "source_ticker", "trade_date", "knowledge_date", "up_limit", "down_limit"
        )

    def _status(bars: pl.DataFrame, complete: bool) -> pl.DataFrame:
        keep = (
            (pl.col("source_ticker") != "000033.SZ")
            | pl.lit(complete)
            | ~pl.col("trade_date").is_in(status_gap)
        )
        return (
            bars.select("source_ticker", "trade_date")
            .with_columns(
                pl.lit(False).alias("is_suspended"),
                pl.lit("").alias("suspend_timing"),
                pl.lit(False).alias("is_st"),
                pl.lit(None, dtype=pl.String).alias("st_type"),
                pl.lit("L").alias("list_status"),
            )
            .filter(keep)
        )

    for bars, period in ((bars_a, period_a), (bars_b, data_b)):
        env.retain_payload("stock_daily", bars, period=period)
        env.retain_payload(
            "adj_factor",
            bars.select("source_ticker", "trade_date", "knowledge_date").with_columns(
                pl.lit(1.0).alias("adj_factor")
            ),
            period=period,
        )
        env.retain_payload("stock_limit", _limits(bars), period=period)
    env.retain_payload("stock_status", _status(bars_a, False), period=period_a)
    env.retain_payload("stock_status", _status(bars_b, True), period=data_b)

    for tickers, days, rep_date, period in (
        (("000033.SZ", "000001.SZ"), days_a, date(2017, 6, 30), period_a),
        (("600656.SH",), days_b, date(2016, 4, 30), data_b),
    ):
        inc = pl.DataFrame(
            [
                {
                    "source_ticker": t,
                    "report_date": rep_date,
                    "knowledge_date": d,
                    "net_profit": 40.0 if t == "000033.SZ" else 10.0,
                    "revenue": 100.0,
                    "eps": 1.0,
                }
                for t in tickers
                for d in days
            ]
        )
        env.retain_payload("income_statement", inc, period=period)
        env.retain_payload(
            "balance_sheet",
            inc.select("source_ticker", "report_date", "knowledge_date").with_columns(
                pl.lit(100.0).alias("net_assets")
            ),
            period=period,
        )

    base = env.seed_spec_template("seed_stock_selection_rotation")
    for strat_id, uni, name, otype, freq in (
        (
            "delisting_fixture",
            "delisting_fixture",
            "退市持仓固定样例",
            "market_on_close",
            "D",
        ),
        (
            "delisting_exit_fact_fixture",
            "delisting_exit_fact_fixture",
            "退出事实缺证样例",
            "market",
            "M",
        ),
    ):
        spec = {
            **base,
            "strategy_id": strat_id,
            "name": name,
            "universe": uni,
            "signal_expressions": ["quality_roe"],
            "signal_weights": [1.0],
        }
        spec["params"] = {
            **spec["params"],
            "top_k": 1,
            "rebalance_freq": "daily" if freq == "D" else "monthly",
        }
        spec["execution"] = {
            **spec["execution"],
            "frequency": freq,
            "default_order_type": otype,
        }
        env.create_and_publish_strategy(strat_id, name, spec)
    return period_a, bars_a, _status


@pytest.mark.asyncio
async def test_stock_delisting_anchor_and_missing_exit_fact_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    period_a, bars_a, build_status = _seed_stock_delisting_fixture(env)

    prep_a = HistoryPreparation(
        universe="delisting_fixture",
        asset_class="stock",
        start="2017-06-01",
        trading_from="2017-07-03",
        end="2017-07-10",
        include_fundamentals=True,
    )
    with pytest.raises(ValueError, match=r"unknown stock status.*1005603.*2017-07"):
        env.prepare_history(prep_a)
    env.retain_payload("stock_status", build_status(bars_a, True), period=period_a)
    ver_a = env.prepare_history(prep_a)

    prep_b = HistoryPreparation(
        universe="delisting_exit_fact_fixture",
        asset_class="stock",
        start="2016-04-01",
        trading_from="2016-05-09",
        end="2016-05-16",
        include_fundamentals=True,
    )

    async with env.client() as client:
        # Journey A: 000033.SZ
        run_a = await env.submit_and_wait(
            client,
            {
                "strategy_id": "delisting_fixture",
                "strategy_version": 1,
                "start_date": "2017-07-03",
                "end_date": "2017-07-10",
                "initial_cash": 1_000_000,
                "historical_reconstruction": True,
                "data_version_id": ver_a,
            },
        )
        saved_a = (await client.get(f"/api/v1/backtests/runs/{run_a}/request")).json()[
            "data"
        ]
        rows_a = await env.participation_rows(
            client, run_a, saved_a["participation_summary"]
        )
        delisted_a = [
            r
            for r in rows_a
            if r["instrument_id"] == 1005603 and r["status"] == "delisted"
        ]
        assert [r["trade_date"] for r in delisted_a] == ["2017-07-07", "2017-07-10"]
        expected_rule_a = (
            "已退出上市 2017-07-07; 持仓保留, "
            "估值锚定 2017-07-06 收盘 1.7 元; 无退市清算会计证据"
        )
        for row in delisted_a:
            assert expected_rule_a in (row["execution_rule"] or "")
        rep_a = (await client.get(f"/api/v1/backtests/runs/{run_a}/report")).json()[
            "data"
        ]
        fills_a = rep_a["fee_statement"]["fills"]
        entry_a = [f for f in fills_a if f["instrument_id"] == 1005603]
        assert any(
            f["direction"] == "buy" and f["trade_date"] == "2017-07-03" for f in entry_a
        )
        assert any(
            f["direction"] == "sell" and f["trade_date"] < "2017-07-07" for f in entry_a
        )
        assert not any(
            f["direction"] == "sell" and f["trade_date"] >= "2017-07-07"
            for f in entry_a
        )
        assert any(
            f["instrument_id"] == 1007561 and f["direction"] == "buy" for f in fills_a
        )
        held_a = _assert_exit_held(rep_a, 1005603)
        assert held_a["quantity"] == sum(
            f["quantity"] if f["direction"] == "buy" else -f["quantity"]
            for f in entry_a
        )
        assert held_a["market_value"] == pytest.approx(
            held_a["quantity"] * 1.7, abs=1e-6
        )

        # Journey B: 600656.SH (missing exit fact refused -> repair -> prepare -> run)
        with pytest.raises(
            ValueError,
            match=r"stock_daily gap lacks a verified source pull.*1005762.*2016-05-13",
        ):
            env.prepare_history(prep_b)
        env.register_instrument(
            1005762,
            InstrumentRegistration(
                source_ticker="600656.SH",
                ticker="600656",
                name="退市固定样例",
                exchange="SSE",
                asset_class="stock",
                list_date="1990-12-19",
                delist_date="2016-05-13",
            ),
        )
        ver_b = env.prepare_history(prep_b)
        run_b = await env.submit_and_wait(
            client,
            {
                "strategy_id": "delisting_exit_fact_fixture",
                "strategy_version": 1,
                "start_date": "2016-05-09",
                "end_date": "2016-05-16",
                "initial_cash": 1_000_000,
                "historical_reconstruction": True,
                "data_version_id": ver_b,
            },
        )
        saved_b = (await client.get(f"/api/v1/backtests/runs/{run_b}/request")).json()[
            "data"
        ]
        assert saved_b["rebalance_freq"] == "monthly"
        assert saved_b["decision_dates"] == ["2016-05-09"]
        rows_b = await env.participation_rows(
            client, run_b, saved_b["participation_summary"]
        )
        delisted_b = [
            r
            for r in rows_b
            if r["instrument_id"] == 1005762 and r["status"] == "delisted"
        ]
        assert [r["trade_date"] for r in delisted_b] == ["2016-05-13", "2016-05-16"]
        expected_rule_b = (
            "已退出上市 2016-05-13; 持仓保留, "
            "估值锚定 2016-05-12 收盘 4.4 元; 无退市清算会计证据"
        )
        for row in delisted_b:
            assert expected_rule_b in (row["execution_rule"] or "")
        rep_b = (await client.get(f"/api/v1/backtests/runs/{run_b}/report")).json()[
            "data"
        ]
        entry_b = [
            f for f in rep_b["fee_statement"]["fills"] if f["instrument_id"] == 1005762
        ]
        assert len(entry_b) > 0
        assert all(f["direction"] == "buy" for f in entry_b)
        held_b = _assert_exit_held(rep_b, 1005762)
        assert held_b["quantity"] == sum(f["quantity"] for f in entry_b)
        assert held_b["market_value"] == pytest.approx(
            held_b["quantity"] * 4.4, abs=1e-6
        )


# ---------------------------------------------------------------------------
# 2. ETF delisting (backtest-etf-delisting.spec.ts)
# ---------------------------------------------------------------------------


def _seed_etf_delisting_fixture(env: BacktestAsgiEnv) -> None:
    period_a = ("2015-06-01", "2015-08-31")
    period_b = ("2017-11-01", "2018-02-28")
    etfs = (
        (
            2_009_171,
            "159917.SZ",
            "2012-04-06",
            "2015-08-27",
            1.7,
            {
                date(2015, 8, 24): 1.746,
                date(2015, 8, 25): 1.615,
                date(2015, 8, 26): 1.77,
            },
        ),
        (2_008_801, "510880.SH", "2007-01-18", None, 4.0, {}),
        (
            2_009_271,
            "159927.SZ",
            "2013-08-16",
            None,
            3.8,
            {date(2018, 2, 12): 3.784, date(2018, 2, 13): 3.85},
        ),
    )
    for iid, ticker, listed, delisted, _, _ in etfs:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="ETF终止上市固定样例",
                exchange="SZSE" if ticker.endswith(".SZ") else "SSE",
                asset_class="etf",
                list_date=listed,
                delist_date=delisted,
            ),
        )
    env.create_universe(
        "etf_delisting_fixture",
        "ETF终止上市固定样例",
        [
            {
                "instrument_id": 2_009_171,
                "effective_from": period_a[0],
                "source": "synthetic",
            },
            {
                "instrument_id": 2_008_801,
                "effective_from": period_a[0],
                "source": "synthetic",
            },
        ],
    )
    env.create_universe(
        "etf_delisting_exit_fact_fixture",
        "ETF退出缺证样例",
        [
            {
                "instrument_id": 2_009_271,
                "effective_from": period_b[0],
                "source": "synthetic",
            }
        ],
    )
    cal_days = [
        date(2015, 1, 1) + timedelta(days=i)
        for i in range((date(2018, 12, 31) - date(2015, 1, 1)).days + 1)
    ]
    env.retain_payload(
        "calendar",
        pl.DataFrame(
            {"trade_date": cal_days, "is_open": [d.weekday() < 5 for d in cal_days]}
        ),
        period=("2015-01-01", "2018-12-31"),
    )

    lookup = {row[1]: row for row in etfs}
    for period, tickers in (
        (period_a, ("159917.SZ", "510880.SH", "000300.SH")),
        (period_b, ("159927.SZ", "000300.SH")),
    ):
        days = _trading_days(
            date.fromisoformat(period[0]), date.fromisoformat(period[1])
        )
        rows: list[dict[str, object]] = []
        for ticker in tickers:
            if ticker == "000300.SH":
                base_px, final_map, scoped_days = 10.0, {}, days
            else:
                *_, base_px, final_map = lookup[ticker]
                last = max(final_map) if final_map else days[-1]
                scoped_days = [d for d in days if d <= last]
            prev = base_px
            for i, d in enumerate(scoped_days):
                px = final_map.get(d, round(base_px * (1 + i * 0.001), 3))
                rows.append(
                    {
                        "source_ticker": ticker,
                        "trade_date": d,
                        "knowledge_date": d + timedelta(days=1),
                        "open": px,
                        "high": px,
                        "low": px,
                        "close": px,
                        "pre_close": prev,
                        "volume": 1_000_000.0,
                        "amount": px * 1_000_000.0,
                    }
                )
                prev = px
        frame = pl.DataFrame(rows)
        etf_bars = frame.filter(pl.col("source_ticker") != "000300.SH")
        env.retain_payload("etf_daily", etf_bars, period=period)
        env.retain_payload(
            "index_daily",
            frame.filter(pl.col("source_ticker") == "000300.SH"),
            period=period,
        )
        env.retain_payload(
            "fund_adj",
            etf_bars.select(
                "source_ticker", "trade_date", "knowledge_date"
            ).with_columns(pl.lit(1.0).alias("adj_factor")),
            period=period,
        )

    rule_fields = (
        ("trading_category", "equity", "text"),
        ("trading_currency", "CNY", "text"),
        ("lot_size", "100", "count"),
        ("tick_size", "0.001", "price"),
        ("settlement_cycle", "1", "days"),
        ("price_limit_pct", "0.1", "ratio"),
    )
    today = datetime.now(UTC).date().isoformat()
    env.retain_payload(
        "etf_reference",
        pl.DataFrame(
            [
                {
                    "source_ticker": ticker,
                    "field": field,
                    "value": val,
                    "unit": unit,
                    "effective_from": listed,
                    "effective_to": None,
                    "basis": "synthetic dated exchange declaration (fixture)",
                }
                for _, ticker, listed, *_ in etfs
                for field, val, unit in rule_fields
            ],
            schema={
                "source_ticker": pl.String,
                "field": pl.String,
                "value": pl.String,
                "unit": pl.String,
                "effective_from": pl.String,
                "effective_to": pl.String,
                "basis": pl.String,
            },
        ),
        source="config",
        period=(today, today),
    )

    base = env.seed_spec_template("seed_etf_industry_rotation")
    for strat_id, uni, k in (
        ("etf_delisting_fixture", "etf_delisting_fixture", 2),
        ("etf_delisting_exit_fact_fixture", "etf_delisting_exit_fact_fixture", 1),
    ):
        spec = {
            **base,
            "strategy_id": strat_id,
            "name": "ETF终止上市固定样例",
            "universe": uni,
            "signal_expressions": ["momentum_1m"],
            "signal_weights": [1.0],
        }
        spec["selector"] = {**spec["selector"], "params": {"k": k}}
        spec["params"] = {**spec["params"], "top_k": k, "rebalance_freq": "daily"}
        spec["execution"] = {
            **spec["execution"],
            "frequency": "D",
            "default_order_type": "market",
        }
        env.create_and_publish_strategy(strat_id, "ETF终止上市固定样例", spec)


@pytest.mark.asyncio
async def test_etf_delisting_anchors_and_missing_exit_fact_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    _seed_etf_delisting_fixture(env)

    prep_a = HistoryPreparation(
        universe="etf_delisting_fixture",
        asset_class="etf",
        start="2015-06-01",
        trading_from="2015-08-20",
        end="2015-08-28",
    )
    ver_a = env.prepare_history(prep_a)

    prep_b = HistoryPreparation(
        universe="etf_delisting_exit_fact_fixture",
        asset_class="etf",
        start="2017-11-01",
        trading_from="2018-02-09",
        end="2018-02-14",
    )

    async with env.client() as client:
        run_a = await env.submit_and_wait(
            client,
            {
                "strategy_id": "etf_delisting_fixture",
                "strategy_version": 1,
                "start_date": "2015-08-20",
                "end_date": "2015-08-28",
                "initial_cash": 1_000_000,
                "historical_reconstruction": True,
                "data_version_id": ver_a,
            },
        )
        saved_a = (await client.get(f"/api/v1/backtests/runs/{run_a}/request")).json()[
            "data"
        ]
        rows_a = await env.participation_rows(
            client, run_a, saved_a["participation_summary"]
        )
        delisted_a = [
            r
            for r in rows_a
            if r["instrument_id"] == 2009171 and r["status"] == "delisted"
        ]
        assert [r["trade_date"] for r in delisted_a] == ["2015-08-27", "2015-08-28"]
        expected_etf_rule_a = (
            "已终止上市 2015-08-27; 持仓保留, "
            "估值锚定 2015-08-26 收盘 1.77 元; 无终止上市清算会计证据"
        )
        for row in delisted_a:
            assert expected_etf_rule_a in (row["execution_rule"] or "")
        assert any(
            r["instrument_id"] == 2008801
            and r["status"] == "eligible"
            and r["trade_date"] == "2015-08-28"
            for r in rows_a
        )
        rep_a = (await client.get(f"/api/v1/backtests/runs/{run_a}/report")).json()[
            "data"
        ]
        fills_a = rep_a["fee_statement"]["fills"]
        entry_a = [f for f in fills_a if f["instrument_id"] == 2009171]
        assert any(
            f["direction"] == "buy" and f["trade_date"] < "2015-08-27" for f in entry_a
        )
        assert not any(
            f["direction"] == "sell" and f["trade_date"] >= "2015-08-27"
            for f in entry_a
        )
        assert any(
            f["instrument_id"] == 2008801
            and f["direction"] == "buy"
            and f["trade_date"] >= "2015-08-27"
            for f in fills_a
        )
        held_a = _assert_exit_held(rep_a, 2009171)
        assert held_a["quantity"] == sum(
            f["quantity"] if f["direction"] == "buy" else -f["quantity"]
            for f in entry_a
        )
        assert held_a["market_value"] == pytest.approx(
            held_a["quantity"] * 1.77, abs=1e-6
        )

        with pytest.raises(
            ValueError, match=r"lacks required quotes.*2009271.*2018-02-14"
        ):
            env.prepare_history(prep_b)
        env.register_instrument(
            2_009_271,
            InstrumentRegistration(
                source_ticker="159927.SZ",
                ticker="159927",
                name="ETF终止上市固定样例",
                exchange="SZSE",
                asset_class="etf",
                list_date="2013-08-16",
                delist_date="2018-02-14",
            ),
            etf_category="equity",
            settlement_cycle=1,
            limit_pct=0.1,
        )
        ver_b = env.prepare_history(prep_b)
        run_b = await env.submit_and_wait(
            client,
            {
                "strategy_id": "etf_delisting_exit_fact_fixture",
                "strategy_version": 1,
                "start_date": "2018-02-09",
                "end_date": "2018-02-14",
                "initial_cash": 1_000_000,
                "historical_reconstruction": True,
                "data_version_id": ver_b,
            },
        )
        saved_b = (await client.get(f"/api/v1/backtests/runs/{run_b}/request")).json()[
            "data"
        ]
        rows_b = await env.participation_rows(
            client, run_b, saved_b["participation_summary"]
        )
        delisted_b = [
            r
            for r in rows_b
            if r["instrument_id"] == 2009271 and r["status"] == "delisted"
        ]
        assert [r["trade_date"] for r in delisted_b] == ["2018-02-14"]
        expected_etf_rule_b = (
            "已终止上市 2018-02-14; 持仓保留, "
            "估值锚定 2018-02-13 收盘 3.85 元; 无终止上市清算会计证据"
        )
        assert expected_etf_rule_b in (delisted_b[0]["execution_rule"] or "")
        rep_b = (await client.get(f"/api/v1/backtests/runs/{run_b}/report")).json()[
            "data"
        ]
        entry_b = [
            f for f in rep_b["fee_statement"]["fills"] if f["instrument_id"] == 2009271
        ]
        assert len(entry_b) > 0
        assert not any(
            f["direction"] == "sell" and f["trade_date"] >= "2018-02-14"
            for f in entry_b
        )
        held_b = _assert_exit_held(rep_b, 2009271)
        assert held_b["quantity"] == sum(
            f["quantity"] if f["direction"] == "buy" else -f["quantity"]
            for f in entry_b
        )
        assert held_b["market_value"] == pytest.approx(
            held_b["quantity"] * 3.85, abs=1e-6
        )


# ---------------------------------------------------------------------------
# 3. Stock status (halt, ST 5% band, zero-volume) (backtest-status.spec.ts)
# ---------------------------------------------------------------------------


def _seed_stock_status_fixture(
    env: BacktestAsgiEnv,
) -> tuple[tuple[str, str], pl.DataFrame, pl.DataFrame]:
    period = ("2014-10-01", "2014-11-28")
    stocks_meta = ((1007561, "000001.SZ"), (1007562, "002001.SZ"))
    env.retain_empty_dividends(period)
    for iid, ticker in stocks_meta:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="历史状态固定样例",
                exchange="SZSE",
                asset_class="stock",
                list_date="2000-01-01",
            ),
        )
    env.create_universe(
        "status_fixture",
        "历史状态固定样例",
        [
            {"instrument_id": iid, "effective_from": period[0], "source": "synthetic"}
            for iid, _ in stocks_meta
        ],
    )
    calendar = pl.DataFrame(
        {"trade_date": pl.date_range(date(2014, 10, 1), date(2014, 11, 28), eager=True)}
    ).with_columns((pl.col("trade_date").dt.weekday() <= 5).alias("is_open"))
    env.retain_payload("calendar", calendar, period=period)
    days = calendar.filter(pl.col("is_open"))["trade_date"].to_list()
    prices = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "trade_date": day,
                "knowledge_date": day + timedelta(days=1),
                "open": 10.0,
                "high": 10.0,
                "low": 10.0,
                "close": 10.0,
                "pre_close": 10.0,
                "volume": 0.0
                if ticker == "002001.SZ" and day == date(2014, 10, 23)
                else 1_000_000.0,
                "amount": 0.0
                if ticker == "002001.SZ" and day == date(2014, 10, 23)
                else 100_000.0,
            }
            for ticker in ("000001.SZ", "002001.SZ", "000300.SH")
            for day in days
        ]
    )
    env.retain_payload(
        "index_daily",
        prices.filter(pl.col("source_ticker") == "000300.SH"),
        period=period,
    )
    stocks = prices.filter(pl.col("source_ticker") != "000300.SH")
    halted = (pl.col("source_ticker") == "000001.SZ") & pl.col("trade_date").is_in(
        [date(2014, 10, 21), date(2014, 10, 22)]
    )
    full_status = stocks.select("source_ticker", "trade_date").with_columns(
        halted.alias("is_suspended"),
        pl.lit("").alias("suspend_timing"),
        (
            (pl.col("source_ticker") == "002001.SZ")
            & (pl.col("trade_date") >= date(2014, 10, 21))
        ).alias("is_st"),
        pl.lit("L").alias("list_status"),
    )
    adj_factor = stocks.select(
        "source_ticker", "trade_date", "knowledge_date"
    ).with_columns(pl.lit(1.0).alias("adj_factor"))
    full_stocks = stocks.filter(~halted)
    env.retain_payload(
        "stock_daily",
        full_stocks.filter(
            ~(
                (pl.col("source_ticker") == "000001.SZ")
                & (pl.col("trade_date") == date(2014, 10, 24))
            )
        ),
        period=period,
    )
    env.retain_payload(
        "stock_status",
        full_status.filter(
            ~(
                (pl.col("source_ticker") == "000001.SZ")
                & (pl.col("trade_date") == date(2014, 10, 23))
            )
        ),
        period=period,
    )
    env.retain_payload(
        "stock_limit",
        full_status.filter(~pl.col("is_suspended")).select(
            "source_ticker",
            "trade_date",
            pl.when(pl.col("is_st")).then(10.5).otherwise(11.0).alias("up_limit"),
            pl.when(pl.col("is_st")).then(9.5).otherwise(9.0).alias("down_limit"),
        ),
        period=period,
    )
    env.retain_payload("adj_factor", adj_factor, period=period)
    income = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "report_date": date(2014, 6, 30),
                "knowledge_date": day,
                "net_profit": 40.0
                if (ticker == "000001.SZ") == (day < date(2014, 10, 20))
                else 10.0,
                "revenue": 100.0,
                "eps": 1.0,
            }
            for _, ticker in stocks_meta
            for day in days
        ]
    )
    env.retain_payload("income_statement", income, period=period)
    env.retain_payload(
        "balance_sheet",
        income.select("source_ticker", "report_date", "knowledge_date").with_columns(
            pl.lit(100.0).alias("net_assets")
        ),
        period=period,
    )
    base = env.seed_spec_template("seed_stock_selection_rotation")
    spec = {
        **base,
        "strategy_id": "status_fixture",
        "name": "历史状态固定样例",
        "universe": "status_fixture",
        "signal_expressions": ["quality_roe"],
        "signal_weights": [1.0],
    }
    spec["params"] = {**spec["params"], "top_k": 1, "rebalance_freq": "daily"}
    spec["execution"] = {
        **spec["execution"],
        "frequency": "D",
        "default_order_type": "market_on_close",
    }
    env.create_and_publish_strategy("status_fixture", "历史状态固定样例", spec)
    return period, full_stocks, full_status


@pytest.mark.asyncio
async def test_stock_status_halt_st_and_zero_volume_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    period, full_stocks, full_status = _seed_stock_status_fixture(env)

    prep = HistoryPreparation(
        universe="status_fixture",
        asset_class="stock",
        start="2014-10-01",
        trading_from="2014-10-20",
        end="2014-10-24",
        include_fundamentals=True,
    )
    with pytest.raises(ValueError, match=r"unknown stock status.*1007561.*2014"):
        env.prepare_history(prep)

    env.retain_payload("stock_status", full_status, period=period)
    gap_version = env.prepare_history(prep)

    async with env.client() as client:
        missing_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "status_fixture",
                "strategy_version": 1,
                "start_date": "2014-10-20",
                "end_date": "2014-10-24",
                "initial_cash": 1_000_000,
                "historical_reconstruction": True,
                "data_version_id": gap_version,
            },
        )
        missing_req = (
            await client.get(f"/api/v1/backtests/runs/{missing_id}/request")
        ).json()["data"]
        assert missing_req["data_version_id"] == gap_version

        env.retain_payload("stock_daily", full_stocks, period=period)
        repaired_version = env.prepare_history(prep)
        assert repaired_version != gap_version

        run_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "status_fixture",
                "strategy_version": 1,
                "start_date": "2014-10-20",
                "end_date": "2014-10-24",
                "initial_cash": 1_000_000,
                "historical_reconstruction": True,
                "data_version_id": repaired_version,
            },
        )
        assert run_id != missing_id
        saved = (await client.get(f"/api/v1/backtests/runs/{run_id}/request")).json()[
            "data"
        ]
        assert saved["data_version_id"] == repaired_version
        rows = await env.participation_rows(
            client, run_id, saved["participation_summary"]
        )
        r_halt = next(
            r
            for r in rows
            if r["trade_date"] == "2014-10-21" and r["symbol"] == "000001.SZ"
        )
        assert r_halt["status"] == "suspended"
        assert "停牌估值" in (r_halt["execution_rule"] or "")
        r_st = next(
            r
            for r in rows
            if r["trade_date"] == "2014-10-21" and r["symbol"] == "002001.SZ"
        )
        assert "涨跌幅 5%" in (r_st["execution_rule"] or "")
        assert "ST 风险警示" in (r_st["execution_rule"] or "")
        r_zv = next(
            r
            for r in rows
            if r["trade_date"] == "2014-10-23" and r["symbol"] == "002001.SZ"
        )
        assert r_zv["status"] == "zero_volume"

        report = (await client.get(f"/api/v1/backtests/runs/{run_id}/report")).json()[
            "data"
        ]
        fills = report["fee_statement"]["fills"]
        assert any(
            f["instrument_id"] == 1007561
            and f["trade_date"] == "2014-10-20"
            and f["direction"] == "buy"
            for f in fills
        )
        assert not any(
            f["instrument_id"] == 1007561
            and f["trade_date"] in ("2014-10-21", "2014-10-22")
            for f in fills
        )
        assert any(
            f["instrument_id"] == 1007561
            and f["trade_date"] >= "2014-10-23"
            and f["direction"] == "sell"
            for f in fills
        )
        assert not any(
            f["instrument_id"] == 1007562 and f["trade_date"] == "2014-10-23"
            for f in fills
        )
        assert (
            await client.get(f"/api/v1/backtests/runs/{missing_id}/request")
        ).json()["data"] == missing_req


# ---------------------------------------------------------------------------
# 4. Six ETF categories & order ceilings (backtest-etf-history.spec.ts)
# ---------------------------------------------------------------------------


def _seed_six_etf_categories_fixture(
    env: BacktestAsgiEnv,
) -> tuple[pl.DataFrame, str]:
    period = ("2020-06-01", "2020-10-02")
    etfs = (
        (2008001, "159915.SZ", "2011-12-09", 2.0),
        (2008002, "511010.SH", "2013-03-25", 100.0),
        (2008003, "518880.SH", "2013-07-29", 4.0),
        (2008004, "510900.SH", "2012-10-22", 1.0),
        (2008005, "511880.SH", "2013-04-18", 100.0),
        (2008006, "159985.SZ", "2019-12-05", 1.0),
    )
    for iid, ticker, listed, _ in etfs:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="ETF六类固定样例",
                exchange="SZSE" if ticker.endswith(".SZ") else "SSE",
                asset_class="etf",
                list_date=listed,
            ),
        )
    env.create_universe(
        "etf_history_fixture",
        "ETF六类历史规则固定样例",
        [
            {"instrument_id": iid, "effective_from": period[0], "source": "synthetic"}
            for iid, _, _, _ in etfs
        ],
    )
    days = pl.date_range(date(2020, 6, 1), date(2020, 10, 2), eager=True)
    env.retain_payload(
        "calendar",
        pl.DataFrame({"trade_date": days, "is_open": days.dt.weekday() <= 5}),
        period=period,
    )
    rows = []
    for _, ticker, _, base_px in (*etfs, (0, "000300.SH", "2005-04-08", 10.0)):
        prev = base_px
        for i, d in enumerate(day for day in days if day.weekday() < 5):
            px = round(base_px * (1 + i * 0.001), 3)
            rows.append(
                {
                    "source_ticker": ticker,
                    "trade_date": d,
                    "knowledge_date": d + timedelta(days=1),
                    "open": px,
                    "high": px,
                    "low": px,
                    "close": px,
                    "pre_close": prev,
                    "volume": 1e9,
                    "amount": 1e9 * px / 10,
                }
            )
            prev = px
    prices = pl.DataFrame(rows)
    etf_bars = prices.filter(pl.col("source_ticker") != "000300.SH")
    env.retain_payload("etf_daily", etf_bars, period=period)
    env.retain_payload(
        "index_daily",
        prices.filter(pl.col("source_ticker") == "000300.SH"),
        period=period,
    )
    env.retain_payload(
        "fund_adj",
        etf_bars.select("source_ticker", "trade_date", "knowledge_date").with_columns(
            pl.lit(1.0).alias("adj_factor")
        ),
        period=period,
    )
    today = datetime.now(UTC).date().isoformat()
    base_ref = default_etf_reference_rows(tuple(t for _, t, _, _ in etfs))
    broken_ref = base_ref.filter(
        ~(
            (pl.col("source_ticker") == "159985.SZ")
            & (pl.col("field") == "trading_category")
        )
    )
    env.retain_payload(
        "etf_reference", broken_ref, source="config", period=(today, today)
    )

    base_spec = env.seed_spec_template("seed_etf_industry_rotation")
    for kind in ("market", "market_on_close"):
        strat_id = f"etf_history_{kind}_fixture"
        spec = {
            **base_spec,
            "strategy_id": strat_id,
            "name": "ETF六类历史规则固定样例",
            "universe": "etf_history_fixture",
            "signal_expressions": ["momentum_1m"],
            "signal_weights": [1.0],
        }
        spec["selector"] = {**spec["selector"], "params": {"k": 6}}
        spec["params"] = {**spec["params"], "top_k": 6, "rebalance_freq": "daily"}
        spec["execution"] = {
            **spec["execution"],
            "frequency": "D",
            "default_order_type": kind,
        }
        env.create_and_publish_strategy(strat_id, spec["name"], spec)
    return base_ref, today


@pytest.mark.asyncio
async def test_six_etf_categories_dated_rules_ceilings_and_close_orders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    base_ref, today = _seed_six_etf_categories_fixture(env)

    prep = HistoryPreparation(
        universe="etf_history_fixture",
        asset_class="etf",
        start="2020-06-01",
        trading_from="2020-08-21",
        end="2020-08-26",
    )
    with pytest.raises(
        ValueError,
        match=r"missing/ambiguous ETF rule.*2008006.*2020-08-21.*trading_category",
    ):
        env.prepare_history(prep)

    repaired_ref = base_ref.with_columns(
        (pl.col("basis") + " ; synthetic repair receipt").alias("basis")
    )
    env.retain_payload(
        "etf_reference", repaired_ref, source="config", period=(today, today)
    )
    version = env.prepare_history(prep)

    async with env.client() as client:
        run_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "etf_history_market_fixture",
                "strategy_version": 1,
                "start_date": "2020-08-21",
                "end_date": "2020-08-26",
                "initial_cash": 1_000_000,
                "historical_reconstruction": True,
                "data_version_id": version,
            },
        )
        req = (await client.get(f"/api/v1/backtests/runs/{run_id}/request")).json()[
            "data"
        ]
        assert req["data_version_id"] == version
        assert len(req["members"]) == 6
        assert any(
            s["dataset"] == "etf_reference"
            and s["source"] == "config"
            and s["verified"]
            for s in req["sources"]
        )
        rows = await env.participation_rows(
            client, run_id, req["participation_summary"]
        )
        r_159915_21 = next(
            r
            for r in rows
            if r["trade_date"] == "2020-08-21" and r["symbol"] == "159915.SZ"
        )
        assert "涨跌幅 10%" in (r_159915_21["execution_rule"] or "")
        assert "T+1" in (r_159915_21["execution_rule"] or "")
        r_159915_24 = next(
            r
            for r in rows
            if r["trade_date"] == "2020-08-24" and r["symbol"] == "159915.SZ"
        )
        assert "涨跌幅 20%" in (r_159915_24["execution_rule"] or "")
        rules_24 = [
            r["execution_rule"] or "" for r in rows if r["trade_date"] == "2020-08-24"
        ]
        for cat in ("债券 ETF", "黄金 ETF", "跨境 ETF", "货币 ETF", "商品期货 ETF"):
            assert any(cat in rule and "T+0" in rule for rule in rules_24)

        rep = (await client.get(f"/api/v1/backtests/runs/{run_id}/report")).json()[
            "data"
        ]
        fills = rep["fee_statement"]["fills"]
        for iid in range(2008001, 2008007):
            assert any(f["instrument_id"] == iid and f["quantity"] > 0 for f in fills)
        assert all(f["stamp_duty"] == 0 and f["transfer_fee"] == 0 for f in fills)

        # Oversized ceiling rejection across all 6 ETFs
        huge_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "etf_history_market_fixture",
                "strategy_version": 1,
                "start_date": "2020-08-21",
                "end_date": "2020-08-26",
                "initial_cash": 10_000_000_000,
                "historical_reconstruction": True,
                "data_version_id": version,
            },
        )
        huge_audit = (
            await client.get(f"/api/v1/backtests/runs/{huge_id}/audit")
        ).json()["data"]
        for iid in range(2008001, 2008007):
            assert any(
                r["instrument_id"] == iid
                and r["payload"].get("reason") == "order_quantity_exceeds_dated_maximum"
                for r in huge_audit
            )

        # SSE market_on_close unsupported while SZSE market_on_close fills
        close_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "etf_history_market_on_close_fixture",
                "strategy_version": 1,
                "start_date": "2020-08-21",
                "end_date": "2020-08-26",
                "initial_cash": 1_000_000,
                "historical_reconstruction": True,
                "data_version_id": version,
            },
        )
        close_audit = (
            await client.get(f"/api/v1/backtests/runs/{close_id}/audit")
        ).json()["data"]
        for iid in (2008002, 2008003, 2008004, 2008005):
            assert any(
                r["instrument_id"] == iid
                and r["payload"].get("reason") == "unsupported_order_type"
                for r in close_audit
            )
        close_rep = (
            await client.get(f"/api/v1/backtests/runs/{close_id}/report")
        ).json()["data"]
        for iid in (2008001, 2008006):
            assert any(
                f["instrument_id"] == iid for f in close_rep["fee_statement"]["fills"]
            )


# ---------------------------------------------------------------------------
# 5. Financial factors PIT (backtest-financial-factors.spec.ts)
# ---------------------------------------------------------------------------


def _seed_financial_factors_fixture(
    env: BacktestAsgiEnv,
) -> tuple[
    tuple[str, str],
    int,
    int,
    tuple[str, str],
    date,
    date,
    Callable[[list[dict[str, object]] | None], pl.DataFrame],
]:
    period = ("2026-09-01", "2026-11-30")
    stock_a, stock_b = 1_003_001, 1_003_002
    tickers = ("000001.SZ", "600001.SH")
    report_d = date(2026, 6, 30)
    a_ann = date(2026, 10, 7)
    b_ann = date(2026, 10, 13)
    b_rev = date(2026, 10, 20)
    b_sentinel = date(2026, 12, 31)
    b_late = date(2026, 10, 23)

    env.retain_empty_dividends(period)
    for iid, ticker, listed in zip(
        (stock_a, stock_b), tickers, ("1991-04-03", "1990-12-19"), strict=True
    ):
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="财务因子固定样例",
                exchange="SZSE" if ticker.endswith(".SZ") else "SSE",
                asset_class="stock",
                list_date=listed,
            ),
        )
    env.create_universe(
        "financial_factors_fixture",
        "财务因子固定样例",
        [
            {
                "instrument_id": iid,
                "effective_from": "2026-09-01",
                "source": "synthetic",
            }
            for iid in (stock_a, stock_b)
        ],
    )
    all_days = pl.date_range(date(2026, 9, 1), date(2026, 12, 31), eager=True)
    calendar = pl.DataFrame({"trade_date": all_days}).with_columns(
        (
            (pl.col("trade_date").dt.weekday() <= 5)
            & ~pl.col("trade_date").is_between(date(2026, 10, 1), date(2026, 10, 7))
        ).alias("is_open")
    )
    env.retain_payload("calendar", calendar, period=("2026-09-01", "2026-12-31"))
    days = calendar.filter(pl.col("is_open"))["trade_date"].to_list()
    prices = pl.concat(
        [
            pl.DataFrame(
                {
                    "source_ticker": [t] * len(days),
                    "trade_date": days,
                    "knowledge_date": [d + timedelta(days=1) for d in days],
                    "open": [10.0] * len(days),
                    "high": [10.0] * len(days),
                    "low": [10.0] * len(days),
                    "close": [10.0] * len(days),
                    "pre_close": [10.0] * len(days),
                    "volume": [10000000.0] * len(days),
                    "amount": [1000000.0] * len(days),
                }
            )
            for t in (*tickers, "000300.SH")
        ]
    )
    stock_prices = prices.filter(pl.col("source_ticker").is_in(tickers))
    env.retain_payload("stock_daily", stock_prices, period=period)
    env.retain_payload(
        "index_daily",
        prices.filter(pl.col("source_ticker") == "000300.SH"),
        period=period,
    )
    env.retain_payload(
        "adj_factor",
        prices.select("source_ticker", "trade_date", "knowledge_date").with_columns(
            pl.lit(1.0).alias("adj_factor")
        ),
        period=period,
    )
    env.retain_payload(
        "stock_status",
        stock_prices.select("source_ticker", "trade_date").with_columns(
            pl.lit(False).alias("is_st"),
            pl.lit(False).alias("is_suspended"),
            pl.lit("L").alias("list_status"),
        ),
        period=period,
    )
    env.retain_payload(
        "stock_limit",
        stock_prices.select("source_ticker", "trade_date").with_columns(
            pl.lit(11.0).alias("up_limit"), pl.lit(9.0).alias("down_limit")
        ),
        period=period,
    )

    def _income(extra: list[dict[str, object]] | None = None) -> pl.DataFrame:
        return pl.DataFrame(
            [
                {
                    "source_ticker": tickers[0],
                    "report_date": report_d,
                    "knowledge_date": a_ann,
                    "net_profit": 10.0,
                    "revenue": 100.0,
                    "eps": 1.0,
                },
                {
                    "source_ticker": tickers[1],
                    "report_date": report_d,
                    "knowledge_date": b_ann,
                    "net_profit": 20.0,
                    "revenue": 100.0,
                    "eps": 1.0,
                },
                {
                    "source_ticker": tickers[1],
                    "report_date": report_d,
                    "knowledge_date": b_rev,
                    "net_profit": 5.0,
                    "revenue": 100.0,
                    "eps": 1.0,
                },
                {
                    "source_ticker": tickers[1],
                    "report_date": report_d,
                    "knowledge_date": b_sentinel,
                    "net_profit": 999.0,
                    "revenue": 100.0,
                    "eps": 1.0,
                },
                *(extra or []),
            ],
            schema={
                "source_ticker": pl.String,
                "report_date": pl.Date,
                "knowledge_date": pl.Date,
                "net_profit": pl.Float64,
                "revenue": pl.Float64,
                "eps": pl.Float64,
            },
        )

    balance = pl.DataFrame(
        [
            {
                "source_ticker": t,
                "report_date": report_d,
                "knowledge_date": kd,
                "net_assets": 100.0,
            }
            for t, kd in (
                (tickers[0], a_ann),
                (tickers[1], b_ann),
                (tickers[1], b_rev),
                (tickers[1], b_sentinel),
            )
        ],
        schema={
            "source_ticker": pl.String,
            "report_date": pl.Date,
            "knowledge_date": pl.Date,
            "net_assets": pl.Float64,
        },
    )
    env.retain_payload("income_statement", _income(), period=period)
    env.retain_payload("balance_sheet", balance, period=period)

    base = env.seed_spec_template("seed_stock_selection_rotation")
    spec = {
        **base,
        "strategy_id": "financial_factors_fixture",
        "name": "财务因子固定样例",
        "universe": "financial_factors_fixture",
        "signal_expressions": ["quality_roe"],
        "signal_weights": [1.0],
    }
    spec["params"] = {**spec["params"], "top_k": 1, "rebalance_freq": "daily"}
    spec["execution"] = {
        **spec["execution"],
        "frequency": "D",
        "default_order_type": "market_on_close",
    }
    env.create_and_publish_strategy(
        "financial_factors_fixture", "财务因子固定样例", spec
    )
    return period, stock_a, stock_b, tickers, report_d, b_late, _income


@pytest.mark.pit
@pytest.mark.asyncio
async def test_financial_factors_pit_announcement_revision_sentinel_and_late_arrival(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    period, stock_a, stock_b, tickers, report_d, b_late, build_income = (
        _seed_financial_factors_fixture(env)
    )

    prep = HistoryPreparation(
        universe="financial_factors_fixture",
        asset_class="stock",
        start="2026-09-01",
        trading_from="2026-09-28",
        end="2026-11-06",
        include_fundamentals=True,
    )
    ver_1 = env.prepare_history(prep)

    async with env.client() as client:
        # Window before first disclosure is refused with 422
        refused = await client.post(
            "/api/v1/backtests/runs",
            json={
                "strategy_id": "financial_factors_fixture",
                "strategy_version": 1,
                "start_date": "2026-09-29",
                "end_date": "2026-11-06",
                "initial_cash": 250000,
                "historical_reconstruction": True,
                "data_version_id": ver_1,
            },
        )
        assert refused.status_code == 422
        assert "信息截止 2026-09-28" in refused.json()["detail"]

        orig_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "financial_factors_fixture",
                "strategy_version": 1,
                "start_date": "2026-10-08",
                "end_date": "2026-11-06",
                "initial_cash": 250000,
                "historical_reconstruction": True,
                "data_version_id": ver_1,
            },
        )
        orig_req = (
            await client.get(f"/api/v1/backtests/runs/{orig_id}/request")
        ).json()["data"]
        orig_rep = (
            await client.get(f"/api/v1/backtests/runs/{orig_id}/report")
        ).json()["data"]
        orig_trades = (
            await client.get(f"/api/v1/backtests/runs/{orig_id}/trades")
        ).json()["data"]
        nav = (await client.get(f"/api/v1/backtests/runs/{orig_id}/nav")).json()["data"]
        assert orig_req["input_status"] == "ready"
        assert orig_req["members"] == ["000001.SZ", "600001.SH"]
        assert any(s["dataset"] == "income_statement" for s in orig_req["sources"])
        assert any(s["dataset"] == "balance_sheet" for s in orig_req["sources"])
        assert len(nav) > 0

        b_trades = [t for t in orig_trades if t["instrument_id"] == stock_b]
        assert len(b_trades) == 1
        assert b_trades[0]["entry_date"] == "2026-10-14"
        assert b_trades[0]["exit_date"] == "2026-10-21"
        a_exits = [t["exit_date"] for t in orig_trades if t["instrument_id"] == stock_a]
        assert "2026-10-14" in a_exits
        assert all(d <= "2026-10-21" for d in a_exits)

        # Late-arriving revision keeps frozen run immutable and flips new run
        env.retain_payload(
            "income_statement",
            build_income(
                [
                    {
                        "source_ticker": tickers[1],
                        "report_date": report_d,
                        "knowledge_date": b_late,
                        "net_profit": 30.0,
                        "revenue": 100.0,
                        "eps": 1.0,
                    }
                ]
            ),
            period=period,
        )
        ver_2 = env.prepare_history(prep)
        assert (await client.get(f"/api/v1/backtests/runs/{orig_id}/request")).json()[
            "data"
        ] == orig_req
        assert (await client.get(f"/api/v1/backtests/runs/{orig_id}/report")).json()[
            "data"
        ] == orig_rep
        assert (await client.get(f"/api/v1/backtests/runs/{orig_id}/trades")).json()[
            "data"
        ] == orig_trades

        new_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "financial_factors_fixture",
                "strategy_version": 1,
                "start_date": "2026-10-08",
                "end_date": "2026-11-06",
                "initial_cash": 250000,
                "historical_reconstruction": True,
                "data_version_id": ver_2,
            },
        )
        assert new_id != orig_id
        new_trades = (
            await client.get(f"/api/v1/backtests/runs/{new_id}/trades")
        ).json()["data"]
        flip = next(
            t
            for t in new_trades
            if t["instrument_id"] == stock_a and t["entry_date"] == "2026-10-21"
        )
        assert flip["exit_date"] == "2026-10-26"
        b_reentry = [t for t in new_trades if t["instrument_id"] == stock_b]
        assert [t["entry_date"] for t in b_reentry] == ["2026-10-14"]
