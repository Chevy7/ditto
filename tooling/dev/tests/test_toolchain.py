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


def _workspace(tmp_path: Path) -> Path:
    (tmp_path / ".node-version").write_text("24.20.0\n", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps({"packageManager": "bun@1.3.14"}), encoding="utf-8"
    )
    (tmp_path / ".python-version").write_text("cpython-3.13.14\n", encoding="utf-8")
    (tmp_path / ".task-version").write_text("3.53.1\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.uv]\nrequired-version = ">=0.12.7,<0.13"\n', encoding="utf-8"
    )
    return tmp_path


def test_declared_and_actual_toolchains_match(tmp_path: Path) -> None:
    root = _workspace(tmp_path)

    validate_toolchain(
        root,
        actual={
            "bun": "1.3.14",
            "python": "3.13.14",
            "uv": "uv 0.12.7",
            "task": "3.53.1",
            "node": "v24.20.0",
        },
    )


@pytest.mark.parametrize("uv_version", ["uv 0.12.7", "uv 0.12.10"])
def test_uv_versions_inside_the_declared_range_pass(
    tmp_path: Path, uv_version: str
) -> None:
    root = _workspace(tmp_path)

    validate_toolchain(
        root,
        actual={
            "bun": "1.3.14",
            "python": "3.13.14",
            "uv": uv_version,
            "task": "3.53.1",
            "node": "v24.20.0",
        },
    )


@pytest.mark.parametrize("uv_version", ["uv 0.12.6", "uv 0.11.30", "uv 0.13.0"])
def test_uv_version_mismatch_fails_closed(tmp_path: Path, uv_version: str) -> None:
    root = _workspace(tmp_path)

    with pytest.raises(ToolchainError, match="uv mismatch"):
        validate_toolchain(
            root,
            actual={
                "bun": "1.3.14",
                "python": "3.13.14",
                "uv": uv_version,
                "task": "3.53.1",
            },
        )


@pytest.mark.parametrize(
    ("actual", "message"),
    [
        (
            {
                "bun": "1.3.13",
                "python": "3.13.14",
                "uv": "uv 0.12.7",
                "task": "3.53.1",
                "node": "v24.20.0",
            },
            "Bun",
        ),
        (
            {
                "bun": "1.3.14",
                "python": "3.12.9",
                "uv": "uv 0.12.7",
                "task": "3.53.1",
                "node": "v24.20.0",
            },
            "Python",
        ),
        (
            {"bun": "1.3.14", "python": "3.13.14", "uv": "uv 0.12.6", "task": "3.53.1"},
            "uv",
        ),
    ],
)
def test_toolchain_mismatch_fails_closed(
    tmp_path: Path, actual: dict[str, str], message: str
) -> None:
    root = _workspace(tmp_path)

    with pytest.raises(ToolchainError, match=message):
        validate_toolchain(root, actual=actual)


@pytest.mark.parametrize("node", [None, "v22.19.0", "v24.18.0"])
def test_node_mismatch_fails_closed(tmp_path: Path, node: str | None) -> None:
    actual = {"bun": "1.3.14", "python": "3.13.14", "uv": "uv 0.12.7", "task": "3.53.1"}
    if node is not None:
        actual["node"] = node
    with pytest.raises(ToolchainError, match="Node mismatch"):
        validate_toolchain(_workspace(tmp_path), actual=actual)


def test_python_workspace_validates_without_bun_or_node(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    (root / "package.json").unlink()
    (root / ".node-version").unlink()

    validate_toolchain(
        root,
        actual={"python": "3.13.14", "uv": "uv 0.12.7", "task": "3.53.1"},
        workspace="python",
    )

    with pytest.raises(ToolchainError, match="Python mismatch"):
        validate_toolchain(
            root,
            actual={"python": "3.12.0", "uv": "uv 0.12.7", "task": "3.53.1"},
            workspace="python",
        )


def test_web_workspace_validates_without_python_or_uv_manifest(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    (root / "pyproject.toml").unlink()
    (root / ".python-version").unlink()

    validate_toolchain(
        root,
        actual={"bun": "1.3.14", "node": "v24.20.0", "task": "3.53.1"},
        workspace="web",
    )

    with pytest.raises(ToolchainError, match="Node mismatch"):
        validate_toolchain(
            root,
            actual={"bun": "1.3.14", "node": "v22.0.0", "task": "3.53.1"},
            workspace="web",
        )


def test_installed_toolchains_queries_only_selected_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queried: list[str] = []

    def fake_run(executable: str, *arguments: str) -> str:
        queried.append(executable)
        return {
            "bun": "1.3.14",
            "node": "v24.20.0",
            "uv": "uv 0.12.7",
            "task": "3.53.1",
        }[executable]

    monkeypatch.setattr(toolchain, "_run_version", fake_run)

    py_versions = installed_toolchains(workspace="python")
    assert set(py_versions) == {"python", "uv", "task"}
    assert set(queried) == {"uv", "task"}

    queried.clear()
    web_versions = installed_toolchains(workspace="web")
    assert set(web_versions) == {"bun", "node", "task"}
    assert set(queried) == {"bun", "node", "task"}

    queried.clear()
    both_versions = installed_toolchains(workspace="both")
    assert set(both_versions) == {"bun", "node", "python", "uv", "task"}
    assert set(queried) == {"bun", "node", "uv", "task"}


def test_invalid_workspace_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(ToolchainError, match="unsupported workspace"):
        validate_toolchain(_workspace(tmp_path), actual={}, workspace="unknown")
    with pytest.raises(ToolchainError, match="unsupported workspace"):
        installed_toolchains(workspace="unknown")


def test_cli_main_accepts_workspace_flag(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real_run_version = toolchain._run_version

    assert toolchain.main(["--workspace", "web"]) == 0
    web_out = capsys.readouterr().out
    assert "bun=" in web_out
    assert "node=" in web_out
    assert "task=" in web_out
    assert "uv=" not in web_out
    assert "python=" not in web_out

    assert toolchain.main(["--workspace", "python"]) == 0
    py_out = capsys.readouterr().out
    assert "python=" in py_out
    assert "uv=" in py_out
    assert "task=" in py_out
    assert "bun=" not in py_out
    assert "node=" not in py_out

    # A broken bun binary must fail --workspace web while leaving python green.
    def bad_bun(executable: str, *arguments: str) -> str:
        if executable == "bun":
            return "0.0.1"
        return real_run_version(executable, *arguments)

    monkeypatch.setattr(toolchain, "_run_version", bad_bun)
    assert toolchain.main(["--workspace", "web"]) == 1
    assert "Bun mismatch" in capsys.readouterr().err
    assert toolchain.main(["--workspace", "python"]) == 0
