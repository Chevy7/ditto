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
    "chart-cockpit.spec.ts",
    "product-research-portfolio.spec.ts",
    "product-paper-trading.spec.ts",
    "outage.spec.ts",
    "timeout.spec.ts",
    "compatibility.spec.ts",
    "restart.spec.ts",
)


@dataclass(frozen=True, slots=True)
class _FixtureLane:
    target: str
    prefix: str
    spec: str

    @property
    def name(self) -> str:
        return self.spec.removesuffix(".spec.ts")


# Longest lanes first (LPT) so the 125s decade journey starts immediately
# instead of creating a single-worker tail at the end of concurrent runs.
FIXTURE_LANES: tuple[_FixtureLane, ...] = (
    # 2014-2026 twelve-ETF decade page journeys (#766/#767/#768).
    _FixtureLane(
        target="tests.system.fixtures.decade_backtest_app:app",
        prefix="ditto-system-backtest-decade-",
        spec="backtest-decade.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.fees_backtest_app:app",
        prefix="ditto-system-historical-fees-",
        spec="backtest-historical-fees.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.mainboard_backtest_app:app",
        prefix="ditto-system-historical-request-",
        spec="backtest-historical-request.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.chinext_backtest_app:app",
        prefix="ditto-system-chinext-",
        spec="backtest-chinext.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.star_backtest_app:app",
        prefix="ditto-system-star-",
        spec="backtest-star.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.dividends_backtest_app:app",
        prefix="ditto-system-dividends-",
        spec="backtest-dividends.spec.ts",
    ),
    # Isolated MANUAL ledger independent workspace journey (#769).
    _FixtureLane(
        target="tests.system.fixtures.portfolio_manual_app:app",
        prefix="ditto-system-portfolio-manual-",
        spec="portfolio-manual.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.selection_screener_app:app",
        prefix="ditto-system-selection-screener-",
        spec="selection-screener.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.distributions_backtest_app:app",
        prefix="ditto-system-distributions-",
        spec="backtest-distributions.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.etf_paper_app:app",
        prefix="ditto-system-etf-paper-",
        spec="etf-paper-journey.spec.ts",
    ),
    # Declared 1:4 ETF split with a zero-volume session and resumed quote (#762).
    _FixtureLane(
        target="tests.system.fixtures.share_conversions_backtest_app:app",
        prefix="ditto-system-share-conversions-",
        spec="backtest-share-conversions.spec.ts",
    ),
    # Batch 1B-2 Today v2, Markets v2 (5000-stock heatmap), Instrument Hub v2.
    _FixtureLane(
        target="tests.system.fixtures.today_markets_v2_app:app",
        prefix="ditto-system-today-markets-v2-",
        spec="today-markets-v2.spec.ts",
    ),
    # Post-market workspace journey (#739).
    _FixtureLane(
        target="tests.system.fixtures.market_workspace_app:app",
        prefix="ditto-system-market-workspace-",
        spec="market-workspace.spec.ts",
    ),
    # Delisted holding position/exit facts and recovery (#763).
    _FixtureLane(
        target="tests.system.fixtures.delisting_backtest_app:app",
        prefix="ditto-system-delisting-",
        spec="backtest-delisting.spec.ts",
    ),
    # Ordinary stock multi-factor selection consuming financial disclosures (#765).
    _FixtureLane(
        target="tests.system.fixtures.financial_factors_backtest_app:app",
        prefix="ditto-system-financial-factors-",
        spec="backtest-financial-factors.spec.ts",
    ),
    # Real engine backtest run driving the NAV vs benchmark cockpit.
    _FixtureLane(
        target="tests.system.fixtures.backtest_nav_app:app",
        prefix="ditto-system-backtest-nav-",
        spec="backtest-nav.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.etf_history_backtest_app:app",
        prefix="ditto-system-etf-history-",
        spec="backtest-etf-history.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.status_backtest_app:app",
        prefix="ditto-system-status-",
        spec="backtest-status.spec.ts",
    ),
    # Real market parquet over a seeded isolated store drives the candlestick chart.
    _FixtureLane(
        target="tests.system.fixtures.instrument_chart_app:app",
        prefix="ditto-system-instrument-chart-",
        spec="instrument-chart.spec.ts",
    ),
    # Terminated ETF holdings, exit facts, and recovery (#764).
    _FixtureLane(
        target="tests.system.fixtures.etf_delisting_backtest_app:app",
        prefix="ditto-system-etf-delisting-",
        spec="backtest-etf-delisting.spec.ts",
    ),
    # Seeded 120-row instrument catalog drives search, watchlist, unknown/delisted.
    _FixtureLane(
        target="tests.system.fixtures.watchlist_journey_app:app",
        prefix="ditto-system-watchlist-journey-",
        spec="watchlist-journey.spec.ts",
    ),
    # Catalog multi-run NAV overlay and metrics diff table (#215 ②).
    _FixtureLane(
        target="tests.system.fixtures.backtest_nav_app:app",
        prefix="ditto-system-backtest-multi-run-",
        spec="backtest-multi-run.spec.ts",
    ),
    # Trade drill-down chain (report row → evidence drawer → instrument chart focus).
    _FixtureLane(
        target="tests.system.fixtures.backtest_nav_app:app",
        prefix="ditto-system-backtest-drill-",
        spec="backtest-trade-drill.spec.ts",
    ),
    # Real evaluation stack driving factor research charts.
    _FixtureLane(
        target="tests.system.fixtures.factor_series_app:app",
        prefix="ditto-system-factor-charts-",
        spec="factor-charts.spec.ts",
    ),
    # 票 778 事后复盘闭环。
    _FixtureLane(
        target="tests.system.fixtures.portfolio_review_app:app",
        prefix="ditto-system-portfolio-review-",
        spec="portfolio-review-journey.spec.ts",
    ),
    # Real research and governance handlers over isolated SQLite evidence.
    _FixtureLane(
        target="tests.system.fixtures.governed_research_app:app",
        prefix="ditto-system-research-",
        spec="research-governance.spec.ts",
    ),
    # The three-leg history comparison (#263).
    _FixtureLane(
        target="tests.system.fixtures.portfolio_history_app:app",
        prefix="ditto-system-portfolio-history-",
        spec="portfolio-history-comparison.spec.ts",
    ),
    # 票 777 两腿旅程：无 MANUAL 账户环境下的 Paper 历史/风险与缺腿解释。
    _FixtureLane(
        target="tests.system.fixtures.portfolio_history_partial_app:app",
        prefix="ditto-system-portfolio-history-partial-",
        spec="portfolio-history-partial.spec.ts",
    ),
    _FixtureLane(
        target="tests.system.fixtures.portfolio_agent_app:app",
        prefix="ditto-system-portfolio-agent-",
        spec="portfolio-agent.spec.ts",
    ),
    # The same three-portfolio fixture drives the single-as_of drift matrix (#215 ①).
    _FixtureLane(
        target="tests.system.fixtures.portfolio_agent_app:app",
        prefix="ditto-system-portfolio-drift-",
        spec="portfolio-comparison-drift.spec.ts",
    ),
    # Strategy→Paper handoff journey (#775).
    _FixtureLane(
        target="tests.system.fixtures.strategy_paper_app:app",
        prefix="ditto-system-strategy-paper-",
        spec="strategy-paper-journey.spec.ts",
    ),
    # Production Agent router over real SQLite without model or write credentials.
    _FixtureLane(
        target="tests.system.fixtures.agent_approval_app:app",
        prefix="ditto-system-agent-",
        spec="agent-approval.spec.ts",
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


def _playwright_command(root: Path, node: str, spec: str) -> list[str]:
    """Use the pinned root Playwright CLI and one explicit lifecycle phase."""
    return [
        node,
        str(root / "node_modules" / "@playwright" / "test" / "cli.js"),
        "test",
        "--config",
        str(root / "tests" / "system" / "playwright.config.ts"),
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


def _acceptance_api_command(port: int) -> list[str]:
    """Run the production Agent router over its credential-free SQLite fixture."""
    return _fixture_api_command("tests.system.fixtures.agent_approval_app:app", port)


def _research_acceptance_api_command(port: int) -> list[str]:
    """Run real research and governance handlers over isolated SQLite evidence."""
    return _fixture_api_command("tests.system.fixtures.governed_research_app:app", port)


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
) -> None:
    phase_environment = dict(environment)
    output_root = Path(environment["DITTO_SYSTEM_OUTPUT_ROOT"])
    phase_environment["DITTO_SYSTEM_OUTPUT_ROOT"] = str(output_root / Path(spec).stem)
    _run(
        _playwright_command(root, node, spec),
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


def _run_primary_cohort(
    root: Path,
    web_root: Path,
    node: str,
    api_port: int,
    web_port: int,
    environment: dict[str, str],
) -> None:
    """Exercise one production artifact through normal and failure lifecycles."""
    api_process: subprocess.Popen[bytes] | None = None
    web_process: subprocess.Popen[bytes] | None = None
    try:
        api_process = _spawn_ready(
            backend_command(api_port),
            root,
            environment,
            port=api_port,
            path="/readyz",
            timeout=60,
        )
        web_process = _spawn_ready(
            _preview_command(root, node, web_port),
            web_root,
            environment,
            port=web_port,
            path="/",
            timeout=30,
        )
        _run_playwright(root, node, "cohort.spec.ts", environment)
        _run_playwright(root, node, "workstation-v2.spec.ts", environment)

        # Dev-only /showcase isolation gate: proves the production web build
        # rejects /showcase with notFound and zero console/page errors.
        _run_playwright(root, node, "chart-cockpit.spec.ts", environment)

        # Real product flows through the actual UI: research and portfolio
        # views, then paper onboarding to order readback, all against the
        # same isolated real backend before the failure-mode specs tear it down.
        _run_playwright(
            root,
            node,
            "product-research-portfolio.spec.ts",
            environment,
        )
        _run_playwright(root, node, "product-paper-trading.spec.ts", environment)

        # A refused connection proves the built Web does not fall back to mocks.
        terminate_managed(api_process)
        api_process = None
        _run_playwright(root, node, "outage.spec.ts", environment)

        # A connected peer that never produces HTTP bytes separately proves a
        # finite transport deadline.
        api_process = spawn_managed(_blackhole_command(api_port), root, environment)
        try:
            wait_until_listening("127.0.0.1", api_port, api_process, timeout=5)
            _run_playwright(root, node, "timeout.spec.ts", environment)
        finally:
            terminate_managed(api_process)
            api_process = None

        # Use a real ASGI peer with an incompatible declared major; the normal
        # production app intentionally refuses to start with unsupported build
        # metadata, so this fixture is the honest network-boundary test double.
        api_process = _spawn_ready(
            _incompatible_cohort_api_command(api_port),
            root,
            environment,
            port=api_port,
            path="/readyz",
            timeout=60,
        )
        _run_playwright(
            root,
            node,
            "compatibility.spec.ts",
            environment,
        )

        # Restart on the same test-owned state root and prove durable recovery.
        terminate_managed(api_process)
        api_process = _spawn_ready(
            backend_command(api_port),
            root,
            environment,
            port=api_port,
            path="/readyz",
            timeout=60,
        )
        _run_playwright(root, node, "restart.spec.ts", environment)
    finally:
        if api_process is not None:
            terminate_managed(api_process)
        if web_process is not None:
            terminate_managed(web_process)


def _run_primary_lane(
    root: Path,
    web_root: Path,
    node: str,
    api_port: int,
    web_port: int,
    environment: dict[str, str],
) -> _LaneOutcome:
    _write_runtime_config(web_root, api_port)
    started = time.monotonic()
    try:
        _run_primary_cohort(root, web_root, node, api_port, web_port, environment)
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
                )
            else:
                _run_playwright(root, node, acceptance.spec, fixture_environment)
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


def _run_fixture_lanes(
    root: Path,
    node: str,
    environment: dict[str, str],
    web_root: Path,
    *,
    lanes: Sequence[_FixtureLane] = FIXTURE_LANES,
    workers: int = _DEFAULT_WORKERS,
    ports: _PortPool | None = None,
) -> list[_LaneOutcome]:
    """Run every selected fixture lane with bounded concurrency and collect results."""
    if not lanes:
        return []
    effective_workers = max(1, min(workers, len(lanes)))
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
        ports=ports or _PortPool(),
        cancel=threading.Event(),
    )
    outcomes: list[_LaneOutcome] = []
    executor = ThreadPoolExecutor(max_workers=effective_workers)
    try:
        futures = [
            executor.submit(_execute_fixture_lane, lane, run, capture_output=concurrent)
            for lane in lanes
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
    return parser.parse_args(argv)


def _interrupt(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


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
        outcomes: list[_LaneOutcome] = []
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
            if run_primary:
                primary_outcome = _run_primary_lane(
                    root, web_root, node, api_port, web_port, environment
                )
                _report_lane(primary_outcome)
                outcomes.append(primary_outcome)
            ports.release(api_port, web_port)
            outcomes.extend(
                _run_fixture_lanes(
                    root,
                    node,
                    environment,
                    web_root,
                    lanes=fixture_lanes,
                    workers=args.workers,
                    ports=ports,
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
