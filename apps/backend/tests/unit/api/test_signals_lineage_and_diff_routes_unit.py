"""Unit tests for S5A lineage & generation-diff HTTP endpoints via TestClient."""

from __future__ import annotations

from datetime import date
from typing import cast

from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.exceptions import AppNotFoundError
from ditto_application.processes.execution.strategy_generation_diff import (
    RECOMPUTE_SEMANTICS_NOTE,
    ActiveStrategyGenerationDiffService,
    ActiveStrategyGenerationDiffView,
    GenerationDiffItem,
)
from ditto_application.queries.signals import (
    SignalsQueryFacade,
    StrategyDataLineageView,
    TodaySignalsView,
)
from ditto_apps.openapi_contract import create_openapi_app
from ditto_data.lake.lineage import DataLineageSummary
from fastapi.testclient import TestClient


class _StubSignalsQuery:
    def __init__(self, view: TodaySignalsView) -> None:
        self._view = view

    def get_today_signals(self, **_kwargs: object) -> TodaySignalsView:
        return self._view


class _StubDiffService:
    def __init__(
        self,
        view: ActiveStrategyGenerationDiffView | None = None,
        error: Exception | None = None,
    ) -> None:
        self._view = view
        self._error = error

    def compute_diff(
        self,
        strategy_id: str,
        *,
        signal_date: date | None = None,
    ) -> ActiveStrategyGenerationDiffView:
        if self._error is not None:
            raise self._error
        assert self._view is not None
        return self._view


class _StubProvider(Provider):
    scope = Scope.APP

    def __init__(
        self,
        *,
        signals_query: _StubSignalsQuery | None = None,
        diff_service: _StubDiffService | None = None,
    ) -> None:
        super().__init__()
        self._signals_query = signals_query
        self._diff_service = diff_service

    @provide
    def signals_query(self) -> SignalsQueryFacade:
        assert self._signals_query is not None
        return cast(SignalsQueryFacade, self._signals_query)

    @provide
    def diff_service(self) -> ActiveStrategyGenerationDiffService:
        assert self._diff_service is not None
        return cast(ActiveStrategyGenerationDiffService, self._diff_service)


def _make_client(
    *,
    signals_query: _StubSignalsQuery | None = None,
    diff_service: _StubDiffService | None = None,
) -> TestClient:
    app = create_openapi_app(include_debug=False)
    container = make_async_container(
        _StubProvider(signals_query=signals_query, diff_service=diff_service)
    )
    setup_dishka(container, app)
    return TestClient(app)


def test_today_signals_route_exposes_ast_lineage_summary() -> None:
    lineage = DataLineageSummary(
        aligned_business_date=date(2026, 3, 20),
        max_lake_generation_id=55,
        referenced_dataset_count=2,
        authority_tiers=("statutory_exchange",),
        emergency_provenance_datasets=(),
        degraded_datasets=(),
        macro_carry_forward_days=None,
    )
    view = TodaySignalsView(
        signal_date=date(2026, 3, 20),
        active_strategy_count=1,
        signals=(),
        veto_count=0,
        data_lineage_summary=lineage,
        strategy_lineage_summaries=(
            StrategyDataLineageView(
                strategy_id="s1",
                strategy_name="PriceVol",
                summary=lineage,
            ),
        ),
    )
    client = _make_client(signals_query=_StubSignalsQuery(view))
    resp = client.get(
        "/api/v1/portfolio/signals/today",
        params={"signal_date": "2026-03-20"},
    )
    assert resp.status_code == 200
    body = resp.json()["data"]
    assert body["data_lineage_summary"] == {
        "aligned_business_date": "2026-03-20",
        "max_lake_generation_id": 55,
        "referenced_dataset_count": 2,
        "authority_tiers": ["statutory_exchange"],
        "emergency_provenance_datasets": [],
        "emergency_provenance_sources": [],
        "degraded_datasets": [],
        "has_core_degradation": False,
        "macro_carry_forward_days": None,
    }
    assert body["strategy_lineage_summaries"][0]["strategy_id"] == "s1"


def test_generation_diff_route_maps_domain_view_and_404() -> None:
    lineage = DataLineageSummary(
        aligned_business_date=date(2026, 3, 20),
        max_lake_generation_id=88,
        referenced_dataset_count=3,
        authority_tiers=("statutory_exchange",),
    )
    diff_view = ActiveStrategyGenerationDiffView(
        strategy_id="s-fin",
        strategy_name="ROE Quality",
        strategy_version=1,
        original_package_id="pkg-1",
        signal_date=date(2026, 3, 20),
        intended_trade_date=date(2026, 3, 23),
        clock_as_of_date=date(2026, 3, 20),
        clock_phase="POST_CLOSE",
        recompute_semantics_note=RECOMPUTE_SEMANTICS_NOTE,
        original_max_lake_generation_id=70,
        current_max_lake_generation_id=88,
        referenced_datasets=(
            "eq_bar_daily",
            "eq_valuation_daily",
            "fin_metric_vintages",
        ),
        changed_candidate_datasets=(
            "fin_metric_vintages",
            "fin_statement_vintages",
        ),
        added_items=(
            GenerationDiffItem(
                instrument_id=3,
                ticker="600519.SH",
                name="Moutai",
                industry="Consumer",
                original_weight=0.0,
                recomputed_weight=0.5,
                weight_delta=0.5,
                original_direction=None,
                recomputed_direction="buy",
                original_rank=None,
                recomputed_rank=1,
            ),
        ),
        removed_items=(),
        reweighted_items=(),
        has_material_diff=True,
        max_abs_weight_delta=0.5,
        original_item_count=1,
        recomputed_item_count=2,
        data_lineage_summary=lineage,
    )
    client = _make_client(diff_service=_StubDiffService(diff_view))
    resp = client.get(
        "/api/v1/portfolio/signals/generation-diff",
        params={"strategy_id": "s-fin", "signal_date": "2026-03-20"},
    )
    assert resp.status_code == 200
    body = resp.json()["data"]
    assert body["added_items"][0]["ticker"] == "600519.SH"
    assert body["changed_candidate_datasets"] == [
        "fin_metric_vintages",
        "fin_statement_vintages",
    ]
    assert body["recompute_semantics_note"] == RECOMPUTE_SEMANTICS_NOTE

    client_404 = _make_client(
        diff_service=_StubDiffService(error=AppNotFoundError("not found"))
    )
    resp_404 = client_404.get(
        "/api/v1/portfolio/signals/generation-diff",
        params={"strategy_id": "missing"},
    )
    assert resp_404.status_code == 404
