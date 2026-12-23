"""CLI 运维命令组 - 数据集状态与质量检查."""

from __future__ import annotations

import datetime
import os
from contextlib import nullcontext
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl
import typer
from ditto_application.commands.quality_reconciliation import (
    ReconcileSourcesCommand,
    ReconcileSourcesHandler,
)
from ditto_application.config import get_all_datasets
from ditto_application.config.backup_spec import ditto_backup_layout
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
)
from ditto_application.processes.ingestion.wave_facade import (
    LakeSchemaMigrationAppError,
    dry_run_lake_schema_migration_app,
    execute_lake_schema_migration_app,
)
from ditto_application.processes.maintenance.data_architecture_migration import (
    DataArchitectureMigrationError,
    WorkstationMigrationHooks,
    dry_run_data_architecture_migration,
    execute_data_architecture_migration,
)
from ditto_application.processes.maintenance.macos_deploy import (
    MacOSDeployError,
    MacOSDeployTarget,
    execute_macos_cutover,
    execute_macos_rollback,
    run_macos_deploy_precheck,
)
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
)
from ditto_application.processes.quality.coverage_audit import (
    PriceCoverageAuditRequest,
    PriceCoverageAuditService,
    dataset_asset_class,
)
from ditto_application.processes.quality.patrol import QualityPatrolService
from ditto_application.queries.backtest import BacktestHistoricalCoverageQuery
from ditto_application.queries.ingestion_status import (
    DatasetMaturitySummary,
    IngestionStatusQueryFacade,
    summarize_status_by_maturity,
)
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.publication_verification import (
    publications_ready,
)
from ditto_application.queries.publication_verification import (
    verify_publications as check_publications,
)
from ditto_application.queries.strategy import StrategyQueryFacade
from ditto_kernel.exceptions import DittoError
from ditto_platform.foundation import get_environment
from ditto_platform.foundation.storage.sqlite_backup import (
    SQLiteBackupError,
    backup_database,
    inspect_database,
    restore_database,
)
from ditto_platform.foundation.storage.workstation_backup import (
    BackupProfile,
    WorkstationBackupError,
    WorkstationBackupPolicy,
    WorkstationBackupService,
    WorkstationBackupSpaceError,
    WorkstationDbName,
    WorkstationRestoreLockError,
)
from ditto_platform.services import AlertManager, NotificationLevel

from ditto_apps.cli.utils.output import output_json_dict, output_json_dicts
from ditto_apps.cli.utils.validation import shanghai_today
from ditto_apps.config import load_runtime_paths
from ditto_apps.config.runtime import override_state_root
from ditto_apps.registry.container import Container, make_app_container
from ditto_apps.registry.infra.config import (
    load_data_store_settings,
    resolve_workstation_sqlite_override_from_env,
)
from ditto_apps.registry.storage_migration_v2 import (
    StorageMigrationError,
    StorageMigrationLockError,
    StorageMigrationTargetExistsError,
    dry_run_storage_migration_v2,
    execute_storage_migration_v2,
    migrate_workstation_db_to_v7,
    record_workstation_maintenance_marker_on_path,
)

app = typer.Typer(help="运维命令")

# 从 Dataset StrEnum 派生, 保证单一事实来源(自动包含 index_weight)
_KNOWN_DATASETS = [dataset.value for dataset in get_all_datasets()]

# 核心数据集 (dq 默认检查范围), 从 Dataset 枚举派生避免硬编码
_CORE_DATASET_NAMES = {"etf_daily", "stock_daily", "index_daily", "adj_factor"}
_CORE_DATASETS = [
    dataset.value
    for dataset in get_all_datasets()
    if dataset.value in _CORE_DATASET_NAMES
]

# 表格列宽
_COL_DATASET = 24
_COL_DATE = 14
_COL_STATUS = 10
_COL_RECORDS = 10


def _output_sqlite_failure(reason: str, error: Exception) -> None:
    output_json_dict(
        {
            "status": "failed",
            "reason": reason,
            "detail": str(error),
        }
    )
    raise typer.Exit(1)


def _resolve_workstation_state_root(state_root: Path | None) -> Path:
    if state_root is not None:
        return state_root.expanduser().resolve(strict=False)
    return load_runtime_paths(get_environment()).state_root


def _resolve_workstation_db_overrides(
    state_root: Path | None,
) -> dict[WorkstationDbName, Path] | None:
    """Apply active runtime DB path overrides when targeting default state root."""
    if state_root is not None:
        return None
    ws_override = resolve_workstation_sqlite_override_from_env()
    if ws_override is not None:
        return {"workstation": ws_override}
    settings = load_data_store_settings()
    default_ws = (
        settings.resolved_state_root / "workstation" / "workstation.sqlite"
    ).expanduser()
    if settings.resolved_workstation_sqlite_path != default_ws:
        return {"workstation": settings.resolved_workstation_sqlite_path}
    return None


def _resolve_workstation_lake_root(
    state_root: Path | None,
    resolved_root: Path,
) -> Path:
    """Resolve the active Data Lake root, honoring decoupled ``DITTO_DATA_ROOT``."""
    if state_root is None or os.environ.get("DITTO_DATA_ROOT"):
        return load_data_store_settings().resolved_lake_root
    return resolved_root / "lake"


def _dispatch_cli_backup_alert(summary: str, detail: str) -> None:
    """Best-effort operational alert via configured AlertManager channels."""
    try:
        container = make_app_container()
    except Exception:
        return
    try:
        alert_manager = container.get(AlertManager)
        now = datetime.datetime.now(datetime.UTC)
        alert_manager.send_alert(
            "system_ops_alert",
            {
                "category": "backup_failure",
                "summary": summary,
                "detail": detail,
                "wave": None,
                "target_date": now.date().isoformat(),
                "timestamp": now.isoformat(),
            },
            NotificationLevel.ERROR,
            now,
        )
    except Exception:
        return
    finally:
        container.close()


@app.command("backup-workstation")
def backup_workstation(  # noqa: PLR0913 — CLI 命令回调，参数由 Typer 注入
    state_root: Path | None = typer.Option(
        None,
        "--state-root",
        help="工作站状态根目录 (默认取 DITTO_STATE_ROOT / RuntimePaths)",
    ),
    profile: str = typer.Option(
        "core",
        "--profile",
        help=(
            "备份档位: core (默认 workstation + reference 双 RPO=0 库) "
            "或 full (全 3 库 + 附件)"
        ),
    ),
    dbs: list[str] | None = typer.Option(
        None,
        "--dbs",
        help="显式指定备份库 (逗号分隔或重复传入: workstation,reference,lake_catalog)",
    ),
    dest: Path | None = typer.Option(
        None,
        "--dest",
        help="可选外部目标目录 (例如外置盘/网络盘路径)",
    ),
    include_artifacts: bool = typer.Option(
        False,
        "--include-artifacts/--no-include-artifacts",
        help="仅 --profile full 生效: 同时包含 strategy-artifacts/",
    ),
    force: bool = typer.Option(
        False,
        "--force/--no-force",
        help="跳过内容哈希去重, 强制写入新归档",
    ),
    max_dir_bytes: int | None = typer.Option(
        None,
        "--max-dir-bytes",
        min=0,
        help="备份目录硬空间上限 (字节, 默认 500 MiB)",
    ),
    min_free_bytes: int | None = typer.Option(
        None,
        "--min-free-bytes",
        min=0,
        help="目标卷最小剩余空间熔断阈值 (字节, 默认 2 GiB)",
    ),
) -> None:
    """分级存储预算感知工作站热备 (SQLite Online Backup + Gzip + 四道防线)."""
    if profile not in {"core", "full"}:
        output_json_dict(
            {
                "status": "failed",
                "reason": "WORKSTATION_BACKUP_INVALID_PROFILE",
                "detail": (
                    f"Unsupported profile: {profile!r} (expected 'core' or 'full')"
                ),
            }
        )
        raise typer.Exit(1)

    typed_profile: BackupProfile = "full" if profile == "full" else "core"
    resolved_root = _resolve_workstation_state_root(state_root)
    resolved_lake_root = _resolve_workstation_lake_root(state_root, resolved_root)
    service = WorkstationBackupService(
        ditto_backup_layout(resolved_root, lake_root=resolved_lake_root),
        policy=WorkstationBackupPolicy(
            max_dir_bytes=max_dir_bytes,
            min_free_bytes=min_free_bytes,
        ),
        db_paths=_resolve_workstation_db_overrides(state_root),
        on_failure_alert=_dispatch_cli_backup_alert,
    )
    try:
        receipt = service.backup(
            profile=typed_profile,
            dbs=dbs,
            dest=dest,
            include_artifacts=include_artifacts,
            force=force,
            max_dir_bytes=max_dir_bytes,
            min_free_bytes=min_free_bytes,
        )
    except WorkstationBackupSpaceError as exc:
        output_json_dict(
            {
                "status": "failed",
                "reason": "WORKSTATION_BACKUP_LOW_DISK_SPACE",
                "detail": str(exc),
            }
        )
        raise typer.Exit(1) from exc
    except WorkstationBackupError as exc:
        output_json_dict(
            {
                "status": "failed",
                "reason": "WORKSTATION_BACKUP_FAILED",
                "detail": str(exc),
            }
        )
        raise typer.Exit(1) from exc

    output_json_dict(receipt.to_dict())


@app.command("restore-workstation")
def restore_workstation(
    archive: Path = typer.Option(
        ...,
        "--archive",
        help="待恢复的工作站备份归档 (.tar.gz), 同目录需存在 .sha256 校验文件",
    ),
    state_root: Path | None = typer.Option(
        None,
        "--state-root",
        help="恢复目标工作站状态根目录 (默认取 DITTO_STATE_ROOT / RuntimePaths)",
    ),
    dbs: list[str] | None = typer.Option(
        None,
        "--dbs",
        help="可选仅恢复指定库 (workstation,reference,lake_catalog)",
    ),
    include_attachments: bool = typer.Option(
        True,
        "--include-attachments/--no-include-attachments",
        help="是否同时恢复归档中的 workstation/attachments/",
    ),
    include_artifacts: bool = typer.Option(
        True,
        "--include-artifacts/--no-include-artifacts",
        help="是否同时恢复归档中的 strategy-artifacts/",
    ),
) -> None:
    """校验完整性并检测活跃写锁后安全恢复工作站备份 (存在活锁时 fail-closed 拒写)."""
    resolved_root = _resolve_workstation_state_root(state_root)
    resolved_lake_root = _resolve_workstation_lake_root(state_root, resolved_root)
    service = WorkstationBackupService(
        ditto_backup_layout(resolved_root, lake_root=resolved_lake_root),
        db_paths=_resolve_workstation_db_overrides(state_root),
    )
    try:
        receipt = service.restore(
            archive,
            dbs=dbs,
            include_attachments=include_attachments,
            include_artifacts=include_artifacts,
        )
    except WorkstationRestoreLockError as exc:
        output_json_dict(
            {
                "status": "failed",
                "reason": "WORKSTATION_RESTORE_ACTIVE_LOCK",
                "detail": str(exc),
            }
        )
        raise typer.Exit(1) from exc
    except (WorkstationBackupError, OSError) as exc:
        output_json_dict(
            {
                "status": "failed",
                "reason": "WORKSTATION_RESTORE_FAILED",
                "detail": str(exc),
            }
        )
        raise typer.Exit(1) from exc

    output_json_dict(receipt.to_dict())


@app.command("backup-sqlite")
def backup_sqlite(
    source: Path = typer.Option(..., "--source", help="活动 SQLite 数据库路径"),
    destination: Path = typer.Option(
        ...,
        "--destination",
        help="新的备份文件路径; 已存在时拒绝覆盖",
    ),
) -> None:
    """使用 SQLite online backup API 创建并验证原子备份。"""
    try:
        report = backup_database(source, destination)
    except SQLiteBackupError as error:
        _output_sqlite_failure("SQLITE_BACKUP_FAILED", error)
        return
    output_json_dict({"status": "completed", **asdict(report)})


@app.command("verify-sqlite")
def verify_sqlite(
    database: Path = typer.Option(..., "--database", help="待验证 SQLite 文件路径"),
) -> None:
    """验证 SQLite 完整性并输出 checksum 与逐表行数 evidence。"""
    try:
        report = inspect_database(database)
    except SQLiteBackupError as error:
        _output_sqlite_failure("SQLITE_VERIFY_FAILED", error)
        return
    output_json_dict({"status": "completed", **asdict(report)})


@app.command("restore-sqlite")
def restore_sqlite(
    backup: Path = typer.Option(..., "--backup", help="已验证的 SQLite 备份路径"),
    destination: Path = typer.Option(
        ...,
        "--destination",
        help="独立恢复库路径; 已存在时拒绝覆盖",
    ),
) -> None:
    """把备份恢复到新路径, 禁止覆盖原库, 并再次验证。"""
    try:
        report = restore_database(backup, destination)
    except SQLiteBackupError as error:
        _output_sqlite_failure("SQLITE_RESTORE_FAILED", error)
        return
    output_json_dict({"status": "completed", **asdict(report)})


@app.command("migrate-storage-v2")
def migrate_storage_v2_cmd(
    state_root: Path | None = typer.Option(
        None,
        "--state-root",
        help="工作站状态根目录 (默认取 DITTO_STATE_ROOT / RuntimePaths)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="只读盘点旧三库与待迁移表行数及将跳过的 v1 退役表, 不写入目标库",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help=("确认执行停机迁移 (迁入 ADR 0024 五域三纯净 SQLite, 保留旧目录只读回滚)"),
    ),
) -> None:
    """停机迁移旧三库至 ADR 0024 五域三纯净 SQLite (workstation/reference/catalog)."""
    resolved_root = _resolve_workstation_state_root(state_root)
    try:
        if dry_run:
            report = dry_run_storage_migration_v2(resolved_root)
            output_json_dict({"status": "dry_run", **report.to_dict()})
            return
        if not yes:
            inventory = dry_run_storage_migration_v2(resolved_root).to_dict()
            output_json_dict({**inventory, "status": "confirmation_required"})
            raise typer.Exit(2)
        report = execute_storage_migration_v2(resolved_root)
    except StorageMigrationLockError as exc:
        _output_sqlite_failure("STORAGE_MIGRATION_ACTIVE_LOCK", exc)
        return
    except StorageMigrationTargetExistsError as exc:
        _output_sqlite_failure("STORAGE_MIGRATION_TARGET_EXISTS", exc)
        return
    except (StorageMigrationError, OSError) as exc:
        _output_sqlite_failure("STORAGE_MIGRATION_FAILED", exc)
        return
    output_json_dict({"status": "completed", **report.to_dict()})


@app.command("migrate-lake-schema")
def migrate_lake_schema_cmd(
    state_root: Path | None = typer.Option(
        None,
        "--state-root",
        help="工作站状态根目录 (默认取 DITTO_STATE_ROOT / RuntimePaths)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="只读盘点待迁移的旧版 26 表 Parquet 分区、行数与锁/空间预检, 不写入磁盘",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help=(
            "确认执行离线原子迁移 (26->27 表规范化、smart_pledge_margin 拆表、"
            "Parquet 血缘元数据烙印、lake_catalog.sqlite 单事务切换与内联 Doctor 校验)"
        ),
    ),
) -> None:
    """离线原子迁移 Data Lake v2 至 27 表规范命名与血缘元数据 (local-217)."""
    resolved_root = _resolve_workstation_state_root(state_root)
    try:
        if dry_run:
            output_json_dict(dry_run_lake_schema_migration_app(resolved_root))
            return
        if not yes:
            inventory = dry_run_lake_schema_migration_app(resolved_root)
            output_json_dict({**inventory, "status": "confirmation_required"})
            raise typer.Exit(2)
        report_dict = execute_lake_schema_migration_app(resolved_root)
    except LakeSchemaMigrationAppError as exc:
        _output_sqlite_failure(exc.reason_code, exc)
        return
    output_json_dict(report_dict)


@app.command("migrate-data-architecture")
def migrate_data_architecture_cmd(
    state_root: Path | None = typer.Option(
        None,
        "--state-root",
        help="工作站状态根目录 (默认取 DITTO_STATE_ROOT / RuntimePaths)",
    ),
    lake_root: Path | None = typer.Option(
        None,
        "--lake-root",
        help=(
            "可选独立 Parquet 数据湖根目录 "
            "(默认遵循 DITTO_DATA_ROOT 或 <state-root>/lake)"
        ),
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="只读盘点 27->34 表转换计划、三库版本升级与锁/空间预检, 零落盘修改",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help=(
            "确认执行零网络离线原子架构迁移 (27->34 正交分品类表、"
            "reference v3 / lake_catalog v2 / workstation v7、"
            "断点/退役锁清理与内联 Doctor 终验)"
        ),
    ),
) -> None:
    """零网络离线原子升级 Data Lake v2 (27->34 表) 与三库至 G5 架构 (local-221)."""
    resolved_root = _resolve_workstation_state_root(state_root)
    resolved_lake = (
        lake_root.expanduser().resolve(strict=False)
        if lake_root is not None
        else _resolve_workstation_lake_root(state_root, resolved_root)
    )
    hooks = WorkstationMigrationHooks(
        migrate_to_v7=migrate_workstation_db_to_v7,
        record_marker=record_workstation_maintenance_marker_on_path,
    )
    try:
        if dry_run:
            report = dry_run_data_architecture_migration(
                resolved_root,
                lake_root=resolved_lake,
            )
            output_json_dict(report.to_dict())
            return
        if not yes:
            inventory = dry_run_data_architecture_migration(
                resolved_root,
                lake_root=resolved_lake,
            ).to_dict()
            output_json_dict({**inventory, "status": "confirmation_required"})
            raise typer.Exit(2)
        report = execute_data_architecture_migration(
            resolved_root,
            lake_root=resolved_lake,
            workstation_hooks=hooks,
        )
    except DataArchitectureMigrationError as exc:
        _output_sqlite_failure(exc.reason_code, exc)
        return
    except OSError as exc:
        _output_sqlite_failure("DATA_ARCHITECTURE_MIGRATION_FAILED", exc)
        return
    output_json_dict(report.to_dict())


@app.command("verify-publications")
def verify_publications(
    trade_date: str = typer.Option(..., "--date", help="核验交易日 YYYY-MM-DD"),
    strategy: list[str] | None = typer.Option(
        None, "--strategy", help="指定在用策略 (可重复)。默认核验全部在用策略"
    ),
) -> None:
    """Check the session using the backtest submission publication gate."""
    try:
        day = date.fromisoformat(trade_date)
    except ValueError as exc:
        raise typer.BadParameter(
            "请使用有效交易日 YYYY-MM-DD", param_hint="--date"
        ) from exc
    container = make_app_container()
    try:
        checks = check_publications(
            container.get(StrategyQueryFacade),
            container.get(BacktestHistoricalCoverageQuery),
            day,
            strategy_ids=strategy or (),
        )
    finally:
        container.close()
    ready = publications_ready(checks)
    output_json_dict(
        {
            "trade_date": day.isoformat(),
            "status": "ready" if ready else "blocked",
            "strategies": checks,
        }
    )
    if not ready:
        raise typer.Exit(1)


def _reconcile_primary(
    container: Container, date: str, dataset: str
) -> tuple[pl.DataFrame, Path]:
    """按数据集读取主源帧与数据根目录（未配置读取器/由调用方处理空帧）."""
    from ditto_apps.registry.infra.protocol_adapters import (  # noqa: PLC0415
        FinancialReconcileContextProtocol,
    )

    data_root = container.get(Path)
    if dataset == "adj_factor":
        # adj_factor 主源：当日因子帧（比例所需回看窗由 handler 上下文提供）
        market_query = container.get(MarketQueryFacade)
        frame = market_query.get_adj_factors(
            start=date, end=date, allow_experimental_data=True
        )
        if not frame.is_empty() and "adj_factor" in frame.columns:
            frame = frame.filter(pl.col("adj_factor").is_not_null())
        return frame, data_root
    if dataset == "etf_nav":
        market_query = container.get(MarketQueryFacade)
        return market_query.get_etf_nav(start=date, end=date), data_root
    if dataset == "index_daily":
        market_query = container.get(MarketQueryFacade)
        return (
            market_query.find_bars(
                start=date,
                end=date,
                asset_class="index",
                market_wide=True,
                allow_experimental_data=True,
            ),
            data_root,
        )
    if dataset in {"income_statement", "balance_sheet", "cash_flow"}:
        # 财务主源：黄金集标的最新有效 vintage（辅源无历史 vintage 查询，
        # as-of 取当日与辅源同基线；DATE 参数仅作报告标签）
        financial_context = container.get(FinancialReconcileContextProtocol)
        return (
            financial_context.latest_statements(dataset, shanghai_today().isoformat()),
            data_root,
        )
    market_query = container.get(MarketQueryFacade)
    return (
        market_query.find_bars(
            start=date,
            end=date,
            asset_class="stock",
            market_wide=True,
            allow_experimental_data=True,
        ),
        data_root,
    )


@app.command("reconcile")
def reconcile(
    date: str = typer.Argument(..., help="对账交易日 (YYYY-MM-DD)"),
    dataset: str = typer.Option(
        "stock_daily",
        "--dataset",
        help=(
            "对账数据集(stock_daily/adj_factor/index_daily/etf_nav/"
            "income_statement/balance_sheet/cash_flow)"
        ),
    ),
) -> None:
    """跨源对账: 主源存量 vs 辅源 fuyao(instrument_id+trade_date 同口径比较)."""
    supported = {
        "stock_daily",
        "adj_factor",
        "index_daily",
        "etf_nav",
        "income_statement",
        "balance_sheet",
        "cash_flow",
    }
    if dataset not in supported:
        typer.secho(f"暂不支持 {dataset} 对账", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    container: Container = make_app_container()
    try:
        handler = container.get(ReconcileSourcesHandler)
        primary_df, data_root = _reconcile_primary(container, date, dataset)
        if primary_df.is_empty():
            typer.secho(
                f"主源 {dataset} 在 {date} 无存量数据(先摄取再对账)",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(1)
        typer.echo(f"主源行数: {primary_df.height}")
        result = handler.handle(
            ReconcileSourcesCommand(
                primary_df=primary_df, trade_date=date, dataset=dataset
            )
        )
        typer.echo(
            "对账统计: "
            + f"主侧={result.primary_count} 辅侧={result.secondary_count} "
            + f"匹配={result.matched_count} "
            + f"主侧未匹配={result.primary_unmatched_count} "
            + f"辅侧未匹配={result.secondary_unmatched_count} "
            + f"主侧重复键={result.primary_duplicate_keys} "
            + f"辅侧重复键={result.secondary_duplicate_keys} "
            + f"差异数={result.diff_count} "
            + f"事件不可推导={result.secondary_underivable_count} "
            + f"披露日错配={result.secondary_vintage_mismatch_count} "
            + f"字段比较数={result.field_matched_counts}"
        )
        skipped = f" (skipped: {result.skip_reason})" if result.skipped else ""
        comparable = "可比" if result.comparable else "不可比较(无有效数值对)"
        color = typer.colors.GREEN if result.passed else typer.colors.RED
        typer.secho(
            f"对账结果: passed={result.passed} 比较={comparable} "
            + f"issues={result.issue_count}{skipped}",
            fg=color,
        )
        if not result.passed:
            typer.secho(
                f"error: {result.error}"
                if result.error
                else f"对账未通过(详见 {data_root}/quarantine/quality_comparison/)",
                fg=typer.colors.RED,
            )
            raise typer.Exit(1)
    finally:
        container.close()


def _status_color(status: str | None) -> str:
    """根据摄取状态返回终端颜色."""
    if status == "success":
        return typer.colors.GREEN
    if status == "failed":
        return typer.colors.RED
    if status is not None:
        return typer.colors.YELLOW
    return typer.colors.WHITE


def _print_status_table(rows: list[dict[str, Any]]) -> None:
    """打印摄取状态表格."""
    header = (
        f"{'DATASET':<{_COL_DATASET}}"
        f"{'LATEST_DATE':<{_COL_DATE}}"
        f"{'STATUS':<{_COL_STATUS}}"
        f"{'RECORDS':<{_COL_RECORDS}}"
    )
    typer.secho(header, bold=True)
    typer.echo("-" * len(header))

    for row in rows:
        latest_date = row["latest_date"] or "-"
        status = row["latest_status"] or "-"
        records = str(row["record_count"])
        color = _status_color(row["latest_status"])
        line = (
            f"{row['dataset']:<{_COL_DATASET}}"
            f"{latest_date:<{_COL_DATE}}"
            f"{status:<{_COL_STATUS}}"
            f"{records:<{_COL_RECORDS}}"
        )
        typer.secho(line, fg=color)


def _print_dq_table(rows: list[dict[str, Any]]) -> None:
    """打印 DQ 检查结果表格."""
    header = f"{'DATASET':<{_COL_DATASET}}{'PASSED':<10}{'ISSUES':<10}{'ALERTS':<10}"
    typer.secho(header, bold=True)
    typer.echo("-" * len(header))

    for row in rows:
        if row["passed"] is None:
            passed = "未配置"
        else:
            passed_fg = typer.colors.GREEN if row["passed"] else typer.colors.RED
            passed = typer.style(str(row["passed"]), fg=passed_fg)
        issues = str(row["issue_count"])
        alerts = str(row["alert_count"])
        typer.echo(
            f"{row['dataset']:<{_COL_DATASET}}{passed:<10}{issues:<10}{alerts:<10}"
        )

        if row.get("error"):
            typer.secho(f"  error: {row['error']}", fg=typer.colors.RED)


def _maturity_summary_rows(
    summaries: list[DatasetMaturitySummary],
) -> list[dict[str, Any]]:
    """Return JSON-friendly maturity summary rows."""
    return [
        {
            "maturity": s.maturity,
            "dataset_count": s.dataset_count,
            "fresh_count": s.fresh_count,
            "stale_count": s.stale_count,
            "missing_count": s.missing_count,
            "not_applicable_count": s.not_applicable_count,
            "failed_count": s.failed_count,
            "warning_count": s.warning_count,
        }
        for s in summaries
    ]


def _print_history_table(
    items: list[dict[str, Any]],
) -> None:
    """打印摄取历史表格."""
    for item in items:
        color = _status_color(item["status"])
        line = (
            f"{item['dataset']:<{_COL_DATASET}}"
            f"{item['trade_date']:<{_COL_DATE}}"
            f"{item['status']:<{_COL_STATUS}}"
            f"rows={item['rows'] or '-':<10}"
        )
        typer.secho(line, fg=color)
        if item["error_message"]:
            typer.secho(f"  error: {item['error_message']}", fg=typer.colors.RED)


def _fetch_status_facade() -> tuple[Container, IngestionStatusQueryFacade]:
    """获取 IngestionStatusQueryFacade, 失败时退出."""
    return _fetch_service(IngestionStatusQueryFacade)


def _fetch_service[T](service_type: type[T]) -> tuple[Container, T]:
    """从应用容器取服务, 失败时退出."""
    container: Container = make_app_container()
    try:
        return container, container.get(service_type)
    except Exception as exc:
        typer.secho(f"获取服务失败: {exc}", fg=typer.colors.RED, err=True)
        container.close()
        raise typer.Exit(1) from exc


def _fetch_patrol_service() -> tuple[Container, QualityPatrolService]:
    """获取 QualityPatrolService, 失败时退出."""
    return _fetch_service(QualityPatrolService)


def _fetch_coverage_audit_service() -> tuple[Container, PriceCoverageAuditService]:
    """获取 PriceCoverageAuditService, 失败时退出."""
    return _fetch_service(PriceCoverageAuditService)


@app.command()
def status(
    date: str | None = typer.Option(None, "--date", "-d", help="查询日期 YYYY-MM-DD"),
    json: bool = typer.Option(False, "--json", help="JSON 格式输出"),
) -> None:
    """显示数据集摄取状态."""
    container, facade = _fetch_status_facade()

    try:
        if date is not None:
            all_history: list[dict[str, Any]] = []
            for dataset in _KNOWN_DATASETS:
                history = facade.get_history(dataset, limit=50)
                for item in history:
                    if item.trade_date == date:
                        all_history.append(
                            {
                                "dataset": item.dataset,
                                "trade_date": item.trade_date,
                                "status": item.status,
                                "rows": item.rows,
                                "error_message": item.error_message,
                                "attempts": item.attempts,
                                "last_attempt_at": item.last_attempt_at,
                            }
                        )

            if json:
                output_json_dicts(all_history)
            elif not all_history:
                typer.echo(f"日期 {date} 无摄取记录")
            else:
                _print_history_table(all_history)
        else:
            statuses = facade.get_status(_KNOWN_DATASETS)
            rows = [
                {
                    "dataset": s.dataset,
                    "latest_date": s.latest_date,
                    "latest_status": s.latest_status,
                    "dataset_maturity": s.dataset_maturity,
                    "dataset_maturity_warning": s.dataset_maturity_warning,
                    "record_count": s.record_count,
                    "last_attempt": s.last_attempt,
                    "catalog_freshness_at": s.catalog_freshness_at.isoformat()
                    if s.catalog_freshness_at is not None
                    else None,
                    "catalog_storage_uri": s.catalog_storage_uri,
                    "catalog_schema_hash": s.catalog_schema_hash,
                    "catalog_row_count": s.catalog_row_count,
                    "catalog_freshness_status": s.catalog_freshness_status,
                    "catalog_freshness_sla_hours": s.catalog_freshness_sla_hours,
                }
                for s in statuses
            ]

            if json:
                output_json_dict(
                    {
                        "datasets": rows,
                        "maturity_summary": _maturity_summary_rows(
                            summarize_status_by_maturity(statuses)
                        ),
                    }
                )
            else:
                _print_status_table(rows)
    except Exception as exc:
        typer.secho(f"查询失败: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    finally:
        container.close()


@app.command()
def dq(
    date: str = typer.Argument(..., help="交易日期 YYYY-MM-DD"),
    dataset: str | None = typer.Option(
        None, "--dataset", help="数据集名称 (未指定则检查核心数据集)"
    ),
    json: bool = typer.Option(False, "--json", help="JSON 格式输出"),
) -> None:
    """运行数据质量检查."""
    container, patrol = _fetch_patrol_service()

    datasets = [dataset] if dataset else _CORE_DATASETS

    try:
        results: list[dict[str, Any]] = []
        for ds in datasets:
            result = patrol.check_dataset(ds, date)
            row: dict[str, Any] = {
                "dataset": result.dataset,
                "trade_date": result.trade_date,
                "passed": result.passed,
                "issue_count": result.issue_count,
                "alert_count": result.alert_count,
            }
            if result.has_error:
                row["error"] = result.error
            if not result.applicable:
                row["status"] = "not_configured"
            if result.issues:
                row["issues"] = [
                    {
                        "rule": issue.rule_name,
                        "severity": issue.severity.value,
                        "message": issue.message,
                    }
                    for issue in result.issues
                ]
            results.append(row)

        if json:
            output_json_dicts(results)
        else:
            _print_dq_table(results)

            unconfigured = sum(1 for r in results if r["passed"] is None)
            total = len(results) - unconfigured
            passed = sum(1 for r in results if r["passed"])
            typer.echo()
            if total:
                typer.echo(f"检查完成: {passed}/{total} 通过")
            if unconfigured:
                typer.echo(f"未配置: {unconfigured}")
    except Exception as exc:
        typer.secho(f"DQ 检查失败: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    finally:
        container.close()


# ---------------------------------------------------------------------------
# audit-price-coverage: 价格与身份逐证券覆盖审计（#624 / #621 P2）
# ---------------------------------------------------------------------------


@app.command("audit-price-coverage")
def audit_price_coverage(
    start: str = typer.Option(..., "--start", help="窗口起始日 YYYY-MM-DD"),
    end: str = typer.Option(..., "--end", help="窗口结束日 YYYY-MM-DD"),
    asset_class: str = typer.Option(
        "stock", "--asset-class", help="资产类: stock | etf"
    ),
    detail_limit: int = typer.Option(
        20, "--detail-limit", help="缺口样本与缺口最多标的明细上限"
    ),
    json: bool = typer.Option(False, "--json", help="JSON 格式输出"),
) -> None:
    """逐证券交易日覆盖审计: 缺口归因 + 日历健全性 + 复权因子在场核验."""
    container, service = _fetch_coverage_audit_service()
    try:
        report = service.run(
            PriceCoverageAuditRequest(
                start_date=start,
                end_date=end,
                asset_class=asset_class,
                detail_limit=detail_limit,
            )
        )
    except Exception as exc:
        typer.secho(f"覆盖审计失败: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    finally:
        container.close()

    payload = report.to_dict()
    if json:
        output_json_dict(payload)
    else:
        _print_coverage_audit(payload)

    if not report.passed:
        raise typer.Exit(1)


@app.command("audit-capital-coverage")
def audit_capital_coverage(
    dataset: str = typer.Option(
        "moneyflow", "--dataset", help="资金面数据集: moneyflow | fund_share"
    ),
    start: str = typer.Option(..., "--start", help="窗口起始日 YYYY-MM-DD"),
    end: str = typer.Option(..., "--end", help="窗口结束日 YYYY-MM-DD"),
    detail_limit: int = typer.Option(
        20, "--detail-limit", help="缺口样本与缺口最多标的明细上限"
    ),
    json: bool = typer.Option(False, "--json", help="JSON 格式输出"),
) -> None:
    """
    资金面数据集逐证券覆盖审计（#625）: moneyflow 个股资金流 / fund_share ETF 份额.

    margin_trading 无两融标的池名册，期望会话不可推导——不提供本审计，
    覆盖事实见 docs/data 覆盖合同与核验报告。
    """
    try:
        asset_class = dataset_asset_class(dataset)
    except Exception as exc:
        typer.secho(f"资金面覆盖审计失败: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    container, service = _fetch_coverage_audit_service()
    try:
        report = service.run(
            PriceCoverageAuditRequest(
                start_date=start,
                end_date=end,
                asset_class=asset_class,
                dataset=dataset,
                detail_limit=detail_limit,
            )
        )
    except Exception as exc:
        typer.secho(f"资金面覆盖审计失败: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    finally:
        container.close()

    payload = report.to_dict()
    if json:
        output_json_dict(payload)
    else:
        _print_coverage_audit(payload)

    if not report.passed:
        raise typer.Exit(1)


def _print_coverage_audit(payload: dict[str, Any]) -> None:
    session = payload["session"]
    calendar = payload["calendar"]
    dataset = payload.get("dataset", "daily")
    typer.echo(
        f"数据集 {dataset} 资产类 {payload['asset_class']}"
        if dataset != "daily"
        else f"资产类 {payload['asset_class']}"
    )
    typer.echo(f"窗口 {payload['window'][0]} ~ {payload['window'][1]}")
    typer.echo(f"交易日 {calendar['trading_days']}")
    typer.echo(f"重复 {calendar['duplicate_days']} 周末 {calendar['weekend_days']}")
    typer.echo(
        f"缺年 {calendar['missing_years']} 区间外 {calendar['years_out_of_bounds']}"
    )
    typer.echo(f"名册 {session['roster_total']}")
    typer.echo(f"有期望会话标的 {session['securities_with_sessions']}")
    typer.echo(f"期望会话 {session['expected_sessions']}")
    typer.echo(f"实际在场 {session['present_sessions']}")
    if payload["gap_counts"]:
        typer.echo("缺口归因:")
        for kind, count in payload["gap_counts"].items():
            typer.echo(f"  {kind}: {count}")
    else:
        typer.echo("缺口归因: 无缺失会话")
    if payload["anomaly_counts"]:
        typer.echo("异常事实:")
        for kind, count in payload["anomaly_counts"].items():
            typer.echo(f"  {kind}: {count}")
    if session["adj_factor_checked"]:
        typer.echo(f"复权因子: 日线会话 {session['bar_sessions']}")
        typer.echo(f"缺因子 {session['adj_factor_missing']}")
    if payload["top_gap_securities"]:
        typer.echo("缺口最多标的:")
        for row in payload["top_gap_securities"]:
            typer.echo(f"  {row['ticker']} ({row['instrument_id']}): {row['gaps']}")
    verdict = "通过" if payload["passed"] else "未通过"
    typer.echo(f"审计结论: {verdict}")


# ---------------------------------------------------------------------------
# factor-materialize: 治理因子物化（注册→计算→derived artifact）
# ---------------------------------------------------------------------------


@app.command("factor-materialize")
def factor_materialize(
    factor: str = typer.Argument(..., help="治理因子 ID, 当前治理集仅 momentum_1m"),
    start: str = typer.Option(..., "--start", help="请求窗口起始日 YYYY-MM-DD"),
    end: str = typer.Option(..., "--end", help="请求窗口结束日 YYYY-MM-DD"),
    version: int = typer.Option(1, "--version", min=1, help="物化版本号"),
    mode: str = typer.Option("full", "--mode", help="物化模式: full 或 incremental"),
    data_version_id: str = typer.Option(
        ..., "--data-version-id", help="已准备的规范数据版本"
    ),
) -> None:
    """治理因子物化: 幂等注册 DerivedSpec → 计算窗口 → 保存 derived artifact."""
    if mode not in {"full", "incremental"}:
        raise typer.BadParameter(
            f"非法物化模式: {mode!r}, 允许 full/incremental", param_hint="--mode"
        )
    container = make_app_container()
    try:
        registration, result = container.get(
            DerivedMaterializationOrchestrator
        ).materialize_governed_factor(
            factor=factor,
            version=version,
            mode=mode,
            start=start,
            end=end,
            data_version_id=data_version_id,
        )
        output_json_dict({"registration": asdict(registration), "run": asdict(result)})
    except DittoError as exc:
        typer.secho(f"物化失败: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    finally:
        container.close()


@app.command("reset-trial-counters")
def reset_trial_counters(
    state_root: Path | None = typer.Option(
        None,
        "--state-root",
        help="覆盖工作站 state_root (默认使用运行时配置)",
    ),
    reason: str = typer.Option(
        "pre_v010_baseline_reset",
        "--reason",
        help="归零审计原因标签 (写入归档快照)",
    ),
    archive_dir: Path | None = typer.Option(
        None,
        "--archive-dir",
        help="归档快照输出目录 (默认 <state_root>/backups/trial_counter_resets)",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="确认先归档快照再原子清空 strategy_trial_counter 与 strategy_trial_dedup",
    ),
) -> None:
    """导出 DSR 试验计数归档快照并在单事务内归零计数器与去重表（封板基线重置）."""
    if not yes:
        output_json_dict(
            {
                "status": "confirmation_required",
                "message": "Pass --yes to archive and reset DSR trial counters.",
            }
        )
        raise typer.Exit(2)
    scope = (
        override_state_root(state_root.expanduser().resolve())
        if state_root is not None
        else nullcontext()
    )
    with scope:
        container = make_app_container()
        try:
            audit = container.get(DualSpeedBacktestService).reset_trial_counters(
                archive_dir=archive_dir,
                reason=reason,
            )
            output_json_dict(
                {
                    "status": "reset",
                    "reason": reason,
                    "reset_at": audit.reset_at,
                    "archived_snapshot_path": (
                        str(audit.archived_snapshot_path)
                        if audit.archived_snapshot_path is not None
                        else None
                    ),
                    "cleared_counter_count": audit.cleared_counter_count,
                    "cleared_dedup_count": audit.cleared_dedup_count,
                }
            )
        except DittoError as exc:
            typer.secho(f"归零失败: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from exc
        finally:
            container.close()


@app.command("deploy-macos")
def deploy_macos(
    mode: str = typer.Option(
        "precheck",
        "--mode",
        help="执行模式: precheck | cutover | rollback",
    ),
    release_dir: Path = typer.Option(
        Path(),
        "--release-dir",
        help="候选发布目录 (或 rollback 模式下的上一版发布目录)",
    ),
    state_root: Path | None = typer.Option(
        None,
        "--state-root",
        help="工作站持久化状态根 (默认使用运行时配置)",
    ),
    plist_path: Path = typer.Option(
        Path("~/Library/LaunchAgents/org.ditto.workstation.plist").expanduser(),
        "--plist-path",
        help="目标 LaunchAgent plist 路径",
    ),
    port: int = typer.Option(
        8100,
        "--port",
        help="监听端口 (默认 8100)",
    ),
    git_sha: str = typer.Option(
        "",
        "--git-sha",
        help="候选版本 Git SHA (cutover 必填或由环境变量 DITTO_GIT_SHA 提供)",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="确认执行 cutover/rollback 变更操作",
    ),
) -> None:
    """常开 Mac mini 可验证切版预检、切版上线与防盲退回滚工具."""
    paths = load_runtime_paths(get_environment())
    eff_state = (
        state_root.expanduser().resolve()
        if state_root is not None
        else paths.state_root
    )
    target = MacOSDeployTarget(
        release_dir=release_dir,
        state_root=eff_state,
        config_root=paths.config_root,
        cache_root=paths.cache_root,
        plist_path=plist_path.expanduser(),
        port=port,
    )
    eff_sha = git_sha.strip() or os.getenv("DITTO_GIT_SHA", "").strip()
    eff_lock = (
        os.getenv("DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH", "").strip() or "unknown"
    )
    mode_norm = mode.strip().lower()
    if mode_norm not in {"precheck", "cutover", "rollback"}:
        output_json_dict({"status": "error", "reason": f"unsupported mode: {mode}"})
        raise typer.Exit(2)
    if mode_norm in {"cutover", "rollback"} and not yes:
        output_json_dict(
            {
                "status": "confirmation_required",
                "mode": mode_norm,
                "message": f"Pass --yes to execute macOS {mode_norm}.",
            }
        )
        raise typer.Exit(2)
    try:
        if mode_norm == "precheck":
            report = run_macos_deploy_precheck(
                release_dir=target.release_dir,
                state_root=target.state_root,
                git_sha=eff_sha or None,
            )
            output_json_dict(report.to_dict())
            if not report.ok:
                raise typer.Exit(1)
            return
        if mode_norm == "cutover":
            if not eff_sha:
                output_json_dict(
                    {
                        "status": "error",
                        "reason": "MACOS_GIT_SHA_REQUIRED",
                        "message": "Pass --git-sha or set DITTO_GIT_SHA for cutover.",
                    }
                )
                raise typer.Exit(2)
            receipt = execute_macos_cutover(
                target,
                git_sha=eff_sha,
                environment_lock_hash=eff_lock,
            )
            output_json_dict(receipt.to_dict())
            return
        receipt = execute_macos_rollback(target)
        output_json_dict(receipt.to_dict())
    except MacOSDeployError as exc:
        output_json_dict(
            {
                "status": "failed",
                "reason": str(exc.details.get("code", "MACOS_DEPLOY_ERROR")),
                "message": str(exc),
            }
        )
        raise typer.Exit(1) from exc
