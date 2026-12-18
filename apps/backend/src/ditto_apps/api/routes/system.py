"""System routes shared by runtime and pure OpenAPI contract apps."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ditto_platform.foundation import logger
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ditto_apps.api.app_metadata import APP_VERSION, BuildMetadata
from ditto_apps.config.runtime import (
    ReadinessCheck,
    RuntimePaths,
    evaluate_runtime_readiness,
)
from ditto_apps.jobs.scheduler import EmbeddedWaveScheduler
from ditto_apps.models.system import (
    HealthResponse,
    ReadinessResponse,
    SystemStatusResponse,
)
from ditto_apps.registry.runtime_handles import (
    RuntimeDatabaseHandles,
    read_latest_backup_summary,
)

router = APIRouter()


def _scheduler_status_payload(request: Request) -> dict[str, Any]:
    scheduler = getattr(request.app.state, "wave_scheduler", None)
    if isinstance(scheduler, EmbeddedWaveScheduler):
        snap = scheduler.snapshot()
        return {
            "running": snap.running,
            "alive": snap.alive,
            "timezone": snap.timezone,
            "heartbeat_at": snap.heartbeat_at,
            "active_wave": snap.active_wave,
        }
    return {
        "running": False,
        "alive": False,
        "timezone": "Asia/Shanghai",
        "heartbeat_at": None,
        "active_wave": None,
    }


def _backup_status_payload(request: Request) -> dict[str, Any]:
    paths = getattr(request.app.state, "runtime_paths", None)
    state_root = paths.state_root if isinstance(paths, RuntimePaths) else None
    summary = read_latest_backup_summary(state_root)
    return {
        "status": summary.status,
        "profile": summary.profile,
        "last_backup_at": summary.created_at,
        "checked_at": summary.checked_at,
        "compressed_bytes": summary.compressed_bytes,
        "included_dbs": list(summary.included_dbs),
        "error": summary.error,
    }


@router.get("/", operation_id="system_root")
async def root() -> dict[str, str]:
    """根路径."""
    logger.info("Root endpoint accessed")
    return {"message": "Ditto Quant API", "version": APP_VERSION}


@router.get(
    "/healthz", response_model=HealthResponse, operation_id="system_health_check"
)
async def health_check(request: Request) -> dict[str, Any]:
    """Report process liveness with real scheduler & backup status."""
    logger.debug("Health check endpoint accessed", event="health_check")
    scheduler = _scheduler_status_payload(request)
    backup = _backup_status_payload(request)
    return {
        "status": "ok",
        "service": "ditto-api",
        "timestamp": time.time(),
        "features": {
            "scheduler": bool(scheduler["alive"]),
            "backup": backup["status"] in {"completed", "skipped_unchanged"},
        },
    }


@router.get(
    "/readyz",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse}},
    operation_id="system_readiness_check",
)
async def readiness_check(request: Request) -> JSONResponse:
    """Verify startup, filesystem roots, all 3 SQLite DBs, and scheduler heartbeat."""
    paths = getattr(request.app.state, "runtime_paths", None)
    runtime_paths = paths if isinstance(paths, RuntimePaths) else None
    initialized = bool(getattr(request.app.state, "runtime_initialized", False))
    checks = evaluate_runtime_readiness(
        runtime_paths,
        initialized=initialized,
    )

    handles = getattr(request.app.state, "runtime_handles", None)
    if isinstance(handles, RuntimeDatabaseHandles):
        db_probes = await asyncio.to_thread(handles.ping_all)
        for name, (ok, detail) in db_probes.items():
            checks[name] = ReadinessCheck(ok=ok, detail=detail)
    else:
        unavailable = ReadinessCheck(
            ok=False, detail="database handles not initialized"
        )
        checks["workstation_db"] = unavailable
        checks["reference_db"] = unavailable
        checks["lake_catalog_db"] = unavailable

    scheduler = getattr(request.app.state, "wave_scheduler", None)
    if isinstance(scheduler, EmbeddedWaveScheduler):
        alive = scheduler.is_alive()
        snap = scheduler.snapshot()
        detail = (
            f"running (heartbeat {snap.heartbeat_at})"
            if alive
            else "scheduler stopped or heartbeat stale"
        )
        checks["scheduler"] = ReadinessCheck(ok=alive, detail=detail)
    else:
        checks["scheduler"] = ReadinessCheck(
            ok=False, detail="scheduler not initialized"
        )

    ready = all(check.ok for check in checks.values())
    payload = ReadinessResponse.model_validate(
        {
            "status": "ready" if ready else "not_ready",
            "service": "ditto-api",
            "checks": {
                name: {"ok": check.ok, "detail": check.detail}
                for name, check in checks.items()
            },
        }
    )
    return JSONResponse(
        status_code=200 if ready else 503,
        content=payload.model_dump(mode="json"),
    )


@router.get(
    "/api/v1/status",
    response_model=SystemStatusResponse,
    operation_id="system_get_status",
)
async def get_status(request: Request) -> dict[str, Any]:
    """获取系统状态（含真实调度器与热备状态）。"""
    logger.info("Status endpoint accessed")
    metadata = getattr(request.app.state, "build_metadata", None)
    if not isinstance(metadata, BuildMetadata):
        raise RuntimeError(
            "system status requires verified build metadata from the composition root"
        )
    obs = request.app.state.settings.observability
    return {
        "status": "running",
        "version": APP_VERSION,
        "product_version": metadata.product_version,
        "git_sha": metadata.git_sha,
        "api_contract_version": metadata.api_contract_version,
        "api_contract_sha256": metadata.api_contract_sha256,
        "environment": request.app.state.settings.system.environment.value,
        "features": {
            "data_collection": True,
            "data_validation": True,
            "backtest": True,
            "trading": True,
        },
        "observability": {
            "level": obs.log_level,
            "structured": obs.log_format == "json",
        },
        "scheduler": _scheduler_status_payload(request),
        "backup": _backup_status_payload(request),
    }
