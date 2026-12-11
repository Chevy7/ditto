"""Unit tests for scripts/type.py argument forwarding and parallel execution."""

from __future__ import annotations

from typing import IO

import pytest
from scripts import type as type_script


class _FakeCompleted:
    returncode = 0


def test_type_script_forwards_extra_args(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: object) -> _FakeCompleted:
        seen.append(list(cmd))
        return _FakeCompleted()

    monkeypatch.setattr(type_script.subprocess, "run", _fake_run)
    assert type_script.main(["packages/kernel/src/ditto_kernel/identity.py"]) == 0
    assert seen == [
        ["basedpyright", "--warnings", "packages/kernel/src/ditto_kernel/identity.py"]
    ]

    seen.clear()
    assert type_script.main(["--tests", "packages/kernel/tests"]) == 0
    assert seen == [
        [
            "basedpyright",
            "--project",
            "pyright.tests.json",
            "packages/kernel/tests",
        ]
    ]


def test_type_script_runs_all_in_parallel_via_tempfiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    parallel_cmds: list[list[str]] = []

    class _FakePopen:
        def __init__(
            self,
            cmd: list[str],
            *,
            stdout: IO[str],
            **_kwargs: object,
        ) -> None:
            parallel_cmds.append(list(cmd))
            stdout.write(f"ok:{cmd[0]}\n")
            self._done = False

        def poll(self) -> int | None:
            return 0 if self._done else None

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            self._done = True
            return 0

        def terminate(self) -> None:
            self._done = True

        def kill(self) -> None:
            self._done = True

    monkeypatch.setattr(type_script.subprocess, "Popen", _FakePopen)
    assert type_script.main(["--all"]) == 0
    assert parallel_cmds == [
        ["basedpyright", "--warnings"],
        ["basedpyright", "--project", "pyright.tests.json"],
    ]


def test_run_parallel_reaps_started_children_on_spawn_error_and_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    spawned: list[_TrackingPopen] = []

    class _TrackingPopen:
        def __init__(self, cmd: list[str], **_kwargs: object) -> None:
            self.cmd = list(cmd)
            self.terminated = False
            self.waited = False
            self._finished = False
            if len(spawned) == 1:
                raise OSError("spawn failed")
            spawned.append(self)

        def poll(self) -> int | None:
            return 0 if self._finished else None

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            self.waited = True
            self._finished = True
            return 0

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self._finished = True

    monkeypatch.setattr(type_script.subprocess, "Popen", _TrackingPopen)
    with pytest.raises(OSError, match="spawn failed"):
        type_script.main(["--all"])
    assert len(spawned) == 1
    assert spawned[0].terminated is True
    assert spawned[0].waited is True

    interrupted: list[_InterruptPopen] = []

    class _InterruptPopen:
        def __init__(self, cmd: list[str], **_kwargs: object) -> None:
            self.cmd = list(cmd)
            self.terminated = False
            self.wait_calls = 0
            self._finished = False
            interrupted.append(self)

        def poll(self) -> int | None:
            return 0 if self._finished else None

        def wait(self, timeout: float | None = None) -> int:
            self.wait_calls += 1
            if timeout is None:
                raise KeyboardInterrupt
            self._finished = True
            return 0

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self._finished = True

    monkeypatch.setattr(type_script.subprocess, "Popen", _InterruptPopen)
    with pytest.raises(KeyboardInterrupt):
        type_script.main(["--all"])
    assert len(interrupted) == 2
    assert all(proc.terminated for proc in interrupted)
    assert all(proc.wait_calls >= 1 for proc in interrupted)


def test_type_script_runs_sequentially_with_heap_budget_on_macos_gha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(type_script.sys, "platform", "darwin")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("NODE_OPTIONS", raising=False)

    seen_cmds: list[list[str]] = []
    seen_envs: list[dict[str, str] | None] = []

    def _fake_run(
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        **_kwargs: object,
    ) -> _FakeCompleted:
        seen_cmds.append(list(cmd))
        seen_envs.append(env)
        return _FakeCompleted()

    monkeypatch.setattr(type_script.subprocess, "run", _fake_run)
    assert type_script.main(["--all"]) == 0
    assert seen_cmds == [
        ["basedpyright", "--warnings"],
        ["basedpyright", "--project", "pyright.tests.json"],
    ]
    assert all(
        env is not None and "--max-old-space-size=5120" in env.get("NODE_OPTIONS", "")
        for env in seen_envs
    )
