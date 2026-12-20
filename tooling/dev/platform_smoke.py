#!/usr/bin/env python3
"""Start the real loopback API, verify operational endpoints, then clean up."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from ditto_apps.api.app_metadata import BuildMetadata

from tooling.dev import supervisor as sup

_HOST, _HTTP_OK = "127.0.0.1", 200
_REQ_CHECKS = frozenset({"startup", "config_root", "state_root", "cache_root"})
_STATUS_FIELDS = {
    "product_version": "DITTO_PRODUCT_VERSION",
    "git_sha": "DITTO_GIT_SHA",
    "api_contract_version": "DITTO_API_CONTRACT_VERSION",
    "api_contract_sha256": "DITTO_API_CONTRACT_SHA256",
}


def fetch_json(host: str, port: int, path: str, timeout: float) -> dict[str, object]:
    url = f"http://{host}:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310
            if resp.status != _HTTP_OK:
                raise RuntimeError(f"{path} returned HTTP {resp.status}")
            parsed = cast("object", json.loads(resp.read()))
    except (
        OSError,
        urllib.error.URLError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ) as e:
        raise RuntimeError(f"failed querying {path}: {e}") from e
    if not isinstance(parsed, dict) or not all(isinstance(k, str) for k in parsed):
        raise RuntimeError(f"{path} must return a JSON object")
    return cast("dict[str, object]", parsed)


def validate_payload(
    path: str, payload: Mapping[str, object], cohort: Mapping[str, str]
) -> None:
    if path == "/healthz":
        if payload.get("status") != "ok" or payload.get("service") != "ditto-api":
            raise RuntimeError("/healthz must report status='ok', service='ditto-api'")
        return
    if path == "/readyz":
        if payload.get("status") != "ready" or payload.get("service") != "ditto-api":
            raise RuntimeError(
                "/readyz must report status='ready', service='ditto-api'"
            )
        raw = payload.get("checks")
        checks = raw if isinstance(raw, dict) else {}
        ok = {
            k for k, v in checks.items() if isinstance(v, dict) and v.get("ok") is True
        }
        if miss := sorted(_REQ_CHECKS - ok):
            raise RuntimeError(f"/readyz missing checks: {miss}")
        return
    if path == "/api/v1/system/status":
        if payload.get("status") != "running":
            raise RuntimeError("/api/v1/system/status must report status='running'")
        bad = {
            k: (cohort.get(e), payload.get(k))
            for k, e in _STATUS_FIELDS.items()
            if payload.get(k) != cohort.get(e)
        }
        if bad:
            raise RuntimeError(f"/api/v1/system/status cohort mismatch: {bad}")
        return
    raise RuntimeError(f"unsupported platform smoke endpoint: {path}")


def run_platform_smoke(workspace_root: Path, *, timeout: float = 60.0) -> None:
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    root = workspace_root.resolve(strict=True)
    cohort = sup.development_cohort_environment(root)
    csha = cohort["DITTO_API_CONTRACT_SHA256"]
    BuildMetadata.from_environment(
        cohort, generated_contract_sha256=csha, production=True
    )
    port = sup.available_port(0)
    with tempfile.TemporaryDirectory(prefix="ditto-platform-smoke-") as tmp:
        env = sup.isolated_runtime_environment(Path(tmp), os.environ)
        env.update(cohort, DITTO_CORS_ORIGINS=f"http://{_HOST}:{port}")
        proc = sup.spawn_managed(sup.backend_command(port), root, env)
        try:
            for path in ("/healthz", "/readyz", "/api/v1/system/status"):
                sup.wait_until_ready(_HOST, port, path, proc, timeout)
                validate_payload(path, fetch_json(_HOST, port, path, timeout), cohort)
        finally:
            sup.terminate_managed(proc)
    print(f"Platform API smoke passed: {_HOST}:{port} sha={cohort['DITTO_GIT_SHA']}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--readiness-timeout", type=float, default=60.0)
    t = p.parse_args().readiness_timeout
    run_platform_smoke(Path(__file__).resolve().parents[2], timeout=t)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
