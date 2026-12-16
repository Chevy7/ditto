"""Domain models and SQLite persistence for N4B multi-strategy StrategyPortfolio."""

from __future__ import annotations

import math
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal, Protocol, cast

from ditto_platform.foundation import SQLiteClient, SQLitePool

__all__ = [
    "MAX_PORTFOLIO_MEMBERS",
    "MIN_PORTFOLIO_MEMBERS",
    "PortfolioWeightingMode",
    "RebalanceSyncMode",
    "SQLiteStrategyPortfolioStore",
    "StrategyPortfolio",
    "StrategyPortfolioError",
    "StrategyPortfolioMember",
    "StrategyPortfolioStatus",
    "StrategyPortfolioStorePort",
]

type PortfolioWeightingMode = Literal["fixed", "inverse_vol", "risk_parity"]
type RebalanceSyncMode = Literal["unified", "independent"]
type StrategyPortfolioStatus = Literal["active", "paused", "archived"]

MIN_PORTFOLIO_MEMBERS: Final[int] = 2
MAX_PORTFOLIO_MEMBERS: Final[int] = 5
_FIXED_SUM_TOL: Final[float] = 1e-4

_VALID_WEIGHTING_MODES = frozenset({"fixed", "inverse_vol", "risk_parity"})
_VALID_SYNC_MODES = frozenset({"unified", "independent"})
_VALID_STATUSES = frozenset({"active", "paused", "archived"})

_STRATEGY_PORTFOLIO_SCHEMA = """
CREATE TABLE IF NOT EXISTS strategy_portfolios (
    portfolio_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    weighting_mode TEXT NOT NULL
        CHECK (weighting_mode IN ('fixed', 'inverse_vol', 'risk_parity')),
    rebalance_sync_mode TEXT NOT NULL DEFAULT 'unified'
        CHECK (rebalance_sync_mode IN ('unified', 'independent')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_portfolio_members (
    portfolio_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    fixed_weight REAL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    PRIMARY KEY (portfolio_id, strategy_id),
    FOREIGN KEY (portfolio_id)
        REFERENCES strategy_portfolios(portfolio_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_strategy_portfolio_members_strategy
    ON strategy_portfolio_members (strategy_id);
"""


class StrategyPortfolioError(ValueError):
    """Raised when a StrategyPortfolio violates domain or persistence invariants."""


@dataclass(frozen=True, slots=True)
class StrategyPortfolioMember:
    """Single strategy member participating in a multi-strategy portfolio."""

    strategy_id: str
    fixed_weight: float | None = None
    enabled: bool = True

    def __post_init__(self) -> None:
        """Validate member identifier and optional fixed weight bounds."""
        if not self.strategy_id.strip():
            raise StrategyPortfolioError("member strategy_id must be non-empty")
        if self.fixed_weight is not None and (
            isinstance(self.fixed_weight, bool)
            or not math.isfinite(self.fixed_weight)
            or not (0.0 < self.fixed_weight <= 1.0)
        ):
            raise StrategyPortfolioError("fixed_weight must be finite and in (0, 1]")


@dataclass(frozen=True, slots=True)
class StrategyPortfolio:
    """Multi-strategy portfolio combining 2 to 5 strategies for unified netting."""

    portfolio_id: str
    name: str
    weighting_mode: PortfolioWeightingMode
    members: tuple[StrategyPortfolioMember, ...]
    created_at: datetime
    updated_at: datetime
    rebalance_sync_mode: RebalanceSyncMode = "unified"
    status: StrategyPortfolioStatus = "active"

    def __post_init__(self) -> None:
        """Validate portfolio metadata, member count (2-5), and fixed weights."""
        if not self.portfolio_id.strip():
            raise StrategyPortfolioError("portfolio_id must be non-empty")
        if not self.name.strip():
            raise StrategyPortfolioError("portfolio name must be non-empty")
        if self.weighting_mode not in _VALID_WEIGHTING_MODES:
            raise StrategyPortfolioError(
                f"invalid weighting_mode: {self.weighting_mode!r}"
            )
        if self.rebalance_sync_mode not in _VALID_SYNC_MODES:
            raise StrategyPortfolioError(
                f"invalid rebalance_sync_mode: {self.rebalance_sync_mode!r}"
            )
        if self.status not in _VALID_STATUSES:
            raise StrategyPortfolioError(f"invalid status: {self.status!r}")
        self._validate_members_and_weights()

    def _validate_members_and_weights(self) -> None:
        seen: set[str] = set()
        for member in self.members:
            if member.strategy_id in seen:
                raise StrategyPortfolioError(
                    f"duplicate member strategy_id: {member.strategy_id}"
                )
            seen.add(member.strategy_id)

        enabled_members = tuple(m for m in self.members if m.enabled)
        if not (MIN_PORTFOLIO_MEMBERS <= len(self.members) <= MAX_PORTFOLIO_MEMBERS):
            raise StrategyPortfolioError(
                f"strategy portfolio must have between {MIN_PORTFOLIO_MEMBERS} "
                f"and {MAX_PORTFOLIO_MEMBERS} members, got {len(self.members)}"
            )
        if len(enabled_members) < MIN_PORTFOLIO_MEMBERS:
            raise StrategyPortfolioError(
                f"strategy portfolio must have between {MIN_PORTFOLIO_MEMBERS} "
                f"and {MAX_PORTFOLIO_MEMBERS} enabled members, "
                f"got {len(enabled_members)}"
            )

        if self.weighting_mode == "fixed":
            missing = [m.strategy_id for m in enabled_members if m.fixed_weight is None]
            if missing:
                raise StrategyPortfolioError(
                    "fixed weighting_mode requires fixed_weight on all enabled "
                    f"members: {missing}"
                )
            total_w = sum(float(m.fixed_weight or 0.0) for m in enabled_members)
            if abs(total_w - 1.0) > _FIXED_SUM_TOL:
                raise StrategyPortfolioError(
                    f"fixed member weights must sum to 1.0, got {total_w:.6f}"
                )

    @property
    def enabled_members(self) -> tuple[StrategyPortfolioMember, ...]:
        """Return enabled portfolio members in deterministic order."""
        return tuple(m for m in self.members if m.enabled)


class StrategyPortfolioStorePort(Protocol):
    """Persistence contract for multi-strategy StrategyPortfolio records."""

    def init_schema(self) -> None:
        """Create strategy portfolio tables idempotently."""
        ...

    def create(self, portfolio: StrategyPortfolio) -> StrategyPortfolio:
        """Persist a new StrategyPortfolio atomically."""
        ...

    def get(self, portfolio_id: str) -> StrategyPortfolio | None:
        """Load one StrategyPortfolio by id."""
        ...

    def list_all(
        self, *, status: StrategyPortfolioStatus | None = None
    ) -> list[StrategyPortfolio]:
        """List StrategyPortfolios optionally filtered by status."""
        ...

    def update(self, portfolio: StrategyPortfolio) -> StrategyPortfolio:
        """Replace portfolio metadata and members atomically."""
        ...

    def delete(self, portfolio_id: str) -> bool:
        """Delete a portfolio and cascade its members."""
        ...


class SQLiteStrategyPortfolioStore:
    """SQLite persistence for StrategyPortfolio backed by ``metadata.sqlite``."""

    def __init__(self, pool: SQLitePool) -> None:
        self._client = SQLiteClient(pool)

    @contextmanager
    def _tx(self) -> Generator[None]:
        conn = self._client.conn
        if conn.in_transaction:
            conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()

    def init_schema(self) -> None:
        """Create strategy portfolio tables idempotently."""
        self._client.executescript(_STRATEGY_PORTFOLIO_SCHEMA)
        self._client.commit()

    def create(self, portfolio: StrategyPortfolio) -> StrategyPortfolio:
        """Persist a new StrategyPortfolio and its member weights atomically."""
        if self.get(portfolio.portfolio_id) is not None:
            raise StrategyPortfolioError(
                f"strategy portfolio already exists: {portfolio.portfolio_id}"
            )
        with self._tx():
            self._client.execute(
                """
                INSERT INTO strategy_portfolios (
                    portfolio_id, name, weighting_mode, rebalance_sync_mode,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    portfolio.portfolio_id,
                    portfolio.name,
                    portfolio.weighting_mode,
                    portfolio.rebalance_sync_mode,
                    portfolio.status,
                    portfolio.created_at.isoformat(),
                    portfolio.updated_at.isoformat(),
                ),
            )
            self._insert_members(portfolio.portfolio_id, portfolio.members)
        loaded = self.get(portfolio.portfolio_id)
        if loaded is None:
            raise StrategyPortfolioError(
                f"failed to reload portfolio after create: {portfolio.portfolio_id}"
            )
        return loaded

    def get(self, portfolio_id: str) -> StrategyPortfolio | None:
        """Load one StrategyPortfolio with its members or return None."""
        row = self._client.fetchone(
            """
            SELECT portfolio_id, name, weighting_mode, rebalance_sync_mode,
                   status, created_at, updated_at
            FROM strategy_portfolios
            WHERE portfolio_id = ?
            """,
            (portfolio_id,),
        )
        if row is None:
            return None
        members = self._load_members(portfolio_id)
        return _hydrate_portfolio(dict(row), members)

    def list_all(
        self, *, status: StrategyPortfolioStatus | None = None
    ) -> list[StrategyPortfolio]:
        """List all persisted StrategyPortfolios ordered by updated_at DESC."""
        if status is not None:
            rows = self._client.fetchall(
                """
                SELECT portfolio_id, name, weighting_mode, rebalance_sync_mode,
                       status, created_at, updated_at
                FROM strategy_portfolios
                WHERE status = ?
                ORDER BY updated_at DESC, portfolio_id ASC
                """,
                (status,),
            )
        else:
            rows = self._client.fetchall(
                """
                SELECT portfolio_id, name, weighting_mode, rebalance_sync_mode,
                       status, created_at, updated_at
                FROM strategy_portfolios
                ORDER BY updated_at DESC, portfolio_id ASC
                """
            )
        return [
            _hydrate_portfolio(dict(row), self._load_members(str(row["portfolio_id"])))
            for row in rows
        ]

    def update(self, portfolio: StrategyPortfolio) -> StrategyPortfolio:
        """Replace portfolio metadata and member rows atomically."""
        if self.get(portfolio.portfolio_id) is None:
            raise StrategyPortfolioError(
                f"strategy portfolio not found: {portfolio.portfolio_id}"
            )
        with self._tx():
            self._client.execute(
                """
                UPDATE strategy_portfolios
                SET name = ?, weighting_mode = ?, rebalance_sync_mode = ?,
                    status = ?, updated_at = ?
                WHERE portfolio_id = ?
                """,
                (
                    portfolio.name,
                    portfolio.weighting_mode,
                    portfolio.rebalance_sync_mode,
                    portfolio.status,
                    portfolio.updated_at.isoformat(),
                    portfolio.portfolio_id,
                ),
            )
            self._client.execute(
                "DELETE FROM strategy_portfolio_members WHERE portfolio_id = ?",
                (portfolio.portfolio_id,),
            )
            self._insert_members(portfolio.portfolio_id, portfolio.members)
        loaded = self.get(portfolio.portfolio_id)
        if loaded is None:
            raise StrategyPortfolioError(
                f"failed to reload portfolio after create: {portfolio.portfolio_id}"
            )
        return loaded

    def delete(self, portfolio_id: str) -> bool:
        """Delete a portfolio and cascade-delete its members; return True if deleted."""
        if self.get(portfolio_id) is None:
            return False
        with self._tx():
            self._client.execute(
                "DELETE FROM strategy_portfolios WHERE portfolio_id = ?",
                (portfolio_id,),
            )
        return True

    def _insert_members(
        self,
        portfolio_id: str,
        members: tuple[StrategyPortfolioMember, ...],
    ) -> None:
        for member in sorted(members, key=lambda m: m.strategy_id):
            self._client.execute(
                """
                INSERT INTO strategy_portfolio_members (
                    portfolio_id, strategy_id, fixed_weight, enabled
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    portfolio_id,
                    member.strategy_id,
                    member.fixed_weight,
                    1 if member.enabled else 0,
                ),
            )

    def _load_members(self, portfolio_id: str) -> tuple[StrategyPortfolioMember, ...]:
        rows = self._client.fetchall(
            """
            SELECT strategy_id, fixed_weight, enabled
            FROM strategy_portfolio_members
            WHERE portfolio_id = ?
            ORDER BY strategy_id ASC
            """,
            (portfolio_id,),
        )
        return tuple(
            StrategyPortfolioMember(
                strategy_id=str(r["strategy_id"]),
                fixed_weight=(
                    float(r["fixed_weight"]) if r["fixed_weight"] is not None else None
                ),
                enabled=bool(int(r["enabled"])),
            )
            for r in rows
        )


def _hydrate_portfolio(
    row: dict[str, object],
    members: tuple[StrategyPortfolioMember, ...],
) -> StrategyPortfolio:
    return StrategyPortfolio(
        portfolio_id=str(row["portfolio_id"]),
        name=str(row["name"]),
        weighting_mode=cast(PortfolioWeightingMode, str(row["weighting_mode"])),
        rebalance_sync_mode=cast(RebalanceSyncMode, str(row["rebalance_sync_mode"])),
        status=cast(StrategyPortfolioStatus, str(row["status"])),
        members=members,
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )
