"""Shared test-selection expressions and CI shard count (single source of truth)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

DEFAULT_SHARD_COUNT = 6
SHARD_EXCLUDED_MARKERS: frozenset[str] = frozenset(
    {"snapshot", "sandbox_live", "capacity"}
)
SHARD_LANE_EXPR = " and ".join(
    f"not {m}" for m in ("snapshot", "sandbox_live", "capacity")
)
FAST_LANE_EXPR = (
    "not slow and not serial and not e2e"
    " and not snapshot and not sandbox_live and not capacity"
)
UPFRONT_SERIAL_REQUIRED_MARKERS: tuple[str, ...] = ("serial", "e2e")
_UPFRONT_EXCLUDED_ORDER: tuple[str, ...] = (
    "slow",
    "snapshot",
    "sandbox_live",
    "capacity",
)
UPFRONT_SERIAL_EXCLUDED_MARKERS: frozenset[str] = frozenset(_UPFRONT_EXCLUDED_ORDER)
UPFRONT_SERIAL_EXPR = (
    f"({' or '.join(UPFRONT_SERIAL_REQUIRED_MARKERS)}) and "
    + " and ".join(f"not {m}" for m in _UPFRONT_EXCLUDED_ORDER)
)
CONTRACT_CONFORMANCE_FILES: tuple[str, ...] = (
    "apps/backend/tests/contract/test_openapi_conformance.py",
    "apps/backend/tests/contract/test_validation_error_compatibility.py",
    "apps/backend/tests/contract/test_openapi_naming_and_aip140_standards.py",
)


def expected_upfront_serial_nodes(
    dump: Mapping[str, Sequence[str]],
    serial_targets: Sequence[str],
) -> list[str]:
    """Return nodeids under ``serial_targets`` matching ``UPFRONT_SERIAL_EXPR``."""
    if not serial_targets:
        return []
    targets = {p.replace("\\", "/") for p in serial_targets}
    selected: list[str] = []
    for nodeid, markers in dump.items():
        file_part = nodeid.split("::", 1)[0].replace("\\", "/")
        if file_part not in targets:
            continue
        mset = set(markers)
        if any(m in mset for m in UPFRONT_SERIAL_REQUIRED_MARKERS) and not (
            mset & UPFRONT_SERIAL_EXCLUDED_MARKERS
        ):
            selected.append(nodeid)
    return selected
