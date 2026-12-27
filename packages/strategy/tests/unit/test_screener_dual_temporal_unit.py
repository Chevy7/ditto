"""Unit tests for Screener v2 dual-temporal context, prev_rank & stay_days."""

from __future__ import annotations

from datetime import UTC, date, datetime

import polars as pl
import pytest
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    UniverseMaskBlock,
)
from ditto_strategy.specs.screener import (
    ScreenerBlockRunner,
    ScreenerSpec,
    ScreenerTemporalContext,
)

_T0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _make_spec(top_k: int = 10) -> ScreenerSpec:
    return ScreenerSpec(
        screener_id="scr-momentum",
        name="Momentum Top10",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="mom20", expression="close"),),
            composite_expression="close",
            top_k=top_k,
        ),
    )


def _panel(trade_day: date, scores: list[tuple[int, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "trade_date": trade_day,
                "instrument_id": iid,
                "ts_code": f"{iid:06d}.SH",
                "name": f"Stock-{iid}",
                "score": score,
                "close": 100.0 + score,
                "__tradable_mask__": True,
            }
            for iid, score in scores
        ]
    )


@pytest.mark.unit
def test_screener_enriches_prev_rank_stay_days_thresholds_and_temporal_context() -> (
    None
):
    """Screener run computes prev_rank, stay_days, K1/K2, and temporal triad."""
    runner = ScreenerBlockRunner()
    spec = _make_spec(top_k=10)

    # Day 1 (2026-12-11): 603501 (#1), 600519 (#2)
    snap_d1 = runner.enrich_snapshot(
        runner.run_on_panel(
            spec=spec,
            scored_panel=_panel(date(2026, 12, 11), [(603501, 0.9), (600519, 0.7)]),
            trade_date=date(2026, 12, 11),
            as_of_phase="POST_CLOSE",
            created_at=_T0,
        ),
        entry_rank_threshold=10,
        exit_rank_threshold=30,
        temporal_context=ScreenerTemporalContext(
            observation_date=date(2026, 12, 11),
            basis_close_date=date(2026, 12, 11),
            earliest_executable_date=date(2026, 12, 14),
        ),
    )

    # Day 2 (2026-12-14): 600519 (#1), 603501 (#2) -> both consecutive!
    snap_d2 = runner.enrich_snapshot(
        runner.run_on_panel(
            spec=spec,
            scored_panel=_panel(date(2026, 12, 14), [(600519, 0.95), (603501, 0.8)]),
            trade_date=date(2026, 12, 14),
            as_of_phase="POST_CLOSE",
            created_at=_T0,
        ),
        prior_snapshots=(snap_d1,),
        entry_rank_threshold=10,
        exit_rank_threshold=30,
        temporal_context=ScreenerTemporalContext(
            observation_date=date(2026, 12, 14),
            basis_close_date=date(2026, 12, 14),
            earliest_executable_date=date(2026, 12, 15),
        ),
    )

    # Day 3 (2026-12-15): 688981 newly added (#1), 603501 (#2), 600519 exited!
    snap_d3 = runner.enrich_snapshot(
        runner.run_on_panel(
            spec=spec,
            scored_panel=_panel(date(2026, 12, 15), [(688981, 0.99), (603501, 0.85)]),
            trade_date=date(2026, 12, 15),
            as_of_phase="POST_CLOSE",
            created_at=_T0,
        ),
        prior_snapshots=(snap_d2, snap_d1),
        entry_rank_threshold=10,
        exit_rank_threshold=30,
        temporal_context=ScreenerTemporalContext(
            observation_date=date(2026, 12, 15),
            basis_close_date=date(2026, 12, 15),
            earliest_executable_date=date(2026, 12, 16),
        ),
    )

    assert snap_d3.entry_rank_threshold == 10
    assert snap_d3.exit_rank_threshold == 30
    assert snap_d3.temporal_context == ScreenerTemporalContext(
        observation_date=date(2026, 12, 15),
        basis_close_date=date(2026, 12, 15),
        earliest_executable_date=date(2026, 12, 16),
    )

    by_id = {c.instrument_id: c for c in snap_d3.candidates}
    assert by_id[688981].rank == 1
    assert by_id[688981].prev_rank is None
    assert by_id[688981].stay_days == 1
    assert by_id[688981].entry_rank_threshold == 10
    assert by_id[688981].exit_rank_threshold == 30

    assert by_id[603501].rank == 2
    assert by_id[603501].prev_rank == 2
    assert by_id[603501].stay_days == 3

    # Stale prev_rank from a different comparison must never be borrowed.
    from dataclasses import replace

    snap_d3 = replace(
        snap_d3,
        candidates=tuple(
            replace(c, prev_rank=99) if c.instrument_id == 688981 else c
            for c in snap_d3.candidates
        ),
    )
    # Verify daily changes propagate prev_rank, stay_days & temporal_context.
    changes = runner.compute_change_list(
        observation_date=date(2026, 12, 15),
        watched_pairs=((snap_d3, snap_d2),),
        temporal_context=snap_d3.temporal_context,
    )
    assert changes.temporal_context == snap_d3.temporal_context
    # Same universe, same spec, actual ranks on both dates across K1/K2.
    prior = replace(
        snap_d3,
        candidates=tuple(
            replace(c, rank=14 if c.instrument_id == 688981 else 16)
            for c in snap_d3.candidates
        ),
        trade_date=snap_d2.trade_date,
    )
    now = replace(
        snap_d3,
        candidates=tuple(
            replace(c, rank=1 if c.instrument_id == 688981 else 31)
            for c in snap_d3.candidates
        ),
    )
    transitions = runner.compute_change_list(
        observation_date=now.trade_date, watched_pairs=((now, prior),)
    )
    assert {
        item.instrument_id: (
            item.sources[0].prev_rank,
            item.sources[0].rank,
            item.sources[0].change_kind,
        )
        for item in transitions.items
    } == {688981: (14, 1, "added"), 603501: (16, 31, "exited")}
    item_by_id = {it.instrument_id: it for it in changes.items}
    added_src = item_by_id[688981].sources[0]
    assert added_src.change_kind == "added"
    assert added_src.rank == 1
    assert added_src.prev_rank is None
    assert added_src.stay_days == 1
    assert added_src.entry_rank_threshold == 10
    assert added_src.exit_rank_threshold == 30

    exited_src = item_by_id[600519].sources[0]
    assert exited_src.change_kind == "exited"
    assert exited_src.prev_rank == 1
    assert exited_src.stay_days == 2
