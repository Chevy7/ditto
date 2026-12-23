"""Seam integration test for local-218 G2B workstation.sqlite v5 -> v6 migration.

Verifies:
1. Pre-migration online backup + SHA-256 sidecar creation & integrity_check.
2. Dropping all 21 pre-ADR-0021 retired tables while keeping all 51 RPO=0 tables.
3. Every single retained table is created with SQLite ``STRICT``.
4. 100% row-count conservation and lossless ledger event-hash replay.
5. Automatic ``(instrument_id, ticker)`` dual-anchor backfill from sibling
   ``reference.sqlite`` across all 6 dual-anchor tables.
6. Float -> Decimal ``TEXT`` conversion, ``strategy_version`` -> ``INTEGER``,
   and UTC ``...Z`` timestamp normalization.
7. Native SQLite ``STRICT`` and ``CHECK (json_valid(...))`` write rejection.
8. ``EXPLAIN QUERY PLAN`` indexed lookup on ``ledger_events`` and
   ``paper_sessions`` generated columns (zero full-table JSON scan).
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
)
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import SQLiteClient, SQLitePool, run_sqlite_migrations
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)

pytestmark = [pytest.mark.integration]

_RETIRED_PRE_0021_TABLES: frozenset[str] = frozenset(
    {
        "compiled_expression_operator",
        "compiled_expression_cache",
        "derived_spec_operator",
        "derived_dependency",
        "derived_checkpoint",
        "derived_partition",
        "derived_run",
        "derived_version",
        "derived_state",
        "derived_spec",
        "data_lineage_inputs",
        "data_lineage_outputs",
        "data_lineage_events",
        "data_catalog_entries",
        "strategy_mutation_receipt",
        "strategy_active_pointer",
        "strategy_spec_state",
        "strategy_spec",
        "factor_evaluation_idempotency",
        "factor_evaluation_run",
        "broker_events",
    }
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _seed_v5_workstation_and_reference(state_root: Path) -> tuple[Path, str]:
    """Create a sibling reference.sqlite (v2) and a populated v5 workstation.sqlite."""
    ref_store = ReferenceStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=600519,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                price_limit_rate=0.10,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=510300,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board="main",
                price_limit_rate=0.10,
                is_active=True,
            ),
        ]
    )

    ws_path = state_root / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    v1_to_v5 = tuple(m for m in WORKSTATION_SQLITE_MIGRATIONS if m.version <= 5)
    pool = SQLitePool(str(ws_path))
    try:
        conn = pool.get_connection()
        run_sqlite_migrations(conn, v1_to_v5)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5

        # Seed valid ledger account + 2 chained events into v5 account_journal_* tables
        ts_open = "2026-05-01T09:00:00+08:00"
        conn.execute(
            """
            INSERT INTO account_journal_accounts (
                account_id, account_kind, account_name, opened_at, currency
            ) VALUES (?, ?, ?, ?, ?)
            """,
            ("manual-1", "manual", "Primary Manual", ts_open, "CNY"),
        )
        ev1_payload = json.dumps(
            {
                "event_id": "ev-001",
                "account_id": "manual-1",
                "event_type": AccountEventType.DEPOSIT.value,
                "trade_date": "2026-05-04",
                "created_at": "2026-05-04T09:30:00+08:00",
                "idempotency_key": "dep-1",
                "cash_delta": "100000.00",
                "note": "initial deposit",
            },
            sort_keys=True,
        )
        ev2_payload = json.dumps(
            {
                "event_id": "ev-002",
                "account_id": "manual-1",
                "event_type": AccountEventType.BUY.value,
                "trade_date": "2026-05-05",
                "created_at": "2026-05-05T10:15:00+08:00",
                "idempotency_key": "fill-1",
                "instrument_id": 600519,
                "ts_code": "600519.SH",
                "side": "buy",
                "shares": 100,
                "price": "1500.25",
                "cash_delta": "-150025.00",
            },
            sort_keys=True,
        )
        ev1_hash = hashlib.sha256(ev1_payload.encode("utf-8")).hexdigest()
        ev2_hash = hashlib.sha256(ev2_payload.encode("utf-8")).hexdigest()
        conn.execute(
            """
            INSERT INTO account_journal_events (
                event_id, account_id, idempotency_key, event_hash, payload_json
            ) VALUES (?, ?, ?, ?, ?)
            """,
            ("ev-001", "manual-1", "dep-1", ev1_hash, ev1_payload),
        )
        conn.execute(
            """
            INSERT INTO account_journal_events (
                event_id, account_id, idempotency_key, event_hash, payload_json
            ) VALUES (?, ?, ?, ?, ?)
            """,
            ("ev-002", "manual-1", "fill-1", ev2_hash, ev2_payload),
        )

        # Seed paper_sessions
        paper_payload = json.dumps(
            {
                "session_id": "ps-001",
                "account_id": "paper:strat-a",
                "strategy_id": "strat-a",
                "trade_date": "2026-05-05",
                "status": "completed",
            },
            sort_keys=True,
        )
        conn.execute(
            """
            INSERT INTO paper_sessions (session_id, revision, payload_json)
            VALUES (?, ?, ?)
            """,
            ("ps-001", 2, paper_payload),
        )

        # Seed 6 dual-anchor tables (some with float prices / missing ticker)
        conn.execute(
            """
            INSERT INTO watchlist_items (
                instrument_id, sort_order, planned_entry, planned_stop, planned_target,
                thesis, invalidation_condition, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                600519,
                1,
                1500.25,
                1420.5,
                1750.0,
                "Quality moat",
                "",
                "2026-05-04T08:00:00+08:00",
                "2026-05-05T08:00:00+08:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO signal_execution_plans (
                plan_id, account_id, signal_date, basis_close_date,
                earliest_executable_date, instrument_id, side, planned_shares,
                plan_price, stop_price, target_price, risk_1r, plan_version,
                status, confirmed_pending_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "plan-1",
                "manual-1",
                "2026-05-05",
                "2026-05-05",
                "2026-05-06",
                600519,
                "buy",
                100,
                "1500.25",
                "1420.50",
                "1750.00",
                "79.75",
                1,
                "pending",
                None,
                "2026-05-05T15:30:00+08:00",
                "2026-05-05T15:30:00+08:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO instrument_observations (
                observation_id, instrument_id, observation_ts, basis_close_date,
                earliest_executable_date, source_view, thesis, invalidation_condition
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "obs-1",
                510300,
                "2026-05-05T16:00:00+08:00",
                "2026-05-05",
                "2026-05-06",
                "watchlist",
                "Index core",
                "",
            ),
        )
        conn.execute(
            """
            INSERT INTO calendar_custom_events (
                event_id, event_date, title, category, instrument_id, notes,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "cal-1",
                "2026-05-08",
                "Dividend check",
                "corporate",
                600519,
                "",
                "2026-05-05T10:00:00+08:00",
                "2026-05-05T10:00:00+08:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO blind_replay_sessions (
                session_id, account_id, trade_ref, instrument_id, entry_bar_index,
                replay_seen_watermark, step_drafts_json, locked_decision_json,
                judgment_caliber, revealed_outcome_json, bars_snapshot_json,
                attempt_number, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "br-1",
                "manual-1",
                "tr-001",
                600519,
                5,
                5,
                "{}",
                None,
                None,
                None,
                "[]",
                1,
                "2026-05-05T12:00:00+08:00",
                "2026-05-05T12:00:00+08:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO signal_vetoes (
                veto_id, signal_id, strategy_id, signal_date, instrument_id,
                ts_code, direction, signal_weight, reference_price,
                veto_reason_code, veto_tags_json, note, account_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "veto-1",
                "sig-1",
                "strat-a",
                "2026-05-05",
                600519,
                "",  # empty ts_code -> must backfill from reference.sqlite!
                "buy",
                0.25,
                1500.75,  # REAL -> must convert to Decimal TEXT!
                "liquidity",
                '["wide_spread"]',
                "",
                "manual-1",
                "2026-05-05T18:00:00+08:00",
            ),
        )

        # Seed renamed v3 / singular / backtest / universe / research tables
        conn.execute(
            """
            INSERT INTO strategy_specs_v3 (
                strategy_id, version, state, spec_hash, auto_follow_paper,
                paper_price_mode, created_at, updated_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "strat-a",
                1,
                "active",
                "hash-a",
                1,
                "next_open",
                "2026-05-01T00:00:00+00:00",
                "2026-05-05T00:00:00+00:00",
                '{"strategy_id": "strat-a"}',
            ),
        )
        conn.execute(
            """
            INSERT INTO eod_signal_packages_v3 (
                package_id, strategy_id, strategy_version, signal_date,
                intended_trade_date, spec_hash, created_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pkg-1",
                "strat-a",
                1,
                "2026-05-05",
                "2026-05-06",
                "hash-a",
                "2026-05-05T20:20:00+08:00",
                '{"items": []}',
            ),
        )
        conn.execute(
            """
            INSERT INTO strategy_run (
                run_id, strategy_id, strategy_version, mode, status,
                started_at, completed_at, error_message, parent_run_id,
                progress_pct, current_step, completed_days, total_days, config_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "run-1",
                "strat-a",
                "3",  # string strategy_version -> INTEGER 3
                "backtest",
                "completed",
                "2026-05-05T10:00:00+08:00",
                "2026-05-05T10:05:00+08:00",
                "",
                "",
                100.0,
                "",
                10,
                10,
                '{"seed": 1}',
            ),
        )
        conn.execute(
            """
            INSERT INTO strategy_artifact (
                artifact_id, strategy_id, run_id, artifact_type, file_path,
                metadata, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "art-1",
                "strat-a",
                "run-1",
                "nav_series",
                "runs/run-1/nav.parquet",
                '{"rows": 10}',
                "active",
                "2026-05-05T10:05:00+08:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO saved_comparison_evidences (
                evidence_id, baseline_run_id, variant_run_id, active_tab,
                cursor_date, zoom_start, zoom_end, snapshot_readings_json,
                user_judgment, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "evid-1",
                "run-0",
                "run-1",
                "equity",
                "",
                "",
                "",
                "{}",
                "better sharpe",
                "2026-05-05T11:00:00+08:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO next_day_plan (
                plan_id, observation_date, created_at, payload_json
            ) VALUES (?, ?, ?, ?)
            """,
            (
                "ndp-1",
                "2026-05-06",
                "2026-05-05T21:00:00+08:00",
                '{"notes": "hold"}',
            ),
        )
        conn.execute(
            """
            INSERT INTO research_judgment (
                judgment_id, created_at, payload_json
            ) VALUES (?, ?, ?)
            """,
            (
                "jdg-1",
                "2026-05-05T21:00:00+08:00",
                '{"verdict": "keep"}',
            ),
        )
        conn.execute(
            """
            INSERT INTO account_period_review (
                review_id, created_at, payload_json
            ) VALUES (?, ?, ?)
            """,
            (
                "rev-1",
                "2026-05-05T21:00:00+08:00",
                '{"summary": "solid"}',
            ),
        )
        conn.execute(
            """
            INSERT INTO universe (
                universe_id, name, description, universe_type, source_ref,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "u-core",
                "Core A",
                "",
                "static",
                "",
                "2026-05-01T00:00:00+00:00",
                "2026-05-05T00:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO universe_constituent (
                universe_id, instrument_id, effective_from, effective_to,
                weight, source, source_ticker, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "u-core",
                600519,
                "2026-05-01",
                None,
                0.5,
                "manual",
                "600519.SH",
                "2026-05-01T00:00:00+00:00",
            ),
        )

        # Seed rows into retired v1 tables to confirm they are dropped cleanly
        conn.execute(
            """
            INSERT INTO data_catalog_entries (
                asset_namespace, asset_dataset_id, asset_partition_keys,
                storage_uri, schema_hash, source, freshness_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "raw",
                "bars",
                "2026",
                "/tmp/legacy.parquet",
                "sha-legacy",
                "tushare",
                "2026-01-01T00:00:00Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO derived_spec (
                derived_id, version, role, materialization_profile,
                spec_hash, spec_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-f1",
                1,
                "factor",
                "series",
                "sha-f1",
                "{}",
                "2026-01-01T00:00:00Z",
            ),
        )
        conn.commit()
    finally:
        pool.close_all()

    return ws_path, ev2_hash


def _assert_v6_backfills_and_types(conn: sqlite3.Connection) -> None:
    wl = conn.execute(
        """
        SELECT ticker, planned_entry, planned_stop, planned_target,
               invalidation_condition, created_at, updated_at
        FROM watchlist_item WHERE instrument_id = 600519
        """
    ).fetchone()
    assert wl[0] == "600519.SH"
    assert Decimal(wl[1]) == Decimal("1500.25")
    assert Decimal(wl[2]) == Decimal("1420.5")
    assert Decimal(wl[3]) == Decimal("1750")
    assert wl[4] is None
    assert wl[5].endswith("Z")
    assert wl[6].endswith("Z")

    assert (
        conn.execute(
            "SELECT ticker FROM signal_execution_plan WHERE plan_id = 'plan-1'"
        ).fetchone()[0]
        == "600519.SH"
    )
    assert (
        conn.execute(
            """
            SELECT ticker FROM instrument_observation
            WHERE observation_id = 'obs-1'
            """
        ).fetchone()[0]
        == "510300.SH"
    )
    assert tuple(
        conn.execute(
            """
            SELECT ticker, notes FROM calendar_custom_event
            WHERE event_id = 'cal-1'
            """
        ).fetchone()
    ) == ("600519.SH", None)
    assert (
        conn.execute(
            "SELECT ticker FROM blind_replay_session WHERE session_id = 'br-1'"
        ).fetchone()[0]
        == "600519.SH"
    )
    veto = conn.execute(
        """
        SELECT ticker, reference_price, note, created_at
        FROM signal_veto WHERE veto_id = 'veto-1'
        """
    ).fetchone()
    assert veto[0] == "600519.SH"
    assert isinstance(veto[1], str)
    assert Decimal(veto[1]) == Decimal("1500.75")
    assert veto[2] is None
    assert veto[3].endswith("Z")

    bt_run = conn.execute(
        """
        SELECT strategy_version, error_message, parent_run_id, started_at
        FROM backtest_run WHERE run_id = 'run-1'
        """
    ).fetchone()
    assert isinstance(bt_run[0], int)
    assert bt_run[0] == 3
    assert bt_run[1] is None
    assert bt_run[2] is None
    assert bt_run[3].endswith("Z")


def _assert_v6_strict_and_query_plans(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO watchlist_item (
                instrument_id, ticker, sort_order, created_at, updated_at
            ) VALUES (
                'not-an-int', '000001.SZ', 0,
                '2026-05-05T00:00:00Z', '2026-05-05T00:00:00Z'
            )
            """
        )
    with pytest.raises((sqlite3.IntegrityError, sqlite3.OperationalError)):
        conn.execute(
            """
            INSERT INTO paper_session (session_id, revision, payload_json)
            VALUES ('bad-json', 1, '{broken json')
            """
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO next_day_plan (
                plan_id, observation_date, created_at, payload_json
            ) VALUES (
                'bad-plan', '2026-05-06', '2026-05-06T00:00:00Z', '{broken json'
            )
            """
        )

    ledger_date_plan = " ".join(
        str(r[3])
        for r in conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT event_seq FROM ledger_event
            WHERE account_id = 'manual-1' AND trade_date > '2026-05-04'
            LIMIT 1
            """
        ).fetchall()
    )
    assert "USING" in ledger_date_plan
    assert "idx_ledger_event_account_trade_date" in ledger_date_plan
    assert "SCAN" not in ledger_date_plan

    ledger_inst_plan = " ".join(
        str(r[3])
        for r in conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT event_seq FROM ledger_event
            WHERE account_id = 'manual-1' AND instrument_id = 600519
            """
        ).fetchall()
    )
    assert "idx_ledger_event_account_instrument" in ledger_inst_plan
    assert "SCAN" not in ledger_inst_plan

    paper_plan = " ".join(
        str(r[3])
        for r in conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT session_id FROM paper_session
            WHERE account_id = 'paper:strat-a' AND trade_date = '2026-05-05'
            """
        ).fetchall()
    )
    assert "idx_paper_session_account_date" in paper_plan
    assert "SCAN" not in paper_plan


def test_workstation_v5_to_v6_migration_strict_backup_backfill_and_indexes(
    tmp_path: Path,
) -> None:
    """Full end-to-end v5 -> v6 upgrade preserves all RPO=0 user assets with STRICT."""
    ws_path, expected_ev2_hash = _seed_v5_workstation_and_reference(tmp_path)

    pool = SQLitePool(str(ws_path))
    try:
        initialize_workstation_storage(pool)

        # 1. Pre-migration online backup + SHA-256 sidecar verified
        backup_dir = ws_path.parent / "pre_migration_backups"
        backups = sorted(backup_dir.glob("workstation_v5_to_v8_*.sqlite"))
        assert len(backups) == 1
        backup_file = backups[0]
        sha_file = Path(f"{backup_file}.sha256")
        assert sha_file.is_file()
        recorded_sha = sha_file.read_text(encoding="utf-8").split()[0]
        assert recorded_sha == _sha256(backup_file)
        with closing(sqlite3.connect(backup_file)) as bconn:
            assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert bconn.execute("PRAGMA user_version").fetchone()[0] == 5

        conn = pool.get_connection()

        # 2. Schema version, integrity_check, foreign_key_check
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8
        assert [
            str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()
        ] == ["ok"]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        # 3. 21 retired tables dropped; all 51 retained tables exist and are STRICT
        table_defs = {
            str(name): str(sql)
            for name, sql in conn.execute(
                """
                SELECT name, sql FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                """
            ).fetchall()
        }
        assert len(table_defs) == 52
        assert (_RETIRED_PRE_0021_TABLES - {"strategy_spec"}).isdisjoint(table_defs)
        # In v7, strategy_spec is the canonical singular 5-block spec table (not v1).
        spec_cols = {
            str(r[1]) for r in conn.execute("PRAGMA table_info(strategy_spec)")
        }
        assert {"strategy_id", "version", "state", "payload_json"} <= spec_cols
        non_strict = [
            name for name, sql in table_defs.items() if "STRICT" not in sql.upper()
        ]
        assert non_strict == [], f"Tables missing STRICT: {non_strict}"

        # 4. Row counts conserved & lossless ledger replay
        for table_name, expected_count in (
            ("ledger_account", 1),
            ("ledger_event", 2),
            ("paper_session", 1),
            ("watchlist_item", 1),
            ("signal_execution_plan", 1),
            ("instrument_observation", 1),
            ("calendar_custom_event", 1),
            ("blind_replay_session", 1),
            ("signal_veto", 1),
            ("strategy_spec", 1),
            ("eod_signal_package", 1),
            ("strategy_portfolio", 0),
            ("saved_comparison_evidence", 1),
            ("next_day_plan", 1),
            ("research_judgment", 1),
            ("account_period_review", 1),
            ("backtest_run", 1),
            ("backtest_artifact", 1),
            ("universe", 1),
            ("universe_constituent", 1),
        ):
            actual = int(
                conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
            )
            assert actual == expected_count, (
                f"{table_name}: expected {expected_count}, got {actual}"
            )

        ev2_row = conn.execute(
            """
            SELECT event_hash, trade_date, event_type, instrument_id, ticker
            FROM ledger_event WHERE event_id = 'ev-002'
            """
        ).fetchone()
        assert tuple(ev2_row) == (
            expected_ev2_hash,
            "2026-05-05",
            AccountEventType.BUY.value,
            600519,
            "600519.SH",
        )

        # 5-7. Dual-anchor backfills, Decimal/INT/UTC, STRICT, EXPLAIN QUERY PLAN
        _assert_v6_backfills_and_types(conn)
        _assert_v6_strict_and_query_plans(conn)

        # 8. AccountEventJournal seamlessly appends new events post-migration
        journal = SqliteAccountEventJournal(SQLiteClient(pool))
        acct2 = AccountDefinition(
            account_id="manual-2",
            kind=AccountKind.MANUAL,
            name="Post-v6 Account",
            opened_at=datetime(2026, 5, 6, 9, 0, tzinfo=UTC),
            currency="CNY",
        )
        journal.create_account(acct2)
        journal.append(
            create_account_event(
                account=acct2,
                draft=AccountEventDraft(
                    event_id="ev-post-v6",
                    event_type=AccountEventType.DEPOSIT,
                    trade_date="2026-05-06",
                    settlement_date="2026-05-06",
                    recorded_at=datetime(2026, 5, 6, 9, 1, tzinfo=UTC),
                    idempotency_key="dep-post-v6",
                    actor="tester",
                    source=AccountEventSource.MANUAL_ENTRY,
                    gross_amount=Decimal("50000.00"),
                    note="post-v6 deposit",
                ),
            )
        )
        events = journal.list_events("manual-2")
        assert len(events) == 1
        assert events[0].event_id == "ev-post-v6"
    finally:
        pool.close_all()


@pytest.mark.integration
def test_execute_storage_migration_v2_backfills_real_tickers_from_staged_reference(
    tmp_path: Path,
) -> None:
    """migrate-storage-v2 stages reference.sqlite first so v6 resolves real tickers."""
    from ditto_apps.registry.storage_migration_v2 import execute_storage_migration_v2

    legacy_ditto = tmp_path / "state" / "ditto.sqlite"
    legacy_trading = tmp_path / "trading" / "trading.sqlite"
    legacy_ditto.parent.mkdir(parents=True, exist_ok=True)
    legacy_trading.parent.mkdir(parents=True, exist_ok=True)

    # Seed legacy state/ditto.sqlite with authoritative instrument_master mapping.
    d_conn = sqlite3.connect(str(legacy_ditto))
    try:
        d_conn.executescript(
            """
            CREATE TABLE instrument_master (
                instrument_id INTEGER PRIMARY KEY,
                ts_code TEXT NOT NULL UNIQUE,
                ticker TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                asset_class TEXT NOT NULL DEFAULT 'stock',
                exchange TEXT NOT NULL DEFAULT 'SSE',
                board TEXT,
                list_date TEXT,
                delist_date TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                etf_category TEXT,
                settlement_cycle INTEGER,
                limit_pct REAL,
                nav_lag_days INTEGER,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE instrument_alias (
                alias_id INTEGER PRIMARY KEY AUTOINCREMENT,
                instrument_id INTEGER NOT NULL,
                source TEXT NOT NULL,
                alias_code TEXT NOT NULL,
                effective_from TEXT NOT NULL,
                effective_to TEXT,
                UNIQUE (source, alias_code, effective_from)
            );
            CREATE TABLE trading_calendar (
                exchange TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                is_open INTEGER NOT NULL,
                PRIMARY KEY (exchange, trade_date)
            );
            """
        )
        d_conn.execute(
            """
            INSERT INTO instrument_master (
                instrument_id, ts_code, ticker, name, asset_class, exchange,
                board, list_date, is_active, updated_at
            ) VALUES (600519, '600519.SH', '600519', '贵州茅台', 'stock', 'SSE',
                      'main', '2001-08-27', 1, '2026-05-01T00:00:00Z')
            """
        )
        d_conn.commit()
    finally:
        d_conn.close()

    # Seed legacy trading/trading.sqlite with watchlist item lacking ts_code.
    v1_to_v5 = tuple(m for m in WORKSTATION_SQLITE_MIGRATIONS if m.version <= 5)
    t_pool = SQLitePool(str(legacy_trading))
    try:
        t_conn = t_pool.get_connection()
        run_sqlite_migrations(t_conn, v1_to_v5)
        t_conn.execute(
            """
            INSERT INTO watchlist_items (
                instrument_id, sort_order, thesis, invalidation_condition,
                created_at, updated_at
            ) VALUES (
                600519, 1, 'anchor', '', '2026-05-01T00:00:00Z',
                '2026-05-01T00:00:00Z'
            )
            """
        )
        t_conn.commit()
    finally:
        t_pool.close_all()

    execute_storage_migration_v2(tmp_path)

    ws_conn = sqlite3.connect(str(tmp_path / "workstation" / "workstation.sqlite"))
    try:
        row = ws_conn.execute(
            "SELECT instrument_id, ticker FROM watchlist_item "
            "WHERE instrument_id = 600519"
        ).fetchone()
        assert tuple(row) == (600519, "600519.SH")
    finally:
        ws_conn.close()


@pytest.mark.integration
def test_v6_merge_preexisting_renamed_table_preserves_colliding_autoincrement_rows(
    tmp_path: Path,
) -> None:
    """Pre-seeded v6 ledger_events rows with colliding event_seq=1 must not be lost."""
    ws_path = tmp_path / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    v1_to_v5 = tuple(m for m in WORKSTATION_SQLITE_MIGRATIONS if m.version <= 5)
    pool = SQLitePool(str(ws_path))
    try:
        conn = pool.get_connection()
        run_sqlite_migrations(conn, v1_to_v5)
        conn.execute(
            """
            INSERT INTO account_journal_accounts (
                account_id, account_kind, account_name, opened_at, currency
            ) VALUES (
                'manual-1', 'manual', 'M1', '2026-05-01T00:00:00Z', 'CNY'
            )
            """
        )
        ev_v5_payload = json.dumps(
            {
                "event_id": "evt-v5",
                "account_id": "manual-1",
                "event_type": AccountEventType.DEPOSIT.value,
                "trade_date": "2026-05-01",
                "settlement_date": "2026-05-01",
                "recorded_at": "2026-05-01T09:00:00Z",
                "idempotency_key": "k-v5",
                "actor": "tester",
                "source": AccountEventSource.MANUAL_ENTRY.value,
                "gross_amount": "100.00",
            }
        )
        ev_v6_payload = json.dumps(
            {
                "event_id": "evt-v6",
                "account_id": "manual-1",
                "event_type": AccountEventType.DEPOSIT.value,
                "trade_date": "2026-05-02",
                "settlement_date": "2026-05-02",
                "recorded_at": "2026-05-02T09:00:00Z",
                "idempotency_key": "k-v6",
                "actor": "tester",
                "source": AccountEventSource.MANUAL_ENTRY.value,
                "gross_amount": "200.00",
            }
        )
        conn.execute(
            """
            INSERT INTO account_journal_events (
                event_seq, event_id, account_id, idempotency_key,
                payload_json, event_hash
            ) VALUES (1, 'evt-v5', 'manual-1', 'k-v5', ?, 'hash-v5')
            """,
            (ev_v5_payload,),
        )
        # Pre-seeded v6 table with distinct event_id but colliding event_seq=1.
        conn.execute(
            """
            CREATE TABLE ledger_events (
                event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                account_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                event_hash TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_seq, event_id, account_id, idempotency_key,
                payload_json, event_hash
            ) VALUES (1, 'evt-v6', 'manual-1', 'k-v6', ?, 'hash-v6')
            """,
            (ev_v6_payload,),
        )
        conn.commit()
        run_sqlite_migrations(conn, WORKSTATION_SQLITE_MIGRATIONS)
        event_ids = {
            str(r[0])
            for r in conn.execute("SELECT event_id FROM ledger_event").fetchall()
        }
        assert event_ids == {"evt-v5", "evt-v6"}
    finally:
        pool.close_all()


@pytest.mark.integration
def test_readonly_legacy_compat_container_resolves_broker_event_port_without_write_ddl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Read-only DI container must resolve BrokerEventDataPort without write DDL."""
    from ditto_apps.registry.container import make_app_container
    from ditto_execution.contracts import BrokerEventDataPort

    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))
    monkeypatch.setenv("DITTO_DATA_ROOT", str(tmp_path))

    # First create workstation + compat DB in writable mode.
    w_container = make_app_container(read_only_workstation=False)
    try:
        _ = w_container.get(BrokerEventDataPort)
    finally:
        w_container.close()

    # Now resolve in read-only mode on the existing DB file.
    r_container = make_app_container(read_only_workstation=True)
    try:
        port = r_container.get(BrokerEventDataPort)
        assert port is not None
    finally:
        r_container.close()


@pytest.mark.integration
def test_ops_restore_workstation_enforces_decoupled_data_root_lake_writer_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """restore-workstation probes <data_root>/lake/.writer.lock under split roots."""
    import fcntl
    import json

    from ditto_apps.cli.commands.ops import app as ops_app
    from typer.testing import CliRunner

    state_root = tmp_path / "ssd_state"
    data_root = tmp_path / "hdd_data"
    (state_root / "workstation").mkdir(parents=True, exist_ok=True)
    (state_root / "reference").mkdir(parents=True, exist_ok=True)
    (data_root / "lake").mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.setenv("DITTO_DATA_ROOT", str(data_root))
    for env_key in (
        "DITTO_SQLITE_PATH",
        "DITTO_WORKSTATION_SQLITE_PATH",
        "DITTO_METADATA_SQLITE_PATH",
        "DATA_STORE__SQLITE_PATH",
        "DATA_STORE__METADATA_SQLITE_PATH",
    ):
        monkeypatch.delenv(env_key, raising=False)

    # Seed minimal workstation + reference DBs and create a valid backup archive.
    ws_pool = SQLitePool(str(state_root / "workstation" / "workstation.sqlite"))
    try:
        run_sqlite_migrations(ws_pool.get_connection(), WORKSTATION_SQLITE_MIGRATIONS)
    finally:
        ws_pool.close_all()
    _ = ReferenceStore(state_root)

    runner = CliRunner()
    bak = runner.invoke(
        ops_app,
        [
            "backup-workstation",
            "--state-root",
            str(state_root),
            "--profile",
            "core",
            "--force",
        ],
    )
    assert bak.exit_code == 0, bak.stdout
    archive_path = Path(json.loads(bak.stdout)["archive_path"])
    assert archive_path.is_file()

    # Hold exclusive flock on <data_root>/lake/.writer.lock (NOT state_root/lake).
    lock_file = data_root / "lake" / ".writer.lock"
    with lock_file.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            res = runner.invoke(
                ops_app,
                [
                    "restore-workstation",
                    "--state-root",
                    str(state_root),
                    "--archive",
                    str(archive_path),
                ],
            )
            assert res.exit_code == 1
            payload = json.loads(res.stdout)
            assert payload["reason"] == "WORKSTATION_RESTORE_ACTIVE_LOCK"
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@pytest.mark.integration
def test_split_root_tushare_env_consistent_across_setup_config_and_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """setup, preload_runtime_secrets, ConfigProvider, and CLI agree on split roots."""
    from ditto_apps.cli.commands.data import _resolve_cli_credentials
    from ditto_apps.cli.main import app as cli_app
    from ditto_apps.registry.infra import config as cfg_mod
    from ditto_apps.registry.infra.config import preload_runtime_secrets
    from typer.testing import CliRunner

    state_root = tmp_path / "ssd_state"
    data_root = tmp_path / "hdd_data"
    state_root.mkdir(parents=True, exist_ok=True)
    data_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.setenv("DITTO_DATA_ROOT", str(data_root))
    for env_key in (
        "DITTO_SQLITE_PATH",
        "DITTO_WORKSTATION_SQLITE_PATH",
        "DITTO_METADATA_SQLITE_PATH",
        "DATA_STORE__SQLITE_PATH",
        "DATA_STORE__METADATA_SQLITE_PATH",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv(cfg_mod._KEYRING_PRELOADED_ENV_VAR, raising=False)
    monkeypatch.setattr(cfg_mod, "_read_keyring_secret", lambda _s, _k: None)
    monkeypatch.setattr(cfg_mod, "_load_keyring_secret", lambda _s, _k: None)
    from ditto_apps.cli.commands import setup as setup_mod

    orig_diag = setup_mod.run_setup_diagnosis
    monkeypatch.setattr(
        setup_mod,
        "run_setup_diagnosis",
        lambda **kw: orig_diag(**kw, probe_fn=lambda _tok: (5000, None)),
    )

    runner = CliRunner()
    res = runner.invoke(cli_app, ["setup", "--token", "tok-split-root-123", "--json"])
    assert res.exit_code == 0, res.stdout
    assert (state_root / "config" / "tushare.env").is_file()

    # 1. CLI credentials resolver reads it under split roots.
    creds = _resolve_cli_credentials(data_root=data_root, state_root=state_root)
    assert creds.tushare_token == "tok-split-root-123"

    # 2. ConfigProvider reads it without env TUSHARE_TOKEN.
    from ditto_apps.registry.container import make_app_container
    from ditto_data.config.data_source import DataSourceSettings

    container = make_app_container(read_only_workstation=True)
    try:
        ds_settings = container.get(DataSourceSettings)
        assert ds_settings.tushare_token == "tok-split-root-123"
    finally:
        container.close()

    # 3. preload_runtime_secrets populates TUSHARE_TOKEN into env.
    preload_runtime_secrets()
    assert cfg_mod.os.getenv("TUSHARE_TOKEN") == "tok-split-root-123"
