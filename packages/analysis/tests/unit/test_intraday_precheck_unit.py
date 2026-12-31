"""Unit tests for pure zero-I/O 4-level auction and 5-level liquidity prechecker."""

from __future__ import annotations

import math

import pytest
from ditto_analysis.intraday.precheck import (
    AuctionPointInput,
    AuctionSnapshotInput,
    DepthLevel,
    OrderBookSnapshotInput,
    PreOpenEvaluationInput,
    compute_order_book_metrics,
    evaluate_pre_open_and_liquidity,
)


def _levels(prices: list[float], shares: list[float]) -> tuple[DepthLevel, ...]:
    return tuple(
        DepthLevel(price=p, volume_shares=v, amount_cny=p * v)
        for p, v in zip(prices, shares, strict=True)
    )


def test_order_book_metrics_hand_calculated_spread_obi5_and_depth_ratio() -> None:
    # Bid1=10.00, Ask1=10.02 -> mid=10.01 -> spread_bps = 0.02/10.01*10000 = 19.9800 bps
    quote = OrderBookSnapshotInput(
        last_price=10.01,
        pre_close=10.00,
        buy_levels=_levels(
            [10.00, 9.99, 9.98, 9.97, 9.96],
            [2000.0, 1000.0, 1000.0, 1000.0, 1000.0],
        ),
        sell_levels=_levels(
            [10.02, 10.03, 10.04, 10.05, 10.06],
            [1000.0, 1000.0, 1000.0, 1000.0, 1000.0],
        ),
    )
    metrics = compute_order_book_metrics(
        quote,
        side="buy",
        planned_order_cny=10_000.0,
    )
    expected_spread = (10.02 - 10.00) / 10.01 * 10_000.0
    assert metrics.spread_bps == pytest.approx(expected_spread)

    # Exact Cont-Kukanov-Stoikov exponential weights w_i = exp(-0.5 * (i - 1))
    weights = [math.exp(-0.5 * i) for i in range(5)]
    w_bid = sum(
        w * v for w, v in zip(weights, [2000, 1000, 1000, 1000, 1000], strict=True)
    )
    w_ask = sum(
        w * v for w, v in zip(weights, [1000, 1000, 1000, 1000, 1000], strict=True)
    )
    expected_obi5 = (w_bid - w_ask) / (w_bid + w_ask)
    assert metrics.obi_5 == pytest.approx(expected_obi5)

    expected_ask_depth = sum(p * 1000.0 for p in [10.02, 10.03, 10.04, 10.05, 10.06])
    assert metrics.ask_depth_5_cny == pytest.approx(expected_ask_depth)
    assert metrics.same_side_depth_5_cny == pytest.approx(expected_ask_depth)
    assert metrics.order_to_depth_ratio == pytest.approx(10_000.0 / expected_ask_depth)
    assert metrics.liquidity_warning is False


def test_quote_without_a_book_is_not_proof_of_liquidity() -> None:
    # Prices without any depth (HTTP fallback) must not read as a green light.
    depthless = OrderBookSnapshotInput(
        last_price=10.01,
        pre_close=10.00,
        buy_levels=(),
        sell_levels=(),
    )
    metrics = compute_order_book_metrics(depthless, side="buy")
    assert metrics.spread_bps is None
    assert metrics.obi_5 is None
    assert metrics.liquidity_warning is True
    assert metrics.warning_reasons == (
        "5-level depth unavailable; liquidity cannot be assessed",
    )

    assessment = evaluate_pre_open_and_liquidity(
        PreOpenEvaluationInput(
            side="buy",
            depth_quote=depthless,
            prev_close=10.00,
            atr_20=0.25,
            adv_20_shares=2_000_000.0,
            is_suspended=False,
            is_st=False,
        )
    )
    assert assessment.verdict == "tight_liquidity"


def test_evaluation_without_any_live_price_is_never_executable() -> None:
    # No quote and no auction is unknown liquidity, not a green light.
    assessment = evaluate_pre_open_and_liquidity(
        PreOpenEvaluationInput(
            side="buy",
            depth_quote=None,
            prev_close=10.00,
            atr_20=0.25,
            adv_20_shares=2_000_000.0,
            is_suspended=False,
            is_st=False,
        )
    )

    assert assessment.verdict == "tight_liquidity"
    assert assessment.reasons == ("Live quote unavailable; liquidity not assessed",)


def test_precheck_four_verdict_levels_and_0920_0925_trend() -> None:
    liquid_quote = OrderBookSnapshotInput(
        last_price=10.10,
        pre_close=10.00,
        buy_levels=_levels([10.09, 10.08], [20_000.0, 20_000.0]),
        sell_levels=_levels([10.10, 10.11], [20_000.0, 20_000.0]),
    )
    mild_auction = AuctionSnapshotInput(
        pre_close=10.00,
        open_price=10.10,  # +1% -> gap_atr = 0.10 / 0.25 = 0.40
        open_volume_shares=100_000.0,
        open_amount_cny=1_010_000.0,
        series=(
            AuctionPointInput(
                "09:20:00", 9 * 3600 + 20 * 60, 10.02, 50_000.0, 10_000.0, 1
            ),
            AuctionPointInput(
                "09:24:30", 9 * 3600 + 24 * 60 + 30, 10.10, 100_000.0, 25_000.0, 1
            ),
        ),
    )

    # 1. executable
    ok = evaluate_pre_open_and_liquidity(
        PreOpenEvaluationInput(
            side="buy",
            auction=mild_auction,
            depth_quote=liquid_quote,
            prev_close=10.00,
            atr_20=0.25,
            adv_20_shares=2_000_000.0,
            planned_order_cny=20_000.0,
            is_suspended=False,
            is_st=False,
        )
    )
    assert ok.verdict == "executable"
    assert ok.gap_pct == pytest.approx(0.01)
    assert ok.gap_atr == pytest.approx(0.40)
    assert ok.auction_vol_ratio == pytest.approx(0.05)
    assert ok.auction_trend_0920_0925 == "rising"
    assert ok.auction_unmatched_bias == "buy_imbalance"
    assert ok.reasons == ()

    # 2. tight_liquidity (> 25% of 5-level depth OR spread > 30 bps)
    tight_by_impact = evaluate_pre_open_and_liquidity(
        PreOpenEvaluationInput(
            side="buy",
            auction=mild_auction,
            depth_quote=liquid_quote,
            prev_close=10.00,
            atr_20=0.25,
            adv_20_shares=2_000_000.0,
            planned_order_cny=150_000.0,  # > 25% of ~404,200 CNY ask depth
            is_suspended=False,
            is_st=False,
        )
    )
    assert tight_by_impact.verdict == "tight_liquidity"
    assert tight_by_impact.order_to_depth_ratio is not None
    assert tight_by_impact.order_to_depth_ratio > 0.25
    assert any("订单金额" in r and "25%" in r for r in tight_by_impact.reasons)
    assert all("1R" not in r for r in tight_by_impact.reasons)

    wide_spread_quote = OrderBookSnapshotInput(
        last_price=10.02,
        pre_close=10.00,
        buy_levels=_levels([10.00], [50_000.0]),
        sell_levels=_levels([10.04], [50_000.0]),  # spread ~ 39.92 bps > 30 bps
    )
    tight_by_spread = evaluate_pre_open_and_liquidity(
        PreOpenEvaluationInput(
            side="buy",
            auction=mild_auction,
            depth_quote=wide_spread_quote,
            prev_close=10.00,
            atr_20=0.25,
            adv_20_shares=2_000_000.0,
            planned_order_cny=5_000.0,
            is_suspended=False,
            is_st=False,
        )
    )
    assert tight_by_spread.verdict == "tight_liquidity"
    assert tight_by_spread.spread_bps is not None
    assert tight_by_spread.spread_bps > 30.0

    # 3. chase_warning (Gap_ATR > 1.5)
    chase_auction = AuctionSnapshotInput(
        pre_close=10.00,
        open_price=10.50,  # gap_atr = 0.50 / 0.25 = 2.0 > 1.5
        open_volume_shares=300_000.0,
        open_amount_cny=3_150_000.0,
    )
    chase = evaluate_pre_open_and_liquidity(
        PreOpenEvaluationInput(
            side="buy",
            auction=chase_auction,
            depth_quote=liquid_quote,
            prev_close=10.00,
            atr_20=0.25,
            adv_20_shares=2_000_000.0,
            planned_order_cny=10_000.0,
            is_suspended=False,
            is_st=False,
        )
    )
    assert chase.verdict == "chase_warning"
    assert chase.gap_atr == pytest.approx(2.0)

    # 4a. halted_or_limit_blocked (suspended)
    halted = evaluate_pre_open_and_liquidity(
        PreOpenEvaluationInput(
            side="buy",
            auction=mild_auction,
            depth_quote=liquid_quote,
            prev_close=10.00,
            atr_20=0.25,
            adv_20_shares=2_000_000.0,
            planned_order_cny=10_000.0,
            is_suspended=True,
            is_st=False,
        )
    )
    assert halted.verdict == "halted_or_limit_blocked"
    assert halted.is_suspended is True

    # 4b. halted_or_limit_blocked (one-word limit-up with zero ask depth)
    one_word_quote = OrderBookSnapshotInput(
        last_price=11.00,
        pre_close=10.00,
        buy_levels=_levels([11.00], [500_000.0]),
        sell_levels=(),
    )
    one_word = evaluate_pre_open_and_liquidity(
        PreOpenEvaluationInput(
            side="buy",
            auction=AuctionSnapshotInput(
                pre_close=10.00,
                open_price=11.00,
                open_volume_shares=10_000.0,
                open_amount_cny=110_000.0,
            ),
            depth_quote=one_word_quote,
            prev_close=10.00,
            atr_20=0.25,
            adv_20_shares=2_000_000.0,
            planned_order_cny=10_000.0,
            is_suspended=False,
            is_st=False,
            limit_pct=0.10,
        )
    )
    assert one_word.verdict == "halted_or_limit_blocked"
    assert one_word.is_limit_up_blocked is True
    assert one_word.is_one_word_limit is True


def test_precheck_reports_actual_stop_without_implying_a_sizing_model() -> None:
    warning = evaluate_pre_open_and_liquidity(
        PreOpenEvaluationInput(
            side="sell",
            auction=AuctionSnapshotInput(
                pre_close=10.00,
                open_price=10.10,
                open_volume_shares=100_000.0,
                open_amount_cny=1_010_000.0,
            ),
            depth_quote=None,
            prev_close=10.00,
            atr_20=0.25,
            adv_20_shares=2_000_000.0,
            stop_loss_price=10.25,
            is_suspended=False,
            is_st=False,
        )
    )
    assert warning.has_gap_below_stop_loss_warning
    assert any("止损价 10.25" in r for r in warning.reasons)
    assert all("1R" not in r for r in warning.reasons)
