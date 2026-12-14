"""Unit tests for `scripts/type.py` Astral ty forwarding and parallel execution."""

from __future__ import annotations

from pathlib import Path
from typing import IO

import pytest
from scripts import type as type_script


class _Done:
    returncode = 0


def test_ty_binary_forwarding_parallel_all_and_child_reaping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real_py = tmp_path / "base/python3.13"
    real_py.parent.mkdir(parents=True)
    real_py.write_text("", "utf-8")
    bin_d = tmp_path / "alt-venv/bin"
    bin_d.mkdir(parents=True)
    (bin_d / "python").symlink_to(real_py)
    (bin_d / "ty").write_text("", "utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(type_script.sys, "platform", "darwin")
        mp.setattr(type_script.sys, "executable", str(bin_d / "python"))
        mp.setattr(type_script.shutil, "which", lambda _n: None)
        assert type_script._ty_binary() == str(bin_d / "ty")

    seen: list[list[str]] = []
    monkeypatch.setattr(type_script, "_ty_binary", lambda: "/venv/bin/ty")
    monkeypatch.setattr(
        type_script.subprocess,
        "run",
        lambda cmd, **_kw: (seen.append(list(cmd)), _Done())[1],
    )
    base = ["/venv/bin/ty", "check", "--project", str(type_script._REPO_ROOT)]
    venv, tcfg = str(type_script._VENV_PATH), str(type_script._TY_TESTS_CONFIG)
    for argv, exp in (
        (
            ["packages/kernel/src/ditto_kernel/identity.py"],
            [
                *base,
                "--error-on-warning",
                "--python",
                venv,
                "packages/kernel/src/ditto_kernel/identity.py",
            ],
        ),
        (
            ["--tests", "packages/kernel/tests"],
            [
                *base,
                "--config-file",
                tcfg,
                "--error-on-warning",
                "--python",
                venv,
                "packages/kernel/tests",
            ],
        ),
        (["--clean"], [*base, "--error-on-warning", "--python", venv]),
    ):
        assert type_script.main(argv) == 0
        assert seen[-1] == exp

    monkeypatch.setattr(type_script.sys, "platform", "darwin")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    cmds, procs, mode = [], [], {"kind": "ok"}

    class _StubPopen:
        def __init__(self, cmd: list[str], *, stdout: IO[str], **_kw: object) -> None:
            if mode["kind"] == "spawn_fail" and len(procs) == 1:
                raise OSError("spawn failed")
            self.terminated, self.waits, self._done = False, 0, False
            cmds.append(list(cmd))
            procs.append(self)
            stdout.write(f"ok:{cmd[0]}\n")

        def poll(self) -> int | None:
            return 0 if self._done else None

        def wait(self, timeout: float | None = None) -> int:
            self.waits += 1
            if mode["kind"] == "interrupt" and timeout is None:
                raise KeyboardInterrupt
            self._done = True
            return 0

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self._done = True

    monkeypatch.setattr(type_script.subprocess, "Popen", _StubPopen)
    assert type_script.main(["--all", "--clean"]) == 0
    assert (
        len(cmds),
        all(c[-1] == "--force-exclude" for c in cmds),
        "--config-file" in cmds[1],
    ) == (2, True, True)

    for kind, exc_t, exp_n in (
        ("spawn_fail", OSError, 1),
        ("interrupt", KeyboardInterrupt, 2),
    ):
        procs.clear()
        mode["kind"] = kind
        with pytest.raises(exc_t):
            type_script.main(["--all"])
        assert len(procs) == exp_n
        assert all(p.terminated and p.waits >= 1 for p in procs)
