"""HTTP route unit tests for Stage S5C D3 pre-open & D4 lot diagnostics endpoints."""

from __future__ import annotations

from datetime import date
from typing import cast

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.exceptions import AppNotFoundError
from ditto_application.queries.lot_diagnostics import (
    LotBasketItemInput,
    LotSizeDiagnosticsQueryService,
    StrategyPromotionPrecheckView,
)
from ditto_apps.api.routes import signals_routes, strategy_v3_routes
from ditto_apps.middleware import configure_exception_handlers
from ditto_portfolio.lot_diagnostics import (
    LotDiscretizationTarget,
    compute_lot_size_discretization_diagnostics,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient


class _FakeLotDiagnosticsService:
    def __init__(self) -> None:
        self.last_basket_as_of_date: date | None = None

    def diagnose_basket(
        self,
        *,
        as_of_date: date,
        items: list[LotBasketItemInput],
        account_id: str | None = None,
        account_nav_cny: float | None = None,
        max_single_weight: float = 0.25,
    ):
        self.last_basket_as_of_date = as_of_date
        return compute_lot_size_discretization_diagnostics(
            account_nav_cny=account_nav_cny or 100_000.0,
            max_single_weight=max_single_weight,
            targets=[
                LotDiscretizationTarget(
                    instrument_id=it.instrument_id,
                    ticker="688981.SH",
                    name="中芯国际",
                    asset_class="stock",
                    exchange="SSE",
                    board="star",
                    target_weight=it.target_weight,
                    price=it.price or 150.0,
                )
                for it in items
            ],
        )

    def diagnose_strategy_promotion(
        self,
        *,
        strategy_id: str,
        as_of_date: date,
        account_id: str | None = None,
        account_nav_cny: float | None = None,
    ) -> StrategyPromotionPrecheckView:
        if strategy_id == "missing":
            raise AppNotFoundError("strategy not found: missing")
        diag = self.diagnose_basket(
            as_of_date=as_of_date,
            items=[
                LotBasketItemInput(
                    instrument_id=301,
                    target_weight=0.5,
                    price=150.0,
                )
            ],
            account_id=account_id,
            account_nav_cny=account_nav_cny,
        )
        return StrategyPromotionPrecheckView(
            strategy_id=strategy_id,
            strategy_name="测试策略",
            strategy_state="draft",
            account_id=account_id,
            as_of_date=as_of_date,
            basket_source="reference_sample",
            diagnostics=diag,
        )


def _make_app() -> tuple[FastAPI, _FakeLotDiagnosticsService]:
    fake = _FakeLotDiagnosticsService()

    class _Prov(Provider):
        scope = Scope.APP

        @provide
        def provide_lot_diag(self) -> LotSizeDiagnosticsQueryService:
            return cast(LotSizeDiagnosticsQueryService, fake)

    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(signals_routes.router, prefix="/api/v1")
    app.include_router(strategy_v3_routes.router, prefix="/api/v1")
    setup_dishka(make_async_container(_Prov()), app)
    return app, fake


@pytest.mark.unit
def test_lot_diagnostics_and_strategy_promotion_precheck_routes() -> None:
    """Validate POST lot-diagnostics and GET promotion-precheck routes & phase clamp."""
    app, fake = _make_app()
    with TestClient(app) as client:
        r_promo = client.get(
            "/api/v1/strategies/strat-1/promotion-precheck",
            params={
                "as_of_date": "2026-06-09",
                "phase": "PRE_OPEN",
                "account_nav_cny": 100000.0,
            },
        )
        assert r_promo.status_code == 200
        pdata = r_promo.json()["data"]
        assert pdata["as_of_date"] == "2026-06-08"
        assert pdata["diagnostics"]["excluded_over_cap_count"] == 1
        assert pdata["diagnostics"]["is_adjustment_recommended"] is True

        r_404 = client.get(
            "/api/v1/strategies/missing/promotion-precheck",
            params={"as_of_date": "2026-06-09"},
        )
        assert r_404.status_code == 404

        r_lot = client.post(
            "/api/v1/portfolio/signals/lot-diagnostics",
            json={
                "as_of_date": "2026-06-09",
                "phase": "PRE_OPEN",
                "account_nav_cny": 100000.0,
                "max_single_weight": 0.25,
                "items": [
                    {
                        "instrument_id": 301,
                        "target_weight": 0.5,
                        "price": 150.0,
                    }
                ],
            },
        )
        assert r_lot.status_code == 200
        assert fake.last_basket_as_of_date == date(2026, 6, 8)
        ldata = r_lot.json()["data"]
        assert ldata["excluded_over_cap_count"] == 1
        assert ldata["l1_truncation_error_rate"] > 0.15
        assert ldata["is_adjustment_recommended"] is True

        # Reject forbidden extra keys (matches frontend contract safety)
        r_extra = client.post(
            "/api/v1/portfolio/signals/lot-diagnostics",
            json={
                "as_of_date": "2026-06-09",
                "items": [
                    {
                        "instrument_id": 301,
                        "ticker": "688981.SH",
                        "target_weight": 0.5,
                        "reference_price": 150.0,
                    }
                ],
            },
        )
        assert r_extra.status_code == 422
