"""SQLite integration tests for StrategySpec atomic governance & Screener v2."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from ditto_platform.foundation import SQLitePool
from ditto_strategy.specs.lifecycle import StrategyLifecycleError
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    ScreenerFilterRule,
    StrategyDraftPatch,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.screener import (
    ScreenerCandidate,
    ScreenerRunSnapshot,
    ScreenerSpec,
    _build_run_id,
)
from ditto_strategy.specs.store import (
    SQLiteScreenerStore,
    SQLiteStrategySpecStore,
)

_NOW = datetime(2026, 12, 13, 16, 0, tzinfo=UTC)


def _draft_spec(strategy_id: str = "strat-gov-1") -> StrategySpec:
    return StrategySpec(
        strategy_id=strategy_id,
        version=1,
        name="Governance Test",
        universe=UniverseMaskBlock(asset_class="stock", min_listing_days=60),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="mom20",
                    expression="ts_pct_change(eq.close, 20)",
                ),
            ),
            top_k=10,
            filter_rules=(
                ScreenerFilterRule(
                    column="score", operator="gte", threshold=0.2, label="Score >= 0.2"
                ),
            ),
        ),
        regime=RegimeExitBlock(),
        allocation=AllocationRebalanceBlock(enter_rank=10, exit_rank=15),
        execution=ExecutionAssumptionsBlock(),
        state="draft",
        created_at=_NOW,
        updated_at=_NOW,
    )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE strategy_spec SET state='active'",
        "UPDATE strategy_spec SET version=2",
        "UPDATE strategy_spec SET spec_hash='other'",
        "UPDATE strategy_spec SET spec_hash='', "
        "payload_json=json_set(payload_json, '$.spec_hash', '')",
        "UPDATE strategy_spec SET auto_follow_paper=1",
        "UPDATE strategy_spec SET paper_price_mode='next_vwap'",
        "UPDATE strategy_spec SET payload_json=json_remove(payload_json, '$.state')",
        "UPDATE strategy_spec SET payload_json="
        "json_set(payload_json, '$.strategy_id', 'wrong-id')",
        "UPDATE strategy_spec SET payload_json="
        "json_set(payload_json,'$.version',json('true'))",
        "UPDATE strategy_spec SET payload_json=json_remove(payload_json, '$.alpha')",
        "UPDATE strategy_spec SET payload_json=json_set(payload_json,'$.alpha',null)",
        "UPDATE strategy_spec SET payload_json=json_set(payload_json,'$.regime',42)",
        "UPDATE strategy_spec SET payload_json="
        "json_set(payload_json,'$.alpha.factors',json('[null]'))",
        "UPDATE strategy_spec SET payload_json="
        "json_set(payload_json,'$.alpha.top_k','not-a-number')",
        "UPDATE strategy_spec SET updated_at='wrong'",
    ],
)
def test_inconsistent_draft_row_cannot_overwrite_a_version(
    tmp_path: Path, statement: str
) -> None:
    pool = SQLitePool(str(tmp_path / "strategy_v3.sqlite"))
    try:
        store = SQLiteStrategySpecStore(pool)
        store.init_schema()
        base = store.create_draft(_draft_spec())
        conn = pool.get_connection()
        conn.execute(statement)
        conn.commit()
        original = conn.execute("SELECT * FROM strategy_spec").fetchall()
        proposal = base.with_updates(
            StrategyDraftPatch(name="unexpected"), updated_at=_NOW
        )
        with pytest.raises(StrategyLifecycleError):
            store.update_draft(proposal, expected=base)
        with pytest.raises(StrategyLifecycleError):
            store.get(base.strategy_id)
        with pytest.raises(StrategyLifecycleError):
            store.activate_version(base.strategy_id, now=_NOW)
        with pytest.raises(StrategyLifecycleError):
            store.clone_latest(base.strategy_id, now=_NOW)
        with pytest.raises(StrategyLifecycleError):
            store.archive_strategy(base.strategy_id, now=_NOW)
        with pytest.raises(StrategyLifecycleError):
            store.delete_draft_strategy(base.strategy_id)
        assert conn.execute("SELECT * FROM strategy_spec").fetchall() == original
    finally:
        pool.close_all()


def test_strategy_v3_store_prevents_zombie_actives_and_stale_draft_overwrite(
    tmp_path: Path,
) -> None:
    """Activating v2 archives v1; archiving kills all actives; stale update fails."""
    pool = SQLitePool(str(tmp_path / "strategy_v3.sqlite"))
    try:
        store = SQLiteStrategySpecStore(pool)
        store.init_schema()
        v1_draft = _draft_spec("s1")
        store.create_draft(v1_draft)

        # Round-trip preserves alpha.filter_rules losslessly.
        loaded = store.get("s1")
        assert loaded is not None
        assert loaded.alpha.filter_rules == v1_draft.alpha.filter_rules

        # Activate v1, then simulate a stale writer trying to update v1 as draft.
        v1_active = store.activate_version("s1", now=_NOW, auto_follow_paper=True)
        assert v1_active is not None
        assert v1_active.state == "active"

        stale_edit = v1_draft.with_updates(
            StrategyDraftPatch(name="Stale Overwrite"), updated_at=_NOW
        )
        with pytest.raises(StrategyLifecycleError, match="cannot update active"):
            store.update_draft(stale_edit)
        # Active v1 remains immutable.
        assert store.get("s1", version=1) == v1_active

        # Clone v1 -> v2 (draft), then activate v2 -> v1 must be auto-archived!
        v2_draft = store.clone_latest("s1", now=_NOW, new_name="V2 Draft")
        assert v2_draft is not None
        assert v2_draft.version == 2
        assert v2_draft.state == "draft"

        v2_active = store.activate_version("s1", now=_NOW, auto_follow_paper=True)
        assert v2_active is not None
        assert v2_active.version == 2
        actives = store.list_active()
        assert [(s.strategy_id, s.version) for s in actives] == [("s1", 2)]
        v1_reloaded = store.get("s1", version=1)
        assert v1_reloaded is not None
        assert v1_reloaded.state == "archived"
        assert v1_reloaded.auto_follow_paper is False

        # Clone v2 -> v3 (draft), then archive("s1") -> NO version of s1 remains active!
        v3_draft = store.clone_latest("s1", now=_NOW)
        assert v3_draft is not None
        assert v3_draft.version == 3
        archived = store.archive_strategy("s1", now=_NOW)
        assert archived is not None
        assert archived.state == "archived"
        assert store.list_active() == ()
    finally:
        pool.close_all()


def test_screener_store_saves_pre_open_and_post_close_same_day(
    tmp_path: Path,
) -> None:
    """Saving PRE_OPEN then POST_CLOSE on the same date never collides on run_id."""
    pool = SQLitePool(str(tmp_path / "screener_v2.sqlite"))
    try:
        store = SQLiteScreenerStore(pool)
        store.init_schema()
        spec = ScreenerSpec(
            screener_id="scr-phases",
            name="Dual Phase Screener",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="mom", expression="ts_pct_change(eq.close, 5)"
                    ),
                ),
                top_k=5,
            ),
        )
        day = date(2026, 3, 10)
        pre = ScreenerRunSnapshot(
            run_id=_build_run_id(spec.screener_id, spec.spec_hash, day, "PRE_OPEN"),
            screener_id=spec.screener_id,
            screener_name=spec.name,
            spec_hash=spec.spec_hash,
            trade_date=day,
            as_of_phase="PRE_OPEN",
            candidates=(
                ScreenerCandidate(
                    instrument_id=1,
                    ticker="000001.SZ",
                    name="Stock1",
                    rank=1,
                    score=1.0,
                ),
            ),
            created_at=_NOW,
        )
        post = ScreenerRunSnapshot(
            run_id=_build_run_id(spec.screener_id, spec.spec_hash, day, "POST_CLOSE"),
            screener_id=spec.screener_id,
            screener_name=spec.name,
            spec_hash=spec.spec_hash,
            trade_date=day,
            as_of_phase="POST_CLOSE",
            candidates=(
                ScreenerCandidate(
                    instrument_id=2,
                    ticker="000002.SZ",
                    name="Stock2",
                    rank=1,
                    score=2.0,
                ),
            ),
            created_at=_NOW,
        )
        assert pre.run_id != post.run_id
        store.save_run(pre)
        store.save_run(post)

        loaded_pre = store.get_run(
            spec.screener_id,
            spec_hash=spec.spec_hash,
            trade_date=day,
            as_of_phase="PRE_OPEN",
        )
        loaded_post = store.get_run(
            spec.screener_id,
            spec_hash=spec.spec_hash,
            trade_date=day,
            as_of_phase="POST_CLOSE",
        )
        assert loaded_pre is not None
        assert loaded_post is not None
        assert [c.instrument_id for c in loaded_pre.candidates] == [1]
        assert [c.instrument_id for c in loaded_post.candidates] == [2]
    finally:
        pool.close_all()
