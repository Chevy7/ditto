"""Architecture gate: domain :memory: _schema.py DDL == workstation v8 baseline DDL.

Per local-221 G5C & local-228 Z2:
1. Every domain package's :memory: DDL fragment (execution, strategy specs,
   strategy runs/artifacts/trial_counter, analysis research, features custom
   factors, application alert preferences, backend R4 risk persistence) MUST
   produce 100% isomorphic tables with ``initialize_workstation_storage`` (v8):
   - exact ``PRAGMA table_xinfo`` (columns, types, NOT NULL, defaults, PKs,
     generated column hidden kinds),
   - exact ``STRICT`` and ``WITHOUT ROWID`` storage options,
   - exact ``PRAGMA foreign_key_list`` constraints,
   - exact explicit non-autoindex index definitions (name, unique, columns,
     partial ``WHERE`` predicate).
2. In production DI (``WorkstationDatabase(schema_initialized=True)``),
   resolving all workstation stores executes ZERO runtime DDL statements.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from ditto_analysis.storage.sqlite.research.schema import (
    ACCOUNT_PERIOD_REVIEWS_DDL,
    NEXT_DAY_PLANS_DDL,
    RESEARCH_JUDGMENTS_DDL,
    RESEARCH_WORKSPACE_DDL,
)
from ditto_application.processes.alerts.preferences_store import (
    ALERT_PREFERENCES_DDL,
    AlertPreferencesStorePort,
)
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.infra.risk_persistence import initialize_r4_risk_schema
from ditto_apps.registry.infra.workstation_storage import initialize_workstation_storage
from ditto_execution._schema import EXECUTION_DDL
from ditto_features.storage.sqlite.schema import (
    CUSTOM_FACTORS_DDL,
    EXTERNAL_ALPHA_SIGNALS_DDL,
)
from ditto_platform.foundation import SQLitePool, WorkstationDatabase
from ditto_strategy.specs._schema import (
    EOD_SIGNAL_PACKAGES_DDL,
    SCREENER_SAVED_RUNS_DDL,
    SCREENER_WATCHED_FILTERS_DDL,
    STRATEGY_PORTFOLIOS_DDL,
    STRATEGY_SPECS_DDL,
)
from ditto_strategy.storage.sqlite.schema import (
    BACKTEST_ARTIFACTS_DDL,
    BACKTEST_RUNS_DDL,
    STRATEGY_TRIAL_COUNTER_DDL,
)

_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_where_clause(sql: str | None) -> str | None:
    if not sql:
        return None
    match = re.search(r"\bWHERE\b(.+)$", sql, flags=re.IGNORECASE | re.DOTALL)
    if match is None:
        return None
    return _WHITESPACE_RE.sub(" ", match.group(1).strip()).lower()


def _snapshot_table_schema(
    conn: sqlite3.Connection,
    table_name: str,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    assert row is not None, f"Table {table_name!r} missing from database"
    create_sql = str(row[0]).upper()

    xinfo = [
        (
            int(r[0]),  # cid
            str(r[1]),  # name
            str(r[2]).upper(),  # type
            int(r[3]),  # notnull
            None if r[4] is None else str(r[4]),  # dflt_value
            int(r[5]),  # pk
            int(r[6]),  # hidden (0=normal, 2=virtual, 3=stored)
        )
        for r in conn.execute(f"PRAGMA table_xinfo({table_name})").fetchall()
    ]

    fks = sorted(
        (
            str(r[2]),  # target table
            str(r[3]),  # from col
            str(r[4]),  # to col
            str(r[5]).upper(),  # on_update
            str(r[6]).upper(),  # on_delete
        )
        for r in conn.execute(f"PRAGMA foreign_key_list({table_name})").fetchall()
    )

    indexes: dict[str, tuple[int, tuple[tuple[str, int], ...], str | None]] = {}
    for idx_row in conn.execute(f"PRAGMA index_list({table_name})").fetchall():
        idx_name = str(idx_row[1])
        origin = str(idx_row[3])
        if origin != "c":  # skip sqlite_autoindex_* created by PK / UNIQUE
            continue
        unique = int(idx_row[2])
        cols = tuple(
            (str(r[2]), int(r[3]))  # (col_name, desc_flag)
            for r in conn.execute(f"PRAGMA index_xinfo({idx_name})").fetchall()
            if int(r[5]) == 1  # key column only
        )
        idx_sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?",
            (idx_name,),
        ).fetchone()
        where_clause = _normalize_where_clause(
            str(idx_sql_row[0]) if idx_sql_row and idx_sql_row[0] else None
        )
        indexes[idx_name] = (unique, cols, where_clause)

    return {
        "strict": "STRICT" in create_sql,
        "without_rowid": "WITHOUT ROWID" in create_sql,
        "columns": xinfo,
        "foreign_keys": fks,
        "indexes": indexes,
    }


def _collect_domain_memory_tables() -> dict[str, tuple[str, dict[str, Any]]]:
    """Initialize every domain :memory: DDL bundle and snapshot its tables."""
    ddl_bundles: tuple[tuple[str, str], ...] = (
        ("ditto_execution._schema", EXECUTION_DDL),
        (
            "ditto_strategy.specs._schema",
            STRATEGY_SPECS_DDL
            + SCREENER_WATCHED_FILTERS_DDL
            + SCREENER_SAVED_RUNS_DDL
            + EOD_SIGNAL_PACKAGES_DDL
            + STRATEGY_PORTFOLIOS_DDL,
        ),
        (
            "ditto_strategy.storage.sqlite.schema",
            STRATEGY_TRIAL_COUNTER_DDL + BACKTEST_RUNS_DDL + BACKTEST_ARTIFACTS_DDL,
        ),
        (
            "ditto_analysis.storage.sqlite.research.schema",
            NEXT_DAY_PLANS_DDL
            + RESEARCH_JUDGMENTS_DDL
            + ACCOUNT_PERIOD_REVIEWS_DDL
            + RESEARCH_WORKSPACE_DDL,
        ),
        (
            "ditto_features.storage.sqlite.schema",
            CUSTOM_FACTORS_DDL + EXTERNAL_ALPHA_SIGNALS_DDL,
        ),
        (
            "ditto_application.processes.alerts.preferences_store",
            ALERT_PREFERENCES_DDL,
        ),
    )

    snapshots: dict[str, tuple[str, dict[str, Any]]] = {}
    for source_name, ddl in ddl_bundles:
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript(ddl)
            tables = [
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
            assert tables, f"Empty DDL bundle for {source_name}"
            for tbl in tables:
                assert tbl not in snapshots, (
                    f"Duplicate table {tbl!r} across domain DDL bundles"
                )
                snapshots[tbl] = (source_name, _snapshot_table_schema(conn, tbl))
        finally:
            conn.close()

    # R4 risk persistence DDL
    risk_conn = sqlite3.connect(":memory:")
    try:
        initialize_r4_risk_schema(risk_conn)
        for tbl in ("risk_event", "risk_state_snapshot", "daily_risk_report"):
            snapshots[tbl] = (
                "ditto_apps.registry.infra.risk_persistence",
                _snapshot_table_schema(risk_conn, tbl),
            )
    finally:
        risk_conn.close()

    return snapshots


def test_domain_memory_schemas_are_100pct_isomorphic_with_workstation_baseline() -> (
    None
):
    """Every domain :memory: _schema.py table matches workstation v8 byte-for-byte."""
    auth_pool = SQLitePool(":memory:")
    try:
        initialize_workstation_storage(auth_pool)
        auth_conn = auth_pool.get_connection()
        assert auth_conn.execute("PRAGMA user_version").fetchone()[0] == 8

        auth_tables = {
            str(r[0])
            for r in auth_conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert len(auth_tables) == 52

        domain_snapshots = _collect_domain_memory_tables()
        # 17 execution + 6 strategy specs + 5 strategy runs/artifacts/trials/dedup
        # + 8 analysis + 2 features + 1 alerts + 3 R4 risk = 42 tables
        # (remaining 10 are 5 universe + 4 research control-plane + 1 maintenance)
        assert len(domain_snapshots) == 42

        for tbl, (source_name, domain_snap) in sorted(domain_snapshots.items()):
            assert tbl in auth_tables, (
                f"{source_name} defines table {tbl!r} absent from workstation v8"
            )
            auth_snap = _snapshot_table_schema(auth_conn, tbl)
            assert domain_snap["strict"] == auth_snap["strict"], (
                f"{tbl} ({source_name}) STRICT mismatch: "
                f"{domain_snap['strict']} != {auth_snap['strict']}"
            )
            assert domain_snap["without_rowid"] == auth_snap["without_rowid"], (
                f"{tbl} ({source_name}) WITHOUT ROWID mismatch: "
                f"{domain_snap['without_rowid']} != {auth_snap['without_rowid']}"
            )
            assert domain_snap["columns"] == auth_snap["columns"], (
                f"{tbl} ({source_name}) PRAGMA table_xinfo mismatch:\n"
                f"  domain={domain_snap['columns']}\n"
                f"  v8    ={auth_snap['columns']}"
            )
            assert domain_snap["foreign_keys"] == auth_snap["foreign_keys"], (
                f"{tbl} ({source_name}) FK mismatch:\n"
                f"  domain={domain_snap['foreign_keys']}\n"
                f"  v8    ={auth_snap['foreign_keys']}"
            )
            assert domain_snap["indexes"] == auth_snap["indexes"], (
                f"{tbl} ({source_name}) index mismatch:\n"
                f"  domain={domain_snap['indexes']}\n"
                f"  v8    ={auth_snap['indexes']}"
            )
    finally:
        auth_pool.close_all()


def test_production_di_skips_runtime_ddl_across_all_workstation_stores(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """When WorkstationDatabase(schema_initialized=True), DI runs zero DDL."""
    from ditto_analysis.storage.sqlite.research import (
        SQLiteAccountPeriodReviewStore,
        SQLiteNextDayPlanStore,
        SQLiteResearchJudgmentStore,
    )
    from ditto_analysis.workspace.contracts import ResearchWorkspaceStorePort
    from ditto_application.processes.risk.projection_types import (
        DailyDecisionProjectionReader,
    )
    from ditto_execution.audit import ExecutionAuditService
    from ditto_execution.contracts import (
        MarketWorkspaceStorePort,
        SignalExecutionPlanStorePort,
    )
    from ditto_execution.paper.session import PaperSessionStorePort
    from ditto_execution.storage.sqlite.reconciliation import SQLiteRepairWorkflowStore
    from ditto_execution.storage.sqlite.signal_vetoes import SQLiteSignalVetoStore
    from ditto_features.custom_factors import (
        CustomFactorStorePort,
        ExternalAlphaSignalStorePort,
    )
    from ditto_portfolio.account_ledger import AccountEventJournalPort
    from ditto_strategy.services.strategy_run_service import (
        StrategyRunCheckpointWriterProtocol,
        StrategyRunWriterProtocol,
    )
    from ditto_strategy.specs.portfolio_store import StrategyPortfolioStorePort
    from ditto_strategy.specs.store import (
        EodSignalStorePort,
        ScreenerStorePort,
        StrategySpecStorePort,
    )
    from ditto_strategy.storage.sqlite.strategy_artifact_store import (
        SQLiteStrategyArtifactReader,
        SQLiteStrategyArtifactWriter,
    )
    from ditto_strategy.storage.sqlite.strategy_run_store import (
        SQLiteStrategyRunCheckpointReader,
        SQLiteStrategyRunReader,
    )
    from ditto_strategy.trial_counter import StrategyTrialCounterStorePort

    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))
    monkeypatch.setenv("DITTO_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)

    container = make_app_container()
    try:
        ws_db = container.get(WorkstationDatabase)
        assert ws_db.schema_initialized is True
        assert ws_db.pool.user_version() == 8

        ddl_calls: list[str] = []
        ddl_re = re.compile(r"^\s*(?:CREATE|ALTER|DROP)\b", re.IGNORECASE)
        conn = ws_db.pool.get_connection()

        def _trace_sql(sql: str) -> None:
            if ddl_re.match(sql):
                ddl_calls.append(sql[:120])

        conn.set_trace_callback(_trace_sql)
        try:
            for dep in (
                ExecutionAuditService,
                SQLiteRepairWorkflowStore,
                AccountEventJournalPort,
                PaperSessionStorePort,
                SignalExecutionPlanStorePort,
                MarketWorkspaceStorePort,
                SQLiteSignalVetoStore,
                StrategySpecStorePort,
                ScreenerStorePort,
                EodSignalStorePort,
                StrategyPortfolioStorePort,
                StrategyTrialCounterStorePort,
                SQLiteStrategyRunReader,
                StrategyRunWriterProtocol,
                SQLiteStrategyRunCheckpointReader,
                StrategyRunCheckpointWriterProtocol,
                SQLiteStrategyArtifactReader,
                SQLiteStrategyArtifactWriter,
                CustomFactorStorePort,
                ExternalAlphaSignalStorePort,
                AlertPreferencesStorePort,
                DailyDecisionProjectionReader,
                SQLiteNextDayPlanStore,
                SQLiteResearchJudgmentStore,
                SQLiteAccountPeriodReviewStore,
                ResearchWorkspaceStorePort,
            ):
                assert container.get(dep) is not None
        finally:
            conn.set_trace_callback(None)

        assert ddl_calls == [], f"Unexpected runtime DDL under DI: {ddl_calls}"
    finally:
        container.close()
