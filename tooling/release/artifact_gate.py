"""Build, inspect, scan, and smoke the two independently deployable artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from tooling.release.environment_identity import environment_identity
from tooling.release.trivy_ignore import assert_suppressions_current

_SYFT = "ghcr.io/anchore/syft:v1.51.1@sha256:95fe0835e5bebc6f8b1f8acef68d47d63d594ef4c0f25c097ff853b23cbac74c"  # noqa: E501
_TRIVY = "ghcr.io/aquasecurity/trivy:0.74.0@sha256:62b1e65e8869bc4b4c6aa4fa2b21595256c7c2f6018a9d9ad61caf87187c1969"  # noqa: E501
_BUILDX_CACHE_SCOPE_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
_WEB_SBOM_CONTAINER_PATH = "/work/ditto-web.spdx.json"
_TEMPORARY_REPORT_FILENAMES = (
    "image-id.txt",
    "ditto-backend.syft.json",
    "trivy-backend.json",
    "trivy-web.json",
)
_MANAGED_OUTPUT_FILENAMES = (
    "SHA256SUMS",
    "ditto-image.tar",
    "ditto-web.tar",
    "ditto-backend.spdx.json",
    "ditto-web.spdx.json",
    *_TEMPORARY_REPORT_FILENAMES,
)
_GIT_SHA_LENGTH = 40
_HTTP_OK = 200
_OFFLINE_READINESS_VALUE = "ci-smoke-offline-credential"
_DOCKER_PROBE_TIMEOUT_SECONDS = 30
_GIT_TIMEOUT_SECONDS = 30
_DOCKER_BUILD_TIMEOUT_SECONDS = 30 * 60
_DOCKER_EXPORT_TIMEOUT_SECONDS = 10 * 60
_SCANNER_TIMEOUT_SECONDS = 20 * 60
_DOCKER_CONTROL_TIMEOUT_SECONDS = 60
_WEB_METADATA_MAX_BYTES = 64 * 1024
_WEB_METADATA_FILENAME = "ditto-build-metadata.json"
_WEB_ARTIFACT_SPDX_ID = "SPDXRef-Ditto-Web-Artifact"


class ArtifactGateError(RuntimeError):
    """Raised when an artifact cannot be built or independently verified."""


@dataclass(frozen=True, slots=True)
class ReleaseCoordinates:
    """Identity shared by every independently deployable release artifact."""

    product_version: str
    git_sha: str
    api_contract_version: str
    api_contract_sha256: str


def _executable(name: str) -> str:
    executable = shutil.which(name)
    if executable is None:
        raise ArtifactGateError(f"required executable is unavailable: {name}")
    return executable


def _run(
    command: list[str],
    *,
    cwd: Path,
    timeout_seconds: int,
    capture_output: bool = False,
) -> str:
    try:
        result = subprocess.run(  # noqa: S603
            command,
            cwd=cwd,
            check=False,
            capture_output=capture_output,
            text=capture_output,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as error:
        raise ArtifactGateError(
            f"artifact command timed out after {timeout_seconds}s: "
            + shlex.join(command)
        ) from error
    if result.returncode != 0:
        details = result.stderr.strip() if capture_output else ""
        raise ArtifactGateError(
            f"artifact command failed ({result.returncode}): {shlex.join(command)}"
            + (f"\n{details}" if details else "")
        )
    return result.stdout.strip() if capture_output else ""


def _container_name(root: Path, purpose: str) -> str:
    workspace_digest = hashlib.sha256(str(root).encode()).hexdigest()[:12]
    return f"ditto-{purpose}-{workspace_digest}"


def _remove_container(docker: str, root: Path, name: str) -> None:
    try:
        _run(
            [docker, "rm", "--force", name],
            cwd=root,
            capture_output=True,
            timeout_seconds=_DOCKER_CONTROL_TIMEOUT_SECONDS,
        )
    except ArtifactGateError as error:
        if "No such container" not in str(error):
            raise


def _run_ephemeral_container(
    docker: str,
    root: Path,
    *,
    purpose: str,
    arguments: Sequence[str],
    timeout_seconds: int,
) -> None:
    name = _container_name(root, purpose)
    _remove_container(docker, root, name)
    primary_error: BaseException | None = None
    with tempfile.TemporaryDirectory(prefix=f"{name}-") as temporary:
        cidfile = Path(temporary) / "container.cid"
        try:
            _run(
                [
                    docker,
                    "run",
                    "--name",
                    name,
                    "--cidfile",
                    str(cidfile),
                    *arguments,
                ],
                cwd=root,
                timeout_seconds=timeout_seconds,
            )
        except BaseException as error:
            primary_error = error
            raise
        finally:
            _cleanup_after_container(
                docker,
                root,
                name,
                primary_error=primary_error,
            )


def _docker_user_arguments() -> list[str]:
    if not hasattr(os, "getuid") or not hasattr(os, "getgid"):
        return []
    return ["--user", f"{os.getuid()}:{os.getgid()}"]


def _syft_sandbox_arguments() -> list[str]:
    """Keep offline scans unprivileged with disposable extraction/cache space."""
    return [
        "--network",
        "none",
        *_docker_user_arguments(),
        "--tmpfs",
        "/scratch:rw,nosuid,nodev,mode=1777",
        "--env",
        "TMPDIR=/scratch",
        "--env",
        "HOME=/scratch",
        "--env",
        "XDG_CACHE_HOME=/scratch/.cache",
        "--env",
        "SYFT_CHECK_FOR_APP_UPDATE=false",
    ]


def _trivy_arguments(
    output: Path,
    workspace: Path,
    *,
    subcommand: str,
    report_filename: str,
    target_args: Sequence[str],
) -> list[str]:
    """
    Gate only on fixable HIGH/CRITICAL findings.

    `--ignore-unfixed` 是业界标准做法：发行版暂无修复版本的系统包 CVE
    会在修复发布后随基础镜像 digest 重 pin 重新进入门禁；对无修复项
    硬性 exit 1 会让门禁在 Debian 修复窗口内对所有构建不可通过（PR #373）。
    仓库根 `.trivyignore` 只放带 `# exp:` 过期注释的用户批准临时抑制（#378）；
    上游就绪或过期后条目必须移除，门禁即自动恢复。
    """
    return [
        "--volume",
        "ditto-trivy-cache:/root/.cache/trivy",
        "--volume",
        f"{output}:/work",
        "--volume",
        f"{workspace / '.trivyignore'}:/work/.trivyignore:ro",
        _TRIVY,
        subcommand,
        "--format",
        "json",
        "--output",
        f"/work/{report_filename}",
        "--exit-code",
        "1",
        "--severity",
        "HIGH,CRITICAL",
        "--ignore-unfixed",
        "--ignorefile",
        "/work/.trivyignore",
        *target_args,
    ]


def _trivy_backend_arguments(output: Path, workspace: Path) -> list[str]:
    """Scan the exported backend OCI image archive for fixable HIGH/CRITICAL CVEs."""
    return _trivy_arguments(
        output,
        workspace,
        subcommand="image",
        report_filename="trivy-backend.json",
        target_args=("--input", "/work/ditto-image.tar"),
    )


def _trivy_web_sbom_arguments(output: Path, workspace: Path) -> list[str]:
    """Scan the bound Web SPDX SBOM for fixable HIGH/CRITICAL vulnerabilities."""
    return _trivy_arguments(
        output,
        workspace,
        subcommand="sbom",
        report_filename="trivy-web.json",
        target_args=("--list-all-pkgs", _WEB_SBOM_CONTAINER_PATH),
    )


def _verify_web_trivy_report(path: Path, *, package_manifest: Path) -> None:
    report = _json_object(path.read_bytes(), label="trivy web report")
    artifact_name = report.get("ArtifactName")
    artifact_type = report.get("ArtifactType")
    if artifact_name != _WEB_SBOM_CONTAINER_PATH or artifact_type != "spdx":
        raise ArtifactGateError(
            "trivy web report subject is invalid: "
            + f"ArtifactName={artifact_name!r}, ArtifactType={artifact_type!r}"
        )
    results = report.get("Results")
    if not isinstance(results, list) or not results:
        raise ArtifactGateError(
            "trivy web report decoded zero SBOM results; refusing vacuous pass"
        )
    scanned_packages: set[str] = set()
    for entry in results:
        if not isinstance(entry, dict):
            continue
        packages = entry.get("Packages")
        if not isinstance(packages, list):
            continue
        for package in packages:
            if isinstance(package, dict) and isinstance(package.get("Name"), str):
                scanned_packages.add(package["Name"])
    _, _, direct_dependencies = _web_package_metadata(package_manifest)
    missing = sorted(direct_dependencies.difference(scanned_packages))
    if missing:
        raise ArtifactGateError(
            "trivy web report did not scan direct runtime dependencies: "
            + ", ".join(missing)
        )
    sys.stdout.write(
        f"trivy web sbom verified: {artifact_name} ({len(scanned_packages)} packages)\n"
    )


def _docker_build_arguments(
    docker: str,
    *,
    image_tag: str,
    image_id_file: Path,
    release: ReleaseCoordinates,
    environment_lock_sha: str,
    buildx_cache_scope: str | None,
) -> list[str]:
    if not image_tag or any(char.isspace() for char in image_tag):
        raise ArtifactGateError(f"invalid image tag: {image_tag!r}")
    command = [docker]
    if buildx_cache_scope is not None:
        if _BUILDX_CACHE_SCOPE_PATTERN.fullmatch(buildx_cache_scope) is None:
            raise ArtifactGateError(
                f"invalid buildx cache scope: {buildx_cache_scope!r}"
            )
        command.extend(
            [
                "buildx",
                "build",
                "--platform",
                "linux/amd64",
                "--pull",
                "--load",
                "--provenance=false",
                "--sbom=false",
                "--cache-from",
                f"type=gha,scope={buildx_cache_scope}",
                "--cache-to",
                f"type=gha,mode=max,scope={buildx_cache_scope}",
            ]
        )
    else:
        command.extend(["build", "--platform", "linux/amd64", "--pull"])
    command.extend(
        [
            "--iidfile",
            str(image_id_file),
            "--file",
            "deploy/docker/Dockerfile",
            "--tag",
            image_tag,
            "--build-arg",
            f"DITTO_PRODUCT_VERSION={release.product_version}",
            "--build-arg",
            f"DITTO_GIT_SHA={release.git_sha}",
            "--build-arg",
            f"DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH={environment_lock_sha}",
            "--build-arg",
            f"DITTO_API_CONTRACT_VERSION={release.api_contract_version}",
            "--build-arg",
            f"DITTO_API_CONTRACT_SHA256={release.api_contract_sha256}",
            ".",
        ]
    )
    return command


def _resolve_output_dir(workspace: Path, output_dir: Path | None) -> Path:
    if output_dir is None:
        return workspace / "dist"
    expanded = output_dir.expanduser()
    if expanded.is_absolute():
        return expanded.resolve()
    return (workspace / expanded).resolve()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_release_input(source: Path, destination: Path) -> None:
    if source.is_symlink():
        raise ArtifactGateError(f"release input cannot be a symlink: {source}")
    try:
        resolved_source = source.resolve(strict=True)
    except OSError as error:
        raise ArtifactGateError(f"release input is unavailable: {source}") from error
    if not resolved_source.is_file():
        raise ArtifactGateError(f"release input must be a regular file: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    current = destination.parent
    while current != current.parent:
        if current.is_symlink():
            raise ArtifactGateError(
                f"release input destination cannot contain a symlink: {destination}"
            )
        current = current.parent
    if destination.is_symlink():
        raise ArtifactGateError(
            f"release input destination cannot be a symlink: {destination}"
        )
    shutil.copyfile(resolved_source, destination)


def _release_identity(root: Path) -> tuple[str, str, str]:
    git = _executable("git")
    dirty = _run(
        [git, "status", "--porcelain=v1", "--untracked-files=all"],
        cwd=root,
        capture_output=True,
        timeout_seconds=_GIT_TIMEOUT_SECONDS,
    )
    if dirty:
        raise ArtifactGateError(
            "release source tree is dirty; commit or remove tracked/untracked changes"
        )
    workspace = json.loads((root / "package.json").read_text(encoding="utf-8"))
    if not isinstance(workspace, dict) or not isinstance(workspace.get("version"), str):
        raise ArtifactGateError("root package.json must declare a string version")
    git_sha = _run(
        [git, "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        timeout_seconds=_GIT_TIMEOUT_SECONDS,
    )
    if len(git_sha) != _GIT_SHA_LENGTH or any(
        character not in "0123456789abcdef" for character in git_sha
    ):
        raise ArtifactGateError("Git HEAD is not a full lowercase SHA-1")
    contract_sha = _sha256(root / "contracts" / "openapi" / "v1.json")
    return workspace["version"], git_sha, contract_sha


def _normalized_web_tar(web_dist: Path, output: Path, *, timestamp: int) -> None:
    if not web_dist.is_dir():
        raise ArtifactGateError("Web production build is unavailable")

    def normalize(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = 0
        info.gid = 0
        info.uname = ""
        info.gname = ""
        info.mtime = timestamp
        return info

    with tarfile.open(output, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for path in sorted(web_dist.rglob("*")):
            archive.add(
                path,
                arcname=path.relative_to(web_dist).as_posix(),
                recursive=False,
                filter=normalize,
            )


def _json_object(payload: bytes, *, label: str) -> dict[str, object]:
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ArtifactGateError(f"{label} contains duplicate field: {key}")
            result[key] = value
        return result

    try:
        value = json.loads(payload, object_pairs_hook=unique_object)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ArtifactGateError(f"{label} is not valid UTF-8 JSON") from error
    if not isinstance(value, dict):
        raise ArtifactGateError(f"{label} must be a JSON object")
    return value


def _expected_web_identity(release: ReleaseCoordinates) -> dict[str, str]:
    return {
        "apiContractSha256": release.api_contract_sha256,
        "apiContractVersion": release.api_contract_version,
        "gitSha": release.git_sha,
        "productVersion": release.product_version,
    }


def _verify_web_artifact_metadata(
    web_tar: Path,
    *,
    release: ReleaseCoordinates,
) -> None:
    try:
        with tarfile.open(web_tar, mode="r:") as archive:
            matches = [
                member
                for member in archive.getmembers()
                if member.name == _WEB_METADATA_FILENAME
            ]
            if len(matches) != 1:
                qualifier = "missing" if not matches else "duplicate"
                raise ArtifactGateError(
                    f"Web artifact build metadata is {qualifier}: "
                    + _WEB_METADATA_FILENAME
                )
            member = matches[0]
            if not member.isfile() or member.size > _WEB_METADATA_MAX_BYTES:
                raise ArtifactGateError(
                    "Web artifact build metadata must be a bounded regular file"
                )
            stream = archive.extractfile(member)
            if stream is None:
                raise ArtifactGateError("Web artifact build metadata is unreadable")
            payload = stream.read(_WEB_METADATA_MAX_BYTES + 1)
    except (OSError, tarfile.TarError) as error:
        raise ArtifactGateError("Web artifact tar is unreadable") from error

    document = _json_object(payload, label="Web artifact build metadata")
    required_fields = {
        "apiContractSha256",
        "apiContractVersion",
        "gitSha",
        "productVersion",
        "schema",
        "schemaVersion",
    }
    optional_fields = {"compatibilityPolicy"}
    actual_fields = set(document)
    if not required_fields.issubset(actual_fields) or not actual_fields.issubset(
        required_fields | optional_fields
    ):
        raise ArtifactGateError("Web artifact build metadata fields are invalid")
    if document["schema"] != "ditto.web-build-metadata":
        raise ArtifactGateError("Web artifact build metadata schema is invalid")
    if type(document["schemaVersion"]) is not int or document["schemaVersion"] != 1:
        raise ArtifactGateError("Web artifact build metadata schema version is invalid")
    for field, expected in _expected_web_identity(release).items():
        if document[field] != expected:
            raise ArtifactGateError(
                f"Web artifact build metadata {field} does not match release identity"
            )


def _stage_web_dependency_metadata(workspace: Path, destination: Path) -> None:
    for relative in ("package.json", "apps/web/package.json", "bun.lock"):
        _copy_release_input(workspace / relative, destination / relative)


def _canonicalize_spdx_sbom(sbom_path: Path, *, label: str) -> None:
    document = _json_object(sbom_path.read_bytes(), label=label)
    spdx_version = document.get("spdxVersion")
    packages = document.get("packages")
    if (
        not isinstance(spdx_version, str)
        or not spdx_version.startswith("SPDX-2.")
        or not isinstance(packages, list)
        or not packages
    ):
        raise ArtifactGateError(f"{label} must be a non-empty SPDX 2.x document")
    sbom_path.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _web_package_metadata(package_manifest: Path) -> tuple[str, str, set[str]]:
    manifest = _json_object(
        package_manifest.read_bytes(),
        label="Web package manifest",
    )
    dependencies = manifest.get("dependencies")
    if not isinstance(dependencies, dict) or not dependencies:
        raise ArtifactGateError("Web package manifest dependencies must be non-empty")
    direct_dependencies = {
        name
        for name, constraint in dependencies.items()
        if isinstance(name, str) and name and isinstance(constraint, str) and constraint
    }
    if direct_dependencies != set(dependencies):
        raise ArtifactGateError("Web package manifest direct dependencies are invalid")
    package_name = manifest.get("name")
    package_version = manifest.get("version")
    if not isinstance(package_name, str) or not package_name:
        raise ArtifactGateError("Web package manifest name must be non-empty")
    if not isinstance(package_version, str) or not package_version:
        raise ArtifactGateError("Web package manifest version must be non-empty")
    return package_name, package_version, direct_dependencies


def _web_dependency_ids(
    packages: list[object], direct_dependencies: set[str]
) -> dict[str, str]:
    dependency_ids: dict[str, str] = {}
    existing_ids: set[str] = set()
    for index, package in enumerate(packages):
        if not isinstance(package, dict):
            raise ArtifactGateError(f"Web SBOM package[{index}] must be an object")
        name = package.get("name")
        spdx_id = package.get("SPDXID")
        if not isinstance(name, str) or not isinstance(spdx_id, str):
            raise ArtifactGateError(
                f"Web SBOM package[{index}] requires name and SPDXID"
            )
        if spdx_id in existing_ids:
            raise ArtifactGateError(f"Web SBOM contains duplicate SPDXID: {spdx_id}")
        existing_ids.add(spdx_id)
        if name in direct_dependencies and name not in dependency_ids:
            dependency_ids[name] = spdx_id
    missing = sorted(direct_dependencies.difference(dependency_ids))
    if missing:
        raise ArtifactGateError(
            "Web SBOM is missing direct runtime dependencies: " + ", ".join(missing)
        )
    if _WEB_ARTIFACT_SPDX_ID in existing_ids:
        raise ArtifactGateError("Web SBOM already contains reserved artifact SPDXID")
    return dependency_ids


def _web_artifact_package(
    *, web_tar: Path, package_name: str, package_version: str
) -> dict[str, object]:
    return {
        "SPDXID": _WEB_ARTIFACT_SPDX_ID,
        "checksums": [
            {
                "algorithm": "SHA256",
                "checksumValue": _sha256(web_tar),
            }
        ],
        "copyrightText": "NOASSERTION",
        "downloadLocation": "NOASSERTION",
        "filesAnalyzed": False,
        "licenseConcluded": "NOASSERTION",
        "licenseDeclared": "NOASSERTION",
        "name": f"{package_name}-artifact",
        "versionInfo": package_version,
    }


def _bind_and_verify_web_sbom(
    sbom_path: Path,
    *,
    web_tar: Path,
    package_manifest: Path,
) -> None:
    document = _json_object(
        sbom_path.read_bytes(),
        label="Web SPDX SBOM",
    )
    spdx_version = document.get("spdxVersion")
    if not isinstance(spdx_version, str) or not spdx_version.startswith("SPDX-2."):
        raise ArtifactGateError("Web SBOM must be an SPDX 2.x JSON document")
    packages = document.get("packages")
    if not isinstance(packages, list) or not packages:
        raise ArtifactGateError("Web SBOM packages must be non-empty")
    package_name, package_version, direct_dependencies = _web_package_metadata(
        package_manifest
    )
    dependency_ids = _web_dependency_ids(packages, direct_dependencies)
    packages.append(
        _web_artifact_package(
            web_tar=web_tar,
            package_name=package_name,
            package_version=package_version,
        )
    )
    document["documentDescribes"] = [_WEB_ARTIFACT_SPDX_ID]
    relationships = document.get("relationships")
    if relationships is None:
        relationships = []
        document["relationships"] = relationships
    if not isinstance(relationships, list):
        raise ArtifactGateError("Web SBOM relationships must be an array")
    relationships.extend(
        {
            "relatedSpdxElement": dependency_ids[name],
            "relationshipType": "DEPENDS_ON",
            "spdxElementId": _WEB_ARTIFACT_SPDX_ID,
        }
        for name in sorted(dependency_ids)
    )
    sbom_path.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _verify_live_runtime_config(web_dist: Path) -> None:
    raw = json.loads(
        (web_dist / "ditto-runtime-config.json").read_text(encoding="utf-8")
    )
    if raw != {
        "schemaVersion": 1,
        "runtime": "live",
        "apiOrigin": "http://127.0.0.1:8000",
    }:
        raise ArtifactGateError(
            "Web release runtime config is not the safe live default"
        )


def _start_smoke_container(
    docker: str,
    root: Path,
    *,
    name: str,
    cidfile: Path,
    image: str,
) -> None:
    container_id = _run(
        [
            docker,
            "run",
            "--detach",
            "--name",
            name,
            "--cidfile",
            str(cidfile),
            "--env",
            f"TUSHARE_TOKEN={_OFFLINE_READINESS_VALUE}",
            "--publish",
            "127.0.0.1::8000",
            image,
        ],
        cwd=root,
        capture_output=True,
        timeout_seconds=_DOCKER_CONTROL_TIMEOUT_SECONDS,
    )
    if not cidfile.is_file():
        raise ArtifactGateError("container runtime did not materialize cidfile")
    recorded_id = cidfile.read_text(encoding="utf-8").strip()
    if not recorded_id or recorded_id != container_id:
        raise ArtifactGateError("container stdout and cidfile identity disagree")


def _published_smoke_port(docker: str, root: Path, name: str) -> int:
    mapping = _run(
        [docker, "port", name, "8000/tcp"],
        cwd=root,
        capture_output=True,
        timeout_seconds=_DOCKER_CONTROL_TIMEOUT_SECONDS,
    )
    try:
        return int(mapping.rsplit(":", maxsplit=1)[1])
    except (IndexError, ValueError) as error:
        raise ArtifactGateError(
            f"container published an invalid port mapping: {mapping!r}"
        ) from error


def _wait_for_container_readiness(
    docker: str,
    root: Path,
    *,
    name: str,
    port: int,
) -> None:
    deadline = time.monotonic() + 60
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/readyz",
                timeout=2,
            ) as response:
                if response.status == _HTTP_OK:
                    return
        except (OSError, urllib.error.URLError) as error:
            last_error = error
        time.sleep(1)
    logs = _run(
        [docker, "logs", name],
        cwd=root,
        capture_output=True,
        timeout_seconds=_DOCKER_CONTROL_TIMEOUT_SECONDS,
    )
    raise ArtifactGateError(
        f"container readiness timed out: {last_error}; logs={logs[-2000:]}"
    )


def _verify_container_release_identity(
    *,
    port: int,
    release: ReleaseCoordinates,
) -> None:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/v1/status",
            timeout=5,
        ) as response:
            if response.status != _HTTP_OK:
                raise ArtifactGateError(
                    "container status endpoint did not return HTTP 200"
                )
            status_payload = response.read()
    except (OSError, urllib.error.URLError) as error:
        raise ArtifactGateError("container status identity request failed") from error
    status = _json_object(status_payload, label="container status response")
    expected_status = {
        "product_version": release.product_version,
        "git_sha": release.git_sha,
        "api_contract_version": release.api_contract_version,
        "api_contract_sha256": release.api_contract_sha256,
    }
    for field, expected in expected_status.items():
        if status.get(field) != expected:
            raise ArtifactGateError(
                f"container status {field} does not match release identity"
            )


def _cleanup_after_container(
    docker: str,
    root: Path,
    name: str,
    *,
    primary_error: BaseException | None,
) -> None:
    try:
        _remove_container(docker, root, name)
    except ArtifactGateError as cleanup_error:
        if primary_error is None:
            raise
        primary_error.add_note(f"container cleanup also failed: {cleanup_error}")


def _smoke_container(
    docker: str,
    root: Path,
    image: str,
    *,
    release: ReleaseCoordinates,
) -> None:
    configured_user = _run(
        [docker, "image", "inspect", "--format", "{{.Config.User}}", image],
        cwd=root,
        capture_output=True,
        timeout_seconds=_DOCKER_PROBE_TIMEOUT_SECONDS,
    )
    if configured_user != "65532:65532":
        raise ArtifactGateError(f"container user is not non-root: {configured_user!r}")

    name = _container_name(root, "backend-smoke")
    _remove_container(docker, root, name)
    primary_error: BaseException | None = None
    with tempfile.TemporaryDirectory(prefix=f"{name}-") as temporary:
        cidfile = Path(temporary) / "container.cid"
        try:
            _start_smoke_container(
                docker,
                root,
                name=name,
                cidfile=cidfile,
                image=image,
            )
            port = _published_smoke_port(docker, root, name)
            _wait_for_container_readiness(
                docker,
                root,
                name=name,
                port=port,
            )
            _verify_container_release_identity(port=port, release=release)
        except BaseException as error:
            primary_error = error
            raise
        finally:
            _cleanup_after_container(
                docker,
                root,
                name,
                primary_error=primary_error,
            )


def _archive_image_config(path: Path) -> str:
    """Resolve Docker's exported config digest (distinct from OCI index IDs)."""
    with tarfile.open(path) as archive:
        manifest_file = archive.extractfile("manifest.json")
        if manifest_file is None:
            raise ArtifactGateError("image archive has no manifest")
        manifests = json.load(manifest_file)
        if (
            not isinstance(manifests, list)
            or len(manifests) != 1
            or not isinstance(manifests[0], dict)
        ):
            raise ArtifactGateError("image archive must contain one image subject")
        config = manifests[0].get("Config")
        if not isinstance(config, str):
            raise ArtifactGateError("image archive has no config subject")
        config_file = archive.extractfile(config)
        if config_file is None:
            raise ArtifactGateError("image archive config is not a file")
        return "sha256:" + hashlib.sha256(config_file.read()).hexdigest()


def _verify_scanner_subject(path: Path, *, image: str, scanner: str) -> None:
    report = _json_object(path.read_bytes(), label=f"{scanner} report")
    source = report.get("source") if scanner == "syft" else report
    metadata = (
        source.get("metadata" if scanner == "syft" else "Metadata")
        if isinstance(source, dict)
        else None
    )
    actual = (
        metadata.get("imageID" if scanner == "syft" else "ImageID")
        if isinstance(metadata, dict)
        else None
    )
    if actual != image:
        raise ArtifactGateError(
            f"{scanner} subject does not match build output: {actual!r} != {image}"
        )
    sys.stdout.write(f"{scanner} subject verified: {image}\n")


def _generate_and_scan_sboms(
    docker: str,
    workspace: Path,
    output: Path,
    *,
    config_digest: str,
    web_tar: Path,
) -> None:
    _run_ephemeral_container(
        docker,
        workspace,
        purpose="syft-backend",
        arguments=[
            *_syft_sandbox_arguments(),
            "--volume",
            f"{output}:/work",
            _SYFT,
            "docker-archive:/work/ditto-image.tar",
            "--output",
            "spdx-json=/work/ditto-backend.spdx.json",
            "--output",
            "syft-json=/work/ditto-backend.syft.json",
        ],
        timeout_seconds=_SCANNER_TIMEOUT_SECONDS,
    )
    _verify_scanner_subject(
        output / "ditto-backend.syft.json", image=config_digest, scanner="syft"
    )
    _canonicalize_spdx_sbom(
        output / "ditto-backend.spdx.json",
        label="backend SPDX SBOM",
    )
    with tempfile.TemporaryDirectory(prefix="ditto-web-sbom-") as temporary:
        sbom_source = Path(temporary).resolve(strict=True)
        _stage_web_dependency_metadata(workspace, sbom_source)
        _run_ephemeral_container(
            docker,
            workspace,
            purpose="syft-web",
            arguments=[
                *_syft_sandbox_arguments(),
                "--volume",
                f"{sbom_source}:/web-source:ro",
                "--volume",
                f"{output}:/work",
                _SYFT,
                "dir:/web-source",
                "--output",
                "spdx-json=/work/ditto-web.spdx.json",
            ],
            timeout_seconds=_SCANNER_TIMEOUT_SECONDS,
        )
    _bind_and_verify_web_sbom(
        output / "ditto-web.spdx.json",
        web_tar=web_tar,
        package_manifest=workspace / "apps" / "web" / "package.json",
    )
    _run_ephemeral_container(
        docker,
        workspace,
        purpose="trivy-web",
        arguments=_trivy_web_sbom_arguments(output, workspace),
        timeout_seconds=_SCANNER_TIMEOUT_SECONDS,
    )
    _verify_web_trivy_report(
        output / "trivy-web.json",
        package_manifest=workspace / "apps" / "web" / "package.json",
    )


def run_artifact_gate(
    root: Path,
    *,
    expected_version: str | None = None,
    output_dir: Path | None = None,
    image_tag: str | None = None,
    buildx_cache_scope: str | None = None,
    prune_scanner_reports: bool = False,
) -> None:
    """Build both artifacts, generate SBOMs, scan, and prove readiness."""
    workspace = root.expanduser().resolve(strict=True)
    if not (workspace / ".trivyignore").is_file():
        raise ArtifactGateError(
            ".trivyignore is missing; the trivy gate mounts it explicitly (#378)"
        )
    assert_suppressions_current(workspace / ".trivyignore")
    docker = _executable("docker")
    _run(
        [docker, "version", "--format", "{{.Server.Version}}"],
        cwd=workspace,
        timeout_seconds=_DOCKER_PROBE_TIMEOUT_SECONDS,
    )
    version, git_sha, contract_sha = _release_identity(workspace)
    if expected_version is not None:
        if not expected_version.strip():
            raise ArtifactGateError("expected version must be a non-empty string")
        if version != expected_version:
            raise ArtifactGateError(
                f"expected version {expected_version!r} does not match "
                + f"package.json version {version!r}"
            )
    release = ReleaseCoordinates(
        product_version=version,
        git_sha=git_sha,
        api_contract_version="v1",
        api_contract_sha256=contract_sha,
    )
    environment_lock_sha = environment_identity(workspace)
    web_dist = workspace / "apps" / "web" / "dist"
    _verify_live_runtime_config(web_dist)
    output = _resolve_output_dir(workspace, output_dir)
    output.mkdir(parents=True, exist_ok=True)
    for filename in _MANAGED_OUTPUT_FILENAMES:
        (output / filename).unlink(missing_ok=True)
    resolved_tag = f"ditto-ci:{git_sha[:12]}" if image_tag is None else image_tag
    image_id_file = output / "image-id.txt"
    _run(
        _docker_build_arguments(
            docker,
            image_tag=resolved_tag,
            image_id_file=image_id_file,
            release=release,
            environment_lock_sha=environment_lock_sha,
            buildx_cache_scope=buildx_cache_scope,
        ),
        cwd=workspace,
        timeout_seconds=_DOCKER_BUILD_TIMEOUT_SECONDS,
    )
    image = image_id_file.read_text(encoding="utf-8").strip()
    if re.fullmatch(r"sha256:[0-9a-f]{64}", image) is None:
        raise ValueError("Docker build did not produce an immutable image ID")
    sys.stdout.write(f"Artifact subject: {image}\n")
    sys.stdout.flush()
    image_tar = output / "ditto-image.tar"
    web_tar = output / "ditto-web.tar"
    _run(
        [docker, "save", "--output", str(image_tar), image],
        cwd=workspace,
        timeout_seconds=_DOCKER_EXPORT_TIMEOUT_SECONDS,
    )
    config_digest = _archive_image_config(image_tar)
    sys.stdout.write(f"Exported config subject: {config_digest}\n")
    git = _executable("git")
    commit_timestamp = int(
        _run(
            [git, "show", "-s", "--format=%ct", git_sha],
            cwd=workspace,
            capture_output=True,
            timeout_seconds=_GIT_TIMEOUT_SECONDS,
        )
    )
    _normalized_web_tar(web_dist, web_tar, timestamp=commit_timestamp)
    _verify_web_artifact_metadata(web_tar, release=release)
    _generate_and_scan_sboms(
        docker,
        workspace,
        output,
        config_digest=config_digest,
        web_tar=web_tar,
    )
    _smoke_container(docker, workspace, image, release=release)
    _run_ephemeral_container(
        docker,
        workspace,
        purpose="trivy-backend",
        arguments=_trivy_backend_arguments(output, workspace),
        timeout_seconds=_SCANNER_TIMEOUT_SECONDS,
    )
    _verify_scanner_subject(
        output / "trivy-backend.json", image=config_digest, scanner="trivy"
    )
    evidence_paths = (
        image_tar,
        web_tar,
        output / "ditto-backend.spdx.json",
        output / "ditto-web.spdx.json",
    )
    (output / "SHA256SUMS").write_text(
        "".join(f"{_sha256(path)}  {path.name}\n" for path in evidence_paths),
        encoding="utf-8",
    )
    if prune_scanner_reports:
        for filename in _TEMPORARY_REPORT_FILENAMES:
            (output / filename).unlink(missing_ok=True)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m tooling.release.artifact_gate",
        description=(
            "Build, scan, smoke, and checksum the backend OCI image and Web "
            "release artifact."
        ),
    )
    parser.add_argument(
        "--expected-version",
        default=None,
        help="Require root package.json version to match this exact release version.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Artifact output directory (defaults to <repo>/dist).",
    )
    parser.add_argument(
        "--image-tag",
        default=None,
        help="OCI image tag for docker build (defaults to ditto-ci:<sha12>).",
    )
    parser.add_argument(
        "--buildx-cache-scope",
        default=None,
        help="Enable docker buildx --load with GitHub Actions cache scope.",
    )
    parser.add_argument(
        "--prune-scanner-reports",
        action="store_true",
        help="Remove temporary scanner/build reports after verification succeeds.",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the root-local or release-configured artifact gate."""
    args = _parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    try:
        run_artifact_gate(
            root,
            expected_version=args.expected_version,
            output_dir=args.output,
            image_tag=args.image_tag,
            buildx_cache_scope=args.buildx_cache_scope,
            prune_scanner_reports=bool(args.prune_scanner_reports),
        )
    except (
        ArtifactGateError,
        OSError,
        ValueError,
        json.JSONDecodeError,
    ) as error:
        sys.stderr.write(f"artifact-gate: FAIL: {error}\n")
        return 1
    sys.stdout.write("artifact-gate: PASS\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
