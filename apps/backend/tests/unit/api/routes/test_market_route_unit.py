"""Unit tests for market route handlers."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import UTC, date, datetime
from typing import Any, cast
from unittest.mock import MagicMock, patch

import polars as pl  # noqa: F401
import pytest
from ditto_application.queries.market_context import (
    MarketContextDriverView,
    MarketContextFacade,
    MarketContextImpact,
    MarketContextMetric,
    MarketContextView,
)
from ditto_apps.api.routes.market import get_market_context
from ditto_apps.errors import UnprocessableEntityError
from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.market import MarketContextResponse
from pydantic import ValidationError


async def _inline_to_thread(function: Callable[..., object], /, *args, **kwargs):
    return function(*args, **kwargs)


class TestGetMarketContextHandler:
    """GET /market/context exposes exact PIT identity and evidence."""

    def test_passes_exact_snapshot_request_and_maps_evidence(self) -> None:
        as_of = datetime(2026, 8, 31, 9, tzinfo=UTC)
        knowledge_cutoff = datetime(2026, 8, 31, 8, tzinfo=UTC)
        publication_cutoff = datetime(2026, 8, 31, 7, 30, tzinfo=UTC)
        snapshot_ids = (
            "lake:eq_bars_daily:gen-1",
            "lake:macro_cn_indicators_pit:gen-1",
        )
        snapshot_set_id = "snapshot-set:sha256:test"
        facade = MagicMock(spec=MarketContextFacade)
        facade.get_context.return_value = MarketContextView(
            as_of=as_of,
            knowledge_cutoff=knowledge_cutoff,
            publication_cutoff=publication_cutoff,
            source_snapshot_ids=snapshot_ids,
            source_snapshot_set_id=snapshot_set_id,
            status="ready",
            feature_set_id="market-regime:sha256:abc",
            feature_version="market-regime.v1",
            regime_label="risk_on",
            regime_score=0.4,
            drivers=(
                MarketContextDriverView(
                    name="breadth",
                    category="a_share",
                    contribution=0.2,
                    direction="supportive",
                ),
            ),
            metrics=(
                MarketContextMetric(
                    name="csi300_return_20d",
                    category="a_share",
                    value=0.05,
                    unit="ratio",
                    trend="rising",
                    freshness="fresh",
                    evidence_ref="dataset://stock_daily/csi300@2026-08-31",
                ),
            ),
            impacts=(
                MarketContextImpact(
                    target_domain="risk",
                    target="volatility_budget",
                    direction="supportive",
                    rationale_driver="volatility",
                ),
            ),
            missing_inputs=(),
            data_conflicts=(),
            uncertainties=(),
            evidence_refs=("dataset://stock_daily/csi300@2026-08-31",),
        )
        handler = cast(
            Callable[..., Coroutine[Any, Any, APIResponse[MarketContextResponse]]],
            get_market_context.__dict__["__dishka_orig_func__"],
        )

        with patch(
            "ditto_apps.api.routes.market.asyncio.to_thread",
            side_effect=_inline_to_thread,
        ):
            response = asyncio.run(
                handler(
                    facade=facade,
                    as_of_date=date(2026, 8, 31),
                    phase="POST_CLOSE",
                    source_snapshot_id=list(snapshot_ids),
                )
            )

        request = facade.get_context.call_args.args[0]
        assert request.source_snapshot_ids == snapshot_ids
        assert request.as_of == request.publication_cutoff
        assert response.data.status == "ready"
        assert response.data.source_snapshot_set_id == snapshot_set_id
        assert response.data.drivers[0].name == "breadth"
        assert response.data.impacts[0].target_domain == "risk"
        assert response.data.metrics[0].evidence_ref.startswith("dataset://")
        payload = response.data.model_dump()
        for missing in ("source_snapshot_set_id", "feature_set_id", "feature_version"):
            with pytest.raises(ValidationError, match="requires exact evidence"):
                MarketContextResponse.model_validate({**payload, missing: None})
        with pytest.raises(ValidationError, match="no market assessment"):
            MarketContextResponse.model_validate({**payload, "source_snapshot_ids": []})

    def test_maps_invalid_pit_request_to_stable_422_error(self) -> None:
        facade = MagicMock(spec=MarketContextFacade)
        facade.get_context.side_effect = ValueError("timezone-aware required")
        handler = cast(
            Callable[..., Coroutine[Any, Any, APIResponse[MarketContextResponse]]],
            get_market_context.__dict__["__dishka_orig_func__"],
        )

        with (
            patch(
                "ditto_apps.api.routes.market.asyncio.to_thread",
                side_effect=_inline_to_thread,
            ),
            pytest.raises(UnprocessableEntityError) as caught,
        ):
            asyncio.run(
                handler(
                    facade=facade,
                    as_of_date=date(2026, 8, 31),
                    phase="POST_CLOSE",
                    source_snapshot_id=["lake:eq_bars_daily:gen-1"],
                )
            )

        assert caught.value.error_code == "MARKET_CONTEXT_INVALID"


def test_parse_date_rejects_non_string_and_datetime_with_value_error() -> None:
    """BeforeValidator parse_date must raise ValueError (HTTP 422), never TypeError."""
    from datetime import UTC
    from datetime import date as _date

    from ditto_apps.models._iso_dates import parse_date
    from ditto_apps.models.macro import IndicatorRequest

    assert parse_date(None) is None
    assert parse_date(_date(2024, 1, 15)) == _date(2024, 1, 15)
    assert parse_date("2024-01-15") == _date(2024, 1, 15)

    for bad_value in ({"k": 1}, [1, 2], 123, True, datetime(2024, 1, 15, tzinfo=UTC)):
        with pytest.raises(ValueError):
            parse_date(bad_value)

    with pytest.raises(ValidationError):
        IndicatorRequest.model_validate({"start_date": {"bad": [1]}})


def test_format_utc_timestamp_pads_sub_1000_years_and_handles_overflow() -> None:
    """UTC formatting must pad years < 1000 on Linux glibc and guard OverflowError."""
    from datetime import UTC, timedelta, timezone

    from ditto_apps.models._iso_dates import format_utc_timestamp

    sub_millennium = datetime(
        907, 2, 26, 11, 53, 7, tzinfo=timezone(timedelta(hours=19, minutes=18))
    )
    assert format_utc_timestamp(sub_millennium) == "0907-02-25T16:35:07Z"

    for out_of_range in (
        datetime(1, 1, 1, 0, 0, 0, tzinfo=timezone(timedelta(hours=5))),
        datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone(timedelta(hours=-5))),
        datetime(2026, 1, 1, 0, 0, 0),
    ):
        with pytest.raises(ValueError):
            format_utc_timestamp(out_of_range)

    assert (
        format_utc_timestamp(datetime(2026, 5, 20, 12, 0, 0, tzinfo=UTC))
        == "2026-05-20T12:00:00Z"
    )
