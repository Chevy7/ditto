"""Unit tests for market route handlers."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, patch

import polars as pl
import pytest
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.market_context import (
    MarketContextDriverView,
    MarketContextFacade,
    MarketContextImpact,
    MarketContextMetric,
    MarketContextView,
)
from ditto_apps.api.errors import UnprocessableEntityError
from ditto_apps.api.routes.market import (
    get_market_context,
    post_bars,
)
from ditto_apps.models.common import APIResponse
from ditto_apps.models.market import (
    Bar,
    BarsQuery,
    MarketContextResponse,
)


async def _inline_to_thread(function: Callable[..., object], /, *args, **kwargs):
    return function(*args, **kwargs)


class TestPostBarsHandler:
    """POST /market/bars handler behavior without TestClient/Dishka wiring."""

    def test_passes_maturity_opt_in_to_application_facade(self) -> None:
        """Market bars API forwards maturity opt-in, leaving policy to application."""
        facade = MagicMock(spec=MarketQueryFacade)
        facade.find_bars.return_value = pl.DataFrame()
        query = BarsQuery(
            instrument_ids=[1],
            asset_class="stock",
            allow_experimental_data=True,
        )
        handler = cast(
            Callable[..., Coroutine[Any, Any, APIResponse[list[Bar]]]],
            post_bars.__dict__["__dishka_orig_func__"],
        )

        with patch(
            "ditto_apps.api.routes.market.asyncio.to_thread",
            side_effect=_inline_to_thread,
        ):
            response = asyncio.run(handler(query=query, facade=facade))

        assert response.data == []
        call_kwargs = facade.find_bars.call_args.kwargs
        assert call_kwargs["asset_class"] == "stock"
        assert call_kwargs["allow_experimental_data"] is True


class TestGetMarketContextHandler:
    """GET /market/context exposes exact PIT identity and evidence."""

    def test_passes_exact_snapshot_request_and_maps_evidence(self) -> None:
        as_of = datetime(2026, 8, 31, 9, tzinfo=UTC)
        knowledge_cutoff = datetime(2026, 8, 31, 8, tzinfo=UTC)
        publication_cutoff = datetime(2026, 8, 31, 7, 30, tzinfo=UTC)
        snapshot_ids = (
            "lake-v2:eq_bars_daily:gen-1",
            "lake-v2:macro_cn_indicators_pit:gen-1",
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
                    as_of=as_of,
                    knowledge_cutoff=knowledge_cutoff,
                    publication_cutoff=publication_cutoff,
                    source_snapshot_id=list(snapshot_ids),
                    query_clock=None,
                )
            )

        request = facade.get_context.call_args.args[0]
        assert request.source_snapshot_ids == snapshot_ids
        assert request.publication_cutoff == publication_cutoff
        assert response.data.status == "ready"
        assert response.data.source_snapshot_set_id == snapshot_set_id
        assert response.data.drivers[0].name == "breadth"
        assert response.data.impacts[0].target_domain == "risk"
        assert response.data.metrics[0].evidence_ref.startswith("dataset://")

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
                    as_of=datetime(2026, 8, 31, 9),
                    knowledge_cutoff=datetime(2026, 8, 31, 8),
                    publication_cutoff=datetime(2026, 8, 31, 7, 30),
                    source_snapshot_id=["lake-v2:eq_bars_daily:gen-1"],
                    query_clock=None,
                )
            )

        assert caught.value.error_code == "MARKET_CONTEXT_INVALID"


def test_parse_date_rejects_non_string_and_datetime_with_value_error() -> None:
    """BeforeValidator parse_date must raise ValueError (HTTP 422), never TypeError."""
    from datetime import UTC
    from datetime import date as _date

    from ditto_apps.models._date_helpers import parse_date
    from ditto_apps.models.macro import IndicatorQuery
    from pydantic import ValidationError

    assert parse_date(None) is None
    assert parse_date(_date(2024, 1, 15)) == _date(2024, 1, 15)
    assert parse_date("2024-01-15") == _date(2024, 1, 15)

    for bad_value in ({"k": 1}, [1, 2], 123, True, datetime(2024, 1, 15, tzinfo=UTC)):
        with pytest.raises(ValueError):
            parse_date(bad_value)

    with pytest.raises(ValidationError):
        IndicatorQuery.model_validate({"start_date": {"bad": [1]}})


def test_format_utc_timestamp_pads_sub_1000_years_and_handles_overflow() -> None:
    """UTC formatting must pad years < 1000 on Linux glibc and guard OverflowError."""
    from datetime import UTC, timedelta, timezone

    from ditto_apps.models._date_helpers import format_utc_timestamp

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
