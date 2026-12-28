"""Technical-analysis exact query route tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from unittest.mock import MagicMock, patch

from ditto_application.queries.technical_analysis import (
    TechnicalAnalysisFacade,
    TechnicalAnalysisQueryService,
)
from ditto_apps.api.routes.technical_analysis import query_technical_analysis
from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.technical_analysis import (
    TechnicalAnalysisRequest,
    TechnicalAnalysisSnapshotResponse,
    TechnicalAnalysisSpecRequest,
)
from ditto_data.services.lake_market import LakeMarketReader
from ditto_features.technical_analysis.contracts import TechnicalBar
from ditto_features.technical_analysis.service import TechnicalAnalysisService
from ditto_kernel.identity import InstrumentId

_AS_OF = datetime(2026, 8, 31, 7, tzinfo=UTC)


class _Source:
    def load(self, context, *, instrument_id, instrument_code):
        del instrument_id, instrument_code
        return tuple(
            TechnicalBar(
                occurred_at=_AS_OF - timedelta(days=day),
                knowledge_at=_AS_OF - timedelta(days=day),
                publication_at=_AS_OF - timedelta(days=day),
                source_snapshot_id=context.source_snapshot_ids[0],
                open=100 + day,
                high=103 + day,
                low=99 + day,
                close=102 + day,
                volume=1_000,
                turnover=100_000,
                adjustment_factor=1,
                suspended=False,
                benchmark_close=100 + day,
                industry_close=100 + day,
            )
            for day in range(6, 0, -1)
        )


def _body() -> TechnicalAnalysisRequest:
    return TechnicalAnalysisRequest(
        instrument_name="贵州茅台",
        ticker="600519.SH",
        as_of_date=date(2026, 8, 31),
        phase="POST_CLOSE",
        source_snapshot_ids=("lake:eq_bar_daily:gen-1",),
        spec=TechnicalAnalysisSpecRequest(
            spec_id="technical-core",
            spec_version="1",
            timeframes=("daily",),
            return_window=3,
            trend_window=3,
            slope_window=3,
            rsi_window=3,
            macd_fast=2,
            macd_slow=3,
            macd_signal=2,
            atr_window=3,
            volatility_window=3,
            volume_window=3,
            donchian_window=3,
            support_resistance_window=5,
        ),
        selection_run_id="selection-run:sha256:a",
    )


def test_request_contract_accepts_json_arrays_emitted_by_openapi_clients() -> None:
    payload = _body().model_dump(mode="json")

    decoded = TechnicalAnalysisRequest.model_validate(payload)

    assert decoded.source_snapshot_ids == ("lake:eq_bar_daily:gen-1",)
    assert decoded.spec.timeframes == ("daily",)


async def _inline(function: Callable[..., object], /, *args, **kwargs):
    return function(*args, **kwargs)


def test_route_returns_exact_snapshot_with_indicator_and_level_evidence() -> None:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.reference_store.get_instrument.return_value.asset_class = "stock"
    lake_market.version_id.return_value = "lake:eq_bar_daily:gen-1"
    facade = TechnicalAnalysisFacade(
        lake_market=lake_market,
        query=TechnicalAnalysisQueryService(_Source(), TechnicalAnalysisService()),
    )
    handler = cast(
        Callable[
            ...,
            Coroutine[Any, Any, APIResponse[TechnicalAnalysisSnapshotResponse]],
        ],
        query_technical_analysis.__dict__["__dishka_orig_func__"],
    )

    with patch(
        "ditto_apps.api.routes.technical_analysis.asyncio.to_thread",
        side_effect=_inline,
    ):
        response = asyncio.run(
            handler(
                instrument_id=InstrumentId(600519),
                body=_body(),
                facade=facade,
            )
        )

    assert response.data.instrument_id == InstrumentId(600519)
    assert response.data.selection_run_id == "selection-run:sha256:a"
    assert response.data.source_snapshot_ids == ("lake:eq_bar_daily:gen-1",)
    assert {item.name for item in response.data.readings} >= {"rsi", "macd", "atr"}
    assert response.data.levels
