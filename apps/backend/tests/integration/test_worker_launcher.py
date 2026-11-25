"""The versioned launcher controls logging and code identity in the worker."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from prefect.settings import get_current_settings
from tooling.release.environment_identity import (
    IDENTITY_INPUTS,
    environment_identity,
    host_platform,
)

REPO = Path(__file__).resolve().parents[4]
_IDENTITY_KEYS = (
    "DITTO_GIT_SHA",
    "DITTO_RESEARCH_CODE_VERSION",
    "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH",
)

# Replace only the long-lived worker CLI; execute a real Prefect flow and lazy
# application logging in its child, without API observability setup.
_LOGGING_WORKER_CLI = (
    "import subprocess, sys\n"
    "from prefect import flow\n"
    "from ditto_platform.foundation import logger\n"
    "@flow\n"
    "def probe():\n"
    "    logger.debug('worker-debug-probe')\n"
    "    logger.info('worker-info-probe')\n"
    "    logger.error('worker-error-probe')\n"
    "    subprocess.run([sys.executable, '-c', "
    + repr(
        "from ditto_platform.foundation import logger; "
        "logger.debug('child-debug-probe'); "
        "logger.info('child-info-probe'); "
        "logger.error('child-error-probe')"
    )
    + "], check=True)\n"
    "probe()\n"
)
_IDENTITY_WORKER_CLI = (
    "import json, os\n"
    f"for key in {_IDENTITY_KEYS!r}:\n"
    "    print('identity', key, json.dumps(os.environ.get(key)))\n"
)


def _checkout(tmp_path: Path, worker_cli: str) -> Path:
    """Install the launcher and a fake .venv whose `prefect` runs the given script."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    launcher = scripts / "start-prefect-worker.sh"
    shutil.copyfile(REPO / "scripts/start-prefect-worker.sh", launcher)
    binaries = tmp_path / ".venv/bin"
    binaries.mkdir(parents=True)
    python = binaries / "python"
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o755)
    prefect = binaries / "prefect"
    prefect.write_text(f"#!{sys.executable}\n{worker_cli}")
    prefect.chmod(0o755)
    return launcher


def _run_launcher(
    launcher: Path, tmp_path: Path, **extra_env: str
) -> subprocess.CompletedProcess[str]:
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
        **extra_env,
    )
    return subprocess.run(  # noqa: S603 - isolated, fixed local launcher
        ["/bin/sh", str(launcher)], env=env, check=True, capture_output=True, text=True
    )


def _worker_log(tmp_path: Path) -> str:
    return (tmp_path / "cache/prefect-worker/worker.log").read_text()


def _one_commit_checkout(tmp_path: Path, *, lock_inputs: bool = True) -> str:
    """Give the fake checkout a commit and, unless asked otherwise, the lock inputs."""
    if lock_inputs:
        for relative in IDENTITY_INPUTS:
            target = tmp_path / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(relative)
    (tmp_path / "tooling").symlink_to(REPO / "tooling")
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


def _run_identity_launcher(
    tmp_path: Path, **given: str
) -> subprocess.CompletedProcess[str]:
    return _run_launcher(_checkout(tmp_path, _IDENTITY_WORKER_CLI), tmp_path, **given)


def _exported_identity(output: str) -> dict[str, str | None]:
    exported: dict[str, str | None] = dict.fromkeys(_IDENTITY_KEYS)
    for line in output.splitlines():
        if line.startswith("identity "):
            _, key, value = line.split()
            exported[key] = json.loads(value)
    return exported


@pytest.mark.slow
@pytest.mark.parametrize("diagnostic", [False, True])
def test_worker_launcher_logging(
    tmp_path: Path, prefect_test_session: None, diagnostic: bool
) -> None:
    del prefect_test_session
    launcher = _checkout(tmp_path, _LOGGING_WORKER_CLI)

    _run_launcher(
        launcher, tmp_path, **({"LOGURU_LEVEL": "DEBUG"} if diagnostic else {})
    )

    output = _worker_log(tmp_path)
    assert "Finished in state Completed" in output
    for prefix in ("worker", "child"):
        assert f"{prefix}-info-probe" in output
        assert f"{prefix}-error-probe" in output
        assert (f"{prefix}-debug-probe" in output) is diagnostic


def test_worker_launcher_exports_the_checkout_identity(tmp_path: Path) -> None:
    head = _one_commit_checkout(tmp_path)

    completed = _run_identity_launcher(tmp_path)

    assert _exported_identity(_worker_log(tmp_path)) == {
        "DITTO_GIT_SHA": head,
        "DITTO_RESEARCH_CODE_VERSION": head,
        "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": environment_identity(
            tmp_path, platform=host_platform()
        ),
    }
    assert completed.stderr == ""


def test_worker_launcher_keeps_an_explicit_identity(tmp_path: Path) -> None:
    _one_commit_checkout(tmp_path)
    given = {
        "DITTO_GIT_SHA": "a" * 40,
        "DITTO_RESEARCH_CODE_VERSION": "b" * 40,
        "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": "c" * 64,
    }

    _run_identity_launcher(tmp_path, **given)

    assert _exported_identity(_worker_log(tmp_path)) == given


def test_worker_launcher_does_not_complete_a_partial_identity(tmp_path: Path) -> None:
    _one_commit_checkout(tmp_path)

    _run_identity_launcher(tmp_path, DITTO_RESEARCH_CODE_VERSION="b" * 40)

    assert _exported_identity(_worker_log(tmp_path)) == {
        "DITTO_GIT_SHA": None,
        "DITTO_RESEARCH_CODE_VERSION": "b" * 40,
        "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": None,
    }


def test_worker_launcher_exports_nothing_from_an_incomplete_checkout(
    tmp_path: Path,
) -> None:
    _one_commit_checkout(tmp_path, lock_inputs=False)

    completed = _run_identity_launcher(tmp_path)

    assert _exported_identity(_worker_log(tmp_path)) == dict.fromkeys(_IDENTITY_KEYS)
    assert "code identity is incomplete" in completed.stderr


def test_worker_launcher_outside_a_checkout_stays_silent(tmp_path: Path) -> None:
    completed = _run_identity_launcher(tmp_path)

    assert _exported_identity(_worker_log(tmp_path)) == dict.fromkeys(_IDENTITY_KEYS)
    assert "code identity" not in completed.stderr
