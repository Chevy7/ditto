"""HTTP route unit tests for Stage S5C D3 pre-open & D4 lot diagnostics endpoints."""

from __future__ import annotations

from datetime import date, datetime
from typing import cast
from zoneinfo import ZoneInfo

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_analysis.intraday.precheck import PreOpenLiquidityAssessment
from ditto_application.exceptions import AppNotFoundError
from ditto_application.queries.intraday.precheck_query import (
    OvernightCrossMarketAlert,
    OvernightMinefieldItem,
    PreOpenCheckItemInput,
    PreOpenCheckItemView,
    PreOpenCheckQueryService,
    PreOpenCheckView,
)
from ditto_application.queries.lot_diagnostics import (
    LotBasketItemInput,
    LotSizeDiagnosticsQueryService,
    StrategyPromotionPrecheckView,
)
from ditto_apps.api.routes import (
    portfolio_intraday,
    signals_routes,
    strategy_v3_routes,
)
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
        if account_id == "missing":
            raise AppNotFoundError("account not found: missing")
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


class _FakePreOpenService:
    def run_pre_open_check(
        self,
        *,
        as_of_date: date,
        items: list[PreOpenCheckItemInput],
        account_id: str | None = None,
        strategy_id: str | None = None,
        clock_mode: str = "live",
    ) -> PreOpenCheckView:
        _ = (strategy_id, clock_mode)
        return PreOpenCheckView(
            as_of_date=as_of_date,
            account_id=account_id,
            freshness_semantics="intraday_live_ephemeral",
            market_session="PRE_OPEN",
            short_circuited=False,
            short_circuit_reason=None,
            fetched_at=datetime(2026, 6, 9, 9, 22, tzinfo=ZoneInfo("Asia/Shanghai")),
            degraded_reason=None,
            executable_count=0,
            chase_warning_count=len(items),
            tight_liquidity_count=0,
            blocked_count=0,
            wave4_status="ready",
            wave4_ready_datasets=("fin_earnings_events", "etf_nav_daily"),
            wave4_pending_datasets=(),
            signal_package_date=date(2026, 6, 8),
            signal_package_lake_generation_id=10,
            current_lake_generation_id=11,
            cross_market_overnight_alerts=(
                OvernightCrossMarketAlert(
                    dataset_key="idx_global_bar_daily",
                    instrument_id=9001,
                    ticker="NDX.GI",
                    name="纳斯达克100",
                    trade_date=date(2026, 6, 8),
                    available_date=date(2026, 6, 9),
                    change_rate=-0.025,
                    summary="纳斯达克100 隔夜 -2.5%",
                ),
            ),
            items=tuple(
                PreOpenCheckItemView(
                    instrument_id=it.instrument_id,
                    ts_code="600519.SH",
                    name="贵州茅台",
                    side=it.side,
                    planned_order_cny=it.planned_order_cny,
                    pre_close=1500.0,
                    open_price=1646.0,
                    last_price=1646.0,
                    atr_20=35.0,
                    adv_20_shares=1_000_000.0,
                    assessment=PreOpenLiquidityAssessment(
                        verdict="chase_warning",
                        gap_pct=0.097,
                        gap_atr=4.17,
                        auction_vol_ratio=0.05,
                        auction_trend_0920_0925="rising",
                        auction_price_change_0920_0925_pct=0.004,
                        auction_unmatched_bias="buy_imbalance",
                        spread_bps=2.0,
                        obi_5=0.1,
                        bid_depth_5_cny=2_000_000.0,
                        ask_depth_5_cny=2_000_000.0,
                        same_side_depth_5_cny=2_000_000.0,
                        order_to_depth_ratio=0.02,
                        is_suspended=False,
                        is_st=False,
                        is_limit_up_blocked=False,
                        is_limit_down_blocked=False,
                        is_one_word_limit=False,
                        reasons=("09:20 near up_limit",),
                        has_near_up_limit_warning=True,
                        etf_nav_premium_rate=None,
                        has_etf_nav_premium_warning=False,
                        has_gap_below_stop_loss_warning=False,
                    ),
                    overnight_minefields=(
                        OvernightMinefieldItem(
                            instrument_id=it.instrument_id,
                            dataset_key="fin_earnings_events",
                            category="earnings_warning",
                            available_date=date(2026, 6, 9),
                            summary="隔夜业绩预警",
                        ),
                    ),
                )
                for it in items
            ),
        )


def _make_app() -> tuple[FastAPI, _FakeLotDiagnosticsService]:
    fake = _FakeLotDiagnosticsService()

    class _Prov(Provider):
        scope = Scope.APP

        @provide
        def provide_lot_diag(self) -> LotSizeDiagnosticsQueryService:
            return cast(LotSizeDiagnosticsQueryService, fake)

        @provide
        def provide_preopen(self) -> PreOpenCheckQueryService:
            return cast(PreOpenCheckQueryService, _FakePreOpenService())

    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(portfolio_intraday.router, prefix="/api/v1")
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

        r_lot_404 = client.post(
            "/api/v1/portfolio/signals/lot-diagnostics",
            json={
                "as_of_date": "2026-06-09",
                "account_id": "missing",
                "items": [{"instrument_id": 301, "target_weight": 0.5, "price": 150.0}],
            },
        )
        assert r_lot_404.status_code == 404

        r_preopen = client.post(
            "/api/v1/portfolio/signals/pre-open-check",
            json={
                "as_of_date": "2026-06-09",
                "strategy_id": "strat-1",
                "items": [
                    {
                        "instrument_id": 101,
                        "side": "buy",
                        "planned_order_cny": 50000.0,
                        "stop_loss_price": 1400.0,
                    }
                ],
            },
        )
        assert r_preopen.status_code == 200
        pre_data = r_preopen.json()["data"]
        assert pre_data["wave4_status"] == "ready"
        assert len(pre_data["cross_market_overnight_alerts"]) == 1
        assert pre_data["items"][0]["has_near_up_limit_warning"] is True
        assert len(pre_data["items"][0]["overnight_minefields"]) == 1
