"""Tests for common models in models/envelope.py."""

from datetime import UTC, datetime

import pytest
from ditto_apps.models.envelope import ErrorResponse, ValidationFieldError


@pytest.mark.unit
class TestErrorResponse:
    """Tests for ErrorResponse model."""

    def test_error_response_creation_with_all_fields(self):
        """Test ErrorResponse creation with all fields provided."""
        ts = datetime(2026, 12, 21, 0, 0, 0, tzinfo=UTC)
        response = ErrorResponse(
            status_code=400,
            error="BadRequest",
            detail="Invalid input",
            error_code="ERR_001",
            request_id="req-123",
            trace_id="trace-456",
            errors=[
                ValidationFieldError(
                    pointer="#/field", code="INVALID_VALUE", detail="bad"
                )
            ],
            timestamp=ts,
        )

        assert response.status_code == 400
        assert response.error == "BadRequest"
        assert response.detail == "Invalid input"
        assert response.error_code == "ERR_001"
        assert response.request_id == "req-123"
        assert response.trace_id == "trace-456"
        assert response.timestamp == ts

    def test_error_response_creation_with_required_fields_only(self):
        """Test ErrorResponse creation with only required fields."""
        response = ErrorResponse(
            status_code=500,
            error="InternalError",
            error_code="INTERNAL_ERROR",
            detail="Internal error",
        )

        assert response.status_code == 500
        assert response.error == "InternalError"
        assert response.detail == "Internal error"
        assert response.error_code == "INTERNAL_ERROR"
        assert response.request_id is None
        assert isinstance(response.timestamp, datetime)

    def test_error_response_model_dump(self):
        """Test ErrorResponse model_dump for JSON serialization."""
        response = ErrorResponse(
            status_code=422,
            error="ValidationError",
            detail="Invalid request parameters",
            error_code="VAL_001",
        )

        data = response.model_dump()

        assert data["status_code"] == 422
        assert data["error"] == "ValidationError"
        assert data["detail"] == "Invalid request parameters"
        assert data["error_code"] == "VAL_001"
        assert "request_id" not in data or data["request_id"] is None
        assert isinstance(data["timestamp"], datetime)

    def test_error_response_model_dump_exclude_none(self):
        """Test ErrorResponse model_dump with exclude_none."""
        response = ErrorResponse(
            status_code=404,
            error="NotFound",
            error_code="NOT_FOUND",
            detail="Resource not found",
        )

        data = response.model_dump(exclude_none=True)

        assert data["status_code"] == 404
        assert data["error"] == "NotFound"
        assert data["error_code"] == "NOT_FOUND"
        assert data["detail"] == "Resource not found"
        assert "request_id" not in data
        assert "details" not in data

    def test_error_response_is_mutable(self):
        """Test that ErrorResponse fields are mutable (Pydantic BaseModel default)."""
        response = ErrorResponse(
            status_code=400,
            error="BadRequest",
            error_code="BAD_REQUEST",
            detail="Initial detail",
        )

        # API response models should be mutable for flexibility
        response.status_code = 500
        assert response.status_code == 500

        response.detail = "Updated detail"
        assert response.detail == "Updated detail"

    def test_error_response_json_serialization(self):
        """Test ErrorResponse JSON serialization."""
        response = ErrorResponse(
            status_code=400,
            error="BadRequest",
            detail="Invalid input",
            error_code="ERR_001",
        )

        json_str = response.model_dump_json()

        assert "status_code" in json_str
        assert "BadRequest" in json_str
        assert "Invalid input" in json_str
        assert "ERR_001" in json_str
