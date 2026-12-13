"""ASGI integration tests sunken from historical-request & historical-fees.

Preserves all backend preparation, idempotency, mainboard IPO, benchmark-gap
isolation, and multi-epoch fee reconciliation assertions without Chromium or Vite.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from apps.backend.tests.fixtures.lake_v2_seed import (
    lake_version_id,
    write_fixture_dataset,
)
from apps.backend.tests.integration.backtest._harness import (
    DATA_VERSION_PATTERN,
    BacktestAsgiEnv,
    HistoryPreparation,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.models.metadata import InstrumentRegistration

# ---------------------------------------------------------------------------
# Mainboard IPO + historical request
# ---------------------------------------------------------------------------

_MAINBOARD_PERIOD = ("2026-09-01", "2026-11-30")
_MAINBOARD_IIDS = (1_001_001, 1_001_002)
_MAINBOARD_TICKERS = ("000001.SZ", "001246.SZ")


def _mainboard_prices(ticker: str, days: list[date]) -> pl.DataFrame:
    rows = []
    previous = 10.0
    for day in days:
        if ticker == "001246.SZ" and day < date(2026, 9, 30):
            continue
        price = 10.0
        if ticker == "001246.SZ" and day >= date(2026, 10, 8):
            price = (
                12.0
                if day < date(2026, 10, 14)
                else (13.2 if day == date(2026, 10, 14) else 13.0)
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
                "volume": 10000000.0,
                "amount": 1000000.0,
            }
        )
        previous = price
    return pl.DataFrame(rows)


def _seed_mainboard(env: BacktestAsgiEnv) -> pl.DataFrame:
    env.retain_empty_dividends(_MAINBOARD_PERIOD)
    for iid, ticker, listed in zip(
        _MAINBOARD_IIDS, _MAINBOARD_TICKERS, ("1991-04-03", "2026-09-30"), strict=True
    ):
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="主板制度固定样例",
                exchange="SZSE",
                asset_class="stock",
                list_date=listed,
            ),
        )
    env.create_universe(
        "mainboard_ipo_fixture",
        "主板规则固定样例",
        [
            {
                "instrument_id": iid,
                "effective_from": "2026-09-01",
                "source": "synthetic",
            }
            for iid in _MAINBOARD_IIDS
        ],
    )
    all_days = pl.date_range(date(2026, 9, 1), date(2026, 11, 30), eager=True)
    calendar = pl.DataFrame({"trade_date": all_days}).with_columns(
        (
            (pl.col("trade_date").dt.weekday() <= 5)
            & ~pl.col("trade_date").is_between(date(2026, 10, 1), date(2026, 10, 7))
        ).alias("is_open")
    )
    env.retain_payload("calendar", calendar, period=_MAINBOARD_PERIOD)
    days = calendar.filter(pl.col("is_open"))["trade_date"].to_list()
    prices = pl.concat([_mainboard_prices(t, days) for t in _MAINBOARD_TICKERS])
    env.retain_payload("stock_daily", prices, period=_MAINBOARD_PERIOD)
    env.retain_payload(
        "index_daily", _mainboard_prices("000300.SH", days), period=_MAINBOARD_PERIOD
    )
    env.retain_payload(
        "adj_factor",
        prices.select("source_ticker", "trade_date", "knowledge_date").with_columns(
            pl.lit(1.0).alias("adj_factor")
        ),
        period=_MAINBOARD_PERIOD,
    )
    env.retain_payload(
        "stock_status",
        prices.select("source_ticker", "trade_date").with_columns(
            pl.lit(False).alias("is_st"),
            pl.lit(False).alias("is_suspended"),
            pl.lit("L").alias("list_status"),
        ),
        period=_MAINBOARD_PERIOD,
    )
    income = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "report_date": date(2026, 6, 30),
                "knowledge_date": day,
                "net_profit": profit,
                "revenue": 100.0,
                "eps": 1.0,
            }
            for ticker, day, profit in [
                ("000001.SZ", date(2026, 9, 1), 10.0),
                ("001246.SZ", date(2026, 9, 1), 20.0),
                ("001246.SZ", date(2026, 10, 12), 5.0),
                ("001246.SZ", date(2026, 10, 13), 30.0),
            ]
        ]
    )
    env.retain_payload("income_statement", income, period=_MAINBOARD_PERIOD)
    env.retain_payload(
        "balance_sheet",
        income.select("source_ticker", "report_date", "knowledge_date").with_columns(
            pl.lit(100.0).alias("net_assets")
        ),
        period=_MAINBOARD_PERIOD,
    )
    limits = (
        prices.select("source_ticker", "trade_date", "pre_close")
        .with_columns(
            (pl.col("pre_close") * 1.1).round(2).alias("up_limit"),
            (pl.col("pre_close") * 0.9).round(2).alias("down_limit"),
        )
        .drop("pre_close")
    )
    broken = limits.with_columns(
        pl.when(pl.col("source_ticker") == "001246.SZ")
        .then(999999.999)
        .otherwise(pl.col("up_limit"))
        .alias("up_limit")
    )
    env.retain_payload("stock_limit", broken, period=_MAINBOARD_PERIOD)

    base = env.seed_spec_template("seed_stock_selection_rotation")
    spec = {
        **base,
        "strategy_id": "mainboard_ipo_fixture",
        "name": "主板制度固定样例",
        "universe": "mainboard_ipo_fixture",
        "signal_expressions": ["quality_roe"],
        "signal_weights": [1.0],
    }
    spec["params"] = {**spec["params"], "top_k": 1, "rebalance_freq": "daily"}
    spec["execution"] = {
        **spec["execution"],
        "frequency": "D",
        "default_order_type": "market_on_close",
    }
    env.create_and_publish_strategy("mainboard_ipo_fixture", "主板制度固定样例", spec)

    market_spec = {
        **spec,
        "strategy_id": "mainboard_market_fixture",
        "execution": {**spec["execution"], "default_order_type": "market"},
    }
    env.create_and_publish_strategy(
        "mainboard_market_fixture", "主板市价拒绝样例", market_spec
    )

    momentum = env.seed_spec_template("seed_stock_price_momentum")
    env.create_and_publish_strategy(
        "mainboard_momentum_fixture",
        "价格动量基准对照",
        {
            **momentum,
            "strategy_id": "mainboard_momentum_fixture",
            "universe": "mainboard_ipo_fixture",
        },
    )
    return limits


async def _verify_idempotent_etf_run(
    env: BacktestAsgiEnv, client: Any, etf_version: str
) -> None:
    payload = {
        "strategy_id": "seed_etf_industry_rotation",
        "strategy_version": 1,
        "start_date": "2014-10-13",
        "end_date": "2014-11-07",
        "initial_cash": 250000,
        "historical_reconstruction": True,
        "data_version_id": etf_version,
    }
    idem_headers = {"Idempotency-Key": "etf-run-1"}
    r1 = await client.post("/api/v1/backtests/runs", json=payload, headers=idem_headers)
    assert r1.status_code == 202, r1.text
    run_id = r1.json()["data"]["run_id"]
    r2 = await client.post("/api/v1/backtests/runs", json=payload, headers=idem_headers)
    assert r2.status_code == 202, r2.text
    assert r2.json()["data"]["run_id"] == run_id
    await env.wait_pending()

    saved = (await client.get(f"/api/v1/backtests/runs/{run_id}/request")).json()[
        "data"
    ]
    assert saved["purpose"] == "historical_reconstruction"
    assert saved["input_status"] == "ready"
    assert saved["start_date"] == "2014-10-13"
    assert saved["end_date"] == "2014-11-07"
    assert saved["initial_cash"] == 250000
    assert saved["rebalance_freq"] == "monthly"
    assert saved["decision_dates"] == ["2014-10-13", "2014-11-03"]
    assert {"510300.SH", "510500.SH", "510050.SH"}.issubset(set(saved["members"]))
    assert "participation" not in saved
    assert DATA_VERSION_PATTERN.match(saved["data_version_id"])

    participation = await env.participation_rows(
        client, run_id, saved["participation_summary"]
    )
    assert all(row["evaluated"] for row in participation)
    by_key = {(r["instrument_id"], r["trade_date"]): r["status"] for r in participation}
    assert by_key[(2001004, "2014-10-13")] == "not_listed"
    assert by_key[(2001004, "2014-10-14")] == "warmup"
    assert by_key[(2001002, "2014-10-20")] == "outside_universe"

    trades = (await client.get(f"/api/v1/backtests/runs/{run_id}/trades")).json()[
        "data"
    ]
    assert not any(t["instrument_id"] == 2001004 for t in trades)
    nav = (await client.get(f"/api/v1/backtests/runs/{run_id}/nav")).json()["data"]
    assert len(nav) > 0
    report = (await client.get(f"/api/v1/backtests/runs/{run_id}/report")).json()[
        "data"
    ]
    assert report["rebalance_freq"] == saved["rebalance_freq"]
    assert report["decision_dates"] == saved["decision_dates"]
    assert report["strategy_decision_dates"] == saved["decision_dates"]
    assert report["aggregated_trade_stats"]["total_trades"] > 0
    assert len(report["fee_statement"]["fills"]) > 0
    for fill in report["fee_statement"]["fills"]:
        assert fill["stamp_duty"] == 0
        assert fill["transfer_fee"] == 0
        assert fill["total_fee"] == fill["commission"]


async def _verify_repaired_mainboard_and_ipo_market_order(
    env: BacktestAsgiEnv,
    client: Any,
    *,
    repaired_ver: str,
    orig_mb_id: str,
    old_req: dict[str, Any],
) -> None:
    new_mb_id = await env.submit_and_wait(
        client,
        {
            "strategy_id": "mainboard_ipo_fixture",
            "strategy_version": 1,
            "start_date": "2026-10-08",
            "end_date": "2026-10-16",
            "initial_cash": 250000,
            "historical_reconstruction": True,
            "data_version_id": repaired_ver,
        },
    )
    assert new_mb_id != orig_mb_id
    mb_trades = (await client.get(f"/api/v1/backtests/runs/{new_mb_id}/trades")).json()[
        "data"
    ]
    assert any(
        t["instrument_id"] == 1001002 and t["entry_date"] == "2026-10-08"
        for t in mb_trades
    )
    assert any(
        t["instrument_id"] == 1001001
        and t["entry_date"] == "2026-10-13"
        and t["exit_date"] == "2026-10-14"
        for t in mb_trades
    )
    mb_report = (await client.get(f"/api/v1/backtests/runs/{new_mb_id}/report")).json()[
        "data"
    ]
    assert mb_report["engine_version"] == "0.3.0"
    assert any(
        p["instrument_id"] == 1001002 and p["quantity"] == 1900
        for p in mb_report["final_account_state"]["positions"]
    )
    mb_audit = (await client.get(f"/api/v1/backtests/runs/{new_mb_id}/audit")).json()[
        "data"
    ]
    assert any(
        r["trade_date"] == "2026-10-14"
        and r["instrument_id"] == 1001002
        and r["payload"].get("reason") == "limit_up_no_buy"
        for r in mb_audit
    )
    assert any(
        r["trade_date"] == "2026-10-15"
        and r["instrument_id"] == 1001002
        and r["payload"].get("decision") == "accepted"
        and r["payload"].get("final_quantity") == 1800
        for r in mb_audit
    )
    assert (await client.get(f"/api/v1/backtests/runs/{orig_mb_id}/request")).json()[
        "data"
    ] == old_req

    # Unlimited SZSE IPO refuses market order
    ipo_only_ver = env.prepare_history(
        HistoryPreparation(
            universe="mainboard_ipo_fixture",
            asset_class="stock",
            start="2026-09-01",
            trading_from="2026-10-08",
            end="2026-10-13",
            include_fundamentals=True,
        )
    )
    mkt_id = await env.submit_and_wait(
        client,
        {
            "strategy_id": "mainboard_market_fixture",
            "strategy_version": 1,
            "start_date": "2026-10-08",
            "end_date": "2026-10-13",
            "initial_cash": 250000,
            "historical_reconstruction": True,
            "data_version_id": ipo_only_ver,
        },
    )
    mkt_audit = (await client.get(f"/api/v1/backtests/runs/{mkt_id}/audit")).json()[
        "data"
    ]
    assert any(
        r["trade_date"] == "2026-10-08"
        and r["instrument_id"] == 1001002
        and r["payload"].get("decision") == "rejected"
        and r["payload"].get("reason") == "unsupported_order_type"
        and r["payload"].get("final_quantity") == 0
        for r in mkt_audit
    )
    mkt_report = (await client.get(f"/api/v1/backtests/runs/{mkt_id}/report")).json()[
        "data"
    ]
    assert not any(
        p["instrument_id"] == 1001002
        for p in mkt_report["final_account_state"]["positions"]
    )


@pytest.mark.asyncio
async def test_historical_request_preparation_idempotency_mainboard_and_benchmark_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    repaired_limits = _seed_mainboard(env)

    etf_prep = HistoryPreparation(
        universe="csi_etf_broad",
        asset_class="etf",
        start="2014-01-01",
        trading_from="2014-10-13",
        end="2014-11-07",
    )
    with pytest.raises(ValueError, match="missing retained fund_adj"):
        env.prepare_history(etf_prep)

    # Repair fund_adj and prepare
    frame = env.default_2014_daily(("510300.SH", "510500.SH", "510050.SH")).select(
        "source_ticker", "trade_date", "knowledge_date"
    )
    env.retain_payload("fund_adj", frame.with_columns(pl.lit(1.0).alias("adj_factor")))
    etf_version = env.prepare_history(etf_prep)

    async with env.client() as client:
        # Idempotent retry with same Idempotency-Key returns exact same run_id
        await _verify_idempotent_etf_run(env, client, etf_version)

        # Mainboard IPO replay: uncovered date refused -> disputed limits -> repair
        stock_prep = HistoryPreparation(
            universe="mainboard_ipo_fixture",
            asset_class="stock",
            start="2026-09-01",
            trading_from="2026-10-08",
            end="2026-10-16",
            include_fundamentals=True,
        )
        first_ver = env.prepare_history(stock_prep)
        uncovered = await client.post(
            "/api/v1/backtests/runs",
            json={
                "strategy_id": "mainboard_ipo_fixture",
                "strategy_version": 1,
                "start_date": "2026-10-08",
                "end_date": "2026-10-19",
                "historical_reconstruction": True,
            },
        )
        assert uncovered.status_code == 422
        assert uncovered.json()["error_code"] == "BACKTEST_INPUT_REFUSED"
        assert "本次规范数据覆盖至 2026-10-16" in uncovered.json()["detail"]

        orig_mb_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "mainboard_ipo_fixture",
                "strategy_version": 1,
                "start_date": "2026-10-08",
                "end_date": "2026-10-16",
                "initial_cash": 250000,
                "historical_reconstruction": True,
                "data_version_id": first_ver,
            },
        )
        old_req = (
            await client.get(f"/api/v1/backtests/runs/{orig_mb_id}/request")
        ).json()["data"]
        old_rows = await env.participation_rows(
            client, orig_mb_id, old_req["participation_summary"]
        )
        assert any(
            r["instrument_id"] == 1001002
            and r["trade_date"] == "2026-10-14"
            and r["execution_gap"] == "unverified_price_limit"
            for r in old_rows
        )
        first_report = (
            await client.get(f"/api/v1/backtests/runs/{orig_mb_id}/report")
        ).json()["data"]
        assert not any(
            f["instrument_id"] == 1001002 and f["trade_date"] >= "2026-10-14"
            for f in first_report["fee_statement"]["fills"]
        )

        # Repair mainboard limits
        env.retain_payload("stock_limit", repaired_limits, period=_MAINBOARD_PERIOD)
        repaired_ver = env.prepare_history(stock_prep)
        assert repaired_ver != first_ver

        await _verify_repaired_mainboard_and_ipo_market_order(
            env,
            client,
            repaired_ver=repaired_ver,
            orig_mb_id=orig_mb_id,
            old_req=old_req,
        )

        # Report-only index gap preserves stock account NAV identically
        full_ver = env.prepare_history(
            HistoryPreparation(
                universe="mainboard_ipo_fixture",
                asset_class="stock",
                start="2026-09-01",
                trading_from="2026-10-13",
                end="2026-10-28",
                include_fundamentals=False,
            )
        )
        complete_run = await env.submit_and_wait(
            client,
            {
                "strategy_id": "mainboard_momentum_fixture",
                "strategy_version": 1,
                "start_date": "2026-10-14",
                "end_date": "2026-10-28",
                "historical_reconstruction": True,
                "data_version_id": full_ver,
            },
        )
        idx_frame = LakePartitionReader(env.state / "lake").read_dataset("index_daily")
        assert idx_frame is not None
        write_fixture_dataset(
            env.state,
            "index_daily",
            idx_frame.filter(pl.col("trade_date") != date(2026, 10, 15)),
            merge=False,
        )
        gap_ver = lake_version_id(env.state, "index_daily")
        assert gap_ver != full_ver

        preview = await client.get(
            "/api/v1/backtests/historical-coverage",
            params={
                "strategy_id": "mainboard_momentum_fixture",
                "strategy_version": 1,
                "preview": True,
                "data_version_id": gap_ver,
                "start_date": "2026-10-14",
                "end_date": "2026-10-28",
            },
        )
        assert preview.status_code == 200
        assert preview.json()["data"]["data_version_id"] == gap_ver
        assert preview.json()["data"]["preview_only"] is True

        gap_run = await env.submit_and_wait(
            client,
            {
                "strategy_id": "mainboard_momentum_fixture",
                "strategy_version": 1,
                "start_date": "2026-10-14",
                "end_date": "2026-10-28",
                "historical_reconstruction": True,
                "data_version_id": gap_ver,
            },
        )
        complete_nav = (
            await client.get(f"/api/v1/backtests/runs/{complete_run}/nav")
        ).json()["data"]
        gap_nav = (await client.get(f"/api/v1/backtests/runs/{gap_run}/nav")).json()[
            "data"
        ]
        assert len(complete_nav) > 1
        assert gap_nav == complete_nav


# ---------------------------------------------------------------------------
# Historical fees across all 4 statutory fee epochs
# ---------------------------------------------------------------------------

_FEES_STOCKS = ((1_002_001, "600000.SH", "SSE"), (1_002_002, "000001.SZ", "SZSE"))
_FEES_PERIODS = (
    ("2014-01-01", "2014-02-28"),
    ("2015-06-01", "2015-09-30"),
    ("2022-03-01", "2022-06-30"),
    ("2023-07-01", "2023-09-30"),
)


def seed_fees_fixture(env: BacktestAsgiEnv) -> None:
    """Seed the shared two-stock fees fixture for fee/dividend tests."""
    for iid, ticker, exchange in _FEES_STOCKS:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="历史费用固定样例",
                exchange=exchange,
                asset_class="stock",
                list_date="2000-01-04",
            ),
        )
    env.create_universe(
        "historical_fees_fixture",
        "历史费用固定样例",
        [
            {
                "instrument_id": iid,
                "effective_from": "2014-01-01",
                "source": "synthetic",
            }
            for iid, _, _ in _FEES_STOCKS
        ],
    )
    holidays = [
        date(2014, 1, 1),
        date(2014, 1, 31),
        date(2022, 4, 4),
        date(2022, 4, 5),
        date(2022, 5, 2),
        date(2022, 5, 3),
        date(2022, 5, 4),
    ]
    for period in _FEES_PERIODS:
        env.retain_empty_dividends(period)
        days = pl.date_range(
            date.fromisoformat(period[0]), date.fromisoformat(period[1]), eager=True
        )
        calendar = pl.DataFrame({"trade_date": days}).with_columns(
            (
                (pl.col("trade_date").dt.weekday() <= 5)
                & ~pl.col("trade_date").is_in(holidays)
            ).alias("is_open")
        )
        env.retain_payload("calendar", calendar, period=period)
        open_days = calendar.filter(pl.col("is_open"))["trade_date"].to_list()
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
                    "volume": 10000000.0,
                    "amount": 1000000.0,
                }
                for ticker in ("600000.SH", "000001.SZ", "000300.SH")
                for day in open_days
            ]
        )
        stocks = prices.filter(pl.col("source_ticker") != "000300.SH")
        env.retain_payload("stock_daily", stocks, period=period)
        env.retain_payload(
            "index_daily",
            prices.filter(pl.col("source_ticker") == "000300.SH"),
            period=period,
        )
        env.retain_payload(
            "adj_factor",
            stocks.select("source_ticker", "trade_date", "knowledge_date").with_columns(
                pl.lit(1.0).alias("adj_factor")
            ),
            period=period,
        )
        env.retain_payload(
            "stock_status",
            stocks.select("source_ticker", "trade_date").with_columns(
                pl.lit(False).alias("is_st"),
                pl.lit(False).alias("is_suspended"),
                pl.lit("L").alias("list_status"),
            ),
            period=period,
        )
        env.retain_payload(
            "stock_limit",
            stocks.select("source_ticker", "trade_date").with_columns(
                pl.lit(11.0).alias("up_limit"), pl.lit(9.0).alias("down_limit")
            ),
            period=period,
        )
        income = pl.DataFrame(
            [
                {
                    "source_ticker": ticker,
                    "report_date": date(day.year - 1, 9, 30),
                    "knowledge_date": day,
                    "net_profit": 20.0 if (i + j) % 2 else 10.0,
                    "revenue": 100.0,
                    "eps": 1.0,
                }
                for j, (_, ticker, _) in enumerate(_FEES_STOCKS)
                for i, day in enumerate(open_days)
            ]
        )
        env.retain_payload("income_statement", income, period=period)
        env.retain_payload(
            "balance_sheet",
            income.select(
                "source_ticker", "report_date", "knowledge_date"
            ).with_columns(pl.lit(100.0).alias("net_assets")),
            period=period,
        )
    base = env.seed_spec_template("seed_stock_selection_rotation")
    spec = {
        **base,
        "strategy_id": "historical_fees_fixture",
        "name": "历史费用固定样例",
        "universe": "historical_fees_fixture",
        "signal_expressions": ["quality_roe"],
        "signal_weights": [1.0],
    }
    spec["params"] = {**spec["params"], "top_k": 1, "rebalance_freq": "daily"}
    spec["execution"] = {
        **spec["execution"],
        "frequency": "D",
        "default_order_type": "market",
    }
    spec["execution"]["cost_model"] = {
        **spec["execution"]["cost_model"],
        "commission_rate": 0.0003,
        "slippage_bps": 0.0,
    }
    env.create_and_publish_strategy("historical_fees_fixture", "历史费用固定样例", spec)


# 四段法定费率纪元连续回测（本机 ~4s，CI 2-vCPU 易越 5s 集成阈值），打 slow 标进慢车道。
@pytest.mark.slow
@pytest.mark.asyncio
async def test_historical_fees_reconcile_across_all_four_statutory_epochs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    seed_fees_fixture(env)

    windows = (
        ("2014-01-01", "2014-01-13", "2014-01-17"),
        ("2015-06-01", "2015-07-29", "2015-08-05"),
        ("2022-03-01", "2022-04-27", "2022-05-06"),
        ("2023-07-01", "2023-08-24", "2023-08-29"),
    )
    async with env.client() as client:
        for warmup, start, end in windows:
            ver = env.prepare_history(
                HistoryPreparation(
                    universe="historical_fees_fixture",
                    asset_class="stock",
                    start=warmup,
                    trading_from=start,
                    end=end,
                    include_fundamentals=True,
                )
            )
            run_id = await env.submit_and_wait(
                client,
                {
                    "strategy_id": "historical_fees_fixture",
                    "strategy_version": 1,
                    "start_date": start,
                    "end_date": end,
                    "initial_cash": 250000,
                    "historical_reconstruction": True,
                    "data_version_id": ver,
                },
            )
            report = (
                await client.get(f"/api/v1/backtests/runs/{run_id}/report")
            ).json()["data"]
            statement = report["fee_statement"]
            assert len(statement["fills"]) > 2
            assert report["aggregated_trade_stats"]["win_trades"] == 0
            assert report["aggregated_trade_stats"]["loss_trades"] > 0
            assert report["aggregated_trade_stats"]["profit_factor"] == 0
            assert report["aggregated_trade_stats"]["avg_win_loss_ratio"] == 0

            cash = 250000.0
            fees = 0.0
            directions: set[str] = set()
            for fill in statement["fills"]:
                amount = fill["quantity"] * fill["price"]
                assert fill["price"] == 10
                commission = max(5.0, amount * 0.0003)
                stamp = (
                    amount * (0.001 if fill["trade_date"] < "2023-08-28" else 0.0005)
                    if fill["direction"] == "sell"
                    else 0.0
                )
                if fill["trade_date"] < "2015-08-01":
                    transfer = (
                        fill["quantity"] * 0.0003
                        if fill["instrument_id"] == 1_002_001
                        else amount * 0.0000255
                    )
                else:
                    transfer = amount * (
                        0.00002 if fill["trade_date"] < "2022-04-29" else 0.00001
                    )
                assert fill["commission"] == pytest.approx(commission, abs=1e-8)
                assert fill["stamp_duty"] == pytest.approx(stamp, abs=1e-8)
                assert fill["transfer_fee"] == pytest.approx(transfer, abs=1e-8)
                assert fill["total_fee"] == pytest.approx(
                    commission + stamp + transfer, abs=1e-8
                )
                cash += (-amount if fill["direction"] == "buy" else amount) - fill[
                    "total_fee"
                ]
                fees += fill["total_fee"]
                directions.add(f"{fill['symbol']}:{fill['direction']}")

            assert len(directions) == 4
            assert statement["final_cash"] == pytest.approx(cash, abs=1e-8)
            assert report["alpha_stats"]["total_fees"] == pytest.approx(fees, abs=1e-8)
            assert report["final_nav"] == pytest.approx(250000.0 - fees, abs=1e-8)
