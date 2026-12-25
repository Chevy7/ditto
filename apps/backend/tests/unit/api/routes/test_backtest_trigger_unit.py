"""
Unit tests for backtest trigger endpoint logic.

Tests request → command → response mapping and error handling.
Route handler is wrapped by Dishka @inject, so we test mapping
logic directly without the DI container.
"""

from __future__ import annotations

import pytest
from ditto_application.commands.backtest import BacktestRunCommand, BacktestRunResult
from ditto_application.exceptions import AppCommandError, AppProcessError
from ditto_apps.api.errors import BadRequestError
from ditto_apps.models.backtest import (
    BacktestRunTriggerResponse,
    CreateBacktestRunRequest,
)
from pydantic import ValidationError


class TestCreateBacktestRunRequest:
    """Tests for request model validation."""

    def test_explicit_version_is_preserved_and_validated(self) -> None:
        body = CreateBacktestRunRequest.model_validate(
            {
                "strategy_id": "test",
                "strategy_version": 3,
                "start_date": "2025-01-01",
                "end_date": "2025-01-31",
            }
        )
        assert body.strategy_version == 3
        for invalid in (0, -1, True, "3"):
            with pytest.raises(ValidationError):
                CreateBacktestRunRequest.model_validate(
                    {**body.model_dump(), "strategy_version": invalid}
                )

    def test_default_values(self) -> None:
        """默认 initial_cash=1M, phase=POST_CLOSE, as_of_date=None."""
        body = CreateBacktestRunRequest(
            strategy_id="test",
            start_date="2025-01-01",
            end_date="2025-01-31",
        )
        assert body.initial_cash == 1_000_000.0
        assert body.phase == "POST_CLOSE"
        assert body.as_of_date is None

    def test_custom_values(self) -> None:
        """自定义 initial_cash, as_of_date 与 phase."""
        body = CreateBacktestRunRequest(
            strategy_id="my-strategy",
            start_date="2025-01-01",
            end_date="2025-06-30",
            as_of_date="2025-06-29",
            phase="PRE_OPEN",
            initial_cash=500_000.0,
        )
        assert body.initial_cash == 500_000.0
        assert body.as_of_date is not None
        assert body.as_of_date.isoformat() == "2025-06-29"
        assert body.phase == "PRE_OPEN"

    def test_empty_strategy_id_rejected(self) -> None:
        """空 strategy_id 被拒绝."""
        with pytest.raises(ValidationError):
            CreateBacktestRunRequest(
                strategy_id="",
                start_date="2025-01-01",
                end_date="2025-01-31",
            )

    def test_zero_initial_cash_rejected(self) -> None:
        """initial_cash=0 被拒绝."""
        with pytest.raises(ValidationError):
            CreateBacktestRunRequest(
                strategy_id="test",
                start_date="2025-01-01",
                end_date="2025-01-31",
                initial_cash=0.0,
            )


class TestBodyToCommandMapping:
    """Tests for request body → BacktestRunCommand mapping."""

    def test_basic_mapping(self) -> None:
        """基本字段映射."""
        body = CreateBacktestRunRequest(
            strategy_id="momentum-etf",
            start_date="2025-01-01",
            end_date="2025-03-31",
        )
        command = BacktestRunCommand(
            strategy_id=body.strategy_id,
            start_date=body.start_date,
            end_date=body.end_date,
            initial_cash=body.initial_cash,
            phase=body.phase,
        )
        assert command.strategy_id == "momentum-etf"
        assert command.start_date == "2025-01-01"
        assert command.end_date == "2025-03-31"
        assert command.initial_cash == 1_000_000.0
        assert command.phase == "POST_CLOSE"

    def test_strict_date_format_rejects_compact_and_numeric_dates(self) -> None:
        """非 YYYY-MM-DD 格式（如 20250101 或整数 0）在边界拒绝."""
        with pytest.raises(ValidationError):
            CreateBacktestRunRequest.model_validate(
                {
                    "strategy_id": "test",
                    "start_date": "20250101",
                    "end_date": "2025-01-31",
                }
            )
        with pytest.raises(ValidationError):
            CreateBacktestRunRequest.model_validate(
                {
                    "strategy_id": "test",
                    "start_date": "2025-01-01",
                    "end_date": "2025-01-31",
                    "as_of_date": 0,
                }
            )


class TestResultToResponseMapping:
    """Tests for BacktestRunResult → BacktestRunTriggerResponse mapping."""

    def test_basic_mapping(self) -> None:
        """基本字段映射."""
        result = BacktestRunResult(
            run_id="abc12345",
            strategy_id="momentum-etf",
            status="pending",
        )
        response = BacktestRunTriggerResponse(
            run_id=result.run_id,
            strategy_id=result.strategy_id,
            status=result.status,
        )
        assert response.run_id == "abc12345"
        assert response.strategy_id == "momentum-etf"
        assert response.status == "pending"


class TestErrorHandlerMapping:
    """Tests for ValueError → BadRequestError(400) mapping."""

    def test_strategy_not_found(self) -> None:
        """Strategy not found → 400."""
        exc = AppCommandError("Strategy not found: missing")
        api_exc = BadRequestError(str(exc))
        assert api_exc.status_code == 400
        assert "Strategy not found" in api_exc.message

    def test_invalid_dates(self) -> None:
        """Invalid dates → 400."""
        exc = AppCommandError(
            "日期范围无效: start_date=2025-06-30 > end_date=2025-01-01"
        )
        api_exc = BadRequestError(str(exc))
        assert api_exc.status_code == 400
        assert "日期范围无效" in api_exc.message

    def test_factor_compile_failure(self) -> None:
        """Factor compile failure → 400."""
        exc = AppProcessError("编译失败 (signal_0): bad expr")
        api_exc = BadRequestError(str(exc))
        assert api_exc.status_code == 400
        assert "编译失败" in api_exc.message


class TestRaiseBusinessErrorBacktest:
    """Tests for raise_business_error — backtest 路由使用 default_conflict=True."""

    def test_not_found_raises_404(self) -> None:
        """'not found' 错误映射为 404."""
        from ditto_apps.api.errors import NotFoundError, raise_business_error

        exc = AppCommandError("Run not found: missing")
        with pytest.raises(NotFoundError) as exc_info:
            raise_business_error(exc, default_conflict=True)
        assert exc_info.value.status_code == 404

    def test_generic_error_raises_409(self) -> None:
        """非 not found 错误默认映射为 409（backtest 特有行为）。"""
        from ditto_apps.api.errors import ConflictError, raise_business_error

        exc = AppCommandError("Some other error")
        with pytest.raises(ConflictError) as exc_info:
            raise_business_error(exc, default_conflict=True)
        assert exc_info.value.status_code == 409

    def test_case_insensitive_matching(self) -> None:
        """大小写不敏感匹配 'Not Found'."""
        from ditto_apps.api.errors import NotFoundError, raise_business_error

        exc = AppCommandError("Run Not Found: xyz")
        with pytest.raises(NotFoundError) as exc_info:
            raise_business_error(exc, default_conflict=True)
        assert exc_info.value.status_code == 404
