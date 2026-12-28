"""Domain contracts and port for DSR multiple-testing strategy trial counters."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from ditto_strategy.errors import StrategyError

__all__ = [
    "StrategyTrialCounterRow",
    "StrategyTrialCounterStorePort",
    "TrialCounterResetAudit",
    "TrialDedupEntry",
    "TrialPublicationError",
    "TrialRecordBatchResult",
    "TrialScope",
]

type TrialScope = Literal["candidate", "walk_forward_design"]


class TrialPublicationError(StrategyError):
    """A publication cannot be bound to its original trial receipt."""


@dataclass(frozen=True, slots=True)
class StrategyTrialCounterRow:
    """Cumulative trial counter row for DSR multiple-testing tracking."""

    strategy_family: str
    trial_count: int
    sharpe_samples: tuple[float, ...]
    best_sharpe: float | None
    updated_at: str


@dataclass(frozen=True, slots=True)
class TrialDedupEntry:
    """One deduplicated statistical trial candidate or Walk-Forward design."""

    dedup_key: str
    spec_fingerprint: str
    sharpe: float | None = None
    # Only a durable single-report publication is recoverable by run identity.
    publication_run_id: str | None = None


@dataclass(frozen=True, slots=True)
class TrialRecordBatchResult:
    """Atomic result of idempotent trial deduplication + counter update."""

    counter: StrategyTrialCounterRow
    newly_recorded_count: int
    duplicate_count: int


@dataclass(frozen=True, slots=True)
class TrialCounterResetAudit:
    """Audit receipt returned after snapshot-and-reset of trial counters."""

    archived_snapshot_path: Path | None
    archived_counters: tuple[StrategyTrialCounterRow, ...]
    cleared_counter_count: int
    cleared_dedup_count: int
    reset_at: str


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

    def record_strategy_trials_idempotent(
        self,
        strategy_family: str,
        entries: Sequence[TrialDedupEntry],
        *,
        trial_scope: TrialScope,
        record: bool = True,
    ) -> TrialRecordBatchResult:
        """Deduplicate ``entries`` and increment counter in one SQLite transaction."""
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

    def reset_strategy_trial_counters(
        self,
        *,
        archive_dir: Path | None = None,
        reason: str = "pre_v010_baseline_reset",
    ) -> TrialCounterResetAudit:
        """Export an archive snapshot then atomically clear counters and dedup keys."""
        ...
