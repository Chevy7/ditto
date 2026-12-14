#!/usr/bin/env python3
"""Start and supervise an isolated API and Web development pair."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from types import FrameType
from typing import Final

from ditto_apps.api.app_metadata import SUPPORTED_API_CONTRACT_VERSION

from tooling.dev.toolchain import node_executable

_SEC_CSV = (
    "ANTHROPIC_API_KEY,AWS_SECRET_ACCESS_KEY,DATABASE_PASSWORD,DATABASE_URL,"
    "DEEPSEEK_API_KEY,FRED_API_KEY,GH_TOKEN,GITHUB_TOKEN,OPENAI_API_KEY,"
    "SENTRY_DSN,TUSHARE_TOKEN"
)
SECRET_NAMES = set(_SEC_CSV.split(","))
SECRET_NAME_FRAGMENTS: Final = ("CREDENTIAL", "PASSWORD", "PRIVATE_KEY", "SECRET")
_LEG_CSV = (
    "DATA_ROOT,DITTO_BASE_DIR,DITTO_DATA_ROOT,DITTO_RUNTIME_DIR,"
    "DITTO_TRADING_SQLITE_PATH,DUCKDB_PATH,LOG_DIR,SQLITE_PATH"
)
LEGACY_RUNTIME_PATH_NAMES: Final = frozenset(_LEG_CSV.split(","))
HTTP_OK, _MAX_PORT_ATTEMPTS = 200, 32
_PG_GRACE, _PG_KILL_WAIT, _PG_POLL = 5.0, 5.0, 0.05
_FULL_GIT_SHA = re.compile(r"^[0-9a-f]{40}$")
_API_TAIL_S = "--interface asgi --host 127.0.0.1 --port"
_API_TAIL = _API_TAIL_S.split()
type SignalHandler = (
    Callable[[int, FrameType | None], object] | int | signal.Handlers | None
)
_OBS_CFG = (
    "LOG_LEVEL={level}\nLOG_FORMAT=console\nLOG_TO_CONSOLE=true\nLOG_TO_FILE=true\n"
    "TRACING_ENABLED=true\nTRACING_EXPORTER=none\nTRACING_SAMPLE_RATE=1\n"
    "METRICS_ENABLED=false\nMETRICS_EXPORTER=none\n"
)
_DATA_SRC_CFG = (
    "TUSHARE_TOKEN=ditto-isolated-placeholder\nFRED_API_KEY=\n"
    "HTTP_BASE_URL=http://127.0.0.1:9/disabled\nHTTP_TIMEOUT=1.0\n"
    "RETRY_MAX_ATTEMPTS=1\nRETRY_MULTIPLIER=1.0\nRETRY_MIN_WAIT=0.1\n"
    "RETRY_MAX_WAIT=1.0\nRATE_LIMIT_PROFILE=free\nTDX_PATH={tdx_path}\n"
)


class ShutdownRequested(Exception):
    def __init__(self, signal_number: int) -> None:
        super().__init__(f"shutdown requested by signal {signal_number}")
        self.signal_number = signal_number


def _is_sensitive(name: str) -> bool:
    u = name.upper()
    return (
        u in SECRET_NAMES
        or u.endswith(("_API_KEY", "_TOKEN"))
        or any(f in u for f in SECRET_NAME_FRAGMENTS)
    )


def write_isolated_data_source_configuration(config_root: Path, env_name: str) -> None:
    target = config_root / "config" / env_name / "data_source.env"
    target.parent.mkdir(parents=True, exist_ok=True)
    text = _DATA_SRC_CFG.format(tdx_path=config_root / "unavailable-tdx")
    target.write_text(text, encoding="utf-8")


def write_observability_config(
    config_root: Path, env_name: str, level: str = "INFO"
) -> None:
    obs = config_root / "config" / env_name / "observability.env"
    obs.parent.mkdir(parents=True, exist_ok=True)
    obs.write_text(_OBS_CFG.format(level=level), encoding="utf-8")


def isolated_runtime_environment(
    workspace_root: Path, source: Mapping[str, str]
) -> dict[str, str]:
    resolved = workspace_root.resolve()
    h = hashlib.sha256(os.fsencode(resolved)).hexdigest()[:12]
    rt = resolved / ".cache/ditto-dev" / h
    roots = {
        "DITTO_CONFIG_ROOT": rt / "config",
        "DITTO_STATE_ROOT": rt / "state",
        "DITTO_CACHE_ROOT": rt / "cache",
        "DITTO_LOG_DIR": rt / "logs",
    }
    for path in roots.values():
        path.mkdir(parents=True, exist_ok=True)
    env = {
        k: v
        for k, v in source.items()
        if not _is_sensitive(k) and k not in LEGACY_RUNTIME_PATH_NAMES
    }
    env.update(
        {k: str(v) for k, v in roots.items()},
        DITTO_ALLOW_REAL_DATA="0",
        DITTO_RUNTIME_PROFILE="development-isolated",
        ENVIRONMENT="development",
        OTEL_SDK_DISABLED="false",
        PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",
        PYTHONUNBUFFERED="1",
    )
    env.pop("VITE_API_BASE_URL", None)
    env.pop("VITE_USE_MOCK", None)
    write_observability_config(roots["DITTO_CONFIG_ROOT"], "development")
    write_isolated_data_source_configuration(roots["DITTO_CONFIG_ROOT"], "development")
    return env


def development_cohort_environment(workspace_root: Path) -> dict[str, str]:
    if (git := shutil.which("git")) is None:
        raise RuntimeError("Git is unavailable for development cohort metadata")
    cmd = [git, "rev-parse", "--verify", "HEAD^{commit}"]
    res = subprocess.run(
        cmd, cwd=workspace_root, capture_output=True, text=True, check=False
    )
    sha = res.stdout.strip()
    if res.returncode != 0 or not _FULL_GIT_SHA.fullmatch(sha):
        raise RuntimeError(f"could not resolve Git HEAD: {res.stderr.strip() or sha}")
    try:
        manifest = json.loads((workspace_root / "package.json").read_text("utf-8"))
        contract = (workspace_root / "contracts/openapi/v1.json").read_bytes()
    except (OSError, json.JSONDecodeError) as err:
        raise RuntimeError(f"could not read manifest/contract: {err}") from err
    ver = manifest.get("version") if isinstance(manifest, dict) else None
    if not isinstance(ver, str) or not ver.strip():
        raise RuntimeError("workspace package.json must declare a product version")
    return {
        "DITTO_PRODUCT_VERSION": ver.strip(),
        "DITTO_GIT_SHA": sha,
        "DITTO_API_CONTRACT_VERSION": SUPPORTED_API_CONTRACT_VERSION,
        "DITTO_API_CONTRACT_SHA256": hashlib.sha256(contract).hexdigest(),
    }


def available_port(requested: int) -> int:
    if requested:
        return requested
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def service_ports(requested_api: int, requested_web: int) -> tuple[int, int]:
    if requested_api and requested_api == requested_web:
        raise ValueError("explicit API and Web ports must differ")
    api_port = available_port(requested_api)
    for _ in range(_MAX_PORT_ATTEMPTS):
        if (web_port := available_port(requested_web)) != api_port:
            return api_port, web_port
        if requested_web:
            break
    raise RuntimeError("could not allocate distinct API and Web ports")


def _poll(
    proc: subprocess.Popen[bytes],
    timeout: float,
    interval: float,
    probe: Callable[[], str | None],
    label: str,
) -> None:
    deadline, last_err = time.monotonic() + timeout, "not attempted"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"process exited with {proc.returncode} before {label}")
        if (err := probe()) is None:
            return
        last_err = err
        time.sleep(interval)
    raise TimeoutError(f"timed out waiting for {label}: {last_err}")


def wait_until_ready(
    host: str, port: int, path: str, process: subprocess.Popen[bytes], timeout: float
) -> None:
    def _check() -> str | None:
        conn = http.client.HTTPConnection(host, port, timeout=0.5)
        try:
            conn.request("GET", path)
            r = conn.getresponse()
            return None if r.status == HTTP_OK else f"HTTP {r.status}"
        except (OSError, http.client.HTTPException) as err:
            return str(err)
        finally:
            conn.close()

    _poll(process, timeout, 0.1, _check, f"readiness: http://{host}:{port}{path}")


def wait_until_listening(
    host: str, port: int, process: subprocess.Popen[bytes], timeout: float
) -> None:
    def _check() -> str | None:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return None
        except OSError as err:
            return str(err)

    _poll(process, timeout, 0.05, _check, f"listener {host}:{port}")


def spawn_managed(
    command: list[str],
    root: Path,
    environment: Mapping[str, str],
    *,
    capture_output: bool = False,
) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        command,
        cwd=root,
        env=environment,
        start_new_session=True,
        stdout=subprocess.PIPE if capture_output else None,
        stderr=subprocess.STDOUT if capture_output else None,
    )


def _wait_pg_exit(proc: subprocess.Popen[bytes], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        proc.poll()
        try:
            os.killpg(proc.pid, 0)
        except (ProcessLookupError, PermissionError):
            return True
        if (rem := deadline - time.monotonic()) <= 0:
            return False
        time.sleep(min(_PG_POLL, rem))


def terminate_managed(process: subprocess.Popen[bytes]) -> None:
    pgid = process.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    if not _wait_pg_exit(process, _PG_GRACE):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if not _wait_pg_exit(process, _PG_KILL_WAIT):
            raise RuntimeError(f"process group {pgid} survived SIGKILL during cleanup")
    if process.poll() is None:
        process.wait(timeout=_PG_KILL_WAIT)


def backend_command(api_port: int, target: str = "ditto_apps.main:app") -> list[str]:
    return [
        sys.executable,
        "-m",
        "ditto_apps.server",
        target,
        *_API_TAIL,
        str(api_port),
    ]


def development_commands(
    root: Path, api_port: int, web_port: int
) -> tuple[list[str], list[str]]:
    vite = str(root / "apps/web/node_modules/vite/bin/vite.js")
    web = [
        node_executable(root),
        vite,
        "--host",
        "127.0.0.1",
        "--port",
        str(web_port),
        "--strictPort",
    ]
    return backend_command(api_port), web


def supervise(root: Path, api_port: int, web_port: int, timeout: float) -> int:
    env = isolated_runtime_environment(root, os.environ)
    env.update(development_cohort_environment(root))
    api_url, web_url = f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{web_port}"
    env.update(
        DITTO_API_ORIGIN=api_url,
        VITE_DEV_API_TARGET=api_url,
        CORS_ORIGINS=web_url,
        DITTO_CORS_ORIGINS=web_url,
    )
    api_cmd, web_cmd = development_commands(root, api_port, web_port)
    procs: list[subprocess.Popen[bytes]] = []
    prev: dict[int, SignalHandler] = {}

    def on_sig(num: int, _frame: FrameType | None) -> None:
        raise ShutdownRequested(num)

    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            prev[sig] = signal.getsignal(sig)
            signal.signal(sig, on_sig)
        procs.append(spawn_managed(api_cmd, root, env))
        procs.append(spawn_managed(web_cmd, root, env))
        wait_until_ready("127.0.0.1", api_port, "/readyz", procs[0], timeout)
        wait_until_ready("127.0.0.1", web_port, "/", procs[1], timeout)
        print(f"Ditto ready: API {api_url}, Web {web_url}")
        while True:
            if exited := [p for p in procs if p.poll() is not None]:
                return next((p.returncode or 1 for p in exited), 1)
            time.sleep(0.2)
    except ShutdownRequested as req:
        return 128 + req.signal_number
    except KeyboardInterrupt:
        return 130
    finally:
        for proc in reversed(procs):
            terminate_managed(proc)
        for sig, h in prev.items():
            signal.signal(sig, h)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--api-port", type=int, default=0)
    p.add_argument("--web-port", type=int, default=0)
    p.add_argument("--readiness-timeout", type=float, default=60.0)
    a = p.parse_args()
    ap, wp = service_ports(a.api_port, a.web_port)
    return supervise(Path(__file__).resolve().parents[2], ap, wp, a.readiness_timeout)


if __name__ == "__main__":
    raise SystemExit(main())
