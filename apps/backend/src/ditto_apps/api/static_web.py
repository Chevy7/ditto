"""Optional single-process static Web hosting with SPA fallback."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Final

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = ["StaticWebMiddleware", "configure_static_web"]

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


def _is_missing_asset_path(path: str) -> bool:
    if path.startswith("/assets/"):
        return True
    suffix = PurePosixPath(path).suffix.lower()
    return suffix in _STATIC_ASSET_SUFFIXES


def _safe_static_file(root: Path, path: str) -> Path | None:
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "\x00" in path
        or "\\" in path
    ):
        return None
    rel = path[1:]
    if not rel:
        return None
    segments = rel.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        return None
    candidate = root.joinpath(*segments)
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if (
        not resolved.is_relative_to(root)
        or not resolved.is_file()
        or resolved == root / "ditto-runtime-config.json"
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
        if path == "/ditto-runtime-config.json":
            return JSONResponse(
                content=_SAME_ORIGIN_RUNTIME_CONFIG,
                headers={"Cache-Control": "no-store"},
            )
        if path.startswith(_RESERVED_PROBE_PREFIXES):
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
