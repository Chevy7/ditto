"""Focused regression tests for PR-Fix-1 audit fixes across N1, N2, N3, N4 & D2-D5."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import polars as pl
import pytest
from ditto_analysis.research.backtest_divergence import (
    NavPointInput,
    TradeCostInput,
)
from ditto_analysis.research.blind_replay import BlindReplayBar
from ditto_analysis.review_cockpit.alpha_waterfall import (
    DataRevisionLogInput,
    DriftDailyNavInput,
    DriftTradeFill,
    LiveBacktestDriftInput,
    compute_live_backtest_drift,
)
from ditto_analysis.storage.sqlite.research import SqliteResearchWorkspaceStore
from ditto_application.commands.account_ledger import (
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
)
from ditto_application.commands.signal_plans import ManualAccountCommandLedgerAdapter
from ditto_application.exceptions import AppCommandError
from ditto_application.processes.execution.portfolio_netting import (
    carry_forward_signal_package,
    is_strategy_rebalance_due,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    Wave2AutomationStores,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)
from ditto_application.processes.markets.calendar_workspace import (
    CreateCalendarCustomEventCommand,
    MarketsCalendarService,
)
from ditto_application.processes.portfolio.record_account_review import (
    RecordAccountPeriodReview,
    RecordAccountPeriodReviewRequest,
)
from ditto_application.processes.portfolio.signal_plans import (
    BookConfirmedLegCommand,
    ConfirmLegCommand,
    SignalExecutionPlanService,
)
from ditto_application.processes.research.workspace import (
    CreateBlindReplaySessionCommand,
    ResearchWorkspaceService,
    StepBlindReplayCommand,
)
from ditto_application.processes.strategy.service import (
    BacktestServiceOptions,
    StrategyRuntimeDeps,
    StrategyService,
)
from ditto_application.queries.backtest_divergence import (
    BacktestDivergenceQueryService,
)
from ditto_application.queries.intraday.alert_evaluators import (
    _latest_planned_stops,
)
from ditto_application.queries.intraday.tca_query import IntradayTcaQueryService
from ditto_application.queries.live_backtest_drift import _overlaps_window
from ditto_data.catalog.lake_catalog_store import (
    HistoricalDriftRow,
    LakeCatalogStore,
)
from ditto_data.reference.store import ReferenceStore
from ditto_execution.contracts import SignalExecutionPlanRecord
from ditto_execution.paper.session import PaperAutoFollowBinding
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.signal_vetoes import SignalVetoInput
from ditto_execution.statements import parse_statement
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.market_workspace import SqliteMarketWorkspaceStore
from ditto_execution.storage.sqlite.schema import EXECUTION_DDL
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_execution.storage.sqlite.signal_vetoes import SQLiteSignalVetoStore
from ditto_features.risk_estimation.cne6_lite import (
    CNE6LiteConfig,
    estimate_cne6_lite_model,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_portfolio.strategy_portfolio_netting import net_strategy_targets
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaRankingBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteStrategySpecStore,
)


def _make_trading_pool(tmp_path: Path) -> SQLitePool:
    pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    client = SQLiteClient(pool)
    client.executescript(EXECUTION_DDL)
    client.commit()
    SQLiteStrategySpecStore(pool).init_schema()
    return pool


def test_n1_strategy_activation_rolls_back_on_paper_failure_and_archive_unbinds(
    tmp_path: Path,
) -> None:
    """N1-1 & N1-2: Activation rollback on Paper error; archive disables auto-follow."""
    pool = _make_trading_pool(tmp_path)
    try:
        strategy_store = SQLiteStrategySpecStore(pool)
        paper_store = SqlitePaperSessionStore(SQLiteClient(pool), ensure_schema=False)
        journal = SqliteAccountEventJournal(SQLiteClient(pool), ensure_schema=False)
        now = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)

        v1 = StrategySpec(
            strategy_id="strat-rollback",
            version=1,
            name="Rollback Strat v1",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
            state="active",
            created_at=now,
            updated_at=now,
        )
        v2 = StrategySpec(
            strategy_id="strat-rollback",
            version=2,
            name="Rollback Strat v2",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_10d)"),
            state="draft",
            created_at=now,
            updated_at=now,
        )
        strategy_store.save(v1)
        strategy_store.save(v2)

        bad_journal = MagicMock()
        bad_journal.get_account.return_value = None
        bad_journal.create_account.side_effect = RuntimeError("disk full")
        svc_fail = StrategyService(
            store=strategy_store,
            dual_speed=MagicMock(),
            runtime=StrategyRuntimeDeps(
                lake_market=MagicMock(),
                backtest_services=BacktestServiceOptions(),
                paper_store=paper_store,
                account_journal=bad_journal,
            ),
            clock_fn=lambda: now,
        )
        with pytest.raises(RuntimeError, match="disk full"):
            svc_fail.activate_with_binding(
                "strat-rollback",
                auto_follow_paper=True,
                paper_binding_mode="auto_create_dedicated",
                initial_cash=500_000.0,
            )

        # N1-1: v1 must remain active and v2 must be restored to draft.
        v1_after = strategy_store.get_version("strat-rollback", 1)
        v2_after = strategy_store.get_version("strat-rollback", 2)
        assert v1_after is not None
        assert v1_after.state == "active"
        assert v2_after is not None
        assert v2_after.state == "draft"

        # N1-2: Real activation binds Paper account; archive disables auto-follow.
        svc_ok = StrategyService(
            store=strategy_store,
            dual_speed=MagicMock(),
            runtime=StrategyRuntimeDeps(
                lake_market=MagicMock(),
                backtest_services=BacktestServiceOptions(),
                paper_store=paper_store,
                account_journal=journal,
            ),
            clock_fn=lambda: now,
        )
        res = svc_ok.activate_with_binding(
            "strat-rollback",
            auto_follow_paper=True,
            paper_binding_mode="auto_create_dedicated",
            initial_cash=500_000.0,
        )
        assert res.paper_binding is not None
        paper_acct_id = res.paper_binding.account_id
        binding_before = paper_store.get_auto_follow_binding(paper_acct_id)
        assert binding_before is not None
        assert binding_before.auto_follow is True

        svc_ok.archive("strat-rollback")
        binding_after = paper_store.get_auto_follow_binding(paper_acct_id)
        assert binding_after is not None
        assert binding_after.auto_follow is False
    finally:
        pool.close_all()


def test_n2_historical_trade_executed_at_rejects_off_hours_but_allows_deposit(
    tmp_path: Path,
) -> None:
    """D5/N2: Historical BUY/SELL reject off-hours; bank DEPOSIT at 09:00 succeeds."""
    pool = _make_trading_pool(tmp_path)
    try:
        journal = SqliteAccountEventJournal(SQLiteClient(pool), ensure_schema=False)
        CreateAccountHandler(journal=journal).handle(
            CreateAccountCommand.manual(
                account_id="manual-hours",
                name="Hours Check",
                opened_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        handler = ManualAccountCommandHandler(
            journal=journal,
            clock=lambda: datetime(2026, 6, 10, 8, 0, tzinfo=UTC),
        )
        handler.record(
            RecordManualEventCommand(
                account_id="manual-hours",
                event=ManualEventInput(
                    event_type=AccountEventType.DEPOSIT,
                    trade_date="2026-06-03",
                    settlement_date="2026-06-03",
                    idempotency_key="dep-1",
                    actor="user:chevy",
                    gross_amount=Decimal("100000"),
                    executed_at="09:00:00",
                ),
            )
        )
        with pytest.raises(AppCommandError, match="09:15:00-15:00:00 CST"):
            handler.record(
                RecordManualEventCommand(
                    account_id="manual-hours",
                    event=ManualEventInput(
                        event_type=AccountEventType.BUY,
                        trade_date="2026-06-04",
                        settlement_date="2026-06-05",
                        idempotency_key="buy-off-hours",
                        actor="user:chevy",
                        instrument_id=InstrumentId(600519),
                        quantity=Decimal("100"),
                        price=Decimal("100"),
                        executed_at="08:30:00",
                    ),
                )
            )
        receipt = handler.record(
            RecordManualEventCommand(
                account_id="manual-hours",
                event=ManualEventInput(
                    event_type=AccountEventType.BUY,
                    trade_date="2026-06-04",
                    settlement_date="2026-06-05",
                    idempotency_key="buy-in-hours",
                    actor="user:chevy",
                    instrument_id=InstrumentId(600519),
                    quantity=Decimal("100"),
                    price=Decimal("100"),
                    executed_at="09:35:00",
                ),
            )
        )
        assert receipt.event is not None
        assert receipt.event.executed_at == "09:35:00"
    finally:
        pool.close_all()


def test_n2_tca_fifo_outcomes_and_roundtrip_planned_stop_reset(
    tmp_path: Path,
) -> None:
    """N2-4 & D5: FIFO closed lots populate win_rate/expectancy_r; stop resets."""
    pool = _make_trading_pool(tmp_path)
    try:
        journal = SqliteAccountEventJournal(SQLiteClient(pool), ensure_schema=False)
        CreateAccountHandler(journal=journal).handle(
            CreateAccountCommand.manual(
                account_id="manual-tca",
                name="TCA Account",
                opened_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        handler = ManualAccountCommandHandler(
            journal=journal,
            clock=lambda: datetime(2026, 6, 15, 8, 0, tzinfo=UTC),
        )
        handler.record(
            RecordManualEventCommand(
                account_id="manual-tca",
                event=ManualEventInput.cash(
                    event_type="opening_cash",
                    trade_date="2026-06-01",
                    settlement_date="2026-06-01",
                    idempotency_key="open-1",
                    actor="user:chevy",
                    amount=Decimal("200000"),
                ),
            )
        )
        buy1 = handler.record(
            RecordManualEventCommand(
                account_id="manual-tca",
                event=ManualEventInput(
                    event_type=AccountEventType.BUY,
                    trade_date="2026-06-02",
                    settlement_date="2026-06-03",
                    idempotency_key="buy-1",
                    actor="user:chevy",
                    instrument_id=InstrumentId(600519),
                    quantity=Decimal("100"),
                    price=Decimal("100"),
                    executed_at="09:35:00",
                    planned_stop=Decimal("95"),
                ),
            )
        )
        sell1 = handler.record(
            RecordManualEventCommand(
                account_id="manual-tca",
                event=ManualEventInput(
                    event_type=AccountEventType.SELL,
                    trade_date="2026-06-03",
                    settlement_date="2026-06-04",
                    idempotency_key="sell-1",
                    actor="user:chevy",
                    instrument_id=InstrumentId(600519),
                    quantity=Decimal("100"),
                    price=Decimal("110"),
                    executed_at="14:30:00",
                ),
            )
        )
        handler.record(
            RecordManualEventCommand(
                account_id="manual-tca",
                event=ManualEventInput(
                    event_type=AccountEventType.BUY,
                    trade_date="2026-06-05",
                    settlement_date="2026-06-08",
                    idempotency_key="buy-2",
                    actor="user:chevy",
                    instrument_id=InstrumentId(600519),
                    quantity=Decimal("100"),
                    price=Decimal("120"),
                    executed_at="10:00:00",
                ),
            )
        )

        # Round-trip 1 stop (95) must NOT leak into round-trip 2!
        events = journal.list_events("manual-tca")
        assert _latest_planned_stops(events, {600519}) == {}

        tca_svc = IntradayTcaQueryService(
            account_journal=journal,
            bar_store=MagicMock(),
            tick_store=MagicMock(),
            reference_store=MagicMock(),
            lake_query=MagicMock(),
        )
        _, outcomes = tca_svc._collect_effective_trades_and_outcomes(
            account_id="manual-tca",
            start_date=date(2026, 6, 1),
            effective_end=date(2026, 6, 10),
            as_of_date=None,
            recorded_through=None,
        )
        assert sell1.event is not None
        assert buy1.event is not None
        sell_r, sell_win = outcomes[sell1.event.event_id]
        buy_r, buy_win = outcomes[buy1.event.event_id]
        assert sell_r is not None
        assert sell_r == pytest.approx(2.0, abs=0.05)
        assert sell_win is True
        assert buy_r is not None
        assert buy_r == pytest.approx(2.0, abs=0.05)
        assert buy_win is True
    finally:
        pool.close_all()


def test_n3_signal_plan_book_with_executed_at_and_unveto_clears_control_veto(
    tmp_path: Path,
) -> None:
    """N3-4 & N3-5: book accepts edited executed_at; unveto deletes signal_vetoes."""
    pool = _make_trading_pool(tmp_path)
    veto_store = SQLiteSignalVetoStore(tmp_path / "vetoes.sqlite")
    try:
        client = SQLiteClient(pool)
        plan_store = SqliteSignalExecutionPlanStore(client, ensure_schema=False)
        journal = SqliteAccountEventJournal(SQLiteClient(pool), ensure_schema=False)
        now = datetime(2026, 12, 16, 6, 0, tzinfo=UTC)
        CreateAccountHandler(journal=journal).handle(
            CreateAccountCommand.manual(
                account_id="manual-n3",
                name="N3 Account",
                opened_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        manual_cmd = ManualAccountCommandHandler(journal=journal, clock=lambda: now)
        manual_cmd.record(
            RecordManualEventCommand(
                account_id="manual-n3",
                event=ManualEventInput.cash(
                    event_type="opening_cash",
                    trade_date="2026-12-01",
                    settlement_date="2026-12-01",
                    idempotency_key="open-n3",
                    actor="user:chevy",
                    amount=Decimal("200000"),
                ),
            )
        )
        svc = SignalExecutionPlanService(
            store=plan_store,
            manual_ledger=ManualAccountCommandLedgerAdapter(
                manual_cmd,
                journal=journal,
            ),
            veto_store=veto_store,
            clock=lambda: now,
        )
        plan = SignalExecutionPlanRecord(
            plan_id="plan-n3-exec",
            account_id="manual-n3",
            signal_date="2026-12-15",
            basis_close_date="2026-12-15",
            earliest_executable_date="2026-12-16",
            instrument_id=600519,
            side="buy",
            planned_shares=100,
            plan_price=Decimal("100.00"),
            stop_price=Decimal("92.00"),
            target_price=Decimal("115.00"),
            risk_1r=Decimal("800.00"),
            plan_version=1,
            status="pending",
            confirmed_pending=None,
            legs=(),
            created_at=now,
            updated_at=now,
            signal_id="sig-1",
            strategy_id="strat-1",
        )
        plan_store.save_plan(plan)

        svc.confirm_leg(
            ConfirmLegCommand(
                plan_id="plan-n3-exec",
                shares=100,
                price=Decimal("100.50"),
                executed_at="09:40:00",
            )
        )
        booked = svc.book_confirmed_leg(
            BookConfirmedLegCommand(
                plan_id="plan-n3-exec",
                executed_at="10:15:00",
                actor="user:chevy",
            )
        )
        assert booked.booked_leg.executed_at == "10:15:00"
        assert booked.plan.status == "fully_booked"

        plan2 = SignalExecutionPlanRecord(
            plan_id="plan-n3-veto",
            account_id="manual-n3",
            signal_date="2026-12-15",
            basis_close_date="2026-12-15",
            earliest_executable_date="2026-12-16",
            instrument_id=600519,
            side="sell",
            planned_shares=100,
            plan_price=Decimal("102.00"),
            stop_price=None,
            target_price=None,
            risk_1r=None,
            plan_version=1,
            status="pending",
            confirmed_pending=None,
            legs=(),
            created_at=now,
            updated_at=now,
            signal_id="sig-1",
            strategy_id="strat-1",
        )
        plan_store.save_plan(plan2)
        svc.veto_plan("plan-n3-veto")
        veto_store.record_signal_veto(
            SignalVetoInput(
                signal_id="sig-1",
                strategy_id="strat-1",
                signal_date=date(2026, 12, 15),
                instrument_id=600519,
                ticker="600519.SH",
                direction="sell",
                signal_weight=0.0,
                reference_price=102.0,
                veto_reason_code="hold",
                veto_tags=(),
                note="hold",
                account_id="manual-n3",
            )
        )
        assert len(veto_store.list_signal_vetoes()) == 1
        restored = svc.unveto_plan("plan-n3-veto")
        assert restored.plan.status == "pending"
        assert veto_store.list_signal_vetoes() == []
    finally:
        pool.close_all()


def test_n3_calendar_aliases_skip_vetoed_plans_and_blind_replay_draft_step(
    tmp_path: Path,
) -> None:
    """N3-3 & N3-7: Calendar group aliases & skipping vetoed plans; draft_step_index."""
    pool = _make_trading_pool(tmp_path)
    reference_store = ReferenceStore(tmp_path)
    catalog_store = LakeCatalogStore(tmp_path)
    try:
        client = SQLiteClient(pool)
        market_store = SqliteMarketWorkspaceStore(client, ensure_schema=False)
        plan_store = SqliteSignalExecutionPlanStore(client, ensure_schema=False)
        research_store = SqliteResearchWorkspaceStore(client, ensure_schema=True)
        now = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)

        for pid, status in (("p-active", "pending"), ("p-vetoed", "vetoed")):
            plan_store.save_plan(
                SignalExecutionPlanRecord(
                    plan_id=pid,
                    account_id="manual-1",
                    signal_date="2026-12-15",
                    basis_close_date="2026-12-15",
                    earliest_executable_date="2026-12-16",
                    instrument_id=600519,
                    side="sell",
                    planned_shares=100,
                    plan_price=Decimal("100.0"),
                    stop_price=None,
                    target_price=None,
                    risk_1r=None,
                    plan_version=1,
                    status=status,
                    confirmed_pending=None,
                    legs=(),
                    created_at=now,
                    updated_at=now,
                )
            )
        journal_cal = SqliteAccountEventJournal(client, ensure_schema=False)
        lake_mock = MagicMock()
        lake_mock.query.return_value = pl.DataFrame()
        mkt_svc = MarketsCalendarService(
            lake_query=lake_mock,
            reference_store=reference_store,
            account_journal=journal_cal,
            plan_store=plan_store,
            market_store=market_store,
            clock_fn=lambda: now,
        )
        mkt_svc.create_custom_event(
            CreateCalendarCustomEventCommand(
                event_date="2026-12-16",
                title="贵州茅台卖出检查",
                category="personal",
                instrument_id=600519,
            )
        )
        cal = mkt_svc.get_calendar(
            start_date=date(2026, 12, 16),
            end_date=date(2026, 12, 16),
            categories=("personal",),
        )
        assert len(cal.events) == 1
        assert cal.events[0].plan_progress is not None
        assert cal.events[0].plan_progress.planned_shares == 100

        bars = tuple(
            BlindReplayBar(
                bar_index=i,
                timestamp=f"2026-01-{1 + (i % 28):02d} 09:{30 + (i % 25):02d}:00",
                open=100.0 + i,
                high=102.0 + i,
                low=99.0 + i,
                close=101.0 + i,
                volume=1000.0,
            )
            for i in range(15)
        )
        lake_mock.reference_store = reference_store
        res_svc = ResearchWorkspaceService(
            research_store=research_store,
            factor_lab=MagicMock(),
            lake_query=lake_mock,
            catalog_store=catalog_store,
            clock_fn=lambda: now,
        )
        detail = res_svc.create_blind_replay_session(
            CreateBlindReplaySessionCommand(
                account_id="manual-1",
                trade_ref="tr-1",
                instrument_id=600519,
                entry_bar_index=5,
                bars=bars,
            )
        )
        stepped = res_svc.step_blind_replay_session(
            detail.session_id,
            StepBlindReplayCommand(
                requested_step=1,
                draft_step_index=0,
                draft_action="trim_half",
                draft_note="step-0 thesis",
            ),
        )
        assert stepped.step_view.current_step == 1
        assert "0" in stepped.step_drafts
        assert "1" not in stepped.step_drafts
        assert stepped.step_drafts["0"]["note"] == "step-0 thesis"
    finally:
        pool.close_all()


def test_n3_backtest_divergence_passes_mark_to_market_holding_impacts() -> None:
    """N3-8: BacktestDivergenceQueryService reconstructs real holding_impacts."""

    @dataclass(frozen=True)
    class _FakeRun:
        strategy_id: str
        config_json: str = ""

    facade = MagicMock()
    facade.get_run.side_effect = lambda rid: _FakeRun(
        strategy_id=f"s-{rid}", config_json='{"currency":"CNY"}'
    )
    facade.get_nav_series.side_effect = lambda rid: [
        {"trade_date": "2026-06-01", "nav": 100.0},
        {"trade_date": "2026-06-02", "nav": 100.0 if rid == "b" else 120.0},
        {"trade_date": "2026-06-03", "nav": 100.0 if rid == "b" else 150.0},
    ]
    facade.get_report.side_effect = lambda rid: {
        "final_nav": 100.0 if rid == "b" else 150.0,
        "planned_sessions": ["2026-06-01", "2026-06-02", "2026-06-03"],
        "lake_generation_id": 7,
        **(
            {
                "fee_statement": {
                    "fills": [
                        {
                            "trade_date": "2026-06-01",
                            "instrument_id": 600519,
                            "symbol": "600519.SH",
                            "direction": "buy",
                            "quantity": 10,
                            "price": 10.0,
                            "commission": 0.0,
                            "stamp_duty": 0.0,
                            "transfer_fee": 0.0,
                            "slippage": 0.0,
                        }
                    ]
                }
            }
            if rid == "v"
            else {"fee_statement": {"fills": []}}
        ),
    }
    lake = MagicMock()
    lake.latest_generation_id.return_value = 7
    lake.query.side_effect = lambda ds, **_: (
        pl.DataFrame(
            {
                "instrument_id": [600519, 600519, 600519],
                "trade_date": [
                    date(2026, 6, 1),
                    date(2026, 6, 2),
                    date(2026, 6, 3),
                ],
                "close": [10.0, 12.0, 15.0],
            }
        )
        if ds == "eq_bar_daily"
        else pl.DataFrame()
    )
    ctrl = MagicMock()
    ctrl.list_instruments.return_value = [
        InstrumentMasterRow(
            instrument_id=600519,
            vendor_code="600519.SH",
            ticker="600519",
            name="贵州茅台",
            asset_class="stock",
            exchange="SSE",
            board="main",
            list_date=date(2001, 8, 27),
        )
    ]
    svc = BacktestDivergenceQueryService(
        backtest_query=facade,
        lake_query=lake,
        reference_store=ctrl,
    )
    result = svc.compare_runs(baseline_run_id="b", variant_run_id="v")
    assert result.analysis.first_divergence_date == "2026-06-02"
    assert len(result.analysis.post_5d_impact_contributors) == 1
    lake.latest_generation_id.return_value = 8
    changed = svc.compare_runs(baseline_run_id="b", variant_run_id="v")
    assert changed.analysis.post_5d_impact_contributors == ()
    assert changed.analysis.first_divergence_date == "2026-06-02"
    lake.latest_generation_id.side_effect = [7, 8]
    changed = svc.compare_runs(baseline_run_id="b", variant_run_id="v")
    assert changed.analysis.post_5d_impact_contributors == ()
    assert result.analysis.post_5d_impact_contributors[0].symbol == "600519.SH"
    assert result.analysis.post_5d_impact_contributors[0].impact_pp == pytest.approx(
        25.0, abs=1e-6
    )


def test_n4_d3_d4_netting_cost_rebalance_sync_drift_honesty_and_all_manual_guard() -> (
    None
):
    """D3, D4, N4-6: saved cost, independent sync, honest drift, ALL_MANUAL guard."""
    net = net_strategy_targets(
        member_weights={"s1": 0.5, "s2": 0.5},
        strategy_target_weights={"s1": {1: 0.4}, "s2": {1: 0.0}},
        strategy_current_weights={"s1": {1: 0.0}, "s2": {1: 0.4}},
        total_capital_cny=1_000_000.0,
    )
    assert net.netting_saved_cny == pytest.approx(400_000.0)
    assert net.netting_saved_cost_cny == pytest.approx(400.0)

    assert (
        is_strategy_rebalance_due(
            "weekly",
            signal_date=date(2026, 6, 3),
            prior_signal_date=date(2026, 6, 1),
        )
        is False
    )
    assert (
        is_strategy_rebalance_due(
            "weekly",
            signal_date=date(2026, 6, 8),
            prior_signal_date=date(2026, 6, 1),
        )
        is True
    )
    now = datetime(2026, 6, 3, 8, 0, tzinfo=UTC)
    prior_pkg = EodSignalPackage(
        package_id="pkg-1",
        strategy_id="s1",
        strategy_version=1,
        strategy_name="S1",
        signal_date=date(2026, 6, 1),
        intended_trade_date=date(2026, 6, 2),
        spec_hash="h1",
        created_at=now,
        items=(
            EodSignalItem(
                signal_id="sig-1",
                instrument_id=600519,
                ticker="600519.SH",
                name="贵州茅台",
                direction="buy",
                target_weight=0.5,
                score=1.0,
                rank=1,
                reference_price=100.0,
                is_one_word_limit=False,
                is_suspended=False,
                has_recent_unlock_30d=False,
                industry="食品饮料",
            ),
        ),
        regime_active=True,
        regime_note="",
    )
    carried = carry_forward_signal_package(
        prior_pkg,
        signal_date=date(2026, 6, 3),
        intended_trade_date=date(2026, 6, 4),
        now=now,
    )
    assert carried.items[0].direction == "hold"
    assert carried.items[0].target_weight == pytest.approx(0.5)

    drift = compute_live_backtest_drift(
        LiveBacktestDriftInput(
            daily_navs=(
                DriftDailyNavInput(
                    trade_date=date(2026, 6, 2),
                    paper_nav=10_000.0,
                    backtest_nav=10_200.0,
                    paper_daily_return=0.0,
                    backtest_daily_return=0.02,
                ),
            ),
            paper_fills=(
                DriftTradeFill(
                    trade_date=date(2026, 6, 2),
                    instrument_id=600519,
                    ticker="600519.SH",
                    side="buy",
                    quantity=100.0,
                    price=100.0,
                    fees=100.0,
                    tax=0.0,
                ),
            ),
            backtest_fills=(
                DriftTradeFill(
                    trade_date=date(2026, 6, 2),
                    instrument_id=600519,
                    ticker="600519.SH",
                    side="buy",
                    quantity=100.0,
                    price=100.0,
                    fees=0.0,
                    tax=0.0,
                ),
            ),
            revision_events=(
                DataRevisionLogInput(
                    drift_id=1,
                    dataset_key="eq_bar_daily",
                    partition_key="2026",
                    business_date_min=date(2026, 6, 2),
                    business_date_max=date(2026, 6, 2),
                    rows_added=0,
                    rows_removed=0,
                    rows_modified=1,
                    sample_keys=("600519",),
                    recorded_at="2026-06-03T00:00:00Z",
                ),
            ),
            initial_nav=10_000.0,
        )
    )
    assert drift.fill_price_spread_drift == pytest.approx(-0.01, abs=1e-6)
    assert drift.data_revision_drift == pytest.approx(0.0, abs=1e-9)
    assert drift.unexplained_residual == pytest.approx(-0.01, abs=1e-6)
    assert drift.daily_points[0].has_data_revision is True

    macro_row = HistoricalDriftRow(
        drift_id=1,
        dataset_key="macro_cn",
        partition_key="2026",
        business_date_min=date(2026, 6, 1),
        business_date_max=date(2026, 6, 5),
        rows_added=0,
        rows_removed=0,
        rows_modified=2,
        sample_keys=("CPI",),
        recorded_at="2026-06-05T00:00:00Z",
    )
    eq_row = HistoricalDriftRow(
        drift_id=2,
        dataset_key="eq_bar_daily",
        partition_key="2026",
        business_date_min=date(2026, 6, 1),
        business_date_max=date(2026, 6, 5),
        rows_added=0,
        rows_removed=0,
        rows_modified=2,
        sample_keys=("600519",),
        recorded_at="2026-06-05T00:00:00Z",
    )
    assert _overlaps_window(macro_row, date(2026, 6, 1), date(2026, 6, 5)) is False
    assert _overlaps_window(eq_row, date(2026, 6, 1), date(2026, 6, 5)) is True

    review_handler = RecordAccountPeriodReview(
        recorder=MagicMock(),
        clock=MagicMock(),
        judgment_reader=MagicMock(),
    )
    with pytest.raises(AppCommandError) as exc_info:
        review_handler.record(
            RecordAccountPeriodReviewRequest(
                account_kind="manual",
                account_id="ALL_MANUAL",
                start_date="2026-06-01",
                end_date="2026-06-05",
                judgment="j",
                deviation="d",
                improvement="i",
                evidence_ids=("research-judgment:sha256:abc",),
            )
        )
    assert exc_info.value.details["code"] == "CONSOLIDATED_ACCOUNT_READ_ONLY"

    tsv = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t合同编号\t成交数量\t成交均价\t成交金额\t发生金额\t佣金\t印花税",
            "20260604\t10:01:00\t600519\t贵州茅台\t证券买入\tORD001\t100\t0.00\t1000.00\t-1005.00\t5.00\t0",
            "20260604\t10:02:00\t600519\t贵州茅台\t证券买入\tORD001\t100\t0.00\t1200.00\t-1205.00\t5.00\t0",
        ]
    )
    parsed = parse_statement(
        tsv,
        parser_format="tonghuashun",
        actor="user:chevy",
        batch_key="b1",
        symbol_resolver=lambda sym, _d: 600519 if "600519" in sym else None,
    )
    assert parsed.errors == ()
    assert len(parsed.items) == 1
    assert parsed.items[0].event.price == Decimal("11.0000")

    rng = np.random.default_rng(42)
    dates_seq = [date(2025, 1, 1 + i) for i in range(25)] + [
        date(2025, 2, 1 + i) for i in range(25)
    ]
    rows_cne6: list[dict[str, Any]] = []
    for d_i, td in enumerate(dates_seq):
        for iid in range(1, 16):
            shock = 0.002 * rng.standard_normal()
            if d_i == 0 and iid == 1:
                shock = 0.90
            rows_cne6.append(
                {
                    "trade_date": td,
                    "instrument_id": iid,
                    "close": 10.0 * (1.0 + shock),
                    "total_mv": 1e9 * iid,
                    "pe_ttm": 15.0 + iid,
                    "pb": 2.0 + 0.1 * iid,
                    "turnover_rate": 0.02 + 0.001 * iid,
                    "industry_l1": "电子" if iid % 2 == 0 else "银行",
                }
            )
    df_cne6 = pl.DataFrame(rows_cne6)
    res_short = estimate_cne6_lite_model(
        df_cne6,
        as_of_date=dates_seq[-1],
        config=CNE6LiteConfig(covariance_lookback=10, min_cross_section=10),
    )
    res_long = estimate_cne6_lite_model(
        df_cne6,
        as_of_date=dates_seq[-1],
        config=CNE6LiteConfig(covariance_lookback=50, min_cross_section=10),
    )
    assert res_short.specific_variance[1] < res_long.specific_variance[1] * 0.25


def test_d2_wave2_trailing_stops_and_industry_precheck_gate(tmp_path: Path) -> None:
    """D2/N4-3: Wave 2 trailing stops from Paper holdings & industry precheck."""
    pool = _make_trading_pool(tmp_path)
    try:
        strategy_store = SQLiteStrategySpecStore(pool)
        paper_store = SqlitePaperSessionStore(SQLiteClient(pool), ensure_schema=False)
        journal = SqliteAccountEventJournal(SQLiteClient(pool), ensure_schema=False)
        now = datetime(2026, 6, 10, 8, 0, tzinfo=UTC)

        acct = AccountDefinition(
            account_id="paper-d2",
            kind=AccountKind.PAPER,
            name="Paper D2",
            opened_at=datetime(2026, 1, 1, tzinfo=UTC),
            currency="CNY",
        )
        journal.create_account(acct)
        journal.append(
            create_account_event(
                account=acct,
                draft=AccountEventDraft(
                    event_id="ev-open",
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date="2026-06-01",
                    settlement_date="2026-06-01",
                    recorded_at=now,
                    idempotency_key="open-d2",
                    actor="system",
                    source=AccountEventSource.PAPER_ENGINE,
                    gross_amount=Decimal("100000"),
                    net_cash=Decimal("100000"),
                ),
            )
        )
        journal.append(
            create_account_event(
                account=acct,
                draft=AccountEventDraft(
                    event_id="ev-buy",
                    event_type=AccountEventType.BUY,
                    trade_date="2026-06-02",
                    settlement_date="2026-06-03",
                    recorded_at=now,
                    idempotency_key="buy-d2",
                    actor="system",
                    source=AccountEventSource.PAPER_ENGINE,
                    instrument_id=InstrumentId(600519),
                    quantity=Decimal("100"),
                    price=Decimal("100"),
                    gross_amount=Decimal("10000"),
                    fees=Decimal("5"),
                    net_cash=Decimal("-10005"),
                ),
            )
        )
        paper_store.upsert_auto_follow_binding(
            PaperAutoFollowBinding(
                account_id="paper-d2",
                strategy_id="strat-d2",
                auto_follow=True,
                price_mode="next_open",
                slippage_bps=2.0,
                updated_at=now,
            )
        )

        lake = MagicMock()
        lake.query.side_effect = lambda ds, **_: (
            pl.DataFrame(
                {
                    "instrument_id": [600519, 600519, 600519],
                    "trade_date": [
                        date(2026, 6, 2),
                        date(2026, 6, 5),
                        date(2026, 6, 10),
                    ],
                    "close": [100.0, 120.0, 100.0],
                }
            )
            if ds == "eq_bar_daily"
            else pl.DataFrame()
        )
        wave2 = Wave2EodSignalAutomation(
            stores=Wave2AutomationStores(
                strategy_store=strategy_store,
                signal_store=MagicMock(),
                reference_store=MagicMock(),
                paper_store=paper_store,
                account_journal=journal,
            ),
            panel_builder=MagicMock(),
            lake_query=lake,
            operate_paper=MagicMock(),
            clock_fn=lambda: now,
        )
        spec_stop = StrategySpec(
            strategy_id="strat-d2",
            version=1,
            name="D2 Stop",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
            allocation=AllocationRebalanceBlock(max_industry_weight=0.30),
            regime=RegimeExitBlock(
                trailing_stop_mode="hwm_pct",
                trailing_stop_value=0.10,
                defensive_asset_instrument_id=511010,
            ),
            created_at=now,
            updated_at=now,
        )
        stopped = wave2.signal_generator._evaluate_bound_paper_trailing_stops(
            spec=spec_stop,
            clock=QueryClock.post_close(date(2026, 6, 10)),
            masked_panel=pl.DataFrame(),
        )
        assert stopped == {600519}

        pkg_concentrated = EodSignalPackage(
            package_id="pkg-ind",
            strategy_id="strat-d2",
            strategy_version=1,
            strategy_name="D2",
            signal_date=date(2026, 6, 10),
            intended_trade_date=date(2026, 6, 11),
            spec_hash="h",
            created_at=now,
            items=(
                EodSignalItem(
                    signal_id="s-1",
                    instrument_id=600519,
                    ticker="600519.SH",
                    name="贵州茅台",
                    direction="buy",
                    target_weight=0.45,
                    score=1.0,
                    rank=1,
                    reference_price=100.0,
                    is_one_word_limit=False,
                    is_suspended=False,
                    has_recent_unlock_30d=False,
                    industry="食品饮料",
                ),
            ),
            regime_active=True,
            regime_note="",
        )
        precheck = wave2.evaluate_signal_precheck(
            pkg_concentrated,
            max_industry_weight=0.30,
        )
        assert precheck.passed is False
        assert precheck.blocked_buy_count == 1
        assert precheck.max_industry_name == "食品饮料"
    finally:
        pool.close_all()


def test_wave2_defensive_helpers_overlays_and_industry_cap() -> None:
    """Cover Wave2 trailing-stop, ATR, overlays, and industry weight cap."""
    from datetime import timedelta

    from ditto_application.processes.execution.eod_signal_overlays import (
        _apply_industry_weight_cap,
        _check_breadth_overlay,
        _check_index_below_ma,
    )
    from ditto_application.processes.execution.eod_signal_overlays import (
        apply_defensive_and_vol_target as _apply_defensive_and_vol_target,
    )
    from ditto_application.processes.execution.eod_signal_overlays import (
        compute_atr20_by_iid as _compute_atr20_by_iid,
    )
    from ditto_application.processes.execution.eod_signal_overlays import (
        evaluate_regime_overlay as _evaluate_regime_overlay,
    )
    from ditto_application.processes.execution.eod_signal_overlays import (
        extract_open_entry_dates as _extract_open_entry_dates,
    )
    from ditto_application.processes.execution.eod_signal_overlays import (
        is_trailing_stop_breached as _is_trailing_stop_breached,
    )
    from ditto_application.processes.execution.eod_signal_overlays import (
        resolve_signal_lookback_and_deps as _resolve_signal_lookback_and_deps,
    )
    from ditto_application.processes.execution.signal_readiness_gate import (
        _accumulate_external_flows,
    )
    from ditto_features.panel.tradable_mask import TRADABLE_MASK_COL

    now = datetime(2026, 6, 15, 8, 0, tzinfo=UTC)
    acct = AccountDefinition(
        account_id="paper-cap",
        name="Paper Cap",
        kind=AccountKind.PAPER,
        opened_at=now,
    )
    ev_open = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="ev-open-1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            settlement_date="2026-06-01",
            recorded_at=now,
            idempotency_key="cap-open",
            actor="system",
            source=AccountEventSource.PAPER_ENGINE,
            gross_amount=Decimal("250000"),
            net_cash=Decimal("250000"),
        ),
    )
    ev_withdraw = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="ev-wd-1",
            event_type=AccountEventType.WITHDRAWAL,
            trade_date="2026-06-02",
            settlement_date="2026-06-02",
            recorded_at=now,
            idempotency_key="cap-wd",
            actor="system",
            source=AccountEventSource.PAPER_ENGINE,
            gross_amount=Decimal("10000"),
            net_cash=Decimal("-10000"),
        ),
    )
    ev_buy1 = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="ev-b1",
            event_type=AccountEventType.BUY,
            trade_date="2026-06-02",
            settlement_date="2026-06-03",
            recorded_at=now,
            idempotency_key="b1",
            actor="system",
            source=AccountEventSource.PAPER_ENGINE,
            instrument_id=InstrumentId(600519),
            quantity=Decimal("200"),
            price=Decimal("100"),
            gross_amount=Decimal("20000"),
            net_cash=Decimal("-20000"),
        ),
    )
    ev_sell_part = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="ev-s1",
            event_type=AccountEventType.SELL,
            trade_date="2026-06-03",
            settlement_date="2026-06-04",
            recorded_at=now,
            idempotency_key="s1",
            actor="system",
            source=AccountEventSource.PAPER_ENGINE,
            instrument_id=InstrumentId(600519),
            quantity=Decimal("100"),
            price=Decimal("105"),
            gross_amount=Decimal("10500"),
            net_cash=Decimal("10500"),
        ),
    )
    ev_sell_all = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="ev-s2",
            event_type=AccountEventType.SELL,
            trade_date="2026-06-04",
            settlement_date="2026-06-05",
            recorded_at=now,
            idempotency_key="s2",
            actor="system",
            source=AccountEventSource.PAPER_ENGINE,
            instrument_id=InstrumentId(600519),
            quantity=Decimal("100"),
            price=Decimal("106"),
            gross_amount=Decimal("10600"),
            net_cash=Decimal("10600"),
        ),
    )
    ev_buy2 = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="ev-b2",
            event_type=AccountEventType.BUY,
            trade_date="2026-06-08",
            settlement_date="2026-06-09",
            recorded_at=now,
            idempotency_key="b2",
            actor="system",
            source=AccountEventSource.PAPER_ENGINE,
            instrument_id=InstrumentId(600519),
            quantity=Decimal("100"),
            price=Decimal("110"),
            gross_amount=Decimal("11000"),
            net_cash=Decimal("-11000"),
        ),
    )
    ev_other = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="ev-b3",
            event_type=AccountEventType.BUY,
            trade_date="2026-06-08",
            settlement_date="2026-06-09",
            recorded_at=now,
            idempotency_key="b3",
            actor="system",
            source=AccountEventSource.PAPER_ENGINE,
            instrument_id=InstrumentId(1),
            quantity=Decimal("100"),
            price=Decimal("10"),
            gross_amount=Decimal("1000"),
            net_cash=Decimal("-1000"),
        ),
    )

    flows = _accumulate_external_flows((ev_open, ev_withdraw))
    assert flows == {"2026-06-01": 250_000.0, "2026-06-02": -10_000.0}

    entries = _extract_open_entry_dates(
        (ev_open, ev_buy1, ev_sell_part, ev_sell_all, ev_buy2, ev_other),
        {600519},
    )
    assert entries == {600519: date(2026, 6, 8)}

    # ATR20 helper (missing columns & valid OHLC)
    assert (
        _compute_atr20_by_iid(
            pl.DataFrame(
                {
                    "instrument_id": [1],
                    "trade_date": [date(2026, 6, 10)],
                    "close": [10.0],
                }
            ),
            instrument_ids=[1],
            signal_date=date(2026, 6, 10),
        )
        == {}
    )
    dates_10 = [date(2026, 6, 1) + timedelta(days=i) for i in range(10)]
    panel_atr = pl.DataFrame(
        {
            "instrument_id": [600519] * 10,
            "trade_date": dates_10,
            "high": [105.0 - i * 1.0 for i in range(10)],
            "low": [95.0 - i * 1.0 for i in range(10)],
            "close": [100.0 - i * 2.0 for i in range(10)],
            TRADABLE_MASK_COL: [True] * 10,
        }
    )
    atr_map = _compute_atr20_by_iid(
        panel_atr, instrument_ids=[600519], signal_date=dates_10[-1]
    )
    assert atr_map[600519] > 0.0

    spec_atr = StrategySpec(
        strategy_id="strat-atr",
        version=1,
        name="ATR",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
        allocation=AllocationRebalanceBlock(rebalance_freq="monthly", cash_target=0.05),
        regime=RegimeExitBlock(
            trailing_stop_mode="atr_multiple",
            trailing_stop_value=1.5,
            defensive_asset_instrument_id=511010,
            breadth_min_ratio=0.50,
            benchmark_ma_window=5,
            macro_regime_filter="risk_on_only",
        ),
        created_at=now,
        updated_at=now,
    )
    assert (
        _is_trailing_stop_breached(spec=spec_atr, peak_px=0.0, cur_px=10.0, atr_v=2.0)
        is False
    )
    assert (
        _is_trailing_stop_breached(spec=spec_atr, peak_px=100.0, cur_px=93.0, atr_v=4.0)
        is True
    )
    assert (
        _is_trailing_stop_breached(spec=spec_atr, peak_px=100.0, cur_px=99.0, atr_v=4.0)
        is False
    )

    # Lookback helper for atr_multiple & risk_on_only
    lb, _ = _resolve_signal_lookback_and_deps(spec_atr, expr_lookback=10, expr_deps=())
    assert lb >= 65

    # Defensive rotation + industry cap
    adj_w, def_alloc = _apply_defensive_and_vol_target(
        weights_by_id={600000: 0.90},
        spec=spec_atr,
        masked_panel=panel_atr,
        signal_date=dates_10[-1],
        stopped_set={600519},
        prior_weights={600519: 0.40, 600000: 0.50},
    )
    assert def_alloc == pytest.approx(0.40, abs=1e-6)
    assert adj_w[600000] == pytest.approx(0.55, abs=1e-6)

    capped_ind = _apply_industry_weight_cap(
        {1: 0.35, 2: 0.35, 3: 0.20, 4: 0.0},
        ind_cap=0.40,
        industry_map={1: "电子", 2: "电子", 3: "Unclassified", 4: "银行"},
    )
    assert capped_ind[1] + capped_ind[2] == pytest.approx(0.40, abs=1e-9)
    assert capped_ind[3] == pytest.approx(0.20, abs=1e-9)

    # Regime overlays: breadth, benchmark MA, macro risk_on_only
    assert (
        _check_breadth_overlay(
            panel_atr, breadth_min_ratio=0.50, signal_date=dates_10[-1]
        )
        is not None
    )
    assert (
        _check_breadth_overlay(
            panel_atr, breadth_min_ratio=0.50, signal_date=date(2026, 7, 1)
        )
        is None
    )
    assert (
        _check_index_below_ma(panel_atr, window=5, min_samples=5, reason="below_ma5")
        == "below_ma5"
    )
    assert (
        _evaluate_regime_overlay(panel_atr, spec=spec_atr, signal_date=dates_10[-1])
        is not None
    )
    spec_bench = StrategySpec(
        strategy_id="strat-bench",
        version=1,
        name="Bench",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
        regime=RegimeExitBlock(benchmark_ma_window=5),
        created_at=now,
        updated_at=now,
    )
    assert (
        _evaluate_regime_overlay(panel_atr, spec=spec_bench, signal_date=dates_10[-1])
        == "benchmark_below_ma5"
    )
    spec_macro = StrategySpec(
        strategy_id="strat-macro",
        version=1,
        name="Macro",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
        regime=RegimeExitBlock(macro_regime_filter="risk_on_only"),
        created_at=now,
        updated_at=now,
    )
    assert (
        _evaluate_regime_overlay(panel_atr, spec=spec_macro, signal_date=dates_10[-1])
        == "macro_risk_on_only_below_ma60"
    )


def test_wave2_rebalance_sync_capital_and_peak_close_helpers(
    tmp_path: Path,
) -> None:
    """Cover Wave2 rebalance frequency, peak-close lookup & bound Paper capital."""
    from ditto_application.processes.execution.eod_signal_generator import (
        _load_peak_and_latest_closes,
    )
    from ditto_strategy.specs.portfolio_store import (
        StrategyPortfolio,
        StrategyPortfolioMember,
    )

    now = datetime(2026, 6, 15, 8, 0, tzinfo=UTC)
    acct = AccountDefinition(
        account_id="paper-cap",
        name="Paper Cap",
        kind=AccountKind.PAPER,
        opened_at=now,
    )
    ev_open = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="ev-open-1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            settlement_date="2026-06-01",
            recorded_at=now,
            idempotency_key="cap-open",
            actor="system",
            source=AccountEventSource.PAPER_ENGINE,
            gross_amount=Decimal("250000"),
            net_cash=Decimal("250000"),
        ),
    )
    spec_atr = StrategySpec(
        strategy_id="strat-atr",
        version=1,
        name="ATR",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
        allocation=AllocationRebalanceBlock(rebalance_freq="monthly", cash_target=0.05),
        regime=RegimeExitBlock(
            trailing_stop_mode="atr_multiple",
            trailing_stop_value=1.5,
            defensive_asset_instrument_id=511010,
        ),
        created_at=now,
        updated_at=now,
    )
    panel_atr = pl.DataFrame()

    # Rebalance due frequency branches
    assert (
        is_strategy_rebalance_due(
            "daily", signal_date=date(2026, 6, 10), prior_signal_date=date(2026, 6, 9)
        )
        is True
    )
    assert (
        is_strategy_rebalance_due(
            "biweekly",
            signal_date=date(2026, 6, 15),
            prior_signal_date=date(2026, 6, 10),
        )
        is False
    )
    assert (
        is_strategy_rebalance_due(
            "biweekly",
            signal_date=date(2026, 6, 25),
            prior_signal_date=date(2026, 6, 10),
        )
        is True
    )
    assert (
        is_strategy_rebalance_due(
            "monthly",
            signal_date=date(2026, 6, 15),
            prior_signal_date=date(2026, 6, 10),
        )
        is False
    )
    assert (
        is_strategy_rebalance_due(
            "monthly", signal_date=date(2026, 7, 1), prior_signal_date=date(2026, 6, 10)
        )
        is True
    )
    assert (
        is_strategy_rebalance_due(
            "custom", signal_date=date(2026, 6, 15), prior_signal_date=date(2026, 6, 10)
        )
        is True
    )

    # _load_peak_and_latest_closes skips failing dataset & dates < entry_date
    lake_err = MagicMock()
    lake_err.query.side_effect = [
        RuntimeError("missing eq"),
        pl.DataFrame(
            {
                "instrument_id": [600519, 600519],
                "trade_date": [date(2026, 6, 1), date(2026, 6, 10)],
                "close": [150.0, 90.0],
            }
        ),
    ]
    peaks, latest = _load_peak_and_latest_closes(
        lake_err,
        entry_date_by_iid={600519: date(2026, 6, 8)},
        clock=QueryClock.post_close(date(2026, 6, 10)),
    )
    assert peaks == {600519: 90.0}
    assert latest == {600519: 90.0}

    # Bound paper capital + independent rebalance sync + member_returns_loader
    pool = _make_trading_pool(tmp_path)
    try:
        strategy_store = SQLiteStrategySpecStore(pool)
        paper_store = SqlitePaperSessionStore(SQLiteClient(pool), ensure_schema=False)
        journal = SqliteAccountEventJournal(SQLiteClient(pool), ensure_schema=False)
        strategy_store.save(spec_atr)
        journal.create_account(acct)
        journal.append(ev_open)
        paper_store.upsert_auto_follow_binding(
            PaperAutoFollowBinding(
                account_id="paper-cap",
                strategy_id="strat-atr",
                auto_follow=True,
                price_mode="next_open",
                slippage_bps=1.0,
                updated_at=now,
            )
        )
        prior_pkg = EodSignalPackage(
            package_id="pkg-prior",
            strategy_id="strat-atr",
            strategy_version=1,
            strategy_name="ATR",
            signal_date=date(2026, 6, 5),
            intended_trade_date=date(2026, 6, 8),
            spec_hash="h",
            created_at=now,
            items=(),
            regime_active=False,
            regime_note="",
        )
        signal_store = MagicMock()
        signal_store.latest_for_strategy.return_value = prior_pkg
        lake_ok = MagicMock()
        lake_ok.query.return_value = pl.DataFrame()
        wave2 = Wave2EodSignalAutomation(
            stores=Wave2AutomationStores(
                strategy_store=strategy_store,
                signal_store=signal_store,
                reference_store=MagicMock(),
                paper_store=paper_store,
                account_journal=journal,
                member_returns_loader=lambda sids, _d, _lb: {
                    sid: [0.01, -0.005] for sid in sids
                },
            ),
            panel_builder=MagicMock(),
            lake_query=lake_ok,
            operate_paper=MagicMock(),
            clock_fn=lambda: now,
        )
        clock_d = QueryClock.post_close(date(2026, 6, 10))
        netter = wave2.signal_generator._portfolio_netter
        assert netter._resolve_portfolio_capital_cny(
            ("strat-atr",), clock=clock_d
        ) == pytest.approx(250_000.0)
        assert (
            wave2.signal_generator._resolve_bound_paper_open_entries(
                spec=spec_atr, signal_date=date(2026, 6, 10)
            )
            == {}
        )
        assert (
            wave2.signal_generator._evaluate_bound_paper_trailing_stops(
                spec=spec_atr, clock=clock_d, masked_panel=panel_atr
            )
            == set()
        )
        assert netter.estimate_member_return_series(("strat-atr",), clock=clock_d) == {
            "strat-atr": [0.01, -0.005]
        }

        port = StrategyPortfolio(
            portfolio_id="sp-indep",
            name="Indep",
            weighting_mode="fixed",
            rebalance_sync_mode="independent",
            status="active",
            created_at=now,
            updated_at=now,
            members=(
                StrategyPortfolioMember(strategy_id="strat-atr", fixed_weight=0.5),
                StrategyPortfolioMember(strategy_id="strat-b", fixed_weight=0.5),
            ),
        )
        m_pkgs, _ = netter._collect_portfolio_member_packages(
            portfolio=port,
            enabled_sids=("strat-atr",),
            target_date=date(2026, 6, 10),
            intended_date=date(2026, 6, 11),
            now=now,
            pkg_by_strategy={},
        )
        assert m_pkgs["strat-atr"].signal_date == date(2026, 6, 10)
    finally:
        pool.close_all()


def test_providers_lake_v2_track1_member_returns_loader(tmp_path: Path) -> None:
    """Cover AppLakeProvider track-1 member returns loader paths."""
    from types import SimpleNamespace

    from ditto_application.processes.alerts.preferences_store import (
        SQLiteAlertPreferencesStore,
    )
    from ditto_application.providers.lake import AppLakeProvider
    from ditto_platform.foundation import WorkstationDatabase

    provider = AppLakeProvider()
    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    try:
        assert isinstance(
            provider.alert_preferences_store(WorkstationDatabase(ws_pool)),
            SQLiteAlertPreferencesStore,
        )
    finally:
        ws_pool.close_all()
    strategy_store = MagicMock()
    strategy_store.get_active.return_value = SimpleNamespace(version=2)
    stores = Wave2AutomationStores(
        strategy_store=strategy_store,
        signal_store=MagicMock(),
        reference_store=MagicMock(),
        paper_store=MagicMock(),
        account_journal=MagicMock(),
    )
    svc = MagicMock()
    svc.run_fast_screen.side_effect = [
        SimpleNamespace(
            result=SimpleNamespace(
                dates=("2026-06-08", "2026-06-09", "2026-06-10"),
                daily_returns=(0.01, -0.02, 0.03),
            )
        ),
        SimpleNamespace(
            result=SimpleNamespace(
                dates=("2026-06-09", "2026-06-10"),
                daily_returns=(0.005, 0.015),
            )
        ),
    ]
    automation = provider.wave2_eod_signal_automation(
        stores=stores,
        panel_builder=MagicMock(),
        lake_query=MagicMock(),
        operate_paper=MagicMock(),
        strategy_service=svc,
    )
    loader = automation.signal_generator._portfolio_netter._member_returns_loader
    assert loader is not None
    res = loader(("s1", "s2"), date(2026, 6, 10), 10)
    assert res == {"s1": [-0.02, 0.03], "s2": [0.005, 0.015]}

    # Disjoint dates -> empty
    svc.run_fast_screen.side_effect = [
        SimpleNamespace(
            result=SimpleNamespace(dates=("2026-06-01",), daily_returns=(0.01,))
        ),
        SimpleNamespace(
            result=SimpleNamespace(dates=("2026-06-02",), daily_returns=(0.02,))
        ),
    ]
    assert loader(("s1", "s2"), date(2026, 6, 10), 10) == {}

    # Empty result series -> empty
    svc.run_fast_screen.side_effect = [
        SimpleNamespace(result=SimpleNamespace(dates=(), daily_returns=())),
    ]
    assert loader(("s1",), date(2026, 6, 10), 10) == {}

    # Exception -> empty
    svc.run_fast_screen.side_effect = RuntimeError("track1 error")
    assert loader(("s1",), date(2026, 6, 10), 10) == {}


def test_alert_preference_store_edges_on_trading_pool(tmp_path: Path) -> None:
    """Cover SQLiteAlertPreferencesStore default fallback, errors & custom keys."""
    from ditto_application.exceptions import AppValidationError
    from ditto_application.processes.alerts.preferences_store import (
        AlertPreferenceInput,
        SQLiteAlertPreferencesStore,
    )

    pool = _make_trading_pool(tmp_path)
    try:
        store = SQLiteAlertPreferencesStore(pool)
        store.init_schema()
        assert store.get_alert_preference("   ") is None
        assert store.get_alert_preference("non_existent_rule_xyz") is None
        default_row = store.get_alert_preference("ops_wave_failure")
        assert default_row is not None
        assert default_row.updated_at is None

        assert store.upsert_alert_preferences([]) == []
        with pytest.raises(AppValidationError, match="non-empty"):
            store.upsert_alert_preferences(
                [
                    AlertPreferenceInput(
                        rule_key="  ",
                        enabled=True,
                        macos_enabled=True,
                        email_enabled=False,
                        cooldown_minutes=5,
                    )
                ]
            )
        with pytest.raises(AppValidationError, match="cooldown_minutes"):
            store.upsert_alert_preferences(
                [
                    AlertPreferenceInput(
                        rule_key="ops_wave_failure",
                        enabled=True,
                        macos_enabled=True,
                        email_enabled=False,
                        cooldown_minutes=-1,
                    )
                ]
            )

        store.upsert_alert_preferences(
            [
                AlertPreferenceInput(
                    rule_key="ops_wave_failure",
                    enabled=True,
                    macos_enabled=True,
                    email_enabled=True,
                    cooldown_minutes=30,
                ),
                AlertPreferenceInput(
                    rule_key="z_custom_rule",
                    enabled=False,
                    macos_enabled=False,
                    email_enabled=False,
                    cooldown_minutes=0,
                ),
            ]
        )
        all_rows = store.list_alert_preferences()
        by_key = {r.rule_key: r for r in all_rows}
        assert by_key["ops_wave_failure"].cooldown_minutes == 30
        assert all_rows[-1].rule_key == "z_custom_rule"
    finally:
        pool.close_all()


def test_backtest_divergence_holding_impact_edge_cases() -> None:
    """Cover edge branches of backtest_divergence holding impact reconstruction."""
    from ditto_application.queries.backtest_divergence import (
        _apply_trades_to_qty,
        _load_daily_close_map,
        _reconstruct_holdings_by_date,
    )

    qty = {600519: 100.0}
    _apply_trades_to_qty(
        qty,
        [
            TradeCostInput(
                trade_date="2026-06-02",
                instrument_id=600519,
                symbol="600519.SH",
                direction="sell",
                quantity=100,
                price=100.0,
                pnl=0.0,
            )
        ],
    )
    assert qty == {}

    hold, _ = _reconstruct_holdings_by_date(
        ["2026-06-05", "2026-06-06"],
        (
            TradeCostInput(
                trade_date="2026-06-01",
                instrument_id=0,
                symbol="BAD",
                direction="buy",
                quantity=100,
                price=10.0,
                pnl=0.0,
            ),
            TradeCostInput(
                trade_date="2026-06-01",
                instrument_id=600519,
                symbol="600519.SH",
                direction="buy",
                quantity=100,
                price=100.0,
                pnl=0.0,
            ),
        ),
    )
    assert hold["2026-06-05"] == {600519: 100.0}

    lake_fail = MagicMock()
    lake_fail.query.side_effect = RuntimeError("lake offline")
    assert (
        _load_daily_close_map(
            lake_fail,
            instrument_ids=[],
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 5),
        )
        == {}
    )
    assert (
        _load_daily_close_map(
            lake_fail,
            instrument_ids=[600519],
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 5),
        )
        == {}
    )

    svc = BacktestDivergenceQueryService(
        backtest_query=MagicMock(),
        lake_query=lake_fail,
    )
    nav_1 = (NavPointInput(trade_date="2026-06-05", nav=1.0),)
    trade_ok = (
        TradeCostInput(
            trade_date="2026-06-01",
            instrument_id=600519,
            symbol="600519.SH",
            direction="buy",
            quantity=100,
            price=100.0,
            pnl=0.0,
        ),
    )
    assert (
        svc._compute_holding_impacts(
            baseline_nav=nav_1,
            variant_nav=nav_1,
            baseline_trades=trade_ok,
            variant_trades=(),
        )
        == ()
    )
    nav_2 = (
        NavPointInput(trade_date="2026-06-05", nav=100000.0),
        NavPointInput(trade_date="2026-06-06", nav=101000.0),
    )
    # No held iids (invalid trade)
    bad_trade = (
        TradeCostInput(
            trade_date="2026-06-01",
            instrument_id=0,
            symbol="BAD",
            direction="buy",
            quantity=0,
            price=0.0,
            pnl=0.0,
        ),
    )
    assert (
        svc._compute_holding_impacts(
            baseline_nav=nav_2,
            variant_nav=nav_2,
            baseline_trades=bad_trade,
            variant_trades=(),
        )
        == ()
    )
    # Empty closes
    assert (
        svc._compute_holding_impacts(
            baseline_nav=nav_2,
            variant_nav=nav_2,
            baseline_trades=trade_ok,
            variant_trades=(),
        )
        == ()
    )

    # Equal weights (w_diff == 0) + missing close on 1 symbol skipped
    lake_eq = MagicMock()
    lake_eq.query.side_effect = lambda ds, **_: (
        pl.DataFrame(
            {
                "instrument_id": [600519, 600519],
                "trade_date": [date(2026, 6, 5), date(2026, 6, 6)],
                "close": [100.0, 110.0],
            }
        )
        if ds == "eq_bar_daily"
        else pl.DataFrame()
    )
    svc_eq = BacktestDivergenceQueryService(
        backtest_query=MagicMock(),
        lake_query=lake_eq,
    )
    trade_missing_px = (
        *trade_ok,
        TradeCostInput(
            trade_date="2026-06-01",
            instrument_id=1,
            symbol="000001.SZ",
            direction="buy",
            quantity=100,
            price=10.0,
            pnl=0.0,
        ),
    )
    assert (
        svc_eq._compute_holding_impacts(
            baseline_nav=nav_2,
            variant_nav=nav_2,
            baseline_trades=trade_missing_px,
            variant_trades=trade_ok,
        )
        == ()
    )


def test_intraday_market_queries_30m_orb_atomic_5m_and_fallback() -> None:
    """Cover 30m ORB atomic 5m lookup & SourceFetchError graceful fallback."""
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo

    from ditto_application.queries.intraday.market_queries import (
        IntradayBarsQueryRequest,
        IntradayMarketQueryService,
    )
    from ditto_data.errors import SourceFetchError

    sh = ZoneInfo("Asia/Shanghai")
    meta = InstrumentMasterRow(
        instrument_id=600519,
        vendor_code="600519.SH",
        ticker="600519",
        name="贵州茅台",
        asset_class="stock",
        exchange="SSE",
        list_date=date(2001, 8, 27),
        delist_date=None,
    )
    control_store = MagicMock()
    control_store.get_instrument.return_value = meta
    lake_query = MagicMock()
    lake_query.query.return_value = pl.DataFrame()

    bars_30m = pl.DataFrame(
        {
            "bar_start": [
                datetime(2026, 6, 10, 9, 30, tzinfo=sh),
                datetime(2026, 6, 10, 10, 0, tzinfo=sh),
            ],
            "bar_end": [
                datetime(2026, 6, 10, 10, 0, tzinfo=sh),
                datetime(2026, 6, 10, 10, 30, tzinfo=sh),
            ],
            "trade_date": [date(2026, 6, 10), date(2026, 6, 10)],
            "open": [100.0, 102.0],
            "high": [104.0, 105.0],
            "low": [99.0, 101.0],
            "close": [102.0, 104.0],
            "volume": [1000.0, 1200.0],
            "amount": [102000.0, 124800.0],
            "is_complete": [True, True],
        }
    )
    bars_5m = pl.DataFrame(
        {
            "bar_start": [
                datetime(2026, 6, 10, 9, 30, tzinfo=sh),
                datetime(2026, 6, 10, 9, 35, tzinfo=sh),
                datetime(2026, 6, 10, 9, 40, tzinfo=sh),
            ],
            "bar_end": [
                datetime(2026, 6, 10, 9, 35, tzinfo=sh),
                datetime(2026, 6, 10, 9, 40, tzinfo=sh),
                datetime(2026, 6, 10, 9, 45, tzinfo=sh),
            ],
            "trade_date": [date(2026, 6, 10)] * 3,
            "open": [100.0, 101.0, 101.5],
            "high": [101.5, 102.0, 102.5],
            "low": [99.5, 100.5, 101.0],
            "close": [101.0, 101.5, 102.0],
            "volume": [300.0, 300.0, 400.0],
            "amount": [30300.0, 30450.0, 40800.0],
            "is_complete": [True, True, True],
        }
    )

    def _resp(df: pl.DataFrame) -> SimpleNamespace:
        return SimpleNamespace(
            bars=df,
            freshness_semantics="intraday_cached_non_pit",
            source="stub",
            fetched_at=datetime(2026, 6, 10, 15, 5, tzinfo=sh),
            cache_hit=True,
            degraded_source=None,
            degraded_reason=None,
            fallback_to_daily=False,
            is_partial_depth=False,
        )

    bar_store = MagicMock()
    bar_store.get_bars.side_effect = [_resp(bars_30m), _resp(bars_5m)]
    svc = IntradayMarketQueryService(
        bar_store=bar_store,
        tick_store=MagicMock(),
        live_store=MagicMock(),
        reference_store=control_store,
        lake_query=lake_query,
        cst_clock=lambda: datetime(2026, 6, 10, 15, 10, tzinfo=sh),
    )
    view = svc.get_intraday_bars(
        IntradayBarsQueryRequest(
            instrument_id=600519,
            period="30m",
            overlays=("reference_lines",),
        )
    )
    assert len(view.session_reference_levels) == 1
    assert view.session_reference_levels[0].orb15_high == pytest.approx(102.5)

    # 5m fetch error falls back gracefully
    bar_store.get_bars.side_effect = [
        _resp(bars_30m),
        SourceFetchError("5m unavailable", source="stub"),
    ]
    view_fb = svc.get_intraday_bars(
        IntradayBarsQueryRequest(
            instrument_id=600519,
            period="30m",
            overlays=("reference_lines",),
        )
    )
    assert len(view_fb.session_reference_levels) == 1
