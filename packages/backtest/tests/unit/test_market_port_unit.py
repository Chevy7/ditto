"""Unit tests for consumer-owned ``ditto_backtest.market_port``."""

from __future__ import annotations

import polars as pl
from ditto_backtest.market_port import BacktestMarketPort, BarQuery, InstrumentQuery


class TestBarQuery:
    """BarQuery value-object tests."""

    def test_creation_defaults_and_immutability(self) -> None:
        query = BarQuery(
            instruments=["000001.SZ", "600000.SH"],
            start="2024-01-01",
            end="2024-12-31",
            frequency="weekly",
            adj="hfq",
            asof="2024-06-01",
        )
        assert query.instruments == ("000001.SZ", "600000.SH")
        assert isinstance(query.instruments, tuple)
        assert query.start == "2024-01-01"
        assert query.end == "2024-12-31"
        assert query.frequency == "weekly"
        assert query.adj == "hfq"
        assert query.asof == "2024-06-01"

        default_q = BarQuery(
            instruments=["000001.SZ"],
            start="2024-01-01",
            end="2024-12-31",
        )
        assert default_q.frequency == "daily"
        assert default_q.adj == "none"
        assert default_q.asof is None
        try:
            default_q.start = "2023-01-01"  # ty: ignore[invalid-assignment]
            raise AssertionError("BarQuery must be frozen")
        except AttributeError:
            pass


class TestInstrumentQuery:
    """InstrumentQuery value-object tests."""

    def test_creation_defaults_and_immutability(self) -> None:
        query = InstrumentQuery(asset_class="etf", exchange="XSHE", universe="hs300")
        assert query.asset_class == "etf"
        assert query.exchange == "XSHE"
        assert query.universe == "hs300"

        empty = InstrumentQuery()
        assert empty.asset_class is None
        assert empty.exchange is None
        assert empty.universe is None
        try:
            query.asset_class = "stock"  # ty: ignore[invalid-assignment]
            raise AssertionError("InstrumentQuery must be frozen")
        except AttributeError:
            pass


class TestBacktestMarketPortProtocol:
    """BacktestMarketPort runtime-checkable protocol tests."""

    def test_in_memory_stub_satisfies_backtest_market_port(self) -> None:
        class StubMarketAdapter:
            def get_bars(self, query: BarQuery) -> pl.DataFrame:
                return pl.DataFrame(
                    schema={"ticker": pl.String, "trade_date": pl.String}
                )

            def get_schedule(self, start: str, end: str) -> pl.DataFrame:
                return pl.DataFrame(
                    {"trade_date": [start, end], "is_open": [True, True]},
                    schema={"trade_date": pl.String, "is_open": pl.Boolean},
                )

        adapter: BacktestMarketPort = StubMarketAdapter()
        assert isinstance(adapter, BacktestMarketPort)
        bars = adapter.get_bars(
            BarQuery(instruments=["000001.SZ"], start="2024-01-02", end="2024-01-03")
        )
        sched = adapter.get_schedule("2024-01-02", "2024-01-03")
        assert isinstance(bars, pl.DataFrame)
        assert sched.height == 2
