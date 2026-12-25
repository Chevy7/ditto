"""FastAPI CORS composition."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from ditto_apps.config.runtime import resolve_cors_origins
from ditto_apps.middleware import create_error_response
from ditto_apps.models.envelope import ErrorResponse

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_DEFAULT_PORTS = {"http": 80, "https": 443}

__all__ = [
    "OriginGuardMiddleware",
    "configure_cors",
    "configure_origin_guard",
]


def _parse_loopback_authority(scheme: str, authority: str) -> tuple[str, int] | None:
    """Validate a strict host[:port] authority with no userinfo, path, or empty port."""
    invalid_chars = ("@", "/", "?", "#")
    if (
        not authority
        or authority.endswith(":")
        or any(ch.isspace() or ch in invalid_chars for ch in authority)
    ):
        return None
    try:
        parsed = urlsplit(f"{scheme}://{authority}")
        port = parsed.port
    except ValueError:
        return None
    hostname = (parsed.hostname or "").lower()
    effective_port = _DEFAULT_PORTS[scheme] if port is None else port
    has_extra = (
        parsed.username is not None
        or parsed.password is not None
        or bool(parsed.path or parsed.query or parsed.fragment)
    )
    if has_extra or hostname not in _LOOPBACK_HOSTS or effective_port <= 0:
        return None
    return hostname, effective_port


def _is_same_origin_loopback(scope: Scope, origin: str) -> bool:
    """Allow same-origin browser requests strictly matching a loopback Host header."""
    scheme = str(scope.get("scheme", "")).lower()
    if scheme not in _DEFAULT_PORTS:
        return False
    hosts = [
        value.decode("latin-1").strip()
        for name, value in scope.get("headers", ())
        if name.lower() == b"host"
    ]
    if len(hosts) != 1 or not hosts[0]:
        return False
    if not origin or any(ch.isspace() for ch in origin):
        return False
    try:
        parsed_origin = urlsplit(origin)
    except ValueError:
        return False
    if (
        parsed_origin.scheme.lower() != scheme
        or parsed_origin.path
        or parsed_origin.query
        or parsed_origin.fragment
    ):
        return False
    origin_authority = _parse_loopback_authority(scheme, parsed_origin.netloc)
    host_authority = _parse_loopback_authority(scheme, hosts[0])
    return origin_authority is not None and origin_authority == host_authority


class OriginGuardMiddleware:
    """Reject browser origins outside the deployment allowlist before execution."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        allowed_origins: Sequence[str],
        allow_same_origin_loopback: bool = False,
    ) -> None:
        self._app = app
        self._allowed_origins = frozenset(allowed_origins)
        self._allow_same_origin_loopback = allow_same_origin_loopback

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Allow non-browser clients, or exactly one explicitly allowed Origin."""
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        origins = [
            value.decode("latin-1")
            for name, value in scope.get("headers", ())
            if name.lower() == b"origin"
        ]
        if not origins:
            await self._app(scope, receive, send)
            return
        if len(origins) == 1 and (
            origins[0] in self._allowed_origins
            or (
                self._allow_same_origin_loopback
                and _is_same_origin_loopback(scope, origins[0])
            )
        ):
            await self._app(scope, receive, send)
            return
        state = scope.get("state")
        request_id = state.get("request_id") if isinstance(state, dict) else None
        response = create_error_response(
            ErrorResponse(
                status_code=403,
                error="CORS_ORIGIN_DENIED",
                detail="Browser origin is not allowed",
                error_code="CORS_ORIGIN_DENIED",
                request_id=request_id if isinstance(request_id, str) else None,
            )
        )
        await response(scope, receive, send)


def configure_origin_guard(
    app: FastAPI,
    *,
    environ: Mapping[str, str] | None = None,
    allow_same_origin_loopback: bool = False,
) -> None:
    """Install the browser-origin execution guard at the current stack position."""
    app.add_middleware(
        OriginGuardMiddleware,
        allowed_origins=resolve_cors_origins(environ),
        allow_same_origin_loopback=allow_same_origin_loopback,
    )


def configure_cors(
    app: FastAPI,
    *,
    environ: Mapping[str, str] | None = None,
    origin_guard_already_installed: bool = False,
) -> None:
    """Install CORS using the exact deployment allowlist."""
    origins = resolve_cors_origins(environ)
    if not origin_guard_already_installed:
        configure_origin_guard(app, environ=environ)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "X-Trace-ID"],
    )
