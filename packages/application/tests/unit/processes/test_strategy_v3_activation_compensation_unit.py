"""Unit tests for StrategyV3 cross-DB activation pre-flight & compensation."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from ditto_application.processes.strategy.inputs import (
    AlphaFactorInput,
    AlphaRankingInput,
    StrategyCreateInput,
    UniverseMaskInput,
)
from ditto_application.processes.strategy.service import (
    StrategyRuntimeDeps,
    StrategyService,
)
from ditto_execution.paper.session import (
    InMemoryPaperSessionStore,
    PaperAutoFollowBinding,
    PaperSessionConflictError,
)
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_platform.foundation.db import SQLitePool
from ditto_strategy.specs.models import PaperPriceModeV3
from ditto_strategy.specs.store import SQLiteStrategySpecStore

NOW = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def _draft_input(strategy_id: str, name: str) -> StrategyCreateInput:
    return StrategyCreateInput(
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


def test_release_is_owner_scoped_across_accounts_and_repeatable() -> None:
    store = InMemoryPaperSessionStore()
    a = PaperAutoFollowBinding(
        account_id="paper:alpha",
        strategy_id="owner",
        auto_follow=True,
        price_mode="next_vwap",
        updated_at=NOW,
    )
    b = replace(a, account_id="paper:beta")
    c = replace(a, account_id="paper:gamma", strategy_id="later")
    for binding in (a, b, c):
        store.upsert_auto_follow_binding(binding)
    store.disable_auto_follow_for_strategy("owner", NOW)
    store.disable_auto_follow_for_strategy("owner", NOW)
    assert store.list_auto_follow_bindings() == (
        replace(a, auto_follow=False),
        replace(b, auto_follow=False),
        c,
    )
    assert store.list_auto_follow_bindings(enabled_only=True) == (c,)


def test_activation_compensates_new_binding_when_metadata_commit_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If metadata activate_version raises, new trading binding is disabled."""
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    store = SQLiteStrategySpecStore(pool)
    store.init_schema()
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    paper_store = InMemoryPaperSessionStore()

    service = StrategyService(
        store=store,
        dual_speed=MagicMock(),
        runtime=StrategyRuntimeDeps(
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

    # Strategy stays draft, trading.sqlite auto_follow is compensated to False,
    # AND no orphaned dedicated Paper account was left in trading.sqlite.
    spec = service.get_strategy("strat-fail-new")
    assert spec.state == "draft"
    binding = paper_store.get_auto_follow_binding("paper:strat-fail-new")
    assert binding is not None
    assert binding.auto_follow is False
    assert journal.get_account("paper:strat-fail-new") is None
    journal.close()
    pool.close_all()


@pytest.mark.parametrize("account_change", [False, True])
def test_rebind_restores_prior_binding_when_metadata_commit_fails(
    account_change: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If confirm_rebind fails on metadata DB, trading DB restores prior owner."""
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    store = SQLiteStrategySpecStore(pool)
    store.init_schema()
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    paper_store = InMemoryPaperSessionStore()

    service = StrategyService(
        store=store,
        dual_speed=MagicMock(),
        runtime=StrategyRuntimeDeps(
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
        if account_change:
            current = paper_store.get_auto_follow_binding("paper:strat-owner")
            assert current is not None
            paper_store.upsert_auto_follow_binding(
                replace(current, price_mode="next_vwap")
            )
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
    if account_change:
        assert restored.strategy_id == "strat-challenger"
        assert restored.price_mode == "next_vwap"
    else:
        assert restored.strategy_id == "strat-owner"
    assert restored.auto_follow is True
    journal.close()
    pool.close_all()


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("trading sqlite io error"),
        PaperSessionConflictError("paper session store is closed"),
    ],
)
def test_trading_db_failure_leaves_metadata_strategy_in_draft(
    tmp_path: Path,
    failure: Exception,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If trading DB fails before metadata write, strategy stays untouched draft."""
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    store = SQLiteStrategySpecStore(pool)
    store.init_schema()
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    paper_store = InMemoryPaperSessionStore()

    service = StrategyService(
        store=store,
        dual_speed=MagicMock(),
        runtime=StrategyRuntimeDeps(
            paper_store=paper_store,
            account_journal=journal,
        ),
        clock_fn=lambda: NOW,
    )
    service.create_from_input(_draft_input("strat-trading-err", "Trading Error"))

    def _boom_upsert(*args: object, **kwargs: object) -> object:
        raise failure

    monkeypatch.setattr(paper_store, "upsert_auto_follow_binding", _boom_upsert)
    with pytest.raises(type(failure), match=str(failure)):
        service.activate_with_binding(
            "strat-trading-err",
            paper_binding_mode="auto_create_dedicated",
            initial_cash=100_000.0,
        )

    assert service.get_strategy("strat-trading-err").state == "draft"
    journal.close()
    pool.close_all()


def test_rebind_strategy_to_different_paper_disables_old_paper_auto_follow(
    tmp_path: Path,
) -> None:
    """Regression (#15): rebinding S1 from paper:s1 to paper:other enforces 1:1."""
    from ditto_portfolio.account_ledger import AccountDefinition, AccountKind

    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    store = SQLiteStrategySpecStore(pool)
    store.init_schema()
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    paper_store = InMemoryPaperSessionStore()

    service = StrategyService(
        store=store,
        dual_speed=MagicMock(),
        runtime=StrategyRuntimeDeps(
            paper_store=paper_store,
            account_journal=journal,
        ),
        clock_fn=lambda: NOW,
    )
    service.create_from_input(_draft_input("s1", "Strategy One"))
    service.activate_with_binding(
        "s1",
        paper_binding_mode="auto_create_dedicated",
        initial_cash=200_000.0,
    )
    old_binding = paper_store.get_auto_follow_binding("paper:s1")
    assert old_binding is not None
    assert old_binding.auto_follow is True

    journal.create_account(
        AccountDefinition(
            account_id="paper:other",
            kind=AccountKind.PAPER,
            name="Other Paper",
            opened_at=NOW,
            currency="CNY",
        )
    )
    # Create Draft v2 and re-activate onto paper:other
    service.clone("s1")
    service.activate_with_binding(
        "s1",
        paper_binding_mode="bind_existing",
        target_paper_account_id="paper:other",
    )

    old_after = paper_store.get_auto_follow_binding("paper:s1")
    new_after = paper_store.get_auto_follow_binding("paper:other")
    assert old_after is not None
    assert old_after.auto_follow is False
    assert new_after is not None
    assert new_after.strategy_id == "s1"
    assert new_after.auto_follow is True
    journal.close()
    pool.close_all()


def test_activate_with_auto_follow_false_persists_false_in_both_dbs(
    tmp_path: Path,
) -> None:
    """Regression (#15): auto_follow_paper=False stays False in both DBs."""
    from ditto_portfolio.account_ledger import AccountDefinition, AccountKind

    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    store = SQLiteStrategySpecStore(pool)
    store.init_schema()
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    paper_store = InMemoryPaperSessionStore()
    journal.create_account(
        AccountDefinition(
            account_id="paper:manual-follow",
            kind=AccountKind.PAPER,
            name="Manual Follow Paper",
            opened_at=NOW,
            currency="CNY",
        )
    )

    service = StrategyService(
        store=store,
        dual_speed=MagicMock(),
        runtime=StrategyRuntimeDeps(
            paper_store=paper_store,
            account_journal=journal,
        ),
        clock_fn=lambda: NOW,
    )
    service.create_from_input(_draft_input("s-nofollow", "No Follow"))
    out = service.activate_with_binding(
        "s-nofollow",
        auto_follow_paper=False,
        paper_binding_mode="bind_existing",
        target_paper_account_id="paper:manual-follow",
    )

    assert out.spec.auto_follow_paper is False
    binding = paper_store.get_auto_follow_binding("paper:manual-follow")
    assert binding is not None
    assert binding.auto_follow is False
    journal.close()
    pool.close_all()


def test_concurrent_bind_existing_loser_does_not_clobber_winner_auto_follow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression (#15): concurrent bind_existing serializes & preserves winner."""
    import threading

    from ditto_portfolio.account_ledger import AccountDefinition, AccountKind

    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    store = SQLiteStrategySpecStore(pool)
    store.init_schema()
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    paper_store = InMemoryPaperSessionStore()
    journal.create_account(
        AccountDefinition(
            account_id="paper:shared",
            kind=AccountKind.PAPER,
            name="Shared Paper",
            opened_at=NOW,
            currency="CNY",
        )
    )

    service = StrategyService(
        store=store,
        dual_speed=MagicMock(),
        runtime=StrategyRuntimeDeps(
            paper_store=paper_store,
            account_journal=journal,
        ),
        clock_fn=lambda: NOW,
    )
    service.create_from_input(_draft_input("s-win", "Winner"))
    service.create_from_input(_draft_input("s-lose", "Loser"))

    orig_activate = store.activate_version
    loser_entered = threading.Event()
    winner_started = threading.Event()

    def _race_activate(
        strategy_id: str,
        *,
        now: datetime,
        expected_revision: tuple[int, str],
        auto_follow_paper: bool | None = None,
        paper_price_mode: PaperPriceModeV3 | None = None,
    ) -> object:
        draft = store.get(strategy_id)
        assert draft is not None
        assert expected_revision == draft.revision
        if strategy_id == "s-lose":
            loser_entered.set()
            assert winner_started.wait(timeout=5.0)
            raise RuntimeError("s-lose metadata commit failed")
        return orig_activate(
            strategy_id,
            now=now,
            expected_revision=expected_revision,
            auto_follow_paper=auto_follow_paper,
            paper_price_mode=paper_price_mode,
        )

    monkeypatch.setattr(store, "activate_version", _race_activate)

    errors: list[tuple[str, Exception]] = []

    def _run(sid: str) -> None:
        if sid == "s-win":
            winner_started.set()
        try:
            service.activate_with_binding(
                sid,
                paper_binding_mode="bind_existing",
                target_paper_account_id="paper:shared",
                confirm_rebind=False,
            )
        except Exception as exc:
            errors.append((sid, exc))

    t2 = threading.Thread(target=_run, args=("s-lose",))
    t2.start()
    assert loser_entered.wait(timeout=2.0), errors
    t1 = threading.Thread(target=_run, args=("s-win",))
    t1.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert not t1.is_alive()
    assert not t2.is_alive()
    assert len(errors) == 1
    assert errors[0][0] == "s-lose"
    assert str(errors[0][1]) == "s-lose metadata commit failed"
    binding = paper_store.get_auto_follow_binding("paper:shared")
    assert binding is not None
    assert binding.strategy_id == "s-win"
    assert binding.auto_follow is True
    journal.close()
    pool.close_all()
