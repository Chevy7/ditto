"""Pure zero-I/O Anti-Peeking Blind Replay watermark & step-slicing state machine."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "BlindReplayBar",
    "BlindReplayDecisionAction",
    "BlindReplayLockedDecision",
    "BlindReplayOutcome",
    "BlindReplayStepView",
    "JudgmentCaliber",
    "advance_or_rewind_step",
    "lock_blind_replay_decision",
    "prepare_retry_state",
]

type BlindReplayDecisionAction = Literal["hold", "trim_half", "exit_all"]
type JudgmentCaliber = Literal[
    "first_observation",
    "rewind_review",
    "retry_practice",
]


@dataclass(frozen=True, slots=True)
class BlindReplayBar:
    """Single OHLCV bar inside an anti-peeking blind replay bar deck."""

    bar_index: int
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class BlindReplayLockedDecision:
    """Immutable trader decision locked at ``decision_step``."""

    decision_step: int
    action: BlindReplayDecisionAction
    rationale: str
    locked_at: str


@dataclass(frozen=True, slots=True)
class BlindReplayOutcome:
    """Post-decision outcome revealed STRICTLY AFTER decision lock."""

    decision_step: int
    decision_price: float
    final_price: float
    max_favorable_price: float
    max_adverse_price: float
    subsequent_return_pct: float
    action_return_pct: float
    future_bars: tuple[BlindReplayBar, ...]


@dataclass(frozen=True, slots=True)
class BlindReplayStepView:
    """Anti-peeking step view strictly capped at ``bar_index <= current_step``."""

    current_step: int
    total_bars: int
    replay_seen_watermark: int
    attempt_number: int
    preview_caliber: JudgmentCaliber
    visible_bars: tuple[BlindReplayBar, ...]
    is_locked: bool
    locked_decision: BlindReplayLockedDecision | None
    revealed_outcome: BlindReplayOutcome | None


def _resolve_caliber(
    *,
    step: int,
    watermark: int,
    attempt_number: int,
) -> JudgmentCaliber:
    if attempt_number > 1:
        return "retry_practice"
    if step < watermark:
        return "rewind_review"
    return "first_observation"


def _validate_step(bars: Sequence[BlindReplayBar], step: int) -> None:
    if not bars:
        raise ValueError("blind replay requires at least one bar")
    if step < 0 or step >= len(bars):
        raise ValueError(
            f"step {step} out of bounds for blind replay deck of {len(bars)} bars"
        )


def advance_or_rewind_step(
    bars: Sequence[BlindReplayBar],
    *,
    requested_step: int,
    current_watermark: int,
    attempt_number: int,
    locked_decision: BlindReplayLockedDecision | None,
    revealed_outcome: BlindReplayOutcome | None,
) -> BlindReplayStepView:
    """
    Advance or rewind blind replay cursor while enforcing strict anti-peeking.

    - Monotonic watermark: ``new_watermark = max(current_watermark, requested_step)``.
    - Strict slicing: emits ONLY ``bars[:requested_step + 1]`` (zero future bars).
    - Zero outcome leakage: ``revealed_outcome`` is ALWAYS ``None`` before lock.
    """
    _validate_step(bars, requested_step)
    ordered = tuple(sorted(bars, key=lambda b: b.bar_index))
    new_watermark = max(current_watermark, requested_step)
    visible = tuple(ordered[: requested_step + 1])
    is_locked = locked_decision is not None
    caliber = _resolve_caliber(
        step=requested_step,
        watermark=new_watermark,
        attempt_number=attempt_number,
    )
    return BlindReplayStepView(
        current_step=requested_step,
        total_bars=len(ordered),
        replay_seen_watermark=new_watermark,
        attempt_number=attempt_number,
        preview_caliber=caliber,
        visible_bars=visible,
        is_locked=is_locked,
        locked_decision=locked_decision,
        revealed_outcome=revealed_outcome if is_locked else None,
    )


def lock_blind_replay_decision(
    bars: Sequence[BlindReplayBar],
    *,
    decision_step: int,
    current_watermark: int,
    action: BlindReplayDecisionAction,
    rationale: str,
    attempt_number: int = 1,
    locked_at: str = "",
) -> tuple[BlindReplayLockedDecision, JudgmentCaliber, BlindReplayOutcome, int]:
    """Lock decision at ``decision_step``, compute caliber, and reveal outcome."""
    _validate_step(bars, decision_step)
    ordered = tuple(sorted(bars, key=lambda b: b.bar_index))

    # Determine caliber against the watermark observed PRIOR to locking.
    caliber = _resolve_caliber(
        step=decision_step,
        watermark=current_watermark,
        attempt_number=attempt_number,
    )
    new_watermark = max(current_watermark, decision_step)

    decision = BlindReplayLockedDecision(
        decision_step=decision_step,
        action=action,
        rationale=rationale.strip(),
        locked_at=locked_at,
    )

    decision_bar = ordered[decision_step]
    decision_price = decision_bar.close
    future_bars = tuple(ordered[decision_step + 1 :])
    final_price = future_bars[-1].close if future_bars else decision_price
    max_fav = max((b.high for b in future_bars), default=decision_price)
    max_adv = min((b.low for b in future_bars), default=decision_price)

    subsequent_ret_pct = (
        ((final_price - decision_price) / decision_price) * 100.0
        if decision_price > 0.0
        else 0.0
    )
    if action == "hold":
        action_ret_pct = subsequent_ret_pct
    elif action == "trim_half":
        action_ret_pct = 0.5 * subsequent_ret_pct
    else:
        action_ret_pct = 0.0

    outcome = BlindReplayOutcome(
        decision_step=decision_step,
        decision_price=round(decision_price, 6),
        final_price=round(final_price, 6),
        max_favorable_price=round(max_fav, 6),
        max_adverse_price=round(max_adv, 6),
        subsequent_return_pct=round(subsequent_ret_pct, 6),
        action_return_pct=round(action_ret_pct, 6),
        future_bars=future_bars,
    )
    return decision, caliber, outcome, new_watermark


def prepare_retry_state(
    *,
    total_bars: int,
    previous_watermark: int,
    previous_attempt: int,
) -> tuple[int, int]:
    """Advance watermark to deck end and increment attempt for ``retry_practice``."""
    if total_bars < 1:
        raise ValueError("total_bars must be >= 1")
    return max(previous_watermark, total_bars - 1), previous_attempt + 1
