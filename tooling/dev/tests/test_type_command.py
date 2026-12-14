"""Unit tests for scripts/type.py Astral ty forwarding and parallel execution."""

from __future__ import annotations

from pathlib import Path
from typing import IO

import pytest
from scripts import type as type_script


class _FakeCompleted:
    returncode = 0


def test_ty_binary_prefers_interpreter_sibling_without_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real_dir = tmp_path / "base_python"
    real_dir.mkdir()
    real_python = real_dir / "python3.13"
    real_python.write_text("", encoding="utf-8")

    bin_dir = tmp_path / "alt-venv" / "bin"
    bin_dir.mkdir(parents=True)
    fake_python = bin_dir / "python"
    fake_python.symlink_to(real_python)
    fake_ty = bin_dir / "ty"
    fake_ty.write_text("", encoding="utf-8")

    monkeypatch.setattr(type_script.sys, "platform", "darwin")
    monkeypatch.setattr(type_script.sys, "executable", str(fake_python))
    monkeypatch.setattr(type_script.shutil, "which", lambda _name: None)

    assert type_script._ty_binary() == str(fake_ty)


def test_type_script_forwards_extra_args(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: object) -> _FakeCompleted:
        seen.append(list(cmd))
        return _FakeCompleted()

    monkeypatch.setattr(type_script, "_ty_binary", lambda: "/venv/bin/ty")
    monkeypatch.setattr(type_script.subprocess, "run", _fake_run)
    root = str(type_script._REPO_ROOT)
    venv = str(type_script._VENV_PATH)
    tests_cfg = str(type_script._TY_TESTS_CONFIG)

    assert type_script.main(["packages/kernel/src/ditto_kernel/identity.py"]) == 0
    assert seen == [
        [
            "/venv/bin/ty",
            "check",
            "--project",
            root,
            "--error-on-warning",
            "--python",
            venv,
            "packages/kernel/src/ditto_kernel/identity.py",
        ]
    ]

    seen.clear()
    assert type_script.main(["--tests", "packages/kernel/tests"]) == 0
    assert seen == [
        [
            "/venv/bin/ty",
            "check",
            "--project",
            root,
            "--config-file",
            tests_cfg,
            "--error-on-warning",
            "--python",
            venv,
            "packages/kernel/tests",
        ]
    ]

    seen.clear()
    assert type_script.main(["--clean"]) == 0
    assert seen == [
        [
            "/venv/bin/ty",
            "check",
            "--project",
            root,
            "--error-on-warning",
            "--python",
            venv,
        ]
    ]


def test_type_script_runs_all_in_parallel_via_tempfiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(type_script, "_ty_binary", lambda: "/venv/bin/ty")
    monkeypatch.setattr(type_script.sys, "platform", "darwin")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    parallel_cmds: list[list[str]] = []
    root = str(type_script._REPO_ROOT)
    venv = str(type_script._VENV_PATH)
    tests_cfg = str(type_script._TY_TESTS_CONFIG)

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
    assert type_script.main(["--all", "--clean"]) == 0
    assert parallel_cmds == [
        [
            "/venv/bin/ty",
            "check",
            "--project",
            root,
            "--error-on-warning",
            "--python",
            venv,
            "--force-exclude",
        ],
        [
            "/venv/bin/ty",
            "check",
            "--project",
            root,
            "--config-file",
            tests_cfg,
            "--error-on-warning",
            "--python",
            venv,
            "--force-exclude",
        ],
    ]


def test_run_parallel_reaps_started_children_on_spawn_error_and_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
