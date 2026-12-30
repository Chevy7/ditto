"""Integration & PIT tests for N3B/N3C Calendar, Workspace, Research & Blind Replay."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import polars as pl
import pytest
from ditto_analysis.research.blind_replay import BlindReplayBar
from ditto_analysis.research.concentration_ablation import MonthlyReturnPoint
from ditto_analysis.storage.sqlite.research import SqliteResearchWorkspaceStore
from ditto_application.commands.account_ledger import (
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
)
from ditto_application.exceptions import AppConflictError, AppNotFoundError
from ditto_application.processes.markets import calendar_workspace
from ditto_application.processes.markets.calendar_disclosures import monthly_notices
from ditto_application.processes.markets.calendar_workspace import (
    CreateCalendarCustomEventCommand,
    MarketsCalendarService,
)
from ditto_application.processes.markets.market_workspace import (
    CreateObservationCommand,
    MarketWorkspaceService,
    UpsertWatchlistItemCommand,
)
from ditto_application.processes.research.workspace import (
    ConcentrationAblationRequest,
    CreateBlindReplaySessionCommand,
    CreateFalsifiedHypothesisCommand,
    CreatePrivateNoteCommand,
    CreateSavedComparisonEvidenceCommand,
    CreateStudyDraftCommand,
    LockBlindReplayCommand,
    ResearchWorkspaceService,
    StepBlindReplayCommand,
    UpdateStudyDraftCommand,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.corporate_events import (
    classify_and_dedup_repurchases,
    sessionize_repurchase_events,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.contracts import (
    ConfirmedPendingLegRecord,
    SignalExecutionPlanRecord,
    SignalPlanFillLegRecord,
)
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.market_workspace import SqliteMarketWorkspaceStore
from ditto_execution.storage.sqlite.schema import EXECUTION_DDL
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_features.panel.pipeline import FactorLabService
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_portfolio.account_ledger import AccountEventType
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    UniverseMaskBlock,
)
from ditto_strategy.specs.screener import (
    ScreenerCandidate,
    ScreenerRunSnapshot,
    ScreenerSpec,
    ScreenerTemporalContext,
)
from ditto_strategy.specs.store import (
    SQLiteEodSignalStore,
    SQLiteScreenerStore,
)

_NOW = datetime(2026, 12, 16, 7, 0, tzinfo=UTC)  # 15:00 CST


def _seed_workspace(tmp_path: Path):
    trading_pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    trading_client = SQLiteClient(trading_pool)
    trading_client.executescript(EXECUTION_DDL)
    trading_client.commit()
    journal = SqliteAccountEventJournal(trading_client, ensure_schema=False)
    plan_store = SqliteSignalExecutionPlanStore(trading_client, ensure_schema=False)
    market_store = SqliteMarketWorkspaceStore(trading_client, ensure_schema=False)
    research_store = SqliteResearchWorkspaceStore(trading_client, ensure_schema=True)

    meta_pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    screener_store = SQLiteScreenerStore(meta_pool)
    screener_store.init_schema()
    signal_store = SQLiteEodSignalStore(meta_pool)
    signal_store.init_schema()

    reference_store = ReferenceStore(tmp_path / "state")
    catalog_store = LakeCatalogStore(tmp_path / "state")
    reference_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 12, 11), True),
            (date(2026, 12, 14), True),
            (date(2026, 12, 15), True),
            (date(2026, 12, 16), True),
            (date(2026, 12, 17), True),
            (date(2026, 12, 18), True),
            (date(2026, 12, 21), True),
        ],
    )
    reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=603501,
                vendor_code="603501.SH",
                ticker="603501",
                name="韦尔股份",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2017, 5, 4),
            ),
            InstrumentMasterRow(
                instrument_id=688981,
                vendor_code="688981.SH",
                ticker="688981",
                name="中芯国际",
                asset_class="stock",
                exchange="SSE",
                board="STAR",
                list_date=date(2020, 7, 16),
            ),
        ]
    )

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
    reader = LakePartitionReader(lake_root=lake_root)
    lake_query = LakeQueryService(
        reference_store=reference_store,
        cache=LakeHotCache(reader=reader, catalog_store=catalog_store),
    )

    # Seed PIT-visible & future-sentinel corporate events in Lake v2.
    writer.write_partition(
        "corp_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [603501, 688981, 688981],
                "ann_date": [
                    date(2026, 12, 14),
                    date(2026, 12, 14),
                    date(2026, 12, 18),
                ],
                "available_date": [
                    date(2026, 12, 15),
                    date(2026, 12, 15),
                    date(2026, 12, 21),
                ],
                "event_key": ["cd-1", "cd-2", "cd-3"],
                "is_cancelled": [False, False, False],
                "superseded_date": [date(9999, 12, 31)] * 3,
                "imp_ann_date": [
                    date(2026, 12, 14),
                    date(2026, 12, 14),
                    date(2026, 12, 18),
                ],
                "ex_date": [date(2026, 12, 18), date(2026, 12, 21), date(2026, 12, 22)],
                "record_date": [
                    date(2026, 12, 17),
                    date(2026, 12, 18),
                    date(2026, 12, 21),
                ],
                "pay_date": [
                    date(2026, 12, 18),
                    date(2026, 12, 21),
                    date(2026, 12, 22),
                ],
                "cash_div_per_share_pretax": [
                    0.50,
                    1.25,
                    99.99,
                ],  # 3rd row is future sentinel (ann=12-18, avail=12-21)!
                "stock_div_per_share": [0.0, 0.0, 0.0],
                "stage": ["实施", "实施", "实施"],
            }
        ),
        partition_key="all",
        source="tushare",
    )
    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [688981],
                "ann_date": [date(2026, 12, 14)],
                "available_date": [date(2026, 12, 15)],
                "event_key": ["cu-1"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "unlock_date": [date(2026, 12, 21)],
                "unlock_shares": [10_000_000.0],
                "unlock_share_ratio": [0.045],
                "holder_name": ["Strategic Fund"],
                "share_type": ["首发原股东限售股份"],
            }
        ),
        partition_key="all",
        source="tushare",
    )

    # Seed 1000 shares each. Sell 300 of 603501 on December 15.
    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="manual-1",
            name="Primary Manual",
            opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        )
    )
    manual_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: _NOW)
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-12-10",
                settlement_date="2026-12-10",
                idempotency_key="open-1",
                actor="tester",
                gross_amount=Decimal("500000.00"),
            ),
        )
    )
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.BUY,
                trade_date="2026-12-11",
                settlement_date="2026-12-11",
                idempotency_key="buy-will",
                actor="tester",
                instrument_id=InstrumentId(603501),
                quantity=Decimal("1000"),
                price=Decimal("100.00"),
                executed_at="10:00:00",
            ),
        )
    )
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.BUY,
                trade_date="2026-12-11",
                settlement_date="2026-12-11",
                idempotency_key="buy-smic",
                actor="tester",
                instrument_id=InstrumentId(688981),
                quantity=Decimal("1000"),
                price=Decimal("95.00"),
                executed_at="10:05:00",
            ),
        )
    )

    sale = manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.SELL,
                trade_date="2026-12-15",
                settlement_date="2026-12-15",
                idempotency_key="sell-first",
                actor="tester",
                instrument_id=InstrumentId(603501),
                quantity=Decimal("300"),
                price=Decimal("106.90"),
                executed_at="10:15:00",
            ),
        )
    )
    assert sale.event is not None
    return {
        "trading_pool": trading_pool,
        "meta_pool": meta_pool,
        "journal": journal,
        "manual_handler": manual_handler,
        "sale_id": sale.event.event_id,
        "plan_store": plan_store,
        "market_store": market_store,
        "research_store": research_store,
        "screener_store": screener_store,
        "signal_store": signal_store,
        "reference_store": reference_store,
        "catalog_store": catalog_store,
        "lake_query": lake_query,
    }


@pytest.mark.integration
@pytest.mark.pit
def test_calendar_3source_pit_dividend_payout_and_exited_holding_transition(
    tmp_path: Path,
) -> None:
    """Calendar enforces PIT sentinel, dividend payout & exited holding transition."""
    ctx = _seed_workspace(tmp_path)
    try:
        cal_svc = MarketsCalendarService(
            lake_query=ctx["lake_query"],
            reference_store=ctx["reference_store"],
            account_journal=ctx["journal"],
            plan_store=ctx["plan_store"],
            market_store=ctx["market_store"],
            clock_fn=lambda: _NOW,
        )

        # Add a personal custom event linked to 688981.
        cal_svc.create_custom_event(
            CreateCalendarCustomEventCommand(
                event_date="2026-12-19",
                title="中芯调研复核",
                category="research_memo",
                instrument_id=688981,
                notes="跟踪产能利用率",
            )
        )

        # Create active partial-exit plan for 603501 (300/700 booked).
        ctx["plan_store"].save_plan(
            SignalExecutionPlanRecord(
                plan_id="plan-exit-will",
                account_id="manual-1",
                signal_date="2026-12-14",
                basis_close_date="2026-12-14",
                earliest_executable_date="2026-12-15",
                instrument_id=603501,
                side="sell",
                planned_shares=700,
                plan_price=Decimal("106.90"),
                stop_price=None,
                target_price=None,
                risk_1r=None,
                plan_version=1,
                status="partially_booked",
                confirmed_pending=None,
                legs=(
                    SignalPlanFillLegRecord(
                        leg_id="leg-1",
                        plan_id="plan-exit-will",
                        leg_seq=1,
                        manual_entry_id=ctx["sale_id"],
                        shares=300,
                        price=Decimal("106.90"),
                        executed_at="10:15:00",
                        status="active",
                        reversal_entry_id=None,
                        created_at=_NOW,
                    ),
                ),
                created_at=_NOW,
                updated_at=_NOW,
            )
        )

        # At POST_CLOSE(2026-12-15): future sentinel (ann=12-18) MUST be excluded!
        view1 = cal_svc.get_calendar(
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            clock=QueryClock.post_close(date(2026, 12, 15)),
        )
        pre = cal_svc.get_calendar(
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            clock=QueryClock.pre_open(date(2026, 12, 15)),
        )
        before = next(
            e
            for e in pre.events
            if e.instrument_id == 603501
            and e.plan_progress
            and e.estimated_dividend_payout
        )
        assert before.plan_progress is not None
        assert before.plan_progress.booked_shares == 0
        assert before.estimated_dividend_payout == pytest.approx(500.0)
        sources = {ev.source for ev in view1.events}
        assert sources == {"lake_corporate", "macro_calendar", "custom"}

        # Future sentinel row (99.99 dividend announced 2026-12-18) MUST NOT leak!
        div_events = [ev for ev in view1.events if ev.category == "dividend"]
        assert len(div_events) == 2
        assert all(ev.cash_div_per_share != pytest.approx(99.99) for ev in div_events)

        smic_div = next(ev for ev in div_events if ev.instrument_id == 688981)
        assert smic_div.holding_alert_status == "holding"
        assert smic_div.holding_alert_active is True
        assert smic_div.current_shares == 1000
        assert smic_div.estimated_dividend_payout == pytest.approx(
            1250.0
        )  # 1000 * 1.25

        will_div = next(ev for ev in div_events if ev.instrument_id == 603501)
        assert will_div.holding_alert_status == "exiting"
        assert will_div.plan_progress is not None
        assert will_div.plan_progress.booked_shares == 300
        assert will_div.plan_progress.remaining_shares == 400
        assert will_div.estimated_dividend_payout == pytest.approx(350.0)  # 700 * 0.50

        # Sell all 700 shares of 603501 -> event remains, status -> "exited".
        ctx["manual_handler"].record(
            RecordManualEventCommand(
                account_id="manual-1",
                event=ManualEventInput(
                    event_type=AccountEventType.SELL,
                    trade_date="2026-12-16",
                    settlement_date="2026-12-16",
                    idempotency_key="sell-will-all",
                    actor="tester",
                    instrument_id=InstrumentId(603501),
                    quantity=Decimal("700"),
                    price=Decimal("107.00"),
                    executed_at="10:30:00",
                ),
            )
        )
        view2 = cal_svc.get_calendar(
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            clock=QueryClock.post_close(date(2026, 12, 16)),
        )
        will_div_after = next(
            ev
            for ev in view2.events
            if ev.category == "dividend" and ev.instrument_id == 603501
        )
        assert will_div_after.holding_alert_status == "exited"
        assert will_div_after.holding_alert_active is False
        assert will_div_after.current_shares == 0
        assert will_div_after.estimated_dividend_payout == pytest.approx(0.0)

        # Monotonicity check: 12-18 (Fri) dividend hidden at POST_CLOSE(12-18) (T1.8),
        # visible at PRE_OPEN(Mon 2026-12-21)!
        view3_fri = cal_svc.get_calendar(
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            clock=QueryClock.post_close(date(2026, 12, 18)),
        )
        assert len([ev for ev in view3_fri.events if ev.category == "dividend"]) == 2
        view3 = cal_svc.get_calendar(
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            clock=QueryClock.pre_open(date(2026, 12, 21)),
        )
        assert len([ev for ev in view3.events if ev.category == "dividend"]) == 3
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_watchlist_batch_upsert_observations_and_instrument_dual_context(
    tmp_path: Path,
) -> None:
    """Batch upsert watchlist & dual-context return both candidate & today plan."""
    ctx = _seed_workspace(tmp_path)
    try:
        ws = MarketWorkspaceService(
            account_journal=ctx["journal"],
            market_store=ctx["market_store"],
            plan_store=ctx["plan_store"],
            screener_store=ctx["screener_store"],
            signal_store=ctx["signal_store"],
            catalog_store=ctx["catalog_store"],
            lake_query=ctx["lake_query"],
            clock_fn=lambda: _NOW,
        )

        seeded = ws.batch_upsert_watchlist_items(
            (
                UpsertWatchlistItemCommand(
                    instrument_id=603501,
                    sort_order=0,
                    planned_entry=103.5,
                    planned_stop=97.0,
                    planned_target=122.0,
                    thesis="Updated SQLite thesis",
                    invalidation_condition="Close < 97",
                ),
            )
        )
        assert len(seeded) == 1
        assert seeded[0].thesis == "Updated SQLite thesis"

        # Seed observation + screener snapshot + today multi-fill plan for 603501.
        ws.create_observation(
            CreateObservationCommand(
                instrument_id=603501,
                basis_close_date="2026-12-15",
                earliest_executable_date="2026-12-16",
                source_view="screener",
                thesis="Crossed K1 #8",
                invalidation_condition="Drop > #30",
            )
        )
        spec = ScreenerSpec(
            screener_id="scr-1",
            name="Momentum",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(
                factors=(AlphaFactorTerm(name="mom", expression="close"),),
                composite_expression="close",
                top_k=10,
            ),
        )
        ctx["screener_store"].save_run(
            ScreenerRunSnapshot(
                run_id="scr-run-1",
                screener_id="scr-1",
                screener_name="Momentum",
                spec_hash=spec.spec_hash,
                trade_date=date(2026, 12, 15),
                as_of_phase="POST_CLOSE",
                entry_rank_threshold=10,
                exit_rank_threshold=30,
                temporal_context=ScreenerTemporalContext(
                    observation_date=date(2026, 12, 15),
                    basis_close_date=date(2026, 12, 15),
                    earliest_executable_date=date(2026, 12, 16),
                ),
                candidates=(
                    ScreenerCandidate(
                        instrument_id=603501,
                        ticker="603501.SH",
                        name="韦尔股份",
                        rank=8,
                        prev_rank=15,
                        stay_days=1,
                        entry_rank_threshold=10,
                        exit_rank_threshold=30,
                        score=1.42,
                    ),
                ),
                created_at=_NOW,
            )
        )
        ctx["plan_store"].save_plan(
            SignalExecutionPlanRecord(
                plan_id="plan-dual-603501",
                account_id="manual-1",
                signal_date="2026-12-14",
                basis_close_date="2026-12-14",
                earliest_executable_date="2026-12-15",
                instrument_id=603501,
                side="sell",
                planned_shares=700,
                plan_price=Decimal("106.90"),
                stop_price=Decimal("98.50"),
                target_price=Decimal("125.00"),
                risk_1r=Decimal("5880.00"),
                plan_version=1,
                status="partially_booked",
                confirmed_pending=ConfirmedPendingLegRecord(
                    shares=200,
                    price=Decimal("107.10"),
                    executed_at="10:40:00",
                    confirmed_at=_NOW,
                ),
                legs=(
                    SignalPlanFillLegRecord(
                        leg_id="leg-d1",
                        plan_id="plan-dual-603501",
                        leg_seq=1,
                        manual_entry_id=ctx["sale_id"],
                        shares=300,
                        price=Decimal("106.90"),
                        executed_at="10:15:00",
                        status="active",
                        reversal_entry_id=None,
                        created_at=_NOW,
                    ),
                ),
                created_at=_NOW,
                updated_at=_NOW,
            )
        )

        morning = ws.get_instrument_dual_context(
            603501, clock=QueryClock.pre_open(date(2026, 12, 15))
        ).today_plan_object
        assert morning is not None
        assert morning.progress is not None
        assert (
            morning.status,
            morning.progress.booked_shares,
            morning.progress.confirmed_pending_shares,
        ) == ("pending", 0, 0)
        dual = ws.get_instrument_dual_context(
            603501,
            clock=QueryClock.post_close(date(2026, 12, 15)),
        )
        assert dual.has_both_objects is True
        assert dual.candidate_object is not None
        assert dual.candidate_object.rank == 8
        assert dual.candidate_object.prev_rank == 15
        assert dual.candidate_object.temporal_context.basis_close_date == "2026-12-15"
        assert (
            dual.candidate_object.temporal_context.earliest_executable_date
            == "2026-12-16"
        )

        assert dual.today_plan_object is not None
        assert dual.today_plan_object.plan_id == "plan-dual-603501"
        assert dual.today_plan_object.basis_close_date == "2026-12-14"
        assert dual.today_plan_object.progress is not None
        assert dual.today_plan_object.progress.booked_shares == 300
        assert dual.today_plan_object.progress.confirmed_pending_shares == 200
        assert dual.today_plan_object.progress.remaining_shares == 200
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


def _make_research_service(
    *,
    research_store: SqliteResearchWorkspaceStore,
    lake_query: LakeQueryService,
    reference_store: ReferenceStore,
    catalog_store: LakeCatalogStore,
) -> ResearchWorkspaceService:
    panel_builder = FactorPanelBuilder(
        lake_query=lake_query,
        reference_store=reference_store,
        catalog_store=catalog_store,
    )
    factor_lab = FactorLabService(panel_builder=panel_builder)
    return ResearchWorkspaceService(
        research_store=research_store,
        factor_lab=factor_lab,
        lake_query=lake_query,
        catalog_store=catalog_store,
        clock_fn=lambda: _NOW,
    )


@pytest.mark.integration
def test_eighteen_month_study_keeps_coverage_pairs_and_positive_row(
    tmp_path: Path,
) -> None:
    ctx = _seed_workspace(tmp_path)
    try:
        svc = _make_research_service(
            research_store=ctx["research_store"],
            lake_query=ctx["lake_query"],
            reference_store=ctx["reference_store"],
            catalog_store=ctx["catalog_store"],
        )
        months = tuple(f"{2025 + i // 12}-{1 + i % 12:02d}" for i in range(3, 21))
        crash = {"2025-09": -0.02, "2026-03": -0.03, "2026-09": 0.1}
        observations = [
            {
                "month": m,
                "raw_ic": crash.get(m, 0.0),
                "regime": "crash" if m in crash else "oscillation",
                "post_filter_ic": 0.01 if m == "2025-09" else None,
            }
            for m in months
        ]
        draft = svc.create_study_draft(
            CreateStudyDraftCommand(
                preset_key="v15",
                formula="eq.close",
                universe_scope="csi800",
                date_start="2025-04-01",
                date_end="2026-10-15",
                cost_bps=15,
                question_type="crash_breadth",
                active_month="2026-09",
                observation_months=months,
                validation_scope="all_target_regime",
                origin_snapshot={
                    "rule_version": "regime_rule_v1",
                    "target_regime": "crash",
                    "monthly_observations": observations,
                },
            )
        )
        assert draft.scope_evaluation is not None
        assert draft.scope_evaluation.coverage_ratio_label == "3 / 18"
        assert draft.scope_evaluation.scope_ratio_label == "3 / 3"
        for highlight in ("上行", "震荡"):
            narrowed = svc.update_study_draft(
                draft.study_id,
                UpdateStudyDraftCommand(
                    validation_scope="failed_only", regime_highlight=highlight
                ),
            )
            scope = narrowed.scope_evaluation
            assert scope is not None
            assert scope.scope_ratio_label == "2 / 3"
            assert scope.paired_ratio_label == "1 / 2"
            assert scope.mean_ic_delta == pytest.approx(0.03)
            assert tuple(row.month for row in scope.rows) == months
            assert scope.rows[-1].included is False
            assert scope.rows[-1].raw_ic == 0.1
            assert narrowed.active_month == "2026-09"
        restored = svc.update_study_draft(
            draft.study_id,
            UpdateStudyDraftCommand(validation_scope="all_target_regime"),
        )
        assert restored.scope_evaluation == draft.scope_evaluation
        unpaired = svc.update_study_draft(
            draft.study_id,
            UpdateStudyDraftCommand(
                validation_scope="failed_only",
                origin_snapshot={
                    **draft.origin_snapshot,
                    "monthly_observations": [
                        {**row, "post_filter_ic": None} for row in observations
                    ],
                },
            ),
        )
        assert unpaired.scope_evaluation is not None
        assert unpaired.scope_evaluation.paired_ratio_label == "0 / 2"
        assert unpaired.scope_evaluation.mean_ic_delta is None
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_custom_pool_reopens_original_validation_and_pressure_months(
    tmp_path: Path,
) -> None:
    ctx = _seed_workspace(tmp_path)
    try:
        svc = _make_research_service(
            research_store=ctx["research_store"],
            lake_query=ctx["lake_query"],
            reference_store=ctx["reference_store"],
            catalog_store=ctx["catalog_store"],
        )
        draft = svc.create_study_draft(
            CreateStudyDraftCommand(
                preset_key="test",
                formula="-ts_pct_change(eq.close, 5)",
                universe_scope="custom_core",
                date_start="2025-01-01",
                date_end="2026-12-15",
                cost_bps=15,
                question_type="concentration",
                regime_highlight="震荡",
                validation_scope="failed_only",
                ablated_months=("2026-03", "2026-09"),
                observation_months=("2025-09", "2026-03", "2026-09"),
                active_month="2026-09",
                origin_snapshot={
                    "rule_version": "regime_rule_v1",
                    "target_regime": "急跌",
                    "validation_excluded_months": ["2025-09"],
                    "holding_period": 20,
                    "monthly_observations": [
                        {
                            "month": "2025-09",
                            "raw_ic": -0.02,
                            "regime": "crash",
                            "post_filter_ic": 0.01,
                        },
                        {
                            "month": "2026-03",
                            "raw_ic": -0.03,
                            "regime": "crash",
                            "q5_return": 0.03,
                        },
                        {
                            "month": "2026-09",
                            "raw_ic": 0.10,
                            "regime": "crash",
                            "q5_return": 0.04,
                        },
                    ],
                },
            )
        )
        for reopened in [
            svc.get_study_draft(draft.study_id),
            svc.list_study_drafts(month_query="26-09")[0],
        ]:
            assert reopened.universe_scope == "custom_core"
            assert reopened.ablated_months == ("2026-03", "2026-09")
            assert reopened.origin_snapshot["holding_period"] == 20
            scope = reopened.scope_evaluation
            assert scope is not None
            assert scope.target_regime == "crash"
            assert scope.scope_ratio_label == "1 / 3"
            assert scope.paired_ratio_label == "0 / 1"
            assert scope.mean_ic_delta is None
            assert [row.included for row in scope.rows] == [False, True, False]
            assert scope.rows[2].raw_ic == 0.1
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_research_study_drafts_scope_search_notes_and_ablation(
    tmp_path: Path,
) -> None:
    """Study drafts 3/3->2/3, Cmd+K month search, notes & concentration ablation."""
    ctx = _seed_workspace(tmp_path)
    try:
        svc = _make_research_service(
            research_store=ctx["research_store"],
            lake_query=ctx["lake_query"],
            reference_store=ctx["reference_store"],
            catalog_store=ctx["catalog_store"],
        )

        # 1. Study draft with 3 crash months -> switch 3/3 to 2/3 & search by '26-09'.
        draft = svc.create_study_draft(
            CreateStudyDraftCommand(
                preset_key="mom_20d",
                formula="cs_rank(ts_pct_change(close, 20))",
                universe_scope="csi800",
                date_start="2025-01-01",
                date_end="2026-12-15",
                cost_bps=15.0,
                question_type="crash_breadth",
                regime_highlight="上行",
                ablated_months=("2026-03",),
                validation_scope="all_target_regime",
                observation_months=("2026-03", "2026-06", "2026-09"),
                active_month="2026-09",
                origin_snapshot={
                    "target_regime": "急跌",
                    "validation_excluded_months": [],
                    "rule_version": "regime_rule_v1",
                    "monthly_observations": [
                        {
                            "month": "2026-03",
                            "raw_ic": -0.09,
                            "post_filter_ic": 0.01,
                            "regime": "crash",
                        },
                        {
                            "month": "2026-06",
                            "raw_ic": -0.05,
                            "post_filter_ic": None,
                            "regime": "crash",
                        },
                        {
                            "month": "2026-09",
                            "raw_ic": 0.10,
                            "post_filter_ic": 0.12,
                            "regime": "crash",
                        },
                    ],
                },
            )
        )
        assert draft.scope_evaluation is not None
        assert draft.scope_evaluation.scope_ratio_label == "3 / 3"

        updated = svc.update_study_draft(
            draft.study_id,
            UpdateStudyDraftCommand(validation_scope="failed_only"),
        )
        assert updated.scope_evaluation is not None
        assert updated.scope_evaluation.scope_ratio_label == "2 / 3"
        assert [r.month for r in updated.scope_evaluation.rows] == [
            "2026-03",
            "2026-06",
            "2026-09",
        ]
        assert updated.scope_evaluation.rows[2].included is False
        assert updated.scope_evaluation.rows[2].post_filter_ic is None

        # Legacy draft lacking rule_version stays read-only even with origin_snapshot
        legacy = svc.create_study_draft(
            CreateStudyDraftCommand(
                preset_key="legacy",
                formula="close",
                universe_scope="csi800",
                date_start="2025-01-01",
                date_end="2026-01-01",
                cost_bps=0.0,
                question_type="crash_breadth",
                regime_highlight="crash",
                validation_scope="all_target_regime",
                observation_months=("2025-09",),
                origin_snapshot={"monthly_observations": [{"month": "2025-09"}]},
            )
        )
        assert legacy.requires_reevaluation is True
        from ditto_application.exceptions import AppConflictError, AppValidationError

        with pytest.raises(AppConflictError):
            svc.update_study_draft(
                legacy.study_id,
                UpdateStudyDraftCommand(
                    validation_scope="failed_only",
                    origin_snapshot={"rule_version": "regime_rule_v1"},
                ),
            )
        # A highlight alone never establishes the historical scope.
        no_target = svc.create_study_draft(
            CreateStudyDraftCommand(
                preset_key="highlight-only",
                formula="close",
                universe_scope="custom-shanghai",
                date_start="2025-01-01",
                date_end="2026-01-01",
                cost_bps=15,
                question_type="custom",
                regime_highlight="上行",
                validation_scope="failed_only",
                origin_snapshot={
                    "rule_version": "regime_rule_v1",
                    "monthly_observations": [
                        {"month": "2025-09", "regime": "uptrend", "raw_ic": -0.1}
                    ],
                },
            )
        )
        assert no_target.requires_reevaluation is True
        assert no_target.scope_evaluation is None
        with pytest.raises(AppConflictError):
            svc.update_study_draft(
                no_target.study_id, UpdateStudyDraftCommand(validation_scope="full")
            )
        # Strict validation rejects bad month, non-dict entry, and bad direction_sign
        for bad_snap in (
            {"monthly_observations": [{"month": "2026-13"}]},
            {"monthly_observations": ["not-an-object"]},
            {"direction_sign": 0},
            {"target_regime": "unknown"},
            {"target_regime": "非急跌"},
            {"validation_excluded_months": ["2025-09"], "monthly_observations": []},
            {"validation_excluded_months": "2025-09"},
        ):
            with pytest.raises(AppValidationError):
                svc.create_study_draft(
                    CreateStudyDraftCommand(
                        preset_key="bad",
                        formula="close",
                        universe_scope="csi800",
                        date_start="2025-01-01",
                        date_end="2026-01-01",
                        cost_bps=0.0,
                        question_type="custom",
                        validation_scope="full",
                        origin_snapshot=bad_snap,
                    )
                )

        # Cmd+K shorthand month search '26-09' matches '2026-09'!
        hits = svc.list_study_drafts(month_query="26-09")
        assert len(hits) == 1
        assert hits[0].study_id == draft.study_id
        assert svc.list_study_drafts(month_query="2026-11") == ()

        # 2. Falsified hypothesis, comparison evidence, and snapshot-bound private note.
        hyp = svc.create_falsified_hypothesis(
            CreateFalsifiedHypothesisCommand(
                formula="cs_rank(turnover_5d)",
                universe_scope="csi1000",
                evidence_summary="Fails net of 15bps cost",
                archived_date="2026-12-15",
            )
        )
        assert len(svc.list_falsified_hypotheses()) == 1
        assert svc.delete_falsified_hypothesis(hyp.hypothesis_id) is True

        evi = svc.create_comparison_evidence(
            CreateSavedComparisonEvidenceCommand(
                baseline_run_id="run-a",
                variant_run_id="run-b",
                active_tab="divergence",
                cursor_date="2026-10-12",
                zoom_start="2026-10-08",
                zoom_end="2026-10-20",
                snapshot_readings={"same_day_diff_pp": 1.98},
                user_judgment="Variant avoided gap-down",
            )
        )
        assert len(svc.list_comparison_evidences(baseline_run_id="run-a")) == 1
        assert svc.delete_comparison_evidence(evi.evidence_id) is True

        note = svc.create_private_note(
            CreatePrivateNoteCommand(
                snapshot_as_of_date="2026-09-30",
                subject_type="screener",
                subject_id="603501",
                content="Historical mode private observation",
            )
        )
        assert len(svc.list_private_notes(snapshot_as_of_date="2026-09-30")) == 1
        assert svc.delete_private_note(note.note_id) is True

        # 3. Top-2 concentration ablation + Q4/Q5 inversion.
        ablation = svc.compute_concentration_ablation(
            ConcentrationAblationRequest(
                monthly_points=(
                    MonthlyReturnPoint("2026-01", 0.15, 0.04),
                    MonthlyReturnPoint("2026-02", -0.02, 0.03),
                    MonthlyReturnPoint("2026-03", 0.12, 0.05),
                ),
                top_k=2,
            )
        )
        assert ablation.ablation.ablated_months == ("2026-01", "2026-03")
        assert len(ablation.q4_q5_inversions) == 1
        assert ablation.q4_q5_inversions[0].month == "2026-02"
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_blind_replay_anti_peeking_watermark_and_calibers(tmp_path: Path) -> None:
    """Blind replay enforces monotonic watermark, zero future leak & calibers."""
    ctx = _seed_workspace(tmp_path)
    try:
        svc = _make_research_service(
            research_store=ctx["research_store"],
            lake_query=ctx["lake_query"],
            reference_store=ctx["reference_store"],
            catalog_store=ctx["catalog_store"],
        )
        bars = tuple(
            BlindReplayBar(
                bar_index=i,
                timestamp=f"2026-12-15 09:{35 + i * 5:02d}:00",
                open=100.0 + i,
                high=101.0 + i,
                low=99.0 + i,
                close=100.5 + i,
                volume=5000.0,
            )
            for i in range(6)
        )
        created = svc.create_blind_replay_session(
            CreateBlindReplaySessionCommand(
                account_id="manual-1",
                trade_ref="evt-1",
                instrument_id=603501,
                entry_bar_index=1,
                bars=bars,
            )
        )
        assert created.step_view.current_step == 1
        assert created.step_view.replay_seen_watermark == 1
        assert [b.bar_index for b in created.step_view.visible_bars] == [0, 1]
        assert created.step_view.revealed_outcome is None

        # Advance to step 4 -> watermark=4, still zero future bars (index 5 hidden!).
        step4 = svc.step_blind_replay_session(
            created.session_id,
            StepBlindReplayCommand(requested_step=4, draft_note="Strong bid"),
        )
        assert step4.step_view.replay_seen_watermark == 4
        assert [b.bar_index for b in step4.step_view.visible_bars] == [0, 1, 2, 3, 4]
        assert step4.step_view.revealed_outcome is None

        # Rewind to step 2 & lock -> caliber MUST be "rewind_review", outcome revealed.
        locked = svc.lock_blind_replay_session(
            created.session_id,
            LockBlindReplayCommand(
                decision_step=2,
                action="trim_half",
                rationale="Rewound to inspect earlier pullback",
            ),
        )
        assert locked.judgment_caliber == "rewind_review"
        assert locked.step_view.revealed_outcome is not None
        assert [b.bar_index for b in locked.step_view.revealed_outcome.future_bars] == [
            3,
            4,
            5,
        ]

        # Retry -> watermark pinned to 5, attempt=2, next lock -> retry_practice.
        retried = svc.retry_blind_replay_session(created.session_id)
        assert retried.step_view.replay_seen_watermark == 5
        assert retried.step_view.attempt_number == 2
        assert retried.step_view.revealed_outcome is None
        assert [b.bar_index for b in retried.step_view.visible_bars] == [0, 1]
        locked_retry = svc.lock_blind_replay_session(
            created.session_id,
            LockBlindReplayCommand(
                decision_step=5,
                action="exit_all",
                rationale="Retry exit",
            ),
        )
        assert locked_retry.judgment_caliber == "retry_practice"
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_dual_context_pre_open_pit_future_sentinel_and_monotonicity(
    tmp_path: Path,
) -> None:
    """Regression (#4): PRE_OPEN(D) must not leak POST_CLOSE(D) screener or signals."""
    from ditto_strategy.specs.store import (
        EodSignalItem,
        EodSignalPackage,
    )

    ctx = _seed_workspace(tmp_path)
    try:
        ws = MarketWorkspaceService(
            account_journal=ctx["journal"],
            market_store=ctx["market_store"],
            plan_store=ctx["plan_store"],
            screener_store=ctx["screener_store"],
            signal_store=ctx["signal_store"],
            catalog_store=ctx["catalog_store"],
            lake_query=ctx["lake_query"],
            clock_fn=lambda: _NOW,
        )
        day_prev = date(2026, 12, 14)
        day_d = date(2026, 12, 15)
        day_next = date(2026, 12, 16)

        spec = ScreenerSpec(
            screener_id="scr-pit",
            name="PIT Momentum",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(
                factors=(AlphaFactorTerm(name="mom", expression="close"),),
                composite_expression="close",
                top_k=10,
            ),
        )
        # Seed prior-day POST_CLOSE(D-1) screener + D-1 EOD signal (visible PRE_OPEN)
        prior_run = ScreenerRunSnapshot(
            run_id="scr-run-prev",
            screener_id="scr-pit",
            screener_name="PIT Momentum",
            spec_hash=spec.spec_hash,
            trade_date=day_prev,
            as_of_phase="POST_CLOSE",
            entry_rank_threshold=10,
            exit_rank_threshold=30,
            temporal_context=ScreenerTemporalContext(
                observation_date=day_prev,
                basis_close_date=day_prev,
                earliest_executable_date=day_d,
            ),
            candidates=(
                ScreenerCandidate(
                    instrument_id=603501,
                    ticker="603501.SH",
                    name="韦尔股份",
                    rank=9,
                    prev_rank=12,
                    stay_days=1,
                    entry_rank_threshold=10,
                    exit_rank_threshold=30,
                    score=1.10,
                ),
            ),
            created_at=_NOW,
        )
        ctx["screener_store"].save_run(prior_run)
        ctx["signal_store"].save_package(
            EodSignalPackage(
                package_id="pkg-prev",
                strategy_id="strat-1",
                strategy_version=1,
                strategy_name="Test Strategy",
                signal_date=day_prev,
                intended_trade_date=day_d,
                spec_hash="hash-1",
                created_at=_NOW,
                items=(
                    EodSignalItem(
                        signal_id="sig-prev-603501",
                        instrument_id=603501,
                        ticker="603501.SH",
                        name="韦尔股份",
                        direction="buy",
                        target_weight=0.20,
                        score=1.10,
                        rank=1,
                        reference_price=105.0,
                    ),
                ),
            )
        )

        # Baseline BEFORE inserting POST_CLOSE(D) future sentinels
        pre_open_before = ws.get_instrument_dual_context(
            603501,
            clock=QueryClock.pre_open(day_d),
        )
        assert pre_open_before.candidate_object is not None
        assert pre_open_before.candidate_object.rank == 9
        assert pre_open_before.candidate_object.screening_phase == "POST_CLOSE"
        assert pre_open_before.is_trading_day is True
        assert pre_open_before.next_trading_date == day_next.isoformat()
        ctx["reference_store"].upsert_trading_calendar(
            "SSE",
            [
                (date(2026, 12, 25), True),
                (date(2026, 12, 26), False),
                (date(2026, 12, 28), False),
                (date(2026, 12, 29), True),
            ],
        )
        weekend = ws.get_instrument_dual_context(
            688981, clock=QueryClock.pre_open(date(2026, 12, 26))
        )
        assert weekend.is_trading_day is False
        assert weekend.next_trading_date == "2026-12-29"
        missing = ws.get_instrument_dual_context(
            688981, clock=QueryClock.post_close(date(2026, 12, 31))
        )
        assert missing.is_trading_day is None
        assert missing.next_trading_date is None
        assert pre_open_before.today_plan_object is not None
        assert pre_open_before.today_plan_object.plan_id == "sig-prev-603501"

        # Insert POST_CLOSE(D) sentinel screener (rank=1) and day-D EOD signal
        # plus another instrument 688981 that ONLY appears at POST_CLOSE(D)!
        ctx["screener_store"].save_run(
            ScreenerRunSnapshot(
                run_id="scr-run-sentinel-d",
                screener_id="scr-pit",
                screener_name="PIT Momentum",
                spec_hash=spec.spec_hash,
                trade_date=day_d,
                as_of_phase="POST_CLOSE",
                entry_rank_threshold=10,
                exit_rank_threshold=30,
                temporal_context=ScreenerTemporalContext(
                    observation_date=day_d,
                    basis_close_date=day_d,
                    earliest_executable_date=day_next,
                ),
                candidates=(
                    ScreenerCandidate(
                        instrument_id=603501,
                        ticker="603501.SH",
                        name="韦尔股份",
                        rank=1,
                        prev_rank=9,
                        stay_days=2,
                        entry_rank_threshold=10,
                        exit_rank_threshold=30,
                        score=99.9,
                    ),
                    ScreenerCandidate(
                        instrument_id=688981,
                        ticker="688981.SH",
                        name="中芯国际",
                        rank=2,
                        prev_rank=None,
                        stay_days=1,
                        entry_rank_threshold=10,
                        exit_rank_threshold=30,
                        score=88.8,
                    ),
                ),
                created_at=_NOW,
            )
        )
        ctx["signal_store"].save_package(
            EodSignalPackage(
                package_id="pkg-sentinel-d",
                strategy_id="strat-1",
                strategy_version=1,
                strategy_name="Test Strategy",
                signal_date=day_d,
                intended_trade_date=day_next,
                spec_hash="hash-1",
                created_at=_NOW,
                items=(
                    EodSignalItem(
                        signal_id="sig-d-688981",
                        instrument_id=688981,
                        ticker="688981.SH",
                        name="中芯国际",
                        direction="sell",
                        target_weight=0.0,
                        score=2.5,
                        rank=2,
                        reference_price=95.0,
                    ),
                ),
            )
        )

        # Future-sentinel invariance at PRE_OPEN(D): identical to baseline!
        pre_open_after = ws.get_instrument_dual_context(
            603501,
            clock=QueryClock.pre_open(day_d),
        )
        assert pre_open_after == pre_open_before

        # Instrument 688981 has ONLY POST_CLOSE(D) data -> MUST be None at PRE_OPEN(D)!
        pre_open_688981 = ws.get_instrument_dual_context(
            688981,
            clock=QueryClock.pre_open(day_d),
        )
        assert pre_open_688981.candidate_object is None
        assert pre_open_688981.today_plan_object is None

        # Monotonicity: at POST_CLOSE(D) and PRE_OPEN(D+1), day-D sentinel IS visible!
        post_close_688981 = ws.get_instrument_dual_context(
            688981,
            clock=QueryClock.post_close(day_d),
        )
        assert post_close_688981.candidate_object is not None
        assert post_close_688981.candidate_object.rank == 2
        assert post_close_688981.today_plan_object is not None
        assert post_close_688981.today_plan_object.plan_id == "sig-d-688981"

        next_pre_open_688981 = ws.get_instrument_dual_context(
            688981,
            clock=QueryClock.pre_open(day_next),
        )
        assert next_pre_open_688981.candidate_object is not None
        assert next_pre_open_688981.candidate_object.rank == 2
        assert next_pre_open_688981.today_plan_object is not None
        assert next_pre_open_688981.today_plan_object.plan_id == "sig-d-688981"

        # D PRE_OPEN is a separate saved screening of D-1 prices. The
        # POST_CLOSE(D) run above must not shadow it in the morning.
        from dataclasses import replace

        ctx["screener_store"].save_run(
            replace(
                prior_run,
                run_id="scr-run-pre-d",
                trade_date=day_d,
                as_of_phase="PRE_OPEN",
                temporal_context=ScreenerTemporalContext(
                    observation_date=day_d,
                    basis_close_date=day_prev,
                    earliest_executable_date=day_d,
                ),
                candidates=(replace(prior_run.candidates[0], rank=7),),
            )
        )
        morning = ws.get_instrument_dual_context(
            603501, clock=QueryClock.pre_open(day_d)
        ).candidate_object
        assert morning is not None
        assert morning.screening_phase == "PRE_OPEN"
        assert morning.rank == 7
        assert morning.temporal_context.observation_date == "2026-12-15"
        assert morning.temporal_context.basis_close_date == "2026-12-14"
        assert morning.temporal_context.earliest_executable_date == "2026-12-15"

        # A D plan using yesterday's close must outrank an old plan. A D
        # post-close sentinel must not mask it even if loaded first.
        active = SignalExecutionPlanRecord(
            plan_id="smic-morning",
            account_id="manual-1",
            signal_date="2026-12-15",
            basis_close_date="2026-12-14",
            earliest_executable_date="2026-12-15",
            instrument_id=688981,
            side="buy",
            planned_shares=1600,
            plan_price=Decimal("94.80"),
            stop_price=Decimal("87.40"),
            target_price=Decimal("113.30"),
            risk_1r=Decimal("11840"),
            plan_version=1,
            status="pending",
            confirmed_pending=None,
            legs=(),
            created_at=_NOW,
            updated_at=_NOW,
        )
        store = ctx["plan_store"]
        store.save_plan(
            replace(
                active,
                plan_id="old-smic",
                signal_date="2026-12-14",
                basis_close_date="2026-12-11",
                earliest_executable_date="2026-12-14",
            )
        )
        store.save_plan(
            replace(
                active,
                plan_id="after-close",
                basis_close_date="2026-12-15",
                earliest_executable_date="2026-12-16",
            )
        )
        store.save_plan(active)
        pre = ws.get_instrument_dual_context(688981, clock=QueryClock.pre_open(day_d))
        assert pre.today_plan_object is not None
        assert pre.today_plan_object.plan_id == "smic-morning"
        assert pre.today_plan_object.planned_shares == 1600
        store.save_plan(
            replace(active, plan_id="second-account", account_id="manual-2")
        )
        ambiguous = ws.get_instrument_dual_context(
            688981, clock=QueryClock.pre_open(day_d)
        )
        assert ambiguous.today_plan_object is None
        owned = ws.get_instrument_dual_context(
            688981, clock=QueryClock.pre_open(day_d), account_id="manual-1"
        )
        assert owned.today_plan_object == pre.today_plan_object
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_watchlist_batch_upsert_is_atomic_on_invalid_item(
    tmp_path: Path,
) -> None:
    """Regression (#22): invalid row in batch_upsert leaves zero partial writes."""
    from ditto_application.exceptions import AppCommandError

    ctx = _seed_workspace(tmp_path)
    try:
        ws = MarketWorkspaceService(
            account_journal=ctx["journal"],
            market_store=ctx["market_store"],
            plan_store=ctx["plan_store"],
            screener_store=ctx["screener_store"],
            signal_store=ctx["signal_store"],
            catalog_store=ctx["catalog_store"],
            lake_query=ctx["lake_query"],
            clock_fn=lambda: _NOW,
        )
        assert ws.list_watchlist_items() == ()
        with pytest.raises(AppCommandError):
            ws.batch_upsert_watchlist_items(
                (
                    UpsertWatchlistItemCommand(
                        instrument_id=603501, sort_order=0, thesis="valid-1"
                    ),
                    UpsertWatchlistItemCommand(
                        instrument_id=688981, sort_order=1, thesis="valid-2"
                    ),
                    UpsertWatchlistItemCommand(
                        instrument_id=0, sort_order=2, thesis="invalid"
                    ),
                )
            )
        # Atomic rollback / validate-before-commit -> ZERO items persisted!
        assert ws.list_watchlist_items() == ()
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_blind_replay_rejects_duplicate_session_and_enforces_monotonic_watermark(
    tmp_path: Path,
) -> None:
    """Regression (#17): duplicate session_id fails & SQLite upsert never regresses."""
    from dataclasses import replace

    from ditto_application.exceptions import AppConflictError

    ctx = _seed_workspace(tmp_path)
    try:
        svc = _make_research_service(
            research_store=ctx["research_store"],
            lake_query=ctx["lake_query"],
            reference_store=ctx["reference_store"],
            catalog_store=ctx["catalog_store"],
        )
        bars = tuple(
            BlindReplayBar(
                bar_index=i,
                timestamp=f"2026-12-15 09:{35 + i * 5:02d}:00",
                open=100.0 + i,
                high=101.0 + i,
                low=99.0 + i,
                close=100.5 + i,
                volume=5000.0,
            )
            for i in range(6)
        )
        created = svc.create_blind_replay_session(
            CreateBlindReplaySessionCommand(
                session_id="br-fixed-id",
                account_id="manual-1",
                trade_ref="evt-dup",
                instrument_id=603501,
                entry_bar_index=1,
                bars=bars,
            )
        )
        step4 = svc.step_blind_replay_session(
            created.session_id,
            StepBlindReplayCommand(requested_step=4),
        )
        assert step4.step_view.replay_seen_watermark == 4

        # Duplicate session_id MUST fail with AppConflictError and NOT reset watermark.
        with pytest.raises(AppConflictError):
            svc.create_blind_replay_session(
                CreateBlindReplaySessionCommand(
                    session_id="br-fixed-id",
                    account_id="manual-1",
                    trade_ref="evt-dup",
                    instrument_id=603501,
                    entry_bar_index=1,
                    bars=bars,
                )
            )
        persisted = ctx["research_store"].get_blind_replay_session("br-fixed-id")
        assert persisted is not None
        assert persisted.replay_seen_watermark == 4

        # SQLite ON CONFLICT MUST preserve MAX(replay_seen_watermark, excluded)
        # even under a stale concurrent writer attempting to regress watermark to 1.
        stale_write = replace(persisted, replay_seen_watermark=1, attempt_number=1)
        after_stale = ctx["research_store"].upsert_blind_replay_session(stale_write)
        assert after_stale.replay_seen_watermark == 4
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
def test_blind_replay_supports_etf_daily_and_prefers_5m_intraday_bars(
    tmp_path: Path,
) -> None:
    """Regression (#17 & C3-backend): supports etf_daily & prefers 5m intraday bars."""
    from ditto_application.exceptions import AppCommandError
    from ditto_data.lake.writer import LakePartitionWriter
    from ditto_kernel.reference import InstrumentMasterRow

    ctx = _seed_workspace(tmp_path)
    try:
        ref_store = ctx["reference_store"]
        cat_store = ctx["catalog_store"]
        ref_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=510300,
                    vendor_code="510300.SH",
                    ticker="510300",
                    name="沪深300ETF",
                    exchange="SSE",
                    asset_class="etf",
                    list_date=date(2012, 5, 28),
                    is_active=True,
                )
            ]
        )
        writer = LakePartitionWriter(
            lake_root=tmp_path / "lake",
            catalog_store=cat_store,
        )
        etf_days = [
            date(2026, 12, 10),
            date(2026, 12, 11),
            date(2026, 12, 14),
            date(2026, 12, 15),
            date(2026, 12, 16),
        ]
        n_etf = len(etf_days)
        etf_df = pl.DataFrame(
            {
                "instrument_id": [510300] * n_etf,
                "trade_date": etf_days,
                "open": [4.0 + i * 0.05 for i in range(n_etf)],
                "high": [4.1 + i * 0.05 for i in range(n_etf)],
                "low": [3.95 + i * 0.05 for i in range(n_etf)],
                "close": [4.05 + i * 0.05 for i in range(n_etf)],
                "pre_close": [4.0 + max(i - 1, 0) * 0.05 for i in range(n_etf)],
                "volume": [100_000.0] * n_etf,
                "amount": [405_000.0] * n_etf,
                "adj_factor": [1.0] * n_etf,
                "adj_status": ["OK"] * n_etf,
                "up_limit": [
                    round((4.0 + max(i - 1, 0) * 0.05) * 1.1, 3) for i in range(n_etf)
                ],
                "down_limit": [
                    round((4.0 + max(i - 1, 0) * 0.05) * 0.9, 3) for i in range(n_etf)
                ],
                "limit_rule": ["etf_10pct"] * n_etf,
            }
        )
        writer.write_partition(
            "etf_bar_daily",
            etf_df,
            partition_key="2026",
            source="test",
        )

        # 1. Without 5m callback: ETF loads cleanly from etf_daily!
        svc_daily = _make_research_service(
            research_store=ctx["research_store"],
            lake_query=ctx["lake_query"],
            reference_store=ref_store,
            catalog_store=cat_store,
        )
        etf_daily_sess = svc_daily.create_blind_replay_session(
            CreateBlindReplaySessionCommand(
                account_id="manual-1",
                trade_ref="evt-etf-daily",
                instrument_id=510300,
                entry_bar_index=1,
            )
        )
        assert etf_daily_sess.step_view.total_bars == len(etf_days)
        assert etf_daily_sess.entry_bar_index == 1

        # 2. With 5m intraday callback: prefers 5m bars & aligns entry_bar_index!
        intraday_bars = tuple(
            BlindReplayBar(
                bar_index=i,
                timestamp=(
                    f"2026-12-14 09:{35 + i * 5:02d}:00+08:00"
                    if i < 5
                    else f"2026-12-15 09:{35 + (i - 5) * 5:02d}:00+08:00"
                ),
                open=4.0 + i * 0.01,
                high=4.02 + i * 0.01,
                low=3.99 + i * 0.01,
                close=4.01 + i * 0.01,
                volume=10_000.0,
            )
            for i in range(10)
        )

        def _fake_5m_loader(
            *,
            instrument_id: int,
            ticker: str,
            start_date: date | None,
            end_date: date | None,
            as_of_date: date,
        ) -> tuple[BlindReplayBar, ...]:
            _ = (instrument_id, ticker, start_date, end_date, as_of_date)
            return intraday_bars

        svc_5m = ResearchWorkspaceService(
            research_store=ctx["research_store"],
            factor_lab=FactorLabService(
                panel_builder=FactorPanelBuilder(
                    lake_query=ctx["lake_query"],
                    reference_store=ref_store,
                    catalog_store=cat_store,
                )
            ),
            lake_query=ctx["lake_query"],
            catalog_store=cat_store,
            clock_fn=lambda: _NOW,
            intraday_bar_loader=_fake_5m_loader,
        )
        sess_5m = svc_5m.create_blind_replay_session(
            CreateBlindReplaySessionCommand(
                account_id="manual-1",
                trade_ref="evt-etf-5m",
                instrument_id=510300,
                entry_bar_index=0,
                start_date=date(2026, 12, 15),
                end_date=date(2026, 12, 15),
            )
        )
        assert sess_5m.step_view.total_bars == 10
        assert sess_5m.entry_bar_index == 5
        assert sess_5m.step_view.current_step == 5
        assert len(sess_5m.step_view.visible_bars) == 6

        # A cache hit on later days cannot move the original entry forward.
        daily = svc_5m.create_blind_replay_session(
            CreateBlindReplaySessionCommand(
                account_id="manual-1",
                trade_ref="evt-before-minute-cache",
                instrument_id=510300,
                start_date=date(2026, 12, 11),
                end_date=date(2026, 12, 15),
                as_of_date=date(2026, 12, 15),
            )
        )
        assert daily.entry_bar_index == 1
        assert daily.step_view.total_bars == 4
        assert [bar.timestamp for bar in daily.step_view.visible_bars] == [
            "2026-12-10",
            "2026-12-11",
        ]

        # Warm-up only, or a gap between two trading days, must not persist a session.
        for day in (12, 17):
            with pytest.raises(AppCommandError) as exc:
                svc_5m.create_blind_replay_session(
                    CreateBlindReplaySessionCommand(
                        account_id="manual-1",
                        trade_ref="evt-no-entry-day",
                        instrument_id=510300,
                        start_date=date(2026, 12, day),
                        end_date=date(2026, 12, 17),
                    )
                )
            assert exc.value.error_code == "BLIND_REPLAY_NO_BARS"
        assert all(
            session.trade_ref != "evt-no-entry-day"
            for session in svc_5m.list_blind_replay_sessions(account_id="manual-1")
        )
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.pit
@pytest.mark.integration
def test_calendar_retains_source_disclosures_and_reads_only_selected_long_detail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _seed_workspace(tmp_path)
    ann = date(2026, 12, 14)
    avail = date(2026, 12, 15)
    unlock = date(2027, 1, 4)
    holder = "独立持有人、" * 55000
    common = {
        "instrument_id": 688981,
        "ann_date": ann,
        "available_date": avail,
        "is_cancelled": False,
    }
    earn = {
        "event_key": "company:forecast:2026-12-31",
        "period_end_date": date(2026, 12, 31),
        "event_type": "forecast",
        **common,
    }
    first = {**earn, "update_flag": 0, "summary": "首次"}
    revised = {**earn, "update_flag": 1, "summary": "同日更新"}
    buyback = {**common, "stage": "完成", "expiration_date": None}
    plan = {**common, "stage": "预案", "cutoff_date": None, "event_key": "unresolved"}
    frames = {
        "fin_earnings_events": pl.DataFrame(
            [
                first,
                first,
                revised,
                {
                    **first,
                    "event_key": "other-quarter",
                    "period_end_date": date(2026, 9, 30),
                    "summary": "同日其他报告期",
                },
            ]
        ),
        "corp_repurchase_events": pl.DataFrame(
            [
                {**buyback, "event_key": "one", "cutoff_date": date(2026, 11, 30)},
                {**buyback, "event_key": "two", "cutoff_date": date(2026, 12, 12)},
                {**plan, "expiration_date": None, "amount": None},
                {**plan, "expiration_date": date(2027, 11, 30), "amount": 12700.0},
            ]
        ),
        "corp_share_unlock_events": pl.DataFrame(
            [
                {
                    **common,
                    "event_key": "unlock",
                    "unlock_date": unlock,
                    "unlock_shares": 123.0,
                    "holder_name": holder,
                    "share_type": "定增",
                }
            ]
        ),
    }
    generation = 7

    def read(
        _lake: object, key: str, *, clock: QueryClock, **_args: object
    ) -> pl.DataFrame:
        frame = frames.get(key)
        if frame is None:
            return pl.DataFrame()
        return frame.filter(pl.col("available_date") <= clock.as_of_date)

    monkeypatch.setattr(type(ctx["lake_query"]), "query", read)
    monkeypatch.setattr(
        type(ctx["lake_query"]), "latest_generation_id", lambda _lake: generation
    )
    svc = MarketsCalendarService(
        lake_query=ctx["lake_query"],
        reference_store=ctx["reference_store"],
        account_journal=ctx["journal"],
        plan_store=ctx["plan_store"],
        market_store=ctx["market_store"],
    )
    clock = QueryClock.pre_open(avail)

    def events(day: date):
        return [
            e
            for e in svc.get_calendar(start_date=day, end_date=day, clock=clock).events
            if e.source == "lake_corporate"
        ]

    try:
        rows = events(ann)
        assert len(rows) == 7
        assert len({e.event_id for e in rows}) == 7
        assert all(len(e.event_id) <= 56 for e in rows)
        forecasts = [e for e in rows if e.category == "earnings"]
        assert len({e.source_group for e in forecasts}) == 2
        assert {e.disclosure_status for e in forecasts} == {
            "superseded",
            "revision",
            "disclosure",
        }
        assert sum(e.disclosure_status == "unresolved" for e in rows) == 2
        assert {e.summary for e in rows if e.category == "repurchase"} == {
            "来源标注“完成” · 办结待核 · 进度截至 2026-11-30",
            "来源标注“完成” · 办结待核 · 进度截至 2026-12-12",
            "预案",
            "预案 · 期限至 2027-11-30",
        }
        for key, frame in frames.items():
            frames[key] = frame.reverse()
        assert {e.summary: e.event_id for e in events(ann)} == {
            e.summary: e.event_id for e in rows
        }
        frames["fin_earnings_events"] = frames["fin_earnings_events"].with_columns(
            pl.lit("译文").alias("summary")
        )
        assert {e.event_id for e in events(ann)} == {e.event_id for e in rows}
        # Change only the later stage of the same plan, on the same announcement day.
        progress = {**buyback, "event_key": "same", "stage": "实施", "amount": 1500.0}
        for stage, label, competing in (
            ("实施", "实施", True),
            ("完成", "来源标注“完成” · 办结待核", True),
            (" 完成 ", "来源标注“ 完成 ” · 办结待核", True),
            ("", "股份回购公告", False),
            ("  ", "股份回购公告 · 来源阶段“  ”待核", False),
        ):
            frames["corp_repurchase_events"] = pl.DataFrame(
                [
                    {**progress, "cutoff_date": date(2026, 11, 30)},
                    {**progress, "cutoff_date": date(2026, 12, 12), "stage": stage},
                ]
            )
            pair = [e for e in events(ann) if e.category == "repurchase"]
            assert len({e.event_id for e in pair}) == len(pair) == 2
            assert {e.summary for e in pair} == {
                "实施 · 进度截至 2026-11-30",
                f"{label} · 进度截至 2026-12-12",
            }
            assert {e.disclosure_status for e in pair} == {
                "unresolved" if competing else "disclosure"
            }
        [item] = events(unlock)
        assert len(item.summary) <= 96
        assert len(item.event_id) <= 56
        assert item.has_full_summary
        assert item.float_share == 123

        def read_detail(key: str):
            return svc.get_calendar_detail(
                event_id=key,
                category="share_unlock",
                event_date=unlock,
                clock=clock,
                lake_generation_id=7,
            )

        assert read_detail(item.event_id).summary == "定增 · " + holder
        with pytest.raises(AppNotFoundError):
            read_detail("lake:share_unlock:688981:2027-01-04:old-link")
        generation = 8
        with pytest.raises(AppConflictError):
            read_detail(item.event_id)
        frames["corp_share_unlock_events"] = frames[
            "corp_share_unlock_events"
        ].with_columns(pl.lit("新名单").alias("holder_name"))
        assert events(unlock)[0].event_id == item.event_id
        # New notice visible after the intervening holiday, for a future economic day.
        next_day = date(2026, 12, 21)
        initial = frames["corp_share_unlock_events"].with_columns(
            pl.lit(next_day).alias("superseded_date")
        )
        revision = initial.with_columns(
            pl.lit(date(2026, 12, 18)).alias("ann_date"),
            pl.lit(next_day).alias("available_date"),
            pl.lit(date.max).alias("superseded_date"),
            pl.lit(321.0).alias("unlock_shares"),
        )
        frames["corp_share_unlock_events"] = pl.concat([initial, revision])
        clock = QueryClock.pre_open(date(2026, 12, 20))
        assert events(unlock)[0].float_share == 123
        clock = QueryClock.pre_open(next_day)
        [corrected] = events(unlock)
        assert corrected.float_share == 321
        assert corrected.event_id == item.event_id
        frames["corp_share_unlock_events"] = pl.concat(
            [initial, revision.with_columns(pl.lit(True).alias("is_cancelled"))]
        )
        assert events(unlock) == []
        conflicting = {
            **common,
            "stage": "实施",
            "ex_date": unlock,
            "event_key": "div1",
            "imp_ann_date": ann,
            "stock_div_per_share": 0.0,
            "cash_div_per_share_pretax": 0.1,
        }
        frames["corp_dividend_events"] = pl.DataFrame(
            [
                conflicting,
                {**conflicting, "event_key": "div2", "cash_div_per_share_pretax": 0.2},
            ]
        )
        uncertain = svc.get_calendar(start_date=unlock, end_date=unlock, clock=clock)
        assert uncertain.unavailable_sources == ("dividend",)
        assert uncertain.active_holding_alert_count is None
        assert not svc.get_calendar(
            start_date=ann, end_date=ann, clock=clock
        ).unavailable_sources
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.pit
@pytest.mark.integration
def test_calendar_limits_work_to_whole_disclosure_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trade siblings use their notice date. Dividends use their effective date."""
    ctx = _seed_workspace(tmp_path)
    ann = date(2026, 12, 14)
    revised = date(2026, 12, 16)
    target = date(2027, 1, 4)
    old = date(2026, 11, 23)
    trade = {
        "instrument_id": 688981,
        "ann_date": ann,
        "available_date": date(2026, 12, 15),
        "trade_direction": "减持",
        "holder_name": "同一股东",
        "event_key": "summary",
        "begin_date": date(2026, 11, 1),
        "close_date": date(2026, 12, 13),
        "post_trade_shares": None,
    }
    div = {
        "instrument_id": 688981,
        "ann_date": ann,
        "imp_ann_date": ann,
        "available_date": date(2026, 12, 15),
        "stage": "实施",
        "ex_date": target,
        "event_key": "div1",
        "stock_div_per_share": 0.0,
        "cash_div_per_share_pretax": 0.1,
        "is_cancelled": False,
        "superseded_date": revised,
    }
    all_rows = {
        "corp_insider_trade_events": pl.DataFrame(
            [
                trade,
                {
                    **trade,
                    "event_key": "one",
                    "begin_date": old,
                    "close_date": old,
                    "post_trade_shares": 11,
                },
                {
                    **trade,
                    "event_key": "two",
                    "begin_date": date(2026, 12, 3),
                    "close_date": date(2026, 12, 3),
                    "post_trade_shares": 10,
                },
                {
                    **trade,
                    "ann_date": old,
                    "available_date": date(2026, 11, 24),
                    "event_key": "outside",
                    "close_date": old,
                },
            ]
        ),
        "corp_dividend_events": pl.DataFrame(
            [
                div,
                {
                    **div,
                    "superseded_date": None,
                    "available_date": revised,
                    "cash_div_per_share_pretax": 0.2,
                },
                {
                    **div,
                    "superseded_date": None,
                    "event_key": "other",
                    "ex_date": date(2027, 2, 2),
                },
            ]
        ),
    }

    def visible(
        _lake: object, key: str, *, clock: QueryClock, **_options: object
    ) -> pl.DataFrame:
        frame = all_rows.get(key)
        return (
            pl.DataFrame()
            if frame is None
            else frame.filter(pl.col("available_date") <= clock.as_of_date)
        )

    monkeypatch.setattr(type(ctx["lake_query"]), "query", visible)
    svc = MarketsCalendarService(
        lake_query=ctx["lake_query"],
        reference_store=ctx["reference_store"],
        account_journal=ctx["journal"],
        plan_store=ctx["plan_store"],
        market_store=ctx["market_store"],
    )

    def events(day: date, asof: date, kind: str):
        view = svc.get_calendar(
            start_date=day, end_date=day, clock=QueryClock.pre_open(asof)
        )
        assert not view.unavailable_sources
        return [evt for evt in view.events if evt.category == kind]

    try:
        with patch.object(
            calendar_workspace,
            "classify_holder_trade_stage",
            wraps=calendar_workspace.classify_holder_trade_stage,
        ) as classify:
            trades = events(ann, revised, "holder_trade")
        assert len(trades) == 3
        assert sum("[汇总]" in e.summary for e in trades) == 1
        assert classify.call_args.args[0].height == 3
        with patch.object(
            calendar_workspace,
            "resolve_implemented_dividends",
            wraps=calendar_workspace.resolve_implemented_dividends,
        ) as resolve:
            [prior] = events(target, date(2026, 12, 15), "dividend")
            [changed] = events(target, revised, "dividend")
        assert "0.1000" in prior.summary
        assert "0.2000" in changed.summary
        assert [call.args[0].height for call in resolve.call_args_list] == [1, 1]
        all_rows["corp_dividend_events"] = all_rows[
            "corp_dividend_events"
        ].with_columns((pl.col("available_date") == revised).alias("is_cancelled"))
        assert events(target, revised, "dividend") == []
    finally:
        ctx["trading_pool"].close_all()
        ctx["meta_pool"].close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_calendar_keeps_unassigned_repurchase_progress_distinct() -> None:
    first, second = date(2026, 4, 1), date(2026, 4, 10)
    raw = pl.DataFrame(
        {
            "instrument_id": [1] * 4,
            "ann_date": [first, first, second, second],
            "stage": ["预案", "预案", "实施", "实施"],
            "cutoff_date": [None, None, date(2026, 4, 7), date(2026, 4, 9)],
            "expiration_date": [date(2027, 3, 30), None, None, None],
        }
    )
    tagged = sessionize_repurchase_events(raw)
    notices = monthly_notices(
        classify_and_dedup_repurchases(tagged),
        start=first,
        end=second,
        as_of=second,
        earnings=False,
    )
    assert notices["event_key"].n_unique() == 4
    assert notices["_ambiguous"].to_list() == [True] * 4
