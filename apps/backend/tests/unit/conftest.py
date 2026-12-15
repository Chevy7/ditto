"""Pytest configuration for backend unit tests."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def app_ctx() -> MagicMock:
    """CLI 测试用的 AppContext mock (兼容旧测试)."""
    mock = MagicMock()

    mock.hub.calendar_store.is_trading_day.return_value = True
    mock.hub.calendar_store.get_range.return_value = ["2024-01-02", "2024-01-03"]
    mock.hub.ingestion_log_store.list_ingested_dates.return_value = []
    mock.hub.ingestion_log_store.save_log.return_value = None

    return mock
