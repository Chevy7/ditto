"""System routes shared by runtime and pure OpenAPI contract apps."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ditto_platform.foundation import logger
from ditto_platform.foundation.storage.workstation_backup import (
    latest_workstation_backup_receipt,
)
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
from ditto_apps.registry.runtime_handles import RuntimeDatabaseHandles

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
    if not isinstance(paths, RuntimePaths):
        return {
            "status": "never_run",
            "profile": None,
            "last_backup_at": None,
            "checked_at": None,
            "compressed_bytes": None,
            "included_dbs": [],
            "error": None,
        }
    receipt = latest_workstation_backup_receipt(paths.state_root)
    if receipt is None:
        return {
            "status": "never_run",
            "profile": None,
            "last_backup_at": None,
            "checked_at": None,
            "compressed_bytes": None,
            "included_dbs": [],
            "error": None,
        }
    raw_status = str(receipt.get("status", "never_run"))
    status = (
        raw_status
        if raw_status in {"completed", "skipped_unchanged", "failed"}
        else "never_run"
    )
    raw_dbs = receipt.get("included_dbs")
    included_dbs = [str(item) for item in raw_dbs] if isinstance(raw_dbs, list) else []
    raw_compressed = receipt.get("compressed_bytes")
    compressed_bytes = int(raw_compressed) if isinstance(raw_compressed, int) else None
    return {
        "status": status,
        "profile": str(receipt["profile"]) if receipt.get("profile") else None,
        "last_backup_at": (
            str(receipt["created_at"]) if receipt.get("created_at") else None
        ),
        "checked_at": (
            str(receipt["checked_at"]) if receipt.get("checked_at") else None
        ),
        "compressed_bytes": compressed_bytes,
        "included_dbs": included_dbs,
        "error": str(receipt["error"]) if receipt.get("error") else None,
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
        checks["metadata_db"] = unavailable
        checks["trading_db"] = unavailable
        checks["state_db"] = unavailable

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
