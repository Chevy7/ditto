"""Tests for isolated API+Web development supervisor and process-group cleanup."""

from __future__ import annotations

import hashlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from unittest.mock import Mock

import pytest
from tooling.dev import supervisor
from tooling.dev.supervisor import isolated_runtime_environment, service_ports

_COHORT = {
    "DITTO_PRODUCT_VERSION": "0.1.0",
    "DITTO_GIT_SHA": "d" * 40,
    "DITTO_API_CONTRACT_VERSION": "v1",
    "DITTO_API_CONTRACT_SHA256": "a" * 64,
}


def _proc(pid: int, rc: int | None = None) -> Mock:
    p = Mock(spec=subprocess.Popen)
    p.pid, p.returncode = pid, rc
    p.poll.return_value = rc
    return p


def test_isolated_runtime_cohort_ports_and_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sc_s = (
        "OPENAI_API_KEY TUSHARE_TOKEN AWS_SECRET_ACCESS_KEY DATABASE_PASSWORD "
        "SENTRY_DSN DATA_ROOT DITTO_BASE_DIR DITTO_DATA_ROOT DITTO_RUNTIME_DIR "
        "DITTO_TRADING_SQLITE_PATH DUCKDB_PATH LOG_DIR SQLITE_PATH "
        "VITE_API_BASE_URL VITE_USE_MOCK"
    )
    scrubbed = tuple(sc_s.split())
    src = {
        **dict.fromkeys(scrubbed, "secret"),
        "ENVIRONMENT": "production",
        "PATH": "/usr/bin",
    }
    env = isolated_runtime_environment(tmp_path / "wt1", src)
    assert all(k not in env for k in scrubbed)
    assert (
        env["ENVIRONMENT"],
        env["DITTO_ALLOW_REAL_DATA"],
        env["PYTHON_KEYRING_BACKEND"],
    ) == ("development", "0", "keyring.backends.null.Keyring")
    cfg = Path(env["DITTO_CONFIG_ROOT"])
    assert cfg.is_relative_to(tmp_path / "wt1")
    obs = (cfg / "config/development/observability.env").read_text("utf-8")
    ds = (cfg / "config/development/data_source.env").read_text("utf-8")
    assert ("TRACING_ENABLED=true" in obs, "http://127.0.0.1:9/disabled" in ds) == (
        True,
        True,
    )
    other_s = isolated_runtime_environment(tmp_path / "wt2", {})["DITTO_STATE_ROOT"]
    assert env["DITTO_STATE_ROOT"] != other_s

    contract = b'{"openapi":"3.1.0"}\n'
    (tmp_path / "contracts/openapi").mkdir(parents=True)
    (tmp_path / "contracts/openapi/v1.json").write_bytes(contract)
    (tmp_path / "package.json").write_text('{"version":"0.1.0"}\n', "utf-8")
    calls: list[list[str]] = []
    monkeypatch.setattr(supervisor.shutil, "which", lambda _n: "/usr/bin/git")

    def _fake_git(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, f"{'d' * 40}\n", "")

    monkeypatch.setattr(supervisor.subprocess, "run", _fake_git)
    csha = hashlib.sha256(contract).hexdigest()
    assert supervisor.development_cohort_environment(tmp_path) == {
        **_COHORT,
        "DITTO_API_CONTRACT_SHA256": csha,
    }
    assert calls == [["/usr/bin/git", "rev-parse", "--verify", "HEAD^{commit}"]]

    with pytest.raises(ValueError, match="must differ"):
        service_ports(18101, 18101)
    cands = iter((18111, 18111, 18112))
    monkeypatch.setattr(supervisor, "available_port", lambda _r: next(cands))
    assert service_ports(0, 0) == (18111, 18112)
    monkeypatch.setattr(supervisor, "node_executable", lambda _r: "/toolchain/node")
    api, web = supervisor.development_commands(tmp_path, 18201, 18202)
    assert api[-4:] == ["--workers", "1", "--port", "18201"]
    vite = str(tmp_path / "apps/web/node_modules/vite/bin/vite.js")
    assert web == [
        "/toolchain/node",
        vite,
        "--host",
        "127.0.0.1",
        "--port",
        "18202",
        "--strictPort",
    ]


def test_supervise_cleanup_on_spawn_error_sigterm_exit_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        supervisor, "development_cohort_environment", lambda _r: dict(_COHORT)
    )
    monkeypatch.setattr(
        supervisor, "development_commands", lambda *_: (["api"], ["web"])
    )

    first, terminated, started = _proc(101), [], []

    def spawn_fail(_cmd: list[str], _r: Path, env: dict[str, str]) -> Mock:
        assert (env["VITE_DEV_API_TARGET"], env["DITTO_CORS_ORIGINS"]) == (
            "http://127.0.0.1:18001",
            "http://127.0.0.1:18002",
        )
        if started:
            raise OSError("web boom")
        started.append(first)
        return first

    monkeypatch.setattr(supervisor, "spawn_managed", spawn_fail)
    monkeypatch.setattr(supervisor, "terminate_managed", terminated.append)
    with pytest.raises(OSError, match="web boom"):
        supervisor.supervise(tmp_path, 18001, 18002, 0.1)
    assert terminated == [first]

    p1, p2 = _proc(201), _proc(202)
    ps, terminated[:] = iter((p1, p2)), []
    handlers: dict[int, Callable[[int, FrameType | None], object]] = {}
    restored, prev_h = [], object()

    def fake_sig(num: int, h: object) -> object:
        if h is prev_h:
            restored.append(num)
        else:
            assert callable(h)
            handlers[num] = h
        return prev_h

    monkeypatch.setattr(supervisor, "spawn_managed", lambda *_: next(ps))
    monkeypatch.setattr(supervisor, "wait_until_ready", lambda *_: None)
    monkeypatch.setattr(supervisor.signal, "getsignal", lambda _s: prev_h)
    monkeypatch.setattr(supervisor.signal, "signal", fake_sig)
    monkeypatch.setattr(
        supervisor.time,
        "sleep",
        lambda _s: handlers[signal.SIGTERM](signal.SIGTERM, None),
    )
    assert supervisor.supervise(tmp_path, 18011, 18012, 0.1) == 128 + signal.SIGTERM
    assert (terminated, set(restored)) == ([p2, p1], {signal.SIGINT, signal.SIGTERM})

    f1, f2 = _proc(301, rc=7), _proc(302)
    ps, terminated[:] = iter((f1, f2)), []
    assert supervisor.supervise(tmp_path, 18021, 18022, 0.1) == 7
    assert terminated == [f2, f1]

    t1, t2 = _proc(401), _proc(402)
    ps, terminated[:] = iter((t1, t2)), []
    monkeypatch.setattr(
        supervisor,
        "wait_until_ready",
        lambda *_: (_ for _ in ()).throw(TimeoutError("not ready")),
    )
    with pytest.raises(TimeoutError, match="not ready"):
        supervisor.supervise(tmp_path, 18031, 18032, 0.1)
    assert terminated == [t2, t1]


def test_terminate_managed_kills_stubborn_descendant_after_leader_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child_code = (
        "import os,signal,sys,time\nfd=int(sys.argv[1])\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "os.write(fd, b'1'); os.close(fd); time.sleep(60)\n"
    )
    leader_code = (
        "import os,subprocess,sys\nr,w=os.pipe()\n"
        "c=subprocess.Popen([sys.executable,'-c',sys.argv[1],str(w)],pass_fds=(w,))\n"
        "os.close(w); os.read(r,1); os.close(r); print(c.pid,flush=True)\n"
    )
    with subprocess.Popen(
        [sys.executable, "-c", leader_code, child_code],
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as leader:
        assert leader.stdout is not None
        child_pid = int(leader.stdout.readline().strip())
        leader.wait(timeout=5)
        monkeypatch.setattr(supervisor, "_PG_GRACE", 0.1)
        monkeypatch.setattr(supervisor, "_PG_KILL_WAIT", 1.0)
        try:
            supervisor.terminate_managed(leader)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.01)
            with pytest.raises(ProcessLookupError):
                os.kill(child_pid, 0)
        finally:
            try:
                os.killpg(leader.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
