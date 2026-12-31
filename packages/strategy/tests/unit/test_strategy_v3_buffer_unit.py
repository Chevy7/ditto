"""Unit tests for StrategySpec, Buffer rebalance, lifecycle & Screener v2."""

from __future__ import annotations

from datetime import UTC, date, datetime

import polars as pl
import pytest
from ditto_strategy.specs.buffer import (
    apply_buffer_selection,
    rank_scores,
    simulate_buffer_turnover,
)
from ditto_strategy.specs.diff import compute_spec_diff
from ditto_strategy.specs.lifecycle import (
    StrategyLifecycleError,
    activate_strategy,
    archive_strategy,
    clone_to_draft,
)
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    ScreenerFilterRule,
    StrategyDraftPatch,
    StrategySpec,
    StrategySpecValidationError,
    UniverseMaskBlock,
)
from ditto_strategy.specs.screener import (
    ScreenerBlockRunner,
    ScreenerSpec,
)

_NOW = datetime(2026, 12, 13, 16, 0, tzinfo=UTC)


def _sample_spec(
    *,
    strategy_id: str = "strat-mom-v3",
    enter_rank: int = 10,
    exit_rank: int = 15,
) -> StrategySpec:
    return StrategySpec(
        strategy_id=strategy_id,
        version=1,
        name="A股动量低波策略",
        description="5 积木基准策略",
        universe=UniverseMaskBlock(
            asset_class="stock",
            exclude_st=True,
            exclude_suspended=True,
            min_listing_days=60,
            exclude_one_word_limit=True,
            allowed_boards=("MAIN", "CHINEXT"),
            min_adv_20d=20_000_000.0,
            exclude_recent_unlock_30d=True,
        ),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="mom_20",
                    expression="ts_pct_change(eq.close, 20)",
                    weight=0.6,
                ),
                AlphaFactorTerm(
                    name="low_vol_20",
                    expression="ts_std(ts_pct_change(eq.close, 1), 20)",
                    weight=0.4,
                    direction="asc",
                ),
            ),
            combine_method="equal_weight",
            holding_period=5,
            top_k=enter_rank,
        ),
        regime=RegimeExitBlock(
            macro_regime_filter="risk_on_only",
            breadth_min_ratio=0.35,
            trailing_stop_rate=0.08,
            april_small_cap_empty=True,
            benchmark_ma_window=60,
        ),
        allocation=AllocationRebalanceBlock(
            allocation_method="risk_parity",
            rebalance_freq="weekly",
            cash_target=0.05,
            max_single_weight=0.15,
            enter_rank=enter_rank,
            exit_rank=exit_rank,
        ),
        execution=ExecutionAssumptionsBlock(
            price_mode="next_open",
            commission_rate=0.0003,
            stamp_duty_rate=0.0005,
            transfer_fee_rate=0.00001,
            base_slippage_bps=2.0,
            impact_model="square_root",
            impact_y=0.25,
            max_adv_participation=0.05,
        ),
        created_at=_NOW,
        updated_at=_NOW,
    )


def test_strategy_spec_v3_hash_determinism_and_validation() -> None:
    s1 = _sample_spec()
    s2 = _sample_spec()
    assert s1.spec_hash == s2.spec_hash
    assert s1.spec_hash.startswith("strategy-spec-v3:sha256:")

    # Lifecycle state changes do not alter canonical 5-block spec_hash.
    active = activate_strategy(s1, now=_NOW, auto_follow_paper=True)
    assert active.spec_hash == s1.spec_hash

    with pytest.raises(StrategySpecValidationError, match="exit_rank"):
        AllocationRebalanceBlock(enter_rank=15, exit_rank=10)

    block2 = AlphaRankingBlock.from_factor_lab_block2(
        combine_method="ic_ir_weighted",
        factors=(
            {"name": "roe", "expression": "fin.roe_ttm", "weight": 0.5},
            {"name": "mom", "expression": "ts_pct_change(eq.close, 20)", "weight": 0.5},
        ),
        holding_period=10,
        composite_expression=(
            "0.5 * cs_zscore((fin.roe_ttm))"
            " + 0.5 * cs_zscore((ts_pct_change(eq.close, 20)))"
        ),
        top_k=15,
    )
    assert len(block2.factors) == 2
    assert block2.combine_method == "ic_ir_weighted"


def test_three_state_lifecycle_and_field_level_diff() -> None:
    draft = _sample_spec(enter_rank=10, exit_rank=15)
    assert draft.state == "draft"

    active = activate_strategy(
        draft, now=_NOW, auto_follow_paper=True, paper_price_mode="next_vwap"
    )
    assert active.state == "active"
    assert active.auto_follow_paper is True
    assert active.paper_price_mode == "next_vwap"

    with pytest.raises(StrategySpecValidationError, match="only draft"):
        active.with_updates(StrategyDraftPatch(name="Illegal Edit"), updated_at=_NOW)

    archived = archive_strategy(active, now=_NOW)
    assert archived.state == "archived"
    assert archived.auto_follow_paper is False

    with pytest.raises(StrategyLifecycleError, match="archived strategy"):
        activate_strategy(archived, now=_NOW)

    cloned = clone_to_draft(archived, now=_NOW)
    assert cloned.state == "draft"
    assert cloned.version == 2
    assert cloned.parent_version == 1
    assert cloned.parent_spec_hash == archived.spec_hash

    edited = cloned.with_updates(
        StrategyDraftPatch(
            allocation=AllocationRebalanceBlock(
                allocation_method="risk_parity",
                rebalance_freq="monthly",
                cash_target=0.05,
                max_single_weight=0.15,
                enter_rank=10,
                exit_rank=20,
            ),
        ),
        updated_at=_NOW,
    )
    diffs = compute_spec_diff(archived, edited)
    diff_paths = {(d.block, d.path) for d in diffs}
    assert ("allocation", "rebalance_freq") in diff_paths
    assert ("allocation", "exit_rank") in diff_paths
    assert ("universe", "exclude_st") not in diff_paths


def test_buffer_selection_retains_buffer_zone_and_lowers_turnover() -> None:
    # Holdings={1,2,3}; ranks: 4->#1, 1->#2, 5->#3, 2->#4 (buffer), 6->#5, 3->#6 (exit)
    ranked = rank_scores({4: 10.0, 1: 9.0, 5: 8.0, 2: 7.0, 6: 6.0, 3: 5.0})
    result = apply_buffer_selection(
        current_holdings={1, 2, 3},
        ranked_candidates=ranked,
        enter_rank=3,
        exit_rank=5,
    )
    assert result.retained_in_buffer == (2,)
    assert result.exited == (3,)
    assert result.entered == (4,)
    assert set(result.selected) == {1, 2, 4}

    # Multi-period noisy scores: Buffer (K_1=3, K_2=6) lowers turnover vs (3, 3).
    score_series = [
        {1: 10.0, 2: 9.0, 3: 8.0, 4: 7.0, 5: 6.0, 6: 5.0, 7: 4.0},
        {4: 10.0, 1: 9.0, 5: 8.0, 2: 7.5, 3: 7.0, 6: 6.0, 7: 4.0},
        {1: 10.0, 2: 9.5, 3: 8.5, 6: 8.0, 4: 7.0, 5: 6.0, 7: 4.0},
        {5: 10.0, 4: 9.0, 1: 8.5, 2: 8.0, 3: 7.5, 6: 6.0, 7: 4.0},
        {1: 10.0, 3: 9.0, 2: 8.5, 4: 8.0, 5: 7.0, 6: 6.0, 7: 4.0},
    ]
    no_buffer_turnover, _ = simulate_buffer_turnover(
        score_series, enter_rank=3, exit_rank=3
    )
    buffered_turnover, _ = simulate_buffer_turnover(
        score_series, enter_rank=3, exit_rank=6
    )
    assert buffered_turnover < no_buffer_turnover


def test_screener_block_runner_changes_aggregation_and_lossless_draft() -> None:
    universe = UniverseMaskBlock(
        asset_class="stock",
        exclude_st=True,
        min_adv_20d=10_000_000.0,
        allowed_boards=("MAIN",),
    )
    alpha_mom = AlphaRankingBlock(
        factors=(
            AlphaFactorTerm(name="mom_20", expression="ts_pct_change(eq.close, 20)"),
        ),
        top_k=2,
    )
    alpha_lowvol = AlphaRankingBlock(
        factors=(
            AlphaFactorTerm(
                name="low_vol",
                expression="-ts_std(ts_pct_change(eq.close, 1), 20)",
            ),
        ),
        top_k=2,
    )
    scr_mom = ScreenerSpec(
        screener_id="scr-mom",
        name="动量突破",
        universe=universe,
        alpha=alpha_mom,
        filter_rules=(
            ScreenerFilterRule(
                column="score", operator="gte", threshold=0.5, label="20日动量"
            ),
        ),
    )
    scr_lv = ScreenerSpec(
        screener_id="scr-lv",
        name="低波质量",
        universe=universe,
        alpha=alpha_lowvol,
    )
    runner = ScreenerBlockRunner()

    day1 = date(2026, 12, 10)
    day2 = date(2026, 12, 11)
    panel_d1 = pl.DataFrame(
        {
            "trade_date": [day1, day1, day1],
            "instrument_id": [101, 102, 103],
            "ts_code": ["000001.SZ", "600519.SH", "000858.SZ"],
            "name": ["平安银行", "贵州茅台", "五粮液"],
            "close": [10.0, 1500.0, 130.0],
            "score": [0.9, 0.7, 0.3],
            "__tradable_mask__": [True, True, True],
        }
    )
    panel_d2 = pl.DataFrame(
        {
            "trade_date": [day2, day2, day2],
            "instrument_id": [101, 102, 103],
            "ts_code": ["000001.SZ", "600519.SH", "000858.SZ"],
            "name": ["平安银行", "贵州茅台", "五粮液"],
            "close": [10.2, 1510.0, 135.0],
            "score": [0.95, 0.4, 0.85],
            "__tradable_mask__": [True, True, True],
        }
    )
    # Screener 1 (mom): d1=[101, 102], d2=[101, 103] -> 103 added, 102 exited
    run_m1 = runner.run_on_panel(
        spec=scr_mom,
        scored_panel=panel_d1,
        trade_date=day1,
        as_of_phase="POST_CLOSE",
        created_at=_NOW,
    )
    run_m2 = runner.run_on_panel(
        spec=scr_mom,
        scored_panel=panel_d2,
        trade_date=day2,
        as_of_phase="POST_CLOSE",
        created_at=_NOW,
    )
    # Screener 2 (low_vol): d1=[102, 103], d2=[101, 102] -> 101 added, 103 exited
    panel_lv_d1 = panel_d1.with_columns(pl.Series("score", [0.1, 0.9, 0.8]))
    panel_lv_d2 = panel_d2.with_columns(pl.Series("score", [0.95, 0.9, 0.2]))
    run_l1 = runner.run_on_panel(
        spec=scr_lv,
        scored_panel=panel_lv_d1,
        trade_date=day1,
        as_of_phase="POST_CLOSE",
        created_at=_NOW,
    )
    run_l2 = runner.run_on_panel(
        spec=scr_lv,
        scored_panel=panel_lv_d2,
        trade_date=day2,
        as_of_phase="POST_CLOSE",
        created_at=_NOW,
    )

    changes = runner.compute_change_list(
        observation_date=day2,
        watched_pairs=[(run_m2, run_m1), (run_l2, run_l1)],
    )
    assert changes.status == "changes_found"
    by_id = {item.instrument_id: item for item in changes.items}
    # Instrument 103 appears ONCE with BOTH sources (mom added + low_vol exited)!
    assert set(by_id) == {101, 102, 103}
    assert len(by_id[103].sources) == 2
    assert {(s.screener_id, s.change_kind) for s in by_id[103].sources} == {
        ("scr-mom", "added"),
        ("scr-lv", "exited"),
    }

    # Honest empty states
    assert (
        runner.compute_change_list(observation_date=day2, watched_pairs=[]).status
        == "no_watched_rules"
    )
    assert (
        runner.compute_change_list(
            observation_date=day2, watched_pairs=[(None, None)]
        ).status
        == "waiting_close"
    )
    assert (
        runner.compute_change_list(
            observation_date=day2, watched_pairs=[(run_m2, None)]
        ).status
        == "no_comparable_prior"
    )
    assert (
        runner.compute_change_list(
            observation_date=day2, watched_pairs=[(run_m2, run_m2)]
        ).status
        == "no_comparable_prior"
    )

    # 100% lossless conversion to StrategySpec draft (preserving filter_rules).
    draft = runner.to_strategy_draft(scr_mom, strategy_id="from-scr-mom", now=_NOW)
    assert draft.state == "draft"
    assert draft.universe == scr_mom.universe
    assert draft.alpha.factors == scr_mom.alpha.factors
    assert draft.alpha.filter_rules == scr_mom.filter_rules
    assert draft.source_screener_id == "scr-mom"

    # PRE_OPEN selects strictly latest bar < trade_date (never empty or leaking day2).
    combined_panel = pl.concat([panel_d1, panel_d2])
    pre_open_run = runner.run_on_panel(
        spec=scr_mom,
        scored_panel=combined_panel,
        trade_date=day2,
        as_of_phase="PRE_OPEN",
        created_at=_NOW,
    )
    assert [c.instrument_id for c in pre_open_run.candidates] == [101, 102]
    assert pre_open_run.run_id != run_m2.run_id

    # Market-cap bounds resolve eq.total_mv and fail closed when absent.
    cap_spec = ScreenerSpec(
        screener_id="scr-cap",
        name="Small Cap",
        universe=UniverseMaskBlock(asset_class="stock", max_market_cap=5_000_000_000.0),
        alpha=alpha_mom,
    )
    panel_with_mv = panel_d1.with_columns(
        pl.Series("eq.total_mv", [2_000_000_000.0, 20_000_000_000.0, 3_000_000_000.0])
    )
    cap_run = runner.run_on_panel(
        spec=cap_spec,
        scored_panel=panel_with_mv,
        trade_date=day1,
        as_of_phase="POST_CLOSE",
        created_at=_NOW,
    )
    assert [c.instrument_id for c in cap_run.candidates] == [101, 103]
    with pytest.raises(StrategySpecValidationError, match="total_market_cap"):
        runner.run_on_panel(
            spec=cap_spec,
            scored_panel=panel_d1,
            trade_date=day1,
            as_of_phase="POST_CLOSE",
            created_at=_NOW,
        )

    # Unknown ScreenerFilterRule column fails closed instead of passing all rows.
    bad_rule_spec = ScreenerSpec(
        screener_id="scr-bad-col",
        name="Bad Col",
        universe=universe,
        alpha=alpha_mom,
        filter_rules=(
            ScreenerFilterRule(column="does_not_exist", operator="gt", threshold=0.0),
        ),
    )
    with pytest.raises(
        StrategySpecValidationError, match="unknown screener filter column"
    ):
        runner.run_on_panel(
            spec=bad_rule_spec,
            scored_panel=panel_d1,
            trade_date=day1,
            as_of_phase="POST_CLOSE",
            created_at=_NOW,
        )
