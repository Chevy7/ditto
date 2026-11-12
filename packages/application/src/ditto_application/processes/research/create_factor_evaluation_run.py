"""Explicitly evaluate one factor and save the complete run artifact."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ditto_features.evaluation.metrics import ic_summary
from ditto_features.evaluation.r3_diagnostics_identity import (
    R3FactorDiagnosticsProvenance,
)
from ditto_features.evaluation.run_records import (
    FactorEvaluationRunRecord,
)
from ditto_features.storage.sqlite.evaluation_run_store import (
    EvaluationRunIntegrityError,
    SQLiteFactorEvaluationRunStore,
)

from ditto_application.exceptions import AppCommandError
from ditto_application.mutation_idempotency import MutationIdempotency
from ditto_application.queries.evaluation import (
    EvaluationOptions,
    FactorEvaluationFacade,
)

__all__ = [
    "CreateFactorEvaluationRun",
    "CreateFactorEvaluationRunRequest",
]


@dataclass(frozen=True, slots=True)
class CreateFactorEvaluationRunRequest:
    """Exact user request: sample/label/time identity plus evaluation options."""

    factor_id: str
    version: int | None = None
    start: str | None = None
    end: str | None = None
    holding_period: int = 5
    n_quantiles: int = 5
    rolling_ir_window: int = 20
    asset_class: str = "etf"
    adj: str = "none"
    dataset_id: str = ""
    catalog_snapshot_id: str = ""
    universe: str = ""
    cost_bps: float = 0.0
    idempotency: MutationIdempotency | None = None


class CreateFactorEvaluationRun:
    """
    Run the real evaluation once and persist an honest run artifact.

    Evaluation happens over the already-materialized derived frame via the
    production facade; failures (missing materialized input, refused reads,
    empty windows) propagate before anything is written, so a completed run
    always carries its full series. Content addressing plus the optional
    idempotency fence make duplicate submissions converge on one run.
    """

    def __init__(
        self,
        *,
        facade: FactorEvaluationFacade,
        store: SQLiteFactorEvaluationRunStore,
        clock: Callable[[], datetime],
    ) -> None:
        self._facade = facade
        self._store = store
        self._clock = clock

    def create(
        self, request: CreateFactorEvaluationRunRequest
    ) -> FactorEvaluationRunRecord:
        """Evaluate, freeze, and append one run; replays return the stored run."""
        factor_id = _text(request.factor_id, field_name="factor_id")
        if request.idempotency is not None:
            replayed = self._replay(request.idempotency)
            if replayed is not None:
                return replayed
        series = self._facade.evaluate_series(
            factor_id,
            request.version,
            options=EvaluationOptions(
                start=request.start,
                end=request.end,
                holding_period=request.holding_period,
                n_quantiles=request.n_quantiles,
                asset_class=request.asset_class,
                adj=request.adj,
                dataset_id=request.dataset_id,
                catalog_snapshot_id=request.catalog_snapshot_id,
                universe=request.universe,
                cost_bps=request.cost_bps,
            ),
            rolling_ir_window=request.rolling_ir_window,
        )
        if series.n_dates < 1:
            raise AppCommandError(
                "评估窗口内没有可保存的评价序列: "
                + f"factor_id={factor_id} window={request.start or 'earliest'}"
                + f"..{request.end or 'latest'}",
                details={
                    "code": "EVALUATION_WINDOW_EMPTY",
                    "reason": "evaluation_window_empty",
                    "factor_id": factor_id,
                },
            )
        try:
            provenance = R3FactorDiagnosticsProvenance(
                factor_id=factor_id,
                factor_version=series.factor_version,
                evaluation_period=series.period,
                dataset_id=request.dataset_id,
                catalog_snapshot_id=request.catalog_snapshot_id,
                universe=request.universe,
                cost_bps=request.cost_bps,
            )
            record = FactorEvaluationRunRecord.from_series(
                series,
                provenance=provenance,
                asset_class=request.asset_class,
                adj=request.adj,
                rolling_ir_window=request.rolling_ir_window,
                ic_summary_value=ic_summary(series.ic),
                created_at=self._clock(),
            )
        except ValueError as exc:
            raise AppCommandError(
                f"评价运行身份不完整: {exc}",
                details={
                    "code": "EVALUATION_IDENTITY_INVALID",
                    "reason": "evaluation_identity_invalid",
                    "factor_id": factor_id,
                },
            ) from exc
        try:
            return self._store.save(
                record,
                fence=(
                    None
                    if request.idempotency is None
                    else (
                        request.idempotency.operation_id,
                        request.idempotency.key_hash,
                        request.idempotency.request_hash,
                    )
                ),
            )
        except EvaluationRunIntegrityError as exc:
            if request.idempotency is not None:
                fence = self._store.find_fence(
                    request.idempotency.operation_id,
                    request.idempotency.key_hash,
                )
                if (
                    fence is not None
                    and fence.request_hash != request.idempotency.request_hash
                ):
                    raise AppCommandError(
                        "Idempotency-Key was reused with a different request",
                        details={
                            "code": "IDEMPOTENCY_KEY_REUSED",
                            "reason": "idempotency_key_request_hash_mismatch",
                            "factor_id": factor_id,
                        },
                    ) from exc
            raise AppCommandError(
                f"评价运行工件写入被拒绝: {exc}",
                details={
                    "code": "EVALUATION_RUN_INTEGRITY_REFUSED",
                    "reason": "evaluation_run_integrity_refused",
                    "factor_id": factor_id,
                },
            ) from exc

    def _replay(
        self,
        idempotency: MutationIdempotency,
    ) -> FactorEvaluationRunRecord | None:
        """Return the run a completed key already owns; reject key reuse."""
        fence = self._store.find_fence(idempotency.operation_id, idempotency.key_hash)
        if fence is None:
            return None
        if fence.request_hash != idempotency.request_hash:
            raise AppCommandError(
                "Idempotency-Key was reused with a different request",
                details={
                    "code": "IDEMPOTENCY_KEY_REUSED",
                    "reason": "idempotency_key_request_hash_mismatch",
                },
            )
        stored = self._store.get(fence.run_id)
        if stored is None:
            raise AppCommandError(
                "评价运行幂等回执指向不存在的运行工件",
                details={
                    "code": "EVALUATION_RUN_INTEGRITY_REFUSED",
                    "reason": "idempotency_fence_run_missing",
                    "run_id": fence.run_id,
                },
            )
        return stored


def _text(value: str, *, field_name: str) -> str:
    if not value or value != value.strip():
        raise AppCommandError(f"{field_name} must be a non-empty unpadded text")
    return value
