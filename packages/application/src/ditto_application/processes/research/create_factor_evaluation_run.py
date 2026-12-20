"""Explicitly evaluate one factor and save the complete run artifact."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime

from ditto_data.services.lake_market import LakeMarketReader
from ditto_features.errors import EvaluationRunIntegrityError
from ditto_features.evaluation.metrics import ic_summary
from ditto_features.evaluation.r3_diagnostics_identity import (
    R3FactorDiagnosticsProvenance,
)
from ditto_features.evaluation.run_records import (
    FactorEvaluationRunRecord,
)
from ditto_features.evaluation.run_store_port import FactorEvaluationRunStorePort
from ditto_features.evaluation.series import FactorEvaluationSeries

from ditto_application.exceptions import AppCommandError
from ditto_application.queries.evaluation import (
    EvaluationOptions,
    FactorEvaluationFacade,
    validate_evaluation_input,
)
from ditto_application.runtime.mutation_idempotency import MutationIdempotency

__all__ = [
    "DEFAULT_DIAGNOSTIC_ADJUSTMENT",
    "CreateFactorEvaluationRun",
    "CreateFactorEvaluationRunRequest",
]

DEFAULT_DIAGNOSTIC_ADJUSTMENT = "hfq"


@dataclass(frozen=True, slots=True)
class CreateFactorEvaluationRunRequest:
    """Evaluation options plus optional annotations for the saved run."""

    factor_id: str
    version: int | None = None
    start: str | None = None
    end: str | None = None
    holding_period: int = 5
    n_quantiles: int = 5
    rolling_ir_window: int = 20
    asset_class: str | None = None
    adj: str = DEFAULT_DIAGNOSTIC_ADJUSTMENT
    dataset_id: str = ""
    catalog_snapshot_id: str = ""
    universe: str = ""
    cost_bps: float = 0.0
    idempotency: MutationIdempotency | None = None
    corrects_run_id: str | None = None
    legacy_omitted_adj_hash: str | None = None


class CreateFactorEvaluationRun:
    """
    Run the real evaluation once and persist an honest run artifact.

    Evaluation happens over the already-materialized derived frame via the
    production facade; failures (missing materialized input, refused reads,
    empty windows) propagate before anything is written, so a completed run
    always carries its full series. Content addressing plus the optional
    idempotency fence make duplicate submissions converge on one run.

    A declared correction is checked against the real inputs of the run it
    names: after the new run is evaluated, before anything is written. Two
    reports that compete for one evidence read (``evidence_key``) may differ
    only in the grouping method; the same report on another data version may
    record where it came from. Any other link is refused.
    """

    def __init__(
        self,
        *,
        facade: FactorEvaluationFacade,
        store: FactorEvaluationRunStorePort,
        clock: Callable[[], datetime],
        lake_market: LakeMarketReader,
    ) -> None:
        self._facade = facade
        self._store = store
        self._clock = clock
        self._lake_market = lake_market

    def create(
        self, request: CreateFactorEvaluationRunRequest
    ) -> FactorEvaluationRunRecord:
        """Evaluate, freeze, and append one run; replays return the stored run."""
        factor_id = _text(request.factor_id, field_name="factor_id")
        if request.idempotency is not None:
            replayed = self._replay(
                request.idempotency, request.legacy_omitted_adj_hash
            )
            if replayed is not None:
                return replayed
        target = self._correction_target(factor_id, request.corrects_run_id)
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
            ),
            rolling_ir_window=request.rolling_ir_window,
            saved_diagnostics=True,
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
        _require_aligned_series_axes(series, factor_id=factor_id, request=request)
        sample, input_identity = series.sample, series.input_identity
        identity_error_details = {
            "code": "EVALUATION_IDENTITY_INVALID",
            "reason": "evaluation_identity_invalid",
            "factor_id": factor_id,
        }
        if sample is None or input_identity is None:
            raise AppCommandError(
                "评价运行缺少已验证的样本证据",
                details=identity_error_details,
            )
        try:
            asset_class = sample.asset_class
            provenance = R3FactorDiagnosticsProvenance(
                factor_id=factor_id,
                factor_version=series.factor_version,
                evaluation_period=series.period,
                dataset_id=request.dataset_id or f"{asset_class}_daily",
                catalog_snapshot_id=request.catalog_snapshot_id
                or input_identity.data_version_id,
                universe=request.universe or sample.scope_key,
                cost_bps=request.cost_bps,
            )
            record = FactorEvaluationRunRecord.from_series(
                series,
                provenance=provenance,
                asset_class=asset_class,
                adj=request.adj,
                rolling_ir_window=request.rolling_ir_window,
                ic_summary_value=ic_summary(
                    series.ic,
                    overlap_sessions=request.holding_period - 1
                    if sample.unpriced_label_count is not None
                    else 0,
                ),
                created_at=self._clock(),
            )
            if request.corrects_run_id is not None:
                record = replace(record, corrects_run_id=request.corrects_run_id)
        except ValueError as exc:
            raise AppCommandError(
                f"评价运行身份不完整: {exc}",
                details=identity_error_details,
            ) from exc
        _check_correction(record, target)
        try:
            return self._store.save(
                record,
                validate=lambda: validate_evaluation_input(
                    self._lake_market, record.input_identity
                ),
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
                replayed = self._replay(
                    request.idempotency, request.legacy_omitted_adj_hash
                )
                if replayed is not None:
                    return replayed
            raise AppCommandError(
                f"评价运行工件写入被拒绝: {exc}",
                details={
                    "code": "EVALUATION_RUN_INTEGRITY_REFUSED",
                    "reason": "evaluation_run_integrity_refused",
                    "factor_id": factor_id,
                },
            ) from exc

    def _correction_target(
        self,
        factor_id: str,
        corrects_run_id: str | None,
    ) -> FactorEvaluationRunRecord | None:
        if corrects_run_id is None:
            return None
        target = self._store.get(corrects_run_id)
        if target is None or target.provenance.factor_id != factor_id:
            raise AppCommandError(
                "找不到该因子的原评价运行",
                details={"code": "EVALUATION_CORRECTION_TARGET_INVALID"},
            )
        return target

    def _replay(
        self,
        idempotency: MutationIdempotency,
        legacy_omitted_adj_hash: str | None,
    ) -> FactorEvaluationRunRecord | None:
        """Return the run a completed key already owns; reject key reuse."""
        fence = self._store.find_fence(idempotency.operation_id, idempotency.key_hash)
        if fence is None:
            return None
        legacy = fence.request_hash != idempotency.request_hash
        if legacy and fence.request_hash != legacy_omitted_adj_hash:
            raise _idempotency_key_reused()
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
        if legacy and (
            stored.adj != "none"
            or (
                stored.sample is not None
                and stored.sample.unpriced_label_count is not None
            )
        ):
            raise _idempotency_key_reused()
        validate_evaluation_input(self._lake_market, stored.input_identity)
        return stored


def _check_correction(
    record: FactorEvaluationRunRecord, target: FactorEvaluationRunRecord | None
) -> None:
    """Refuse a link that is neither the same question nor a data-version revision."""
    if target is None:
        return
    if record.same_research_question_as(target) or record.revises_the_data_version_of(
        target
    ):
        return
    raise AppCommandError(
        "原评价与本次评价不是同一研究问题, 也不是同一份报告换了数据版本, "
        + "不能声明为同题更正: 去掉关联后可作为独立研究保存; "
        + f"factor_id={record.provenance.factor_id} "
        + f"corrects_run_id={target.run_id}",
        details={"code": "EVALUATION_CORRECTION_TARGET_INVALID"},
    )


def _idempotency_key_reused() -> AppCommandError:
    return AppCommandError(
        "Idempotency-Key was reused with a different request",
        details={
            "code": "IDEMPOTENCY_KEY_REUSED",
            "reason": "idempotency_key_request_hash_mismatch",
        },
    )


def _text(value: str, *, field_name: str) -> str:
    if not value or value != value.strip():
        raise AppCommandError(f"{field_name} must be a non-empty unpadded text")
    return value


def _require_aligned_series_axes(
    series: FactorEvaluationSeries,
    *,
    factor_id: str,
    request: CreateFactorEvaluationRunRequest,
) -> None:
    """
    退化窗口在构建记录前按空窗口失败（EVALUATION_WINDOW_EMPTY）。

    两种退化形态：前向收益 join 为空 → ic 帧没有交易日轴；分位组缺日期 →
    ls_nav/quantile 轴短于 ic 轴。它们不是样本身份问题，落进记录形状校验
    会被误报为 EVALUATION_IDENTITY_INVALID——这里先按窗口问题给出明确原因，
    记录形状校验保留为最后兜底。
    """
    ic_axis = series.ic.height
    if ic_axis < 1:
        raise AppCommandError(
            "评估窗口内没有成熟的评价序列(前向收益连接为空): "
            + f"factor_id={factor_id} window={request.start or 'earliest'}"
            + f"..{request.end or 'latest'}",
            details={
                "code": "EVALUATION_WINDOW_EMPTY",
                "reason": "evaluation_ic_axis_empty",
                "factor_id": factor_id,
            },
        )
    for name, axis_length in (
        ("rolling_ir", series.rolling_ir.height),
        ("quantile_nav", series.quantile_nav.height),
        ("ls_nav", series.ls_nav.height),
    ):
        if axis_length != ic_axis:
            raise AppCommandError(
                "评价序列轴与 IC 交易日轴不一致, 窗口不足以保存完整序列: "
                + f"factor_id={factor_id} series={name} "
                + f"axis_length={axis_length} ic_axis={ic_axis}",
                details={
                    "code": "EVALUATION_WINDOW_EMPTY",
                    "reason": "evaluation_series_axis_misaligned",
                    "factor_id": factor_id,
                    "series": name,
                },
            )
