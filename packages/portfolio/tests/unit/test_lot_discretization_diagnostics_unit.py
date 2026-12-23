"""Unit tests for Stage S5C D4 real-account NAV lot-size discretization diagnostics."""

from __future__ import annotations

import pytest
from ditto_portfolio.lot_diagnostics import (
    L1_TRUNCATION_WARN_THRESHOLD,
    LotDiscretizationTarget,
    compute_lot_size_discretization_diagnostics,
)


@pytest.mark.unit
def test_lot_diagnostics_four_board_rules_and_small_account_warning() -> None:
    """100k small account with 25 high-price STAR/Main stocks flags >15% L1 error."""
    targets: list[LotDiscretizationTarget] = []
    # 10 high-price STAR stocks (200+1 lot -> min lot 200 * 150 = 30,000 > 25,000 cap!)
    for idx in range(10):
        targets.append(
            LotDiscretizationTarget(
                instrument_id=1000 + idx,
                ticker=f"68800{idx}.SH",
                name=f"科创高价{idx}",
                asset_class="stock",
                exchange="SSE",
                board="star",
                target_weight=0.04,
                price=150.0,
            )
        )
    # 15 Main board stocks (100+100 lot -> min lot 100 * 80 = 8,000 > 4,000 slot!)
    for idx in range(15):
        targets.append(
            LotDiscretizationTarget(
                instrument_id=2000 + idx,
                ticker=f"6001{idx:02d}.SH",
                name=f"主板高价{idx}",
                asset_class="stock",
                exchange="SSE",
                board="main",
                target_weight=0.04,
                price=80.0,
            )
        )

    res = compute_lot_size_discretization_diagnostics(
        account_nav_cny=100_000.0,
        targets=targets,
        max_single_weight=0.25,
    )
    assert res.target_count == 25
    # All 10 STAR stocks have min_lot = 30,000 > 0.25 * 100,000 = 25,000
    assert res.excluded_over_cap_count == 10
    assert res.truncated_to_zero_count == 25
    assert res.l1_truncation_error_rate > L1_TRUNCATION_WARN_THRESHOLD
    assert res.idle_cash_drag_rate == pytest.approx(1.0)
    assert res.is_adjustment_recommended is True
    assert res.recommended_max_positions is not None
    assert "588000.SH" in res.recommended_etf_tickers
    assert res.advice_summary is not None


@pytest.mark.unit
def test_lot_diagnostics_exact_stepping_for_main_star_bse_etf_and_cb() -> None:
    """Verify exact 100+100, 200+1, 100+1, and 10+10 stepping on realistic NAV."""
    targets = (
        # Main: target 25,000 @ 100 -> 250 desired -> rounds down to 200 (100+100)
        LotDiscretizationTarget(
            instrument_id=1,
            ticker="600519.SH",
            name="主板",
            asset_class="stock",
            exchange="SSE",
            board="main",
            target_weight=0.25,
            price=100.0,
        ),
        # STAR: target 25,000 @ 100 -> 250 desired -> exact 250 (200+1!)
        LotDiscretizationTarget(
            instrument_id=2,
            ticker="688981.SH",
            name="科创",
            asset_class="stock",
            exchange="SSE",
            board="star",
            target_weight=0.25,
            price=100.0,
        ),
        # BSE: target 25,000 @ 100 -> 250 desired -> exact 250 (100+1!)
        LotDiscretizationTarget(
            instrument_id=3,
            ticker="830799.BJ",
            name="北交",
            asset_class="stock",
            exchange="BSE",
            board="bse",
            target_weight=0.25,
            price=100.0,
        ),
        # CB: target 25,000 @ 120 -> 208 desired -> rounds down to 200 (10+10!)
        LotDiscretizationTarget(
            instrument_id=4,
            ticker="113050.SH",
            name="转债",
            asset_class="cb",
            exchange="SSE",
            board="cb",
            target_weight=0.25,
            price=120.0,
        ),
    )
    res = compute_lot_size_discretization_diagnostics(
        account_nav_cny=100_000.0,
        targets=targets,
        max_single_weight=0.30,
    )
    by_id = {it.instrument_id: it for it in res.items}
    assert by_id[1].realized_qty == 200
    assert by_id[1].min_buy_qty == 100
    assert by_id[1].buy_step_qty == 100
    assert by_id[2].realized_qty == 250
    assert by_id[2].min_buy_qty == 200
    assert by_id[2].buy_step_qty == 1
    assert by_id[3].realized_qty == 250
    assert by_id[3].min_buy_qty == 100
    assert by_id[3].buy_step_qty == 1
    assert by_id[4].realized_qty == 200
    assert by_id[4].min_buy_qty == 10
    assert by_id[4].buy_step_qty == 10
    assert res.excluded_over_cap_count == 0
    assert res.is_adjustment_recommended is False
    assert res.l1_truncation_error_rate < L1_TRUNCATION_WARN_THRESHOLD
    assert res.advice_summary is None
