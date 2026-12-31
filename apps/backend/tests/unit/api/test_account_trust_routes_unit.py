"""HTTP route tests for Stage S5B account performance & pending CA endpoints."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import cast

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.exceptions import AppNotFoundError
from ditto_application.queries.dividend_actions import (
    AccountPerformanceSummary,
    AccountTrustQueryService,
    PendingCorporateActionItem,
)
from ditto_apps.api.routes import account_ledger
from ditto_apps.middleware import configure_exception_handlers
from ditto_portfolio.account_returns import SevenTermEquityConservation
from fastapi import FastAPI
from fastapi.testclient import TestClient


class _FakeTrustService:
    def get_performance_summary(
        self,
        *,
        account_id: str,
        start_date: date | None = None,
        end_date: date,
        valuation_end_date: date,
        historical_at: datetime | None,
    ) -> AccountPerformanceSummary:
        if account_id == "missing":
            raise AppNotFoundError("account not found: missing")
        eff_start = start_date or date(2026, 5, 1)
        return AccountPerformanceSummary(
            valuation_end_date=valuation_end_date,
            ending_ledger_hash="b" * 64,
            ending_valuations=(),
            data_generation=2,
            ledger_hash="a" * 64,
            account_id=account_id,
            account_kind="manual",
            start_date=eff_start,
            end_date=end_date,
            twr_rate=0.0842,
            mwr_xirr_rate=0.215,
            conservation=SevenTermEquityConservation(
                opening_as_of=eff_start.isoformat(),
                ending_as_of=end_date.isoformat(),
                opening_equity=Decimal("100000.00"),
                net_external_inflow=Decimal("0.00"),
                realized_price_pnl=Decimal("4200.00"),
                unrealized_pnl_delta=Decimal("3620.00"),
                pretax_cash_dividends=Decimal("1000.00"),
                dividend_and_withholding_taxes=Decimal("200.00"),
                trading_fees_and_charges=Decimal("200.00"),
                ending_equity=Decimal("108420.00"),
                expected_ending_equity=Decimal("108420.00"),
                residual=Decimal("0.00"),
                is_reconciled=True,
            ),
        )

    def list_pending_corporate_actions(
        self,
        *,
        account_id: str | None,
        as_of_date: date,
        ledger_date: date,
        historical_at: datetime | None,
    ) -> tuple[PendingCorporateActionItem, ...]:
        if account_id == "missing":
            raise AppNotFoundError("account not found: missing")
        return (
            PendingCorporateActionItem(
                action_id="manual-ca:div:manual-1:101:2026-05-08",
                account_id=account_id or "manual-1",
                account_name="主实盘账本",
                action_kind="cash_dividend",
                ledger_hash="a" * 64,
                instrument_id=101,
                ticker="600519.SH",
                instrument_name="贵州茅台",
                asset_class="stock",
                event_date=as_of_date,
                suggested_event_type="dividend",
                suggested_quantity=Decimal("0"),
                suggested_gross_amount=Decimal("1000.00"),
                tax_rate=None,
                holding_period_bucket=None,
                taxable_base_cny=Decimal("1000.00"),
                idempotency_key="manual-ca:div:manual-1:101:2026-05-08",
                explanation="除权日 100% 税前派息",
            ),
        )


def _make_app() -> FastAPI:
    class _Prov(Provider):
        scope = Scope.APP

        @provide
        def provide_trust(self) -> AccountTrustQueryService:
            return cast(AccountTrustQueryService, _FakeTrustService())

    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(account_ledger.router, prefix="/api/v1")
    setup_dishka(make_async_container(_Prov()), app)
    return app


@pytest.mark.unit
def test_account_performance_summary_and_pending_ca_routes() -> None:
    """GET performance-summary & pending-corporate-actions validate AIP-140 & 404."""
    with TestClient(_make_app()) as client:
        r_perf = client.get(
            "/api/v1/portfolio/accounts/manual-1/performance-summary",
            params={"end_date": "2026-05-15"},
        )
        assert r_perf.status_code == 200
        data = r_perf.json()["data"]
        assert data["twr_rate"] == pytest.approx(0.0842)
        assert data["mwr_xirr_rate"] == pytest.approx(0.215)
        assert data["ending_ledger_hash"] == "b" * 64
        assert data["ending_valuations"] == []
        assert data["conservation"]["residual"] == "0.00"
        assert data["conservation"]["is_reconciled"] is True

        r_pre = client.get(
            "/api/v1/portfolio/accounts/ALL_MANUAL/performance-summary",
            params={"end_date": "2026-05-15", "phase": "PRE_OPEN"},
        )
        assert r_pre.status_code == 200
        assert r_pre.json()["data"]["end_date"] == "2026-05-14"
        assert r_pre.json()["data"]["account_id"] == "ALL_MANUAL"

        r_404 = client.get(
            "/api/v1/portfolio/accounts/missing/performance-summary",
            params={"end_date": "2026-05-15"},
        )
        assert r_404.status_code == 404

        r_ca = client.get(
            "/api/v1/portfolio/accounts/manual-1/pending-corporate-actions",
            params={"as_of_date": "2026-05-08", "phase": "POST_CLOSE"},
        )
        assert r_ca.status_code == 200
        ca_data = r_ca.json()["data"]
        assert len(ca_data["items"]) == 1
        assert ca_data["items"][0]["ledger_hash"] == "a" * 64
        assert ca_data["items"][0]["action_kind"] == "cash_dividend"
        assert ca_data["items"][0]["ticker"] == "600519.SH"

        r_ca_404 = client.get(
            "/api/v1/portfolio/accounts/missing/pending-corporate-actions",
            params={"as_of_date": "2026-05-08", "phase": "POST_CLOSE"},
        )
        assert r_ca_404.status_code == 404
