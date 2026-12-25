"""Unit tests for tooling.quality.concurrency_budget and upfront serial selection."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tooling.quality import concurrency_budget as cb
from tooling.quality.test_selection import (
    FAST_LANE_EXPR,
    UPFRONT_SERIAL_EXCLUDED_MARKERS,
    UPFRONT_SERIAL_EXPR,
    UPFRONT_SERIAL_REQUIRED_MARKERS,
    expected_upfront_serial_nodes,
)


def test_concurrency_budget_sysctl_fault_isolation_and_constants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert cb.MIN_PARALLEL_CPUS == 2
    assert cb.SMALL_CPU_CEILING == 2
    assert "POLARS_MAX_THREADS" in cb.THREAD_CAP_KEYS

    def _timeout_run(*_a: object, **_kw: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(["/usr/sbin/sysctl"], 2.0)

    monkeypatch.setattr(cb.sys, "platform", "darwin")
    monkeypatch.setattr(cb.subprocess, "run", _timeout_run)
    monkeypatch.setattr(cb.os, "sysconf", lambda _k: (_ for _ in ()).throw(OSError()))
    fallback = cb.compute_concurrency_budget(cpu_count=8, env={})
    assert fallback.memory_gib == 16.0
    assert (
        fallback.pytest_workers,
        fallback.vitest_workers,
        fallback.system_workers,
    ) == (4, 2, 2)

    def _oserror_run(*_a: object, **_kw: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("/usr/sbin/sysctl")

    monkeypatch.setattr(cb.subprocess, "run", _oserror_run)
    low_mem = cb.compute_concurrency_budget(
        cpu_count=8, memory_bytes=8 * 1024**3, env={}
    )
    assert low_mem.pytest_workers == 2


def test_expected_upfront_serial_nodes_matches_derived_marker_expression(
    tmp_path: Path,
) -> None:
    _ = tmp_path
    for req in UPFRONT_SERIAL_REQUIRED_MARKERS:
        assert req in UPFRONT_SERIAL_EXPR
        assert f"not {req}" in FAST_LANE_EXPR
    for excl in UPFRONT_SERIAL_EXCLUDED_MARKERS:
        assert f"not {excl}" in UPFRONT_SERIAL_EXPR

    dump = {
        "apps/backend/tests/integration/test_a.py::test_ser[param::1]": [
            "integration",
            "serial",
        ],
        "apps/backend/tests/integration/test_a.py::test_e2e": ["e2e"],
        "apps/backend/tests/integration/test_a.py::test_slow": ["serial", "slow"],
        "apps/backend/tests/integration/test_a.py::test_cap": ["serial", "capacity"],
        "apps/backend/tests/integration/test_a.py::test_unit_only": ["unit"],
        "apps/backend/tests/integration/test_other.py::test_ser": ["serial"],
    }
    assert expected_upfront_serial_nodes(dump, ()) == []
    assert expected_upfront_serial_nodes(
        dump, ("apps/backend/tests/integration/test_a.py",)
    ) == [
        "apps/backend/tests/integration/test_a.py::test_ser[param::1]",
        "apps/backend/tests/integration/test_a.py::test_e2e",
    ]
