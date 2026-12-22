"""Optional single-process static Web hosting with SPA fallback."""

from __future__ import annotations

import posixpath
from pathlib import Path, PurePosixPath
from typing import Final

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = ["StaticWebMiddleware", "configure_static_web"]

_RUNTIME_CONFIG_FILENAME: Final = "ditto-runtime-config.json"
_SAME_ORIGIN_RUNTIME_CONFIG: Final[dict[str, object]] = {
    "schemaVersion": 1,
    "runtime": "live",
    "apiOrigin": "",
}
_RESERVED_EXACT_PATHS: Final = frozenset(
    {
        "/api",
        "/healthz",
        "/readyz",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
        "/openapi.json",
    }
)
_RESERVED_PROBE_PREFIXES: Final = ("/healthz/", "/readyz/")
_STATIC_ASSET_SUFFIXES: Final = frozenset(
    {
        ".css",
        ".eot",
        ".gif",
        ".ico",
        ".jpeg",
        ".jpg",
        ".js",
        ".json",
        ".map",
        ".mjs",
        ".png",
        ".svg",
        ".ttf",
        ".txt",
        ".wasm",
        ".webmanifest",
        ".webp",
        ".woff",
        ".woff2",
        ".xml",
    }
)


def _is_reserved_backend_path(path: str) -> bool:
    return path in _RESERVED_EXACT_PATHS or path.startswith("/api/")


def _is_reserved_probe_path(path: str) -> bool:
    # Probe subpaths cannot pass through to FastAPI because redirect_slashes=True
    # returns 307 instead of explicit 404.
    if not path.startswith("/"):
        return False
    is_dir_probe = path.endswith(("/", "/."))
    normalized = posixpath.normpath("/" + path.lstrip("/"))
    if is_dir_probe and not normalized.endswith("/"):
        normalized = f"{normalized}/"
    return normalized.lower().startswith(_RESERVED_PROBE_PREFIXES)


def _is_missing_asset_path(path: str) -> bool:
    if path.startswith("/assets/"):
        return True
    suffix = PurePosixPath(path).suffix.lower()
    return suffix in _STATIC_ASSET_SUFFIXES


def _is_runtime_config_file(root: Path, resolved: Path) -> bool:
    if resolved.parent == root and resolved.name.lower() == _RUNTIME_CONFIG_FILENAME:
        return True
    runtime_config = root / _RUNTIME_CONFIG_FILENAME
    try:
        return runtime_config.exists() and resolved.samefile(runtime_config)
    except OSError:
        return True


def _safe_static_file(root: Path, path: str) -> Path | None:
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "\x00" in path
        or "\\" in path
        or len(path) == 1
    ):
        return None
    segments = path[1:].split("/")
    if any(seg in {"", ".", ".."} for seg in segments) or (
        len(segments) == 1 and segments[0].lower() == _RUNTIME_CONFIG_FILENAME
    ):
        return None
    try:
        resolved = root.joinpath(*segments).resolve(strict=True)
    except OSError:
        return None
    if (
        not resolved.is_relative_to(root)
        or not resolved.is_file()
        or _is_runtime_config_file(root, resolved)
    ):
        return None
    return resolved


class StaticWebMiddleware:
    """Serve built SPA assets and same-origin runtime config from FastAPI."""

    def __init__(self, app: ASGIApp, *, web_dist_dir: Path) -> None:
        self._app = app
        self._root = web_dist_dir.resolve(strict=True)
        self._index_html = self._root / "index.html"

    def _resolve_response(self, path: str) -> Response:
        if path == f"/{_RUNTIME_CONFIG_FILENAME}":
            return JSONResponse(
                content=_SAME_ORIGIN_RUNTIME_CONFIG,
                headers={"Cache-Control": "no-store"},
            )
        if _is_reserved_probe_path(path):
            return Response(status_code=404)
        static_file = _safe_static_file(self._root, path)
        if static_file is not None:
            cache_control = (
                "public, max-age=31536000, immutable"
                if path.startswith("/assets/")
                else "no-cache"
            )
            return FileResponse(
                static_file,
                headers={"Cache-Control": cache_control},
            )
        if _is_missing_asset_path(path):
            return Response(status_code=404)
        return FileResponse(
            self._index_html,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Intercept non-API GET/HEAD requests to serve static Web files or SPA."""
        method = str(scope.get("method", "")).upper()
        path = str(scope.get("path", "/"))
        if (
            scope["type"] != "http"
            or method not in {"GET", "HEAD"}
            or _is_reserved_backend_path(path)
        ):
            await self._app(scope, receive, send)
            return
        scope["ditto_static_web"] = True
        response = self._resolve_response(path)
        await response(scope, receive, send)


def configure_static_web(
    app: FastAPI,
    *,
    web_dist_dir: Path | None,
) -> None:
    """Install optional single-process static Web hosting when configured."""
    if web_dist_dir is None:
        return
    app.add_middleware(StaticWebMiddleware, web_dist_dir=web_dist_dir)
