"""质量服务层测试共享 Fixtures."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def comparable_report() -> Any:
    """可比较（非零交集、无差异）的结构化对账报告."""
    from ditto_data.quality.checkers.cross_source import CrossSourceComparison

    return CrossSourceComparison(
        status="compared",
        key_columns=("instrument_id", "trade_date"),
        primary_count=3,
        secondary_count=3,
        matched_count=3,
        primary_unmatched_count=0,
        secondary_unmatched_count=0,
        primary_duplicate_keys=0,
        secondary_duplicate_keys=0,
        diff_count=0,
    )


@pytest.fixture
def mock_quality_engine(mocker: Any, comparable_report: Any) -> MagicMock:
    """Mock QualityEngine.

    默认配置为返回通过（无问题），可在测试中覆盖。
    """
    from ditto_data.quality.quality_types import DQResult

    engine = mocker.MagicMock()
    engine.check.return_value = DQResult(
        dataset="test_dataset",
        passed=True,
        issues=[],
    )
    engine.check_cross_source.return_value = DQResult(
        dataset="stock_daily",
        passed=True,
        issues=[],
    )
    engine.compare_cross_source.return_value = comparable_report
    return engine


@pytest.fixture
def mock_quarantine_writer(mocker: Any) -> MagicMock:
    """Mock QuarantineWriter.

    提供 save_failed_data 方法。
    """
    writer = mocker.MagicMock()

    def save_failed_data_impl(
        dataset: str,
        rule_id: str,
        severity: str,
        failed_data: Any,
        trade_date: str | None = None,
    ) -> int:
        """模拟 save_failed_data 实现."""
        _ = (dataset, rule_id, severity, failed_data, trade_date)
        return 1

    writer.save_failed_data.side_effect = save_failed_data_impl
    return writer


@pytest.fixture
def mock_instrument_store(mocker: Any) -> MagicMock:
    """Mock InstrumentStore.

    提供 enrich_with_ticker 方法，将 instrument_id 转换为 ticker。
    """
    import polars as pl

    store = mocker.MagicMock()

    def enrich_with_ticker_impl(df: Any) -> Any:
        """模拟 enrich_with_ticker 实现."""
        if df.is_empty():
            return df
        # 为每个 instrument_id 分配一个 ticker
        ticker_map = {
            1000001: "000001",
            1000002: "600000",
            1000003: "510300",
        }
        tickers = [
            ticker_map.get(instrument_id, "")
            for instrument_id in df["instrument_id"].to_list()
        ]
        return df.with_columns(pl.Series("ticker", tickers))

    store.enrich_with_ticker.side_effect = enrich_with_ticker_impl
    return store


@pytest.fixture
def mock_tdx_source(mocker: Any) -> MagicMock:
    """Mock 辅源（历史名保留；现语义为 fuyao 辅源）.

    默认返回空 DataFrame，可在测试中覆盖。
    """
    import polars as pl

    source = mocker.MagicMock()
    source.fetch_stock_daily_bars.return_value = pl.DataFrame()
    return source


@pytest.fixture
def mock_secondary_identity_resolver() -> MagicMock:
    """Mock 辅源身份反解：裸码 → instrument_id（只读）."""
    resolver = MagicMock()
    resolver.resolve_secondary_ids.return_value = {
        "000001": 1000001,
        "600000": 1000002,
        "510300": 1000003,
    }
    return resolver


@pytest.fixture
def mock_comparison_writer(mocker: Any) -> MagicMock:
    """Mock ComparisonWriter.

    提供 write_comparison 同步方法。
    """
    writer = mocker.MagicMock()

    def write_comparison_impl(trade_date: str, df: Any, dataset: str) -> None:
        """模拟 write_comparison 实现."""
        _ = (trade_date, df, dataset)

    writer.write_comparison.side_effect = write_comparison_impl
    return writer


@pytest.fixture
def sample_primary_df() -> Any:
    """示例主数据源 DataFrame.

    包含 instrument_id 列，需要通过 InstrumentStore 补全 ticker。
    """
    import polars as pl

    return pl.DataFrame(
        {
            "instrument_id": [1000001, 1000002, 1000003],
            "source_ticker": ["000001.SZ", "600000.SH", "510300.SH"],
            "trade_date": ["20240101", "20240101", "20240101"],
            "open": [10.0, 20.0, 4.0],
            "high": [10.5, 20.5, 4.1],
            "low": [9.8, 19.8, 3.9],
            "close": [10.2, 20.2, 4.05],
            "volume": [1000000, 2000000, 500000],
            "amount": [10200000, 20200000, 2025000],
        }
    )


@pytest.fixture
def sample_secondary_df() -> Any:
    """示例辅助数据源 DataFrame (TDX).

    包含 ticker 列（已转换格式）。
    """
    import polars as pl

    return pl.DataFrame(
        {
            "ticker": ["000001", "600000", "510300"],
            "trade_date": ["20240101", "20240101", "20240101"],
            "open": [10.0, 20.0, 4.0],
            "high": [10.5, 20.5, 4.1],
            "low": [9.8, 19.8, 3.9],
            "close": [10.2, 20.2, 4.05],
            "volume": [1000000, 2000000, 500000],
            "amount": [10200000, 20200000, 2025000],
        }
    )


@pytest.fixture
def sample_dq_issue_error() -> Any:
    """示例 DQ Issue - ERROR 级别."""
    from ditto_data.quality.quality_types import DQIssue, DQLevel, DQSeverity

    return DQIssue(
        level=DQLevel.TECHNICAL,
        severity=DQSeverity.ERROR,
        rule_name="not_null",
        message="Column 'close' contains null values",
        affected_rows=2,
        sample_data=[
            {"ticker": "000001", "trade_date": "20240101", "field": "close"},
            {"ticker": "600000", "trade_date": "20240101", "field": "close"},
        ],
    )


@pytest.fixture
def sample_dq_issue_warning() -> Any:
    """示例 DQ Issue - WARNING 级别."""
    from ditto_data.quality.quality_types import DQIssue, DQLevel, DQSeverity

    return DQIssue(
        level=DQLevel.BUSINESS,
        severity=DQSeverity.WARNING,
        rule_name="positive",
        message="Column 'volume' contains non-positive values",
        affected_rows=1,
        sample_data=[
            {
                "ticker": "510300",
                "trade_date": "20240101",
                "field": "volume",
                "value": 0,
            },
        ],
    )


@pytest.fixture
def sample_dq_result_passed() -> Any:
    """示例 DQ Result - 通过."""
    from ditto_data.quality.quality_types import DQResult

    return DQResult(
        dataset="stock_daily",
        passed=True,
        issues=[],
    )


@pytest.fixture
def sample_dq_result_with_issues(
    sample_dq_issue_error: Any,
    sample_dq_issue_warning: Any,
) -> Any:
    """示例 DQ Result - 包含问题."""
    from ditto_data.quality.quality_types import DQResult

    return DQResult(
        dataset="stock_daily",
        passed=False,
        issues=[sample_dq_issue_error, sample_dq_issue_warning],
    )
