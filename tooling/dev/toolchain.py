#!/usr/bin/env python3
"""Fail-closed validation for the root uv, Task, Python, Node, and Bun toolchains."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

VERSION_PATTERN = re.compile(r"(?P<version>\d+\.\d+(?:\.\d+)?)")
WORKSPACE_CHOICES = ("both", "python", "web")


class ToolchainError(RuntimeError):
    """Raised when an installed tool cannot satisfy the repository contract."""


def _run_version(executable: str, *arguments: str) -> str:
    resolved = shutil.which(executable)
    if resolved is None:
        raise ToolchainError(f"required tool is unavailable: {executable}")
    result = subprocess.run(
        [resolved, *arguments], capture_output=True, text=True, check=False
    )
    output = (result.stdout or result.stderr).strip()
    if result.returncode != 0 or not output:
        raise ToolchainError(f"unable to query {executable} version: {output}")
    return output


def _validate_workspace_choice(workspace: str) -> None:
    if workspace not in WORKSPACE_CHOICES:
        raise ToolchainError(f"unsupported workspace: {workspace!r}")


def installed_toolchains(workspace: str = "both") -> dict[str, str]:
    """Return versions from the executables required by ``workspace``."""
    _validate_workspace_choice(workspace)
    versions: dict[str, str] = {"task": _run_version("task", "--version")}
    if workspace in {"both", "web"}:
        versions["bun"] = _run_version("bun", "--version")
        versions["node"] = _run_version("node", "--version")
    if workspace in {"both", "python"}:
        versions["uv"] = _run_version("uv", "--version")
        versions["python"] = ".".join(str(part) for part in sys.version_info[:3])
    return versions


def validate_node(root: Path, version: str) -> None:
    """Require the exact Node runtime declared for local and CI execution."""
    expected = (root / ".node-version").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", expected):
        raise ToolchainError(".node-version must pin an exact Node version")
    if version.removeprefix("v") != expected:
        raise ToolchainError(f"Node mismatch: expected {expected}, got {version!r}")


def node_executable(root: Path) -> str:
    """Resolve and validate Node without installing or changing the environment."""
    executable = shutil.which("node")
    if executable is None:
        raise ToolchainError(
            "Node is unavailable; install the version in .node-version"
        )
    validate_node(root, _run_version(executable, "--version"))
    subprocess.run(["bun", str(root / "tooling/dev/bun-workspace.mjs")], check=True)
    return executable


def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def uv_requirement_satisfied(found: str, requirement: str) -> bool:
    """Evaluate a comma-separated uv requirement with ==, >=, and < clauses."""
    for raw_clause in requirement.split(","):
        clause = raw_clause.strip()
        if clause.startswith(">="):
            satisfied = _version_tuple(found) >= _version_tuple(clause[2:])
        elif clause.startswith("<"):
            satisfied = _version_tuple(found) < _version_tuple(clause[1:])
        elif clause.startswith("=="):
            satisfied = found == clause[2:]
        else:
            raise ToolchainError(f"unsupported uv required-version clause: {clause!r}")
        if not satisfied:
            return False
    return True


_uv_requirement_satisfied = uv_requirement_satisfied


def _require_exact_version(versions: dict[str, str], name: str, expected: str) -> None:
    found = VERSION_PATTERN.search(versions.get(name, ""))
    if not found or found.group("version") != expected:
        label = {"bun": "Bun", "python": "Python", "task": "Task"}.get(name, name)
        raise ToolchainError(
            f"{label} mismatch: expected {expected}, got {versions.get(name)!r}"
        )


def validate_toolchain(
    root: Path,
    *,
    actual: dict[str, str] | None = None,
    workspace: str = "both",
) -> None:
    """Validate installed tools against root manifests without mutating anything."""
    _validate_workspace_choice(workspace)
    versions = installed_toolchains(workspace) if actual is None else actual
    check_web = workspace in {"both", "web"}
    check_python = workspace in {"both", "python"}

    if check_web:
        package = json.loads((root / "package.json").read_text(encoding="utf-8"))
        manager = package.get("packageManager", "")
        if not isinstance(manager, str) or not re.fullmatch(
            r"bun@\d+\.\d+\.\d+", manager
        ):
            raise ToolchainError(
                "package.json must pin packageManager to bun@<version>"
            )
        _require_exact_version(versions, "bun", manager.removeprefix("bun@"))

    if check_python:
        python_expected = (
            (root / ".python-version")
            .read_text(encoding="utf-8")
            .strip()
            .removeprefix("cpython-")
        )
        _require_exact_version(versions, "python", python_expected)

    task_expected = (root / ".task-version").read_text(encoding="utf-8").strip()
    _require_exact_version(versions, "task", task_expected)

    if check_python:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        uv_found = VERSION_PATTERN.search(versions.get("uv", ""))
        uv_requirement = project["tool"]["uv"]["required-version"]
        if not uv_found or not _uv_requirement_satisfied(
            uv_found.group("version"), uv_requirement
        ):
            raise ToolchainError(
                f"uv mismatch: required {uv_requirement}, got {versions.get('uv')!r}"
            )

    if check_web:
        validate_node(root, versions.get("node", ""))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workspace",
        choices=WORKSPACE_CHOICES,
        default="both",
        help="Validate tools for both stacks, python only, or web only",
    )
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    try:
        versions = installed_toolchains(workspace=args.workspace)
        validate_toolchain(root, actual=versions, workspace=args.workspace)
    except (OSError, ValueError, ToolchainError, tomllib.TOMLDecodeError) as error:
        print(f"Toolchain validation failed: {error}", file=sys.stderr)
        return 1
    print(
        "Toolchain validation passed: "
        + ", ".join(f"{name}={value}" for name, value in sorted(versions.items()))
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
