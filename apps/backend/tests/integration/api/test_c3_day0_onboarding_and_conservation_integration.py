"""Integration & hand-calculated acceptance tests for local-227 C3.3 & C3.4."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.commands.account_ledger import (
    ManualAccountCommandHandler,
    ManualEventInput,
    OnboardingCommitCommand,
    OnboardingLotInput,
    OnboardingPreviewCommand,
    RecordManualEventCommand,
)
from ditto_application.exceptions import AppCommandError, AppConflictError
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.dividend_actions import (
    AccountTrustQueryService,
)
from ditto_apps.openapi_contract import create_openapi_app
from ditto_apps.registry.infra.workstation_storage import initialize_workstation_storage
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    AccountLedgerError,
    FlowPosition,
    create_account_event,
)
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_portfolio.account_returns import compute_seven_term_equity_conservation
from ditto_portfolio.accounting.dividend_tax import (
    compute_fifo_sell_dividend_tax,
    replay_account_lots_with_dividends,
)
from ditto_portfolio.accounting.lots import PositionLot
from fastapi.testclient import TestClient


def _open_journal(db_path: Path) -> tuple[SQLitePool, SqliteAccountEventJournal]:
    pool = SQLitePool(str(db_path))
    initialize_workstation_storage(pool)
    client = SQLiteClient(pool)
    return pool, SqliteAccountEventJournal(client)


def _symbol_resolver(raw: str, _as_of: date | None = None) -> int | None:
    table = {"600519.SH": 1, "600519": 1, "000001.SZ": 2, "000001": 2}
    return table.get(raw.strip().upper())


def _label_lookup(iid: int) -> tuple[str, str] | None:
    table = {1: ("600519.SH", "贵州茅台"), 2: ("000001.SZ", "平安银行")}
    return table.get(int(iid))


@pytest.mark.integration
def test_c34_day0_onboarding_fifo_vs_seven_term_and_cutoff_dedup(
    tmp_path: Path,
) -> None:
    """Verify full C3.4 hand-calculated table: 0 cash, FIFO 1425 vs 7-term 1350."""
    db_path = tmp_path / "ws.sqlite"
    pool, journal = _open_journal(db_path)
    try:
        handler = ManualAccountCommandHandler(
            journal=journal,
            symbol_resolver=_symbol_resolver,
            instrument_label_lookup=_label_lookup,
            clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
        )
        # Paste newer lot FIRST (200 @ 9.50, 2026-11-20), older SECOND (100 @ 8.00)
        lots = (
            OnboardingLotInput(
                row_index=0,
                ticker="600519.SH",
                shares=Decimal("200"),
                unit_cost=Decimal("9.50"),
                acquired_date="2026-11-20",
                dividend_basis_status="verified",
                cum_taxable_div_per_share=Decimal("0.00"),
                market_price=Decimal("10.00"),
            ),
            OnboardingLotInput(
                row_index=1,
                ticker="600519.SH",
                shares=Decimal("100"),
                unit_cost=Decimal("8.00"),
                acquired_date="2026-01-10",
                dividend_basis_status="verified",
                cum_taxable_div_per_share=Decimal("0.00"),
                market_price=Decimal("10.00"),
            ),
        )

        # 1. Zero-write preview (opening cash 0 skips OPENING_CASH event)
        preview = handler.preview_onboarding(
            OnboardingPreviewCommand(
                account_id="manual-c34",
                name="C3.4 存量迁移户",
                cutoff_date="2026-12-15",
                opening_cash=Decimal("0"),
                lots=lots,
            )
        )
        assert preview.can_commit is True
        assert preview.skip_opening_cash_event is True
        assert preview.total_shares == Decimal("300")
        assert preview.total_cost_cny == Decimal("2700.00")
        assert preview.total_market_value_cny == Decimal("3000.00")
        assert preview.estimated_equity_cny == Decimal("3000.00")
        assert journal.list_accounts() == ()

        # 2. Missing quote must NOT substitute cost for market value
        missing_quote_preview = handler.preview_onboarding(
            OnboardingPreviewCommand(
                account_id="manual-c34",
                name="C3.4 存量迁移户",
                cutoff_date="2026-12-15",
                opening_cash=Decimal("0"),
                lots=(
                    OnboardingLotInput(
                        row_index=0,
                        ticker="600519.SH",
                        shares=Decimal("100"),
                        unit_cost=Decimal("8.00"),
                        acquired_date="2026-01-10",
                        market_price=None,
                    ),
                ),
            )
        )
        assert missing_quote_preview.valuation_complete is False
        assert missing_quote_preview.total_market_value_cny is None
        assert missing_quote_preview.estimated_equity_cny is None
        assert missing_quote_preview.missing_quote_tickers == ("600519.SH",)

        # 3. Stale preview digest rejected
        with pytest.raises(AppConflictError):
            handler.commit_onboarding(
                OnboardingCommitCommand(
                    account_id="manual-c34",
                    name="C3.4 存量迁移户",
                    cutoff_date="2026-12-15",
                    opening_cash=Decimal("0"),
                    lots=lots,
                    expected_preview_digest="onboard-preview:sha256:bad",
                    idempotency_key="idem-c34",
                    actor="trader",
                )
            )
        assert journal.list_accounts() == ()

        # 4. Atomic commit + idempotent lost-receipt retry
        receipt = handler.commit_onboarding(
            OnboardingCommitCommand(
                account_id="manual-c34",
                name="C3.4 存量迁移户",
                cutoff_date="2026-12-15",
                opening_cash=Decimal("0"),
                lots=lots,
                expected_preview_digest=preview.preview_digest,
                idempotency_key="idem-c34",
                actor="trader",
            )
        )
        assert receipt.replayed is False
        assert receipt.event_count == 2  # OPENING_CASH skipped when 0
        assert receipt.lot_count == 2
        replay = handler.commit_onboarding(
            OnboardingCommitCommand(
                account_id="manual-c34",
                name="C3.4 存量迁移户",
                cutoff_date="2026-12-15",
                opening_cash=Decimal("0"),
                lots=lots,
                expected_preview_digest=preview.preview_digest,
                idempotency_key="idem-c34",
                actor="trader",
            )
        )
        assert replay.replayed is True
        assert len(journal.list_events("manual-c34")) == 2

        # 5. Next-day partial fill: sell 150 @ 10.00 (zero fee first)
        handler.record(
            RecordManualEventCommand(
                account_id="manual-c34",
                event=ManualEventInput(
                    event_type=AccountEventType.SELL,
                    trade_date="2026-12-16",
                    settlement_date="2026-12-16",
                    idempotency_key="sell-150",
                    actor="trader",
                    instrument_id=InstrumentId(1),
                    quantity=Decimal("150"),
                    price=Decimal("10.00"),
                    gross_amount=Decimal("1500.00"),
                    fees=Decimal("0"),
                    tax=Decimal("0"),
                ),
            )
        )

        # Re-open from disk to prove persistence across restart
        pool.close_all()
        pool2, journal2 = _open_journal(db_path)
        try:
            acct = journal2.get_account("manual-c34")
            assert acct is not None
            events = journal2.list_events("manual-c34")
            # FIFO consumes 100 @ 8.00 + 50 @ 9.50 -> 150 @ 9.50 = 1425
            rem_lots = replay_account_lots_with_dividends(
                events,
                as_of=date(2026, 12, 16),
                ticker_by_iid={1: "600519.SH"},
            )
            assert len(rem_lots) == 1
            assert rem_lots[0].acquired_date == date(2026, 11, 20)
            assert rem_lots[0].shares == Decimal("150")
            assert rem_lots[0].total_cost_cny == Decimal("1425.00")

            # 7-term uses proportional cost (1350), +150 realized, -150 unrealized
            cons = compute_seven_term_equity_conservation(
                account=acct,
                events=events,
                opening_as_of="2026-12-15",
                ending_as_of="2026-12-16",
                opening_prices={InstrumentId(1): Decimal("10.00")},
                ending_prices={InstrumentId(1): Decimal("10.00")},
            )
            assert cons.opening_equity == Decimal("3000.00")
            assert cons.ending_equity == Decimal("3000.00")
            assert cons.realized_price_pnl == Decimal("150.00")
            assert cons.unrealized_pnl_delta == Decimal("-150.00")
            assert cons.residual == Decimal("0.00")
            assert cons.is_reconciled is True

            # With fee = 5.00 deducted once -> cash 1495, equity 2995
            handler2 = ManualAccountCommandHandler(
                journal=journal2,
                symbol_resolver=_symbol_resolver,
                instrument_label_lookup=_label_lookup,
                clock=lambda: datetime(2026, 12, 16, 11, 0, tzinfo=UTC),
            )
            handler2.record(
                RecordManualEventCommand(
                    account_id="manual-c34",
                    event=ManualEventInput(
                        event_type=AccountEventType.FEE,
                        trade_date="2026-12-16",
                        settlement_date="2026-12-16",
                        idempotency_key="fee-5",
                        actor="trader",
                        gross_amount=Decimal("5.00"),
                    ),
                )
            )
            snap_fee = AccountLedgerRebuilder().rebuild(
                account=acct,
                events=journal2.list_events("manual-c34"),
                as_of="2026-12-16",
                valuation_prices={InstrumentId(1): Decimal("10.00")},
            )
            assert snap_fee.cash.available == Decimal("1495.00")
            assert snap_fee.total_value == Decimal("2995.00")

            # First statement spanning opening cutoff skips <= 2026-12-15 rows
            csv_text = (
                "成交日期,证券代码,证券名称,操作,成交数量,成交均价,成交金额,手续费,印花税,合同编号\n"
                "2026-12-15,600519.SH,贵州茅台,买入,100,8.00,800.00,0,0,ORD-OLD\n"
                "2026-12-17,600519.SH,贵州茅台,买入,100,10.00,1000.00,5,0,ORD-NEW\n"
            )
            stmt_prev = handler2.preview_statement_import(
                account_id="manual-c34",
                raw_content=csv_text,
                actor="trader",
            )
            by_date = {r.trade_date: r for r in stmt_prev.items}
            assert by_date["2026-12-15"].status == "duplicate"
            assert any("期初截止日" in w for w in by_date["2026-12-15"].warnings)
            assert by_date["2026-12-17"].status == "new"
        finally:
            pool2.close_all()
    finally:
        pool.close_all()


@pytest.mark.integration
def test_c33_onboarding_atomic_rollback_and_validation(tmp_path: Path) -> None:
    """Mid-batch failure rolls back account; acquired_date > cutoff rejected."""
    pool, journal = _open_journal(tmp_path / "rb.sqlite")
    try:
        handler = ManualAccountCommandHandler(
            journal=journal,
            symbol_resolver=_symbol_resolver,
            instrument_label_lookup=_label_lookup,
            clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
        )
        # Reject acquired_date after cutoff & negative cash & non-positive shares
        bad = handler.preview_onboarding(
            OnboardingPreviewCommand(
                account_id="manual-bad",
                name="Bad",
                cutoff_date="2026-12-15",
                opening_cash=Decimal("-1"),
                lots=(
                    OnboardingLotInput(
                        row_index=0,
                        ticker="600519.SH",
                        shares=Decimal("0"),
                        unit_cost=Decimal("-5"),
                        acquired_date="2026-12-20",
                    ),
                ),
            )
        )
        assert bad.can_commit is False
        fields = {e.field for e in bad.errors}
        assert {"opening_cash", "shares", "unit_cost", "acquired_date"} <= fields

        # Simulate crash while appending second lot -> zero partial account left!
        good_lots = (
            OnboardingLotInput(
                row_index=0,
                ticker="600519.SH",
                shares=Decimal("100"),
                unit_cost=Decimal("10.00"),
                acquired_date="2026-06-01",
                holding_period_tier="gt_1m_lte_1y",
                holding_tier_as_of_date="2026-12-15",
                dividend_basis_status="tier_only",
            ),
            OnboardingLotInput(
                row_index=1,
                ticker="000001.SZ",
                shares=Decimal("200"),
                unit_cost=Decimal("12.00"),
                acquired_date="2026-07-01",
            ),
        )
        preview = handler.preview_onboarding(
            OnboardingPreviewCommand(
                account_id="manual-atomic",
                name="Atomic",
                cutoff_date="2026-12-15",
                opening_cash=Decimal("5000"),
                lots=good_lots,
            )
        )
        orig_append = journal._append_uncommitted
        calls = {"n": 0}

        def _boom(ev: object) -> None:
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("simulated crash on lot 1")
            orig_append(cast(AccountEvent, ev))

        with (
            patch.object(journal, "_append_uncommitted", side_effect=_boom),
            pytest.raises(RuntimeError, match="simulated crash"),
        ):
            handler.commit_onboarding(
                OnboardingCommitCommand(
                    account_id="manual-atomic",
                    name="Atomic",
                    cutoff_date="2026-12-15",
                    opening_cash=Decimal("5000"),
                    lots=good_lots,
                    expected_preview_digest=preview.preview_digest,
                    idempotency_key="idem-atomic",
                    actor="trader",
                )
            )
        assert journal.get_account("manual-atomic") is None
        assert journal.list_events("manual-atomic") == ()

        # Direct domain validation rejects acquired_date > trade_date
        acct = AccountDefinition(
            account_id="m-direct",
            kind=AccountKind.MANUAL,
            name="Direct",
            opened_at=datetime(2026, 12, 15, tzinfo=UTC),
            currency="CNY",
        )
        with pytest.raises(AccountLedgerError, match="acquired_date"):
            create_account_event(
                account=acct,
                draft=AccountEventDraft(
                    event_type=AccountEventType.OPENING_POSITION,
                    event_id="e1",
                    trade_date="2026-12-15",
                    settlement_date="2026-12-15",
                    recorded_at=datetime(2026, 12, 15, tzinfo=UTC),
                    idempotency_key="k1",
                    actor="trader",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(1),
                    ticker="600519.SH",
                    quantity=Decimal("100"),
                    price=Decimal("10.00"),
                    gross_amount=Decimal("1000.00"),
                    acquired_date="2026-12-16",
                ),
            )
        with pytest.raises(AppCommandError):
            handler.commit_onboarding(
                OnboardingCommitCommand(
                    account_id="manual-bad",
                    name="Bad",
                    cutoff_date="2026-12-15",
                    opening_cash=Decimal("-1"),
                    lots=(),
                    expected_preview_digest="x",
                    idempotency_key="k",
                    actor="trader",
                )
            )
    finally:
        pool.close_all()


def test_c34_independent_seven_term_conservation_and_one_cent_mismatch() -> None:
    """100000 + 10000 + 1000 - 200 + 300 - 30 - 20 = 111050; 0.01 diff flagged."""
    acct = AccountDefinition(
        account_id="m-7term",
        kind=AccountKind.MANUAL,
        name="7-Term",
        opened_at=datetime(2026, 1, 1, tzinfo=UTC),
        currency="CNY",
    )
    ts = datetime(2026, 1, 2, tzinfo=UTC)
    events = (
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="e-open",
                trade_date="2026-01-01",
                settlement_date="2026-01-01",
                recorded_at=ts,
                idempotency_key="open",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("100000.00"),
            ),
        ),
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="e-buy-open",
                trade_date="2026-01-01",
                settlement_date="2026-01-01",
                recorded_at=ts,
                idempotency_key="buy-open",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(1),
                ticker="600519.SH",
                quantity=Decimal("1000"),
                price=Decimal("10.00"),
                gross_amount=Decimal("10000.00"),
            ),
        ),
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.DEPOSIT,
                event_id="e-dep",
                trade_date="2026-01-05",
                settlement_date="2026-01-05",
                recorded_at=ts,
                idempotency_key="dep",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("10000.00"),
                flow_position=FlowPosition.START_OF_DAY,
            ),
        ),
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.SELL,
                event_id="e-sell",
                trade_date="2026-01-10",
                settlement_date="2026-01-10",
                recorded_at=ts,
                idempotency_key="sell",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(1),
                ticker="600519.SH",
                quantity=Decimal("500"),
                price=Decimal("12.00"),
                gross_amount=Decimal("6000.00"),
                fees=Decimal("20.00"),
            ),
        ),
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.DIVIDEND,
                event_id="e-div",
                trade_date="2026-01-12",
                settlement_date="2026-01-12",
                recorded_at=ts,
                idempotency_key="div",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(1),
                ticker="600519.SH",
                gross_amount=Decimal("300.00"),
            ),
        ),
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.TAX,
                event_id="e-tax",
                trade_date="2026-01-12",
                settlement_date="2026-01-12",
                recorded_at=ts,
                idempotency_key="tax",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("30.00"),
            ),
        ),
    )
    res = compute_seven_term_equity_conservation(
        account=acct,
        events=events,
        opening_as_of="2026-01-01",
        ending_as_of="2026-01-15",
        opening_prices={InstrumentId(1): Decimal("10.00")},
        ending_prices={InstrumentId(1): Decimal("9.60")},
    )
    assert res.opening_equity == Decimal("100000.00")
    assert res.net_external_inflow == Decimal("10000.00")
    assert res.realized_price_pnl == Decimal("1000.00")
    assert res.unrealized_pnl_delta == Decimal("-200.00")
    assert res.pretax_cash_dividends == Decimal("300.00")
    assert res.dividend_and_withholding_taxes == Decimal("30.00")
    assert res.trading_fees_and_charges == Decimal("20.00")
    assert res.ending_equity == Decimal("111050.00")
    assert res.residual == Decimal("0.00")
    assert res.is_reconciled is True
    assert res.discrepancy_sources == ()

    # Artificial 0.01 discrepancy MUST NOT be smoothed away by tolerance
    class _MinusOneCentRebuilder(AccountLedgerRebuilder):
        def rebuild(self, **kwargs):  # type: ignore[override]
            snap = super().rebuild(**kwargs)
            if kwargs.get("as_of") == "2026-01-15":
                from dataclasses import replace

                return replace(snap, total_value=snap.total_value - Decimal("0.01"))
            return snap

    mismatch = compute_seven_term_equity_conservation(
        account=acct,
        events=events,
        opening_as_of="2026-01-01",
        ending_as_of="2026-01-15",
        opening_prices={InstrumentId(1): Decimal("10.00")},
        ending_prices={InstrumentId(1): Decimal("9.60")},
        rebuilder=_MinusOneCentRebuilder(),
    )
    assert mismatch.is_reconciled is False
    assert mismatch.residual == Decimal("-0.01")
    assert len(mismatch.discrepancy_sources) >= 1

    # Statutory dividend tax boundaries (<=1m 20%, 1m..1y 10%, >1y 0%) + tier_only
    tax_verified = compute_fifo_sell_dividend_tax(
        (
            PositionLot(
                lot_id="l-gt1y",
                instrument_id=InstrumentId(1),
                ticker="600519.SH",
                acquired_date=date(2025, 1, 1),
                shares=Decimal("100"),
                total_cost_cny=Decimal("1000"),
                cum_taxable_div_per_share=Decimal("1.00"),
            ),
            PositionLot(
                lot_id="l-1y",
                instrument_id=InstrumentId(1),
                ticker="600519.SH",
                acquired_date=date(2025, 12, 1),
                shares=Decimal("100"),
                total_cost_cny=Decimal("1000"),
                cum_taxable_div_per_share=Decimal("1.00"),
            ),
            PositionLot(
                lot_id="l-1m",
                instrument_id=InstrumentId(1),
                ticker="600519.SH",
                acquired_date=date(2026, 5, 15),
                shares=Decimal("100"),
                total_cost_cny=Decimal("1000"),
                cum_taxable_div_per_share=Decimal("1.00"),
            ),
        ),
        instrument_id=InstrumentId(1),
        asset_class="stock",
        shares_to_sell=Decimal("300"),
        sell_date=date(2026, 6, 1),
    )
    assert tax_verified.has_unverified_tax_basis is False
    assert tax_verified.total_tax_cny == Decimal("30.00")  # 0 + 10 + 20

    tax_unverified = compute_fifo_sell_dividend_tax(
        (
            PositionLot(
                lot_id="l-tier",
                instrument_id=InstrumentId(1),
                ticker="600519.SH",
                acquired_date=date(2026, 5, 15),
                shares=Decimal("100"),
                total_cost_cny=Decimal("1000"),
                cum_taxable_div_per_share=Decimal("1.00"),
                acquired_date_exact=False,
                holding_period_tier="gt_1m_lte_1y",
                dividend_basis_status="tier_only",
            ),
        ),
        instrument_id=InstrumentId(1),
        asset_class="stock",
        shares_to_sell=Decimal("100"),
        sell_date=date(2026, 6, 1),
    )
    assert tax_unverified.has_unverified_tax_basis is True
    assert tax_unverified.total_tax_cny == Decimal("0.00")


def test_c3_onboarding_http_routes_roundtrip(tmp_path: Path) -> None:
    """Exercise /onboarding/preview, /commit, and /performance-summary via ASGI."""
    db_path = tmp_path / "workstation.sqlite"
    pool, journal = _open_journal(db_path)
    symbol_map = {"600519.SH": 1}

    def _resolve(symbol: str, _cutoff: date | None) -> int | None:
        return symbol_map.get(symbol)

    handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
        symbol_resolver=_resolve,
    )
    from datetime import timedelta
    from types import SimpleNamespace

    from ditto_application.queries.published_valuation import CloseQuoteRow
    from ditto_data.reference.store import ReferenceStore
    from ditto_kernel.reference import InstrumentMasterRow

    ref_store = ReferenceStore(tmp_path / "state")
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (day, day.weekday() < 5)
            for i in range(25)
            if (day := date(2026, 12, 1) + timedelta(days=i))
        ],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            )
        ]
    )
    trust_query = AccountTrustQueryService(
        journal=journal,
        lake_query=cast(Any, SimpleNamespace(latest_generation_id=lambda: 1)),
        reference_store=ref_store,
    )

    class _Provider(Provider):
        scope = Scope.APP

        @provide
        def provide_handler(self) -> ManualAccountCommandHandler:
            return handler

        @provide
        def provide_trust_query(self) -> AccountTrustQueryService:
            return trust_query

    app = create_openapi_app(include_debug=False)
    container = make_async_container(_Provider())
    setup_dishka(container=container, app=app)

    try:
        with TestClient(app) as client:
            preview_payload = {
                "account_id": "manual-http-day0",
                "name": "HTTP Day0",
                "currency": "CNY",
                "cutoff_date": "2026-12-15",
                "opening_cash": "0",
                "lots": [
                    {
                        "row_index": 0,
                        "ticker": "600519.SH",
                        "shares": "100",
                        "unit_cost": "10.00",
                        "acquired_date": "2026-06-01",
                    }
                ],
            }
            prev_resp = client.post(
                "/api/v1/portfolio/accounts/onboarding/preview",
                json=preview_payload,
            )
            assert prev_resp.status_code == 200, prev_resp.text
            prev_data = prev_resp.json()["data"]
            assert prev_data["can_commit"] is True
            assert prev_data["skip_opening_cash_event"] is True
            assert prev_data["valuation_complete"] is False
            assert prev_data["total_market_value_cny"] is None
            digest = prev_data["preview_digest"]

            bad_resp = client.post(
                "/api/v1/portfolio/accounts/onboarding/commit",
                json={**preview_payload, "expected_preview_digest": "wrong-digest"},
                headers={"Idempotency-Key": "idem-http-bad"},
            )
            assert bad_resp.status_code in {400, 409, 422}

            commit_resp = client.post(
                "/api/v1/portfolio/accounts/onboarding/commit",
                json={**preview_payload, "expected_preview_digest": digest},
                headers={"Idempotency-Key": "idem-http-1"},
            )
            assert commit_resp.status_code == 201, commit_resp.text
            assert commit_resp.json()["data"]["replayed"] is False

            replay_resp = client.post(
                "/api/v1/portfolio/accounts/onboarding/commit",
                json={**preview_payload, "expected_preview_digest": digest},
                headers={"Idempotency-Key": "idem-http-1"},
            )
            assert replay_resp.status_code in {200, 201}, replay_resp.text
            assert replay_resp.json()["data"]["replayed"] is True

            with patch(
                "ditto_application.queries.published_valuation._load_quote_rows",
                return_value={},
            ):
                perf_missing = client.get(
                    "/api/v1/portfolio/accounts/manual-http-day0/performance-summary",
                    params={"end_date": "2026-12-16", "phase": "POST_CLOSE"},
                )
            assert perf_missing.status_code == 200, perf_missing.text
            assert perf_missing.json()["data"]["conservation"]["is_reconciled"] is False
            assert perf_missing.json()["data"]["cash_reconciled"] is True

            with patch(
                "ditto_application.queries.published_valuation._load_quote_rows",
                return_value={
                    1: (
                        CloseQuoteRow(
                            trade_date=date(2026, 12, 15),
                            close=Decimal("10.00"),
                            suspended=False,
                        ),
                        CloseQuoteRow(
                            trade_date=date(2026, 12, 16),
                            close=Decimal("10.00"),
                            suspended=False,
                        ),
                    )
                },
            ):
                perf_resp = client.get(
                    "/api/v1/portfolio/accounts/manual-http-day0/performance-summary",
                    params={"end_date": "2026-12-16", "phase": "POST_CLOSE"},
                )
            assert perf_resp.status_code == 200, perf_resp.text
            cons = perf_resp.json()["data"]["conservation"]
            assert "discrepancy_sources" in cons
            assert cons["is_reconciled"] is True

            # Empty 0-cash/0-lot account collision with distinct key must fail closed
            empty_p = client.post(
                "/api/v1/portfolio/accounts/onboarding/preview",
                json={
                    "account_id": "manual-empty-collision",
                    "name": "Empty1",
                    "currency": "CNY",
                    "cutoff_date": "2026-12-15",
                    "opening_cash": "0",
                    "lots": [],
                },
            ).json()["data"]["preview_digest"]
            c1 = client.post(
                "/api/v1/portfolio/accounts/onboarding/commit",
                json={
                    "account_id": "manual-empty-collision",
                    "name": "Empty1",
                    "currency": "CNY",
                    "cutoff_date": "2026-12-15",
                    "opening_cash": "0",
                    "lots": [],
                    "expected_preview_digest": empty_p,
                },
                headers={"Idempotency-Key": "idem-empty-1"},
            )
            assert c1.status_code == 201
            c2 = client.post(
                "/api/v1/portfolio/accounts/onboarding/commit",
                json={
                    "account_id": "manual-empty-collision",
                    "name": "Empty1",
                    "currency": "CNY",
                    "cutoff_date": "2026-12-15",
                    "opening_cash": "0",
                    "lots": [],
                    "expected_preview_digest": empty_p,
                },
                headers={"Idempotency-Key": "idem-empty-2"},
            )
            assert c2.status_code == 409

            # holding_tier_as_of_date > cutoff_date; invalid account row_index is None
            bad_prev = client.post(
                "/api/v1/portfolio/accounts/onboarding/preview",
                json={
                    "account_id": "ALL_MANUAL",
                    "name": "X",
                    "currency": "CNY",
                    "cutoff_date": "bad-date",
                    "opening_cash": "-1",
                    "lots": [
                        {
                            "row_index": 0,
                            "ticker": "600519.SH",
                            "shares": "100",
                            "unit_cost": "10.00",
                            "holding_tier_as_of_date": "2026-12-20",
                        }
                    ],
                },
            ).json()["data"]
            assert bad_prev["can_commit"] is False
            assert any(
                e["row_index"] is None and e["field"] == "account_id"
                for e in bad_prev["errors"]
            )
            assert not any(e["field"] == "acquired_date" for e in bad_prev["errors"])

            tier_prev = client.post(
                "/api/v1/portfolio/accounts/onboarding/preview",
                json={
                    "account_id": "manual-tier-bad",
                    "name": "TierBad",
                    "currency": "CNY",
                    "cutoff_date": "2026-12-15",
                    "opening_cash": "0",
                    "lots": [
                        {
                            "row_index": 0,
                            "ticker": "600519.SH",
                            "shares": "100",
                            "unit_cost": "10.00",
                            "holding_tier_as_of_date": "2026-12-20",
                        }
                    ],
                },
            ).json()["data"]
            assert any(
                e["field"] == "holding_tier_as_of_date" for e in tier_prev["errors"]
            )
    finally:
        pool.close()


def test_onboarding_price_lookup_pit_resolution_and_missing_fallback() -> None:
    """Cover OnboardingPriceLookup provider with present, empty, and missing data."""
    import polars as pl
    from ditto_application.providers.portfolio import AppPortfolioQueryProvider

    class _FakeLake:
        def __init__(self, frames: dict[str, pl.DataFrame]) -> None:
            self._frames = frames

        def query(self, ds: str, **_kw: object) -> pl.DataFrame:
            if ds not in self._frames:
                raise FileNotFoundError(ds)
            return self._frames[ds]

    prov = AppPortfolioQueryProvider()
    hit_lookup = prov.onboarding_price_lookup(
        cast(
            Any,
            _FakeLake(
                {
                    "eq_bar_daily": pl.DataFrame(
                        {
                            "trade_date": [date(2026, 12, 14), date(2026, 12, 15)],
                            "close": [9.5, 10.25],
                        }
                    )
                }
            ),
        )
    )
    assert hit_lookup(1, date(2026, 12, 15)) == Decimal("10.25")

    empty_df = pl.DataFrame({"trade_date": [], "close": []})
    empty_lookup = prov.onboarding_price_lookup(
        cast(Any, _FakeLake({"eq_bar_daily": empty_df}))
    )
    assert empty_lookup(1, date(2026, 12, 15)) is None

    null_lookup = prov.onboarding_price_lookup(
        cast(
            Any,
            _FakeLake(
                {
                    "eq_bar_daily": pl.DataFrame(
                        {"trade_date": [date(2026, 12, 15)], "close": [None]}
                    )
                }
            ),
        )
    )
    assert null_lookup(1, date(2026, 12, 15)) is None


def _assert_mixed_fifo_sell_emits_verified_tax(client: TestClient) -> None:
    """Mixed FIFO sell: exempt tier_only(gt_1y) + verified BUY must emit 40.00."""
    mix_lots = [
        {
            "row_index": 1,
            "ticker": "600519.SH",
            "shares": "100",
            "unit_cost": "9.00",
            "holding_period_tier": "gt_1y",
            "dividend_basis_status": "tier_only",
        }
    ]
    mix_prev = client.post(
        "/api/v1/portfolio/accounts/onboarding/preview",
        json={
            "account_id": "manual-mix",
            "name": "MixedLots",
            "currency": "CNY",
            "cutoff_date": "2026-11-10",
            "opening_cash": "10000.00",
            "lots": mix_lots,
        },
    ).json()["data"]
    assert mix_prev["can_commit"] is True
    assert (
        client.post(
            "/api/v1/portfolio/accounts/onboarding/commit",
            json={
                "account_id": "manual-mix",
                "name": "MixedLots",
                "currency": "CNY",
                "cutoff_date": "2026-11-10",
                "opening_cash": "10000.00",
                "lots": mix_lots,
                "expected_preview_digest": mix_prev["preview_digest"],
            },
            headers={"Idempotency-Key": "idem-mix-onboard"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/v1/portfolio/accounts/manual-mix/events",
            json={
                "event_type": "buy",
                "trade_date": "2026-11-20",
                "settlement_date": "2026-11-23",
                "actor": "tester",
                "instrument_id": 101,
                "quantity": "200",
                "price": "9.50",
                "gross_amount": "1900.00",
            },
            headers={"Idempotency-Key": "idem-mix-buy"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/v1/portfolio/accounts/manual-mix/events",
            json={
                "event_type": "sell",
                "trade_date": "2026-12-10",
                "settlement_date": "2026-12-10",
                "actor": "tester",
                "instrument_id": 101,
                "quantity": "300",
                "price": "10.00",
                "gross_amount": "3000.00",
            },
            headers={"Idempotency-Key": "idem-mix-sell"},
        ).status_code
        == 201
    )
    r_mix_ca = client.get(
        "/api/v1/portfolio/accounts/manual-mix/pending-corporate-actions",
        params={"as_of_date": "2026-12-10"},
    )
    assert r_mix_ca.status_code == 200, r_mix_ca.text
    mix_tax = [
        it
        for it in r_mix_ca.json()["data"]["items"]
        if it["action_kind"] == "dividend_tax_withholding"
    ]
    assert len(mix_tax) == 1
    assert Decimal(mix_tax[0]["suggested_gross_amount"]) == Decimal("40.00")


def test_f1_e2_onboarding_tax_basis_validation_and_unverified_manual_verify_alert(
    tmp_path: Path,
) -> None:
    """E2: verified basis completeness & unverified sell manual-verify audit alert."""
    import polars as pl
    from ditto_data.reference.store import ReferenceStore
    from ditto_kernel.reference import InstrumentMasterRow
    from ditto_portfolio.account_projection import AccountLedgerRebuilder

    state_root = tmp_path / "state-e2"
    ref_store = ReferenceStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
                par_value=1.0,
            ),
            InstrumentMasterRow(
                instrument_id=202,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board="etf",
                list_date=date(2012, 5, 28),
                par_value=1.0,
            ),
        ]
    )

    div_df = pl.DataFrame(
        {
            "instrument_id": [101],
            "ex_date": [date(2026, 12, 5)],
            "ann_date": [date(2026, 12, 1)],
            "available_date": [date(2026, 12, 2)],
            "stage": ["实施"],
            "cash_div_per_share_pretax": [1.0],
            "bonus_share_ratio": [0.0],
            "transfer_share_ratio": [0.0],
            "is_cancelled": [False],
        }
    )
    etf_div_df = pl.DataFrame(
        {
            "instrument_id": [202],
            "ex_date": [date(2026, 12, 5)],
            "ann_date": [date(2026, 12, 1)],
            "available_date": [date(2026, 12, 2)],
            "stage": ["实施"],
            "cash_div_per_unit": [0.05],
            "is_cancelled": [False],
        }
    )
    empty_df = pl.DataFrame(
        schema={"instrument_id": pl.Int64, "trade_date": pl.Date, "close": pl.Float64}
    )

    class _FakeE2Lake:
        def latest_generation_id(self) -> int:
            return 1

        def query(self, ds: str, **_kw: object) -> pl.DataFrame:
            if ds == "corp_dividend_events":
                return div_df
            if ds == "etf_dividend_events":
                return etf_div_df
            return empty_df

        def query_active_events(self, ds: str, **_kw: object) -> pl.DataFrame:
            return self.query(ds, **_kw)

    db_path = tmp_path / "workstation-e2.sqlite"
    pool, journal = _open_journal(db_path)
    symbol_map = {"600519.SH": 101, "510300.SH": 202}
    handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
        symbol_resolver=lambda sym, _dt: symbol_map.get(sym),
    )
    trust_query = AccountTrustQueryService(
        journal=journal,
        lake_query=cast(Any, _FakeE2Lake()),
        reference_store=ref_store,
        rebuilder=AccountLedgerRebuilder(),
    )
    ledger_query = AccountLedgerQuery(journal=journal)

    class _E2Provider(Provider):
        scope = Scope.APP

        @provide
        def manual_handler(self) -> ManualAccountCommandHandler:
            return handler

        @provide
        def ledger_query_dep(self) -> AccountLedgerQuery:
            return ledger_query

        @provide
        def trust_query_dep(self) -> AccountTrustQueryService:
            return trust_query

    app = create_openapi_app(include_debug=False)
    container = make_async_container(_E2Provider())
    setup_dishka(container, app)
    client = TestClient(app)

    try:
        # 1. verified without acquired_date or cum_taxable_div_per_share must fail
        # preview & commit (0 writes)
        r_bad_verified = client.post(
            "/api/v1/portfolio/accounts/onboarding/preview",
            json={
                "account_id": "manual-bad-ver",
                "name": "BadVerified",
                "currency": "CNY",
                "cutoff_date": "2026-11-30",
                "opening_cash": "0",
                "lots": [
                    {
                        "row_index": 1,
                        "ticker": "600519.SH",
                        "shares": "200",
                        "unit_cost": "9.50",
                        "dividend_basis_status": "verified",
                    }
                ],
            },
        )
        assert r_bad_verified.status_code == 200, r_bad_verified.text
        bv = r_bad_verified.json()["data"]
        assert bv["can_commit"] is False
        fields = {e["field"] for e in bv["errors"]}
        assert "acquired_date" in fields
        assert "cum_taxable_div_per_share" in fields

        r_bad_commit = client.post(
            "/api/v1/portfolio/accounts/onboarding/commit",
            json={
                "account_id": "manual-bad-ver",
                "name": "BadVerified",
                "currency": "CNY",
                "cutoff_date": "2026-11-30",
                "opening_cash": "0",
                "lots": [
                    {
                        "row_index": 1,
                        "ticker": "600519.SH",
                        "shares": "200",
                        "unit_cost": "9.50",
                        "dividend_basis_status": "verified",
                    }
                ],
                "expected_preview_digest": bv["preview_digest"],
            },
            headers={"Idempotency-Key": "idem-bad-ver"},
        )
        assert r_bad_commit.status_code == 422, r_bad_commit.text
        assert journal.get_account("manual-bad-ver") is None

        # 2. tier_only requires holding_period_tier and defaults tier date to cutoff
        r_bad_tier = client.post(
            "/api/v1/portfolio/accounts/onboarding/preview",
            json={
                "account_id": "manual-bad-tier",
                "name": "BadTier",
                "currency": "CNY",
                "cutoff_date": "2026-11-30",
                "opening_cash": "0",
                "lots": [
                    {
                        "row_index": 1,
                        "ticker": "600519.SH",
                        "shares": "200",
                        "unit_cost": "9.50",
                        "dividend_basis_status": "tier_only",
                    }
                ],
            },
        ).json()["data"]
        assert r_bad_tier["can_commit"] is False
        assert any(e["field"] == "holding_period_tier" for e in r_bad_tier["errors"])

        r_ok_tier = client.post(
            "/api/v1/portfolio/accounts/onboarding/preview",
            json={
                "account_id": "manual-ok-tier",
                "name": "OkTier",
                "currency": "CNY",
                "cutoff_date": "2026-11-30",
                "opening_cash": "0",
                "lots": [
                    {
                        "row_index": 1,
                        "ticker": "600519.SH",
                        "shares": "200",
                        "unit_cost": "9.50",
                        "holding_period_tier": "gt_1m_lte_1y",
                        "dividend_basis_status": "tier_only",
                    }
                ],
            },
        ).json()["data"]
        assert r_ok_tier["can_commit"] is True
        assert r_ok_tier["lots"][0]["holding_tier_as_of_date"] == "2026-11-30"
        assert r_ok_tier["lots"][0]["acquired_date"] is None

        # 3. Main example: verified with cum_taxable_div_per_share=0 -> 40.00 tax card
        ver_lot = {
            "row_index": 1,
            "ticker": "600519.SH",
            "shares": "200",
            "unit_cost": "9.50",
            "acquired_date": "2026-11-20",
            "cum_taxable_div_per_share": "0",
            "dividend_basis_status": "verified",
        }
        ver_prev = client.post(
            "/api/v1/portfolio/accounts/onboarding/preview",
            json={
                "account_id": "manual-ver-ok",
                "name": "VerifiedOk",
                "currency": "CNY",
                "cutoff_date": "2026-11-30",
                "opening_cash": "1000.00",
                "lots": [ver_lot],
            },
        ).json()["data"]
        assert ver_prev["can_commit"] is True
        assert (
            client.post(
                "/api/v1/portfolio/accounts/onboarding/commit",
                json={
                    "account_id": "manual-ver-ok",
                    "name": "VerifiedOk",
                    "currency": "CNY",
                    "cutoff_date": "2026-11-30",
                    "opening_cash": "1000.00",
                    "lots": [ver_lot],
                    "expected_preview_digest": ver_prev["preview_digest"],
                },
                headers={"Idempotency-Key": "idem-ver-ok"},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/portfolio/accounts/manual-ver-ok/events",
                json={
                    "event_type": "sell",
                    "trade_date": "2026-12-10",
                    "settlement_date": "2026-12-10",
                    "actor": "tester",
                    "instrument_id": 101,
                    "quantity": "200",
                    "price": "10.00",
                    "gross_amount": "2000.00",
                },
                headers={"Idempotency-Key": "idem-ver-sell"},
            ).status_code
            == 201
        )
        r_ver_ca = client.get(
            "/api/v1/portfolio/accounts/manual-ver-ok/pending-corporate-actions",
            params={"as_of_date": "2026-12-10"},
        )
        assert r_ver_ca.status_code == 200, r_ver_ca.text
        ver_tax = [
            it
            for it in r_ver_ca.json()["data"]["items"]
            if it["action_kind"] == "dividend_tax_withholding"
        ]
        assert len(ver_tax) == 1
        assert Decimal(ver_tax[0]["suggested_gross_amount"]) == Decimal("40.00")

        # 4. Adjacent boundary: unknown basis stock + ETF (exempt) onboarded together
        unk_lots = [
            {
                "row_index": 1,
                "ticker": "600519.SH",
                "shares": "200",
                "unit_cost": "9.50",
                "acquired_date": "2026-11-20",
                "dividend_basis_status": "unknown",
            },
            {
                "row_index": 2,
                "ticker": "510300.SH",
                "shares": "500",
                "unit_cost": "4.00",
                "acquired_date": "2026-11-20",
                "dividend_basis_status": "unknown",
            },
        ]
        unk_prev = client.post(
            "/api/v1/portfolio/accounts/onboarding/preview",
            json={
                "account_id": "manual-unk",
                "name": "UnknownBasis",
                "currency": "CNY",
                "cutoff_date": "2026-11-30",
                "opening_cash": "1000.00",
                "lots": unk_lots,
            },
        ).json()["data"]
        assert unk_prev["can_commit"] is True
        assert (
            client.post(
                "/api/v1/portfolio/accounts/onboarding/commit",
                json={
                    "account_id": "manual-unk",
                    "name": "UnknownBasis",
                    "currency": "CNY",
                    "cutoff_date": "2026-11-30",
                    "opening_cash": "1000.00",
                    "lots": unk_lots,
                    "expected_preview_digest": unk_prev["preview_digest"],
                },
                headers={"Idempotency-Key": "idem-unk"},
            ).status_code
            == 201
        )
        for idem_s, iid, qty, px in (
            ("idem-unk-sell-stk", 101, "200", "10.00"),
            ("idem-unk-sell-etf", 202, "500", "4.10"),
        ):
            assert (
                client.post(
                    "/api/v1/portfolio/accounts/manual-unk/events",
                    json={
                        "event_type": "sell",
                        "trade_date": "2026-12-10",
                        "settlement_date": "2026-12-10",
                        "actor": "tester",
                        "instrument_id": iid,
                        "quantity": qty,
                        "price": px,
                    },
                    headers={"Idempotency-Key": idem_s},
                ).status_code
                == 201
            )
        r_unk_ca = client.get(
            "/api/v1/portfolio/accounts/manual-unk/pending-corporate-actions",
            params={"as_of_date": "2026-12-10"},
        )
        assert r_unk_ca.status_code == 200, r_unk_ca.text
        unk_items = r_unk_ca.json()["data"]["items"]
        # ETF must NEVER trigger dividend tax manual verify
        assert not any(
            it["instrument_id"] == 202 and "dividend_tax" in it["action_kind"]
            for it in unk_items
        )
        manual_verify_items = [
            it for it in unk_items if it["action_kind"] == "dividend_tax_manual_verify"
        ]
        assert len(manual_verify_items) == 1
        mv_item = manual_verify_items[0]
        assert "红利税基未核实" in mv_item["explanation"]
        assert "系统不自动猜算 0 元" in mv_item["explanation"]
        assert mv_item["suggested_gross_amount"] == "0" or Decimal(
            mv_item["suggested_gross_amount"]
        ) == Decimal("0")

        # Close out manual-verify item with 0.00 confirmed actual withheld tax
        r_close_zero = client.post(
            "/api/v1/portfolio/accounts/manual-unk/events",
            json={
                "event_type": "tax",
                "trade_date": "2026-12-10",
                "settlement_date": "2026-12-10",
                "actor": "tester",
                "instrument_id": 101,
                "gross_amount": "0.00",
                "note": "核对交割单确认实扣 0 元",
            },
            headers={"Idempotency-Key": mv_item["idempotency_key"]},
        )
        assert r_close_zero.status_code == 201, r_close_zero.text
        r_unk_ca_after = client.get(
            "/api/v1/portfolio/accounts/manual-unk/pending-corporate-actions",
            params={"as_of_date": "2026-12-10"},
        )
        assert not any(
            it["action_kind"] == "dividend_tax_manual_verify"
            for it in r_unk_ca_after.json()["data"]["items"]
        )
        perf_unk = client.get(
            "/api/v1/portfolio/accounts/manual-unk/performance-summary",
            params={"start_date": "2026-11-30", "end_date": "2026-12-10"},
        )
        assert perf_unk.status_code == 200, perf_unk.text
        assert perf_unk.json()["data"]["conservation"]["is_reconciled"] is True

        _assert_mixed_fifo_sell_emits_verified_tax(client)
    finally:
        pool.close_all()


def test_f1_e2_unverified_exposure_matrix_and_mixed_floor_tax(
    tmp_path: Path,
) -> None:
    """Cover exact >1y exemption, statutory-div fallback loop, and mixed floor tax."""
    from ditto_application.queries.dividend_actions import (
        _build_unverified_tax_manual_verify_item,
        _unverified_lot_has_dividend_exposure,
    )
    from ditto_portfolio.account_ledger import AccountDefinition, AccountKind
    from ditto_portfolio.accounting.dividend_tax import (
        PositionLot,
        StatutoryDividendEvent,
        compute_fifo_sell_dividend_tax,
    )

    sell_dt = date(2026, 12, 10)
    # 1. Exact acquired_date > 1y -> exempt (False)
    old_lot = PositionLot(
        lot_id="l-old",
        instrument_id=101,
        ticker="600519.SH",
        acquired_date=date(2024, 1, 1),
        shares=Decimal("100"),
        total_cost_cny=Decimal("900.00"),
        acquired_date_exact=True,
        dividend_basis_status="unknown",
        cum_taxable_div_per_share=Decimal("1.00"),
    )
    assert not _unverified_lot_has_dividend_exposure(
        lot=old_lot, sell_dt=sell_dt, iid_divs=()
    )

    # 2. Statutory dividend fallback loop when cum_taxable_div_per_share == 0
    zero_exact_lot = PositionLot(
        lot_id="l-exact",
        instrument_id=101,
        ticker="600519.SH",
        acquired_date=date(2026, 11, 1),
        shares=Decimal("100"),
        total_cost_cny=Decimal("900.00"),
        acquired_date_exact=True,
        dividend_basis_status="unknown",
        cum_taxable_div_per_share=Decimal("0"),
    )
    zero_tier_lot = PositionLot(
        lot_id="l-tier",
        instrument_id=101,
        ticker="600519.SH",
        acquired_date=date(2026, 11, 1),
        shares=Decimal("100"),
        total_cost_cny=Decimal("900.00"),
        acquired_date_exact=False,
        holding_period_tier="gt_1m_lte_1y",
        dividend_basis_status="tier_only",
        cum_taxable_div_per_share=Decimal("0"),
    )
    ignored_divs = (
        StatutoryDividendEvent(
            instrument_id=101,
            asset_class="stock",
            ex_date=date(2026, 12, 20),  # future > sell_dt
            cash_div_per_share_pretax=Decimal("1.00"),
        ),
        StatutoryDividendEvent(
            instrument_id=101,
            asset_class="stock",
            ex_date=date(2026, 11, 15),  # zero taxable amount
            cash_div_per_share_pretax=Decimal("0"),
        ),
        StatutoryDividendEvent(
            instrument_id=101,
            asset_class="stock",
            ex_date=date(2024, 6, 1),  # before exact acquired_date & > 1y
            cash_div_per_share_pretax=Decimal("0.80"),
        ),
    )
    assert not _unverified_lot_has_dividend_exposure(
        lot=zero_exact_lot, sell_dt=sell_dt, iid_divs=ignored_divs
    )
    in_window_div = (
        StatutoryDividendEvent(
            instrument_id=101,
            asset_class="stock",
            ex_date=date(2026, 11, 15),
            cash_div_per_share_pretax=Decimal("0.50"),
        ),
    )
    assert _unverified_lot_has_dividend_exposure(
        lot=zero_exact_lot, sell_dt=sell_dt, iid_divs=in_window_div
    )
    assert _unverified_lot_has_dividend_exposure(
        lot=zero_tier_lot, sell_dt=sell_dt, iid_divs=in_window_div
    )
    assert not _unverified_lot_has_dividend_exposure(
        lot=zero_tier_lot, sell_dt=sell_dt, iid_divs=ignored_divs
    )

    # 3. Mixed exposed unverified lot + verified taxable lot emits floor tax note
    verified_lot = PositionLot(
        lot_id="l-ver",
        instrument_id=101,
        ticker="600519.SH",
        acquired_date=date(2026, 11, 20),
        shares=Decimal("200"),
        total_cost_cny=Decimal("1900.00"),
        acquired_date_exact=True,
        dividend_basis_status="verified",
        cum_taxable_div_per_share=Decimal("1.00"),
    )
    exposed_tier_lot = PositionLot(
        lot_id="l-exp",
        instrument_id=101,
        ticker="600519.SH",
        acquired_date=date(2026, 11, 20),
        shares=Decimal("100"),
        total_cost_cny=Decimal("900.00"),
        acquired_date_exact=False,
        holding_period_tier="le_1m",
        dividend_basis_status="tier_only",
        cum_taxable_div_per_share=Decimal("1.00"),
    )
    tax_res = compute_fifo_sell_dividend_tax(
        (exposed_tier_lot, verified_lot),
        instrument_id=101,
        asset_class="stock",
        shares_to_sell=Decimal("300"),
        sell_date=sell_dt,
    )
    acct = AccountDefinition(
        account_id="m-floor",
        kind=AccountKind.MANUAL,
        name="Floor",
        currency="CNY",
        opened_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    sell_ev = AccountEvent(
        event_id="ev-s1",
        account_id="m-floor",
        account_kind=AccountKind.MANUAL,
        event_type=AccountEventType.SELL,
        trade_date=sell_dt.isoformat(),
        settlement_date=sell_dt.isoformat(),
        recorded_at=datetime(2026, 12, 10, tzinfo=UTC),
        idempotency_key="idem-s1",
        actor="tester",
        source=AccountEventSource.MANUAL_ENTRY,
        instrument_id=InstrumentId(101),
        ticker="600519.SH",
        currency="CNY",
        quantity=Decimal("300"),
        price=Decimal("10.00"),
        gross_amount=Decimal("3000.00"),
        fees=Decimal("0.00"),
        tax=Decimal("0.00"),
        net_cash=Decimal("3000.00"),
        note="",
        attachment_refs=(),
        external_reference=None,
        reverses_event_id=None,
        corrects_event_id=None,
        replacement_event_type=None,
        event_hash="0" * 64,
    )
    mv = _build_unverified_tax_manual_verify_item(
        acct=acct,
        ev=sell_ev,
        iid=101,
        ticker="600519.SH",
        name="贵州茅台",
        sell_dt=sell_dt,
        idem="manual-ca:divtax:m-floor:101:2026-12-10:ev-s1",
        tax_res=tax_res,
        iid_divs=in_window_div,
    )
    assert mv is not None
    assert mv.suggested_gross_amount == Decimal("40.00")
    assert "已核实批次保底应补税额 40.00 元" in mv.explanation
