"""Property-based OpenAPI v1 conformance gate across all HTTP routes.

Covers:
1. All read-only ``GET`` endpoints via Schemathesis fuzzing against an isolated
   seeded ASGI fixture app (strict status/content-type/headers/response-schema
   conformance, zero unhandled ``5xx``).
2. Curated seeded happy-path ``200 OK`` response-schema checks so populated
   domain payloads are validated alongside fuzzed boundary inputs.
3. All ``POST`` / ``PUT`` / ``PATCH`` request-body endpoints via invalid JSON
   payload fuzzing, verifying HTTP ``422`` + Ditto v1 ``ErrorResponse``
   conformance before handler side effects run.
4. All ``POST`` / ``PUT`` / ``PATCH`` / ``DELETE`` endpoints (including
   bodyless action endpoints) via invalid ``X-Ditto-API-Contract-Version``
   header fuzzing, verifying fail-closed ``422`` before handler execution.
5. Zero-mutation verification confirming the isolated seeded SQLite databases
   remain untouched after all conformance tests.
"""

from __future__ import annotations

import string
from collections.abc import Iterator
from typing import Any, cast

import pytest
import schemathesis
from apps.backend.tests.contract._seeded_app import (
    SEEDED_ETF_ID,
    SEEDED_STOCK_ID,
    SEEDED_STRATEGY_ID,
    SEEDED_UNIVERSE_ID,
    SeededContractEnv,
    assert_v1_validation_error_envelope,
    load_canonical_openapi,
    open_seeded_contract_env,
)
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from schemathesis import Case, CheckFunction
from schemathesis.checks import CHECKS, load_all_checks
from schemathesis.core.result import Ok

load_all_checks()

_CONFORMANCE_CHECK_NAMES = frozenset(
    {
        "not_a_server_error",
        "status_code_conformance",
        "content_type_conformance",
        "response_headers_conformance",
        "response_schema_conformance",
    }
)
_CONFORMANCE_CHECKS: list[CheckFunction] = [
    cast(CheckFunction, check)
    for check in CHECKS.get_all()
    if check.__name__ in _CONFORMANCE_CHECK_NAMES
]
assert len(_CONFORMANCE_CHECKS) == len(_CONFORMANCE_CHECK_NAMES), (
    "Expected all 5 core Schemathesis OpenAPI conformance checks to load"
)

_RAW_OPENAPI = load_canonical_openapi()
_OPENAPI_SCHEMA = schemathesis.openapi.from_dict(_RAW_OPENAPI)
_GET_SCHEMA = _OPENAPI_SCHEMA.include(method="GET")


def _collect_operations_by_method(
    methods: tuple[str, ...],
) -> list[tuple[str, str]]:
    paths = cast("dict[str, dict[str, Any]]", _RAW_OPENAPI["paths"])
    operations: list[tuple[str, str]] = []
    for path in sorted(paths):
        path_item = paths[path]
        for method in methods:
            if isinstance(path_item.get(method), dict):
                operations.append((method.upper(), path))
    return operations


def _has_request_body(method: str, path: str) -> bool:
    op = cast("dict[str, Any]", _RAW_OPENAPI["paths"][path][method.lower()])
    return "requestBody" in op


def _has_required_body_fields(method: str, path: str) -> bool:
    op = cast("dict[str, Any]", _RAW_OPENAPI["paths"][path][method.lower()])
    rb = op.get("requestBody")
    if not isinstance(rb, dict):
        return False
    content = rb.get("content", {})
    json_media = content.get("application/json", {})
    body_schema = json_media.get("schema", {})
    if "$ref" in body_schema:
        ref_name = str(body_schema["$ref"]).rsplit("/", 1)[-1]
        components = cast("dict[str, dict[str, Any]]", _RAW_OPENAPI["components"])
        body_schema = components["schemas"].get(ref_name, {})
    required = body_schema.get("required")
    return isinstance(required, list) and len(required) > 0


def _build_safe_path_params(method: str, path: str) -> dict[str, str]:
    op = cast("dict[str, Any]", _RAW_OPENAPI["paths"][path][method.lower()])
    params: dict[str, str] = {}
    for param in op.get("parameters", ()):
        if param.get("in") != "path":
            continue
        name = str(param["name"])
        schema = param.get("schema", {})
        param_type = schema.get("type")
        if param_type == "integer":
            params[name] = "1"
        elif "date" in name:
            params[name] = "2024-01-02"
        else:
            params[name] = "contract-probe"
    return params


def _build_valid_required_headers(method: str, path: str) -> dict[str, str]:
    op = cast("dict[str, Any]", _RAW_OPENAPI["paths"][path][method.lower()])
    headers: dict[str, str] = {"X-Ditto-API-Contract-Version": "v1"}
    for param in op.get("parameters", ()):
        if param.get("in") == "header" and param.get("required"):
            headers[str(param["name"])] = "contract-conformance-key-1"
    return headers


_ALL_GET_OPERATIONS = _collect_operations_by_method(("get",))
_ALL_MUTATION_OPERATIONS = _collect_operations_by_method(("post", "put", "patch"))
_ALL_WRITE_AND_DELETE_OPERATIONS = _collect_operations_by_method(
    ("post", "put", "patch", "delete")
)
_BODY_MUTATION_OPERATIONS = [
    (method, path)
    for method, path in _ALL_MUTATION_OPERATIONS
    if _has_request_body(method, path)
]

_INVALID_JSON_BODY_STRATEGY = st.one_of(
    st.lists(st.integers(min_value=-10, max_value=10), max_size=3),
    st.text(alphabet=string.ascii_letters + string.digits, min_size=1, max_size=12),
    st.integers(min_value=-100, max_value=100),
    st.booleans(),
)
_INVALID_CONTRACT_VERSION_STRATEGY = st.text(
    alphabet=string.ascii_lowercase + string.digits + "-_.",
    min_size=1,
    max_size=12,
).filter(lambda value: value != "v1")

_SEEDED_HAPPY_GET_CASES: list[tuple[str, dict[str, str], dict[str, str]]] = [
    ("/", {}, {}),
    ("/healthz", {}, {}),
    ("/readyz", {}, {}),
    ("/api/v1/status", {}, {}),
    ("/api/v1/datasets/coverage", {}, {}),
    ("/api/v1/system/data-health", {}, {}),
    ("/api/v1/backtests/recipes", {}, {}),
    ("/api/v1/backtests/runs", {}, {}),
    ("/api/v1/research/factors", {}, {}),
    ("/api/v1/research/factors/presets", {}, {}),
    ("/api/v1/research/factors/schema-dictionary", {}, {}),
    ("/api/v1/research/judgments", {}, {}),
    ("/api/v1/portfolio/reviews", {}, {}),
    ("/api/v1/strategies", {}, {}),
    ("/api/v1/strategies/templates", {}, {}),
    ("/api/v1/strategies/{strategy_id}", {"strategy_id": SEEDED_STRATEGY_ID}, {}),
    (
        "/api/v1/strategies/{strategy_id}/versions",
        {"strategy_id": SEEDED_STRATEGY_ID},
        {},
    ),
    (
        "/api/v1/strategies/{strategy_id}/versions/{version}",
        {"strategy_id": SEEDED_STRATEGY_ID, "version": "1"},
        {},
    ),
    ("/api/v1/universes", {}, {}),
    ("/api/v1/universes/{universe_id}", {"universe_id": SEEDED_UNIVERSE_ID}, {}),
    (
        "/api/v1/universes/{universe_id}/members",
        {"universe_id": SEEDED_UNIVERSE_ID},
        {},
    ),
    ("/api/v1/metadata/instruments", {}, {}),
    ("/api/v1/metadata/instruments/summary", {}, {}),
    (
        "/api/v1/metadata/instruments/{instrument_id}",
        {"instrument_id": str(SEEDED_ETF_ID)},
        {},
    ),
    (
        "/api/v1/metadata/instruments/{instrument_id}/risk-profile",
        {"instrument_id": str(SEEDED_STOCK_ID)},
        {"as_of_date": "2024-01-15", "phase": "POST_CLOSE"},
    ),
    (
        "/api/v1/today/summary",
        {},
        {"as_of_date": "2024-01-15", "phase": "POST_CLOSE"},
    ),
]


@pytest.fixture(scope="module")
def seeded_contract_env(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[SeededContractEnv]:
    """Provision one isolated read-only seeded ASGI app for the module."""
    root = tmp_path_factory.mktemp("openapi-conformance")
    yield from open_seeded_contract_env(root)


def test_conformance_covers_every_openapi_operation() -> None:
    """Fail closed if any GET/POST/PUT/PATCH/DELETE route drops out of coverage."""
    schemathesis_get_ops: set[tuple[str, str]] = set()
    for res in _GET_SCHEMA.get_all_operations():
        assert isinstance(res, Ok), f"Failed to load OpenAPI operation: {res}"
        op = res.ok()
        schemathesis_get_ops.add((op.method.upper(), op.path))
    assert schemathesis_get_ops == set(_ALL_GET_OPERATIONS)
    assert len(schemathesis_get_ops) > 100

    all_openapi_ops = {
        (method.upper(), path)
        for path, item in cast(
            "dict[str, dict[str, Any]]", _RAW_OPENAPI["paths"]
        ).items()
        for method in ("get", "post", "put", "patch", "delete")
        if isinstance(item.get(method), dict)
    }
    covered_ops = schemathesis_get_ops | set(_ALL_WRITE_AND_DELETE_OPERATIONS)
    assert covered_ops == all_openapi_ops


@_GET_SCHEMA.parametrize()
@settings(
    max_examples=8,
    deadline=None,
    suppress_health_check=[
        HealthCheck.too_slow,
        HealthCheck.filter_too_much,
        HealthCheck.function_scoped_fixture,
    ],
)
def test_all_get_endpoints_conform_to_openapi(
    case: Case,
    seeded_contract_env: SeededContractEnv,
) -> None:
    """Every GET route must return documented, schema-valid, non-5xx responses."""
    case.call_and_validate(
        session=seeded_contract_env.client,
        base_url="http://testserver",
        checks=_CONFORMANCE_CHECKS,
    )


@pytest.mark.parametrize(
    ("path", "path_params", "query_params"),
    _SEEDED_HAPPY_GET_CASES,
    ids=[case[0] for case in _SEEDED_HAPPY_GET_CASES],
)
def test_seeded_get_endpoints_return_schema_valid_200(
    path: str,
    path_params: dict[str, str],
    query_params: dict[str, str],
    seeded_contract_env: SeededContractEnv,
) -> None:
    """Seeded domain GET routes must return 200 OK matching their OpenAPI schema."""
    operation = _OPENAPI_SCHEMA[path]["GET"]
    case = operation.Case(
        path_parameters=path_params or None,
        query=query_params or None,
        headers={"X-Ditto-API-Contract-Version": "v1"},
    )
    response = case.call_and_validate(
        session=seeded_contract_env.client,
        base_url="http://testserver",
        checks=_CONFORMANCE_CHECKS,
    )
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    _BODY_MUTATION_OPERATIONS,
    ids=[f"{method} {path}" for method, path in _BODY_MUTATION_OPERATIONS],
)
@settings(
    max_examples=5,
    deadline=None,
    suppress_health_check=[
        HealthCheck.too_slow,
        HealthCheck.function_scoped_fixture,
    ],
)
@given(invalid_body=_INVALID_JSON_BODY_STRATEGY)
def test_mutation_routes_reject_invalid_request_body_with_422(
    method: str,
    path: str,
    invalid_body: list[Any] | str | int | bool,
    seeded_contract_env: SeededContractEnv,
) -> None:
    """Every POST/PUT/PATCH body route must fail closed with 422 before side effects."""
    operation = _OPENAPI_SCHEMA[path][method]
    case = operation.Case(
        path_parameters=_build_safe_path_params(method, path) or None,
        headers=_build_valid_required_headers(method, path),
        body=invalid_body,
        media_type="application/json",
    )
    response = case.call_and_validate(
        session=seeded_contract_env.client,
        base_url="http://testserver",
        checks=_CONFORMANCE_CHECKS,
    )
    assert_v1_validation_error_envelope(response)


@pytest.mark.parametrize(
    ("method", "path"),
    [op for op in _BODY_MUTATION_OPERATIONS if _has_required_body_fields(*op)],
    ids=[
        f"{method} {path}"
        for method, path in _BODY_MUTATION_OPERATIONS
        if _has_required_body_fields(method, path)
    ],
)
def test_mutation_routes_reject_empty_object_when_fields_required(
    method: str,
    path: str,
    seeded_contract_env: SeededContractEnv,
) -> None:
    """Mutation routes with required fields must reject ``{}`` with 422."""
    operation = _OPENAPI_SCHEMA[path][method]
    case = operation.Case(
        path_parameters=_build_safe_path_params(method, path) or None,
        headers=_build_valid_required_headers(method, path),
        body={},
        media_type="application/json",
    )
    response = case.call_and_validate(
        session=seeded_contract_env.client,
        base_url="http://testserver",
        checks=_CONFORMANCE_CHECKS,
    )
    assert_v1_validation_error_envelope(response)


@pytest.mark.parametrize(
    ("method", "path"),
    _ALL_WRITE_AND_DELETE_OPERATIONS,
    ids=[f"{method} {path}" for method, path in _ALL_WRITE_AND_DELETE_OPERATIONS],
)
@settings(
    max_examples=3,
    deadline=None,
    suppress_health_check=[
        HealthCheck.too_slow,
        HealthCheck.function_scoped_fixture,
    ],
)
@given(bad_version=_INVALID_CONTRACT_VERSION_STRATEGY)
def test_all_write_routes_reject_invalid_contract_header_with_422(
    method: str,
    path: str,
    bad_version: str,
    seeded_contract_env: SeededContractEnv,
) -> None:
    """Every write/delete route (incl. bodyless actions) rejects bad contract header."""
    operation = _OPENAPI_SCHEMA[path][method]
    headers = _build_valid_required_headers(method, path)
    headers["X-Ditto-API-Contract-Version"] = bad_version
    case_kwargs: dict[str, Any] = {
        "path_parameters": _build_safe_path_params(method, path) or None,
        "headers": headers,
    }
    if _has_request_body(method, path):
        case_kwargs["body"] = {}
        case_kwargs["media_type"] = "application/json"
    case = operation.Case(**case_kwargs)
    response = case.call_and_validate(
        session=seeded_contract_env.client,
        base_url="http://testserver",
        checks=_CONFORMANCE_CHECKS,
    )
    assert_v1_validation_error_envelope(response)


def test_seeded_fixture_has_zero_side_effect_mutations(
    seeded_contract_env: SeededContractEnv,
) -> None:
    """Read-only GET fuzzing and 422 write probes must insert/delete zero rows."""
    current = seeded_contract_env.snapshot_db_counts()
    baseline = seeded_contract_env.baseline_db_counts
    assert set(current) == set(baseline)
    for db_name, current_tables in current.items():
        base_tables = baseline[db_name]
        for table, count in current_tables.items():
            expected = base_tables.get(table, 0)
            assert count == expected, (
                f"Side-effect row mutation in {db_name}:{table}: "
                f"expected {expected}, got {count}"
            )
        for table, base_count in base_tables.items():
            assert table in current_tables, (
                f"Table {db_name}:{table} (had {base_count} rows) disappeared"
            )
