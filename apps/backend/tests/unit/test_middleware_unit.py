"""Tests for FastAPI middleware async handlers."""

import pytest
from ditto_apps.middleware import (
    data_error_handler,
    general_exception_handler,
    http_exception_handler,
    validation_exception_handler,
)
from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError


def create_mock_request(path: str = "/test") -> Request:
    """Create a mock Request with minimal required scope."""
    scope = {
        "type": "http",
        "method": "GET",
        "headers": [],
        "path": path,
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
        "root_path": "",
        "app": None,
    }
    return Request(scope=scope)


@pytest.mark.unit
class TestDittoErrorHandler:
    """Tests for ditto_error_handler."""

    @pytest.mark.asyncio
    async def test_non_ditto_error_returns_500(self):
        """非 DittoError 异常返回 500."""
        from ditto_apps.middleware import ditto_error_handler

        request = create_mock_request()
        exc = RuntimeError("Ditto error")

        response = await ditto_error_handler(request, exc)

        assert response.status_code == 500


@pytest.mark.unit
class TestHTTPExceptionHandler:
    """Tests for http_exception_handler."""

    @pytest.mark.asyncio
    async def test_http_exception_handler_404(self):
        """Test HTTP exception handler with 404 error."""
        request = create_mock_request()
        exc = HTTPException(status_code=404, detail="Not found")

        response = await http_exception_handler(request, exc)

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_http_exception_handler_500(self):
        """Test HTTP exception handler with 500 error."""
        request = create_mock_request()
        exc = HTTPException(status_code=500, detail="Internal error")

        response = await http_exception_handler(request, exc)

        assert response.status_code == 500


@pytest.mark.unit
class TestValidationExceptionHandler:
    """Tests for validation_exception_handler."""

    @pytest.mark.asyncio
    async def test_validation_exception_handler(self):
        """Test validation exception handler."""
        request = create_mock_request()

        # Create a validation error with proper structure
        line_errors: list[dict[str, object]] = [
            {
                "type": "missing",
                "loc": ("field",),
                "input": None,
                "msg": "Field required",
            }
        ]
        error = ValidationError.from_exception_data(
            "test",
            line_errors,  # ty: ignore[invalid-argument-type]
        )
        exc = RequestValidationError(error.errors())

        response = await validation_exception_handler(request, exc)

        assert response.status_code == 422


@pytest.mark.unit
class TestGeneralExceptionHandler:
    """Tests for general_exception_handler."""

    @pytest.mark.asyncio
    async def test_general_exception_handler_runtime_error(self):
        """Test general exception handler with RuntimeError."""
        request = create_mock_request()
        exc = RuntimeError("Unexpected error")

        response = await general_exception_handler(request, exc)

        assert response.status_code == 500

    @pytest.mark.asyncio
    async def test_general_exception_handler_value_error(self):
        """Test general exception handler with ValueError."""
        request = create_mock_request()
        exc = ValueError("Invalid value")

        response = await general_exception_handler(request, exc)

        assert response.status_code == 500

    @pytest.mark.asyncio
    async def test_general_exception_handler_generic_exception(self):
        """Test general exception handler with generic Exception."""
        request = create_mock_request()
        exc = Exception("Generic error")

        response = await general_exception_handler(request, exc)

        assert response.status_code == 500


@pytest.mark.unit
class TestAPIErrorHandler:
    """Tests for api_error_handler middleware."""

    @pytest.mark.asyncio
    async def test_not_found_error(self):
        """NotFoundError 应返回 404."""
        from ditto_apps.api.errors import NotFoundError
        from ditto_apps.middleware import api_error_handler

        request = create_mock_request()
        exc = NotFoundError("Resource not found")
        response = await api_error_handler(request, exc)
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_conflict_error(self):
        """ConflictError 应返回 409."""
        from ditto_apps.api.errors import ConflictError
        from ditto_apps.middleware import api_error_handler

        request = create_mock_request()
        exc = ConflictError("Status conflict")
        response = await api_error_handler(request, exc)
        assert response.status_code == 409

    @pytest.mark.asyncio
    async def test_bad_request_error(self):
        """BadRequestError 应返回 400."""
        from ditto_apps.api.errors import BadRequestError
        from ditto_apps.middleware import api_error_handler

        request = create_mock_request()
        exc = BadRequestError("Invalid input")
        response = await api_error_handler(request, exc)
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_forbidden_error(self):
        """ForbiddenError 应返回 403."""
        from ditto_apps.api.errors import ForbiddenError
        from ditto_apps.middleware import api_error_handler

        request = create_mock_request()
        exc = ForbiddenError("Access denied")
        response = await api_error_handler(request, exc)
        assert response.status_code == 403

    @pytest.mark.asyncio
    async def test_non_api_error_delegates_to_general(self):
        """非 APIError 异常应委托给 general_exception_handler."""
        from ditto_apps.middleware import api_error_handler

        request = create_mock_request()
        exc = RuntimeError("Not an API error")
        response = await api_error_handler(request, exc)
        assert response.status_code == 500

    @pytest.mark.asyncio
    async def test_ditto_error_delegates_api_error_to_api_handler(self):
        """ditto_error_handler 应将 APIError 委托给 api_error_handler."""
        from ditto_apps.api.errors import NotFoundError
        from ditto_apps.middleware import ditto_error_handler

        request = create_mock_request()
        exc = NotFoundError("Not found")
        response = await ditto_error_handler(request, exc)
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_ditto_error_non_api_uses_400(self):
        """非 APIError 的 DittoError（如 RouteValidationError）仍返回 400."""
        from ditto_apps.errors import RouteValidationError
        from ditto_apps.middleware import ditto_error_handler

        request = create_mock_request()
        exc = RouteValidationError("field", "value", "constraint")
        response = await ditto_error_handler(request, exc)
        assert response.status_code == 400


@pytest.mark.unit
class TestDataErrorHandler:
    """Tests for data_error_handler middleware."""

    @pytest.mark.asyncio
    async def test_data_error_maps_to_422(self):
        """DataError 默认映射为 422."""
        from ditto_kernel.exceptions import DataError

        request = create_mock_request()
        exc = DataError("dataset not available")
        response = await data_error_handler(request, exc)
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_identifier_error_maps_to_400(self):
        """IdentifierError 映射为 400."""
        from ditto_kernel.exceptions import IdentifierError

        request = create_mock_request()
        exc = IdentifierError("invalid ticker")
        response = await data_error_handler(request, exc)
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_ambiguous_ticker_error_maps_to_400(self):
        """AmbiguousTickerError（IdentifierError 子类）映射为 400."""
        from ditto_kernel.exceptions import AmbiguousTickerError

        request = create_mock_request()
        matches: list[dict[str, object]] = [
            {"source_ticker": "000001.OF", "instrument_id": 1}
        ]
        exc = AmbiguousTickerError("000001", matches)
        response = await data_error_handler(request, exc)
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_non_data_error_delegates_to_ditto_handler(self):
        """非 DataError 异常穿透到 ditto_error_handler."""
        request = create_mock_request()
        exc = RuntimeError("not a data error")
        response = await data_error_handler(request, exc)
        assert response.status_code == 500


@pytest.mark.unit
class TestAppErrorHandler:
    """Tests for top-level ASGI AppErrorCategory exception aggregation."""

    @pytest.mark.asyncio
    async def test_app_error_categories_and_structured_details(self):
        """AppErrorCategory maps to exact HTTP status codes and RFC 9457 fields."""
        import json

        from ditto_application.exceptions import (
            AppCommandError,
            AppConflictError,
            AppErrorCategory,
            AppNotFoundError,
            AppQueryError,
            AppValidationError,
            IntradayQuotesUnavailableError,
        )
        from ditto_apps.middleware import app_error_handler

        request = create_mock_request()

        res_422 = await app_error_handler(
            request,
            AppValidationError(
                "bad factor syntax",
                error_code="FACTOR_SYNTAX_ERROR",
                field_errors=[
                    {
                        "pointer": "#/expression",
                        "code": "INVALID_FORMAT",
                        "detail": "unclosed paren",
                    }
                ],
            ),
        )
        assert res_422.status_code == 422
        body_422 = json.loads(bytes(res_422.body))
        assert body_422["error_code"] == "FACTOR_SYNTAX_ERROR"
        assert body_422["errors"][0]["pointer"] == "#/expression"

        res_404_direct = await app_error_handler(
            request, AppNotFoundError("strategy missing")
        )
        assert res_404_direct.status_code == 404
        assert json.loads(bytes(res_404_direct.body))["error_code"] == "NOT_FOUND"

        res_404_query = await app_error_handler(
            request,
            AppQueryError("account not found", code="ACCOUNT_NOT_FOUND"),
        )
        assert res_404_query.status_code == 404
        assert json.loads(bytes(res_404_query.body))["error_code"] == "NOT_FOUND"

        # Command foreign-key validation error stays 422 with its exact code
        res_cmd_fk = await app_error_handler(
            request,
            AppCommandError(
                "strategy version missing",
                code="STRATEGY_VERSION_NOT_FOUND",
            ),
        )
        assert res_cmd_fk.status_code == 422
        assert (
            json.loads(bytes(res_cmd_fk.body))["error_code"]
            == "STRATEGY_VERSION_NOT_FOUND"
        )

        res_409 = await app_error_handler(
            request,
            AppConflictError(
                "paper bound",
                details={
                    "code": "PAPER_ACCOUNT_BOUND_CONFLICT",
                    "target_paper_account_id": "paper:s1",
                },
            ),
        )
        assert res_409.status_code == 409
        body_409 = json.loads(bytes(res_409.body))
        assert body_409["error_code"] == "PAPER_ACCOUNT_BOUND_CONFLICT"
        assert body_409["details"] == {"target_paper_account_id": "paper:s1"}

        res_403 = await app_error_handler(
            request,
            AppCommandError(
                "preset universe is read-only",
                category=AppErrorCategory.FORBIDDEN,
                error_code="FORBIDDEN",
            ),
        )
        assert res_403.status_code == 403

        res_503 = await app_error_handler(
            request,
            IntradayQuotesUnavailableError("live quotes unavailable"),
        )
        assert res_503.status_code == 503
        assert (
            json.loads(bytes(res_503.body))["error_code"]
            == "INTRADAY_QUOTES_UNAVAILABLE"
        )

    @pytest.mark.asyncio
    async def test_typed_app_field_error_and_service_value_error_translation(
        self,
    ) -> None:
        """Typed AppFieldError, event log, and application ValueError translation."""
        import json
        from datetime import date
        from unittest.mock import MagicMock, patch

        from ditto_application.exceptions import (
            AppErrorCategory,
            AppFieldError,
            AppValidationError,
        )
        from ditto_application.processes.research.factor_lab import (
            FactorCustomUpsertInput,
            FactorLabApplicationService,
        )
        from ditto_application.queries.review_cockpit import (
            ReviewCockpitQueryService,
            ReviewCockpitReaders,
        )
        from ditto_apps.middleware import app_error_handler

        request = create_mock_request()
        with patch("ditto_apps.middleware.logger.warning") as mock_warn:
            res_typed = await app_error_handler(
                request,
                AppValidationError(
                    "invalid weight",
                    error_code="WEIGHT_INVALID",
                    field_errors=(
                        AppFieldError(
                            pointer="#/max_single_weight",
                            code="out_of_range",
                            detail="must be <= 1.0",
                        ),
                    ),
                ),
            )
            assert res_typed.status_code == 422
            typed_body = json.loads(bytes(res_typed.body))
            assert typed_body["errors"] == [
                {
                    "pointer": "#/max_single_weight",
                    "code": "OUT_OF_RANGE",
                    "detail": "must be <= 1.0",
                }
            ]
            assert mock_warn.call_args.kwargs["event"] == "application_error"

        inner_lab = MagicMock()
        inner_lab.upsert_custom_factor.side_effect = ValueError("duplicate custom name")
        fl_app = FactorLabApplicationService(
            factor_lab=inner_lab,
            factor_combiner=MagicMock(),
        )
        with pytest.raises(AppValidationError) as fl_exc:
            fl_app.upsert_custom_factor(
                FactorCustomUpsertInput(name="m", expression="eq.close")
            )
        assert fl_exc.value.category is AppErrorCategory.VALIDATION

        rc_svc = ReviewCockpitQueryService(
            journal=MagicMock(),
            lake_query=MagicMock(),
            reference_store=MagicMock(),
            signal_store=MagicMock(),
            readers=ReviewCockpitReaders(plan_reader=MagicMock()),
        )
        with (
            patch.object(
                rc_svc, "_list_trades_impl", return_value=MagicMock(trades=())
            ),
            patch(
                "ditto_application.queries.review_cockpit.compute_tag_expectancy",
                side_effect=ValueError("sub-period return <= -100%"),
            ),
        ):
            with pytest.raises(AppValidationError) as rc_exc:
                rc_svc.get_tag_stats(
                    account_id="acct-1",
                    start_date=date(2026, 1, 2),
                    end_date=date(2026, 1, 9),
                )
        assert rc_exc.value.error_code == "REVIEW_COCKPIT_INVALID"
