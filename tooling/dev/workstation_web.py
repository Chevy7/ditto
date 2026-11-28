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

_HOST = "127.0.0.1"
_STATUS_PATH = "/api/v1/status"
_CONTRACT_HEADER = "X-Ditto-API-Contract-Version"
_MAX_TCP_PORT = 65535


def write_live_runtime_config(dist: Path, api_port: int) -> None:
    config = {
        "schemaVersion": 1,
        "runtime": "live",
        "apiOrigin": f"http://{_HOST}:{api_port}",
    }
    payload = json.dumps(config, separators=(",", ":")) + "\n"
    atomic_bytes_write(payload.encode(), dist / "ditto-runtime-config.json")


def _web_cohort(dist: Path) -> dict[str, str]:
    metadata = cast(
        dict[str, object],
        json.loads((dist / "ditto-build-metadata.json").read_text(encoding="utf-8")),
    )
    if (
        not isinstance(metadata, dict)
        or metadata.get("schema") != "ditto.web-build-metadata"
        or metadata.get("schemaVersion") != 1
    ):
        raise ValueError("invalid Web build metadata artifact")
    fields = {
        "DITTO_PRODUCT_VERSION": "productVersion",
        "DITTO_GIT_SHA": "gitSha",
        "DITTO_API_CONTRACT_VERSION": "apiContractVersion",
        "DITTO_API_CONTRACT_SHA256": "apiContractSha256",
    }
    cohort = {
        key: value
        for key, field in fields.items()
        if isinstance(value := metadata.get(field), str)
    }
    BuildMetadata.from_environment(
        cohort,
        generated_contract_sha256=cohort.get("DITTO_API_CONTRACT_SHA256"),
        production=True,
    )
    return cohort


def _production_status(api_port: int, web_origin: str) -> dict[str, object]:
    with closing(http.client.HTTPConnection(_HOST, api_port, timeout=5)) as connection:
        connection.request(
            "OPTIONS",
            _STATUS_PATH,
            headers={
                "Origin": web_origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": _CONTRACT_HEADER.lower(),
            },
        )
        preflight = connection.getresponse()
        preflight.read()
        allowed_headers = preflight.getheader("Access-Control-Allow-Headers", "")
        if (
            not http.client.OK <= preflight.status < http.client.MULTIPLE_CHOICES
            or preflight.getheader("Access-Control-Allow-Origin") != web_origin
            or _CONTRACT_HEADER.lower()
            not in allowed_headers.lower().replace(" ", "").split(",")
        ):
            raise RuntimeError(f"CORS preflight rejected {web_origin}")
        connection.request(
            "GET",
            _STATUS_PATH,
            headers={
                "Origin": web_origin,
                _CONTRACT_HEADER: SUPPORTED_API_CONTRACT_VERSION,
            },
        )
        response = connection.getresponse()
        body = response.read()
        if response.status != http.client.OK:
            raise RuntimeError(f"{_STATUS_PATH} returned HTTP {response.status}")
        if response.getheader("Access-Control-Allow-Origin") != web_origin:
            raise RuntimeError(f"CORS status response rejected {web_origin}")
        if response.headers.get_content_type() != "application/json":
            raise RuntimeError(f"{_STATUS_PATH} must return application/json")

    status = cast(dict[str, object], json.loads(body))
    if not isinstance(status, dict) or status.get("environment") != "production":
        raise RuntimeError(f"{_STATUS_PATH} must report the production environment")
    return status


def configure_workstation_web(dist: Path, *, api_port: int, web_port: int) -> None:
    if (
        not (1 <= api_port <= _MAX_TCP_PORT and 1 <= web_port <= _MAX_TCP_PORT)
        or api_port == web_port
    ):
        raise ValueError("API and Web need distinct loopback ports")
    cohort = _web_cohort(dist)
    status = _production_status(api_port, f"http://{_HOST}:{web_port}")
    validate_payload(_STATUS_PATH, status, cohort)
    SystemStatusResponse.model_validate(status, strict=True)
    write_live_runtime_config(dist, api_port)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--api-port", required=True, type=int)
    parser.add_argument("--web-port", required=True, type=int)
    arguments = parser.parse_args()
    try:
        configure_workstation_web(
            arguments.dist, api_port=arguments.api_port, web_port=arguments.web_port
        )
    except (OSError, ValueError, RuntimeError, http.client.HTTPException) as error:
        parser.error(f"API {_HOST}:{arguments.api_port}: {error}")
    print(
        f"Configured {arguments.dist} for production API http://{_HOST}:{arguments.api_port}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
