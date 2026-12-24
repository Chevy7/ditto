"""ASGI integration tests sunken from backtest-chinext.spec.ts & backtest-star.spec.ts.

Preserves all backend board-rule epoch, IPO 5th/6th session, order ceiling,
fee reconciliation, audit rejection, and snapshot immutability assertions without
Chromium or Vite.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from apps.backend.tests.fixtures.lake_v2_seed import InstrumentRegistration
from apps.backend.tests.integration.backtest._harness import (
    BacktestAsgiEnv,
    HistoryPreparation,
)

# ---------------------------------------------------------------------------
# ChiNext seeding
# ---------------------------------------------------------------------------

_CHINEXT_PERIOD = ("2020-07-01", "2020-11-30")
_CHINEXT_STOCKS = (
    (1003001, "300750.SZ", "2018-06-11"),
    (1003002, "300122.SZ", "2010-09-28"),
    (1003003, "300896.SZ", "2020-09-28"),
)
_CHINEXT_PREP = HistoryPreparation(
    universe="chinext_fixture",
    asset_class="stock",
    start="2020-07-01",
    trading_from="2020-08-20",
    end="2020-10-14",
    include_fundamentals=True,
)


def _seed_chinext(env: BacktestAsgiEnv) -> pl.DataFrame:
    env.retain_empty_dividends(_CHINEXT_PERIOD)
    for iid, ticker, listed in _CHINEXT_STOCKS:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="创业板历史规则固定样例",
                exchange="SZSE",
                asset_class="stock",
                list_date=listed,
            ),
        )
    env.create_universe(
        "chinext_fixture",
        "创业板历史规则固定样例",
        [
            {
                "instrument_id": iid,
                "effective_from": _CHINEXT_PERIOD[0],
                "source": "synthetic",
            }
            for iid, _, _ in _CHINEXT_STOCKS
        ],
    )
    all_days = pl.date_range(date(2020, 7, 1), date(2020, 11, 30), eager=True)
    calendar = pl.DataFrame({"trade_date": all_days}).with_columns(
        (
            (pl.col("trade_date").dt.weekday() <= 5)
            & ~pl.col("trade_date").is_between(date(2020, 10, 1), date(2020, 10, 8))
        ).alias("is_open")
    )
    env.retain_payload("calendar", calendar, period=_CHINEXT_PERIOD)
    days = calendar.filter(pl.col("is_open"))["trade_date"].to_list()
    rows = []
    for _, ticker, listed in (*_CHINEXT_STOCKS, (0, "000300.SH", "2000-01-01")):
        previous = 10.0
        for day in days:
            if day.isoformat() < listed:
                continue
            price = 10.0
            if ticker == "300750.SZ":
                price = {
                    date(2020, 8, 21): 11.0,
                    date(2020, 8, 24): 12.1,
                    date(2020, 8, 25): 14.52,
                }.get(day, 10.0 if day < date(2020, 8, 21) else 14.0)
            if ticker == "300122.SZ":
                price = (
                    10.0
                    if day < date(2020, 8, 21)
                    else (11.0 if day < date(2020, 8, 25) else 13.2)
                )
            if ticker == "300896.SZ":
                price = 12.0 if day < date(2020, 10, 13) else 14.4
            rows.append(
                {
                    "source_ticker": ticker,
                    "trade_date": day,
                    "knowledge_date": day + timedelta(days=1),
                    "open": price,
                    "high": price,
                    "low": price,
                    "close": price,
                    "pre_close": previous,
                    "volume": 10000000.0,
                    "amount": 1000000.0,
                }
            )
            previous = price
    prices = pl.DataFrame(rows)
    stocks = prices.filter(pl.col("source_ticker") != "000300.SH")
    env.retain_payload("stock_daily", stocks, period=_CHINEXT_PERIOD)
    env.retain_payload(
        "index_daily",
        prices.filter(pl.col("source_ticker") == "000300.SH"),
        period=_CHINEXT_PERIOD,
    )
    env.retain_payload(
        "adj_factor",
        stocks.select("source_ticker", "trade_date", "knowledge_date").with_columns(
            pl.lit(1.0).alias("adj_factor")
        ),
        period=_CHINEXT_PERIOD,
    )
    env.retain_payload(
        "stock_status",
        stocks.select("source_ticker", "trade_date").with_columns(
            pl.lit(False).alias("is_st"),
            pl.lit(False).alias("is_suspended"),
            pl.lit("L").alias("list_status"),
        ),
        period=_CHINEXT_PERIOD,
    )
    band = pl.when(pl.col("trade_date") < date(2020, 8, 24)).then(0.1).otherwise(0.2)
    limits = (
        stocks.select("source_ticker", "trade_date", "pre_close")
        .with_columns(
            (pl.col("pre_close") * (1 + band)).round(2).alias("up_limit"),
            (pl.col("pre_close") * (1 - band)).round(2).alias("down_limit"),
        )
        .drop("pre_close")
    )
    env.retain_payload(
        "stock_limit",
        limits.with_columns(
            pl.when(
                (pl.col("source_ticker") == "300750.SZ")
                & (pl.col("trade_date") == date(2020, 8, 24))
            )
            .then(12.1)
            .otherwise(pl.col("up_limit"))
            .alias("up_limit")
        ),
        period=_CHINEXT_PERIOD,
    )
    income = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "report_date": date(2020, 6, 30),
                "knowledge_date": day,
                "net_profit": (
                    40.0
                    if day < date(2020, 10, 9) or day >= date(2020, 10, 12)
                    else 5.0
                )
                if ticker == "300896.SZ"
                else (20.0 if (i + j) % 2 else 10.0),
                "revenue": 100.0,
                "eps": 1.0,
            }
            for j, (_, ticker, _) in enumerate(_CHINEXT_STOCKS)
            for i, day in enumerate(days)
        ]
    )
    env.retain_payload("income_statement", income, period=_CHINEXT_PERIOD)
    env.retain_payload(
        "balance_sheet",
        income.select("source_ticker", "report_date", "knowledge_date").with_columns(
            pl.lit(100.0).alias("net_assets")
        ),
        period=_CHINEXT_PERIOD,
    )
    base_spec = env.seed_spec_template("seed_stock_selection_rotation")
    for order_type in ("market_on_close", "market"):
        strategy_id = f"chinext_{order_type}_fixture"
        spec: dict[str, Any] = {
            **base_spec,
            "strategy_id": strategy_id,
            "name": "创业板历史规则固定样例",
            "universe": "chinext_fixture",
            "signal_expressions": ["quality_roe"],
            "signal_weights": [1.0],
        }
        spec["params"] = {**spec["params"], "top_k": 1, "rebalance_freq": "daily"}
        execution: dict[str, Any] = {
            **spec["execution"],
            "frequency": "D",
            "default_order_type": order_type,
        }
        execution["cost_model"] = {
            **execution["cost_model"],
            "slippage_bps": 0.0,
        }
        spec["execution"] = execution
        env.create_and_publish_strategy(strategy_id, spec["name"], spec)
    return limits


def _assert_cash_and_statutory_fees(
    report: dict[str, Any], initial_cash: float
) -> None:
    cash = initial_cash
    for fill in report["fee_statement"]["fills"]:
        amount = fill["price"] * fill["quantity"]
        expected_stamp = amount * 0.001 if fill["direction"] == "sell" else 0.0
        assert fill["stamp_duty"] == pytest.approx(expected_stamp, abs=1e-8)
        assert fill["transfer_fee"] == pytest.approx(amount * 0.00002, abs=1e-8)
        cash += (-amount if fill["direction"] == "buy" else amount) - fill["total_fee"]
    assert report["fee_statement"]["final_cash"] == pytest.approx(cash, abs=1e-8)


async def _assert_chinext_repaired_run(
    env: BacktestAsgiEnv,
    client: Any,
    *,
    run_id: str,
    repaired_version: str,
) -> None:
    saved = (await client.get(f"/api/v1/backtests/runs/{run_id}/request")).json()[
        "data"
    ]
    assert saved["data_version_id"] == repaired_version
    rows = await env.participation_rows(client, run_id, saved["participation_summary"])
    row_21 = next(
        r
        for r in rows
        if r["trade_date"] == "2020-08-21" and r["symbol"] == "300750.SZ"
    )
    assert "涨跌幅 10%" in (row_21["execution_rule"] or "")
    row_24 = next(
        r
        for r in rows
        if r["trade_date"] == "2020-08-24" and r["symbol"] == "300750.SZ"
    )
    assert "涨跌幅 20%" in (row_24["execution_rule"] or "")

    report = (await client.get(f"/api/v1/backtests/runs/{run_id}/report")).json()[
        "data"
    ]
    fills = report["fee_statement"]["fills"]
    assert any(
        f["instrument_id"] == 1003001
        and f["trade_date"] == "2020-08-24"
        and f["direction"] == "buy"
        and f["price"] == pytest.approx(12.1)
        for f in fills
    )
    assert any(f["trade_date"] < "2020-08-24" for f in fills)
    assert any(f["trade_date"] >= "2020-08-24" for f in fills)
    _assert_cash_and_statutory_fees(report, 250000.0)

    audit = (await client.get(f"/api/v1/backtests/runs/{run_id}/audit")).json()["data"]
    for day in ("2020-08-21", "2020-08-25"):
        assert any(
            r["trade_date"] == day
            and r["instrument_id"] == 1003002
            and r["payload"].get("reason") == "limit_up_no_buy"
            for r in audit
        )


@pytest.mark.asyncio
async def test_chinext_reform_ipo_and_order_ceilings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    repaired_limits = _seed_chinext(env)

    async with env.client() as client:
        strategy = "chinext_market_on_close_fixture"
        refused = await client.post(
            "/api/v1/backtests/runs",
            json={
                "strategy_id": strategy,
                "strategy_version": 1,
                "historical_reconstruction": True,
                "start_date": "2020-08-20",
                "end_date": "2020-08-28",
                "initial_cash": 250000,
            },
        )
        assert refused.status_code == 422
        refused_body = refused.json()
        assert refused_body["error_code"] == "BACKTEST_INPUT_REFUSED"
        assert (
            "no completed canonical data; prepare data first" in refused_body["detail"]
        )

        disputed_version = env.prepare_history(_CHINEXT_PREP)
        original_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": strategy,
                "strategy_version": 1,
                "historical_reconstruction": True,
                "data_version_id": disputed_version,
                "start_date": "2020-08-20",
                "end_date": "2020-08-28",
                "initial_cash": 250000,
            },
        )
        original = (
            await client.get(f"/api/v1/backtests/runs/{original_id}/request")
        ).json()["data"]
        assert original["data_version_id"] == disputed_version
        disputed_rows = await env.participation_rows(
            client, original_id, original["participation_summary"]
        )
        assert any(
            row["trade_date"] == "2020-08-24"
            and row["instrument_id"] == 1003001
            and row["execution_gap"] == "unverified_price_limit"
            for row in disputed_rows
        )
        disputed_report = (
            await client.get(f"/api/v1/backtests/runs/{original_id}/report")
        ).json()["data"]
        assert not any(
            fill["trade_date"] == "2020-08-24" and fill["instrument_id"] == 1003001
            for fill in disputed_report["fee_statement"]["fills"]
        )

        # Repair stock_limit and publish a new snapshot
        env.retain_payload("stock_limit", repaired_limits, period=_CHINEXT_PERIOD)
        repaired_version = env.prepare_history(_CHINEXT_PREP)
        assert repaired_version != disputed_version

        run_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": strategy,
                "strategy_version": 1,
                "historical_reconstruction": True,
                "data_version_id": repaired_version,
                "start_date": "2020-08-20",
                "end_date": "2020-08-28",
                "initial_cash": 250000,
            },
        )
        assert run_id != original_id
        await _assert_chinext_repaired_run(
            env, client, run_id=run_id, repaired_version=repaired_version
        )
        # Original run stays immutable
        assert (
            await client.get(f"/api/v1/backtests/runs/{original_id}/request")
        ).json()["data"] == original

        # IPO 5th/6th session across National Day closure
        for kind in ("market_on_close", "market"):
            ipo_id = await env.submit_and_wait(
                client,
                {
                    "strategy_id": f"chinext_{kind}_fixture",
                    "strategy_version": 1,
                    "historical_reconstruction": True,
                    "data_version_id": repaired_version,
                    "start_date": "2020-10-09",
                    "end_date": "2020-10-14",
                    "initial_cash": 250000,
                },
            )
            ipo_req = (
                await client.get(f"/api/v1/backtests/runs/{ipo_id}/request")
            ).json()["data"]
            ipo_rows = await env.participation_rows(
                client, ipo_id, ipo_req["participation_summary"]
            )
            r12 = next(
                r
                for r in ipo_rows
                if r["trade_date"] == "2020-10-12" and r["symbol"] == "300896.SZ"
            )
            assert "无日涨跌幅限制" in (r12["execution_rule"] or "")
            assert "不接受市价申报" in (r12["execution_rule"] or "")
            r13 = next(
                r
                for r in ipo_rows
                if r["trade_date"] == "2020-10-13" and r["symbol"] == "300896.SZ"
            )
            assert "涨跌幅 20%" in (r13["execution_rule"] or "")

            ipo_report = (
                await client.get(f"/api/v1/backtests/runs/{ipo_id}/report")
            ).json()["data"]
            ipo_audit = (
                await client.get(f"/api/v1/backtests/runs/{ipo_id}/audit")
            ).json()["data"]
            if kind == "market_on_close":
                assert any(
                    f["instrument_id"] == 1003003 and f["trade_date"] == "2020-10-09"
                    for f in ipo_report["fee_statement"]["fills"]
                )
            else:
                assert any(
                    r["instrument_id"] == 1003003
                    and r["payload"].get("reason") == "unsupported_order_type"
                    for r in ipo_audit
                )
            assert any(
                r["trade_date"] == "2020-10-13"
                and r["instrument_id"] == 1003003
                and r["payload"].get("reason") == "limit_up_no_buy"
                for r in ipo_audit
            )

        # Oversized submission retains rejection instead of partial fills
        oversized_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "chinext_market_on_close_fixture",
                "strategy_version": 1,
                "historical_reconstruction": True,
                "data_version_id": repaired_version,
                "start_date": "2020-10-09",
                "end_date": "2020-10-12",
                "initial_cash": 100000000,
            },
        )
        oversized_audit = (
            await client.get(f"/api/v1/backtests/runs/{oversized_id}/audit")
        ).json()["data"]
        assert any(
            r["payload"].get("reason") == "order_quantity_exceeds_dated_maximum"
            and r["payload"].get("final_quantity") == 0
            for r in oversized_audit
        )


# ---------------------------------------------------------------------------
# STAR seeding
# ---------------------------------------------------------------------------

_STAR_PERIOD = ("2019-06-01", "2019-08-30")
_STAR_CONTROL_TICKER = "600000.SH"
_STAR_STOCKS = (
    (1006881, "688001.SH", "2019-07-22"),
    (1006882, _STAR_CONTROL_TICKER, "1999-11-10"),
)
_STAR_PREP = HistoryPreparation(
    universe="star_fixture",
    asset_class="stock",
    start="2019-06-01",
    trading_from="2019-07-19",
    end="2019-07-30",
    include_fundamentals=True,
)


def _seed_star(env: BacktestAsgiEnv) -> pl.DataFrame:
    env.retain_empty_dividends(_STAR_PERIOD)
    for iid, ticker, listed in _STAR_STOCKS:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="科创板历史规则固定样例",
                exchange="SSE",
                asset_class="stock",
                list_date=listed,
            ),
        )
    env.create_universe(
        "star_fixture",
        "科创板历史规则固定样例",
        [
            {
                "instrument_id": iid,
                "effective_from": _STAR_PERIOD[0],
                "source": "synthetic",
            }
            for iid, _, _ in _STAR_STOCKS
        ],
    )
    all_days = pl.date_range(date(2019, 6, 1), date(2019, 8, 30), eager=True)
    calendar = pl.DataFrame({"trade_date": all_days}).with_columns(
        (pl.col("trade_date").dt.weekday() <= 5).alias("is_open")
    )
    env.retain_payload("calendar", calendar, period=_STAR_PERIOD)
    days = calendar.filter(pl.col("is_open"))["trade_date"].to_list()
    rows = []
    for _, ticker, listed in (*_STAR_STOCKS, (0, "000300.SH", "2000-01-01")):
        previous = 10.0
        for day in days:
            if day.isoformat() < listed:
                continue
            price = (
                (12.0 if day < date(2019, 7, 29) else 14.4)
                if ticker == "688001.SH"
                else 10.0
            )
            rows.append(
                {
                    "source_ticker": ticker,
                    "trade_date": day,
                    "knowledge_date": day + timedelta(days=1),
                    "open": price,
                    "high": price,
                    "low": price,
                    "close": price,
                    "pre_close": previous,
                    "volume": 0.0 if ticker == _STAR_CONTROL_TICKER else 10000000.0,
                    "amount": 0.0 if ticker == _STAR_CONTROL_TICKER else 1000000.0,
                }
            )
            previous = price
    prices = pl.DataFrame(rows)
    stocks = prices.filter(pl.col("source_ticker") != "000300.SH")
    env.retain_payload("stock_daily", stocks, period=_STAR_PERIOD)
    env.retain_payload(
        "index_daily",
        prices.filter(pl.col("source_ticker") == "000300.SH"),
        period=_STAR_PERIOD,
    )
    env.retain_payload(
        "adj_factor",
        stocks.select("source_ticker", "trade_date", "knowledge_date").with_columns(
            pl.lit(1.0).alias("adj_factor")
        ),
        period=_STAR_PERIOD,
    )
    env.retain_payload(
        "stock_status",
        stocks.select("source_ticker", "trade_date").with_columns(
            pl.lit(False).alias("is_st"),
            pl.lit(False).alias("is_suspended"),
            pl.lit("L").alias("list_status"),
        ),
        period=_STAR_PERIOD,
    )
    limits = (
        stocks.select("source_ticker", "trade_date", "pre_close")
        .with_columns(
            (pl.col("pre_close") * 1.2).round(2).alias("up_limit"),
            (pl.col("pre_close") * 0.8).round(2).alias("down_limit"),
        )
        .drop("pre_close")
    )
    env.retain_payload(
        "stock_limit",
        limits.with_columns(
            pl.when(
                (pl.col("source_ticker") == "688001.SH")
                & (pl.col("trade_date") == date(2019, 7, 29))
            )
            .then(13.2)
            .otherwise(pl.col("up_limit"))
            .alias("up_limit")
        ),
        period=_STAR_PERIOD,
    )
    income = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "report_date": date(2019, 3, 31),
                "knowledge_date": day,
                "net_profit": (
                    40.0
                    if day in {date(2019, 7, 22), date(2019, 7, 24), date(2019, 7, 26)}
                    else 5.0
                )
                if ticker == "688001.SH"
                else 20.0,
                "revenue": 100.0,
                "eps": 1.0,
            }
            for _, ticker, _ in _STAR_STOCKS
            for day in days
        ]
    )
    env.retain_payload("income_statement", income, period=_STAR_PERIOD)
    env.retain_payload(
        "balance_sheet",
        income.select("source_ticker", "report_date", "knowledge_date").with_columns(
            pl.lit(100.0).alias("net_assets")
        ),
        period=_STAR_PERIOD,
    )
    base_spec = env.seed_spec_template("seed_stock_selection_rotation")
    for order_type in ("market_on_close", "market"):
        strategy_id = f"star_{order_type}_fixture"
        spec: dict[str, Any] = {
            **base_spec,
            "strategy_id": strategy_id,
            "name": "科创板历史规则固定样例",
            "universe": "star_fixture",
            "signal_expressions": ["quality_roe"],
            "signal_weights": [1.0],
        }
        spec["params"] = {**spec["params"], "top_k": 1, "rebalance_freq": "daily"}
        execution: dict[str, Any] = {
            **spec["execution"],
            "frequency": "D",
            "default_order_type": order_type,
        }
        execution["cost_model"] = {
            **execution["cost_model"],
            "slippage_bps": 0.0,
        }
        spec["execution"] = execution
        env.create_and_publish_strategy(strategy_id, spec["name"], spec)
    return limits


@pytest.mark.asyncio
async def test_star_opening_lot_increments_market_orders_and_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    repaired_limits = _seed_star(env)

    async with env.client() as client:
        strategy = "star_market_on_close_fixture"
        disputed_version = env.prepare_history(_STAR_PREP)
        original_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": strategy,
                "strategy_version": 1,
                "historical_reconstruction": True,
                "data_version_id": disputed_version,
                "start_date": _STAR_PREP.trading_from,
                "end_date": _STAR_PREP.end,
                "initial_cash": 250123,
            },
        )
        original = (
            await client.get(f"/api/v1/backtests/runs/{original_id}/request")
        ).json()["data"]
        assert original["data_version_id"] == disputed_version
        disputed_rows = await env.participation_rows(
            client, original_id, original["participation_summary"]
        )
        assert any(
            r["trade_date"] == "2019-07-29"
            and r["instrument_id"] == 1006881
            and r["execution_gap"] == "unverified_price_limit"
            for r in disputed_rows
        )

        env.retain_payload("stock_limit", repaired_limits, period=_STAR_PERIOD)
        repaired_version = env.prepare_history(_STAR_PREP)
        assert repaired_version != disputed_version

        run_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": strategy,
                "strategy_version": 1,
                "historical_reconstruction": True,
                "data_version_id": repaired_version,
                "start_date": _STAR_PREP.trading_from,
                "end_date": _STAR_PREP.end,
                "initial_cash": 250123,
            },
        )
        assert run_id != original_id
        saved = (await client.get(f"/api/v1/backtests/runs/{run_id}/request")).json()[
            "data"
        ]
        assert saved["data_version_id"] == repaired_version
        rows = await env.participation_rows(
            client, run_id, saved["participation_summary"]
        )

        def _row_on(day: str) -> dict[str, Any]:
            return next(
                r for r in rows if r["trade_date"] == day and r["symbol"] == "688001.SH"
            )

        assert _row_on("2019-07-19")["status"] == "not_listed"
        assert _row_on("2019-07-19")["execution_rule"] is None
        assert _row_on("2019-07-22")["status"] == "warmup"
        rule_26 = _row_on("2019-07-26")["execution_rule"] or ""
        assert "star/2019-07-22" in rule_26
        assert "无日涨跌幅限制" in rule_26
        rule_29 = _row_on("2019-07-29")["execution_rule"] or ""
        assert "star/2019-07-29" in rule_29
        assert "涨跌幅 20%" in rule_29
        assert "200 股起" in rule_29
        assert "递增 1 股" in rule_29

        report = (await client.get(f"/api/v1/backtests/runs/{run_id}/report")).json()[
            "data"
        ]
        fills = report["fee_statement"]["fills"]
        assert any(f["quantity"] >= 200 and f["quantity"] % 100 != 0 for f in fills)
        assert all(f["trade_date"] >= "2019-07-22" for f in fills)
        _assert_cash_and_statutory_fees(report, 250123.0)

        audit = (await client.get(f"/api/v1/backtests/runs/{run_id}/audit")).json()[
            "data"
        ]
        assert any(
            r["trade_date"] == "2019-07-29"
            and r["instrument_id"] == 1006881
            and r["payload"].get("reason") == "limit_up_no_buy"
            for r in audit
        )
        assert (
            await client.get(f"/api/v1/backtests/runs/{original_id}/request")
        ).json()["data"] == original

        # STAR IPO supports daily market orders before 6th session (cap 50,000)
        mkt_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "star_market_fixture",
                "strategy_version": 1,
                "historical_reconstruction": True,
                "data_version_id": repaired_version,
                "start_date": "2019-07-22",
                "end_date": "2019-07-26",
                "initial_cash": 250123,
            },
        )
        mkt_report = (
            await client.get(f"/api/v1/backtests/runs/{mkt_id}/report")
        ).json()["data"]
        assert len(mkt_report["fee_statement"]["fills"]) > 0
        assert all(f["quantity"] <= 50000 for f in mkt_report["fee_statement"]["fills"])

        # Below-min and above-max quantity rejections produce zero fills
        for cash_val, reason in (
            (1000, "order_quantity_below_dated_minimum"),
            (100000000, "order_quantity_exceeds_dated_maximum"),
        ):
            rej_id = await env.submit_and_wait(
                client,
                {
                    "strategy_id": "star_market_on_close_fixture",
                    "strategy_version": 1,
                    "historical_reconstruction": True,
                    "data_version_id": repaired_version,
                    "start_date": "2019-07-23",
                    "end_date": "2019-07-26",
                    "initial_cash": cash_val,
                },
            )
            rej_audit = (
                await client.get(f"/api/v1/backtests/runs/{rej_id}/audit")
            ).json()["data"]
            assert any(
                r["payload"].get("reason") == reason
                and r["payload"].get("final_quantity") == 0
                for r in rej_audit
            )
            rej_report = (
                await client.get(f"/api/v1/backtests/runs/{rej_id}/report")
            ).json()["data"]
            assert rej_report["fee_statement"]["fills"] == []
