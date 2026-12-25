"""Shared CPU and memory concurrency budget for local test runners (pure stdlib)."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping
from typing import NamedTuple

MIN_PARALLEL_CPUS = 2
SMALL_CPU_CEILING = 2
_LOW_MEM_GIB = 12.0
_DEFAULT_MEM_BYTES = 16 * 1024**3
_SYSCTL_TIMEOUT_S = 2.0
THREAD_CAP_KEYS = (
    "POLARS_MAX_THREADS",
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
)


class LocalConcurrencyBudget(NamedTuple):
    """Unified CPU and memory concurrency budget for local test runners."""

    cpu_count: int
    memory_gib: float
    pytest_workers: int
    vitest_workers: int
    system_workers: int
    thread_cap_env: dict[str, str]


def _detect_memory_bytes() -> int:
    if sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "hw.memsize"],
                capture_output=True,
                text=True,
                timeout=_SYSCTL_TIMEOUT_S,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip().isdigit():
                return int(res.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if isinstance(pages, int) and isinstance(page_size, int) and pages > 0:
            return pages * page_size
    except (AttributeError, OSError, ValueError):
        pass
    return _DEFAULT_MEM_BYTES


def _env_positive_int(env: Mapping[str, str], key: str) -> int | None:
    raw = env.get(key, "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return int(raw)
    return None


def compute_concurrency_budget(
    *,
    cpu_count: int | None = None,
    memory_bytes: int | None = None,
    env: Mapping[str, str] | None = None,
) -> LocalConcurrencyBudget:
    """Compute bounded local worker counts to prevent CPU/RAM thrashing."""
    cpus = max(1, cpu_count if cpu_count is not None else (os.cpu_count() or 4))
    mem_b = memory_bytes if memory_bytes is not None else _detect_memory_bytes()
    mem_gib = round(mem_b / (1024**3), 2)
    src_env = os.environ if env is None else env

    if cpus <= SMALL_CPU_CEILING:
        py_default = 1
        web_default = 1
    else:
        py_default = min(4, max(2, cpus // 2))
        if mem_gib < _LOW_MEM_GIB:
            py_default = min(py_default, 2)
        web_default = min(2, max(1, cpus // 4))
        if py_default + web_default > max(MIN_PARALLEL_CPUS, cpus - 1):
            web_default = max(1, max(MIN_PARALLEL_CPUS, cpus - 1) - py_default)
    sys_default = min(2, max(1, cpus // 4))

    py_w = _env_positive_int(src_env, "DITTO_LOCAL_PYTEST_WORKERS") or py_default
    web_w = _env_positive_int(src_env, "DITTO_LOCAL_VITEST_WORKERS") or web_default
    sys_w = _env_positive_int(src_env, "DITTO_LOCAL_SYSTEM_WORKERS") or sys_default

    return LocalConcurrencyBudget(
        cpu_count=cpus,
        memory_gib=mem_gib,
        pytest_workers=py_w,
        vitest_workers=web_w,
        system_workers=sys_w,
        thread_cap_env=dict.fromkeys(THREAD_CAP_KEYS, "1"),
    )
