"""Tests for single-process static Web hosting and same-origin loopback policy."""

from __future__ import annotations

from pathlib import Path

import pytest
from ditto_apps.api.cors import configure_cors, configure_origin_guard
from ditto_apps.api.static_web import StaticWebMiddleware, configure_static_web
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

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "healthy"}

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

    uppercase_host = client.post(
        "/api/v1/echo",
        headers={"Host": "LOCALHOST:18080", "Origin": "http://localhost:18080"},
    )
    assert uppercase_host.status_code == 200
    assert uppercase_host.json() == {"ok": True}

    for bad_host, bad_origin in (
        ("[bad", "http://[bad"),
        ("evil.com@127.0.0.1:18080", "http://evil.com@127.0.0.1:18080"),
        ("127.0.0.1:18080/foo", "http://127.0.0.1:18080/foo"),
        ("localhost:abc", "http://localhost:abc"),
        ("127.0.0.1:", "http://127.0.0.1:"),
    ):
        denied = client.post(
            "/api/v1/echo",
            headers={"Host": bad_host, "Origin": bad_origin},
        )
        assert denied.status_code == 403, (bad_host, bad_origin, denied.status_code)
        assert denied.json()["error"] == "CORS_ORIGIN_DENIED"


def test_static_web_does_not_double_decode_or_leak_disk_runtime_config(
    tmp_path: Path,
) -> None:
    dist = _make_web_dist(tmp_path)
    (dist / "foo%20bar.txt").write_text("literal-percent", encoding="utf-8")
    app = _make_hosted_app(dist)
    client = TestClient(app, base_url="http://127.0.0.1:18080")

    double_slash = client.get("http://127.0.0.1:18080//ditto-runtime-config.json")
    assert double_slash.status_code == 404
    assert "127.0.0.1:8000" not in double_slash.text

    # Case-variant and symlink aliases to runtime config must never leak the disk file
    (dist / "runtime-alias.json").symlink_to(dist / "ditto-runtime-config.json")
    for leaked_path in ("/Ditto-Runtime-Config.json", "/runtime-alias.json"):
        cfg_resp = client.get(leaked_path, follow_redirects=False)
        assert cfg_resp.status_code == 404, (leaked_path, cfg_resp.status_code)
        assert "127.0.0.1:8000" not in cfg_resp.text
        assert "apiOrigin" not in cfg_resp.text

    # Test raw ASGI scope paths directly (matching real Granian single-decode semantics)
    middleware = StaticWebMiddleware(app, web_dist_dir=dist)
    for raw_asgi_path in (
        "//ditto-runtime-config.json",
        "/%64itto-runtime-config.json",
        "/Ditto-Runtime-Config.json",
    ):
        resp = middleware._resolve_response(raw_asgi_path)
        assert resp.status_code == 404, raw_asgi_path

    literal = middleware._resolve_response("/foo%20bar.txt")
    assert literal.status_code == 200
    assert Path(str(getattr(literal, "path", ""))).name == "foo%20bar.txt"


def test_static_web_reserves_oauth2_redirect_and_returns_404_for_probe_subpaths(
    tmp_path: Path,
) -> None:
    dist = _make_web_dist(tmp_path)
    (dist / "healthz").mkdir()
    (dist / "healthz" / "index.html").write_text("<html>fake</html>", encoding="utf-8")

    app = _make_hosted_app(dist)
    client = TestClient(app, base_url="http://127.0.0.1:18080")

    oauth2 = client.get("/docs/oauth2-redirect", follow_redirects=False)
    assert oauth2.status_code == 200
    assert "swaggerUIRedirectOauth2" in oauth2.text
    assert '<div id="root">Ditto</div>' not in oauth2.text

    healthz = client.get("/healthz", follow_redirects=False)
    assert healthz.status_code == 200
    assert healthz.json() == {"status": "healthy"}

    readyz = client.get("/readyz", follow_redirects=False)
    assert readyz.status_code == 200
    assert readyz.json() == {"status": "ready"}

    for probe_subpath in (
        "/healthz/",
        "/readyz/",
        "/healthz/extra",
        "/readyz/extra",
        "/healthz/index.html",
        "/Healthz/",
        "/Readyz/",
        "/Healthz/index.html",
        "http://127.0.0.1:18080//healthz/",
        "http://127.0.0.1:18080//readyz/",
    ):
        get_resp = client.get(probe_subpath, follow_redirects=False)
        assert get_resp.status_code == 404, (probe_subpath, get_resp.status_code)
        assert "Ditto" not in get_resp.text
        assert "fake" not in get_resp.text

        head_resp = client.head(probe_subpath, follow_redirects=False)
        assert head_resp.status_code == 404, (probe_subpath, head_resp.status_code)

    middleware = StaticWebMiddleware(app, web_dist_dir=dist)
    for raw_probe_path in (
        "//healthz/index.html",
        "/./healthz/",
        "/./Readyz/",
        "//Healthz/index.html",
    ):
        raw_resp = middleware._resolve_response(raw_probe_path)
        assert raw_resp.status_code == 404, (raw_probe_path, raw_resp.status_code)
