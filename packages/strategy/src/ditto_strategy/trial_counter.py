"""Domain contracts and port for DSR multiple-testing strategy trial counters."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

__all__ = [
    "StrategyTrialCounterRow",
    "StrategyTrialCounterStorePort",
]


@dataclass(frozen=True, slots=True)
class StrategyTrialCounterRow:
    """Cumulative trial counter row for DSR multiple-testing tracking."""

    strategy_family: str
    trial_count: int
    sharpe_samples: tuple[float, ...]
    best_sharpe: float | None
    updated_at: str


@runtime_checkable
class StrategyTrialCounterStorePort(Protocol):
    """Port for persisting and querying cumulative strategy trial counters."""

    def record_strategy_trials(
        self,
        strategy_family: str,
        sharpes: Sequence[float],
        *,
        increment_count: int | None = None,
    ) -> StrategyTrialCounterRow:
        """Atomically increment cumulative trial count and append Sharpe samples."""
        ...

    def get_strategy_trial_counter(
        self,
        strategy_family: str,
    ) -> StrategyTrialCounterRow | None:
        """Return persisted trial counter for ``strategy_family`` if present."""
        ...

    def list_strategy_trial_counters(
        self,
        *,
        limit: int = 100,
    ) -> list[StrategyTrialCounterRow]:
        """List strategy trial counters ordered by most recently updated."""
        ...
