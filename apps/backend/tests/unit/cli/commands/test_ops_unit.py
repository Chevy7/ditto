"""Ops CLI 运维命令单元测试."""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import orjson
import pytest
from ditto_application.contracts import StrategySpecInfo
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
)
from ditto_application.processes.quality.types import L3CheckResult
from ditto_application.published_history import (
    BacktestPublicationCoverage,
    BacktestPublicationRequest,
)
from ditto_application.queries.backtest import BacktestHistoricalCoverageQuery
from ditto_application.queries.strategy import StrategyQueryFacade
from ditto_apps.cli.main import app
from ditto_features.derived_types import MaterializationProfile
from ditto_features.materialization.contracts import DerivedMaterializationResult
from ditto_features.materialization.models import DerivedRunStatus
from ditto_features.services import DerivedCatalogService
from pytest_mock import MockerFixture
from typer.testing import CliRunner

CONTAINER_PATH = "ditto_apps.cli.commands.ops.make_app_container"


@pytest.fixture
def runner() -> CliRunner:
    """创建 CLI 测试运行器。"""
    return CliRunner()


# ---------------------------------------------------------------------------
# 模拟数据工厂
# ---------------------------------------------------------------------------


def _make_dataset_status(
    dataset: str = "stock_daily",
    latest_date: str | None = "2026-04-14",
    latest_status: str | None = "success",
    record_count: int = 5000,
    dataset_maturity: str | None = None,
    dataset_maturity_warning: str | None = None,
    last_attempt: str | None = None,
    catalog_freshness_at: datetime | None = None,
    catalog_storage_uri: str | None = None,
    catalog_schema_hash: str | None = None,
    catalog_row_count: int | None = None,
    catalog_freshness_status: str | None = None,
    catalog_freshness_sla_hours: int | None = None,
) -> Any:
    """创建 DatasetStatus mock 对象。"""
    mock = MagicMock()
    mock.dataset = dataset
    mock.latest_date = latest_date
    mock.latest_status = latest_status
    mock.dataset_maturity = dataset_maturity
    mock.dataset_maturity_warning = dataset_maturity_warning
    mock.record_count = record_count
    mock.last_attempt = last_attempt
    mock.catalog_freshness_at = catalog_freshness_at
    mock.catalog_storage_uri = catalog_storage_uri
    mock.catalog_schema_hash = catalog_schema_hash
    mock.catalog_row_count = catalog_row_count
    mock.catalog_freshness_status = catalog_freshness_status
    mock.catalog_freshness_sla_hours = catalog_freshness_sla_hours
    return mock


def _make_history_item(
    dataset: str = "stock_daily",
    trade_date: str = "2026-04-14",
    status: str = "success",
    rows: int | None = 100,
    error_message: str | None = None,
    attempts: int = 1,
    last_attempt_at: str | None = None,
) -> Any:
    """创建 HistoryItem mock 对象。"""
    mock = MagicMock()
    mock.dataset = dataset
    mock.trade_date = trade_date
    mock.status = status
    mock.rows = rows
    mock.error_message = error_message
    mock.attempts = attempts
    mock.last_attempt_at = last_attempt_at
    return mock


def _make_l3_check_result(
    dataset: str = "stock_daily",
    trade_date: str = "2026-04-14",
    passed: bool = True,
    issue_count: int = 0,
    alert_count: int = 0,
    error: str | None = None,
) -> Any:
    """创建 L3CheckResult mock 对象。"""
    mock = MagicMock()
    mock.dataset = dataset
    mock.trade_date = trade_date
    mock.passed = passed
    mock.issue_count = issue_count
    mock.alert_count = alert_count
    mock.issues = ()
    mock.error = error
    mock.has_error = error is not None
    return mock


def _mock_container_for_status(facade: Any) -> Any:
    """创建返回 IngestionStatusQueryFacade 的 mock 容器。"""
    mock_container = MagicMock()
    mock_container.get.return_value = facade
    return mock_container


def _mock_container_for_patrol(patrol: Any) -> Any:
    """创建返回 QualityPatrolService 的 mock 容器。"""
    mock_container = MagicMock()
    mock_container.get.return_value = patrol
    return mock_container


def _mock_container_for_promotion_review(handler: Any) -> Any:
    """创建返回 promotion review handler 的 mock 容器。"""
    mock_container = MagicMock()
    mock_container.get.return_value = handler
    return mock_container


def _mock_container_for_ops_object(obj: Any) -> Any:
    """创建返回任意 ops dependency 的 mock 容器。"""
    mock_container = MagicMock()
    mock_container.get.return_value = obj
    return mock_container


# ---------------------------------------------------------------------------
# 帮助命令测试
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestOpsCommandHelp:
    """Ops 命令帮助测试。"""

    def test_ops_group_help_exists(self, runner: CliRunner) -> None:
        """测试 ops 命令组存在。"""
        result = runner.invoke(app, ["ops", "--help"])
        assert result.exit_code == 0
        assert "运维" in result.output

    def test_ops_status_help_exists(self, runner: CliRunner) -> None:
        """测试 ops status 命令帮助存在。"""
        result = runner.invoke(app, ["ops", "status", "--help"])
        assert result.exit_code == 0
        assert "摄取状态" in result.output

    def test_ops_dq_help_exists(self, runner: CliRunner) -> None:
        """测试 ops dq 命令帮助存在。"""
        result = runner.invoke(app, ["ops", "dq", "--help"])
        assert result.exit_code == 0
        assert "质量检查" in result.output

    def test_dq_displays_unconfigured_without_a_pass(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        day = "2026-11-27"
        patrol = MagicMock()
        patrol.check_dataset.return_value = L3CheckResult(
            "stock_basic", day, passed=None, issue_count=0, applicable=False
        )
        mocker.patch(
            "ditto_apps.cli.commands.ops._fetch_patrol_service",
            return_value=(MagicMock(), patrol),
        )
        args = ["ops", "dq", day, "--dataset", "stock_basic"]
        result = runner.invoke(app, [*args, "--json"])
        assert result.exit_code == 0
        (row,) = orjson.loads(result.output)
        assert row["passed"] is None
        assert row["status"] == "not_configured"
        result = runner.invoke(app, args)
        assert result.exit_code == 0
        assert "未配置" in result.output
        assert "通过" not in result.output


# ---------------------------------------------------------------------------
# status 命令测试
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestStatusCommand:
    """Ops status 命令测试。"""

    def test_status_shows_all_datasets(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        """测试默认显示所有数据集的摄取状态。"""
        mock_facade = MagicMock()
        mock_facade.get_status.return_value = [
            _make_dataset_status("stock_daily", "2026-04-14", "success", 5000),
            _make_dataset_status("etf_daily", "2026-04-14", "success", 800),
        ]
        container = _mock_container_for_status(mock_facade)
        mocker.patch(CONTAINER_PATH, return_value=container)

        result = runner.invoke(app, ["ops", "status"])

        assert result.exit_code == 0
        assert "stock_daily" in result.output
        assert "etf_daily" in result.output
        mock_facade.get_status.assert_called_once()

    def test_status_with_json_flag(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        """测试 --json 格式输出。"""
        mock_facade = MagicMock()
        mock_facade.get_status.return_value = [
            _make_dataset_status(
                "stock_daily",
                "2026-04-14",
                "success",
                5000,
                dataset_maturity="experimental",
                dataset_maturity_warning="experimental data requires research opt-in",
                catalog_freshness_status="fresh",
                catalog_freshness_sla_hours=36,
            ),
        ]
        container = _mock_container_for_status(mock_facade)
        mocker.patch(CONTAINER_PATH, return_value=container)

        result = runner.invoke(app, ["ops", "status", "--json"])

        assert result.exit_code == 0
        payload = orjson.loads(result.output)
        assert payload["datasets"][0]["dataset"] == "stock_daily"
        assert payload["datasets"][0]["dataset_maturity"] == "experimental"
        assert payload["datasets"][0]["dataset_maturity_warning"] == (
            "experimental data requires research opt-in"
        )
        assert payload["datasets"][0]["catalog_freshness_status"] == "fresh"
        assert payload["maturity_summary"] == [
            {
                "maturity": "experimental",
                "dataset_count": 1,
                "fresh_count": 1,
                "stale_count": 0,
                "missing_count": 0,
                "not_applicable_count": 0,
                "failed_count": 0,
                "warning_count": 1,
            }
        ]

    def test_status_with_date_filter(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        """测试指定日期过滤摄取历史。"""
        mock_facade = MagicMock()
        mock_facade.get_history.return_value = [
            _make_history_item("stock_daily", "2026-04-14", "success", 100),
        ]
        container = _mock_container_for_status(mock_facade)
        mocker.patch(CONTAINER_PATH, return_value=container)

        result = runner.invoke(app, ["ops", "status", "--date", "2026-04-14"])

        assert result.exit_code == 0
        assert "stock_daily" in result.output
        assert "2026-04-14" in result.output

    def test_status_container_error(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        """测试容器获取服务失败时输出错误信息。"""
        mock_container = MagicMock()
        mock_container.get.side_effect = RuntimeError("DI 初始化失败")

        mocker.patch(CONTAINER_PATH, return_value=mock_container)

        result = runner.invoke(app, ["ops", "status"])

        assert result.exit_code == 1
        assert "获取服务失败" in result.output


# ---------------------------------------------------------------------------
# dq 命令测试
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestDQCommand:
    """Ops dq 命令测试。"""

    def test_dq_single_dataset(self, runner: CliRunner, mocker: MockerFixture) -> None:
        """测试检查单个数据集。"""
        mock_patrol = MagicMock()
        mock_patrol.check_dataset.return_value = _make_l3_check_result(
            "stock_daily", "2026-04-14", passed=True
        )
        container = _mock_container_for_patrol(mock_patrol)
        mocker.patch(CONTAINER_PATH, return_value=container)

        result = runner.invoke(
            app, ["ops", "dq", "2026-04-14", "--dataset", "stock_daily"]
        )

        assert result.exit_code == 0
        assert "stock_daily" in result.output
        mock_patrol.check_dataset.assert_called_once_with("stock_daily", "2026-04-14")

    def test_dq_multiple_datasets(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        """测试检查多个核心数据集 (默认行为)。"""
        mock_patrol = MagicMock()
        mock_patrol.check_dataset.side_effect = [
            _make_l3_check_result("etf_daily", "2026-04-14", passed=True),
            _make_l3_check_result(
                "stock_daily", "2026-04-14", passed=False, issue_count=2
            ),
            _make_l3_check_result("index_daily", "2026-04-14", passed=True),
            _make_l3_check_result("adj_factor", "2026-04-14", passed=True),
        ]
        container = _mock_container_for_patrol(mock_patrol)
        mocker.patch(CONTAINER_PATH, return_value=container)

        result = runner.invoke(app, ["ops", "dq", "2026-04-14"])

        assert result.exit_code == 0
        assert "etf_daily" in result.output
        assert "stock_daily" in result.output
        assert "index_daily" in result.output
        assert "adj_factor" in result.output
        assert "3/4" in result.output  # 3 passed out of 4
        assert mock_patrol.check_dataset.call_count == 4

    def test_dq_with_json_flag(self, runner: CliRunner, mocker: MockerFixture) -> None:
        """测试 DQ --json 格式输出。"""
        mock_patrol = MagicMock()
        mock_patrol.check_dataset.return_value = _make_l3_check_result(
            "stock_daily", "2026-04-14", passed=True
        )
        container = _mock_container_for_patrol(mock_patrol)
        mocker.patch(CONTAINER_PATH, return_value=container)

        result = runner.invoke(
            app,
            ["ops", "dq", "2026-04-14", "--dataset", "stock_daily", "--json"],
        )

        assert result.exit_code == 0
        assert '"dataset"' in result.output
        assert '"stock_daily"' in result.output
        assert '"passed"' in result.output

    def test_dq_no_issues(self, runner: CliRunner, mocker: MockerFixture) -> None:
        """测试 DQ 检查无问题通过。"""
        mock_patrol = MagicMock()
        mock_patrol.check_dataset.return_value = _make_l3_check_result(
            "stock_daily", "2026-04-14", passed=True
        )
        container = _mock_container_for_patrol(mock_patrol)
        mocker.patch(CONTAINER_PATH, return_value=container)

        result = runner.invoke(
            app, ["ops", "dq", "2026-04-14", "--dataset", "stock_daily"]
        )

        assert result.exit_code == 0
        assert "stock_daily" in result.output
        assert "1/1" in result.output

    def test_dq_container_error(self, runner: CliRunner, mocker: MockerFixture) -> None:
        """测试 DQ 容器获取服务失败时输出错误信息。"""
        mock_container = MagicMock()
        mock_container.get.side_effect = RuntimeError("DI 初始化失败")

        mocker.patch(CONTAINER_PATH, return_value=mock_container)

        result = runner.invoke(app, ["ops", "dq", "2026-04-14"])

        assert result.exit_code == 1
        assert "获取服务失败" in result.output


@pytest.mark.unit
class TestFactorMaterializeCommand:
    """Ops factor-materialize 命令测试。"""

    def _container(self, catalog: Any, orchestrator: Any) -> Any:
        orchestrator._catalog_service = catalog
        orchestrator.materialize_governed_factor.side_effect = lambda **kwargs: (
            DerivedMaterializationOrchestrator.materialize_governed_factor(
                orchestrator, **kwargs
            )
        )
        container = MagicMock()
        container.get.side_effect = lambda token: (
            catalog if token is DerivedCatalogService else orchestrator
        )
        return container

    def test_factor_materialize_registers_and_runs(
        self,
        runner: CliRunner,
        mocker: MockerFixture,
    ) -> None:
        """#418: 注册→物化→JSON 回执；请求窗口绑定 CLI 参数."""
        catalog = MagicMock()
        catalog.get_spec.return_value = None
        orchestrator = MagicMock()
        orchestrator.materialize.return_value = DerivedMaterializationResult(
            run_id="drv-test",
            derived_id="momentum_1m",
            version=1,
            profile=MaterializationProfile.SERIES,
            status=DerivedRunStatus.SUCCESS,
            rows_written=42,
            partitions_written=("2026",),
            coverage_start="2026-06-01",
            coverage_end="2026-09-30",
        )
        mocker.patch(
            CONTAINER_PATH,
            return_value=self._container(catalog, orchestrator),
        )

        result = runner.invoke(
            app,
            [
                "ops",
                "factor-materialize",
                "--data-version-id",
                "1" * 64,
                "momentum_1m",
                "--start",
                "2026-06-01",
                "--end",
                "2026-09-30",
            ],
        )

        assert result.exit_code == 0
        payload = orjson.loads(result.output)
        registration = payload["registration"]
        assert registration["derived_id"] == "momentum_1m"
        assert registration["version"] == 1
        assert registration["action"] == "registered"
        assert re.fullmatch(r"[0-9a-f]{64}", registration["spec_hash"])
        assert payload["run"]["rows_written"] == 42
        request = orchestrator.materialize.call_args.args[0]
        assert request.source_snapshot_id == "canonical:" + "1" * 64
        assert request.derived_id == "momentum_1m"
        assert request.request_start == "2026-06-01"
        assert request.request_end == "2026-09-30"

    def test_factor_materialize_domain_error_exits_nonzero(
        self,
        runner: CliRunner,
        mocker: MockerFixture,
    ) -> None:
        """注册拒绝（非治理因子）退出码 1 且错误可见."""
        catalog = MagicMock()
        catalog.get_spec.return_value = None
        orchestrator = MagicMock()
        mocker.patch(
            CONTAINER_PATH,
            return_value=self._container(catalog, orchestrator),
        )

        result = runner.invoke(
            app,
            [
                "ops",
                "factor-materialize",
                "--data-version-id",
                "1" * 64,
                "momentum_3m",
                "--start",
                "2026-06-01",
                "--end",
                "2026-09-30",
            ],
        )

        assert result.exit_code == 1
        assert "物化失败" in (result.output + str(result.stderr or ""))
        orchestrator.materialize.assert_not_called()


@pytest.mark.unit
class TestFactorIcCommand:
    """The legacy command reports unavailable through its existing flags."""

    def test_legacy_factor_ic_refuses_unverified_report_without_writing_file(
        self, runner: CliRunner, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        container = mocker.patch(CONTAINER_PATH)
        output = tmp_path / "factor.md"
        result = runner.invoke(
            app,
            [
                "ops",
                "factor-ic",
                "momentum_1m",
                "--start",
                "2026-11-02",
                "--end",
                "2026-11-27",
                "--output",
                str(output),
            ],
        )
        assert result.exit_code == 1
        assert "不可评估" in result.output
        container.assert_not_called()
        assert not output.exists()


@pytest.mark.unit
class TestReconcileCommand:
    """#438：reconcile 数据集门禁（adj_factor 放开, 其它拒绝）."""

    def test_unsupported_dataset_rejected_before_container(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        container_factory = mocker.patch(CONTAINER_PATH)

        result = runner.invoke(
            app, ["ops", "reconcile", "2025-06-25", "--dataset", "etf_daily"]
        )

        assert result.exit_code == 1
        assert "暂不支持 etf_daily" in result.output
        container_factory.assert_not_called()

    def test_adj_factor_and_stock_daily_pass_gate(
        self, runner: CliRunner, mocker: MockerFixture
    ) -> None:
        """门禁仅放行注册数据集; adj_factor 不再被硬拒(#438 解除)."""
        container_factory = mocker.patch(CONTAINER_PATH)

        runner.invoke(app, ["ops", "reconcile", "2025-06-25", "--dataset", "foo"])

        assert container_factory.assert_not_called() is None
        datasets = (
            "stock_daily",
            "adj_factor",
            "index_daily",
            "etf_nav",
            "income_statement",
            "balance_sheet",
            "cash_flow",
        )
        for dataset in datasets:
            result = runner.invoke(
                app, ["ops", "reconcile", "2025-06-25", "--dataset", dataset]
            )
            # 门禁通过(进入容器装配阶段, 组装失败即说明未被门禁拒绝)
            assert "暂不支持" not in result.output


def test_verify_publications_checks_active_consumers_and_exits_on_gaps(
    runner: CliRunner, mocker: MockerFixture
) -> None:
    day = date(2026, 11, 20)
    active = [
        StrategySpecInfo("finance", "Finance", {}, version=2),
        StrategySpecInfo("etf", "ETF", {}, version=1),
    ]
    catalog = mocker.Mock(spec=StrategyQueryFacade)
    catalog.list_specs.return_value = [*active, StrategySpecInfo("draft", "Draft", {})]
    catalog.get_active_published.side_effect = {s.strategy_id: s for s in active}.get
    coverage = mocker.Mock(spec=BacktestHistoricalCoverageQuery)
    coverage.read.side_effect = [
        BacktestPublicationCoverage(
            "a" * 64,
            "csi_a_share",
            day,
            day,
            reason="required inputs are missing",
            missing_datasets=("balance_sheet",),
        ),
        AppBuilderError("no ETF publication"),
    ]
    container = mocker.Mock()
    container.get.side_effect = {
        StrategyQueryFacade: catalog,
        BacktestHistoricalCoverageQuery: coverage,
    }.get
    mocker.patch(
        "ditto_apps.cli.commands.ops.make_app_container", return_value=container
    )
    result = runner.invoke(
        app, ["ops", "verify-publications", "--date", day.isoformat()]
    )
    assert result.exit_code == 1
    payload = orjson.loads(result.stdout)
    assert payload["status"] == "blocked"
    assert [item["strategy_id"] for item in payload["strategies"]] == ["finance", "etf"]
    assert payload["strategies"][0]["missing_datasets"] == ["balance_sheet"]
    assert payload["strategies"][1]["reason"] == "no ETF publication"
    assert [call.args[0] for call in coverage.read.call_args_list] == [
        BacktestPublicationRequest(
            s.strategy_id, s.version, start_date=day, end_date=day
        )
        for s in active
    ]
    container.close.assert_called_once()
