"""ADR 0024 stop-window migration CLI tests for ``ditto ops migrate-storage-v2``."""

from __future__ import annotations

import fcntl
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from ditto_apps.cli.commands.ops import app as ops_app
from ditto_apps.registry.infra.workstation_storage import (
    WORKSTATION_SQLITE_MIGRATIONS,
)
from ditto_platform.foundation import SQLitePool, run_sqlite_migrations
from typer.testing import CliRunner

_RUNNER = CliRunner()


def _seed_legacy_workstation(root: Path) -> None:
    """Create a realistic legacy 3-DB state root with active & v1 zombie tables."""
    # 1. Legacy trading/trading.sqlite (v4)
    trading_db = root / "trading" / "trading.sqlite"
    trading_db.parent.mkdir(parents=True, exist_ok=True)
    pool = SQLitePool(str(trading_db))
    try:
        conn = pool.get_connection()
        run_sqlite_migrations(
            conn, tuple(m for m in WORKSTATION_SQLITE_MIGRATIONS if m.version <= 5)
        )
        with conn:
            conn.execute(
                "INSERT INTO account_journal_accounts "
                "(account_id, account_kind, account_name, opened_at, currency) "
                "VALUES ('manual-1', 'manual', '主账户', "
                "'2026-01-01T00:00:00+00:00', 'CNY')"
            )
            conn.execute(
                "INSERT INTO account_journal_events "
                "(event_id, account_id, idempotency_key, event_hash, payload_json) "
                "VALUES ('ev-1', 'manual-1', 'k-1', 'account-event:sha256:abc', '{}')"
            )
            conn.execute(
                "INSERT INTO alert_preferences "
                "(rule_key, enabled, macos_enabled, email_enabled, "
                "cooldown_minutes, updated_at) "
                "VALUES ('wave_failure', 1, 1, 0, 15, '2026-12-01T00:00:00+00:00')"
            )
            conn.execute(
                "INSERT INTO strategy_specs_v3 "
                "(strategy_id, version, state, spec_hash, auto_follow_paper, "
                "paper_price_mode, created_at, updated_at, payload_json) "
                "VALUES ('s-1', 1, 'active', 'h1', 1, 'next_open', "
                "'2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00', '{}')"
            )
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        pool.close_all()

    # 2. Legacy state/ditto.sqlite (mixed reference + catalog + 4 stranded user tables)
    ditto_db = root / "state" / "ditto.sqlite"
    ditto_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(ditto_db))) as conn:
        conn.executescript(
            """
            PRAGMA journal_mode = WAL;
            CREATE TABLE instrument_master (
                instrument_id INTEGER PRIMARY KEY,
                ts_code TEXT NOT NULL UNIQUE,
                ticker TEXT NOT NULL,
                name TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                exchange TEXT NOT NULL,
                board TEXT,
                list_date TEXT,
                delist_date TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                etf_category TEXT,
                settlement_cycle INTEGER NOT NULL DEFAULT 1,
                limit_pct REAL NOT NULL DEFAULT 0.10,
                nav_lag_days INTEGER NOT NULL DEFAULT 0,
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
                session_ordinal INTEGER,
                prev_open_date TEXT,
                next_open_date TEXT,
                PRIMARY KEY (exchange, trade_date)
            );
            CREATE TABLE lake_generations (
                generation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                dataset_key TEXT NOT NULL,
                partition_key TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE dataset_watermarks (
                dataset_key TEXT PRIMARY KEY,
                wave TEXT NOT NULL,
                latest_business_date TEXT,
                latest_generation_id INTEGER,
                row_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                source TEXT NOT NULL,
                degraded_reason TEXT,
                optional_skip INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE ingestion_runs (
                run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                wave TEXT NOT NULL,
                dataset_key TEXT NOT NULL,
                target_date TEXT,
                status TEXT NOT NULL,
                source TEXT NOT NULL,
                rows_fetched INTEGER NOT NULL DEFAULT 0,
                rows_written INTEGER NOT NULL DEFAULT 0,
                duration_ms REAL NOT NULL DEFAULT 0.0,
                error_message TEXT,
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL
            );
            CREATE TABLE dq_anomalies (
                anomaly_id INTEGER PRIMARY KEY AUTOINCREMENT,
                dataset_key TEXT NOT NULL,
                trade_date TEXT,
                instrument_id INTEGER,
                severity TEXT NOT NULL,
                rule_code TEXT NOT NULL,
                reason TEXT NOT NULL,
                disposition TEXT NOT NULL DEFAULT 'open',
                detected_at TEXT NOT NULL,
                resolved_at TEXT
            );
            CREATE TABLE historical_drift_log (
                drift_id INTEGER PRIMARY KEY AUTOINCREMENT,
                dataset_key TEXT NOT NULL,
                partition_key TEXT NOT NULL,
                business_date_min TEXT,
                business_date_max TEXT,
                rows_added INTEGER NOT NULL DEFAULT 0,
                rows_removed INTEGER NOT NULL DEFAULT 0,
                rows_modified INTEGER NOT NULL DEFAULT 0,
                sample_keys_json TEXT NOT NULL DEFAULT '[]',
                recorded_at TEXT NOT NULL
            );
            CREATE TABLE alert_dispatch_log (
                dispatch_id INTEGER PRIMARY KEY AUTOINCREMENT,
                rule_key TEXT NOT NULL,
                dedup_key TEXT NOT NULL,
                tier TEXT NOT NULL,
                channel TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                sent_at TEXT NOT NULL
            );
            CREATE TABLE alert_preferences (
                rule_key TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL,
                macos_enabled INTEGER NOT NULL,
                email_enabled INTEGER NOT NULL,
                cooldown_minutes INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE strategy_trial_counter (
                strategy_family TEXT PRIMARY KEY,
                trial_count INTEGER NOT NULL,
                sharpe_samples_json TEXT NOT NULL,
                best_sharpe REAL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE signal_vetoes (
                veto_id TEXT PRIMARY KEY,
                signal_id TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                signal_date TEXT NOT NULL,
                instrument_id INTEGER NOT NULL,
                ts_code TEXT NOT NULL,
                direction TEXT NOT NULL,
                signal_weight REAL NOT NULL,
                reference_price REAL NOT NULL,
                veto_reason_code TEXT NOT NULL,
                veto_tags_json TEXT NOT NULL,
                note TEXT NOT NULL,
                account_id TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE custom_factors (
                factor_id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                expression TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                tags_json TEXT NOT NULL,
                last_ic REAL,
                last_icir REAL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE external_alpha_signals (
                signal_name TEXT PRIMARY KEY,
                storage_path TEXT NOT NULL,
                file_format TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                description TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                instrument_count INTEGER NOT NULL,
                min_trade_date TEXT,
                max_trade_date TEXT,
                has_available_at INTEGER NOT NULL,
                checksum_sha256 TEXT NOT NULL,
                registered_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        with conn:
            conn.execute(
                "INSERT INTO instrument_master VALUES "
                "(10042, '000001.SZ', '000001', '平安银行', 'stock', 'SZSE', 'main', "
                "'1991-04-03', NULL, 1, NULL, 1, 0.10, 0, '2026-12-01T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO instrument_alias "
                "(instrument_id, source, alias_code, effective_from) "
                "VALUES (10042, 'tushare', '000001.SZ', '1991-04-03')"
            )
            conn.execute(
                "INSERT INTO trading_calendar VALUES "
                "('SSE', '2026-12-18', 1, 1, '2026-12-17', '2026-12-21')"
            )
            conn.execute(
                "INSERT INTO dataset_watermarks VALUES "
                "('equity_daily', 'wave1', '2026-12-18', 7, 5100, 'ready', "
                "'tushare', NULL, 0, '2026-12-18T08:00:00Z')"
            )
            conn.execute(
                "INSERT INTO custom_factors VALUES "
                "('cf-1', 'mom_20', 'eq.close / ts_delay(eq.close, 20) - 1', "
                "'stock', 'momentum', '20d mom', '[]', 0.05, 0.8, "
                "'2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO strategy_trial_counter VALUES "
                "('fam-a', 7, '[1.1, 1.3]', 1.3, '2026-12-01T00:00:00Z')"
            )
            # Stale duplicate alert_preferences row — trading.sqlite must win!
            conn.execute(
                "INSERT INTO alert_preferences VALUES "
                "('wave_failure', 0, 0, 0, 999, '2025-01-01T00:00:00Z')"
            )
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # 3. Legacy metadata/metadata.sqlite (active runtime rows + v1 zombie table)
    meta_db = root / "metadata" / "metadata.sqlite"
    meta_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(meta_db))) as conn:
        conn.executescript(
            """
            CREATE TABLE universe (
                universe_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                universe_type TEXT NOT NULL,
                source_ref TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP
            );
            CREATE TABLE eod_signal_packages_v3 (
                package_id TEXT PRIMARY KEY,
                strategy_id TEXT NOT NULL,
                strategy_version INTEGER NOT NULL,
                signal_date TEXT NOT NULL,
                intended_trade_date TEXT NOT NULL,
                spec_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE legacy_v1_zombie_bars (
                ts_code TEXT,
                trade_date TEXT,
                close REAL
            );
            """
        )
        with conn:
            conn.execute(
                "INSERT INTO universe (universe_id, name, universe_type) "
                "VALUES ('u-1', 'Core ETF', 'custom')"
            )
            conn.execute(
                "INSERT INTO eod_signal_packages_v3 VALUES "
                "('pkg-1', 's-1', 1, '2026-12-18', '2026-12-21', 'h1', "
                "'2026-12-18T12:00:00Z', '{}')"
            )
            conn.executemany(
                "INSERT INTO legacy_v1_zombie_bars VALUES (?, ?, ?)",
                [(f"00000{i}.SZ", "2020-01-02", 10.0) for i in range(25)],
            )

    # 4. Auxiliary files and manual attachments
    att = root / "state" / "attachments" / "manual-1" / "slip.png"
    att.parent.mkdir(parents=True, exist_ok=True)
    att.write_bytes(b"PNG-DATA")
    (root / "state" / "bootstrap_v2_checkpoint.json").write_text(
        '{"completed": ["equity_daily"]}', encoding="utf-8"
    )
    (root / "state" / "scheduler_state.json").write_text(
        '{"completed_waves": {}}', encoding="utf-8"
    )
    (root / "state" / "fallback_source_state.json").write_text(
        '{"enabled": false}', encoding="utf-8"
    )


def test_migrate_storage_v2_dry_run_and_confirmation_gate(tmp_path: Path) -> None:
    _seed_legacy_workstation(tmp_path)

    dry = _RUNNER.invoke(
        ops_app,
        ["migrate-storage-v2", "--state-root", str(tmp_path), "--dry-run"],
    )
    assert dry.exit_code == 0, dry.stdout
    payload = json.loads(dry.stdout)
    assert payload["status"] == "dry_run"
    assert payload["reference_tables_rows"]["instrument_master"] == 1
    assert payload["catalog_tables_rows"]["dataset_watermarks"] == 1
    assert payload["skipped_legacy_metadata_tables"] == {"legacy_v1_zombie_bars": 25}
    assert payload["skipped_legacy_metadata_total_rows"] == 25
    assert payload["attachment_files_copied"] == 1
    assert not (tmp_path / "workstation" / "workstation.sqlite").exists()

    confirm = _RUNNER.invoke(
        ops_app,
        ["migrate-storage-v2", "--state-root", str(tmp_path)],
    )
    assert confirm.exit_code == 2
    assert json.loads(confirm.stdout)["status"] == "confirmation_required"
    assert not (tmp_path / "workstation" / "workstation.sqlite").exists()


def test_migrate_storage_v2_executes_losslessly_and_skips_v1_zombies(
    tmp_path: Path,
) -> None:
    _seed_legacy_workstation(tmp_path)

    res = _RUNNER.invoke(
        ops_app,
        ["migrate-storage-v2", "--state-root", str(tmp_path), "--yes"],
    )
    assert res.exit_code == 0, res.stdout
    payload = json.loads(res.stdout)
    assert payload["status"] == "completed"
    assert payload["legacy_preserved"] is True
    assert payload["skipped_legacy_metadata_tables"] == {"legacy_v1_zombie_bars": 25}
    assert payload["attachment_files_copied"] == 1

    # Verify workstation.sqlite v6 has trading + repatriated + active metadata ONLY.
    ws_db = tmp_path / "workstation" / "workstation.sqlite"
    assert ws_db.is_file()
    with closing(sqlite3.connect(str(ws_db))) as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 6
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "legacy_v1_zombie_bars" not in tables
        assert conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM custom_factors").fetchone()[0] == 1
        assert (
            conn.execute("SELECT trial_count FROM strategy_trial_counter").fetchone()[0]
            == 7
        )
        assert conn.execute("SELECT COUNT(*) FROM universes").fetchone()[0] == 1
        assert (
            conn.execute("SELECT COUNT(*) FROM eod_signal_packages").fetchone()[0] == 1
        )
        # trading.sqlite alert_preferences row won over stale ditto.sqlite row
        cooldown = conn.execute(
            "SELECT cooldown_minutes FROM alert_preferences "
            "WHERE rule_key='wave_failure'"
        ).fetchone()[0]
        assert cooldown == 15

    # Verify reference.sqlite preserves exact instrument_id & calendar
    ref_db = tmp_path / "reference" / "reference.sqlite"
    assert ref_db.is_file()
    with closing(sqlite3.connect(str(ref_db))) as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 3
        row = conn.execute(
            "SELECT instrument_id, vendor_code FROM instrument"
        ).fetchone()
        assert row == (10042, "000001.SZ")
        assert conn.execute("SELECT COUNT(*) FROM trading_calendar").fetchone()[0] == 1

    # Verify catalog/lake_catalog.sqlite preserves watermarks & checkpoint
    cat_db = tmp_path / "catalog" / "lake_catalog.sqlite"
    assert cat_db.is_file()
    with closing(sqlite3.connect(str(cat_db))) as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 2
        wm = conn.execute(
            "SELECT dataset_key, latest_business_date FROM dataset_watermark"
        ).fetchone()
        assert wm == ("equity_daily", "2026-12-18")

    # Verify auxiliary files & attachments copied, and legacy preserved
    assert (
        tmp_path / "workstation" / "attachments" / "manual-1" / "slip.png"
    ).read_bytes() == b"PNG-DATA"
    assert (tmp_path / "catalog" / "bootstrap_v2_checkpoint.json").is_file()
    assert (tmp_path / "runtime" / "scheduler_state.json").is_file()
    assert (tmp_path / "runtime" / "fallback_source_state.json").is_file()
    assert (tmp_path / "trading" / "trading.sqlite").is_file()
    assert (tmp_path / "state" / "ditto.sqlite").is_file()
    assert (tmp_path / "metadata" / "metadata.sqlite").is_file()

    # Running again fails closed (target exists)
    rerun = _RUNNER.invoke(
        ops_app,
        ["migrate-storage-v2", "--state-root", str(tmp_path), "--yes"],
    )
    assert rerun.exit_code == 1
    assert json.loads(rerun.stdout)["reason"] == "STORAGE_MIGRATION_TARGET_EXISTS"


def test_migrate_storage_v2_fails_closed_on_active_server_lock(tmp_path: Path) -> None:
    _seed_legacy_workstation(tmp_path)
    lock_path = tmp_path / "state" / ".server.lock"
    with lock_path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        try:
            res = _RUNNER.invoke(
                ops_app,
                ["migrate-storage-v2", "--state-root", str(tmp_path), "--yes"],
            )
            assert res.exit_code == 1
            assert json.loads(res.stdout)["reason"] == "STORAGE_MIGRATION_ACTIVE_LOCK"
            assert not (tmp_path / "workstation" / "workstation.sqlite").exists()
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def test_migrate_storage_v2_preserves_edited_portfolio_and_prevents_resurrection(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """F1: Migration keeps trading portfolio members and stamps backfill marker."""
    from ditto_apps.registry.container import make_app_container
    from ditto_features.storage.sqlite.custom_factors import SQLiteCustomFactorStore
    from ditto_strategy.specs.portfolio_store import SQLiteStrategyPortfolioStore

    _seed_legacy_workstation(tmp_path)

    # Edited trading.sqlite (s-2=0.6, s-3=0.4) vs stale metadata (s-1=0.5, s-2=0.5).
    with closing(sqlite3.connect(tmp_path / "trading" / "trading.sqlite")) as conn:
        with conn:
            conn.execute(
                "INSERT INTO strategy_portfolios VALUES "
                "('sp-1', 'Edited Portfolio', 'fixed', 'unified', 'active', "
                "'2026-12-01T00:00:00+00:00', '2026-12-10T00:00:00+00:00')"
            )
            conn.execute(
                "INSERT INTO strategy_portfolio_members VALUES ('sp-1', 's-2', 0.6, 1)"
            )
            conn.execute(
                "INSERT INTO strategy_portfolio_members VALUES ('sp-1', 's-3', 0.4, 1)"
            )
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    with closing(sqlite3.connect(tmp_path / "metadata" / "metadata.sqlite")) as conn:
        conn.executescript(
            """
            CREATE TABLE strategy_portfolios (
                portfolio_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                weighting_mode TEXT NOT NULL,
                rebalance_sync_mode TEXT NOT NULL DEFAULT 'unified',
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE strategy_portfolio_members (
                portfolio_id TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                fixed_weight REAL,
                enabled INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (portfolio_id, strategy_id)
            );
            """
        )
        with conn:
            conn.execute(
                "INSERT INTO strategy_portfolios VALUES "
                "('sp-1', 'Stale Portfolio', 'fixed', 'unified', 'active', "
                "'2026-11-01T00:00:00+00:00', '2026-11-01T00:00:00+00:00')"
            )
            conn.execute(
                "INSERT INTO strategy_portfolio_members VALUES ('sp-1', 's-1', 0.5, 1)"
            )
            conn.execute(
                "INSERT INTO strategy_portfolio_members VALUES ('sp-1', 's-2', 0.5, 1)"
            )

    res = _RUNNER.invoke(
        ops_app,
        ["migrate-storage-v2", "--state-root", str(tmp_path), "--yes"],
    )
    assert res.exit_code == 0, res.stdout

    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.delenv("SQLITE_PATH", raising=False)

    # First boot after migration: portfolio loads cleanly (sum==1.0), delete cf-1.
    c1 = make_app_container()
    try:
        portfolio = c1.get(SQLiteStrategyPortfolioStore).get("sp-1")
        assert portfolio is not None
        assert [(m.strategy_id, m.fixed_weight) for m in portfolio.members] == [
            ("s-2", 0.6),
            ("s-3", 0.4),
        ]
        factor_store = SQLiteCustomFactorStore(c1.get(SQLitePool))
        assert factor_store.delete_custom_factor("cf-1") is True
    finally:
        c1.close()

    # Second boot with preserved legacy DBs on disk: cf-1 stays deleted.
    c2 = make_app_container()
    try:
        assert (
            SQLiteCustomFactorStore(c2.get(SQLitePool)).get_custom_factor("cf-1")
            is None
        )
        portfolio_after = c2.get(SQLiteStrategyPortfolioStore).get("sp-1")
        assert portfolio_after is not None
        assert [(m.strategy_id, m.fixed_weight) for m in portfolio_after.members] == [
            ("s-2", 0.6),
            ("s-3", 0.4),
        ]
    finally:
        c2.close()


def test_migrate_storage_v2_holds_all_locks_during_staging(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """F2: Server, backup, restore, and lake locks are held across staging/publish."""
    import os

    from ditto_apps.registry import storage_migration_v2 as mig_mod

    _seed_legacy_workstation(tmp_path)
    real_stage = mig_mod._stage_workstation_db
    observed_locked: list[str] = []

    def _assert_locked(lock_file: Path) -> None:
        fd = os.open(lock_file, os.O_RDWR)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                observed_locked.append(lock_file.name)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
                raise AssertionError(f"Expected exclusive lock held on {lock_file}")
        finally:
            os.close(fd)

    def _wrapped_stage(
        *,
        stage_ws: Path,
        legacy_trading: Path,
        legacy_ditto: Path,
        legacy_meta: Path,
    ) -> tuple[dict[str, int], dict[str, int]]:
        _assert_locked(tmp_path / "runtime" / ".server.lock")
        _assert_locked(tmp_path / "backups" / "workstation_backup.lock")
        _assert_locked(tmp_path / "backups" / "workstation_restore.lock")
        _assert_locked(tmp_path / "lake" / ".writer.lock")
        return real_stage(
            stage_ws=stage_ws,
            legacy_trading=legacy_trading,
            legacy_ditto=legacy_ditto,
            legacy_meta=legacy_meta,
        )

    monkeypatch.setattr(mig_mod, "_stage_workstation_db", _wrapped_stage)
    report = mig_mod.execute_storage_migration_v2(tmp_path)
    assert report.mode == "executed"
    assert set(observed_locked) == {
        ".server.lock",
        "workstation_backup.lock",
        "workstation_restore.lock",
        ".writer.lock",
    }

    # After migration completes, locks must all be released.
    for lock_file in (
        tmp_path / "runtime" / ".server.lock",
        tmp_path / "backups" / "workstation_backup.lock",
        tmp_path / "backups" / "workstation_restore.lock",
        tmp_path / "lake" / ".writer.lock",
    ):
        fd = os.open(lock_file, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def test_migrate_storage_v2_rolls_back_partial_publish_and_retries(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """F3: Failed mid-publish rolls back earlier DBs/aux files so retry succeeds."""
    import pytest
    from ditto_apps.registry import storage_migration_v2 as mig_mod

    _seed_legacy_workstation(tmp_path)
    real_replace = Path.replace

    # 1. Fail on publishing reference.sqlite after workstation.sqlite succeeded.
    def _fail_on_ref(self: Path, target: Path) -> Path:
        if target.name == "reference.sqlite":
            raise OSError("simulated ENOSPC on reference.sqlite")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _fail_on_ref)
    with pytest.raises(OSError, match="simulated ENOSPC"):
        mig_mod.execute_storage_migration_v2(tmp_path)
    assert not (tmp_path / "workstation" / "workstation.sqlite").exists()
    assert not (tmp_path / "reference" / "reference.sqlite").exists()
    assert not (tmp_path / "catalog" / "lake_catalog.sqlite").exists()
    assert not list(tmp_path.glob(".migrate-storage-v2-stage-*"))

    # 2. Fail mid-way through auxiliary file copy -> rolls back DBs + first aux file.
    monkeypatch.setattr(Path, "replace", real_replace)
    real_atomic_copy = mig_mod._atomic_copy_file
    copy_calls = 0

    def _fail_second_aux(src: Path, dst: Path) -> None:
        nonlocal copy_calls
        copy_calls += 1
        if copy_calls == 2:
            raise OSError("simulated I/O error on 2nd auxiliary file")
        real_atomic_copy(src, dst)

    monkeypatch.setattr(mig_mod, "_atomic_copy_file", _fail_second_aux)
    with pytest.raises(OSError, match="2nd auxiliary file"):
        mig_mod.execute_storage_migration_v2(tmp_path)
    assert not (tmp_path / "workstation" / "workstation.sqlite").exists()
    assert not (tmp_path / "catalog" / "bootstrap_v2_checkpoint.json").exists()
    assert not (tmp_path / "runtime" / "scheduler_state.json").exists()

    # 3. Retry after clearing fault succeeds cleanly without TARGET_EXISTS error.
    monkeypatch.setattr(mig_mod, "_atomic_copy_file", real_atomic_copy)
    report = mig_mod.execute_storage_migration_v2(tmp_path)
    assert report.mode == "executed"
    assert (tmp_path / "workstation" / "workstation.sqlite").is_file()
    assert (tmp_path / "reference" / "reference.sqlite").is_file()
    assert (tmp_path / "catalog" / "lake_catalog.sqlite").is_file()


def test_migrate_storage_v2_fails_closed_on_constraint_violation(
    tmp_path: Path,
) -> None:
    """F4: CHECK/UNIQUE constraint violations fail closed without silent drops."""
    import pytest
    from ditto_apps.registry.storage_migration_v2 import (
        StorageMigrationError,
        execute_storage_migration_v2,
    )

    # Case A: invalid row in state/ditto.sqlite custom_factors violates CHECK.
    root_a = tmp_path / "bad_ditto"
    _seed_legacy_workstation(root_a)
    with closing(sqlite3.connect(root_a / "state" / "ditto.sqlite")) as conn:
        with conn:
            conn.execute(
                "INSERT INTO custom_factors VALUES "
                "('cf-bad', 'bad_asset', 'eq.close', 'crypto', 'custom', '', '[]', "
                "NULL, NULL, '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
            )
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    with pytest.raises(StorageMigrationError, match="custom_factors"):
        execute_storage_migration_v2(root_a)
    assert not (root_a / "workstation" / "workstation.sqlite").exists()

    # Case B: invalid row in metadata/metadata.sqlite violates CHECK constraint.
    root_b = tmp_path / "bad_meta"
    _seed_legacy_workstation(root_b)
    with closing(sqlite3.connect(root_b / "metadata" / "metadata.sqlite")) as conn:
        conn.execute(
            "CREATE TABLE strategy_spec_state ("
            "strategy_id TEXT NOT NULL, version INTEGER NOT NULL, "
            "state TEXT NOT NULL, PRIMARY KEY (strategy_id, version))"
        )
        with conn:
            conn.execute(
                "INSERT INTO strategy_spec_state VALUES ('s-1', 1, 'corrupt_state')"
            )

    with pytest.raises(StorageMigrationError, match="strategy_spec_state"):
        execute_storage_migration_v2(root_b)
    assert not (root_b / "workstation" / "workstation.sqlite").exists()


def test_migrate_storage_v2_succeeds_when_catalog_v2_prunes_orphan_all_generation(
    tmp_path: Path,
) -> None:
    """Legacy lake_generations with orphan 'all' prunes cleanly without abort."""
    from ditto_apps.registry.storage_migration_v2 import execute_storage_migration_v2

    _seed_legacy_workstation(tmp_path)
    with closing(sqlite3.connect(tmp_path / "state" / "ditto.sqlite")) as conn:
        with conn:
            conn.execute("DROP TABLE lake_generations")
            conn.execute(
                """
                CREATE TABLE lake_generations (
                    lake_generation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dataset_key TEXT NOT NULL,
                    partition_key TEXT NOT NULL,
                    row_count INTEGER NOT NULL CHECK (row_count >= 0),
                    checksum_sha256 TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'tushare',
                    committed_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                INSERT INTO lake_generations (
                    dataset_key, partition_key, row_count, checksum_sha256,
                    source, committed_at
                ) VALUES
                    ('idx_valuation_daily', 'all', 50, 'orphan_sha',
                     'tushare', '2026-01-01T00:00:00Z'),
                    ('idx_valuation_daily', '2026', 120, 'year_sha',
                     'tushare', '2026-06-12T00:00:00Z'),
                    ('corp_dividend_events', 'all', 80, 'single_sha',
                     'tushare', '2026-06-12T00:00:00Z')
                """
            )
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    report = execute_storage_migration_v2(tmp_path)
    assert report.catalog_tables_rows["lake_generation"] == 2

    cat_db = tmp_path / "catalog" / "lake_catalog.sqlite"
    with closing(sqlite3.connect(str(cat_db))) as conn:
        rows = conn.execute(
            "SELECT dataset_key, partition_key FROM lake_generation "
            "ORDER BY dataset_key, partition_key"
        ).fetchall()
        assert rows == [
            ("corp_dividend_events", "all"),
            ("idx_valuation_daily", "2026"),
        ]
