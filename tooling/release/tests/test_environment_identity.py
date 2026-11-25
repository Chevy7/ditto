import os
import subprocess
import sys
from pathlib import Path

from tooling.release.environment_identity import (
    IDENTITY_INPUTS,
    environment_identity,
    host_platform,
)

REPO = Path(__file__).resolve().parents[3]


def test_environment_identity_binds_interpreter_source_version_and_platform(
    tmp_path: Path,
) -> None:
    (tmp_path / "deploy/docker").mkdir(parents=True)
    (tmp_path / "uv.lock").write_text("same dependencies")
    (tmp_path / ".python-version").write_text("cpython-3.13.14")
    dockerfile = tmp_path / "deploy/docker/Dockerfile"
    dockerfile.write_text("FROM python@sha256:first")
    original = environment_identity(tmp_path)
    assert original == environment_identity(tmp_path)
    assert original != environment_identity(tmp_path, platform="linux/arm64")
    dockerfile.write_text("FROM python@sha256:second")
    changed_source = environment_identity(tmp_path)
    assert original != changed_source
    (tmp_path / ".python-version").write_text("cpython-3.13.15")
    assert changed_source != environment_identity(tmp_path)


def test_command_line_identity_defaults_to_the_container_and_names_the_host(
    tmp_path: Path,
) -> None:
    for relative in IDENTITY_INPUTS:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(relative)

    def run(*arguments: str) -> str:
        completed = subprocess.run(  # noqa: S603 - fixed module, throwaway directory
            [sys.executable, "-m", "tooling.release.environment_identity", *arguments],
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": str(REPO)},
            check=True,
            capture_output=True,
            text=True,
        )
        return completed.stdout.strip()

    assert run() == environment_identity(tmp_path)
    assert run("--host") == environment_identity(tmp_path, platform=host_platform())
