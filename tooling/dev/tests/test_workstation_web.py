from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest
from tooling.dev.workstation_web import configure_workstation_web


def test_installs_runtime_config_only_for_exact_production_peer(
    tmp_path: Path,
) -> None:
    origin = "http://127.0.0.1:5173"
    sha_a, sha_b = "a" * 40, "b" * 64
    (tmp_path / "ditto-build-metadata.json").write_text(
        f'{{"schema":"ditto.web-build-metadata","schemaVersion":1,"productVersion":'
        f'"0.1.0","gitSha":"{sha_a}","apiContractVersion":"v1",'
        f'"apiContractSha256":"{sha_b}"}}'
    )
    mf = tmp_path / "ditto-runtime-config.json"
    prev = '{"schemaVersion":1,"runtime":"live","apiOrigin":"http://127.0.0.1:8000"}'
    mf.write_text(prev)
    state: dict[str, object] = {
        "env": "production",
        "sha": sha_a,
        "cors": True,
        "err": None,
    }

    class API(BaseHTTPRequestHandler):
        def do_OPTIONS(self) -> None:
            cors = bool(state["cors"])
            self.send_response(200 if cors else 400)
            if cors:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET")
                self.send_header(
                    "Access-Control-Allow-Headers", "X-Ditto-API-Contract-Version"
                )
            self.end_headers()

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", origin)
            self.end_headers()
            feats = dict.fromkeys(
                ("data_collection", "data_validation", "backtest", "trading"), True
            )
            st: dict[str, object] = {
                "status": "running",
                "version": "0.1.0",
                "environment": state["env"],
                "product_version": "0.1.0",
                "git_sha": state["sha"],
                "api_contract_version": "v1",
                "api_contract_sha256": sha_b,
                "features": feats,
                "observability": {"level": "INFO", "structured": True},
                "scheduler": {
                    "running": True,
                    "alive": True,
                    "timezone": "Asia/Shanghai",
                    "heartbeat_at": "2026-12-15T08:00:00+08:00",
                    "active_wave": None,
                },
                "backup": {
                    "status": "completed",
                    "profile": "core",
                    "last_backup_at": "2026-12-14T22:15:00+08:00",
                    "checked_at": "2026-12-14T22:15:00+08:00",
                    "compressed_bytes": 1024,
                    "included_dbs": ["trading"],
                    "error": None,
                },
            }
            if state["err"] == "observability":
                st.pop("observability")
            self.wfile.write(json.dumps(st).encode())

    with HTTPServer(("127.0.0.1", 0), API) as srv:
        th = Thread(target=srv.serve_forever)
        th.start()
        try:
            for env, sha, cors, err in (
                ("development", sha_a, True, "production"),
                ("production", "c" * 40, True, "git_sha"),
                ("production", sha_a, False, "CORS"),
                ("production", sha_a, True, "observability"),
                ("production", sha_a, True, None),
            ):
                state.update(env=env, sha=sha, cors=cors, err=err)
                if err is None:
                    configure_workstation_web(
                        tmp_path, api_port=srv.server_port, web_port=5173
                    )
                    assert (
                        json.loads(mf.read_text())["apiOrigin"]
                        == f"http://127.0.0.1:{srv.server_port}"
                    )
                else:
                    with pytest.raises((RuntimeError, ValueError), match=err):
                        configure_workstation_web(
                            tmp_path, api_port=srv.server_port, web_port=5173
                        )
                    assert mf.read_text() == prev
        finally:
            srv.shutdown()
            th.join()
