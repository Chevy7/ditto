"""Tests for the pytest unit-test network isolation guard (local-206 B17)."""

from __future__ import annotations

import os
import socket

import pytest

from tooling.quality.pytest_network_isolation import UnitTestNetworkBlockedError


@pytest.mark.unit
def test_proxy_env_vars_are_scrubbed_in_unit_tests() -> None:
    for var in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    ):
        assert var not in os.environ


@pytest.mark.unit
def test_external_and_unbound_loopback_sockets_are_blocked() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        with pytest.raises(UnitTestNetworkBlockedError):
            sock.connect(("93.184.216.34", 443))

    # Unbound local proxy port (like 127.0.0.1:7897) must also be blocked in unit tests.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        with pytest.raises(UnitTestNetworkBlockedError):
            sock.connect(("127.0.0.1", 7897))


@pytest.mark.unit
def test_in_process_bound_loopback_stub_server_remains_reachable() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as cli:
            cli.settimeout(2.0)
            cli.connect(("127.0.0.1", port))
            conn, _ = srv.accept()
            conn.close()
