"""#446 备份配方集成测试：非空根 备份→恢复→校验 演练（票面验收）."""

from __future__ import annotations

import multiprocessing
import os
import shutil
import sqlite3
import sys
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Literal
from unittest.mock import Mock

import orjson
import polars as pl
import pytest
from ditto_application.artifact_evidence import (
    ArtifactFileLayout,
    save_participation_file,
)
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.backtest_audit import (
    REPORT_WRITE_FAILURE,
    ArtifactPersistConfig,
    ArtifactPersistContext,
    ReportTerminalStatus,
    persist_artifact,
    recover_backtest_report,
)
from ditto_application.processes.execution.strategy_input import (
    write_backtest_artifacts,
)
from ditto_application.processes.ingestion.eod_readiness import (
    EodDatasetReadiness,
    EodReadinessReport,
)
from ditto_application.queries.backtest import (
    BacktestQueryEvidence,
    BacktestQueryFacade,
)
from ditto_application.queries.backtest_trade import BacktestTradeQueryFacade
from ditto_application.queries.run import RunReadModel
from ditto_apps.jobs import close_session
from ditto_apps.jobs.flows import backtest as jobs
from ditto_apps.models.close_session import (
    CloseAdjustmentReceipt,
    ClosePublicationReceipt,
    CloseReleaseVerification,
)
from ditto_apps.registry.contexts.bundle import StrategyBundle
from ditto_apps.registry.fuyao_dump import (
    RETAINED_ADJUSTMENTS_PATH,
    read_retained_adjustment_events,
)
from ditto_apps.scripts.workstation_backup_recipe import (
    RecipeError,
    backup_workstation_state,
    main,
    restore_workstation_state,
    verify_workstation_state,
)
from ditto_backtest.audit import ExecutionAuditCollector
from ditto_backtest.statistics import build_report
from ditto_data.sources.fuyao.client import date_to_ms
from ditto_execution.audit.execution_audit_service import ExecutionAuditService
from ditto_execution.trade_builder import TradeRecord
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide
from ditto_platform.foundation import SQLitePool
from ditto_platform.foundation.storage.payload_backup import inspect_payload_tree
from ditto_strategy.alpha.parameters import canonical_parameter_hash
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.storage.sqlite.services.backtest_artifact_reader import (
    BacktestArtifactReader,
)
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.services.strategy_run_service import (
    StrategyRunLifecycleStore,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)
from ditto_strategy.storage.sqlite.strategy_run_store import (
    SQLiteStrategyRunReader,
    SQLiteStrategyRunWriter,
)
from time_machine import travel

pytestmark = pytest.mark.integration

_REQUIRED_DB_SEEDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "trading/trading.sqlite",
        (
            "CREATE TABLE paper_sessions (session_id TEXT PRIMARY KEY)",
            "CREATE TABLE account_journal_events ("
            "event_id TEXT PRIMARY KEY, amount REAL)",
            "INSERT INTO paper_sessions VALUES ('paper-001')",
            "INSERT INTO account_journal_events VALUES ('evt-001', 10000.0)",
        ),
    ),
    (
        "metadata/metadata.sqlite",
        (
            "CREATE TABLE strategy_active_pointer (strategy_id TEXT PRIMARY KEY)",
            "CREATE TABLE strategy_activation_event ("
            "event_id TEXT PRIMARY KEY, strategy_id TEXT)",
            "INSERT INTO strategy_active_pointer VALUES ('strat-active')",
            "INSERT INTO strategy_activation_event VALUES ('evt-1', 'strat-active')",
            # 数据层不可重拉事实（#630）：目录/摄取证据账本/完成证据/快照链
            "CREATE TABLE data_catalog_entries (dataset_id TEXT PRIMARY KEY)",
            "INSERT INTO data_catalog_entries VALUES ('stock_daily')",
            "CREATE TABLE ingestion_log (id INTEGER PRIMARY KEY)",
            "INSERT INTO ingestion_log VALUES (1)",
            "CREATE TABLE ingestion_partition_checkpoints (chunk_id TEXT PRIMARY KEY)",
            "INSERT INTO ingestion_partition_checkpoints VALUES ('chunk-1')",
            "CREATE TABLE provider_snapshots (snapshot_id TEXT PRIMARY KEY)",
            "INSERT INTO provider_snapshots VALUES ('snap-1')",
            "CREATE TABLE instrument (instrument_id INTEGER PRIMARY KEY)",
            "INSERT INTO instrument VALUES (1)",
            "CREATE TABLE trading_calendar (trade_date TEXT PRIMARY KEY)",
            "INSERT INTO trading_calendar VALUES ('2026-10-30')",
        ),
    ),
    (
        "research/research.sqlite",
        (
            "CREATE TABLE holdout_claim (claim_id TEXT PRIMARY KEY, consumed_at TEXT)",
            "INSERT INTO holdout_claim VALUES ('claim-1', '2026-10-01')",
        ),
    ),
    (
        "agent/agent.sqlite",
        (
            "CREATE TABLE agent_sessions ("
            "session_id TEXT PRIMARY KEY, created_at_us INTEGER)",
            "INSERT INTO agent_sessions VALUES ('sess-1', 1)",
        ),
    ),
    (
        "agent/agent-presentation.sqlite3",
        ("CREATE TABLE presentation_state (key TEXT PRIMARY KEY)",),
    ),
    (
        "agent/agent-shadow/decision-opinion.sqlite",
        ("CREATE TABLE decision_opinion (opinion_id TEXT PRIMARY KEY)",),
    ),
)


def _seed_non_empty_root(root: Path, *, with_artifacts: bool = True) -> None:
    for relative, statements in _REQUIRED_DB_SEEDS:
        database = root / relative
        database.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(database) as connection:
            for statement in statements:
                connection.execute(statement)
    if with_artifacts:
        artifacts = root / "research" / "artifacts" / "exp-001"
        artifacts.mkdir(parents=True)
        (artifacts / "result.parquet").write_bytes(b"legacy-experiment-artifact")
    payloads = root / "provider_payloads" / "tushare" / "stock_daily"
    payloads.mkdir(parents=True)
    (payloads / "abc.parquet").write_bytes(b"raw-provider-payload")


@pytest.mark.skipif(sys.platform != "darwin", reason="requires APFS clonefile")
def test_clone_restore_is_independent_of_the_original_and_of_later_writes(tmp_path):
    source = tmp_path / "state"
    backup = tmp_path / "backup"
    restored = tmp_path / "restored"
    _seed_non_empty_root(source)
    backup_workstation_state(data_root=source, backup_dir=backup, clone=True)
    source.rename(tmp_path / "offline")
    restore_workstation_state(backup_dir=backup, data_root=restored, clone=True)
    assert verify_workstation_state(data_root=restored)["passed"]

    relative = Path("metadata/metadata.sqlite")
    assert (restored / relative).stat().st_ino != (backup / relative).stat().st_ino
    with sqlite3.connect(restored / relative) as db:
        db.execute("INSERT INTO instrument VALUES (2)")
    with sqlite3.connect(backup / relative) as db:
        assert db.execute("SELECT instrument_id FROM instrument").fetchall() == [(1,)]
    payload = Path("provider_payloads/tushare/stock_daily/abc.parquet")
    (restored / payload).write_bytes(b"changed after restore")
    assert (backup / payload).read_bytes() == b"raw-provider-payload"


class TestWorkstationBackupRecipeDrill:
    """票面验收：临时非空根完成一次备份→恢复，业务事实可用."""

    def test_backup_restore_verify_round_trip(self, tmp_path: Path) -> None:
        source_root = tmp_path / "state"
        backup_dir = tmp_path / "backups" / "2026-10-04"
        restored_root = tmp_path / "restored"
        _seed_non_empty_root(source_root)

        manifest = backup_workstation_state(
            data_root=source_root, backup_dir=backup_dir
        )
        entry_paths = {entry["path"] for entry in manifest["entries"]}
        assert entry_paths >= {
            "metadata/metadata.sqlite",
            "research/research.sqlite",
            "trading/trading.sqlite",
            "agent/agent.sqlite",
            "research/artifacts",
        }

        restore_report = restore_workstation_state(
            backup_dir=backup_dir, data_root=restored_root
        )
        restored_paths = {item["path"] for item in restore_report["restored"]}
        assert "research/artifacts" in restored_paths

        summary = verify_workstation_state(data_root=restored_root)
        statuses = {(item["check"], item["status"]) for item in summary["results"]}
        assert summary["passed"] is True
        # 每域业务事实核对（不只检查库能打开/行数相同）
        assert ("fact:paper/manual 账本会话", "PASS") in statuses
        assert ("fact:账户事件日志", "PASS") in statuses
        assert ("fact:当前策略激活指针", "PASS") in statuses
        assert ("fact:策略激活事件", "PASS") in statuses
        assert ("fact:holdout 消费事实", "PASS") in statuses
        assert ("fact:agent 会话状态", "PASS") in statuses
        assert ("integrity", "PASS") in statuses
        # 旧实验 artifact 恢复且 holdout 事实未被清零
        assert (
            restored_root / "research" / "artifacts" / "exp-001" / "result.parquet"
        ).read_bytes() == b"legacy-experiment-artifact"
        with sqlite3.connect(restored_root / "research" / "research.sqlite") as conn:
            assert conn.execute("SELECT COUNT(*) FROM holdout_claim").fetchone()[0] == 1

    def test_missing_required_database_fails_verification(self, tmp_path: Path) -> None:
        """当前运行必需文件缺失 → 明确失败."""
        source_root = tmp_path / "state"
        backup_dir = tmp_path / "backup"
        restored_root = tmp_path / "restored"
        _seed_non_empty_root(source_root)
        backup_workstation_state(data_root=source_root, backup_dir=backup_dir)
        restore_workstation_state(backup_dir=backup_dir, data_root=restored_root)

        (restored_root / "trading" / "trading.sqlite").unlink()

        summary = verify_workstation_state(data_root=restored_root)
        assert summary["passed"] is False
        failures = [item for item in summary["results"] if item["status"] == "FAIL"]
        assert any(item["check"] == "file_present" for item in failures)

    def test_verify_detects_missing_present_tree_after_restore(
        self, tmp_path: Path
    ) -> None:
        """manifest 在册 present=true 的证据树恢复后丢失 → verify FAIL（#658 B1C）.

        此前 verify 只核对数据库：恢复后 payload 树被删仍 passed=true，
        「历史对账/审计锚不可重放」的损失不可见（#653 恢复验证漏检反例）。
        """
        source_root = tmp_path / "state"
        backup_dir = tmp_path / "backup"
        restored_root = tmp_path / "restored"
        _seed_non_empty_root(source_root)
        backup_workstation_state(data_root=source_root, backup_dir=backup_dir)
        restore_workstation_state(backup_dir=backup_dir, data_root=restored_root)

        shutil.rmtree(restored_root / "provider_payloads")

        summary = verify_workstation_state(data_root=restored_root)
        assert summary["passed"] is False
        failures = [
            item
            for item in summary["results"]
            if item["status"] == "FAIL" and item["path"] == "provider_payloads"
        ]
        assert any(item["check"] == "tree_present" for item in failures)

    def test_verify_detects_tampered_present_tree_after_restore(
        self, tmp_path: Path
    ) -> None:
        """present=true 证据树恢复后内容被改 → 哈希不一致 FAIL（#658 B1C）."""
        source_root = tmp_path / "state"
        backup_dir = tmp_path / "backup"
        restored_root = tmp_path / "restored"
        _seed_non_empty_root(source_root)
        backup_workstation_state(data_root=source_root, backup_dir=backup_dir)
        restore_workstation_state(backup_dir=backup_dir, data_root=restored_root)

        payload = (
            restored_root
            / "provider_payloads"
            / "tushare"
            / "stock_daily"
            / "abc.parquet"
        )
        payload.write_bytes(b"tampered-after-restore")

        summary = verify_workstation_state(data_root=restored_root)
        assert summary["passed"] is False
        failures = [
            item
            for item in summary["results"]
            if item["status"] == "FAIL" and item["path"] == "provider_payloads"
        ]
        assert any(item["check"] == "tree_hash" for item in failures)

    def test_missing_optional_artifacts_do_not_block_recovery(
        self, tmp_path: Path
    ) -> None:
        """可选旧 artifact 缺失不阻断当前恢复, 但旧实验显式不可重放."""
        source_root = tmp_path / "state"
        backup_dir = tmp_path / "backup"
        restored_root = tmp_path / "restored"
        _seed_non_empty_root(source_root, with_artifacts=False)

        manifest = backup_workstation_state(
            data_root=source_root, backup_dir=backup_dir
        )
        artifacts_entry = next(
            entry
            for entry in manifest["entries"]
            if entry["path"] == "research/artifacts"
        )
        assert artifacts_entry["present"] is False

        restore_report = restore_workstation_state(
            backup_dir=backup_dir, data_root=restored_root
        )
        artifacts_restore = next(
            item
            for item in restore_report["restored"]
            if item["path"] == "research/artifacts"
        )
        assert artifacts_restore["restored"] is False
        assert "不可重放" in artifacts_restore["note"]

        summary = verify_workstation_state(data_root=restored_root)
        assert summary["passed"] is True
        # holdout 消费事实不能因旧 artifact 缺失被清零
        with sqlite3.connect(restored_root / "research" / "research.sqlite") as conn:
            assert conn.execute("SELECT COUNT(*) FROM holdout_claim").fetchone()[0] == 1

    def test_backup_refuses_existing_backup_dir(self, tmp_path: Path) -> None:
        source_root = tmp_path / "state"
        backup_dir = tmp_path / "backup"
        _seed_non_empty_root(source_root)
        backup_dir.mkdir(parents=True)
        with pytest.raises(RecipeError, match="already exists"):
            backup_workstation_state(data_root=source_root, backup_dir=backup_dir)

    def test_restore_refuses_non_empty_target_root(self, tmp_path: Path) -> None:
        source_root = tmp_path / "state"
        backup_dir = tmp_path / "backup"
        restored_root = tmp_path / "restored"
        _seed_non_empty_root(source_root)
        backup_workstation_state(data_root=source_root, backup_dir=backup_dir)
        restored_root.mkdir()
        (restored_root / "stale-file").write_bytes(b"x")
        with pytest.raises(RecipeError, match="must be empty"):
            restore_workstation_state(backup_dir=backup_dir, data_root=restored_root)


def test_cli_verify_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """CLI 入口: verify 失败时非零退出, 输出核对明细."""
    root = tmp_path / "state"
    _seed_non_empty_root(root)
    assert main(["verify", "--data-root", str(root)]) == 0

    (root / "agent" / "agent.sqlite").unlink()
    assert main(["verify", "--data-root", str(root)]) == 1
    captured = capsys.readouterr()
    assert "FAIL" in captured.out


@pytest.mark.parametrize(
    "damage",
    [
        "amount",
        "missing_entry",
        "duplicate",
        "traversal",
        "schema",
        "missing_file",
        "symlink",
    ],
)
def test_restore_preflight_rejects_damaged_backup_without_writing_target(
    tmp_path: Path, damage: str
) -> None:
    import orjson

    source, backup, target = (
        tmp_path / name for name in ("source", "backup", "target")
    )
    _seed_non_empty_root(source)
    manifest = backup_workstation_state(data_root=source, backup_dir=backup)
    database = backup / "trading/trading.sqlite"
    if damage == "amount":
        with sqlite3.connect(database) as conn:
            conn.execute("UPDATE account_journal_events SET amount = 1")
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    elif damage == "missing_entry":
        manifest["entries"] = manifest["entries"][1:]
    elif damage == "duplicate":
        manifest["entries"].append(manifest["entries"][0])
    elif damage == "traversal":
        manifest["entries"][0]["path"] = "../source/metadata/metadata.sqlite"
    elif damage == "schema":
        manifest["schema"] = "wrong"
    elif damage == "missing_file":
        database.unlink()
    else:
        database.unlink()
        database.symlink_to(source / "trading/trading.sqlite")
    (backup / "manifest.json").write_bytes(orjson.dumps(manifest))
    with pytest.raises(RecipeError):
        restore_workstation_state(backup_dir=backup, data_root=target)
    assert not target.exists()
    with sqlite3.connect(source / "trading/trading.sqlite") as conn:
        assert (
            conn.execute("SELECT amount FROM account_journal_events").fetchone()[0]
            == 10000
        )


def test_verify_detects_restored_business_fact_drift(tmp_path: Path) -> None:
    source, backup, target = (
        tmp_path / name for name in ("source", "backup", "target")
    )
    _seed_non_empty_root(source)
    backup_workstation_state(data_root=source, backup_dir=backup)
    restore_workstation_state(backup_dir=backup, data_root=target)
    for relative, query, expected in (
        (
            "trading/trading.sqlite",
            "SELECT event_id, amount FROM account_journal_events",
            ("evt-001", 10000.0),
        ),
        (
            "metadata/metadata.sqlite",
            "SELECT event_id, strategy_id FROM strategy_activation_event",
            ("evt-1", "strat-active"),
        ),
        (
            "metadata/metadata.sqlite",
            "SELECT dataset_id FROM data_catalog_entries",
            ("stock_daily",),
        ),
        (
            "research/research.sqlite",
            "SELECT * FROM holdout_claim",
            ("claim-1", "2026-10-01"),
        ),
        ("agent/agent.sqlite", "SELECT * FROM agent_sessions", ("sess-1", 1)),
    ):
        with sqlite3.connect(target / relative) as conn:
            assert conn.execute(query).fetchone() == expected
    with sqlite3.connect(target / "trading/trading.sqlite") as conn:
        conn.execute("UPDATE account_journal_events SET amount = 1")
    assert not verify_workstation_state(data_root=target)["passed"]


class TestDataLayerDrill:
    """#630 数据层分支：未初始化域＋provider payload 证据树."""

    @staticmethod
    def _seed_data_layer_root(root: Path, *, with_payloads: bool = True) -> None:
        """只有 catalog＋账本的数据根（research/agent 域从未初始化）."""
        for relative in ("metadata/metadata.sqlite", "trading/trading.sqlite"):
            statements = next(
                seeds for path, seeds in _REQUIRED_DB_SEEDS if path == relative
            )
            database = root / relative
            database.parent.mkdir(parents=True)
            with sqlite3.connect(database) as connection:
                for statement in statements:
                    connection.execute(statement)
        if with_payloads:
            payloads = root / "provider_payloads" / "tushare"
            payloads.mkdir(parents=True)
            (payloads / "raw.parquet").write_bytes(b"payload-bytes")

    def test_data_layer_drill_with_uninitialized_domains(self, tmp_path: Path) -> None:
        source_root = tmp_path / "state"
        backup_dir = tmp_path / "backup"
        restored_root = tmp_path / "restored"
        self._seed_data_layer_root(source_root)

        manifest = backup_workstation_state(
            data_root=source_root, backup_dir=backup_dir
        )
        by_path = {entry["path"]: entry for entry in manifest["entries"]}
        assert by_path["research/research.sqlite"]["present"] is False
        assert by_path["agent/agent.sqlite"]["present"] is False
        assert by_path["provider_payloads"]["present"] is True

        restore_report = restore_workstation_state(
            backup_dir=backup_dir, data_root=restored_root
        )
        notes = {item["path"]: item for item in restore_report["restored"]}
        assert notes["research/research.sqlite"]["restored"] is False
        assert "域未初始化" in notes["research/research.sqlite"]["note"]

        summary = verify_workstation_state(data_root=restored_root)
        statuses = {
            (item["check"], item["status"], item["path"]) for item in summary["results"]
        }
        assert summary["passed"] is True
        # 数据层业务身份核对（不只库能打开）
        for fact in (
            "数据目录条目",
            "摄取证据账本",
            "分区完成证据",
            "供应商快照证据",
            "证券身份",
            "交易日历",
        ):
            assert (
                f"fact:{fact}",
                "PASS",
                "metadata/metadata.sqlite",
            ) in statuses
        # 未初始化域是 WARN，不是 FAIL
        assert ("file_present", "WARN", "research/research.sqlite") in statuses
        assert ("file_present", "WARN", "agent/agent.sqlite") in statuses
        # 不可重拉 payload 证据树原样恢复
        assert (
            restored_root / "provider_payloads" / "tushare" / "raw.parquet"
        ).read_bytes() == b"payload-bytes"

    def test_required_database_missing_in_initialized_domain_fails(
        self, tmp_path: Path
    ) -> None:
        """域目录存在而库缺失＝必需对象缺失，备份明确失败."""
        source_root = tmp_path / "state"
        self._seed_data_layer_root(source_root)
        (source_root / "research").mkdir()
        with pytest.raises(RecipeError, match="required database missing"):
            backup_workstation_state(
                data_root=source_root, backup_dir=tmp_path / "backup"
            )

    def test_absent_payload_tree_explicitly_non_replayable(
        self, tmp_path: Path
    ) -> None:
        """payload 留存缺失不阻断恢复，但对账/审计锚显式不可重放."""
        source_root = tmp_path / "state"
        self._seed_data_layer_root(source_root, with_payloads=False)

        manifest = backup_workstation_state(
            data_root=source_root, backup_dir=tmp_path / "backup"
        )
        by_path = {entry["path"]: entry for entry in manifest["entries"]}
        assert by_path["provider_payloads"]["present"] is False

        restore_report = restore_workstation_state(
            backup_dir=tmp_path / "backup", data_root=tmp_path / "restored"
        )
        payload_restore = next(
            item
            for item in restore_report["restored"]
            if item["path"] == "provider_payloads"
        )
        assert payload_restore["restored"] is False
        assert "不可重放" in payload_restore["note"]
        assert "对账" in payload_restore["note"]

    def test_tampered_payload_backup_rejected_before_restore(
        self, tmp_path: Path
    ) -> None:
        source, backup, target = (
            tmp_path / name for name in ("source", "backup", "target")
        )
        self._seed_data_layer_root(source)
        backup_workstation_state(data_root=source, backup_dir=backup)
        (backup / "provider_payloads" / "tushare" / "raw.parquet").write_bytes(
            b"tampered"
        )
        with pytest.raises(RecipeError, match="identity mismatch"):
            restore_workstation_state(backup_dir=backup, data_root=target)
        assert not target.exists()

    def test_v1_manifest_rejected(self, tmp_path: Path) -> None:
        import orjson

        source, backup = tmp_path / "source", tmp_path / "backup"
        self._seed_data_layer_root(source)
        backup_workstation_state(data_root=source, backup_dir=backup)
        manifest_path = backup / "manifest.json"
        manifest = orjson.loads(manifest_path.read_bytes())
        manifest["schema"] = "ditto.workstation-backup-recipe.v1"
        manifest_path.write_bytes(orjson.dumps(manifest))
        with pytest.raises(RecipeError, match="unsupported"):
            restore_workstation_state(backup_dir=backup, data_root=tmp_path / "t")

    def test_manifest_declared_absent_but_backup_contains_it_fails(
        self, tmp_path: Path
    ) -> None:
        """present:false 标志与备份内容分歧 → 响亮失败（防清单翻转静默跳过）."""
        import orjson

        source, backup, target = (
            tmp_path / name for name in ("source", "backup", "target")
        )
        self._seed_data_layer_root(source)
        backup_workstation_state(data_root=source, backup_dir=backup)
        manifest_path = backup / "manifest.json"
        manifest = orjson.loads(manifest_path.read_bytes())
        entry = next(
            item
            for item in manifest["entries"]
            if item["path"] == "metadata/metadata.sqlite"
        )
        entry.clear()
        entry.update(
            {"kind": "database", "path": "metadata/metadata.sqlite", "present": False}
        )
        manifest_path.write_bytes(orjson.dumps(manifest))
        with pytest.raises(RecipeError, match="declares absent"):
            restore_workstation_state(backup_dir=backup, data_root=target)
        assert not target.exists()

    def test_manifest_present_tree_deleted_from_backup_fails(
        self, tmp_path: Path
    ) -> None:
        """present:true 证据树从备份目录丢失 → 必需对象缺失，不得冒充从未备份."""
        import shutil

        source, backup, target = (
            tmp_path / name for name in ("source", "backup", "target")
        )
        self._seed_data_layer_root(source)
        backup_workstation_state(data_root=source, backup_dir=backup)
        shutil.rmtree(backup / "provider_payloads")
        with pytest.raises(RecipeError, match="required backup missing"):
            restore_workstation_state(backup_dir=backup, data_root=target)
        assert not target.exists()

    def test_manifest_with_stripped_tree_entries_rejected(self, tmp_path: Path) -> None:
        """证据树条目被裁剪的 manifest 拒绝：恢复清单不得静默收窄."""
        import orjson

        source, backup = tmp_path / "source", tmp_path / "backup"
        self._seed_data_layer_root(source)
        backup_workstation_state(data_root=source, backup_dir=backup)
        manifest_path = backup / "manifest.json"
        manifest = orjson.loads(manifest_path.read_bytes())
        manifest["entries"] = [
            entry
            for entry in manifest["entries"]
            if entry.get("kind") != "evidence_tree"
        ]
        manifest_path.write_bytes(orjson.dumps(manifest))
        with pytest.raises(RecipeError, match="required manifest entry missing"):
            restore_workstation_state(backup_dir=backup, data_root=tmp_path / "t")

    def test_restore_all_uninitialized_backup_creates_root_cleanly(
        self, tmp_path: Path
    ) -> None:
        """全未初始化备份恢复到不存在的目标根：干净成功（WARN 语义）而非回溯."""
        source, backup, target = (
            tmp_path / name for name in ("source", "backup", "target")
        )
        source.mkdir()
        backup_workstation_state(data_root=source, backup_dir=backup)
        report = restore_workstation_state(backup_dir=backup, data_root=target)
        assert all(item["restored"] is False for item in report["restored"])
        assert (target / "restore-manifest.json").is_file()
        summary = verify_workstation_state(data_root=target)
        assert summary["passed"] is True


def test_canonical_publication_and_raw_observations_survive_restore(tmp_path):
    from ditto_data.catalog.source_observation import SourceObservationArchive
    from ditto_data.services.canonical_data import CanonicalDataService
    from packages.data.tests.integration.test_canonical_publication import (
        _dataset,
        _inputs,
    )

    source, backup, restored = (
        tmp_path / name for name in ("source", "backup", "restored")
    )
    _seed_non_empty_root(source)
    canonical = CanonicalDataService(source / "canonical")
    identity = canonical.publish({"stock_daily": _dataset()}, _inputs())
    observation = SourceObservationArchive(source / "source_observations").retain(
        api_name="daily",
        fields="ts_code,custom",
        parameters={"trade_date": "20260105"},
        data={
            "fields": ["ts_code", "custom"],
            "items": [["000001.SZ", "unmodified source"]],
        },
    )
    backup_workstation_state(data_root=source, backup_dir=backup)
    restore_workstation_state(backup_dir=backup, data_root=restored)
    recovered = CanonicalDataService(restored / "canonical")
    assert recovered.bind().version_id == identity
    assert recovered.read(recovered.bind(), "stock_daily").equals(
        _dataset().frame.lazy().collect()
    )
    assert SourceObservationArchive(restored / "source_observations").read(
        observation
    ) == SourceObservationArchive(source / "source_observations").read(observation)
    assert verify_workstation_state(data_root=restored)["passed"]
    part = recovered.bind().manifest.datasets["stock_daily"].files[0]
    (restored / "canonical" / "objects" / f"{part.sha256}.parquet").unlink()
    assert not verify_workstation_state(data_root=restored)["passed"]


def test_backup_preserves_revocation_and_excludes_active_publisher(tmp_path):
    from ditto_data.services.canonical_data import CanonicalDataService
    from packages.data.tests.integration.test_canonical_publication import (
        _dataset,
        _inputs,
    )

    source, backup, restored = (
        tmp_path / name for name in ("source", "backup", "restored")
    )
    canonical = CanonicalDataService(source / "canonical")
    identity = canonical.publish({"stock_daily": _dataset()}, _inputs())
    with (
        canonical.maintenance(),
        pytest.raises(RecipeError, match="already in progress"),
    ):
        backup_workstation_state(data_root=source, backup_dir=backup)
    assert not backup.exists()
    canonical.revoke(identity, "incorrect source")
    backup_workstation_state(data_root=source, backup_dir=backup)
    restore_workstation_state(backup_dir=backup, data_root=restored)
    recovered = CanonicalDataService(restored / "canonical")
    assert recovered.inspect_current() == {"market": identity}
    assert verify_workstation_state(data_root=restored)["passed"]
    with pytest.raises(ValueError, match="revoked"):
        recovered.bind()


@pytest.mark.parametrize("damage", ["current", "inflight"])
def test_backup_refuses_missing_publication_dependencies(tmp_path, damage):
    from ditto_data.services.canonical_data import CanonicalDataService
    from packages.data.tests.integration.test_canonical_publication import (
        _dataset,
        _inputs,
    )

    source, backup = tmp_path / "source", tmp_path / "backup"
    canonical = CanonicalDataService(source / "canonical")
    canonical.publish({"stock_daily": _dataset()}, _inputs())
    inflight = canonical.bind()
    canonical.publish({"stock_daily": _dataset(11)}, _inputs())
    if damage == "current":
        with sqlite3.connect(source / "canonical/catalog.sqlite") as connection:
            connection.execute("DELETE FROM current")
    else:
        part = inflight.manifest.datasets["stock_daily"].files[-1]
        (source / "canonical/objects" / f"{part.sha256}.parquet").unlink()
    with pytest.raises(RecipeError, match="not recoverable"):
        backup_workstation_state(data_root=source, backup_dir=backup)
    assert not backup.exists()


@pytest.mark.parametrize("damage", ["content", "record"])
def test_backup_refuses_missing_registered_source_observation(tmp_path, damage):
    from ditto_data.catalog.source_observation import SourceObservationArchive

    source, backup = tmp_path / "source", tmp_path / "backup"
    _seed_non_empty_root(source)
    archive = SourceObservationArchive(source / "source_observations")
    identity = archive.retain(
        api_name="daily",
        fields="ts_code,custom",
        parameters={"trade_date": "20260105"},
        data={"fields": ["ts_code", "custom"], "items": [["000001.SZ", "original"]]},
    )
    with sqlite3.connect(source / "metadata/metadata.sqlite") as connection:
        connection.execute(
            "CREATE TABLE provider_snapshot_raw_observations "
            + "(snapshot_id TEXT, observation_id TEXT, observed_at TEXT)"
        )
        connection.execute(
            "INSERT INTO provider_snapshot_raw_observations VALUES (?, ?, ?)",
            ("snap-1", identity, "2026-11-17T00:00:00+00:00"),
        )
    record, _ = archive.read(identity)
    missing = (
        archive.root / "objects" / f"{record['content_sha256']}.json"
        if damage == "content"
        else archive.root / "observations" / f"{identity}.json"
    )
    missing.unlink()
    with pytest.raises(RecipeError, match="not recoverable"):
        backup_workstation_state(data_root=source, backup_dir=backup)
    assert not backup.exists()


def test_orphan_preview_preserves_uninitialized_backup(tmp_path):
    from ditto_data.services.canonical_data import CanonicalDataService

    source = tmp_path / "source"
    source.mkdir()
    assert CanonicalDataService(source / "canonical").prune_orphans() == ()
    assert not (source / "canonical").exists()
    backup_workstation_state(data_root=source, backup_dir=tmp_path / "backup")


@pytest.mark.parametrize("empty", [False, True])
def test_backup_requires_current_provider_content_and_completion(tmp_path, empty):
    import polars as pl
    from ditto_data.catalog.contracts import DataAssetRef
    from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
    from ditto_data.catalog.source_snapshot import (
        ProviderSnapshot,
        ProviderSnapshotDraft,
        request_parameters_hash,
    )
    from ditto_data.catalog.source_snapshot_store import SQLiteProviderSnapshotStore
    from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
    from ditto_data.services.canonical_data import CanonicalDataService
    from ditto_platform.foundation import SQLiteClient, SQLitePool
    from packages.data.tests.integration.test_canonical_publication import (
        _dataset,
        _inputs,
    )

    source = tmp_path / "source"
    data = _dataset()
    inputs = _inputs()
    payload = FilesystemProviderPayloadStore(source).retain_payload(
        dataset_id="stock_daily", source="tushare", payload=data.frame.lazy().collect()
    )
    day = "2026-01-05"
    checksum = "empty:sha256:" + "a" * 64 if empty else payload.checksum
    ticker = "000001.SZ"
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="stock_daily",
            source="tushare",
            request_start=day,
            request_end=day,
            schema_version="v1",
            checksum=checksum,
            canonical_asset=DataAssetRef("stock_daily", "market"),
            request_parameters_hash=request_parameters_hash(
                "stock_daily", "tushare", day, day, ticker
            ),
            response_metadata=(
                ("snapshot_layer", "verified_empty_provider_observation"),
                ("source_ticker", ticker),
                ("canonical_checksum", checksum),
                ("canonical_row_count", "0"),
            )
            if empty
            else (),
            row_count=0 if empty else payload.row_count,
            payload_uri=None if empty else payload.uri,
            payload_retained=not empty,
            created_at=inputs.source_cutoff,
            schema_fingerprint=None if empty else payload.schema_fingerprint,
        )
    )
    database = source / "metadata" / "metadata.sqlite"
    database.parent.mkdir(parents=True)
    pool = SQLitePool(str(database))
    client = SQLiteClient(pool)
    try:
        SQLiteProviderSnapshotStore(client).append_snapshot(snapshot)
        SQLitePartitionLifecycleStore(client)
    finally:
        pool.close_all()
    sid = snapshot.snapshot_id
    data = replace(
        data, frame=data.frame.with_columns(pl.lit(sid).alias("source_snapshot_id"))
    )
    CanonicalDataService(source / "canonical").publish(
        {"stock_daily": data},
        inputs.model_copy(update={"source_observations": (sid,)}),
    )
    with pytest.raises(RecipeError, match="COMPLETE"):
        backup_workstation_state(data_root=source, backup_dir=tmp_path / "incomplete")
    with sqlite3.connect(database) as con:
        con.execute(
            "INSERT INTO ingestion_partition_checkpoints "
            "(chunk_id,dataset_id,source,request_start,request_end,status,payload_id,"
            "complete_evidence_id,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "test",
                "stock_daily",
                "tushare",
                day,
                day,
                "COMPLETE",
                f"payload:{checksum}:test:{sid}",
                sid,
                inputs.source_cutoff.isoformat(),
            ),
        )
    if empty:
        (source / payload.uri).unlink()
    backup_workstation_state(data_root=source, backup_dir=tmp_path / "complete")
    if not empty:
        (source / payload.uri).unlink()
        with pytest.raises(RecipeError, match="payload"):
            backup_workstation_state(data_root=source, backup_dir=tmp_path / "missing")


@pytest.mark.parametrize(
    "column", ["source_snapshot_id", "end_notice_sha256", "valuation_notice_sha256"]
)
def test_recovery_requires_the_issuer_original_named_by_the_publication(
    tmp_path, column
):
    import polars as pl
    from ditto_data.services.canonical_data import CanonicalDataService
    from packages.data.tests.integration.test_canonical_publication import (
        _dataset,
        _inputs,
    )

    source = tmp_path / "source"
    digest = "9" * 64
    sid = "cninfo:issuer-disclosure:sha256:" + digest
    inputs = _inputs()
    data = _dataset()
    value = sid if column == "source_snapshot_id" else digest
    if column == "source_snapshot_id":
        inputs = inputs.model_copy(update={"source_observations": (sid,)})
    data = replace(data, frame=data.frame.with_columns(pl.lit(value).alias(column)))
    CanonicalDataService(source / "canonical").publish(
        {"stock_execution": data}, inputs
    )
    with pytest.raises(RecipeError, match="notice missing"):
        backup_workstation_state(data_root=source, backup_dir=tmp_path / "backup")


@pytest.mark.parametrize("dataset", ["issuer_suspensions", "issuer_quote_conflicts"])
def test_recovery_requires_the_end_notice_from_a_physical_issuer_row(tmp_path, dataset):
    import polars as pl
    from ditto_data.services.canonical_data import CanonicalDataService
    from packages.data.tests.integration.test_canonical_publication import (
        _dataset,
        _inputs,
    )

    source = tmp_path / "source"
    digest = "98cf3b67a367d560085065829289bd06f7366b23da2dc3351d6727547afd15e0"
    data = _dataset()
    sid = "cninfo:issuer-disclosure:sha256:" + digest
    inputs = _inputs().model_copy(update={"source_observations": (sid,)})
    data = replace(
        data,
        frame=data.frame.with_columns(
            pl.lit(digest).alias("notice_sha256"),
            pl.lit(sid).alias("source_snapshot_id"),
        ),
    )
    CanonicalDataService(source / "canonical").publish({dataset: data}, inputs)
    with pytest.raises(RecipeError, match="boundary evidence missing"):
        backup_workstation_state(data_root=source, backup_dir=tmp_path / "backup")


def _publish_close_recovery_fixture(data_root, day, observed_at):
    from ditto_application.published_history import PublishedHistoryScope
    from ditto_data.services.canonical_data import (
        CanonicalDataService,
        CanonicalDataset,
        PublicationInputs,
    )

    canonical = CanonicalDataService(data_root / "canonical")
    versions = {}
    scopes: tuple[tuple[str, Literal["stock", "etf"], str], ...] = (
        ("csi_a_share", "stock", "adj_factor"),
        ("csi_etf_broad", "etf", "fund_adj"),
    )
    with travel(observed_at, tick=False), canonical.publication_batch():
        for instrument, (scope_key, asset, adjustment) in enumerate(scopes, start=1):
            scope = PublishedHistoryScope(
                asset_class=asset,
                source="tushare",
                start=day,
                end=day,
                execution_start=day,
                ticker_ids={},
                benchmark_ids={},
                members=(),
                sample_pool={},
                roster=[],
                membership_intervals=[],
                sources=[],
                status_coverage={},
                cash_dividends=(),
                share_conversions=(),
            )
            data = CanonicalDataset(
                pl.DataFrame(
                    {
                        "trade_date": [day],
                        "instrument_id": [instrument],
                        "knowledge_date": [day],
                        "source_snapshot_id": ["fixture"],
                    }
                ),
                "trade_date",
                ("instrument_id", "trade_date"),
            )
            versions[scope_key] = canonical.publish(
                dict.fromkeys(
                    ("calendar", f"{asset}_daily", f"{asset}_execution", adjustment),
                    data,
                ),
                PublicationInputs(
                    source_observations=("fixture",),
                    source_cutoff=observed_at,
                    mapping_hash="a" * 64,
                    rules_hash="b" * 64,
                    code_hash="c" * 64,
                    environment_hash="d" * 64,
                    limitations=(),
                    scope_key=scope_key,
                    context=scope.model_dump(mode="json"),
                ),
            )
        canonical.register_release(day, versions, {})
    return canonical, versions


def _close_evidence_fixture(data_root, day, at):
    root = data_root / "operations" / "close-session"
    store = close_session.CloseSessionEvidence(root)
    cutoff = at.replace(minute=45)
    late = cutoff + timedelta(hours=2)
    old_day = day - timedelta(days=1)
    canonical, versions = _publish_close_recovery_fixture(data_root, old_day, late)
    stock, etf = versions["csi_a_share"], versions["csi_etf_broad"]
    first = ClosePublicationReceipt(
        trade_date=old_day,
        checked_at=at,
        status="waiting",
        factor_status="not_configured",
    )
    store.record_cutoff(first, cutoff, cutoff, ("stock_daily",))
    published = first.model_copy(
        update={
            "status": "published",
            "checked_at": late,
            "published_at": late,
            "etf_published_at": late,
            "data_version_id": stock,
            "etf_data_version_id": etf,
        }
    )
    blocked = published.model_copy(
        update={
            "status": "blocked",
            "invalidated_at": late + timedelta(minutes=5),
            "scope_issues": {"csi_etf_broad": "VERSION_UNAVAILABLE"},
        }
    )
    store.archive_publication(published)
    store.archive_publication(blocked)
    store.write(
        published.model_copy(update={"recovered_at": late + timedelta(minutes=10)})
    )
    store.record_cutoff(
        published,
        late + timedelta(hours=2),
        late + timedelta(hours=2),
        (),
        first_verified_at=late,
    )
    store.write(first.model_copy(update={"trade_date": day}))
    bad = old_day - timedelta(days=1)
    (root / f"{bad}.json").write_bytes(b'{"trade_date":')
    witnesses = root / "verified-publications"
    witnesses.mkdir()
    for scope, version in versions.items():
        (witnesses / f"{version}.json").write_text(
            CloseReleaseVerification(
                data_version_id=version,
                scope_key=scope,
                trade_date=old_day,
                verified_at=late,
                objects=canonical.verify_objects(canonical.bind(version)),
            ).model_dump_json()
        )
    payload = BytesIO()
    pl.DataFrame(
        {
            "thscode": ["600001.SH"],
            "ex_date_ms": [date_to_ms(old_day)],
            "currency": ["CNY"],
            "dividend_per_share": [0.25],
            "per_share_bonus": [0.0],
            "allotment_ratio": [0.0],
            "allotment_price": [0.0],
        }
    ).write_parquet(payload)
    raw = payload.getvalue()
    digest = sha256(raw).hexdigest()
    retained = data_root / RETAINED_ADJUSTMENTS_PATH / f"{digest}.parquet"
    retained.parent.mkdir(parents=True)
    retained.write_bytes(raw)
    adjustment = root / "adjustments" / old_day.isoformat() / "observation.json"
    adjustment.parent.mkdir(parents=True)
    adjustment.write_text(
        CloseAdjustmentReceipt(
            trade_date=old_day,
            status="consistent",
            rule_version="fixture",
            primary_window_start=old_day - timedelta(days=30),
            primary_cutoff=late,
            fuyao_sha256=digest,
            fuyao_observed_at=late,
            completed_at=late,
        ).model_dump_json()
    )
    return root, bad, old_day


def _assert_restored_close_queue(monkeypatch, time_machine, root, bad, pending, start):
    from ditto_data.services.canonical_data import CanonicalDataService

    target = pending + timedelta(days=3)
    container = Mock()
    canonical = CanonicalDataService(root.parents[1] / "canonical")
    container.get.side_effect = lambda cls: (
        canonical if cls is CanonicalDataService else Mock()
    )
    monkeypatch.setattr(close_session, "make_app_container", lambda: container)
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: root)
    monkeypatch.setattr(close_session, "resolve_previous_close", lambda *_: target)
    monkeypatch.setattr(
        close_session, "repair_missing_close_inputs", Mock(return_value=False)
    )
    monkeypatch.setattr(close_session, "_notify", Mock())
    historical = pending - timedelta(days=1)
    monkeypatch.setattr(
        close_session,
        "publish_close_history",
        Mock(side_effect=AssertionError("need source evidence")),
    )
    monkeypatch.setattr(
        close_session,
        "latest_close_release",
        lambda version=None, **_: (version or "a" * 64, historical),
    )
    verifier = Mock()
    verifier.verify.side_effect = lambda trade_date, **_: EodReadinessReport(
        trade_date,
        "open",
        datetime.now(UTC),
        (EodDatasetReadiness("stock_daily", reason="TARGET_ROWS_MISSING"),),
        (),
    )
    monkeypatch.setattr(
        close_session, "build_eod_readiness_verifier", lambda _: verifier
    )

    def resume():
        return close_session.resume_close_sessions(
            (target + timedelta(days=1)).isoformat(),
            max_attempts=1,
            required_start=min(bad, pending),
        )

    def morning():
        return close_session.run_close_deadline(
            (target + timedelta(days=1)).isoformat(), morning=True
        )

    time_machine.move_to(start - timedelta(hours=5, minutes=30), tick=False)
    repair = resume()
    time_machine.move_to(start, tick=False)
    cutoff = morning()
    for outcomes in (repair, cutoff):
        observed = {item["trade_date"]: item for item in outcomes}
        assert observed[bad.isoformat()]["status"] == "blocked"
        reason = observed[bad.isoformat()]["reason"]
        assert isinstance(reason, str)
        assert "CLOSE_EVIDENCE_INVALID" in reason
        assert f"{bad}.json" in reason
        assert {pending.isoformat(), target.isoformat()} <= observed.keys()
    store = close_session.CloseSessionEvidence(root)
    assert store.read_cutoffs(target)[0].publication.trade_date == target
    evidence = root / "recovery-errors" / f"{bad}.json"
    original = evidence.read_bytes()
    assert resume()[0]["trade_date"] == target.isoformat()
    assert evidence.read_bytes() == original
    store.write(
        ClosePublicationReceipt(
            trade_date=bad,
            checked_at=start,
            status="skipped",
            factor_status="not_configured",
        )
    )
    assert bad.isoformat() in {item["trade_date"] for item in morning()}
    assert orjson.loads(evidence.read_bytes())["recovered_at"] is not None
    assert bad not in store.open_days(target)


def test_close_evidence_and_recovery_queue_survive_restore(
    tmp_path, monkeypatch, time_machine
):
    source, backup, restored = (
        tmp_path / name for name in ("source", "backup", "restored")
    )
    day = date(2026, 11, 20)
    at = datetime(2026, 11, 19, 14, 10, tzinfo=UTC)
    root, bad, old_day = _close_evidence_fixture(source, day, at)
    manifest = backup_workstation_state(data_root=source, backup_dir=backup)
    entry = next(
        item
        for item in manifest["entries"]
        if item["path"] == "operations/close-session"
    )
    before = inspect_payload_tree(root)
    assert before.file_count == entry["file_count"] == 10
    restore_workstation_state(backup_dir=backup, data_root=restored)
    verified = verify_workstation_state(data_root=restored)
    assert verified["passed"]
    reference = next(
        row for row in verified["results"] if row["check"] == "retained_references"
    )
    assert reference["status"] == "WARN"
    assert reference["canonical_versions"] == 2
    assert reference["unavailable_current_witnesses"] == []
    assert reference["unreadable_receipts"] == [f"{bad}.json"]
    recovered = restored / "operations/close-session"
    assert inspect_payload_tree(recovered).root_sha256 == before.root_sha256
    reader = close_session.CloseSessionEvidence(recovered)
    assert [rec.status for rec in reader.read_cutoffs(old_day)] == [
        "open_at_check",
        "ready_by_deadline",
    ]
    recovered_publication = reader.read(old_day)
    assert recovered_publication is not None
    assert recovered_publication.recovered_at is not None
    from ditto_data.services.canonical_data import CanonicalDataService

    registrations = CanonicalDataService(restored / "canonical").release_registrations(
        old_day
    )
    assert {
        scope: (entry.version_id, entry.registered_at)
        for scope, entry in registrations.items()
    } == {
        "csi_a_share": (
            recovered_publication.data_version_id,
            recovered_publication.published_at,
        ),
        "csi_etf_broad": (
            recovered_publication.etf_data_version_id,
            recovered_publication.etf_published_at,
        ),
    }
    (adjustment,) = reader.adjustments(old_day)
    assert adjustment.fuyao_sha256 is not None
    assert read_retained_adjustment_events(restored, adjustment.fuyao_sha256, old_day)[
        "dividend_per_share"
    ].to_list() == [0.25]
    assert {rec.status for rec in reader.publications(old_day)} == {
        "published",
        "blocked",
    }
    _assert_restored_close_queue(
        monkeypatch,
        time_machine,
        recovered,
        bad,
        day,
        datetime(2026, 11, 23, 23, 30, tzinfo=UTC),
    )
    raw = next((source / "fuyao/dumps/adjustment-factors/retained").glob("*.parquet"))
    raw.unlink()
    with pytest.raises(RecipeError, match="close Fuyao original missing"):
        backup_workstation_state(data_root=source, backup_dir=tmp_path / "incomplete")
    (backup / "operations/close-session" / f"{old_day}.json").unlink()
    with pytest.raises(RecipeError, match="backup identity mismatch"):
        restore_workstation_state(backup_dir=backup, data_root=tmp_path / "refuse")


def test_legacy_backup_declares_missing_close_evidence(tmp_path):
    source, backup, restored = (
        tmp_path / name for name in ("source", "backup", "restored")
    )
    source.mkdir()
    manifest = backup_workstation_state(data_root=source, backup_dir=backup)
    manifest["schema"] = "ditto.workstation-backup-recipe.v3"
    manifest["entries"] = [
        entry
        for entry in manifest["entries"]
        if entry["path"]
        not in {"operations/close-session", "fuyao/dumps/adjustment-factors/retained"}
    ]
    (backup / "manifest.json").write_bytes(orjson.dumps(manifest))
    report = restore_workstation_state(backup_dir=backup, data_root=restored)
    row = next(
        item
        for item in report["restored"]
        if item["path"] == "operations/close-session"
    )
    assert row["restored"] is False
    assert "v3" in row["note"]
    verify = verify_workstation_state(data_root=restored)
    assert verify["passed"]
    assert any(
        item["path"] == row["path"] and item["status"] == "WARN"
        for item in verify["results"]
    )


def test_backup_refuses_close_claim_with_unregistered_canonical_archive(tmp_path):
    source = tmp_path / "state"
    store = close_session.CloseSessionEvidence(source / "operations/close-session")
    day = date(2026, 11, 19)
    at = datetime(2026, 11, 19, 14, 10, tzinfo=UTC)
    store.archive_publication(
        ClosePublicationReceipt(
            trade_date=day,
            status="published",
            checked_at=at,
            published_at=at,
            data_version_id="a" * 64,
        )
    )
    with pytest.raises(RecipeError, match=r"canonical version .*not registered"):
        backup_workstation_state(data_root=source, backup_dir=tmp_path / "backup")
    (archived,) = (store.root / "publications" / day.isoformat()).glob("*.json")
    archived.write_bytes(b'{"trade_date":')
    backup = tmp_path / "backup"
    restored = tmp_path / "restored"
    backup_workstation_state(data_root=source, backup_dir=backup)
    restore_workstation_state(backup_dir=backup, data_root=restored)
    missing = archived.relative_to(store.root).as_posix()
    report = verify_workstation_state(data_root=restored)
    assert report["passed"]
    assert any(
        row["status"] == "WARN" and row.get("unreadable_receipts") == [missing]
        for row in report["results"]
    )
    recovered = close_session.CloseSessionEvidence(
        restored / "operations/close-session"
    )
    assert recovered.open_days(day) == (day,)
    diagnostic = recovered.root / "recovery-errors" / f"{day}.json"
    assert missing in orjson.loads(diagnostic.read_bytes())["reason"]


def test_backup_reports_missing_current_close_witness_even_with_historical_copy(
    tmp_path,
):
    source = tmp_path / "source"
    backup = tmp_path / "backup"
    restored = tmp_path / "restored"
    day = date(2026, 11, 20)
    at = datetime(2026, 11, 19, 14, 10, tzinfo=UTC)
    root, _, old_day = _close_evidence_fixture(source, day, at)
    receipt = close_session.CloseSessionEvidence(root).read(old_day)
    assert receipt is not None
    version = receipt.etf_data_version_id
    path = root / "verified-publications" / f"{version}.json"
    previous = path.parent / "first" / path.name
    previous.parent.mkdir()
    path.rename(previous)

    saved = backup_workstation_state(data_root=source, backup_dir=backup)
    restore = restore_workstation_state(backup_dir=backup, data_root=restored)
    assert (
        restored / "operations/close-session" / previous.relative_to(root)
    ).is_file()
    verify = verify_workstation_state(data_root=restored)
    entry = next(
        row for row in verify["results"] if row["check"] == "retained_references"
    )
    assert entry["status"] == "WARN"
    (unavailable,) = entry["unavailable_current_witnesses"]
    assert unavailable["trade_date"] == old_day.isoformat()
    assert unavailable["scope_key"] == "csi_etf_broad"
    assert unavailable["data_version_id"] == version
    assert "missing" in unavailable["reason"]
    assert saved["close_evidence"]["unavailable_current_witnesses"] == [unavailable]
    assert restore["close_evidence"]["unavailable_current_witnesses"] == [unavailable]


def test_backup_checks_fuyao_original_referenced_only_by_deadline(tmp_path):
    source = tmp_path / "source"
    root, _, day = _close_evidence_fixture(
        source, date(2026, 11, 20), datetime(2026, 11, 19, 14, 10, tzinfo=UTC)
    )
    (adjustment_path,) = (root / "adjustments" / day.isoformat()).glob("*.json")
    adjustment = CloseAdjustmentReceipt.model_validate_json(
        adjustment_path.read_bytes()
    )
    checkpoint_path = sorted((root / "deadlines" / day.isoformat()).glob("*.json"))[-1]
    checkpoint = orjson.loads(checkpoint_path.read_bytes())
    checkpoint["adjustment_reconciliation"] = adjustment.model_dump(mode="json")
    checkpoint_path.write_bytes(orjson.dumps(checkpoint))
    adjustment_path.unlink()
    (original,) = (source / RETAINED_ADJUSTMENTS_PATH).glob("*.parquet")
    original.unlink()

    with pytest.raises(RecipeError, match="close Fuyao original missing"):
        backup_workstation_state(data_root=source, backup_dir=tmp_path / "backup")


def test_backup_recovers_exact_fuyao_input_under_publication_cutoff(tmp_path):
    from ditto_data.services.canonical_data import CanonicalDataService
    from packages.data.tests.integration.test_canonical_publication import (
        _dataset,
        _inputs,
    )

    source, backup, restored = (
        tmp_path / name for name in ("source", "backup", "restored")
    )
    root, _, day = _close_evidence_fixture(
        source, date(2026, 11, 20), datetime(2026, 11, 19, 14, 10, tzinfo=UTC)
    )
    (path,) = (root / "adjustments" / day.isoformat()).glob("*.json")
    receipt = CloseAdjustmentReceipt.model_validate_json(path.read_bytes())
    digest = receipt.fuyao_sha256
    identity = f"snapshot:fuyao:adjustment_events:sha256:{digest}"
    canonical = CanonicalDataService(source / "canonical")
    inputs = _inputs().model_copy(
        update={
            "source_observations": (identity,),
            "source_cutoff": receipt.completed_at,
        }
    )
    dataset = _dataset()
    dataset = replace(
        dataset,
        frame=dataset.frame.with_columns(pl.lit(identity).alias("source_snapshot_id")),
    )
    canonical.publish({"reconstructed_paid_rights": dataset}, inputs)

    backup_workstation_state(data_root=source, backup_dir=backup)
    source.rename(tmp_path / "offline")
    restore_workstation_state(backup_dir=backup, data_root=restored)
    assert verify_workstation_state(data_root=restored)["passed"]

    path = restored / path.relative_to(source)
    path.write_text(
        receipt.model_copy(
            update={"completed_at": receipt.completed_at + timedelta(seconds=1)}
        ).model_dump_json()
    )
    with pytest.raises(RecipeError, match=r"Fuyao.*cutoff"):
        backup_workstation_state(data_root=restored, backup_dir=tmp_path / "invalid")


def _install_backtest_report_and_exit(
    root: Path,
    request_hash: str,
    terminal_status: ReportTerminalStatus = "completed",
    *,
    request_json: str | None = None,
) -> None:
    """Interrupt an actual completed file install immediately before SQLite indexing."""
    if request_json is None:
        request_json = '{"data_version_id":"' + "a" * 64 + '"}'
    report = build_report(
        ExecutionAuditCollector(), "restored-report", initial_cash=1_000
    )
    report = replace(
        report,
        period=("2026-01-05", "2026-01-06"),
        final_nav=1_100,
        nav_series=(("2026-01-05", 1_000), ("2026-01-06", 1_100)),
        trade_log=(
            TradeRecord(
                trade_id="trade-1",
                instrument_id=InstrumentId(1),
                direction=OrderSide.BUY,
                entry_date="2026-01-05",
                exit_date="2026-01-06",
                entry_price=10.0,
                exit_price=11.0,
                quantity=100,
                gross_pnl=100.0,
                fees=0.0,
                net_pnl=100.0,
                holding_days=1,
                return_pct=10.0,
                entry_order_ids=("buy",),
                exit_order_ids=("sell",),
            ),
        ),
        aggregated_trade_stats=replace(report.aggregated_trade_stats, total_trades=1),
    )
    artifacts = Mock()
    artifacts.save_artifact.side_effect = lambda _: os._exit(73)
    persist_artifact(
        ArtifactPersistContext(
            run_id=report.run_id,
            report=report,
            request_hash=request_hash,
            run_config_hash=sha256(request_json.encode()).hexdigest(),
            terminal_status=terminal_status,
            terminal_error="held valuation unavailable"
            if terminal_status == "failed"
            else "",
        ),
        ArtifactPersistConfig(
            strategy_id="restored-strategy",
            strategy_version="1",
            initial_cash=1_000,
            rebalance_freq="daily",
            artifact_service=artifacts,
            write_fn=write_backtest_artifacts,
            base_spec_hash="b" * 64,
            spec_hash="b" * 64,
            parameter_hash=canonical_parameter_hash(()),
            effective_parameters=(),
            research_snapshot_id=None,
            research_snapshot_manifest_hash=None,
            data_catalog_identities=("canonical:" + "a" * 64,),
            evidence_layout=ArtifactFileLayout(root / "strategy-artifacts"),
        ),
    )


def test_backtest_report_recovers_at_job_retry_then_reads_after_root_is_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "original"
    restored = tmp_path / "restored"
    _seed_non_empty_root(root)
    layout = ArtifactFileLayout(root / "strategy-artifacts")
    run_id = "restored-report"
    request = jobs.BacktestFlowRequest(
        run_id=run_id,
        strategy_id="restored-strategy",
        strategy_version=1,
        start_date="2026-01-05",
        end_date="2026-01-06",
        initial_cash=1000.0,
        data_version_id="a" * 64,
    )
    digest = sha256(
        orjson.dumps(asdict(request), option=orjson.OPT_SORT_KEYS)
    ).hexdigest()

    monkeypatch.setenv("DITTO_GIT_SHA", "a" * 40)
    saved_request = orjson.dumps(
        asdict(request) | {"workbench_code_version": "a" * 40}
    ).decode()
    original_pool = SQLitePool(str(root / "metadata/metadata.sqlite"))
    try:
        run_writer = SQLiteStrategyRunWriter(original_pool)
        run_writer.init_schema()
        run_service = StrategyRunLifecycleStore(
            SQLiteStrategyRunReader(original_pool), run_writer
        )
        run_service.create_run(
            run_id,
            request.strategy_id,
            "1",
            mode="backtest",
            config_json=saved_request,
        )
        assert run_service.mark_running(run_id)
        writer = SQLiteStrategyArtifactWriter(original_pool)
        writer.init_schema()
    finally:
        original_pool.close()

    worker = multiprocessing.get_context("spawn").Process(
        target=_install_backtest_report_and_exit,
        args=(root, digest),
        kwargs={"request_json": saved_request},
    )
    worker.start()
    worker.join(timeout=60)
    if worker.is_alive():
        worker.kill()
        worker.join()
        pytest.fail("interrupted report worker did not exit")
    assert worker.exitcode == 73
    installed = layout.report_dir(run_id)
    original_bytes = {path.name: path.read_bytes() for path in installed.iterdir()}
    creation_time = orjson.loads(original_bytes[".completion.json"])["created_at"]
    recovered = _recover_and_seed_backtest_history(root, request, monkeypatch)
    assert recovered.created_at == creation_time
    assert {
        path.name: path.read_bytes() for path in installed.iterdir()
    } == original_bytes

    backup = tmp_path / "backup"
    backup_workstation_state(data_root=root, backup_dir=backup)
    restore_workstation_state(data_root=restored, backup_dir=backup)
    root.rename(tmp_path / "offline")
    assert not root.exists()
    verification = verify_workstation_state(data_root=restored)
    assert verification["passed"]
    assert any(
        row.get("run_id") == run_id
        and row["check"] == "backtest_report_bindings"
        and row["status"] == "PASS"
        for row in verification["results"]
    )

    _assert_restored_backtest_product_readback(restored, run_id)


def _recover_and_seed_backtest_history(
    root: Path,
    request: jobs.BacktestFlowRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> StrategyArtifactRecord:
    run_id = request.run_id
    layout = ArtifactFileLayout(root / "strategy-artifacts")
    restarted_pool = SQLitePool(str(root / "metadata/metadata.sqlite"))
    try:
        run_writer = SQLiteStrategyRunWriter(restarted_pool)
        runs = StrategyRunLifecycleStore(
            SQLiteStrategyRunReader(restarted_pool), run_writer
        )
        reader = SQLiteStrategyArtifactReader(restarted_pool)
        artifacts = StrategyArtifactService(
            reader, SQLiteStrategyArtifactWriter(restarted_pool)
        )
        assert artifacts.get_artifact(f"artifact-{run_id}") is None
        facade = Mock()

        @contextmanager
        def bundle():
            yield StrategyBundle(
                strategy_facade=facade,
                run_service=runs,
                run_writer=run_writer,
                workbench_lock_root=root / "locks",
                recover_report=partial(
                    recover_backtest_report, layout, artifacts, runs
                ),
            )

        monkeypatch.setattr(jobs, "create_strategy_bundle", bundle)
        run_job = getattr(jobs.run_backtest_flow, "fn", jobs.run_backtest_flow)
        with pytest.raises(AppProcessError, match="Conflicting backtest report"):
            run_job(replace(request, initial_cash=2_000))
        assert runs.mark_failed(run_id, REPORT_WRITE_FAILURE)
        monkeypatch.setattr(
            jobs,
            "unfinished_workbench_backtests",
            lambda: run_writer.unfinished_workbench_backtests(REPORT_WRITE_FAILURE),
        )
        jobs.recover_workbench_backtests()
        recovered_run = runs.get_run(run_id)
        assert recovered_run is not None
        assert recovered_run.status == "completed"
        assert run_writer.unfinished_workbench_backtests(REPORT_WRITE_FAILURE) == ()
        # A Prefect duplicate must also reuse the exact report and totals.
        restored_run = run_job(request)
        assert restored_run["status"] == "completed"
        assert restored_run["total_return"] == pytest.approx(0.1)
        facade.run_backtest_from_catalog.assert_not_called()
        record = artifacts.get_artifact(f"artifact-{run_id}")
        assert record is not None
        assert reader.list_for_runs((run_id,), ArtifactKind.BACKTEST_REPORT) == [record]

        directory = layout.artifact_dir(run_id, "daily_participation")
        evidence = save_participation_file(
            directory,
            pl.DataFrame(
                {
                    "instrument_id": [1],
                    "trade_date": ["2026-01-05"],
                    "status": ["eligible"],
                }
            ),
        )
        artifacts.save_artifact(
            StrategyArtifactRecord(
                artifact_id=f"{run_id}:daily_participation",
                strategy_id=request.strategy_id,
                run_id=run_id,
                artifact_type=ArtifactKind.DAILY_PARTICIPATION,
                file_path=str(directory.relative_to(layout.root)),
                metadata={"evidence_files": {"participation": evidence}},
            )
        )

        for index in range(40):
            other = f"historical-{index:02}"
            runs.create_run(other, request.strategy_id, "1", mode="backtest")
            assert runs.mark_running(other)
            assert runs.mark_completed(other)
            if index < 39:
                artifacts.save_artifact(
                    StrategyArtifactRecord(
                        artifact_id=f"artifact-{other}",
                        strategy_id=request.strategy_id,
                        run_id=other,
                        artifact_type=ArtifactKind.BACKTEST_REPORT,
                        file_path=f"/unavailable/{other}",
                    )
                )
        return record
    finally:
        restarted_pool.close()


def _assert_restored_backtest_product_readback(restored: Path, run_id: str) -> None:
    restored_pool = SQLitePool(str(restored / "metadata/metadata.sqlite"))
    try:
        restored_layout = ArtifactFileLayout(restored / "strategy-artifacts")
        restored_artifacts = StrategyArtifactService(
            SQLiteStrategyArtifactReader(restored_pool),
            SQLiteStrategyArtifactWriter(restored_pool),
        )
        trades = BacktestTradeQueryFacade(restored_artifacts, restored_layout)
        facade = BacktestQueryFacade(
            trades,
            RunReadModel(
                StrategyRunLifecycleStore(
                    SQLiteStrategyRunReader(restored_pool),
                    SQLiteStrategyRunWriter(restored_pool),
                )
            ),
            ExecutionAuditService(restored_pool),
            restored_artifacts,
            BacktestArtifactReader(),
            evidence=BacktestQueryEvidence(artifacts=restored_layout),
        )
        saved = facade.get_report(run_id)
        assert saved is not None
        assert saved["final_nav"] == 1_100
        assert saved["strategy_promotion"]["data_catalog_identities"] == [
            "canonical:" + "a" * 64
        ]
        assert facade.get_nav_series(run_id) == [
            {"trade_date": "2026-01-05", "nav": 1_000},
            {"trade_date": "2026-01-06", "nav": 1_100},
        ]
        assert [
            (trade.instrument_id, trade.pnl)
            for trade in facade.get_trades(run_id=run_id)
        ] == [(1, 100)]
        assert (summary := facade.get_run(run_id)) is not None
        assert summary.report_state == "available"
        request = facade.get_request(run_id)
        assert request is not None
        participation = request["participation_summary"]
        assert isinstance(participation, dict)
        assert participation["rows"] == 1
        identity = participation["identity"]
        assert isinstance(identity, str)
        assert facade.get_participation(run_id, identity=identity) == {
            "identity": identity,
            "total": 1,
            "offset": 0,
            "items": [
                {"instrument_id": 1, "trade_date": "2026-01-05", "status": "eligible"}
            ],
        }
        sql: list[str] = []
        restored_pool.get_connection().set_trace_callback(sql.append)
        page = facade.list_runs(limit=2)
        artifact_reads = [
            statement for statement in sql if "FROM strategy_artifact" in statement
        ]
        assert len(page) == 2
        assert len(artifact_reads) == 1
        assert all(f'"{row.run_id}"' in artifact_reads[0] for row in page)
        assert "historical-00" not in artifact_reads[0] or any(
            row.run_id == "historical-00" for row in page
        )
        assert any(row.report_state == "missing" for row in page)
    finally:
        restored_pool.close()


@pytest.mark.parametrize("status", ["cancelled", "failed"])
def test_restart_registers_diagnostics_without_completing_the_run(
    tmp_path: Path,
    status: ReportTerminalStatus,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = jobs.BacktestFlowRequest(
        run_id="restored-report",
        strategy_id="restored-strategy",
        strategy_version=1,
        start_date="2026-01-05",
        end_date="2026-01-06",
        initial_cash=1000,
        data_version_id="a" * 64,
    )
    digest = sha256(
        orjson.dumps(asdict(request), option=orjson.OPT_SORT_KEYS)
    ).hexdigest()
    worker = multiprocessing.get_context("spawn").Process(
        target=_install_backtest_report_and_exit, args=(tmp_path, digest, status)
    )
    worker.start()
    worker.join(timeout=60)
    if worker.is_alive():
        worker.kill()
        worker.join()
        pytest.fail("interrupted report worker did not exit")
    assert worker.exitcode == 73
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        writer = SQLiteStrategyRunWriter(pool)
        writer.init_schema()
        runs = StrategyRunLifecycleStore(SQLiteStrategyRunReader(pool), writer)
        runs.create_run(
            "restored-report",
            "restored-strategy",
            "1",
            mode="backtest",
            config_json='{"data_version_id":"' + "a" * 64 + '"}',
        )
        assert runs.mark_running("restored-report")
        artifact_writer = SQLiteStrategyArtifactWriter(pool)
        artifact_writer.init_schema()
        artifacts = StrategyArtifactService(
            SQLiteStrategyArtifactReader(pool), artifact_writer
        )
        layout = ArtifactFileLayout(tmp_path / "strategy-artifacts")

        @contextmanager
        def bundle():
            yield StrategyBundle(
                strategy_facade=Mock(),
                run_service=runs,
                run_writer=writer,
                recover_report=partial(
                    recover_backtest_report, layout, artifacts, runs
                ),
            )

        monkeypatch.setattr(jobs, "create_strategy_bundle", bundle)
        for _ in range(2):
            if status == "failed":
                with pytest.raises(AppProcessError, match="held valuation unavailable"):
                    jobs.run_backtest_flow.fn(request)
            else:
                assert jobs.run_backtest_flow.fn(request)["status"] == status
        run = runs.get_run("restored-report")
        assert run is not None
        assert run.status == status
        assert run.error_message == (
            "held valuation unavailable" if status == "failed" else ""
        )
        assert artifacts.get_artifact("artifact-restored-report") is not None
    finally:
        pool.close()
