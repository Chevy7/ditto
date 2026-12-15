"""Tests for single-process static Web hosting and same-origin loopback policy."""

from __future__ import annotations

from pathlib import Path

import pytest
from ditto_apps.api.cors import configure_cors, configure_origin_guard
from ditto_apps.api.static_web import configure_static_web
from ditto_apps.config.runtime import (
    RuntimeConfigurationError,
    resolve_web_dist_dir,
)
from ditto_apps.middleware import (
    HTTPObservabilityMiddleware,
    configure_exception_handlers,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _make_web_dist(root: Path) -> Path:
    dist = root / "web-dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<!doctype html><html><body><div id="root">Ditto</div></body></html>\n',
        encoding="utf-8",
    )
    (dist / "ditto-runtime-config.json").write_text(
        '{"schemaVersion":1,"runtime":"live","apiOrigin":"http://127.0.0.1:8000"}\n',
        encoding="utf-8",
    )
    (dist / "ditto-build-metadata.json").write_text(
        '{"schema":"ditto.web-build-metadata","schemaVersion":1}\n',
        encoding="utf-8",
    )
    (assets / "app-abc123.js").write_text("console.log('ditto');\n", encoding="utf-8")
    return dist


def _make_hosted_app(dist: Path) -> FastAPI:
    app = FastAPI()

    @app.get("/")
    async def api_root() -> dict[str, str]:
        return {"message": "Ditto Quant API"}

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        return {"status": "ready"}

    @app.post("/api/v1/echo")
    async def echo() -> dict[str, bool]:
        return {"ok": True}

    configure_static_web(app, web_dist_dir=dist)
    configure_origin_guard(app, environ={}, allow_same_origin_loopback=True)
    app.add_middleware(HTTPObservabilityMiddleware)
    configure_cors(app, environ={}, origin_guard_already_installed=True)
    configure_exception_handlers(app)
    return app


def test_resolve_web_dist_dir_validates_fail_closed(tmp_path: Path) -> None:
    assert resolve_web_dist_dir({}) is None
    assert resolve_web_dist_dir({"DITTO_WEB_DIST_DIR": "   "}) is None

    with pytest.raises(RuntimeConfigurationError, match="absolute"):
        resolve_web_dist_dir({"DITTO_WEB_DIST_DIR": "apps/web/dist"})

    missing = tmp_path / "does-not-exist"
    with pytest.raises(RuntimeConfigurationError, match="directory"):
        resolve_web_dist_dir({"DITTO_WEB_DIST_DIR": str(missing)})

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(RuntimeConfigurationError, match=r"index\.html"):
        resolve_web_dist_dir({"DITTO_WEB_DIST_DIR": str(empty_dir)})

    valid = _make_web_dist(tmp_path)
    assert resolve_web_dist_dir({"DITTO_WEB_DIST_DIR": str(valid)}) == valid.resolve()


def test_static_web_serves_spa_assets_and_same_origin_runtime_config(
    tmp_path: Path,
) -> None:
    dist = _make_web_dist(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("top-secret", encoding="utf-8")
    (dist / "leak.txt").symlink_to(secret)

    client = TestClient(_make_hosted_app(dist), base_url="http://127.0.0.1:18080")

    home = client.get("/")
    assert home.status_code == 200
    assert home.headers["content-type"].startswith("text/html")
    assert "Ditto" in home.text
    assert home.headers["cache-control"] == "no-cache"

    home_head = client.head("/")
    assert home_head.status_code == 200
    assert home_head.content == b""

    cfg = client.get("/ditto-runtime-config.json")
    assert cfg.status_code == 200
    assert cfg.headers["cache-control"] == "no-store"
    assert cfg.json() == {"schemaVersion": 1, "runtime": "live", "apiOrigin": ""}

    asset = client.get("/assets/app-abc123.js")
    assert asset.status_code == 200
    assert "console.log('ditto')" in asset.text
    assert "immutable" in asset.headers["cache-control"]

    meta = client.get("/ditto-build-metadata.json")
    assert meta.status_code == 200
    assert meta.json()["schema"] == "ditto.web-build-metadata"
    assert meta.headers["cache-control"] == "no-cache"

    spa_route = client.get("/strategies/momentum-v3")
    assert spa_route.status_code == 200
    assert spa_route.headers["content-type"].startswith("text/html")
    assert "Ditto" in spa_route.text

    dotted_ticker_route = client.get("/instruments/000001.SZ")
    assert dotted_ticker_route.status_code == 200
    assert dotted_ticker_route.headers["content-type"].startswith("text/html")
    assert "Ditto" in dotted_ticker_route.text

    missing_asset = client.get("/assets/missing.js")
    assert missing_asset.status_code == 404

    missing_api = client.get("/api/v1/does-not-exist")
    assert missing_api.status_code == 404
    assert missing_api.headers["content-type"].startswith("application/json")

    readyz = client.get("/readyz")
    assert readyz.status_code == 200
    assert readyz.json() == {"status": "ready"}

    # Traversal and escaping symlink must never leak files outside dist
    escaped = client.get("/leak.txt")
    assert escaped.status_code == 404
    assert "top-secret" not in escaped.text

    traversal = client.get("/%2e%2e/secret.txt")
    assert traversal.status_code == 404
    assert "top-secret" not in traversal.text


def test_same_origin_loopback_mutation_allowed_while_cross_origin_denied(
    tmp_path: Path,
) -> None:
    dist = _make_web_dist(tmp_path)
    client = TestClient(_make_hosted_app(dist), base_url="http://127.0.0.1:18080")

    same_origin = client.post(
        "/api/v1/echo",
        headers={"Origin": "http://127.0.0.1:18080"},
    )
    assert same_origin.status_code == 200
    assert same_origin.json() == {"ok": True}

    other_port = client.post(
        "/api/v1/echo",
        headers={"Origin": "http://127.0.0.1:19999"},
    )
    assert other_port.status_code == 403
    assert other_port.json()["error"] == "CORS_ORIGIN_DENIED"

    evil_origin = client.post(
        "/api/v1/echo",
        headers={"Origin": "https://evil.example"},
    )
    assert evil_origin.status_code == 403
    assert evil_origin.json()["error"] == "CORS_ORIGIN_DENIED"
