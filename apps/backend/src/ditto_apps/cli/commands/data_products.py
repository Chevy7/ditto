"""Guarded R2 data-product bootstrap and repair commands."""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
from datetime import date
from pathlib import Path
from typing import Any

import typer
from ditto_application.commands.data_product_operations import (
    DataProductOperation,
    confirm_data_product_operation,
    preview_data_product_operation,
)
from ditto_application.exceptions import (
    AppBuilderError,
    AppCommandError,
    AppProcessError,
    AppQueryError,
)
from ditto_application.processes.ingestion.prepare_history import (
    HistoryPreparationRequest,
    PrepareCanonicalHistory,
)
from ditto_application.queries.provider_snapshot import (
    ProviderSnapshotQuery,
    SnapshotReplayRequest,
)
from pydantic import TypeAdapter, ValidationError

from ditto_apps.cli.utils.output import output_json_dict
from ditto_apps.jobs.close_session import archive_closed_history, run_close_session
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.canonical_recovery import prune_canonical_orphans
from ditto_apps.registry.contexts.ingestion import create_ingestion_bundle

app = typer.Typer(help="R2 数据产品回补与修复")


@app.command("prepare-history")
def prepare_history(
    request_file: Path = typer.Argument(..., help="历史数据准备请求 JSON"),
) -> None:
    """从已有本地证据显式构建规范版本；不下载数据或启动回测。"""
    request = TypeAdapter(HistoryPreparationRequest).validate_json(
        request_file.read_bytes()
    )
    container = make_app_container()
    try:
        version_id = container.get(PrepareCanonicalHistory).run(request)
        output_json_dict({"data_version_id": version_id, "status": "completed"})
    finally:
        container.close()


@app.command("publish-closed-history")
def publish_closed_history(
    trade_date: str = typer.Option(..., "--date"),
    archive: bool = typer.Option(False, "--archive"),
) -> None:
    """Recheck the target day and extend the close release when qualified."""
    try:
        day = date.fromisoformat(trade_date)
        receipt = (
            archive_closed_history(day)
            if archive
            else run_close_session(day, reconcile_publication=True)
        )
    except (AppBuilderError, AppProcessError, ValueError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    result = receipt.model_dump(mode="json")
    if receipt.status == "published":
        result["status"] = "completed"
    output_json_dict(result)
    if receipt.status in {"waiting", "blocked"}:
        raise typer.Exit(1)


@app.command("canonical-orphans")
def canonical_orphans(
    apply: bool = typer.Option(
        False, "--apply", help="删除未登记的发布残留, 默认只列出"
    ),
) -> None:
    """List exact orphan paths; never delete registered versions or source evidence."""
    output_json_dict(prune_canonical_orphans(apply=apply))


@dataclass(frozen=True, slots=True)
class DataProductOperationOptions:
    """Execution-only options shared by the guarded operation entrypoints."""

    source: str = "tushare"
    start_date: str | None = None
    end_date: str | None = None
    parallel: int = 1
    instrument_ids: tuple[int, ...] = ()


def _required(value: str | None, option: str, operation: str) -> str:
    if value is None or not value.strip():
        raise AppCommandError(
            f"{option} is required to execute {operation}",
            command=f"execute_data_product_{operation}",
        )
    return value.strip()


def _result_payload(value: object) -> dict[str, Any]:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return {"result": str(value)}


def execute_data_product_operation(
    operation: DataProductOperation,
    dataset_id: str,
    options: DataProductOperationOptions,
) -> dict[str, Any]:
    """Execute one already-confirmed operation through application services."""
    with create_ingestion_bundle(source=options.source) as bundle:
        if operation == "bootstrap":
            result = bundle.backfill_manager.backfill_range(
                dataset=dataset_id,
                start_date=_required(
                    options.start_date,
                    "--start-date",
                    operation,
                ),
                end_date=_required(options.end_date, "--end-date", operation),
                parallel=options.parallel,
                instrument_ids=options.instrument_ids,
            )
        else:
            result = bundle.backfill_manager.backfill_missing(
                dataset=dataset_id,
                source=options.source,
                parallel=options.parallel,
            )
    return {"status": "completed", **_result_payload(result)}


def _run(
    operation: DataProductOperation,
    dataset_id: str,
    confirm: str | None,
    options: DataProductOperationOptions,
) -> None:
    preview = preview_data_product_operation(operation, dataset_id)
    if confirm is None:
        output_json_dict(asdict(preview))
        return
    try:
        confirm_data_product_operation(preview, confirm)
        result = execute_data_product_operation(
            operation,
            dataset_id,
            options,
        )
    except (AppCommandError, AppProcessError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    output_json_dict(result)
    failed_count = result.get("failed_count")
    if (
        operation in {"bootstrap", "repair"}
        and isinstance(failed_count, int)
        and failed_count > 0
    ):
        raise typer.Exit(1)


@app.command("bootstrap")
def bootstrap(
    dataset_id: str = typer.Argument(..., help="R2 数据产品 ID"),
    start_date: str | None = typer.Option(None, "--start-date"),
    end_date: str | None = typer.Option(None, "--end-date"),
    source: str = typer.Option("tushare", "--source"),
    parallel: int = typer.Option(1, "--parallel", min=1),
    instrument_id: list[int] | None = typer.Option(None, "--instrument-id"),
    confirm: str | None = typer.Option(None, "--confirm"),
) -> None:
    """Preview or execute a bounded historical bootstrap."""
    _run(
        "bootstrap",
        dataset_id,
        confirm,
        DataProductOperationOptions(
            source=source,
            start_date=start_date,
            end_date=end_date,
            parallel=parallel,
            instrument_ids=tuple(instrument_id or ()),
        ),
    )


@app.command("repair")
def repair(
    dataset_id: str = typer.Argument(..., help="R2 数据产品 ID"),
    source: str = typer.Option("tushare", "--source"),
    parallel: int = typer.Option(1, "--parallel", min=1),
    confirm: str | None = typer.Option(None, "--confirm"),
) -> None:
    """Preview or execute schedule-aware missing partition repair."""
    _run(
        "repair",
        dataset_id,
        confirm,
        DataProductOperationOptions(
            source=source,
            parallel=parallel,
        ),
    )


@app.command("read-snapshot")
def read_snapshot(snapshot_id: str = typer.Argument(...)) -> None:
    """Read completed immutable evidence for audit, without granting new eligibility."""
    container = make_app_container()
    try:
        contents = container.get(ProviderSnapshotQuery).read_for_audit(snapshot_id)
        output_json_dict(
            {
                "use": "audit",
                "snapshot": asdict(contents.snapshot),
                "previous_snapshot_id": contents.previous_snapshot_id,
                "observed_at": contents.observed_at,
                "rows": contents.frame.to_dicts(),
            }
        )
    except AppQueryError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    finally:
        container.close()


@app.command("replay-snapshots")
def replay_snapshots(
    request_file: Path = typer.Argument(..., exists=True, dir_okay=False),
) -> None:
    """Read qualified fields at explicit snapshot identities and PIT cutoffs."""
    container = make_app_container()
    try:
        request = TypeAdapter(SnapshotReplayRequest).validate_json(
            request_file.read_bytes()
        )
        result = container.get(ProviderSnapshotQuery).replay(request)
        output_json_dict(
            {
                "request": asdict(request),
                "readiness": asdict(result.readiness),
                "snapshots": {
                    key: frame.to_dicts() for key, frame in result.frames.items()
                },
            }
        )
    except (OSError, ValidationError, AppQueryError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    finally:
        container.close()


__all__ = [
    "DataProductOperationOptions",
    "app",
    "bootstrap",
    "execute_data_product_operation",
    "read_snapshot",
    "repair",
    "replay_snapshots",
]
