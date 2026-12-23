"""
SQLite 连接池，用于并发访问.

提供线程安全的 SQLite 连接管理，支持连接池、事务管理和 Schema 初始化。
"""

from __future__ import annotations

import itertools
import re
import sqlite3
import threading
import weakref
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ditto_platform.foundation.db.sqlite_handle import SQLiteSynchronousMode
from ditto_platform.foundation.db.sqlite_migrator import (
    SQLiteMigration,
    read_sqlite_user_version,
    run_sqlite_migrations,
)
from ditto_platform.foundation.observability import logger

_VALID_SYNCHRONOUS_MODES: frozenset[str] = frozenset({"NORMAL", "FULL"})


class _ThreadConnectionHandle:
    """Thread-local owner of one SQLite connection; finalized on thread exit."""

    __slots__ = ("__weakref__", "conn", "generation", "handle_id")

    def __init__(
        self,
        *,
        handle_id: int,
        conn: sqlite3.Connection,
        generation: int,
    ) -> None:
        self.handle_id = handle_id
        self.conn = conn
        self.generation = generation


def _finalize_thread_connection(
    handle_id: int,
    conn: sqlite3.Connection,
    handles_lock: threading.Lock,
    live_handles: dict[int, tuple[sqlite3.Connection, weakref.finalize[Any, Any]]],
    count_lock: threading.Lock,
    count_box: list[int],
) -> None:
    """Deterministically close & untrack a SQLite connection when its thread exits."""
    try:
        conn.close()
    except sqlite3.Error:
        pass
    removed = False
    with handles_lock:
        removed = live_handles.pop(handle_id, None) is not None
    if removed:
        with count_lock:
            count_box[0] = max(0, count_box[0] - 1)


# 标识符引号（"name"）与标点旁空格不是结构差异（DDL 书写差异）
_QUOTED_IDENTIFIER = re.compile(r'"([^"]*)"')
_PUNCT_ADJACENT_SPACES = re.compile(r"\s*([,()])\s*")
# 纯常量 SQL，无外部输入
_SQLITE_MASTER_SQL = (
    "SELECT type, name, sql FROM sqlite_master"  # noqa: S608 - 纯常量 SQL
    + " WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL"
)


class SQLitePool:
    """
    SQLite 连接池包装器（轻量级改进版）.

    提供线程本地连接，支持并发访问和事务管理。

    改进内容：
    - 添加 ping() 健康检查方法
    - 添加连接数监控（告警阈值 WARN_CONNECTION_COUNT）

    Example:
        >>> pool = SQLitePool("data.db")
        >>> pool.init_schema()  # 如果提供了 schema_path
        >>> pool.execute("SELECT * FROM users")

    """

    # 连接数告警阈值（只告警，不限制）
    WARN_CONNECTION_COUNT = 50

    def __init__(
        self,
        db_path: str,
        schema_path: Path | None = None,
        *,
        migrations: Sequence[SQLiteMigration] | None = None,
        read_only: bool = False,
        synchronous: SQLiteSynchronousMode = "NORMAL",
        validate_schema_shape: bool = False,
        schema_drift_allowlist: frozenset[str] = frozenset(),
    ) -> None:
        """
        初始化连接池.

        Args:
            db_path: 数据库文件路径
            schema_path: 可选的 Schema 文件路径。如果提供，init_schema() 将使用该文件
                        初始化数据库结构。如果为 None，init_schema() 将不执行任何操作。
            migrations: 可选编号 SQLite 迁移序列（按 PRAGMA user_version 执行）。
            read_only: 通过 SQLite mode=ro 打开既有数据库。
            synchronous: 可写连接 PRAGMA synchronous 策略（``NORMAL`` 或 ``FULL``）。
            validate_schema_shape: init_schema() 是否做影子库结构漂移校验（响亮
                        失败）。默认关闭——共享 schema 的域可能有自己的惰性迁移
                        （如 strategy_run，init 须容忍直至域迁移执行）；由知道
                        域迁移状态的组合根显式开启。
            schema_drift_allowlist: 漂移校验的豁免对象名（域自有惰性迁移的表，
                        漂移仅告警不拒绝）。

        """
        if synchronous not in _VALID_SYNCHRONOUS_MODES:
            msg = f"Invalid SQLite synchronous mode: {synchronous!r}"
            raise ValueError(msg)
        self._db_path = Path(db_path)
        self._schema_path = schema_path
        self._migrations = tuple(migrations) if migrations is not None else None
        self._read_only = read_only
        self._synchronous: SQLiteSynchronousMode = synchronous
        self._validate_schema_shape_enabled = validate_schema_shape
        self._schema_drift_allowlist = schema_drift_allowlist
        self._local = threading.local()
        self._generation = 0
        self._handle_id_seq = itertools.count(1)
        self._count_box: list[int] = [0]
        self._count_lock = threading.Lock()
        self._live_handles: dict[
            int, tuple[sqlite3.Connection, weakref.finalize[Any, Any]]
        ] = {}
        self._all_connections_lock = threading.Lock()

        logger.debug(
            "SQLite pool initialized",
            event="pool_init_complete",
            db_path=str(self._db_path),
            synchronous=self._synchronous,
            has_schema=schema_path is not None or self._migrations is not None,
        )

    @property
    def db_path(self) -> Path:
        """返回底层 SQLite 数据库路径."""
        return self._db_path

    @property
    def synchronous(self) -> SQLiteSynchronousMode:
        """返回配置的 PRAGMA synchronous 策略（NORMAL / FULL）."""
        return self._synchronous

    @property
    def active_connection_count(self) -> int:
        """返回当前仍在池中存活的 SQLite 连接数（短命线程退出后自动收敛）."""
        with self._all_connections_lock:
            return len(self._live_handles)

    @property
    def _all_connections(self) -> list[sqlite3.Connection]:
        with self._all_connections_lock:
            return [conn for conn, _ in self._live_handles.values()]

    @property
    def _connection_count(self) -> int:
        with self._count_lock:
            return self._count_box[0]

    def synchronous_mode(self) -> int:
        """回读当前连接实际生效的 PRAGMA synchronous 数值（1=NORMAL, 2=FULL）."""
        row = self.get_connection().execute("PRAGMA synchronous").fetchone()
        return int(row[0]) if row is not None else -1

    def user_version(self) -> int:
        """返回数据库当前 PRAGMA user_version."""
        return read_sqlite_user_version(self.get_connection())

    def _release_handle(self, handle: _ThreadConnectionHandle) -> None:
        with self._all_connections_lock:
            entry = self._live_handles.pop(handle.handle_id, None)
        if entry is not None:
            conn, finalizer = entry
            finalizer.detach()
            try:
                conn.close()
            except sqlite3.Error:
                pass
            with self._count_lock:
                self._count_box[0] = max(0, self._count_box[0] - 1)

    def get_connection(self) -> sqlite3.Connection:
        """
        获取线程本地连接（带连接数监控与线程退出自动回收）.

        如果当前线程还没有连接，则创建新连接并启用外键约束及配置的同步策略。
        连接数达到 WARN_CONNECTION_COUNT 时记录警告日志。

        Returns:
            SQLite 连接对象，row_factory 设置为 sqlite3.Row

        """
        need_new_conn = False
        local_handle: _ThreadConnectionHandle | None = getattr(
            self._local, "handle", None
        )

        if local_handle is None or local_handle.generation != self._generation:
            need_new_conn = True
        else:
            # 零 SQL 轻量 C 属性探针：捕获被外部 close() 的连接，避免 SELECT 1 往返
            try:
                _ = local_handle.conn.in_transaction
            except sqlite3.ProgrammingError:
                self._release_handle(local_handle)
                need_new_conn = True

        if need_new_conn:
            database = (
                f"{self._db_path.resolve().as_uri()}?mode=ro"
                if self._read_only
                else str(self._db_path)
            )
            conn = sqlite3.connect(
                database, uri=self._read_only, check_same_thread=False, timeout=30.0
            )
            conn.row_factory = sqlite3.Row
            # 启用外键约束 + WAL 模式 + 按库分级的 synchronous 耐久级别
            conn.execute("PRAGMA foreign_keys = ON;")
            if self._read_only:
                conn.execute("PRAGMA query_only=ON;")
            else:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute(f"PRAGMA synchronous={self._synchronous};")
            conn.execute("PRAGMA busy_timeout=15000;")

            handle_id = next(self._handle_id_seq)
            handle = _ThreadConnectionHandle(
                handle_id=handle_id,
                conn=conn,
                generation=self._generation,
            )
            finalizer = weakref.finalize(
                handle,
                _finalize_thread_connection,
                handle_id,
                conn,
                self._all_connections_lock,
                self._live_handles,
                self._count_lock,
                self._count_box,
            )
            finalizer.atexit = False
            with self._all_connections_lock:
                self._live_handles[handle_id] = (conn, finalizer)
            self._local.handle = handle
            self._local.conn = conn
            local_handle = handle

            with self._count_lock:
                self._count_box[0] += 1
                total_count = self._count_box[0]
                if total_count >= self.WARN_CONNECTION_COUNT:
                    logger.warning(
                        "SQLite connection count exceeds warning threshold",
                        event="connection_count_warning",
                        count=total_count,
                        threshold=self.WARN_CONNECTION_COUNT,
                    )

            logger.debug(
                "SQLite connection created",
                event="connection_created",
                thread_id=threading.get_ident(),
                synchronous=self._synchronous,
                total_count=total_count,
            )
        if local_handle is None:
            raise RuntimeError("SQLitePool failed to bind thread-local connection")
        return local_handle.conn

    def execute(self, sql: str, params: list[Any] | None = None) -> sqlite3.Cursor:
        """
        执行 SQL 查询.

        Args:
            sql: SQL 语句
            params: 查询参数列表

        Returns:
            SQLite 游标对象

        """
        conn = self.get_connection()
        if params is None:
            params = []
        return conn.execute(sql, params)

    def rollback(self) -> None:
        """回滚事务."""
        conn = self.get_connection()
        conn.rollback()
        logger.debug(
            "Rolling back transaction",
            event="transaction_rollback",
        )

    def commit(self) -> None:
        """提交事务."""
        conn = self.get_connection()
        conn.commit()
        logger.debug(
            "Committing transaction",
            event="transaction_commit",
        )

    def init_schema(self) -> None:
        """
        初始化数据库 Schema.

        从构造函数中指定的 schema_path 文件读取 Schema DDL 并执行。
        如果未提供 schema_path，则记录警告日志并直接返回。

        Raises:
            ValueError: 如果 schema_path 不存在或无法读取
            sqlite3.Error: 如果 SQL 执行失败

        """
        if self._migrations is None and self._schema_path is None:
            logger.warning(
                "No schema path provided, skipping schema initialization",
                event="schema_init_skipped",
                db_path=str(self._db_path),
            )
            return

        logger.info(
            "Initializing database schema",
            event="schema_init_start",
            db_path=str(self._db_path),
            schema_path=str(self._schema_path) if self._schema_path else None,
        )

        conn = self.get_connection()
        if self._migrations is not None:
            if (
                self._validate_schema_shape_enabled
                and self._schema_path is not None
                and read_sqlite_user_version(conn) == 0
            ):
                self._validate_schema_shape(conn, self._get_schema())
            run_sqlite_migrations(conn, self._migrations)
        else:
            schema = self._get_schema()
            if not schema:
                logger.warning(
                    "Schema is empty, skipping initialization",
                    event="schema_init_empty",
                    schema_path=str(self._schema_path),
                )
                return
            # 先校验后建：漂移拒绝启动时库保持原状
            if self._validate_schema_shape_enabled:
                self._validate_schema_shape(conn, schema)
            migration_name = (
                self._schema_path.stem if self._schema_path is not None else "baseline"
            )
            run_sqlite_migrations(
                conn,
                (SQLiteMigration(version=1, name=migration_name, sql=schema),),
            )

        logger.info(
            "Database schema initialized successfully",
            event="schema_init_complete",
            status="success",
            user_version=read_sqlite_user_version(conn),
        )

    def _validate_schema_shape(self, conn: sqlite3.Connection, schema: str) -> None:
        """
        影子库结构校验：DDL 演进后既有库的静默漂移在此响亮失败.

        ``CREATE ... IF NOT EXISTS`` 对既有对象静默跳过——schema.sql 演进后
        存量库保持旧结构（曾致 instrument_name_history 3 列 PK 与权威 4 列
        定义静默共存，写入器版本追加契约必然撞约束）。以同一 schema.sql 在
        内存建影子库，逐对象比较 sqlite_master 存储定义（表/索引/视图/触发
        器；sqlite_% 内部对象除外），任一定义漂移即拒绝启动。只比对既有对象
        ——schema.sql 新增对象由随后 executescript 正常创建；schema.sql 之外
        的多余对象（运行时表由写入器代码自建，属既有架构）只 debug 留痕。

        修复漂移 = 按对象手动迁移或携数据重建该表至与当前 schema.sql 一致
        （对齐后本校验自然通过）。``schema_drift_allowlist`` 内的对象（域自有
        惰性迁移的表，如 strategy_run 由 strategy 存储层首用时迁移）漂移只
        告警不拒绝。
        """
        expected = _master_objects(schema)
        actual = _sqlite_master_objects(conn)
        drifted = sorted(
            (name, obj_type)
            for name, (obj_type, sql) in expected.items()
            if name in actual and actual[name][1] != sql
        )
        blocking = [
            f"{obj_type} {name}"
            for name, obj_type in drifted
            if name not in self._schema_drift_allowlist
        ]
        tolerated = [
            name for name, _obj_type in drifted if name in self._schema_drift_allowlist
        ]
        if tolerated:
            logger.warning(
                "Schema drift tolerated (owned by domain lazy migration)",
                event="schema_drift_allowed",
                db_path=str(self._db_path),
                objects=tolerated,
            )
        extras = sorted(set(actual) - set(expected))
        if extras:
            logger.debug(
                "Database contains objects outside schema.sql",
                event="schema_extras",
                db_path=str(self._db_path),
                objects=extras,
            )
        if blocking:
            msg = (
                "Database schema drift detected: "
                + f"{', '.join(blocking)} differ from schema.sql "
                + "(CREATE IF NOT EXISTS never migrates existing objects); "
                + "migrate or rebuild the drifted objects to match schema.sql"
            )
            logger.error(
                "Database schema drift detected",
                event="schema_drift",
                db_path=str(self._db_path),
                drifted=blocking,
            )
            raise ValueError(msg)

    def _get_schema(self) -> str:
        """
        从外部文件获取数据库 Schema DDL.

        Returns:
            Schema SQL 字符串

        Raises:
            ValueError: 如果 schema_path 未设置或文件不存在

        """
        if self._schema_path is None:
            raise ValueError(
                "schema_path is not set. "
                + "Cannot initialize schema without a schema file."
            )

        if not self._schema_path.exists():
            raise ValueError(f"Schema file does not exist: {self._schema_path}")

        return self._schema_path.read_text(encoding="utf-8")

    def ping(self) -> bool:
        """
        健康检查 - 测试连接是否可用.

        Returns:
            True 如果连接正常，False 否则

        """
        try:
            self.execute("SELECT 1")
            return True
        except Exception as e:
            logger.warning(
                "SQLite ping failed",
                event="ping_failed",
                error=str(e),
            )
            return False

    def close(self) -> None:
        """关闭当前线程的连接（摘除追踪列表并减少连接数计数）."""
        handle: _ThreadConnectionHandle | None = getattr(self._local, "handle", None)
        if hasattr(self._local, "handle"):
            delattr(self._local, "handle")
        if hasattr(self._local, "conn"):
            delattr(self._local, "conn")
        if handle is not None:
            self._release_handle(handle)
            logger.debug(
                "SQLite connection closed",
                event="connection_closed",
                thread_id=threading.get_ident(),
                total_count=self._connection_count,
            )

    def close_all(self) -> None:
        """
        关闭所有线程的连接（用于应用 shutdown）.

        遍历所有追踪的连接并关闭它们，适用于应用关闭时清理资源。
        此方法是线程安全的，可以安全地调用多次。

        Note:
            关闭后，当前线程调用 get_connection() 会创建新连接。
            其他线程的 thread-local 连接引用在下次调用 get_connection() 时会因
            generation 递增自动重建。

        """
        with self._all_connections_lock:
            self._generation += 1
            entries = list(self._live_handles.values())
            self._live_handles.clear()

        closed_count = 0
        for conn, finalizer in entries:
            finalizer.detach()
            try:
                conn.close()
                closed_count += 1
            except Exception as e:
                logger.warning(
                    "Failed to close connection",
                    event="close_connection_failed",
                    error=str(e),
                )

        with self._count_lock:
            self._count_box[0] = 0

        if hasattr(self._local, "handle"):
            self._local.handle = None
        if hasattr(self._local, "conn"):
            self._local.conn = None

        logger.info(
            "All SQLite connections closed",
            event="all_connections_closed",
            closed_count=closed_count,
        )


def _strip_sql_comments(sql: str) -> str:
    """
    剥 `--` 行注释与 `/* */` 块注释（跳过字符串字面量内的注释符）.

    sqlite_master 原样保留建库时的注释文本（schema.sql 现存行内注释），
    注释-only 编辑不是结构漂移，不得阻断启动（correctness F4）。
    """
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                out.append(sql[i])
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:  # 双写转义
                        out.append(sql[i + 1])
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == "-" and sql[i : i + 2] == "--":
            newline = sql.find("\n", i)
            i = n if newline == -1 else newline  # 保留换行，丢弃注释体
            continue
        if ch == "/" and sql[i : i + 2] == "/*":
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _normalize_ddl(sql: str) -> str:
    """
    DDL 文本规范化：剥注释、折叠空白、剥标识符引号、收标点旁空格.

    同一引擎两侧各自存储原始文本，书写差异（注释、`name (` vs `name(`、
    带不带引号的标识符）不是结构漂移；列集/约束/索引列序的差异在此
    规范化后仍必然保留。已知边界（correctness F6，当前 schema 无此形态）
    ：空白折叠与标点收紧会侵入字符串字面量内容（如 DEFAULT 'a , b'），
    双引号字面量按标识符剥引号——仓库 DDL 约定不用这两种写法。
    """
    text = " ".join(_strip_sql_comments(sql).split())
    text = _QUOTED_IDENTIFIER.sub(r"\1", text)
    return _PUNCT_ADJACENT_SPACES.sub(r"\1", text)


def _sqlite_master_objects(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """
    sqlite_master 对象清单：{name: (type, 规范化 DDL 文本)}.

    sqlite_% 前缀内部对象（autoindex 等）与 sql 为 NULL 的条目排除。
    """
    rows = conn.execute(_SQLITE_MASTER_SQL).fetchall()
    return {
        str(name): (str(obj_type), _normalize_ddl(str(sql)))
        for obj_type, name, sql in rows
    }


def _master_objects(schema: str) -> dict[str, tuple[str, str]]:
    """以 schema DDL 建内存影子库并返回其对象清单（结构权威期望值）."""
    shadow = sqlite3.connect(":memory:")
    try:
        shadow.executescript(schema)
        return _sqlite_master_objects(shadow)
    finally:
        shadow.close()
