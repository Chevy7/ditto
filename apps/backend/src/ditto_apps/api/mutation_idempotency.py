"""HTTP boundary for required mutation idempotency keys."""

from __future__ import annotations

from typing import Annotated

from ditto_application.runtime.mutation_idempotency import (
    MutationIdempotency,
    build_mutation_idempotency,
)
from fastapi import Header

IdempotencyKeyHeader = Annotated[str, Header(alias="Idempotency-Key")]


def mutation_idempotency(
    *,
    operation_id: str,
    resource_id: str,
    raw_key: str,
    request_payload: object,
) -> MutationIdempotency:
    """Canonicalize the transport key exactly once and discard its raw value."""
    return build_mutation_idempotency(
        operation_id=operation_id,
        resource_id=resource_id,
        raw_key=raw_key,
        request_payload=request_payload,
    )


__all__ = [
    "IdempotencyKeyHeader",
    "mutation_idempotency",
]
