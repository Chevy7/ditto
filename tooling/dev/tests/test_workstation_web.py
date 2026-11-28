from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest
from tooling.dev.workstation_web import configure_workstation_web


@pytest.mark.parametrize(
    ("environment", "api_sha", "allow_cors", "error"),
    [
        ("development", "a" * 40, True, "production"),
        ("production", "c" * 40, True, "git_sha"),
        ("production", "a" * 40, False, "CORS"),
        ("production", "a" * 40, True, "observability"),
        ("production", "a" * 40, True, None),
    ],
)
def test_installs_runtime_config_only_for_the_exact_production_peer(
    tmp_path: Path, environment: str, api_sha: str, allow_cors: bool, error: str | None
) -> None:
    web_origin = "http://127.0.0.1:5173"
    metadata = {
        "schema": "ditto.web-build-metadata",
        "schemaVersion": 1,
        "productVersion": "0.1.0",
        "gitSha": "a" * 40,
        "apiContractVersion": "v1",
        "apiContractSha256": "b" * 64,
    }
    (tmp_path / "ditto-build-metadata.json").write_text(json.dumps(metadata))
    manifest = tmp_path / "ditto-runtime-config.json"
    previous = (
        '{"schemaVersion":1,"runtime":"live","apiOrigin":"http://127.0.0.1:8000"}'
    )
    manifest.write_text(previous)

    class API(BaseHTTPRequestHandler):
        def do_OPTIONS(self) -> None:
            self.send_response(200 if allow_cors else 400)
            if allow_cors:
                self.send_header("Access-Control-Allow-Origin", web_origin)
                self.send_header("Access-Control-Allow-Methods", "GET")
                self.send_header(
                    "Access-Control-Allow-Headers", "X-Ditto-API-Contract-Version"
                )
            self.end_headers()

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", web_origin)
            self.end_headers()
            status = {
                "status": "running",
                "version": "0.1.0",
                "environment": environment,
                "product_version": "0.1.0",
                "git_sha": api_sha,
                "api_contract_version": "v1",
                "api_contract_sha256": "b" * 64,
                "features": dict.fromkeys(
                    ("data_collection", "data_validation", "backtest", "trading"), True
                ),
                "observability": {"level": "INFO", "structured": True},
            }
            if error == "observability":
                status.pop("observability")
            self.wfile.write(json.dumps(status).encode())

    with HTTPServer(("127.0.0.1", 0), API) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            if error is None:
                configure_workstation_web(
                    tmp_path, api_port=server.server_port, web_port=5173
                )
                assert json.loads(manifest.read_text()) == {
                    "schemaVersion": 1,
                    "runtime": "live",
                    "apiOrigin": f"http://127.0.0.1:{server.server_port}",
                }
            else:
                with pytest.raises((RuntimeError, ValueError), match=error):
                    configure_workstation_web(
                        tmp_path, api_port=server.server_port, web_port=5173
                    )
                assert manifest.read_text() == previous
        finally:
            server.shutdown()
            thread.join()
