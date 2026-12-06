"""Sparse PIT recovery flow adapter tests."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import polars as pl
import pytest
import time_machine
from ditto_application.processes.ingestion.retry_manager import (
    RepairIncomplete,
    UnresolvedScope,
)
from ditto_application.processes.ingestion.sparse_recovery_models import (
    SparsePITComponentRecoveryResult,
    SparsePITReattestationRequest,
    SparsePITReattestationResult,
)
from ditto_apps.jobs.close_run_evidence import load_close_events
from ditto_apps.models.close_session import ClosePublicationReceipt
from ditto_data.ingestion.ingestion_log_store import IngestionLogStore
from ditto_data.models.ingestion import (
    BackfillResult,
    IngestionLog,
    IngestionResult,
    IngestionStatus,
)
from ditto_data.storage.runtime.ingestion.ingestion_log_reader import (
    IngestionLogReader,
)
from ditto_data.storage.runtime.ingestion.ingestion_log_writer import (
    IngestionLogWriter,
)
from ditto_platform.foundation import SQLiteClient, SQLitePool
from pytest_mock import MockerFixture


def _prefect_runner(entrypoint: Any) -> Any:
    return getattr(entrypoint, "func", getattr(entrypoint, "fn", entrypoint))


@pytest.mark.pit
def test_margin_first_fetch_waits_for_its_scheduled_time(
    mocker: MockerFixture,
    tmp_path: Path,
    time_machine: time_machine.TimeMachineFixture,
) -> None:
    from ditto_application.processes.ingestion.published_refresh import (
        PublishedRefreshProcess,
    )
    from ditto_apps.jobs.flows import repair as repair_module
    from ditto_data.ingestion.published_refresh_evidence import (
        PublishedRefreshEvidenceStore,
    )

    early = datetime.fromisoformat("2026-12-02T09:49:59.844780+08:00")
    scheduled = datetime.fromisoformat("2026-12-02T09:50:00+08:00")
    time_machine.move_to(early, tick=False)
    calendar = mocker.Mock()
    calendar.calendar_status.return_value = "open"
    calendar.previous_session_or_gap.return_value = (date(2026, 12, 1), True)
    coordinator = mocker.Mock()
    coordinator.ingest_date.return_value.status = "success"
    snapshots = mocker.Mock()
    snapshots.list_snapshots.return_value = []
    evidence = PublishedRefreshEvidenceStore(tmp_path)
    process = PublishedRefreshProcess(
        coordinator=coordinator,
        calendar=calendar,
        snapshots=snapshots,
        lifecycle=mocker.Mock(),
        audit=mocker.Mock(),
        evidence=evidence,
        fred_series=(),
    )
    mocker.patch.object(repair_module, "flow_run", scheduled_start_time=scheduled)
    mocker.patch.object(
        repair_module, "margin_first_fetch_effective_on", return_value=date(2026, 12, 1)
    )
    mocker.patch.object(
        repair_module,
        "create_ingestion_bundle",
        return_value=nullcontext(SimpleNamespace(published_refresh=process)),
    )

    def wait(seconds: float) -> None:
        assert seconds == pytest.approx(0.15522)
        coordinator.ingest_date.assert_not_called()
        time_machine.move_to(scheduled, tick=False)

    mocker.patch.object(repair_module, "sleep", side_effect=wait, create=True)
    result = _prefect_runner(repair_module.margin_published_refresh_flow)()

    assert result["attempted"] is True
    assert result["trade_date"] == "2026-12-01"
    assert evidence.read_margin(scheduled.date(), "first_fetch") == result
    coordinator.ingest_date.assert_called_once_with(
        "margin_trading", "2026-12-01", force=True
    )


@pytest.mark.pit
def test_etf_share_morning_uses_planned_day_and_retries_without_force(
    mocker: MockerFixture, time_machine: time_machine.TimeMachineFixture
) -> None:
    from ditto_apps.jobs.flows import repair as repair_module

    planned = datetime.fromisoformat("2026-12-05T08:45:00+08:00")
    time_machine.move_to("2026-12-07T11:30:00+08:00", tick=False)
    runtime = mocker.patch.object(
        repair_module, "flow_run", scheduled_start_time=planned
    )
    metadata = mocker.Mock()
    calendar = [
        date(2026, 12, 5),
        date(2026, 12, 4),
        date(2026, 12, 3),
        date(2026, 12, 2),
        date(2026, 12, 1),
        date(2026, 11, 30),
    ]
    previous = dict(pairwise(calendar))
    metadata.previous_session_or_gap.side_effect = lambda day: (previous[day], True)
    target, *completed_days = (day.isoformat() for day in calendar[1:])
    coordinator = mocker.Mock()
    skipped = [IngestionResult("fund_share", day, "skipped") for day in completed_days]
    coordinator.ingest_date.side_effect = [
        IngestionResult("fund_share", target, "failed", error="ETF_COVERAGE_PENDING"),
        *skipped,
        IngestionResult("fund_share", target, "success"),
        *skipped,
    ]
    container = mocker.patch.object(repair_module, "make_app_container").return_value
    mocker.patch.object(
        repair_module,
        "create_ingestion_bundle",
        return_value=nullcontext(
            SimpleNamespace(coordinator=coordinator, metadata_facade=metadata)
        ),
    )
    mocker.patch.object(repair_module, "close_publication_enabled", return_value=True)
    mocker.patch.object(repair_module, "log_scheduled_outcome")

    run = _prefect_runner(repair_module.etf_share_published_refresh_flow)
    first = run()
    runtime.scheduled_start_time = planned.replace(hour=10)
    second = run()

    assert first["status"] == "pending_publication"
    assert second["status"] == "complete"
    assert first["trade_date"] == second["trade_date"] == "2026-12-04"
    assert (
        metadata.previous_session_or_gap.call_args_list
        == [mocker.call(day) for day in calendar[:-1]] * 2
    )
    assert (
        coordinator.ingest_date.call_args_list
        == [mocker.call("fund_share", day) for day in (target, *completed_days)] * 2
    )
    assert container.get.return_value.refresh_listed_share.call_count == 2


def test_etf_share_morning_recovers_known_sessions_and_reports_calendar_gap(
    mocker: MockerFixture, time_machine: time_machine.TimeMachineFixture
) -> None:
    from ditto_apps.jobs.flows import repair as repair_module

    planned = datetime.fromisoformat("2026-12-05T08:45:00+08:00")
    time_machine.move_to(planned, tick=False)
    mocker.patch.object(repair_module, "flow_run", scheduled_start_time=planned)
    metadata = mocker.Mock()
    metadata.previous_session_or_gap.side_effect = [
        (date(2026, 12, 4), True),
        (date(2026, 12, 3), True),
        (date(2026, 12, 2), False),
    ]
    coordinator = mocker.Mock()
    coordinator.ingest_date.side_effect = lambda dataset, day: IngestionResult(
        dataset, day, "success"
    )
    mocker.patch.object(repair_module, "make_app_container")
    mocker.patch.object(
        repair_module,
        "create_ingestion_bundle",
        return_value=nullcontext(
            SimpleNamespace(coordinator=coordinator, metadata_facade=metadata)
        ),
    )
    mocker.patch.object(repair_module, "close_publication_enabled", return_value=False)
    log = mocker.patch.object(repair_module, "log_scheduled_outcome")

    with pytest.raises(RuntimeError, match="calendar missing at 2026-12-02"):
        _prefect_runner(repair_module.etf_share_published_refresh_flow)()

    assert coordinator.ingest_date.call_args_list == [
        mocker.call("fund_share", day) for day in ("2026-12-04", "2026-12-03")
    ]
    assert log.call_args.kwargs["outcome"] == "failed"


def test_sparse_pit_runner_delegates_to_application_process(
    mocker: MockerFixture,
) -> None:
    from ditto_apps.jobs.flows import repair as repair_module

    application_result = SparsePITReattestationResult(
        dataset="balance_sheet",
        source="tushare",
        signal_date="2026-07-16",
        passed=True,
        component_dates=("2026-06-30",),
        components=(
            SparsePITComponentRecoveryResult(
                trade_date="2026-06-30",
                passed=True,
                checksum="sha256:component",
                row_count=12,
            ),
        ),
        source_snapshot_id="snapshot:tushare:balance_sheet:aggregate",
        source_snapshot_ids=("snapshot:tushare:balance_sheet:2026-06-30",),
        row_count=12,
    )
    bundle = mocker.MagicMock()
    bundle.sparse_pit_reattestation.run.return_value = application_result
    bundle.metadata_facade.list_trading_days.return_value = ["2026-11-05"]
    context = mocker.MagicMock()
    context.__enter__.return_value = bundle
    context.__exit__.return_value = None
    create_bundle = mocker.patch.object(
        repair_module,
        "create_ingestion_bundle",
        return_value=context,
    )

    result = repair_module.run_sparse_pit_reattestation(
        dataset="balance_sheet",
        signal_date="2026-07-16",
        source="tushare",
    )

    create_bundle.assert_called_once_with(source="tushare")
    bundle.sparse_pit_reattestation.run.assert_called_once_with(
        SparsePITReattestationRequest(
            dataset="balance_sheet",
            source="tushare",
            signal_date="2026-07-16",
        )
    )
    assert result == application_result.to_dict()


def test_sparse_pit_prefect_flow_uses_plain_runner(mocker: MockerFixture) -> None:
    from ditto_apps.jobs.flows import repair as repair_module

    runner = mocker.patch.object(
        repair_module,
        "run_sparse_pit_reattestation",
        return_value={"passed": True},
    )

    result = _prefect_runner(repair_module.sparse_pit_reattestation_flow)(
        dataset="balance_sheet",
        signal_date="2026-07-16",
        source="tushare",
    )

    assert result == {"passed": True}
    runner.assert_called_once_with(
        dataset="balance_sheet",
        signal_date="2026-07-16",
        source="tushare",
    )


def test_sparse_pit_prefect_flow_fails_when_evidence_does_not_pass(
    mocker: MockerFixture,
) -> None:
    from ditto_apps.jobs.flows import repair as repair_module

    mocker.patch.object(
        repair_module,
        "run_sparse_pit_reattestation",
        return_value={
            "passed": False,
            "error": "SPARSE_REATTEST_COMPONENT_FAILED",
        },
    )

    with pytest.raises(RuntimeError, match="SPARSE_REATTEST_COMPONENT_FAILED"):
        _prefect_runner(repair_module.sparse_pit_reattestation_flow)(
            dataset="balance_sheet",
            signal_date="2026-07-16",
            source="tushare",
        )


def _mock_bundle_context(mocker: MockerFixture, bundle: Any) -> None:
    from ditto_apps.jobs.flows import repair as repair_module

    # #658 B1B：daily flow 收尾查询最终未解决失败——默认桩为无遗留，
    # 需要断言终态的测试自行覆盖 final_failure_state 返回值。
    bundle.retry_manager.final_failure_state.return_value = {
        "unresolved_groups": [],
        "unresolved_total": 0,
        "unresolved_sample": [],
        "sample_truncated": False,
    }
    # local-095 T1：按必需范围分桶默认无未解行——断言隔离/历史债/夜数的测试自行覆盖。
    bundle.retry_manager.unresolved_by_scope.return_value = UnresolvedScope(
        required=(), accepted=0, outside=()
    )
    bundle.metadata_facade.list_trading_days.return_value = ["2026-11-05"]
    bundle.metadata_facade.previous_session_or_gap.return_value = (
        date(2026, 11, 5),
        True,
    )
    context = mocker.MagicMock()
    context.__enter__.return_value = bundle
    context.__exit__.return_value = None
    mocker.patch.object(
        repair_module,
        "create_ingestion_bundle",
        return_value=context,
    )


@pytest.mark.unit
class TestDailyRepairCompensationSelection:
    """#623 补偿选择：按真实失败记录发现，禁全注册表每日回补。"""

    @staticmethod
    def _excluded_projection() -> list[dict[str, object]]:
        """RetryManager.compensation_selection 非瞬态投影的真实形状。"""
        return [
            {
                "dataset": "global_index_daily",
                "error_code": "UNKNOWN_ERROR",
                "kind": "permanent",
                "failure_count": 2,
                "oldest_trade_date": "2026-10-28",
                "newest_trade_date": "2026-10-29",
            },
            {
                "dataset": "hk_hold",
                "error_code": "EMPTY_DATA",
                "kind": "source_missing",
                "failure_count": 5,
                "oldest_trade_date": "2026-10-28",
                "newest_trade_date": "2026-10-29",
            },
        ]

    def test_default_discovers_transient_failures_only(
        self, mocker: MockerFixture
    ) -> None:
        """datasets=None：重试=瞬态失败数据集（发现），空洞=消费者关键白名单。"""
        from ditto_apps.jobs.flows import repair as repair_module

        bundle = mocker.MagicMock()
        bundle.retry_manager.compensation_selection.return_value = (
            ["cash_flow", "etf_nav"],
            self._excluded_projection(),
        )
        _mock_bundle_context(mocker, bundle)
        retry_flow = mocker.patch.object(
            repair_module,
            "retry_failed_flow",
            return_value={"retried_count": 0, "success_count": 0},
        )
        holes_flow = mocker.patch.object(
            repair_module,
            "repair_holes_flow",
            return_value={"repaired_count": 0},
        )

        result = _prefect_runner(repair_module.daily_repair_flow)()

        assert [c.kwargs["dataset"] for c in retry_flow.call_args_list] == [
            "cash_flow",
            "etf_nav",
        ]
        hole_calls = [
            c
            for c in holes_flow.call_args_list
            if "refetch_window_days" not in c.kwargs
        ]
        refresh_calls = [
            c for c in holes_flow.call_args_list if "refetch_window_days" in c.kwargs
        ]
        assert [c.kwargs["dataset"] for c in hole_calls] == list(
            repair_module.CONSUMER_CRITICAL_HOLE_DATASETS
        )
        # 两融还在夜间重取，ETF 份额已移入早间任务。
        assert [c.kwargs["dataset"] for c in refresh_calls] == list(
            repair_module.LATE_PUBLISHING_REFRESH_DATASETS
        )
        assert all(
            c.kwargs["refetch_window_days"]
            == repair_module.LATE_PUBLISHING_REFRESH_WINDOW_DAYS
            for c in refresh_calls
        )
        summary = result["summary"]
        assert summary["retry_datasets"] == ["cash_flow", "etf_nav"]
        assert summary["holes_datasets"] == list(
            repair_module.CONSUMER_CRITICAL_HOLE_DATASETS
        )
        assert summary["refresh_datasets"] == list(
            repair_module.LATE_PUBLISHING_REFRESH_DATASETS
        )
        # 永久/源缺失失败保留原因与补偿范围（人工裁决可见）。
        excluded = summary["excluded_failure_groups"]
        assert [item["dataset"] for item in excluded] == [
            "global_index_daily",
            "hk_hold",
        ]
        assert excluded[0]["kind"] == "permanent"
        assert excluded[1]["kind"] == "source_missing"
        assert excluded[0]["failure_count"] == 2

    def test_default_without_transient_failures_only_scans_critical_holes(
        self, mocker: MockerFixture
    ) -> None:
        """无瞬态失败时不重试任何数据集（非瞬态不自动补偿）。"""
        from ditto_apps.jobs.flows import repair as repair_module

        bundle = mocker.MagicMock()
        bundle.retry_manager.compensation_selection.return_value = ([], [])
        _mock_bundle_context(mocker, bundle)
        retry_flow = mocker.patch.object(
            repair_module,
            "retry_failed_flow",
        )
        holes_flow = mocker.patch.object(
            repair_module,
            "repair_holes_flow",
            return_value={"repaired_count": 0},
        )

        result = _prefect_runner(repair_module.daily_repair_flow)()

        retry_flow.assert_not_called()
        hole_calls = [
            c
            for c in holes_flow.call_args_list
            if "refetch_window_days" not in c.kwargs
        ]
        refresh_calls = [
            c for c in holes_flow.call_args_list if "refetch_window_days" in c.kwargs
        ]
        assert len(hole_calls) == len(repair_module.CONSUMER_CRITICAL_HOLE_DATASETS)
        assert len(refresh_calls) == len(repair_module.LATE_PUBLISHING_REFRESH_DATASETS)
        assert result["summary"]["retry_datasets"] == []
        assert result["summary"]["refresh_datasets"] == list(
            repair_module.LATE_PUBLISHING_REFRESH_DATASETS
        )

    def test_explicit_datasets_keep_retry_and_holes_on_same_list(
        self, mocker: MockerFixture
    ) -> None:
        """显式 datasets：维持既有手动语义（重试+空洞逐数据集）。"""
        from ditto_apps.jobs.flows import repair as repair_module

        _mock_bundle_context(mocker, mocker.MagicMock())
        retry_flow = mocker.patch.object(
            repair_module,
            "retry_failed_flow",
            return_value={"retried_count": 0, "success_count": 0},
        )
        holes_flow = mocker.patch.object(
            repair_module,
            "repair_holes_flow",
            return_value={"repaired_count": 0},
        )

        result = _prefect_runner(repair_module.daily_repair_flow)(
            datasets=["stock_daily"],
        )

        assert [c.kwargs["dataset"] for c in retry_flow.call_args_list] == [
            "stock_daily"
        ]
        assert [c.kwargs["dataset"] for c in holes_flow.call_args_list] == [
            "stock_daily"
        ]
        assert result["summary"]["retry_datasets"] == ["stock_daily"]
        assert result["summary"]["holes_datasets"] == ["stock_daily"]
        # 显式 datasets 保持手动语义：不追加晚发布近窗刷新
        assert result["summary"]["refresh_datasets"] == []

    def test_discovered_stale_dataset_does_not_kill_repair(
        self, mocker: MockerFixture
    ) -> None:
        """correctness #623 F2：补偿发现含失效数据集名时逐项隔离。

        ingestion_log 驱动的发现可能返回已改名/移除/权限被撤的数据集；
        单个编排异常不得拖垮整晚修补——消费者关键数据集的空洞扫描
        仍须执行，错误留痕在结果里。
        """
        from ditto_apps.jobs.flows import repair as repair_module

        bundle = mocker.MagicMock()
        bundle.retry_manager.compensation_selection.return_value = (
            ["stale_dataset", "etf_nav"],
            [],
        )
        _mock_bundle_context(mocker, bundle)
        retry_flow = mocker.patch.object(
            repair_module,
            "retry_failed_flow",
            side_effect=[
                ValueError("unknown dataset: stale_dataset"),
                {"retried_count": 1, "success_count": 1},
            ],
        )
        holes_flow = mocker.patch.object(
            repair_module,
            "repair_holes_flow",
            return_value={"repaired_count": 0},
        )

        with pytest.raises(RuntimeError, match="repair orchestration failed"):
            _prefect_runner(repair_module.daily_repair_flow)()

        # 其他数据集及空洞扫描仍执行；最终编排状态不能假成功。
        hole_calls = [
            c
            for c in holes_flow.call_args_list
            if "refetch_window_days" not in c.kwargs
        ]
        assert len(hole_calls) == len(repair_module.CONSUMER_CRITICAL_HOLE_DATASETS)
        assert retry_flow.call_count == 2


@pytest.mark.unit
class TestDailyRepairFinalState:
    """#658 B1B：终态按账本未解决行判定，不以尝试次数加总冒充。"""

    def test_final_unresolved_reported_in_summary(self, mocker: MockerFixture) -> None:
        """三个 flow 执行后重查未解决失败，耗尽项如实报告不静默绿色收尾."""
        from ditto_apps.jobs.flows import repair as repair_module

        bundle = mocker.MagicMock()
        bundle.retry_manager.compensation_selection.return_value = ([], [])
        _mock_bundle_context(mocker, bundle)
        bundle.retry_manager.final_failure_state.return_value = {
            "unresolved_groups": [
                {
                    "dataset": "etf_nav",
                    "total": 3,
                    "exhausted": 2,
                    "pending_transient": 1,
                    "pending_non_transient": 0,
                    "oldest_trade_date": "2026-10-27",
                    "newest_trade_date": "2026-10-29",
                }
            ],
            "unresolved_total": 3,
            "unresolved_sample": [
                {
                    "dataset": "etf_nav",
                    "source": "tushare",
                    "trade_date": "2026-10-27",
                    "error_code": "RATE_LIMIT",
                    "attempts": 3,
                }
            ],
            "sample_truncated": False,
        }
        mocker.patch.object(
            repair_module,
            "retry_failed_flow",
            return_value={"retried_count": 0, "success_count": 0},
        )
        mocker.patch.object(
            repair_module,
            "repair_holes_flow",
            return_value={"repaired_count": 0},
        )

        result = _prefect_runner(repair_module.daily_repair_flow)()

        summary = result["summary"]
        assert summary["final_unresolved"]["unresolved_total"] == 3
        assert "遗留未解决 3 项" in summary["message"]
        assert "重试耗尽 2 项" in summary["message"]

    def test_zero_unresolved_keeps_clean_message(self, mocker: MockerFixture) -> None:
        """无遗留时消息不带终态后缀（正常绿色收尾）。"""
        from ditto_apps.jobs.flows import repair as repair_module

        bundle = mocker.MagicMock()
        bundle.retry_manager.compensation_selection.return_value = ([], [])
        _mock_bundle_context(mocker, bundle)
        mocker.patch.object(
            repair_module,
            "retry_failed_flow",
            return_value={"retried_count": 1, "success_count": 1},
        )
        mocker.patch.object(
            repair_module,
            "repair_holes_flow",
            return_value={"repaired_count": 0},
        )

        result = _prefect_runner(repair_module.daily_repair_flow)()

        assert result["summary"]["final_unresolved"]["unresolved_total"] == 0
        assert "遗留未解决" not in result["summary"]["message"]


def _fail(day: str, *, dataset: str) -> IngestionLog:
    return IngestionLog(
        dataset=dataset,
        source="tushare",
        trade_date=day,
        status=IngestionStatus.FAIL,
        error_code="FETCH_ERROR",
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


class _ScriptedSource:
    """脚本化来源：记下被请求的 (数据集, 交易日)，并像真实摄取那样落台账。"""

    def __init__(
        self,
        logs: IngestionLogStore,
        *,
        minutes_per_call: float = 0.0,
    ) -> None:
        self.logs = logs
        self.minutes_per_call = minutes_per_call
        self.clock: dict[str, float] = {"now": 0.0}
        self.always_failing: set[tuple[str, str]] = set()
        self.failure_codes: dict[tuple[str, str], str] = {}
        self.requests: list[tuple[str, str]] = []

    def ingest_date(
        self, dataset: str, trade_date: str, force: bool = False
    ) -> IngestionResult:
        self.requests.append((dataset, trade_date))
        self.clock["now"] += self.minutes_per_call * 60.0
        key = (dataset, trade_date)
        failed = key in self.always_failing
        error = self.failure_codes.get(key, "FETCH_ERROR") if failed else None
        self.logs.save_log(
            IngestionLog(
                dataset=dataset,
                source="tushare",
                trade_date=trade_date,
                status=IngestionStatus.FAIL if failed else IngestionStatus.SUCCESS,
                error_code=error,
                rows=None if failed else 1,
            )
        )
        return IngestionResult(
            dataset=dataset,
            trade_date=trade_date,
            status="failed" if failed else "success",
            row_count=None if failed else 1,
            error=error,
        )


def _nightly(
    mocker: MockerFixture,
    tmp_path: Path,
    *,
    probe_observations: bool = False,
    **source_options: Any,
) -> tuple[_ScriptedSource, IngestionLogStore]:
    """隔离状态根上的真实夜链：只有来源是脚本，其余都是真的。

    flow、RetryManager、BackfillManager 与规划器均为真实实现。
    台账与 close 事件日志都落在 tmp_path；读回 jsonl 的才是真正落盘的证据。
    计划日 2026-11-25 02:00 的默认范围为已经过去的五个交易日，即 11-18 至 11-24。
    """
    from ditto_application.processes.ingestion import (
        backfill_manager as backfill_module,
    )
    from ditto_application.processes.ingestion.backfill_manager import BackfillManager
    from ditto_application.processes.ingestion.bootstrap_planner import BootstrapPlanner
    from ditto_application.processes.ingestion.retry_manager import RetryManager
    from ditto_apps.jobs import close_session
    from ditto_apps.jobs.flows import repair as repair_module
    from ditto_data.catalog.source_health_evidence import SourceHealthFacts

    client = SQLiteClient(SQLitePool(str(tmp_path / "ledger.sqlite")))
    log_reader = IngestionLogReader(client)
    logs = IngestionLogStore(log_reader, IngestionLogWriter(client))
    source = _ScriptedSource(logs, **source_options)
    days = _weekdays("2012-01-04", "2026-11-25")

    def in_range(start: str, end: str) -> list[str]:
        return [day for day in days if start <= day <= end]

    def read_scope(
        keys: tuple[tuple[str, str], ...], trade_dates: tuple[str, ...]
    ) -> SourceHealthFacts:
        return SourceHealthFacts(
            (), (), (), log_reader.list_for_scope(keys, trade_dates)
        )

    calendar = mocker.Mock()
    calendar.get_first_trading_day.return_value = days[0]
    calendar.list_trading_days.side_effect = lambda start, end, only_open=True: (
        in_range(start, end)
    )
    metadata_service = mocker.Mock()
    metadata_service.calendar = calendar
    metadata_service.get_last_trading_day.return_value = "2027-12-31"
    metadata_service.list_trading_days.side_effect = in_range
    bundle = SimpleNamespace(
        coordinator=source,
        retry_manager=RetryManager(
            coordinator=cast(Any, source),
            ingestion_log_store=logs,
            source="tushare",
        ),
        backfill_manager=BackfillManager(
            coordinator=cast(Any, source),
            metadata_service=metadata_service,
            bootstrap_planner=BootstrapPlanner(metadata_service=metadata_service),
            source_health_reader=read_scope if probe_observations else None,
        ),
        metadata_facade=SimpleNamespace(
            list_trading_days=metadata_service.list_trading_days,
            previous_session_or_gap=lambda day: (
                date.fromisoformat(
                    in_range(days[0], (day - timedelta(days=1)).isoformat())[-1]
                ),
                True,
            ),
        ),
    )
    mocker.patch.object(
        repair_module, "create_ingestion_bundle", return_value=nullcontext(bundle)
    )
    mocker.patch.object(
        repair_module,
        "retry_failed_flow",
        _prefect_runner(repair_module.retry_failed_flow),
    )
    mocker.patch.object(
        repair_module,
        "repair_holes_flow",
        _prefect_runner(repair_module.repair_holes_flow),
    )
    mocker.patch.object(repair_module, "resolve_trade_date", return_value="2026-11-25")
    mocker.patch.object(
        backfill_module, "repair_scan_horizon", return_value="2026-11-24"
    )
    mocker.patch.object(
        backfill_module, "perf_counter", side_effect=lambda: source.clock["now"]
    )
    mocker.patch.object(
        repair_module, "perf_counter", side_effect=lambda: source.clock["now"]
    )
    mocker.patch.object(
        close_session, "perf_counter", side_effect=lambda: source.clock["now"]
    )
    mocker.patch("ditto_apps.close_events.configured_state_root", return_value=tmp_path)
    return source, logs


@pytest.mark.parametrize(
    ("hour", "share_error", "blocking_dataset", "blocking_day", "blocking_code"),
    [
        (2, "EMPTY_DATA_UNEXPECTED", None, None, None),
        (2, "ETF_COVERAGE_PENDING", None, None, None),
        (
            2,
            "EMPTY_DATA_UNEXPECTED",
            "fund_share",
            "2026-11-23",
            "SOURCE_CONTRACT_ERROR",
        ),
        (2, "EMPTY_DATA_UNEXPECTED", "fund_share", "2026-11-24", "SOURCE_AUTH_ERROR"),
        (2, "EMPTY_DATA_UNEXPECTED", "pledge_ratio", "2026-11-24", "NETWORK_ERROR"),
        (
            10,
            "EMPTY_DATA_UNEXPECTED",
            "margin_trading",
            "2026-11-24",
            "EMPTY_DATA_UNEXPECTED",
        ),
    ],
)
def test_nightly_repair_defers_only_the_expected_publication_wait(
    mocker: MockerFixture,
    tmp_path: Path,
    hour: int,
    share_error: str,
    blocking_dataset: str | None,
    blocking_day: str | None,
    blocking_code: str | None,
) -> None:
    from ditto_apps.jobs.flows import repair as repair_module

    source, logs = _nightly(mocker, tmp_path)
    mocker.patch.object(
        repair_module,
        "flow_run",
        scheduled_start_time=datetime.fromisoformat(
            f"2026-11-25T{hour:02d}:00:00+08:00"
        ),
    )
    mocker.patch.object(
        repair_module,
        "margin_first_fetch_effective_on",
        return_value=date(2026, 11, 25),
    )
    mocker.patch.object(repair_module, "close_publication_enabled", return_value=False)
    target = "2026-11-24"
    failures = {
        ("margin_trading", target): "EMPTY_DATA_UNEXPECTED",
        ("fund_share", "2026-11-23"): "ETF_COVERAGE_PENDING",
        ("fund_share", target): share_error,
        ("pledge_ratio", target): "EMPTY_DATA_UNEXPECTED",
    }
    if blocking_dataset and blocking_day and blocking_code:
        failures[blocking_dataset, blocking_day] = blocking_code
    for (dataset, day), code in failures.items():
        logs.save_log(
            IngestionLog(
                dataset=dataset,
                source="tushare",
                trade_date=day,
                status=IngestionStatus.FAIL,
                error_code=code,
            )
        )
    source.always_failing = set(failures)
    source.failure_codes = failures
    run = _prefect_runner(repair_module.daily_repair_flow)

    if blocking_dataset and blocking_day and blocking_code:
        with pytest.raises(
            RepairIncomplete,
            match=(
                "1 required unresolved failures; "
                f"first={blocking_dataset}/{blocking_day}/{blocking_code}"
            ),
        ):
            run()
    else:
        result = run()
        assert result["required_state"]["required_unresolved"] == 0
        assert result["required_state"]["pending_publication"] == [
            {
                "dataset": "fund_share",
                "trade_date": "2026-11-23",
                "error_code": "ETF_COVERAGE_PENDING",
            },
            {
                "dataset": "fund_share",
                "trade_date": target,
                "error_code": share_error,
            },
            {
                "dataset": "margin_trading",
                "trade_date": target,
                "error_code": "EMPTY_DATA_UNEXPECTED",
            },
            {
                "dataset": "pledge_ratio",
                "trade_date": target,
                "error_code": "EMPTY_DATA_UNEXPECTED",
            },
        ]
        assert ("margin_trading", target) not in source.requests
        assert ("fund_share", "2026-11-23") not in source.requests
        assert ("fund_share", target) not in source.requests
        for dataset in ("fund_share", "margin_trading"):
            entry = logs.get_log(dataset, "tushare", target)
            assert entry is not None
            assert entry.status is IngestionStatus.FAIL


def _close_events(tmp_path: Path) -> list[dict[str, object]]:
    return list(load_close_events(tuple((tmp_path / "logs").glob("*.jsonl"))))


@pytest.mark.unit
class TestDailyRepairWindowAndBudget:
    """local-095 T1：夜链只处理必需窗口、近端优先、窗口外耗尽键隔离、带时长预算。"""

    @pytest.mark.parametrize(
        "failure", [RuntimeError, OSError, pl.exceptions.ColumnNotFoundError]
    )
    def test_close_recovery_processes_later_dates_before_failing_the_night(
        self, mocker: MockerFixture, tmp_path: Path, failure: type[Exception]
    ) -> None:
        from ditto_apps.jobs import close_session
        from ditto_apps.jobs.flows import repair as repair_module

        _nightly(mocker, tmp_path)
        earlier = date(2026, 11, 23)
        later = date(2026, 11, 24)
        checked_at = datetime(2026, 11, 25, 2, tzinfo=UTC)
        store = close_session.CloseSessionEvidence(tmp_path)
        store.write(
            ClosePublicationReceipt(
                trade_date=earlier, checked_at=checked_at, status="waiting"
            )
        )
        mocker.patch.object(
            repair_module, "close_publication_enabled", return_value=True
        )
        mocker.patch.object(close_session, "make_app_container")
        mocker.patch.object(
            close_session, "close_operations_root", return_value=tmp_path
        )
        mocker.patch.object(close_session, "resolve_previous_close", return_value=later)
        verifications = mocker.patch.object(
            close_session.CloseReleaseVerifications, "from_container"
        )
        verifications.return_value.registered_days.return_value = ()

        def publish_day(day, **_):
            if day == earlier:
                raise failure("older session failed")
            return ClosePublicationReceipt(
                trade_date=day,
                checked_at=checked_at,
                status="published",
                data_version_id="a" * 64,
                etf_data_version_id="e" * 64,
            )

        publish = mocker.patch.object(
            close_session, "run_close_session", side_effect=publish_day
        )

        with pytest.raises(RuntimeError, match="close recovery blocked: 2026-11-23"):
            _prefect_runner(repair_module.daily_repair_flow)()

        assert [call.args[0] for call in publish.call_args_list] == [
            later,
            later,
            earlier,
        ]
        diagnostic = ClosePublicationReceipt.model_validate_json(
            (tmp_path / "recovery-errors" / f"{earlier.isoformat()}.json").read_bytes()
        )
        assert diagnostic.status == "blocked"
        assert (
            diagnostic.reason == f"CLOSE_RECOVERY_ERROR run_session {failure.__name__}"
        )
        (summary,) = [
            event
            for event in _close_events(tmp_path)
            if event["event"] == "repair_nightly_summary"
        ]
        assert summary["close_blocked_dates"] == [earlier.isoformat()]

    def test_close_recovery_keeps_older_receipts_outside_the_required_window(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        from ditto_apps.jobs import close_session
        from ditto_apps.jobs.flows import repair as repair_module

        _nightly(mocker, tmp_path)
        older, target = date(2026, 11, 17), date(2026, 11, 24)
        boundary = date(2026, 11, 18)
        checked_at = datetime(2026, 11, 25, 2, tzinfo=UTC)
        archived = ClosePublicationReceipt(
            trade_date=older,
            checked_at=checked_at,
            status="blocked",
            reason="ETF_PUBLICATION_REVIEW_REQUIRED",
            scope_issues={"csi_etf_broad": "SCOPE_RECEIPT_MISSING"},
        )
        store = close_session.CloseSessionEvidence(tmp_path)
        store.write(archived)
        store.write(
            ClosePublicationReceipt(
                trade_date=boundary, checked_at=checked_at, status="waiting"
            )
        )
        mocker.patch.object(
            repair_module, "close_publication_enabled", return_value=True
        )
        mocker.patch.object(close_session, "make_app_container")
        mocker.patch.object(
            close_session, "close_operations_root", return_value=tmp_path
        )
        mocker.patch.object(
            close_session, "resolve_previous_close", return_value=target
        )
        verifications = mocker.patch.object(
            close_session.CloseReleaseVerifications, "from_container"
        )
        verifications.return_value.registered_days.return_value = (date(2026, 11, 16),)
        publish = mocker.patch.object(
            close_session,
            "run_close_session",
            side_effect=lambda day, **_: (
                archived
                if day == older
                else ClosePublicationReceipt(
                    trade_date=day, checked_at=checked_at, status="published"
                )
            ),
        )

        result = _prefect_runner(repair_module.daily_repair_flow)()

        assert [call.args[0] for call in publish.call_args_list] == [
            target,
            target,
            boundary,
        ]
        assert result["summary"]["close_blocked_dates"] == []
        assert store.read(older) == archived

    def test_nightly_rechecks_publication_after_repairing_etf_inputs(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        from ditto_apps.jobs import close_session
        from ditto_apps.jobs.flows import repair as repair_module

        source, _ = _nightly(mocker, tmp_path)
        day = date(2026, 11, 24)
        mocker.patch.object(
            repair_module, "close_publication_enabled", return_value=True
        )
        mocker.patch.object(close_session, "make_app_container")
        mocker.patch.object(
            close_session, "close_operations_root", return_value=tmp_path
        )
        mocker.patch.object(close_session, "resolve_previous_close", return_value=day)
        archive = mocker.patch.object(
            close_session.CloseReleaseVerifications, "from_container"
        )
        archive.return_value.registered_days.return_value = ()

        states = []

        def publish(target, **_):
            status = (
                "published"
                if ("etf_daily", day.isoformat()) in source.requests
                else "blocked"
            )
            states.append(status)
            return ClosePublicationReceipt(
                trade_date=target,
                checked_at=datetime.now(UTC),
                status=status,
            )

        mocker.patch.object(close_session, "run_close_session", side_effect=publish)
        report = _prefect_runner(repair_module.daily_repair_flow)()
        assert states == ["blocked", "published"]
        assert report["summary"]["close_blocked_dates"] == []

    def test_nightly_scan_stops_at_the_window_and_runs_refresh_first(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """头号反例：2012 年起约 3,800 个交易日全是空洞，夜链只请求近 5 日。"""
        from ditto_apps.jobs.flows import repair as repair_module

        source, _ = _nightly(mocker, tmp_path)
        history = _weekdays("2012-01-04", "2026-11-24")
        assert len(history) > 3600
        window = ["2026-11-18", "2026-11-19", "2026-11-20", "2026-11-23", "2026-11-24"]
        assert history[-5:] == window

        _prefect_runner(repair_module.daily_repair_flow)()

        # 历史日零枚举：全部请求都落在枚举窗口内
        assert {day for _, day in source.requests} == set(window)
        datasets = [dataset for dataset, _ in source.requests]
        # 近端优先：同一数据集内日期降序，晚发布近窗刷新整体排在空洞扫描之前
        for dataset in (
            *repair_module.LATE_PUBLISHING_REFRESH_DATASETS,
            *repair_module.CONSUMER_CRITICAL_HOLE_DATASETS,
        ):
            requested = [day for name, day in source.requests if name == dataset]
            assert requested == window[::-1]
        refresh = [
            i
            for i, name in enumerate(datasets)
            if name in repair_module.LATE_PUBLISHING_REFRESH_DATASETS
        ]
        holes = [
            i
            for i, name in enumerate(datasets)
            if name in repair_module.CONSUMER_CRITICAL_HOLE_DATASETS
        ]
        assert max(refresh) < min(holes)
        assert [
            event["stage"]
            for event in _close_events(tmp_path)
            if event["event"] == "repair_stage_outcome"
        ] == ["retry", "late_refresh", "holes"]

    def test_outside_exhausted_keys_are_isolated_while_inside_ones_still_block(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
        time_machine: time_machine.TimeMachineFixture,
    ) -> None:
        """窗口外耗尽键不出现且被计数；窗口内耗尽键照常重试并阻断。"""
        from ditto_apps.jobs.flows import repair as repair_module

        # 台账的首个尝试时间由写入方取「当下」：冻结在 11-21（上海正午，UTC 仍是
        # 同一日，宿主时区不影响结果）。它在当夜夜链收尾（03:00）之后，属于 11-22
        # 那一夜——到计划日 11-25 是 4 夜。
        time_machine.move_to("2026-11-21 12:00:00+08:00", tick=False)
        source, logs = _nightly(mocker, tmp_path)
        # 写入方插入时 attempts 固定为 1、同键每次落账加一：重复三次才是「尝试耗尽」
        for _ in range(3):
            logs.save_log(_fail("2012-01-04", dataset="etf_daily"))
            logs.save_log(_fail("2026-11-18", dataset="margin_trading"))
            logs.save_log(_fail("2026-11-24", dataset="margin_trading"))
        source.always_failing = {("margin_trading", "2026-11-24")}
        logs.save_log(_fail("2026-11-24", dataset="pledge_ratio"))

        with pytest.raises(
            RepairIncomplete,
            match="1 required unresolved failures; first=margin_trading/2026-11-24",
        ):
            _prefect_runner(repair_module.daily_repair_flow)(
                required_dates=("2026-11-19", "2026-11-24")
            )

        assert ("margin_trading", "2026-11-18") not in source.requests
        assert ("etf_daily", "2012-01-04") not in source.requests
        assert ("margin_trading", "2026-11-24") in source.requests
        assert ("pledge_ratio", "2026-11-24") in source.requests
        # 阻断夜拿不到返回值：汇总在终态判定之前经真实导出路径落盘
        events = _close_events(tmp_path)
        (summary,) = [
            event for event in events if event["event"] == "repair_nightly_summary"
        ]
        # 隔离计数是隔离集合的深度：2012 年那个与落在必需窗口外的 11-18；
        # 今晚只有后者恰好也是枚举候选
        assert summary["isolated_count"] == 2
        assert summary["isolated_skipped"] == 1
        assert summary["history_debt"] == 2
        assert summary["max_nights_since_first_attempt"] == 4
        assert summary["pending_beyond_budget"] == 0
        # 两融在 5 日窗口内有一个隔离日和一个失败日，三个已修补日照样计入。
        (refresh_stage,) = [
            event for event in events if event.get("stage") == "late_refresh"
        ]
        assert refresh_stage["work_count"] == 3

    def test_explicit_datasets_keep_the_summary_to_their_own_scope(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """显式指定数据集时，隔离与历史债只数这些数据集，不把范围外的失败键算进来。"""
        from ditto_apps.jobs.flows import repair as repair_module

        source, logs = _nightly(mocker, tmp_path)
        for _ in range(3):
            logs.save_log(_fail("2026-11-18", dataset="fund_share"))
            logs.save_log(_fail("2012-01-04", dataset="etf_daily"))
        window = _weekdays("2012-01-04", "2026-11-24")[-5:]

        result = _prefect_runner(repair_module.daily_repair_flow)(
            datasets=["stock_daily"]
        )

        assert source.requests == [("stock_daily", day) for day in reversed(window)]
        summary = result["summary"]
        assert summary["isolated_count"] == 0
        assert summary["history_debt"] == 0

    def test_nightly_stops_at_the_time_budget_and_reports_the_remainder(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        """耗时超过预算即停并报告剩余数；没轮到的数据集按名顺延。"""
        from ditto_apps.jobs.flows import repair as repair_module

        # 每次请求耗 12 分钟：30 分钟预算只够第一个数据集跑三次
        source, _ = _nightly(mocker, tmp_path, minutes_per_call=12.0)

        result = _prefect_runner(repair_module.daily_repair_flow)(
            enumeration={"time_budget_minutes": 30}
        )

        assert source.requests == [
            ("margin_trading", day)
            for day in ("2026-11-24", "2026-11-23", "2026-11-20")
        ]
        summary = result["summary"]
        assert summary["pending_beyond_budget"] == 2
        assert summary["budget_deferred_datasets"] == [
            *repair_module.CONSUMER_CRITICAL_HOLE_DATASETS,
        ]
        assert "预算耗尽, 剩余 2 项待办, 顺延 4 个数据集" in summary["message"]

    @pytest.mark.parametrize(
        "override",
        [
            {"hole_window_days": 21},
            {"hole_window_days": 0},
            {"time_budget_minutes": 0},
            {"parallel": 0},
        ],
    )
    def test_invalid_enumeration_fails_before_any_work(
        self, mocker: MockerFixture, tmp_path: Path, override: dict[str, int]
    ) -> None:
        """超上限的窗口等于退回全历史、零预算等于什么都不做：开工前就拒，不发一个请求。"""
        from ditto_apps.jobs.flows import repair as repair_module

        source, _ = _nightly(mocker, tmp_path)

        with pytest.raises(ValueError):
            _prefect_runner(repair_module.daily_repair_flow)(enumeration=override)

        assert source.requests == []

    def test_repair_holes_flow_hands_its_limits_to_the_backfill_manager(
        self, mocker: MockerFixture
    ) -> None:
        """适配层只做透传：并行度、枚举窗口、排除集、预算，以及结果里的两个新计数。"""
        from ditto_apps.jobs.flows import repair as repair_module

        manager = mocker.Mock()
        manager.backfill_missing.return_value = BackfillResult(
            dataset="etf_daily",
            total_dates=2,
            success_count=1,
            skipped_count=0,
            failed_count=1,
            results=(),
            isolated_count=3,
            pending_beyond_budget=4,
        )
        bundle = SimpleNamespace(backfill_manager=manager, retry_manager=mocker.Mock())
        mocker.patch.object(
            repair_module,
            "create_ingestion_bundle",
            return_value=nullcontext(bundle),
        )

        result = _prefect_runner(repair_module.repair_holes_flow)(
            "etf_daily",
            required_start="2026-11-19",
            required_end="2026-11-25",
            limits=repair_module.HoleStepLimits(
                parallel=2,
                scan_window_days=5,
                excluded_dates=("2026-11-18",),
                budget_seconds=12.5,
            ),
        )

        manager.backfill_missing.assert_called_once_with(
            dataset="etf_daily",
            source="tushare",
            parallel=2,
            force_refresh_days=0,
            scan_window_days=5,
            excluded_dates=("2026-11-18",),
            budget_seconds=12.5,
        )
        assert (result["isolated_count"], result["pending_beyond_budget"]) == (3, 4)

    @pytest.mark.parametrize("probe_limit", [0, 1])
    def test_probe_detects_an_unobserved_day_and_exempts_quarterly_northbound(
        self, mocker: MockerFixture, tmp_path: Path, probe_limit: int
    ) -> None:
        from ditto_apps.jobs.flows import repair as repair_module

        source, _ = _nightly(mocker, tmp_path, probe_observations=True)
        mocker.patch.object(repair_module, "retry_failed_flow", return_value={})
        mocker.patch.object(repair_module, "repair_holes_flow", return_value={})
        run = _prefect_runner(repair_module.daily_repair_flow)
        options = {
            "datasets": ["namechange", "hk_hold"],
            "required_dates": ("2026-11-24", "2026-11-24"),
            "retry_limit": probe_limit,
        }
        if probe_limit:
            result = run(**options)
            assert source.requests == [("namechange", "2026-11-24")]
            assert result["summary"]["unobserved_required_keys"] == ()
        else:
            with pytest.raises(RepairIncomplete, match="namechange/tushare/2026-11-24"):
                run(**options)
            assert source.requests == []
