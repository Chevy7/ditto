#!/usr/bin/env python3
"""Fail-closed validation for uv, Task, Python, Node 24, and pnpm 10 toolchains."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # Python < 3.11 (macOS /usr/bin/python3 in --workspace web)
    tomllib: Any = None

VERSION_PATTERN = re.compile(r"(?P<version>\d+\.\d+(?:\.\d+)?)")
WORKSPACE_CHOICES = ("both", "python", "web")


class ToolchainError(RuntimeError):
    pass


def _run_version(exe: str, *args: str) -> str:
    if (resolved := shutil.which(exe)) is None:
        raise ToolchainError(f"required tool is unavailable: {exe}")
    res = subprocess.run([resolved, *args], capture_output=True, text=True, check=False)
    out = (res.stdout or res.stderr).strip()
    if res.returncode != 0 or not out:
        raise ToolchainError(f"unable to query {exe} version: {out}")
    return out


def installed_toolchains(workspace: str = "both") -> dict[str, str]:
    if workspace not in WORKSPACE_CHOICES:
        raise ToolchainError(f"unsupported workspace: {workspace!r}")
    vers: dict[str, str] = {"task": _run_version("task", "--version")}
    if workspace in {"both", "web"}:
        vers["pnpm"] = _run_version("pnpm", "--version")
        vers["node"] = _run_version("node", "--version")
    if workspace in {"both", "python"}:
        vers["uv"] = _run_version("uv", "--version")
        vers["python"] = ".".join(map(str, sys.version_info[:3]))
    return vers


def validate_node(root: Path, version: str) -> None:
    expected = (root / ".node-version").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", expected):
        raise ToolchainError(".node-version must pin an exact Node version")
    if version.removeprefix("v") != expected:
        raise ToolchainError(f"Node mismatch: expected {expected}, got {version!r}")


def validate_web_install(root: Path) -> None:
    for rel in ("pnpm-workspace.yaml", "pnpm-lock.yaml"):
        if not (root / rel).is_file():
            raise ToolchainError(f"missing required pnpm file: {rel}")
    for rel in ("node_modules", "apps/web/node_modules"):
        if not (root / rel).is_dir():
            raise ToolchainError(
                f"Web dependencies missing ({rel}); run task pnpm-install"
            )


def node_executable(root: Path) -> str:
    if (exe := shutil.which("node")) is None:
        raise ToolchainError(
            "Node is unavailable; install the version in .node-version"
        )
    validate_node(root, _run_version(exe, "--version"))
    validate_web_install(root)
    return exe


def _vtuple(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


def uv_requirement_satisfied(found: str, requirement: str) -> bool:
    for c in (x.strip() for x in requirement.split(",")):
        if c.startswith(">="):
            ok = _vtuple(found) >= _vtuple(c[2:])
        elif c.startswith("<"):
            ok = _vtuple(found) < _vtuple(c[1:])
        elif c.startswith("=="):
            ok = found == c[2:]
        else:
            raise ToolchainError(f"unsupported uv required-version clause: {c!r}")
        if not ok:
            return False
    return True


def _require_exact(versions: dict[str, str], name: str, expected: str) -> None:
    found = VERSION_PATTERN.search(versions.get(name, ""))
    if not found or found.group("version") != expected:
        lbl = {"python": "Python", "task": "Task"}.get(name, name)
        raise ToolchainError(
            f"{lbl} mismatch: expected {expected}, got {versions.get(name)!r}"
        )


def validate_toolchain(
    root: Path,
    *,
    actual: dict[str, str] | None = None,
    workspace: str = "both",
    check_install: bool = False,
) -> None:
    if workspace not in WORKSPACE_CHOICES:
        raise ToolchainError(f"unsupported workspace: {workspace!r}")
    vers = installed_toolchains(workspace) if actual is None else actual
    _require_exact(vers, "task", (root / ".task-version").read_text("utf-8").strip())
    if workspace in {"both", "web"}:
        mgr = json.loads((root / "package.json").read_text("utf-8")).get(
            "packageManager", ""
        )
        if not isinstance(mgr, str) or not re.fullmatch(r"pnpm@10\.\d+\.\d+", mgr):
            raise ToolchainError("package.json must pin packageManager to pnpm@10.x.y")
        _require_exact(vers, "pnpm", mgr.removeprefix("pnpm@"))
        validate_node(root, vers.get("node", ""))
        if check_install:
            validate_web_install(root)
    if workspace in {"both", "python"}:
        if tomllib is None:
            raise ToolchainError(
                "Python 3.11+ (tomllib) required for python validation"
            )
        py_exp = (
            (root / ".python-version")
            .read_text("utf-8")
            .strip()
            .removeprefix("cpython-")
        )
        _require_exact(vers, "python", py_exp)
        uv_req = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["tool"][
            "uv"
        ]["required-version"]
        uv_f = VERSION_PATTERN.search(vers.get("uv", ""))
        if not uv_f or not uv_requirement_satisfied(uv_f.group("version"), uv_req):
            raise ToolchainError(
                f"uv mismatch: required {uv_req}, got {vers.get('uv')!r}"
            )


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workspace", choices=WORKSPACE_CHOICES, default="both")
    p.add_argument("--check-install", action="store_true")
    a = p.parse_args(argv)
    toml_err: tuple[type[BaseException], ...] = (
        (tomllib.TOMLDecodeError,) if tomllib is not None else ()
    )
    try:
        vers = installed_toolchains(workspace=a.workspace)
        validate_toolchain(
            Path(__file__).resolve().parents[2],
            actual=vers,
            workspace=a.workspace,
            check_install=a.check_install,
        )
    except (OSError, ValueError, ToolchainError, *toml_err) as err:
        print(f"Toolchain validation failed: {err}", file=sys.stderr)
        return 1
    print(
        "Toolchain validation passed: "
        + ", ".join(f"{k}={v}" for k, v in sorted(vers.items()))
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
