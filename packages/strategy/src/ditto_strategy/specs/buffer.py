"""Rank-threshold Buffer rebalance logic (enter <= K_1, exit > K_2, hold (K_1, K_2])."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from math import isfinite

__all__ = [
    "BufferSelectionResult",
    "RankedCandidate",
    "apply_buffer_selection",
    "compute_one_way_turnover",
    "rank_scores",
    "simulate_buffer_turnover",
]


@dataclass(frozen=True, slots=True)
class RankedCandidate:
    """One eligible candidate with 1-based rank (1 = strongest alpha)."""

    instrument_id: int
    rank: int
    score: float


@dataclass(frozen=True, slots=True)
class BufferSelectionResult:
    """Deterministic holdings selection under Buffer (K_1, K_2) thresholds."""

    selected: tuple[int, ...]
    retained_in_buffer: tuple[int, ...]
    entered: tuple[int, ...]
    exited: tuple[int, ...]
    enter_rank: int
    exit_rank: int


def rank_scores(scores: Mapping[int, float]) -> tuple[RankedCandidate, ...]:
    """Rank finite scores descending with deterministic instrument_id tie-breaking."""
    valid = [
        (int(iid), float(val)) for iid, val in scores.items() if isfinite(float(val))
    ]
    valid.sort(key=lambda item: (-item[1], item[0]))
    return tuple(
        RankedCandidate(instrument_id=iid, rank=idx + 1, score=val)
        for idx, (iid, val) in enumerate(valid)
    )


def apply_buffer_selection(
    *,
    current_holdings: Collection[int],
    ranked_candidates: Sequence[RankedCandidate],
    enter_rank: int,
    exit_rank: int,
    target_count: int | None = None,
) -> BufferSelectionResult:
    """
    Apply Buffer threshold rebalance selection.

    Rules:
    - Existing holdings with valid rank ``<= exit_rank`` (``K_2``) are retained.
      Holdings in ``(K_1, K_2]`` stay in portfolio without turnover.
    - Existing holdings with rank ``> exit_rank`` or absent from eligible
      candidates are exited.
    - Open slots up to ``target_count`` (defaults to ``enter_rank``) are filled
      strictly from non-held candidates with rank ``<= enter_rank`` (``K_1``),
      ordered by ascending rank.
    """
    if enter_rank <= 0:
        raise ValueError("enter_rank (K_1) must be positive")
    if exit_rank < enter_rank:
        raise ValueError("exit_rank (K_2) must be >= enter_rank (K_1)")
    cap = enter_rank if target_count is None else target_count
    if cap <= 0:
        raise ValueError("target_count must be positive")

    held = {int(i) for i in current_holdings}
    ordered = sorted(ranked_candidates, key=lambda c: (c.rank, c.instrument_id))
    rank_by_id = {c.instrument_id: c.rank for c in ordered}

    retained: list[int] = []
    retained_buffer: list[int] = []
    exited: list[int] = []

    for iid in sorted(held, key=lambda x: (rank_by_id.get(x, 10**9), x)):
        rank = rank_by_id.get(iid)
        if rank is not None and rank <= exit_rank:
            retained.append(iid)
            if rank > enter_rank:
                retained_buffer.append(iid)
        else:
            exited.append(iid)

    retained_set = set(retained)
    open_slots = max(0, cap - len(retained))
    entered = [
        cand.instrument_id
        for cand in ordered
        if cand.rank <= enter_rank and cand.instrument_id not in retained_set
    ][:open_slots]

    selected = tuple(
        sorted(
            (*retained, *entered),
            key=lambda x: (rank_by_id.get(x, 10**9), x),
        )
    )
    return BufferSelectionResult(
        selected=selected,
        retained_in_buffer=tuple(retained_buffer),
        entered=tuple(entered),
        exited=tuple(exited),
        enter_rank=enter_rank,
        exit_rank=exit_rank,
    )


def compute_one_way_turnover(
    prev_weights: Mapping[int, float],
    next_weights: Mapping[int, float],
) -> float:
    """Compute one-way portfolio turnover ``0.5 * sum(|w_t - w_{t-1}|)``."""
    keys = set(prev_weights) | set(next_weights)
    return 0.5 * sum(
        abs(next_weights.get(k, 0.0) - prev_weights.get(k, 0.0)) for k in keys
    )


def simulate_buffer_turnover(
    score_series: Sequence[Mapping[int, float]],
    *,
    enter_rank: int,
    exit_rank: int,
) -> tuple[float, tuple[BufferSelectionResult, ...]]:
    """Simulate equal-weight holdings sequence and return total one-way turnover."""
    holdings: tuple[int, ...] = ()
    prev_weights: dict[int, float] = {}
    total_turnover = 0.0
    steps: list[BufferSelectionResult] = []
    for scores in score_series:
        ranked = rank_scores(scores)
        res = apply_buffer_selection(
            current_holdings=holdings,
            ranked_candidates=ranked,
            enter_rank=enter_rank,
            exit_rank=exit_rank,
        )
        steps.append(res)
        next_weights = (
            {iid: 1.0 / len(res.selected) for iid in res.selected}
            if res.selected
            else {}
        )
        if prev_weights:
            total_turnover += compute_one_way_turnover(prev_weights, next_weights)
        prev_weights = next_weights
        holdings = res.selected
    return total_turnover, tuple(steps)
