"""Bind a built workstation Web to its matching local production API."""

from __future__ import annotations

import argparse
import http.client
import json
from contextlib import closing
from pathlib import Path
from typing import cast

from ditto_apps.api.app_metadata import SUPPORTED_API_CONTRACT_VERSION, BuildMetadata
from ditto_apps.models.system import SystemStatusResponse
from ditto_platform.foundation.util.io import atomic_bytes_write

from tooling.dev.platform_smoke import validate_payload

_HOST, _STATUS, _HDR = "127.0.0.1", "/api/v1/status", "X-Ditto-API-Contract-Version"
_MAX_PORT = 65535
_COHORT_MAP = (
    ("DITTO_PRODUCT_VERSION", "productVersion"),
    ("DITTO_GIT_SHA", "gitSha"),
    ("DITTO_API_CONTRACT_VERSION", "apiContractVersion"),
    ("DITTO_API_CONTRACT_SHA256", "apiContractSha256"),
)


def write_live_runtime_config(dist: Path, api_port: int) -> None:
    cfg = {
        "schemaVersion": 1,
        "runtime": "live",
        "apiOrigin": f"http://{_HOST}:{api_port}",
    }
    payload = (json.dumps(cfg, separators=(",", ":")) + "\n").encode()
    atomic_bytes_write(payload, dist / "ditto-runtime-config.json")


def _web_cohort(dist: Path) -> dict[str, str]:
    meta = json.loads((dist / "ditto-build-metadata.json").read_text("utf-8"))
    if (
        not isinstance(meta, dict)
        or meta.get("schema") != "ditto.web-build-metadata"
        or meta.get("schemaVersion") != 1
    ):
        raise ValueError("invalid Web build metadata artifact")
    cohort = {k: v for k, f in _COHORT_MAP if isinstance(v := meta.get(f), str)}
    csha = cohort.get("DITTO_API_CONTRACT_SHA256")
    BuildMetadata.from_environment(
        cohort, generated_contract_sha256=csha, production=True
    )
    return cohort


def _production_status(api_port: int, web_origin: str) -> dict[str, object]:
    with closing(http.client.HTTPConnection(_HOST, api_port, timeout=5)) as conn:
        hdrs = {
            "Origin": web_origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": _HDR.lower(),
        }
        conn.request("OPTIONS", _STATUS, headers=hdrs)
        pre = conn.getresponse()
        pre.read()
        allow = (
            pre.getheader("Access-Control-Allow-Headers", "").lower().replace(" ", "")
        )
        ok_pre = (
            http.client.OK <= pre.status < http.client.MULTIPLE_CHOICES
            and pre.getheader("Access-Control-Allow-Origin") == web_origin
            and _HDR.lower() in allow.split(",")
        )
        if not ok_pre:
            raise RuntimeError(f"CORS preflight rejected {web_origin}")
        get_h = {"Origin": web_origin, _HDR: SUPPORTED_API_CONTRACT_VERSION}
        conn.request("GET", _STATUS, headers=get_h)
        resp = conn.getresponse()
        body = resp.read()
        bad_get = (
            resp.status != http.client.OK
            or resp.getheader("Access-Control-Allow-Origin") != web_origin
        )
        if bad_get:
            raise RuntimeError(f"{_STATUS} rejected {web_origin} (HTTP {resp.status})")
        if resp.headers.get_content_type() != "application/json":
            raise RuntimeError(f"{_STATUS} must return application/json")
    status = cast("dict[str, object]", json.loads(body))
    if not isinstance(status, dict) or status.get("environment") != "production":
        raise RuntimeError(f"{_STATUS} must report production environment")
    return status


def configure_workstation_web(dist: Path, *, api_port: int, web_port: int) -> None:
    if (
        not (1 <= api_port <= _MAX_PORT and 1 <= web_port <= _MAX_PORT)
        or api_port == web_port
    ):
        raise ValueError("API and Web need distinct loopback ports")
    cohort = _web_cohort(dist)
    status = _production_status(api_port, f"http://{_HOST}:{web_port}")
    validate_payload(_STATUS, status, cohort)
    SystemStatusResponse.model_validate(status, strict=True)
    write_live_runtime_config(dist, api_port)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dist", required=True, type=Path)
    p.add_argument("--api-port", required=True, type=int)
    p.add_argument("--web-port", required=True, type=int)
    a = p.parse_args()
    try:
        configure_workstation_web(a.dist, api_port=a.api_port, web_port=a.web_port)
    except (OSError, ValueError, RuntimeError, http.client.HTTPException) as err:
        p.error(f"API {_HOST}:{a.api_port}: {err}")
    print(f"Configured {a.dist} for production API http://{_HOST}:{a.api_port}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
