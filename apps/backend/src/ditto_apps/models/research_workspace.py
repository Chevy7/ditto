"""Strict HTTP DTOs for Study Drafts, Hypotheses, Evidence, Notes & Ablation."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto_apps.models._rate_helpers import map_domain_payload

__all__ = [
    "ConcentrationAblationCurvePointResponse",
    "ConcentrationAblationRequest",
    "ConcentrationAblationResponse",
    "ConcentrationAblationResultResponse",
    "CreateFalsifiedHypothesisRequest",
    "CreatePrivateNoteRequest",
    "CreateSavedComparisonEvidenceRequest",
    "CreateStudyDraftRequest",
    "DeleteResearchResourceResponse",
    "FalsifiedHypothesisListResponse",
    "FalsifiedHypothesisResponse",
    "MonthlyReturnPointRequest",
    "PrivateResearchNoteListResponse",
    "PrivateResearchNoteResponse",
    "Q4Q5InversionPairResponse",
    "ResearchStudyDraftListResponse",
    "ResearchStudyDraftResponse",
    "SavedComparisonEvidenceListResponse",
    "SavedComparisonEvidenceResponse",
    "StudyValidationScopeEvaluationResponse",
    "StudyValidationScopeRowResponse",
    "UpdatePrivateNoteRequest",
    "UpdateStudyDraftRequest",
]

_REQUEST_CONFIG = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)

type StudyQuestionTypeLiteral = Literal[
    "crash_breadth",
    "holding_inversion",
    "concentration",
    "custom",
]
type StudyValidationScopeLiteral = Literal[
    "all_crash_3of3",
    "failed_only_2of3",
    "inversion_pair",
    "full",
]


class StudyValidationScopeRowResponse(BaseModel):
    """One monthly validation row preserving excluded positive months in-place."""

    model_config = _RESPONSE_CONFIG

    month: str
    raw_ic: float
    post_filter_ic: float | None
    regime: str | None
    included: bool
    exclusion_reason: str | None


class StudyValidationScopeEvaluationResponse(BaseModel):
    """Evaluated 3/3 vs 2/3 validation scope summary."""

    model_config = _RESPONSE_CONFIG

    validation_scope: StudyValidationScopeLiteral
    total_count: int
    included_count: int
    scope_ratio_label: str
    mean_included_ic: float | None
    mean_post_filter_ic: float | None
    rows: tuple[StudyValidationScopeRowResponse, ...]


class CreateStudyDraftRequest(BaseModel):
    """Create a persisted research study draft."""

    model_config = _REQUEST_CONFIG

    study_id: str | None = Field(default=None, min_length=1, max_length=128)
    preset_key: str = Field(min_length=1, max_length=128)
    formula: str = Field(min_length=1, max_length=4000)
    universe_scope: str = Field(default="csi800", min_length=1, max_length=128)
    start_date: str = Field(min_length=10, max_length=10)
    end_date: str = Field(min_length=10, max_length=10)
    cost_bps: float = Field(default=15.0, ge=0.0, le=500.0, strict=False)
    question_type: StudyQuestionTypeLiteral = "custom"
    regime_highlight: str | None = Field(default=None, max_length=64)
    validation_scope: StudyValidationScopeLiteral = "full"
    ablated_months: list[str] = Field(default_factory=list, max_length=60)
    observation_months: list[str] = Field(default_factory=list, max_length=60)
    active_month: str | None = Field(default=None, max_length=16)
    trial_max_weight: float | None = Field(default=None, gt=0.0, le=1.0, strict=False)
    checked_at: str | None = Field(default=None, max_length=64)
    origin_snapshot: dict[str, object] = Field(default_factory=dict)


class UpdateStudyDraftRequest(BaseModel):
    """Update a persisted research study draft in place."""

    model_config = _REQUEST_CONFIG

    formula: str | None = Field(default=None, min_length=1, max_length=4000)
    universe_scope: str | None = Field(default=None, min_length=1, max_length=128)
    start_date: str | None = Field(default=None, min_length=10, max_length=10)
    end_date: str | None = Field(default=None, min_length=10, max_length=10)
    cost_bps: float | None = Field(default=None, ge=0.0, le=500.0, strict=False)
    question_type: StudyQuestionTypeLiteral | None = None
    regime_highlight: str | None = Field(default=None, max_length=64)
    validation_scope: StudyValidationScopeLiteral | None = None
    ablated_months: list[str] | None = Field(default=None, max_length=60)
    observation_months: list[str] | None = Field(default=None, max_length=60)
    active_month: str | None = Field(default=None, max_length=16)
    trial_max_weight: float | None = Field(default=None, gt=0.0, le=1.0, strict=False)
    checked_at: str | None = Field(default=None, max_length=64)
    origin_snapshot: dict[str, object] | None = None


class ResearchStudyDraftResponse(BaseModel):
    """Hydrated research study draft with 3/3 vs 2/3 validation scope evaluation."""

    model_config = _RESPONSE_CONFIG

    study_id: str
    preset_key: str
    formula: str
    universe_scope: str
    start_date: str
    end_date: str
    cost_bps: float
    question_type: StudyQuestionTypeLiteral
    regime_highlight: str | None
    validation_scope: StudyValidationScopeLiteral
    ablated_months: tuple[str, ...]
    observation_months: tuple[str, ...]
    active_month: str | None
    trial_max_weight: float | None
    checked_at: str | None
    origin_snapshot: dict[str, object]
    updated_at: datetime = Field(strict=False)
    scope_evaluation: StudyValidationScopeEvaluationResponse | None = None


class ResearchStudyDraftListResponse(BaseModel):
    """List of persisted research study drafts."""

    model_config = _RESPONSE_CONFIG

    drafts: tuple[ResearchStudyDraftResponse, ...]


class CreateFalsifiedHypothesisRequest(BaseModel):
    """Archive a falsified factor hypothesis."""

    model_config = _REQUEST_CONFIG

    hypothesis_id: str | None = Field(default=None, min_length=1, max_length=128)
    formula: str = Field(min_length=1, max_length=4000)
    universe_scope: str = Field(min_length=1, max_length=128)
    evidence_summary: str = Field(min_length=1, max_length=4000)
    archived_date: str | None = Field(default=None, min_length=10, max_length=10)


class FalsifiedHypothesisResponse(BaseModel):
    """Persisted falsified hypothesis record."""

    model_config = _RESPONSE_CONFIG

    hypothesis_id: str
    formula: str
    universe_scope: str
    evidence_summary: str
    archived_date: str
    created_at: datetime = Field(strict=False)


class FalsifiedHypothesisListResponse(BaseModel):
    """List of archived falsified hypotheses."""

    model_config = _RESPONSE_CONFIG

    hypotheses: tuple[FalsifiedHypothesisResponse, ...]


class CreateSavedComparisonEvidenceRequest(BaseModel):
    """Persist a multi-run comparison evidence snapshot."""

    model_config = _REQUEST_CONFIG

    evidence_id: str | None = Field(default=None, min_length=1, max_length=128)
    baseline_run_id: str = Field(min_length=1, max_length=128)
    variant_run_id: str = Field(min_length=1, max_length=128)
    active_tab: str = Field(default="overview", min_length=1, max_length=64)
    cursor_date: str | None = Field(default=None, min_length=10, max_length=10)
    zoom_start: str | None = Field(default=None, min_length=10, max_length=10)
    zoom_end: str | None = Field(default=None, min_length=10, max_length=10)
    snapshot_readings: dict[str, object] = Field(default_factory=dict)
    user_judgment: str = Field(default="", max_length=4000)


class SavedComparisonEvidenceResponse(BaseModel):
    """Persisted multi-run backtest comparison evidence receipt."""

    model_config = _RESPONSE_CONFIG

    evidence_id: str
    baseline_run_id: str
    variant_run_id: str
    active_tab: str
    cursor_date: str | None
    zoom_start: str | None
    zoom_end: str | None
    snapshot_readings: dict[str, object]
    user_judgment: str
    created_at: datetime = Field(strict=False)


class SavedComparisonEvidenceListResponse(BaseModel):
    """List of saved comparison evidences."""

    model_config = _RESPONSE_CONFIG

    evidences: tuple[SavedComparisonEvidenceResponse, ...]


class MonthlyReturnPointRequest(BaseModel):
    """One monthly quantile return observation for concentration ablation."""

    model_config = _REQUEST_CONFIG

    month: str = Field(min_length=7, max_length=7)
    q5_return: float = Field(strict=False)
    q4_return: float | None = Field(default=None, strict=False)
    benchmark_return: float | None = Field(default=None, strict=False)
    rank_ic: float | None = Field(default=None, strict=False)
    regime: str | None = Field(default=None, max_length=64)


class ConcentrationAblationRequest(BaseModel):
    """Request for Top-K concentration ablation & Q4/Q5 inversion detection."""

    model_config = _REQUEST_CONFIG

    monthly_points: list[MonthlyReturnPointRequest] | None = Field(
        default=None, max_length=240
    )
    expression: str | None = Field(default=None, min_length=1, max_length=4000)
    start_date: date | None = Field(default=None, strict=False)
    end_date: date | None = Field(default=None, strict=False)
    as_of_date: date | None = Field(default=None, strict=False)
    asset_class: Literal["stock", "etf"] = "stock"
    top_k: int = Field(default=2, ge=0, le=24)
    explicit_ablated_months: list[str] | None = Field(default=None, max_length=24)
    min_inversion_gap: float = Field(default=0.0, ge=0.0, strict=False)


class ConcentrationAblationCurvePointResponse(BaseModel):
    """Aligned full-sample vs ablated Q5 NAV curve point."""

    model_config = _RESPONSE_CONFIG

    month: str
    full_q5_nav: float
    ablated_q5_nav: float
    q5_return_rate: float
    is_ablated: bool

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            pct_to_rate_fields={"q5_return_pct": "q5_return_rate"},
        )


class ConcentrationAblationResultResponse(BaseModel):
    """Top-K monthly concentration ablation result."""

    model_config = _RESPONSE_CONFIG

    top_k: int
    ablated_months: tuple[str, ...]
    full_total_return_rate: float
    ablated_total_return_rate: float
    return_reduction_pp: float
    concentration_share_ratio: float | None
    curve_points: tuple[ConcentrationAblationCurvePointResponse, ...]

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            pct_to_rate_fields={
                "full_total_return_pct": "full_total_return_rate",
                "ablated_total_return_pct": "ablated_total_return_rate",
                "concentration_share_pct": "concentration_share_ratio",
            },
        )


class Q4Q5InversionPairResponse(BaseModel):
    """Detected Q4/Q5 inversion month."""

    model_config = _RESPONSE_CONFIG

    month: str
    q4_return_rate: float
    q5_return_rate: float
    inversion_gap_pp: float
    rank_ic: float | None = None
    regime: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            pct_to_rate_fields={
                "q4_return_pct": "q4_return_rate",
                "q5_return_pct": "q5_return_rate",
            },
        )


class ConcentrationAblationResponse(BaseModel):
    """Combined Top-K concentration ablation & Q4/Q5 inversion output."""

    model_config = _RESPONSE_CONFIG

    ablation: ConcentrationAblationResultResponse
    q4_q5_inversions: tuple[Q4Q5InversionPairResponse, ...]


class CreatePrivateNoteRequest(BaseModel):
    """Create a snapshot-bound private note (allowed even in historical QueryClock)."""

    model_config = _REQUEST_CONFIG

    note_id: str | None = Field(default=None, min_length=1, max_length=128)
    snapshot_as_of_date: str = Field(min_length=10, max_length=10)
    subject_type: str = Field(min_length=1, max_length=64)
    subject_id: str = Field(min_length=1, max_length=128)
    content: str = Field(min_length=1, max_length=8000)


class UpdatePrivateNoteRequest(BaseModel):
    """Update a snapshot-bound private research note."""

    model_config = _REQUEST_CONFIG

    content: str = Field(min_length=1, max_length=8000)
    snapshot_as_of_date: str | None = Field(default=None, min_length=10, max_length=10)


class PrivateResearchNoteResponse(BaseModel):
    """Persisted snapshot-bound private research note."""

    model_config = _RESPONSE_CONFIG

    note_id: str
    snapshot_as_of_date: str
    subject_type: str
    subject_id: str
    content: str
    updated_at: datetime = Field(strict=False)


class PrivateResearchNoteListResponse(BaseModel):
    """List of private research notes."""

    model_config = _RESPONSE_CONFIG

    notes: tuple[PrivateResearchNoteResponse, ...]


class DeleteResearchResourceResponse(BaseModel):
    """Confirmation payload after deleting a research resource."""

    model_config = _RESPONSE_CONFIG

    resource_id: str
    deleted: bool
