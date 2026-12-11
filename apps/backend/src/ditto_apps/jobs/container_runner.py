"""
Distroless container supervisor for the Ditto Prefect server and worker.

Runs without ``/bin/sh`` by launching Prefect via ``sys.executable -m prefect``,
waiting for ``http://127.0.0.1:<port>/api/health`` to return HTTP 200, starting
the worker against that local server, and cleanly tearing down both processes
on ``SIGTERM``/``SIGINT`` or unexpected child exit.
"""

from __future__ import annotations

import argparse
import http.client
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import FrameType
from typing import Protocol
from urllib.parse import urlparse

DEFAULT_SERVER_HOST = "0.0.0.0"  # noqa: S104 - container bridge listener behind loopback host publication
DEFAULT_SERVER_PORT = 4200
DEFAULT_WORK_POOL = "default"
DEFAULT_HEALTH_TIMEOUT_SECONDS = 30.0
DEFAULT_POLL_INTERVAL_SECONDS = 1.0
DEFAULT_REQUEST_TIMEOUT_SECONDS = 3.0
DEFAULT_SHUTDOWN_TIMEOUT_SECONDS = 10.0
_SUPERVISE_POLL_INTERVAL_SECONDS = 0.25
_HTTP_OK = 200
_MAX_PORT = 65535


class _ProcessLike(Protocol):
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


_PopenFn = Callable[..., _ProcessLike]
_HealthProbeFn = Callable[[str, float], bool]
_SleepFn = Callable[[float], None]
_MonotonicFn = Callable[[], float]


@dataclass(frozen=True, slots=True)
class RunnerConfig:
    """Configuration for supervising Prefect server and worker."""

    pool: str = DEFAULT_WORK_POOL
    host: str = DEFAULT_SERVER_HOST
    port: int = DEFAULT_SERVER_PORT
    health_timeout: float = DEFAULT_HEALTH_TIMEOUT_SECONDS
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT_SECONDS
    shutdown_timeout: float = DEFAULT_SHUTDOWN_TIMEOUT_SECONDS


def _default_popen(
    command: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> _ProcessLike:
    return subprocess.Popen(  # noqa: S603 - fixed sys.executable + prefect CLI args
        list(command),
        env=dict(env) if env is not None else None,
    )


def probe_loopback_health(url: str, timeout: float) -> bool:
    """Probe a loopback HTTP health endpoint without proxy or shell indirection."""
    parsed = urlparse(url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.port is None:
        raise ValueError(f"health probe only permits loopback http URLs: {url!r}")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    connection = http.client.HTTPConnection("127.0.0.1", parsed.port, timeout=timeout)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        return response.status == _HTTP_OK
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


@dataclass(frozen=True, slots=True)
class RunnerRuntime:
    """Injectable process, probe, and clock primitives for deterministic testing."""

    popen: _PopenFn = _default_popen
    probe_health: _HealthProbeFn = probe_loopback_health
    sleep: _SleepFn = time.sleep
    monotonic: _MonotonicFn = time.monotonic


def build_server_command(
    *,
    host: str = DEFAULT_SERVER_HOST,
    port: int = DEFAULT_SERVER_PORT,
) -> list[str]:
    """Build the shell-free Prefect server argv."""
    command = [
        sys.executable,
        "-m",
        "prefect",
        "server",
        "start",
        "--host",
        host,
    ]
    if port != DEFAULT_SERVER_PORT:
        command.extend(["--port", str(port)])
    return command


def build_worker_command(*, pool: str = DEFAULT_WORK_POOL) -> list[str]:
    """Build the shell-free Prefect worker argv."""
    return [
        sys.executable,
        "-m",
        "prefect",
        "worker",
        "start",
        "--pool",
        pool,
    ]


def build_worker_env(
    base_env: Mapping[str, str],
    *,
    port: int = DEFAULT_SERVER_PORT,
) -> dict[str, str]:
    """Ensure the co-located worker talks to the local Prefect server."""
    env = dict(base_env)
    env.setdefault("PREFECT_API_URL", f"http://127.0.0.1:{port}/api")
    return env


def _normalize_exit_code(returncode: int, *, zero_as_error: bool = False) -> int:
    if returncode < 0:
        return 128 + abs(returncode)
    if returncode == 0 and zero_as_error:
        return 1
    return returncode


def _terminate_process(
    process: _ProcessLike,
    *,
    timeout_seconds: float,
) -> None:
    if process.poll() is not None:
        return
    try:
        process.terminate()
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except ProcessLookupError:
            return
        process.wait(timeout=timeout_seconds)


def _validate_config(config: RunnerConfig) -> None:
    if not config.pool.strip():
        raise ValueError("work pool name must be non-empty")
    if not config.host.strip():
        raise ValueError("server host must be non-empty")
    if not (1 <= config.port <= _MAX_PORT):
        raise ValueError(
            f"server port must be between 1 and {_MAX_PORT}: {config.port}"
        )
    for name, value in (
        ("health_timeout", config.health_timeout),
        ("poll_interval", config.poll_interval),
        ("request_timeout", config.request_timeout),
        ("shutdown_timeout", config.shutdown_timeout),
    ):
        if value <= 0:
            raise ValueError(f"{name} must be positive: {value}")


def _wait_for_server_health(
    server: _ProcessLike,
    *,
    config: RunnerConfig,
    runtime: RunnerRuntime,
    health_url: str,
    stop_requested: Callable[[], int | None],
) -> tuple[bool, int]:
    deadline = runtime.monotonic() + config.health_timeout
    while True:
        if stop_requested() is not None:
            return False, 0
        server_rc = server.poll()
        if server_rc is not None:
            sys.stderr.write(
                f"ditto-job: prefect server exited early with code {server_rc}\n"
            )
            return False, _normalize_exit_code(server_rc, zero_as_error=True)
        if runtime.probe_health(health_url, config.request_timeout):
            return True, 0
        remaining = deadline - runtime.monotonic()
        if remaining <= 0:
            sys.stderr.write(
                "ditto-job: prefect server health check timed out after "
                + f"{config.health_timeout:.1f}s ({health_url})\n"
            )
            return False, 1
        runtime.sleep(min(config.poll_interval, remaining))


def _supervise_processes(
    server: _ProcessLike,
    worker: _ProcessLike,
    *,
    poll_interval: float,
    sleep: _SleepFn,
    stop_requested: Callable[[], int | None],
) -> int:
    supervise_interval = min(poll_interval, _SUPERVISE_POLL_INTERVAL_SECONDS)
    while True:
        if stop_requested() is not None:
            return 0
        worker_rc = worker.poll()
        if worker_rc is not None:
            sys.stderr.write(
                f"ditto-job: prefect worker exited with code {worker_rc}\n"
            )
            return _normalize_exit_code(worker_rc)
        server_rc = server.poll()
        if server_rc is not None:
            sys.stderr.write(
                "ditto-job: prefect server exited unexpectedly with code "
                + f"{server_rc}\n"
            )
            return _normalize_exit_code(server_rc, zero_as_error=True)
        sleep(supervise_interval)


def run_container_job(
    config: RunnerConfig | None = None,
    *,
    runtime: RunnerRuntime | None = None,
) -> int:
    """Supervise Prefect server + worker in a shell-free Distroless container."""
    resolved_config = RunnerConfig() if config is None else config
    resolved_runtime = RunnerRuntime() if runtime is None else runtime
    _validate_config(resolved_config)

    stop_signal: int | None = None

    def _handle_stop(signum: int, _frame: FrameType | None) -> None:
        nonlocal stop_signal
        if stop_signal is None:
            stop_signal = signum

    previous_handlers: dict[
        signal.Signals, Callable[[int, FrameType | None], object] | int | None
    ] = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous_handlers[sig] = signal.signal(sig, _handle_stop)

    server: _ProcessLike | None = None
    worker: _ProcessLike | None = None
    health_url = f"http://127.0.0.1:{resolved_config.port}/api/health"

    try:
        server = resolved_runtime.popen(
            build_server_command(
                host=resolved_config.host,
                port=resolved_config.port,
            )
        )
        ready, exit_code = _wait_for_server_health(
            server,
            config=resolved_config,
            runtime=resolved_runtime,
            health_url=health_url,
            stop_requested=lambda: stop_signal,
        )
        if not ready:
            return exit_code
        if stop_signal is not None:
            return 0
        worker = resolved_runtime.popen(
            build_worker_command(pool=resolved_config.pool),
            env=build_worker_env(os.environ, port=resolved_config.port),
        )
        return _supervise_processes(
            server,
            worker,
            poll_interval=resolved_config.poll_interval,
            sleep=resolved_runtime.sleep,
            stop_requested=lambda: stop_signal,
        )
    finally:
        if worker is not None:
            _terminate_process(worker, timeout_seconds=resolved_config.shutdown_timeout)
        if server is not None:
            _terminate_process(server, timeout_seconds=resolved_config.shutdown_timeout)
        for sig, previous in previous_handlers.items():
            signal.signal(sig, previous)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    default_pool = os.environ.get("DITTO_PREFECT_WORK_POOL") or DEFAULT_WORK_POOL
    parser = argparse.ArgumentParser(
        prog="python -m ditto_apps.jobs.container_runner",
        description="Run Prefect server and worker inside the Distroless job image.",
    )
    parser.add_argument(
        "--pool",
        default=default_pool,
        help="Prefect work pool name (defaults to DITTO_PREFECT_WORK_POOL or default).",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_SERVER_HOST,
        help="Bind host for Prefect server (default: 0.0.0.0).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_SERVER_PORT,
        help="Port for Prefect server (default: 4200).",
    )
    parser.add_argument(
        "--health-timeout",
        type=float,
        default=DEFAULT_HEALTH_TIMEOUT_SECONDS,
        help="Seconds to wait for Prefect server readiness (default: 30).",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        help="Seconds between health polls (default: 1).",
    )
    parser.add_argument(
        "--request-timeout",
        type=float,
        default=DEFAULT_REQUEST_TIMEOUT_SECONDS,
        help="Timeout in seconds for each health request (default: 3).",
    )
    parser.add_argument(
        "--shutdown-timeout",
        type=float,
        default=DEFAULT_SHUTDOWN_TIMEOUT_SECONDS,
        help="Seconds to wait before SIGKILL during shutdown (default: 10).",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for the Distroless Prefect job container."""
    args = _parse_args(argv)
    config = RunnerConfig(
        pool=args.pool,
        host=args.host,
        port=args.port,
        health_timeout=args.health_timeout,
        poll_interval=args.poll_interval,
        request_timeout=args.request_timeout,
        shutdown_timeout=args.shutdown_timeout,
    )
    try:
        return run_container_job(config)
    except ValueError as error:
        sys.stderr.write(f"ditto-job: invalid configuration: {error}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
