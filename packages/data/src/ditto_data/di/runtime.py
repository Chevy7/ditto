"""Data 层 - Runtime Layer Provider (Data Layer v2)."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from importlib.resources import files
from pathlib import Path

from dishka import Provider, Scope, provide
from ditto_platform.foundation import (
    FileLockManager,
    SQLiteClient,
    SQLiteMigration,
    SQLitePool,
    split_sql_statements,
)

from ditto_data.catalog.contracts import DataCatalogReader, DataCatalogWriter
from ditto_data.catalog.sqlite_store import SQLiteDataCatalog
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.lineage import DataLineageReader, DataLineageRecorder
from ditto_data.lineage.sqlite_store import SQLiteDataLineage
from ditto_data.services.source_accessor import SourceAccessor
from ditto_data.sources.source import DataSources

__all__ = ["RuntimeProvider", "metadata_sqlite_migrations"]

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


def _backfill_table_columns(
    conn: sqlite3.Connection,
    table: str,
    columns: tuple[tuple[str, str], ...],
) -> None:
    existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
    for col_name, col_def in columns:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


_LEGACY_UNIVERSE_CONSTITUENT_DDL = """
CREATE TABLE universe_constituent (
    universe_id     TEXT NOT NULL,
    instrument_id   INTEGER NOT NULL,
    effective_from  DATE NOT NULL,
    effective_to    DATE,
    weight          REAL DEFAULT 1.0,
    source          TEXT,
    source_ticker   TEXT,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (universe_id, instrument_id, effective_from),
    FOREIGN KEY (universe_id) REFERENCES universe(universe_id),
    FOREIGN KEY (instrument_id) REFERENCES instrument(instrument_id)
)
"""

_QUOTED_IDENTIFIER = re.compile(r'"([^"]+)"')
_PUNCT_ADJACENT_SPACES = re.compile(r"\s*([(),])\s*")
_SQL_LINE_COMMENT = re.compile(r"--[^\n]*")
_SQL_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


def _normalize_table_ddl(sql: str) -> str:
    """Normalize DDL text for exact legacy-table matching."""
    stripped = _SQL_BLOCK_COMMENT.sub("", _SQL_LINE_COMMENT.sub("", sql))
    text = " ".join(stripped.split())
    text = _QUOTED_IDENTIFIER.sub(r"\1", text)
    return _PUNCT_ADJACENT_SPACES.sub(r"\1", text)


_NORMALIZED_LEGACY_UNIVERSE_CONSTITUENT_DDL = _normalize_table_ddl(
    _LEGACY_UNIVERSE_CONSTITUENT_DDL
)


def _has_exact_legacy_universe_constituent_fk_only(db_path: Path) -> bool:
    """Return True iff db_path contains the exact pre-v2 universe_constituent DDL."""
    if not db_path.exists():
        return False
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            row = conn.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'universe_constituent'"
            ).fetchone()
    except sqlite3.Error:
        return False
    if row is None or not row[0]:
        return False
    return (
        _normalize_table_ddl(str(row[0])) == _NORMALIZED_LEGACY_UNIVERSE_CONSTITUENT_DDL
    )


def _rebuild_legacy_universe_constituent_if_needed(conn: sqlite3.Connection) -> None:
    """Drop legacy FK(instrument_id)->instrument from pre-v2 universe_constituent."""
    fk_tables = {
        str(row[2]).lower()
        for row in conn.execute("PRAGMA foreign_key_list(universe_constituent)")
    }
    if "instrument" not in fk_tables:
        return
    conn.execute("DROP TABLE IF EXISTS _universe_constituent_v2_new")
    conn.execute(
        """
        CREATE TABLE _universe_constituent_v2_new (
            universe_id     TEXT NOT NULL,
            instrument_id   INTEGER NOT NULL,
            effective_from  DATE NOT NULL,
            effective_to    DATE,
            weight          REAL DEFAULT 1.0,
            source          TEXT,
            source_ticker   TEXT,
            created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (universe_id, instrument_id, effective_from),
            FOREIGN KEY (universe_id) REFERENCES universe(universe_id)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO _universe_constituent_v2_new (
            universe_id, instrument_id, effective_from, effective_to,
            weight, source, source_ticker, created_at
        )
        SELECT
            universe_id, instrument_id, effective_from, effective_to,
            weight, source, source_ticker, created_at
        FROM universe_constituent
        """
    )
    conn.execute("DROP TABLE universe_constituent")
    conn.execute(
        "ALTER TABLE _universe_constituent_v2_new RENAME TO universe_constituent"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_constituent_current "
        "ON universe_constituent(universe_id, instrument_id) WHERE effective_to IS NULL"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_constituent_pit "
        "ON universe_constituent(universe_id, effective_from, effective_to)"
    )


def _apply_strategy_portfolios_v3(conn: sqlite3.Connection) -> None:
    """Create multi-strategy portfolio tables for N4B StrategyPortfolio layer."""
    conn.execute(
        """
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
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS strategy_portfolio_members (
            portfolio_id TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            fixed_weight REAL,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            PRIMARY KEY (portfolio_id, strategy_id),
            FOREIGN KEY (portfolio_id)
                REFERENCES strategy_portfolios(portfolio_id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_portfolio_members_strategy "
        "ON strategy_portfolio_members (strategy_id)"
    )


def metadata_sqlite_migrations(schema_path: Path) -> tuple[SQLiteMigration, ...]:
    """Build ordered migrations for ``metadata.sqlite`` including v0/v1/v2 upgrades."""
    schema_sql = schema_path.read_text(encoding="utf-8")

    def _apply_metadata_v1(conn: sqlite3.Connection) -> None:
        for statement in split_sql_statements(schema_sql):
            conn.execute(statement)
        _backfill_table_columns(conn, "strategy_run", _LEGACY_STRATEGY_RUN_COLUMNS)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_strategy_run_parent_run_id "
            "ON strategy_run(parent_run_id)"
        )
        _backfill_table_columns(
            conn,
            "strategy_run_checkpoint",
            _LEGACY_STRATEGY_RUN_CHECKPOINT_COLUMNS,
        )

    return (
        SQLiteMigration(
            version=1,
            name="metadata_baseline_v1",
            apply=_apply_metadata_v1,
        ),
        SQLiteMigration(
            version=2,
            name="metadata_drop_legacy_universe_constituent_instrument_fk",
            apply=_rebuild_legacy_universe_constituent_if_needed,
            disable_foreign_keys=True,
        ),
        SQLiteMigration(
            version=3,
            name="metadata_add_strategy_portfolios_v3",
            apply=_apply_strategy_portfolios_v3,
        ),
    )


class RuntimeProvider(Provider):
    """Runtime Layer Provider — 业务元数据库、血缘与文件锁基础设施."""

    scope = Scope.APP

    def __init__(self, *, read_only_metadata: bool = False) -> None:
        super().__init__()
        self._read_only_metadata = read_only_metadata

    @provide
    def sqlite_pool(self, settings: DataStoreSettings) -> Iterator[SQLitePool]:
        """业务控制面 SQLite 连接池（universe/strategy/features/research）."""
        db_path = settings.resolved_sqlite_path
        if self._read_only_metadata:
            pool = SQLitePool(str(db_path), read_only=True)
            try:
                pool.get_connection()
                yield pool
            finally:
                pool.close_all()
            return
        db_path.parent.mkdir(parents=True, exist_ok=True)
        schema_traversable = files("ditto_data.scripts") / "schema.sql"
        schema_path = Path(str(schema_traversable))
        metadata_migrations = metadata_sqlite_migrations(schema_path)
        drift_allowlist = {"strategy_run", "strategy_run_checkpoint"}
        if _has_exact_legacy_universe_constituent_fk_only(db_path):
            drift_allowlist.add("universe_constituent")
        pool = SQLitePool(
            str(db_path),
            schema_path=schema_path,
            migrations=metadata_migrations,
            validate_schema_shape=True,
            schema_drift_allowlist=frozenset(drift_allowlist),
        )
        try:
            pool.init_schema()
            yield pool
        finally:
            pool.close_all()

    @provide
    def sqlite_client(self, sqlite_pool: SQLitePool) -> SQLiteClient:
        """SQLite 客户端."""
        return SQLiteClient(sqlite_pool)

    @provide
    def data_catalog_store(self, sqlite_client: SQLiteClient) -> SQLiteDataCatalog:
        """SQLite 数据目录存储."""
        return SQLiteDataCatalog(sqlite_client)

    @provide
    def data_catalog_writer(
        self, data_catalog_store: SQLiteDataCatalog
    ) -> DataCatalogWriter:
        """DataCatalog 写入端口."""
        return data_catalog_store

    @provide
    def data_catalog_reader(
        self, data_catalog_store: SQLiteDataCatalog
    ) -> DataCatalogReader:
        """DataCatalog 读取端口."""
        return data_catalog_store

    @provide
    def data_lineage_store(self, sqlite_client: SQLiteClient) -> SQLiteDataLineage:
        """SQLite 血缘存储."""
        return SQLiteDataLineage(sqlite_client)

    @provide
    def data_lineage_recorder(
        self, data_lineage_store: SQLiteDataLineage
    ) -> DataLineageRecorder:
        """DataLineage 记录端口."""
        return data_lineage_store

    @provide
    def data_lineage_reader(
        self, data_lineage_store: SQLiteDataLineage
    ) -> DataLineageReader:
        """DataLineage 查询端口."""
        return data_lineage_store

    @provide
    def file_lock_manager(self, settings: DataStoreSettings) -> FileLockManager:
        """文件锁管理器."""
        return FileLockManager(lock_dir=settings.data_root / "locks")

    @provide
    def source_accessor(self, sources: DataSources) -> SourceAccessor:
        """外部数据源统一访问门面."""
        return SourceAccessor(sources=sources)
