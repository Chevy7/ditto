"""The versioned launcher controls logging and code identity in the worker."""

import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from prefect.settings import get_current_settings
from tooling.release.environment_identity import environment_identity


@pytest.mark.slow
@pytest.mark.parametrize("diagnostic", [False, True])
def test_worker_launcher_logging(
    tmp_path: Path, prefect_test_session: None, diagnostic: bool
) -> None:
    del prefect_test_session
    repo = Path(__file__).resolve().parents[4]
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    launcher = scripts / "start-prefect-worker.sh"
    shutil.copyfile(repo / "scripts/start-prefect-worker.sh", launcher)
    binaries = tmp_path / ".venv/bin"
    binaries.mkdir(parents=True)
    python = binaries / "python"
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o755)
    # Replace only the long-lived worker CLI; execute a real Prefect flow and
    # lazy application logging in its child, without API observability setup.
    prefect = binaries / "prefect"
    prefect.write_text(
        f"#!{sys.executable}\n"
        "import subprocess, sys\n"
        "from prefect import flow\n"
        "from ditto_platform.foundation import logger\n"
        "@flow\n"
        "def probe():\n"
        "    logger.debug('worker-debug-probe')\n"
        "    logger.info('worker-info-probe')\n"
        "    logger.error('worker-error-probe')\n"
        "    subprocess.run([sys.executable, '-c', "
        '"from ditto_platform.foundation import logger; '
        "logger.debug('child-debug-probe'); "
        "logger.info('child-info-probe'); "
        "logger.error('child-error-probe')\"], check=True)\n"
        "probe()\n"
    )
    prefect.chmod(0o755)
    env = os.environ.copy()
    for key in ("LOGURU_LEVEL", "PREFECT_LOGGING_LEVEL"):
        env.pop(key, None)
    env.update(
        PREFECT_API_URL=str(get_current_settings().api.url),
        DITTO_CONFIG_ROOT=str(tmp_path),
        DITTO_STATE_ROOT=str(tmp_path / "data"),
        DITTO_CACHE_ROOT=str(tmp_path / "cache"),
    )
    if diagnostic:
        env["LOGURU_LEVEL"] = "DEBUG"
    subprocess.run(  # noqa: S603 - isolated, fixed local launcher
        ["/bin/sh", str(launcher)], env=env, check=True, timeout=60
    )
    output = (tmp_path / "cache/prefect-worker/worker.log").read_text()
    assert "Finished in state Completed" in output
    for prefix in ("worker", "child"):
        assert f"{prefix}-info-probe" in output
        assert f"{prefix}-error-probe" in output
        assert (f"{prefix}-debug-probe" in output) is diagnostic


_IDENTITY_KEYS = (
    "DITTO_GIT_SHA",
    "DITTO_RESEARCH_CODE_VERSION",
    "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH",
)


def _run_launcher(tmp_path: Path, **given: str) -> dict[str, str | None]:
    """Run the launcher over a fake checkout; return the identity it exported."""
    repo = Path(__file__).resolve().parents[4]
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(
        repo / "scripts/start-prefect-worker.sh", scripts / "start-prefect-worker.sh"
    )
    binaries = tmp_path / ".venv/bin"
    binaries.mkdir(parents=True)
    python = binaries / "python"
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o755)
    prefect = binaries / "prefect"
    prefect.write_text(
        f"#!{sys.executable}\n"
        "import json, os\n"
        f"for key in {_IDENTITY_KEYS!r}:\n"
        "    print('identity', key, json.dumps(os.environ.get(key)))\n"
    )
    prefect.chmod(0o755)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_")
        and key not in _IDENTITY_KEYS
        and key not in {"LOGURU_LEVEL", "PREFECT_LOGGING_LEVEL"}
    }
    env.update(
        PREFECT_API_URL=str(get_current_settings().api.url),
        DITTO_CONFIG_ROOT=str(tmp_path),
        DITTO_STATE_ROOT=str(tmp_path / "data"),
        DITTO_CACHE_ROOT=str(tmp_path / "cache"),
        **given,
    )
    subprocess.run(  # noqa: S603 - isolated, fixed local launcher
        ["/bin/sh", str(scripts / "start-prefect-worker.sh")],
        env=env,
        check=True,
        timeout=60,
    )
    exported: dict[str, str | None] = dict.fromkeys(_IDENTITY_KEYS)
    log = (tmp_path / "cache/prefect-worker/worker.log").read_text()
    for line in log.splitlines():
        if line.startswith("identity "):
            _, key, value = line.split()
            exported[key] = json.loads(value)
    return exported


def _one_commit_checkout(tmp_path: Path) -> str:
    """Give the fake checkout the identity inputs: lock files and one commit."""
    repo = Path(__file__).resolve().parents[4]
    for relative in ("uv.lock", ".python-version", "deploy/docker/Dockerfile"):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(relative)
    (tmp_path / "tooling").symlink_to(repo / "tooling")
    git = shutil.which("git")
    assert git is not None
    no_hooks = tmp_path / "no-hooks"
    no_hooks.mkdir()
    options = [
        "-c",
        "user.name=launcher",
        "-c",
        "user.email=launcher@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        f"core.hooksPath={no_hooks}",
    ]
    for arguments in (
        ["init", "-q"],
        ["add", "-A"],
        [*options, "commit", "-q", "-m", "init"],
    ):
        subprocess.run(  # noqa: S603 - isolated throwaway repository
            [git, *arguments], cwd=tmp_path, check=True, capture_output=True, text=True
        )
    return subprocess.run(  # noqa: S603 - isolated throwaway repository
        [git, "rev-parse", "HEAD"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_worker_launcher_exports_the_checkout_identity(tmp_path: Path) -> None:
    head = _one_commit_checkout(tmp_path)

    assert _run_launcher(tmp_path) == {
        "DITTO_GIT_SHA": head,
        "DITTO_RESEARCH_CODE_VERSION": head,
        "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": environment_identity(
            tmp_path, platform=f"{sys.platform}/{platform.machine()}"
        ),
    }


def test_worker_launcher_keeps_an_explicit_identity(tmp_path: Path) -> None:
    _one_commit_checkout(tmp_path)
    given = {
        "DITTO_GIT_SHA": "a" * 40,
        "DITTO_RESEARCH_CODE_VERSION": "b" * 40,
        "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": "c" * 64,
    }

    assert _run_launcher(tmp_path, **given) == given


def test_worker_launcher_without_identity_inputs_exports_none(tmp_path: Path) -> None:
    assert _run_launcher(tmp_path) == dict.fromkeys(_IDENTITY_KEYS)
