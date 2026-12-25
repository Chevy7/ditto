"""Isolated workstation v8 -> v9 migration, rollback & backup downgrade tests."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from ditto_apps.registry.infra.workstation_storage import (
    WORKSTATION_BASELINE_VERSION,
    WORKSTATION_SCHEMA_VERSION,
    _load_workstation_schema_sql,
    initialize_workstation_storage,
)
from ditto_platform.foundation import (
    SQLiteMigrationError,
    SQLitePool,
    UnsupportedHistoricalSchemaVersionError,
    read_sqlite_user_version,
)


def _create_v8_db(db_path: Path, *, rows: tuple[tuple[str, str], ...]) -> None:
    sql_v9 = _load_workstation_schema_sql()
    sql_v8 = sql_v9.replace(
        "'all_target_regime', 'failed_only', 'inversion_pair', 'full'",
        "'all_crash_3of3', 'failed_only_2of3', 'inversion_pair', 'full'",
    )
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.executescript(sql_v8)
        for study_id, scope in rows:
            conn.execute(
                """
                INSERT INTO research_study_draft (
                    study_id, preset_key, formula, universe_scope,
                    date_start, date_end, cost_bps, question_type,
                    regime_highlight, validation_scope,
                    ablated_months_json, observation_months_json,
                    active_month, trial_max_weight, checked_at,
                    origin_snapshot_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    study_id,
                    "preset-a",
                    "cs_rank(fin.roe_ttm)",
                    "csi800",
                    "2024-01-01",
                    "2026-09-30",
                    12.5,
                    "crash_breadth",
                    "急跌",
                    scope,
                    "[]",
                    '["2026-03"]',
                    "2026-03",
                    0.1,
                    "2026-09-30",
                    '{"note":"verbatim-origin"}',
                    "2026-09-30T10:00:00Z",
                ),
            )
        conn.execute(f"PRAGMA user_version = {WORKSTATION_BASELINE_VERSION}")
        conn.commit()


@pytest.mark.integration
def test_workstation_v8_to_v9_four_enums_backup_idempotency_and_bounds(
    tmp_path: Path,
) -> None:
    """Verify non-empty v8->v9, empty v8->v9, fresh disk/memory 0->9, & bounds."""
    assert WORKSTATION_BASELINE_VERSION == 8
    assert WORKSTATION_SCHEMA_VERSION == 9

    # 1. Non-empty v8 with all 4 legacy enum values
    db_path = tmp_path / "workstation.sqlite"
    _create_v8_db(
        db_path,
        rows=(
            ("s1", "all_crash_3of3"),
            ("s2", "failed_only_2of3"),
            ("s3", "inversion_pair"),
            ("s4", "full"),
        ),
    )
    pool = SQLitePool(str(db_path))
    try:
        initialize_workstation_storage(pool)
        conn = pool.get_connection()
        assert read_sqlite_user_version(conn) == 9
        migrated = dict(
            conn.execute(
                "SELECT study_id, validation_scope FROM research_study_draft"
            ).fetchall()
        )
        assert migrated == {
            "s1": "all_target_regime",
            "s2": "failed_only",
            "s3": "inversion_pair",
            "s4": "full",
        }
        snap = conn.execute(
            "SELECT origin_snapshot_json, updated_at FROM research_study_draft "
            "WHERE study_id = 's1'"
        ).fetchone()
        assert snap is not None
        assert tuple(snap) == ('{"note":"verbatim-origin"}', "2026-09-30T10:00:00Z")
        # Legacy enum rejected by new CHECK constraint
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO research_study_draft (
                    study_id, preset_key, formula, universe_scope,
                    date_start, date_end, cost_bps, question_type,
                    validation_scope, updated_at
                ) VALUES ('s-bad', 'p', 'f', 'u', '2026-01-01', '2026-01-02',
                          10.0, 'custom', 'all_crash_3of3', '2026-01-02T00:00:00Z')
                """
            )
        # Pre-migration online backup + SHA sidecar created
        backups = list((tmp_path / "pre_migration_backups").glob("*.sqlite"))
        assert len(backups) == 1
        assert Path(f"{backups[0]}.sha256").is_file()
        # Second startup is a strict no-op (no extra backup created)
        initialize_workstation_storage(pool)
        assert len(list((tmp_path / "pre_migration_backups").glob("*.sqlite"))) == 1
    finally:
        pool.close_all()

    # 2. Empty v8 -> v9
    empty_v8 = tmp_path / "empty_v8.sqlite"
    _create_v8_db(empty_v8, rows=())
    p2 = SQLitePool(str(empty_v8))
    try:
        initialize_workstation_storage(p2)
        assert read_sqlite_user_version(p2.get_connection()) == 9
    finally:
        p2.close_all()

    # 3. Fresh disk DB (0 -> 9 in single step)
    fresh_disk = tmp_path / "fresh.sqlite"
    p3 = SQLitePool(str(fresh_disk))
    try:
        initialize_workstation_storage(p3)
        assert read_sqlite_user_version(p3.get_connection()) == 9
    finally:
        p3.close_all()

    # 4. Fresh :memory: DB (0 -> 9 in single step)
    p4 = SQLitePool(":memory:")
    try:
        initialize_workstation_storage(p4)
        assert read_sqlite_user_version(p4.get_connection()) == 9
    finally:
        p4.close_all()

    # 5. Rejected versions: v7 (historical) and v10 (future)
    old_db = tmp_path / "old_v7.sqlite"
    with closing(sqlite3.connect(str(old_db))) as c:
        c.execute("PRAGMA user_version = 7")
        c.commit()
    p5 = SQLitePool(str(old_db))
    try:
        with pytest.raises(UnsupportedHistoricalSchemaVersionError):
            initialize_workstation_storage(p5)
    finally:
        p5.close_all()

    future_db = tmp_path / "future_v10.sqlite"
    with closing(sqlite3.connect(str(future_db))) as c:
        c.execute("PRAGMA user_version = 10")
        c.commit()
    p6 = SQLitePool(str(future_db))
    try:
        with pytest.raises(SQLiteMigrationError, match="newer than supported"):
            initialize_workstation_storage(p6)
    finally:
        p6.close_all()


@pytest.mark.integration
def test_workstation_v8_to_v9_mid_tx_rollback_on_unknown_enum(tmp_path: Path) -> None:
    """Unknown enum aborts inside tx, rolling back version and preserving rows."""
    db_path = tmp_path / "bad_v8.sqlite"
    sql_v8 = _load_workstation_schema_sql().replace(
        "'all_target_regime', 'failed_only', 'inversion_pair', 'full'",
        "'all_crash_3of3', 'failed_only_2of3', 'unexpected_legacy', 'full'",
    )
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.executescript(sql_v8)
        conn.execute(
            """
            INSERT INTO research_study_draft (
                study_id, preset_key, formula, universe_scope,
                date_start, date_end, cost_bps, question_type,
                validation_scope, updated_at
            ) VALUES ('s-unk', 'p', 'f', 'u', '2026-01-01', '2026-01-02',
                      10.0, 'custom', 'unexpected_legacy', '2026-01-02T00:00:00Z')
            """
        )
        conn.execute("PRAGMA user_version = 8")
        conn.commit()

    pool = SQLitePool(str(db_path))
    try:
        with pytest.raises(SQLiteMigrationError, match="unexpected validation_scope"):
            initialize_workstation_storage(pool)
        assert read_sqlite_user_version(pool.get_connection()) == 8
        row = (
            pool.get_connection()
            .execute("SELECT validation_scope FROM research_study_draft")
            .fetchone()
        )
        assert row is not None
        assert tuple(row) == ("unexpected_legacy",)
    finally:
        pool.close_all()


@pytest.mark.integration
def test_workstation_backup_rejects_in_place_downgrade_from_v9_to_v8(
    tmp_path: Path,
) -> None:
    """In-place restore refuses overwriting a v9 live DB with a v8 backup."""
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupError,
        WorkstationBackupService,
    )

    live_v9 = tmp_path / "live_v9.sqlite"
    staged_v8 = tmp_path / "staged_v8.sqlite"
    for path, ver in ((live_v9, 9), (staged_v8, 8)):
        with closing(sqlite3.connect(str(path))) as conn:
            conn.execute(f"PRAGMA user_version = {ver}")
            conn.commit()

    # Non-existent target is a safe no-op.
    WorkstationBackupService._reject_downgrade_restore(
        "workstation", staged_v8, tmp_path / "missing.sqlite", None
    )
    # Same-version restore is allowed.
    WorkstationBackupService._reject_downgrade_restore(
        "workstation", staged_v8, staged_v8, None
    )
    # Downgrade restore (live v9 > staged v8) MUST fail closed.
    with pytest.raises(WorkstationBackupError, match="Refusing in-place downgrade"):
        WorkstationBackupService._reject_downgrade_restore(
            "workstation", staged_v8, live_v9, None
        )
    # Locked-connection path also fails closed.
    with closing(sqlite3.connect(str(live_v9))) as locked:
        with pytest.raises(WorkstationBackupError, match="live DB is v9, backup is v8"):
            WorkstationBackupService._reject_downgrade_restore(
                "workstation", staged_v8, live_v9, locked
            )
    # Corrupt staged backup fails closed; corrupt live target allows DR recovery.
    corrupt = tmp_path / "corrupt.sqlite"
    corrupt.write_bytes(b"not-a-sqlite-db")
    with pytest.raises(WorkstationBackupError, match="Cannot verify backup schema"):
        WorkstationBackupService._reject_downgrade_restore(
            "workstation", corrupt, live_v9, None
        )
    WorkstationBackupService._reject_downgrade_restore(
        "workstation", staged_v8, corrupt, None
    )


def test_factor_lab_monthly_returns_skip_gap_months() -> None:
    """Gap month with all-None NAV must not emit a multi-month cumulative return."""
    from ditto_apps.api.routes.factor_lab_routes import _compute_monthly_returns

    res = _compute_monthly_returns(
        ["2026-01-30", "2026-02-20", "2026-03-31", "2026-04-30"],
        [1.0, None, 1.1, 1.21],
    )
    assert "2026-03" not in res
    assert res["2026-04"] == pytest.approx(0.1)
