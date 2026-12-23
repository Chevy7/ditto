"""Unit tests for PydanticJSONResponse (pydantic_core.to_json HTTP boundary)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal

from ditto_apps.main import PydanticJSONResponse, app
from pydantic import BaseModel


class _SampleModel(BaseModel):
    label: str
    trade_date: date
    amount: Decimal


def test_app_uses_pydantic_json_response_as_default() -> None:
    assert app.router.default_response_class is PydanticJSONResponse


def test_pydantic_json_response_renders_utf8_models_and_non_finite_as_null() -> None:
    response = PydanticJSONResponse(
        content={
            "model": _SampleModel(
                label="沪深300",
                trade_date=date(2026, 12, 24),
                amount=Decimal("1234.56"),
            ),
            "at": datetime(2026, 12, 24, 9, 30, tzinfo=UTC),
            "nan_value": float("nan"),
            "inf_value": float("inf"),
        }
    )
    body = bytes(response.body)
    decoded = json.loads(body)
    assert decoded == {
        "model": {
            "label": "沪深300",
            "trade_date": "2026-12-24",
            "amount": "1234.56",
        },
        "at": "2026-12-24T09:30:00Z",
        "nan_value": None,
        "inf_value": None,
    }
    assert "沪深300".encode() in body
