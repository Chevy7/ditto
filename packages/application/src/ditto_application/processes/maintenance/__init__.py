"""Maintenance processes (macOS LaunchAgent release precheck, cutover & rollback)."""

from __future__ import annotations

from ditto_application.processes.maintenance.macos_deploy import (
    ACTIVE_RELEASE_STATE_FILENAME,
    CURRENT_SUPPORTED_SQLITE_VERSIONS,
    RELEASE_MANIFEST_FILENAME,
    TARGET_CATALOG_VERSION,
    TARGET_REFERENCE_VERSION,
    TARGET_WORKSTATION_VERSION,
    MacOSCutoverReceipt,
    MacOSDeployError,
    MacOSDeployPrecheckReport,
    MacOSDeployRuntime,
    MacOSDeployTarget,
    MacOSReleaseManifest,
    execute_macos_cutover,
    execute_macos_rollback,
    read_release_manifest,
    read_sqlite_user_versions,
    render_launchd_plist,
    run_macos_deploy_precheck,
    verify_three_manifests_and_contract,
)

__all__ = [
    "ACTIVE_RELEASE_STATE_FILENAME",
    "CURRENT_SUPPORTED_SQLITE_VERSIONS",
    "RELEASE_MANIFEST_FILENAME",
    "TARGET_CATALOG_VERSION",
    "TARGET_REFERENCE_VERSION",
    "TARGET_WORKSTATION_VERSION",
    "MacOSCutoverReceipt",
    "MacOSDeployError",
    "MacOSDeployPrecheckReport",
    "MacOSDeployRuntime",
    "MacOSDeployTarget",
    "MacOSReleaseManifest",
    "execute_macos_cutover",
    "execute_macos_rollback",
    "read_release_manifest",
    "read_sqlite_user_versions",
    "render_launchd_plist",
    "run_macos_deploy_precheck",
    "verify_three_manifests_and_contract",
]
