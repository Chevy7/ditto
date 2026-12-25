"""5-block ASGI tests for dividends, multi-epoch fees, and financial PIT."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from apps.backend.tests.fixtures.lake_v2_seed import (
    InstrumentRegistration,
    write_fixture_dataset,
)
from apps.backend.tests.integration.backtest._harness import BacktestAsgiEnv
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)

# ---------------------------------------------------------------------------
# 1. Stock & ETF cash dividend accounting over single-track 5-block backtest
# ---------------------------------------------------------------------------

_DIV_PERIOD = ("2014-01-01", "2014-02-28")
_DIV_RECORD = date(2014, 1, 21)
_DIV_EX = date(2014, 1, 22)
_DIV_PAY = date(2014, 1, 27)


@pytest.mark.asyncio
@pytest.mark.parametrize("asset", ["stock", "etf"])
async def test_single_track_cash_dividends_reconcile_cash_tax_and_nav(
    asset: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    is_etf = asset == "etf"
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    stock_defs = ((1_002_001, "600000.SH", "SSE"), (1_002_002, "000001.SZ", "SZSE"))
    for iid, ticker, exch in stock_defs:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="分红固定样例",
                exchange=exch,
                asset_class="stock",
                list_date="2000-01-04",
            ),
        )

    days = pl.date_range(date(2014, 1, 1), date(2014, 2, 28), eager=True)
    holidays = [date(2014, 1, 1), date(2014, 1, 31)]
    cal = pl.DataFrame({"trade_date": days}).with_columns(
        (
            (pl.col("trade_date").dt.weekday() <= 5)
            & ~pl.col("trade_date").is_in(holidays)
        ).alias("is_open")
    )
    env.retain_payload("calendar", cal, period=_DIV_PERIOD)
    open_days = cal.filter(pl.col("is_open"))["trade_date"].to_list()

    tickers = ("510300.SH", "510500.SH") if is_etf else ("600000.SH", "000001.SZ")
    member_ids = (2_001_001, 2_001_002) if is_etf else (1_002_001, 1_002_002)
    bars = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "trade_date": day,
                "knowledge_date": day + timedelta(days=1),
                "open": 10.0 if day < _DIV_EX else 9.0,
                "high": 10.0 if day < _DIV_EX else 9.0,
                "low": 10.0 if day < _DIV_EX else 9.0,
                "close": 10.0 if day < _DIV_EX else 9.0,
                "pre_close": 10.0 if day < _DIV_EX else 9.0,
                "volume": 10_000_000.0,
                "amount": 10_000_000.0,
            }
            for ticker in tickers
            for day in open_days
        ],
        infer_schema_length=None,
    )
    if is_etf:
        env.retain_payload("etf_daily", bars, period=_DIV_PERIOD)
        env.retain_payload(
            "fund_adj",
            bars.select("source_ticker", "trade_date", "knowledge_date").with_columns(
                pl.when(pl.col("trade_date") < _DIV_EX)
                .then(1.0)
                .otherwise(10.0 / 9.0)
                .alias("adj_factor")
            ),
            period=_DIV_PERIOD,
        )
    else:
        env.retain_payload("stock_daily", bars, period=_DIV_PERIOD)
        env.retain_payload(
            "adj_factor",
            bars.select("source_ticker", "trade_date", "knowledge_date").with_columns(
                pl.when(pl.col("trade_date") < _DIV_EX)
                .then(1.0)
                .otherwise(10.0 / 9.0)
                .alias("adj_factor")
            ),
            period=_DIV_PERIOD,
        )
        env.retain_payload(
            "stock_status",
            bars.select("source_ticker", "trade_date").with_columns(
                pl.lit(False).alias("is_st"),
                pl.lit(False).alias("is_suspended"),
                pl.lit("L").alias("list_status"),
            ),
            period=_DIV_PERIOD,
        )
        env.retain_payload(
            "stock_limit",
            bars.select("source_ticker", "trade_date").with_columns(
                pl.when(pl.col("trade_date") < _DIV_EX)
                .then(11.0)
                .otherwise(9.9)
                .alias("up_limit"),
                pl.when(pl.col("trade_date") < _DIV_EX)
                .then(9.0)
                .otherwise(8.1)
                .alias("down_limit"),
            ),
            period=_DIV_PERIOD,
        )

    div_frame = pl.DataFrame(
        [
            {
                "source_ticker": ticker,
                "knowledge_date": date(2014, 1, 10),
                "implementation_date": date(2014, 1, 17),
                "div_proc": "实施",
                "record_date": _DIV_RECORD,
                "ex_dividend_date": _DIV_EX,
                "pay_date": _DIV_PAY,
                "gross_dividend_per_share": 1.0,
                "stock_dividend_ratio": 0.0,
            }
            for ticker in tickers
        ],
        infer_schema_length=None,
    )
    env.retain_payload(
        "etf_dividend" if is_etf else "dividend",
        div_frame,
        period=("1990-01-01", _DIV_PERIOD[1]),
    )
    env.publish_lake_history(
        asset_class="etf" if is_etf else "stock",
        member_ids=member_ids,
        start=_DIV_PERIOD[0],
        end=_DIV_PERIOD[1],
    )

    now = datetime(2026, 11, 9, 0, 0, tzinfo=UTC)
    close_col = "etf.close" if is_etf else "eq.close"
    strat_id = f"div_5block_{asset}"
    env.save_strategy_spec(
        StrategySpec(
            strategy_id=strat_id,
            version=1,
            name=f"分红5积木-{asset}",
            description="Single-track dividend accounting verification",
            universe=UniverseMaskBlock(
                asset_class="etf" if is_etf else "stock",
                instrument_ids=member_ids,
                exclude_st=False,
                exclude_suspended=True,
                min_listing_days=0,
                exclude_one_word_limit=False,
                min_adv_20d=0.0,
            ),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="hold",
                        expression=close_col,
                        weight=1.0,
                        direction="desc",
                    ),
                ),
                holding_period=5,
                top_k=2,
            ),
            regime=RegimeExitBlock(),
            allocation=AllocationRebalanceBlock(
                allocation_method="equal_weight",
                rebalance_freq="monthly",
                enter_rank=2,
                exit_rank=3,
            ),
            execution=ExecutionAssumptionsBlock(base_slippage_bps=0.0),
            state="active",
            created_at=now,
            updated_at=now,
        )
    )

    async with env.client() as client:
        run_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": strat_id,
                "strategy_version": 1,
                "start_date": "2014-01-15",
                "end_date": "2014-01-29",
                "initial_cash": 250_000,
            },
        )
        report = (await client.get(f"/api/v1/backtests/runs/{run_id}/report")).json()[
            "data"
        ]
        statement = report["dividend_statement"]
        assert len(statement["events"]) == 2
        assert all(ev["asset_class"] == asset for ev in statement["events"])
        if is_etf:
            assert "暂免所得税" in statement["policy"]
            assert not any("tax" in e["kind"] for e in statement["entries"])
            assert all(row["tax_payable"] == 0 for row in statement["balances"])

        cash = 250_000.0
        for day in statement["balances"]:
            for fill in report["fee_statement"]["fills"]:
                if fill["trade_date"] != day["trade_date"]:
                    continue
                signed = (
                    fill["quantity"]
                    if fill["direction"] == "buy"
                    else -fill["quantity"]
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


# ---------------------------------------------------------------------------
# 2. Multi-epoch A-share statutory fees (@pytest.mark.slow)
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.asyncio
async def test_single_track_multi_epoch_statutory_fees_reconcile_final_cash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    stocks = ((1_002_001, "600000.SH", "SSE"), (1_002_002, "000001.SZ", "SZSE"))
    for iid, ticker, exch in stocks:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="历史费率样例",
                exchange=exch,
                asset_class="stock",
                list_date="2000-01-04",
            ),
        )

    epochs = (
        ("2022-04-18", "2022-05-13", ("2022-03-01", "2022-05-31"), 0.001, 0.00001),
        ("2023-08-21", "2023-09-08", ("2023-07-01", "2023-09-30"), 0.0005, 0.00001),
    )
    for _start, _end, period, _exp_stamp, _exp_transfer in epochs:
        env.retain_empty_dividends(period)
        days = pl.date_range(
            date.fromisoformat(period[0]), date.fromisoformat(period[1]), eager=True
        )
        cal = pl.DataFrame({"trade_date": days}).with_columns(
            (pl.col("trade_date").dt.weekday() <= 5).alias("is_open")
        )
        env.retain_payload("calendar", cal, period=period)
        open_days = cal.filter(pl.col("is_open"))["trade_date"].to_list()
        rows = []
        for j, (_, ticker, _) in enumerate(stocks):
            for i, day in enumerate(open_days):
                px = 10.0 + (0.4 if (i + j) % 2 == 0 else -0.2)
                rows.append(
                    {
                        "source_ticker": ticker,
                        "trade_date": day,
                        "knowledge_date": day + timedelta(days=1),
                        "open": 10.0,
                        "high": max(10.0, px),
                        "low": min(10.0, px),
                        "close": px,
                        "pre_close": 10.0,
                        "volume": 10_000_000.0,
                        "amount": 100_000_000.0,
                    }
                )
        prices = pl.DataFrame(rows, infer_schema_length=None)
        env.retain_payload("stock_daily", prices, period=period)
        env.retain_payload(
            "adj_factor",
            prices.select("source_ticker", "trade_date", "knowledge_date").with_columns(
                pl.lit(1.0).alias("adj_factor")
            ),
            period=period,
        )
        env.retain_payload(
            "stock_status",
            prices.select("source_ticker", "trade_date").with_columns(
                pl.lit(False).alias("is_st"),
                pl.lit(False).alias("is_suspended"),
                pl.lit("L").alias("list_status"),
            ),
            period=period,
        )
        env.retain_payload(
            "stock_limit",
            prices.select("source_ticker", "trade_date").with_columns(
                pl.lit(11.0).alias("up_limit"), pl.lit(9.0).alias("down_limit")
            ),
            period=period,
        )
        env.publish_lake_history(
            asset_class="stock",
            member_ids=(1_002_001, 1_002_002),
            start=period[0],
            end=period[1],
        )

    now = datetime(2026, 11, 9, 0, 0, tzinfo=UTC)
    env.save_strategy_spec(
        StrategySpec(
            strategy_id="statutory_fees_5block",
            version=1,
            name="A股法定费率多纪元5积木",
            description="Statutory stamp duty & transfer fee epochs",
            universe=UniverseMaskBlock(
                asset_class="stock",
                instrument_ids=(1_002_001, 1_002_002),
                exclude_st=False,
                exclude_suspended=True,
                min_listing_days=0,
                exclude_one_word_limit=False,
                min_adv_20d=0.0,
            ),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="flip",
                        expression="eq.close",
                        weight=1.0,
                        direction="desc",
                    ),
                ),
                holding_period=1,
                top_k=1,
            ),
            regime=RegimeExitBlock(),
            allocation=AllocationRebalanceBlock(
                allocation_method="equal_weight",
                rebalance_freq="daily",
                enter_rank=1,
                exit_rank=1,
            ),
            execution=ExecutionAssumptionsBlock(base_slippage_bps=0.0),
            state="active",
            created_at=now,
            updated_at=now,
        )
    )

    async with env.client() as client:
        for run_start, run_end, _period, post_stamp_rate, post_transfer_rate in epochs:
            run_id = await env.submit_and_wait(
                client,
                {
                    "strategy_id": "statutory_fees_5block",
                    "strategy_version": 1,
                    "start_date": run_start,
                    "end_date": run_end,
                    "initial_cash": 250_000,
                },
            )
            rep = (await client.get(f"/api/v1/backtests/runs/{run_id}/report")).json()[
                "data"
            ]
            fills = rep["fee_statement"]["fills"]
            assert any(f["direction"] == "sell" for f in fills)
            cash = 250_000.0
            for fill in fills:
                notional = fill["price"] * fill["quantity"]
                cash += (-notional if fill["direction"] == "buy" else notional) - fill[
                    "total_fee"
                ]
                if fill["trade_date"] >= "2023-08-28" and fill["direction"] == "sell":
                    assert fill["stamp_duty"] == pytest.approx(
                        notional * post_stamp_rate, abs=1e-6
                    )
                if fill["trade_date"] >= "2022-04-29":
                    assert fill["transfer_fee"] == pytest.approx(
                        notional * post_transfer_rate, abs=1e-6
                    )
            assert rep["fee_statement"]["final_cash"] == pytest.approx(cash, abs=1e-6)


# ---------------------------------------------------------------------------
# 3. Financial vintage PIT announcement, revision & sentinel (@pytest.mark.pit)
# ---------------------------------------------------------------------------


@pytest.mark.pit
@pytest.mark.asyncio
async def test_financial_factors_pit_announcement_revision_sentinel_and_late_arrival(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    period = ("2026-09-01", "2026-11-30")
    stock_a, stock_b = 1_003_001, 1_003_002
    tickers = ("000001.SZ", "600001.SH")
    report_d = date(2026, 3, 31)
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
                name="财务因子PIT样例",
                exchange="SZSE" if ticker.endswith(".SZ") else "SSE",
                asset_class="stock",
                list_date=listed,
            ),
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
                    "volume": [10_000_000.0] * len(days),
                    "amount": [100_000_000.0] * len(days),
                }
            )
            for t in tickers
        ]
    )
    env.retain_payload("stock_daily", prices, period=period)
    env.retain_payload(
        "adj_factor",
        prices.select("source_ticker", "trade_date", "knowledge_date").with_columns(
            pl.lit(1.0).alias("adj_factor")
        ),
        period=period,
    )
    env.retain_payload(
        "stock_status",
        prices.select("source_ticker", "trade_date").with_columns(
            pl.lit(False).alias("is_st"),
            pl.lit(False).alias("is_suspended"),
            pl.lit("L").alias("list_status"),
        ),
        period=period,
    )
    env.retain_payload(
        "stock_limit",
        prices.select("source_ticker", "trade_date").with_columns(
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
                (tickers[1], b_late),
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
    env.publish_lake_history(
        asset_class="stock",
        member_ids=(stock_a, stock_b),
        start=period[0],
        end=period[1],
    )
    # Write future sentinel explicitly past publish_lake_history's end_d+90 cutoff
    write_fixture_dataset(env.state, "income_statement", _income(), merge=True)
    write_fixture_dataset(env.state, "balance_sheet", balance, merge=True)

    now = datetime(2026, 11, 9, 0, 0, tzinfo=UTC)
    env.save_strategy_spec(
        StrategySpec(
            strategy_id="financial_pit_5block",
            version=1,
            name="财务因子PIT-5积木",
            description="PIT vintage announcement, revision & sentinel test",
            universe=UniverseMaskBlock(
                asset_class="stock",
                instrument_ids=(stock_a, stock_b),
                exclude_st=False,
                exclude_suspended=True,
                min_listing_days=0,
                exclude_one_word_limit=False,
                min_adv_20d=0.0,
            ),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="profit_q",
                        expression="fin.net_profit_q",
                        weight=1.0,
                        direction="desc",
                    ),
                ),
                composite_expression="fin.net_profit_q",
                holding_period=1,
                winsorize_mad=None,
                standardize="none",
                top_k=1,
            ),
            regime=RegimeExitBlock(),
            allocation=AllocationRebalanceBlock(
                allocation_method="equal_weight",
                rebalance_freq="daily",
                enter_rank=1,
                exit_rank=1,
            ),
            execution=ExecutionAssumptionsBlock(
                price_mode="next_open",
                base_slippage_bps=0.0,
            ),
            state="active",
            created_at=now,
            updated_at=now,
        )
    )

    async with env.client() as client:
        orig_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "financial_pit_5block",
                "strategy_version": 1,
                "start_date": "2026-10-08",
                "end_date": "2026-11-06",
                "as_of_date": "2026-11-06",
                "phase": "POST_CLOSE",
                "initial_cash": 250_000,
            },
        )
        orig_rep = (
            await client.get(f"/api/v1/backtests/runs/{orig_id}/report")
        ).json()["data"]
        orig_trades = (
            await client.get(f"/api/v1/backtests/runs/{orig_id}/trades")
        ).json()["data"]
        nav = (await client.get(f"/api/v1/backtests/runs/{orig_id}/nav")).json()["data"]
        assert len(nav) > 0

        # Future sentinel (2026-12-31, net_profit=999) NEVER leaks into 2026-10..11:
        # stock_b enters after 2026-10-13 announcement (2026-10-14..15) and exits
        # after 2026-10-20 downward revision (2026-10-21..22), never re-entering.
        b_trades = [t for t in orig_trades if t["instrument_id"] == stock_b]
        assert len(b_trades) == 1
        assert "2026-10-14" <= b_trades[0]["entry_date"] <= "2026-10-15"
        assert "2026-10-21" <= b_trades[0]["exit_date"] <= "2026-10-22"

        # Publish late-arriving upward revision (b_late = 2026-10-23, profit=30.0):
        # persisted orig_id stays identical while a new run picks up b_late!
        write_fixture_dataset(
            env.state,
            "income_statement",
            _income(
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
            merge=True,
        )
        assert (await client.get(f"/api/v1/backtests/runs/{orig_id}/report")).json()[
            "data"
        ] == orig_rep
        assert (await client.get(f"/api/v1/backtests/runs/{orig_id}/trades")).json()[
            "data"
        ] == orig_trades

        new_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "financial_pit_5block",
                "strategy_version": 1,
                "start_date": "2026-10-08",
                "end_date": "2026-11-06",
                "as_of_date": "2026-11-06",
                "phase": "POST_CLOSE",
                "initial_cash": 250_000,
            },
        )
        new_rep = (await client.get(f"/api/v1/backtests/runs/{new_id}/report")).json()[
            "data"
        ]
        new_b_buys = [
            f
            for f in new_rep["fee_statement"]["fills"]
            if f["instrument_id"] == stock_b and f["direction"] == "buy"
        ]
        assert len(new_b_buys) == 2
        assert any(f["trade_date"] >= "2026-10-26" for f in new_b_buys)
