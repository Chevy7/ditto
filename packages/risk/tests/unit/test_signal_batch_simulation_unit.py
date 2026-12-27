"""Unit tests for deterministic batch what-if simulation & 3-mode veto preview."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from ditto_kernel.reference import InstrumentMasterRow
from ditto_risk.order_basket import (
    OrderAccount,
    PendingOrderLeg,
    check_order_basket,
)
from ditto_risk.signal_batch_simulation import (
    BatchHoldingInput,
    BatchSignalItemInput,
    BatchSimulateInput,
    VetoPreviewInput,
    preview_signal_veto,
    simulate_signal_batch,
)


def _v15_three_buys() -> tuple[BatchSignalItemInput, ...]:
    """Three buys totaling exactly 255,348 CNY (matching V15 §02 table)."""
    return (
        BatchSignalItemInput(
            plan_id="plan-buy-1",
            instrument_id=688981,
            ticker="688981.SH",
            name="中芯国际",
            side="buy",
            planned_shares=1000,
            booked_shares=0,
            confirmed_pending_shares=0,
            remaining_unconfirmed_shares=1000,
            plan_price=95.64,
            stop_price=85.628,
            industry="电子",
        ),
        BatchSignalItemInput(
            plan_id="plan-buy-2",
            instrument_id=600519,
            ticker="600519.SH",
            name="贵州茅台",
            side="buy",
            planned_shares=100,
            booked_shares=0,
            confirmed_pending_shares=0,
            remaining_unconfirmed_shares=100,
            plan_price=1000.00,
            stop_price=920.00,
            industry="食品饮料",
        ),
        BatchSignalItemInput(
            plan_id="plan-buy-3",
            instrument_id=300750,
            ticker="300750.SZ",
            name="宁德时代",
            side="buy",
            planned_shares=300,
            booked_shares=0,
            confirmed_pending_shares=0,
            remaining_unconfirmed_shares=300,
            plan_price=199.0266666667,
            stop_price=180.00,
            industry="电力设备",
        ),
    )


def _v15_will_sell(
    *,
    booked_shares: int = 0,
    confirmed_pending_shares: int = 0,
    remaining_unconfirmed_shares: int = 700,
    draft_leg_shares: int | None = None,
) -> BatchSignalItemInput:
    return BatchSignalItemInput(
        plan_id="plan-will-700",
        instrument_id=603501,
        ticker="603501.SH",
        name="韦尔股份",
        side="sell",
        planned_shares=700,
        booked_shares=booked_shares,
        confirmed_pending_shares=confirmed_pending_shares,
        confirmed_pending_price=(106.90 if confirmed_pending_shares > 0 else None),
        remaining_unconfirmed_shares=remaining_unconfirmed_shares,
        plan_price=106.90,
        industry="电子",
        draft_leg_shares=draft_leg_shares,
        draft_leg_price=(106.90 if draft_leg_shares is not None else None),
    )


def test_batch_simulate_leave_one_out_three_states_exact_v15_numbers() -> None:
    """V15 §02 T02: 700 unconfirmed (-2310) vs 300+400 (+29760) vs 700 confirmed."""
    buys = _v15_three_buys()
    # Verify exact buys notional == 255,348.00
    assert round(sum(b.planned_shares * b.plan_price for b in buys), 2) == 255348.00

    holdings = (
        BatchHoldingInput(instrument_id=603501, market_value=74830.0, industry="电子"),
        BatchHoldingInput(instrument_id=601318, market_value=300000.0, industry="电子"),
    )

    # State 1: 0 confirmed + 700 rem -> full +72,520; removing 700 -> -2,310 shortfall
    s1 = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=253038.0,
            total_equity=1_000_000.0,
            holdings=holdings,
            items=(
                *buys,
                _v15_will_sell(
                    confirmed_pending_shares=0, remaining_unconfirmed_shares=700
                ),
            ),
            focus_plan_id="plan-will-700",
        )
    )
    assert s1.cash_basis == "pre_booking"
    assert s1.buys_first_cash == -2310.0
    assert s1.baseline_confirmed_cash == pytest.approx(253038.0, abs=0.01)
    assert s1.full_batch_cash == pytest.approx(72520.0, abs=0.01)
    assert s1.var_status == "uncomputed"
    assert s1.stress_status == "uncomputed"
    assert s1.var_value is None
    assert s1.stress_value is None

    will_opt_1 = next(
        o for o in s1.leave_one_out_cash_options if o.plan_id == "plan-will-700"
    )
    assert will_opt_1.fixed_confirmed_shares == 0
    assert will_opt_1.removable_shares == 700
    assert will_opt_1.can_remove is True
    assert will_opt_1.cash_delta_if_removed == pytest.approx(-74830.0, abs=0.01)
    assert will_opt_1.cash_after_removing == pytest.approx(-2310.0, abs=0.01)
    assert will_opt_1.is_shortfall is True
    assert will_opt_1.shortfall_amount == pytest.approx(2310.0, abs=0.01)

    # State 2: 300 confirmed fixed + 400 rem -> removing ONLY 400 -> +29,760!
    s2 = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=253038.0,
            total_equity=1_000_000.0,
            holdings=holdings,
            items=(
                *buys,
                _v15_will_sell(
                    confirmed_pending_shares=300, remaining_unconfirmed_shares=400
                ),
            ),
            focus_plan_id="plan-will-700",
        )
    )
    assert s2.buys_first_cash == -2310.0
    assert s2.baseline_confirmed_cash == pytest.approx(285108.0, abs=0.01)
    assert s2.full_batch_cash == pytest.approx(72520.0, abs=0.01)

    will_opt_2 = next(
        o for o in s2.leave_one_out_cash_options if o.plan_id == "plan-will-700"
    )
    assert will_opt_2.fixed_confirmed_shares == 300
    assert will_opt_2.fixed_cash_delta == 32070.0
    assert will_opt_2.removable_shares == 400
    assert will_opt_2.can_remove is True
    assert will_opt_2.cash_delta_if_removed == pytest.approx(-42760.0, abs=0.01)
    assert will_opt_2.cash_after_removing == pytest.approx(29760.0, abs=0.01)
    assert will_opt_2.is_shortfall is False
    assert will_opt_2.shortfall_amount == 0.0

    # State 3: all 700 confirmed -> removable == 0, can_remove == False
    s3 = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=253038.0,
            total_equity=1_000_000.0,
            holdings=holdings,
            items=(
                *buys,
                _v15_will_sell(
                    confirmed_pending_shares=700, remaining_unconfirmed_shares=0
                ),
            ),
            focus_plan_id="plan-will-700",
        )
    )
    assert s3.buys_first_cash == -2310.0
    assert s3.baseline_confirmed_cash == pytest.approx(327868.0, abs=0.01)
    will_opt_3 = next(
        o for o in s3.leave_one_out_cash_options if o.plan_id == "plan-will-700"
    )
    assert will_opt_3.fixed_confirmed_shares == 700
    assert will_opt_3.removable_shares == 0
    assert will_opt_3.can_remove is False
    assert will_opt_3.cash_delta_if_removed == 0.0
    assert will_opt_3.cash_after_removing == pytest.approx(72520.0, abs=0.01)


def test_batch_simulate_same_origin_comparison_and_includes_booked_basis() -> None:
    """V15 §02 US 6: Same starting cash, mutually exclusive legs, no double count."""
    holdings = (
        BatchHoldingInput(instrument_id=603501, market_value=74830.0, industry="电子"),
    )
    # Pre-booking: 300 confirmed + 400 remaining from starting cash 253,038
    res = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=253038.0,
            total_equity=1_000_000.0,
            holdings=holdings,
            items=(
                _v15_will_sell(
                    confirmed_pending_shares=300, remaining_unconfirmed_shares=400
                ),
            ),
            focus_plan_id="plan-will-700",
        )
    )
    cmp = res.same_origin_comparison
    assert cmp is not None
    assert cmp.mutually_exclusive is True
    assert cmp.cash_basis == "pre_booking"
    assert cmp.starting_cash == pytest.approx(253038.0, abs=0.01)
    assert cmp.this_leg_scenario.shares == 300
    assert cmp.this_leg_scenario.cash_delta == pytest.approx(32070.0, abs=0.01)
    assert cmp.this_leg_scenario.ending_cash == pytest.approx(285108.0, abs=0.01)
    assert cmp.whole_plan_scenario.shares == 700
    assert cmp.whole_plan_scenario.cash_delta == pytest.approx(74830.0, abs=0.01)
    assert cmp.whole_plan_scenario.ending_cash == pytest.approx(327868.0, abs=0.01)

    # After 400 booked: starting cash ALREADY includes 400 * 106.90 = 42,760 -> 295,798!
    # Never double-count the 400 booked shares!
    res_booked = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=295798.0,
            total_equity=1_000_000.0,
            holdings=(
                BatchHoldingInput(
                    instrument_id=603501, market_value=32070.0, industry="电子"
                ),
            ),
            items=(
                _v15_will_sell(
                    booked_shares=400,
                    confirmed_pending_shares=200,
                    remaining_unconfirmed_shares=100,
                ),
            ),
            focus_plan_id="plan-will-700",
        )
    )
    assert res_booked.cash_basis == "includes_booked"
    cmp_b = res_booked.same_origin_comparison
    assert cmp_b is not None
    assert cmp_b.cash_basis == "includes_booked"
    assert cmp_b.mutually_exclusive is True
    assert cmp_b.this_leg_scenario.shares == 200
    assert cmp_b.this_leg_scenario.ending_cash == pytest.approx(
        295798.0 + 21380.0, abs=0.01
    )
    # Whole remaining unbooked plan is 300 shares (200 + 100), ending at 327,868
    assert cmp_b.whole_plan_scenario.shares == 300
    assert cmp_b.whole_plan_scenario.ending_cash == pytest.approx(327868.0, abs=0.01)


def test_batch_simulate_4dp_1r_risk_precision_and_sw_l1_concentration() -> None:
    """US 8: 1.0012% (0.010012) is never rounded down to 1.00% + exact CNY excess."""
    smic = BatchSignalItemInput(
        plan_id="plan-smic",
        instrument_id=688981,
        ticker="688981.SH",
        name="中芯国际",
        side="buy",
        planned_shares=1000,
        booked_shares=0,
        confirmed_pending_shares=0,
        remaining_unconfirmed_shares=1000,
        plan_price=95.64,
        # 10.012 / share * 1000 = 10,012 CNY on 1,000,000 = 0.010012 (1.0012%)
        stop_price=85.628,
        industry="电子",
    )
    res = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=200000.0,
            total_equity=1_000_000.0,
            holdings=(
                BatchHoldingInput(
                    instrument_id=603501, market_value=295360.0, industry="电子"
                ),
            ),
            items=(smic,),
            single_risk_1r_budget_pct=0.01,
            max_industry_weight=0.30,
        )
    )
    risk = res.single_position_risks[0]
    assert risk.risk_1r_cny == pytest.approx(10012.0, abs=0.01)
    assert risk.risk_1r_rate == pytest.approx(0.010012, abs=1e-7)
    assert risk.risk_1r_budget_cny == pytest.approx(10000.0, abs=0.01)
    assert risk.risk_1r_excess_cny == pytest.approx(12.0, abs=0.01)
    assert risk.exceeds_1r_budget is True
    # 电子: 295,360 + 95,640 = 391,000 / 1,000,000 = 39.1% vs 30.0% limit (+9.1%)
    assert risk.industry == "电子"
    assert risk.industry_weight_after == pytest.approx(0.391, abs=1e-6)
    assert risk.industry_limit_weight == pytest.approx(0.30, abs=1e-6)
    assert risk.industry_excess_weight == pytest.approx(0.091, abs=1e-6)
    assert risk.exceeds_industry_limit is True
    assert res.conflict_count == 2  # 1R breach + 电子 industry concentration breach


def test_veto_preview_three_modes_single_in_batch_and_not_in_batch() -> None:
    """US 9: Distinguishes single_view, in_batch, and not_in_batch modes."""
    target_buy = BatchSignalItemInput(
        plan_id="plan-smic",
        instrument_id=688981,
        ticker="688981.SH",
        name="中芯国际",
        side="buy",
        planned_shares=1000,
        booked_shares=0,
        confirmed_pending_shares=0,
        remaining_unconfirmed_shares=1000,
        plan_price=95.64,
        stop_price=85.628,
        industry="电子",
    )
    other_buy = BatchSignalItemInput(
        plan_id="plan-moutai",
        instrument_id=600519,
        ticker="600519.SH",
        name="贵州茅台",
        side="buy",
        planned_shares=100,
        booked_shares=0,
        confirmed_pending_shares=0,
        remaining_unconfirmed_shares=100,
        plan_price=1000.0,
        stop_price=950.0,
        industry="食品饮料",
    )
    holdings = (
        BatchHoldingInput(instrument_id=603501, market_value=295360.0, industry="电子"),
    )

    # 1. single_view
    single = preview_signal_veto(
        VetoPreviewInput(
            mode="single_view",
            target=target_buy,
            starting_cash=200000.0,
            total_equity=1_000_000.0,
            holdings=holdings,
        )
    )
    assert single.mode == "single_view"
    assert single.can_veto is True
    assert single.batch_cash_delta == 0.0
    assert single.standalone_cash_delta == pytest.approx(95640.0, abs=0.01)
    assert single.industry_weight_delta == pytest.approx(-0.09564, abs=1e-6)
    assert single.conflict_count_before == 2
    assert single.conflict_count_after == 0
    assert single.conflict_count_delta == -2
    assert single.var_status == "uncomputed"
    assert single.stress_status == "uncomputed"

    # 2. in_batch
    in_batch = preview_signal_veto(
        VetoPreviewInput(
            mode="in_batch",
            target=target_buy,
            starting_cash=150000.0,
            total_equity=1_000_000.0,
            holdings=holdings,
            batch_items=(target_buy, other_buy),
        )
    )
    assert in_batch.mode == "in_batch"
    assert in_batch.batch_cash_before == pytest.approx(150000.0 - 195640.0, abs=0.01)
    assert in_batch.batch_cash_after == pytest.approx(150000.0 - 100000.0, abs=0.01)
    assert in_batch.batch_cash_delta == pytest.approx(95640.0, abs=0.01)
    assert in_batch.standalone_cash_delta == pytest.approx(95640.0, abs=0.01)
    # Resolving cash shortfall + 1R breach + industry breach -> 3 conflicts down to 0
    assert in_batch.conflict_count_before == 3
    assert in_batch.conflict_count_after == 0
    assert in_batch.conflict_count_delta == -3

    # 3. not_in_batch: batch_cash_delta MUST be 0.0 + separate standalone_cash_delta!
    not_in_batch = preview_signal_veto(
        VetoPreviewInput(
            mode="not_in_batch",
            target=target_buy,
            starting_cash=150000.0,
            total_equity=1_000_000.0,
            holdings=holdings,
            batch_items=(other_buy,),
        )
    )
    assert not_in_batch.mode == "not_in_batch"
    assert not_in_batch.batch_cash_delta == 0.0
    assert not_in_batch.batch_cash_before == pytest.approx(50000.0, abs=0.01)
    assert not_in_batch.batch_cash_after == pytest.approx(50000.0, abs=0.01)
    assert not_in_batch.standalone_cash_delta == pytest.approx(95640.0, abs=0.01)
    assert not_in_batch.industry_weight_delta == 0.0
    assert not_in_batch.standalone_industry_weight_delta == pytest.approx(
        -0.09564, abs=1e-6
    )
    assert not_in_batch.conflict_count_delta == 0

    # Confirmation isolation reflected in veto preview
    blocked_preview = preview_signal_veto(
        VetoPreviewInput(
            mode="single_view",
            target=_v15_will_sell(
                confirmed_pending_shares=300, remaining_unconfirmed_shares=400
            ),
            starting_cash=253038.0,
            total_equity=1_000_000.0,
            holdings=holdings,
        )
    )
    assert blocked_preview.can_veto is False
    assert blocked_preview.block_reason == "confirmed_pending_present"


@pytest.mark.unit
def test_orders_reserve_pending_buys_before_sales() -> None:
    day = date(2026, 12, 15)
    masters = {
        iid: InstrumentMasterRow(
            iid, f"{iid}.SH", str(iid), str(iid), "stock", "SSE", "main"
        )
        for iid in (603501, 600519, 600000)
    }
    buy = BatchSignalItemInput(
        instrument_id=600519,
        ticker="600519.SH",
        name="买入",
        side="buy",
        planned_shares=1000,
        booked_shares=0,
        confirmed_pending_shares=0,
        remaining_unconfirmed_shares=1000,
        plan_price=10,
        stop_price=9,
        industry="电子",
    )
    sell = replace(
        buy,
        instrument_id=603501,
        ticker="603501.SH",
        side="sell",
        planned_shares=501,
        remaining_unconfirmed_shares=501,
        plan_price=100,
    )
    portfolio = OrderAccount(
        holdings=(
            BatchHoldingInput(
                instrument_id=603501,
                market_value=50000,
                industry="电子",
                total_shares=501,
                sellable_shares=501,
            ),
        ),
        pending_legs=(PendingOrderLeg(600000, "buy", 2000, Decimal(10)),),
        industries=dict.fromkeys(masters, "电子"),
        equity=Decimal(250000),
        available_cash=Decimal(200000),
        valuation_complete=True,
    )

    def check(account: OrderAccount, *items: BatchSignalItemInput):
        sim = simulate_signal_batch(
            BatchSimulateInput(
                starting_cash=200000,
                total_equity=250000,
                holdings=account.holdings,
                items=items,
            )
        )
        return check_order_basket(
            signal_date=day,
            fee_rate=Decimal("0"),
            result=sim,
            items=items,
            masters=masters,
            account=account,
            execution_date=day,
        )

    assert check(portfolio, sell).reasons == ()
    assert check(portfolio, buy, sell).reasons == (
        "第 1 行 600519.SH 电子 超行业上限 2.0 个百分点",
    )
    assert check(replace(portfolio, pending_legs=()), buy).reasons == ()
    assert "行业资料" in check(replace(portfolio, industries={}), buy).reasons[0]
    # Incomplete marks cannot establish a breach, even when the stale denominator would.
    high_risk = replace(buy, stop_price=5)
    assert len(check(portfolio, high_risk).reasons) == 2
    for unknown in (
        replace(portfolio, valuation_complete=False),
        replace(portfolio, equity=Decimal(0)),
    ):
        rejected = check(unknown, high_risk)
        assert rejected.reasons == (
            "第 1 行 600519.SH 账户估值不完整。无法核算风险预算和行业上限",
        )
        assert rejected.required_cash == Decimal(30000)
        assert check(unknown, sell).reasons == ()


@pytest.mark.unit
def test_explicit_zero_uses_no_cash_and_preserves_etf_order_precision() -> None:
    etf = BatchSignalItemInput(
        plan_id="etf",
        instrument_id=510300,
        ticker="510300.SH",
        name="ETF",
        side="buy",
        planned_shares=9000,
        booked_shares=0,
        confirmed_pending_shares=0,
        remaining_unconfirmed_shares=9000,
        plan_price=6.212,
        draft_leg_shares=0,
    )
    comparison = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=100000,
            total_equity=100000,
            holdings=(),
            items=(etf,),
            focus_plan_id="etf",
        )
    ).same_origin_comparison
    assert comparison is not None
    assert comparison.this_leg_scenario.shares == 0
    assert comparison.this_leg_scenario.ending_cash == 100000
    assert comparison.whole_plan_scenario.shares == 9000
    assert comparison.whole_plan_scenario.price == pytest.approx(6.212)
    assert comparison.whole_plan_scenario.ending_cash == 44092


def test_booked_exit_without_position_has_no_cash_or_exposure_delta() -> None:
    result = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=327868.0,
            total_equity=327868.0,
            holdings=(),
            items=(_v15_will_sell(booked_shares=700, remaining_unconfirmed_shares=0),),
            focus_plan_id="plan-will-700",
        )
    )
    assert result.full_batch_cash == result.buys_first_cash == 327868.0
    assert result.single_position_risks[0].shares == 0
    assert result.single_position_risks[0].industry_weight_after == 0
    assert not result.leave_one_out_cash_options[0].can_remove
    assert result.same_origin_comparison is not None
    assert result.same_origin_comparison.this_leg_scenario.shares == 0
