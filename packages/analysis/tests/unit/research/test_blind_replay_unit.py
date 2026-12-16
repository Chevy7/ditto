"""Unit tests for Anti-Peeking Blind Replay Watermark Engine."""

from __future__ import annotations

import pytest
from ditto_analysis.research.blind_replay import (
    BlindReplayBar,
    advance_or_rewind_step,
    lock_blind_replay_decision,
    prepare_retry_state,
)


def _sample_bars(n: int = 8) -> tuple[BlindReplayBar, ...]:
    return tuple(
        BlindReplayBar(
            bar_index=i,
            timestamp=f"2026-12-15 09:{35 + i * 5:02d}:00",
            open=100.0 + i,
            high=101.0 + i,
            low=99.0 + i,
            close=100.5 + i,
            volume=1000.0 * (i + 1),
        )
        for i in range(n)
    )


@pytest.mark.unit
def test_step_strictly_slices_bars_and_never_exposes_future_bars_or_outcome() -> None:
    """Before lock, step returns ONLY bars[:step + 1] and revealed_outcome=None."""
    bars = _sample_bars(8)

    # Step forward to index 3 -> watermark climbs monotonically to 3.
    step3 = advance_or_rewind_step(
        bars,
        requested_step=3,
        current_watermark=1,
        attempt_number=1,
        locked_decision=None,
        revealed_outcome=None,
    )
    assert step3.current_step == 3
    assert step3.replay_seen_watermark == 3
    assert [b.bar_index for b in step3.visible_bars] == [0, 1, 2, 3]
    assert step3.revealed_outcome is None
    assert step3.preview_caliber == "first_observation"

    # Rewind to index 1 -> watermark stays at 3 (monotonic!), caliber="rewind_review".
    step1 = advance_or_rewind_step(
        bars,
        requested_step=1,
        current_watermark=step3.replay_seen_watermark,
        attempt_number=1,
        locked_decision=None,
        revealed_outcome=None,
    )
    assert step1.current_step == 1
    assert step1.replay_seen_watermark == 3
    assert [b.bar_index for b in step1.visible_bars] == [0, 1]
    assert step1.revealed_outcome is None
    assert step1.preview_caliber == "rewind_review"


@pytest.mark.unit
def test_lock_caliber_distinguishes_all_three_modes() -> None:
    """Caliber tags first_observation, rewind_review, and retry_practice accurately."""
    bars = _sample_bars(8)

    # 1. First observation: decision_step >= watermark on attempt 1.
    decision1, caliber1, outcome1, wm1 = lock_blind_replay_decision(
        bars,
        decision_step=4,
        current_watermark=4,
        action="hold",
        rationale="Trend intact above VWAP",
        attempt_number=1,
        locked_at="2026-12-16T10:00:00+00:00",
    )
    assert caliber1 == "first_observation"
    assert wm1 == 4
    assert decision1.action == "hold"
    assert outcome1.decision_price == pytest.approx(104.5)
    assert outcome1.final_price == pytest.approx(107.5)
    assert outcome1.subsequent_return_pct == pytest.approx(
        ((107.5 - 104.5) / 104.5) * 100.0, abs=1e-4
    )
    assert outcome1.action_return_pct == pytest.approx(outcome1.subsequent_return_pct)
    assert [b.bar_index for b in outcome1.future_bars] == [5, 6, 7]

    # 2. Rewind review: user saw bar 5, rewound to bar 2, and locked trim_half.
    _dec2, caliber2, outcome2, wm2 = lock_blind_replay_decision(
        bars,
        decision_step=2,
        current_watermark=5,
        action="trim_half",
        rationale="Rewound to earlier bar",
        attempt_number=1,
        locked_at="2026-12-16T10:05:00+00:00",
    )
    assert caliber2 == "rewind_review"
    assert wm2 == 5
    assert outcome2.action_return_pct == pytest.approx(
        0.5 * outcome2.subsequent_return_pct, abs=1e-6
    )

    # 3. Retry practice: prepare_retry_state pushes watermark to end and bumps attempt.
    retry_wm, retry_attempt = prepare_retry_state(
        total_bars=len(bars),
        previous_watermark=wm2,
        previous_attempt=1,
    )
    assert retry_wm == 7
    assert retry_attempt == 2
    _dec3, caliber3, outcome3, wm3 = lock_blind_replay_decision(
        bars,
        decision_step=7,
        current_watermark=retry_wm,
        action="exit_all",
        rationale="Retry drill",
        attempt_number=retry_attempt,
        locked_at="2026-12-16T10:10:00+00:00",
    )
    assert caliber3 == "retry_practice"
    assert wm3 == 7
    assert outcome3.action_return_pct == pytest.approx(0.0)
