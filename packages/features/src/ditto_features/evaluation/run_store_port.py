"""Storage port contract for immutable factor evaluation runs."""

from __future__ import annotations

from collections.abc import Callable, Generator
from typing import NamedTuple, Protocol

from ditto_features.evaluation.run_records import FactorEvaluationRunRecord

__all__ = [
    "EvaluationRunFence",
    "FactorEvaluationRunStorePort",
]


class EvaluationRunFence(NamedTuple):
    """Durable binding of one idempotency key to its first completed run."""

    request_hash: str
    run_id: str


class FactorEvaluationRunStorePort(Protocol):
    """Port for reading and appending immutable factor evaluation run records."""

    def save(
        self,
        record: FactorEvaluationRunRecord,
        *,
        fence: tuple[str, str, str] | None = None,
        validate: Callable[[], None] | None = None,
    ) -> FactorEvaluationRunRecord:
        """Persist an immutable evaluation run record with optional idempotency."""
        ...

    def get(self, run_id: str) -> FactorEvaluationRunRecord | None:
        """Return one evaluation run record by ID, or ``None`` if absent."""
        ...

    def count_for_factor(self, factor_id: str) -> int:
        """Return the number of evaluation runs recorded for ``factor_id``."""
        ...

    def list_for_factor(
        self,
        factor_id: str,
        *,
        limit: int = 20,
    ) -> tuple[FactorEvaluationRunRecord, ...]:
        """Return recent evaluation runs for ``factor_id``."""
        ...

    def iter_diagnostics(
        self,
        *,
        factor_id: str,
        factor_version: int,
        dataset_id: str,
        universe: str,
        data_version_id: str,
        period: tuple[str | None, str | None],
    ) -> Generator[FactorEvaluationRunRecord]:
        """Yield matching evaluation runs for diagnostic inspection."""
        ...

    def find_fence(
        self,
        operation_id: str,
        key_hash: str,
    ) -> EvaluationRunFence | None:
        """Look up an idempotency fence for ``(operation_id, key_hash)``."""
        ...
