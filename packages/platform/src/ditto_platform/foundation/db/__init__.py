"""
数据库连接管理组件.

提供通用数据库连接池、连接管理与基于 PRAGMA user_version 的顺序迁移能力。
"""

from ditto_platform.foundation.db.sqlite_migrator import (
    SQLiteMigration,
    SQLiteMigrationError,
    SQLiteMigrationResult,
    read_sqlite_user_version,
    run_sqlite_migrations,
    split_sql_statements,
)
from ditto_platform.foundation.db.sqlite_pool import SQLitePool

__all__ = [
    "SQLiteMigration",
    "SQLiteMigrationError",
    "SQLiteMigrationResult",
    "SQLitePool",
    "read_sqlite_user_version",
    "run_sqlite_migrations",
    "split_sql_statements",
]
