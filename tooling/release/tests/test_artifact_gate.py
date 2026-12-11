"""Focused tests for release artifact container smoke policy."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import NoReturn

import pytest

from tooling.release import artifact_gate
from tooling.release.artifact_gate import ReleaseCoordinates

ROOT = Path(__file__).resolve().parents[3]


def test_owned_temporary_directory_resolves_system_symlink_before_staging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _stage_current_trivyignore(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    alias = tmp_path / "system-temp-alias"
    alias.symlink_to(scratch, target_is_directory=True)

    class Temporary:
        def __enter__(self) -> str:
            return str(alias)

        def __exit__(self, *_args: object) -> None:
            return None

    class StagingObserved(Exception):
        pass

    def stage(_workspace: Path, destination: Path) -> NoReturn:
        assert destination == scratch.resolve(strict=True)
        raise StagingObserved

    def noop(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(artifact_gate, "_executable", str)
    monkeypatch.setattr(
        artifact_gate, "_release_identity", lambda _root: ("1.0.0", "a" * 40, "b" * 64)
    )
    monkeypatch.setattr(artifact_gate, "_sha256", lambda _path: "c" * 64)
    monkeypatch.setattr(artifact_gate, "environment_identity", lambda _root: "c" * 64)
    monkeypatch.setattr(
        artifact_gate, "_archive_image_config", lambda _path: "sha256:" + "d" * 64
    )

    def run(command: list[str], **_kwargs: object) -> str:
        if command[1] == "build":
            Path(command[command.index("--iidfile") + 1]).write_text(
                "sha256:" + "d" * 64
            )
        return "0"

    monkeypatch.setattr(artifact_gate, "_run", run)
    for name in (
        "_verify_live_runtime_config",
        "_normalized_web_tar",
        "_verify_web_artifact_metadata",
        "_run_ephemeral_container",
        "_canonicalize_spdx_sbom",
        "_verify_scanner_subject",
    ):
        monkeypatch.setattr(artifact_gate, name, noop)
    monkeypatch.setattr(
        artifact_gate.tempfile, "TemporaryDirectory", lambda **_kwargs: Temporary()
    )
    monkeypatch.setattr(artifact_gate, "_stage_web_dependency_metadata", stage)
    with pytest.raises(StagingObserved):
        artifact_gate.run_artifact_gate(tmp_path)


def test_syft_has_writable_ephemeral_storage_without_root_or_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        artifact_gate, "_docker_user_arguments", lambda: ["--user", "501:20"]
    )
    assert artifact_gate._syft_sandbox_arguments() == [
        "--network",
        "none",
        "--user",
        "501:20",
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


def test_trivy_gate_blocks_only_vulnerabilities_with_fixes() -> None:
    """--ignore-unfixed 丢失会让门禁在发行版修复窗口内对所有构建不可通过。"""
    arguments = artifact_gate._trivy_backend_arguments(Path("/out"), Path("/workspace"))
    assert "--ignore-unfixed" in arguments
    assert arguments[arguments.index("--ignorefile") + 1] == "/work/.trivyignore"
    assert arguments[arguments.index("--exit-code") + 1] == "1"
    assert arguments[arguments.index("--severity") + 1] == "HIGH,CRITICAL"
    assert arguments[arguments.index("--input") + 1] == "/work/ditto-image.tar"
    assert arguments[arguments.index("--output") + 1] == "/work/trivy-backend.json"


class _HealthyResponse:
    status = 200

    def __init__(self, payload: bytes = b"") -> None:
        self._payload = payload

    def __enter__(self) -> _HealthyResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self._payload


def _release() -> ReleaseCoordinates:
    return ReleaseCoordinates(
        product_version="1.2.3",
        git_sha="a" * 40,
        api_contract_version="v1",
        api_contract_sha256="b" * 64,
    )


def test_artifact_command_timeout_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def timeout_run(command: list[str], **_kwargs: object) -> NoReturn:
        raise subprocess.TimeoutExpired(command, timeout=17)

    monkeypatch.setattr(artifact_gate.subprocess, "run", timeout_run)

    with pytest.raises(artifact_gate.ArtifactGateError, match=r"timed out.*17"):
        artifact_gate._run(
            ["docker", "version"],
            cwd=tmp_path,
            timeout_seconds=17,
        )


def test_container_smoke_injects_offline_token_only_at_runtime(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """Artifact smoke must not expect a credential-free image to be ready."""
    commands: list[list[str]] = []

    def fake_run(
        command: list[str],
        *,
        cwd: Path,
        capture_output: bool = False,
        timeout_seconds: int,
        expected: frozenset[int] = frozenset({0}),
    ) -> str:
        del capture_output, expected
        commands.append(command)
        if command[1:3] == ["image", "inspect"]:
            return "65532:65532"
        if command[1] == "run":
            cidfile = Path(command[command.index("--cidfile") + 1])
            cidfile.write_text("container-id\n", encoding="utf-8")
            return "container-id"
        if command[1] == "port":
            return "127.0.0.1:18000"
        if command[1] in {"logs", "rm"}:
            return ""
        raise AssertionError(f"unexpected command: {command!r}")

    monkeypatch.setattr(artifact_gate, "_run", fake_run)
    monkeypatch.setattr(
        artifact_gate.urllib.request,
        "urlopen",
        lambda url, **_kwargs: (
            _HealthyResponse(
                json.dumps(
                    {
                        "product_version": "1.2.3",
                        "git_sha": "a" * 40,
                        "api_contract_version": "v1",
                        "api_contract_sha256": "b" * 64,
                    }
                ).encode()
            )
            if str(url).endswith("/api/v1/status")
            else _HealthyResponse()
        ),
    )

    artifact_gate._smoke_container(
        "docker",
        tmp_path,
        "ditto-ci:test",
        release=_release(),
    )

    docker_run = next(command for command in commands if command[1] == "run")
    assert "TUSHARE_TOKEN=ci-smoke-offline-credential" in docker_run
    assert docker_run.index("--env") < docker_run.index("ditto-ci:test")
    assert "--name" in docker_run
    assert "--cidfile" in docker_run
    assert any(command[1:3] == ["rm", "--force"] for command in commands)


def test_container_smoke_rejects_runtime_identity_drift(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fake_run(
        command: list[str],
        *,
        cwd: Path,
        capture_output: bool = False,
        timeout_seconds: int,
        expected: frozenset[int] = frozenset({0}),
    ) -> str:
        del cwd, capture_output, timeout_seconds, expected
        if command[1:3] == ["image", "inspect"]:
            return "65532:65532"
        if command[1] == "run":
            cidfile = Path(command[command.index("--cidfile") + 1])
            cidfile.write_text("container-id\n", encoding="utf-8")
            return "container-id"
        if command[1] == "port":
            return "127.0.0.1:18000"
        if command[1] in {"logs", "rm"}:
            return ""
        raise AssertionError(f"unexpected command: {command!r}")

    monkeypatch.setattr(artifact_gate, "_run", fake_run)
    monkeypatch.setattr(
        artifact_gate.urllib.request,
        "urlopen",
        lambda url, **_kwargs: (
            _HealthyResponse(
                json.dumps(
                    {
                        "product_version": "9.9.9",
                        "git_sha": "a" * 40,
                        "api_contract_version": "v1",
                        "api_contract_sha256": "b" * 64,
                    }
                ).encode()
            )
            if str(url).endswith("/api/v1/status")
            else _HealthyResponse()
        ),
    )

    with pytest.raises(artifact_gate.ArtifactGateError, match="product_version"):
        artifact_gate._smoke_container(
            "docker",
            tmp_path,
            "ditto-ci:test",
            release=_release(),
        )


def test_web_artifact_metadata_is_read_from_the_final_tar(
    tmp_path: Path,
) -> None:
    web_dist = tmp_path / "web"
    web_dist.mkdir()
    (web_dist / "index.html").write_text("<main>Ditto</main>\n", encoding="utf-8")
    (web_dist / "ditto-build-metadata.json").write_text(
        json.dumps(
            {
                "apiContractSha256": "b" * 64,
                "apiContractVersion": "v1",
                "gitSha": "a" * 40,
                "productVersion": "1.2.3",
                "schema": "ditto.web-build-metadata",
                "schemaVersion": 1,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    web_tar = tmp_path / "ditto-web.tar"
    artifact_gate._normalized_web_tar(web_dist, web_tar, timestamp=1)

    artifact_gate._verify_web_artifact_metadata(web_tar, release=_release())

    with tarfile.open(web_tar, mode="a:") as archive:
        replacement = tmp_path / "replacement.json"
        replacement.write_text(
            '{"productVersion":"9.9.9"}\n',
            encoding="utf-8",
        )
        archive.add(replacement, arcname="ditto-build-metadata.json")
    with pytest.raises(artifact_gate.ArtifactGateError, match=r"metadata.*duplicate"):
        artifact_gate._verify_web_artifact_metadata(web_tar, release=_release())


def test_web_sbom_binds_tar_and_contains_every_direct_runtime_dependency(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package.json"
    package.write_text(
        json.dumps(
            {
                "name": "@ditto/web",
                "version": "1.2.3",
                "dependencies": {"react": "19.2.4", "zustand": "5.0.12"},
            }
        ),
        encoding="utf-8",
    )
    web_tar = tmp_path / "ditto-web.tar"
    web_tar.write_bytes(b"web artifact")
    sbom = tmp_path / "ditto-web.spdx.json"
    sbom.write_text(
        json.dumps(
            {
                "SPDXID": "SPDXRef-DOCUMENT",
                "spdxVersion": "SPDX-2.3",
                "packages": [
                    {"SPDXID": "SPDXRef-Package-react", "name": "react"},
                    {"SPDXID": "SPDXRef-Package-zustand", "name": "zustand"},
                ],
                "relationships": [],
            }
        ),
        encoding="utf-8",
    )

    artifact_gate._bind_and_verify_web_sbom(
        sbom,
        web_tar=web_tar,
        package_manifest=package,
    )

    document = json.loads(sbom.read_text(encoding="utf-8"))
    artifact = next(
        item
        for item in document["packages"]
        if item["SPDXID"] == "SPDXRef-Ditto-Web-Artifact"
    )
    assert artifact["checksums"] == [
        {
            "algorithm": "SHA256",
            "checksumValue": hashlib.sha256(web_tar.read_bytes()).hexdigest(),
        }
    ]
    assert document["documentDescribes"] == ["SPDXRef-Ditto-Web-Artifact"]


def test_web_sbom_rejects_a_missing_direct_runtime_dependency(tmp_path: Path) -> None:
    package = tmp_path / "package.json"
    package.write_text(
        '{"name":"@ditto/web","version":"1.2.3","dependencies":{"react":"19.2.4","zustand":"5.0.12"}}',
        encoding="utf-8",
    )
    web_tar = tmp_path / "ditto-web.tar"
    web_tar.write_bytes(b"web artifact")
    sbom = tmp_path / "ditto-web.spdx.json"
    sbom.write_text(
        '{"SPDXID":"SPDXRef-DOCUMENT","spdxVersion":"SPDX-2.3","packages":[{"SPDXID":"SPDXRef-Package-react","name":"react"}],"relationships":[]}',
        encoding="utf-8",
    )

    with pytest.raises(artifact_gate.ArtifactGateError, match=r"direct.*zustand"):
        artifact_gate._bind_and_verify_web_sbom(
            sbom,
            web_tar=web_tar,
            package_manifest=package,
        )


def test_release_identity_rejects_tracked_and_untracked_dirty_source(
    tmp_path: Path,
) -> None:
    git = shutil.which("git")
    assert git is not None
    subprocess.run([git, "init", "-q"], cwd=tmp_path, check=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        [git, "config", "user.email", "test@example.com"],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(  # noqa: S603
        [git, "config", "user.name", "Test"], cwd=tmp_path, check=True
    )
    contract = tmp_path / "contracts" / "openapi" / "v1.json"
    contract.parent.mkdir(parents=True)
    contract.write_text("{}\n")
    (tmp_path / "package.json").write_text('{"version":"1.2.3"}\n')
    (tmp_path / ".gitignore").write_text("ignored-output\n")
    subprocess.run([git, "add", "."], cwd=tmp_path, check=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        [git, "commit", "-qm", "fixture"], cwd=tmp_path, check=True
    )
    (tmp_path / "ignored-output").write_text("ignored\n")

    version, git_sha, _ = artifact_gate._release_identity(tmp_path)

    assert version == "1.2.3"
    assert len(git_sha) == 40
    (tmp_path / "untracked.txt").write_text("untracked\n")
    with pytest.raises(artifact_gate.ArtifactGateError, match="dirty"):
        artifact_gate._release_identity(tmp_path)
    (tmp_path / "untracked.txt").unlink()
    contract.write_text('{"changed":true}\n')
    with pytest.raises(artifact_gate.ArtifactGateError, match="dirty"):
        artifact_gate._release_identity(tmp_path)
    subprocess.run([git, "add", str(contract)], cwd=tmp_path, check=True)  # noqa: S603
    with pytest.raises(artifact_gate.ArtifactGateError, match="dirty"):
        artifact_gate._release_identity(tmp_path)


def _stage_current_trivyignore(root: Path) -> None:
    """Gate runs demand a live temporary suppression file (#378)."""
    from datetime import date, timedelta

    expiry = (date.today() + timedelta(days=7)).isoformat()
    (root / ".trivyignore").write_text(
        f"# exp: {expiry}\nCVE-0000-0000\n", encoding="utf-8"
    )


def test_build_export_and_smoke_use_the_build_output_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A mutable tag must not be resolved again by export or readiness checks."""
    _stage_current_trivyignore(tmp_path)
    commands: list[list[str]] = []
    image_id = "sha256:" + "d" * 64

    def run(command: list[str], **_kwargs: object) -> str:
        commands.append(command)
        if command[1] == "build":
            assert "--iidfile" in command
            Path(command[command.index("--iidfile") + 1]).write_text(image_id)
        return "0"

    def noop(*_args: object, **_kwargs: object) -> None:
        return None

    class SmokeObserved(Exception):
        pass

    def smoke(_docker: str, _root: Path, image: str, **_kwargs: object) -> None:
        assert image == image_id
        assert (
            next(command for command in commands if command[1] == "save")[-1]
            == image_id
        )
        assert sum(command[1] == "build" for command in commands) == 1
        raise SmokeObserved

    monkeypatch.setattr(artifact_gate, "_executable", str)
    monkeypatch.setattr(
        artifact_gate, "_release_identity", lambda _root: ("1.0.0", "a" * 40, "b" * 64)
    )
    monkeypatch.setattr(artifact_gate, "_sha256", lambda _path: "c" * 64)
    monkeypatch.setattr(artifact_gate, "environment_identity", lambda _root: "c" * 64)
    monkeypatch.setattr(
        artifact_gate, "_archive_image_config", lambda _path: "sha256:" + "d" * 64
    )
    monkeypatch.setattr(artifact_gate, "_run", run)
    for name in (
        "_verify_live_runtime_config",
        "_normalized_web_tar",
        "_verify_web_artifact_metadata",
        "_run_ephemeral_container",
        "_canonicalize_spdx_sbom",
        "_verify_scanner_subject",
        "_verify_web_trivy_report",
        "_stage_web_dependency_metadata",
        "_bind_and_verify_web_sbom",
    ):
        monkeypatch.setattr(artifact_gate, name, noop)
    monkeypatch.setattr(artifact_gate, "_smoke_container", smoke)
    with pytest.raises(SmokeObserved):
        artifact_gate.run_artifact_gate(tmp_path)


def _write_json_blob(archive: tarfile.TarFile, payload: object) -> tuple[str, bytes]:
    content = json.dumps(payload, separators=(",", ":")).encode()
    digest = hashlib.sha256(content).hexdigest()
    member = tarfile.TarInfo(f"blobs/sha256/{digest}")
    member.size = len(content)
    archive.addfile(member, io.BytesIO(content))
    return digest, content


@pytest.mark.parametrize("scanner", ["syft", "trivy"])
def test_scanner_subject_mismatch_cannot_pass(tmp_path: Path, scanner: str) -> None:
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(
            {
                "source": {"metadata": {"imageID": "sha256:wrong"}},
                "Metadata": {"ImageID": "sha256:wrong"},
            }
        )
    )
    with pytest.raises(artifact_gate.ArtifactGateError, match="subject"):
        artifact_gate._verify_scanner_subject(
            report, image="sha256:" + "d" * 64, scanner=scanner
        )


def test_exported_config_digest_is_not_the_oci_index_id(tmp_path: Path) -> None:
    path = tmp_path / "image.tar"
    config = b'{"architecture":"arm64"}'
    with tarfile.open(path, "w") as archive:
        for name, data in (
            ("manifest.json", b'[{"Config":"config.json"}]'),
            ("config.json", config),
        ):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    assert (
        artifact_gate._archive_image_config(path)
        == "sha256:" + hashlib.sha256(config).hexdigest()
    )


def test_expected_version_mismatch_fails_before_docker_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stage_current_trivyignore(tmp_path)
    commands: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: object) -> str:
        commands.append(command)
        return "27.0.0"

    monkeypatch.setattr(artifact_gate, "_executable", str)
    monkeypatch.setattr(artifact_gate, "_run", fake_run)
    monkeypatch.setattr(
        artifact_gate, "_release_identity", lambda _root: ("1.0.0", "a" * 40, "b" * 64)
    )

    with pytest.raises(artifact_gate.ArtifactGateError, match=r"expected version"):
        artifact_gate.run_artifact_gate(tmp_path, expected_version="2.0.0")

    assert all("build" not in command for command in commands)

    with pytest.raises(artifact_gate.ArtifactGateError, match=r"expected version"):
        artifact_gate.run_artifact_gate(tmp_path, expected_version="   ")


def test_trivy_web_sbom_arguments_and_report_verification(tmp_path: Path) -> None:
    arguments = artifact_gate._trivy_web_sbom_arguments(
        Path("/out"), Path("/workspace")
    )
    assert "sbom" in arguments
    assert "--ignore-unfixed" in arguments
    assert "--list-all-pkgs" in arguments
    assert arguments[arguments.index("--format") + 1] == "json"
    assert arguments[arguments.index("--output") + 1] == "/work/trivy-web.json"
    assert arguments[arguments.index("--exit-code") + 1] == "1"
    assert arguments[arguments.index("--severity") + 1] == "HIGH,CRITICAL"
    assert arguments[arguments.index("--ignorefile") + 1] == "/work/.trivyignore"
    assert arguments[-1] == "/work/ditto-web.spdx.json"

    manifest = tmp_path / "package.json"
    manifest.write_text(
        json.dumps(
            {
                "name": "@ditto/web",
                "version": "1.2.3",
                "dependencies": {
                    "@tanstack/react-router": "1.168.48",
                    "react": "19.2.4",
                },
            }
        ),
        encoding="utf-8",
    )
    valid_report = tmp_path / "trivy-web.json"
    valid_report.write_text(
        json.dumps(
            {
                "ArtifactName": "/work/ditto-web.spdx.json",
                "ArtifactType": "spdx",
                "Results": [
                    {
                        "Target": "/work/ditto-web.spdx.json",
                        "Type": "npm",
                        "Packages": [
                            {"Name": "react", "Version": "19.2.4"},
                            {
                                "Name": "@tanstack/react-router",
                                "Version": "1.168.48",
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    artifact_gate._verify_web_trivy_report(valid_report, package_manifest=manifest)

    # Empty Results must fail closed rather than pass vacuously.
    empty_report = tmp_path / "trivy-web-empty.json"
    empty_report.write_text(
        json.dumps(
            {
                "ArtifactName": "/work/ditto-web.spdx.json",
                "ArtifactType": "spdx",
                "Results": [],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(artifact_gate.ArtifactGateError, match=r"zero SBOM results"):
        artifact_gate._verify_web_trivy_report(empty_report, package_manifest=manifest)

    # Missing direct dependency in scanned packages must fail closed.
    partial_report = tmp_path / "trivy-web-partial.json"
    partial_report.write_text(
        json.dumps(
            {
                "ArtifactName": "/work/ditto-web.spdx.json",
                "ArtifactType": "spdx",
                "Results": [{"Packages": [{"Name": "react", "Version": "19.2.4"}]}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(
        artifact_gate.ArtifactGateError, match=r"direct runtime.*react-router"
    ):
        artifact_gate._verify_web_trivy_report(
            partial_report, package_manifest=manifest
        )

    bad_report = tmp_path / "trivy-web-bad.json"
    bad_report.write_text(
        json.dumps({"ArtifactName": "/work/other.json", "ArtifactType": "spdx"}),
        encoding="utf-8",
    )
    with pytest.raises(artifact_gate.ArtifactGateError, match=r"trivy web"):
        artifact_gate._verify_web_trivy_report(bad_report, package_manifest=manifest)


def test_docker_build_arguments_support_default_and_buildx_gha_cache() -> None:
    release = _release()
    iidfile = Path("/tmp/image-id.txt")
    default_cmd = artifact_gate._docker_build_arguments(
        "docker",
        image_tag="ditto-ci:aaaaaaaaaaaa",
        image_id_file=iidfile,
        release=release,
        environment_lock_sha="c" * 64,
        buildx_cache_scope=None,
    )
    assert default_cmd[:2] == ["docker", "build"]
    assert "--load" not in default_cmd
    assert "--cache-from" not in default_cmd
    assert "--cache-to" not in default_cmd

    buildx_cmd = artifact_gate._docker_build_arguments(
        "docker",
        image_tag="ditto-release:" + "a" * 40,
        image_id_file=iidfile,
        release=release,
        environment_lock_sha="c" * 64,
        buildx_cache_scope="ditto-release",
    )
    assert buildx_cmd[:3] == ["docker", "buildx", "build"]
    assert "--load" in buildx_cmd
    assert "--provenance=false" in buildx_cmd
    assert "--sbom=false" in buildx_cmd
    assert (
        buildx_cmd[buildx_cmd.index("--cache-from") + 1]
        == "type=gha,scope=ditto-release"
    )
    assert (
        buildx_cmd[buildx_cmd.index("--cache-to") + 1]
        == "type=gha,mode=max,scope=ditto-release"
    )
    assert buildx_cmd[buildx_cmd.index("--tag") + 1] == "ditto-release:" + "a" * 40

    with pytest.raises(artifact_gate.ArtifactGateError, match=r"cache scope"):
        artifact_gate._docker_build_arguments(
            "docker",
            image_tag="ditto-ci:test",
            image_id_file=iidfile,
            release=release,
            environment_lock_sha="c" * 64,
            buildx_cache_scope="bad,scope",
        )


def _stage_web_manifest(root: Path) -> None:
    manifest = root / "apps" / "web" / "package.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        json.dumps(
            {
                "name": "@ditto/web",
                "version": "1.2.3",
                "dependencies": {"react": "19.2.4"},
            }
        ),
        encoding="utf-8",
    )


def _install_full_gate_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    image_id: str,
    config_digest: str,
    ephemeral_purposes: list[str],
    build_commands: list[list[str]],
    fail_web_trivy: bool = False,
    fail_build: bool = False,
) -> None:
    def fake_run(command: list[str], **_kwargs: object) -> str:
        if "build" in command[:3]:
            build_commands.append(command)
            if fail_build:
                raise artifact_gate.ArtifactGateError("docker build failed")
            Path(command[command.index("--iidfile") + 1]).write_text(
                image_id, encoding="utf-8"
            )
            return ""
        if command[1] == "save":
            Path(command[command.index("--output") + 1]).write_bytes(b"image-tar")
            return ""
        if command[0] == "git" and command[1] == "show":
            return "1700000000"
        return "27.0.0"

    def fake_web_tar(_web_dist: Path, output: Path, *, timestamp: int) -> None:
        del timestamp
        output.write_bytes(b"web-tar")

    def fake_ephemeral(
        _docker: str,
        _root: Path,
        *,
        purpose: str,
        arguments: list[str],
        timeout_seconds: int,
    ) -> None:
        del timeout_seconds
        ephemeral_purposes.append(purpose)
        work_mount = next(arg for arg in arguments if arg.endswith(":/work"))
        out_dir = Path(work_mount.removesuffix(":/work"))
        if purpose == "syft-backend":
            (out_dir / "ditto-backend.spdx.json").write_text("{}", encoding="utf-8")
            (out_dir / "ditto-backend.syft.json").write_text(
                json.dumps({"source": {"metadata": {"imageID": config_digest}}}),
                encoding="utf-8",
            )
        elif purpose == "syft-web":
            (out_dir / "ditto-web.spdx.json").write_text("{}", encoding="utf-8")
        elif purpose == "trivy-web":
            if fail_web_trivy:
                raise artifact_gate.ArtifactGateError(
                    "artifact command failed (1): trivy sbom"
                )
            (out_dir / "trivy-web.json").write_text(
                json.dumps(
                    {
                        "ArtifactName": "/work/ditto-web.spdx.json",
                        "ArtifactType": "spdx",
                        "Results": [
                            {"Packages": [{"Name": "react", "Version": "19.2.4"}]}
                        ],
                    }
                ),
                encoding="utf-8",
            )
        elif purpose == "trivy-backend":
            (out_dir / "trivy-backend.json").write_text(
                json.dumps({"Metadata": {"ImageID": config_digest}}),
                encoding="utf-8",
            )

    monkeypatch.setattr(artifact_gate, "_executable", str)
    monkeypatch.setattr(
        artifact_gate, "_release_identity", lambda _root: ("1.2.3", "a" * 40, "b" * 64)
    )
    monkeypatch.setattr(artifact_gate, "environment_identity", lambda _root: "c" * 64)
    monkeypatch.setattr(
        artifact_gate, "_archive_image_config", lambda _path: config_digest
    )
    monkeypatch.setattr(artifact_gate, "_run", fake_run)
    monkeypatch.setattr(artifact_gate, "_normalized_web_tar", fake_web_tar)
    monkeypatch.setattr(artifact_gate, "_run_ephemeral_container", fake_ephemeral)
    for name in (
        "_verify_live_runtime_config",
        "_verify_web_artifact_metadata",
        "_canonicalize_spdx_sbom",
        "_stage_web_dependency_metadata",
        "_bind_and_verify_web_sbom",
        "_smoke_container",
    ):
        monkeypatch.setattr(artifact_gate, name, lambda *_args, **_kwargs: None)


def test_web_trivy_failure_and_early_build_failure_clear_stale_checksums(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stage_current_trivyignore(tmp_path)
    _stage_web_manifest(tmp_path)

    for fail_build, fail_web_trivy, match in (
        (True, False, r"docker build failed"),
        (False, True, r"trivy sbom"),
    ):
        _install_full_gate_stubs(
            monkeypatch,
            image_id="sha256:" + "d" * 64,
            config_digest="sha256:" + "e" * 64,
            ephemeral_purposes=[],
            build_commands=[],
            fail_build=fail_build,
            fail_web_trivy=fail_web_trivy,
        )
        out_fail = tmp_path / f"out-fail-{fail_build}"
        out_fail.mkdir(parents=True, exist_ok=True)
        for stale in (
            "SHA256SUMS",
            "ditto-image.tar",
            "ditto-web.tar",
            "ditto-backend.spdx.json",
            "ditto-web.spdx.json",
        ):
            (out_fail / stale).write_text("stale", encoding="utf-8")

        with pytest.raises(artifact_gate.ArtifactGateError, match=match):
            artifact_gate.run_artifact_gate(
                tmp_path,
                expected_version="1.2.3",
                output_dir=out_fail,
            )
        assert not (out_fail / "SHA256SUMS").exists()


def test_prune_scanner_reports_keeps_exact_release_artifacts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stage_current_trivyignore(tmp_path)
    _stage_web_manifest(tmp_path)
    ephemeral_purposes: list[str] = []
    build_commands: list[list[str]] = []
    _install_full_gate_stubs(
        monkeypatch,
        image_id="sha256:" + "d" * 64,
        config_digest="sha256:" + "e" * 64,
        ephemeral_purposes=ephemeral_purposes,
        build_commands=build_commands,
    )

    pruned_out = tmp_path / "out-pruned"
    artifact_gate.run_artifact_gate(
        tmp_path,
        expected_version="1.2.3",
        output_dir=pruned_out,
        image_tag="ditto-release:" + "a" * 40,
        buildx_cache_scope="ditto-release",
        prune_scanner_reports=True,
    )
    assert ephemeral_purposes == [
        "syft-backend",
        "syft-web",
        "trivy-web",
        "trivy-backend",
    ]
    assert build_commands[0][:3] == ["docker", "buildx", "build"]
    assert sorted(p.name for p in pruned_out.iterdir()) == [
        "SHA256SUMS",
        "ditto-backend.spdx.json",
        "ditto-image.tar",
        "ditto-web.spdx.json",
        "ditto-web.tar",
    ]
    checksum_lines = (
        (pruned_out / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    )
    assert len(checksum_lines) == 4

    unpruned_out = tmp_path / "out-full"
    artifact_gate.run_artifact_gate(tmp_path, output_dir=unpruned_out)
    assert {
        "ditto-backend.syft.json",
        "trivy-backend.json",
        "trivy-web.json",
        "SHA256SUMS",
    } <= {p.name for p in unpruned_out.iterdir()}


def test_main_cli_forwards_release_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    observed: list[dict[str, object]] = []

    def fake_gate(root: Path, **kwargs: object) -> None:
        observed.append({"root": root, **kwargs})

    monkeypatch.setattr(artifact_gate, "run_artifact_gate", fake_gate)
    assert artifact_gate.main([]) == 0
    assert observed[-1] == {
        "root": ROOT,
        "expected_version": None,
        "output_dir": None,
        "image_tag": None,
        "buildx_cache_scope": None,
        "prune_scanner_reports": False,
    }

    assert (
        artifact_gate.main(
            [
                "--expected-version",
                "1.2.3",
                "--output",
                "custom-dist",
                "--image-tag",
                "ditto-release:deadbeef",
                "--buildx-cache-scope",
                "ditto-release",
                "--prune-scanner-reports",
            ]
        )
        == 0
    )
    assert observed[-1] == {
        "root": ROOT,
        "expected_version": "1.2.3",
        "output_dir": Path("custom-dist"),
        "image_tag": "ditto-release:deadbeef",
        "buildx_cache_scope": "ditto-release",
        "prune_scanner_reports": True,
    }


def test_scanner_image_constants_are_single_line_for_renovate() -> None:
    source = (ROOT / "tooling" / "release" / "artifact_gate.py").read_text(
        encoding="utf-8"
    )
    assert any(
        line.startswith('_SYFT = "ghcr.io/anchore/syft:') and "@sha256:" in line
        for line in source.splitlines()
    )
    assert any(
        line.startswith('_TRIVY = "ghcr.io/aquasecurity/trivy:') and "@sha256:" in line
        for line in source.splitlines()
    )
