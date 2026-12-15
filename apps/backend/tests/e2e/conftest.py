"""E2E 测试共享 fixtures。

提供端到端验证测试所需的核心 fixtures，包括：
- 黄金数据集配置
- 真实数据源（Tushare；fuyao 冗余源经 #395 对账接管，TDX 已删除）
- 报告生成器

参考文档：docs/plans/2026-02-17-e2e-validation-design.md
"""

from __future__ import annotations

import os
import sys
from collections.abc import Generator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

# 确保 tests 目录在 sys.path 中（支持 xdist 并行测试）
_tests_root = Path(__file__).parent.parent
if str(_tests_root) not in sys.path:
    sys.path.insert(0, str(_tests_root))

# ==============================================================================
# 数据完整性验证
# ==============================================================================


@pytest.fixture(autouse=True)
def register_e2e_metrics() -> Generator[None]:
    """Restore data metrics before each E2E test and reset on teardown.

    The full suite mixes package tests on each xdist worker.  Some observability
    tests intentionally reset the process-global metric registry, so a
    session-scoped registration can disappear before a later E2E source call.
    """
    from ditto_data.observability import register_metrics
    from ditto_platform.foundation.observability.testing import reset_for_testing

    reset_for_testing()
    try:
        register_metrics()
        yield
    finally:
        reset_for_testing()


@pytest.fixture(scope="session")
def e2e_data_validation() -> dict[str, bool]:
    """验证 E2E 测试数据完整性.

    Session 级别 fixture，检查 PIT 快照数据是否存在。
    如果关键数据缺失，测试将被跳过。

    Returns:
        dict[str, bool]: 数据完整性状态字典。

    Raises:
        pytest.skip: 如果关键数据缺失。

    """
    validation_result: dict[str, bool] = {
        "pit_snapshots": False,
    }

    # 检查 PIT 快照数据
    snapshot_dir = Path("tests/fixtures/golden_expected/daily_snapshots")
    snapshot_files = (
        list(snapshot_dir.glob("*.parquet")) if snapshot_dir.exists() else []
    )

    validation_result["pit_snapshots"] = len(snapshot_files) >= 10

    # 如果关键数据缺失，跳过需要这些数据的测试
    if not validation_result["pit_snapshots"]:
        pytest.skip(
            f"PIT 快照数据不完整: {len(snapshot_files)} 文件。"
            "请运行: uv run --no-sync python tests/scripts/prepare_e2e_data.py --snapshots"
        )

    return validation_result


# ==============================================================================
# 黄金数据集
# ==============================================================================


@pytest.fixture(scope="session")
def golden_spec(e2e_data_validation: dict[str, bool]) -> Any:
    """加载黄金数据集配置。

    Session 级别 fixture，整个测试会话只加载一次。
    黄金数据集包含 25 个精选标的，覆盖流动性分层、市场板块、资产类型等维度。

    Args:
        e2e_data_validation: 数据完整性验证结果（确保数据存在）。

    Returns:
        GoldenDatasetSpec: 黄金数据集配置对象。

    """
    _ = e2e_data_validation  # 依赖此 fixture 进行数据验证
    import yaml
    from ditto_data.quality import GoldenDatasetSpec

    yaml_path = Path("config/default/golden_dataset.yml")
    with yaml_path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return GoldenDatasetSpec(**data)


# ==============================================================================
# 真实数据源
# ==============================================================================


@pytest.fixture(scope="session")
def tushare_source() -> Any:
    """连接真实 Tushare API。

    Session 级别 fixture，整个测试会话只初始化一次。
    Token 优先从 keyring 读取，其次从环境变量 TUSHARE_TOKEN 读取。

    Returns:
        TushareSource: Tushare 数据源实例。

    Raises:
        pytest.skip: 如果 Token 未配置。

    """
    import keyring
    from ditto_data.config import DataSourceSettings
    from ditto_data.sources.tushare.tushare_source import TushareSource
    from keyring.errors import KeyringError

    # 优先从 keyring 读取
    token = None
    try:
        token = keyring.get_password("ditto", "tushare")
    except KeyringError:
        pass  # keyring 不可用，回退到环境变量

    # 回退到环境变量
    if not token:
        token = os.environ.get("TUSHARE_TOKEN")

    if not token:
        pytest.skip("Tushare Token 未配置 (keyring 或 TUSHARE_TOKEN 环境变量)")

    return TushareSource(settings=DataSourceSettings(), token=token)


# ==============================================================================
# Lake v2 Store Fixtures（数据存储验证）
# ==============================================================================


@pytest.fixture
def e2e_lake(tmp_path: Path) -> Any:
    """创建隔离的 Lake v2 存储与查询环境."""
    from tests.e2e.parquet_helpers import build_e2e_lake

    return build_e2e_lake(tmp_path)


@pytest.fixture
def sample_bars_df() -> Any:
    """创建样本日线数据 DataFrame.

    用于测试 Writer/Reader 的基本功能。

    Returns:
        pl.DataFrame: 样本日线数据，包含 3 条记录.

    """
    import polars as pl

    return pl.DataFrame(
        {
            "instrument_id": [1000001, 1000001, 1000001],
            "trade_date": pl.date_range(
                start=date(2024, 1, 2),
                end=date(2024, 1, 4),
                interval="1d",
                eager=True,
            ),
            "open": [10.0, 10.5, 11.0],
            "high": [10.5, 11.0, 11.5],
            "low": [9.8, 10.2, 10.8],
            "close": [10.3, 10.8, 11.2],
            "volume": [1000000, 1200000, 1100000],
            "amount": [10250000.0, 12960000.0, 12320000.0],
        }
    )


@pytest.fixture
def multi_ticker_bars_df() -> Any:
    """创建多标的日线数据 DataFrame.

    用于测试多标的并发写入功能。

    Returns:
        pl.DataFrame: 多标的日线数据，包含 5 个标的各 10 条记录.

    """
    import polars as pl

    tickers = [1000001, 1000002, 1000003, 1000004, 1000005]
    records_per_ticker = 10

    data: dict[str, list[Any]] = {
        "instrument_id": [],
        "trade_date": [],
        "open": [],
        "high": [],
        "low": [],
        "close": [],
        "volume": [],
        "amount": [],
    }

    for ticker in tickers:
        for i in range(records_per_ticker):
            data["instrument_id"].append(ticker)
            trade_date = date(2024, 1, 2) + timedelta(days=i)
            data["trade_date"].append(trade_date)
            base_price = 10.0 + ticker % 10
            data["open"].append(base_price)
            data["high"].append(base_price + 0.5)
            data["low"].append(base_price - 0.2)
            data["close"].append(base_price + 0.3)
            data["volume"].append(1000000)
            data["amount"].append(base_price * 1000000)

    return pl.DataFrame(data)


# ==============================================================================
# 报告生成
# ==============================================================================


@pytest.fixture(scope="session")
def reporter(golden_spec: Any) -> Generator[Any]:
    """创建按需 E2E 验收报告生成器。

    Session 级别 fixture，在测试会话期间记录各阶段结果，并在
    使用该 fixture 的测试结束后生成 Markdown 格式的验收报告。
    未请求 reporter 的纯单元测试不应触发 E2E 数据完整性校验。

    Args:
        golden_spec: 黄金数据集配置。

    Yields:
        E2EReporter: 报告生成器实例。

    """
    from tests.e2e.reporter import E2EReporter

    e2e_reporter = E2EReporter(golden_spec)
    yield e2e_reporter

    output_path = Path(
        f"apps/backend/tests/reports/e2e_validation_{date.today():%Y%m%d}.md"
    )
    e2e_reporter.generate_markdown(output_path)
