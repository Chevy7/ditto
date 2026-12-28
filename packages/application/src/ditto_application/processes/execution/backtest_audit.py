"""
回测审计持久化 — 审计日志 + 策略产物 + run_id 解析.

将 BacktestService 中与持久化相关的逻辑提取为模块级函数，
保持单一职责：审计日志存储、产物序列化、run_id 生成/解析。
"""

from __future__ import annotations

import errno
import hashlib
import sqlite3
import tempfile
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, NamedTuple, Protocol, cast

import polars as pl
from ditto_backtest.config import (
    validate_canonical_sha256,
    validate_effective_parameter_identity,
    validate_research_snapshot_identity,
    validate_spec_hash,
)
from ditto_backtest.data_feed import DataFeed, ProviderBackedDataFeed
from ditto_backtest.manifest import RunManifest
from ditto_backtest.statistics import BacktestReport
from ditto_execution.audit import ExecutionAuditService
from ditto_execution.audit.models import (
    PreTradeDecisionPayload,
    RiskScanPayload,
)
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import (
    atomic_bytes_write,
    json_dumps_bytes,
    json_loads,
    logger,
)
from ditto_platform.foundation.primitives.io import sha256_file
from ditto_strategy.alpha.parameters import EffectiveParameter
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.artifact_evidence import (
    ArtifactFileLayout,
    save_participation_file,
)
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from pydantic import BaseModel, ConfigDict

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.strategy_input import (
    BacktestArtifactWriteOptions,
)
from ditto_application.processes.execution.strategy_types import RunLifecycleService

__all__ = [
    "REPORT_WRITE_FAILURE",
    "ArtifactPersistConfig",
    "ArtifactPersistContext",
    "persist_artifact",
    "persist_audit",
    "resolve_run_id",
]


REPORT_WRITE_FAILURE = "Backtest report write interrupted"
type ReportTerminalStatus = Literal["completed", "cancelled", "failed"]


@dataclass(frozen=True)
class ArtifactPersistContext:
    """调用上下文（每次调用不同）。"""

    run_id: str
    report: BacktestReport
    manifest: RunManifest | None = None
    resume_provenance: Mapping[str, object] | None = None
    fee_statement: Mapping[str, object] | None = None
    request_hash: str = ""
    run_config_hash: str = ""
    terminal_status: ReportTerminalStatus = "completed"
    terminal_error: str = ""
    extra_report_fields: Mapping[str, object] | None = None


@dataclass(frozen=True)
class ArtifactPersistConfig:
    """持久化配置（BacktestService 级别不变）。"""

    strategy_id: str
    strategy_version: str
    initial_cash: float
    rebalance_freq: str
    artifact_service: StrategyArtifactService
    write_fn: Callable[..., dict[str, Path]]
    base_spec_hash: str
    spec_hash: str
    parameter_hash: str
    effective_parameters: tuple[EffectiveParameter, ...]
    research_snapshot_id: str | None
    research_snapshot_manifest_hash: str | None
    artifact_dir: str | None = None
    evidence_layout: ArtifactFileLayout | None = None
    display_map: dict[InstrumentId, str] | None = None
    benchmark_id: InstrumentId | None = None
    code_version: str = ""
    data_catalog_identities: tuple[str, ...] = ()
    factor_report_refs: tuple[str, ...] = ()
    recommendation_status: str = "research"
    fee_model_name: str = ""
    slippage_model_name: str = ""
    sample_pool: dict[str, object] | None = None

    def __post_init__(self) -> None:
        """Validate immutable strategy and research identities before persistence."""
        validate_canonical_sha256(self.base_spec_hash, field_name="base_spec_hash")
        validate_spec_hash(self.spec_hash)
        validate_effective_parameter_identity(
            self.parameter_hash,
            self.effective_parameters,
        )
        validate_research_snapshot_identity(
            self.research_snapshot_id,
            self.research_snapshot_manifest_hash,
        )


def resolve_run_id(configured_run_id: str) -> str:
    """
    在进入生命周期编排前固化 run_id.

    Args:
        configured_run_id: 来自 BacktestServiceConfig.run_id 的值。
            空字符串时自动生成短 UUID。

    Returns:
        确定的 run_id 字符串。

    """
    if configured_run_id:
        return configured_run_id
    return uuid.uuid4().hex[:8]


def persist_audit(
    run_id: str,
    report: BacktestReport,
    audit_service: ExecutionAuditService,
    *,
    idempotent: bool = False,
) -> None:
    """
    持久化审计日志到 ExecutionAuditService.

    App 层负责将 Core record 转换为 Data 本地 DTO。

    Args:
        run_id: 运行标识。
        report: 回测报告（含 risk_log 和 pre_trade_log）。
        audit_service: 审计日志持久化服务。
        idempotent: Compare the first stored batch before replaying the write.

    """
    risk_payloads = tuple(
        RiskScanPayload(
            trade_date=r.trade_date,
            rule_id=r.rule_id,
            instrument_id=(
                int(r.instrument_id) if r.instrument_id is not None else None
            ),
            scope=r.scope,
            severity=str(r.severity),
            action_taken=str(r.action_taken),
            detail=r.detail,
            current_value=r.current_value,
            threshold=r.threshold,
        )
        for r in report.risk_log
    )
    pre_trade_payloads = tuple(
        PreTradeDecisionPayload(
            trade_date=r.trade_date,
            order_id=r.order_id,
            instrument_id=int(r.instrument_id),
            direction=r.direction,
            original_quantity=r.original_quantity,
            final_quantity=r.final_quantity,
            decision=r.decision,
            reason=r.reason,
            check_sequence=r.check_sequence,
        )
        for r in report.pre_trade_log
    )
    if idempotent:
        audit_service.save_backtest_logs(run_id, risk_payloads, pre_trade_payloads)
    else:
        audit_service.save_risk_log(run_id, risk_payloads)
        audit_service.save_pre_trade_log(run_id, pre_trade_payloads)


def persist_artifact(
    ctx: ArtifactPersistContext,
    config: ArtifactPersistConfig,
) -> None:
    """
    持久化回测报告到磁盘 + StrategyArtifactService.

    Args:
        ctx: 调用上下文（run_id、report、manifest）。
        config: 持久化配置（策略信息、服务、输出设置）。

    """
    strategy_promotion = _strategy_promotion_artifact(ctx, config)
    options = BacktestArtifactWriteOptions(
        rebalance_freq=config.rebalance_freq,
        resume_provenance=ctx.resume_provenance,
        strategy_promotion=strategy_promotion,
        fee_statement=ctx.fee_statement,
        extra_report_fields=ctx.extra_report_fields,
    )

    def write(directory: Path | None) -> dict[str, Path]:
        return config.write_fn(
            ctx.report,
            output_dir=directory,
            manifest=ctx.manifest,
            display_map=config.display_map,
            options=options,
        )

    layout = config.evidence_layout if config.artifact_dir is None else None
    if layout is None:
        output_dir = (
            Path(config.artifact_dir) / ctx.run_id if config.artifact_dir else None
        )
        outputs = write(output_dir)
        if not outputs:
            return
        directory = next(iter(outputs.values())).parent
    else:
        directory = layout.report_dir(ctx.run_id)

    metadata: dict[str, object] = {
        "initial_cash": config.initial_cash,
        "final_nav": ctx.report.final_nav,
        "total_trades": ctx.report.aggregated_trade_stats.total_trades,
        **(
            {"fill_count": len(ctx.report.fill_log)}
            if config.evidence_layout is not None
            else {}
        ),
        "sharpe_ratio": ctx.report.alpha_stats.sharpe_ratio,
        "max_drawdown": ctx.report.alpha_stats.max_drawdown,
        "period_start": ctx.report.period[0],
        "period_end": ctx.report.period[1],
        "pit_policy": (ctx.manifest.pit_policy if ctx.manifest is not None else ""),
        "pit_time_column": (
            ctx.manifest.pit_time_column if ctx.manifest is not None else ""
        ),
        "unsafe_time_policy": (
            ctx.manifest.unsafe_time_policy if ctx.manifest is not None else ""
        ),
        "knowledge_lag_days": (
            ctx.manifest.knowledge_lag_days if ctx.manifest is not None else None
        ),
        "strategy_promotion": strategy_promotion,
    }
    metadata.update(_resume_artifact_metadata(ctx.resume_provenance))

    created_at = datetime.now(UTC).isoformat()
    if layout is not None:
        try:
            package = _publish_report_directory(
                directory,
                write,
                ReportInstallation(
                    run_id=ctx.run_id,
                    strategy_id=config.strategy_id,
                    request_hash=ctx.request_hash,
                    run_config_hash=ctx.run_config_hash,
                    created_at=created_at,
                    terminal_status=ctx.terminal_status,
                    terminal_error=ctx.terminal_error,
                    metadata=metadata,
                    files={},
                ),
            )
            config.artifact_service.save_artifact(package.artifact())
        except (OSError, sqlite3.Error, pl.exceptions.PolarsError) as exc:
            raise AppProcessError(f"{REPORT_WRITE_FAILURE}: {exc}") from exc
        return

    config.artifact_service.save_artifact(
        StrategyArtifactRecord(
            artifact_id=f"artifact-{ctx.run_id}",
            strategy_id=config.strategy_id,
            run_id=ctx.run_id,
            artifact_type=ArtifactKind.BACKTEST_REPORT,
            file_path=str(directory),
            metadata=metadata,
            created_at=created_at,
        )
    )


_INSTALLATION_FILE = ".completion.json"


class ReportInstallation(BaseModel):
    """Durable registration input installed alongside the report bytes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    strategy_id: str
    request_hash: str
    run_config_hash: str
    created_at: str
    terminal_status: ReportTerminalStatus
    terminal_error: str
    metadata: dict[str, object]
    files: dict[str, str]

    def artifact(self) -> StrategyArtifactRecord:
        """Index the original package under the configured managed root."""
        return StrategyArtifactRecord(
            artifact_id=f"artifact-{self.run_id}",
            strategy_id=self.strategy_id,
            run_id=self.run_id,
            artifact_type=ArtifactKind.BACKTEST_REPORT,
            file_path=str(Path("backtest-reports") / self.run_id),
            metadata={**self.metadata, "report_files": self.files},
            created_at=self.created_at,
        )


def _read_installation(directory: Path) -> ReportInstallation:
    package = ReportInstallation.model_validate_json(
        (directory / _INSTALLATION_FILE).read_bytes()
    )
    if (
        "backtest_report.json" not in package.files
        or {path.name for path in directory.iterdir()}
        != {_INSTALLATION_FILE, *package.files}
        or any(
            Path(name).name != name
            or (path := directory / name).is_symlink()
            or not path.is_file()
            or sha256_file(path) != checksum
            for name, checksum in package.files.items()
        )
    ):
        raise AppProcessError(
            "backtest report installation has missing or changed files"
        )
    return package


def _stable_report_files(
    directory: Path, package: ReportInstallation
) -> dict[str, str]:
    """Discard only the generated manifest timestamp when comparing reruns."""
    payloads = dict(package.files)
    if "manifest.json" in payloads:
        manifest = cast(
            dict[str, object], json_loads((directory / "manifest.json").read_bytes())
        )
        manifest.pop("created_at", None)
        payloads["manifest.json"] = hashlib.sha256(
            json_dumps_bytes(manifest, sort_keys=True)
        ).hexdigest()
    return payloads


def _publish_report_directory(
    destination: Path,
    write: Callable[[Path], dict[str, Path]],
    package: ReportInstallation,
) -> ReportInstallation:
    """Expose the report, its tables and registration input in one rename."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".report-", dir=destination.parent
    ) as stage:
        staging = Path(stage) / "report"
        files = write(staging)
        report = json_loads(files["backtest_report"].read_bytes())
        if (
            not isinstance(report, dict)
            or cast(dict[str, object], report).get("run_id") != package.run_id
        ):
            raise AppProcessError("backtest report identity mismatch")
        for path in files.values():
            if path.suffix == ".parquet":
                pl.read_parquet_schema(path)
        package = package.model_copy(
            update={
                "files": {path.name: sha256_file(path) for path in files.values()},
            }
        )
        atomic_bytes_write(
            package.model_dump_json().encode(), staging / _INSTALLATION_FILE
        )
        try:
            staging.rename(destination)
        except OSError as exc:
            if exc.errno not in {errno.EEXIST, errno.ENOTEMPTY}:
                raise
            if not (destination / _INSTALLATION_FILE).is_file():
                raise AppProcessError(
                    f"Conflicting backtest report for {package.run_id}"
                    + ": missing registration evidence"
                ) from exc
            previous = _read_installation(destination)
            if previous.model_dump(
                mode="json", exclude={"created_at", "files"}
            ) != package.model_dump(
                mode="json", exclude={"created_at", "files"}
            ) or _stable_report_files(destination, previous) != _stable_report_files(
                staging, package
            ):
                raise AppProcessError(
                    f"Conflicting backtest report for {package.run_id}"
                ) from exc
            return previous
        return package


class RecoveredBacktestReport(NamedTuple):
    """Original return inputs and the report's restored business disposition."""

    status: ReportTerminalStatus
    initial_cash: float
    final_nav: float
    error_message: str


class BacktestReportRecovery(Protocol):
    """Reclaim an installed job report and return its original cash and NAV."""

    def __call__(
        self, run_id: str, request_hash: str, /
    ) -> RecoveredBacktestReport | None: ...


def recover_backtest_report(
    layout: ArtifactFileLayout,
    artifacts: StrategyArtifactService,
    runs: RunLifecycleService,
    run_id: str,
    request_hash: str,
) -> RecoveredBacktestReport | None:
    """Finish a previously installed report without rebuilding inputs or trading."""
    directory = layout.report_dir(run_id)
    if not directory.exists():
        return None
    if not (directory / _INSTALLATION_FILE).is_file():
        # A recorded old report can still be read. An unregistered old install
        # lacks the durable request identity needed to claim it.
        return None
    package = _read_installation(directory)
    run = runs.get_run(run_id)
    if run is None or not _matches_installed_run(package, run, request_hash):
        raise AppProcessError(f"Conflicting backtest report for {run_id}")
    totals = _installed_totals(package)
    current = _claim_report_completion(runs, run, package)
    try:
        artifacts.save_artifact(package.artifact())
        _restore_report_status(runs, current, package)
    except (OSError, sqlite3.Error) as exc:
        raise AppProcessError(f"{REPORT_WRITE_FAILURE}: {exc}") from exc
    return RecoveredBacktestReport(
        package.terminal_status, *totals, package.terminal_error
    )


def _installed_totals(package: ReportInstallation) -> tuple[float, float]:
    initial_cash = package.metadata.get("initial_cash")
    final_nav = package.metadata.get("final_nav")
    if not isinstance(initial_cash, (int, float)) or not isinstance(
        final_nav, (int, float)
    ):
        raise AppProcessError("installed backtest report has invalid return inputs")
    return initial_cash, final_nav


def _matches_installed_run(
    package: ReportInstallation,
    run: StrategyRunRecord,
    request_hash: str,
) -> bool:
    return (
        package.run_id == run.run_id
        and package.strategy_id == run.strategy_id
        and bool(request_hash)
        and package.request_hash == request_hash
        and package.run_config_hash
        == hashlib.sha256(run.config_json.encode()).hexdigest()
    )


def _claim_report_completion(
    runs: RunLifecycleService,
    run: StrategyRunRecord,
    package: ReportInstallation,
) -> StrategyRunRecord:
    interrupted = run.status == "failed" and run.error_message.startswith(
        REPORT_WRITE_FAILURE
    )
    if run.status == package.terminal_status and not interrupted:
        return run
    eligible = run.status in ("pending", "running") or interrupted
    claimed = eligible and (
        runs.mark_cancelled(run.run_id)
        if package.terminal_status == "cancelled"
        else runs.resume_report(run)
    )
    current = runs.get_run(run.run_id) if claimed else None
    if current is None or current.status not in ("running", package.terminal_status):
        raise AppProcessError(f"Backtest report retry could not claim {run.run_id}")
    return current


def _restore_report_status(
    runs: RunLifecycleService,
    run: StrategyRunRecord,
    package: ReportInstallation,
) -> None:
    if run.status == package.terminal_status:
        return
    match package.terminal_status:
        case "completed":
            applied = runs.mark_completed(run.run_id)
        case "cancelled":
            applied = runs.mark_cancelled(run.run_id)
        case "failed":
            applied = runs.mark_failed(run.run_id, package.terminal_error)
    if not applied:
        latest = runs.get_run(run.run_id)
        if latest is None or latest.status != package.terminal_status:
            raise AppProcessError(f"Backtest report status changed for {run.run_id}")


def _strategy_promotion_artifact(
    ctx: ArtifactPersistContext,
    config: ArtifactPersistConfig,
) -> dict[str, object]:
    """Build the launch research-promotion evidence block for a backtest report."""
    manifest = ctx.manifest
    strategy_version = (
        manifest.strategy_version
        if manifest is not None and manifest.strategy_version
        else config.strategy_version
    )
    base_spec_hash = (
        manifest.base_spec_hash if manifest is not None else config.base_spec_hash
    )
    spec_hash = manifest.spec_hash if manifest is not None else config.spec_hash
    parameter_hash = (
        manifest.parameter_hash if manifest is not None else config.parameter_hash
    )
    effective_parameters = (
        manifest.effective_parameters
        if manifest is not None
        else config.effective_parameters
    )
    research_snapshot_id = (
        manifest.research_snapshot_id
        if manifest is not None
        else config.research_snapshot_id
    )
    research_snapshot_manifest_hash = (
        manifest.research_snapshot_manifest_hash
        if manifest is not None
        else config.research_snapshot_manifest_hash
    )
    return {
        "strategy_id": config.strategy_id,
        "strategy_version": strategy_version,
        "code_version": _code_version(config, manifest),
        "data_catalog_identities": _data_catalog_identities(
            manifest,
            config.data_catalog_identities,
        ),
        "base_spec_hash": base_spec_hash,
        "spec_hash": spec_hash,
        "parameter_hash": parameter_hash,
        "effective_parameters": [
            {"path": item.path, "value": item.value} for item in effective_parameters
        ],
        "research_snapshot_id": research_snapshot_id,
        "research_snapshot_manifest_hash": research_snapshot_manifest_hash,
        "benchmark": (
            int(config.benchmark_id) if config.benchmark_id is not None else None
        ),
        "cost_model": _cost_model_metadata(ctx.report, config),
        "backtest_metrics": _backtest_metrics(ctx.report),
        "factor_report_refs": list(config.factor_report_refs),
        "recommendation_status": config.recommendation_status,
        "sample_pool": config.sample_pool,
    }


def _code_version(
    config: ArtifactPersistConfig,
    manifest: RunManifest | None,
) -> str:
    """Prefer explicit code version, then manifest spec hash, then strategy version."""
    if config.code_version:
        return config.code_version
    if manifest is not None and manifest.spec_hash:
        return manifest.spec_hash
    return config.spec_hash


def _data_catalog_identities(
    manifest: RunManifest | None,
    configured: tuple[str, ...],
) -> list[object]:
    """Keep the fixed publication and its structured source identities together."""
    if manifest is not None and manifest.input_ref_details:
        return [
            *configured,
            *(
                {
                    "instrument_id": int(ref.instrument_id),
                    "source": ref.source,
                    "source_snapshot_id": ref.source_snapshot_id,
                    "data_hash": ref.data_hash,
                    "date_range": list(ref.date_range),
                }
                for ref in manifest.input_ref_details
            ),
        ]
    return list(configured)


def _cost_model_metadata(
    report: BacktestReport,
    config: ArtifactPersistConfig,
) -> dict[str, object]:
    """Summarize the cost model and realized cost metrics used by the run."""
    alpha = getattr(report, "alpha_stats", None)
    return {
        "fee_model": config.fee_model_name,
        "slippage_model": config.slippage_model_name,
        "total_fees": getattr(alpha, "total_fees", 0.0),
        "cost_drag": getattr(alpha, "cost_drag", 0.0),
        "net_return_after_cost": getattr(alpha, "net_return_after_cost", 0.0),
    }


def _backtest_metrics(report: BacktestReport) -> dict[str, object]:
    """Summarize promotion-relevant backtest metrics."""
    alpha = getattr(report, "alpha_stats", None)
    period = getattr(report, "period", ("", ""))
    aggregated = getattr(report, "aggregated_trade_stats", None)
    return {
        "period_start": period[0],
        "period_end": period[1],
        "initial_cash": getattr(report, "initial_cash", 0.0),
        "final_nav": getattr(report, "final_nav", 0.0),
        "total_trades": getattr(aggregated, "total_trades", 0),
        "sharpe_ratio": getattr(alpha, "sharpe_ratio", 0.0),
        "max_drawdown": getattr(alpha, "max_drawdown", 0.0),
        "annualized_return": getattr(alpha, "annualized_return", 0.0),
    }


def _resume_artifact_metadata(
    provenance: Mapping[str, object] | None,
) -> dict[str, object]:
    """Map normalized report provenance into searchable artifact metadata."""
    if provenance is None:
        return {}
    return {
        "resume_from_run_id": provenance.get("from_run_id", ""),
        "resume_checkpoint_trade_date": provenance.get("checkpoint_trade_date", ""),
        "resume_checkpoint_completed_days": provenance.get(
            "checkpoint_completed_days",
            0,
        ),
        "resume_checkpoint_total_days": provenance.get("checkpoint_total_days", 0),
        "resume_checkpoint_nav": provenance.get("checkpoint_nav", 0.0),
        "resume_checkpoint_order_count": provenance.get("checkpoint_order_count", 0),
        "resume_checkpoint_fill_count": provenance.get("checkpoint_fill_count", 0),
        "resume_account_state_hash": provenance.get("account_state_hash", ""),
        "resume_settlement_state_hash": provenance.get("settlement_state_hash", ""),
        "resume_runtime_state_hash": provenance.get("runtime_state_hash", ""),
    }


def persist_daily_participation(
    data_feed: DataFeed,
    artifact_service: StrategyArtifactService | None,
    *,
    evidence_layout: ArtifactFileLayout | None,
    strategy_id: str,
    run_id: str,
    start_date: str,
    completed_days: set[str],
) -> None:
    """Keep completed session evidence distinct from unexecuted preflight rows."""
    if artifact_service is None or not isinstance(data_feed, ProviderBackedDataFeed):
        return
    if evidence_layout is None:
        # 装配缺口的证据丢失必须可见（正确性轴 F2）：不 raise——本函数在
        # engine finally 内执行，抛错会掩盖引擎自身的失败原因。
        logger.warning(
            "daily participation evidence dropped: artifact service present "
            + "without an evidence file layout",
            event="daily_participation_evidence_dropped",
            run_id=run_id,
        )
        return
    participation = data_feed.participation
    if participation is None:
        return
    rows = participation.filter(pl.col("trade_date") >= start_date).select(
        "instrument_id",
        "symbol",
        "trade_date",
        "status",
        "warmup_available",
        "warmup_required",
        *(
            ["execution_gap"]
            if "execution_gap" in participation.collect_schema()
            else []
        ),
        pl.col("execution_rule")
        if "execution_rule" in participation.collect_schema()
        else pl.lit(None, dtype=pl.String).alias("execution_rule"),
        pl.col("trade_date").is_in(sorted(completed_days)).alias("evaluated"),
    )
    # 同族大字段文件化（票 local-034）：全市场池成员×日行内联会超 SQLite 上限。
    directory = evidence_layout.artifact_dir(run_id, "daily_participation")
    artifact_id = f"{run_id}:daily_participation"
    decisions = data_feed.decision_participation(rows)
    if prior := artifact_service.get_artifact(artifact_id):
        _verify_replayed_participation(evidence_layout, prior, directory, decisions)
        return
    artifact_service.save_artifact(
        StrategyArtifactRecord(
            artifact_id=artifact_id,
            strategy_id=strategy_id,
            run_id=run_id,
            artifact_type=ArtifactKind.DAILY_PARTICIPATION,
            file_path=str(directory.relative_to(evidence_layout.root)),
            metadata={
                "evidence_files": {
                    "participation": save_participation_file(
                        directory,
                        decisions,
                    )
                }
            },
            created_at=datetime.now(UTC).isoformat(),
        )
    )


def _verify_replayed_participation(
    layout: ArtifactFileLayout,
    prior: StrategyArtifactRecord,
    directory: Path,
    decisions: pl.DataFrame | pl.LazyFrame,
) -> None:
    """Compare replay evidence without replacing any previously indexed file."""
    original = layout.resolve(prior)
    if original is None or Path(original.file_path) != directory.resolve():
        raise AppProcessError("Backtest takeover has no original daily participation")
    with tempfile.TemporaryDirectory(dir=directory.parent) as stage:
        identity = save_participation_file(Path(stage), decisions)
    path = directory / str(identity["file"])
    if (
        prior.metadata.get("evidence_files") != {"participation": identity}
        or path.is_symlink()
        or not path.is_file()
        or sha256_file(path) != identity["sha256"]
    ):
        raise AppProcessError(
            "Backtest takeover conflicts with original daily participation"
        )
