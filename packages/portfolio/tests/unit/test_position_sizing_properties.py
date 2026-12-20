"""Hypothesis property tests for pre-trade 1R position sizing invariants."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from ditto_portfolio.position_sizing import (
    HoldingIndustryExposure,
    PreTrade1RRequest,
    calculate_pre_trade_1r,
)
from hypothesis import given, settings
from hypothesis import strategies as st

_MONEY_Q = Decimal("0.01")


def _dec(lo: str, hi: str, places: int = 2) -> st.SearchStrategy[Decimal]:
    return st.decimals(
        min_value=Decimal(lo),
        max_value=Decimal(hi),
        allow_nan=False,
        allow_infinity=False,
        places=places,
    )


@settings(max_examples=40, deadline=None)
@given(
    total_capital=_dec("50000", "5000000", 2),
    risk_pct=_dec("0.005", "0.05", 4),
    stop_price=_dec("2.00", "150.00", 2),
    risk_spread=_dec("0.20", "30.00", 2),
    target_spread=st.one_of(st.none(), _dec("0.20", "60.00", 2)),
    available_cash=st.one_of(st.none(), _dec("0", "5000000", 2)),
    max_weight=_dec("0.05", "1.00", 2),
    is_star=st.booleans(),
    existing_values=st.lists(
        st.tuples(
            st.sampled_from(["银行", "电子", "医药生物", "食品饮料"]),
            _dec("1000", "200000", 2),
        ),
        max_size=5,
    ),
)
def test_pre_trade_1r_conserves_lot_size_risk_budget_caps_and_industry_totals(
    total_capital: Decimal,
    risk_pct: Decimal,
    stop_price: Decimal,
    risk_spread: Decimal,
    target_spread: Decimal | None,
    available_cash: Decimal | None,
    max_weight: Decimal,
    is_star: bool,
    existing_values: list[tuple[str, Decimal]],
) -> None:
    entry_price = stop_price + risk_spread
    target_price = (entry_price + target_spread) if target_spread is not None else None
    code = "688981.SH" if is_star else "600519.SH"
    holdings = tuple(
        HoldingIndustryExposure(
            instrument_id=idx + 1,
            market_value=mv,
            industry=ind,
        )
        for idx, (ind, mv) in enumerate(existing_values)
    )
    req = PreTrade1RRequest(
        total_capital=total_capital,
        risk_pct=risk_pct,
        entry_price=entry_price,
        stop_price=stop_price,
        instrument_code=code,
        target_price=target_price,
        available_cash=available_cash,
        max_position_weight=max_weight,
        instrument_industry="电子",
        current_holdings=holdings,
    )
    res = calculate_pre_trade_1r(req)

    # Board-lot divisibility & STAR board 200+1 rule
    expected_min = 200 if is_star else 100
    expected_step = 1 if is_star else 100
    assert res.lot_step == expected_min
    assert res.is_star_board is is_star
    assert res.suggested_shares >= 0
    if res.suggested_shares > 0:
        assert res.suggested_shares >= expected_min
        assert (res.suggested_shares - expected_min) % expected_step == 0

    # Exact 1R denominator & budget ceiling conservation
    assert res.risk_per_share == risk_spread
    expected_1r = (Decimal(res.suggested_shares) * risk_spread).quantize(
        _MONEY_Q, rounding=ROUND_HALF_UP
    )
    assert res.risk_1r == expected_1r
    assert res.risk_1r <= res.risk_budget + Decimal("0.01")

    # Cash & max-position-weight caps are never breached
    assert res.notional_amount <= total_capital * max_weight + Decimal("0.01")
    if available_cash is not None:
        assert res.notional_amount <= available_cash + Decimal("0.01")

    # Post-buy SW L1 industry exposure conservation
    pre_total = sum(
        (item.pre_buy_value for item in res.post_buy_industry_breakdown), Decimal("0")
    )
    post_total = sum(
        (item.post_buy_value for item in res.post_buy_industry_breakdown), Decimal("0")
    )
    expected_pre = sum((mv for _, mv in existing_values), Decimal("0")).quantize(
        _MONEY_Q, rounding=ROUND_HALF_UP
    )
    assert pre_total == expected_pre
    assert post_total == expected_pre + res.notional_amount
    assert res.post_buy_industry_weight_pct >= res.pre_buy_industry_weight_pct

    # Reward/risk ratio consistency
    if target_spread is None:
        assert res.reward_risk_ratio is None
    else:
        expected_rr = (target_spread / risk_spread).quantize(
            _MONEY_Q, rounding=ROUND_HALF_UP
        )
        assert res.reward_risk_ratio == expected_rr
