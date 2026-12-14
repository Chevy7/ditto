"""ASGI integration tests sunken from dividends, distributions & conversions.

Preserves all backend cash dividend, share bonus/capitalization, ETF 1:4 share
conversion, zero-volume halt, cost-basis/NAV ledger reconciliation, and
idempotent resubmission assertions without Chromium or Vite.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from apps.backend.tests.fixtures.lake_v2_seed import default_etf_share_conversions
from apps.backend.tests.integration.backtest._harness import (
    BacktestAsgiEnv,
    HistoryPreparation,
    seed_fees_fixture,
)
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
)
from ditto_apps.registry.contexts.strategy import create_strategy_bundle
from ditto_data.models.metadata import InstrumentRegistration

_PERIOD = ("2014-01-01", "2014-02-28")
_RECORD = date(2014, 1, 21)
_EX = date(2014, 1, 22)
_PAY = date(2014, 1, 27)


# ---------------------------------------------------------------------------
# Stock & ETF cash dividends (backtest-dividends.spec.ts)
# ---------------------------------------------------------------------------


def _seed_dividend_prices(env: BacktestAsgiEnv) -> None:
    days = pl.date_range(date(2014, 1, 1), date(2014, 2, 28), eager=True)
    frame = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "trade_date": day,
                "knowledge_date": day + timedelta(days=1),
                "open": 10.0 if day < _EX else 9.0,
                "high": 10.0 if day < _EX else 9.0,
                "low": 10.0 if day < _EX else 9.0,
                "close": 10.0 if day < _EX else 9.0,
                "pre_close": 10.0 if day < _EX else 9.0,
                "volume": 10000000.0,
                "amount": 1000000.0,
            }
            for ticker in ("600000.SH", "000001.SZ")
            for day in days
            if day.weekday() < 5 and day not in (date(2014, 1, 1), date(2014, 1, 31))
        ]
    )
    env.retain_payload("stock_daily", frame, period=_PERIOD)
    etfs = frame.with_columns(
        pl.col("source_ticker").replace_strict(
            {"600000.SH": "510300.SH", "000001.SZ": "510500.SH"}
        )
    )
    env.retain_payload("etf_daily", etfs, period=_PERIOD)
    env.retain_payload(
        "fund_adj",
        etfs.select("source_ticker", "trade_date", "knowledge_date").with_columns(
            pl.when(pl.col("trade_date") < _EX)
            .then(1.0)
            .otherwise(1.1111)
            .alias("adj_factor")
        ),
        period=_PERIOD,
    )
    env.retain_payload(
        "adj_factor",
        frame.select("source_ticker", "trade_date", "knowledge_date").with_columns(
            pl.when(pl.col("trade_date") < _EX)
            .then(1.0)
            .otherwise(10 / 9)
            .alias("adj_factor")
        ),
        period=_PERIOD,
        factor_observation_time=time(hour=10),
    )
    env.retain_payload(
        "stock_limit",
        frame.select("source_ticker", "trade_date").with_columns(
            pl.when(pl.col("trade_date") < _EX)
            .then(11.0)
            .otherwise(9.9)
            .alias("up_limit"),
            pl.when(pl.col("trade_date") < _EX)
            .then(9.0)
            .otherwise(8.1)
            .alias("down_limit"),
        ),
        period=_PERIOD,
    )


def _retain_cash_dividends(
    env: BacktestAsgiEnv, *, complete: bool, etf: bool = False
) -> None:
    frame = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "knowledge_date": date(2014, 1, 10),
                "implementation_date": date(2014, 1, 17),
                "div_proc": "实施",
                "record_date": _RECORD,
                "ex_dividend_date": _EX,
                "pay_date": _PAY if complete else None,
                "gross_dividend_per_share": 1.0,
                "stock_dividend_ratio": 0.0,
            }
            for ticker in (
                ("510300.SH", "510500.SH") if etf else ("600000.SH", "000001.SZ")
            )
        ]
    ).with_columns(pl.col("pay_date").cast(pl.Date))
    env.retain_payload(
        "etf_dividend" if etf else "dividend",
        pl.concat([frame, frame]),
        period=("1990-01-01", _PERIOD[1]),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("asset", ["stock", "etf"])
async def test_cash_dividends_refuse_incomplete_and_reconcile(
    asset: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    etf = asset == "etf"
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    seed_fees_fixture(env)
    _seed_dividend_prices(env)
    _retain_cash_dividends(env, complete=False, etf=False)
    _retain_cash_dividends(env, complete=False, etf=True)

    env.create_universe(
        "etf_dividends_fixture",
        "ETF分红固定样例",
        [
            {
                "instrument_id": iid,
                "effective_from": "2014-01-01",
                "source": "synthetic",
            }
            for iid in (2_001_001, 2_001_002)
        ],
    )
    etf_base = env.seed_spec_template("seed_etf_industry_rotation")
    etf_spec: dict[str, Any] = {
        **etf_base,
        "strategy_id": "etf_dividends_fixture",
        "name": "ETF分红固定样例",
        "universe": "etf_dividends_fixture",
        "signal_expressions": ["reversal_3d"],
        "signal_weights": [1.0],
    }
    etf_spec["params"] = {**etf_spec["params"], "top_k": 1, "rebalance_freq": "daily"}
    etf_execution: dict[str, Any] = {
        **etf_spec["execution"],
        "frequency": "D",
        "default_order_type": "market",
    }
    etf_execution["cost_model"] = {
        **etf_execution["cost_model"],
        "commission_rate": 0.0003,
        "slippage_bps": 0.0,
    }
    etf_spec["execution"] = etf_execution
    env.create_and_publish_strategy(
        "etf_dividends_fixture", "ETF分红固定样例", etf_spec
    )

    prep = HistoryPreparation(
        universe="etf_dividends_fixture" if etf else "historical_fees_fixture",
        asset_class="etf" if etf else "stock",
        start="2014-01-01",
        trading_from="2014-01-20",
        end="2014-01-29",
        include_fundamentals=not etf,
    )
    with pytest.raises(ValueError, match="unknown dividend implementation dates"):
        env.prepare_history(prep)

    _retain_cash_dividends(env, complete=True, etf=etf)
    version = env.prepare_history(prep)

    async with env.client() as client:
        run_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": prep.universe,
                "strategy_version": 1,
                "start_date": prep.trading_from,
                "end_date": prep.end,
                "initial_cash": 250000,
                "historical_reconstruction": True,
                "data_version_id": version,
            },
        )
        saved = (await client.get(f"/api/v1/backtests/runs/{run_id}/request")).json()[
            "data"
        ]
        assert saved["data_version_id"] == version
        report = (await client.get(f"/api/v1/backtests/runs/{run_id}/report")).json()[
            "data"
        ]
        statement = report["dividend_statement"]
        assert len(statement["events"]) == 2
        assert all(ev["asset_class"] == asset for ev in statement["events"])
        if etf:
            assert "暂免所得税" in statement["policy"]
            assert not any("tax" in e["kind"] for e in statement["entries"])
            assert all(row["tax_payable"] == 0 for row in statement["balances"])

        cash = 250000.0
        positions: dict[int, int] = {}
        for day in statement["balances"]:
            for fill in report["fee_statement"]["fills"]:
                if fill["trade_date"] != day["trade_date"]:
                    continue
                signed = (
                    fill["quantity"]
                    if fill["direction"] == "buy"
                    else -fill["quantity"]
                )
                positions[fill["instrument_id"]] = (
                    positions.get(fill["instrument_id"], 0) + signed
                )
                cash -= signed * fill["price"] + fill["total_fee"]
            for entry in statement["entries"]:
                if entry["day"] == day["trade_date"] and entry["kind"] in (
                    "cash_payment",
                    "tax_payment",
                ):
                    cash += entry["amount"]
            assert day["cash"] == pytest.approx(cash, abs=1e-6)
            assert day["nav"] == pytest.approx(
                cash + day["receivable"] + day["market_value"] - day["tax_payable"],
                abs=1e-6,
            )
            if day["trade_date"] == "2014-01-21":
                for ev in statement["events"]:
                    assert ev["registered_quantity"] == positions.get(
                        ev["instrument_id"], 0
                    )

        registered = sum(ev["registered_quantity"] for ev in statement["events"])
        assert registered > 0
        ex_balance = next(
            row for row in statement["balances"] if row["trade_date"] == "2014-01-22"
        )
        assert ex_balance["receivable"] == pytest.approx(
            registered * (1.0 if etf else 0.95), abs=1e-6
        )
        cash_paid = sum(
            e["amount"] for e in statement["entries"] if e["kind"] == "cash_payment"
        )
        assert cash_paid == pytest.approx(registered * (1.0 if etf else 0.95), abs=1e-6)


# ---------------------------------------------------------------------------
# Share distributions (backtest-distributions.spec.ts)
# ---------------------------------------------------------------------------


def _seed_share_distribution_bars(env: BacktestAsgiEnv) -> None:
    days = pl.date_range(date(2014, 1, 1), date(2014, 2, 28), eager=True)
    frame = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "trade_date": day,
                "knowledge_date": day + timedelta(days=1),
                "open": 10.0 if day < _EX else 6.0,
                "high": 10.0 if day < _EX else 6.0,
                "low": 10.0 if day < _EX else 6.0,
                "close": 10.0 if day < _EX else 6.0,
                "pre_close": 10.0 if day < _EX else 6.0,
                "volume": 10000000.0,
                "amount": 1000000.0,
            }
            for ticker in ("600000.SH", "000001.SZ")
            for day in days
            if day.weekday() < 5 and day not in (date(2014, 1, 1), date(2014, 1, 31))
        ]
    )
    env.retain_payload("stock_daily", frame, period=_PERIOD)
    env.retain_payload(
        "adj_factor",
        frame.select("source_ticker", "trade_date", "knowledge_date").with_columns(
            pl.when(pl.col("trade_date") < _EX)
            .then(1.0)
            .otherwise(10 / 6)
            .alias("adj_factor")
        ),
        period=_PERIOD,
        factor_observation_time=time(hour=10),
    )
    env.retain_payload(
        "stock_limit",
        frame.select("source_ticker", "trade_date").with_columns(
            pl.when(pl.col("trade_date") < _EX)
            .then(11.0)
            .otherwise(6.6)
            .alias("up_limit"),
            pl.when(pl.col("trade_date") < _EX)
            .then(9.0)
            .otherwise(5.4)
            .alias("down_limit"),
        ),
        period=_PERIOD,
    )


def _retain_share_distribution(env: BacktestAsgiEnv, *, complete: bool) -> None:
    dist = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "knowledge_date": date(2014, 1, 10),
                "implementation_date": date(2014, 1, 17),
                "div_proc": "实施",
                "record_date": _RECORD,
                "ex_dividend_date": _EX,
                "pay_date": _PAY,
                "gross_dividend_per_share": 1.0,
                "stock_dividend_ratio": 0.5,
                "bonus_ratio": 0.1,
                "capitalization_ratio": 0.4,
                "share_listing_date": date(2014, 1, 24) if complete else None,
                "taxable_share_income": 0.1,
                "share_tax_basis": (
                    "synthetic issuer: bonus face CNY 1; premium capital exempt"
                ),
                "share_tax_knowledge_date": date(2014, 1, 17),
            }
            for ticker in ("600000.SH", "000001.SZ")
        ]
    ).with_columns(pl.col("share_listing_date").cast(pl.Date))
    env.retain_payload(
        "dividend", pl.concat([dist, dist]), period=("1990-01-01", _PERIOD[1])
    )


def _assert_share_distribution_balances(
    report: dict[str, Any], statement: dict[str, Any]
) -> None:
    cash = 250000.0
    positions: dict[int, int] = {}
    events_by_id = {ev["event_id"]: ev for ev in statement["events"]}
    events_by_iid = {ev["instrument_id"]: ev for ev in statement["events"]}
    for day in statement["balances"]:
        for entry in statement["entries"]:
            if entry["day"] == day["trade_date"] and entry["kind"] == "share_credit":
                ev = events_by_id[entry["event_id"]]
                positions[ev["instrument_id"]] = (
                    positions.get(ev["instrument_id"], 0) + entry["quantity"]
                )
                assert entry["quantity"] == ev["registered_quantity"] / 2
        for fill in report["fee_statement"]["fills"]:
            if fill["trade_date"] != day["trade_date"]:
                continue
            signed = (
                fill["quantity"] if fill["direction"] == "buy" else -fill["quantity"]
            )
            positions[fill["instrument_id"]] = (
                positions.get(fill["instrument_id"], 0) + signed
            )
            cash -= signed * fill["price"] + fill["total_fee"]
        for entry in statement["entries"]:
            if entry["day"] == day["trade_date"] and entry["kind"] in (
                "cash_payment",
                "tax_payment",
                "share_tax_payment",
            ):
                cash += entry["amount"]
        assert day["cash"] == pytest.approx(cash, abs=1e-6)
        assert day["nav"] == pytest.approx(
            cash + day["receivable"] + day["market_value"] - day["tax_payable"],
            abs=1e-6,
        )
        for pos in day["positions"]:
            assert pos["quantity"] == positions.get(pos["instrument_id"])
            assert pos["available_quantity"] <= pos["quantity"]
            assert pos["locked_quantity"] == pos["quantity"] - pos["available_quantity"]
            if "2014-01-22" <= day["trade_date"] < "2014-01-24":
                ev = events_by_iid[pos["instrument_id"]]
                assert pos["locked_quantity"] >= ev["registered_quantity"] / 2
        if day["trade_date"] == "2014-01-21":
            for ev in statement["events"]:
                assert ev["registered_quantity"] == positions.get(
                    ev["instrument_id"], 0
                )


def _assert_etf_conversion_balances(
    statement: dict[str, Any],
    fills: list[dict[str, Any]],
    entry: dict[str, Any],
    etf_iid: int,
) -> None:
    cash = 1_950_000.0
    positions: dict[int, int] = {}
    costs: dict[int, float] = {}
    for day in statement["balances"]:
        if entry["day"] == day["trade_date"]:
            positions[etf_iid] = positions.get(etf_iid, 0) + entry["quantity"]
        for fill in fills:
            if fill["trade_date"] != day["trade_date"]:
                continue
            iid = fill["instrument_id"]
            signed = (
                fill["quantity"] if fill["direction"] == "buy" else -fill["quantity"]
            )
            held = positions.get(iid, 0)
            cost = costs.get(iid, 0.0)
            costs[iid] = (
                cost + fill["quantity"] * fill["price"]
                if fill["direction"] == "buy"
                else cost * (1.0 - fill["quantity"] / held)
            )
            positions[iid] = held + signed
            cash -= signed * fill["price"] + fill["total_fee"]
        assert day["cash"] == pytest.approx(cash, abs=1e-5)
        assert day["nav"] == pytest.approx(
            day["cash"] + day["receivable"] + day["market_value"] - day["tax_payable"],
            abs=1e-5,
        )
        for pos in day["positions"]:
            qty = positions.get(pos["instrument_id"], 0)
            cost = costs.get(pos["instrument_id"], 0.0)
            assert pos["quantity"] == qty
            assert pos["available_quantity"] <= pos["quantity"]
            assert pos["total_cost"] == pytest.approx(cost, abs=1e-5)
            if qty > 0:
                assert pos["average_cost"] == pytest.approx(cost / qty, abs=1e-6)


@pytest.mark.asyncio
async def test_share_distributions_refuse_missing_listing_date_and_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    seed_fees_fixture(env)
    _seed_share_distribution_bars(env)
    _retain_share_distribution(env, complete=False)
    prep = HistoryPreparation(
        universe="historical_fees_fixture",
        asset_class="stock",
        start="2014-01-01",
        trading_from="2014-01-20",
        end="2014-01-29",
        include_fundamentals=True,
    )
    with pytest.raises(
        ValueError, match="share accounting requires listing dates and share ratios"
    ):
        env.prepare_history(prep)

    _retain_share_distribution(env, complete=True)
    version = env.prepare_history(prep)

    async with env.client() as client:
        run_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "historical_fees_fixture",
                "strategy_version": 1,
                "start_date": "2014-01-20",
                "end_date": "2014-01-29",
                "initial_cash": 250000,
                "historical_reconstruction": True,
                "data_version_id": version,
            },
        )
        saved = (await client.get(f"/api/v1/backtests/runs/{run_id}/request")).json()[
            "data"
        ]
        assert saved["data_version_id"] == version
        report = (await client.get(f"/api/v1/backtests/runs/{run_id}/report")).json()[
            "data"
        ]
        statement = report["dividend_statement"]
        assert len(statement["events"]) == 2
        trades = (await client.get(f"/api/v1/backtests/runs/{run_id}/trades")).json()[
            "data"
        ]
        adjusted = [
            t
            for t in trades
            if t["entry_date"] < "2014-01-22" and t["exit_date"] >= "2014-01-22"
        ]
        assert len(adjusted) > 0
        for trade in adjusted:
            assert trade["entry_price"] == pytest.approx(10.0 / 1.5, abs=1e-6)

        _assert_share_distribution_balances(report, statement)

        registered = sum(ev["registered_quantity"] for ev in statement["events"])
        assert registered > 0
        ex_row = next(
            r for r in statement["balances"] if r["trade_date"] == "2014-01-22"
        )
        assert ex_row["receivable"] == pytest.approx(registered * 0.945, abs=1e-6)
        cash_paid = sum(
            e["amount"] for e in statement["entries"] if e["kind"] == "cash_payment"
        )
        assert cash_paid == pytest.approx(registered * 0.95, abs=1e-6)
        assert all(
            e["day"] == "2014-01-24"
            for e in statement["entries"]
            if e["kind"] == "share_release"
        )
        credited = [e for e in statement["entries"] if e["kind"] == "share_credit"]
        assert len(credited) > 0
        assert len({e["event_id"] for e in credited}) == len(credited)


# ---------------------------------------------------------------------------
# ETF 1:4 share conversions + zero-volume halt (backtest-share-conversions.spec.ts)
# ---------------------------------------------------------------------------

_CONV_PERIOD = ("2022-05-16", "2022-07-08")
_SPLIT = date(2022, 7, 5)
_HALTED = date(2022, 7, 6)
_CONV_ETFS = (
    (2_008_941, "159941.SZ", "SZSE", "2014-12-15"),
    (2_008_901, "159901.SZ", "SZSE", "2006-04-17"),
)


def _conv_prices(ticker: str, days: list[date]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    ramp_end = date(2022, 6, 24)
    previous = 4.0 if ticker == "159901.SZ" else 2.384
    ramp = [day for day in days if day <= ramp_end]
    for day in days:
        if ticker == "159901.SZ":
            price = 4.32 if day >= _HALTED else 4.0
        elif ramp_end < day < _SPLIT:
            price = 2.384
        elif day < _SPLIT:
            progress = ramp.index(day) / max(len(ramp) - 1, 1)
            price = round(2.240 + (2.384 - 2.240) * progress, 3)
        else:
            price = 0.6 if day in (_SPLIT, _HALTED) else 0.61
        halted = ticker == "159941.SZ" and day == _HALTED
        rows.append(
            {
                "source_ticker": ticker,
                "trade_date": day,
                "knowledge_date": day + timedelta(days=1),
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "pre_close": 0.596
                if ticker == "159941.SZ" and day == _SPLIT
                else previous,
                "volume": 0.0 if halted else 100_000_000.0,
                "amount": 0.0 if halted else price * 100_000_000.0,
            }
        )
        previous = price
    return rows


def _seed_etf_conversion_fixture(env: BacktestAsgiEnv) -> str:
    env.retain_empty_dividends(_CONV_PERIOD)
    for iid, ticker, exchange, listed in _CONV_ETFS:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="ETF折算固定样例",
                exchange=exchange,
                asset_class="etf",
                list_date=listed,
            ),
        )
    env.create_universe(
        "etf_share_conversions_fixture",
        "ETF折算固定样例",
        [
            {
                "instrument_id": iid,
                "effective_from": "2022-07-01",
                "source": "synthetic",
            }
            for iid, _, _, _ in _CONV_ETFS
        ],
    )
    calendar = pl.date_range(date(2022, 5, 1), date(2022, 8, 31), eager=True)
    env.retain_payload(
        "calendar",
        pl.DataFrame({"trade_date": calendar}).with_columns(
            (pl.col("trade_date").dt.weekday() <= 5).alias("is_open")
        ),
        period=("2022-05-01", "2022-08-31"),
    )
    days = [day for day in calendar if day.weekday() < 5]
    etfs = pl.DataFrame(
        [row for _, ticker, _, _ in _CONV_ETFS for row in _conv_prices(ticker, days)]
    )
    env.retain_payload("etf_daily", etfs, period=_CONV_PERIOD)
    env.retain_payload(
        "index_daily",
        pl.DataFrame(_conv_prices("000300.SH", days)).with_columns(
            pl.lit(4.0).alias("close"),
            pl.lit(4.0).alias("open"),
            pl.lit(4.0).alias("high"),
            pl.lit(4.0).alias("low"),
            pl.lit(4.0).alias("pre_close"),
        ),
        period=_CONV_PERIOD,
    )
    env.retain_payload(
        "fund_adj",
        etfs.select("source_ticker", "trade_date", "knowledge_date").with_columns(
            pl.when(
                (pl.col("source_ticker") == "159941.SZ")
                & (pl.col("trade_date") >= _SPLIT)
            )
            .then(4.0)
            .otherwise(1.0)
            .alias("adj_factor")
        ),
        period=_CONV_PERIOD,
    )
    ref_rows = [
        {
            "source_ticker": ticker,
            "field": field,
            "value": value,
            "unit": unit,
            "effective_from": "2014-01-01",
            "effective_to": "2026-11-10",
            "basis": "synthetic dated exchange declaration (#762 fixture)",
        }
        for _, ticker, _, _ in _CONV_ETFS
        for field, value, unit in (
            ("trading_category", "equity", "text"),
            ("trading_currency", "CNY", "text"),
            ("lot_size", "100", "count"),
            ("tick_size", "0.001", "price"),
            ("settlement_cycle", "1", "days"),
            ("price_limit_pct", "0.1", "ratio"),
        )
    ]
    today = datetime.now(UTC).date().isoformat()
    env.retain_payload(
        "etf_reference", pl.DataFrame(ref_rows), period=(today, today), source="config"
    )
    base = env.seed_spec_template("seed_etf_industry_rotation")
    spec = {
        **base,
        "strategy_id": "etf_share_conversions_fixture",
        "name": "ETF折算固定样例",
        "universe": "etf_share_conversions_fixture",
        "signal_expressions": ["momentum_1m"],
        "signal_weights": [1.0],
    }
    spec["selector"] = {**spec["selector"], "params": {"k": 1}}
    spec["params"] = {**spec["params"], "top_k": 1, "rebalance_freq": "daily"}
    spec["constraints"] = [
        {"type": "max_weight_per_instrument", "params": {"max_weight": 0.3}},
        {"type": "max_turnover", "params": {"max_turnover": 1.0}},
    ]
    spec_execution: dict[str, Any] = {
        **spec["execution"],
        "frequency": "D",
        "default_order_type": "market",
    }
    spec_execution["cost_model"] = {
        **spec_execution["cost_model"],
        "commission_rate": 0.0003,
        "slippage_bps": 0.0,
    }
    spec["execution"] = spec_execution
    env.create_and_publish_strategy(
        "etf_share_conversions_fixture", "ETF折算固定样例", spec
    )
    return today


async def _assert_etf_conversion_repeat_idempotency(
    env: BacktestAsgiEnv,
    client: Any,
    *,
    version: str,
    entry: dict[str, Any],
    split_pos: dict[str, Any],
    etf_iid: int,
) -> None:
    repeat_id = await env.submit_and_wait(
        client,
        {
            "strategy_id": "etf_share_conversions_fixture",
            "strategy_version": 1,
            "start_date": "2022-07-01",
            "end_date": "2022-07-08",
            "initial_cash": 1_950_000,
            "historical_reconstruction": True,
            "data_version_id": version,
        },
    )
    repeat = (await client.get(f"/api/v1/backtests/runs/{repeat_id}/report")).json()[
        "data"
    ]
    repeat_entry = next(
        e
        for e in repeat["dividend_statement"]["entries"]
        if e["kind"] == "share_conversion"
    )
    assert repeat_entry["quantity"] == entry["quantity"]
    repeat_split = next(
        r
        for r in repeat["dividend_statement"]["balances"]
        if r["trade_date"] == "2022-07-05"
    )
    repeat_pos = next(
        p for p in repeat_split["positions"] if p["instrument_id"] == etf_iid
    )
    assert repeat_pos["quantity"] == split_pos["quantity"]


@pytest.mark.asyncio
async def test_etf_share_conversion_halt_resumption_and_no_double_convert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    today = _seed_etf_conversion_fixture(env)

    prep = HistoryPreparation(
        universe="etf_share_conversions_fixture",
        asset_class="etf",
        start="2022-05-16",
        trading_from="2022-07-01",
        end="2022-07-08",
    )
    with pytest.raises(
        ValueError,
        match=r"corporate action requires cash/share accounting.*2008941.*2022-07-05",
    ):
        env.prepare_history(prep)

    env.retain_payload(
        "etf_share_conversions",
        default_etf_share_conversions(),
        period=(today, today),
        source="config",
    )
    version = env.prepare_history(prep)
    conv_id = "2008941:2022-07-05"
    etf_iid = 2_008_941

    async with env.client() as client:
        run_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "etf_share_conversions_fixture",
                "strategy_version": 1,
                "start_date": "2022-07-01",
                "end_date": "2022-07-08",
                "initial_cash": 1_950_000,
                "historical_reconstruction": True,
                "data_version_id": version,
            },
        )
        saved_req = (
            await client.get(f"/api/v1/backtests/runs/{run_id}/request")
        ).json()["data"]
        assert saved_req["data_version_id"] == version
        assert any(
            s["dataset"] == "etf_share_conversions"
            and s["source"] == "config"
            and s["verified"]
            for s in saved_req["sources"]
        )

        report = (await client.get(f"/api/v1/backtests/runs/{run_id}/report")).json()[
            "data"
        ]
        statement = report["dividend_statement"]
        assert len(statement["conversions"]) == 1
        conv = statement["conversions"][0]
        assert conv["event_id"] == conv_id
        assert conv["instrument_id"] == etf_iid
        assert conv["source_ticker"] == "159941.SZ"
        assert conv["announcement_date"] == "2022-06-29"
        assert conv["effective_date"] == "2022-07-05"
        assert conv["ratio"] == 4
        conv_entries = [
            e for e in statement["entries"] if e["kind"] == "share_conversion"
        ]
        assert len(conv_entries) == 1
        entry = conv_entries[0]

        fills = report["fee_statement"]["fills"]
        buy = next(
            f
            for f in fills
            if f["instrument_id"] == etf_iid and f["direction"] == "buy"
        )
        assert buy["trade_date"] == "2022-07-01"
        assert buy["price"] == pytest.approx(2.384)
        assert entry["day"] == "2022-07-05"
        assert entry["quantity"] == buy["quantity"] * 3
        _assert_etf_conversion_balances(statement, fills, entry, etf_iid)

        split_day = next(
            r for r in statement["balances"] if r["trade_date"] == "2022-07-05"
        )
        split_pos = next(
            p for p in split_day["positions"] if p["instrument_id"] == etf_iid
        )
        split_fills = [
            f
            for f in fills
            if f["trade_date"] == "2022-07-05" and f["instrument_id"] == etf_iid
        ]
        net_on_split = sum(
            f["quantity"] if f["direction"] == "buy" else -f["quantity"]
            for f in split_fills
        )
        assert split_pos["quantity"] == buy["quantity"] * 4 + net_on_split
        assert report["engine_version"] == "0.3.0"
        assert [(f["direction"], f["quantity"], f["price"]) for f in split_fills] == [
            ("buy", 200, 0.6)
        ]
        assert split_pos["market_value"] == pytest.approx(
            split_pos["quantity"] * 0.6, abs=1e-5
        )

        # Zero-volume halt rejected without fills and resumes at 0.61
        audit = (await client.get(f"/api/v1/backtests/runs/{run_id}/audit")).json()[
            "data"
        ]
        assert any(
            r["trade_date"] == "2022-07-06"
            and r["instrument_id"] == etf_iid
            and r["payload"].get("reason") == "zero_volume"
            for r in audit
        )
        assert not any(
            f["instrument_id"] == etf_iid and f["trade_date"] == "2022-07-06"
            for f in fills
        )
        resumed = [
            f
            for f in fills
            if f["instrument_id"] == etf_iid and f["trade_date"] >= "2022-07-07"
        ]
        assert len(resumed) > 0
        assert all(f["price"] == pytest.approx(0.61) for f in resumed)

        # Resubmitting identical request never converts twice
        await _assert_etf_conversion_repeat_idempotency(
            env,
            client,
            version=version,
            entry=entry,
            split_pos=split_pos,
            etf_iid=etf_iid,
        )


def test_adr0021_simplified_corporate_actions_uses_hfq_total_return_continuity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0021: simplified_corporate_actions uses HFQ prices with zero CA ledger."""
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    seed_fees_fixture(env)
    _seed_dividend_prices(env)
    _retain_cash_dividends(env, complete=True, etf=False)
    version = env.prepare_history(
        HistoryPreparation(
            universe="historical_fees_fixture",
            asset_class="stock",
            start="2014-01-01",
            trading_from="2014-01-02",
            end="2014-02-28",
            include_fundamentals=True,
        )
    )
    with create_strategy_bundle() as bundle:
        report = bundle.strategy_facade.run_backtest_from_catalog(
            config=BacktestCatalogRequestConfig(
                strategy_id="historical_fees_fixture",
                strategy_version="1",
                run_id="adr0021-simplified-ca-run",
                start_date="2014-01-20",
                end_date="2014-01-28",
                initial_cash=250_000.0,
                data_catalog_identities=(f"canonical:{version}",),
                historical_reconstruction=True,
                simplified_corporate_actions=True,
            )
        )

    assert report.final_account_state is not None
    dividends = report.final_account_state.dividends
    assert not dividends.entries
    assert not dividends.conversions
    assert not dividends.events
    nav_by_day = dict(report.nav_series)
    # Raw close drops 10 -> 9 on ex-date 2014-01-22 while adj_factor rises 1.0 -> 10/9,
    # so HFQ total-return pricing keeps NAV continuous across the ex-dividend boundary.
    assert nav_by_day["2014-01-21"] == pytest.approx(nav_by_day["2014-01-22"], rel=1e-4)
