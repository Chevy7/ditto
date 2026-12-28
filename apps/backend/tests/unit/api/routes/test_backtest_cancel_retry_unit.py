"""Unit tests for cancel / retry route endpoints.

Tests call Dishka-wrapped route handlers directly so blocking route bridges can
be kept inline and deterministic under Python 3.13.

Coverage:
  - Cancel: status guards (pending/running allowed, completed/failed/cancelled rejected)
  - Cancel: not found → 404
  - Retry: status guards (failed/cancelled allowed, running/completed/pending rejected)
  - Retry: not found → 404
  - Response field validation
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import cast
from unittest.mock import MagicMock

import pytest
from ditto_application.commands.backtest import (
    CancelRunCommand,
    CancelRunHandler,
    RetryRunCommand,
    RetryRunHandler,
)
from ditto_application.exceptions import (
    AppConflictError,
    AppErrorCategory,
    AppNotFoundError,
)
from ditto_application.queries.backtest import (
    BacktestQueryFacade,
    RunSummary,
)
from ditto_apps.api.routes.backtest_query_routes import get_report
from ditto_apps.api.routes.backtest_run_routes import cancel_run, retry_run
from ditto_apps.errors import APIError
from ditto_apps.models.backtest import (
    BacktestReportResponse,
    CancelRunResponse,
    RetryRunResponse,
)
from ditto_apps.models.envelope import APIResponse

pytestmark = pytest.mark.asyncio

_CancelRoute = Callable[..., Awaitable[APIResponse[CancelRunResponse]]]
_RetryRoute = Callable[..., Awaitable[APIResponse[RetryRunResponse]]]
_ReportRoute = Callable[..., Awaitable[APIResponse[BacktestReportResponse]]]

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_cancel_handler() -> MagicMock:
    return MagicMock(spec=CancelRunHandler)


@pytest.fixture
def mock_retry_handler() -> MagicMock:
    return MagicMock(spec=RetryRunHandler)


@pytest.fixture
def mock_query_facade() -> MagicMock:
    return MagicMock(spec=BacktestQueryFacade)


@pytest.fixture(autouse=True)
def _inline_backtest_route_thread_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DITTO_GIT_SHA", "test-sha")

    async def run_inline(
        func: Callable[..., object], /, *args: object, **kwargs: object
    ) -> object:
        return func(*args, **kwargs)

    monkeypatch.setattr(
        "ditto_apps.api.routes.backtest_run_routes.run_blocking", run_inline
    )
    monkeypatch.setattr(
        "ditto_apps.api.routes.backtest_query_routes.run_blocking",
        run_inline,
    )
    monkeypatch.setattr(
        "ditto_apps.api.routes.backtest_run_routes.submit_backtest_flow",
        lambda run_id: None,
    )


async def _call_cancel(
    run_id: str,
    handler: CancelRunHandler,
) -> APIResponse[CancelRunResponse]:
    route = cast(_CancelRoute, getattr(cancel_run, "__dishka_orig_func__", cancel_run))
    return await route(run_id=run_id, handler=handler)


async def _call_retry(
    run_id: str,
    facade: BacktestQueryFacade,
    handler: RetryRunHandler,
) -> APIResponse[RetryRunResponse]:
    route = cast(_RetryRoute, getattr(retry_run, "__dishka_orig_func__", retry_run))
    return await route(
        run_id=run_id,
        facade=facade,
        handler=handler,
    )


async def _call_report(
    run_id: str,
    facade: BacktestQueryFacade,
) -> APIResponse[BacktestReportResponse]:
    route = cast(_ReportRoute, getattr(get_report, "__dishka_orig_func__", get_report))
    return await route(run_id=run_id, facade=facade)


# ---------------------------------------------------------------------------
# Cancel: status guards
# ---------------------------------------------------------------------------


class TestCancelStatusGuard:
    """Cancel 端点 — 状态前置校验."""

    async def test_cancel_running_succeeds(
        self,
        mock_cancel_handler: MagicMock,
    ) -> None:
        """status=running → 200, handler.handle 被调用."""
        mock_cancel_handler.handle.return_value = None
        response = await _call_cancel("run001", mock_cancel_handler)
        mock_cancel_handler.handle.assert_called_once_with(
            CancelRunCommand(run_id="run001"),
        )
        assert response.data.run_id == "run001"
        assert response.data.status == "cancelled"

    async def test_cancel_pending_succeeds(
        self,
        mock_cancel_handler: MagicMock,
    ) -> None:
        """status=pending → 200."""
        mock_cancel_handler.handle.return_value = None
        response = await _call_cancel("run002", mock_cancel_handler)
        assert response.data.run_id == "run002"

    async def test_cancel_completed_rejected(
        self,
        mock_cancel_handler: MagicMock,
    ) -> None:
        """status=completed → 409 AppConflictError."""
        mock_cancel_handler.handle.side_effect = AppConflictError(
            "Cannot cancel run in 'completed' status"
        )
        with pytest.raises(AppConflictError) as exc_info:
            await _call_cancel("run003", mock_cancel_handler)
        assert exc_info.value.category == AppErrorCategory.CONFLICT
        assert "completed" in str(exc_info.value)

    async def test_cancel_failed_rejected(
        self,
        mock_cancel_handler: MagicMock,
    ) -> None:
        """status=failed → 409 AppConflictError."""
        mock_cancel_handler.handle.side_effect = AppConflictError(
            "Cannot cancel run in 'failed' status"
        )
        with pytest.raises(AppConflictError) as exc_info:
            await _call_cancel("run004", mock_cancel_handler)
        assert exc_info.value.category == AppErrorCategory.CONFLICT
        assert "failed" in str(exc_info.value)

    async def test_cancel_already_cancelled_rejected(
        self,
        mock_cancel_handler: MagicMock,
    ) -> None:
        """status=cancelled → 409 AppConflictError."""
        mock_cancel_handler.handle.side_effect = AppConflictError(
            "Cannot cancel run in 'cancelled' status"
        )
        with pytest.raises(AppConflictError) as exc_info:
            await _call_cancel("run005", mock_cancel_handler)
        assert exc_info.value.category == AppErrorCategory.CONFLICT


# ---------------------------------------------------------------------------
# Cancel: not found
# ---------------------------------------------------------------------------


class TestCancelNotFound:
    """Cancel 端点 — run_id 不存在 → 404."""

    async def test_cancel_not_found(
        self,
        mock_cancel_handler: MagicMock,
    ) -> None:
        """取消不存在的 run → 404 AppNotFoundError."""
        mock_cancel_handler.handle.side_effect = AppNotFoundError(
            "Run not found: missing"
        )
        with pytest.raises(AppNotFoundError) as exc_info:
            await _call_cancel("missing", mock_cancel_handler)
        assert exc_info.value.category == AppErrorCategory.NOT_FOUND
        assert "not found" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Retry: status guards
# ---------------------------------------------------------------------------


class TestRetryStatusGuard:
    """Retry 端点 — 状态前置校验."""

    async def test_retry_failed_succeeds(
        self,
        mock_retry_handler: MagicMock,
        mock_query_facade: MagicMock,
    ) -> None:
        """status=failed → 202, handler 返回新 run_id."""
        mock_retry_handler.handle.return_value = "run002"
        mock_query_facade.get_run.return_value = RunSummary(
            run_id="run002",
            strategy_id="momentum-etf",
        )
        response = await _call_retry(
            "run001",
            mock_query_facade,
            mock_retry_handler,
        )
        mock_retry_handler.handle.assert_called_once_with(
            RetryRunCommand(run_id="run001", workbench_code_version="test-sha"),
        )
        assert response.data.run_id == "run002"
        assert response.data.parent_run_id == "run001"
        assert response.data.status == "pending"

    async def test_retry_cancelled_succeeds(
        self,
        mock_retry_handler: MagicMock,
        mock_query_facade: MagicMock,
    ) -> None:
        """status=cancelled → 202."""
        mock_retry_handler.handle.return_value = "run003"
        mock_query_facade.get_run.return_value = RunSummary(
            run_id="run003",
            strategy_id="momentum-etf",
        )
        response = await _call_retry(
            "run002",
            mock_query_facade,
            mock_retry_handler,
        )
        assert response.data.run_id == "run003"

    async def test_retry_dispatches_the_saved_child(
        self,
        mock_retry_handler: MagicMock,
        mock_query_facade: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Dispatch the retry record returned by the command handler."""
        submitted: list[str] = []

        monkeypatch.setattr(
            "ditto_apps.api.routes.backtest_run_routes.submit_backtest_flow",
            submitted.append,
        )
        mock_retry_handler.handle.return_value = "run002"
        mock_query_facade.get_run.return_value = RunSummary(
            run_id="run002",
            strategy_id="momentum-etf",
            status="pending",
        )

        await _call_retry(
            "run001",
            mock_query_facade,
            mock_retry_handler,
        )

        assert submitted == ["run002"]

    async def test_retry_running_rejected(
        self,
        mock_retry_handler: MagicMock,
        mock_query_facade: MagicMock,
    ) -> None:
        """status=running → 409 AppConflictError."""
        mock_retry_handler.handle.side_effect = AppConflictError(
            "Cannot retry run in 'running' status"
        )
        with pytest.raises(AppConflictError) as exc_info:
            await _call_retry(
                "run003",
                mock_query_facade,
                mock_retry_handler,
            )
        assert exc_info.value.category == AppErrorCategory.CONFLICT
        assert "running" in str(exc_info.value)

    async def test_retry_completed_rejected(
        self,
        mock_retry_handler: MagicMock,
        mock_query_facade: MagicMock,
    ) -> None:
        """status=completed (unpinned) → 409 AppConflictError."""
        mock_retry_handler.handle.side_effect = AppConflictError(
            "Cannot retry run in 'completed' status"
        )
        with pytest.raises(AppConflictError) as exc_info:
            await _call_retry(
                "run004",
                mock_query_facade,
                mock_retry_handler,
            )
        assert exc_info.value.category == AppErrorCategory.CONFLICT

    async def test_retry_pending_rejected(
        self,
        mock_retry_handler: MagicMock,
        mock_query_facade: MagicMock,
    ) -> None:
        """status=pending → 409 AppConflictError."""
        mock_retry_handler.handle.side_effect = AppConflictError(
            "Cannot retry run in 'pending' status"
        )
        with pytest.raises(AppConflictError) as exc_info:
            await _call_retry(
                "run005",
                mock_query_facade,
                mock_retry_handler,
            )
        assert exc_info.value.category == AppErrorCategory.CONFLICT


# ---------------------------------------------------------------------------
# Retry: not found
# ---------------------------------------------------------------------------


class TestRetryNotFound:
    """Retry 端点 — run_id 不存在 → 404."""

    async def test_retry_not_found(
        self,
        mock_retry_handler: MagicMock,
        mock_query_facade: MagicMock,
    ) -> None:
        """重试不存在的 run → 404 AppNotFoundError."""
        mock_retry_handler.handle.side_effect = AppNotFoundError(
            "Run not found: missing"
        )
        with pytest.raises(AppNotFoundError) as exc_info:
            await _call_retry(
                "missing",
                mock_query_facade,
                mock_retry_handler,
            )
        assert exc_info.value.category == AppErrorCategory.NOT_FOUND
        assert "not found" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# Report endpoint
# ---------------------------------------------------------------------------


class TestGetReport:
    """GET /runs/{run_id}/report 端点测试 (F12)."""

    async def test_report_found(
        self,
        mock_query_facade: MagicMock,
    ) -> None:
        """报告存在时返回 200 + JSON data."""
        mock_query_facade.get_report.return_value = {
            "run_id": "run-001",
            "alpha_stats": {"annualized_return": 12.5},
        }
        response = await _call_report("run-001", mock_query_facade)
        assert response.data.run_id == "run-001"
        alpha_stats = response.data.alpha_stats
        assert alpha_stats is not None
        assert alpha_stats.annualized_return == 12.5
        assert response.data.usage_context is None

    async def test_report_preserves_scope_and_source_identity(
        self,
        mock_query_facade: MagicMock,
    ) -> None:
        """HTTP projection preserves the report evidence without certifying it."""
        report = {
            "run_id": "run-001",
            "usage_context": {
                "intended_use": "limited_historical_research",
                "historical_availability": "not_certified",
                "sample_pool": "recorded_input_union",
                "input_instrument_ids": [510300],
                "limitations": ["固定样本池不代表历史全市场"],
            },
            "strategy_promotion": {
                "strategy_version": "7",
                "data_catalog_identities": ["snapshot:retained"],
            },
            "pit_policy": {"policy": "knowledge_date_fail_closed"},
        }
        mock_query_facade.get_report.return_value = report
        response = await _call_report("run-001", mock_query_facade)
        payload = response.data.model_dump()
        for field in ("usage_context", "strategy_promotion", "pit_policy"):
            assert payload[field] == report[field]

    @pytest.mark.parametrize("ratio", [None, 0.0, 1.25])
    async def test_report_omits_only_undefined_optional_ratios(
        self, mock_query_facade: MagicMock, ratio: float | None
    ) -> None:
        """Preserve real zero values and all other report evidence on the wire."""
        bill = {
            "currency": "CNY",
            "policy": "saved",
            "rules_observed_at": "2026-11-09",
            "source_ref": "fees",
            "final_cash": 1000.0,
            "fills": [],
        }
        mock_query_facade.get_report.return_value = {
            "run_id": "run-001",
            "aggregated_trade_stats": {
                "total_trades": 3,
                "profit_factor": ratio,
                "avg_win_loss_ratio": ratio,
            },
            "fee_statement": bill,
        }
        response = await _call_report("run-001", mock_query_facade)
        payload = response.model_dump(mode="json")["data"]
        assert payload["fee_statement"] == bill
        assert payload["aggregated_trade_stats"]["total_trades"] == 3
        for name in ("profit_factor", "avg_win_loss_ratio"):
            if ratio is None:
                assert name not in payload["aggregated_trade_stats"]
            else:
                assert payload["aggregated_trade_stats"][name] == ratio

    async def test_report_carries_derived_yearly_performance(
        self,
        mock_query_facade: MagicMock,
    ) -> None:
        """读取时派生的年度行随报告响应同值透出，不再由客户端计算."""
        mock_query_facade.get_report.return_value = {
            "run_id": "run-001",
            "yearly_performance": [
                {
                    "year": 2014,
                    "start_nav": 1.0,
                    "end_nav": 1.1,
                    "period_return_rate": 0.1,
                    "max_drawdown_rate": 0.0,
                    "trade_count": 2,
                    "total_fees": 12.5,
                }
            ],
        }
        response = await _call_report("run-001", mock_query_facade)
        rows = response.data.yearly_performance
        assert rows is not None
        assert rows[0].year == 2014
        assert rows[0].period_return_rate == pytest.approx(0.1)
        assert rows[0].total_fees == 12.5
        mock_query_facade.get_report.assert_called_once_with(
            "run-001", include_yearly=True
        )

    async def test_report_not_found(
        self,
        mock_query_facade: MagicMock,
    ) -> None:
        """报告不存在时返回 404."""
        mock_query_facade.get_report.return_value = None
        with pytest.raises(APIError) as exc_info:
            await _call_report("nonexistent", mock_query_facade)
        assert exc_info.value.status_code == 404
        assert "not found" in exc_info.value.message.lower()

    async def test_report_delegates_to_facade(
        self,
        mock_query_facade: MagicMock,
    ) -> None:
        """验证正确委托给 facade.get_report."""
        mock_query_facade.get_report.return_value = {"run_id": "run-001"}
        await _call_report("run-001", mock_query_facade)
        mock_query_facade.get_report.assert_called_once_with(
            "run-001", include_yearly=True
        )


class TestRetrySubmissionRollback:
    """retry_run 提交子进程失败时必须回写 failed 防止滞留 pending."""

    async def test_retry_run_marks_submission_failed_when_submit_raises(
        self,
        mock_query_facade: MagicMock,
        mock_retry_handler: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mock_retry_handler.handle.return_value = "child-retry-1"
        mock_query_facade.get_run.return_value = RunSummary(
            run_id="child-retry-1",
            strategy_id="strat-1",
            strategy_version="1",
            mode="backtest",
            status="pending",
            started_at="",
            completed_at="",
            error_message="",
            parent_run_id="parent-1",
        )
        monkeypatch.setattr(
            "ditto_apps.api.routes.backtest_run_routes.submit_backtest_flow",
            lambda _run_id: (_ for _ in ()).throw(RuntimeError("pool broken")),
        )

        with pytest.raises(RuntimeError, match="pool broken"):
            await _call_retry("parent-1", mock_query_facade, mock_retry_handler)

        mock_retry_handler.mark_submission_failed.assert_called_once()
        call_args = mock_retry_handler.mark_submission_failed.call_args.args
        assert call_args[0] == "child-retry-1"
        assert call_args[1] == "Failed to submit backtest worker: RuntimeError"
        assert "pool broken" not in call_args[1]
