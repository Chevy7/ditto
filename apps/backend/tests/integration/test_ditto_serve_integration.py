"""End-to-end single-process `ditto serve` HTTP verification with static Web."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from ditto_apps.api.app_metadata import SUPPORTED_API_CONTRACT_VERSION

pytestmark = [pytest.mark.integration, pytest.mark.serial]

_REPO_ROOT = Path(__file__).resolve().parents[4]
_WAIT_SECONDS = 30.0
_INDEX_HTML = (
    '<!doctype html><html><body><div id="root">Ditto Workstation</div></body></html>\n'
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
    try:
        conn.request(method, path, headers=headers or {})
        resp = conn.getresponse()
        body = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, body
    finally:
        conn.close()


def _wait_ready(proc: subprocess.Popen[bytes], port: int) -> None:
    deadline = time.monotonic() + _WAIT_SECONDS
    last_err = "not attempted"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raw = proc.stdout.read() if proc.stdout else b""
            out = raw.decode("utf-8", errors="replace")
            raise AssertionError(
                f"ditto serve exited early ({proc.returncode}): {out[-1500:]}"
            )
        try:
            status, _, _ = _http_request(port, "GET", "/readyz")
            if status == 200:
                return
            last_err = f"HTTP {status}"
        except OSError as exc:
            last_err = str(exc)
        time.sleep(0.1)
    raise AssertionError(f"ditto serve failed to become ready: {last_err}")


def _prepare_fixture_roots(tmp_path: Path, git_sha: str) -> tuple[Path, dict[str, str]]:
    web_dist = tmp_path / "web-dist"
    (web_dist / "assets").mkdir(parents=True)
    (web_dist / "index.html").write_text(_INDEX_HTML, encoding="utf-8")
    (web_dist / "assets" / "app.js").write_text("export const ok = 1;\n", "utf-8")
    (web_dist / "ditto-runtime-config.json").write_text(
        '{"schemaVersion":1,"runtime":"live","apiOrigin":"http://127.0.0.1:8000"}\n',
        encoding="utf-8",
    )

    config_root, state_root = tmp_path / "config", tmp_path / "state"
    cache_root, log_dir = tmp_path / "cache", tmp_path / "logs"
    for directory in (config_root, state_root, cache_root, log_dir):
        directory.mkdir(parents=True, exist_ok=True)
    env_dir = config_root / "config" / "development"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "observability.env").write_text(
        "LOG_LEVEL=WARNING\nLOG_FORMAT=json\nLOG_TO_CONSOLE=true\nLOG_TO_FILE=false\n"
        "TRACING_ENABLED=false\nTRACING_EXPORTER=none\nMETRICS_ENABLED=false\n"
        "METRICS_EXPORTER=none\n",
        encoding="utf-8",
    )
    (env_dir / "data_source.env").write_text(
        "TUSHARE_TOKEN=ditto-serve-smoke-placeholder\n"
        "HTTP_BASE_URL=http://127.0.0.1:9/disabled\nHTTP_TIMEOUT=1.0\n",
        encoding="utf-8",
    )
    contract_sha = hashlib.sha256(
        (_REPO_ROOT / "contracts/openapi/v1.json").read_bytes()
    ).hexdigest()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "ENVIRONMENT": "development",
        "DITTO_CONFIG_ROOT": str(config_root),
        "DITTO_STATE_ROOT": str(state_root),
        "DITTO_CACHE_ROOT": str(cache_root),
        "DITTO_LOG_DIR": str(log_dir),
        "DITTO_PRODUCT_VERSION": "0.1.0",
        "DITTO_GIT_SHA": git_sha,
        "DITTO_API_CONTRACT_VERSION": SUPPORTED_API_CONTRACT_VERSION,
        "DITTO_API_CONTRACT_SHA256": contract_sha,
        "DITTO_SCHEDULER_AUTO_CATCHUP": "0",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "PYTHONUNBUFFERED": "1",
    }
    return web_dist, env


def _assert_hosted_endpoints(port: int, env: dict[str, str]) -> None:
    for spa_path in ("/", "/today", "/instruments/000001.SZ"):
        status, hdrs, body = _http_request(port, "GET", spa_path)
        assert status == 200
        assert hdrs["content-type"].startswith("text/html")
        assert b"Ditto Workstation" in body

    status, hdrs, body = _http_request(port, "GET", "/ditto-runtime-config.json")
    assert status == 200
    assert hdrs["cache-control"] == "no-store"
    assert json.loads(body) == {"schemaVersion": 1, "runtime": "live", "apiOrigin": ""}

    status, _, body = _http_request(port, "GET", "/readyz")
    assert status == 200
    ready = json.loads(body)
    assert ready["status"] == "ready"
    assert ready["checks"]["scheduler"]["ok"] is True
    assert ready["checks"]["workstation_db"]["ok"] is True
    assert ready["checks"]["reference_db"]["ok"] is True
    assert ready["checks"]["lake_catalog_db"]["ok"] is True

    status, _, body = _http_request(port, "GET", "/api/v1/system/status")
    assert status == 200
    st = json.loads(body)
    assert st["product_version"] == "0.1.0"
    assert st["git_sha"] == env["DITTO_GIT_SHA"]
    assert st["api_contract_version"] == SUPPORTED_API_CONTRACT_VERSION
    assert st["api_contract_sha256"] == env["DITTO_API_CONTRACT_SHA256"]

    status, _, body = _http_request(
        port,
        "POST",
        "/api/v1/system/actions/doctor",
        headers={"Origin": f"http://127.0.0.1:{port}"},
    )
    assert status != 403, body.decode("utf-8", errors="replace")

    status, _, body = _http_request(
        port,
        "POST",
        "/api/v1/system/actions/doctor",
        headers={"Origin": "https://evil.example"},
    )
    assert status == 403
    assert json.loads(body)["error"] == "CORS_ORIGIN_DENIED"


def test_ditto_serve_hosts_static_web_and_api_same_origin(tmp_path: Path) -> None:
    web_dist, env = _prepare_fixture_roots(tmp_path, git_sha="a" * 40)
    port = _free_port()
    cmd = [
        sys.executable,
        "-m",
        "ditto_apps.cli.main",
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--web-dist",
        str(web_dist),
    ]
    with subprocess.Popen(  # noqa: S603 - fixed local CLI smoke invocation
        cmd,
        cwd=tmp_path,
        env=env,
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ) as proc:
        try:
            _wait_ready(proc, port)
            _assert_hosted_endpoints(port, env)
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
