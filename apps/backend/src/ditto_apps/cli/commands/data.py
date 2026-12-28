"""Data Layer v2 CLI (`ditto data probe-proxy|doctor|wave|backup|bootstrap`)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import typer
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.cli_facade import (
    HealHolesOptions,
    LakeCliCredentials,
    build_cli_services,
    run_cli_bootstrap,
    run_cli_core_backup,
    run_cli_heal_holes,
    run_readonly_proxy_probe,
)

from ditto_apps.cli.validation import shanghai_today
from ditto_apps.registry.infra.config import (
    resolve_runtime_secret,
    resolve_workstation_sqlite_override_from_env,
)

__all__ = ["app"]

app = typer.Typer(
    name="data",
    help=(
        "Data Layer v2 数据湖运维命令 "
        "(probe-proxy / doctor / wave / backup / bootstrap / heal-holes)"
    ),
    no_args_is_help=True,
)


_MAX_FETCH_LANES = 8


def _resolve_fetch_lanes(explicit: int | None) -> int | None:
    if explicit is not None:
        return explicit
    raw = os.getenv("TUSHARE_FETCH_LANES", "").strip()
    if not raw:
        return None
    try:
        parsed = int(raw)
    except ValueError as exc:
        msg = (
            f"Invalid TUSHARE_FETCH_LANES={raw!r}; "
            f"expected integer in 1..{_MAX_FETCH_LANES}"
        )
        raise typer.BadParameter(msg) from exc
    if parsed < 1 or parsed > _MAX_FETCH_LANES:
        msg = (
            f"Invalid TUSHARE_FETCH_LANES={parsed}; "
            f"expected integer in 1..{_MAX_FETCH_LANES}"
        )
        raise typer.BadParameter(msg)
    return parsed


def _resolve_cli_credentials(
    *,
    data_root: Path | None = None,
    state_root: Path | None = None,
    rate_limit_profile: str | None = None,
    fetch_lanes: int | None = None,
) -> LakeCliCredentials:
    effective_profile = (
        rate_limit_profile
        if rate_limit_profile is not None and rate_limit_profile.strip()
        else os.getenv("TUSHARE_RATE_LIMIT_PROFILE", "")
    ).strip() or None
    return LakeCliCredentials(
        tushare_token=resolve_runtime_secret(
            "TUSHARE_TOKEN",
            "tushare",
            "token",
            data_root=data_root,
            state_root=state_root,
        ),
        fred_api_key=resolve_runtime_secret("FRED_API_KEY", "fred", "api_key"),
        http_base_url=os.getenv("TUSHARE_HTTP_BASE_URL") or None,
        fuyao_api_key=resolve_runtime_secret("FUYAO_API_KEY", "fuyao", "api_key"),
        twelvedata_api_key=(
            os.getenv("DITTO_DATA_TWELVEDATA_API_KEY")
            or resolve_runtime_secret("TWELVEDATA_API_KEY", "twelvedata", "api_key")
        ),
        rate_limit_profile=effective_profile,
        fetch_lanes=_resolve_fetch_lanes(fetch_lanes),
    )


@dataclass(frozen=True, slots=True)
class _CliStorageEnv:
    workstation_sqlite_path: Path | None
    enabled_dbs: tuple[str, ...] | None


def _resolve_cli_storage_env() -> _CliStorageEnv:
    raw_dbs = os.getenv("DITTO_BACKUP_ENABLED_DBS", "").strip()
    enabled_dbs = (
        tuple(token.strip() for token in raw_dbs.split(",") if token.strip())
        if raw_dbs
        else None
    )
    return _CliStorageEnv(
        workstation_sqlite_path=resolve_workstation_sqlite_override_from_env(),
        enabled_dbs=enabled_dbs,
    )


def _resolve_roots(
    data_root: Path | None,
    state_root: Path | None,
) -> tuple[Path, Path]:
    if data_root is None or state_root is None:
        typer.echo(
            "Error: explicit absolute --data-root and --state-root are required.",
            err=True,
        )
        raise typer.Exit(code=2)
    return data_root.expanduser(), state_root.expanduser()


@app.command("probe-proxy")
def probe_proxy_cmd(
    base_url: str = typer.Option(
        "https://t.xiaodefa.top/",
        "--base-url",
        help="Tushare proxy base URL",
    ),
    probe_date: str | None = typer.Option(
        None,
        "--date",
        help="Probe business date (YYYY-MM-DD, defaults to today)",
    ),
) -> None:
    """Run read-only M1 probe of the 5 candidate Tushare v2 endpoints."""
    token = resolve_runtime_secret("TUSHARE_TOKEN", "tushare", "token")
    if not token:
        typer.echo(
            "Error: TUSHARE_TOKEN is not configured in env or system keyring.",
            err=True,
        )
        raise typer.Exit(code=2)
    target_date = date.fromisoformat(probe_date) if probe_date else shanghai_today()
    summary = run_readonly_proxy_probe(
        base_url=base_url,
        token=token,
        probe_date=target_date,
    )
    typer.echo(json.dumps(summary, ensure_ascii=False, indent=2))


@app.command("doctor")
def doctor_cmd(
    data_root: Path = typer.Option(
        ..., "--data-root", help="Explicit absolute data root"
    ),
    state_root: Path = typer.Option(
        ..., "--state-root", help="Explicit absolute state root"
    ),
    reconcile_catalog: bool = typer.Option(
        False,
        "--reconcile-catalog",
        help=(
            "Scan physical Parquet files and repair drifted lake_catalog.sqlite "
            "generations/watermarks."
        ),
    ),
) -> None:
    """Run fast (<30s) Tier 1 Parquet + Tier 2 SQLite + backup integrity checks."""
    d_root, s_root = _resolve_roots(data_root, state_root)
    storage_env = _resolve_cli_storage_env()
    _, _, doctor, _ = build_cli_services(
        data_root=d_root,
        state_root=s_root,
        workstation_sqlite_path=storage_env.workstation_sqlite_path,
        enabled_dbs=storage_env.enabled_dbs,
    )
    report = doctor.run(reconcile_catalog=reconcile_catalog)
    payload = {
        "ok": report.ok,
        "checked_at": report.checked_at,
        "duration_ms": round(report.duration_ms, 2),
        "sqlite_integrity": report.sqlite_integrity,
        "sqlite_size_bytes": report.sqlite_size_bytes,
        "sqlite_within_budget": report.sqlite_within_budget,
        "latest_backup_valid": report.latest_backup_valid,
        "parquet_files_checked": report.parquet_files_checked,
        "parquet_errors": list(report.parquet_errors),
        "calendar_holes": [
            {
                "dataset_key": entry.dataset_key,
                "criticality_tier": entry.criticality_tier,
                "expected_sessions": entry.expected_sessions,
                "present_sessions": entry.present_sessions,
                "missing_count": len(entry.missing_sessions),
                "missing_sample": [d.isoformat() for d in entry.missing_sessions[:10]],
                "coverage_ratio": round(entry.coverage_ratio, 6),
            }
            for entry in report.calendar_holes
            if entry.missing_sessions
        ],
        "checks": [
            {
                "name": c.name,
                "status": c.status,
                "detail": c.detail,
                "duration_ms": round(c.duration_ms, 2),
            }
            for c in report.checks
        ],
    }
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    if not report.ok:
        raise typer.Exit(code=1)


@app.command("backup")
def backup_cmd(
    data_root: Path = typer.Option(
        ..., "--data-root", help="Explicit absolute data root"
    ),
    state_root: Path = typer.Option(
        ..., "--state-root", help="Explicit absolute state root"
    ),
) -> None:
    """Run verified workstation core hot backup via ``WorkstationBackupService``."""
    d_root, s_root = _resolve_roots(data_root, state_root)
    storage_env = _resolve_cli_storage_env()
    _, backup, _, _ = build_cli_services(
        data_root=d_root,
        state_root=s_root,
        workstation_sqlite_path=storage_env.workstation_sqlite_path,
        enabled_dbs=storage_env.enabled_dbs,
    )
    receipt = run_cli_core_backup(
        backup,
        enabled_dbs=storage_env.enabled_dbs,
        explicit_workstation_path=storage_env.workstation_sqlite_path is not None,
    )
    typer.echo(json.dumps(receipt.to_dict(), ensure_ascii=False, indent=2))


@app.command("wave")
def wave_cmd(
    wave: str = typer.Option(
        ...,
        "--wave",
        help="Wave name: wave4 | wave1 | wave2 | wave3 | weekly | monthly",
    ),
    target_date: str | None = typer.Option(
        None,
        "--date",
        help="Target business date (YYYY-MM-DD, defaults to today)",
    ),
    data_root: Path = typer.Option(
        ..., "--data-root", help="Explicit absolute data root"
    ),
    state_root: Path = typer.Option(
        ..., "--state-root", help="Explicit absolute state root"
    ),
    rate_limit_profile: str | None = typer.Option(
        None,
        "--rate-limit-profile",
        help=(
            "Tushare rate limit profile "
            "(free | paid | conservative | official_120 | official_15000; "
            "overrides TUSHARE_RATE_LIMIT_PROFILE)"
        ),
    ),
    fetch_lanes: int | None = typer.Option(
        None,
        "--fetch-lanes",
        min=1,
        max=8,
        help="Concurrent Tushare fetch lanes (1-8; overrides TUSHARE_FETCH_LANES)",
    ),
    allow_historical_rewrite: bool = typer.Option(
        False,
        "--allow-historical-rewrite",
        help="Explicit maintenance flag to bypass L1 historical tamper breaker",
    ),
) -> None:
    """Run one decoupled Data Layer v2 ingestion wave."""
    valid_waves = ("wave4", "wave1", "wave2", "wave3", "weekly", "monthly")
    if wave not in valid_waves:
        typer.echo(f"Error: wave must be one of {valid_waves}", err=True)
        raise typer.Exit(code=2)
    d_root, s_root = _resolve_roots(data_root, state_root)
    storage_env = _resolve_cli_storage_env()
    _, _, _, scheduler = build_cli_services(
        data_root=d_root,
        state_root=s_root,
        credentials=_resolve_cli_credentials(
            data_root=d_root,
            state_root=s_root,
            rate_limit_profile=rate_limit_profile,
            fetch_lanes=fetch_lanes,
        ),
        workstation_sqlite_path=storage_env.workstation_sqlite_path,
        enabled_dbs=storage_env.enabled_dbs,
    )
    resolved_target = (
        date.fromisoformat(target_date) if target_date else shanghai_today()
    )
    report = (
        scheduler.run_wave(
            wave,
            target_date=resolved_target,
            allow_historical_rewrite=True,
        )
        if allow_historical_rewrite
        else scheduler.run_wave(wave, target_date=resolved_target)
    )
    payload = {
        "wave": report.wave,
        "target_date": report.target_date.isoformat(),
        "duration_ms": round(report.duration_ms, 2),
        "failed_datasets": list(report.failed_datasets),
        "skipped_datasets": list(report.skipped_datasets),
        "backup_created": report.backup_created,
        "outcomes": [
            {
                "dataset_key": o.dataset_key,
                "status": o.status,
                "rows_written": o.rows_written,
                "duration_ms": round(o.duration_ms, 2),
                "error_message": o.error_message,
            }
            for o in report.outcomes
        ],
    }
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))


@app.command("bootstrap")
def bootstrap_cmd(
    start_year: int = typer.Option(
        2010, "--start-year", help="First year to bootstrap"
    ),
    end_year: int = typer.Option(
        shanghai_today().year, "--end-year", help="Last year to bootstrap"
    ),
    data_root: Path = typer.Option(
        ..., "--data-root", help="Explicit absolute data root"
    ),
    state_root: Path = typer.Option(
        ..., "--state-root", help="Explicit absolute state root"
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Validate roots, initialize SQLite state, and run doctor (no fetch)",
    ),
    rate_limit_profile: str | None = typer.Option(
        None,
        "--rate-limit-profile",
        help=(
            "Tushare rate limit profile "
            "(free | paid | conservative | official_120 | official_15000; "
            "overrides TUSHARE_RATE_LIMIT_PROFILE)"
        ),
    ),
    fetch_lanes: int | None = typer.Option(
        None,
        "--fetch-lanes",
        min=1,
        max=8,
        help="Concurrent Tushare fetch lanes (1-8; overrides TUSHARE_FETCH_LANES)",
    ),
    continue_on_error: bool = typer.Option(
        True,
        "--continue-on-error/--fail-fast",
        help=(
            "Isolate C2/C3 transient partition failures during pass 1 and "
            "run a lowered-concurrency pass-2 heal (C0/C1 always fail fast)"
        ),
    ),
) -> None:
    """Initialize explicit Data Layer v2 roots and run resumable bootstrap + doctor."""
    if end_year < start_year:
        typer.echo(
            f"Error: --end-year ({end_year}) must be >= --start-year ({start_year}).",
            err=True,
        )
        raise typer.Exit(code=2)
    d_root, s_root = _resolve_roots(data_root, state_root)
    storage_env = _resolve_cli_storage_env()
    if dry_run:
        sqlite_path, backup, doctor, _ = build_cli_services(
            data_root=d_root,
            state_root=s_root,
            workstation_sqlite_path=storage_env.workstation_sqlite_path,
            enabled_dbs=storage_env.enabled_dbs,
        )
        backup_receipt = run_cli_core_backup(
            backup,
            enabled_dbs=storage_env.enabled_dbs,
            explicit_workstation_path=storage_env.workstation_sqlite_path is not None,
        )
        doc_report = doctor.run()
        typer.echo(
            json.dumps(
                {
                    "mode": "dry_run",
                    "start_year": start_year,
                    "end_year": end_year,
                    "sqlite_path": str(sqlite_path),
                    "backup_path": str(backup_receipt.archive_path or ""),
                    "doctor_ok": doc_report.ok,
                    "doctor_duration_ms": round(doc_report.duration_ms, 2),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        if not doc_report.ok:
            raise typer.Exit(code=1)
        return
    try:
        sqlite_path, report = run_cli_bootstrap(
            data_root=d_root,
            state_root=s_root,
            start_year=start_year,
            end_year=end_year,
            credentials=_resolve_cli_credentials(
                data_root=d_root,
                state_root=s_root,
                rate_limit_profile=rate_limit_profile,
                fetch_lanes=fetch_lanes,
            ),
            workstation_sqlite_path=storage_env.workstation_sqlite_path,
            continue_on_error=continue_on_error,
        )
    except AppProcessError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(
        json.dumps(
            {
                "mode": "bootstrap",
                "start_year": start_year,
                "end_year": end_year,
                "sqlite_path": str(sqlite_path),
                "calendar_days_synced": report.calendar_days_synced,
                "instruments_synced": report.instruments_synced,
                "completed_partitions": report.completed_partitions,
                "skipped_from_checkpoint": report.skipped_from_checkpoint,
                "healed_partitions": report.healed_partitions,
                "degraded_datasets": list(report.degraded_datasets),
                "ok": report.ok,
                "failed_partitions": [
                    {
                        "dataset_key": gap.dataset_key,
                        "year": gap.year,
                        "error": gap.error,
                    }
                    for gap in report.failed_partitions
                ],
                "doctor_ok": report.doctor_report.ok,
                "doctor_duration_ms": round(report.doctor_report.duration_ms, 2),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if not report.ok:
        raise typer.Exit(code=1)


@app.command("heal-holes")
def heal_holes_cmd(  # noqa: PLR0913 — CLI 命令回调，参数由 Typer 注入
    data_root: Path = typer.Option(
        ..., "--data-root", help="Explicit absolute data root"
    ),
    state_root: Path = typer.Option(
        ..., "--state-root", help="Explicit absolute state root"
    ),
    datasets: str | None = typer.Option(
        None,
        "--datasets",
        help="Comma-separated dataset keys to audit/heal (defaults to all grid tables)",
    ),
    start_date: str | None = typer.Option(
        None, "--start-date", help="Optional lower date bound (YYYY-MM-DD)"
    ),
    end_date: str | None = typer.Option(
        None, "--end-date", help="Optional upper date bound (YYYY-MM-DD)"
    ),
    max_holes: int = typer.Option(
        60,
        "--max-holes",
        min=1,
        help="Maximum missing trading sessions to backfill in one run",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Audit missing sessions and print exact dates without fetching",
    ),
    rate_limit_profile: str | None = typer.Option(
        None,
        "--rate-limit-profile",
        help="Tushare rate limit profile (overrides TUSHARE_RATE_LIMIT_PROFILE)",
    ),
    fetch_lanes: int | None = typer.Option(
        None,
        "--fetch-lanes",
        min=1,
        max=8,
        help="Concurrent Tushare fetch lanes (1-8; overrides TUSHARE_FETCH_LANES)",
    ),
    allow_historical_rewrite: bool = typer.Option(
        False,
        "--allow-historical-rewrite",
        help="Explicit maintenance flag to bypass L1 historical tamper breaker",
    ),
) -> None:
    """Audit internal trading-calendar holes and idempotently backfill missing dates."""
    d_root, s_root = _resolve_roots(data_root, state_root)
    parsed_datasets = (
        tuple(token.strip() for token in datasets.split(",") if token.strip())
        if datasets
        else None
    )
    parsed_start = date.fromisoformat(start_date) if start_date else None
    parsed_end = date.fromisoformat(end_date) if end_date else None
    if parsed_start and parsed_end and parsed_end < parsed_start:
        typer.echo(
            f"Error: --end-date ({parsed_end}) must be >= "
            f"--start-date ({parsed_start}).",
            err=True,
        )
        raise typer.Exit(code=2)
    storage_env = _resolve_cli_storage_env()
    try:
        report = run_cli_heal_holes(
            data_root=d_root,
            state_root=s_root,
            options=HealHolesOptions(
                datasets=parsed_datasets,
                start_date=parsed_start,
                end_date=parsed_end,
                max_holes=max_holes,
                is_dry_run=dry_run,
                allow_historical_rewrite=allow_historical_rewrite,
            ),
            credentials=_resolve_cli_credentials(
                data_root=d_root,
                state_root=s_root,
                rate_limit_profile=rate_limit_profile,
                fetch_lanes=fetch_lanes,
            ),
            workstation_sqlite_path=storage_env.workstation_sqlite_path,
            enabled_dbs=storage_env.enabled_dbs,
        )
    except AppProcessError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    payload = {
        "ok": report.ok,
        "dry_run": report.is_dry_run,
        "total_detected_holes": report.total_detected_holes,
        "total_attempted_holes": report.total_attempted_holes,
        "total_healed_holes": report.total_healed_holes,
        "total_remaining_holes": report.total_remaining_holes,
        "capped_holes": report.capped_holes,
        "duration_ms": round(report.duration_ms, 2),
        "datasets": [
            {
                "dataset_key": item.dataset_key,
                "criticality_tier": item.criticality_tier,
                "detected_missing_dates": [
                    d.isoformat() for d in item.detected_missing_dates
                ],
                "healed_dates": [d.isoformat() for d in item.healed_dates],
                "failed_dates": [d.isoformat() for d in item.failed_dates],
                "remaining_missing_dates": [
                    d.isoformat() for d in item.remaining_missing_dates
                ],
                "error_messages": list(item.error_messages),
            }
            for item in report.datasets
        ],
    }
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    if not report.ok:
        raise typer.Exit(code=1)
