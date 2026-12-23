"""Composition binding & sequential migrations for ADR 0024 ``workstation.sqlite``."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from importlib.resources import files
from pathlib import Path

from dishka import Provider, Scope, provide
from ditto_data.config.data_store import DataStoreSettings
from ditto_execution.di import (
    EXECUTION_V2_DDL,
    EXECUTION_V3_DDL,
    apply_execution_v1_migration,
)
from ditto_platform.foundation import (
    LegacyCompatDatabase,
    SQLiteMigration,
    SQLiteMigrationError,
    SQLitePool,
    WorkstationDatabase,
    format_utc_iso,
    logger,
    read_sqlite_user_version,
    run_sqlite_migrations,
    split_sql_statements,
    utc_iso_now,
)

__all__ = [
    "WORKSTATION_SQLITE_MIGRATIONS",
    "WorkstationStorageProvider",
    "create_pre_migration_online_backup",
    "initialize_workstation_storage",
    "record_workstation_maintenance_marker",
]

_WORKSTATION_V4_USER_AUTHORED_CONFIG_DDL = """
CREATE TABLE IF NOT EXISTS alert_preferences (
    rule_key TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    macos_enabled INTEGER NOT NULL CHECK (macos_enabled IN (0, 1)),
    email_enabled INTEGER NOT NULL CHECK (email_enabled IN (0, 1)),
    cooldown_minutes INTEGER NOT NULL CHECK (cooldown_minutes >= 0),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_specs_v3 (
    strategy_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft', 'active', 'archived')),
    spec_hash TEXT NOT NULL,
    auto_follow_paper INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow_paper IN (0, 1)),
    paper_price_mode TEXT NOT NULL DEFAULT 'next_open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (strategy_id, version)
);

CREATE INDEX IF NOT EXISTS idx_strategy_specs_v3_state
    ON strategy_specs_v3 (state, updated_at DESC);

CREATE TABLE IF NOT EXISTS strategy_portfolios (
    portfolio_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    weighting_mode TEXT NOT NULL
        CHECK (weighting_mode IN ('fixed', 'inverse_vol', 'risk_parity')),
    rebalance_sync_mode TEXT NOT NULL DEFAULT 'unified'
        CHECK (rebalance_sync_mode IN ('unified', 'independent')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_portfolio_members (
    portfolio_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    fixed_weight REAL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    PRIMARY KEY (portfolio_id, strategy_id),
    FOREIGN KEY (portfolio_id)
        REFERENCES strategy_portfolios(portfolio_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_strategy_portfolio_members_strategy
    ON strategy_portfolio_members (strategy_id);

CREATE TABLE IF NOT EXISTS screener_watched_filters (
    screener_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
"""

_LEGACY_PRE219_COMPAT_DDL = """
CREATE TABLE IF NOT EXISTS derived_spec (
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    role TEXT NOT NULL,
    materialization_profile TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (derived_id, version)
);

CREATE TABLE IF NOT EXISTS derived_version (
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    is_online INTEGER NOT NULL,
    is_primary INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT,
    PRIMARY KEY (derived_id, version)
);

CREATE TABLE IF NOT EXISTS derived_run (
    run_id TEXT PRIMARY KEY,
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    mode TEXT NOT NULL,
    trigger TEXT NOT NULL,
    request_start TEXT NOT NULL,
    request_end TEXT NOT NULL,
    compute_start TEXT NOT NULL,
    compute_end TEXT NOT NULL,
    source_snapshot_id TEXT,
    status TEXT NOT NULL,
    rows_written INTEGER NOT NULL,
    partitions_written TEXT NOT NULL,
    error_message TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_derived_run_lookup
    ON derived_run(derived_id, version, created_at DESC);

CREATE TABLE IF NOT EXISTS derived_partition (
    run_id TEXT NOT NULL,
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    partition_key TEXT NOT NULL,
    partition_path TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    checksum TEXT,
    written_at TEXT NOT NULL,
    PRIMARY KEY (run_id, partition_key)
);

CREATE TABLE IF NOT EXISTS derived_checkpoint (
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    partition_key TEXT NOT NULL,
    status TEXT NOT NULL,
    rows_written INTEGER NOT NULL,
    checksum TEXT,
    error_message TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    PRIMARY KEY (derived_id, version, partition_key)
);

CREATE TABLE IF NOT EXISTS derived_dependency (
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    dependency_kind TEXT NOT NULL,
    dependency_ref TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (derived_id, version, dependency_kind, dependency_ref)
);

CREATE INDEX IF NOT EXISTS idx_derived_dependency_ref
    ON derived_dependency(dependency_ref);

CREATE TABLE IF NOT EXISTS derived_state (
    derived_id TEXT PRIMARY KEY,
    active_version INTEGER,
    coverage_start TEXT,
    coverage_end TEXT,
    watermark TEXT,
    latest_run_id TEXT,
    latest_run_status TEXT,
    total_rows INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS compiled_expression_cache (
    cache_key TEXT PRIMARY KEY,
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    compiler_fingerprint TEXT NOT NULL,
    compile_input_hash TEXT NOT NULL,
    analysis_json TEXT NOT NULL,
    compile_identity_json TEXT NOT NULL,
    expression_repr TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS compiled_expression_operator (
    cache_key TEXT NOT NULL,
    operator_name TEXT NOT NULL,
    operator_version TEXT NOT NULL,
    PRIMARY KEY (cache_key, operator_name)
);

CREATE TABLE IF NOT EXISTS derived_spec_operator (
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    operator_name TEXT NOT NULL,
    operator_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (derived_id, version, operator_name)
);

CREATE TABLE IF NOT EXISTS broker_events (
    event_id        TEXT PRIMARY KEY,
    run_id          TEXT    NOT NULL,
    broker          TEXT    NOT NULL,
    event_type      TEXT    NOT NULL,
    event_time      TEXT    NOT NULL,
    order_id        TEXT    NULL,
    broker_order_id TEXT    NULL,
    fill_id         TEXT    NULL,
    instrument_id   INTEGER NULL,
    status          TEXT    NULL,
    correlation_id  TEXT    NULL,
    payload         TEXT    NOT NULL DEFAULT '{}',
    created_at      TEXT    NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_broker_events_run_time
    ON broker_events(run_id, event_time);
CREATE INDEX IF NOT EXISTS idx_broker_events_run_order
    ON broker_events(run_id, order_id);
CREATE INDEX IF NOT EXISTS idx_broker_events_run_broker_order
    ON broker_events(run_id, broker_order_id);
CREATE INDEX IF NOT EXISTS idx_broker_events_run_fill
    ON broker_events(run_id, fill_id);
"""

_LEGACY_STRATEGY_RUN_COLUMNS: tuple[tuple[str, str], ...] = (
    ("parent_run_id", "TEXT NOT NULL DEFAULT ''"),
    ("progress_pct", "REAL NOT NULL DEFAULT 0.0"),
    ("current_step", "TEXT NOT NULL DEFAULT ''"),
    ("completed_days", "INTEGER NOT NULL DEFAULT 0"),
    ("total_days", "INTEGER NOT NULL DEFAULT 0"),
    ("config_json", "TEXT NOT NULL DEFAULT ''"),
)

_LEGACY_STRATEGY_RUN_CHECKPOINT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("account_state_json", "TEXT NOT NULL DEFAULT ''"),
    ("account_state_hash", "TEXT NOT NULL DEFAULT ''"),
    ("settlement_state_json", "TEXT NOT NULL DEFAULT ''"),
    ("settlement_state_hash", "TEXT NOT NULL DEFAULT ''"),
    ("runtime_state_json", "TEXT NOT NULL DEFAULT ''"),
    ("runtime_state_hash", "TEXT NOT NULL DEFAULT ''"),
)

_INT_DIGITS_RE = re.compile(r"(\d+)")


def _backfill_legacy_v5_columns(
    conn: sqlite3.Connection,
    table: str,
    columns: tuple[tuple[str, str], ...],
) -> None:
    existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
    if not existing:
        return
    for col_name, col_def in columns:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def _apply_workstation_v5_migration(conn: sqlite3.Connection) -> None:
    """Apply ADR 0024 v5 consolidation into ``workstation.sqlite``."""
    _backfill_legacy_v5_columns(conn, "strategy_run", _LEGACY_STRATEGY_RUN_COLUMNS)
    _backfill_legacy_v5_columns(
        conn, "strategy_run_checkpoint", _LEGACY_STRATEGY_RUN_CHECKPOINT_COLUMNS
    )
    schema_sql = (
        files("ditto_apps.registry.infra") / "workstation_v5_schema.sql"
    ).read_text(encoding="utf-8")
    for statement in split_sql_statements(schema_sql):
        conn.execute(statement)


def _discover_reference_db_path(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list").fetchall():
        if str(row[1]) == "main":
            raw = str(row[2] or "").strip()
            if not raw:
                return None
            db_path = Path(raw)
            candidates = (
                db_path.parent.parent / "reference" / "reference.sqlite",
                db_path.parent / "reference" / "reference.sqlite",
                db_path.parent / "reference.sqlite",
            )
            for candidate in candidates:
                if candidate.is_file():
                    return candidate
            return None
    return None


def _load_reference_ticker_map(ref_db_path: Path | None) -> dict[int, str]:
    if ref_db_path is None or not ref_db_path.is_file():
        return {}
    uri = f"{ref_db_path.resolve(strict=True).as_uri()}?mode=ro"
    mapping: dict[int, str] = {}
    with closing(sqlite3.connect(uri, uri=True, timeout=10.0)) as ref_conn:
        tables = {
            str(r[0])
            for r in ref_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "instrument" in tables:
            for iid, vendor_code in ref_conn.execute(
                "SELECT instrument_id, vendor_code FROM instrument"
            ).fetchall():
                if iid is not None and vendor_code:
                    mapping[int(iid)] = str(vendor_code).strip()
        elif "instrument_master" in tables:
            for iid, ts_code in ref_conn.execute(
                "SELECT instrument_id, ts_code FROM instrument_master"
            ).fetchall():
                if iid is not None and ts_code:
                    mapping[int(iid)] = str(ts_code).strip()
    return mapping


def _to_decimal_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        msg = f"Invalid numeric price during v6 migration: {value!r}"
        raise SQLiteMigrationError(msg) from exc
    return format(dec, "f")


def _to_utc_z(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return format_utc_iso(text)


def _to_utc_z_req(value: object) -> str:
    if value is None:
        return utc_iso_now()
    text = str(value).strip()
    if not text:
        return utc_iso_now()
    return format_utc_iso(text)


def _parse_int_opt(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.isdecimal():
        return int(text)
    match = _INT_DIGITS_RE.search(text)
    return int(match.group(1)) if match is not None else None


def _ensure_json(value: object, fallback: str | None) -> str | None:
    if value is None:
        return fallback
    text = str(value).strip()
    if not text:
        return fallback
    try:
        json.loads(text)
    except ValueError:
        return fallback if fallback is not None else json.dumps(text)
    return text


_V5_TO_V6_RENAMED_TABLES: tuple[tuple[str, str], ...] = (
    ("account_journal_accounts", "ledger_accounts"),
    ("account_journal_events", "ledger_events"),
    ("strategy_specs_v3", "strategy_specs"),
    ("eod_signal_packages_v3", "eod_signal_packages"),
    ("saved_comparison_evidences", "saved_comparison_evidence"),
    ("next_day_plan", "next_day_plans"),
    ("research_judgment", "research_judgments"),
    ("account_period_review", "account_period_reviews"),
    ("strategy_run", "backtest_runs"),
    ("strategy_run_checkpoint", "backtest_run_checkpoints"),
    ("strategy_artifact", "backtest_artifacts"),
    ("universe", "universes"),
    ("universe_constituent", "universe_constituents"),
    ("universe_membership_observation", "universe_membership_observations"),
    ("universe_rebalance", "universe_rebalances"),
)


_V6_TO_V7_RENAMED_TABLES: tuple[tuple[str, str], ...] = (
    ("reconciliation_repair_actions", "reconciliation_repair_action"),
    ("ledger_accounts", "ledger_account"),
    ("ledger_events", "ledger_event"),
    ("paper_sessions", "paper_session"),
    ("paper_session_mutations", "paper_session_mutation"),
    ("paper_executions", "paper_execution"),
    ("paper_reconciliations", "paper_reconciliation"),
    ("paper_auto_follow_bindings", "paper_auto_follow_binding"),
    ("signal_execution_plans", "signal_execution_plan"),
    ("signal_plan_fill_legs", "signal_plan_fill_leg"),
    ("order_draft_batches", "order_draft_batch"),
    ("signal_vetoes", "signal_veto"),
    ("watchlist_items", "watchlist_item"),
    ("instrument_observations", "instrument_observation"),
    ("calendar_custom_events", "calendar_custom_event"),
    ("research_study_drafts", "research_study_draft"),
    ("falsified_hypotheses", "falsified_hypothesis"),
    ("private_research_notes", "private_research_note"),
    ("blind_replay_sessions", "blind_replay_session"),
    ("strategy_specs", "strategy_spec"),
    ("eod_signal_packages", "eod_signal_package"),
    ("strategy_portfolios", "strategy_portfolio"),
    ("strategy_portfolio_members", "strategy_portfolio_member"),
    ("screener_watched_filters", "screener_watched_filter"),
    ("screener_saved_runs", "screener_saved_run"),
    ("backtest_runs", "backtest_run"),
    ("backtest_run_checkpoints", "backtest_run_checkpoint"),
    ("backtest_artifacts", "backtest_artifact"),
    ("custom_factors", "custom_factor"),
    ("external_alpha_signals", "external_alpha_signal"),
    ("universes", "universe"),
    ("universe_constituents", "universe_constituent"),
    ("universe_membership_observations", "universe_membership_observation"),
    ("universe_rebalances", "universe_rebalance"),
    ("next_day_plans", "next_day_plan"),
    ("research_judgments", "research_judgment"),
    ("account_period_reviews", "account_period_review"),
    ("risk_events", "risk_event"),
    ("risk_state_snapshots", "risk_state_snapshot"),
    ("daily_risk_reports", "daily_risk_report"),
    ("alert_preferences", "alert_preference"),
    ("workstation_maintenance_markers", "workstation_maintenance_marker"),
)


_V5_SOURCE_TABLE_NAMES_REUSED_IN_V7: frozenset[str] = frozenset(
    {
        "next_day_plan",
        "research_judgment",
        "account_period_review",
        "universe",
        "universe_constituent",
        "universe_membership_observation",
        "universe_rebalance",
    }
)


def _copy_common_columns(
    conn: sqlite3.Connection,
    *,
    from_table: str,
    to_table: str,
    exclude_cols: frozenset[str] = frozenset(),
    order_by: str | None = None,
) -> None:
    """Copy shared non-generated columns between two tables via ``INSERT OR IGNORE``."""
    target_cols = {
        str(r[1])
        for r in conn.execute(f"PRAGMA table_xinfo({to_table})").fetchall()
        if int(r[6]) == 0 and str(r[1]) not in exclude_cols
    }
    src_info = conn.execute(f"PRAGMA table_xinfo({from_table})").fetchall()
    src_all_cols = {str(r[1]) for r in src_info}
    shared_cols = [
        str(r[1]) for r in src_info if int(r[6]) == 0 and str(r[1]) in target_cols
    ]
    if not shared_cols:
        return
    cols_sql = ", ".join(shared_cols)
    order_sql = (
        f" ORDER BY {order_by} ASC" if order_by and order_by in src_all_cols else ""
    )
    conn.execute(
        f"INSERT OR IGNORE INTO {to_table} ({cols_sql}) "  # noqa: S608
        f"SELECT {cols_sql} FROM {from_table}{order_sql}"
    )


def _merge_preexisting_renamed_tables(
    conn: sqlite3.Connection,
    renamed_tables: tuple[tuple[str, str], ...],
) -> None:
    """Fold any pre-seeded target tables into source tables before table rename."""
    table_ddls = {
        str(r[0]): str(r[1] or "")
        for r in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    for src_name, dst_name in renamed_tables:
        if dst_name not in table_ddls:
            continue
        if src_name in table_ddls:
            src_info = conn.execute(f"PRAGMA table_xinfo({src_name})").fetchall()
            pk_rows = [r for r in src_info if int(r[5]) > 0]
            has_autoincrement = "AUTOINCREMENT" in table_ddls[src_name].upper()
            surrogate_pk = (
                str(pk_rows[0][1])
                if has_autoincrement
                and len(pk_rows) == 1
                and str(pk_rows[0][2]).upper() == "INTEGER"
                else None
            )
            src_has_rows = (
                conn.execute(f"SELECT 1 FROM {src_name} LIMIT 1").fetchone()  # noqa: S608
                is not None
            )
            exclude = (
                frozenset({surrogate_pk})
                if surrogate_pk and src_has_rows
                else frozenset()
            )
            _copy_common_columns(
                conn,
                from_table=dst_name,
                to_table=src_name,
                exclude_cols=exclude,
                order_by=surrogate_pk,
            )
        conn.execute(f"DROP TABLE {dst_name}")


def _preserve_preexisting_v7_tables_before_v6(conn: sqlite3.Connection) -> None:
    """
    Protect v7 domain tables pre-seeded at user_version=0 during v6 upgrade.

    1. If a v7 5-block ``strategy_spec`` table (identifiable by ``payload_json``)
       already exists alongside ``strategy_specs_v3``, fold its rows into
       ``strategy_specs_v3`` before v6 drops the retired v1 ``strategy_spec`` table.
    2. Drop secondary indexes on pre-seeded v7-only singular tables so they cannot
       collide with v6 ``CREATE INDEX`` statements; their rows remain intact and
       are folded losslessly during v7 migration.
    """
    existing_tables = {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    if "strategy_spec" in existing_tables and "strategy_specs_v3" in existing_tables:
        spec_cols = {
            str(r[1])
            for r in conn.execute("PRAGMA table_xinfo(strategy_spec)").fetchall()
            if int(r[6]) == 0
        }
        if "payload_json" in spec_cols:
            _copy_common_columns(
                conn,
                from_table="strategy_spec",
                to_table="strategy_specs_v3",
            )

    v7_only_targets = {
        dst
        for _, dst in _V6_TO_V7_RENAMED_TABLES
        if dst not in _V5_SOURCE_TABLE_NAMES_REUSED_IN_V7 and dst != "strategy_spec"
    }
    for tbl_name in sorted(v7_only_targets & existing_tables):
        for (idx_name,) in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'index' AND sql IS NOT NULL AND tbl_name = ?",
            (tbl_name,),
        ).fetchall():
            conn.execute(f'DROP INDEX IF EXISTS "{idx_name}"')


def _snapshot_sqlite_sequences(conn: sqlite3.Connection) -> dict[str, int]:
    """Read current ``sqlite_sequence`` high-water marks if the table exists."""
    has_seq = (
        conn.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type = 'table' AND name = 'sqlite_sequence'"
        ).fetchone()
        is not None
    )
    if not has_seq:
        return {}
    return {
        str(name): int(seq)
        for name, seq in conn.execute(
            "SELECT name, seq FROM sqlite_sequence"
        ).fetchall()
        if seq is not None
    }


def _restore_renamed_sqlite_sequences(
    conn: sqlite3.Connection,
    prior_sequences: dict[str, int],
    renamed_tables: tuple[tuple[str, str], ...],
) -> None:
    """Restore ``AUTOINCREMENT`` high-water marks for renamed tables after rebuild."""
    if not prior_sequences:
        return
    current_sequences = _snapshot_sqlite_sequences(conn)
    for src_name, dst_name in renamed_tables:
        target_seq = max(
            prior_sequences.get(src_name, 0),
            prior_sequences.get(dst_name, 0),
        )
        if target_seq <= 0:
            continue
        cur_seq = current_sequences.get(dst_name)
        if cur_seq is None:
            conn.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)",
                (dst_name, target_seq),
            )
        elif cur_seq < target_seq:
            conn.execute(
                "UPDATE sqlite_sequence SET seq = ? WHERE name = ?",
                (target_seq, dst_name),
            )


def _apply_workstation_v6_migration(conn: sqlite3.Connection) -> None:
    """Apply local-218 v6 STRICT, de-versioned, dual-anchor workstation migration."""
    _merge_preexisting_renamed_tables(conn, _V5_TO_V6_RENAMED_TABLES)
    _preserve_preexisting_v7_tables_before_v6(conn)
    ref_map = _load_reference_ticker_map(_discover_reference_db_path(conn))

    def _resolve_ticker(instrument_id: object, existing: object) -> str | None:
        if existing is not None:
            existing_str = str(existing).strip()
            if existing_str:
                return existing_str
        if instrument_id is None:
            return None
        iid = int(str(instrument_id))
        return ref_map.get(iid) or f"UNKNOWN:{iid}"

    conn.create_function("_v6_resolve_ticker", 2, _resolve_ticker)
    conn.create_function("_v6_to_decimal_text", 1, _to_decimal_text)
    conn.create_function("_v6_to_utc_z", 1, _to_utc_z)
    conn.create_function("_v6_to_utc_z_req", 1, _to_utc_z_req)
    conn.create_function("_v6_parse_int_opt", 1, _parse_int_opt)
    conn.create_function("_v6_ensure_json", 2, _ensure_json)
    try:
        schema_sql = (
            files("ditto_apps.registry.infra") / "workstation_v6_schema.sql"
        ).read_text(encoding="utf-8")
        for statement in split_sql_statements(schema_sql):
            conn.execute(statement)
    finally:
        for fn_name, nargs in (
            ("_v6_resolve_ticker", 2),
            ("_v6_to_decimal_text", 1),
            ("_v6_to_utc_z", 1),
            ("_v6_to_utc_z_req", 1),
            ("_v6_parse_int_opt", 1),
            ("_v6_ensure_json", 2),
        ):
            conn.create_function(fn_name, nargs, None)


_RETIRED_EMPTY_PRE_V6_TABLES: tuple[str, ...] = (
    "account_snapshots",
    "actual_positions",
    "execution_fill_adjustments",
    "execution_fills",
    "trade_intents",
)


def _prune_retired_empty_pre_v6_tables(conn: sqlite3.Connection) -> None:
    """Drop retired pre-ADR-0024 tables only when empty; fail closed if non-empty."""
    existing = {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    for tbl in _RETIRED_EMPTY_PRE_V6_TABLES:
        if tbl not in existing:
            continue
        row = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()  # noqa: S608
        count = int(row[0]) if row is not None else 0
        if count > 0:
            msg = (
                f"Refusing to drop non-empty retired pre-v6 table {tbl!r} "
                f"({count} row(s)) during v7 migration"
            )
            raise SQLiteMigrationError(msg)
        conn.execute(f"DROP TABLE {tbl}")


def _apply_workstation_v7_migration(conn: sqlite3.Connection) -> None:
    """Apply local-221 G5C v7 singular STRICT, WITHOUT ROWID & index migration."""
    prior_sequences = _snapshot_sqlite_sequences(conn)
    _merge_preexisting_renamed_tables(conn, _V6_TO_V7_RENAMED_TABLES)
    _prune_retired_empty_pre_v6_tables(conn)
    schema_sql = (
        files("ditto_apps.registry.infra") / "workstation_v7_schema.sql"
    ).read_text(encoding="utf-8")
    for statement in split_sql_statements(schema_sql):
        conn.execute(statement)
    _restore_renamed_sqlite_sequences(conn, prior_sequences, _V6_TO_V7_RENAMED_TABLES)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_pre_migration_online_backup(
    db_path: Path,
    *,
    from_version: int,
    to_version: int,
) -> tuple[Path, str]:
    """
    Create a verified SQLite online backup + SHA-256 sidecar before upgrading.

    Uses ``sqlite3.Connection.backup()`` outside any migration transaction, checks
    ``PRAGMA integrity_check`` on the backup copy, writes ``<backup>.sha256``,
    and fsyncs both files.
    """
    backup_dir = db_path.parent / "pre_migration_backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = (
        backup_dir / f"{db_path.stem}_v{from_version}_to_v{to_version}_{stamp}.sqlite"
    )
    sha_path = Path(f"{backup_path}.sha256")

    with (
        closing(sqlite3.connect(str(db_path), timeout=30.0)) as src_conn,
        closing(sqlite3.connect(str(backup_path), timeout=30.0)) as dst_conn,
    ):
        src_conn.backup(dst_conn)
        integrity = [
            str(r[0]) for r in dst_conn.execute("PRAGMA integrity_check").fetchall()
        ]
        if integrity != ["ok"]:
            backup_path.unlink(missing_ok=True)
            raise SQLiteMigrationError(
                f"Pre-migration online backup integrity_check failed: {integrity}"
            )

    sha256 = _sha256_file(backup_path)
    sha_path.write_text(f"{sha256}  {backup_path.name}\n", encoding="utf-8")
    for fpath in (backup_path, sha_path):
        with fpath.open("rb") as fh:
            os.fsync(fh.fileno())

    logger.info(
        "Created pre-migration SQLite online backup",
        event="workstation_pre_migration_backup",
        from_version=from_version,
        to_version=to_version,
        backup_path=str(backup_path),
        sha256=sha256,
    )
    return backup_path, sha256


_WORKSTATION_V8_TRIAL_DEDUP_DDL = """
CREATE TABLE IF NOT EXISTS strategy_trial_dedup (
    dedup_key TEXT PRIMARY KEY,
    strategy_family TEXT NOT NULL,
    trial_scope TEXT NOT NULL
        CHECK (trial_scope IN ('candidate', 'walk_forward_design')),
    recorded_trials INTEGER NOT NULL CHECK (recorded_trials >= 0),
    spec_fingerprint TEXT NOT NULL,
    first_recorded_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_strategy_trial_dedup_family_scope
    ON strategy_trial_dedup (strategy_family, trial_scope);
"""

WORKSTATION_SQLITE_MIGRATIONS: tuple[SQLiteMigration, ...] = (
    SQLiteMigration(
        version=1,
        name="initial_trading_ledger_v1",
        apply=apply_execution_v1_migration,
    ),
    SQLiteMigration(
        version=2,
        name="signal_execution_plans_and_draft_batches_v2",
        sql=EXECUTION_V2_DDL,
    ),
    SQLiteMigration(
        version=3,
        name="user_authored_market_and_research_workspace_v3",
        sql=EXECUTION_V3_DDL,
    ),
    SQLiteMigration(
        version=4,
        name="user_authored_alerts_and_strategies_v4",
        sql=_WORKSTATION_V4_USER_AUTHORED_CONFIG_DDL,
    ),
    SQLiteMigration(
        version=5,
        name="workstation_adr0024_consolidation_v5",
        apply=_apply_workstation_v5_migration,
    ),
    SQLiteMigration(
        version=6,
        name="workstation_strict_deversioned_v6",
        apply=_apply_workstation_v6_migration,
        disable_foreign_keys=True,
    ),
    SQLiteMigration(
        version=7,
        name="workstation_singular_strict_and_indexes_v7",
        apply=_apply_workstation_v7_migration,
        disable_foreign_keys=True,
    ),
    SQLiteMigration(
        version=8,
        name="workstation_strategy_trial_dedup_v8",
        sql=_WORKSTATION_V8_TRIAL_DEDUP_DDL,
    ),
)


def initialize_workstation_storage(pool: SQLitePool) -> None:
    """Apply ordered PRAGMA user_version migrations to ``workstation.sqlite``."""
    conn = pool.get_connection()
    target_version = WORKSTATION_SQLITE_MIGRATIONS[-1].version
    current_version = read_sqlite_user_version(conn)
    if (
        0 < current_version < target_version
        and str(pool.db_path) != ":memory:"
        and pool.db_path.is_file()
    ):
        create_pre_migration_online_backup(
            pool.db_path,
            from_version=current_version,
            to_version=target_version,
        )
    run_sqlite_migrations(conn, WORKSTATION_SQLITE_MIGRATIONS)


def record_workstation_maintenance_marker(
    conn: sqlite3.Connection,
    marker_key: str,
) -> None:
    """Persist a one-time maintenance completion marker in ``workstation.sqlite``."""
    conn.execute(
        """
        INSERT OR IGNORE INTO workstation_maintenance_marker (
            marker_key, completed_at
        ) VALUES (?, ?)
        """,
        (marker_key, utc_iso_now()),
    )


class WorkstationStorageProvider(Provider):
    """Bind the single RPO=0 ``workstation/workstation.sqlite`` pool across the app."""

    scope = Scope.APP

    def __init__(self, *, read_only: bool = False) -> None:
        super().__init__()
        self._read_only = read_only

    @provide
    def sqlite_pool(
        self,
        settings: DataStoreSettings,
    ) -> Iterator[SQLitePool]:
        """Own the sole workstation SQLite pool (retiring ``metadata.sqlite``)."""
        database = settings.resolved_workstation_sqlite_path
        if self._read_only:
            pool = SQLitePool(str(database), read_only=True)
            try:
                pool.get_connection()
                yield pool
            finally:
                pool.close_all()
            return
        database.parent.mkdir(parents=True, exist_ok=True)
        pool = SQLitePool(str(database), synchronous="FULL")
        try:
            initialize_workstation_storage(pool)
            yield pool
        finally:
            pool.close_all()

    @provide
    def workstation_database(
        self,
        sqlite_pool: SQLitePool,
    ) -> WorkstationDatabase:
        """Bind ``WorkstationDatabase`` to initialized ``workstation.sqlite`` pool."""
        return WorkstationDatabase(sqlite_pool, schema_initialized=True)

    @provide
    def legacy_compat_database(
        self,
        settings: DataStoreSettings,
    ) -> Iterator[LegacyCompatDatabase]:
        """
        Bind disposable runtime SQLite pool for retiring pre-local-219 routes.

        Lazily instantiated by Dishka only when a retired v1/derived/lineage/broker
        route or legacy test fixture resolves one of those adapters. Keeps
        ``workstation/workstation.sqlite`` 100% pure RPO=0 v7 STRICT on disk.
        """
        database = (
            settings.resolved_state_root / "runtime" / "_legacy_pre219_compat.sqlite"
        )
        if self._read_only and not database.is_file():
            pool = SQLitePool(":memory:")
            try:
                pool.get_connection().executescript(_LEGACY_PRE219_COMPAT_DDL)
                yield LegacyCompatDatabase(pool, schema_initialized=True)
            finally:
                pool.close_all()
            return
        database.parent.mkdir(parents=True, exist_ok=True)
        pool = SQLitePool(str(database), read_only=self._read_only)
        try:
            if not self._read_only:
                conn = pool.get_connection()
                conn.executescript(_LEGACY_PRE219_COMPAT_DDL)
                conn.commit()
            yield LegacyCompatDatabase(pool, schema_initialized=True)
        finally:
            pool.close_all()
