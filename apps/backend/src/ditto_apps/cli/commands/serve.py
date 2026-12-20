"""Single-process Ditto workstation server command (`ditto serve`)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import granian
import typer
from granian.constants import Interfaces

from ditto_apps.config.runtime import (
    MAX_WORKSTATION_PORT,
    MIN_WORKSTATION_PORT,
    RuntimeConfigurationError,
    resolve_web_dist_dir,
    resolve_workstation_port,
)
from ditto_apps.registry.infra.config import preload_runtime_secrets


def _apply_serve_root_env(
    ctx: typer.Context,
    *,
    data_root: str | None,
    state_root: str | None,
) -> None:
    """Resolve and export explicit ``--state-root`` / ``--data-root`` overrides."""
    ctx_data_root = ctx.obj.get("data_root") if isinstance(ctx.obj, dict) else None
    resolved_data_root = data_root or (
        str(ctx_data_root) if isinstance(ctx_data_root, str) and ctx_data_root else None
    )
    if state_root is not None and state_root.strip():
        os.environ["DITTO_STATE_ROOT"] = str(
            Path(state_root.strip()).expanduser().resolve(strict=False)
        )
    if resolved_data_root is not None and resolved_data_root.strip():
        os.environ["DITTO_DATA_ROOT"] = str(
            Path(resolved_data_root.strip()).expanduser().resolve(strict=False)
        )


def serve(
    ctx: typer.Context,
    host: Annotated[
        str,
        typer.Option("--host", help="监听地址 (默认仅 loopback 127.0.0.1)"),
    ] = "127.0.0.1",
    port: Annotated[
        int | None,
        typer.Option(
            "--port",
            min=MIN_WORKSTATION_PORT,
            max=MAX_WORKSTATION_PORT,
            help="监听端口 (默认 8100, 可通过 DITTO_PORT 覆写)",
        ),
    ] = None,
    data_root: Annotated[
        str | None,
        typer.Option(
            "--data-root",
            help="可选 Parquet 数据湖父目录 (可独立于 --state-root 挂载外置盘)",
        ),
    ] = None,
    state_root: Annotated[
        str | None,
        typer.Option(
            "--state-root",
            help="可选 SQLite 与运行态根目录 (默认读取 DITTO_STATE_ROOT)",
        ),
    ] = None,
    web_dist: Annotated[
        str | None,
        typer.Option(
            "--web-dist",
            help="可选静态 Web 构建产物目录 (含 index.html); 设置后同进程托管前端",
        ),
    ] = None,
    workers: Annotated[
        int,
        typer.Option("--workers", help="工作进程数 (单进程架构固定为 1)"),
    ] = 1,
) -> None:
    """启动单进程 Ditto 工作台服务（API + 嵌入式 APScheduler + 可选静态前端）。"""
    if workers != 1:
        typer.echo(
            "Ditto requires single-worker mode (--workers 1) to prevent SQLite and "
            "embedded scheduler contention.",
            err=True,
        )
        raise typer.Exit(code=2)

    if port is None:
        try:
            listen_port = resolve_workstation_port()
        except (RuntimeConfigurationError, ValueError) as exc:
            raise typer.BadParameter(
                str(exc),
                param_hint="'--port' / DITTO_PORT",
            ) from exc
    else:
        listen_port = port

    if web_dist is not None:
        raw = web_dist.strip()
        if not raw:
            typer.echo(
                "Invalid --web-dist directory: value must not be blank.",
                err=True,
            )
            raise typer.Exit(code=2)
        resolved_str = str(Path(raw).expanduser().resolve())
        try:
            validated = resolve_web_dist_dir({"DITTO_WEB_DIST_DIR": resolved_str})
        except RuntimeConfigurationError as exc:
            typer.echo(f"Invalid --web-dist directory: {exc}", err=True)
            raise typer.Exit(code=2) from exc
        if validated is not None:
            os.environ["DITTO_WEB_DIST_DIR"] = str(validated)
    else:
        try:
            resolve_web_dist_dir(os.environ)
        except RuntimeConfigurationError as exc:
            typer.echo(f"Invalid DITTO_WEB_DIST_DIR: {exc}", err=True)
            raise typer.Exit(code=2) from exc

    _apply_serve_root_env(ctx, data_root=data_root, state_root=state_root)
    preload_runtime_secrets()
    granian.Granian(
        "ditto_apps.main:app",
        address=host,
        port=listen_port,
        interface=Interfaces.ASGI,
        workers=1,
    ).serve()
