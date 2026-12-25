"""Shared test helpers and parquet builders for backtest integration tests."""

from __future__ import annotations

from pathlib import Path

import polars as pl
from ditto_backtest.data_feed import ProviderBackedDataFeed
from ditto_backtest.market_port import BarQuery, InstrumentQuery
from ditto_kernel.identity import InstrumentId
from ditto_strategy.alpha.builtins.filtering import (
    RiskLockFilter,
    TrailingStopStage,
    TrendFilterStage,
)
from ditto_strategy.alpha.builtins.scoring import ScoringMethod, ScoringStage
from ditto_strategy.alpha.builtins.selection import SelectionStage
from ditto_strategy.alpha.builtins.signal import SignalStage
from ditto_strategy.alpha.protocols import DecisionStage


def build_test_etf_rotation_stages(
    *,
    top_k: int = 10,
    signal_column: str = "signal_value",
    scoring_method: ScoringMethod = ScoringMethod.RANK,
    scoring_ascending: bool = False,
) -> list[DecisionStage]:
    """Assemble builtin ETF rotation stages for backtest integration tests."""
    return [
        SignalStage(source_column=signal_column),
        ScoringStage(method=scoring_method, ascending=scoring_ascending),
        RiskLockFilter(),
        SelectionStage(top_k=top_k),
    ]


def build_test_etf_trend_swing_stages(
    *,
    max_positions: int = 10,
    trend_threshold: float = 0.0,
    trailing_stop_rate: float = 0.08,
    signal_column: str = "signal_value",
    scoring_method: ScoringMethod = ScoringMethod.RANK,
    scoring_ascending: bool = True,
) -> list[DecisionStage]:
    """Assemble builtin ETF trend-swing stages for backtest integration tests."""
    stages: list[DecisionStage] = [
        SignalStage(source_column=signal_column),
        TrendFilterStage(
            threshold=trend_threshold,
            direction="long",
            signal_column=signal_column,
        ),
        ScoringStage(method=scoring_method, ascending=scoring_ascending),
        RiskLockFilter(),
        SelectionStage(top_k=max_positions),
    ]
    if trailing_stop_rate > 0:
        stages.append(TrailingStopStage(trailing_stop_rate=trailing_stop_rate))
    return stages


# ---------------------------------------------------------------------------
# TestParquetProvider — 测试专用 DataProvider 实现
# ---------------------------------------------------------------------------


class TestParquetProvider:
    """测试专用 DataProvider — 从 parquet 文件读取数据，满足 DataProvider Protocol.

    仅 get_bars 和 get_schedule 被 ProviderBackedDataFeed 实际使用。
    """

    def __init__(
        self,
        parquet_dir: Path,
        id_map: dict[str, InstrumentId],
    ) -> None:
        self._parquet_dir = parquet_dir
        self._id_map = id_map
        self._data: dict[InstrumentId, pl.DataFrame] | None = None

    def _load(self) -> dict[InstrumentId, pl.DataFrame]:
        """Lazy-load all parquet files into memory."""
        if self._data is not None:
            return self._data

        data: dict[InstrumentId, pl.DataFrame] = {}
        for iid in self._id_map.values():
            path = self._parquet_dir / f"{iid}.parquet"
            if path.exists():
                data[iid] = pl.read_parquet(path)
        self._data = data
        return data

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        """读取 parquet 文件，拼接为包含 instrument_id 列的 DataFrame。"""
        data = self._load()
        frames: list[pl.DataFrame] = []
        for ticker in query.instruments:
            iid = self._id_map.get(ticker)
            if iid is None or iid not in data:
                continue
            df = data[iid].with_columns(instrument_id=pl.lit(int(iid)))
            frames.append(df)
        if not frames:
            return pl.DataFrame()
        result = pl.concat(frames, how="diagonal")
        result = result.filter(
            (pl.col("trade_date") >= query.start) & (pl.col("trade_date") <= query.end)
        )
        return result

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        """从已加载数据中提取去重排序的 trade_date 列表。"""
        data = self._load()
        all_dates: set[str] = set()
        for df in data.values():
            all_dates.update(df["trade_date"].cast(pl.String).to_list())
        filtered = sorted(d for d in all_dates if start <= d <= end)
        return pl.DataFrame({"trade_date": filtered})

    def get_instruments(self, query: InstrumentQuery) -> pl.DataFrame:
        """ProviderBackedDataFeed 不调用此方法。"""
        return pl.DataFrame()

    def get_factor(
        self,
        name: str,
        instruments: tuple[str, ...],
        start: str,
        end: str,
        asof: str | None = None,
    ) -> pl.DataFrame:
        """ProviderBackedDataFeed 不调用此方法。"""
        return pl.DataFrame()


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

INITIAL_CASH = 1_000_000.0

# 3 个 ETF 标的
INSTRUMENT_IDS = [1, 2, 3]

# ticker → InstrumentId 映射
ID_MAP: dict[str, InstrumentId] = {str(i): InstrumentId(i) for i in INSTRUMENT_IDS}
TICKERS: tuple[str, ...] = tuple(str(i) for i in INSTRUMENT_IDS)

# 3 个交易日
TRADE_DATES_3 = ["2026-01-05", "2026-01-06", "2026-01-07"]

# 5 个交易日
TRADE_DATES_5 = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"]


# ---------------------------------------------------------------------------
# DataFeed helper
# ---------------------------------------------------------------------------


def build_test_data_feed(
    parquet_dir: Path,
    start_date: str,
    end_date: str,
    id_map: dict[str, InstrumentId] | None = None,
) -> ProviderBackedDataFeed:
    """构建测试用 ProviderBackedDataFeed。

    Args:
        parquet_dir: parquet 数据目录。
        start_date: 回测起始日期。
        end_date: 回测结束日期。
        id_map: ticker → InstrumentId 映射，默认使用 ID_MAP。
    """
    _id_map = id_map or ID_MAP
    _tickers = tuple(_id_map.keys())
    provider = TestParquetProvider(parquet_dir=parquet_dir, id_map=_id_map)
    return ProviderBackedDataFeed(
        provider=provider,
        tickers=_tickers,
        start_date=start_date,
        end_date=end_date,
        id_map=_id_map,
    )


# ---------------------------------------------------------------------------
# Parquet data generation
# ---------------------------------------------------------------------------


def _make_market_df(
    dates: list[str],
    close_prices: list[float],
    open_prices: list[float] | None = None,
    high_prices: list[float] | None = None,
    low_prices: list[float] | None = None,
    volumes: list[float] | None = None,
) -> pl.DataFrame:
    """构建单个标的的市场数据 DataFrame。

    pre_close 是交易所参考昨收，引擎 0.2.0 用它做订单定量。首日取当日收盘，
    等于假设首日没有隔夜跳空，是真实的参考价而不是补值；首日的事前定量另由
    test_ex_ante_sizing_e2e.py 用不等于收盘的参考价验证。
    """
    n = len(dates)
    reference = [close_prices[0], *close_prices[:-1]]
    return pl.DataFrame(
        {
            "trade_date": dates,
            "open": open_prices or close_prices,
            "high": high_prices or [c * 1.01 for c in close_prices],
            "low": low_prices or [c * 0.99 for c in close_prices],
            "close": close_prices,
            "pre_close": reference,
            "prev_close": reference,
            "volume": volumes or [1_000_000.0] * n,
            "amount": [c * 1_000_000.0 for c in close_prices],
            "is_suspended": [False] * n,
        },
    )


def _make_market_df_with_limits(
    dates: list[str],
    close_prices: list[float],
    limit_ups: list[float | None],
    limit_downs: list[float | None],
    open_prices: list[float] | None = None,
    high_prices: list[float] | None = None,
    low_prices: list[float] | None = None,
    volumes: list[float] | None = None,
) -> pl.DataFrame:
    """构建带涨跌停限制的市场数据 DataFrame。"""
    n = len(dates)
    reference = [close_prices[0], *close_prices[:-1]]
    return pl.DataFrame(
        {
            "trade_date": dates,
            "open": open_prices or close_prices,
            "high": high_prices or [c * 1.01 for c in close_prices],
            "low": low_prices or [c * 0.99 for c in close_prices],
            "close": close_prices,
            "pre_close": reference,
            "prev_close": reference,
            "volume": volumes or [1_000_000.0] * n,
            "amount": [c * 1_000_000.0 for c in close_prices],
            "is_suspended": [False] * n,
            "limit_up": limit_ups,
            "limit_down": limit_downs,
        },
    )


def generate_3day_data() -> dict[int, pl.DataFrame]:
    """3 日测试数据 — 价格稳定，方便确定性验证。"""
    return {
        1: _make_market_df(
            TRADE_DATES_3,
            [10.0, 10.2, 10.1],
        ),
        2: _make_market_df(
            TRADE_DATES_3,
            [20.0, 19.8, 20.1],
        ),
        3: _make_market_df(
            TRADE_DATES_3,
            [5.0, 5.1, 4.9],
        ),
    }


def generate_5day_data() -> dict[int, pl.DataFrame]:
    """5 日测试数据 — 包含价格波动。"""
    return {
        1: _make_market_df(
            TRADE_DATES_5,
            [10.0, 10.2, 10.1, 10.3, 10.5],
        ),
        2: _make_market_df(
            TRADE_DATES_5,
            [20.0, 19.8, 20.1, 20.5, 20.3],
        ),
        3: _make_market_df(
            TRADE_DATES_5,
            [5.0, 5.1, 4.9, 5.2, 5.3],
        ),
    }


def generate_limit_up_data() -> dict[int, pl.DataFrame]:
    """涨停场景 — Day 1 正常买入，Day 2 涨停（买入失败），Day 3 正常。

    ETF-001: Day 2 close=11.0 (涨停价=11.0, prev_close=10.0, +10%)
    ETF-002/003: 正常波动，不受涨跌停影响
    """
    return {
        1: _make_market_df_with_limits(
            TRADE_DATES_3,
            close_prices=[10.0, 11.0, 10.5],
            limit_ups=[11.0, 11.0, 11.55],
            limit_downs=[9.0, 9.9, 9.45],
            high_prices=[10.1, 11.0, 10.6],
            low_prices=[9.9, 10.8, 10.4],
        ),
        2: _make_market_df(
            TRADE_DATES_3,
            [20.0, 19.8, 20.1],
        ),
        3: _make_market_df(
            TRADE_DATES_3,
            [5.0, 5.1, 4.9],
        ),
    }


def generate_limit_down_data() -> dict[int, pl.DataFrame]:
    """跌停场景 — Day 1 正常买入，Day 2 跌停（卖出失败），Day 3 正常。

    ETF-001: Day 2 close=9.0 (跌停价=9.0, prev_close=10.0, -10%)
    ETF-002/003: 正常波动，不受涨跌停影响
    """
    return {
        1: _make_market_df_with_limits(
            TRADE_DATES_3,
            close_prices=[10.0, 9.0, 9.5],
            limit_ups=[11.0, 9.9, 10.45],
            limit_downs=[9.0, 9.0, 8.55],
            high_prices=[10.1, 9.1, 9.6],
            low_prices=[9.9, 9.0, 9.4],
        ),
        2: _make_market_df(
            TRADE_DATES_3,
            [20.0, 19.8, 20.1],
        ),
        3: _make_market_df(
            TRADE_DATES_3,
            [5.0, 5.1, 4.9],
        ),
    }


def generate_st_data() -> dict[int, pl.DataFrame]:
    """ST 场景 — ETF-001 为 ST 标的（5% 涨跌停），ETF-002/003 正常。

    ETF-001: limit_up=10.5, limit_down=9.5 (prev_close=10.0, ±5%)
    Day 2: close=10.5 (涨停)
    """
    return {
        1: _make_market_df_with_limits(
            TRADE_DATES_3,
            close_prices=[10.0, 10.5, 10.3],
            limit_ups=[10.5, 10.5, 11.025],
            limit_downs=[9.5, 9.975, 9.8],
            high_prices=[10.1, 10.5, 10.4],
            low_prices=[9.9, 10.4, 10.2],
        ),
        2: _make_market_df(
            TRADE_DATES_3,
            [20.0, 19.8, 20.1],
        ),
        3: _make_market_df(
            TRADE_DATES_3,
            [5.0, 5.1, 4.9],
        ),
    }


def write_parquet_data(
    tmp_path: Path,
    data: dict[int, pl.DataFrame],
) -> Path:
    """将测试数据写入 parquet 文件，返回数据目录。"""
    data_dir = tmp_path / "market_data"
    data_dir.mkdir()
    for iid, df in data.items():
        df.write_parquet(data_dir / f"{iid}.parquet")
    return data_dir
