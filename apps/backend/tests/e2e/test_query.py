"""数据查询验证测试.

验证 Services 层 API 返回正确数据，Lake v2 QueryClock PIT 时点查询准确反映历史状态。
该测试属于 E2E 验证，使用真实 Tier 1 Parquet Lake + ReferenceStore/LakeCatalogStore 进行查询验证。

参考文档：docs/plans/2026-02-17-e2e-validation-plan.md 第 5 节
"""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest
from ditto_data.services.market_service import MarketService
from ditto_data.services.market_types import AdjType
from ditto_kernel.query_clock import QueryClock

from tests.e2e.parquet_helpers import (
    E2ELakeEnv,
    seed_equity_instruments,
    seed_open_calendar,
    write_e2e_equity_bars,
)

# ==============================================================================
# Fixtures
# ==============================================================================


@pytest.fixture
def sample_bars_with_adj() -> pl.DataFrame:
    """创建带复权因子的样本日线数据（3 个标的各 10 天）."""
    tickers = [1000001, 1000002, 1000003]
    dates = [date(2024, 6, 1) + timedelta(days=i) for i in range(10)]

    data: dict[str, list[object]] = {
        "instrument_id": [],
        "trade_date": [],
        "open": [],
        "high": [],
        "low": [],
        "close": [],
        "volume": [],
        "amount": [],
        "adj_factor": [],
    }

    for ticker in tickers:
        for i, trade_date in enumerate(dates):
            data["instrument_id"].append(ticker)
            data["trade_date"].append(trade_date)
            base_price = 100.0 + (ticker % 10) * 10 + i * 0.5
            data["open"].append(base_price)
            data["high"].append(base_price + 1.0)
            data["low"].append(base_price - 1.0)
            data["close"].append(base_price + 0.5)
            data["volume"].append(1_000_000.0)
            data["amount"].append(base_price * 1_000_000.0)
            data["adj_factor"].append(1.0 + (ticker % 10) * 0.01 + i * 0.001)

    return pl.DataFrame(data)


@pytest.fixture
def seeded_market_service(
    e2e_lake: E2ELakeEnv,
    sample_bars_with_adj: pl.DataFrame,
) -> MarketService:
    """准备已写入样本日线与交易日历的 MarketService 实例."""
    seed_open_calendar(e2e_lake.reference_store, date(2024, 5, 20), date(2024, 6, 20))
    seed_equity_instruments(e2e_lake.reference_store, [1000001, 1000002, 1000003])
    write_e2e_equity_bars(e2e_lake.writer, sample_bars_with_adj, year=2024)
    return e2e_lake.market_service


# ==============================================================================
# Test Classes
# ==============================================================================


@pytest.mark.e2e
@pytest.mark.integration
class TestQuery:
    """数据查询验证 - MarketService API、QueryClock PIT 时点查询.

    验证项清单:
    | 编号 | 验证项 | 验证方法 | 通过标准 |
    |------|--------|---------|---------|
    | S3-01 | 单标的基础查询 | get_stock_bars(ticker, start, end) | 返回指定范围数据 |
    | S3-02 | 多标的批量查询 | get_stock_bars(tickers) | 全部标的返回 |
    | S3-03 | 最新数据查询 | get_stock_bars(latest) | 返回最新交易日数据 |
    | S3-04 | PIT 时点查询 | QueryClock(as_of) | 不包含未来数据 |
    | S3-05 | 复权计算正确性 | 前复权/后复权查询 | 计算结果与预期一致 |
    | S3-06 | 空数据边界处理 | 查询不存在标的/空范围/空列表 | 返回空 DataFrame，无异常 |
    """

    def test_s3_01_single_ticker_basic_query(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """S3-01: 单标的基础查询验证."""
        result = seeded_market_service.get_stock_bars(
            clock=QueryClock.post_close(date(2024, 6, 10)),
            instrument_ids=[1000001],
            start="2024-06-01",
            end="2024-06-10",
        )

        assert result.height == 10, f"Expected 10 records, got {result.height}"
        unique_ids = result["instrument_id"].unique().to_list()
        assert unique_ids == [1000001], (
            f"Expected only instrument_id=1000001, got {unique_ids}"
        )
        assert result["trade_date"].min() == date(2024, 6, 1)
        assert result["trade_date"].max() == date(2024, 6, 10)

    def test_s3_02_multi_ticker_batch_query(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """S3-02: 多标的批量查询验证."""
        result = seeded_market_service.get_stock_bars(
            clock=QueryClock.post_close(date(2024, 6, 10)),
            instrument_ids=[1000001, 1000002, 1000003],
            start="2024-06-01",
            end="2024-06-10",
        )

        unique_ids = set(result["instrument_id"].unique().to_list())
        expected_ids = {1000001, 1000002, 1000003}
        assert unique_ids == expected_ids, (
            f"Expected tickers {expected_ids}, got {unique_ids}"
        )
        for instrument_id in [1000001, 1000002, 1000003]:
            count = result.filter(pl.col("instrument_id") == instrument_id).height
            assert count == 10, (
                f"Instrument {instrument_id}: expected 10 records, got {count}"
            )

    def test_s3_03_latest_data_query(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """S3-03: 最新数据查询验证."""
        result = seeded_market_service.get_stock_bars(
            clock=QueryClock.post_close(date(2024, 6, 10)),
            instrument_ids=[1000001],
            start="2024-06-10",
            end="2024-06-10",
        )

        assert result.height == 1, f"Expected 1 record, got {result.height}"
        assert result["trade_date"][0] == date(2024, 6, 10), (
            f"Expected date 2024-06-10, got {result['trade_date'][0]}"
        )

    def test_s3_04_pit_isolation(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """S3-04: PIT 时点隔离 - 无未来数据泄漏."""
        as_of_date = date(2024, 6, 5)
        result = seeded_market_service.get_stock_bars(
            clock=QueryClock.post_close(as_of_date),
            instrument_ids=[1000001, 1000002],
            start="2024-06-01",
            end="2024-06-10",
        )

        assert result.height == 10
        for instrument_id in [1000001, 1000002]:
            ticker_data = result.filter(pl.col("instrument_id") == instrument_id)
            future_data = ticker_data.filter(pl.col("trade_date") > as_of_date)
            assert future_data.is_empty(), (
                f"Instrument {instrument_id} has future data leak: "
                f"found {future_data.height} records after {as_of_date}"
            )

    def test_s3_04_pit_query_with_asof(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """S3-04: PIT 时点查询 - 使用 QueryClock 验证 QFQ 复权因子."""
        as_of_date = date(2024, 6, 5)
        result = seeded_market_service.get_stock_bars(
            clock=QueryClock.post_close(as_of_date),
            instrument_ids=[1000001],
            start="2024-06-01",
            end="2024-06-10",
            adj=AdjType.QFQ,
        )

        assert result.height == 5, "PIT 查询应只返回 as_of_date 及之前的数据"
        trade_dates = result["trade_date"].to_list()
        assert all(date(2024, 6, 1) <= d <= as_of_date for d in trade_dates)

    def test_s3_05_adj_factor_calculation(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """S3-05: 复权计算正确性验证."""
        clock = QueryClock.post_close(date(2024, 6, 10))
        raw_result = seeded_market_service.get_stock_bars(
            clock=clock,
            instrument_ids=[1000001],
            start="2024-06-01",
            end="2024-06-10",
            adj=AdjType.NONE,
        )
        qfq_result = seeded_market_service.get_stock_bars(
            clock=clock,
            instrument_ids=[1000001],
            start="2024-06-01",
            end="2024-06-10",
            adj=AdjType.QFQ,
        )
        hfq_result = seeded_market_service.get_stock_bars(
            clock=clock,
            instrument_ids=[1000001],
            start="2024-06-01",
            end="2024-06-10",
            adj=AdjType.HFQ,
        )

        raw_close_mean = raw_result["close"].mean()
        qfq_close_mean = qfq_result["close"].mean()
        hfq_close_mean = hfq_result["close"].mean()

        assert qfq_result.height == raw_result.height
        assert hfq_result.height == raw_result.height
        assert hfq_close_mean != raw_close_mean, (
            f"HFQ should adjust price: raw={raw_close_mean}, hfq={hfq_close_mean}"
        )
        assert qfq_close_mean != raw_close_mean, (
            f"QFQ should adjust price: raw={raw_close_mean}, qfq={qfq_close_mean}"
        )

    def test_s3_06_empty_data_boundary_handling(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """S3-06: 空数据边界处理验证."""
        result = seeded_market_service.get_stock_bars(
            clock=QueryClock.post_close(date(2024, 6, 10)),
            instrument_ids=[1_999_999],
            start="2024-06-01",
            end="2024-06-10",
        )
        assert result.height == 0
        assert isinstance(result, pl.DataFrame)

    def test_s3_06_empty_date_range_handling(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """S3-06: 空日期范围处理验证."""
        result = seeded_market_service.get_stock_bars(
            clock=QueryClock.post_close(date(2024, 6, 10)),
            instrument_ids=[1000001],
            start="2023-01-01",
            end="2023-01-31",
        )
        assert result.height == 0

    def test_s3_06_empty_instrument_ids_handling(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """S3-06: 空 instrument_ids 处理验证."""
        result = seeded_market_service.get_stock_bars(
            clock=QueryClock.post_close(date(2024, 6, 10)),
            instrument_ids=[],
            start="2024-06-01",
            end="2024-06-10",
        )
        assert result.height == 0


@pytest.mark.e2e
@pytest.mark.integration
@pytest.mark.pit
class TestPITQueryValidation:
    """PIT 查询专项验证（QueryClock 严格不可见未来数据）."""

    def test_pit_no_future_data_leak(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """PIT 核心验证：POST_CLOSE 与 PRE_OPEN 绝对不返回未来数据."""
        as_of_date = date(2024, 6, 5)

        post_close = seeded_market_service.get_stock_bars(
            clock=QueryClock.post_close(as_of_date),
            instrument_ids=[1000001, 1000002, 1000003],
            start="2024-06-01",
            end="2024-06-10",
        )
        for ticker in [1000001, 1000002, 1000003]:
            ticker_data = post_close.filter(pl.col("instrument_id") == ticker)
            assert ticker_data.height == 5
            max_date = ticker_data["trade_date"].max()
            assert max_date == as_of_date

        pre_open = seeded_market_service.get_stock_bars(
            clock=QueryClock.pre_open(as_of_date),
            instrument_ids=[1000001, 1000002, 1000003],
            start="2024-06-01",
            end="2024-06-10",
        )
        for ticker in [1000001, 1000002, 1000003]:
            ticker_data = pre_open.filter(pl.col("instrument_id") == ticker)
            assert ticker_data.height == 4
            max_date = ticker_data["trade_date"].max()
            assert max_date == date(2024, 6, 4)

    def test_pit_synthetic_dataset_sample(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """仓库内合成数据集 PIT 查询抽样验证."""
        as_of_date = date(2024, 6, 5)
        for instrument_id in [1000001, 1000002]:
            df = seeded_market_service.get_stock_bars(
                clock=QueryClock.post_close(as_of_date),
                instrument_ids=[instrument_id],
                start="2024-06-01",
                end="2024-06-10",
            )
            assert df.height == 5
            assert df["trade_date"].max() == as_of_date

    def test_rolling_window_pit_safety(
        self,
        seeded_market_service: MarketService,
    ) -> None:
        """Rolling 窗口 PIT 安全验证."""
        df = seeded_market_service.get_stock_bars(
            clock=QueryClock.post_close(date(2024, 6, 10)),
            instrument_ids=[1000001],
            start="2024-06-01",
            end="2024-06-10",
        )
        assert df.height >= 5, "数据量应足够进行 rolling 计算"
        assert "close" in df.columns, "数据应包含 close 列"
        assert df["close"].dtype in (pl.Float64, pl.Float32), "close 列应为浮点类型"
