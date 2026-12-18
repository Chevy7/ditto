"""
Pytest network-isolation guard for offline unit & integration tests (local-206 B17).

1. Strips proxy environment variables (``HTTP_PROXY``, ``HTTPS_PROXY``, ``ALL_PROXY``,
   ``NO_PROXY`` and lowercase variants) from non-live tests so host desktop proxies
   (e.g. ``127.0.0.1:7897``) can never silently intercept mocked or accidental calls.
2. Blocks outbound ``AF_INET`` / ``AF_INET6`` socket connections during ``unit``
   tests unless the destination is a loopback port explicitly bound inside the
   current pytest process (e.g. an in-process HTTP stub server) or the test is
   marked ``@pytest.mark.allow_network`` / ``e2e`` / ``sandbox_live``.
3. Blocks non-loopback outbound connections during ``integration`` tests unless
   explicitly marked ``@pytest.mark.allow_network`` / ``sandbox_live``.
"""

from __future__ import annotations

import os
import socket
import threading
from collections.abc import Callable, Iterator
from typing import Final, cast

import pytest

_PROXY_ENV_VARS: Final[tuple[str, ...]] = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)

_LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"127.0.0.1", "::1", "localhost"})

_OPT_OUT_MARKERS: Final[frozenset[str]] = frozenset(
    {"allow_network", "e2e", "sandbox_live"}
)

_MIN_ADDR_TUPLE_LEN: Final[int] = 2


class UnitTestNetworkBlockedError(RuntimeError):
    """Raised when an isolated test attempts an unauthorized outbound socket connect."""


_BOUND_PORTS_LOCK = threading.Lock()
_IN_PROCESS_BOUND_PORTS: set[int] = set()
_ORIG_BIND: Callable[[socket.socket, object], None] = cast(
    "Callable[[socket.socket, object], None]", socket.socket.bind
)
_ORIG_CONNECT: Callable[[socket.socket, object], None] = cast(
    "Callable[[socket.socket, object], None]", socket.socket.connect
)
_ORIG_CONNECT_EX: Callable[[socket.socket, object], int] = cast(
    "Callable[[socket.socket, object], int]", socket.socket.connect_ex
)
_BIND_PATCH = pytest.MonkeyPatch()
_BIND_HOOK_STATE: dict[str, bool] = {"installed": False}
_SAVED_PROXY_ENV: dict[str, str] = {}


def _tracked_bind(self: socket.socket, address: object) -> None:
    _ORIG_BIND(self, address)
    if self.family in (socket.AF_INET, socket.AF_INET6):
        try:
            sockname = self.getsockname()
        except OSError:
            return
        if isinstance(sockname, tuple) and len(sockname) >= _MIN_ADDR_TUPLE_LEN:
            port = sockname[1]
            if isinstance(port, int) and port > 0:
                with _BOUND_PORTS_LOCK:
                    _IN_PROCESS_BOUND_PORTS.add(port)


def _ensure_bind_tracker() -> None:
    if not _BIND_HOOK_STATE["installed"]:
        _BIND_PATCH.setattr(socket.socket, "bind", _tracked_bind)
        _BIND_HOOK_STATE["installed"] = True


def _extract_host_port(address: object) -> tuple[str | None, int | None]:
    if isinstance(address, tuple) and len(address) >= _MIN_ADDR_TUPLE_LEN:
        host = str(address[0]).strip().lower()
        port = address[1] if isinstance(address[1], int) else None
        return host, port
    return None, None


def _is_connection_allowed(
    sock: socket.socket,
    address: object,
    *,
    strict_unit_mode: bool,
) -> bool:
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return True
    host, port = _extract_host_port(address)
    if host is None:
        return False
    is_loopback = host in _LOOPBACK_HOSTS
    if not is_loopback:
        return False
    if not strict_unit_mode:
        return True
    if port is None:
        return False
    with _BOUND_PORTS_LOCK:
        return port in _IN_PROCESS_BOUND_PORTS


def pytest_configure(config: pytest.Config) -> None:
    """Install in-process loopback bind tracking and scrub host proxy env vars."""
    _ = config
    _ensure_bind_tracker()
    for env_var in _PROXY_ENV_VARS:
        raw = os.environ.pop(env_var, None)
        if raw is not None and env_var not in _SAVED_PROXY_ENV:
            _SAVED_PROXY_ENV[env_var] = raw


@pytest.fixture(autouse=True)
def _isolate_test_network(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Scrub proxy env vars and block unauthorized outbound sockets per test."""
    marker_names = {mark.name for mark in request.node.iter_markers()}
    if marker_names & _OPT_OUT_MARKERS:
        for env_var, value in _SAVED_PROXY_ENV.items():
            monkeypatch.setenv(env_var, value)
        yield
        return

    for env_var in _PROXY_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)

    strict_unit_mode = "integration" not in marker_names

    def _guarded_connect(self: socket.socket, address: object) -> None:
        if not _is_connection_allowed(self, address, strict_unit_mode=strict_unit_mode):
            self.close()
            scope = "unit" if strict_unit_mode else "integration"
            raise UnitTestNetworkBlockedError(
                f"Blocked outbound socket connect to {address!r} during {scope} "
                f"test '{request.node.nodeid}'. Mock the network boundary or mark "
                "@pytest.mark.allow_network."
            )
        return _ORIG_CONNECT(self, address)

    def _guarded_connect_ex(self: socket.socket, address: object) -> int:
        if not _is_connection_allowed(self, address, strict_unit_mode=strict_unit_mode):
            self.close()
            scope = "unit" if strict_unit_mode else "integration"
            raise UnitTestNetworkBlockedError(
                f"Blocked outbound socket connect_ex to {address!r} during {scope} "
                f"test '{request.node.nodeid}'. Mock the network boundary or mark "
                "@pytest.mark.allow_network."
            )
        return _ORIG_CONNECT_EX(self, address)

    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded_connect_ex)
    yield
