"""Legacy ``metadata.sqlite`` 归档瘦身工具的单元测试。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

import pytest
from ditto_platform.foundation.storage import legacy_metadata_compaction
from ditto_platform.foundation.storage.legacy_metadata_compaction import (
    RETIRED_V1_TABLES,
    LegacyMetadataActiveLockError,
    LegacyMetadataCompactionError,
    compact_legacy_metadata,
    inventory_legacy_metadata,
)
from ditto_platform.foundation.storage.sqlite_backup import (
    inspect_database,
    restore_database,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupPolicy,
    WorkstationBackupService,
    WorkstationBackupSpaceError,
    acquire_server_runtime_lock,
)

# Table names of the real pre-ADR 0021 workstation ``metadata.sqlite``.
_LEGACY_TABLES = (
    "account_period_review",
    "balance_sheet",
    "cash_flow",
    "compiled_expression_cache",
    "compiled_expression_operator",
    "corporate_actions",
    "daily_risk_reports",
    "data_catalog_entries",
    "data_lineage_events",
    "data_lineage_inputs",
    "data_lineage_outputs",
    "derived_checkpoint",
    "derived_dependency",
    "derived_invalidation",
    "derived_partition",
    "derived_run",
    "derived_shadow_slot",
    "derived_spec",
    "derived_spec_operator",
    "derived_state",
    "derived_version",
    "dividend",
    "eod_signal_packages_v3",
    "etf_reference_observation",
    "factor_evaluation_idempotency",
    "factor_evaluation_run",
    "fund_holder",
    "fund_report_evidence",
    "income_statement",
    "income_statement_receipts",
    "index_weight",
    "industry_basic",
    "industry_mapping",
    "industry_rotation_snapshot",
    "ingestion_cursor",
    "ingestion_log",
    "ingestion_partition_checkpoints",
    "ingestion_partition_events",
    "instrument",
    "instrument_etf",
    "instrument_id_sequence",
    "instrument_index",
    "instrument_mapping",
    "instrument_name_history",
    "instrument_stock",
    "macro_indicator_data",
    "macro_indicators",
    "margin_trading",
    "next_day_plan",
    "pledge_ratio",
    "price_limit_config",
    "provider_snapshot_observation_events",
    "provider_snapshot_observations",
    "provider_snapshot_raw_observations",
    "provider_snapshots",
    "quarantine_failed_data",
    "research_case",
    "research_dataset_snapshot",
    "research_dataset_spec",
    "research_judgment",
    "research_spine_snapshot",
    "research_spine_spec",
    "risk_events",
    "risk_state_snapshots",
    "screener_saved_runs",
    "screener_watched_filters",
    "selection_policy_snapshot",
    "selection_run",
    "st_change_history",
    "strategy_activation_event",
    "strategy_active_pointer",
    "strategy_artifact",
    "strategy_decision_event",
    "strategy_mutation_receipt",
    "strategy_portfolio_members",
    "strategy_portfolios",
    "strategy_run",
    "strategy_run_checkpoint",
    "strategy_spec",
    "strategy_spec_state",
    "strategy_specs_v3",
    "strategy_version",
    "strategy_version_state",
    "trading_calendar",
    "universe",
    "universe_constituent",
    "universe_constituent_prior_metadata",
    "universe_membership_observation",
    "universe_rebalance",
    "valuation_metrics",
)
_SURVIVORS = tuple(name for name in _LEGACY_TABLES if name not in RETIRED_V1_TABLES)
_RETIRED_ROWS = 300
_PAYLOAD = "x" * 2048  # per retired row: the retired series dominate the file


def _seed_legacy_metadata(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        for name in ("industry_basic", "instrument"):
            connection.execute(
                f'CREATE TABLE "{name}" (id INTEGER PRIMARY KEY, value TEXT NOT NULL)'
            )
            connection.executemany(
                f'INSERT INTO "{name}" VALUES (?, ?)',
                [(index, "v") for index in range(1, _RETIRED_ROWS + 1)],
            )
        for name in _LEGACY_TABLES:
            if name in ("industry_basic", "instrument"):
                continue
            retired = name in RETIRED_V1_TABLES
            if retired:
                parent = "instrument(id)"
            else:
                parent = "industry_basic(id)" if name == "industry_mapping" else None
            reference = f" INTEGER NOT NULL REFERENCES {parent}," if parent else ""
            connection.execute(
                f'CREATE TABLE "{name}" '
                f"(id INTEGER PRIMARY KEY,{reference} value TEXT NOT NULL)"
            )
            rows = [
                (index, index, _PAYLOAD if retired else "v")
                for index in range(1, (_RETIRED_ROWS if retired else 3) + 1)
            ]
            if parent:
                connection.executemany(f'INSERT INTO "{name}" VALUES (?, ?, ?)', rows)
            else:
                connection.executemany(
                    f'INSERT INTO "{name}" VALUES (?, ?)',
                    [(index, value) for index, _reference, value in rows],
                )


def _tables(path: Path) -> set[str]:
    with closing(sqlite3.connect(path)) as connection:
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table'"
            )
        }


def _survivor_rows(path: Path) -> dict[str, list[tuple[object, ...]]]:
    with closing(sqlite3.connect(path)) as connection:
        return {
            name: connection.execute(f'SELECT * FROM "{name}" ORDER BY id').fetchall()
            for name in _SURVIVORS
        }


def test_dry_run_inventories_retired_tables_without_modifying_the_database(
    tmp_path: Path,
) -> None:
    database = tmp_path / "metadata" / "metadata.sqlite"
    _seed_legacy_metadata(database)
    before = inspect_database(database)

    report = inventory_legacy_metadata(database)

    assert [item.name for item in report.retired_tables] == list(RETIRED_V1_TABLES)
    assert {item.row_count for item in report.retired_tables} == {_RETIRED_ROWS}
    assert report.table_count == len(_LEGACY_TABLES)
    assert report.retained_foreign_keys == ()
    assert report.reclaimable_bytes is not None
    assert report.reclaimable_bytes >= 16 * _RETIRED_ROWS * len(_PAYLOAD)
    assert inspect_database(database) == before


def test_compaction_archives_then_strips_retired_tables_and_restores(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "workstation"
    database = state_root / "metadata" / "metadata.sqlite"
    archive_dir = state_root / "backups" / "legacy-metadata"
    _seed_legacy_metadata(database)
    before = inspect_database(database)
    expected_survivors = _survivor_rows(database)

    report = compact_legacy_metadata(
        database, archive_dir=archive_dir, state_root=state_root
    )

    assert report.mode == "compacted"
    assert report.dropped_tables == RETIRED_V1_TABLES
    assert report.integrity_check == "ok"
    assert report.database_size_bytes_after is not None
    assert report.database_size_bytes_after <= before.size_bytes // 10
    assert _tables(database) == set(_SURVIVORS)
    assert _survivor_rows(database) == expected_survivors

    archive = Path(str(report.archive_path))
    archive_sha256 = report.archive_sha256
    assert archive_sha256 is not None
    assert archive.parent == archive_dir
    assert archive.with_name(f"{archive.name}.sha256").read_text(
        encoding="utf-8"
    ).split()[0] == archive_sha256.removeprefix("sha256:")
    restored = tmp_path / "restored-metadata.sqlite"
    assert (
        restore_database(archive, restored).table_row_counts == before.table_row_counts
    )

    again = compact_legacy_metadata(
        database, archive_dir=archive_dir, state_root=state_root
    )
    assert again.mode == "nothing_to_compact"
    # Reading a WAL-mode archive leaves empty ``-wal``/``-shm`` scaffolding; only
    # the archive and its checksum sidecar may exist besides that.
    assert sorted(
        name
        for name in (entry.name for entry in archive_dir.iterdir())
        if not name.endswith(("-wal", "-shm"))
    ) == [archive.name, f"{archive.name}.sha256"]


def test_compaction_is_blocked_by_a_retained_foreign_key(tmp_path: Path) -> None:
    database = tmp_path / "metadata.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE margin_trading (id INTEGER PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE kept_notes ("
            "id INTEGER PRIMARY KEY, trade_id INTEGER REFERENCES margin_trading(id))"
        )
        connection.commit()

    report = inventory_legacy_metadata(database)
    assert report.retained_foreign_keys == ("kept_notes->margin_trading",)
    with pytest.raises(
        LegacyMetadataCompactionError, match="kept_notes->margin_trading"
    ):
        compact_legacy_metadata(database, archive_dir=tmp_path / "archive")
    assert _tables(database) == {"margin_trading", "kept_notes"}
    assert not (tmp_path / "archive").exists()


def test_compaction_fails_closed_while_the_server_or_a_reader_holds_the_database(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "workstation"
    database = state_root / "metadata" / "metadata.sqlite"
    archive_dir = state_root / "backups" / "legacy-metadata"
    _seed_legacy_metadata(database)
    before = inspect_database(database)

    with acquire_server_runtime_lock(state_root):
        with pytest.raises(LegacyMetadataActiveLockError, match="server is running"):
            compact_legacy_metadata(
                database, archive_dir=archive_dir, state_root=state_root
            )
    assert not archive_dir.exists()

    # A connection that touched the database but runs no query still blocks.
    idle_reader = sqlite3.connect(database)
    try:
        idle_reader.execute("PRAGMA journal_mode = WAL")
        idle_reader.execute("SELECT COUNT(*) FROM strategy_spec").fetchone()
        with pytest.raises(LegacyMetadataActiveLockError, match="another connection"):
            compact_legacy_metadata(
                database, archive_dir=archive_dir, state_root=state_root
            )
    finally:
        idle_reader.close()
    assert list(archive_dir.iterdir()) == []
    assert inspect_database(database) == before


def test_database_changed_after_archiving_aborts_before_dropping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "metadata.sqlite"
    _seed_legacy_metadata(database)
    real_backup = legacy_metadata_compaction.backup_database

    def _archive_then_write(source: Path, destination: Path) -> object:
        report = real_backup(source, destination)
        with closing(sqlite3.connect(source)) as writer:
            writer.execute("INSERT INTO strategy_spec VALUES (99, 'late')")
            writer.commit()
        return report

    monkeypatch.setattr(
        legacy_metadata_compaction, "backup_database", _archive_then_write
    )

    with pytest.raises(LegacyMetadataCompactionError, match="database changed"):
        compact_legacy_metadata(database, archive_dir=tmp_path / "archive")
    assert set(RETIRED_V1_TABLES) <= _tables(database)
    assert list((tmp_path / "archive").iterdir()) == []


class _Usage(NamedTuple):
    total: int
    used: int
    free: int


def test_core_hot_backup_passes_after_compaction(tmp_path: Path) -> None:
    state_root = tmp_path / "workstation"
    database = state_root / "metadata" / "metadata.sqlite"
    _seed_legacy_metadata(database)
    for relative in ("trading/trading.sqlite", "state/ditto.sqlite"):
        sibling = state_root / relative
        sibling.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(sibling)) as connection:
            connection.execute("CREATE TABLE ledger (id INTEGER PRIMARY KEY)")
            connection.commit()
    # Free space covers 2x the compacted database but not 2x the legacy one.
    free_bytes = 5 * 1024 * 1024
    service = WorkstationBackupService(
        state_root,
        policy=WorkstationBackupPolicy(max_dir_bytes=1 << 30, min_free_bytes=0),
        disk_usage_fn=lambda _target: _Usage(total=1 << 30, used=0, free=free_bytes),
    )
    with pytest.raises(WorkstationBackupSpaceError):
        service.backup()

    compact_legacy_metadata(
        database,
        archive_dir=state_root / "backups" / "legacy-metadata",
        state_root=state_root,
    )

    receipt = service.backup()
    assert receipt.succeeded
    hot_backup = receipt.archive_path
    assert hot_backup is not None
    assert service.restore(hot_backup).status == "completed"
