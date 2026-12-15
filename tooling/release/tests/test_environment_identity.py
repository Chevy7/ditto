import os
import subprocess
import sys
from pathlib import Path

from tooling.release.environment_identity import (
    IDENTITY_INPUTS,
    MULTIARCH_CONTAINER_PLATFORMS,
    environment_identity,
    host_platform,
    native_container_platform,
)

REPO = Path(__file__).resolve().parents[3]


def test_environment_identity_and_cli(tmp_path: Path) -> None:
    (tmp_path / "deploy/docker").mkdir(parents=True)
    (tmp_path / "uv.lock").write_text("same")
    (tmp_path / ".python-version").write_text("cpython-3.13.14")
    df = tmp_path / "deploy/docker/Dockerfile"
    df.write_text("FROM python@sha256:first")
    orig = environment_identity(tmp_path)
    assert orig == environment_identity(tmp_path)
    assert orig != environment_identity(tmp_path, platform="linux/arm64")
    assert orig != environment_identity(
        tmp_path, platform=MULTIARCH_CONTAINER_PLATFORMS
    )
    assert native_container_platform() in {"linux/amd64", "linux/arm64"}
    df.write_text("FROM python@sha256:second")
    chg = environment_identity(tmp_path)
    assert orig != chg
    (tmp_path / ".python-version").write_text("cpython-3.13.15")
    assert chg != environment_identity(tmp_path)

    cli_dir = tmp_path / "cli"
    for rel in IDENTITY_INPUTS:
        t = cli_dir / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(rel)

    def run(*args: str) -> str:
        cmd = [sys.executable, "-m", "tooling.release.environment_identity", *args]
        env = {**os.environ, "PYTHONPATH": str(REPO)}
        return subprocess.run(  # noqa: S603
            cmd, cwd=cli_dir, env=env, check=True, capture_output=True, text=True
        ).stdout.strip()

    assert run() == environment_identity(cli_dir)
    assert run("--host") == environment_identity(cli_dir, platform=host_platform())
    assert run("--platform", MULTIARCH_CONTAINER_PLATFORMS) == environment_identity(
        cli_dir, platform=MULTIARCH_CONTAINER_PLATFORMS
    )
