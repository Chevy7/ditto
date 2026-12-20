"""Permanent static & runtime contract gate for local-219 API standards.

Locks in the Phase G3 invariants against regression:
1. Orthogonal version-free URL resource tree (zero legacy prefixes or ``:`` verbs).
2. Google AIP-140 dimensional suffixes (only ``progress_pct`` may end with ``_pct``),
   canonical identity fields (no ``ts_code``, ``standard_ticker``, or
   ``instrument_code``), and clean DTO names (no ``V2``/``V3``, ``*Body``,
   ``APIResponse_tuple_*``, or one-off ``Delete*Response`` wrappers).
3. Unified ``QueryClock(as_of_date, phase)`` input contract (zero ``asof``, ``as_of``,
   ``knowledge_cutoff``, ``publication_cutoff`` inputs) and HTTP ``Idempotency-Key``
   header (zero ``idempotency_key`` fields in request bodies).
4. Exact 9 orthogonal public tags, single-tag operations with ``<tag>_*`` operationId,
   unified ``DeleteReceipt`` on all ``DELETE`` routes, and ``X-Request-ID`` /
   ``X-Trace-ID`` headers declared on every response.
5. Runtime RFC 9457-compatible ``422`` validation errors with RFC 6901 JSON pointers,
   ISO-8601 timestamps, trace headers, and ``Retry-After`` on ``429 RateLimitError``.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, cast

from apps.backend.tests.contract._seeded_app import load_canonical_openapi
from ditto_apps.errors import RateLimitError
from ditto_apps.openapi_contract import create_openapi_app
from fastapi.testclient import TestClient

_HTTP_METHODS = ("get", "post", "put", "patch", "delete")

_EXPECTED_PUBLIC_TAGS = frozenset(
    {
        "today",
        "markets",
        "instruments",
        "research",
        "strategies",
        "strategy-portfolios",
        "backtests",
        "portfolio",
        "system",
    }
)

_FORBIDDEN_PATH_SUBSTRINGS = (
    "/v2/",
    "/v3/",
    "/portfolio/review/",
    "/portfolio/scenario-previews",
    "/portfolio/manual-accounts",
    "/signals/veto-preview",
    "/system/intraday-cache",
    "/technical-analysis/",
    ":",
)

_FORBIDDEN_PATH_PREFIXES = (
    "/api/v1/market/",
    "/api/v1/manual/",
    "/api/v1/paper/",
    "/api/v1/metadata/",
    "/api/v1/capital/",
    "/api/v1/fundamental/",
    "/api/v1/macro/",
    "/api/v1/ingestion/",
    "/api/v1/universes",
)

_FORBIDDEN_IDENTITY_FIELDS = frozenset(
    {"ts_code", "standard_ticker", "instrument_code", "symbol_or_id"}
)
_FORBIDDEN_LEGACY_PIT_INPUTS = frozenset(
    {"asof", "as_of", "knowledge_cutoff", "publication_cutoff"}
)
_ALLOWED_PCT_FIELDS = frozenset({"progress_pct"})
_VERSION_TOKEN_RE = re.compile(r"(?:V2|V3)(?=[A-Z0-9_]|$)")


def _load_schema() -> dict[str, Any]:
    return load_canonical_openapi()


def _collect_request_schema_names(schema: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    paths = cast("dict[str, dict[str, Any]]", schema["paths"])
    for path_item in paths.values():
        for method in _HTTP_METHODS:
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            rb = op.get("requestBody")
            if not isinstance(rb, dict):
                continue
            ref = (
                rb.get("content", {})
                .get("application/json", {})
                .get("schema", {})
                .get("$ref")
            )
            if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
                names.add(ref.rsplit("/", 1)[-1])
    return names


def test_openapi_paths_are_orthogonal_and_version_free() -> None:
    """Every OpenAPI path must belong to the orthogonal G3 resource tree."""
    schema = _load_schema()
    paths = cast("dict[str, dict[str, Any]]", schema["paths"])

    assert "/" not in paths, "Root SPA route GET / must not appear in OpenAPI"
    assert "/api/v1/status" not in paths, "Use /api/v1/system/status"
    assert "/api/v1/system/status" in paths

    violations: list[str] = []
    for path in sorted(paths):
        for forbidden in _FORBIDDEN_PATH_SUBSTRINGS:
            if forbidden in path:
                violations.append(f"{path} contains forbidden segment {forbidden!r}")
        for forbidden_prefix in _FORBIDDEN_PATH_PREFIXES:
            if path.startswith(forbidden_prefix):
                violations.append(
                    f"{path} uses forbidden legacy prefix {forbidden_prefix!r}"
                )

    assert not violations, "\n".join(violations)


def test_openapi_schema_names_and_aip140_fields() -> None:
    """Enforce AIP-140 dimensional suffixes, canonical identities, and DTO naming."""
    schema = _load_schema()
    schemas = cast("dict[str, dict[str, Any]]", schema["components"]["schemas"])

    bad_schema_names: list[str] = []
    bad_pct_fields: list[str] = []
    bad_identity_fields: list[str] = []

    for name, definition in sorted(schemas.items()):
        if _VERSION_TOKEN_RE.search(name):
            bad_schema_names.append(f"{name}: contains V2/V3")
        if name.endswith("Body"):
            bad_schema_names.append(f"{name}: ends with Body (use Request)")
        if "APIResponse_tuple_" in name:
            bad_schema_names.append(f"{name}: tuple container (use list)")
        if name.startswith("Delete") and name.endswith("Response"):
            bad_schema_names.append(f"{name}: use DeleteReceipt")

        props = definition.get("properties")
        if not isinstance(props, dict):
            continue
        for field_name in sorted(props):
            if field_name.endswith("_pct") and field_name not in _ALLOWED_PCT_FIELDS:
                bad_pct_fields.append(f"{name}.{field_name}")
            if field_name in _FORBIDDEN_IDENTITY_FIELDS:
                bad_identity_fields.append(f"{name}.{field_name}")

    assert not bad_schema_names, "Non-compliant schema names:\n" + "\n".join(
        bad_schema_names
    )
    assert not bad_pct_fields, (
        "Non-progress *_pct fields violate AIP-140:\n" + "\n".join(bad_pct_fields)
    )
    assert not bad_identity_fields, (
        "Legacy identity fields leaked into OpenAPI:\n" + "\n".join(bad_identity_fields)
    )


def test_openapi_inputs_use_query_clock_and_idempotency_key_header() -> None:
    """Query/body inputs must use QueryClock(as_of_date, phase) and Idempotency-Key."""
    schema = _load_schema()
    paths = cast("dict[str, dict[str, Any]]", schema["paths"])
    schemas = cast("dict[str, dict[str, Any]]", schema["components"]["schemas"])

    bad_query_params: list[str] = []
    for path, path_item in sorted(paths.items()):
        for method in _HTTP_METHODS:
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            for param in op.get("parameters", ()):
                pname = str(param.get("name", ""))
                if pname in _FORBIDDEN_LEGACY_PIT_INPUTS:
                    bad_query_params.append(f"{method.upper()} {path} param={pname}")

    bad_body_fields: list[str] = []
    for req_name in sorted(_collect_request_schema_names(schema)):
        props = schemas.get(req_name, {}).get("properties", {})
        if not isinstance(props, dict):
            continue
        for field_name in sorted(props):
            if field_name == "idempotency_key":
                bad_body_fields.append(
                    f"{req_name}.idempotency_key (must be Idempotency-Key header)"
                )
            if field_name in _FORBIDDEN_LEGACY_PIT_INPUTS:
                bad_body_fields.append(
                    f"{req_name}.{field_name} (must use as_of_date + phase)"
                )

    assert not bad_query_params, "\n".join(bad_query_params)
    assert not bad_body_fields, "\n".join(bad_body_fields)


def test_openapi_tags_operation_ids_deletes_and_trace_headers() -> None:
    """Enforce exact 9 public tags, <tag>_* opIds, DeleteReceipt, and trace headers."""
    schema = _load_schema()
    paths = cast("dict[str, dict[str, Any]]", schema["paths"])

    observed_tags: set[str] = set()
    bad_ops: list[str] = []
    bad_deletes: list[str] = []
    missing_headers: list[str] = []

    for path, path_item in sorted(paths.items()):
        for method in _HTTP_METHODS:
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            tags = op.get("tags") or []
            if len(tags) != 1 or tags[0] not in _EXPECTED_PUBLIC_TAGS:
                bad_ops.append(f"{method.upper()} {path}: invalid tags={tags!r}")
                continue
            tag = str(tags[0])
            observed_tags.add(tag)
            expected_prefix = f"{tag.replace('-', '_')}_"
            op_id = str(op.get("operationId", ""))
            if not op_id.startswith(expected_prefix):
                bad_ops.append(
                    f"{method.upper()} {path}: opId={op_id!r} "
                    f"must start with {expected_prefix!r}"
                )

            responses = cast("dict[str, dict[str, Any]]", op.get("responses", {}))
            if method == "delete":
                ok_ref = (
                    responses.get("200", {})
                    .get("content", {})
                    .get("application/json", {})
                    .get("schema", {})
                    .get("$ref")
                )
                if ok_ref != "#/components/schemas/APIResponse_DeleteReceipt_":
                    bad_deletes.append(f"DELETE {path}: 200 schema={ok_ref!r}")

            for status_code, resp in responses.items():
                headers = resp.get("headers") or {}
                if "X-Request-ID" not in headers or "X-Trace-ID" not in headers:
                    missing_headers.append(
                        f"{method.upper()} {path} [{status_code}] missing trace headers"
                    )

    assert observed_tags == _EXPECTED_PUBLIC_TAGS
    assert not bad_ops, "\n".join(bad_ops)
    assert not bad_deletes, "\n".join(bad_deletes)
    assert not missing_headers, "\n".join(missing_headers[:20])


def test_runtime_rfc9457_422_and_rate_limit_retry_after() -> None:
    """Live ASGI verification of RFC 9457 422 errors, trace headers, and Retry-After."""
    app = create_openapi_app()

    @app.get("/_test/rate-limit-probe", include_in_schema=False)
    async def _rate_limit_probe() -> None:
        raise RateLimitError(retry_after=17)

    client = TestClient(app, raise_server_exceptions=False)

    resp_422 = client.get(
        "/api/v1/markets/universes/demo/members",
        params={"phase": "INVALID_PHASE"},
        headers={"X-Ditto-API-Contract-Version": "v1"},
    )
    assert resp_422.status_code == 422
    payload = resp_422.json()
    assert payload["success"] is False
    assert payload["error_code"] == "VALIDATION_ERROR"
    assert isinstance(payload["errors"], list)
    assert len(payload["errors"]) >= 1
    first = payload["errors"][0]
    assert first["pointer"] == "query.phase"
    assert first["code"]
    assert first["detail"]
    datetime.fromisoformat(payload["timestamp"])
    assert resp_422.headers.get("X-Request-ID")
    assert resp_422.headers.get("X-Trace-ID")

    resp_422_body = client.post(
        "/api/v1/portfolio/accounts",
        json={"account_id": "", "name": "Demo", "opened_at": "bad-ts"},
        headers={"X-Ditto-API-Contract-Version": "v1"},
    )
    assert resp_422_body.status_code == 422
    body_errors = resp_422_body.json()["errors"]
    assert any(err["pointer"].startswith("#/") for err in body_errors)

    resp_429 = client.get("/_test/rate-limit-probe")
    assert resp_429.status_code == 429
    assert resp_429.headers.get("Retry-After") == "17"
    assert resp_429.json()["error_code"] == "RATE_LIMIT_ERROR"
    assert resp_429.headers.get("X-Request-ID")
    assert resp_429.headers.get("X-Trace-ID")
