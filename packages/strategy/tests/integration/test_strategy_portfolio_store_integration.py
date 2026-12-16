"""Integration tests for StrategyPortfolio persistence and invariants."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from ditto_platform.foundation import SQLitePool
from ditto_strategy.spec_v3 import (
    SQLiteStrategyPortfolioStore,
    StrategyPortfolio,
    StrategyPortfolioError,
    StrategyPortfolioMember,
)

_T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
_T1 = datetime(2026, 6, 2, 9, 0, tzinfo=UTC)


def test_strategy_portfolio_validation_invariants() -> None:
    """Portfolios enforce 2-5 unique members and fixed-weight sum == 1.0."""
    # Too few members (<2)
    with pytest.raises(StrategyPortfolioError, match="between 2 and 5"):
        StrategyPortfolio(
            portfolio_id="p-small",
            name="Too Small",
            weighting_mode="inverse_vol",
            members=(StrategyPortfolioMember(strategy_id="s1"),),
            created_at=_T0,
            updated_at=_T0,
        )

    # Too many members (>5)
    with pytest.raises(StrategyPortfolioError, match="between 2 and 5"):
        StrategyPortfolio(
            portfolio_id="p-big",
            name="Too Big",
            weighting_mode="inverse_vol",
            members=tuple(
                StrategyPortfolioMember(strategy_id=f"s{i}") for i in range(6)
            ),
            created_at=_T0,
            updated_at=_T0,
        )

    # Duplicate strategy_id
    with pytest.raises(StrategyPortfolioError, match="duplicate"):
        StrategyPortfolio(
            portfolio_id="p-dup",
            name="Duplicate",
            weighting_mode="risk_parity",
            members=(
                StrategyPortfolioMember(strategy_id="s1"),
                StrategyPortfolioMember(strategy_id="s1"),
            ),
            created_at=_T0,
            updated_at=_T0,
        )

    # Fixed mode requires weights summing to 1.0
    with pytest.raises(StrategyPortfolioError, match=r"sum to 1\.0"):
        StrategyPortfolio(
            portfolio_id="p-bad-sum",
            name="Bad Sum",
            weighting_mode="fixed",
            members=(
                StrategyPortfolioMember(strategy_id="s1", fixed_weight=0.3),
                StrategyPortfolioMember(strategy_id="s2", fixed_weight=0.3),
            ),
            created_at=_T0,
            updated_at=_T0,
        )


def test_sqlite_strategy_portfolio_store_crud_and_cascade(tmp_path: Path) -> None:
    """SQLiteStrategyPortfolioStore supports create/get/list/update/delete cleanly."""
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        store = SQLiteStrategyPortfolioStore(pool)
        store.init_schema()

        created = StrategyPortfolio(
            portfolio_id="port-core",
            name="Core Dual Strategy",
            weighting_mode="fixed",
            rebalance_sync_mode="unified",
            status="active",
            members=(
                StrategyPortfolioMember(strategy_id="strat-mom", fixed_weight=0.6),
                StrategyPortfolioMember(strategy_id="strat-val", fixed_weight=0.4),
            ),
            created_at=_T0,
            updated_at=_T0,
        )
        store.create(created)

        loaded = store.get("port-core")
        assert loaded is not None
        assert loaded.portfolio_id == "port-core"
        assert loaded.name == "Core Dual Strategy"
        assert loaded.weighting_mode == "fixed"
        assert len(loaded.members) == 2
        assert {m.strategy_id: m.fixed_weight for m in loaded.members} == {
            "strat-mom": pytest.approx(0.6),
            "strat-val": pytest.approx(0.4),
        }

        # Duplicate create raises StrategyPortfolioError
        with pytest.raises(StrategyPortfolioError, match="already exists"):
            store.create(created)

        # Update switches mode & members atomically
        updated = StrategyPortfolio(
            portfolio_id="port-core",
            name="Core Triple Strategy",
            weighting_mode="risk_parity",
            rebalance_sync_mode="independent",
            status="paused",
            members=(
                StrategyPortfolioMember(strategy_id="strat-mom"),
                StrategyPortfolioMember(strategy_id="strat-val"),
                StrategyPortfolioMember(strategy_id="strat-etf"),
            ),
            created_at=_T0,
            updated_at=_T1,
        )
        store.update(updated)

        reloaded = store.get("port-core")
        assert reloaded is not None
        assert reloaded.name == "Core Triple Strategy"
        assert reloaded.weighting_mode == "risk_parity"
        assert reloaded.status == "paused"
        assert [m.strategy_id for m in reloaded.members] == [
            "strat-etf",
            "strat-mom",
            "strat-val",
        ]

        assert len(store.list_all()) == 1
        assert len(store.list_all(status="active")) == 0
        assert len(store.list_all(status="paused")) == 1

        assert store.delete("port-core") is True
        assert store.delete("port-core") is False
        assert store.get("port-core") is None
    finally:
        pool.close_all()
