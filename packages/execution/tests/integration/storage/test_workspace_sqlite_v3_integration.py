"""Real SQLite CRUD & Tier-1 backup/restore tests for 11 N3 workspace tables."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

import pytest
from ditto_analysis.storage.sqlite.research import SqliteResearchWorkspaceStore
from ditto_analysis.workspace import (
    BlindReplaySessionRecord,
    FalsifiedHypothesisRecord,
    PrivateResearchNoteRecord,
    ResearchStudyDraftRecord,
    SavedComparisonEvidenceRecord,
)
from ditto_execution.contracts import (
    CalendarCustomEventRecord,
    ConfirmedPendingLegRecord,
    InstrumentObservationRecord,
    OrderDraftBatchRecord,
    SignalExecutionPlanRecord,
    SignalPlanFillLegRecord,
    WatchlistItemRecord,
)
from ditto_execution.storage.sqlite.market_workspace import SqliteMarketWorkspaceStore
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_platform.foundation import (
    SQLiteClient,
    SQLitePool,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupLayout,
    WorkstationBackupService,
    WorkstationBackupSpec,
)

_LOCAL_BACKUP_SPEC = WorkstationBackupSpec(
    all_dbs=("workstation", "reference", "lake_catalog"),
    default_core_dbs=("workstation", "reference"),
    db_relative_paths={
        "workstation": Path("workstation/workstation.sqlite"),
        "reference": Path("reference/reference.sqlite"),
        "lake_catalog": Path("catalog/lake_catalog.sqlite"),
    },
    attachments_relpath=Path("workstation/attachments"),
    artifacts_relpath=Path("strategy-artifacts"),
    artifacts_member_prefix="strategy-artifacts",
    backup_dir_relpath=Path("backups/workstation"),
    server_lock_relpath=Path("runtime/.server.lock"),
    archive_prefix="ditto",
    env_enabled_dbs="DITTO_BACKUP_ENABLED_DBS",
    env_max_dir_bytes="DITTO_BACKUP_MAX_DIR_BYTES",
    env_min_free_bytes="DITTO_BACKUP_MIN_FREE_BYTES",
)


def _backup_layout(root: Path) -> WorkstationBackupLayout:
    return WorkstationBackupLayout(state_root=root, spec=_LOCAL_BACKUP_SPEC)


_T0 = datetime(2026, 12, 16, 9, 30, tzinfo=UTC)
_T1 = _T0 + timedelta(minutes=15)


class _FakeUsage(NamedTuple):
    total: int
    used: int
    free: int


def _seed_n3a_tables(plan_store: SqliteSignalExecutionPlanStore) -> None:
    plan_store.save_plan(
        SignalExecutionPlanRecord(
            plan_id="plan-n3a",
            account_id="manual-1",
            signal_date="2026-12-15",
            basis_close_date="2026-12-15",
            earliest_executable_date="2026-12-16",
            instrument_id=603501,
            side="sell",
            planned_shares=700,
            plan_price=Decimal("106.90"),
            stop_price=Decimal("98.50"),
            target_price=Decimal("125.00"),
            risk_1r=Decimal("5880.00"),
            plan_version=2,
            status="partially_booked",
            confirmed_pending=ConfirmedPendingLegRecord(
                shares=200,
                price=Decimal("107.20"),
                executed_at="10:35:00",
                confirmed_at=_T1,
            ),
            legs=(
                SignalPlanFillLegRecord(
                    leg_id="leg-1",
                    plan_id="plan-n3a",
                    leg_seq=1,
                    manual_entry_id="evt-1",
                    shares=300,
                    price=Decimal("106.90"),
                    executed_at="10:15:00",
                    status="active",
                    reversal_entry_id=None,
                    created_at=_T0,
                ),
            ),
            created_at=_T0,
            updated_at=_T1,
        )
    )
    plan_store.save_draft_batch(
        OrderDraftBatchRecord(
            batch_id="batch-1",
            account_id="manual-1",
            signal_date="2026-12-15",
            items=({"plan_id": "plan-n3a", "shares": 300},),
            cash_summary={"available_cash": 29760.0},
            created_at=_T0,
            updated_at=_T1,
        )
    )


def _seed_n3b_tables(market_store: SqliteMarketWorkspaceStore) -> None:
    imported_1, skipped_1, _items = market_store.import_legacy_watchlist_items(
        (
            WatchlistItemRecord(
                instrument_id=688981,
                sort_order=0,
                planned_entry=95.64,
                planned_stop=90.00,
                planned_target=112.00,
                thesis="Wafer cycle inflection",
                invalidation_condition="Close < 90.00",
                created_at=_T0,
                updated_at=_T0,
            ),
            WatchlistItemRecord(
                instrument_id=603501,
                sort_order=1,
                planned_entry=102.0,
                planned_stop=96.0,
                planned_target=120.0,
                thesis="CIS rebound",
                invalidation_condition="Break 20d low",
                created_at=_T0,
                updated_at=_T0,
            ),
        )
    )
    assert (imported_1, skipped_1) == (2, 0)
    # Re-importing the exact same items must be idempotent.
    imported_2, skipped_2, _items2 = market_store.import_legacy_watchlist_items(
        (
            WatchlistItemRecord(
                instrument_id=688981,
                sort_order=99,
                planned_entry=1.0,
                planned_stop=None,
                planned_target=None,
                thesis="should-not-overwrite",
                invalidation_condition="",
                created_at=_T1,
                updated_at=_T1,
            ),
        )
    )
    assert (imported_2, skipped_2) == (0, 1)

    market_store.save_observation(
        InstrumentObservationRecord(
            observation_id="obs-1",
            instrument_id=688981,
            observation_ts=_T0,
            basis_close_date="2026-12-15",
            earliest_executable_date="2026-12-16",
            source_view="screener",
            thesis="Entered #8 crossing K1",
            invalidation_condition="Drop below #30",
        )
    )
    market_store.upsert_calendar_custom_event(
        CalendarCustomEventRecord(
            event_id="cal-custom-1",
            event_date="2026-12-22",
            title="SMIC Q4 guidance call",
            category="research_memo",
            instrument_id=688981,
            notes="Check utilization rate",
            created_at=_T0,
            updated_at=_T0,
        )
    )


def _seed_n3c_tables(research_store: SqliteResearchWorkspaceStore) -> None:
    research_store.upsert_study_draft(
        ResearchStudyDraftRecord(
            study_id="study-1",
            preset_key="mom_20d_vol",
            formula="cs_rank(ts_pct_change(close, 20))",
            universe_scope="csi800",
            date_start="2025-01-01",
            date_end="2026-12-15",
            cost_bps=15.0,
            question_type="crash_breadth",
            regime_highlight="crash",
            validation_scope="failed_only_2of3",
            ablated_months_json='["2026-02","2026-07"]',
            observation_months_json='["2026-03","2026-09"]',
            active_month="2026-09",
            trial_max_weight=0.08,
            checked_at="2026-12-15T15:30:00+08:00",
            origin_snapshot_json='{"source":"factor_lab"}',
            updated_at=_T1,
        )
    )
    research_store.save_falsified_hypothesis(
        FalsifiedHypothesisRecord(
            hypothesis_id="hyp-1",
            formula="cs_rank(turnover_5d)",
            universe_scope="csi1000",
            evidence_summary="Decays sharply after 3d cost drag",
            archived_date="2026-12-15",
            created_at=_T0,
        )
    )
    research_store.save_comparison_evidence(
        SavedComparisonEvidenceRecord(
            evidence_id="evi-1",
            baseline_run_id="run-base",
            variant_run_id="run-var",
            active_tab="divergence",
            cursor_date="2026-10-12",
            zoom_start="2026-10-08",
            zoom_end="2026-10-20",
            snapshot_readings_json='{"same_day_diff_pp":1.42}',
            user_judgment="Variant exited weak semi name before gap down",
            created_at=_T0,
        )
    )
    research_store.upsert_private_note(
        PrivateResearchNoteRecord(
            note_id="note-1",
            snapshot_as_of_date="2026-09-30",
            subject_type="backtest",
            subject_id="run-base",
            content="Snapshot observation only",
            updated_at=_T0,
        )
    )
    locked_json = '{"step":16,"action":"trim_half","rationale":"Rewound check"}'
    bars_json = (
        '[{"bar_index":0,"timestamp":"09:35","open":100,"high":101,'
        '"low":99,"close":100.5,"volume":1000}]'
    )
    research_store.upsert_blind_replay_session(
        BlindReplaySessionRecord(
            session_id="br-1",
            account_id="manual-1",
            trade_ref="evt-1",
            instrument_id=603501,
            entry_bar_index=12,
            replay_seen_watermark=18,
            step_drafts_json='{"15":{"note":"Hold above VWAP"}}',
            locked_decision_json=locked_json,
            judgment_caliber="rewind_review",
            revealed_outcome_json='{"subsequent_return_pct":-2.4}',
            bars_snapshot_json=bars_json,
            attempt_number=1,
            created_at=_T0,
            updated_at=_T1,
        )
    )


def _seed_all_11_n3_tables(trading_path: Path) -> None:
    pool = SQLitePool(str(trading_path))
    try:
        client = SQLiteClient(pool)
        _seed_n3a_tables(SqliteSignalExecutionPlanStore(client, ensure_schema=True))
        _seed_n3b_tables(SqliteMarketWorkspaceStore(client, ensure_schema=True))
        _seed_n3c_tables(SqliteResearchWorkspaceStore(client, ensure_schema=True))
    finally:
        pool.close_all()


def _assert_all_11_restored_tables(sandbox_root: Path) -> None:
    restored_pool = SQLitePool(str(sandbox_root / "workstation" / "workstation.sqlite"))
    try:
        r_client = SQLiteClient(restored_pool)
        r_plans = SqliteSignalExecutionPlanStore(r_client, ensure_schema=False)
        r_market = SqliteMarketWorkspaceStore(r_client, ensure_schema=False)
        r_research = SqliteResearchWorkspaceStore(r_client, ensure_schema=False)

        restored_plan = r_plans.get_plan("plan-n3a")
        assert restored_plan is not None
        assert len(restored_plan.legs) == 1
        assert restored_plan.confirmed_pending is not None
        assert r_plans.get_draft_batch("batch-1") is not None

        wl = r_market.list_watchlist_items()
        assert [w.instrument_id for w in wl] == [688981, 603501]
        assert wl[0].thesis == "Wafer cycle inflection"
        assert wl[0].planned_entry == pytest.approx(95.64)

        obs = r_market.list_observations(instrument_id=688981)
        assert len(obs) == 1
        assert obs[0].observation_id == "obs-1"

        cal = r_market.list_calendar_custom_events()
        assert len(cal) == 1
        assert cal[0].title == "SMIC Q4 guidance call"

        draft = r_research.get_study_draft("study-1")
        assert draft is not None
        assert draft.validation_scope == "failed_only_2of3"
        assert draft.active_month == "2026-09"

        hyps = r_research.list_falsified_hypotheses()
        assert len(hyps) == 1
        assert hyps[0].hypothesis_id == "hyp-1"

        evis = r_research.list_comparison_evidences()
        assert len(evis) == 1
        assert evis[0].evidence_id == "evi-1"

        notes = r_research.list_private_notes(snapshot_as_of_date="2026-09-30")
        assert len(notes) == 1
        assert notes[0].content == "Snapshot observation only"

        sess = r_research.get_blind_replay_session("br-1")
        assert sess is not None
        assert sess.replay_seen_watermark == 18
        assert sess.judgment_caliber == "rewind_review"
    finally:
        restored_pool.close_all()


@pytest.mark.integration
def test_tier1_core_backup_and_sandbox_restore_preserves_all_11_n3_tables(
    tmp_path: Path,
) -> None:
    """Tier-1 `--profile core` backup & sandbox restore preserves all 11 N3 tables."""
    state_root = tmp_path / "state_root"
    workstation_path = state_root / "workstation" / "workstation.sqlite"
    workstation_path.parent.mkdir(parents=True, exist_ok=True)
    _seed_all_11_n3_tables(workstation_path)

    # Run Tier-1 `--profile core` hot backup.
    backup_svc = WorkstationBackupService(
        _backup_layout(state_root),
        db_paths={"workstation": workstation_path},
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = backup_svc.backup(profile="core", dbs=("workstation",))
    assert receipt.status == "completed"
    assert receipt.included_dbs == ("workstation",)
    assert receipt.archive_path is not None

    # Wipe workstation.sqlite and restore into fresh sandbox.
    sandbox_root = tmp_path / "sandbox_restore"
    sandbox_root.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(state_root / "workstation")
    restore_svc = WorkstationBackupService(
        _backup_layout(sandbox_root),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    restore_receipt = restore_svc.restore(Path(receipt.archive_path))
    assert restore_receipt.restored_dbs == ("workstation",)
    _assert_all_11_restored_tables(sandbox_root)
