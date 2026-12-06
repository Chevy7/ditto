"""Research experiment API DTOs."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from ditto_application.processes.research.create_factor_evaluation_run import (
    DEFAULT_DIAGNOSTIC_ADJUSTMENT,
)
from ditto_platform.foundation.json_types import JsonValue
from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "CandidateExclusionEventResponse",
    "CandidateExclusionPageResponse",
    "CandidateFactorContributionPageResponse",
    "CandidateFactorContributionResponse",
    "CandidateSelectionEventResponse",
    "CandidateSelectionPageResponse",
    "CandidateSelectionReceiptResponse",
    "CandidateSelectionRequest",
    "CreateFactorEvaluationRunBody",
    "ExperimentArtifactResponse",
    "ExperimentCandidateResponse",
    "ExperimentComparisonResponse",
    "ExperimentControlReceiptResponse",
    "ExperimentControlRequest",
    "ExperimentDetailResponse",
    "ExperimentFoldResponse",
    "ExperimentGateResponse",
    "ExperimentLaunchRequest",
    "ExperimentLaunchResponse",
    "ExperimentPlanningModelCandidateRequest",
    "ExperimentPlanningRequest",
    "ExperimentPreflightCheckResponse",
    "ExperimentPreflightResponse",
    "ExperimentRetryFoldRequest",
    "ExperimentReviewPacketResponse",
    "ExperimentSelectionEvidenceResponse",
    "ExperimentSelectionStateResponse",
    "ExperimentSummaryResponse",
    "FactorDescriptorResponse",
    "FactorDiagnosticsResponse",
    "FactorEvaluationRunDetailResponse",
    "FactorEvaluationRunSummaryResponse",
    "FactorEvaluationSeriesResponse",
    "HoldoutEvaluationReceiptResponse",
    "HoldoutEvaluationRequest",
    "ICSummaryResponse",
    "MonthlyIcCell",
    "NodeDescriptorResponse",
    "QuantileNavColumn",
    "ReviewExposureWeightResponse",
    "ReviewGateOutcomeResponse",
    "ReviewSelectionExposureResponse",
    "ReviewSelectionTraceRefResponse",
]


class _StrictPlanningModel(BaseModel):
    """Fail-closed transport base for one canonical planning document node."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        allow_inf_nan=False,
    )


class ExperimentPlanningStrategyRequest(_StrictPlanningModel):
    """Exact strategy-version content identity supplied to planning."""

    strategy_id: str
    version: int
    spec_hash: str
    spec_json: dict[str, JsonValue]


class ExperimentPlanningSnapshotRequest(_StrictPlanningModel):
    """Exact certified research snapshot identity supplied to planning."""

    snapshot_id: str
    manifest_hash: str


class ExperimentPlanningBaselineRequest(_StrictPlanningModel):
    """Typed baseline descriptor envelope for the candidate matrix."""

    descriptor_type: str
    payload: dict[str, JsonValue]
    schema_version: int


class ExperimentPlanningParameterValueRequest(_StrictPlanningModel):
    """One tagged scalar matrix value."""

    type: Literal["bool", "int", "float", "string"]
    value: bool | int | float | str


class ExperimentPlanningParameterAxisRequest(_StrictPlanningModel):
    """One ordered candidate-matrix parameter axis."""

    name: str
    values: list[ExperimentPlanningParameterValueRequest]


class ExperimentPlanningModelCandidateRequest(_StrictPlanningModel):
    """Typed model-candidate descriptor envelope for the candidate matrix."""

    descriptor_type: str
    payload: dict[str, JsonValue]
    schema_version: int


class ExperimentPlanningMatrixRequest(_StrictPlanningModel):
    """Complete candidate matrix preimage."""

    baseline: ExperimentPlanningBaselineRequest
    axes: list[ExperimentPlanningParameterAxisRequest]
    candidate_limit: int
    # Absent on documents written before model candidates existed; the
    # canonical matrix encoding omits the key while the list is empty.
    model_candidates: list[ExperimentPlanningModelCandidateRequest] = Field(
        default_factory=list,
    )


class ExperimentPlanningDatasetRequirementRequest(_StrictPlanningModel):
    """One exact certified dataset binding."""

    dataset_id: str
    expected_snapshot_ids: list[str]
    requires_pit_universe: bool
    certified_from: str | None


class ExperimentPlanningCostModelRequest(_StrictPlanningModel):
    """Deterministic resource-estimation coefficients."""

    bytes_per_run: int
    bytes_per_trading_session: int


class ExperimentPlanningBudgetRequest(_StrictPlanningModel):
    """Pre-registered hard resource ceilings."""

    candidate_limit: int
    fold_run_limit: int
    trading_session_limit: int
    disk_byte_limit: int


class ExperimentPlanningRequest(_StrictPlanningModel):
    """Complete transport-only document passed unchanged to the builder."""

    experiment_id: str
    research_cycle_id: str
    research_cycle_hash: str
    strategy: ExperimentPlanningStrategyRequest
    snapshot: ExperimentPlanningSnapshotRequest
    validation: dict[str, JsonValue]
    matrix: ExperimentPlanningMatrixRequest
    promotion_objective: dict[str, JsonValue]
    dataset_requirements: list[ExperimentPlanningDatasetRequirementRequest]
    cost_model: ExperimentPlanningCostModelRequest
    budget: ExperimentPlanningBudgetRequest
    seed: int
    worker_count: int
    failure_policy: Literal["continue_candidate_failures", "fail_fast"]
    created_at: str


class ExperimentLaunchRequest(ExperimentPlanningRequest):
    """Canonical planning document plus the operator-confirmed plan identity."""

    confirmed_plan_hash: str


def canonical_planning_document(
    request: ExperimentPlanningRequest | ExperimentLaunchRequest,
) -> dict[str, JsonValue]:
    """
    Dump one strict planning document into its canonical transport shape.

    The canonical matrix omits ``model_candidates`` while the list is empty
    (matching the planning codec), so an explicitly-sent empty list and an
    absent key decode to the same canonical planning document.
    """
    exclude = (
        {"confirmed_plan_hash"} if type(request) is ExperimentLaunchRequest else None
    )
    document = request.model_dump(mode="python", exclude=exclude)
    matrix = document.get("matrix")
    if isinstance(matrix, dict) and matrix.get("model_candidates") == []:
        del matrix["model_candidates"]
    return document


class ExperimentPreflightCheckResponse(BaseModel):
    """Transport view of one deterministic planning gate result."""

    model_config = ConfigDict(frozen=True)

    rule_id: str
    outcome: str
    code: str | None
    reason: str | None
    remediation: str | None
    observed: dict[str, JsonValue]
    policy: dict[str, JsonValue]


class ExperimentPreflightResponse(BaseModel):
    """Complete operator confirmation surface returned by read-only preflight."""

    model_config = ConfigDict(frozen=True)

    status: str
    plan_hash: str | None
    checks: list[ExperimentPreflightCheckResponse]
    candidate_count: int
    planned_fold_count: int
    budget_run_count: int
    estimated_trading_sessions: int
    estimated_disk_bytes: int
    eligible_month_count: int
    isolation_width_sessions: int


class ExperimentLaunchResponse(BaseModel):
    """Durable server truth returned after launch or exact replay."""

    model_config = ConfigDict(frozen=True)

    experiment_id: str
    status: str
    queue_ordinal: int
    revision: int
    candidate_count: int
    fold_count: int
    plan_hash: str


class ExperimentCandidateResponse(BaseModel):
    """API view of one immutable experiment candidate."""

    model_config = ConfigDict(frozen=True)

    candidate_id: str
    ordinal: int
    is_baseline: bool
    parameters: dict[str, JsonValue]


class ExperimentFoldResponse(BaseModel):
    """API view of one persisted fold specification and projection."""

    model_config = ConfigDict(frozen=True)

    candidate_id: str
    fold_id: str
    ordinal: int
    role: str
    status: str
    train_start: date | None
    train_end: date | None
    test_start: date
    test_end: date
    purge_sessions: int
    embargo_sessions: int
    claim_owner_token: str | None
    revision: int
    updated_at: datetime


class ExperimentSelectionStateResponse(BaseModel):
    """Persisted preselection and optional one-shot holdout consumption truth."""

    model_config = ConfigDict(frozen=True)

    selection_id: str
    experiment_id: str
    candidate_id: str
    comparison_payload_hash: str
    candidate_evidence_artifact_id: str
    candidate_evidence_content_hash: str
    selection_evidence_content_hash: str
    revision: int
    event_id: str
    occurred_at: datetime
    holdout_claim_id: str | None


class ExperimentDetailResponse(BaseModel):
    """API view of one durable experiment's current server truth."""

    model_config = ConfigDict(frozen=True)

    experiment_id: str
    research_cycle_id: str
    research_cycle_hash: str
    strategy_version: str
    strategy_spec_hash: str
    snapshot_id: str
    status: str
    desired_state: str
    stage: str
    failure_code: str | None
    queue_ordinal: int | None
    revision: int
    created_at: datetime
    updated_at: datetime
    seed: int
    worker_count: int
    failure_policy: str
    candidate_limit: int
    fold_run_limit: int
    fold_protocol_id: str
    fold_protocol_version: int
    fold_protocol_hash: str
    candidate_count: int
    fold_count: int
    candidates: list[ExperimentCandidateResponse]
    folds: list[ExperimentFoldResponse]
    selection_state: ExperimentSelectionStateResponse | None


class ExperimentGateResponse(BaseModel):
    """API view of one append-only gate evaluation."""

    model_config = ConfigDict(frozen=True)

    evaluation_id: str
    experiment_id: str
    candidate_id: str | None
    fold_id: str | None
    attempt_id: str | None
    rule_id: str
    policy_version: str
    layer: str
    outcome: str
    observed: JsonValue
    policy: JsonValue
    artifact_id: str | None
    payload_hash: str
    evaluated_at: datetime


class ExperimentArtifactResponse(BaseModel):
    """API view of one immutable indexed experiment artifact."""

    model_config = ConfigDict(frozen=True)

    artifact_id: str
    experiment_id: str
    candidate_id: str | None
    fold_id: str | None
    attempt_id: str | None
    artifact_kind: str
    relative_path: str
    content_hash: str
    schema_hash: str
    row_count: int
    byte_size: int
    reproduction_fingerprint: str
    manifest: JsonValue
    is_pinned: bool
    pinned_at: datetime | None
    created_at: datetime
    revision: int


class ExperimentSelectionEvidenceResponse(BaseModel):
    """API view of one experiment's verified selection-evidence ledger."""

    model_config = ConfigDict(frozen=True)

    artifact_id: str
    experiment_id: str
    content_hash: str
    byte_size: int
    is_pinned: bool
    created_at: datetime
    payload: JsonValue


class ExperimentComparisonResponse(BaseModel):
    """API view of one experiment's candidate comparison projection."""

    model_config = ConfigDict(frozen=True)

    experiment_id: str
    payload_hash: str
    revision: int
    payload: JsonValue


class ReviewGateOutcomeResponse(BaseModel):
    """API view of one gate rule's identity and outcome in a review packet."""

    model_config = ConfigDict(frozen=True)

    rule_id: str
    layer: str
    outcome: str


class ReviewSelectionTraceRefResponse(BaseModel):
    """API view of one verified selection-trace artifact reference."""

    model_config = ConfigDict(frozen=True)

    artifact_kind: str
    artifact_id: str
    content_hash: str


class ReviewExposureWeightResponse(BaseModel):
    """One canonical exposure dimension and aggregate selected weight."""

    model_config = ConfigDict(frozen=True)

    key: str
    weight: float


class ReviewSelectionExposureResponse(BaseModel):
    """Explicit stock exposure or ETF not-applicable review evidence."""

    model_config = ConfigDict(frozen=True)

    applicability: str
    lane: str
    industry_weights: list[ReviewExposureWeightResponse]
    size_bucket_weights: list[ReviewExposureWeightResponse]
    artifact_refs: list[ReviewSelectionTraceRefResponse]


class ExperimentReviewPacketResponse(BaseModel):
    """API view of one immutable promotion review packet."""

    model_config = ConfigDict(frozen=True)

    experiment_id: str
    candidate_id: str | None
    bundle_hash: str
    hard_review_blocked: bool
    gate_outcomes: list[ReviewGateOutcomeResponse]
    schema_version: int
    fold_ids: list[str]
    attempt_ids: list[str]
    spec_hash: str
    resolved_spec_hash: str
    parameter_hash: str
    snapshot_hash: str
    registry_hash: str
    objective_payload_hash: str
    comparison_payload_hash: str | None
    r1_impact_payload_hash: str | None
    selection_evidence_artifact_id: str | None
    holdout_claim_id: str | None
    candidate_rationale: str
    selection_trace_artifact_refs: list[ReviewSelectionTraceRefResponse]
    selection_exposure: ReviewSelectionExposureResponse | None


class ExperimentSummaryResponse(BaseModel):
    """API view of one experiment root in list views (no candidate/fold expansion)."""

    experiment_id: str
    status: str
    desired_state: str
    stage: str
    failure_code: str | None
    queue_ordinal: int | None
    revision: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(frozen=True)


class NodeDescriptorResponse(BaseModel):
    """API view of one immutable strategy pipeline node descriptor."""

    node_type: str
    version: str
    category: str
    display_name: str
    implementation_key: str
    config_schema: dict[str, str]
    default_config: dict[str, JsonValue]
    required_datasets: list[str]
    capability_tags: list[str]
    deterministic: bool

    model_config = ConfigDict(strict=True, extra="ignore")


class FactorDescriptorResponse(BaseModel):
    """API view of one governed core-factor descriptor."""

    factor_id: str
    resolved_payload: dict[str, JsonValue]

    model_config = ConfigDict(strict=True, extra="ignore")


class FactorDiagnosticsResponse(BaseModel):
    """Typed immutable factor diagnostics and their complete read identity."""

    model_config = ConfigDict(frozen=True)

    factor_id: str
    snapshot_id: str
    snapshot_hash: str
    registry_hash: str
    start_date: date
    end_date: date
    provenance: dict[str, JsonValue]
    metrics: dict[str, JsonValue]
    artifact_id: str
    content_hash: str


class FactorEvaluationInputResponse(BaseModel):
    """Verified value/label source, preserved on reports and saved runs."""

    model_config = ConfigDict(frozen=True, from_attributes=True)
    data_version_id: str
    factor_run_id: str
    factor_manifest_hash: str
    data_limitations: list[str]


class FactorEvaluationSampleResponse(BaseModel):
    """Verified sample, coverage and publication information cutoff."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    asset_class: Literal["stock", "etf"]
    scope_key: str
    source: str
    source_observations: list[str]
    knowledge_cutoff: datetime
    sample_hash: str
    instrument_count: int
    candidate_count: int
    valid_value_count: int
    labeled_count: int
    null_value_count: int
    nonfinite_value_count: int
    unaligned_count: int
    eligible_count: int | None = None
    missing_row_count: int | None = None
    immature_label_count: int | None = None
    unpriced_label_count: int | None = None


class FactorDailyCoverageResponse(BaseModel):
    """Observed and eligible security-session counts for a decision day."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    trade_date: date
    eligible_count: int
    candidate_count: int
    valid_value_count: int
    labeled_count: int
    immature_label_count: int
    unpriced_label_count: int
    nontradable_label_count: int


class QuantileForwardReturnsResponse(BaseModel):
    """Equal-weight gross close-to-close forward returns as fractions."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    quantile: int
    returns: list[float | None]
    sample_counts: list[int] | None = Field(
        default=None, description="逐日有可定价标签的组成员数。"
    )
    expected_counts: list[int] | None = Field(
        default=None,
        description=(
            "逐日在决策日划入该组的成员数(固定当日全部有限因子值后才接入未来标签)。"
            "仅决策日分组口径的运行携带, 旧运行为空。"
        ),
    )


class FactorLabelExclusionResponse(BaseModel):
    """Exact decision, exit, reason and affected instrument identities."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    trade_date: date
    exit_date: date | None
    reason: str
    instrument_ids: list[int]


class GrossForwardReturnsResponse(BaseModel):
    """H-session observations on the Rank IC dates. Holding windows may overlap."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    label_end_dates: list[date]
    quantiles: list[QuantileForwardReturnsResponse]
    spread: list[float | None]
    instruments: list[str]
    label_exclusions: list[FactorLabelExclusionResponse] | None = None


class FactorEvaluationSeriesResponse(BaseModel):
    """
    Per-date factor evaluation series columns.

    Shared by the deprecated read-time-compute endpoint and the saved
    evaluation-run artifact readback (byte-stable as stored).

    Saved diagnostics use realized forward labels for research only. The
    deprecated read-time-compute endpoint remains offline-only.
    """

    model_config = ConfigDict(frozen=True)

    input_identity: FactorEvaluationInputResponse
    factor_id: str
    factor_version: int
    holding_period: int
    n_quantiles: int
    rolling_ir_window: int
    period_start: date
    period_end: date
    n_dates: int
    dates: list[str]
    ic: list[float | None]
    rolling_ir: list[float | None]
    quantile_nav: list[QuantileNavColumn] = Field(
        description="Legacy compounded quantile values. Null for gross diagnostics."
    )
    ls_nav: list[float | None] = Field(
        description="Legacy compounded spread values. Null cells for gross diagnostics."
    )
    monthly_ic: list[MonthlyIcCell]
    gross_forward_returns: GrossForwardReturnsResponse | None = None


class QuantileNavColumn(BaseModel):
    """Cumulative NAV path for one quantile group."""

    model_config = ConfigDict(frozen=True)

    quantile: int
    nav: list[float | None]


class MonthlyIcCell(BaseModel):
    """Monthly IC aggregation cell for the heatmap."""

    model_config = ConfigDict(frozen=True)

    year: int
    month: int
    mean_ic: float | None
    days: int


class CreateFactorEvaluationRunBody(BaseModel):
    """
    Explicit evaluation-run creation body.

    Pins evaluation options. The saved sample is derived from the materialized
    factor and its canonical publication. Legacy caller labels are annotations.
    """

    model_config = ConfigDict(frozen=True)

    version: int | None = Field(
        default=None, ge=1, description="衍生 artifact 版本(缺省解析离线版本)"
    )
    corrects_run_id: str | None = Field(
        default=None, pattern=r"^factor-evaluation:sha256:[a-f0-9]{64}$"
    )
    start_date: date | None = Field(default=None, description="评估起始日(含)")
    end_date: date | None = Field(default=None, description="评估结束日(含)")
    holding_period: int = Field(
        default=5, ge=1, le=60, description="前向收益持有期(交易日)"
    )
    n_quantiles: int = Field(default=5, ge=2, le=10, description="分位组数")
    rolling_ir_window: int = Field(
        default=20, ge=2, le=250, description="滚动 IR 窗口(交易日)"
    )
    asset_class: Literal["stock", "etf"] = Field(default="etf", description="资产类别")
    adj: Literal["none", "qfq", "hfq"] = Field(
        default=DEFAULT_DIAGNOSTIC_ADJUSTMENT, description="复权类型"
    )
    dataset_id: str | None = Field(
        default=None, min_length=1, description="人工数据集标签"
    )
    catalog_snapshot_id: str | None = Field(
        default=None, min_length=1, description="人工快照标签"
    )
    universe: str | None = Field(
        default=None, min_length=1, description="人工证券池标签"
    )
    cost_bps: float = Field(
        default=0.0, ge=0.0, description="历史请求兼容字段 (不参与毛收益计算)"
    )


class ICSummaryResponse(BaseModel):
    """IC time-series statistical summary saved with one evaluation run."""

    model_config = ConfigDict(frozen=True)

    mean: float
    std: float
    icir: float
    t_stat: float
    p_value: float
    win_rate: float
    valid_days: int | None = None


class FactorEvaluationRunSummaryResponse(BaseModel):
    """API summary of one saved evaluation run (identity + saved stats)."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    input_identity: FactorEvaluationInputResponse
    factor_id: str
    factor_version: int
    period_start: date
    period_end: date
    holding_period: int
    n_quantiles: int
    rolling_ir_window: int
    asset_class: Literal["stock", "etf"]
    adj: Literal["none", "qfq", "hfq"]
    dataset_id: str
    catalog_snapshot_id: str
    universe: str
    cost_bps: float
    label_definition: str
    corrects_run_id: str | None = None
    n_dates: int
    created_at: datetime
    sample: FactorEvaluationSampleResponse | None = None
    unavailable_reason: str | None = None


class FactorEvaluationRunDetailResponse(BaseModel):
    """Saved series + summary for one evaluation run, read back as stored."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    input_identity: FactorEvaluationInputResponse
    factor_id: str
    factor_version: int
    period_start: date
    period_end: date
    holding_period: int
    n_quantiles: int
    rolling_ir_window: int
    asset_class: Literal["stock", "etf"]
    adj: Literal["none", "qfq", "hfq"]
    dataset_id: str
    catalog_snapshot_id: str
    universe: str
    cost_bps: float
    label_definition: str
    corrects_run_id: str | None = None
    n_dates: int
    created_at: datetime
    sample: FactorEvaluationSampleResponse | None = None
    ic_summary: ICSummaryResponse = Field(
        description="旧版兼容统计。可计算性和展示数值使用 ic_statistics。"
    )
    ic_statistics: ICSummaryResponse | None = Field(
        default=None, description="可计算 Rank IC 汇总。有效日或时序变异不足时为空。"
    )
    daily_coverage: list[FactorDailyCoverageResponse] | None = None
    series: FactorEvaluationSeriesResponse


class CandidateSelectionRequest(BaseModel):
    """Body for one durable server-side promotion preselection."""

    model_config = ConfigDict(frozen=True)

    candidate_id: str
    rationale: str
    comparison_payload_hash: str
    expected_revision: int


class CandidateSelectionReceiptResponse(BaseModel):
    """API projection of one append-only candidate preselection event."""

    model_config = ConfigDict(frozen=True)

    selection_id: str
    experiment_id: str
    candidate_id: str
    comparison_payload_hash: str
    candidate_evidence_artifact_id: str
    candidate_evidence_content_hash: str
    selection_evidence_content_hash: str
    revision: int
    event_id: str
    occurred_at: datetime


class HoldoutSelectionReasonRequest(BaseModel):
    """Operator-authored reason bound into the immutable holdout claim."""

    model_config = ConfigDict(frozen=True)

    code: str
    summary: str


class HoldoutEvaluationRequest(BaseModel):
    """Body for the one-shot holdout claim of a persisted preselection."""

    model_config = ConfigDict(frozen=True)

    candidate_id: str
    selection_id: str
    expected_selection_evidence_hash: str
    expected_candidate_evidence_content_hash: str
    expected_revision: int
    operator_confirmation: str
    selection_reason: HoldoutSelectionReasonRequest


class HoldoutEvaluationReceiptResponse(BaseModel):
    """API projection of one committed or exactly replayed holdout claim."""

    model_config = ConfigDict(frozen=True)

    claim_id: str
    selection_id: str
    experiment_id: str
    candidate_id: str
    state: Literal["claimed"]
    fold_id: str
    logical_run_id: str
    reproduction_fingerprint: str
    claim_payload_hash: str
    selection_evidence_content_hash: str
    candidate_evidence_content_hash: str
    revision: int
    event_id: str
    occurred_at: datetime


class CandidateSelectionEventResponse(BaseModel):
    """One candidate selection event from an immutable candidate bundle."""

    model_config = ConfigDict(frozen=True)

    validation_fold_ordinal: int
    fold_id: str
    trade_date: str
    instrument_id: int | str
    score: float | None
    rank: int
    selected: bool
    evidence_hash: str


class CandidateExclusionEventResponse(BaseModel):
    """One candidate exclusion event from an immutable candidate bundle."""

    model_config = ConfigDict(frozen=True)

    validation_fold_ordinal: int
    fold_id: str
    trade_date: str
    instrument_id: int | str
    stage: str
    reason_code: str
    message: str | None
    evidence_hash: str


class CandidateFactorContributionResponse(BaseModel):
    """One factor contribution bound to a fold decision and evidence hash."""

    model_config = ConfigDict(frozen=True)

    validation_fold_ordinal: int
    fold_id: str
    trade_date: str
    instrument_id: int | str
    factor_id: str
    contribution: float | None
    rank: int | None
    selected: bool | None
    evidence_hash: str


class CandidateSelectionPageResponse(BaseModel):
    """Typed selections page over one immutable candidate bundle."""

    model_config = ConfigDict(frozen=True)

    candidate_id: str
    experiment_id: str
    artifact_id: str
    content_hash: str
    items: list[CandidateSelectionEventResponse]
    next_cursor: str | None


class CandidateExclusionPageResponse(BaseModel):
    """Typed exclusions page over one immutable candidate bundle."""

    model_config = ConfigDict(frozen=True)

    candidate_id: str
    experiment_id: str
    artifact_id: str
    content_hash: str
    items: list[CandidateExclusionEventResponse]
    next_cursor: str | None


class CandidateFactorContributionPageResponse(BaseModel):
    """Typed contribution page over one immutable candidate bundle."""

    model_config = ConfigDict(frozen=True)

    candidate_id: str
    experiment_id: str
    artifact_id: str
    content_hash: str
    items: list[CandidateFactorContributionResponse]
    next_cursor: str | None


class ExperimentControlRequest(BaseModel):
    """Body for one revision-fenced experiment control action (pause/cancel/resume)."""

    model_config = ConfigDict(frozen=True)

    expected_revision: int


class ExperimentRetryFoldRequest(BaseModel):
    """
    Body for one revision-fenced terminal fold retry.

    expected_revision is the fold projection revision (not experiment revision).
    """

    model_config = ConfigDict(frozen=True)

    candidate_id: str
    fold_id: str
    expected_revision: int


class ExperimentControlReceiptResponse(BaseModel):
    """API view of one durable control receipt (CAS post-state)."""

    model_config = ConfigDict(frozen=True)

    experiment_id: str
    status: str
    desired_state: str
    revision: int
    occurred_at: datetime
    live_run_ids: list[str]
