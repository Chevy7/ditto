#!/usr/bin/env python3
"""Run Playwright against a production Web build and an isolated real API."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

from tooling.dev.supervisor import (
    backend_command,
    isolated_runtime_environment,
    service_ports,
    spawn_managed,
    terminate_managed,
    wait_until_listening,
    wait_until_ready,
    write_isolated_data_source_configuration,
)
from tooling.dev.toolchain import node_executable, validate_toolchain
from tooling.dev.workstation_web import write_live_runtime_config

_ISOLATED_OBSERVABILITY_CONFIG = """\
LOG_LEVEL=WARNING
LOG_FORMAT=console
LOG_TO_CONSOLE=true
LOG_TO_FILE=true
TRACING_ENABLED=true
TRACING_EXPORTER=none
TRACING_SAMPLE_RATE=1
METRICS_ENABLED=false
METRICS_EXPORTER=none
VM_ENDPOINT=http://127.0.0.1:9/disabled
"""
_FULL_GIT_SHA_LENGTH = 40
# Two cores per lane: one for the fixture API and one for Chromium and Vite.
_DEFAULT_WORKERS = max(1, min(4, (os.cpu_count() or 1) // 2))
_MAX_PORT_ALLOCATION_ATTEMPTS = 64
_MAX_PORT_ATTEMPTS = 3
# Fixture APIs seed Polars data before serving; lanes seeding side by side on a
# loaded host need the same budget as the primary API, not the serial-era 30s.
_FIXTURE_READINESS_SECONDS = 60
_FAILED_OUTPUT_LINES = 60
# Native pools seeded by concurrent lanes; capped per lane like the CI shards.
_LANE_THREAD_CAPS = (
    "POLARS_MAX_THREADS",
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
)

PRIMARY_SPECS: tuple[str, ...] = (
    "cohort.spec.ts",
    "workstation-v2.spec.ts",
    "outage.spec.ts",
    "timeout.spec.ts",
    "compatibility.spec.ts",
    "restart.spec.ts",
)

SUPPORTED_PROJECTS: tuple[str, ...] = ("chromium", "webkit")


@dataclass(frozen=True, slots=True)
class _FixtureLane:
    target: str
    prefix: str
    spec: str

    @property
    def name(self) -> str:
        return self.spec.removesuffix(".spec.ts")


# High-leverage full-stack UI journeys (consolidated in Batch 3C to 5 parallel
# fixture lanes covering 100% of authoritative product routes in <2 min).
FIXTURE_LANES: tuple[_FixtureLane, ...] = (
    # Today v2, Markets v2 (Macro / 5000-stock 60Hz Heatmap / ETF), Instrument Hub v2.
    _FixtureLane(
        target="tests.system.fixtures.today_markets_v2_app:app",
        prefix="ditto-system-today-markets-v2-",
        spec="today-markets-v2.spec.ts",
    ),
    # Phase 3 full closed-loop: Screener v2 -> Strategy Studio v3 -> Signals v2
    # -> Unified 3-Account Ledger -> Review Cockpit -> Portfolio Risk v2.
    _FixtureLane(
        target="tests.system.fixtures.phase3_closed_loop_app:app",
        prefix="ditto-system-phase3-closed-loop-",
        spec="phase3-closed-loop.spec.ts",
    ),
    # Consolidated Watchlist catalog (120+ rows) + Instrument Chart + Capital profile.
    _FixtureLane(
        target="tests.system.fixtures.watchlist_chart_app:app",
        prefix="ditto-system-watchlist-chart-",
        spec="watchlist-instrument-chart.spec.ts",
    ),
    # Consolidated Backtest multi-run NAV compare + judgment handoff + trade drill-down.
    _FixtureLane(
        target="tests.system.fixtures.backtest_nav_app:app",
        prefix="ditto-system-backtest-research-loop-",
        spec="backtest-research-loop.spec.ts",
    ),
    # Real Lake v2 evaluation stack driving Factor Lab v2 charts.
    _FixtureLane(
        target="tests.system.fixtures.factor_series_app:app",
        prefix="ditto-system-factor-charts-",
        spec="factor-charts.spec.ts",
    ),
)

_LANES_BY_NAME: dict[str, _FixtureLane] = {lane.name: lane for lane in FIXTURE_LANES}


@dataclass(frozen=True, slots=True)
class _FixtureAcceptance:
    command: list[str]
    prefix: str
    spec: str
    web_root: Path | None = None
    web_port: int | None = None
    isolate_web_dist: bool = False


class _PortPool:
    """Allocate distinct loopback port pairs across concurrent fixture lanes."""

    def __init__(self, initial: Sequence[int] = ()) -> None:
        self._lock = threading.Lock()
        self._reserved: set[int] = set(initial)

    def acquire(self) -> tuple[int, int]:
        with self._lock:
            for _attempt in range(_MAX_PORT_ALLOCATION_ATTEMPTS):
                api_port, web_port = service_ports(0, 0)
                if api_port not in self._reserved and web_port not in self._reserved:
                    self._reserved.add(api_port)
                    self._reserved.add(web_port)
                    return api_port, web_port
        raise RuntimeError("could not allocate distinct loopback ports for system lane")

    def release(self, api_port: int, web_port: int) -> None:
        with self._lock:
            self._reserved.discard(api_port)
            self._reserved.discard(web_port)


class _PortCollision(RuntimeError):
    """Another process bound a lane port between allocation and the server bind."""


def _port_taken(port: int) -> bool:
    """Tell a lost race for ``port`` apart from a server that failed on its own."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return True
        return False


class _SpawnedProcesses:
    """Managed processes started by this run, so an interrupt can stop them all."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._processes: list[subprocess.Popen[bytes]] = []

    def add(self, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._processes.append(process)

    def terminate_all(self) -> None:
        with self._lock:
            processes, self._processes = self._processes, []
        for process in processes:
            if process.poll() is None:
                try:
                    terminate_managed(process)
                except (OSError, RuntimeError):
                    # A lane may be terminating the same group; keep stopping the rest.
                    pass


_SPAWNED_PROCESSES = _SpawnedProcesses()


def _resolve_lanes(requested: Sequence[str]) -> tuple[bool, list[_FixtureLane]]:
    """Resolve CLI ``--lane`` selectors into (run_primary, fixture_lanes)."""
    if not requested:
        return True, list(FIXTURE_LANES)
    run_primary = False
    selected: list[_FixtureLane] = []
    seen: set[str] = set()
    for raw in requested:
        name = raw.strip().removesuffix(".spec.ts")
        if name == "primary":
            run_primary = True
            continue
        lane = _LANES_BY_NAME.get(name)
        if lane is None:
            valid = ", ".join(["primary", *_LANES_BY_NAME])
            raise ValueError(f"unknown system lane '{raw}'; valid lanes: {valid}")
        if name not in seen:
            seen.add(name)
            selected.append(lane)
    return run_primary, selected


def _cohort_environment(root: Path, *, git_sha: str | None = None) -> dict[str, str]:
    """Resolve one exact build/runtime cohort from tracked root facts."""
    workspace = json.loads((root / "package.json").read_text(encoding="utf-8"))
    if not isinstance(workspace, dict):
        raise ValueError("root package.json must contain an object")
    product_version = workspace.get("version")
    if not isinstance(product_version, str) or not product_version.strip():
        raise ValueError("root package.json must declare a product version")
    if git_sha is None:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            check=False,
            text=True,
        )
        if result.returncode != 0:
            raise RuntimeError("could not resolve the system-test Git SHA")
        git_sha = result.stdout.strip()
    if len(git_sha) != _FULL_GIT_SHA_LENGTH or any(
        character not in "0123456789abcdef" for character in git_sha
    ):
        raise ValueError(
            "system-test Git SHA must be 40 lowercase hexadecimal characters"
        )
    contract = (root / "contracts" / "openapi" / "v1.json").read_bytes()
    return {
        "DITTO_RESEARCH_CODE_VERSION": git_sha,
        "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": hashlib.sha256(
            (root / "uv.lock").read_bytes()
        ).hexdigest(),
        "DITTO_PRODUCT_VERSION": product_version,
        "DITTO_GIT_SHA": git_sha,
        "DITTO_API_CONTRACT_VERSION": "v1",
        "DITTO_API_CONTRACT_SHA256": hashlib.sha256(contract).hexdigest(),
    }


def _run(
    command: list[str],
    root: Path,
    environment: dict[str, str],
    *,
    capture_output: bool = False,
) -> None:
    """Run one tool to completion; captured runs are stopped by an interrupt."""
    detail = ""
    if capture_output:
        process = spawn_managed(command, root, environment, capture_output=True)
        _SPAWNED_PROCESSES.add(process)
        try:
            output, _ = process.communicate()
        except BaseException:
            terminate_managed(process)
            raise
        code = process.returncode
        detail = "\n".join(
            output.decode(errors="replace").splitlines()[-_FAILED_OUTPUT_LINES:]
        )
    else:
        result = subprocess.run(command, cwd=root, env=environment, check=False)
        code = result.returncode
    if code != 0:
        raise RuntimeError(
            f"command failed with exit code {code}: {' '.join(command)}"
            + (f"\n{detail}" if detail else "")
        )


def _isolated_system_environment(
    root: Path,
    temporary_root: Path,
    api_port: int,
    web_port: int,
    *,
    source: Mapping[str, str] | None = None,
    output_root: Path | None = None,
) -> dict[str, str]:
    environment = isolated_runtime_environment(root, source or os.environ)
    for name, leaf in (
        ("DITTO_CONFIG_ROOT", "config"),
        ("DITTO_STATE_ROOT", "state"),
        ("DITTO_CACHE_ROOT", "cache"),
        ("DITTO_LOG_DIR", "logs"),
    ):
        path = temporary_root / leaf
        path.mkdir(parents=True, exist_ok=True)
        environment[name] = str(path)
    config_file = (
        Path(environment["DITTO_CONFIG_ROOT"])
        / "config"
        / "testing"
        / "observability.env"
    )
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(_ISOLATED_OBSERVABILITY_CONFIG, encoding="utf-8")
    write_isolated_data_source_configuration(
        Path(environment["DITTO_CONFIG_ROOT"]),
        "testing",
    )
    api_origin = f"http://127.0.0.1:{api_port}"
    web_origin = f"http://127.0.0.1:{web_port}"
    browser_output_root = output_root or temporary_root / "browser"
    browser_output_root.mkdir(parents=True, exist_ok=True)
    environment.update(
        {
            "CORS_ORIGINS": web_origin,
            "DITTO_CORS_ORIGINS": web_origin,
            "DITTO_SYSTEM_API_ORIGIN": api_origin,
            "DITTO_SYSTEM_OUTPUT_ROOT": str(browser_output_root),
            "DITTO_SYSTEM_WEB_ORIGIN": web_origin,
            "ENVIRONMENT": "testing",
        }
    )
    # Runtime selection is an external production artifact, never a Vite build
    # switch. Drop inherited legacy values so a caller cannot silently build a
    # mock or remote-API bundle and then claim live system evidence.
    environment.pop("VITE_API_BASE_URL", None)
    environment.pop("VITE_USE_MOCK", None)
    return environment


def _write_runtime_config(web_root: Path, api_port: int) -> None:
    write_live_runtime_config(web_root / "dist", api_port)


def _preview_command(root: Path, node: str, web_port: int) -> list[str]:
    """Use the already-installed workspace Vite binary without package resolution."""
    return [
        node,
        str(root / "apps" / "web" / "node_modules" / "vite" / "bin" / "vite.js"),
        "preview",
        "--host",
        "127.0.0.1",
        "--port",
        str(web_port),
        "--strictPort",
    ]


def _playwright_command(
    root: Path, node: str, spec: str, *, project: str = "chromium"
) -> list[str]:
    """Use the pinned root Playwright CLI and one explicit lifecycle phase."""
    return [
        node,
        str(root / "node_modules" / "@playwright" / "test" / "cli.js"),
        "test",
        "--config",
        str(root / "tests" / "system" / "playwright.config.ts"),
        f"--project={project}",
        spec,
    ]


def _blackhole_command(port: int) -> list[str]:
    """Build a deterministic loopback server command for timeout evidence."""
    return [
        sys.executable,
        str(Path(__file__).with_name("blackhole.py")),
        "--port",
        str(port),
    ]


def _fixture_api_command(target: str, port: int) -> list[str]:
    return [
        sys.executable,
        "-m",
        "ditto_apps.server",
        target,
        "--interface",
        "asgi",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]


def _incompatible_cohort_api_command(port: int) -> list[str]:
    """Run a real HTTP peer that truthfully declares an unsupported API major."""
    return _fixture_api_command(
        "tests.system.fixtures.incompatible_cohort_app:app",
        port,
    )


def _run_playwright(
    root: Path,
    node: str,
    spec: str,
    environment: dict[str, str],
    *,
    capture_output: bool = False,
    project: str = "chromium",
) -> None:
    phase_environment = dict(environment)
    output_root = Path(environment["DITTO_SYSTEM_OUTPUT_ROOT"])
    phase_environment["DITTO_SYSTEM_OUTPUT_ROOT"] = str(output_root / Path(spec).stem)
    _run(
        _playwright_command(root, node, spec, project=project),
        root,
        phase_environment,
        capture_output=capture_output,
    )


def _spawn_ready(
    command: list[str],
    root: Path,
    environment: dict[str, str],
    *,
    port: int,
    path: str,
    timeout: float,
) -> subprocess.Popen[bytes]:
    process = spawn_managed(command, root, environment)
    _SPAWNED_PROCESSES.add(process)
    try:
        wait_until_ready("127.0.0.1", port, path, process, timeout)
    except BaseException as error:
        terminate_managed(process)
        if isinstance(error, (RuntimeError, TimeoutError)) and _port_taken(port):
            # Allocated ports are probed, not held, so another process can win the bind.
            raise _PortCollision(
                f"another process holds port {port}: {error}"
            ) from error
        raise
    return process


@dataclass(frozen=True, slots=True)
class _PlaywrightOptions:
    """Shared Playwright execution options across primary and fixture lanes."""

    project: str = "chromium"
    capture_output: bool = False
    cancel: threading.Event | None = None


def _abort_if_cancelled(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise RuntimeError("lane cancelled")


def _run_primary_cohort(
    root: Path,
    web_root: Path,
    node: str,
    ports: tuple[int, int],
    environment: dict[str, str],
    *,
    options: _PlaywrightOptions = _PlaywrightOptions(),
) -> None:
    """Exercise one production artifact through normal and failure lifecycles."""
    api_port, web_port = ports
    api_process: subprocess.Popen[bytes] | None = None
    web_process: subprocess.Popen[bytes] | None = None
    try:
        _abort_if_cancelled(options.cancel)
        api_process = _spawn_ready(
            backend_command(api_port),
            root,
            environment,
            port=api_port,
            path="/readyz",
            timeout=60,
        )
        _abort_if_cancelled(options.cancel)
        web_process = _spawn_ready(
            _preview_command(root, node, web_port),
            web_root,
            environment,
            port=web_port,
            path="/",
            timeout=30,
        )
        _abort_if_cancelled(options.cancel)
        _run_playwright(
            root,
            node,
            "cohort.spec.ts",
            environment,
            capture_output=options.capture_output,
            project=options.project,
        )
        _abort_if_cancelled(options.cancel)
        _run_playwright(
            root,
            node,
            "workstation-v2.spec.ts",
            environment,
            capture_output=options.capture_output,
            project=options.project,
        )

        # A refused connection proves the built Web does not fall back to mocks.
        terminate_managed(api_process)
        api_process = None
        _abort_if_cancelled(options.cancel)
        _run_playwright(
            root,
            node,
            "outage.spec.ts",
            environment,
            capture_output=options.capture_output,
            project=options.project,
        )

        # A connected peer that never produces HTTP bytes separately proves a
        # finite transport deadline.
        _abort_if_cancelled(options.cancel)
        api_process = spawn_managed(_blackhole_command(api_port), root, environment)
        _SPAWNED_PROCESSES.add(api_process)
        try:
            wait_until_listening("127.0.0.1", api_port, api_process, timeout=5)
            _abort_if_cancelled(options.cancel)
            _run_playwright(
                root,
                node,
                "timeout.spec.ts",
                environment,
                capture_output=options.capture_output,
                project=options.project,
            )
        finally:
            terminate_managed(api_process)
            api_process = None

        # Use a real ASGI peer with an incompatible declared major; the normal
        # production app intentionally refuses to start with unsupported build
        # metadata, so this fixture is the honest network-boundary test double.
        _abort_if_cancelled(options.cancel)
        api_process = _spawn_ready(
            _incompatible_cohort_api_command(api_port),
            root,
            environment,
            port=api_port,
            path="/readyz",
            timeout=60,
        )
        _abort_if_cancelled(options.cancel)
        _run_playwright(
            root,
            node,
            "compatibility.spec.ts",
            environment,
            capture_output=options.capture_output,
            project=options.project,
        )

        # Restart on the same test-owned state root and prove durable recovery.
        terminate_managed(api_process)
        api_process = None
        _abort_if_cancelled(options.cancel)
        api_process = _spawn_ready(
            backend_command(api_port),
            root,
            environment,
            port=api_port,
            path="/readyz",
            timeout=60,
        )
        _abort_if_cancelled(options.cancel)
        _run_playwright(
            root,
            node,
            "restart.spec.ts",
            environment,
            capture_output=options.capture_output,
            project=options.project,
        )
    finally:
        if api_process is not None:
            terminate_managed(api_process)
        if web_process is not None:
            terminate_managed(web_process)


def _run_primary_lane(
    root: Path,
    web_root: Path,
    node: str,
    ports: tuple[int, int],
    environment: dict[str, str],
    *,
    options: _PlaywrightOptions = _PlaywrightOptions(),
    isolate_web_dist: bool = False,
) -> _LaneOutcome:
    api_port, _web_port = ports
    started = time.monotonic()
    try:
        if isolate_web_dist:
            _abort_if_cancelled(options.cancel)
            with tempfile.TemporaryDirectory(
                prefix="ditto-system-primary-web-", dir="/tmp"
            ) as tmp_dir:
                serve_root = _prepare_web_serve_root(
                    web_root, Path(tmp_dir), isolate_web_dist=True
                )
                _abort_if_cancelled(options.cancel)
                _write_runtime_config(serve_root, api_port)
                _run_primary_cohort(
                    root, serve_root, node, ports, environment, options=options
                )
        else:
            _write_runtime_config(web_root, api_port)
            _run_primary_cohort(
                root, web_root, node, ports, environment, options=options
            )
    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        return _LaneOutcome("primary", time.monotonic() - started, str(error))
    return _LaneOutcome("primary", time.monotonic() - started)


def _lane_environment(
    environment: Mapping[str, str],
    fixture_root: Path,
    api_port: int,
    web_port: int | None,
) -> dict[str, str]:
    fixture_environment = dict(environment)
    for name, leaf in (
        ("DITTO_STATE_ROOT", "state"),
        ("DITTO_CACHE_ROOT", "cache"),
        ("DITTO_LOG_DIR", "logs"),
    ):
        directory = fixture_root / leaf
        directory.mkdir(parents=True, exist_ok=True)
        fixture_environment[name] = str(directory)
    fixture_environment.update(
        {
            "DITTO_ACCEPTANCE_DATA_ROOT": str(fixture_root),
            "DITTO_ENVIRONMENT": "testing",
            "DITTO_SYSTEM_API_ORIGIN": f"http://127.0.0.1:{api_port}",
        }
    )
    if web_port is not None:
        web_origin = f"http://127.0.0.1:{web_port}"
        fixture_environment.update(
            {
                "CORS_ORIGINS": web_origin,
                "DITTO_CORS_ORIGINS": web_origin,
                "DITTO_SYSTEM_WEB_ORIGIN": web_origin,
            }
        )
    return fixture_environment


def _prepare_web_serve_root(
    web_root: Path, fixture_root: Path, *, isolate_web_dist: bool
) -> Path:
    """Provide a per-lane copy of ``dist`` when running fixture lanes concurrently.

    Serving Vite preview from the isolated directory skips loading
    ``apps/web/vite.config.ts`` (and its route-tree generator plugin) across
    concurrent lanes while keeping each lane's ``ditto-runtime-config.json``
    strictly isolated.
    """
    if not isolate_web_dist:
        return web_root
    lane_web = fixture_root / "web"
    shutil.copytree(web_root / "dist", lane_web / "dist")
    return lane_web


def _run_fixture_acceptance(
    root: Path,
    node: str,
    api_port: int,
    environment: dict[str, str],
    *,
    acceptance: _FixtureAcceptance,
    capture_output: bool = False,
    project: str = "chromium",
) -> None:
    """Run one real-router, real-SQLite fixture in a disposable /tmp root."""
    if (acceptance.web_root is None) != (acceptance.web_port is None):
        raise ValueError("fixture Web root and port must be configured together")
    with tempfile.TemporaryDirectory(
        prefix=acceptance.prefix,
        dir="/tmp",
    ) as fixture_dir:
        fixture_root = Path(fixture_dir)
        fixture_environment = _lane_environment(
            environment, fixture_root, api_port, acceptance.web_port
        )
        api_process = _spawn_ready(
            acceptance.command,
            root,
            fixture_environment,
            port=api_port,
            path="/healthz",
            timeout=_FIXTURE_READINESS_SECONDS,
        )
        web_process: subprocess.Popen[bytes] | None = None
        try:
            if acceptance.web_root is not None and acceptance.web_port is not None:
                serve_root = _prepare_web_serve_root(
                    acceptance.web_root,
                    fixture_root,
                    isolate_web_dist=acceptance.isolate_web_dist,
                )
                _write_runtime_config(serve_root, api_port)
                web_process = _spawn_ready(
                    _preview_command(root, node, acceptance.web_port),
                    serve_root,
                    fixture_environment,
                    port=acceptance.web_port,
                    path="/",
                    timeout=30,
                )
            if capture_output:
                _run_playwright(
                    root,
                    node,
                    acceptance.spec,
                    fixture_environment,
                    capture_output=True,
                    project=project,
                )
            else:
                _run_playwright(
                    root,
                    node,
                    acceptance.spec,
                    fixture_environment,
                    project=project,
                )
        finally:
            if web_process is not None:
                terminate_managed(web_process)
            terminate_managed(api_process)


def _verify_reused_web_build(root: Path, environment: dict[str, str]) -> None:
    """Accept an independently built artifact only for the exact current cohort."""
    metadata = json.loads(
        (root / "apps/web/dist/ditto-build-metadata.json").read_text()
    )
    expected = {
        "gitSha": environment["DITTO_GIT_SHA"],
        "productVersion": environment["DITTO_PRODUCT_VERSION"],
        "apiContractVersion": environment["DITTO_API_CONTRACT_VERSION"],
        "apiContractSha256": environment["DITTO_API_CONTRACT_SHA256"],
    }
    if any(metadata.get(key) != value for key, value in expected.items()):
        raise ValueError("reused Web build does not match current cohort")


@dataclass(frozen=True, slots=True)
class _LaneOutcome:
    name: str
    seconds: float
    error: str | None = None


@dataclass(frozen=True, slots=True)
class _LaneRun:
    """What every fixture lane of one run shares."""

    root: Path
    node: str
    environment: dict[str, str]
    web_root: Path
    ports: _PortPool
    cancel: threading.Event
    project: str = "chromium"


def _execute_fixture_lane(
    lane: _FixtureLane, run: _LaneRun, *, capture_output: bool
) -> _LaneOutcome:
    if run.cancel.is_set():
        return _LaneOutcome(lane.name, 0.0, "interrupted before start")
    started = time.monotonic()
    detail = "lane did not run"
    for attempt in range(1, _MAX_PORT_ATTEMPTS + 1):
        lane_api_port, lane_web_port = run.ports.acquire()
        try:
            _run_fixture_acceptance(
                run.root,
                run.node,
                lane_api_port,
                run.environment,
                acceptance=_FixtureAcceptance(
                    command=_fixture_api_command(lane.target, lane_api_port),
                    prefix=lane.prefix,
                    spec=lane.spec,
                    web_root=run.web_root,
                    web_port=lane_web_port,
                    isolate_web_dist=True,
                ),
                capture_output=capture_output,
                project=run.project,
            )
            return _LaneOutcome(lane.name, time.monotonic() - started)
        except _PortCollision as error:
            detail = str(error)
            retry = f"({attempt}/{_MAX_PORT_ATTEMPTS})"
            print(
                f"system: {lane.name}: {error}; retrying {retry}",
                file=sys.stderr,
                flush=True,
            )
        except (OSError, RuntimeError, TimeoutError, ValueError) as error:
            return _LaneOutcome(lane.name, time.monotonic() - started, str(error))
        finally:
            run.ports.release(lane_api_port, lane_web_port)
    return _LaneOutcome(lane.name, time.monotonic() - started, detail)


def _join_lanes(executor: ThreadPoolExecutor) -> None:
    """Wait for lanes in flight; a repeated interrupt still gets one clean wait."""
    try:
        executor.shutdown(wait=True, cancel_futures=True)
    except KeyboardInterrupt:
        _SPAWNED_PROCESSES.terminate_all()
        executor.shutdown(wait=False, cancel_futures=True)


@dataclass(frozen=True, slots=True)
class _FixtureBatchConfig:
    """Bounded worker pool settings for independent fixture lanes."""

    lanes: Sequence[_FixtureLane] = FIXTURE_LANES
    workers: int = _DEFAULT_WORKERS
    ports: _PortPool | None = None
    project: str = "chromium"


def _run_fixture_lanes(
    root: Path,
    node: str,
    environment: dict[str, str],
    web_root: Path,
    *,
    lanes: Sequence[_FixtureLane] = FIXTURE_LANES,
    workers: int = _DEFAULT_WORKERS,
    config: _FixtureBatchConfig | None = None,
) -> list[_LaneOutcome]:
    """Run every selected fixture lane with bounded concurrency and collect results."""
    active_lanes = config.lanes if config is not None else lanes
    active_workers = config.workers if config is not None else workers
    active_ports = config.ports if config is not None else None
    active_project = config.project if config is not None else "chromium"
    if not active_lanes:
        return []
    effective_workers = max(1, min(active_workers, len(active_lanes)))
    concurrent = effective_workers > 1
    if concurrent:
        # Lanes seeding at the same time otherwise oversubscribe the cores and
        # miss the fixture readiness deadline: each gets an equal share of cores.
        environment = dict(environment)
        for name in _LANE_THREAD_CAPS:
            environment.setdefault(
                name, str(max(1, (os.cpu_count() or 1) // effective_workers))
            )
    run = _LaneRun(
        root=root,
        node=node,
        environment=environment,
        web_root=web_root,
        ports=active_ports or _PortPool(),
        cancel=threading.Event(),
        project=active_project,
    )
    outcomes: list[_LaneOutcome] = []
    executor = ThreadPoolExecutor(max_workers=effective_workers)
    try:
        futures = [
            executor.submit(_execute_fixture_lane, lane, run, capture_output=concurrent)
            for lane in active_lanes
        ]
        for future in as_completed(futures):
            outcome = future.result()
            _report_lane(outcome)
            outcomes.append(outcome)
    except BaseException:
        # Stop lanes in flight before their temporary roots are removed, and
        # never let a queued lane start on a run that is being torn down.
        run.cancel.set()
        _SPAWNED_PROCESSES.terminate_all()
        raise
    finally:
        _join_lanes(executor)
    return outcomes


def _report_lane(outcome: _LaneOutcome) -> None:
    if outcome.error is None:
        print(f"system: {outcome.name} passed in {outcome.seconds:.1f}s", flush=True)
    else:
        print(
            f"system: {outcome.name} FAILED in {outcome.seconds:.1f}s\n{outcome.error}",
            file=sys.stderr,
            flush=True,
        )


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--lane",
        action="append",
        default=[],
        help=(
            "run only the named lane(s): 'primary' or a fixture spec stem "
            "(repeatable); defaults to primary plus all fixture lanes"
        ),
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=_DEFAULT_WORKERS,
        help=(
            "bounded concurrency for independent fixture lanes "
            f"(default: {_DEFAULT_WORKERS})"
        ),
    )
    parser.add_argument(
        "--project",
        choices=SUPPORTED_PROJECTS,
        default="chromium",
        help="Playwright browser project to execute (default: chromium)",
    )
    return parser.parse_args(argv)


def _interrupt(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


@dataclass(frozen=True, slots=True)
class _SystemRunPlan:
    """Resolved execution plan for primary and fixture system lanes."""

    root: Path
    web_root: Path
    node: str
    primary_ports: tuple[int, int]
    environment: dict[str, str]
    ports: _PortPool
    run_primary: bool
    fixture_lanes: Sequence[_FixtureLane]
    workers: int
    project: str


def _execute_all_lanes(plan: _SystemRunPlan) -> list[_LaneOutcome]:
    outcomes: list[_LaneOutcome] = []
    if plan.run_primary and plan.fixture_lanes and plan.workers > 1:
        # Run primary alongside fixture lanes (isolated dist copies & disjoint ports)
        # so the consolidated 11-spec pyramid finishes well under 2 minutes.
        primary_cancel = threading.Event()

        def _primary_worker() -> _LaneOutcome:
            try:
                return _run_primary_lane(
                    plan.root,
                    plan.web_root,
                    plan.node,
                    plan.primary_ports,
                    plan.environment,
                    options=_PlaywrightOptions(
                        project=plan.project,
                        capture_output=True,
                        cancel=primary_cancel,
                    ),
                    isolate_web_dist=True,
                )
            finally:
                plan.ports.release(*plan.primary_ports)

        primary_exec = ThreadPoolExecutor(max_workers=1)
        try:
            primary_future = primary_exec.submit(_primary_worker)
            outcomes.extend(
                _run_fixture_lanes(
                    plan.root,
                    plan.node,
                    plan.environment,
                    plan.web_root,
                    config=_FixtureBatchConfig(
                        lanes=plan.fixture_lanes,
                        workers=max(1, plan.workers - 1),
                        ports=plan.ports,
                        project=plan.project,
                    ),
                )
            )
            primary_outcome = primary_future.result()
            _report_lane(primary_outcome)
            outcomes.append(primary_outcome)
        except BaseException:
            primary_cancel.set()
            _SPAWNED_PROCESSES.terminate_all()
            raise
        finally:
            _join_lanes(primary_exec)
        return outcomes

    if plan.run_primary:
        primary_outcome = _run_primary_lane(
            plan.root,
            plan.web_root,
            plan.node,
            plan.primary_ports,
            plan.environment,
            options=_PlaywrightOptions(project=plan.project),
        )
        _report_lane(primary_outcome)
        outcomes.append(primary_outcome)
    plan.ports.release(*plan.primary_ports)
    outcomes.extend(
        _run_fixture_lanes(
            plan.root,
            plan.node,
            plan.environment,
            plan.web_root,
            config=_FixtureBatchConfig(
                lanes=plan.fixture_lanes,
                workers=plan.workers,
                ports=plan.ports,
                project=plan.project,
            ),
        )
    )
    return outcomes


def main(argv: Sequence[str] | None = None) -> int:
    # SIGTERM takes the Ctrl-C path so lanes in flight stop before their cleanup.
    signal.signal(signal.SIGTERM, _interrupt)
    root = Path(__file__).resolve().parents[2]
    web_root = root / "apps" / "web"
    bun = shutil.which("bun")
    if bun is None:
        print("System tests require Bun.", file=sys.stderr)
        return 1
    try:
        args = _parse_args(argv)
        if args.workers < 1:
            raise ValueError("--workers must be >= 1")
        run_primary, fixture_lanes = _resolve_lanes(args.lane)
        validate_toolchain(root)
        node = node_executable(root)
        api_port, web_port = service_ports(0, 0)
        ports = _PortPool((api_port, web_port))
        cache_root = root / ".cache" / "ditto-system"
        cache_root.mkdir(parents=True, exist_ok=True)
        browser_output_root = root / "build" / "system-e2e"
        shutil.rmtree(browser_output_root, ignore_errors=True)
        browser_output_root.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        with tempfile.TemporaryDirectory(dir=cache_root) as temporary:
            environment = _isolated_system_environment(
                root,
                Path(temporary),
                api_port,
                web_port,
                output_root=browser_output_root,
            )
            environment.update(_cohort_environment(root))
            if os.environ.get("DITTO_REUSE_WEB_BUILD") == "1":
                _verify_reused_web_build(root, environment)
            else:
                _run([bun, "run", "build"], web_root, environment)
            outcomes = _execute_all_lanes(
                _SystemRunPlan(
                    root=root,
                    web_root=web_root,
                    node=node,
                    primary_ports=(api_port, web_port),
                    environment=environment,
                    ports=ports,
                    run_primary=run_primary,
                    fixture_lanes=fixture_lanes,
                    workers=args.workers,
                    project=args.project,
                )
            )
        failed = [outcome for outcome in outcomes if outcome.error is not None]
        elapsed = time.monotonic() - started
        print(
            f"system: finished {len(outcomes)} lane(s) in {elapsed:.1f}s "
            + f"({len(failed)} failed)",
            flush=True,
        )
        if failed:
            names = ", ".join(outcome.name for outcome in failed)
            raise RuntimeError(f"{len(failed)} system lane(s) failed: {names}")
    except KeyboardInterrupt:
        print("System tests interrupted.", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        print(f"System tests failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
