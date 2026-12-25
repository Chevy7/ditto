"""Shared maturity gate for application query facades."""

from __future__ import annotations

from collections.abc import Iterable

from ditto_data.catalog import DatasetMetadata, default_dataset_metadata

from ditto_application.exceptions import AppQueryError

__all__ = ["assert_query_datasets_allowed", "blocked_catalog_datasets"]

_DEFAULT_ALLOWED_MATURITIES = frozenset({"initial-focus"})


def blocked_catalog_datasets(
    dataset_ids: Iterable[str],
    *,
    allow_experimental_data: bool = False,
) -> tuple[str, ...]:
    """Return dataset maturity labels that are not allowed for production reads."""
    metadata_by_dataset = default_dataset_metadata()
    blocked: list[str] = []
    for dataset_id in dataset_ids:
        metadata: DatasetMetadata | None = metadata_by_dataset.get(dataset_id)
        if metadata is None:
            blocked.append(f"{dataset_id}=unknown")
            continue
        if metadata.maturity in _DEFAULT_ALLOWED_MATURITIES:
            continue
        if allow_experimental_data and metadata.maturity == "experimental":
            continue
        blocked.append(f"{dataset_id}={metadata.maturity}")
    return tuple(blocked)


def assert_query_datasets_allowed(
    dataset_ids: Iterable[str],
    *,
    allow_experimental_data: bool,
    context: str,
) -> None:
    """Fail closed when a query path would read non-initial-focus datasets."""
    blocked = blocked_catalog_datasets(
        dataset_ids,
        allow_experimental_data=allow_experimental_data,
    )
    if not blocked:
        return
    joined = ", ".join(blocked)
    msg = (
        f"{context} requires experimental dataset or other non-initial-focus "
        f"dataset maturity: {joined}. Set allow_experimental_data=True only "
        f"for explicit research use."
    )
    raise AppQueryError(msg)
