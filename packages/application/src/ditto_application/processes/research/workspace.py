"""Research study drafts, hypotheses, notes, ablation & blind replay service."""

from __future__ import annotations

import calendar
import json
import math
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Protocol, cast, runtime_checkable
from uuid import uuid4

from ditto_analysis.research.benchmark_regime import (
    REGIME_RULE_VERSION,
    normalize_regime_label,
)
from ditto_analysis.research.blind_replay import (
    BlindReplayBar,
    BlindReplayDecisionAction,
    BlindReplayLockedDecision,
    BlindReplayOutcome,
    BlindReplayStepView,
    advance_or_rewind_step,
    lock_blind_replay_decision,
    prepare_retry_state,
)
from ditto_analysis.research.concentration_ablation import (
    ConcentrationAblationResult,
    MonthlyReturnPoint,
    Q4Q5InversionPair,
    StudyMonthObservationInput,
    StudyValidationScopeEvaluation,
    compute_top_k_concentration_ablation,
    detect_q4_q5_inversions,
    evaluate_study_validation_scope,
)
from ditto_analysis.workspace import (
    BlindReplayCaliber,
    BlindReplaySessionRecord,
    FalsifiedHypothesisRecord,
    PrivateResearchNoteRecord,
    ResearchStudyDraftRecord,
    ResearchWorkspaceStorePort,
    SavedComparisonEvidenceRecord,
    StudyQuestionType,
    StudyValidationScope,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.query_service import LakeQueryService
from ditto_features.errors import FactorValidationError
from ditto_features.evaluation.practical_diagnostics import PracticalFactorDiagnostics
from ditto_features.panel.pipeline import (
    FactorEvaluationRequest,
    FactorLabService,
)
from ditto_kernel.query_clock import QueryClock
from ditto_platform.foundation import json_dumps
from ditto_portfolio.account_projection import is_consolidated_manual_account_id

from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.research.factor_lab import (
    compute_monthly_top_quantile_returns,
)

__all__ = [
    "BlindReplayBarLike",
    "BlindReplayIntradayBarLoader",
    "BlindReplaySessionDetailView",
    "BlindReplaySessionSummaryView",
    "ConcentrationAblationOutput",
    "ConcentrationAblationRequest",
    "CreateBlindReplaySessionCommand",
    "CreateFalsifiedHypothesisCommand",
    "CreatePrivateNoteCommand",
    "CreateSavedComparisonEvidenceCommand",
    "CreateStudyDraftCommand",
    "LockBlindReplayCommand",
    "MonthlyReturnPointLike",
    "ResearchStudyDraftView",
    "ResearchWorkspaceService",
    "StepBlindReplayCommand",
    "UpdatePrivateNoteCommand",
    "UpdateStudyDraftCommand",
]

_SHORT_MONTH_RE = re.compile(r"^(\d{2})-(\d{2})$")
_FULL_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def _parse_finite_float(raw: object) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        parsed = float(raw)
        if math.isfinite(parsed):
            return parsed
    return None


@dataclass(frozen=True, slots=True)
class ResearchStudyDraftView:
    """Hydrated research study draft with evaluated 3/3 vs 2/3 validation scope."""

    study_id: str
    preset_key: str
    formula: str
    universe_scope: str
    date_start: str
    date_end: str
    cost_bps: float
    question_type: StudyQuestionType
    regime_highlight: str | None
    validation_scope: StudyValidationScope
    ablated_months: tuple[str, ...]
    observation_months: tuple[str, ...]
    active_month: str | None
    trial_max_weight: float | None
    checked_at: str | None
    origin_snapshot: dict[str, object]
    updated_at: datetime
    scope_evaluation: StudyValidationScopeEvaluation | None
    requires_reevaluation: bool = False


@dataclass(frozen=True, slots=True)
class CreateStudyDraftCommand:
    """Create a research study draft persisted in ``trading.sqlite``."""

    preset_key: str
    formula: str
    universe_scope: str
    date_start: str
    date_end: str
    cost_bps: float = 15.0
    question_type: StudyQuestionType = "custom"
    regime_highlight: str | None = None
    validation_scope: StudyValidationScope = "full"
    ablated_months: tuple[str, ...] = ()
    observation_months: tuple[str, ...] = ()
    active_month: str | None = None
    trial_max_weight: float | None = None
    checked_at: str | None = None
    origin_snapshot: Mapping[str, object] | None = None
    study_id: str | None = None


@dataclass(frozen=True, slots=True)
class UpdateStudyDraftCommand:
    """Patch mutable study draft fields (scope, active month, ablated months, etc.)."""

    formula: str | None = None
    universe_scope: str | None = None
    date_start: str | None = None
    date_end: str | None = None
    cost_bps: float | None = None
    question_type: StudyQuestionType | None = None
    regime_highlight: str | None = None
    validation_scope: StudyValidationScope | None = None
    ablated_months: tuple[str, ...] | None = None
    observation_months: tuple[str, ...] | None = None
    active_month: str | None = None
    trial_max_weight: float | None = None
    checked_at: str | None = None
    origin_snapshot: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True)
class CreateFalsifiedHypothesisCommand:
    """Archive one falsified factor hypothesis."""

    formula: str
    universe_scope: str
    evidence_summary: str
    archived_date: str | None = None
    hypothesis_id: str | None = None


@dataclass(frozen=True, slots=True)
class CreateSavedComparisonEvidenceCommand:
    """Persist multi-run backtest comparison evidence receipt."""

    baseline_run_id: str
    variant_run_id: str
    active_tab: str
    cursor_date: str | None = None
    zoom_start: str | None = None
    zoom_end: str | None = None
    snapshot_readings: Mapping[str, object] | None = None
    user_judgment: str = ""
    evidence_id: str | None = None


@dataclass(frozen=True, slots=True)
class CreatePrivateNoteCommand:
    """Create a snapshot-bound private research note (allowed in historical mode)."""

    snapshot_as_of_date: str
    subject_type: str
    subject_id: str
    content: str
    note_id: str | None = None


@dataclass(frozen=True, slots=True)
class UpdatePrivateNoteCommand:
    """Update content or snapshot binding of a private research note."""

    content: str
    snapshot_as_of_date: str | None = None


@runtime_checkable
class MonthlyReturnPointLike(Protocol):
    """Structural contract for monthly return points (e.g. HTTP request DTOs)."""

    @property
    def month(self) -> str:
        """Return YYYY-MM month identifier."""
        ...

    @property
    def q5_return(self) -> float:
        """Return top-quantile monthly return."""
        ...

    @property
    def q4_return(self) -> float | None:
        """Return fourth-quantile monthly return, if available."""
        ...

    @property
    def benchmark_return(self) -> float | None:
        """Return benchmark monthly return, if available."""
        ...

    @property
    def rank_ic(self) -> float | None:
        """Return monthly Rank IC, if available."""
        ...

    @property
    def regime(self) -> str | None:
        """Return market regime label, if available."""
        ...


@runtime_checkable
class BlindReplayBarLike(Protocol):
    """Structural contract for blind replay OHLCV bars (e.g. HTTP request DTOs)."""

    @property
    def bar_index(self) -> int:
        """Return 0-based sequential bar index."""
        ...

    @property
    def timestamp(self) -> str:
        """Return bar timestamp or ISO trade date."""
        ...

    @property
    def open(self) -> float:
        """Return bar open price."""
        ...

    @property
    def high(self) -> float:
        """Return bar high price."""
        ...

    @property
    def low(self) -> float:
        """Return bar low price."""
        ...

    @property
    def close(self) -> float:
        """Return bar close price."""
        ...

    @property
    def volume(self) -> float:
        """Return bar traded volume."""
        ...


@dataclass(frozen=True, slots=True)
class ConcentrationAblationRequest:
    """Compute Top-K concentration ablation & Q4/Q5 inversions."""

    monthly_points: (
        Sequence[MonthlyReturnPoint | MonthlyReturnPointLike | Mapping[str, object]]
        | None
    ) = None
    expression: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    as_of_date: date | None = None
    asset_class: str = "stock"
    top_k: int = 2
    explicit_ablated_months: tuple[str, ...] | None = None
    min_inversion_gap: float = 0.0


@dataclass(frozen=True, slots=True)
class ConcentrationAblationOutput:
    """Combined concentration ablation & Q4/Q5 inversion diagnostic response."""

    ablation: ConcentrationAblationResult
    q4_q5_inversions: tuple[Q4Q5InversionPair, ...]


@dataclass(frozen=True, slots=True)
class CreateBlindReplaySessionCommand:
    """Create a new anti-peeking blind replay session."""

    account_id: str
    trade_ref: str
    instrument_id: int
    entry_bar_index: int = 0
    bars: (
        Sequence[BlindReplayBar | BlindReplayBarLike | Mapping[str, object]] | None
    ) = None
    start_date: date | None = None
    end_date: date | None = None
    as_of_date: date | None = None
    session_id: str | None = None


@dataclass(frozen=True, slots=True)
class StepBlindReplayCommand:
    """Advance or rewind blind replay cursor, optionally saving per-step draft."""

    requested_step: int
    draft_action: BlindReplayDecisionAction | None = None
    draft_note: str | None = None
    draft_step_index: int | None = None


@dataclass(frozen=True, slots=True)
class LockBlindReplayCommand:
    """Lock final blind replay decision at ``decision_step`` and reveal outcome."""

    decision_step: int
    action: BlindReplayDecisionAction
    rationale: str = ""


@dataclass(frozen=True, slots=True)
class BlindReplaySessionSummaryView:
    """Leak-free session summary metadata for session list endpoint."""

    session_id: str
    account_id: str
    trade_ref: str
    instrument_id: int
    entry_bar_index: int
    replay_seen_watermark: int
    attempt_number: int
    is_locked: bool
    judgment_caliber: BlindReplayCaliber | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class BlindReplaySessionDetailView:
    """Anti-peeking blind replay detail response strictly sliced to current step."""

    session_id: str
    account_id: str
    trade_ref: str
    instrument_id: int
    entry_bar_index: int
    step_drafts: dict[str, dict[str, object]]
    judgment_caliber: BlindReplayCaliber | None
    step_view: BlindReplayStepView
    created_at: datetime
    updated_at: datetime


def _dumps_json(obj: object) -> str:
    return json_dumps(obj, sort_keys=True)


def _loads_str_tuple(raw: str) -> tuple[str, ...]:
    try:
        loaded: object = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(loaded, list):
        return ()
    return tuple(str(item) for item in cast(list[object], loaded))


def _loads_dict(raw: str) -> dict[str, object]:
    try:
        loaded: object = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    return cast(dict[str, object], loaded)


def _normalize_month_query(query: str) -> str:
    cleaned = query.strip()
    m_short = _SHORT_MONTH_RE.match(cleaned)
    if m_short:
        return f"20{m_short.group(1)}-{m_short.group(2)}"
    m_full = _FULL_MONTH_RE.match(cleaned)
    if m_full:
        return f"{m_full.group(1)}-{m_full.group(2)}"
    return cleaned


def _extract_study_observations(
    origin_snapshot: Mapping[str, object],
) -> tuple[StudyMonthObservationInput, ...]:
    raw_list = origin_snapshot.get("monthly_observations")
    if not isinstance(raw_list, list):
        return ()
    obs: list[StudyMonthObservationInput] = []
    for item in cast(list[object], raw_list):
        if not isinstance(item, Mapping):
            continue
        rec = cast(Mapping[str, object], item)
        month = rec.get("month")
        if not isinstance(month, str) or not month.strip():
            continue
        raw_ic = _parse_finite_float(rec.get("raw_ic"))
        post_ic = _parse_finite_float(rec.get("post_filter_ic"))
        td_raw = rec.get("trading_days")
        obs.append(
            StudyMonthObservationInput(
                month=month.strip(),
                raw_ic=raw_ic,
                post_filter_ic=post_ic,
                regime=str(rec["regime"]) if rec.get("regime") is not None else None,
                regime_reason=(
                    str(rec["regime_reason"])
                    if rec.get("regime_reason") is not None
                    else None
                ),
                trading_days=(
                    int(td_raw)
                    if isinstance(td_raw, int) and not isinstance(td_raw, bool)
                    else None
                ),
                benchmark_return=_parse_finite_float(rec.get("benchmark_return")),
                benchmark_max_drawdown=_parse_finite_float(
                    rec.get("benchmark_max_drawdown")
                ),
                q4_return=_parse_finite_float(rec.get("q4_return")),
                q5_return=_parse_finite_float(rec.get("q5_return")),
                is_unclosed=rec.get("is_unclosed") is True,
            )
        )
    return tuple(obs)


def _study_target(snapshot: Mapping[str, object]) -> str | None:
    raw = snapshot.get("target_regime")
    if isinstance(raw, str):
        target = normalize_regime_label(raw, exact=True)
        if target != "undetermined":
            return target
    return None


def _needs_study_reevaluation(
    snapshot: Mapping[str, object],
    scope: StudyValidationScope,
    pressure: tuple[str, ...],
) -> bool:
    if pressure and "validation_excluded_months" not in snapshot:
        return True
    if snapshot.get("rule_version") != REGIME_RULE_VERSION:
        return True
    return (
        scope in {"failed_only", "all_target_regime"}
        and _study_target(snapshot) is None
    )


def _study_exclusions(snapshot: Mapping[str, object]) -> tuple[str, ...]:
    raw = snapshot.get("validation_excluded_months", [])
    if not isinstance(raw, list) or any(not isinstance(m, str) for m in raw):
        raise AppValidationError(
            "invalid validation_excluded_months", error_code="STUDY_DRAFT_INVALID"
        )
    return tuple(raw)


def _validate_study_snapshot_observations(
    origin_snapshot: Mapping[str, object],
) -> None:
    """Reject duplicate or malformed monthly observation rows on write."""
    if "target_regime" in origin_snapshot and _study_target(origin_snapshot) is None:
        raise AppValidationError(
            "invalid target_regime", error_code="STUDY_DRAFT_INVALID"
        )
    excluded = _study_exclusions(origin_snapshot)
    raw_dir = origin_snapshot.get("direction_sign")
    if raw_dir is not None and (isinstance(raw_dir, bool) or raw_dir not in (1, -1)):
        raise AppValidationError(
            f"origin_snapshot.direction_sign must be 1 or -1, got {raw_dir!r}",
            error_code="STUDY_DRAFT_INVALID",
        )
    raw_list = origin_snapshot.get("monthly_observations")
    if raw_list is None and not excluded:
        return
    if not isinstance(raw_list, list):
        raise AppValidationError(
            "origin_snapshot.monthly_observations must be a list",
            error_code="STUDY_DRAFT_INVALID",
        )
    seen: set[str] = set()
    for item in cast(list[object], raw_list):
        if not isinstance(item, Mapping):
            raise AppValidationError(
                "origin_snapshot.monthly_observations entries must be objects",
                error_code="STUDY_DRAFT_INVALID",
            )
        rec = cast(Mapping[str, object], item)
        month = rec.get("month")
        if not isinstance(month, str) or not _FULL_MONTH_RE.match(month.strip()):
            raise AppValidationError(
                f"invalid monthly_observations month: {month!r}",
                error_code="STUDY_DRAFT_INVALID",
            )
        norm_m = month.strip()
        if norm_m in seen:
            raise AppValidationError(
                f"duplicate observation month rejected: {norm_m}",
                error_code="STUDY_DRAFT_INVALID",
            )
        seen.add(norm_m)
        raw_unclosed = rec.get("is_unclosed")
        if raw_unclosed is not None and not isinstance(raw_unclosed, bool):
            raise AppValidationError(
                f"monthly_observations[{norm_m}].is_unclosed must be bool",
                error_code="STUDY_DRAFT_INVALID",
            )
    if len(set(excluded)) != len(excluded) or not set(excluded).issubset(seen):
        raise AppValidationError(
            "validation exclusions must be distinct observation months",
            error_code="STUDY_DRAFT_INVALID",
        )


def _serialize_bars(bars: Sequence[BlindReplayBar]) -> str:
    return _dumps_json(
        [
            {
                "bar_index": b.bar_index,
                "timestamp": b.timestamp,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
            }
            for b in bars
        ]
    )


def _strict_str(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AppValidationError(
            f"{field} must be a non-empty string",
            error_code="RESEARCH_WORKSPACE_INVALID",
        )
    return value


def _strict_int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AppValidationError(
            f"{field} must be an integer",
            error_code="RESEARCH_WORKSPACE_INVALID",
        )
    return value


def _strict_float(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        raise AppValidationError(
            f"{field} must be a finite number",
            error_code="RESEARCH_WORKSPACE_INVALID",
        )
    out = float(value)
    if not math.isfinite(out):
        raise AppValidationError(
            f"{field} must be a finite number",
            error_code="RESEARCH_WORKSPACE_INVALID",
        )
    return out


def _strict_optional_float(value: object, *, field: str) -> float | None:
    if value is None:
        return None
    return _strict_float(value, field=field)


def _strict_optional_str(value: object, *, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AppValidationError(
            f"{field} must be a string or None",
            error_code="RESEARCH_WORKSPACE_INVALID",
        )
    return value


def _parse_bar_mapping(rec: Mapping[str, object]) -> BlindReplayBar:
    return BlindReplayBar(
        bar_index=_strict_int(rec.get("bar_index"), field="bar_index"),
        timestamp=_strict_str(rec.get("timestamp"), field="timestamp"),
        open=_strict_float(rec.get("open"), field="open"),
        high=_strict_float(rec.get("high"), field="high"),
        low=_strict_float(rec.get("low"), field="low"),
        close=_strict_float(rec.get("close"), field="close"),
        volume=(
            0.0
            if "volume" not in rec or rec["volume"] is None
            else _strict_float(rec["volume"], field="volume")
        ),
    )


def _coerce_replay_bars(
    bars: Sequence[BlindReplayBar | BlindReplayBarLike | Mapping[str, object]],
) -> tuple[BlindReplayBar, ...]:
    out: list[BlindReplayBar] = []
    for item in bars:
        if isinstance(item, BlindReplayBar):
            out.append(item)
        elif isinstance(item, Mapping):
            out.append(_parse_bar_mapping(item))
        elif isinstance(item, BlindReplayBarLike):
            out.append(
                BlindReplayBar(
                    bar_index=_strict_int(item.bar_index, field="bar_index"),
                    timestamp=_strict_str(item.timestamp, field="timestamp"),
                    open=_strict_float(item.open, field="open"),
                    high=_strict_float(item.high, field="high"),
                    low=_strict_float(item.low, field="low"),
                    close=_strict_float(item.close, field="close"),
                    volume=_strict_float(item.volume, field="volume"),
                )
            )
        else:
            raise AppCommandError(
                "unsupported blind replay bar payload",
                code="BLIND_REPLAY_INVALID_BARS",
            )
    return tuple(out)


def _coerce_monthly_points(
    points: Sequence[
        MonthlyReturnPoint | MonthlyReturnPointLike | Mapping[str, object]
    ],
) -> tuple[MonthlyReturnPoint, ...]:
    out: list[MonthlyReturnPoint] = []
    for item in points:
        if isinstance(item, MonthlyReturnPoint):
            out.append(item)
        elif isinstance(item, Mapping):
            out.append(
                MonthlyReturnPoint(
                    month=_strict_str(item.get("month"), field="month"),
                    q5_return=_strict_float(item.get("q5_return"), field="q5_return"),
                    q4_return=_strict_optional_float(
                        item.get("q4_return"), field="q4_return"
                    ),
                    benchmark_return=_strict_optional_float(
                        item.get("benchmark_return"), field="benchmark_return"
                    ),
                    rank_ic=_strict_optional_float(
                        item.get("rank_ic"), field="rank_ic"
                    ),
                    regime=_strict_optional_str(item.get("regime"), field="regime"),
                )
            )
        elif isinstance(item, MonthlyReturnPointLike):
            out.append(
                MonthlyReturnPoint(
                    month=_strict_str(item.month, field="month"),
                    q5_return=_strict_float(item.q5_return, field="q5_return"),
                    q4_return=_strict_optional_float(item.q4_return, field="q4_return"),
                    benchmark_return=_strict_optional_float(
                        item.benchmark_return, field="benchmark_return"
                    ),
                    rank_ic=_strict_optional_float(item.rank_ic, field="rank_ic"),
                    regime=_strict_optional_str(item.regime, field="regime"),
                )
            )
        else:
            raise AppValidationError(
                "unsupported monthly return point payload",
                error_code="CONCENTRATION_ABLATION_INVALID",
            )
    return tuple(out)


def _deserialize_bars(raw: str) -> tuple[BlindReplayBar, ...]:
    try:
        loaded: object = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(loaded, list):
        return ()
    bars: list[BlindReplayBar] = []
    for item in cast(list[object], loaded):
        if isinstance(item, Mapping):
            bars.append(_parse_bar_mapping(cast(Mapping[str, object], item)))
    return tuple(bars)


def _deserialize_locked_decision(
    raw: str | None,
) -> BlindReplayLockedDecision | None:
    if raw is None:
        return None
    data = _loads_dict(raw)
    if not data:
        return None
    return BlindReplayLockedDecision(
        decision_step=int(cast(int, data["decision_step"])),
        action=cast(BlindReplayDecisionAction, str(data["action"])),
        rationale=str(data.get("rationale", "")),
        locked_at=str(data.get("locked_at", "")),
    )


def _deserialize_outcome(raw: str | None) -> BlindReplayOutcome | None:
    if raw is None:
        return None
    data = _loads_dict(raw)
    if not data:
        return None
    raw_future = data.get("future_bars", [])
    future_bars: list[BlindReplayBar] = []
    if isinstance(raw_future, list):
        for item in cast(list[object], raw_future):
            if isinstance(item, Mapping):
                future_bars.append(_parse_bar_mapping(cast(Mapping[str, object], item)))
    subsequent_rate = (
        float(cast(float | int, data["subsequent_return_rate"]))
        if "subsequent_return_rate" in data
        else float(cast(float | int, data["subsequent_return_pct"])) / 100.0
    )
    action_rate = (
        float(cast(float | int, data["action_return_rate"]))
        if "action_return_rate" in data
        else float(cast(float | int, data["action_return_pct"])) / 100.0
    )
    return BlindReplayOutcome(
        decision_step=int(cast(int, data["decision_step"])),
        decision_price=float(cast(float | int, data["decision_price"])),
        final_price=float(cast(float | int, data["final_price"])),
        max_favorable_price=float(cast(float | int, data["max_favorable_price"])),
        max_adverse_price=float(cast(float | int, data["max_adverse_price"])),
        subsequent_return_rate=subsequent_rate,
        action_return_rate=action_rate,
        future_bars=tuple(future_bars),
    )


def _serialize_outcome(outcome: BlindReplayOutcome) -> str:
    return _dumps_json(
        {
            "decision_step": outcome.decision_step,
            "decision_price": outcome.decision_price,
            "final_price": outcome.final_price,
            "max_favorable_price": outcome.max_favorable_price,
            "max_adverse_price": outcome.max_adverse_price,
            "subsequent_return_rate": outcome.subsequent_return_rate,
            "action_return_rate": outcome.action_return_rate,
            "future_bars": [
                {
                    "bar_index": b.bar_index,
                    "timestamp": b.timestamp,
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "volume": b.volume,
                }
                for b in outcome.future_bars
            ],
        }
    )


class BlindReplayIntradayBarLoader(Protocol):
    """Read-only callback loading cached 5m intraday bars for blind replay."""

    def __call__(
        self,
        *,
        instrument_id: int,
        ticker: str,
        start_date: date | None,
        end_date: date | None,
        as_of_date: date,
    ) -> tuple[BlindReplayBar, ...]:
        """Return cached 5m intraday bars for the requested instrument/window."""
        ...


class ResearchWorkspaceService:
    """Orchestrates N3C study drafts, hypotheses, evidence, notes, ablation & replay."""

    def __init__(
        self,
        *,
        research_store: ResearchWorkspaceStorePort,
        factor_lab: FactorLabService,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
        clock_fn: Callable[[], datetime] | None = None,
        intraday_bar_loader: BlindReplayIntradayBarLoader | None = None,
    ) -> None:
        self._store = research_store
        self._factor_lab = factor_lab
        self._lake = lake_query
        self._reference_store = lake_query.reference_store
        self._catalog_store = catalog_store
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)
        self._intraday_bar_loader = intraday_bar_loader
        self._replay_lock = threading.RLock()

    def _apply_month_closure_to_observations(
        self,
        observations: tuple[StudyMonthObservationInput, ...],
        *,
        date_end_iso: str,
    ) -> tuple[StudyMonthObservationInput, ...]:
        """Mark undetermined boundary month observations as unclosed mid-month."""
        if not observations or not date_end_iso:
            return observations
        try:
            end_dt = date.fromisoformat(date_end_iso[:10])
        except ValueError:
            return observations
        end_ym = f"{end_dt.year:04d}-{end_dt.month:02d}"
        cal_month_last = date(
            end_dt.year,
            end_dt.month,
            calendar.monthrange(end_dt.year, end_dt.month)[1],
        )
        open_days = self._reference_store.list_trading_days(
            date(end_dt.year, end_dt.month, 1),
            cal_month_last,
        )
        last_open_day = open_days[-1] if open_days else cal_month_last
        if end_dt >= last_open_day:
            return observations
        return tuple(
            replace(o, is_unclosed=True)
            if (
                o.month == end_ym
                and not o.is_unclosed
                and normalize_regime_label(o.regime) == "undetermined"
            )
            else o
            for o in observations
        )

    def _hydrate_study_draft(
        self, record: ResearchStudyDraftRecord
    ) -> ResearchStudyDraftView:
        ablated = _loads_str_tuple(record.ablated_months_json)
        obs_months = _loads_str_tuple(record.observation_months_json)
        snapshot = _loads_dict(record.origin_snapshot_json)
        obs_inputs = self._apply_month_closure_to_observations(
            _extract_study_observations(snapshot),
            date_end_iso=record.date_end,
        )
        raw_dir = snapshot.get("direction_sign")
        if raw_dir is None or (raw_dir == 1 and not isinstance(raw_dir, bool)):
            direction_sign = 1
        elif raw_dir == -1 and not isinstance(raw_dir, bool):
            direction_sign = -1
        else:
            raise AppValidationError(
                f"invalid direction_sign in study draft {record.study_id}: {raw_dir!r}",
                error_code="STUDY_DRAFT_INVALID",
            )
        raw_rule_ver = snapshot.get("rule_version")
        rule_version = (
            raw_rule_ver.strip()
            if isinstance(raw_rule_ver, str) and raw_rule_ver.strip()
            else None
        )
        target = _study_target(snapshot)
        requires_reevaluation = _needs_study_reevaluation(
            snapshot, record.validation_scope, ablated
        )
        try:
            scope_eval = (
                evaluate_study_validation_scope(
                    obs_inputs,
                    validation_scope=record.validation_scope,
                    ablated_months=_study_exclusions(snapshot),
                    target_regime=target or "undetermined",
                    direction_sign=direction_sign,
                    rule_version=rule_version,
                )
                if obs_inputs and not requires_reevaluation
                else None
            )
        except ValueError as exc:
            raise AppValidationError(
                str(exc),
                error_code="STUDY_DRAFT_INVALID",
            ) from exc
        return ResearchStudyDraftView(
            study_id=record.study_id,
            preset_key=record.preset_key,
            formula=record.formula,
            universe_scope=record.universe_scope,
            date_start=record.date_start,
            date_end=record.date_end,
            cost_bps=record.cost_bps,
            question_type=record.question_type,
            regime_highlight=record.regime_highlight,
            validation_scope=record.validation_scope,
            ablated_months=ablated,
            observation_months=tuple(
                sorted(set(obs_months).union(o.month for o in obs_inputs))
            ),
            active_month=record.active_month,
            trial_max_weight=record.trial_max_weight,
            checked_at=record.checked_at,
            origin_snapshot=snapshot,
            updated_at=record.updated_at,
            scope_evaluation=scope_eval,
            requires_reevaluation=requires_reevaluation,
        )

    def list_study_drafts(
        self,
        *,
        preset_key: str | None = None,
        month_query: str | None = None,
    ) -> tuple[ResearchStudyDraftView, ...]:
        """List study drafts with optional ``preset_key`` and ``⌘K`` month filter."""
        records = self._store.list_study_drafts(preset_key=preset_key)
        hydrated = [self._hydrate_study_draft(r) for r in records]
        if month_query and month_query.strip():
            norm = _normalize_month_query(month_query)
            hydrated = [
                d
                for d in hydrated
                if (d.active_month is not None and norm in d.active_month)
                or any(norm in m for m in d.observation_months)
                or any(norm in m for m in d.ablated_months)
            ]
        return tuple(hydrated)

    def get_study_draft(self, study_id: str) -> ResearchStudyDraftView:
        """Read one study draft with evaluated scope."""
        rec = self._store.get_study_draft(study_id)
        if rec is None:
            raise AppNotFoundError(f"research study draft not found: {study_id}")
        return self._hydrate_study_draft(rec)

    def create_study_draft(
        self, command: CreateStudyDraftCommand
    ) -> ResearchStudyDraftView:
        """Create and persist a research study draft."""
        if not command.formula.strip():
            raise AppCommandError(
                "formula must be non-empty", code="STUDY_DRAFT_INVALID"
            )
        if command.origin_snapshot:
            _validate_study_snapshot_observations(command.origin_snapshot)
        study_id = (command.study_id or f"study:{uuid4().hex[:16]}").strip()
        rec = ResearchStudyDraftRecord(
            study_id=study_id,
            preset_key=command.preset_key.strip() or "custom",
            formula=command.formula.strip(),
            universe_scope=command.universe_scope.strip() or "all",
            date_start=command.date_start.strip(),
            date_end=command.date_end.strip(),
            cost_bps=float(command.cost_bps),
            question_type=command.question_type,
            regime_highlight=command.regime_highlight,
            validation_scope=command.validation_scope,
            ablated_months_json=_dumps_json(list(command.ablated_months)),
            observation_months_json=_dumps_json(list(command.observation_months)),
            active_month=command.active_month,
            trial_max_weight=command.trial_max_weight,
            checked_at=command.checked_at,
            origin_snapshot_json=_dumps_json(dict(command.origin_snapshot or {})),
            updated_at=self._clock_fn(),
        )
        saved = self._store.upsert_study_draft(rec, create_only=True)
        if saved is None:
            raise AppConflictError(
                "草稿编号已存在。请另存为新草稿", code="STUDY_DRAFT_ALREADY_EXISTS"
            )
        return self._hydrate_study_draft(saved)

    def update_study_draft(
        self,
        study_id: str,
        command: UpdateStudyDraftCommand,
    ) -> ResearchStudyDraftView:
        """Update an existing research study draft in place."""
        existing = self._store.get_study_draft(study_id)
        if existing is None:
            raise AppNotFoundError(f"research study draft not found: {study_id}")
        existing_snap = _loads_dict(existing.origin_snapshot_json)
        next_snap = (
            existing_snap
            if command.origin_snapshot is None
            else command.origin_snapshot
        )
        if command.origin_snapshot is not None:
            _validate_study_snapshot_observations(command.origin_snapshot)
        if _needs_study_reevaluation(
            existing_snap,
            existing.validation_scope,
            _loads_str_tuple(existing.ablated_months_json),
        ) or _needs_study_reevaluation(
            next_snap,
            command.validation_scope or existing.validation_scope,
            command.ablated_months
            if command.ablated_months is not None
            else _loads_str_tuple(existing.ablated_months_json),
        ):
            raise AppConflictError(
                f"study draft {study_id} lacks validation provenance and is read-only "
                "until re-evaluated as a new draft under regime_rule_v1",
                code="STUDY_DRAFT_REEVALUATION_REQUIRED",
            )
        updated = ResearchStudyDraftRecord(
            study_id=existing.study_id,
            preset_key=existing.preset_key,
            formula=(
                command.formula.strip()
                if command.formula is not None
                else existing.formula
            ),
            universe_scope=(
                command.universe_scope.strip()
                if command.universe_scope is not None
                else existing.universe_scope
            ),
            date_start=(
                command.date_start.strip()
                if command.date_start is not None
                else existing.date_start
            ),
            date_end=(
                command.date_end.strip()
                if command.date_end is not None
                else existing.date_end
            ),
            cost_bps=(
                float(command.cost_bps)
                if command.cost_bps is not None
                else existing.cost_bps
            ),
            question_type=(
                command.question_type
                if command.question_type is not None
                else existing.question_type
            ),
            regime_highlight=(
                command.regime_highlight
                if command.regime_highlight is not None
                else existing.regime_highlight
            ),
            validation_scope=(
                command.validation_scope
                if command.validation_scope is not None
                else existing.validation_scope
            ),
            ablated_months_json=(
                _dumps_json(list(command.ablated_months))
                if command.ablated_months is not None
                else existing.ablated_months_json
            ),
            observation_months_json=(
                _dumps_json(list(command.observation_months))
                if command.observation_months is not None
                else existing.observation_months_json
            ),
            active_month=(
                command.active_month
                if command.active_month is not None
                else existing.active_month
            ),
            trial_max_weight=(
                command.trial_max_weight
                if command.trial_max_weight is not None
                else existing.trial_max_weight
            ),
            checked_at=(
                command.checked_at
                if command.checked_at is not None
                else existing.checked_at
            ),
            origin_snapshot_json=(
                _dumps_json(dict(command.origin_snapshot))
                if command.origin_snapshot is not None
                else existing.origin_snapshot_json
            ),
            updated_at=self._clock_fn(),
        )
        self._store.upsert_study_draft(updated)
        return self._hydrate_study_draft(updated)

    def delete_study_draft(self, study_id: str) -> bool:
        """Delete one study draft; raise AppNotFoundError if absent."""
        if not self._store.delete_study_draft(study_id):
            raise AppNotFoundError(f"research study draft not found: {study_id}")
        return True

    def list_falsified_hypotheses(self) -> tuple[FalsifiedHypothesisRecord, ...]:
        """List archived falsified factor hypotheses."""
        return self._store.list_falsified_hypotheses()

    def create_falsified_hypothesis(
        self, command: CreateFalsifiedHypothesisCommand
    ) -> FalsifiedHypothesisRecord:
        """Archive a falsified hypothesis."""
        if not command.formula.strip() or not command.evidence_summary.strip():
            raise AppCommandError(
                "formula and evidence_summary must be non-empty",
                code="FALSIFIED_HYPOTHESIS_INVALID",
            )
        now = self._clock_fn()
        rec = FalsifiedHypothesisRecord(
            hypothesis_id=(command.hypothesis_id or f"hyp:{uuid4().hex[:16]}").strip(),
            formula=command.formula.strip(),
            universe_scope=command.universe_scope.strip() or "all",
            evidence_summary=command.evidence_summary.strip(),
            archived_date=(command.archived_date or now.date().isoformat()).strip(),
            created_at=now,
        )
        return self._store.save_falsified_hypothesis(rec)

    def delete_falsified_hypothesis(self, hypothesis_id: str) -> bool:
        """Delete one falsified hypothesis; raise AppNotFoundError if absent."""
        if not self._store.delete_falsified_hypothesis(hypothesis_id):
            raise AppNotFoundError(f"falsified hypothesis not found: {hypothesis_id}")
        return True

    def list_comparison_evidences(
        self,
        *,
        baseline_run_id: str | None = None,
        variant_run_id: str | None = None,
    ) -> tuple[SavedComparisonEvidenceRecord, ...]:
        """List saved backtest comparison evidences."""
        return self._store.list_comparison_evidences(
            baseline_run_id=baseline_run_id,
            variant_run_id=variant_run_id,
        )

    def create_comparison_evidence(
        self, command: CreateSavedComparisonEvidenceCommand
    ) -> SavedComparisonEvidenceRecord:
        """Save a backtest comparison evidence receipt."""
        if not command.baseline_run_id.strip() or not command.variant_run_id.strip():
            raise AppCommandError(
                "baseline_run_id and variant_run_id are required",
                code="COMPARISON_EVIDENCE_INVALID",
            )
        rec = SavedComparisonEvidenceRecord(
            evidence_id=(command.evidence_id or f"evi:{uuid4().hex[:16]}").strip(),
            baseline_run_id=command.baseline_run_id.strip(),
            variant_run_id=command.variant_run_id.strip(),
            active_tab=command.active_tab.strip() or "overview",
            cursor_date=command.cursor_date,
            zoom_start=command.zoom_start,
            zoom_end=command.zoom_end,
            snapshot_readings_json=_dumps_json(dict(command.snapshot_readings or {})),
            user_judgment=command.user_judgment.strip(),
            created_at=self._clock_fn(),
        )
        return self._store.save_comparison_evidence(rec)

    def delete_comparison_evidence(self, evidence_id: str) -> bool:
        """Delete one saved comparison evidence; raise AppNotFoundError if absent."""
        if not self._store.delete_comparison_evidence(evidence_id):
            raise AppNotFoundError(f"comparison evidence not found: {evidence_id}")
        return True

    def compute_concentration_ablation(
        self, request: ConcentrationAblationRequest
    ) -> ConcentrationAblationOutput:
        """Compute Top-K monthly concentration ablation & Q4/Q5 inversions."""
        points: tuple[MonthlyReturnPoint, ...]
        try:
            if request.monthly_points is not None:
                points = _coerce_monthly_points(request.monthly_points)
            elif (
                request.expression is not None
                and request.start_date is not None
                and request.end_date is not None
            ):
                clock = QueryClock.post_close(request.as_of_date or request.end_date)
                asset_cls = "etf" if request.asset_class == "etf" else "stock"
                evaluated = self._factor_lab.evaluate(
                    FactorEvaluationRequest(
                        expression=request.expression,
                        clock=clock,
                        start_date=request.start_date,
                        end_date=request.end_date,
                        asset_class=asset_cls,
                    )
                )
                points = _derive_monthly_points_from_diagnostics(evaluated.diagnostics)
            else:
                raise AppCommandError(
                    "provide either monthly_points or "
                    "(expression, start_date, end_date)",
                    code="CONCENTRATION_ABLATION_INVALID",
                )

            ablation = compute_top_k_concentration_ablation(
                points,
                top_k=request.top_k,
                explicit_ablated_months=request.explicit_ablated_months,
            )
            inversions = detect_q4_q5_inversions(
                points,
                min_inversion_gap=request.min_inversion_gap,
            )
        except FactorValidationError as exc:
            raise AppValidationError(
                str(exc),
                error_code=exc.error_code,
                details=dict(exc.details) if exc.details else None,
            ) from exc
        except ValueError as exc:
            raise AppValidationError(
                str(exc),
                error_code="CONCENTRATION_ABLATION_INVALID",
            ) from exc
        return ConcentrationAblationOutput(
            ablation=ablation,
            q4_q5_inversions=inversions,
        )

    def list_private_notes(
        self,
        *,
        snapshot_as_of_date: str | None = None,
        subject_type: str | None = None,
        subject_id: str | None = None,
    ) -> tuple[PrivateResearchNoteRecord, ...]:
        """List private research notes filtered by snapshot date and/or subject."""
        return self._store.list_private_notes(
            snapshot_as_of_date=snapshot_as_of_date,
            subject_type=subject_type,
            subject_id=subject_id,
        )

    def create_private_note(
        self, command: CreatePrivateNoteCommand
    ) -> PrivateResearchNoteRecord:
        """Create a snapshot-bound private note (writable even in historical mode)."""
        try:
            snap_iso = date.fromisoformat(
                command.snapshot_as_of_date.strip()
            ).isoformat()
        except ValueError as exc:
            raise AppCommandError(
                "snapshot_as_of_date must be YYYY-MM-DD",
                code="PRIVATE_NOTE_INVALID",
            ) from exc
        if not command.content.strip():
            raise AppCommandError(
                "content must be non-empty", code="PRIVATE_NOTE_INVALID"
            )
        rec = PrivateResearchNoteRecord(
            note_id=(command.note_id or f"note:{uuid4().hex[:16]}").strip(),
            snapshot_as_of_date=snap_iso,
            subject_type=command.subject_type.strip() or "general",
            subject_id=command.subject_id.strip(),
            content=command.content.strip(),
            updated_at=self._clock_fn(),
        )
        return self._store.upsert_private_note(rec)

    def update_private_note(
        self,
        note_id: str,
        command: UpdatePrivateNoteCommand,
    ) -> PrivateResearchNoteRecord:
        """Update an existing snapshot-bound private research note."""
        existing = self._store.get_private_note(note_id)
        if existing is None:
            raise AppNotFoundError(f"private research note not found: {note_id}")
        if not command.content.strip():
            raise AppCommandError(
                "content must be non-empty", code="PRIVATE_NOTE_INVALID"
            )
        snap_date = existing.snapshot_as_of_date
        if command.snapshot_as_of_date is not None:
            try:
                snap_date = date.fromisoformat(
                    command.snapshot_as_of_date.strip()
                ).isoformat()
            except ValueError as exc:
                raise AppCommandError(
                    "snapshot_as_of_date must be YYYY-MM-DD",
                    code="PRIVATE_NOTE_INVALID",
                ) from exc
        updated = PrivateResearchNoteRecord(
            note_id=existing.note_id,
            snapshot_as_of_date=snap_date,
            subject_type=existing.subject_type,
            subject_id=existing.subject_id,
            content=command.content.strip(),
            updated_at=self._clock_fn(),
        )
        return self._store.upsert_private_note(updated)

    def delete_private_note(self, note_id: str) -> bool:
        """Delete one private research note; raise AppNotFoundError if absent."""
        if not self._store.delete_private_note(note_id):
            raise AppNotFoundError(f"private research note not found: {note_id}")
        return True

    def _latest_lake_date(self) -> date | None:
        for key in ("eq_bar_daily", "etf_bar_daily"):
            wm = self._catalog_store.get_watermark(key)
            if wm is not None and wm.latest_business_date is not None:
                return wm.latest_business_date
        _, cal_max = self._reference_store.calendar_bounds()
        return cal_max

    def _load_lake_bars_for_replay(
        self, command: CreateBlindReplaySessionCommand
    ) -> tuple[BlindReplayBar, ...]:
        cutoff_date = (
            command.as_of_date
            or command.end_date
            or self._latest_lake_date()
            or self._clock_fn().date()
        )
        inst_meta = next(
            (
                row
                for row in self._reference_store.list_instruments()
                if int(row.instrument_id) == command.instrument_id
            ),
            None,
        )
        ts_code = inst_meta.vendor_code if inst_meta is not None else ""
        is_etf = inst_meta is not None and str(inst_meta.asset_class).lower() == "etf"

        # With automatic positioning, start_date is the trade's entry day.
        # Warm-up bars and later cache hits cannot replace that observation.
        def covers_entry(bars: Sequence[BlindReplayBar]) -> bool:
            if command.start_date is None or command.entry_bar_index != 0:
                return True
            target = command.start_date.isoformat()
            return any(bar.timestamp[:10] == target for bar in bars)

        # 1. Prefer locally cached 5-minute intraday bars when available.
        if self._intraday_bar_loader is not None and ts_code:
            warmup_start = (
                command.start_date - timedelta(days=7)
                if command.start_date is not None
                else None
            )
            intraday_bars = self._intraday_bar_loader(
                instrument_id=command.instrument_id,
                ticker=ts_code,
                start_date=warmup_start,
                end_date=command.end_date,
                as_of_date=cutoff_date,
            )
            if intraday_bars and covers_entry(intraday_bars):
                return intraday_bars

        # 2. Fallback to Lake daily bars (etf_bar_daily & eq_bar_daily).
        clock = QueryClock.post_close(cutoff_date)
        dataset_order = (
            ("etf_bar_daily", "eq_bar_daily")
            if is_etf
            else ("eq_bar_daily", "etf_bar_daily")
        )
        warmup_start = (
            command.start_date - timedelta(days=10)
            if command.start_date is not None
            else None
        )
        for dataset_key in dataset_order:
            try:
                df = self._lake.query(
                    dataset_key,
                    clock=clock,
                    start_date=warmup_start,
                    end_date=command.end_date,
                    instrument_ids=[command.instrument_id],
                )
            except (FileNotFoundError, LookupError, OSError):
                continue
            if df.is_empty():
                continue
            rows = df.sort("trade_date").to_dicts()
            daily_bars = tuple(
                BlindReplayBar(
                    bar_index=idx,
                    timestamp=str(row["trade_date"]),
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row.get("volume") or 0.0),
                )
                for idx, row in enumerate(rows)
            )
            return daily_bars if covers_entry(daily_bars) else ()
        return ()

    @staticmethod
    def _resolve_entry_bar_index(
        *,
        bars: Sequence[BlindReplayBar],
        command: CreateBlindReplaySessionCommand,
    ) -> int:
        if command.bars is not None:
            return command.entry_bar_index
        if command.start_date is not None and command.entry_bar_index >= 0:
            target_iso = command.start_date.isoformat()
            if (
                command.entry_bar_index == 0
                or command.entry_bar_index >= len(bars)
                or bars[command.entry_bar_index].timestamp[:10] < target_iso
            ):
                for idx, bar in enumerate(bars):
                    if bar.timestamp[:10] >= target_iso:
                        return idx
        return command.entry_bar_index

    def _build_session_detail(
        self,
        rec: BlindReplaySessionRecord,
        *,
        step_view: BlindReplayStepView,
    ) -> BlindReplaySessionDetailView:
        raw_drafts = _loads_dict(rec.step_drafts_json)
        drafts: dict[str, dict[str, object]] = {
            k: cast(dict[str, object], v)
            for k, v in raw_drafts.items()
            if isinstance(v, dict)
        }
        return BlindReplaySessionDetailView(
            session_id=rec.session_id,
            account_id=rec.account_id,
            trade_ref=rec.trade_ref,
            instrument_id=rec.instrument_id,
            entry_bar_index=rec.entry_bar_index,
            step_drafts=drafts,
            judgment_caliber=rec.judgment_caliber,
            step_view=step_view,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )

    def list_blind_replay_sessions(
        self,
        *,
        account_id: str | None = None,
        instrument_id: int | None = None,
    ) -> tuple[BlindReplaySessionSummaryView, ...]:
        """List blind replay summaries without leaking future bars or outcomes."""
        rows = self._store.list_blind_replay_sessions(
            account_id=account_id,
            instrument_id=instrument_id,
        )
        return tuple(
            BlindReplaySessionSummaryView(
                session_id=r.session_id,
                account_id=r.account_id,
                trade_ref=r.trade_ref,
                instrument_id=r.instrument_id,
                entry_bar_index=r.entry_bar_index,
                replay_seen_watermark=r.replay_seen_watermark,
                attempt_number=r.attempt_number,
                is_locked=r.locked_decision_json is not None,
                judgment_caliber=r.judgment_caliber,
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
            for r in rows
        )

    def create_blind_replay_session(
        self, command: CreateBlindReplaySessionCommand
    ) -> BlindReplaySessionDetailView:
        """Create a blind replay session and return strictly sliced initial bars."""
        if is_consolidated_manual_account_id(command.account_id):
            raise AppCommandError(
                "ALL_MANUAL is a virtual consolidated read-only view and "
                "cannot be mutated",
                code="CONSOLIDATED_ACCOUNT_READ_ONLY",
            )
        with self._replay_lock:
            session_id = (command.session_id or f"br:{uuid4().hex[:16]}").strip()
            if (
                command.session_id is not None
                and self._store.get_blind_replay_session(session_id) is not None
            ):
                raise AppConflictError(
                    f"blind replay session already exists: {session_id}",
                    code="BLIND_REPLAY_SESSION_EXISTS",
                )
            if command.bars is not None:
                try:
                    bars = _coerce_replay_bars(command.bars)
                except (AppValidationError, ValueError) as exc:
                    raise AppCommandError(
                        str(exc), code="BLIND_REPLAY_INVALID_BARS"
                    ) from exc
            else:
                bars = self._load_lake_bars_for_replay(command)
            if not bars:
                raise AppCommandError(
                    "blind replay session requires at least one bar",
                    code="BLIND_REPLAY_NO_BARS",
                )
            entry_idx = self._resolve_entry_bar_index(bars=bars, command=command)
            if entry_idx < 0 or entry_idx >= len(bars):
                max_idx = len(bars) - 1
                msg = f"entry_bar_index {entry_idx} out of range 0..{max_idx}"
                raise AppCommandError(msg, code="BLIND_REPLAY_INVALID_STEP")
            now = self._clock_fn()
            try:
                step_view = advance_or_rewind_step(
                    bars,
                    requested_step=entry_idx,
                    current_watermark=entry_idx,
                    attempt_number=1,
                    locked_decision=None,
                    revealed_outcome=None,
                )
            except ValueError as exc:
                raise AppCommandError(
                    str(exc), code="BLIND_REPLAY_INVALID_STEP"
                ) from exc
            meta = self._reference_store.get_instrument(command.instrument_id)
            rec = BlindReplaySessionRecord(
                session_id=session_id,
                account_id=command.account_id.strip(),
                trade_ref=command.trade_ref.strip(),
                instrument_id=command.instrument_id,
                ticker=meta.vendor_code if meta is not None else "",
                entry_bar_index=entry_idx,
                replay_seen_watermark=step_view.replay_seen_watermark,
                step_drafts_json="{}",
                locked_decision_json=None,
                judgment_caliber=None,
                revealed_outcome_json=None,
                bars_snapshot_json=_serialize_bars(bars),
                attempt_number=1,
                created_at=now,
                updated_at=now,
            )
            saved = self._store.upsert_blind_replay_session(rec)
            return self._build_session_detail(saved, step_view=step_view)

    def step_blind_replay_session(
        self,
        session_id: str,
        command: StepBlindReplayCommand,
    ) -> BlindReplaySessionDetailView:
        """Advance/rewind step with monotonic watermark & zero future leakage."""
        with self._replay_lock:
            rec = self._store.get_blind_replay_session(session_id)
            if rec is None:
                raise AppNotFoundError(f"blind replay session not found: {session_id}")
            bars = _deserialize_bars(rec.bars_snapshot_json)
            locked_dec = _deserialize_locked_decision(rec.locked_decision_json)
            outcome = _deserialize_outcome(rec.revealed_outcome_json)

            try:
                step_view = advance_or_rewind_step(
                    bars,
                    requested_step=command.requested_step,
                    current_watermark=rec.replay_seen_watermark,
                    attempt_number=rec.attempt_number,
                    locked_decision=locked_dec,
                    revealed_outcome=outcome,
                )
            except ValueError as exc:
                raise AppCommandError(
                    str(exc), code="BLIND_REPLAY_INVALID_STEP"
                ) from exc

            drafts = _loads_dict(rec.step_drafts_json)
            if command.draft_action is not None or command.draft_note is not None:
                if command.draft_step_index is not None:
                    if command.draft_step_index < 0 or command.draft_step_index >= len(
                        bars
                    ):
                        raise AppCommandError(
                            f"draft_step_index {command.draft_step_index} out of range",
                            code="BLIND_REPLAY_INVALID_STEP",
                        )
                    key = str(command.draft_step_index)
                else:
                    key = str(command.requested_step)
                existing_step = (
                    dict(cast(dict[str, object], drafts[key]))
                    if isinstance(drafts.get(key), dict)
                    else {}
                )
                if command.draft_action is not None:
                    existing_step["action"] = command.draft_action
                if command.draft_note is not None:
                    existing_step["note"] = command.draft_note
                drafts[key] = existing_step

            updated = BlindReplaySessionRecord(
                session_id=rec.session_id,
                account_id=rec.account_id,
                trade_ref=rec.trade_ref,
                instrument_id=rec.instrument_id,
                entry_bar_index=rec.entry_bar_index,
                replay_seen_watermark=step_view.replay_seen_watermark,
                step_drafts_json=_dumps_json(drafts),
                locked_decision_json=rec.locked_decision_json,
                judgment_caliber=rec.judgment_caliber,
                revealed_outcome_json=rec.revealed_outcome_json,
                bars_snapshot_json=rec.bars_snapshot_json,
                attempt_number=rec.attempt_number,
                created_at=rec.created_at,
                updated_at=self._clock_fn(),
            )
            saved = self._store.upsert_blind_replay_session(updated)
            if saved.replay_seen_watermark != step_view.replay_seen_watermark:
                step_view = advance_or_rewind_step(
                    bars,
                    requested_step=command.requested_step,
                    current_watermark=saved.replay_seen_watermark,
                    attempt_number=saved.attempt_number,
                    locked_decision=locked_dec,
                    revealed_outcome=outcome,
                )
            return self._build_session_detail(saved, step_view=step_view)

    def lock_blind_replay_session(
        self,
        session_id: str,
        command: LockBlindReplayCommand,
    ) -> BlindReplaySessionDetailView:
        """Lock decision, record judgment_caliber, and reveal subsequent outcome."""
        with self._replay_lock:
            rec = self._store.get_blind_replay_session(session_id)
            if rec is None:
                raise AppNotFoundError(f"blind replay session not found: {session_id}")
            if rec.locked_decision_json is not None:
                raise AppConflictError(
                    "blind replay session is already locked; "
                    "call /retry to practice again",
                    code="BLIND_REPLAY_ALREADY_LOCKED",
                )
            bars = _deserialize_bars(rec.bars_snapshot_json)
            now = self._clock_fn()
            try:
                decision, caliber, outcome, new_wm = lock_blind_replay_decision(
                    bars,
                    decision_step=command.decision_step,
                    current_watermark=rec.replay_seen_watermark,
                    action=command.action,
                    rationale=command.rationale,
                    attempt_number=rec.attempt_number,
                    locked_at=now.isoformat(),
                )
            except ValueError as exc:
                raise AppCommandError(
                    str(exc), code="BLIND_REPLAY_INVALID_STEP"
                ) from exc

            step_view = advance_or_rewind_step(
                bars,
                requested_step=command.decision_step,
                current_watermark=new_wm,
                attempt_number=rec.attempt_number,
                locked_decision=decision,
                revealed_outcome=outcome,
            )
            updated = BlindReplaySessionRecord(
                session_id=rec.session_id,
                account_id=rec.account_id,
                trade_ref=rec.trade_ref,
                instrument_id=rec.instrument_id,
                entry_bar_index=rec.entry_bar_index,
                replay_seen_watermark=new_wm,
                step_drafts_json=rec.step_drafts_json,
                locked_decision_json=_dumps_json(
                    {
                        "decision_step": decision.decision_step,
                        "action": decision.action,
                        "rationale": decision.rationale,
                        "locked_at": decision.locked_at,
                    }
                ),
                judgment_caliber=caliber,
                revealed_outcome_json=_serialize_outcome(outcome),
                bars_snapshot_json=rec.bars_snapshot_json,
                attempt_number=rec.attempt_number,
                created_at=rec.created_at,
                updated_at=now,
            )
            saved = self._store.upsert_blind_replay_session(updated)
            return self._build_session_detail(saved, step_view=step_view)

    def retry_blind_replay_session(
        self, session_id: str
    ) -> BlindReplaySessionDetailView:
        """Reset lock & preset watermark to end of deck for ``retry_practice``."""
        with self._replay_lock:
            rec = self._store.get_blind_replay_session(session_id)
            if rec is None:
                raise AppNotFoundError(f"blind replay session not found: {session_id}")
            bars = _deserialize_bars(rec.bars_snapshot_json)
            if not bars:
                raise AppCommandError(
                    "blind replay session has no bars", code="BLIND_REPLAY_NO_BARS"
                )
            try:
                retry_wm, retry_attempt = prepare_retry_state(
                    total_bars=len(bars),
                    previous_watermark=rec.replay_seen_watermark,
                    previous_attempt=rec.attempt_number,
                )
                step_view = advance_or_rewind_step(
                    bars,
                    requested_step=rec.entry_bar_index,
                    current_watermark=retry_wm,
                    attempt_number=retry_attempt,
                    locked_decision=None,
                    revealed_outcome=None,
                )
            except ValueError as exc:
                raise AppCommandError(
                    str(exc), code="BLIND_REPLAY_INVALID_STEP"
                ) from exc
            updated = BlindReplaySessionRecord(
                session_id=rec.session_id,
                account_id=rec.account_id,
                trade_ref=rec.trade_ref,
                instrument_id=rec.instrument_id,
                entry_bar_index=rec.entry_bar_index,
                replay_seen_watermark=retry_wm,
                step_drafts_json=rec.step_drafts_json,
                locked_decision_json=None,
                judgment_caliber=None,
                revealed_outcome_json=None,
                bars_snapshot_json=rec.bars_snapshot_json,
                attempt_number=retry_attempt,
                created_at=rec.created_at,
                updated_at=self._clock_fn(),
            )
            saved = self._store.upsert_blind_replay_session(updated)
            return self._build_session_detail(saved, step_view=step_view)


def _derive_monthly_points_from_diagnostics(
    diagnostics: PracticalFactorDiagnostics,
) -> tuple[MonthlyReturnPoint, ...]:
    """Derive monthly top-2 quantile returns & Rank IC from diagnostics."""
    dates: Sequence[str] = diagnostics.dates
    q_nav: Mapping[int, Sequence[float | None]] = diagnostics.quantile_nav
    if not dates or not q_nav:
        return ()
    monthly_ic_map = {
        f"{m.year:04d}-{m.month:02d}": float(m.mean_ic) for m in diagnostics.monthly_ic
    }
    n_q = max(q_nav.keys(), default=None)
    top_monthly = compute_monthly_top_quantile_returns(dates, q_nav, n_quantiles=n_q)
    all_months = sorted(
        set(top_monthly.top_by_month) | set(top_monthly.second_top_by_month)
    )
    points: list[MonthlyReturnPoint] = []
    for month in all_months:
        q5_ret = top_monthly.top_by_month.get(month)
        if q5_ret is None:
            continue
        points.append(
            MonthlyReturnPoint(
                month=month,
                q5_return=q5_ret,
                q4_return=top_monthly.second_top_by_month.get(month),
                rank_ic=monthly_ic_map.get(month),
            )
        )
    return tuple(points)
