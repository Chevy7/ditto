"""Unit & property tests for InstrumentMicrostructure & round_order_quantity."""

from __future__ import annotations

from decimal import Decimal

import pytest
from ditto_kernel.identity import InstrumentId
from ditto_kernel.microstructure import (
    InstrumentMicrostructure,
    classify_a_share_board,
    is_valid_order_quantity,
    microstructure_from_rules,
    resolve_instrument_microstructure,
    round_order_quantity,
)
from ditto_kernel.order import OrderSide
from ditto_kernel.trading import InstrumentDefinition, TradingRuleSet
from hypothesis import given
from hypothesis import strategies as st

_ALL_MICROS = (
    resolve_instrument_microstructure(asset_class="stock", board="main"),
    resolve_instrument_microstructure(asset_class="stock", board="chinext"),
    resolve_instrument_microstructure(asset_class="stock", board="star"),
    resolve_instrument_microstructure(asset_class="stock", board="bse"),
    resolve_instrument_microstructure(asset_class="etf", etf_category="broad_index"),
    resolve_instrument_microstructure(asset_class="etf", etf_category="qdii"),
    resolve_instrument_microstructure(asset_class="cb"),
    resolve_instrument_microstructure(asset_class="repo"),
)


class TestBoardClassification:
    """Canonical board classification including STAR 689 CDRs and BSE."""

    @pytest.mark.parametrize(
        ("code", "exchange", "expected"),
        [
            ("600519.SH", "SSE", "main"),
            ("000001.SZ", "SZSE", "main"),
            ("300750.SZ", "SZSE", "chinext"),
            ("688981.SH", "SSE", "star"),
            ("689009.SH", "SSE", "star"),
            ("430047.BJ", "BSE", "bse"),
            ("830799.BJ", "BSE", "bse"),
            ("870204.BJ", "BSE", "bse"),
            ("920001.BJ", "BSE", "bse"),
        ],
    )
    def test_classify_a_share_board(
        self, code: str, exchange: str, expected: str
    ) -> None:
        assert classify_a_share_board(code, exchange=exchange) == expected

    def test_legacy_beijing_board_normalizes_to_bse(self) -> None:
        micro = resolve_instrument_microstructure(asset_class="stock", board="beijing")
        assert micro.board == "bse"
        assert micro.min_buy_qty == 100
        assert micro.buy_step_qty == 1
        assert micro.price_increment == Decimal("0.01")


class TestConcreteMicrostructureRules:
    """Concrete A-share exchange rules across boards & asset classes."""

    def test_star_board_200_plus_1(self) -> None:
        micro = resolve_instrument_microstructure(
            asset_class="stock", ticker="688981.SH"
        )
        assert micro.board == "star"
        assert micro.min_buy_qty == 200
        assert micro.buy_step_qty == 1
        assert micro.price_increment == Decimal("0.01")
        assert micro.settlement_days == 1
        assert round_order_quantity(OrderSide.BUY, 0, 0, micro) == 0
        assert round_order_quantity(OrderSide.BUY, 199, 0, micro) == 0
        assert round_order_quantity(OrderSide.BUY, 200, 0, micro) == 200
        assert round_order_quantity(OrderSide.BUY, 201, 0, micro) == 201
        assert round_order_quantity(OrderSide.BUY, 357, 0, micro) == 357

    def test_star_cdr_689_uses_star_rules(self) -> None:
        micro = resolve_instrument_microstructure(
            asset_class="stock", ticker="689009.SH"
        )
        assert micro.board == "star"
        assert round_order_quantity(OrderSide.BUY, 199, 0, micro) == 0
        assert round_order_quantity(OrderSide.BUY, 201, 0, micro) == 201

    def test_bse_100_plus_1(self) -> None:
        micro = resolve_instrument_microstructure(
            asset_class="stock", ticker="920001.BJ"
        )
        assert micro.board == "bse"
        assert micro.min_buy_qty == 100
        assert micro.buy_step_qty == 1
        assert round_order_quantity(OrderSide.BUY, 99, 0, micro) == 0
        assert round_order_quantity(OrderSide.BUY, 100, 0, micro) == 100
        assert round_order_quantity(OrderSide.BUY, 101, 0, micro) == 101

    def test_mainboard_and_etf_100_plus_100(self) -> None:
        main = resolve_instrument_microstructure(asset_class="stock", board="main")
        etf_t1 = resolve_instrument_microstructure(
            asset_class="etf", etf_category="broad_index"
        )
        etf_t0 = resolve_instrument_microstructure(
            asset_class="etf", etf_category="qdii"
        )
        assert main.price_increment == Decimal("0.01")
        assert etf_t1.price_increment == Decimal("0.001")
        assert etf_t1.settlement_days == 1
        assert etf_t0.settlement_days == 0
        for micro in (main, etf_t1, etf_t0):
            assert round_order_quantity(OrderSide.BUY, 99, 0, micro) == 0
            assert round_order_quantity(OrderSide.BUY, 150, 0, micro) == 100
            assert round_order_quantity(OrderSide.BUY, 200, 0, micro) == 200

    def test_convertible_bond_10_plus_10_t0(self) -> None:
        cb = resolve_instrument_microstructure(asset_class="cb")
        assert cb.min_buy_qty == 10
        assert cb.buy_step_qty == 10
        assert cb.price_increment == Decimal("0.001")
        assert cb.settlement_days == 0
        assert round_order_quantity(OrderSide.BUY, 9, 0, cb) == 0
        assert round_order_quantity(OrderSide.BUY, 15, 0, cb) == 10
        assert round_order_quantity(OrderSide.BUY, 20, 0, cb) == 20

    def test_sell_odd_lot_full_liquidation_vs_partial_block(self) -> None:
        main = resolve_instrument_microstructure(asset_class="stock", board="main")
        star = resolve_instrument_microstructure(asset_class="stock", board="star")
        # Full odd-lot liquidation is always permitted
        assert round_order_quantity(OrderSide.SELL, 50, 50, main) == 50
        assert round_order_quantity(OrderSide.SELL, 250, 250, main) == 250
        assert round_order_quantity(OrderSide.SELL, 150, 150, star) == 150
        # Partial sell below min_buy_qty is rejected (0)
        assert round_order_quantity(OrderSide.SELL, 50, 150, main) == 0
        assert round_order_quantity(OrderSide.SELL, 150, 350, star) == 0
        # Partial sell >= min_buy_qty rounds down to valid step
        assert round_order_quantity(OrderSide.SELL, 150, 250, main) == 100
        assert round_order_quantity(OrderSide.SELL, 201, 350, star) == 201

    def test_microstructure_from_rules_maps_star_and_bse(self) -> None:
        star_def = InstrumentDefinition(
            instrument_id=InstrumentId(1),
            asset_class="stock",
            exchange="XSHG",
            currency="CNY",
            tick_size=0.01,
            lot_size=1,
            multiplier=1.0,
            board_segment="star",
            lifecycle_state="normal",
        )
        star_rule = TradingRuleSet(
            instrument_id=InstrumentId(1),
            as_of_date="2026-01-05",
            settlement_cycle=1,
            fund_settlement_cycle=0,
            price_limit_pct=0.20,
            order_types_supported=("limit",),
            call_auction_sessions=("09:15-09:25",),
            min_order_quantity=200,
        )
        micro = microstructure_from_rules(star_def, star_rule)
        assert micro.board == "star"
        assert micro.min_buy_qty == 200
        assert micro.buy_step_qty == 1


class TestMicrostructureProperties:
    """Hypothesis tests verifying rounding conservation & zero pre-trade conflict."""

    @given(
        micro=st.sampled_from(_ALL_MICROS),
        desired=st.integers(min_value=-50, max_value=10_000),
    )
    def test_buy_rounding_invariants(
        self, micro: InstrumentMicrostructure, desired: int
    ) -> None:
        rounded = round_order_quantity(OrderSide.BUY, desired, 0, micro)
        if desired < micro.min_buy_qty:
            assert rounded == 0
            if desired > 0:
                valid, reason = is_valid_order_quantity(
                    OrderSide.BUY, desired, 0, micro
                )
                assert not valid
                assert reason == "below_min_buy_qty"
        else:
            assert micro.min_buy_qty <= rounded <= desired
            assert (rounded - micro.min_buy_qty) % micro.buy_step_qty == 0
            assert desired - rounded < micro.buy_step_qty
            assert is_valid_order_quantity(OrderSide.BUY, rounded, 0, micro) == (
                True,
                None,
            )

    @given(
        micro=st.sampled_from(_ALL_MICROS),
        desired=st.integers(min_value=0, max_value=10_000),
        sellable=st.integers(min_value=0, max_value=10_000),
    )
    def test_sell_rounding_invariants(
        self, micro: InstrumentMicrostructure, desired: int, sellable: int
    ) -> None:
        rounded = round_order_quantity(OrderSide.SELL, desired, sellable, micro)
        assert 0 <= rounded <= min(desired, sellable)
        if desired >= sellable > 0:
            assert rounded == sellable
        if rounded > 0:
            assert is_valid_order_quantity(
                OrderSide.SELL, rounded, sellable, micro
            ) == (True, None)
