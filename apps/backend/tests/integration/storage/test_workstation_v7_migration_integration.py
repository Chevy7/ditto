"""Seam integration test for local-221 G5C workstation.sqlite v6 -> v7 migration.

Verifies:
1. Pre-migration online backup + SHA-256 sidecar creation & integrity_check.
2. All 51 workstation tables reach ISO/IEC 11179-5 singular names & 100% STRICT
   (and combined with reference v3 + lake_catalog v2 = 64 singular STRICT tables).
3. Exact 7 compact tables use STRICT, WITHOUT ROWID; JSON-heavy tables keep rowid.
4. 100% row-count conservation, lossless ledger event-hash replay, GENERATED
   STORED columns, and AUTOINCREMENT continuity across v6 -> v7.
5. Defensive pre-existing renamed table folding preserves colliding rows.
6. Every FOREIGN KEY across all 51 tables has a leading child index, and the
   redundant idx_universe_rebalances_date index is removed.
7. EXPLAIN QUERY PLAN verifies index hits on all 3 new FK leading indexes,
   all 3 new hot-path Partial Indexes, and clustered WITHOUT ROWID PK lookups.
8. Idempotent re-run at v7 creates no extra backup and keeps user_version == 7.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from ditto_apps.registry.infra.workstation_storage import (
    WORKSTATION_SQLITE_MIGRATIONS,
    initialize_workstation_storage,
    record_workstation_maintenance_marker,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_platform.foundation import (
    SQLiteClient,
    SQLitePool,
    read_sqlite_user_version,
    run_sqlite_migrations,
)
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)

pytestmark = [pytest.mark.integration]

_EXPECTED_WITHOUT_ROWID_TABLES: frozenset[str] = frozenset(
    {
        "alert_preference",
        "paper_auto_follow_binding",
        "strategy_portfolio_member",
        "universe_constituent",
        "universe_constituent_prior_metadata",
        "universe_rebalance",
        "workstation_maintenance_marker",
    }
)

_RETIRED_V6_PLURAL_TABLES: frozenset[str] = frozenset(
    {
        "reconciliation_repair_actions",
        "ledger_accounts",
        "ledger_events",
        "paper_sessions",
        "paper_session_mutations",
        "paper_executions",
        "paper_reconciliations",
        "paper_auto_follow_bindings",
        "signal_execution_plans",
        "signal_plan_fill_legs",
        "order_draft_batches",
        "signal_vetoes",
        "watchlist_items",
        "instrument_observations",
        "calendar_custom_events",
        "research_study_drafts",
        "falsified_hypotheses",
        "private_research_notes",
        "blind_replay_sessions",
        "strategy_specs",
        "eod_signal_packages",
        "strategy_portfolios",
        "strategy_portfolio_members",
        "screener_watched_filters",
        "screener_saved_runs",
        "backtest_runs",
        "backtest_run_checkpoints",
        "backtest_artifacts",
        "custom_factors",
        "external_alpha_signals",
        "universes",
        "universe_constituents",
        "universe_membership_observations",
        "universe_rebalances",
        "next_day_plans",
        "research_judgments",
        "account_period_reviews",
        "risk_events",
        "risk_state_snapshots",
        "daily_risk_reports",
        "alert_preferences",
        "workstation_maintenance_markers",
    }
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _seed_v6_workstation(ws_path: Path) -> str:
    """Create a populated v6 workstation.sqlite covering all FKs & WITHOUT ROWID."""
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    v1_to_v6 = tuple(m for m in WORKSTATION_SQLITE_MIGRATIONS if m.version <= 6)
    pool = SQLitePool(str(ws_path))
    try:
        conn = pool.get_connection()
        run_sqlite_migrations(conn, v1_to_v6)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 6

        now_z = "2026-06-01T08:00:00Z"
        # Ledger parent + child
        conn.execute(
            """
            INSERT INTO ledger_accounts (
                account_id, account_kind, account_name, opened_at, currency
            ) VALUES ('manual-1', 'manual', 'Primary Manual', ?, 'CNY')
            """,
            (now_z,),
        )
        ev_payload = json.dumps(
            {
                "event_id": "ev-v6-001",
                "account_id": "manual-1",
                "event_type": AccountEventType.BUY.value,
                "trade_date": "2026-06-01",
                "created_at": now_z,
                "idempotency_key": "k-v6-1",
                "instrument_id": 600519,
                "ts_code": "600519.SH",
                "shares": 100,
                "price": "1500.00",
            },
            sort_keys=True,
        )
        ev_hash = hashlib.sha256(ev_payload.encode("utf-8")).hexdigest()
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_id, account_id, idempotency_key, event_hash, payload_json
            ) VALUES ('ev-v6-001', 'manual-1', 'k-v6-1', ?, ?)
            """,
            (ev_hash, ev_payload),
        )

        # Paper session + all 3 child tables + auto-follow binding (WITHOUT ROWID)
        ps_payload = json.dumps(
            {
                "session_id": "ps-1",
                "account_id": "paper:s1",
                "strategy_id": "s1",
                "trade_date": "2026-06-01",
                "status": "open",
            },
            sort_keys=True,
        )
        conn.execute(
            "INSERT INTO paper_sessions (session_id, revision, payload_json) "
            "VALUES ('ps-1', 1, ?)",
            (ps_payload,),
        )
        conn.execute(
            """
            INSERT INTO paper_session_mutations (
                session_id, idempotency_key, action, request_hash, payload_json
            ) VALUES ('ps-1', 'm-1', 'open', 'rh-1', '{}')
            """
        )
        conn.execute(
            """
            INSERT INTO paper_executions (
                execution_id, session_id, idempotency_key, request_hash, payload_json
            ) VALUES ('px-1', 'ps-1', 'ex-1', 'rh-ex-1', '{}')
            """
        )
        conn.execute(
            """
            INSERT INTO paper_reconciliations (
                reconciliation_id, session_id, payload_json
            ) VALUES ('pr-1', 'ps-1', '{}')
            """
        )
        conn.execute(
            """
            INSERT INTO paper_auto_follow_bindings (
                account_id, strategy_id, auto_follow, price_mode,
                slippage_bps, updated_at
            ) VALUES ('paper:s1', 's1', 1, 'next_open', 2.0, ?)
            """,
            (now_z,),
        )

        # Signal execution plan + fill leg + repair action (pending + approved)
        conn.execute(
            """
            INSERT INTO signal_execution_plans (
                plan_id, account_id, signal_date, basis_close_date,
                earliest_executable_date, instrument_id, ticker, side,
                planned_shares, plan_price, plan_version, status,
                created_at, updated_at
            ) VALUES (
                'plan-1', 'manual-1', '2026-06-01', '2026-06-01',
                '2026-06-02', 600519, '600519.SH', 'buy',
                100, '1500.00', 1, 'pending', ?, ?
            )
            """,
            (now_z, now_z),
        )
        conn.execute(
            """
            INSERT INTO signal_plan_fill_legs (
                leg_id, plan_id, leg_seq, manual_entry_id, shares, price,
                executed_at, status, created_at
            ) VALUES (
                'leg-1', 'plan-1', 1, 'ev-v6-001', 100, '1500.00', ?, 'active', ?
            )
            """,
            (now_z, now_z),
        )
        conn.execute(
            """
            INSERT INTO reconciliation_repair_actions (
                action_id, report_id, account_id, trade_date, action_index,
                action_type, mismatch_type, status, order_id, priority,
                requires_manual_review, reason, created_at
            ) VALUES (
                'act-1', 'rep-1', 'manual-1', '2026-06-01', 0,
                'import_broker_fill', 'missing_fill', 'pending_review',
                'ord-1', 'high', 1, 'check', ?
            )
            """,
            (now_z,),
        )

        # Strategy spec (active + draft), portfolio + member (WITHOUT ROWID),
        # backtest run (pending + completed)
        conn.execute(
            """
            INSERT INTO strategy_specs (
                strategy_id, version, state, spec_hash, auto_follow_paper,
                paper_price_mode, created_at, updated_at, payload_json
            ) VALUES ('s1', 1, 'active', 'h1', 1, 'next_open', ?, ?, '{}')
            """,
            (now_z, now_z),
        )
        conn.execute(
            """
            INSERT INTO strategy_specs (
                strategy_id, version, state, spec_hash, auto_follow_paper,
                paper_price_mode, created_at, updated_at, payload_json
            ) VALUES ('s1', 2, 'draft', 'h2', 0, 'next_open', ?, ?, '{}')
            """,
            (now_z, now_z),
        )
        conn.execute(
            """
            INSERT INTO strategy_portfolios (
                portfolio_id, name, weighting_mode, rebalance_sync_mode,
                status, created_at, updated_at
            ) VALUES ('sp-1', 'Core', 'fixed', 'unified', 'active', ?, ?)
            """,
            (now_z, now_z),
        )
        conn.execute(
            """
            INSERT INTO strategy_portfolio_members (
                portfolio_id, strategy_id, fixed_weight, enabled
            ) VALUES ('sp-1', 's1', 1.0, 1)
            """
        )
        conn.execute(
            """
            INSERT INTO backtest_runs (
                run_id, strategy_id, strategy_version, mode, status, started_at
            ) VALUES ('bt-1', 's1', 1, 'backtest', 'running', ?)
            """,
            (now_z,),
        )

        # Universe + all 4 child tables (3 WITHOUT ROWID + 1 rowid)
        conn.execute(
            """
            INSERT INTO universes (
                universe_id, name, universe_type, created_at
            ) VALUES ('u-1', 'Core 300', 'custom', ?)
            """,
            (now_z,),
        )
        conn.execute(
            """
            INSERT INTO universe_constituents (
                universe_id, instrument_id, ticker, effective_from, created_at
            ) VALUES ('u-1', 600519, '600519.SH', '2026-01-01', ?)
            """,
            (now_z,),
        )
        conn.execute(
            """
            INSERT INTO universe_membership_observations (
                universe_id, instrument_id, effective_from, known_at, known_at_source
            ) VALUES ('u-1', 600519, '2026-01-01', ?, 'local:universe')
            """,
            (now_z,),
        )
        conn.execute(
            """
            INSERT INTO universe_constituent_prior_metadata (
                universe_id, instrument_id, membership_from, effective_to, weight
            ) VALUES ('u-1', 600519, '2026-01-01', '2026-03-01', 0.5)
            """
        )
        conn.execute(
            """
            INSERT INTO universe_rebalances (
                universe_id, rebalance_date, description
            ) VALUES ('u-1', '2026-06-01', 'Quarterly')
            """
        )

        # Research control-plane FK hierarchy (unchanged table names)
        conn.execute(
            """
            INSERT INTO research_spine_spec (
                spine_id, universe_id, calendar, grain, entity_key, created_at
            ) VALUES ('spn-1', 'u-1', 'SSE', 'daily', 'instrument_id', ?)
            """,
            (now_z,),
        )
        conn.execute(
            """
            INSERT INTO research_dataset_spec (
                dataset_id, spine_id, derived_ids, join_policy,
                known_at_policy, late_arrival_policy, created_at
            ) VALUES ('ds-1', 'spn-1', '[]', 'left', 'strict', 'ignore', ?)
            """,
            (now_z,),
        )
        conn.execute(
            """
            INSERT INTO research_spine_snapshot (
                spine_snapshot_id, spine_id, snapshot_start, snapshot_end,
                row_count, data_path, manifest_hash, created_at
            ) VALUES (
                'ss-1', 'spn-1', '2026-01-01', '2026-06-01', 10, '/tmp/s', 'mh', ?
            )
            """,
            (now_z,),
        )
        conn.execute(
            """
            INSERT INTO research_dataset_snapshot (
                snapshot_id, dataset_id, dataset_spec_version, spine_snapshot_id,
                snapshot_start, snapshot_end, row_count, data_path, manifest_hash,
                known_at_policy, resolved_versions, resolved_inputs,
                source_snapshot_ids, builder_version, created_at
            ) VALUES (
                'dss-1', 'ds-1', 1, 'ss-1', '2026-01-01', '2026-06-01',
                10, '/tmp/d', 'mh', 'strict', '{}', '{}', '[]', '1', ?
            )
            """,
            (now_z,),
        )

        # Risk + Alert preference (WITHOUT ROWID) + Maintenance marker (WITHOUT ROWID)
        conn.execute(
            """
            INSERT INTO risk_state_snapshots (
                account_id, sleeve_id, event_sequence, snapshot_json
            ) VALUES ('manual-1', 'core', 1, '{}')
            """
        )
        conn.execute(
            """
            INSERT INTO alert_preferences (
                rule_key, enabled, macos_enabled, email_enabled,
                cooldown_minutes, updated_at
            ) VALUES ('ops_wave_failure', 1, 1, 0, 30, ?)
            """,
            (now_z,),
        )
        conn.execute(
            """
            INSERT INTO workstation_maintenance_markers (marker_key, completed_at)
            VALUES ('v6_seed_marker', ?)
            """,
            (now_z,),
        )
        conn.commit()
        return ev_hash
    finally:
        pool.close_all()


def _assert_all_foreign_keys_have_leading_indexes(conn: sqlite3.Connection) -> None:
    """Verify 100% of FOREIGN KEY child columns are covered by a leading index/PK."""
    tables = [
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    ]
    total_fks = 0
    for tbl in tables:
        fk_rows = conn.execute(f"PRAGMA foreign_key_list({tbl})").fetchall()
        if not fk_rows:
            continue
        by_fk_id: dict[int, list[tuple[int, str]]] = {}
        for row in fk_rows:
            by_fk_id.setdefault(int(row[0]), []).append((int(row[1]), str(row[3])))

        # Collect leading column tuples from explicit & auto indexes + PK
        pk_cols = [
            str(r[1])
            for r in sorted(
                (
                    r
                    for r in conn.execute(f"PRAGMA table_xinfo({tbl})")
                    if int(r[5]) > 0
                ),
                key=lambda r: int(r[5]),
            )
        ]
        index_col_lists: list[list[str]] = []
        if pk_cols:
            index_col_lists.append(pk_cols)
        for idx_row in conn.execute(f"PRAGMA index_list({tbl})").fetchall():
            idx_name = str(idx_row[1])
            is_partial = int(idx_row[4]) == 1
            if is_partial:
                continue
            cols = [
                str(r[2])
                for r in sorted(
                    conn.execute(f"PRAGMA index_info({idx_name})").fetchall(),
                    key=lambda r: int(r[0]),
                )
            ]
            if cols:
                index_col_lists.append(cols)

        for fk_id, seq_cols in by_fk_id.items():
            total_fks += 1
            fk_cols = [col for _, col in sorted(seq_cols)]
            covered = any(
                len(idx_cols) >= len(fk_cols) and idx_cols[: len(fk_cols)] == fk_cols
                for idx_cols in index_col_lists
            )
            assert covered, (
                f"FK #{fk_id} on {tbl}({', '.join(fk_cols)}) lacks a leading "
                f"non-partial child index; indexes={index_col_lists}"
            )
    assert total_fks >= 14


def _assert_v7_query_plans(conn: sqlite3.Connection) -> None:
    """Verify EXPLAIN QUERY PLAN hits new FK, partial & clustered PK indexes."""

    def _plan_text(sql: str, params: tuple[object, ...] = ()) -> str:
        rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
        return " | ".join(str(r[-1]) for r in rows)

    assert "idx_paper_reconciliation_session_seq" in _plan_text(
        "SELECT payload_json FROM paper_reconciliation "
        "WHERE session_id = ? ORDER BY reconciliation_seq DESC",
        ("ps-1",),
    )
    assert "idx_research_dataset_spec_spine" in _plan_text(
        "SELECT dataset_id FROM research_dataset_spec WHERE spine_id = ?",
        ("spn-1",),
    )
    assert "idx_research_dataset_snapshot_spine_snapshot" in _plan_text(
        "SELECT snapshot_id FROM research_dataset_snapshot WHERE spine_snapshot_id = ?",
        ("ss-1",),
    )
    assert "idx_strategy_spec_active" in _plan_text(
        "SELECT payload_json FROM strategy_spec "
        "WHERE strategy_id = ? AND state = 'active' ORDER BY version DESC",
        ("s1",),
    )
    assert "idx_backtest_run_inflight" in _plan_text(
        "SELECT run_id FROM backtest_run "
        "WHERE status IN ('pending', 'running') AND started_at = ?",
        ("2026-06-01T08:00:00Z",),
    )
    inflight_order_plan = _plan_text(
        "SELECT run_id FROM backtest_run INDEXED BY idx_backtest_run_inflight "
        "WHERE status IN ('pending', 'running') ORDER BY started_at ASC",
    )
    assert "idx_backtest_run_inflight" in inflight_order_plan
    assert "TEMP B-TREE" not in inflight_order_plan
    assert "idx_reconciliation_repair_pending" in _plan_text(
        "SELECT action_id FROM reconciliation_repair_action "
        "WHERE status = 'pending_review' AND account_id = ? AND trade_date = ?",
        ("manual-1", "2026-06-01"),
    )
    assert "PRIMARY KEY" in _plan_text(
        "SELECT description FROM universe_rebalance "
        "WHERE universe_id = ? AND rebalance_date > ?",
        ("u-1", "2026-01-01"),
    )
    assert "PRIMARY KEY" in _plan_text(
        "SELECT cooldown_minutes FROM alert_preference WHERE rule_key = ?",
        ("ops_wave_failure",),
    )


def _assert_v7_triad_and_rows(
    conn: sqlite3.Connection,
    *,
    ref_db: Path,
    cat_db: Path,
    expected_ev_hash: str,
) -> None:
    """Assert 64 singular STRICT tables (7+6+51), 7 WITHOUT ROWID & 100% row counts."""
    ws_defs = {
        str(name): str(sql)
        for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    assert len(ws_defs) == 51
    assert _RETIRED_V6_PLURAL_TABLES.isdisjoint(ws_defs)
    assert [n for n, s in ws_defs.items() if "STRICT" not in s.upper()] == []
    without_rowid = {n for n, s in ws_defs.items() if "WITHOUT ROWID" in s.upper()}
    assert without_rowid == _EXPECTED_WITHOUT_ROWID_TABLES

    with closing(sqlite3.connect(ref_db)) as rconn:
        ref_defs = dict(
            rconn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        )
    with closing(sqlite3.connect(cat_db)) as cconn:
        cat_defs = dict(
            cconn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        )
    assert (len(ref_defs), len(cat_defs), len(ws_defs)) == (7, 6, 51)
    assert len(ref_defs) + len(cat_defs) + len(ws_defs) == 64
    for db_defs in (ref_defs, cat_defs, ws_defs):
        assert all("STRICT" in str(sql).upper() for sql in db_defs.values())

    for table_name, expected in (
        ("ledger_account", 1),
        ("ledger_event", 1),
        ("paper_session", 1),
        ("paper_session_mutation", 1),
        ("paper_execution", 1),
        ("paper_reconciliation", 1),
        ("paper_auto_follow_binding", 1),
        ("signal_execution_plan", 1),
        ("signal_plan_fill_leg", 1),
        ("reconciliation_repair_action", 1),
        ("strategy_spec", 2),
        ("strategy_portfolio", 1),
        ("strategy_portfolio_member", 1),
        ("backtest_run", 1),
        ("universe", 1),
        ("universe_constituent", 1),
        ("universe_membership_observation", 1),
        ("universe_constituent_prior_metadata", 1),
        ("universe_rebalance", 1),
        ("research_spine_spec", 1),
        ("research_dataset_spec", 1),
        ("research_spine_snapshot", 1),
        ("research_dataset_snapshot", 1),
        ("risk_state_snapshot", 1),
        ("alert_preference", 1),
        ("workstation_maintenance_marker", 1),
    ):
        actual = int(conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0])
        assert actual == expected, f"{table_name}: {actual} != {expected}"

    ev_row = conn.execute(
        "SELECT event_seq, event_hash, trade_date, event_type, "
        "instrument_id, ticker FROM ledger_event WHERE event_id = 'ev-v6-001'"
    ).fetchone()
    assert tuple(ev_row) == (
        1,
        expected_ev_hash,
        "2026-06-01",
        AccountEventType.BUY.value,
        600519,
        "600519.SH",
    )


def test_workstation_v6_to_v7_migration_end_to_end(tmp_path: Path) -> None:
    """Full v6 -> v7 upgrade preserves 100% of rows, enforces 64 singular STRICT."""
    ws_path = tmp_path / "workstation" / "workstation.sqlite"
    expected_ev_hash = _seed_v6_workstation(ws_path)
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)

    pool = SQLitePool(str(ws_path))
    try:
        initialize_workstation_storage(pool)

        # 1. Pre-migration online backup + SHA-256 sidecar verified
        backup_dir = ws_path.parent / "pre_migration_backups"
        backups = sorted(backup_dir.glob("workstation_v6_to_v7_*.sqlite"))
        assert len(backups) == 1
        backup_file = backups[0]
        sha_file = Path(f"{backup_file}.sha256")
        assert sha_file.is_file()
        assert sha_file.read_text(encoding="utf-8").split()[0] == _sha256(backup_file)
        with closing(sqlite3.connect(backup_file)) as bconn:
            assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert bconn.execute("PRAGMA user_version").fetchone()[0] == 6

        conn = pool.get_connection()

        # 2. Schema version, integrity_check, foreign_key_check
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
        assert [
            str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()
        ] == ["ok"]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        # 3-4. 64 singular STRICT tables, 7 WITHOUT ROWID & row conservation
        _assert_v7_triad_and_rows(
            conn,
            ref_db=ref_store.db_path,
            cat_db=cat_store.db_path,
            expected_ev_hash=expected_ev_hash,
        )

        # 5. Redundant index dropped + 100% FK leading child indexes + query plans
        idx_names = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert "idx_universe_rebalances_date" not in idx_names
        assert "idx_universe_rebalance_date" not in idx_names
        _assert_all_foreign_keys_have_leading_indexes(conn)
        _assert_v7_query_plans(conn)

        # 6. Post-migration writes & maintenance marker work cleanly
        with conn:
            record_workstation_maintenance_marker(conn, "g5c_post_v7_marker")
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM workstation_maintenance_marker"
            ).fetchone()[0]
            == 2
        )
        journal = SqliteAccountEventJournal(SQLiteClient(pool), ensure_schema=False)
        acct2 = AccountDefinition(
            account_id="manual-2",
            kind=AccountKind.MANUAL,
            name="Post-v7 Account",
            opened_at=datetime(2026, 6, 2, 9, 0, tzinfo=UTC),
            currency="CNY",
        )
        journal.create_account(acct2)
        journal.append(
            create_account_event(
                account=acct2,
                draft=AccountEventDraft(
                    event_id="ev-post-v7",
                    event_type=AccountEventType.DEPOSIT,
                    trade_date="2026-06-02",
                    settlement_date="2026-06-02",
                    recorded_at=datetime(2026, 6, 2, 9, 1, tzinfo=UTC),
                    idempotency_key="dep-post-v7",
                    actor="tester",
                    source=AccountEventSource.MANUAL_ENTRY,
                    gross_amount=Decimal("25000.00"),
                    note="post-v7 deposit",
                ),
            )
        )
        next_seq = conn.execute(
            "SELECT event_seq FROM ledger_event WHERE event_id = 'ev-post-v7'"
        ).fetchone()[0]
        assert int(next_seq) == 2

        # 6b. Repair workflow store deserializes migrated pending_review row cleanly
        from ditto_execution.reconciliation.types import RepairActionStatus
        from ditto_execution.storage.sqlite.reconciliation import (
            SQLiteRepairWorkflowStore,
        )

        repair_store = SQLiteRepairWorkflowStore(SQLiteClient(pool))
        migrated_action = repair_store.get_action("act-1")
        assert migrated_action is not None
        assert migrated_action.status == RepairActionStatus.PENDING_REVIEW

        # 7. Idempotent re-run creates no extra pre-migration backup
        initialize_workstation_storage(pool)
        assert len(list(backup_dir.glob("workstation_v6_to_v7_*.sqlite"))) == 1
    finally:
        pool.close_all()


def test_v7_merge_preexisting_singular_table_preserves_colliding_rows(
    tmp_path: Path,
) -> None:
    """Pre-seeded v7 ledger_event with colliding event_seq=1 must merge losslessly."""
    ws_path = tmp_path / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    v1_to_v6 = tuple(m for m in WORKSTATION_SQLITE_MIGRATIONS if m.version <= 6)
    pool = SQLitePool(str(ws_path))
    try:
        conn = pool.get_connection()
        run_sqlite_migrations(conn, v1_to_v6)
        conn.execute(
            """
            INSERT INTO ledger_accounts (
                account_id, account_kind, account_name, opened_at, currency
            ) VALUES ('manual-1', 'manual', 'M1', '2026-06-01T00:00:00Z', 'CNY')
            """
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_seq, event_id, account_id, idempotency_key,
                event_hash, payload_json
            ) VALUES (
                1, 'evt-v6', 'manual-1', 'k-v6', 'h-v6',
                '{"trade_date":"2026-06-01"}'
            )
            """
        )
        # Pre-seed singular v7 table with colliding event_seq=1.
        conn.execute(
            """
            CREATE TABLE ledger_event (
                event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                account_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                event_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
                trade_date TEXT GENERATED ALWAYS AS (
                    json_extract(payload_json, '$.trade_date')
                ) STORED
            ) STRICT
            """
        )
        conn.execute(
            """
            INSERT INTO ledger_event (
                event_seq, event_id, account_id, idempotency_key,
                event_hash, payload_json
            ) VALUES (
                1, 'evt-v7-pre', 'manual-1', 'k-v7', 'h-v7',
                '{"trade_date":"2026-06-02"}'
            )
            """
        )
        conn.commit()
        run_sqlite_migrations(conn, WORKSTATION_SQLITE_MIGRATIONS)
        event_ids = {
            str(r[0])
            for r in conn.execute("SELECT event_id FROM ledger_event").fetchall()
        }
        assert event_ids == {"evt-v6", "evt-v7-pre"}
    finally:
        pool.close_all()


def test_user_version_0_preseeded_v7_stores_upgrade_losslessly_to_v7(
    tmp_path: Path,
) -> None:
    """Unversioned DB pre-seeded with v7 stores upgrades v1->v7 with zero data loss."""
    from ditto_apps.registry.infra.risk_persistence import initialize_r4_risk_schema
    from ditto_execution._schema import EXECUTION_DDL
    from ditto_strategy.specs._schema import STRATEGY_SPECS_DDL

    ws_path = tmp_path / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    pool = SQLitePool(str(ws_path))
    try:
        conn = pool.get_connection()
        conn.executescript(EXECUTION_DDL)
        conn.executescript(STRATEGY_SPECS_DDL)
        initialize_r4_risk_schema(conn)
        now_z = "2026-06-01T00:00:00Z"
        conn.execute(
            """
            INSERT INTO ledger_account (
                account_id, account_kind, account_name, opened_at, currency
            ) VALUES ('acct-1', 'paper', 'P1', ?, 'CNY')
            """,
            (now_z,),
        )
        conn.execute(
            """
            INSERT INTO ledger_event (
                event_seq, event_id, account_id, idempotency_key,
                event_hash, payload_json
            ) VALUES (
                7, 'evt-7', 'acct-1', 'k-7', 'h-7',
                '{"trade_date":"2026-06-01"}'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO paper_auto_follow_binding (
                account_id, strategy_id, auto_follow, price_mode,
                slippage_bps, updated_at
            ) VALUES ('acct-1', 'strat-1', 1, 'next_open', 2.0, ?)
            """,
            (now_z,),
        )
        conn.execute(
            """
            INSERT INTO strategy_spec (
                strategy_id, version, state, spec_hash,
                auto_follow_paper, paper_price_mode, created_at, updated_at,
                payload_json
            ) VALUES (
                'strat-1', 1, 'active', 'sh-1', 1, 'next_open', ?, ?,
                '{"name":"s1"}'
            )
            """,
            (now_z, now_z),
        )
        conn.execute(
            """
            INSERT INTO daily_risk_report (
                report_id, strategy_id, account_id, sleeve_id,
                trade_date, projection_json, created_at
            ) VALUES (
                'rep-1', 'strat-1', 'acct-1', 'core',
                '2026-06-01', '{}', ?
            )
            """,
            (now_z,),
        )
        conn.commit()
        assert read_sqlite_user_version(conn) == 0

        initialize_workstation_storage(pool)

        assert read_sqlite_user_version(conn) == 7
        assert [
            tuple(r)
            for r in conn.execute(
                "SELECT event_seq, event_id FROM ledger_event"
            ).fetchall()
        ] == [(7, "evt-7")]
        assert [
            tuple(r)
            for r in conn.execute(
                "SELECT account_id, strategy_id FROM paper_auto_follow_binding"
            ).fetchall()
        ] == [("acct-1", "strat-1")]
        assert [
            tuple(r)
            for r in conn.execute(
                "SELECT strategy_id, version, state FROM strategy_spec"
            ).fetchall()
        ] == [("strat-1", 1, "active")]
        assert [
            tuple(r)
            for r in conn.execute("SELECT report_id FROM daily_risk_report").fetchall()
        ] == [("rep-1",)]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        pool.close_all()


def test_v7_merge_preexisting_watchlist_item_preserves_natural_instrument_id(
    tmp_path: Path,
) -> None:
    """Natural INTEGER PK (watchlist_item.instrument_id) must never be rewritten."""
    ws_path = tmp_path / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    v1_to_v6 = tuple(m for m in WORKSTATION_SQLITE_MIGRATIONS if m.version <= 6)
    pool = SQLitePool(str(ws_path))
    try:
        conn = pool.get_connection()
        run_sqlite_migrations(conn, v1_to_v6)
        now_z = "2026-06-01T00:00:00Z"
        conn.execute(
            """
            INSERT INTO watchlist_items (
                instrument_id, ticker, sort_order, created_at, updated_at
            ) VALUES (600519, '600519.SH', 0, ?, ?)
            """,
            (now_z, now_z),
        )
        conn.execute(
            """
            CREATE TABLE watchlist_item (
                instrument_id INTEGER PRIMARY KEY CHECK (instrument_id > 0),
                ticker TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                thesis TEXT,
                invalidation_rule TEXT,
                target_entry_price TEXT,
                alert_price_low TEXT,
                alert_price_high TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            ) STRICT
            """
        )
        conn.execute(
            """
            INSERT INTO watchlist_item (
                instrument_id, ticker, sort_order, created_at, updated_at
            ) VALUES
                (1, '000001.SZ', 1, ?, ?),
                (600519, '600519.SH', 2, ?, ?)
            """,
            (now_z, now_z, now_z, now_z),
        )
        conn.commit()

        run_sqlite_migrations(conn, WORKSTATION_SQLITE_MIGRATIONS)

        rows = [
            tuple(r)
            for r in conn.execute(
                "SELECT instrument_id, ticker, sort_order "
                "FROM watchlist_item ORDER BY instrument_id ASC"
            ).fetchall()
        ]
        assert rows == [(1, "000001.SZ", 1), (600519, "600519.SH", 0)]
    finally:
        pool.close_all()


def test_v7_migration_preserves_sqlite_sequence_watermarks_after_deletes(
    tmp_path: Path,
) -> None:
    """AUTOINCREMENT high-water marks survive v6 -> v7 even after tail deletes."""
    ws_path = tmp_path / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    v1_to_v6 = tuple(m for m in WORKSTATION_SQLITE_MIGRATIONS if m.version <= 6)
    pool = SQLitePool(str(ws_path))
    try:
        conn = pool.get_connection()
        run_sqlite_migrations(conn, v1_to_v6)
        conn.execute(
            """
            INSERT INTO paper_sessions (session_id, revision, payload_json)
            VALUES (
                'sess-seq', 1,
                '{"account_id":"p1","strategy_id":"s1","trade_date":"2026-06-01","status":"active"}'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO paper_executions (
                execution_id, session_id, idempotency_key, request_hash, payload_json
            ) VALUES
                ('ex-1', 'sess-seq', 'k1', 'h1', '{}'),
                ('ex-2', 'sess-seq', 'k2', 'h2', '{}')
            """
        )
        # Simulate SqlitePaperSessionStore.discard_execution() deleting tail row.
        conn.execute("DELETE FROM paper_executions WHERE execution_id = 'ex-2'")
        # Simulate an emptied AUTOINCREMENT table with watermark seq = 1.
        conn.execute(
            """
            INSERT INTO risk_state_snapshots (
                account_id, sleeve_id, event_sequence, snapshot_json
            ) VALUES ('p1', 'core', 1, '{}')
            """
        )
        conn.execute("DELETE FROM risk_state_snapshots")
        conn.commit()

        run_sqlite_migrations(conn, WORKSTATION_SQLITE_MIGRATIONS)

        seqs = {
            str(r[0]): int(r[1])
            for r in conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall()
        }
        assert seqs["paper_execution"] == 2
        assert seqs["risk_state_snapshot"] == 1

        # Next inserts must strictly advance past prior watermarks (3 and 2).
        conn.execute(
            """
            INSERT INTO paper_execution (
                execution_id, session_id, idempotency_key, request_hash, payload_json
            ) VALUES ('ex-3', 'sess-seq', 'k3', 'h3', '{}')
            """
        )
        conn.execute(
            """
            INSERT INTO risk_state_snapshot (
                account_id, sleeve_id, event_sequence, snapshot_json
            ) VALUES ('p1', 'core', 2, '{}')
            """
        )
        next_exec_seq = conn.execute(
            "SELECT execution_seq FROM paper_execution WHERE execution_id = 'ex-3'"
        ).fetchone()[0]
        next_snap_ver = conn.execute(
            "SELECT snapshot_version FROM risk_state_snapshot"
        ).fetchone()[0]
        assert int(next_exec_seq) == 3
        assert int(next_snap_ver) == 2
    finally:
        pool.close_all()


def test_v7_migration_prunes_empty_retired_pre_v6_tables_and_fails_if_non_empty(
    tmp_path: Path,
) -> None:
    """Empty retired pre-v6 tables are pruned to 51 STRICT; non-empty fails closed."""
    from ditto_platform.foundation import SQLiteMigrationError

    ws_empty = tmp_path / "empty_retired" / "workstation.sqlite"
    _seed_v6_workstation(ws_empty)
    pool = SQLitePool(str(ws_empty))
    try:
        conn = pool.get_connection()
        for tbl in (
            "account_snapshots",
            "actual_positions",
            "execution_fill_adjustments",
            "execution_fills",
            "trade_intents",
        ):
            conn.execute(f"CREATE TABLE {tbl} (id TEXT PRIMARY KEY)")
        conn.commit()
        run_sqlite_migrations(conn, WORKSTATION_SQLITE_MIGRATIONS)
        tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert len(tables) == 51
        assert "trade_intents" not in tables
        assert "account_snapshots" not in tables
    finally:
        pool.close_all()

    ws_non_empty = tmp_path / "non_empty_retired" / "workstation.sqlite"
    _seed_v6_workstation(ws_non_empty)
    pool2 = SQLitePool(str(ws_non_empty))
    try:
        conn2 = pool2.get_connection()
        conn2.execute("CREATE TABLE trade_intents (id TEXT PRIMARY KEY)")
        conn2.execute("INSERT INTO trade_intents (id) VALUES ('ti-1')")
        conn2.commit()
        with pytest.raises(SQLiteMigrationError, match="non-empty retired pre-v6"):
            run_sqlite_migrations(conn2, WORKSTATION_SQLITE_MIGRATIONS)
    finally:
        pool2.close_all()
