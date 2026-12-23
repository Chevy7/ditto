"""Port 层初始化提供者."""

from __future__ import annotations

from pathlib import Path

from ditto_platform.foundation import (
    InitResult,
    InitScope,
    SQLitePool,
    logger,
)

from ditto_apps.registry.infra.risk_persistence import initialize_r4_risk_schema
from ditto_apps.registry.infra.workstation_storage import (
    initialize_workstation_storage,
)

_R4_RISK_TABLES = frozenset({"risk_event", "risk_state_snapshot", "daily_risk_report"})


class WorkstationDbInitProvider:
    """
    工作站主库 Schema 初始化（ADR 0024，替代已退役的 metadata.sqlite）.

    职责：创建 ``workstation/workstation.sqlite``（或覆盖路径）并执行顺序迁移。
    注意：如果数据库已存在则由启动阶段迁移逻辑接管，此处跳过重复建库。
    """

    def __init__(self, *, db_path: Path | None = None) -> None:
        self._db_path = db_path

    def _resolve_db_path(self, data_root: Path) -> Path:
        if self._db_path is not None:
            return self._db_path.expanduser()
        return data_root / "workstation" / "workstation.sqlite"

    @property
    def name(self) -> str:
        """返回初始化提供者名称."""
        return "workstation_db"

    @property
    def scope(self) -> InitScope:
        """返回初始化作用域."""
        return InitScope.STARTUP

    def check(self, data_root: Path) -> bool:
        """检查工作站主库是否需要初始化."""
        db_path = self._resolve_db_path(data_root)
        return not db_path.exists()

    def initialize(self, data_root: Path) -> InitResult:
        """初始化 ``workstation/workstation.sqlite`` 完整 schema。"""
        try:
            db_path = self._resolve_db_path(data_root)
            db_path.parent.mkdir(parents=True, exist_ok=True)

            pool = SQLitePool(str(db_path), synchronous="FULL")
            try:
                initialize_workstation_storage(pool)
            finally:
                pool.close_all()

            logger.info(
                "Workstation database initialized",
                event="workstation_db_init",
                db_path=str(db_path),
            )

            return InitResult(
                provider=self.name,
                success=True,
                message=f"Database initialized at {db_path}",
            )

        except Exception as e:
            logger.exception("Failed to initialize workstation database")
            return InitResult(
                provider=self.name,
                success=False,
                message=f"Failed: {e}",
            )


class R4RiskSchemaInitProvider:
    """Ensure R4 risk tables exist in ``workstation/workstation.sqlite``."""

    def __init__(self, *, db_path: Path | None = None) -> None:
        self._db_path = db_path

    def _resolve_db_path(self, data_root: Path) -> Path:
        if self._db_path is not None:
            return self._db_path.expanduser()
        return data_root / "workstation" / "workstation.sqlite"

    @property
    def name(self) -> str:
        """Return the stable coordinator result key."""
        return "r4_risk_schema"

    @property
    def scope(self) -> InitScope:
        """Initialize alongside the workstation database at startup."""
        return InitScope.STARTUP

    def check(self, data_root: Path) -> bool:
        """Return whether any required R4 table is absent."""
        database = self._resolve_db_path(data_root)
        if not database.exists():
            return True
        pool = SQLitePool(str(database), read_only=True)
        try:
            existing = {
                str(row[0])
                for row in pool.get_connection().execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        finally:
            pool.close_all()
        return not existing >= _R4_RISK_TABLES

    def initialize(self, data_root: Path) -> InitResult:
        """Create R4 tables on ``workstation/workstation.sqlite`` when missing."""
        database = self._resolve_db_path(data_root)
        try:
            database.parent.mkdir(parents=True, exist_ok=True)
            pool = SQLitePool(str(database), synchronous="FULL")
            try:
                initialize_r4_risk_schema(pool.get_connection())
            finally:
                pool.close_all()
            return InitResult(
                provider=self.name,
                success=True,
                message=f"R4 risk schema initialized at {database}",
            )
        except Exception as exc:
            logger.exception("Failed to initialize R4 risk schema")
            return InitResult(
                provider=self.name,
                success=False,
                message=f"Failed: {exc}",
            )
