"""Focused regression tests for PR-Fix-1 audit fixes across N1, N2, N3, N4 & D2-D5."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import polars as pl
import pytest
from ditto_analysis.review_cockpit.alpha_waterfall import (
    DataRevisionLogInput,
    DriftDailyNavInput,
    DriftTradeFill,
    LiveBacktestDriftInput,
    compute_live_backtest_drift,
)
from ditto_application.commands.account_ledger import (
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
)
from ditto_application.commands.signal_plans import ManualAccountCommandLedgerAdapter
from ditto_application.commands.statement_parsers import parse_statement
from ditto_application.exceptions import AppCommandError
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2AutomationStores,
    Wave2EodSignalAutomation,
    carry_forward_signal_package,
    is_strategy_rebalance_due,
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
from ditto_application.processes.strategy_v3.service import (
    BacktestServiceOptions,
    StrategyV3RuntimeDeps,
    StrategyV3Service,
)
from ditto_application.queries.backtest_divergence import (
    BacktestDivergenceQueryService,
)
from ditto_application.queries.intraday.alert_evaluators import (
    _latest_planned_stops,
)
from ditto_application.queries.intraday.tca_query import IntradayTcaQueryService
from ditto_application.queries.live_backtest_drift import _overlaps_window
from ditto_application.queries.research import AnalysisResearchMathAdapter
from ditto_application.research_workspace_contracts import (
    AppBacktestDivergenceAnalysis,
    AppBlindReplayBar,
    AppDailyHoldingImpactInput,
    AppNavPointInput,
    AppTradeCostInput,
)
from ditto_data.state.control_store import (
    HistoricalDriftRow,
    InstrumentMasterRow,
    SignalVetoInput,
    StateControlStore,
)
from ditto_execution.contracts import SignalExecutionPlanRecord
from ditto_execution.di import initialize_execution_storage
from ditto_execution.paper.session import PaperAutoFollowBinding
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.market_workspace import SqliteMarketWorkspaceStore
from ditto_execution.storage.sqlite.research_workspace import (
    SqliteResearchWorkspaceStore,
)
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_features.risk_estimation.cne6_lite import (
    CNE6LiteConfig,
    estimate_cne6_lite_model,
)
from ditto_kernel.identity import InstrumentId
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
from ditto_strategy.spec_v3.models import (
    AllocationRebalanceBlock,
    AlphaRankingBlock,
    RegimeExitBlock,
    StrategySpecV3,
    UniverseMaskBlock,
)
from ditto_strategy.spec_v3.store import (
    EodSignalItemV3,
    EodSignalPackageV3,
    SQLiteStrategySpecV3Store,
)


def _make_trading_pool(tmp_path: Path) -> SQLitePool:
    pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    initialize_execution_storage(pool)
    return pool


def test_n1_strategy_activation_rolls_back_on_paper_failure_and_archive_unbinds(
    tmp_path: Path,
) -> None:
    """N1-1 & N1-2: Activation rollback on Paper error; archive disables auto-follow."""
    pool = _make_trading_pool(tmp_path)
    try:
        strategy_store = SQLiteStrategySpecV3Store(pool)
        paper_store = SqlitePaperSessionStore(SQLiteClient(pool), ensure_schema=False)
        journal = SqliteAccountEventJournal(SQLiteClient(pool), ensure_schema=False)
        now = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)

        v1 = StrategySpecV3(
            strategy_id="strat-rollback",
            version=1,
            name="Rollback Strat v1",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
            state="active",
            created_at=now,
            updated_at=now,
        )
        v2 = StrategySpecV3(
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
        svc_fail = StrategyV3Service(
            store=strategy_store,
            dual_speed=MagicMock(),
            runtime=StrategyV3RuntimeDeps(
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
        svc_ok = StrategyV3Service(
            store=strategy_store,
            dual_speed=MagicMock(),
            runtime=StrategyV3RuntimeDeps(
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
            control_store=MagicMock(),
            lake_query=MagicMock(),
        )
        _, outcomes = tca_svc._collect_effective_trades_and_outcomes(
            account_id="manual-tca",
            start_date=date(2026, 6, 1),
            effective_end=date(2026, 6, 10),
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
    control_store = StateControlStore(tmp_path / "state")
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
            control_store=control_store,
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
        )
        plan_store.save_plan(plan2)
        svc.veto_plan("plan-n3-veto")
        control_store.record_signal_veto(
            SignalVetoInput(
                signal_id="sig-1",
                strategy_id="strat-1",
                signal_date=date(2026, 12, 15),
                instrument_id=600519,
                ts_code="600519.SH",
                direction="sell",
                signal_weight=0.0,
                reference_price=102.0,
                veto_reason_code="hold",
                veto_tags=(),
                note="hold",
                account_id="manual-n3",
            )
        )
        assert len(control_store.list_signal_vetoes()) == 1
        restored = svc.unveto_plan("plan-n3-veto")
        assert restored.plan.status == "pending"
        assert control_store.list_signal_vetoes() == []
    finally:
        pool.close_all()


def test_n3_calendar_aliases_skip_vetoed_plans_and_blind_replay_draft_step(
    tmp_path: Path,
) -> None:
    """N3-3 & N3-7: Calendar group aliases & skipping vetoed plans; draft_step_index."""
    pool = _make_trading_pool(tmp_path)
    control_store = StateControlStore(tmp_path / "state")
    try:
        client = SQLiteClient(pool)
        market_store = SqliteMarketWorkspaceStore(client, ensure_schema=False)
        plan_store = SqliteSignalExecutionPlanStore(client, ensure_schema=False)
        research_store = SqliteResearchWorkspaceStore(client, ensure_schema=False)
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
            control_store=control_store,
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
            AppBlindReplayBar(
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
        res_svc = ResearchWorkspaceService(
            research_store=research_store,
            math_port=AnalysisResearchMathAdapter(),
            factor_lab=MagicMock(),
            lake_query=lake_mock,
            control_store=control_store,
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
    captured: dict[str, Any] = {}

    class _FakeMath(AnalysisResearchMathAdapter):
        def analyze_backtest_divergence(
            self,
            *,
            baseline_nav: Sequence[AppNavPointInput],
            variant_nav: Sequence[AppNavPointInput],
            baseline_trades: Sequence[AppTradeCostInput] = (),
            variant_trades: Sequence[AppTradeCostInput] = (),
            holding_impacts: Sequence[AppDailyHoldingImpactInput] = (),
            significance_threshold_pp: float = 0.15,
            post_window_days: int = 5,
        ) -> AppBacktestDivergenceAnalysis:
            del (
                baseline_nav,
                variant_nav,
                baseline_trades,
                variant_trades,
                significance_threshold_pp,
                post_window_days,
            )
            captured["holding_impacts"] = holding_impacts
            return MagicMock(spec=AppBacktestDivergenceAnalysis)

    @dataclass(frozen=True)
    class _FakeRun:
        strategy_id: str

    facade = MagicMock()
    facade.get_run.side_effect = lambda rid: _FakeRun(strategy_id=f"s-{rid}")
    facade.get_nav_series.side_effect = lambda rid: [
        {"trade_date": "2026-06-01", "nav": 100.0},
        {"trade_date": "2026-06-02", "nav": 100.0 if rid == "b" else 102.0},
    ]
    facade.get_report.side_effect = lambda rid: (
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
                    }
                ]
            }
        }
        if rid == "v"
        else {}
    )
    facade.get_trades.return_value = []
    lake = MagicMock()
    lake.query.side_effect = lambda ds, **_: (
        pl.DataFrame(
            {
                "instrument_id": [600519, 600519],
                "trade_date": [date(2026, 6, 1), date(2026, 6, 2)],
                "close": [10.0, 12.0],
            }
        )
        if ds == "equity_daily"
        else pl.DataFrame()
    )
    ctrl = MagicMock()
    ctrl.list_instruments.return_value = [
        InstrumentMasterRow(
            instrument_id=600519,
            ts_code="600519.SH",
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
        math_port=_FakeMath(),
        lake_query=lake,
        control_store=ctrl,
    )
    svc.compare_runs(baseline_run_id="b", variant_run_id="v")
    impacts = captured["holding_impacts"]
    assert len(impacts) == 1
    assert impacts[0].symbol == "600519.SH"
    assert impacts[0].return_impact_pp == pytest.approx(20.0, abs=1e-6)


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
    prior_pkg = EodSignalPackageV3(
        package_id="pkg-1",
        strategy_id="s1",
        strategy_version=1,
        strategy_name="S1",
        signal_date=date(2026, 6, 1),
        intended_trade_date=date(2026, 6, 2),
        spec_hash="h1",
        created_at=now,
        items=(
            EodSignalItemV3(
                signal_id="sig-1",
                instrument_id=600519,
                ts_code="600519.SH",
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
                    ts_code="600519.SH",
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
                    ts_code="600519.SH",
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
                    dataset_key="equity_daily",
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
        dataset_key="equity_daily",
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
        factory=MagicMock(),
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
        strategy_store = SQLiteStrategySpecV3Store(pool)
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
            if ds == "equity_daily"
            else pl.DataFrame()
        )
        wave2 = Wave2EodSignalAutomation(
            stores=Wave2AutomationStores(
                strategy_store=strategy_store,
                signal_store=MagicMock(),
                control_store=MagicMock(),
                paper_store=paper_store,
                account_journal=journal,
            ),
            panel_builder=MagicMock(),
            lake_query=lake,
            operate_paper=MagicMock(),
            clock_fn=lambda: now,
        )
        spec_stop = StrategySpecV3(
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
        stopped = wave2._evaluate_bound_paper_trailing_stops(
            spec=spec_stop,
            signal_date=date(2026, 6, 10),
            masked_panel=pl.DataFrame(),
        )
        assert stopped == {600519}

        pkg_concentrated = EodSignalPackageV3(
            package_id="pkg-ind",
            strategy_id="strat-d2",
            strategy_version=1,
            strategy_name="D2",
            signal_date=date(2026, 6, 10),
            intended_trade_date=date(2026, 6, 11),
            spec_hash="h",
            created_at=now,
            items=(
                EodSignalItemV3(
                    signal_id="s-1",
                    instrument_id=600519,
                    ts_code="600519.SH",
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
