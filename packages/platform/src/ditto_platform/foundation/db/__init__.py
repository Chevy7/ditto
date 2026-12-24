"""
数据库连接管理组件.

提供通用数据库连接池、连接管理与基于 PRAGMA user_version 的顺序迁移能力。
"""

from ditto_platform.foundation.db.sqlite_handle import (
    DEFAULT_STATE_SQLITE_BUDGET_BYTES,
    SQLiteDbHandle,
    SQLiteSizeBudgetStatus,
    SQLiteSynchronousMode,
    open_sqlite_path,
    sqlite_sidecar_bytes,
)
from ditto_platform.foundation.db.sqlite_migrator import (
    SQLiteMigration,
    SQLiteMigrationError,
    SQLiteMigrationResult,
    UnsupportedHistoricalSchemaVersionError,
    read_sqlite_user_version,
    run_sqlite_migrations,
    split_sql_statements,
    validate_sqlite_schema_version_for_open,
    validate_sqlite_version_bounds,
    verify_sqlite_schema_version,
)
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.db.workstation import (
    LegacyCompatDatabase,
    WorkstationDatabase,
    format_utc_iso,
    utc_iso_now,
)

__all__ = [
    "DEFAULT_STATE_SQLITE_BUDGET_BYTES",
    "LegacyCompatDatabase",
    "SQLiteDbHandle",
    "SQLiteMigration",
    "SQLiteMigrationError",
    "SQLiteMigrationResult",
    "SQLitePool",
    "SQLiteSizeBudgetStatus",
    "SQLiteSynchronousMode",
    "UnsupportedHistoricalSchemaVersionError",
    "WorkstationDatabase",
    "format_utc_iso",
    "open_sqlite_path",
    "read_sqlite_user_version",
    "run_sqlite_migrations",
    "split_sql_statements",
    "sqlite_sidecar_bytes",
    "utc_iso_now",
    "validate_sqlite_schema_version_for_open",
    "validate_sqlite_version_bounds",
    "verify_sqlite_schema_version",
]
