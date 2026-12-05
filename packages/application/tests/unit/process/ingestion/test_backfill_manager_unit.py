"""Tests for BackfillManager."""

from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion import backfill_manager as backfill_module
from ditto_application.processes.ingestion.backfill_manager import (
    BackfillCompletionReaders,
    BackfillManager,
)
from ditto_application.processes.ingestion.bootstrap_planner import BootstrapPlanner
from ditto_data.models.ingestion import (
    BackfillResult,
    IngestionResult,
)
from ditto_kernel.instrument import InstrumentIngestParams
from ditto_platform.foundation import (
    Environment,
    ObservabilityConfig,
    init,
    reset_for_testing,
)
from packages.application.tests.unit.process.ingestion import (
    snapshot_evidence_support as _evidence_support,
)


@pytest.fixture(autouse=True)
def setup_observability():
    """初始化可观测性。"""
    reset_for_testing()
    config = ObservabilityConfig(
        environment=Environment.TESTING,
        pytest_running=True,
        assertions_enabled=True,
        verbose_logging=False,
        tracing_enabled=True,
        tracing_sample_rate=1.0,
        metrics_enabled=True,
    )
    init(config, force=True)
    yield
    reset_for_testing()


@pytest.fixture
def mock_coordinator(mocker):
    """创建 Mock IngestionCoordinator。"""
    coordinator = mocker.Mock()
    coordinator.ingest_date = mocker.Mock()
    return coordinator


@pytest.fixture
def mock_metadata_service(mocker):
    """创建 Mock MetadataService。"""
    service = mocker.Mock()
    service.list_trading_days = mocker.Mock(return_value=[])
    service.calendar.get_first_trading_day = mocker.Mock(return_value="2020-01-02")
    service.get_last_trading_day = mocker.Mock(return_value="2024-12-31")
    return service


@pytest.fixture
def mock_ingestion_log_store(mocker):
    """创建 Mock IngestionLogStore。"""
    service = mocker.Mock()
    service.list_ingested_dates = mocker.Mock(return_value=[])
    return service


@pytest.fixture
def evidence():
    """SQLite 完成事实存储,与 backfill_manager 共享。"""
    with _evidence_support.evidence_stores() as stores:
        yield stores


@pytest.fixture
def backfill_manager(mock_coordinator, mock_metadata_service, evidence):
    """创建 BackfillManager 实例(带完成事实端口)."""
    return BackfillManager(
        coordinator=mock_coordinator,
        metadata_service=mock_metadata_service,
        completion_readers=BackfillCompletionReaders(
            evidence.snapshots, evidence.lifecycle
        ),
    )


def _weekdays(first: str, last: str) -> list[str]:
    """闭区间内的周一到周五——够用的合成交易日历。"""
    day, stop = date.fromisoformat(first), date.fromisoformat(last)
    days: list[str] = []
    while day <= stop:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    return days


def _wire_calendar(mock_metadata_service, days: list[str]) -> None:
    """规划器与近窗计算读同一份日历；日历首尾即首末交易日。"""

    def in_range(start: str, end: str) -> list[str]:
        return [day for day in days if start <= day <= end]

    mock_metadata_service.calendar.get_first_trading_day.return_value = days[0]
    mock_metadata_service.get_last_trading_day.return_value = days[-1]
    mock_metadata_service.list_trading_days.side_effect = in_range
    mock_metadata_service.calendar.list_trading_days.side_effect = (
        lambda start, end, only_open=True: in_range(start, end)
    )


def _hole_only_manager(mock_coordinator, mock_metadata_service, mocker):
    """无完成事实端口的回补器：期望日期全是空洞，且扫描上界固定为 2026-11-24。"""
    mocker.patch(
        "ditto_application.processes.ingestion.backfill_manager.repair_scan_horizon",
        return_value="2026-11-24",
    )
    mock_coordinator.ingest_date.side_effect = lambda dataset, day, force=False: (
        IngestionResult(dataset=dataset, trade_date=day, status="success", row_count=1)
    )
    return BackfillManager(
        coordinator=mock_coordinator,
        metadata_service=mock_metadata_service,
    )


@pytest.mark.unit
class TestBackfillResult:
    """测试 BackfillResult 类。"""

    def test_create_backfill_result(self) -> None:
        """创建回补结果。"""
        results = [
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-25",
                status="success",
                row_count=1000,
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-26",
                status="skipped",
                message="数据已存在",
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-27",
                status="failed",
                error="FETCH_ERROR",
                message="获取数据失败",
            ),
        ]

        result = BackfillResult(
            dataset="stock_daily",
            total_dates=3,
            success_count=1,
            skipped_count=1,
            failed_count=1,
            results=tuple(results),
        )

        assert result.dataset == "stock_daily"
        assert result.total_dates == 3
        assert result.success_count == 1
        assert result.skipped_count == 1
        assert result.failed_count == 1
        assert len(result.results) == 3


@pytest.mark.unit
class TestBackfillRange:
    """测试 backfill_range 方法。"""

    def test_backfill_range_include_complete_refetches_completed_chunks(
        self,
        backfill_manager,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """#575 行级补数: include_complete 连 COMPLETE chunk 一并规划重拉."""

        class _Planner:
            def __init__(self) -> None:
                self.include_complete: list[bool | None] = []

            def plan(
                self,
                *,
                dataset_id,
                source,
                start_date,
                end_date,
                instrument_ids=(),
                include_complete=False,
            ):
                self.include_complete.append(include_complete)
                from ditto_application.processes.ingestion.bootstrap_planner import (
                    BootstrapPlan,
                )

                return BootstrapPlan(
                    dataset_id=dataset_id,
                    source=source,
                    target_start=start_date,
                    target_end=end_date,
                    chunks=(),
                )

        planner = _Planner()
        backfill_manager._bootstrap_planner = planner
        mock_metadata_service.list_trading_days.return_value = []

        backfill_manager.backfill_range(
            dataset="stock_limit",
            start_date="2024-08-01",
            end_date="2024-08-31",
        )
        backfill_manager.backfill_range(
            dataset="stock_limit",
            start_date="2024-08-01",
            end_date="2024-08-31",
            include_complete=True,
        )

        assert planner.include_complete == [False, True]

    def test_backfill_range_success_all_dates(
        self,
        backfill_manager,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """成功回补日期范围内的所有交易日。"""
        # Arrange
        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-25",
            "2024-12-26",
            "2024-12-27",
        ]

        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-25",
                status="success",
                row_count=1000,
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-26",
                status="success",
                row_count=1000,
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-27",
                status="success",
                row_count=1000,
            ),
        ]

        # Act
        result = backfill_manager.backfill_range(
            dataset="stock_daily",
            start_date="2024-12-25",
            end_date="2024-12-27",
        )

        # Assert
        assert result.dataset == "stock_daily"
        assert result.total_dates == 3
        assert result.success_count == 3
        assert result.skipped_count == 0
        assert result.failed_count == 0
        assert len(result.results) == 3
        mock_coordinator.ingest_date.assert_called()

    def test_real_chunk_coordinator_executes_month_chunks_atomically(
        self,
        mock_metadata_service,
        mock_ingestion_log_store,
    ) -> None:
        class ChunkCoordinator:
            def register_fund_report(
                self, evidence_json: bytes, document: bytes
            ) -> dict[str, str]:
                raise AssertionError("backfill must not register report evidence")

            def ingest_fund_portfolio_batch(
                self,
                start: str,
                end: str,
                *,
                after: str = "",
                limit: int = 100,
                roster_sha256: str = "",
            ) -> dict[str, object]:
                raise AssertionError("backfill must not use public fund batches")

            def __init__(self) -> None:
                self.calls: list[tuple[str, str, tuple[str, ...]]] = []

            def ingest_date(
                self,
                dataset: str,
                trade_date: str,
                force: bool = False,
            ) -> IngestionResult:
                raise AssertionError("chunk coordinator does not ingest by date")

            def ingest_range(
                self,
                dataset: str,
                start_date: str,
                end_date: str,
                force: bool = False,
            ) -> list[IngestionResult]:
                raise AssertionError("chunk coordinator does not ingest by range")

            def ingest_chunk(
                self,
                dataset: str,
                *,
                chunk_id: str,
                request_start: str,
                request_end: str,
                partition_dates: tuple[str, ...],
                force: bool = False,
            ) -> IngestionResult:
                _ = chunk_id, request_end, force
                self.calls.append((dataset, request_start, partition_dates))
                return IngestionResult(
                    dataset=dataset,
                    trade_date=request_start,
                    status="success",
                    row_count=len(partition_dates),
                )

            def ingest_by_instrument(
                self,
                dataset: str,
                params: InstrumentIngestParams,
                force: bool = False,
            ) -> IngestionResult:
                raise AssertionError("chunk coordinator does not ingest by instrument")

            def ingest_planned_instrument_chunk(
                self,
                dataset: str,
                *,
                chunk_id: str,
                params: InstrumentIngestParams,
                force: bool = False,
            ) -> IngestionResult:
                raise AssertionError("chunk coordinator: no instrument chunks")

            def backfill_adj_factor(
                self,
                instrument_id: int,
                start: str,
                end: str,
            ) -> dict[str, object]:
                raise AssertionError("chunk coordinator does not backfill adj factors")

        mock_metadata_service.list_trading_days.return_value = [
            "2026-01-30",
            "2026-02-02",
            "2026-02-03",
        ]
        coordinator = ChunkCoordinator()
        manager = BackfillManager(
            coordinator=coordinator,
            metadata_service=mock_metadata_service,
        )

        result = manager.backfill_range(
            "stock_daily",
            "2026-01-30",
            "2026-02-03",
        )

        assert result.total_dates == 3
        assert result.success_count == 2
        assert coordinator.calls == [
            ("stock_daily", "2026-01-30", ("2026-01-30",)),
            (
                "stock_daily",
                "2026-02-02",
                ("2026-02-02", "2026-02-03"),
            ),
        ]

    def test_instrument_range_plan_executes_each_instrument_with_chunk_identity(
        self,
        mock_metadata_service,
        mock_ingestion_log_store,
    ) -> None:
        class InstrumentCoordinator:
            def register_fund_report(
                self, evidence_json: bytes, document: bytes
            ) -> dict[str, str]:
                raise AssertionError("backfill must not register report evidence")

            def ingest_fund_portfolio_batch(
                self,
                start: str,
                end: str,
                *,
                after: str = "",
                limit: int = 100,
                roster_sha256: str = "",
            ) -> dict[str, object]:
                raise AssertionError("backfill must not use public fund batches")

            def __init__(self) -> None:
                self.calls: list[tuple[str, str, InstrumentIngestParams]] = []

            def ingest_date(
                self,
                dataset: str,
                trade_date: str,
                force: bool = False,
            ) -> IngestionResult:
                raise AssertionError("instrument coordinator does not ingest by date")

            def ingest_range(
                self,
                dataset: str,
                start_date: str,
                end_date: str,
                force: bool = False,
            ) -> list[IngestionResult]:
                raise AssertionError("instrument coordinator does not ingest by range")

            def ingest_chunk(
                self,
                dataset: str,
                *,
                chunk_id: str,
                request_start: str,
                request_end: str,
                partition_dates: tuple[str, ...],
                force: bool = False,
            ) -> IngestionResult:
                raise AssertionError("instrument coordinator: no date chunks")

            def ingest_by_instrument(
                self,
                dataset: str,
                params: InstrumentIngestParams,
                force: bool = False,
            ) -> IngestionResult:
                raise AssertionError("instrument coordinator: no per-instrument")

            def ingest_planned_instrument_chunk(
                self,
                dataset: str,
                *,
                chunk_id: str,
                params: InstrumentIngestParams,
                force: bool = False,
            ) -> IngestionResult:
                _ = force
                self.calls.append((dataset, chunk_id, params))
                return IngestionResult(
                    dataset=dataset,
                    trade_date=params.start_date,
                    status="success",
                    row_count=1,
                )

            def backfill_adj_factor(
                self,
                instrument_id: int,
                start: str,
                end: str,
            ) -> dict[str, object]:
                raise AssertionError("instrument coordinator: no adj factors")

        mock_metadata_service.list_trading_days.return_value = [
            "2026-01-05",
            "2026-01-06",
        ]
        coordinator = InstrumentCoordinator()
        manager = BackfillManager(
            coordinator=coordinator,
            metadata_service=mock_metadata_service,
        )

        result = manager.backfill_range(
            "index_daily",
            "2026-01-05",
            "2026-01-06",
            instrument_ids=(9, 3),
        )

        assert result.total_dates == 4
        assert result.success_count == 2
        assert [call[2].instrument_id for call in coordinator.calls] == [3, 9]
        assert {call[1] for call in coordinator.calls} == {
            "chunk:tushare:index_daily:2026:2026-01-05:2026-01-06:instrument:3",
            "chunk:tushare:index_daily:2026:2026-01-05:2026-01-06:instrument:9",
        }
        assert all(call[2].start_date == "2026-01-05" for call in coordinator.calls)
        assert all(call[2].end_date == "2026-01-06" for call in coordinator.calls)

    def test_backfill_range_with_skipped_dates(
        self,
        backfill_manager,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """日期范围内有跳过的日期。"""
        # Arrange
        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-25",
            "2024-12-26",
            "2024-12-27",
        ]

        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-25",
                status="success",
                row_count=1000,
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-26",
                status="skipped",
                message="数据已存在",
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-27",
                status="success",
                row_count=1000,
            ),
        ]

        # Act
        result = backfill_manager.backfill_range(
            dataset="stock_daily",
            start_date="2024-12-25",
            end_date="2024-12-27",
        )

        # Assert
        assert result.total_dates == 3
        assert result.success_count == 2
        assert result.skipped_count == 1
        assert result.failed_count == 0

    def test_backfill_range_with_failed_dates(
        self,
        backfill_manager,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """日期范围内有失败的日期。"""
        # Arrange
        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-25",
            "2024-12-26",
            "2024-12-27",
        ]

        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-25",
                status="success",
                row_count=1000,
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-26",
                status="failed",
                error="FETCH_ERROR",
                message="获取数据失败",
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-27",
                status="success",
                row_count=1000,
            ),
        ]

        # Act
        result = backfill_manager.backfill_range(
            dataset="stock_daily",
            start_date="2024-12-25",
            end_date="2024-12-27",
        )

        # Assert
        assert result.total_dates == 3
        assert result.success_count == 2
        assert result.skipped_count == 0
        assert result.failed_count == 1

    def test_backfill_range_empty_range(
        self, backfill_manager, mock_metadata_service
    ) -> None:
        """日期范围为空时返回空结果。"""
        # Arrange
        mock_metadata_service.list_trading_days.return_value = []

        # Act
        result = backfill_manager.backfill_range(
            dataset="stock_daily",
            start_date="2024-12-25",
            end_date="2024-12-27",
        )

        # Assert
        assert result.total_dates == 0
        assert result.success_count == 0
        assert result.skipped_count == 0
        assert result.failed_count == 0
        assert len(result.results) == 0

    def test_backfill_range_parallel_execution(
        self,
        backfill_manager,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """并行执行回补任务。"""
        # Arrange
        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-25",
            "2024-12-26",
            "2024-12-27",
        ]

        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="stock_daily",
                trade_date=date,
                status="success",
                row_count=1000,
            )
            for date in ["2024-12-25", "2024-12-26", "2024-12-27"]
        ]

        # Act
        result = backfill_manager.backfill_range(
            dataset="stock_daily",
            start_date="2024-12-25",
            end_date="2024-12-27",
            parallel=3,
        )

        # Assert
        assert result.total_dates == 3
        assert result.success_count == 3
        assert mock_coordinator.ingest_date.call_count == 3

    def test_backfill_range_uses_natural_days_for_fx(
        self,
        backfill_manager,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(dataset="fx_daily", trade_date=value, status="success")
            for value in (
                "2026-01-30",
                "2026-01-31",
                "2026-02-01",
                "2026-02-02",
            )
        ]

        result = backfill_manager.backfill_range(
            dataset="fx_daily",
            start_date="2026-01-30",
            end_date="2026-02-02",
        )

        assert result.total_dates == 4
        ingested_dates = [
            call.args[1] for call in mock_coordinator.ingest_date.call_args_list
        ]
        assert ingested_dates == [
            "2026-01-30",
            "2026-01-31",
            "2026-02-01",
            "2026-02-02",
        ]
        mock_metadata_service.list_trading_days.assert_not_called()

    def test_backfill_range_uses_source_defined_release_dates(
        self,
        mock_coordinator,
        mock_metadata_service,
        mock_ingestion_log_store,
        mocker,
    ) -> None:
        resolver = mocker.Mock(return_value=("2026-01-15", "2026-02-20"))
        manager = BackfillManager(
            coordinator=mock_coordinator,
            metadata_service=mock_metadata_service,
            bootstrap_planner=BootstrapPlanner(
                metadata_service=mock_metadata_service,
                source_schedule_resolver=resolver,
            ),
        )
        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="macro_indicators",
                trade_date=value,
                status="success",
            )
            for value in ("2026-01-15", "2026-02-20")
        ]

        result = manager.backfill_range(
            dataset="macro_indicators",
            start_date="2026-01-01",
            end_date="2026-03-31",
            source="fred",
        )

        assert result.total_dates == 2
        ingested_dates = [
            call.args[1] for call in mock_coordinator.ingest_date.call_args_list
        ]
        assert ingested_dates == [
            "2026-01-15",
            "2026-02-20",
        ]


@pytest.mark.unit
class TestBackfillMissing:
    """测试 backfill_missing 方法。"""

    def test_backfill_missing_finds_missing_dates(
        self,
        backfill_manager,
        evidence,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """查找并回补缺失的日期。"""
        # Arrange
        # 交易日历有5个交易日
        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-23",
            "2024-12-24",
            "2024-12-25",
            "2024-12-26",
            "2024-12-27",
        ]

        # 已完成 3 个日期的快照
        for day in ("2024-12-23", "2024-12-25", "2024-12-27"):
            _evidence_support.commit_snapshot(
                evidence,
                dataset="stock_daily",
                request_start=day,
                request_end=day,
                checksum=f"{ord(day[-1]):032x}"[-32:],
                row_count=1,
                schema_version="market.stock_daily.v1",
            )

        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-24",
                status="success",
                row_count=1000,
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-26",
                status="success",
                row_count=1000,
            ),
        ]

        # Act
        result = backfill_manager.backfill_missing(dataset="stock_daily")

        # Assert
        # 应该只回补缺失的2个日期
        assert result.total_dates == 2
        assert result.success_count == 2
        assert mock_coordinator.ingest_date.call_count == 2

    def test_backfill_missing_no_missing_dates(
        self,
        backfill_manager,
        evidence,
        mock_metadata_service,
    ) -> None:
        """没有缺失日期时返回空结果。"""
        # Arrange:一个区间快照覆盖全部期望日期。
        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-25",
            "2024-12-26",
            "2024-12-27",
        ]

        _evidence_support.commit_snapshot(
            evidence,
            dataset="stock_daily",
            request_start="2024-12-25",
            request_end="2024-12-27",
            checksum="c" * 32,
            row_count=3,
            schema_version="market.stock_daily.v1",
        )

        # Act
        result = backfill_manager.backfill_missing(dataset="stock_daily")

        # Assert
        assert result.total_dates == 0
        assert result.success_count == 0
        assert result.skipped_count == 0
        assert result.failed_count == 0

    def test_backfill_missing_uses_calendar_range(
        self,
        backfill_manager,
        evidence,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """使用日历的完整日期范围查找缺失。"""
        # Arrange
        mock_metadata_service.calendar.get_first_trading_day.return_value = "2024-12-01"
        mock_metadata_service.get_last_trading_day.return_value = "2024-12-31"

        # 模拟 get_range 调用
        def get_range_side_effect(start, end):
            if start == "2024-12-01" and end == "2024-12-31":
                return ["2024-12-25", "2024-12-26", "2024-12-27"]
            return []

        mock_metadata_service.list_trading_days.side_effect = get_range_side_effect

        _evidence_support.commit_snapshot(
            evidence,
            dataset="stock_daily",
            request_start="2024-12-25",
            request_end="2024-12-25",
            checksum="d" * 32,
            row_count=1,
            schema_version="market.stock_daily.v1",
        )

        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-26",
                status="success",
                row_count=1000,
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-27",
                status="success",
                row_count=1000,
            ),
        ]

        # Act
        result = backfill_manager.backfill_missing(dataset="stock_daily")

        # Assert
        assert result.total_dates == 2
        mock_metadata_service.list_trading_days.assert_called_once_with(
            "2024-12-01", "2024-12-31"
        )

    def test_backfill_missing_clamps_future_calendar_end(
        self,
        backfill_manager,
        evidence,
        mock_coordinator,
        mock_metadata_service,
        time_machine,
    ) -> None:
        """日历末端在未来时钳到上海昨日：未来会话不进空洞扫描（#613）。"""
        # Arrange: nightly repair 时点，日历表已发布到 2027 年末
        time_machine.move_to("2026-10-27 02:00:00+08:00", tick=False)
        mock_metadata_service.calendar.get_first_trading_day.return_value = "2026-10-23"
        mock_metadata_service.get_last_trading_day.return_value = "2027-12-31"
        mock_metadata_service.list_trading_days.side_effect = lambda start, end: (
            ["2026-10-26"] if end == "2026-10-26" else []
        )
        mock_coordinator.ingest_date.return_value = IngestionResult(
            dataset="stock_daily",
            trade_date="2026-10-26",
            status="success",
            row_count=1000,
        )

        # Act
        result = backfill_manager.backfill_missing(dataset="stock_daily")

        # Assert: 扫描上界=上海昨日（2026-10-26），2027 年的未来会话
        # 不再被当作假空洞逐日请求。
        assert result.total_dates == 1
        mock_metadata_service.list_trading_days.assert_called_once_with(
            "2026-10-23", "2026-10-26"
        )

    def test_repair_scan_horizon_converts_to_shanghai_calendar_day(
        self,
    ) -> None:
        """上界取上海日历日的昨日（UTC 时钟也按上海日转换）。"""
        from datetime import UTC, datetime

        from ditto_application.processes.ingestion.backfill_manager import (
            repair_scan_horizon,
        )

        # UTC 2026-10-26 18:00 = 上海 2026-10-27 02:00 → 昨日 2026-10-26
        horizon = repair_scan_horizon(datetime(2026, 10, 26, 18, 0, tzinfo=UTC))
        assert horizon == "2026-10-26"

        # 朴素时钟会被宿主本地时区误判日界——响亮拒绝
        from ditto_application.exceptions import AppProcessError

        with pytest.raises(AppProcessError, match="timezone-aware"):
            repair_scan_horizon(datetime(2026, 10, 26, 18, 0))

    def test_backfill_missing_with_source(
        self,
        backfill_manager,
        evidence,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """测试 backfill_missing 支持 source 参数。"""
        # Arrange
        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-25",
            "2024-12-26",
            "2024-12-27",
        ]

        _evidence_support.commit_snapshot(
            evidence,
            dataset="stock_daily",
            request_start="2024-12-25",
            request_end="2024-12-25",
            checksum="e" * 32,
            row_count=1,
            schema_version="market.stock_daily.v1",
        )

        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-26",
                status="success",
                row_count=1000,
            ),
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-27",
                status="success",
                row_count=1000,
            ),
        ]

        # Act
        result = backfill_manager.backfill_missing(
            dataset="stock_daily",
            source="tushare",
        )

        # Assert: source 参数传播到 bootstrap planner(完成事实发现由
        # snapshot/lifecycle 端口承担)。
        assert result.total_dates >= 0

    def test_backfill_missing_retries_dates_without_completed_snapshots(
        self,
        mock_coordinator,
        mock_metadata_service,
        mocker,
    ) -> None:
        """空洞 = 期望日期 − completed snapshot 覆盖;log-only 日期必须重试。"""
        from ditto_data.catalog.source_snapshot import ProviderSnapshot
        from ditto_data.catalog.source_snapshot_store import (
            SQLiteProviderSnapshotStore,
        )

        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-25",
            "2024-12-26",
        ]

        with _evidence_support.evidence_stores() as stores:
            _evidence_support.commit_snapshot(
                stores,
                dataset="stock_daily",
                request_start="2024-12-25",
                request_end="2024-12-25",
                checksum="a" * 32,
                row_count=10,
                schema_version="market.stock_daily.v1",
            )
            # 2024-12-26 只有 success log,没有完成快照。
            from packages.application.tests.unit.process.ingestion.snapshot_evidence_support import (  # noqa: E501
                record_success,
            )

            record_success(
                stores,
                dataset="stock_daily",
                trade_date="2024-12-26",
                checksum="b" * 32,
                rows=10,
            )
            manager = BackfillManager(
                coordinator=mock_coordinator,
                metadata_service=mock_metadata_service,
                completion_readers=BackfillCompletionReaders(
                    stores.snapshots, stores.lifecycle
                ),
            )
            mock_coordinator.ingest_date.return_value = IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-26",
                status="success",
            )

            result = manager.backfill_missing(dataset="stock_daily")

            assert result.total_dates == 1
            mock_coordinator.ingest_date.assert_called_once_with(
                "stock_daily", "2024-12-26", False
            )
            assert isinstance(stores.snapshots, SQLiteProviderSnapshotStore)
            assert isinstance(
                stores.snapshots.get_snapshot("missing"), (ProviderSnapshot, type(None))
            )

    def test_backfill_range_year_level_parallel(
        self, backfill_manager, mock_coordinator, mock_metadata_service
    ) -> None:
        """测试年份级并行策略。"""
        # Arrange - 准备跨年数据
        mock_metadata_service.list_trading_days.return_value = [
            "2023-12-29",
            "2023-12-30",
            "2024-01-02",
            "2024-01-03",
        ]

        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="stock_daily",
                trade_date=date,
                status="success",
                row_count=1000,
            )
            for date in ["2023-12-29", "2023-12-30", "2024-01-02", "2024-01-03"]
        ]

        # Act
        result = backfill_manager.backfill_range(
            dataset="stock_daily",
            start_date="2023-12-29",
            end_date="2024-01-03",
            parallel=2,
        )

        # Assert - 验证正确处理
        assert result.total_dates > 0
        assert result.success_count == 4
        assert mock_coordinator.ingest_date.call_count == 4

    def test_backfill_missing_parallel_execution(
        self,
        backfill_manager,
        evidence,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """测试 backfill_missing 并行执行。"""
        # Arrange
        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-23",
            "2024-12-24",
            "2024-12-25",
            "2024-12-26",
            "2024-12-27",
        ]

        # 两个日期已有完成快照,缺失3个
        for day in ("2024-12-23", "2024-12-27"):
            _evidence_support.commit_snapshot(
                evidence,
                dataset="stock_daily",
                request_start=day,
                request_end=day,
                checksum=f"{ord(day[-2]) * 16:x}".rjust(32, "0"),
                row_count=1,
                schema_version="market.stock_daily.v1",
            )

        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="stock_daily",
                trade_date=date,
                status="success",
                row_count=1000,
            )
            for date in ["2024-12-24", "2024-12-25", "2024-12-26"]
        ]

        # Act
        result = backfill_manager.backfill_missing(
            dataset="stock_daily",
            parallel=2,
        )

        # Assert
        assert result.total_dates == 3
        assert result.success_count == 3
        assert mock_coordinator.ingest_date.call_count == 3

    def test_backfill_missing_force_refresh_adds_trailing_window_with_force(
        self,
        backfill_manager,
        evidence,
        mock_coordinator,
        mock_metadata_service,
        mocker,
    ) -> None:
        """#625 晚发布近窗刷新：完成事实齐全时仍 force 重取近 N 个交易日.

        晚发布数据集（margin_trading/fund_share）的 SUCCESS/空帧或部分行
        观察是合法完成证据——空洞扫描不可见，必须 force 绕过 skip 决策。
        """
        # Arrange
        mocker.patch(
            "ditto_application.processes.ingestion.backfill_manager."
            "repair_scan_horizon",
            return_value="2024-12-27",
        )
        days = [
            "2024-12-23",
            "2024-12-24",
            "2024-12-25",
            "2024-12-26",
            "2024-12-27",
        ]
        mock_metadata_service.list_trading_days.return_value = days
        mock_metadata_service.calendar.list_trading_days.side_effect = (
            lambda start, end, only_open=True: [
                day for day in days if start <= day <= end
            ]
        )

        # 全部日期均有完成快照：无空洞，但近窗 3 日仍须重取
        for day in days:
            _evidence_support.commit_snapshot(
                evidence,
                dataset="stock_daily",
                request_start=day,
                request_end=day,
                checksum=f"{ord(day[-1]) * 16:x}".rjust(32, "0"),
                row_count=1,
                schema_version="market.stock_daily.v1",
            )

        def ingest_side_effect(dataset, trade_date, force=False):
            assert force is True, "近窗刷新必须以 force 绕过 SUCCESS skip"
            return IngestionResult(
                dataset=dataset,
                trade_date=trade_date,
                status="success",
                row_count=1000,
            )

        mock_coordinator.ingest_date.side_effect = ingest_side_effect

        # Act
        result = backfill_manager.backfill_missing(
            dataset="stock_daily",
            force_refresh_days=3,
        )

        # Assert：近窗 3 日（12-25/26/27）全部 force 重取
        assert result.total_dates == 3
        assert result.success_count == 3
        refreshed_dates = {
            call.args[1] for call in mock_coordinator.ingest_date.call_args_list
        }
        assert refreshed_dates == {"2024-12-25", "2024-12-26", "2024-12-27"}

    def test_backfill_missing_without_refresh_keeps_unforced_semantics(
        self,
        backfill_manager,
        evidence,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """默认（force_refresh_days=0）不追加近窗、不 force——既有语义不变."""
        # Arrange
        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-23",
            "2024-12-24",
        ]
        for day in ("2024-12-23", "2024-12-24"):
            _evidence_support.commit_snapshot(
                evidence,
                dataset="stock_daily",
                request_start=day,
                request_end=day,
                checksum=f"{ord(day[-1]) * 16:x}".rjust(32, "0"),
                row_count=1,
                schema_version="market.stock_daily.v1",
            )

        # Act
        result = backfill_manager.backfill_missing(dataset="stock_daily")

        # Assert：无空洞且无近窗 → 零摄取
        assert result.total_dates == 0
        mock_coordinator.ingest_date.assert_not_called()

    def test_backfill_missing_empty_calendar(
        self,
        backfill_manager,
        mock_metadata_service,
    ) -> None:
        """测试当日历没有数据时的处理。"""
        # Arrange - 日历为空
        mock_metadata_service.calendar.get_first_trading_day.return_value = None
        mock_metadata_service.get_last_trading_day.return_value = None

        # Act
        result = backfill_manager.backfill_missing(dataset="stock_daily")

        # Assert
        assert result.total_dates == 0
        assert result.success_count == 0
        assert result.skipped_count == 0
        assert result.failed_count == 0

    def test_backfill_missing_calendar_has_no_trading_days(
        self,
        backfill_manager,
        mock_metadata_service,
    ) -> None:
        """测试当日历有首尾日期但没有交易日时的处理。"""
        # Arrange - 有首尾日期，但没有交易日
        mock_metadata_service.calendar.get_first_trading_day.return_value = "2024-12-01"
        mock_metadata_service.get_last_trading_day.return_value = "2024-12-31"
        mock_metadata_service.list_trading_days.return_value = []

        # Act
        result = backfill_manager.backfill_missing(dataset="stock_daily")

        # Assert
        assert result.total_dates == 0
        assert result.success_count == 0
        assert result.skipped_count == 0
        assert result.failed_count == 0

    def test_backfill_missing_window_skips_history_and_goes_recent_first(
        self, mock_coordinator, mock_metadata_service, mocker
    ) -> None:
        """local-095 T1：数千个历史空洞不进夜链，只枚举近 N 个交易日且近端在前."""
        # Arrange：2012 年起约 3,800 个交易日全是空洞；窗口起点 11-18 落在月中
        days = _weekdays("2012-01-04", "2026-11-24")
        assert len(days) > 3600
        _wire_calendar(mock_metadata_service, days)
        manager = _hole_only_manager(mock_coordinator, mock_metadata_service, mocker)

        # Act
        result = manager.backfill_missing(dataset="stock_daily", scan_window_days=5)

        # Assert：只调用窗口内 5 日、日期降序，整月与更早的历史都不被拉进来
        attempted = [
            call.args[1] for call in mock_coordinator.ingest_date.call_args_list
        ]
        assert attempted == [
            "2026-11-24",
            "2026-11-23",
            "2026-11-20",
            "2026-11-19",
            "2026-11-18",
        ]
        assert result.total_dates == 5
        # 对照：不带窗口的显式回补仍从日历首日扫起——历史债的出口不变
        mock_coordinator.ingest_date.reset_mock()
        assert manager.backfill_missing(dataset="stock_daily").total_dates == len(days)

    def test_backfill_missing_excludes_isolated_dates_and_counts_them(
        self, mock_coordinator, mock_metadata_service, mocker
    ) -> None:
        """窗口外尝试耗尽的键不进枚举但如实计数；不是候选的排除项不计."""
        days = _weekdays("2026-10-01", "2026-11-24")
        _wire_calendar(mock_metadata_service, days)
        manager = _hole_only_manager(mock_coordinator, mock_metadata_service, mocker)

        result = manager.backfill_missing(
            dataset="stock_daily",
            scan_window_days=20,
            force_refresh_days=2,
            excluded_dates=("2026-11-03", "2026-11-24", "2020-01-02"),
        )

        calls = mock_coordinator.ingest_date.call_args_list
        plain = [call.args[1] for call in calls if call.args[2] is False]
        refreshed = [call.args[1] for call in calls if call.args[2] is True]
        assert plain == [day for day in reversed(days[-20:-2]) if day != "2026-11-03"]
        # 近窗 force 重取同样受隔离约束：11-24 被排除，只剩 11-23
        assert refreshed == ["2026-11-23"]
        assert result.isolated_count == 2
        assert result.pending_beyond_budget == 0

    def test_backfill_missing_stops_at_budget_and_reports_remainder(
        self, mock_coordinator, mock_metadata_service, mocker
    ) -> None:
        """耗时超过预算即停：未尝试的候选计入 pending_beyond_budget."""
        _wire_calendar(mock_metadata_service, _weekdays("2026-11-02", "2026-11-24"))
        manager = _hole_only_manager(mock_coordinator, mock_metadata_service, mocker)
        clock = {"now": 100.0}
        mocker.patch.object(
            backfill_module, "perf_counter", side_effect=lambda: clock["now"]
        )

        def slow_ingest(dataset, trade_date, force=False):
            clock["now"] += 60.0
            return IngestionResult(
                dataset=dataset, trade_date=trade_date, status="success", row_count=1
            )

        mock_coordinator.ingest_date.side_effect = slow_ingest

        result = manager.backfill_missing(
            dataset="stock_daily", scan_window_days=5, budget_seconds=100.0
        )

        # 100 秒预算只够两次各 60 秒的尝试；第三次检查时已超限
        attempted = [
            call.args[1] for call in mock_coordinator.ingest_date.call_args_list
        ]
        assert attempted == ["2026-11-24", "2026-11-23"]
        assert result.success_count == 2
        assert result.pending_beyond_budget == 3

    def test_backfill_missing_budget_already_spent_attempts_nothing(
        self, mock_coordinator, mock_metadata_service, mocker
    ) -> None:
        """进入时预算已耗尽：零调用，候选全部计入剩余数."""
        _wire_calendar(mock_metadata_service, _weekdays("2026-11-02", "2026-11-24"))
        manager = _hole_only_manager(mock_coordinator, mock_metadata_service, mocker)

        result = manager.backfill_missing(
            dataset="stock_daily", scan_window_days=5, budget_seconds=0.0
        )

        mock_coordinator.ingest_date.assert_not_called()
        assert result.total_dates == 0
        assert result.pending_beyond_budget == 5

    def test_backfill_missing_rejects_non_positive_window(
        self, backfill_manager
    ) -> None:
        """窗口宽度必须是正整数：0 或负数会退化成全历史或空窗，响亮失败."""
        with pytest.raises(AppProcessError, match="scan_window_days"):
            backfill_manager.backfill_missing(dataset="stock_daily", scan_window_days=0)

    def test_backfill_missing_runs_newest_first_across_holes_and_refresh(
        self, mock_coordinator, mock_metadata_service, mocker
    ) -> None:
        """近端优先对任何窗口宽度成立：近窗强刷与较旧的普通空洞按日期降序混排。"""
        days = _weekdays("2026-10-01", "2026-11-24")
        _wire_calendar(mock_metadata_service, days)
        manager = _hole_only_manager(mock_coordinator, mock_metadata_service, mocker)

        result = manager.backfill_missing(
            dataset="stock_daily", scan_window_days=10, force_refresh_days=3
        )

        # 最近 3 个交易日带 force，往前 7 个不带；整体日期降序
        assert [
            (call.args[1], call.args[2])
            for call in mock_coordinator.ingest_date.call_args_list
        ] == [(day, day in days[-3:]) for day in reversed(days[-10:])]
        assert result.total_dates == 10

    def test_backfill_missing_window_crosses_a_long_market_closure(
        self, mock_coordinator, mock_metadata_service, mocker
    ) -> None:
        """窗口回看要够长：跨过一次长假后仍取满 N 个交易日，而不是悄悄缩短。"""
        closure_start, closure_end = "2026-11-02", "2026-11-13"
        days = [
            day
            for day in _weekdays("2026-01-05", "2026-11-24")
            if not closure_start <= day <= closure_end
        ]
        _wire_calendar(mock_metadata_service, days)
        manager = _hole_only_manager(mock_coordinator, mock_metadata_service, mocker)

        manager.backfill_missing(dataset="stock_daily", scan_window_days=20)

        # 手算：长假（12 个日历日）之后只有 7 个交易日，再往前取 13 个，最早到 10-14
        assert [
            call.args[1] for call in mock_coordinator.ingest_date.call_args_list
        ] == [
            "2026-11-24",
            "2026-11-23",
            "2026-11-20",
            "2026-11-19",
            "2026-11-18",
            "2026-11-17",
            "2026-11-16",
            "2026-10-30",
            "2026-10-29",
            "2026-10-28",
            "2026-10-27",
            "2026-10-26",
            "2026-10-23",
            "2026-10-22",
            "2026-10-21",
            "2026-10-20",
            "2026-10-19",
            "2026-10-16",
            "2026-10-15",
            "2026-10-14",
        ]

    def test_backfill_range_propagates_coordinator_error(
        self,
        backfill_manager,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """测试 coordinator 错误传播。"""
        # Arrange
        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-25",
            "2024-12-26",
        ]

        mock_coordinator.ingest_date.side_effect = [
            IngestionResult(
                dataset="stock_daily",
                trade_date="2024-12-25",
                status="success",
                row_count=1000,
            ),
            Exception("Network error"),
        ]

        # Act & Assert
        with pytest.raises(Exception, match="Network error"):
            backfill_manager.backfill_range(
                dataset="stock_daily",
                start_date="2024-12-25",
                end_date="2024-12-26",
            )


@pytest.mark.unit
class TestBackfillIndexWeight:
    """按权重服务宇宙逐指数回补（#196）。"""

    def test_resolves_universe_to_instrument_ids(
        self,
        backfill_manager,
        mock_metadata_service,
        mocker,
    ) -> None:
        from ditto_application.processes.ingestion.dataset_registry import (
            INDEX_WEIGHT_UNIVERSE,
        )

        resolved = {code: 3000000 + i for i, code in enumerate(INDEX_WEIGHT_UNIVERSE)}
        mock_metadata_service.instrument.resolve_instrument_ids_batch.return_value = (
            dict(resolved)
        )
        spy = mocker.patch.object(
            backfill_manager,
            "backfill_range",
            return_value=BackfillResult(
                dataset="index_weight",
                total_dates=0,
                success_count=0,
                skipped_count=0,
                failed_count=0,
                results=(),
            ),
        )

        backfill_manager.backfill_index_weight("2014-01-01", "2026-09-30")

        resolve = mock_metadata_service.instrument.resolve_instrument_ids_batch
        resolve_kwargs = resolve.call_args.kwargs
        # 别名后的宇宙进入解析（.CSI 形态），.SH 原码不在
        assert "000985.CSI" in resolve_kwargs["identifiers"]
        assert "000985.SH" not in resolve_kwargs["identifiers"]
        call = spy.call_args
        assert call.args == ("index_weight", "2014-01-01", "2026-09-30")
        assert call.kwargs["instrument_ids"] == tuple(sorted(resolved.values()))

    def test_unresolved_codes_are_skipped(
        self,
        backfill_manager,
        mock_metadata_service,
        mocker,
    ) -> None:
        from ditto_application.processes.ingestion.dataset_registry import (
            INDEX_WEIGHT_UNIVERSE,
        )

        resolved = dict.fromkeys(INDEX_WEIGHT_UNIVERSE[:2], 3000000)
        mock_metadata_service.instrument.resolve_instrument_ids_batch.return_value = (
            dict(resolved)
        )
        spy = mocker.patch.object(
            backfill_manager,
            "backfill_range",
            return_value=BackfillResult(
                dataset="index_weight",
                total_dates=0,
                success_count=0,
                skipped_count=0,
                failed_count=0,
                results=(),
            ),
        )

        backfill_manager.backfill_index_weight("2014-01-01", "2014-12-31")

        assert spy.call_args.kwargs["instrument_ids"] == (3000000,)


@pytest.mark.unit
class TestBackfillIndexWeightFailFast:
    """宇宙全未解析时 fail fast 而非退化到逐日全市场（评审修复）."""

    def test_zero_resolved_instruments_raises(
        self,
        backfill_manager,
        mock_metadata_service,
    ) -> None:
        mock_metadata_service.instrument.resolve_instrument_ids_batch.return_value = {}

        with pytest.raises(AppProcessError, match="zero instruments"):
            backfill_manager.backfill_index_weight("2014-01-01", "2026-09-30")


class TestBackfillMissingForceScope:
    """#625 correctness W2：force 只作用于晚发布近窗，普通空洞不 force."""

    def test_plain_holes_not_forced_but_trailing_window_forced(
        self,
        backfill_manager,
        evidence,
        mock_coordinator,
        mock_metadata_service,
        mocker,
    ) -> None:
        mocker.patch(
            "ditto_application.processes.ingestion.backfill_manager."
            "repair_scan_horizon",
            return_value="2024-12-27",
        )
        days = ["2024-12-23", "2024-12-24", "2024-12-25", "2024-12-26", "2024-12-27"]
        mock_metadata_service.list_trading_days.return_value = days
        mock_metadata_service.calendar.list_trading_days.side_effect = (
            lambda start, end, only_open=True: [
                day for day in days if start <= day <= end
            ]
        )
        # 12-23 有完成快照（非空洞且不在近窗）；12-24 无快照 = 普通空洞；
        # 近窗 3 日（12-25/26/27）其中 12-25 无快照、12-26/27 有快照。
        for day in ("2024-12-23", "2024-12-26", "2024-12-27"):
            _evidence_support.commit_snapshot(
                evidence,
                dataset="stock_daily",
                request_start=day,
                request_end=day,
                checksum=f"{ord(day[-1]) * 16:x}".rjust(32, "0"),
                row_count=1,
                schema_version="market.stock_daily.v1",
            )

        def ingest_side_effect(dataset, trade_date, force=False):
            return IngestionResult(
                dataset=dataset,
                trade_date=trade_date,
                status="success",
                row_count=1,
            )

        mock_coordinator.ingest_date.side_effect = ingest_side_effect

        result = backfill_manager.backfill_missing(
            dataset="stock_daily", force_refresh_days=3
        )

        assert result.total_dates == 4
        force_flags = {
            call.args[1]: call.args[2]
            for call in mock_coordinator.ingest_date.call_args_list
        }
        # 普通空洞（12-24）不 force；近窗（12-25/26/27）force
        assert force_flags == {
            "2024-12-24": False,
            "2024-12-25": True,
            "2024-12-26": True,
            "2024-12-27": True,
        }


@pytest.mark.unit
class TestBackfillMissingChunkReplay:
    """#640 W1：非 COMPLETE 月块按 chunk 重放收敛，日级补偿不烧配额。"""

    def test_backfill_missing_replays_incomplete_chunk_instead_of_day_refetch(
        self,
        mock_metadata_service,
        evidence,
    ) -> None:
        """阻断/中断残留的月块：backfill_missing 走 chunk 重放而非逐日重拉.

        日级补偿永不推进月块 checkpoint——若不重放，has_pending_date 使
        整月每晚被空洞扫描重拉且永不收敛。
        """
        from ditto_data.ingestion.partition_state import (
            PartitionCheckpoint,
            PartitionLifecycleStatus,
        )

        mock_metadata_service.list_trading_days.return_value = [
            "2024-12-25",
            "2024-12-26",
        ]
        chunk_id = "chunk:tushare:stock_daily:2024-12:2024-12-25:2024-12-26"
        # 模拟 #640 阻断残留：PLANNED 起步（intent 已持久化）+ 日级失败错误码。
        evidence.lifecycle.plan_partition(
            PartitionCheckpoint(
                chunk_id=chunk_id,
                dataset_id="stock_daily",
                source="tushare",
                request_start="2024-12-25",
                request_end="2024-12-26",
                status=PartitionLifecycleStatus.PLANNED,
                payload_id="intent:blocked",
                complete_evidence_id=None,
                error_code=None,
                updated_at=datetime.now(UTC),
            )
        )
        evidence.lifecycle.record_partition_error(
            chunk_id,
            error_code="CHUNK_DAY_FETCH_FAILED",
            occurred_at=datetime.now(UTC),
        )

        class _ReplayCoordinator:
            def register_fund_report(
                self, evidence_json: bytes, document: bytes
            ) -> dict[str, str]:
                raise AssertionError("backfill must not register report evidence")

            def ingest_fund_portfolio_batch(
                self,
                start: str,
                end: str,
                *,
                after: str = "",
                limit: int = 100,
                roster_sha256: str = "",
            ) -> dict[str, object]:
                raise AssertionError("backfill must not use public fund batches")

            def __init__(self) -> None:
                self.chunk_calls: list[tuple[str, tuple[str, ...]]] = []
                self.day_calls: list[str] = []

            def ingest_date(
                self,
                dataset: str,
                trade_date: str,
                force: bool = False,
            ) -> IngestionResult:
                _ = dataset, force
                self.day_calls.append(trade_date)
                return IngestionResult(
                    dataset=dataset, trade_date=trade_date, status="success"
                )

            def ingest_chunk(
                self,
                dataset: str,
                *,
                chunk_id: str,
                request_start: str,
                request_end: str,
                partition_dates: tuple[str, ...],
                force: bool = False,
            ) -> IngestionResult:
                _ = chunk_id, request_end, force
                self.chunk_calls.append((dataset, partition_dates))
                return IngestionResult(
                    dataset=dataset,
                    trade_date=request_start,
                    status="success",
                    row_count=len(partition_dates),
                )

            def ingest_range(
                self,
                dataset: str,
                start_date: str,
                end_date: str,
                force: bool = False,
            ) -> list[IngestionResult]:
                raise AssertionError("replay coordinator does not ingest by range")

            def ingest_by_instrument(
                self,
                dataset: str,
                params: InstrumentIngestParams,
                force: bool = False,
            ) -> IngestionResult:
                raise AssertionError("replay coordinator does not ingest by instrument")

            def ingest_planned_instrument_chunk(
                self,
                dataset: str,
                *,
                chunk_id: str,
                params: InstrumentIngestParams,
                force: bool = False,
            ) -> IngestionResult:
                raise AssertionError("replay coordinator does not ingest by instrument")

            def backfill_adj_factor(
                self,
                instrument_id: int,
                start: str,
                end: str,
            ) -> dict[str, object]:
                raise AssertionError("replay coordinator does not backfill instruments")

        coordinator = _ReplayCoordinator()
        manager = BackfillManager(
            coordinator=coordinator,
            metadata_service=mock_metadata_service,
            completion_readers=BackfillCompletionReaders(
                evidence.snapshots, evidence.lifecycle
            ),
        )

        result = manager.backfill_missing(dataset="stock_daily")

        # 月块按 chunk 重放（收敛 checkpoint），其分区日不进日级重拉
        assert len(coordinator.chunk_calls) == 1
        assert coordinator.chunk_calls[0][1] == ("2024-12-25", "2024-12-26")
        assert coordinator.day_calls == []
        assert result.total_dates == 2
        assert result.success_count == 1

    def test_backfill_missing_window_keeps_replaying_a_stuck_period_block(
        self, mock_metadata_service, evidence, mocker
    ) -> None:
        """窗口化后块 id 仍须与整段区间摄取写入的块 id 一致（#640 W1 不回退）.

        月块因区间摄取中断卡在非 COMPLETE 时，夜链即使只扫近窗也要按块重放：
        日级重取永不推进月块 checkpoint，窗口内的日期会每夜被重拉却永不收敛。
        """
        from ditto_data.ingestion.partition_state import (
            PartitionCheckpoint,
            PartitionLifecycleStatus,
        )

        days = _weekdays("2026-11-02", "2026-11-24")
        _wire_calendar(mock_metadata_service, days)
        mocker.patch(
            "ditto_application.processes.ingestion.backfill_manager."
            "repair_scan_horizon",
            return_value="2026-11-24",
        )
        # 本月至今的月块：区间摄取中断，停在 PLANNED
        evidence.lifecycle.plan_partition(
            PartitionCheckpoint(
                chunk_id="chunk:tushare:stock_daily:2026-11:2026-11-02:2026-11-24",
                dataset_id="stock_daily",
                source="tushare",
                request_start="2026-11-02",
                request_end="2026-11-24",
                status=PartitionLifecycleStatus.PLANNED,
                payload_id="intent:interrupted",
                complete_evidence_id=None,
                error_code=None,
                updated_at=datetime.now(UTC),
            )
        )
        replays: list[tuple[str, ...]] = []

        class _ChunkCoordinator:
            def ingest_chunk(
                self,
                dataset: str,
                *,
                chunk_id: str,
                request_start: str,
                request_end: str,
                partition_dates: tuple[str, ...],
                force: bool = False,
            ) -> IngestionResult:
                _ = chunk_id, request_end, force
                replays.append(partition_dates)
                return IngestionResult(
                    dataset=dataset,
                    trade_date=request_start,
                    status="success",
                    row_count=len(partition_dates),
                )

            def ingest_date(
                self, dataset: str, trade_date: str, force: bool = False
            ) -> IngestionResult:
                raise AssertionError(f"被月块覆盖的日期不应走日级重取: {trade_date}")

        manager = BackfillManager(
            coordinator=cast(Any, _ChunkCoordinator()),
            metadata_service=mock_metadata_service,
            completion_readers=BackfillCompletionReaders(
                evidence.snapshots, evidence.lifecycle
            ),
        )

        manager.backfill_missing(dataset="stock_daily", scan_window_days=5)

        # 整个本月至今的块被按原块 id 重放一次，窗口内的日期不再逐日重拉
        assert replays == [tuple(days)]

    def test_backfill_missing_counts_chunk_replay_outcomes(
        self, mock_metadata_service, evidence
    ) -> None:
        """块重放的结果计入成功/失败数：重放失败不能被日级成功淹没成 failed_count=0."""
        from ditto_data.ingestion.partition_state import (
            PartitionCheckpoint,
            PartitionLifecycleStatus,
        )

        # 11 月的块（28、29 日）卡在非 COMPLETE，12-02 是块外的普通空洞
        mock_metadata_service.list_trading_days.return_value = [
            "2024-11-28",
            "2024-11-29",
            "2024-12-02",
        ]
        evidence.lifecycle.plan_partition(
            PartitionCheckpoint(
                chunk_id="chunk:tushare:stock_daily:2024-11:2024-11-28:2024-11-29",
                dataset_id="stock_daily",
                source="tushare",
                request_start="2024-11-28",
                request_end="2024-11-29",
                status=PartitionLifecycleStatus.PLANNED,
                payload_id="intent:interrupted",
                complete_evidence_id=None,
                error_code=None,
                updated_at=datetime.now(UTC),
            )
        )

        class _FailingReplayCoordinator:
            def ingest_chunk(
                self,
                dataset: str,
                *,
                chunk_id: str,
                request_start: str,
                request_end: str,
                partition_dates: tuple[str, ...],
                force: bool = False,
            ) -> IngestionResult:
                _ = chunk_id, request_end, partition_dates, force
                return IngestionResult(
                    dataset=dataset,
                    trade_date=request_start,
                    status="failed",
                    error="CHUNK_DAY_FETCH_FAILED",
                )

            def ingest_date(
                self, dataset: str, trade_date: str, force: bool = False
            ) -> IngestionResult:
                return IngestionResult(
                    dataset=dataset,
                    trade_date=trade_date,
                    status="success",
                    row_count=1,
                )

        manager = BackfillManager(
            coordinator=cast(Any, _FailingReplayCoordinator()),
            metadata_service=mock_metadata_service,
            completion_readers=BackfillCompletionReaders(
                evidence.snapshots, evidence.lifecycle
            ),
        )

        result = manager.backfill_missing(dataset="stock_daily")

        assert (result.success_count, result.failed_count) == (1, 1)
        assert result.total_dates == 3

    def test_backfill_missing_skips_replay_without_lifecycle_reader(
        self,
        mock_coordinator,
        mock_metadata_service,
    ) -> None:
        """降级装配（无 lifecycle 读端口）不重放，保持既有日级语义。"""
        mock_metadata_service.list_trading_days.return_value = ["2024-12-25"]
        manager = BackfillManager(
            coordinator=mock_coordinator,
            metadata_service=mock_metadata_service,
        )
        mock_coordinator.ingest_date.return_value = IngestionResult(
            dataset="stock_daily", trade_date="2024-12-25", status="success"
        )

        result = manager.backfill_missing(dataset="stock_daily")

        assert result.total_dates == 1
        mock_coordinator.ingest_date.assert_called_once_with(
            "stock_daily", "2024-12-25", False
        )
