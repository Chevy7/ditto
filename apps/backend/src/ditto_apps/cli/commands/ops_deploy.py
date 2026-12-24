"""CLI 运维命令 - 常开 Mac mini 可验证切版与防盲退回滚."""

from __future__ import annotations

import os
from pathlib import Path

import typer
from ditto_application.processes.maintenance.macos_deploy import (
    CURRENT_SUPPORTED_SQLITE_VERSIONS,
    MIN_SUPPORTED_SQLITE_VERSIONS,
    MacOSDeployError,
    MacOSDeployTarget,
    execute_macos_cutover,
    execute_macos_rollback,
    run_macos_deploy_precheck,
)
from ditto_platform.foundation import get_environment

from ditto_apps.cli.utils.output import output_json_dict
from ditto_apps.config import load_runtime_paths
from ditto_apps.registry.infra.workstation_storage import (
    WORKSTATION_BASELINE_VERSION,
    WORKSTATION_SCHEMA_VERSION,
)

__all__ = ["deploy_macos"]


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
    eff_data = eff_state if state_root is not None else paths.data_root
    target = MacOSDeployTarget(
        release_dir=release_dir,
        state_root=eff_state,
        config_root=paths.config_root,
        cache_root=paths.cache_root,
        plist_path=plist_path.expanduser(),
        port=port,
        data_root=eff_data,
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
    supported_versions = {
        **CURRENT_SUPPORTED_SQLITE_VERSIONS,
        "workstation": WORKSTATION_SCHEMA_VERSION,
    }
    min_versions = {
        **MIN_SUPPORTED_SQLITE_VERSIONS,
        "workstation": WORKSTATION_BASELINE_VERSION,
    }
    try:
        if mode_norm == "precheck":
            report = run_macos_deploy_precheck(
                release_dir=target.release_dir,
                state_root=target.state_root,
                data_root=target.data_root,
                git_sha=eff_sha or None,
                supported_sqlite_versions=supported_versions,
                min_supported_sqlite_versions=min_versions,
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
                supported_sqlite_versions=supported_versions,
                min_supported_sqlite_versions=min_versions,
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
