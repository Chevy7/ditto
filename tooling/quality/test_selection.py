"""Shared test-selection expressions and CI shard count (single source of truth)."""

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
UPFRONT_SERIAL_EXPR = "not slow and not snapshot and not sandbox_live and not capacity"
CONTRACT_CONFORMANCE_FILES: tuple[str, ...] = (
    "apps/backend/tests/contract/test_openapi_conformance.py",
    "apps/backend/tests/contract/test_validation_error_compatibility.py",
    "apps/backend/tests/contract/test_openapi_naming_and_aip140_standards.py",
)
