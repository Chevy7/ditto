"""Unit tests for the Distroless Prefect job container runner."""

from __future__ import annotations

import http.server
import math
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pytest
from ditto_apps.jobs import container_runner
from ditto_apps.jobs.container_runner import RunnerConfig, RunnerRuntime


class _FakeProcess:
    """Controllable stand-in for subprocess.Popen."""

    def __init__(
        self,
        command: list[str],
        *,
        env: Mapping[str, str] | None = None,
        poll_sequence: Sequence[int | None] | None = None,
        terminate_returncode: int = 0,
        timeout_on_terminate: bool = False,
        timeout_after_kill: bool = False,
        on_poll: Callable[[int], None] | None = None,
    ) -> None:
        self.command = command
        self.env = dict(env) if env is not None else None
        self._poll_sequence = list(poll_sequence) if poll_sequence is not None else []
        self._terminate_returncode = terminate_returncode
        self._timeout_on_terminate = timeout_on_terminate
        self._timeout_after_kill = timeout_after_kill
        self._on_poll = on_poll
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self.poll_calls = 0
        self.wait_timeouts: list[float | None] = []

    def poll(self) -> int | None:
        self.poll_calls += 1
        if self._on_poll is not None:
            self._on_poll(self.poll_calls)
        if self.returncode is not None:
            return self.returncode
        if self._poll_sequence:
            next_value = self._poll_sequence.pop(0)
            if next_value is not None:
                self.returncode = next_value
            return next_value
        return None

    def terminate(self) -> None:
        self.terminated = True
        if not self._timeout_on_terminate and self.returncode is None:
            self.returncode = self._terminate_returncode

    def kill(self) -> None:
        self.killed = True
        if not self._timeout_after_kill:
            self.returncode = -signal.SIGKILL

    def wait(self, timeout: float | None = None) -> int:
        self.wait_timeouts.append(timeout)
        if self._timeout_after_kill:
            raise subprocess.TimeoutExpired(self.command, timeout=timeout or 0.0)
        if self._timeout_on_terminate and not self.killed:
            raise subprocess.TimeoutExpired(self.command, timeout=timeout or 0.0)
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def _fake_clock(step: float = 1.0) -> Callable[[], float]:
    current = 0.0

    def monotonic() -> float:
        nonlocal current
        value = current
        current += step
        return value

    return monotonic


def test_runner_starts_server_waits_for_health_then_starts_worker_and_stops_on_sigterm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[_FakeProcess] = []
    handlers: dict[int, Callable[[int, Any], Any]] = {}
    probe_calls: list[tuple[str, float]] = []
    probe_results = [False, False, True]

    def fake_signal(sig: int, handler: Any) -> Any:
        previous = handlers.get(sig, signal.SIG_DFL)
        handlers[sig] = handler
        return previous

    def trigger_sigterm_on_second_worker_poll(call_count: int) -> None:
        if call_count == 2:
            handlers[signal.SIGTERM](signal.SIGTERM, None)

    def fake_popen(
        command: Sequence[str], *, env: Mapping[str, str] | None = None
    ) -> _FakeProcess:
        cmd = list(command)
        if "worker" in cmd:
            proc = _FakeProcess(
                cmd, env=env, on_poll=trigger_sigterm_on_second_worker_poll
            )
        else:
            proc = _FakeProcess(cmd, env=env)
        spawned.append(proc)
        return proc

    def fake_probe(url: str, timeout: float) -> bool:
        probe_calls.append((url, timeout))
        return probe_results.pop(0)

    monkeypatch.delenv("PREFECT_API_URL", raising=False)
    monkeypatch.delenv("DITTO_PREFECT_WORK_POOL", raising=False)
    monkeypatch.setattr(container_runner.signal, "signal", fake_signal)

    exit_code = container_runner.run_container_job(
        RunnerConfig(pool="default"),
        runtime=RunnerRuntime(
            popen=fake_popen,
            probe_health=fake_probe,
            sleep=lambda _seconds: None,
            monotonic=_fake_clock(1.0),
        ),
    )

    assert exit_code == 0
    assert len(spawned) == 2
    server, worker = spawned
    assert server.command == [
        sys.executable,
        "-m",
        "prefect",
        "server",
        "start",
        "--host",
        "0.0.0.0",  # noqa: S104 - container bridge listener behind loopback publication
        "--port",
        "4200",
    ]
    assert worker.command == [
        sys.executable,
        "-m",
        "prefect",
        "worker",
        "start",
        "--pool",
        "default",
    ]
    assert worker.env is not None
    assert worker.env["PREFECT_API_URL"] == "http://127.0.0.1:4200/api"
    assert probe_calls == [
        ("http://127.0.0.1:4200/api/health", 3.0),
        ("http://127.0.0.1:4200/api/health", 3.0),
        ("http://127.0.0.1:4200/api/health", 3.0),
    ]
    assert worker.terminated is True
    assert server.terminated is True
    assert handlers[signal.SIGTERM] == signal.SIG_DFL
    assert handlers[signal.SIGINT] == signal.SIG_DFL


def test_runner_fails_fast_when_server_exits_before_becoming_healthy() -> None:
    spawned: list[_FakeProcess] = []

    def fake_popen(
        command: Sequence[str], *, env: Mapping[str, str] | None = None
    ) -> _FakeProcess:
        proc = _FakeProcess(list(command), env=env, poll_sequence=[42])
        spawned.append(proc)
        return proc

    def unreachable(_url: str, _timeout: float) -> bool:
        raise AssertionError("health endpoint must not be polled after server exit")

    exit_code = container_runner.run_container_job(
        RunnerConfig(pool="default"),
        runtime=RunnerRuntime(
            popen=fake_popen,
            probe_health=unreachable,
            sleep=lambda _seconds: None,
            monotonic=_fake_clock(1.0),
        ),
    )

    assert exit_code == 42
    assert len(spawned) == 1


def test_runner_terminates_and_kills_server_when_health_check_times_out() -> None:
    spawned: list[_FakeProcess] = []

    def fake_popen(
        command: Sequence[str], *, env: Mapping[str, str] | None = None
    ) -> _FakeProcess:
        proc = _FakeProcess(list(command), env=env, timeout_on_terminate=True)
        spawned.append(proc)
        return proc

    exit_code = container_runner.run_container_job(
        RunnerConfig(pool="default", health_timeout=3.0, poll_interval=1.0),
        runtime=RunnerRuntime(
            popen=fake_popen,
            probe_health=lambda _url, _timeout: False,
            sleep=lambda _seconds: None,
            monotonic=_fake_clock(1.0),
        ),
    )

    assert exit_code == 1
    assert len(spawned) == 1
    assert spawned[0].terminated is True
    assert spawned[0].killed is True


def test_runner_stops_server_and_propagates_worker_failure_exit_code() -> None:
    spawned: list[_FakeProcess] = []

    def fake_popen(
        command: Sequence[str], *, env: Mapping[str, str] | None = None
    ) -> _FakeProcess:
        cmd = list(command)
        proc = _FakeProcess(
            cmd,
            env=env,
            poll_sequence=[None, 7] if "worker" in cmd else None,
        )
        spawned.append(proc)
        return proc

    exit_code = container_runner.run_container_job(
        RunnerConfig(pool="default"),
        runtime=RunnerRuntime(
            popen=fake_popen,
            probe_health=lambda _url, _timeout: True,
            sleep=lambda _seconds: None,
            monotonic=_fake_clock(0.5),
        ),
    )

    assert exit_code == 7
    assert len(spawned) == 2
    assert spawned[0].terminated is True


def test_runner_fails_closed_when_worker_exits_zero_without_stop_signal() -> None:
    spawned: list[_FakeProcess] = []

    def fake_popen(
        command: Sequence[str], *, env: Mapping[str, str] | None = None
    ) -> _FakeProcess:
        cmd = list(command)
        proc = _FakeProcess(
            cmd,
            env=env,
            poll_sequence=[0] if "worker" in cmd else None,
        )
        spawned.append(proc)
        return proc

    exit_code = container_runner.run_container_job(
        RunnerConfig(pool="default"),
        runtime=RunnerRuntime(
            popen=fake_popen,
            probe_health=lambda _url, _timeout: True,
            sleep=lambda _seconds: None,
            monotonic=_fake_clock(0.5),
        ),
    )

    assert exit_code == 1
    assert len(spawned) == 2
    assert spawned[0].terminated is True


def test_runner_stops_worker_when_server_crashes_after_startup() -> None:
    spawned: list[_FakeProcess] = []

    def fake_popen(
        command: Sequence[str], *, env: Mapping[str, str] | None = None
    ) -> _FakeProcess:
        cmd = list(command)
        proc = _FakeProcess(
            cmd,
            env=env,
            poll_sequence=[None, -signal.SIGKILL] if "server" in cmd else None,
        )
        spawned.append(proc)
        return proc

    exit_code = container_runner.run_container_job(
        RunnerConfig(pool="default"),
        runtime=RunnerRuntime(
            popen=fake_popen,
            probe_health=lambda _url, _timeout: True,
            sleep=lambda _seconds: None,
            monotonic=_fake_clock(0.5),
        ),
    )

    assert exit_code == 128 + signal.SIGKILL
    assert len(spawned) == 2
    assert spawned[1].terminated is True


def test_runner_stops_server_and_restores_signals_even_when_worker_teardown_times_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[_FakeProcess] = []
    handlers: dict[int, Callable[[int, Any], Any]] = {}

    def fake_signal(sig: int, handler: Any) -> Any:
        previous = handlers.get(sig, signal.SIG_DFL)
        handlers[sig] = handler
        return previous

    def trigger_sigterm_on_first_worker_poll(call_count: int) -> None:
        if call_count == 1:
            handlers[signal.SIGTERM](signal.SIGTERM, None)

    def fake_popen(
        command: Sequence[str], *, env: Mapping[str, str] | None = None
    ) -> _FakeProcess:
        cmd = list(command)
        if "worker" in cmd:
            proc = _FakeProcess(
                cmd,
                env=env,
                timeout_on_terminate=True,
                timeout_after_kill=True,
                on_poll=trigger_sigterm_on_first_worker_poll,
            )
        else:
            proc = _FakeProcess(cmd, env=env)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(container_runner.signal, "signal", fake_signal)

    exit_code = container_runner.run_container_job(
        RunnerConfig(pool="default", shutdown_timeout=8.0),
        runtime=RunnerRuntime(
            popen=fake_popen,
            probe_health=lambda _url, _timeout: True,
            sleep=lambda _seconds: None,
            monotonic=_fake_clock(0.5),
        ),
    )

    assert exit_code == 0
    server, worker = spawned
    assert worker.terminated is True
    assert worker.killed is True
    assert worker.wait_timeouts == [4.0, 4.0]
    assert server.terminated is True
    assert server.wait_timeouts == [4.0]
    assert handlers[signal.SIGTERM] == signal.SIG_DFL
    assert handlers[signal.SIGINT] == signal.SIG_DFL


def test_runner_stops_server_gracefully_on_sigterm_during_readiness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[_FakeProcess] = []
    handlers: dict[int, Callable[[int, Any], Any]] = {}

    def fake_signal(sig: int, handler: Any) -> Any:
        previous = handlers.get(sig, signal.SIG_DFL)
        handlers[sig] = handler
        return previous

    def fake_popen(
        command: Sequence[str], *, env: Mapping[str, str] | None = None
    ) -> _FakeProcess:
        proc = _FakeProcess(list(command), env=env)
        spawned.append(proc)
        return proc

    def stop_during_sleep(_seconds: float) -> None:
        handlers[signal.SIGTERM](signal.SIGTERM, None)

    monkeypatch.setattr(container_runner.signal, "signal", fake_signal)

    exit_code = container_runner.run_container_job(
        RunnerConfig(pool="default"),
        runtime=RunnerRuntime(
            popen=fake_popen,
            probe_health=lambda _url, _timeout: False,
            sleep=stop_during_sleep,
            monotonic=_fake_clock(1.0),
        ),
    )

    assert exit_code == 0
    assert len(spawned) == 1
    assert spawned[0].terminated is True


@pytest.mark.parametrize(
    "build_config",
    [
        pytest.param(lambda v: RunnerConfig(health_timeout=v), id="health_timeout"),
        pytest.param(lambda v: RunnerConfig(poll_interval=v), id="poll_interval"),
        pytest.param(lambda v: RunnerConfig(request_timeout=v), id="request_timeout"),
        pytest.param(lambda v: RunnerConfig(shutdown_timeout=v), id="shutdown_timeout"),
    ],
)
@pytest.mark.parametrize("bad_value", [math.nan, math.inf, -math.inf, 0.0, -1.0])
def test_runner_rejects_non_finite_and_non_positive_timeouts_before_spawning(
    build_config: Callable[[float], RunnerConfig], bad_value: float
) -> None:
    spawned: list[object] = []

    def forbidden_popen(*_args: object, **_kwargs: object) -> _FakeProcess:
        spawned.append(True)
        raise AssertionError("must not spawn subprocess for invalid config")

    config = build_config(bad_value)
    with pytest.raises(ValueError, match="finite and positive"):
        container_runner.run_container_job(
            config,
            runtime=RunnerRuntime(popen=forbidden_popen),
        )
    assert spawned == []


def test_probe_loopback_health_checks_real_loopback_http_and_rejects_non_loopback() -> (
    None
):
    status_code = 503

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(status_code)
            self.end_headers()

        def log_message(self, *args: object, **kwargs: object) -> None:
            _ = (args, kwargs)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        url = f"http://127.0.0.1:{port}/api/health"
        assert container_runner.probe_loopback_health(url, 2.0) is False
        status_code = 200
        assert container_runner.probe_loopback_health(url, 2.0) is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    with pytest.raises(ValueError, match="loopback"):
        container_runner.probe_loopback_health("file:///etc/passwd", 1.0)


def test_main_resolves_pool_from_env_or_cli_and_normalizes_blank_api_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: list[RunnerConfig] = []

    def fake_run(config: RunnerConfig) -> int:
        observed.append(config)
        return 0

    with monkeypatch.context() as patched:
        patched.setattr(container_runner, "run_container_job", fake_run)
        patched.setenv("DITTO_PREFECT_WORK_POOL", "custom-pool")
        assert container_runner.main([]) == 0
        assert observed[-1].pool == "custom-pool"

        assert container_runner.main(["--pool", "cli-pool"]) == 0
        assert observed[-1].pool == "cli-pool"

    assert container_runner.main(["--pool", "  "]) == 2

    # Empty or whitespace PREFECT_API_URL must resolve to local server, not ephemeral.
    assert (
        container_runner.build_worker_env({"PREFECT_API_URL": ""}, port=4200)[
            "PREFECT_API_URL"
        ]
        == "http://127.0.0.1:4200/api"
    )
    assert (
        container_runner.build_worker_env({"PREFECT_API_URL": "   "}, port=4200)[
            "PREFECT_API_URL"
        ]
        == "http://127.0.0.1:4200/api"
    )
    monkeypatch.setenv("PREFECT_API_URL", "http://custom-prefect:4200/api")
    worker_env = container_runner.build_worker_env(os.environ, port=4200)
    assert worker_env["PREFECT_API_URL"] == "http://custom-prefect:4200/api"
