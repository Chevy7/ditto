from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

import pytest
from tooling.dev import system_tests
from tooling.dev.supervisor import (
    available_port,
    spawn_managed,
    terminate_managed,
    wait_until_listening,
)
from tooling.dev.system_tests import (
    _blackhole_command,
    _cohort_environment,
    _fixture_api_command,
    _FixtureAcceptance,
    _incompatible_cohort_api_command,
    _isolated_system_environment,
    _playwright_command,
    _preview_command,
    _write_runtime_config,
)


def test_blackhole_phase_is_a_real_socket_timeout_not_a_mock(tmp_path: Path) -> None:
    port = available_port(0)
    process = spawn_managed(_blackhole_command(port), tmp_path, {})
    try:
        wait_until_listening("127.0.0.1", port, process, timeout=5)
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.1)
        try:
            connection.request("GET", "/api/v1/status")
            with pytest.raises(TimeoutError):
                connection.getresponse()
        finally:
            connection.close()
    finally:
        terminate_managed(process)
    assert process.poll() is not None


def test_system_commands_use_only_frozen_workspace_binaries(tmp_path: Path) -> None:
    bun = "/toolchain/bun"

    assert _preview_command(tmp_path, bun, web_port=18121) == [
        bun,
        str(tmp_path / "apps" / "web" / "node_modules" / "vite" / "bin" / "vite.js"),
        "preview",
        "--host",
        "127.0.0.1",
        "--port",
        "18121",
        "--strictPort",
    ]
    assert _playwright_command(tmp_path, bun, "cohort.spec.ts") == [
        bun,
        str(tmp_path / "node_modules" / "@playwright" / "test" / "cli.js"),
        "test",
        "--config",
        str(tmp_path / "tests" / "system" / "playwright.config.ts"),
        "--project=chromium",
        "cohort.spec.ts",
    ]
    assert _playwright_command(
        tmp_path, bun, "today-markets-v2.spec.ts", project="webkit"
    ) == [
        bun,
        str(tmp_path / "node_modules" / "@playwright" / "test" / "cli.js"),
        "test",
        "--config",
        str(tmp_path / "tests" / "system" / "playwright.config.ts"),
        "--project=webkit",
        "today-markets-v2.spec.ts",
    ]
    assert _fixture_api_command("tests.system.fixtures.backtest_nav_app:app", 18131)[
        2:
    ] == [
        "ditto_apps.server",
        "tests.system.fixtures.backtest_nav_app:app",
        "--interface",
        "asgi",
        "--host",
        "127.0.0.1",
        "--port",
        "18131",
    ]


def test_fixture_acceptance_serves_the_production_web(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "root"
    web_root = root / "apps" / "web"
    web_root.mkdir(parents=True)
    environment = {"DITTO_SYSTEM_OUTPUT_ROOT": str(tmp_path / "browser")}
    api_process = object()
    web_process = object()
    spawned: list[tuple[list[str], Path, int, str]] = []
    terminated: list[object] = []
    written: list[tuple[Path, int]] = []
    played: list[str] = []

    def fake_spawn(
        command: list[str],
        cwd: Path,
        _environment: dict[str, str],
        *,
        port: int,
        path: str,
        timeout: float,
    ) -> object:
        del timeout
        spawned.append((command, cwd, port, path))
        return api_process if len(spawned) == 1 else web_process

    monkeypatch.setattr(system_tests, "_spawn_ready", fake_spawn)
    monkeypatch.setattr(
        system_tests,
        "_write_runtime_config",
        lambda path, port: written.append((path, port)),
    )
    monkeypatch.setattr(
        system_tests,
        "_run_playwright",
        lambda _root, _bun, spec, _environment, **_kw: played.append(spec),
    )
    monkeypatch.setattr(system_tests, "terminate_managed", terminated.append)

    system_tests._run_fixture_acceptance(
        root,
        "/toolchain/bun",
        18131,
        environment,
        acceptance=_FixtureAcceptance(
            command=["fixture-api"],
            prefix="ditto-system-fixture-",
            spec="portfolio-agent.spec.ts",
            web_root=web_root,
            web_port=18132,
        ),
    )

    assert written == [(web_root, 18131)]
    assert spawned == [
        (["fixture-api"], root, 18131, "/healthz"),
        (_preview_command(root, "/toolchain/bun", 18132), web_root, 18132, "/"),
    ]
    assert played == ["portfolio-agent.spec.ts"]
    assert terminated == [web_process, api_process]
    assert _incompatible_cohort_api_command(18133)[2:] == [
        "ditto_apps.server",
        "tests.system.fixtures.incompatible_cohort_app:app",
        "--interface",
        "asgi",
        "--host",
        "127.0.0.1",
        "--port",
        "18133",
    ]


def test_cohort_environment_binds_web_and_api_to_the_same_commit(
    tmp_path: Path,
) -> None:
    (tmp_path / "contracts" / "openapi").mkdir(parents=True)
    contract = b'{"openapi":"3.1.0"}\n'
    (tmp_path / "contracts" / "openapi" / "v1.json").write_bytes(contract)
    (tmp_path / "package.json").write_text(
        '{"name":"@ditto/workspace","version":"1.2.3"}\n',
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_bytes(b"version = 1\n")
    git_sha = "a" * 40

    values = _cohort_environment(tmp_path, git_sha=git_sha)

    assert values == {
        "DITTO_RESEARCH_CODE_VERSION": git_sha,
        "DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH": sha256(b"version = 1\n").hexdigest(),
        "DITTO_PRODUCT_VERSION": "1.2.3",
        "DITTO_GIT_SHA": git_sha,
        "DITTO_API_CONTRACT_VERSION": "v1",
        "DITTO_API_CONTRACT_SHA256": sha256(contract).hexdigest(),
    }


def test_system_environment_is_live_loopback_without_build_time_api_switches(
    tmp_path: Path,
) -> None:
    root = tmp_path / "worktree"
    runtime = tmp_path / "runtime"
    root.mkdir()
    runtime.mkdir()

    environment = _isolated_system_environment(
        root,
        runtime,
        api_port=18101,
        web_port=18102,
        source={
            "PATH": "/usr/bin",
            "VITE_API_BASE_URL": "https://remote.invalid/api",
            "VITE_USE_MOCK": "true",
            "OPENAI_API_KEY": "secret",
            "DATA_ROOT": "/real/user/data",
            "DITTO_DATA_ROOT": "/real/user/state",
            "DITTO_TRADING_SQLITE_PATH": "/real/user/trading.sqlite",
            "DUCKDB_PATH": "/real/user/market.duckdb",
            "LOG_DIR": "/real/user/logs",
            "SQLITE_PATH": "/real/user/metadata.sqlite",
        },
    )

    assert environment["DITTO_SYSTEM_API_ORIGIN"] == "http://127.0.0.1:18101"
    assert environment["DITTO_SYSTEM_WEB_ORIGIN"] == "http://127.0.0.1:18102"
    assert environment["DITTO_CORS_ORIGINS"] == "http://127.0.0.1:18102"
    assert environment["ENVIRONMENT"] == "testing"
    assert "VITE_API_BASE_URL" not in environment
    assert "VITE_USE_MOCK" not in environment
    assert "OPENAI_API_KEY" not in environment
    for name in (
        "DATA_ROOT",
        "DITTO_DATA_ROOT",
        "DITTO_TRADING_SQLITE_PATH",
        "DUCKDB_PATH",
        "LOG_DIR",
        "SQLITE_PATH",
    ):
        assert name not in environment
    assert environment["PYTHON_KEYRING_BACKEND"] == "keyring.backends.null.Keyring"
    assert environment["OTEL_SDK_DISABLED"] == "false"
    for name in ("DITTO_CONFIG_ROOT", "DITTO_STATE_ROOT", "DITTO_CACHE_ROOT"):
        assert Path(environment[name]).is_relative_to(runtime)
    observability = (
        Path(environment["DITTO_CONFIG_ROOT"])
        / "config"
        / "testing"
        / "observability.env"
    ).read_text(encoding="utf-8")
    assert "TRACING_ENABLED=true" in observability
    assert "TRACING_EXPORTER=none" in observability
    assert "METRICS_ENABLED=false" in observability
    data_source = (
        Path(environment["DITTO_CONFIG_ROOT"])
        / "config"
        / "testing"
        / "data_source.env"
    ).read_text(encoding="utf-8")
    assert "TUSHARE_TOKEN=ditto-isolated-placeholder" in data_source
    assert "HTTP_BASE_URL=http://127.0.0.1:9/disabled" in data_source


def test_system_environment_keeps_browser_evidence_outside_ephemeral_state(
    tmp_path: Path,
) -> None:
    root = tmp_path / "worktree"
    runtime = tmp_path / "runtime"
    evidence = root / "build" / "system-e2e"
    root.mkdir()
    runtime.mkdir()

    environment = _isolated_system_environment(
        root,
        runtime,
        api_port=18101,
        web_port=18102,
        source={"PATH": "/usr/bin"},
        output_root=evidence,
    )

    assert environment["DITTO_SYSTEM_OUTPUT_ROOT"] == str(evidence)
    assert not evidence.is_relative_to(runtime)


def test_runtime_config_uses_the_validated_production_schema(tmp_path: Path) -> None:
    web_root = tmp_path / "web"
    (web_root / "dist").mkdir(parents=True)

    _write_runtime_config(web_root, api_port=18111)

    payload = json.loads(
        (web_root / "dist" / "ditto-runtime-config.json").read_text(encoding="utf-8")
    )
    assert payload == {
        "schemaVersion": 1,
        "runtime": "live",
        "apiOrigin": "http://127.0.0.1:18111",
    }


@pytest.mark.parametrize(
    "field",
    [None, "gitSha", "productVersion", "apiContractVersion", "apiContractSha256"],
)
def test_reused_production_build_requires_exact_cohort(
    tmp_path: Path, field: str | None
) -> None:
    from tooling.dev.system_tests import _verify_reused_web_build

    environment = {
        "DITTO_GIT_SHA": "a" * 40,
        "DITTO_PRODUCT_VERSION": "1.0.0",
        "DITTO_API_CONTRACT_VERSION": "v1",
        "DITTO_API_CONTRACT_SHA256": "b" * 64,
    }
    metadata = {
        "gitSha": "a" * 40,
        "productVersion": "1.0.0",
        "apiContractVersion": "v1",
        "apiContractSha256": "b" * 64,
    }
    if field:
        metadata[field] = "stale"
    dist = tmp_path / "apps/web/dist"
    dist.mkdir(parents=True)
    (dist / "ditto-build-metadata.json").write_text(json.dumps(metadata))
    if field:
        with pytest.raises(ValueError, match="current cohort"):
            _verify_reused_web_build(tmp_path, environment)
    else:
        _verify_reused_web_build(tmp_path, environment)


def test_system_lane_registry_covers_every_playwright_spec() -> None:
    root = Path(__file__).resolve().parents[3]
    disk_specs = {path.name for path in (root / "tests/system").glob("*.spec.ts")}
    declared = set(system_tests.PRIMARY_SPECS) | {
        lane.spec for lane in system_tests.FIXTURE_LANES
    }
    assert declared == disk_specs
    assert len({lane.name for lane in system_tests.FIXTURE_LANES}) == len(
        system_tests.FIXTURE_LANES
    )


def test_resolve_lanes_supports_primary_single_repeatable_and_rejects_unknown() -> None:
    run_primary, lanes = system_tests._resolve_lanes([])
    assert run_primary is True
    assert lanes == list(system_tests.FIXTURE_LANES)

    run_primary, lanes = system_tests._resolve_lanes(["primary"])
    assert run_primary is True
    assert lanes == []

    run_primary, lanes = system_tests._resolve_lanes(
        [
            "backtest-research-loop.spec.ts",
            "phase3-closed-loop",
            "backtest-research-loop",
        ]
    )
    assert run_primary is False
    assert [lane.name for lane in lanes] == [
        "backtest-research-loop",
        "phase3-closed-loop",
    ]

    with pytest.raises(ValueError, match="unknown system lane"):
        system_tests._resolve_lanes(["does-not-exist"])


def test_isolated_fixture_acceptance_copies_dist_and_updates_lane_origins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "root"
    web_root = root / "apps" / "web"
    (web_root / "dist").mkdir(parents=True)
    (web_root / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
    (web_root / "dist" / "ditto-runtime-config.json").write_text(
        '{"apiOrigin":"http://127.0.0.1:9999"}\n', encoding="utf-8"
    )
    seen_envs: list[dict[str, str]] = []
    seen_web_cwds: list[Path] = []
    seen_configs: list[dict[str, object]] = []

    def fake_spawn(
        command: list[str],
        cwd: Path,
        environment: dict[str, str],
        *,
        port: int,
        path: str,
        timeout: float,
    ) -> object:
        del command, port, timeout
        if path == "/":
            seen_web_cwds.append(cwd)
            seen_configs.append(
                json.loads(
                    (cwd / "dist" / "ditto-runtime-config.json").read_text(
                        encoding="utf-8"
                    )
                )
            )
        return object()

    def fake_playwright(
        _root: Path,
        _node: str,
        _spec: str,
        environment: dict[str, str],
        *,
        capture_output: bool = False,
        project: str = "chromium",
    ) -> None:
        del capture_output, project
        seen_envs.append(dict(environment))

    monkeypatch.setattr(system_tests, "_spawn_ready", fake_spawn)
    monkeypatch.setattr(system_tests, "_run_playwright", fake_playwright)
    monkeypatch.setattr(system_tests, "terminate_managed", lambda _proc: None)

    system_tests._run_fixture_acceptance(
        root,
        "/toolchain/node",
        18201,
        {
            "DITTO_SYSTEM_OUTPUT_ROOT": str(tmp_path / "browser"),
            "DITTO_SYSTEM_API_ORIGIN": "http://127.0.0.1:18100",
            "DITTO_SYSTEM_WEB_ORIGIN": "http://127.0.0.1:18101",
            "CORS_ORIGINS": "http://127.0.0.1:18101",
            "DITTO_CORS_ORIGINS": "http://127.0.0.1:18101",
        },
        acceptance=_FixtureAcceptance(
            command=["fixture-api"],
            prefix="ditto-system-isolated-test-",
            spec="portfolio-agent.spec.ts",
            web_root=web_root,
            web_port=18202,
            isolate_web_dist=True,
        ),
        capture_output=True,
    )

    assert len(seen_web_cwds) == 1
    assert seen_web_cwds[0] != web_root
    assert seen_configs == [
        {
            "schemaVersion": 1,
            "runtime": "live",
            "apiOrigin": "http://127.0.0.1:18201",
        }
    ]
    # Shared apps/web/dist runtime config was never mutated by the lane.
    assert "9999" in (web_root / "dist" / "ditto-runtime-config.json").read_text(
        encoding="utf-8"
    )
    assert seen_envs[0]["DITTO_SYSTEM_API_ORIGIN"] == "http://127.0.0.1:18201"
    assert seen_envs[0]["DITTO_SYSTEM_WEB_ORIGIN"] == "http://127.0.0.1:18202"
    assert seen_envs[0]["CORS_ORIGINS"] == "http://127.0.0.1:18202"
    assert seen_envs[0]["DITTO_CORS_ORIGINS"] == "http://127.0.0.1:18202"


def test_run_fixture_lanes_runs_all_lanes_concurrently_and_collects_all_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lanes = (
        system_tests._FixtureLane("app:a", "p-a-", "lane-a.spec.ts"),
        system_tests._FixtureLane("app:b", "p-b-", "lane-b.spec.ts"),
        system_tests._FixtureLane("app:c", "p-c-", "lane-c.spec.ts"),
    )
    executed: list[str] = []

    def fake_acceptance(
        _root: Path,
        _node: str,
        _api_port: int,
        _environment: dict[str, str],
        *,
        acceptance: _FixtureAcceptance,
        capture_output: bool = False,
        project: str = "chromium",
    ) -> None:
        del project
        assert capture_output is True
        assert acceptance.isolate_web_dist is True
        # Concurrent lanes share the cores; a value set by the caller wins.
        share = str(max(1, (os.cpu_count() or 1) // 3))
        assert _environment["POLARS_MAX_THREADS"] == share
        assert _environment["MKL_NUM_THREADS"] == share
        assert _environment["OMP_NUM_THREADS"] == "3"
        executed.append(acceptance.spec)
        if acceptance.spec in {"lane-a.spec.ts", "lane-c.spec.ts"}:
            raise RuntimeError(f"boom {acceptance.spec}")

    monkeypatch.setattr(system_tests, "_run_fixture_acceptance", fake_acceptance)
    environment = {
        "DITTO_SYSTEM_OUTPUT_ROOT": str(tmp_path / "out"),
        "OMP_NUM_THREADS": "3",
    }

    outcomes = system_tests._run_fixture_lanes(
        tmp_path,
        "/toolchain/node",
        environment,
        tmp_path / "apps/web",
        lanes=lanes,
        workers=3,
    )

    assert set(executed) == {"lane-a.spec.ts", "lane-b.spec.ts", "lane-c.spec.ts"}
    failed = {o.name for o in outcomes if o.error is not None}
    passed = {o.name for o in outcomes if o.error is None}
    assert failed == {"lane-a", "lane-c"}
    assert passed == {"lane-b"}
    assert "POLARS_MAX_THREADS" not in environment


def test_interrupt_stops_lanes_in_flight_and_never_starts_queued_ones(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lanes = tuple(
        system_tests._FixtureLane(
            f"app:{index}", f"p-{index}-", f"lane-{index}.spec.ts"
        )
        for index in range(6)
    )
    spawned: list[object] = []
    stopped: list[object] = []
    release = threading.Event()
    interrupt = threading.Event()

    class _Server:
        def poll(self) -> None:
            return None

    def fake_acceptance(
        _root: Path,
        _node: str,
        _api_port: int,
        _environment: dict[str, str],
        *,
        acceptance: _FixtureAcceptance,
        capture_output: bool = False,
        project: str = "chromium",
    ) -> None:
        del project
        server = cast(subprocess.Popen[bytes], _Server())
        system_tests._SPAWNED_PROCESSES.add(server)
        spawned.append(server)
        assert release.wait(10), "interrupt never stopped the lanes in flight"

    def fake_terminate(server: object) -> None:
        stopped.append(server)
        release.set()

    def interrupt_when_told(_futures: object) -> None:
        assert interrupt.wait(10)
        raise KeyboardInterrupt

    monkeypatch.setattr(
        system_tests, "_SPAWNED_PROCESSES", system_tests._SpawnedProcesses()
    )
    monkeypatch.setattr(system_tests, "_run_fixture_acceptance", fake_acceptance)
    monkeypatch.setattr(system_tests, "terminate_managed", fake_terminate)
    monkeypatch.setattr(system_tests, "as_completed", interrupt_when_told)
    outcome: dict[str, BaseException] = {}

    def run() -> None:
        try:
            system_tests._run_fixture_lanes(
                tmp_path, "/toolchain/node", {}, tmp_path, lanes=lanes, workers=2
            )
        except KeyboardInterrupt as error:
            outcome["error"] = error

    runner = threading.Thread(target=run)
    runner.start()
    deadline = time.monotonic() + 10
    while len(spawned) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    interrupt.set()
    runner.join(10)

    assert not runner.is_alive()
    assert isinstance(outcome.get("error"), KeyboardInterrupt)
    assert len(spawned) == 2
    assert stopped == spawned
    cancelled = system_tests._LaneRun(
        root=tmp_path,
        node="/toolchain/node",
        environment={},
        web_root=tmp_path,
        ports=system_tests._PortPool(),
        cancel=threading.Event(),
    )
    cancelled.cancel.set()
    skipped = system_tests._execute_fixture_lane(
        lanes[0], cancelled, capture_output=False
    )
    assert skipped.error == "interrupted before start"
    assert len(spawned) == 2


def test_spawn_ready_separates_a_lost_port_from_a_failing_server(
    tmp_path: Path,
) -> None:
    bind = (
        "import socket, sys, time\n"
        "server = socket.socket()\n"
        "server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "server.bind(('127.0.0.1', int(sys.argv[1])))\n"
        "server.listen(1)\n"
        "time.sleep(60)\n"
    )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        taken = holder.getsockname()[1]
        with pytest.raises(system_tests._PortCollision, match=f"holds port {taken}"):
            system_tests._spawn_ready(
                [sys.executable, "-c", bind, str(taken)],
                tmp_path,
                {},
                port=taken,
                path="/",
                timeout=10,
            )
    with pytest.raises(RuntimeError, match="before readiness") as failed:
        system_tests._spawn_ready(
            [sys.executable, "-c", "import sys; sys.exit(3)"],
            tmp_path,
            {},
            port=available_port(0),
            path="/",
            timeout=10,
        )
    assert not isinstance(failed.value, system_tests._PortCollision)


def test_fixture_lane_retries_with_fresh_ports_only_after_a_collision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Pool(system_tests._PortPool):
        def __init__(self) -> None:
            super().__init__()
            self._pairs = iter([(18101, 18102), (18201, 18202), (18301, 18302)])
            self.released: list[tuple[int, int]] = []

        def acquire(self) -> tuple[int, int]:
            return next(self._pairs)

        def release(self, api_port: int, web_port: int) -> None:
            self.released.append((api_port, web_port))

    def fake_lane(
        _root: Path,
        _node: str,
        api_port: int,
        _environment: dict[str, str],
        **_keywords: object,
    ) -> None:
        seen.append(api_port)
        if api_port in colliding:
            raise system_tests._PortCollision(f"another process holds port {api_port}")

    lane = system_tests._FixtureLane("app:a", "p-a-", "lane-a.spec.ts")
    seen: list[int] = []
    colliding: set[int] = {18101}
    monkeypatch.setattr(system_tests, "_run_fixture_acceptance", fake_lane)

    def fresh_run() -> tuple[system_tests._LaneRun, _Pool]:
        pool = _Pool()
        return (
            system_tests._LaneRun(
                root=tmp_path,
                node="/toolchain/node",
                environment={},
                web_root=tmp_path,
                ports=pool,
                cancel=threading.Event(),
            ),
            pool,
        )

    run, pool = fresh_run()
    recovered = system_tests._execute_fixture_lane(lane, run, capture_output=False)

    assert recovered.error is None
    assert seen == [18101, 18201]
    assert pool.released == [(18101, 18102), (18201, 18202)]
    run, pool = fresh_run()
    seen.clear()
    colliding.update({18201, 18301})
    exhausted = system_tests._execute_fixture_lane(lane, run, capture_output=False)

    assert exhausted.error == "another process holds port 18301"
    assert seen == [18101, 18201, 18301]
    assert pool.released == [(18101, 18102), (18201, 18202), (18301, 18302)]


def test_system_runner_takes_the_interrupt_path_on_sigterm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handlers: list[object] = []

    def fake_signal(_signum: int, handler: object) -> None:
        handlers.append(handler)

    monkeypatch.setattr(system_tests.signal, "signal", fake_signal)
    monkeypatch.setattr(system_tests.shutil, "which", lambda _name: None)

    assert system_tests.main([]) == 1

    assert len(handlers) == 1
    assert callable(handlers[0])
    with pytest.raises(KeyboardInterrupt):
        handlers[0](signal.SIGTERM, None)


def test_interrupt_stops_a_captured_command_running_in_a_lane(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[subprocess.Popen[bytes]] = []
    real_spawn = system_tests.spawn_managed

    def recording_spawn(*args: Any, **keywords: Any) -> subprocess.Popen[bytes]:
        process = real_spawn(*args, **keywords)
        spawned.append(process)
        return process

    def run() -> None:
        try:
            system_tests._run(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                tmp_path,
                {},
                capture_output=True,
            )
        except RuntimeError as error:
            outcome["error"] = error

    monkeypatch.setattr(
        system_tests, "_SPAWNED_PROCESSES", system_tests._SpawnedProcesses()
    )
    monkeypatch.setattr(system_tests, "spawn_managed", recording_spawn)
    outcome: dict[str, BaseException] = {}
    runner = threading.Thread(target=run)
    runner.start()
    deadline = time.monotonic() + 10
    while not spawned and time.monotonic() < deadline:
        time.sleep(0.01)
    # The child only counts as registered once a terminate sweep reaps it.
    while spawned[0].poll() is None and time.monotonic() < deadline:
        system_tests._SPAWNED_PROCESSES.terminate_all()
        time.sleep(0.01)
    runner.join(10)

    assert not runner.is_alive()
    assert isinstance(outcome.get("error"), RuntimeError)
    assert spawned[0].poll() is not None


def test_execute_all_lanes_interrupt_cancels_primary_and_uses_join_lanes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    observed_cancel: list[threading.Event] = []
    terminated = {"count": 0}
    joined = {"count": 0}

    def fake_primary(
        _root: Path,
        _web_root: Path,
        _node: str,
        _ports: tuple[int, int],
        _env: dict[str, str],
        *,
        options: system_tests._PlaywrightOptions = system_tests._PlaywrightOptions(),
        isolate_web_dist: bool = False,
    ) -> system_tests._LaneOutcome:
        del isolate_web_dist
        assert options.cancel is not None
        observed_cancel.append(options.cancel)
        started.set()
        options.cancel.wait(timeout=5)
        return system_tests._LaneOutcome("primary", 0.0, "lane cancelled")

    def interrupting_fixtures(*_args: Any, **_kwargs: Any) -> list[Any]:
        assert started.wait(timeout=5)
        raise KeyboardInterrupt

    real_join = system_tests._join_lanes

    def recording_join(executor: Any) -> None:
        joined["count"] += 1
        real_join(executor)

    class _Tracker:
        def terminate_all(self) -> None:
            terminated["count"] += 1

    monkeypatch.setattr(system_tests, "_run_primary_lane", fake_primary)
    monkeypatch.setattr(system_tests, "_run_fixture_lanes", interrupting_fixtures)
    monkeypatch.setattr(system_tests, "_join_lanes", recording_join)
    monkeypatch.setattr(system_tests, "_SPAWNED_PROCESSES", _Tracker())

    plan = system_tests._SystemRunPlan(
        root=tmp_path,
        web_root=tmp_path,
        node="node",
        primary_ports=(19001, 19002),
        environment={},
        ports=system_tests._PortPool(),
        run_primary=True,
        fixture_lanes=system_tests.FIXTURE_LANES[:1],
        workers=2,
        project="chromium",
    )
    with pytest.raises(KeyboardInterrupt):
        system_tests._execute_all_lanes(plan)

    assert len(observed_cancel) == 1
    assert observed_cancel[0].is_set()
    assert terminated["count"] == 1
    assert joined["count"] == 1


def test_primary_cohort_registers_blackhole_child_and_honors_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    added: list[object] = []
    ran_specs: list[str] = []
    blackhole_proc = object()

    class _Tracker:
        def add(self, proc: object) -> None:
            added.append(proc)

    cancel = threading.Event()

    def fake_spawn_ready(*_args: Any, **_kwargs: Any) -> object:
        return object()

    def fake_spawn_managed(*_args: Any, **_kwargs: Any) -> object:
        return blackhole_proc

    def fake_playwright(
        _root: Path,
        _node: str,
        spec: str,
        _env: dict[str, str],
        *,
        capture_output: bool = False,
        project: str = "chromium",
    ) -> None:
        del capture_output, project
        ran_specs.append(spec)
        if spec == "timeout.spec.ts":
            cancel.set()

    monkeypatch.setattr(system_tests, "_SPAWNED_PROCESSES", _Tracker())
    monkeypatch.setattr(system_tests, "_spawn_ready", fake_spawn_ready)
    monkeypatch.setattr(system_tests, "spawn_managed", fake_spawn_managed)
    monkeypatch.setattr(system_tests, "wait_until_listening", lambda *_a, **_k: None)
    monkeypatch.setattr(system_tests, "terminate_managed", lambda *_a, **_k: None)
    monkeypatch.setattr(system_tests, "_run_playwright", fake_playwright)

    with pytest.raises(RuntimeError, match="lane cancelled"):
        system_tests._run_primary_cohort(
            tmp_path,
            tmp_path,
            "node",
            (19101, 19102),
            {},
            options=system_tests._PlaywrightOptions(cancel=cancel),
        )

    assert blackhole_proc in added
    assert ran_specs == [
        "cohort.spec.ts",
        "workstation-v2.spec.ts",
        "outage.spec.ts",
        "timeout.spec.ts",
    ]
