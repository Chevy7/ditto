"""Verifiable macOS LaunchAgent release precheck, cutover & anti-blind-rollback."""

from __future__ import annotations

import hashlib
import os
import plistlib
import sqlite3
import subprocess
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal
from xml.sax.saxutils import escape as xml_escape

from ditto_data.catalog.lake_catalog_store import (
    CATALOG_BASELINE_VERSION,
    CATALOG_SCHEMA_VERSION,
    LakeCatalogStore,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import (
    REFERENCE_BASELINE_VERSION,
    REFERENCE_SCHEMA_VERSION,
    ReferenceStore,
)
from ditto_platform.foundation import (
    SQLiteMigrationError,
    atomic_bytes_write,
    json_dumps_bytes,
    json_loads,
    open_sqlite_path,
    read_sqlite_user_version,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
)

from ditto_application.config.backup_spec import ditto_backup_layout
from ditto_application.exceptions import AppCommandError

__all__ = [
    "ACTIVE_RELEASE_STATE_FILENAME",
    "BASELINE_WORKSTATION_VERSION",
    "CURRENT_SUPPORTED_SQLITE_VERSIONS",
    "MIN_SUPPORTED_SQLITE_VERSIONS",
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

BASELINE_WORKSTATION_VERSION: Final[int] = 8
TARGET_WORKSTATION_VERSION: Final[int] = 9
TARGET_REFERENCE_VERSION: Final[int] = REFERENCE_SCHEMA_VERSION
TARGET_CATALOG_VERSION: Final[int] = CATALOG_SCHEMA_VERSION

MIN_SUPPORTED_SQLITE_VERSIONS: Final[dict[str, int]] = {
    "workstation": BASELINE_WORKSTATION_VERSION,
    "reference": REFERENCE_BASELINE_VERSION,
    "lake_catalog": CATALOG_BASELINE_VERSION,
}

CURRENT_SUPPORTED_SQLITE_VERSIONS: Final[dict[str, int]] = {
    "workstation": TARGET_WORKSTATION_VERSION,
    "reference": TARGET_REFERENCE_VERSION,
    "lake_catalog": TARGET_CATALOG_VERSION,
}
RELEASE_MANIFEST_FILENAME: Final[str] = "release-manifest.json"
ACTIVE_RELEASE_STATE_FILENAME: Final[str] = "macos_active_release.json"
_LAUNCHD_LABEL: Final[str] = "org.ditto.workstation"
_CORE_TIERS: Final[frozenset[str]] = frozenset({"C0", "C1"})
_DEFAULT_PORT: Final[int] = 8100
_HTTP_OK: Final[int] = 200

type CommandRunner = Callable[[Sequence[str]], tuple[int, str, str]]
type HttpJsonFetcher = Callable[[str], tuple[int, dict[str, object]]]
type DoctorRunner = Callable[[Path], tuple[bool, tuple[str, ...]]]


class MacOSDeployError(AppCommandError):
    """Fail-closed error raised during macOS deploy precheck, cutover, or rollback."""


def _default_run_cmd(argv: Sequence[str]) -> tuple[int, str, str]:
    proc = subprocess.run(  # noqa: S603 - explicit argv without shell
        list(argv),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _default_http_get_json(url: str) -> tuple[int, dict[str, object]]:
    req = urllib.request.Request(url, method="GET")  # noqa: S310 - loopback only
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:  # noqa: S310
            raw = resp.read()
            payload = json_loads(raw)
            return int(resp.status), payload if isinstance(payload, dict) else {}
    except urllib.error.HTTPError as exc:
        try:
            payload = json_loads(exc.read())
        except (OSError, ValueError):
            payload = {}
        return int(exc.code), payload if isinstance(payload, dict) else {}
    except OSError as exc:
        return 0, {"error": str(exc)}


@dataclass(frozen=True, slots=True)
class MacOSDeployTarget:
    """Paths and port identifying a macOS LaunchAgent deployment target."""

    release_dir: Path
    state_root: Path
    config_root: Path
    cache_root: Path
    plist_path: Path
    port: int = _DEFAULT_PORT
    data_root: Path | None = None


@dataclass(frozen=True, slots=True)
class MacOSDeployRuntime:
    """Injectable OS/HTTP/backup/doctor collaborators for macOS deployment."""

    run_cmd: CommandRunner = _default_run_cmd
    http_get_json: HttpJsonFetcher = _default_http_get_json
    backup_service: WorkstationBackupService | None = None
    doctor_runner: DoctorRunner | None = None
    retry_delay_seconds: float = 0.5


@dataclass(frozen=True, slots=True)
class MacOSReleaseManifest:
    """Immutable identity & schema-ceiling manifest written per candidate release."""

    product_version: str
    git_sha: str
    api_contract_sha256: str
    environment_lock_hash: str
    max_supported_sqlite_versions: dict[str, int]
    min_supported_sqlite_versions: dict[str, int] = field(default_factory=dict)
    pre_cutover_backup_path: str | None = None
    created_at: str = ""

    def to_dict(self) -> dict[str, object]:
        """Serialize manifest to JSON-ready dictionary."""
        return {
            "product_version": self.product_version,
            "git_sha": self.git_sha,
            "api_contract_sha256": self.api_contract_sha256,
            "environment_lock_hash": self.environment_lock_hash,
            "max_supported_sqlite_versions": dict(self.max_supported_sqlite_versions),
            "min_supported_sqlite_versions": dict(self.min_supported_sqlite_versions),
            "pre_cutover_backup_path": self.pre_cutover_backup_path,
            "created_at": self.created_at,
        }


@dataclass(frozen=True, slots=True)
class MacOSDeployPrecheckReport:
    """Structured pre-cutover readiness & compatibility verification report."""

    ok: bool
    product_version: str | None
    git_sha: str | None
    api_contract_sha256: str | None
    registered_dataset_count: int
    populated_dataset_count: int
    missing_core_datasets: tuple[str, ...]
    doctor_ok: bool
    doctor_failed_checks: tuple[str, ...]
    sqlite_versions: dict[str, int]
    max_supported_sqlite_versions: dict[str, int]
    errors: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        """Serialize precheck report to JSON-ready dictionary."""
        return {
            "ok": self.ok,
            "product_version": self.product_version,
            "git_sha": self.git_sha,
            "api_contract_sha256": self.api_contract_sha256,
            "registered_dataset_count": self.registered_dataset_count,
            "populated_dataset_count": self.populated_dataset_count,
            "missing_core_datasets": list(self.missing_core_datasets),
            "doctor_ok": self.doctor_ok,
            "doctor_failed_checks": list(self.doctor_failed_checks),
            "sqlite_versions": dict(self.sqlite_versions),
            "max_supported_sqlite_versions": dict(self.max_supported_sqlite_versions),
            "errors": list(self.errors),
        }


@dataclass(frozen=True, slots=True)
class MacOSCutoverReceipt:
    """Verifiable receipt emitted after macOS launchd cutover or safe rollback."""

    mode: Literal["cutover", "rollback"]
    release_dir: str
    plist_path: str
    port: int
    product_version: str
    git_sha: str
    api_contract_sha256: str
    pre_cutover_backup_path: str | None
    readyz_ok: bool
    status_git_sha: str
    scheduler_alive: bool
    sqlite_versions: dict[str, int]
    completed_at: str

    def to_dict(self) -> dict[str, object]:
        """Serialize cutover/rollback receipt to JSON-ready dictionary."""
        return {
            "mode": self.mode,
            "release_dir": self.release_dir,
            "plist_path": self.plist_path,
            "port": self.port,
            "product_version": self.product_version,
            "git_sha": self.git_sha,
            "api_contract_sha256": self.api_contract_sha256,
            "pre_cutover_backup_path": self.pre_cutover_backup_path,
            "readyz_ok": self.readyz_ok,
            "status_git_sha": self.status_git_sha,
            "scheduler_alive": self.scheduler_alive,
            "sqlite_versions": dict(self.sqlite_versions),
            "completed_at": self.completed_at,
        }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_three_manifests_and_contract(release_dir: Path) -> tuple[str, str]:
    """Verify 3-manifest version parity, OpenAPI SHA-256, and web dist presence."""
    root = release_dir.expanduser().resolve()
    root_pkg = root / "package.json"
    web_pkg = root / "apps" / "web" / "package.json"
    pyproject = root / "pyproject.toml"
    openapi = root / "contracts" / "openapi" / "v1.json"
    web_index = root / "apps" / "web" / "dist" / "index.html"

    for required in (root_pkg, web_pkg, pyproject, openapi, web_index):
        if not required.is_file():
            raise MacOSDeployError(
                f"Release artifact missing required file: {required}",
                code="MACOS_ARTIFACT_MISSING",
            )

    root_ver = str(json_loads(root_pkg.read_bytes()).get("version", "")).strip()
    web_ver = str(json_loads(web_pkg.read_bytes()).get("version", "")).strip()
    py_ver = str(
        tomllib.loads(pyproject.read_text(encoding="utf-8"))
        .get("project", {})
        .get("version", "")
    ).strip()

    if not root_ver or not (root_ver == web_ver == py_ver):
        raise MacOSDeployError(
            "Three-manifest version mismatch: "
            f"package.json={root_ver!r}, apps/web/package.json={web_ver!r}, "
            f"pyproject.toml={py_ver!r}",
            code="MACOS_MANIFEST_MISMATCH",
        )

    return root_ver, _sha256_file(openapi)


def read_sqlite_user_versions(state_root: Path) -> dict[str, int]:
    """Read on-disk ``PRAGMA user_version`` for all 3 active SQLite databases."""
    root = state_root.expanduser().resolve()
    paths = {
        "workstation": root / "workstation" / "workstation.sqlite",
        "reference": root / "reference" / "reference.sqlite",
        "lake_catalog": root / "catalog" / "lake_catalog.sqlite",
    }
    versions: dict[str, int] = {}
    for db_name, path in paths.items():
        if not path.is_file():
            continue
        try:
            with open_sqlite_path(path, readonly=True) as conn:
                versions[db_name] = read_sqlite_user_version(conn)
        except sqlite3.Error as exc:
            raise MacOSDeployError(
                f"Failed to read PRAGMA user_version from {path}: {exc}",
                code="MACOS_SQLITE_READ_ERROR",
            ) from exc
    return versions


def read_release_manifest(release_dir: Path) -> MacOSReleaseManifest:
    """Load ``release-manifest.json`` from a prepared release directory."""
    manifest_path = release_dir.expanduser().resolve() / RELEASE_MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise MacOSDeployError(
            f"Release manifest missing: {manifest_path}",
            code="MACOS_MANIFEST_MISSING",
        )
    raw = json_loads(manifest_path.read_bytes())
    if not isinstance(raw, dict):
        raise MacOSDeployError(
            f"Release manifest is not a JSON object: {manifest_path}",
            code="MACOS_MANIFEST_INVALID",
        )
    raw_versions = raw.get("max_supported_sqlite_versions")
    if not isinstance(raw_versions, dict) or not raw_versions:
        raise MacOSDeployError(
            f"Release manifest missing max_supported_sqlite_versions: {manifest_path}",
            code="MACOS_MANIFEST_INVALID",
        )
    raw_min_versions = raw.get("min_supported_sqlite_versions")
    min_versions = (
        {str(k): int(v) for k, v in raw_min_versions.items()}
        if isinstance(raw_min_versions, dict)
        else {}
    )
    return MacOSReleaseManifest(
        product_version=str(raw.get("product_version", "")),
        git_sha=str(raw.get("git_sha", "")),
        api_contract_sha256=str(raw.get("api_contract_sha256", "")),
        environment_lock_hash=str(raw.get("environment_lock_hash", "")),
        max_supported_sqlite_versions={str(k): int(v) for k, v in raw_versions.items()},
        min_supported_sqlite_versions=min_versions,
        pre_cutover_backup_path=(
            str(raw["pre_cutover_backup_path"])
            if raw.get("pre_cutover_backup_path") is not None
            else None
        ),
        created_at=str(raw.get("created_at", "")),
    )


def _check_catalog_watermarks(
    state_root: Path,
) -> tuple[int, tuple[str, ...]]:
    core = tuple(
        sorted(
            k
            for k, spec in LAKE_DATASET_SPECS.items()
            if spec.criticality_tier in _CORE_TIERS
        )
    )
    cat_db = state_root / "catalog" / "lake_catalog.sqlite"
    if not cat_db.is_file():
        return 0, core
    try:
        cat_store = LakeCatalogStore(state_root, read_only=True)
        watermarks = {wm.dataset_key: wm for wm in cat_store.list_watermarks()}
    except (FileNotFoundError, OSError, SQLiteMigrationError, sqlite3.Error):
        return 0, core
    populated = sum(
        1
        for k in LAKE_DATASET_SPECS
        if (wm := watermarks.get(k)) is not None and wm.row_count > 0
    )
    missing_core = tuple(
        sorted(
            k
            for k, spec in LAKE_DATASET_SPECS.items()
            if spec.criticality_tier in _CORE_TIERS
            and (
                (wm := watermarks.get(k)) is None
                or wm.row_count <= 0
                or wm.latest_business_date is None
            )
        )
    )
    return populated, missing_core


def _validate_sqlite_schema_versions(
    sqlite_versions: Mapping[str, int],
    *,
    max_versions: Mapping[str, int],
    min_versions: Mapping[str, int],
) -> list[str]:
    """Validate observed SQLite ``user_version`` values against release bounds."""
    errors: list[str] = []
    for db_name, current_ver in sqlite_versions.items():
        supported_max = max_versions.get(db_name)
        supported_min = min_versions.get(db_name)
        if supported_max is None:
            errors.append(
                f"{db_name}.sqlite PRAGMA user_version={current_ver} is absent from "
                "target release max_supported_sqlite_versions"
            )
        elif current_ver > supported_max:
            errors.append(
                f"{db_name}.sqlite PRAGMA user_version={current_ver} exceeds target "
                f"release max supported v{supported_max}"
            )
        elif current_ver < 0 or (
            supported_min is not None and current_ver < supported_min
        ):
            min_label = f"v{supported_min}" if supported_min is not None else "v0"
            errors.append(
                f"{db_name}.sqlite PRAGMA user_version={current_ver} is below target "
                f"release minimum supported baseline {min_label}"
            )
    return errors


def _run_doctor_precheck(
    resolved_state: Path,
    resolved_data: Path,
    doctor_runner: DoctorRunner | None,
) -> tuple[bool, tuple[str, ...]]:
    """Run ``DataLakeDoctor`` or an injected runner, mapping store errors to fail."""
    if doctor_runner is not None:
        return doctor_runner(resolved_state)
    try:
        doc_report = DataLakeDoctor(
            lake_reader=LakePartitionReader(resolved_data / "lake"),
            catalog_store=LakeCatalogStore(resolved_state, read_only=True),
            reference_store=ReferenceStore(resolved_state, read_only=True),
            backup_service=WorkstationBackupService(
                ditto_backup_layout(resolved_state)
            ),
        ).run()
        failed_checks = tuple(c.name for c in doc_report.checks if c.status == "fail")
        return doc_report.ok, failed_checks
    except (FileNotFoundError, OSError, SQLiteMigrationError, sqlite3.Error) as exc:
        return False, (f"doctor_init:{exc}",)


def run_macos_deploy_precheck(
    *,
    release_dir: Path,
    state_root: Path,
    data_root: Path | None = None,
    git_sha: str | None = None,
    supported_sqlite_versions: Mapping[str, int] | None = None,
    min_supported_sqlite_versions: Mapping[str, int] | None = None,
    doctor_runner: DoctorRunner | None = None,
    strict: bool = False,
) -> MacOSDeployPrecheckReport:
    """Run pre-cutover checks (manifests, SQLite versions, 39 datasets/C1, doctor)."""
    max_versions = dict(
        supported_sqlite_versions
        if supported_sqlite_versions is not None
        else CURRENT_SUPPORTED_SQLITE_VERSIONS
    )
    min_versions = dict(
        min_supported_sqlite_versions
        if min_supported_sqlite_versions is not None
        else MIN_SUPPORTED_SQLITE_VERSIONS
    )
    errors: list[str] = []
    product_version: str | None = None
    contract_sha: str | None = None

    try:
        product_version, contract_sha = verify_three_manifests_and_contract(release_dir)
    except MacOSDeployError as exc:
        errors.append(str(exc))

    resolved_state = state_root.expanduser().resolve()
    resolved_data = (
        data_root.expanduser().resolve() if data_root is not None else resolved_state
    )

    sqlite_versions = read_sqlite_user_versions(resolved_state)
    schema_version_errors = _validate_sqlite_schema_versions(
        sqlite_versions,
        max_versions=max_versions,
        min_versions=min_versions,
    )
    errors.extend(schema_version_errors)

    populated_count, missing_core = _check_catalog_watermarks(resolved_state)
    if missing_core:
        errors.append(
            "Missing core (C0/C1) dataset watermarks in lake_catalog: "
            f"{', '.join(missing_core)}"
        )

    doctor_ok, failed_checks = _run_doctor_precheck(
        resolved_state, resolved_data, doctor_runner
    )
    if not doctor_ok:
        errors.append(
            f"DataLakeDoctor failed checks: {', '.join(failed_checks) or 'unknown'}"
        )

    report = MacOSDeployPrecheckReport(
        ok=not errors,
        product_version=product_version,
        git_sha=git_sha,
        api_contract_sha256=contract_sha,
        registered_dataset_count=len(LAKE_DATASET_SPECS),
        populated_dataset_count=populated_count,
        missing_core_datasets=missing_core,
        doctor_ok=doctor_ok,
        doctor_failed_checks=failed_checks,
        sqlite_versions=sqlite_versions,
        max_supported_sqlite_versions=max_versions,
        errors=tuple(errors),
    )
    if strict and not report.ok:
        if schema_version_errors:
            code = "MACOS_SQLITE_VERSION_INCOMPATIBLE"
        elif missing_core:
            code = "MACOS_CORE_WATERMARK_MISSING"
        elif not doctor_ok:
            code = "MACOS_DOCTOR_FAILED"
        else:
            code = "MACOS_PRECHECK_FAILED"
        raise MacOSDeployError("; ".join(report.errors), code=code)
    return report


def _merge_existing_custom_env(rendered_bytes: bytes, existing_plist: Path) -> bytes:
    """Carry forward custom operator env vars not managed by the release template."""
    if not existing_plist.is_file():
        return rendered_bytes
    try:
        rendered_obj = plistlib.loads(rendered_bytes)
        existing_obj = plistlib.loads(existing_plist.read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return rendered_bytes
    if not isinstance(rendered_obj, dict) or not isinstance(existing_obj, dict):
        return rendered_bytes
    rendered_env = rendered_obj.get("EnvironmentVariables")
    existing_env = existing_obj.get("EnvironmentVariables")
    if not isinstance(rendered_env, dict) or not isinstance(existing_env, dict):
        return rendered_bytes
    added = False
    for key, val in existing_env.items():
        if key not in rendered_env:
            rendered_env[key] = val
            added = True
    return plistlib.dumps(rendered_obj) if added else rendered_bytes


def render_launchd_plist(
    *,
    template_path: Path,
    output_plist: Path,
    values: Mapping[str, str],
    port: int = _DEFAULT_PORT,
    run_cmd: CommandRunner = _default_run_cmd,
) -> Path:
    """Render macOS LaunchAgent plist, preserve custom env, lint temp, then install."""
    content = template_path.read_text(encoding="utf-8")
    for placeholder, replacement in values.items():
        content = content.replace(placeholder, xml_escape(replacement))
    if port != _DEFAULT_PORT:
        content = content.replace(
            f"<string>{_DEFAULT_PORT}</string>", f"<string>{port}</string>"
        )
    if "__DITTO_" in content:
        raise MacOSDeployError(
            "Unresolved __DITTO_*__ placeholder remained in rendered plist",
            code="MACOS_PLIST_INCOMPLETE",
        )
    rendered_bytes = _merge_existing_custom_env(content.encode("utf-8"), output_plist)
    output_plist.parent.mkdir(parents=True, exist_ok=True)
    tmp_plist = output_plist.with_name(f".{output_plist.name}.tmp.{os.getpid()}")
    try:
        atomic_bytes_write(rendered_bytes, tmp_plist)
        tmp_plist.chmod(0o600)
        rc, _out, err = run_cmd(("plutil", "-lint", str(tmp_plist)))
        if rc != 0:
            raise MacOSDeployError(
                f"plutil -lint rejected rendered plist: {err.strip() or rc}",
                code="MACOS_PLIST_INVALID",
            )
        tmp_plist.replace(output_plist)
    finally:
        tmp_plist.unlink(missing_ok=True)
    return output_plist


def _verify_live_endpoints(
    *,
    port: int,
    expected_git_sha: str,
    http_get_json: HttpJsonFetcher,
    max_attempts: int = 10,
    retry_delay_seconds: float = 0.5,
) -> tuple[bool, str, bool]:
    base_url = f"http://127.0.0.1:{port}"
    last_err = "no response"
    for attempt in range(max_attempts):
        ready_code, ready_body = http_get_json(f"{base_url}/readyz")
        status_code, status_body = http_get_json(f"{base_url}/api/v1/system/status")
        if ready_code == _HTTP_OK and status_code == _HTTP_OK:
            ready_ok = str(ready_body.get("status", "")) == "ready"
            actual_sha = str(status_body.get("git_sha", ""))
            sched = status_body.get("scheduler")
            sched_alive = bool(isinstance(sched, dict) and sched.get("alive"))
            if ready_ok and actual_sha == expected_git_sha and sched_alive:
                return True, actual_sha, True
            last_err = (
                f"ready_ok={ready_ok}, git_sha={actual_sha!r} "
                f"(expected {expected_git_sha!r}), scheduler_alive={sched_alive}"
            )
        else:
            last_err = f"readyz={ready_code}, status={status_code}"
        if attempt + 1 < max_attempts and retry_delay_seconds > 0:
            time.sleep(retry_delay_seconds)
    raise MacOSDeployError(
        f"Post-cutover live verification failed on port {port}: {last_err}",
        code="MACOS_LIVE_VERIFY_FAILED",
    )


def _kickstart_launchd(
    *,
    plist_path: Path,
    run_cmd: CommandRunner,
    retry_delay_seconds: float = 0.5,
    max_unload_attempts: int = 20,
) -> None:
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{_LAUNCHD_LABEL}"
    run_cmd(("launchctl", "bootout", target))
    # macOS launchctl bootout tears down asynchronously; wait until print reports gone
    # so immediate bootstrap does not fail with "Bootstrap failed: 5".
    for attempt in range(max_unload_attempts):
        rc_print, _pout, _perr = run_cmd(("launchctl", "print", target))
        if rc_print != 0:
            break
        if attempt + 1 < max_unload_attempts and retry_delay_seconds > 0:
            time.sleep(retry_delay_seconds)
    rc_boot, _out, err_boot = run_cmd(
        ("launchctl", "bootstrap", domain, str(plist_path))
    )
    if rc_boot != 0:
        rc_kick, _kout, kerr = run_cmd(("launchctl", "kickstart", "-k", target))
        if rc_kick != 0:
            raise MacOSDeployError(
                "launchctl bootstrap/kickstart failed: "
                f"{err_boot.strip()} / {kerr.strip()}",
                code="MACOS_LAUNCHD_FAILED",
            )


def _build_plist_values(
    *,
    release_dir: Path,
    state_root: Path,
    config_root: Path,
    cache_root: Path,
    manifest: MacOSReleaseManifest,
) -> dict[str, str]:
    return {
        "__DITTO_BIN__": str(release_dir / ".venv" / "bin" / "ditto"),
        "__DITTO_WEB_DIST_DIR__": str(release_dir / "apps" / "web" / "dist"),
        "__DITTO_CONFIG_ROOT__": str(config_root),
        "__DITTO_STATE_ROOT__": str(state_root),
        "__DITTO_CACHE_ROOT__": str(cache_root),
        "__DITTO_LOG_DIR__": str(state_root / "logs"),
        "__DITTO_PRODUCT_VERSION__": manifest.product_version,
        "__DITTO_GIT_SHA__": manifest.git_sha,
        "__DITTO_API_CONTRACT_SHA256__": manifest.api_contract_sha256,
        "__DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH__": manifest.environment_lock_hash,
    }


def _active_release_state_path(state_root: Path) -> Path:
    return state_root / "runtime" / ACTIVE_RELEASE_STATE_FILENAME


def _write_active_release_state(
    *,
    state_root: Path,
    release_dir: Path,
    manifest: MacOSReleaseManifest,
) -> None:
    payload = {
        "active_release_dir": str(release_dir),
        "product_version": manifest.product_version,
        "git_sha": manifest.git_sha,
        "pre_cutover_backup_path": manifest.pre_cutover_backup_path,
        "max_supported_sqlite_versions": dict(manifest.max_supported_sqlite_versions),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    state_path = _active_release_state_path(state_root)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_bytes_write(json_dumps_bytes(payload, indent=2, sort_keys=True), state_path)


def _read_active_pre_cutover_backup_path(state_root: Path) -> str | None:
    state_path = _active_release_state_path(state_root)
    if not state_path.is_file():
        return None
    try:
        raw = json_loads(state_path.read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    backup_ref = raw.get("pre_cutover_backup_path")
    return str(backup_ref) if isinstance(backup_ref, str) and backup_ref else None


def _activate_release_plist_and_verify(
    *,
    mode: Literal["cutover", "rollback"],
    release_dir: Path,
    target: MacOSDeployTarget,
    manifest: MacOSReleaseManifest,
    runtime: MacOSDeployRuntime,
    sqlite_versions: dict[str, int] | None = None,
) -> MacOSCutoverReceipt:
    sr = target.state_root.expanduser().resolve()
    cr = target.config_root.expanduser().resolve()
    cache = target.cache_root.expanduser().resolve()
    template = release_dir / "deploy" / "macos" / "org.ditto.workstation.plist.template"
    render_launchd_plist(
        template_path=template,
        output_plist=target.plist_path,
        values=_build_plist_values(
            release_dir=release_dir,
            state_root=sr,
            config_root=cr,
            cache_root=cache,
            manifest=manifest,
        ),
        port=target.port,
        run_cmd=runtime.run_cmd,
    )
    _kickstart_launchd(
        plist_path=target.plist_path,
        run_cmd=runtime.run_cmd,
        retry_delay_seconds=runtime.retry_delay_seconds,
    )
    ready_ok, actual_sha, sched_alive = _verify_live_endpoints(
        port=target.port,
        expected_git_sha=manifest.git_sha,
        http_get_json=runtime.http_get_json,
        retry_delay_seconds=runtime.retry_delay_seconds,
    )
    return MacOSCutoverReceipt(
        mode=mode,
        release_dir=str(release_dir),
        plist_path=str(target.plist_path),
        port=target.port,
        product_version=manifest.product_version,
        git_sha=manifest.git_sha,
        api_contract_sha256=manifest.api_contract_sha256,
        pre_cutover_backup_path=manifest.pre_cutover_backup_path,
        readyz_ok=ready_ok,
        status_git_sha=actual_sha,
        scheduler_alive=sched_alive,
        sqlite_versions=(
            sqlite_versions
            if sqlite_versions is not None
            else read_sqlite_user_versions(sr)
        ),
        completed_at=datetime.now(UTC).isoformat(),
    )


def execute_macos_cutover(
    target: MacOSDeployTarget,
    *,
    git_sha: str,
    environment_lock_hash: str = "unknown",
    supported_sqlite_versions: Mapping[str, int] | None = None,
    min_supported_sqlite_versions: Mapping[str, int] | None = None,
    runtime: MacOSDeployRuntime | None = None,
) -> MacOSCutoverReceipt:
    """Run strict precheck, core hot backup, manifest write, launchd switch & verify."""
    rt = runtime or MacOSDeployRuntime()
    rel = target.release_dir.expanduser().resolve()
    sr = target.state_root.expanduser().resolve()

    precheck = run_macos_deploy_precheck(
        release_dir=rel,
        state_root=sr,
        data_root=target.data_root,
        git_sha=git_sha,
        supported_sqlite_versions=supported_sqlite_versions,
        min_supported_sqlite_versions=min_supported_sqlite_versions,
        doctor_runner=rt.doctor_runner,
        strict=True,
    )
    if precheck.product_version is None or precheck.api_contract_sha256 is None:
        raise MacOSDeployError(
            "Precheck did not resolve product version or OpenAPI contract SHA-256",
            code="MACOS_PRECHECK_FAILED",
        )

    bk_svc = rt.backup_service or WorkstationBackupService(ditto_backup_layout(sr))
    bk_receipt = bk_svc.backup(profile="core", force=True)
    if (
        bk_receipt.status not in {"completed", "skipped_unchanged"}
        or bk_receipt.archive_path is None
    ):
        raise MacOSDeployError(
            f"Pre-cutover core backup failed: status={bk_receipt.status}",
            code="MACOS_BACKUP_FAILED",
        )

    resolved_min_versions = dict(
        min_supported_sqlite_versions
        if min_supported_sqlite_versions is not None
        else MIN_SUPPORTED_SQLITE_VERSIONS
    )
    manifest = MacOSReleaseManifest(
        product_version=precheck.product_version,
        git_sha=git_sha,
        api_contract_sha256=precheck.api_contract_sha256,
        environment_lock_hash=environment_lock_hash,
        max_supported_sqlite_versions=precheck.max_supported_sqlite_versions,
        min_supported_sqlite_versions=resolved_min_versions,
        pre_cutover_backup_path=str(bk_receipt.archive_path),
        created_at=datetime.now(UTC).isoformat(),
    )
    atomic_bytes_write(
        json_dumps_bytes(manifest.to_dict(), indent=2, sort_keys=True),
        rel / RELEASE_MANIFEST_FILENAME,
    )
    _write_active_release_state(state_root=sr, release_dir=rel, manifest=manifest)
    return _activate_release_plist_and_verify(
        mode="cutover",
        release_dir=rel,
        target=target,
        manifest=manifest,
        runtime=rt,
    )


def execute_macos_rollback(
    target: MacOSDeployTarget,
    *,
    runtime: MacOSDeployRuntime | None = None,
) -> MacOSCutoverReceipt:
    """Safely roll back to ``target.release_dir``; hard-block schema downgrades."""
    rt = runtime or MacOSDeployRuntime()
    prev_rel = target.release_dir.expanduser().resolve()
    sr = target.state_root.expanduser().resolve()

    prev_manifest = read_release_manifest(prev_rel)
    current_versions = read_sqlite_user_versions(sr)

    incompatible: list[str] = []
    for db_name, current_ver in current_versions.items():
        prev_max = prev_manifest.max_supported_sqlite_versions.get(db_name)
        prev_min = prev_manifest.min_supported_sqlite_versions.get(db_name)
        if prev_max is None:
            incompatible.append(
                f"{db_name}.sqlite on disk is v{current_ver} but is absent from "
                "previous release max_supported_sqlite_versions"
            )
        elif current_ver > prev_max:
            incompatible.append(
                f"{db_name}.sqlite on disk is v{current_ver} > "
                f"previous release max v{prev_max}"
            )
        elif current_ver < 0 or (prev_min is not None and current_ver < prev_min):
            min_label = f"v{prev_min}" if prev_min is not None else "v0"
            incompatible.append(
                f"{db_name}.sqlite on disk is v{current_ver} < "
                f"previous release minimum baseline {min_label}"
            )
    if incompatible:
        archive_ref = (
            _read_active_pre_cutover_backup_path(sr)
            or "<pre-cutover-core-backup.tar.gz>"
        )
        backup_hint = (
            f"ditto ops restore-workstation --archive {archive_ref} --state-root {sr}"
        )
        raise MacOSDeployError(
            "Blind binary rollback blocked due to SQLite schema upgrade: "
            f"{'; '.join(incompatible)}. "
            f"Restore the pre-cutover backup first via: {backup_hint}",
            code="MACOS_ROLLBACK_SCHEMA_INCOMPATIBLE",
        )

    _write_active_release_state(
        state_root=sr, release_dir=prev_rel, manifest=prev_manifest
    )
    return _activate_release_plist_and_verify(
        mode="rollback",
        release_dir=prev_rel,
        target=target,
        manifest=prev_manifest,
        runtime=rt,
        sqlite_versions=current_versions,
    )
