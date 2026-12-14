"""Tests for fail-closed uv, Task, Python, Node 24, and pnpm 10 toolchain checks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tooling.dev import toolchain
from tooling.dev.toolchain import (
    ToolchainError,
    installed_toolchains,
    validate_toolchain,
)

_GOOD = {
    "pnpm": "10.34.10",
    "python": "3.13.14",
    "uv": "uv 0.12.7",
    "task": "3.53.1",
    "node": "v24.20.0",
}


def _workspace(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    for rel, txt in (
        (".node-version", "24.20.0\n"),
        ("package.json", json.dumps({"packageManager": "pnpm@10.34.10"})),
        (".python-version", "cpython-3.13.14\n"),
        (".task-version", "3.53.1\n"),
        ("pyproject.toml", '[tool.uv]\nrequired-version = ">=0.12.7,<0.13"\n'),
    ):
        (tmp_path / rel).write_text(txt, "utf-8")
    return tmp_path


def test_declared_actual_mismatches_and_workspace_isolation(tmp_path: Path) -> None:
    root = _workspace(tmp_path / "base")
    for uv_ver in ("uv 0.12.7", "uv 0.12.10"):
        validate_toolchain(root, actual={**_GOOD, "uv": uv_ver})
    for ov, pat in (
        ({"uv": "uv 0.12.6"}, "uv mismatch"),
        ({"uv": "uv 0.11.30"}, "uv mismatch"),
        ({"uv": "uv 0.13.0"}, "uv mismatch"),
        ({"pnpm": "10.34.9"}, "pnpm mismatch"),
        ({"python": "3.12.9"}, "Python mismatch"),
        ({"task": "3.52.0"}, "Task mismatch"),
        ({"node": "v22.19.0"}, "Node mismatch"),
        ({"node": ""}, "Node mismatch"),
    ):
        with pytest.raises(ToolchainError, match=pat):
            validate_toolchain(root, actual={**_GOOD, **ov})

    py_root = _workspace(tmp_path / "py")
    (py_root / "package.json").unlink()
    (py_root / ".node-version").unlink()
    validate_toolchain(
        py_root,
        actual={"python": "3.13.14", "uv": "uv 0.12.7", "task": "3.53.1"},
        workspace="python",
    )

    web_root = _workspace(tmp_path / "web")
    (web_root / "pyproject.toml").unlink()
    (web_root / ".python-version").unlink()
    web_act = {"pnpm": "10.34.10", "node": "v24.20.0", "task": "3.53.1"}
    validate_toolchain(web_root, actual=web_act, workspace="web")
    with pytest.raises(ToolchainError, match="missing required pnpm file"):
        validate_toolchain(
            web_root, actual=web_act, workspace="web", check_install=True
        )
    for rel in ("pnpm-workspace.yaml", "pnpm-lock.yaml"):
        (web_root / rel).write_text("x\n", "utf-8")
    for rel in ("node_modules", "apps/web/node_modules"):
        (web_root / rel).mkdir(parents=True)
    validate_toolchain(web_root, actual=web_act, workspace="web", check_install=True)
    for call in (
        lambda: validate_toolchain(py_root, actual={}, workspace="bad"),
        lambda: installed_toolchains(workspace="bad"),
    ):
        with pytest.raises(ToolchainError, match="unsupported workspace"):
            call()


def test_installed_toolchains_and_cli_workspace_flag(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    queried, real_run = [], toolchain._run_version
    with monkeypatch.context() as mp:
        mp.setattr(
            toolchain,
            "_run_version",
            lambda exe, *_a: (queried.append(exe), _GOOD[exe])[1],
        )
        assert (set(installed_toolchains("python")), set(queried)) == (
            {"python", "uv", "task"},
            {"uv", "task"},
        )
        queried.clear()
        assert (set(installed_toolchains("web")), set(queried)) == (
            {"pnpm", "node", "task"},
            {"pnpm", "node", "task"},
        )
        assert set(installed_toolchains("both")) == {
            "pnpm",
            "node",
            "python",
            "uv",
            "task",
        }

    assert toolchain.main(["--workspace", "web"]) == 0
    wo = capsys.readouterr().out
    assert ("pnpm=" in wo, "node=" in wo, "uv=" in wo) == (True, True, False)
    assert toolchain.main(["--workspace", "python"]) == 0
    po = capsys.readouterr().out
    assert ("python=" in po, "uv=" in po, "pnpm=" in po) == (True, True, False)

    monkeypatch.setattr(
        toolchain,
        "_run_version",
        lambda exe, *a: "9.0.0" if exe == "pnpm" else real_run(exe, *a),
    )
    assert toolchain.main(["--workspace", "web"]) == 1
    assert "pnpm mismatch" in capsys.readouterr().err
    assert toolchain.main(["--workspace", "python"]) == 0
