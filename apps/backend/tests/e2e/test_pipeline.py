"""完整数据流水线验证测试.

验证从数据摄取 → Tier 1 Lake v2 存储 → MarketService 查询 → 质量检查的完整流程。
该测试属于 E2E 验证，测试数据在各个环节的正确流转。

参考文档：docs/plans/2026-02-17-e2e-validation-design.md
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_data.quality import DQSpec, GoldenDatasetSpec, QualityEngine
from ditto_data.sources.tushare.tushare_source import TushareSource
from ditto_kernel.query_clock import QueryClock

from tests.e2e.parquet_helpers import (
    E2ELakeEnv,
    build_e2e_lake,
    seed_open_calendar,
    write_e2e_equity_bars,
)


def _make_instrument_id(df: pl.DataFrame) -> pl.DataFrame:
    """从 source_ticker 生成安全的 instrument_id（股票百万段）."""
    out = df.with_columns(
        pl.col("source_ticker")
        .str.split(".")
        .list.get(0)
        .hash()
        .mod(1_000_000)
        .add(1_000_000)
        .cast(pl.Int64)
        .alias("instrument_id")
    )
    if "ticker" not in out.columns:
        out = out.with_columns(pl.col("source_ticker").alias("ticker"))
    return out


# ==============================================================================
# Fixtures
# ==============================================================================


@pytest.fixture
def pipeline_lake(tmp_path: Path) -> E2ELakeEnv:
    """创建隔离的流水线 Lake v2 环境."""
    env = build_e2e_lake(tmp_path / "pipeline")
    seed_open_calendar(env.reference_store, date(2024, 1, 1), date(2024, 1, 31))
    return env


@pytest.fixture
def quality_engine() -> QualityEngine:
    """创建质量引擎实例."""
    dq_spec = DQSpec.model_validate(
        {
            "datasets": {
                "stock_daily": {
                    "dataset": "stock_daily",
                    "description": "股票日线数据质量检查",
                    "technical": [
                        {
                            "rule": "not_null",
                            "columns": ["instrument_id", "trade_date"],
                        },
                    ],
                    "business": [
                        {"rule": "positive", "columns": ["volume"]},
                    ],
                }
            }
        }
    )
    return QualityEngine(config=dq_spec)


# ==============================================================================
# Test Classes
# ==============================================================================


@pytest.mark.e2e
@pytest.mark.integration
class TestMarketDataPipeline:
    """市场数据完整流水线验证（Ingestion → Lake v2 → MarketService → DQ）."""

    def test_stock_daily_full_pipeline(
        self,
        tushare_source: TushareSource,
        pipeline_lake: E2ELakeEnv,
        quality_engine: QualityEngine,
    ) -> None:
        """股票日线数据完整流水线验证."""
        trade_date = "2024-01-02"
        trade_day = date(2024, 1, 2)

        # === 阶段 1: Ingestion ===
        raw_df = tushare_source.fetch_stock_daily(trade_date=trade_date)
        assert raw_df.height > 0, "摄取阶段: 应获取非空数据"
        df_with_id = _make_instrument_id(raw_df).unique(
            subset=["instrument_id", "trade_date"], keep="first"
        )

        # === 阶段 2: Storage (Lake v2) ===
        receipt = write_e2e_equity_bars(pipeline_lake.writer, df_with_id, year=2024)
        assert receipt.rows_added > 0, (
            f"存储阶段: 应成功写入数据, 实际写入 {receipt.rows_added}"
        )
        stored_count = pipeline_lake.reader.read_dataset("eq_bars_daily").height
        assert stored_count == receipt.row_count

        # === 阶段 3: Query (MarketService + QueryClock) ===
        sample_id = int(df_with_id["instrument_id"][0])
        query_result = pipeline_lake.market_service.get_stock_bars(
            clock=QueryClock.post_close(trade_day),
            instrument_ids=[sample_id],
            start=trade_date,
            end=trade_date,
        )
        assert query_result.height >= 1, (
            f"查询阶段: 应返回数据, 实际 {query_result.height}"
        )
        original_close = float(
            df_with_id.filter(pl.col("instrument_id") == sample_id)["close"][0]
        )
        queried_close = float(query_result["close"][0])
        assert abs(original_close - queried_close) < 0.001, (
            f"查询阶段: 数据应一致, 原始 {original_close}, 查询 {queried_close}"
        )

        # === 阶段 4: Quality ===
        dq_result = quality_engine.check(df_with_id, "stock_daily")
        assert dq_result.passed, f"质量阶段: 检查应通过, 错误: {dq_result.issues}"

    def test_etf_daily_full_pipeline(
        self,
        tushare_source: TushareSource,
        quality_engine: QualityEngine,
    ) -> None:
        """ETF 日线数据完整流水线验证."""
        trade_date = "2024-01-02"
        raw_df = tushare_source.fetch_etf_daily(trade_date=trade_date)
        assert raw_df.height > 0, "ETF 摄取阶段: 应获取非空数据"

        required_columns = {"source_ticker", "trade_date", "open", "close", "volume"}
        actual_columns = set(raw_df.columns)
        assert required_columns.issubset(actual_columns), (
            f"存储阶段: 缺少必需列, 需要 {required_columns}, 实际 {actual_columns}"
        )

        df_with_id = _make_instrument_id(raw_df)
        dq_result = quality_engine.check(df_with_id, "stock_daily")
        assert dq_result.passed, f"ETF 质量阶段: 检查应通过, 错误: {dq_result.issues}"

    def test_index_daily_full_pipeline(
        self,
        tushare_source: TushareSource,
        quality_engine: QualityEngine,
    ) -> None:
        """指数日线数据完整流水线验证."""
        trade_date = "2024-01-02"
        index_codes = ["000001.SH", "399001.SZ", "000300.SH"]
        raw_df = tushare_source.fetch_index_daily(
            trade_date=trade_date, ts_codes=index_codes
        )
        assert raw_df.height > 0, "指数摄取阶段: 应获取非空数据"

        tickers = set(
            raw_df.select(
                pl.col("source_ticker").str.split(".").list.get(0).alias("ticker")
            )["ticker"]
            .unique()
            .to_list()
        )
        expected_indices = {"000001", "399001", "000300"}
        matched = tickers & expected_indices
        assert len(matched) >= 2, (
            f"指数摄取阶段: 应包含主要指数, 期望至少 2 个, 实际匹配 {matched}"
        )

        df_with_id = _make_instrument_id(raw_df)
        dq_result = quality_engine.check(df_with_id, "stock_daily")
        assert dq_result.passed, f"指数质量阶段: 检查应通过, 错误: {dq_result.issues}"


@pytest.mark.e2e
@pytest.mark.integration
class TestFundamentalPipeline:
    """财务数据完整流水线验证."""

    def test_balance_sheet_pipeline(
        self,
        tushare_source: TushareSource,
    ) -> None:
        """资产负债表数据流水线验证."""
        trade_date = "2024-04-30"
        raw_df = tushare_source.fetch_balance_sheet(trade_date=trade_date)
        assert raw_df is not None, "资产负债表摄取失败"
        if raw_df.height > 0:
            has_identifier = any(
                col in raw_df.columns
                for col in ["source_ticker", "ts_code", "instrument_id"]
            )
            assert has_identifier, f"资产负债表缺少标识字段, 可用列: {raw_df.columns}"

    def test_income_statement_pipeline(
        self,
        tushare_source: TushareSource,
    ) -> None:
        """利润表数据流水线验证."""
        trade_date = "2024-04-30"
        raw_df = tushare_source.fetch_income_statement(trade_date=trade_date)
        assert raw_df is not None, "利润表摄取失败"
        if raw_df.height > 0:
            assert len(raw_df.columns) >= 5


@pytest.mark.e2e
@pytest.mark.integration
class TestCapitalPipeline:
    """资金面数据完整流水线验证."""

    def test_valuation_metrics_pipeline(
        self,
        tushare_source: TushareSource,
    ) -> None:
        """估值指标数据流水线验证."""
        trade_date = "2024-01-02"
        raw_df = tushare_source.fetch_valuation_metrics(trade_date=trade_date)
        assert raw_df is not None, "估值指标摄取失败"
        if raw_df.height > 0:
            has_valuation = any(
                any(kw in col.lower() for kw in ["pe", "pb", "value", "ratio"])
                for col in raw_df.columns
            )
            assert has_valuation or len(raw_df.columns) >= 5


@pytest.mark.e2e
@pytest.mark.integration
class TestGoldenDatasetPipeline:
    """黄金数据集完整流水线验证."""

    def test_golden_tickers_pipeline(
        self,
        tushare_source: TushareSource,
        golden_spec: GoldenDatasetSpec,
        quality_engine: QualityEngine,
    ) -> None:
        """黄金数据集完整流水线验证."""
        _ = golden_spec
        trade_date = "2024-01-02"
        results: list[dict[str, object]] = []

        stock_df = tushare_source.fetch_stock_daily(trade_date=trade_date)
        stock_tickers = {
            "600519",
            "600036",
            "000333",
            "600941",
            "300750",
            "688981",
            "000710",
            "300736",
        }
        if stock_df.height > 0:
            stock_available = set(
                stock_df.select(
                    pl.col("source_ticker").str.split(".").list.get(0).alias("ticker")
                )["ticker"]
                .unique()
                .to_list()
            )
            stock_matched = len(stock_tickers & stock_available)
            results.append(
                {
                    "type": "股票",
                    "matched": stock_matched,
                    "total": len(stock_tickers),
                    "passed": stock_matched >= len(stock_tickers) * 0.8,
                }
            )
            df_with_id = _make_instrument_id(stock_df)
            dq_result = quality_engine.check(df_with_id, "stock_daily")
            assert dq_result.passed, f"股票质量检查失败: {dq_result.issues}"

        etf_df = tushare_source.fetch_etf_daily(trade_date=trade_date)
        etf_tickers = {
            "510300",
            "510500",
            "159915",
            "588000",
            "159928",
            "512010",
            "513100",
            "513030",
            "516010",
        }
        if etf_df.height > 0:
            etf_available = set(
                etf_df.select(
                    pl.col("source_ticker").str.split(".").list.get(0).alias("ticker")
                )["ticker"]
                .unique()
                .to_list()
            )
            etf_matched = len(etf_tickers & etf_available)
            results.append(
                {
                    "type": "ETF",
                    "matched": etf_matched,
                    "total": len(etf_tickers),
                    "passed": etf_matched >= len(etf_tickers) * 0.8,
                }
            )

        index_codes = ["000001.SH", "399001.SZ", "000300.SH", "000852.SH"]
        index_df = tushare_source.fetch_index_daily(
            trade_date=trade_date, ts_codes=index_codes
        )
        index_tickers = {"000001", "399001", "000300", "000852"}
        if index_df.height > 0:
            index_available = set(
                index_df.select(
                    pl.col("source_ticker").str.split(".").list.get(0).alias("ticker")
                )["ticker"]
                .unique()
                .to_list()
            )
            index_matched = len(index_tickers & index_available)
            results.append(
                {
                    "type": "指数",
                    "matched": index_matched,
                    "total": len(index_tickers),
                    "passed": index_matched >= len(index_tickers) * 0.8,
                }
            )

        failed_types = [r for r in results if not r["passed"]]
        failed_details = [
            f"{r['type']}: {r['matched']}/{r['total']}" for r in failed_types
        ]
        assert len(failed_types) == 0, f"黄金数据集流水线验证失败: {failed_details}"
