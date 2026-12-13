"""Pure R4 risk projection dataclasses and read-port contract."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from ditto_application.exceptions import AppQueryError

__all__ = [
    "DailyDecisionV3Projection",
    "DailyDecisionV3ProjectionReader",
    "FactorRiskSection",
    "NullDailyDecisionV3ProjectionReader",
    "PortfolioConstructionSection",
    "ProvenanceSection",
    "ReconciliationSection",
    "StressTestSection",
    "TailRiskSection",
]


@dataclass(frozen=True)
class PortfolioConstructionSection:
    """Optimizer outcome and fixed-solver provenance."""

    status: str
    mode: str | None = None
    policy_digest: str | None = None
    solver: str | None = None
    solver_version: str | None = None
    solver_status: str | None = None
    duration_ms: float | None = None
    failure_code: str | None = None


@dataclass(frozen=True)
class TailRiskSection:
    """Positive-loss ES99 headline plus VaR diagnostics."""

    historical_es99: float | None
    historical_var99: float | None
    parametric_var99: float | None
    monte_carlo_var99: float | None
    monte_carlo_seed: int | None

    def __post_init__(self) -> None:
        """Enforce the headline ES/VaR relationship when values are available."""
        if (
            self.historical_es99 is not None
            and self.historical_var99 is not None
            and self.historical_es99 < self.historical_var99
        ):
            raise AppQueryError("Historical ES99 must be at least Historical VaR99")


@dataclass(frozen=True)
class FactorRiskSection:
    """Stock factor availability and Euler contribution evidence."""

    availability: str
    total_risk: float | None
    marginal_contributions: Mapping[str, float]
    percentage_contributions: Mapping[str, float]
    euler_residual: float | None


@dataclass(frozen=True)
class StressTestSection:
    """Versioned scenario catalog results using positive loss values."""

    catalog_version: str
    losses: Mapping[str, float]
    unavailable_scenarios: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReconciliationSection:
    """Three-layer EOD reconciliation readiness and alert identity."""

    status: str
    differences: tuple[str, ...]
    alert_idempotency_key: str | None


@dataclass(frozen=True)
class ProvenanceSection:
    """Complete temporal and source revision boundaries for the report."""

    decision_time: str | None
    knowledge_cutoff: str | None
    publication_cutoff: str | None
    source_snapshot_ids: tuple[str, ...]
    generated_at: str | None


@dataclass(frozen=True)
class DailyDecisionV3Projection:
    """Persisted R4 risk evidence projection."""

    portfolio_construction: PortfolioConstructionSection
    tail_risk: TailRiskSection
    factor_risk: FactorRiskSection
    stress_tests: StressTestSection
    reconciliation: ReconciliationSection
    provenance: ProvenanceSection
    blocking_reasons: tuple[str, ...] = ()


class DailyDecisionV3ProjectionReader(Protocol):
    """Consumer-owned read port for persisted R4 daily evidence."""

    def get_latest(
        self,
        *,
        strategy_id: str,
        trade_date: str | None,
        account_id: str | None,
        sleeve_id: str | None,
    ) -> DailyDecisionV3Projection | None:
        """Read one exact strategy/date/account projection."""
        ...


class NullDailyDecisionV3ProjectionReader:
    """Fail-closed default used until apps binds a durable projection reader."""

    def get_latest(
        self,
        *,
        strategy_id: str,
        trade_date: str | None,
        account_id: str | None,
        sleeve_id: str | None,
    ) -> DailyDecisionV3Projection | None:
        """Return no evidence when no durable reader is bound."""
        del strategy_id, trade_date, account_id, sleeve_id
        return None
