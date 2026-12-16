"""Unit tests for StrategyV3 cross-DB activation pre-flight & compensation."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from ditto_application.processes.strategy_v3.inputs import (
    AlphaFactorInput,
    AlphaRankingInput,
    StrategyV3CreateInput,
    UniverseMaskInput,
)
from ditto_application.processes.strategy_v3.service import (
    StrategyV3RuntimeDeps,
    StrategyV3Service,
)
from ditto_execution.paper.session import InMemoryPaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_platform.foundation.db import SQLitePool
from ditto_strategy.spec_v3.store import SQLiteStrategySpecV3Store

NOW = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def _draft_input(strategy_id: str, name: str) -> StrategyV3CreateInput:
    return StrategyV3CreateInput(
        strategy_id=strategy_id,
        name=name,
        universe=UniverseMaskInput(asset_class="stock"),
        alpha=AlphaRankingInput(
            factors=(
                AlphaFactorInput(
                    name="mom5",
                    expression="ts_pct_change(eq.close, 5)",
                ),
            ),
            top_k=5,
        ),
    )


def test_activation_compensates_new_binding_when_metadata_commit_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If metadata activate_version raises, new trading binding is disabled."""
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    store = SQLiteStrategySpecV3Store(pool)
    store.init_schema()
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    paper_store = InMemoryPaperSessionStore()

    service = StrategyV3Service(
        store=store,
        dual_speed=MagicMock(),
        runtime=StrategyV3RuntimeDeps(
            paper_store=paper_store,
            account_journal=journal,
        ),
        clock_fn=lambda: NOW,
    )
    service.create_from_input(_draft_input("strat-fail-new", "Fail New"))

    def _boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("simulated metadata sqlite write error")

    monkeypatch.setattr(store, "activate_version", _boom)
    with pytest.raises(RuntimeError, match="simulated metadata sqlite write error"):
        service.activate_with_binding(
            "strat-fail-new",
            paper_binding_mode="auto_create_dedicated",
            initial_cash=150_000.0,
        )

    # Strategy stays draft and trading.sqlite auto_follow is compensated to False
    spec = service.get_strategy("strat-fail-new")
    assert spec.state == "draft"
    binding = paper_store.get_auto_follow_binding("paper:strat-fail-new")
    assert binding is not None
    assert binding.auto_follow is False
    journal.close()
    pool.close_all()


def test_rebind_restores_prior_binding_when_metadata_commit_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If confirm_rebind fails on metadata DB, trading DB restores prior owner."""
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    store = SQLiteStrategySpecV3Store(pool)
    store.init_schema()
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    paper_store = InMemoryPaperSessionStore()

    service = StrategyV3Service(
        store=store,
        dual_speed=MagicMock(),
        runtime=StrategyV3RuntimeDeps(
            paper_store=paper_store,
            account_journal=journal,
        ),
        clock_fn=lambda: NOW,
    )
    service.create_from_input(_draft_input("strat-owner", "Original Owner"))
    service.create_from_input(_draft_input("strat-challenger", "Challenger"))
    service.activate_with_binding(
        "strat-owner",
        paper_binding_mode="auto_create_dedicated",
        initial_cash=200_000.0,
    )

    def _boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("metadata db locked")

    monkeypatch.setattr(store, "activate_version", _boom)
    with pytest.raises(RuntimeError, match="metadata db locked"):
        service.activate_with_binding(
            "strat-challenger",
            paper_binding_mode="bind_existing",
            target_paper_account_id="paper:strat-owner",
            confirm_rebind=True,
        )

    # Challenger stays draft AND prior binding to strat-owner is fully restored
    assert service.get_strategy("strat-challenger").state == "draft"
    restored = paper_store.get_auto_follow_binding("paper:strat-owner")
    assert restored is not None
    assert restored.strategy_id == "strat-owner"
    assert restored.auto_follow is True
    journal.close()
    pool.close_all()


def test_trading_db_failure_leaves_metadata_strategy_in_draft(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If trading DB fails before metadata write, strategy stays untouched draft."""
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    store = SQLiteStrategySpecV3Store(pool)
    store.init_schema()
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    paper_store = InMemoryPaperSessionStore()

    service = StrategyV3Service(
        store=store,
        dual_speed=MagicMock(),
        runtime=StrategyV3RuntimeDeps(
            paper_store=paper_store,
            account_journal=journal,
        ),
        clock_fn=lambda: NOW,
    )
    service.create_from_input(_draft_input("strat-trading-err", "Trading Error"))

    def _boom_upsert(*args: object, **kwargs: object) -> object:
        raise RuntimeError("trading sqlite io error")

    monkeypatch.setattr(paper_store, "upsert_auto_follow_binding", _boom_upsert)
    with pytest.raises(RuntimeError, match="trading sqlite io error"):
        service.activate_with_binding(
            "strat-trading-err",
            paper_binding_mode="auto_create_dedicated",
            initial_cash=100_000.0,
        )

    assert service.get_strategy("strat-trading-err").state == "draft"
    journal.close()
    pool.close_all()
