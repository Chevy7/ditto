"""Bind a production Python environment to its lock, interpreter source and platform."""

from __future__ import annotations

import hashlib
import json
import platform
import sys
from collections.abc import Mapping
from pathlib import Path

# 锁文件、解释器版本与制品所在的容器基础镜像：环境身份只由这三样决定。
IDENTITY_INPUTS = ("uv.lock", ".python-version", "deploy/docker/Dockerfile")
_CONTAINER_PLATFORM = "linux/amd64"
MULTIARCH_CONTAINER_PLATFORMS = "linux/amd64,linux/arm64"


def native_container_platform() -> str:
    """Return the native Linux OCI container platform for the current CPU."""
    arch = platform.machine().lower()
    return "linux/arm64" if arch in {"arm64", "aarch64"} else "linux/amd64"


def environment_identity(root: Path, *, platform: str = _CONTAINER_PLATFORM) -> str:
    """Hash the exact lock and immutable container bases used by the artifact gate."""
    inputs = {
        relative: hashlib.sha256((root / relative).read_bytes()).hexdigest()
        for relative in IDENTITY_INPUTS
    }
    return identity_from_hashes(inputs, platform=platform)


def host_platform() -> str:
    """Name the machine a local checkout runs on, as non-container evidence does."""
    return f"{sys.platform}/{platform.machine()}"


def identity_from_hashes(inputs: Mapping[str, str], *, platform: str) -> str:
    """Use the same canonical input identity in builds."""
    payload = {"schema_version": 1, "platform": platform, "inputs": dict(inputs)}
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


if __name__ == "__main__":
    match sys.argv[1:]:
        case []:
            chosen = _CONTAINER_PLATFORM
        case ["--host"]:
            chosen = host_platform()
        case ["--platform", spec] if spec:
            chosen = native_container_platform() if spec == "native" else spec
        case _:
            sys.exit("usage: environment_identity [--host | --platform <spec>]")
    sys.stdout.write(environment_identity(Path.cwd(), platform=chosen) + "\n")
