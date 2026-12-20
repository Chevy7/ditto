"""HTTP routes for Study Drafts, Falsified Hypotheses, Evidence, Notes & Ablation."""

from __future__ import annotations

import asyncio
from typing import Annotated, Never, cast

import orjson
from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.contracts.research_workspace import AppMonthlyReturnPoint
from ditto_application.exceptions import (
    AppCommandError,
    AppError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.research.workspace import (
    ConcentrationAblationRequest as AppConcentrationAblationRequest,
)
from ditto_application.processes.research.workspace import (
    CreateFalsifiedHypothesisCommand,
    CreatePrivateNoteCommand,
    CreateSavedComparisonEvidenceCommand,
    CreateStudyDraftCommand,
    ResearchStudyDraftView,
    ResearchWorkspaceService,
    UpdatePrivateNoteCommand,
    UpdateStudyDraftCommand,
)
from fastapi import APIRouter, Path, Query, status

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.api.routes._factor_common import raise_factor_validation_error
from ditto_apps.models.common import APIResponse, DeleteReceipt
from ditto_apps.models.research_workspace import (
    ConcentrationAblationCurvePointResponse,
    ConcentrationAblationRequest,
    ConcentrationAblationResponse,
    ConcentrationAblationResultResponse,
    CreateFalsifiedHypothesisRequest,
    CreatePrivateNoteRequest,
    CreateSavedComparisonEvidenceRequest,
    CreateStudyDraftRequest,
    FalsifiedHypothesisListResponse,
    FalsifiedHypothesisResponse,
    PrivateResearchNoteListResponse,
    PrivateResearchNoteResponse,
    Q4Q5InversionPairResponse,
    ResearchStudyDraftListResponse,
    ResearchStudyDraftResponse,
    SavedComparisonEvidenceListResponse,
    SavedComparisonEvidenceResponse,
    StudyValidationScopeEvaluationResponse,
    StudyValidationScopeRowResponse,
    UpdatePrivateNoteRequest,
    UpdateStudyDraftRequest,
)
from ditto_apps.models.unit_normalization import pct_to_rate, pct_to_rate_required

__all__ = ["router"]

router = APIRouter(prefix="/research", tags=["research"])


def _raise_research_error(exc: Exception) -> Never:
    if isinstance(exc, AppValidationError):
        raise_factor_validation_error(exc)
    if isinstance(exc, AppNotFoundError):
        raise NotFoundError(str(exc)) from exc
    code = (
        str(exc.details.get("code", "RESEARCH_WORKSPACE_INVALID"))
        if isinstance(exc, AppCommandError)
        else "RESEARCH_WORKSPACE_INVALID"
    )
    raise UnprocessableEntityError(str(exc), error_code=code) from exc


def _serialize_study_draft(
    view: ResearchStudyDraftView,
) -> ResearchStudyDraftResponse:
    scope_eval = view.scope_evaluation
    return ResearchStudyDraftResponse(
        study_id=view.study_id,
        preset_key=view.preset_key,
        formula=view.formula,
        universe_scope=view.universe_scope,
        start_date=view.date_start,
        end_date=view.date_end,
        cost_bps=view.cost_bps,
        question_type=view.question_type,
        regime_highlight=view.regime_highlight,
        validation_scope=view.validation_scope,
        ablated_months=view.ablated_months,
        observation_months=view.observation_months,
        active_month=view.active_month,
        trial_max_weight=view.trial_max_weight,
        checked_at=view.checked_at,
        origin_snapshot=dict(view.origin_snapshot),
        updated_at=view.updated_at,
        scope_evaluation=(
            StudyValidationScopeEvaluationResponse(
                validation_scope=scope_eval.validation_scope,
                total_count=scope_eval.total_count,
                included_count=scope_eval.included_count,
                scope_ratio_label=scope_eval.scope_ratio_label,
                mean_included_ic=scope_eval.mean_included_ic,
                mean_post_filter_ic=scope_eval.mean_post_filter_ic,
                rows=tuple(
                    StudyValidationScopeRowResponse.model_validate(r)
                    for r in scope_eval.rows
                ),
            )
            if scope_eval is not None
            else None
        ),
    )


def _decode_json_dict(raw: str) -> dict[str, object]:
    try:
        loaded: object = orjson.loads(raw)
    except ValueError:
        return {}
    return cast(dict[str, object], loaded) if isinstance(loaded, dict) else {}


@router.get(
    "/study-drafts",
    response_model=APIResponse[ResearchStudyDraftListResponse],
    operation_id="research_list_study_drafts",
)
@inject
async def list_study_drafts(
    service: Annotated[ResearchWorkspaceService, FromComponent()],
    preset_key: Annotated[str | None, Query(min_length=1)] = None,
    month_query: Annotated[str | None, Query(min_length=1)] = None,
) -> APIResponse[ResearchStudyDraftListResponse]:
    """List research study drafts with optional preset_key and Cmd+K month filter."""
    drafts = await asyncio.to_thread(
        service.list_study_drafts,
        preset_key=preset_key,
        month_query=month_query,
    )
    return APIResponse(
        read_semantics="latest_available",
        data=ResearchStudyDraftListResponse(
            drafts=tuple(_serialize_study_draft(d) for d in drafts)
        ),
    )


@router.get(
    "/study-drafts/{study_id}",
    response_model=APIResponse[ResearchStudyDraftResponse],
    operation_id="research_get_study_draft",
)
@inject
async def get_study_draft(
    study_id: Annotated[str, Path(min_length=1)],
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[ResearchStudyDraftResponse]:
    """Read one persisted research study draft with evaluated 3/3 vs 2/3 scope."""
    try:
        draft = await asyncio.to_thread(service.get_study_draft, study_id)
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    return APIResponse(
        data=_serialize_study_draft(draft),
        read_semantics="latest_available",
    )


@router.post(
    "/study-drafts",
    response_model=APIResponse[ResearchStudyDraftResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="research_create_study_draft",
)
@inject
async def create_study_draft(
    body: CreateStudyDraftRequest,
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[ResearchStudyDraftResponse]:
    """Create a research study draft persisted in workstation.sqlite."""
    try:
        draft = await asyncio.to_thread(
            service.create_study_draft,
            CreateStudyDraftCommand(
                study_id=body.study_id,
                preset_key=body.preset_key,
                formula=body.formula,
                universe_scope=body.universe_scope,
                date_start=body.start_date,
                date_end=body.end_date,
                cost_bps=body.cost_bps,
                question_type=body.question_type,
                regime_highlight=body.regime_highlight,
                validation_scope=body.validation_scope,
                ablated_months=tuple(body.ablated_months),
                observation_months=tuple(body.observation_months),
                active_month=body.active_month,
                trial_max_weight=body.trial_max_weight,
                checked_at=body.checked_at,
                origin_snapshot=body.origin_snapshot,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    return APIResponse(
        data=_serialize_study_draft(draft),
        read_semantics="latest_available",
    )


@router.put(
    "/study-drafts/{study_id}",
    response_model=APIResponse[ResearchStudyDraftResponse],
    operation_id="research_update_study_draft",
)
@inject
async def update_study_draft(
    study_id: Annotated[str, Path(min_length=1)],
    body: UpdateStudyDraftRequest,
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[ResearchStudyDraftResponse]:
    """Update a study draft (e.g. switch 3/3 vs 2/3 scope or active month)."""
    try:
        draft = await asyncio.to_thread(
            service.update_study_draft,
            study_id,
            UpdateStudyDraftCommand(
                formula=body.formula,
                universe_scope=body.universe_scope,
                date_start=body.start_date,
                date_end=body.end_date,
                cost_bps=body.cost_bps,
                question_type=body.question_type,
                regime_highlight=body.regime_highlight,
                validation_scope=body.validation_scope,
                ablated_months=(
                    tuple(body.ablated_months)
                    if body.ablated_months is not None
                    else None
                ),
                observation_months=(
                    tuple(body.observation_months)
                    if body.observation_months is not None
                    else None
                ),
                active_month=body.active_month,
                trial_max_weight=body.trial_max_weight,
                checked_at=body.checked_at,
                origin_snapshot=body.origin_snapshot,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    return APIResponse(
        data=_serialize_study_draft(draft),
        read_semantics="latest_available",
    )


@router.delete(
    "/study-drafts/{study_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="research_delete_study_draft",
)
@inject
async def delete_study_draft(
    study_id: Annotated[str, Path(min_length=1)],
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[DeleteReceipt]:
    """Delete one persisted study draft."""
    try:
        deleted = await asyncio.to_thread(service.delete_study_draft, study_id)
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    if not deleted:
        raise NotFoundError(f"Study draft '{study_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=study_id))


@router.get(
    "/falsified-hypotheses",
    response_model=APIResponse[FalsifiedHypothesisListResponse],
    operation_id="research_list_falsified_hypotheses",
)
@inject
async def list_falsified_hypotheses(
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[FalsifiedHypothesisListResponse]:
    """List archived falsified factor hypotheses."""
    rows = await asyncio.to_thread(service.list_falsified_hypotheses)
    return APIResponse(
        read_semantics="latest_available",
        data=FalsifiedHypothesisListResponse(
            hypotheses=tuple(
                FalsifiedHypothesisResponse.model_validate(r) for r in rows
            )
        ),
    )


@router.post(
    "/falsified-hypotheses",
    response_model=APIResponse[FalsifiedHypothesisResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="research_create_falsified_hypothesis",
)
@inject
async def create_falsified_hypothesis(
    body: CreateFalsifiedHypothesisRequest,
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[FalsifiedHypothesisResponse]:
    """Archive a falsified factor hypothesis in workstation.sqlite."""
    try:
        saved = await asyncio.to_thread(
            service.create_falsified_hypothesis,
            CreateFalsifiedHypothesisCommand(
                hypothesis_id=body.hypothesis_id,
                formula=body.formula,
                universe_scope=body.universe_scope,
                evidence_summary=body.evidence_summary,
                archived_date=body.archived_date,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    return APIResponse(data=FalsifiedHypothesisResponse.model_validate(saved))


@router.delete(
    "/falsified-hypotheses/{hypothesis_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="research_delete_falsified_hypothesis",
)
@inject
async def delete_falsified_hypothesis(
    hypothesis_id: Annotated[str, Path(min_length=1)],
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[DeleteReceipt]:
    """Delete one archived falsified hypothesis."""
    try:
        deleted = await asyncio.to_thread(
            service.delete_falsified_hypothesis, hypothesis_id
        )
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    if not deleted:
        raise NotFoundError(f"Falsified hypothesis '{hypothesis_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=hypothesis_id))


@router.get(
    "/comparison-evidences",
    response_model=APIResponse[SavedComparisonEvidenceListResponse],
    operation_id="research_list_comparison_evidences",
)
@inject
async def list_comparison_evidences(
    service: Annotated[ResearchWorkspaceService, FromComponent()],
    baseline_run_id: Annotated[str | None, Query(min_length=1)] = None,
    variant_run_id: Annotated[str | None, Query(min_length=1)] = None,
) -> APIResponse[SavedComparisonEvidenceListResponse]:
    """List saved multi-run backtest comparison evidences."""
    rows = await asyncio.to_thread(
        service.list_comparison_evidences,
        baseline_run_id=baseline_run_id,
        variant_run_id=variant_run_id,
    )
    return APIResponse(
        read_semantics="latest_available",
        data=SavedComparisonEvidenceListResponse(
            evidences=tuple(
                SavedComparisonEvidenceResponse(
                    evidence_id=r.evidence_id,
                    baseline_run_id=r.baseline_run_id,
                    variant_run_id=r.variant_run_id,
                    active_tab=r.active_tab,
                    cursor_date=r.cursor_date,
                    zoom_start=r.zoom_start,
                    zoom_end=r.zoom_end,
                    snapshot_readings=_decode_json_dict(r.snapshot_readings_json),
                    user_judgment=r.user_judgment,
                    created_at=r.created_at,
                )
                for r in rows
            )
        ),
    )


@router.post(
    "/comparison-evidences",
    response_model=APIResponse[SavedComparisonEvidenceResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="research_create_comparison_evidence",
)
@inject
async def create_comparison_evidence(
    body: CreateSavedComparisonEvidenceRequest,
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[SavedComparisonEvidenceResponse]:
    """Persist a multi-run backtest comparison evidence receipt."""
    try:
        saved = await asyncio.to_thread(
            service.create_comparison_evidence,
            CreateSavedComparisonEvidenceCommand(
                evidence_id=body.evidence_id,
                baseline_run_id=body.baseline_run_id,
                variant_run_id=body.variant_run_id,
                active_tab=body.active_tab,
                cursor_date=body.cursor_date,
                zoom_start=body.zoom_start,
                zoom_end=body.zoom_end,
                snapshot_readings=body.snapshot_readings,
                user_judgment=body.user_judgment,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    return APIResponse(
        data=SavedComparisonEvidenceResponse(
            evidence_id=saved.evidence_id,
            baseline_run_id=saved.baseline_run_id,
            variant_run_id=saved.variant_run_id,
            active_tab=saved.active_tab,
            cursor_date=saved.cursor_date,
            zoom_start=saved.zoom_start,
            zoom_end=saved.zoom_end,
            snapshot_readings=_decode_json_dict(saved.snapshot_readings_json),
            user_judgment=saved.user_judgment,
            created_at=saved.created_at,
        )
    )


@router.delete(
    "/comparison-evidences/{evidence_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="research_delete_comparison_evidence",
)
@inject
async def delete_comparison_evidence(
    evidence_id: Annotated[str, Path(min_length=1)],
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[DeleteReceipt]:
    """Delete one saved comparison evidence."""
    try:
        deleted = await asyncio.to_thread(
            service.delete_comparison_evidence, evidence_id
        )
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    if not deleted:
        raise NotFoundError(f"Comparison evidence '{evidence_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=evidence_id))


@router.post(
    "/factors/concentration-ablation",
    response_model=APIResponse[ConcentrationAblationResponse],
    operation_id="research_compute_factor_concentration_ablation",
)
@inject
async def compute_factor_concentration_ablation(
    body: ConcentrationAblationRequest,
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[ConcentrationAblationResponse]:
    """Compute Top-K monthly concentration ablation & Q4/Q5 inversion pairs."""
    try:
        out = await asyncio.to_thread(
            service.compute_concentration_ablation,
            AppConcentrationAblationRequest(
                monthly_points=(
                    tuple(
                        AppMonthlyReturnPoint(
                            month=p.month,
                            q5_return=p.q5_return,
                            q4_return=p.q4_return,
                            benchmark_return=p.benchmark_return,
                            rank_ic=p.rank_ic,
                            regime=p.regime,
                        )
                        for p in body.monthly_points
                    )
                    if body.monthly_points is not None
                    else None
                ),
                expression=body.expression,
                start_date=body.start_date,
                end_date=body.end_date,
                as_of_date=body.as_of_date,
                asset_class=body.asset_class,
                top_k=body.top_k,
                explicit_ablated_months=(
                    tuple(body.explicit_ablated_months)
                    if body.explicit_ablated_months is not None
                    else None
                ),
                min_inversion_gap=body.min_inversion_gap,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    return APIResponse(
        data=ConcentrationAblationResponse(
            ablation=ConcentrationAblationResultResponse(
                top_k=out.ablation.top_k,
                ablated_months=out.ablation.ablated_months,
                full_total_return_rate=pct_to_rate_required(
                    out.ablation.full_total_return_pct
                ),
                ablated_total_return_rate=pct_to_rate_required(
                    out.ablation.ablated_total_return_pct
                ),
                return_reduction_pp=out.ablation.return_reduction_pp,
                concentration_share_ratio=pct_to_rate(
                    out.ablation.concentration_share_pct
                ),
                curve_points=tuple(
                    ConcentrationAblationCurvePointResponse.model_validate(pt)
                    for pt in out.ablation.curve_points
                ),
            ),
            q4_q5_inversions=tuple(
                Q4Q5InversionPairResponse.model_validate(inv)
                for inv in out.q4_q5_inversions
            ),
        )
    )


@router.get(
    "/private-notes",
    response_model=APIResponse[PrivateResearchNoteListResponse],
    operation_id="research_list_private_notes",
)
@inject
async def list_private_notes(
    service: Annotated[ResearchWorkspaceService, FromComponent()],
    snapshot_as_of_date: Annotated[
        str | None, Query(min_length=10, max_length=10)
    ] = None,
    subject_type: Annotated[str | None, Query(min_length=1)] = None,
    subject_id: Annotated[str | None, Query(min_length=1)] = None,
) -> APIResponse[PrivateResearchNoteListResponse]:
    """List snapshot-bound private research notes."""
    rows = await asyncio.to_thread(
        service.list_private_notes,
        snapshot_as_of_date=snapshot_as_of_date,
        subject_type=subject_type,
        subject_id=subject_id,
    )
    return APIResponse(
        read_semantics="latest_available",
        data=PrivateResearchNoteListResponse(
            notes=tuple(PrivateResearchNoteResponse.model_validate(r) for r in rows)
        ),
    )


@router.post(
    "/private-notes",
    response_model=APIResponse[PrivateResearchNoteResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="research_create_private_note",
)
@inject
async def create_private_note(
    body: CreatePrivateNoteRequest,
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[PrivateResearchNoteResponse]:
    """Create a snapshot-bound private note (writable in historical QueryClock mode)."""
    try:
        saved = await asyncio.to_thread(
            service.create_private_note,
            CreatePrivateNoteCommand(
                note_id=body.note_id,
                snapshot_as_of_date=body.snapshot_as_of_date,
                subject_type=body.subject_type,
                subject_id=body.subject_id,
                content=body.content,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    return APIResponse(data=PrivateResearchNoteResponse.model_validate(saved))


@router.put(
    "/private-notes/{note_id}",
    response_model=APIResponse[PrivateResearchNoteResponse],
    operation_id="research_update_private_note",
)
@inject
async def update_private_note(
    note_id: Annotated[str, Path(min_length=1)],
    body: UpdatePrivateNoteRequest,
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[PrivateResearchNoteResponse]:
    """Update a snapshot-bound private research note."""
    try:
        saved = await asyncio.to_thread(
            service.update_private_note,
            note_id,
            UpdatePrivateNoteCommand(
                content=body.content,
                snapshot_as_of_date=body.snapshot_as_of_date,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    return APIResponse(data=PrivateResearchNoteResponse.model_validate(saved))


@router.delete(
    "/private-notes/{note_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="research_delete_private_note",
)
@inject
async def delete_private_note(
    note_id: Annotated[str, Path(min_length=1)],
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[DeleteReceipt]:
    """Delete one private research note."""
    try:
        deleted = await asyncio.to_thread(service.delete_private_note, note_id)
    except (AppError, ValueError) as exc:
        _raise_research_error(exc)
    if not deleted:
        raise NotFoundError(f"Private note '{note_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=note_id))
