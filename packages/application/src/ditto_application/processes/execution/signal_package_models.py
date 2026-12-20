"""Immutable read models for emitted signal packages."""

from __future__ import annotations

from dataclasses import dataclass

from ditto_application.contracts.execution import TradeIntent

__all__ = ["SelectionReason", "SignalPackage"]


@dataclass(frozen=True)
class SelectionReason:
    """Human-readable reason payload for one selected instrument."""

    instrument_id: int
    target_weight: float
    composite_score: float | None
    rank: int | None
    positive_contributors: tuple[str, ...]
    negative_contributors: tuple[str, ...]
    industry: str | None


@dataclass(frozen=True)
class SignalPackage:
    """Signal package emitted from one target portfolio."""

    run_id: str
    strategy_id: str
    signal_date: str
    intents: tuple[TradeIntent, ...]
    dataset_snapshot_ids: dict[str, str]
    factor_ids: tuple[str, ...]
    risk_flags: tuple[str, ...]
    factor_values: dict[int, dict[str, float]]
    selection_reasons: dict[int, SelectionReason]
    checksum: str
    artifact_id: str = ""
    outcome: str = "completed"
    no_rebalance: bool = False
    artifact_status: str = ""
    data_version_id: str | None = None
