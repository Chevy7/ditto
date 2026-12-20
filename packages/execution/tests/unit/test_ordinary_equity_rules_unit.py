"""Ordinary research rules cover only explicitly verified cash equities."""

from dataclasses import replace

import pytest
from ditto_execution.reality.ordinary_equity import (
    CashEquityListing,
    ExecutionDistribution,
    ExecutionInputConflict,
    is_mainboard_stock,
    ordinary_equity_rules,
    ordinary_execution_fields,
    stock_rule_history,
    stock_trading_history,
)
from ditto_kernel.identity import InstrumentId


def test_delisting_no_limit_rule_expires_before_next_session():
    listing = CashEquityListing(
        InstrumentId(1), "002731", "stock", "SZSE", "2014-11-04", "2026-11-13"
    )
    days = [
        "2026-10-15",
        "2026-10-16",
        "2026-10-19",
        "2026-10-20",
        "2026-10-21",
        "2026-10-22",
        "2026-10-23",
        "2026-10-26",
    ]
    history = stock_rule_history(
        listing,
        commission_rate=0,
        start=days[-2],
        end=days[-1],
        trading_days=days,
        risk_warning=dict.fromkeys(days[-2:], True),
        delisting_first_session=days[-2],
    )
    first, following = history[-2:]
    assert (first[1].as_of_date, first[1].price_limit_pct) == (days[-2], None)
    assert (following[1].as_of_date, following[1].price_limit_pct) == (days[-1], 0.1)
    row = {
        "trade_date": days[-2],
        "is_suspended": False,
        "is_st": True,
        "pre_close": 1.0,
        "limit_up": 999_999.999,
        "limit_down": 0.01,
    }
    assert ordinary_execution_fields(row, first, start_date=days[-2]) == {
        "limit_up": None,
        "limit_down": None,
    }
    with pytest.raises(ExecutionInputConflict, match="price band disagrees"):
        ordinary_execution_fields(
            {**row, "trade_date": days[-1]}, following, start_date=days[-2]
        )


def test_reviewed_halt_factor_revision_keeps_mark_and_checks_distributions():
    rules = ordinary_equity_rules(
        CashEquityListing(
            InstrumentId(1), "600185", "stock", "SSE", "1999-06-11", None
        ),
        commission_rate=0,
        start="2026-11-20",
        end="2026-11-23",
        historical_reconstruction=True,
    )
    row = {
        "trade_date": "2026-11-23",
        "_previous_close": 4.28,
        "close": 4.28,
        "pre_close": 4.28,
        "_previous_adj": 7.3041,
        "adj_factor": 7.304,
        "valuation_prior_factor_for_revision": 7.3041,
        "is_st": False,
        "is_suspended": True,
        "is_valuation_only": True,
        "volume": 0,
    }
    assert ordinary_execution_fields(row, rules, start_date="2026-11-20") == {
        "limit_up": None,
        "limit_down": None,
    }
    with pytest.raises(ExecutionInputConflict, match="corporate action"):
        ordinary_execution_fields(
            row, rules, start_date="2026-11-20", distribution=ExecutionDistribution(0.1)
        )
    with pytest.raises(ExecutionInputConflict, match="corporate action"):
        ordinary_execution_fields(
            {**row, "valuation_prior_factor_for_revision": None},
            rules,
            start_date="2026-11-20",
        )


def test_cash_event_reconciles_rounded_ex_reference_and_rejects_other_actions():
    rules = ordinary_equity_rules(
        CashEquityListing(
            InstrumentId(1), "000001", "stock", "SZSE", "1991-04-03", None
        ),
        commission_rate=0.0003,
        start="2023-06-12",
        end="2023-06-20",
        historical_reconstruction=True,
    )
    row = {
        "trade_date": "2023-06-14",
        "_previous_close": 11.77,
        "_previous_adj": 113.936,
        "adj_factor": 116.713,
        "pre_close": 11.49,
        "is_st": False,
        "is_suspended": False,
        "limit_up": 12.64,
        "limit_down": 10.34,
    }
    assert (
        ordinary_execution_fields(
            row,
            rules,
            start_date="2023-06-12",
            distribution=ExecutionDistribution(0.285),
        )
        == {}
    )
    for factor in (113.936, 233.426):
        with pytest.raises(ExecutionInputConflict, match="corporate action"):
            ordinary_execution_fields(
                {**row, "adj_factor": factor},
                rules,
                start_date="2023-06-12",
                distribution=ExecutionDistribution(0.285),
            )
    with pytest.raises(ExecutionInputConflict, match="corporate action"):
        ordinary_execution_fields(row, rules, start_date="2023-06-12")


def test_latest_verified_stock_session_applies_only_to_historical_stock_rules():
    listing = CashEquityListing(
        InstrumentId(1), "600000", "stock", "SSE", "1999-11-10", None
    )
    expected = ordinary_equity_rules(
        listing,
        commission_rate=0.001,
        start="2026-11-06",
        end="2026-11-06",
        historical_reconstruction=True,
    )
    assert (
        ordinary_equity_rules(
            listing,
            commission_rate=0.001,
            start="2026-11-09",
            end="2026-11-18",
            historical_reconstruction=True,
        )
        == expected
    )
    assert (
        ordinary_equity_rules(
            listing,
            commission_rate=0.001,
            start="2026-11-19",
            end="2026-11-20",
            historical_reconstruction=True,
        )
        == expected
    )
    with pytest.raises(ValueError, match="ordinary rule coverage"):
        ordinary_equity_rules(
            listing,
            commission_rate=0.001,
            start="2026-11-19",
            end="2026-11-20",
        )


def test_pre_2014_ipo_calendar_keeps_supported_rules_without_extending_coverage() -> (
    None
):
    history = stock_rule_history(
        CashEquityListing(
            InstrumentId(1), "002703", "stock", "SZSE", "2012-11-02", None
        ),
        commission_rate=0.001,
        start="2014-01-02",
        end="2014-01-02",
        trading_days=["2012-11-02", "2012-11-05", "2012-11-06", "2014-01-02"],
    )
    assert [(rule.as_of_date, rule.price_limit_pct) for _, rule, _ in history] == [
        ("2014-01-01", 0.1)
    ]


@pytest.mark.pit
@pytest.mark.parametrize(
    ("ticker", "exchange", "day", "buy_fee", "sell_fee"),
    [
        ("600000", "SSE", "2014-01-02", 5.03, 6.03),
        ("000001", "SZSE", "2014-01-02", 5.0255, 6.0255),
        ("601899", "SSE", "2015-07-31", 5.003, 6.003),
        ("603993", "SSE", "2015-07-31", 5.006, 6.006),
        ("600000", "SSE", "2015-07-31", 5.03, 6.03),
        ("000001", "SZSE", "2015-07-31", 5.0255, 6.0255),
        ("600000", "SSE", "2015-08-03", 5.02, 6.02),
        ("000001", "SZSE", "2022-04-28", 5.02, 6.02),
        ("600000", "SSE", "2022-04-29", 5.01, 6.01),
        ("000001", "SZSE", "2023-08-25", 5.01, 6.01),
        ("600000", "SSE", "2023-08-28", 5.01, 5.51),
    ],
)
def test_historical_fee_bill_uses_fill_date_and_nominal_not_market_value(
    ticker: str, exchange: str, day: str, buy_fee: float, sell_fee: float
) -> None:
    """100 shares at CNY 10; research commission excludes CSDC transfer charges."""
    from ditto_execution.orders.ids import ClientOrderId
    from ditto_execution.orders.model import Order
    from ditto_execution.reality.fee import AShareFeeModel
    from ditto_execution.rules import InMemoryRuleProvider
    from ditto_kernel.order import OrderSide, OrderType

    listing = CashEquityListing(
        InstrumentId(1), ticker, "stock", exchange, "2012-10-09", None
    )
    history = stock_rule_history(
        listing,
        commission_rate=0.0003,
        start="2014-01-02",
        end="2026-11-06",
        trading_days=[
            "2013-12-24",
            "2013-12-25",
            "2013-12-26",
            "2013-12-27",
            "2013-12-30",
            "2014-01-02",
        ],
    )
    provider = InMemoryRuleProvider(
        definitions={listing.instrument_id: history[0][0]},
        trading_rules={listing.instrument_id: [row[1] for row in history]},
        fee_schedules={listing.instrument_id: [row[2] for row in history]},
    )
    schedule = provider.get_fee_schedule(listing.instrument_id, day)
    assert schedule is not None
    model = AShareFeeModel()
    for direction, expected in [(OrderSide.BUY, buy_fee), (OrderSide.SELL, sell_fee)]:
        order = Order(
            ClientOrderId("fee"),
            listing.instrument_id,
            OrderType.MARKET,
            direction,
            100,
            None,
        )
        assert model.calculate(order, 10.0, 100, schedule) == pytest.approx(expected)
        assert model.estimate(order, 10.0, schedule) == pytest.approx(expected)


def test_verified_stock_and_etf_have_distinct_rules_and_fees() -> None:
    stock = CashEquityListing(
        InstrumentId(1_000_001), "000001", "stock", "SZSE", "1991-04-03", None
    )
    definition, rule, fee = ordinary_equity_rules(
        stock, commission_rate=0.001, start="2026-10-08", end="2026-11-06"
    )
    assert (definition.tick_size, definition.lot_size, rule.settlement_cycle) == (
        0.01,
        100,
        1,
    )
    assert (fee.commission_rate, fee.stamp_duty_rate, fee.transfer_fee_rate) == (
        0.001,
        0.0005,
        0.00001,
    )
    etf = CashEquityListing(
        InstrumentId(2_001_567), "159915", "etf", "SZSE", "2011-12-09", None
    )
    definition, rule, fee = ordinary_equity_rules(
        etf, commission_rate=0.0003, start="2026-10-08", end="2026-11-06"
    )
    assert (definition.tick_size, rule.settlement_cycle, rule.price_limit_pct) == (
        0.001,
        1,
        0.2,
    )
    assert (fee.stamp_duty_rate, fee.transfer_fee_rate) == (0, 0)
    for invalid in [
        replace(stock, ticker="999999"),
        replace(stock, delist_date="2026-10-19"),
    ]:
        with pytest.raises(ValueError):
            ordinary_equity_rules(
                invalid, commission_rate=0.001, start="2026-10-08", end="2026-11-06"
            )


def test_historical_etfs_require_retained_declarations_even_for_legacy_whitelist() -> (
    None
):
    listing = CashEquityListing(
        InstrumentId(2_000_001), "510300", "etf", "SSE", "2012-05-28", None
    )
    for start, end in [("2014-10-13", "2014-11-07"), ("2026-10-08", "2026-11-06")]:
        with pytest.raises(ValueError, match="retained dated declarations"):
            ordinary_equity_rules(
                listing,
                commission_rate=0.0003,
                start=start,
                end=end,
                historical_reconstruction=True,
            )


def test_historical_exit_fact_inside_window_keeps_rules() -> None:
    """A frozen exit fact inside the window keeps rules (live still refuses)."""
    delisted = CashEquityListing(
        InstrumentId(1_005_603),
        "000033",
        "stock",
        "SZSE",
        "1994-01-03",
        "2017-07-07",
    )
    definition, rule, _ = ordinary_equity_rules(
        delisted,
        commission_rate=0.001,
        start="2017-07-03",
        end="2017-07-10",
        historical_reconstruction=True,
    )
    assert definition.delisting_date == "2017-07-07"
    assert rule.settlement_cycle == 1


@pytest.mark.pit
def test_mainboard_ipo_rules_change_on_sixth_session_not_calendar_age() -> None:
    listing = CashEquityListing(
        InstrumentId(1_005_567), "001246", "stock", "SZSE", "2026-09-30", None
    )
    # National Day closure: the sixth session is fourteen calendar days later.
    days = [
        "2026-09-30",
        "2026-10-08",
        "2026-10-09",
        "2026-10-12",
        "2026-10-13",
        "2026-10-14",
    ]
    history = stock_rule_history(
        listing, commission_rate=0.001, start=days[0], end=days[-1], trading_days=days
    )
    from ditto_execution.rules import InMemoryRuleProvider

    provider = InMemoryRuleProvider(
        definitions={listing.instrument_id: history[0][0]},
        trading_rules={listing.instrument_id: [row[1] for row in history]},
        fee_schedules={listing.instrument_id: [row[2] for row in history]},
    )
    fifth = provider.get_rules("2026-10-13", [listing.instrument_id])[
        listing.instrument_id
    ]
    sixth = provider.get_rules("2026-10-14", [listing.instrument_id])[
        listing.instrument_id
    ]
    assert fifth[1].price_limit_pct is None
    assert sixth[1].price_limit_pct == 0.1
    assert fifth[1].as_of_date == "2026-09-30"
    assert sixth[1].as_of_date == "2026-10-14"
    assert (sixth[0].lot_size, sixth[0].tick_size, sixth[1].settlement_cycle) == (
        100,
        0.01,
        1,
    )


def test_mainboard_identity_calendar_and_older_fee_boundaries() -> None:
    assert is_mainboard_stock("stock", "SZSE", "003999")
    for ticker in ("001001", "001199", "300001", "000000", "\uff10" * 5 + "\uff11"):
        assert not is_mainboard_stock("stock", "SZSE", ticker)
    assert not is_mainboard_stock("stock", "SSE", "688001")
    listing = CashEquityListing(
        InstrumentId(1), "600000", "stock", "SSE", "1999-11-10", None
    )
    days = [
        "2018-08-10",
        "2018-08-13",
        "2018-08-14",
        "2018-08-15",
        "2018-08-16",
        "2018-08-17",
        "2018-08-20",
    ]
    history = stock_trading_history(
        listing, start=days[-2], end=days[-1], trading_days=days
    )
    before = [rule for rule in history if rule.as_of_date <= days[-2]][-1]
    after = history[-1]
    assert "market_on_close" not in before.order_types_supported
    assert "market_on_close" in after.order_types_supported
    with pytest.raises(ValueError, match="five prior trading sessions"):
        stock_trading_history(
            listing, start=days[-2], end=days[-1], trading_days=days[-2:]
        )
    combined = stock_rule_history(
        listing, commission_rate=0.001, start=days[-2], end=days[-1], trading_days=days
    )
    assert combined[-1][2].as_of_date == "2015-08-01"


def test_stock_band_has_at_least_one_tick_difference() -> None:
    listing = CashEquityListing(
        InstrumentId(1), "000001", "stock", "SZSE", "1991-04-03", None
    )
    rules = ordinary_equity_rules(
        listing, commission_rate=0.001, start="2026-10-08", end="2026-10-08"
    )
    row = {
        "trade_date": "2026-10-08",
        "is_st": False,
        "is_suspended": False,
        "pre_close": 0.04,
        "limit_up": 0.05,
        "limit_down": 0.03,
    }
    assert ordinary_execution_fields(row, rules, start_date="2026-10-08") == {}
    with pytest.raises(ExecutionInputConflict, match="disagrees"):
        ordinary_execution_fields(
            {**row, "limit_up": 0.04}, rules, start_date="2026-10-08"
        )


@pytest.mark.parametrize(
    ("listing_day", "market_supported"), [("2018-08-17", False), ("2023-04-10", True)]
)
def test_sse_ipo_market_order_scope_changes_with_registration_rules(
    listing_day: str, market_supported: bool
) -> None:
    listing = CashEquityListing(
        InstrumentId(1), "603001", "stock", "SSE", listing_day, None
    )
    rule = stock_trading_history(
        listing, start=listing_day, end=listing_day, trading_days=[listing_day]
    )[-1]
    assert rule.price_limit_pct is None
    assert ("market" in rule.order_types_supported) is market_supported


@pytest.mark.pit
@pytest.mark.parametrize(
    ("exchange", "ticker"), [("SSE", "600000"), ("SZSE", "000001")]
)
def test_st_rules_follow_actual_status_and_dated_market_changes(exchange, ticker):
    listing = CashEquityListing(
        InstrumentId(1), ticker, "stock", exchange, "2000-01-01", None
    )
    statuses = {
        "2014-01-02": False,
        "2014-01-03": True,
        "2014-01-06": False,
        "2021-05-14": True,
        "2021-05-17": True,
        "2026-07-03": True,
        "2026-07-06": True,
    }
    history = stock_rule_history(
        listing,
        commission_rate=0.0003,
        start="2014-01-02",
        end="2026-07-06",
        trading_days=[
            "2013-12-25",
            "2013-12-26",
            "2013-12-27",
            "2013-12-30",
            "2013-12-31",
            *statuses,
        ],
        risk_warning=statuses,
    )

    def rule_on(day):
        return max(
            (row[1] for row in history if row[1].as_of_date <= day),
            key=lambda rule: rule.as_of_date,
        )

    assert rule_on("2014-01-02").price_limit_pct == 0.1
    assert rule_on("2014-01-03").price_limit_pct == 0.05
    assert rule_on("2014-01-06").price_limit_pct == 0.1
    assert rule_on("2026-07-03").price_limit_pct == 0.05
    assert rule_on("2026-07-06").price_limit_pct == 0.1
    assert rule_on("2021-05-14").max_daily_buy_quantity == (
        500_000 if exchange == "SSE" else None
    )
    assert rule_on("2021-05-17").max_daily_buy_quantity == 500_000
    if exchange == "SSE":
        assert rule_on("2014-01-03").order_types_supported == ("limit",)
        assert "market" in rule_on("2014-01-06").order_types_supported
    rules = next(row for row in history if row[1].as_of_date == "2014-01-03")
    row = {
        "trade_date": "2014-01-03",
        "is_st": True,
        "is_suspended": False,
        "pre_close": 10.0,
        "limit_up": 10.5,
        "limit_down": 9.5,
    }
    assert ordinary_execution_fields(row, rules, start_date="2014-01-02") == {}
    with pytest.raises(ExecutionInputConflict, match="disagrees"):
        ordinary_execution_fields(
            {**row, "limit_up": 11.0}, rules, start_date="2014-01-02"
        )


@pytest.mark.pit
@pytest.mark.parametrize(
    ("ticker", "expected"),
    [
        ("600182", [0.05, 0.05, 0.05, 0.05]),
        ("600733", [0.05, None, 0.10, 0.10]),
        ("600000", [0.10, 0.10, 0.10, 0.10]),
    ],
)
def test_unreformed_shares_and_first_day_after_reform(ticker, expected):
    days = ["2018-09-26", "2018-09-27", "2018-09-28", "2026-07-06"]
    history = stock_rule_history(
        CashEquityListing(InstrumentId(1), ticker, "stock", "SSE", "1999-01-04", None),
        commission_rate=0.0003,
        start=days[0],
        end=days[-1],
        trading_days=[
            "2018-09-17",
            "2018-09-18",
            "2018-09-19",
            "2018-09-20",
            "2018-09-21",
            *days,
        ],
        risk_warning=dict.fromkeys(days, False),
    )
    for day, band in zip(days, expected, strict=True):
        rules = max(
            (r for r in history if r[1].as_of_date <= day),
            key=lambda r: r[1].as_of_date,
        )
        assert rules[1].price_limit_pct == band
        assert rules[1].max_daily_buy_quantity is None
        if band is None:
            row = {
                "trade_date": day,
                "is_st": False,
                "is_suspended": False,
                "limit_up": 16.56,
                "limit_down": 13.54,
            }
            assert ordinary_execution_fields(row, rules, start_date=days[0]) == {
                "limit_up": None,
                "limit_down": None,
            }


def test_beijing_transfer_ipo_delisting_price_protection_and_dated_costs():
    from ditto_execution.orders.ids import ClientOrderId
    from ditto_execution.orders.model import Order
    from ditto_execution.reality.order import order_rule_rejection
    from ditto_kernel.order import OrderSide, OrderType

    iid = InstrumentId(1004806)
    transferred = CashEquityListing(iid, "920964", "stock", "BSE", "2020-07-27", None)
    dates = [
        "2020-07-27",
        "2021-11-15",
        "2021-11-16",
        "2022-04-29",
        "2025-12-11",
        "2025-12-12",
        "2026-08-28",
        "2026-08-31",
    ]

    def history(listing):
        return stock_rule_history(
            listing,
            commission_rate=0.0003,
            start=dates[1],
            end=dates[-1],
            trading_days=dates,
            risk_warning=dict.fromkeys(dates[-2:], True),
        )

    traded = history(transferred)
    definition, band, fee = traded[0]
    assert (
        definition.exchange,
        definition.lot_size,
        band.min_order_quantity,
        band.price_limit_pct,
    ) == ("XBSE", 1, 100, 0.30)
    assert fee.transfer_fee_rate == 0.000025
    assert traded[-1][2].transfer_fee_rate == 0.00001
    assert traded[-1][1].max_daily_buy_quantity == 200_000
    assert traded[-2][1].max_daily_buy_quantity is None
    row = {
        "trade_date": dates[1],
        "pre_close": 6.18,
        "limit_up": 8.03,
        "limit_down": 4.33,
        "is_suspended": False,
        "is_st": False,
    }
    assert ordinary_execution_fields(row, traded[0], start_date=dates[1]) == {}
    with pytest.raises(ExecutionInputConflict, match="stock price band disagrees"):
        ordinary_execution_fields(
            {**row, "limit_up": 8.04}, traded[0], start_date=dates[1]
        )
    order = Order(ClientOrderId("bj-buy"), iid, OrderType.MARKET, OrderSide.BUY, 101)
    assert (
        order_rule_rejection(order, band, board="beijing")
        == "market_protection_price_required"
    )
    protected = replace(order, price=6.17)
    assert (
        order_rule_rejection(protected, band, board="beijing", reference_price=6.18)
        == "market_protection_price_exceeded"
    )
    fresh = history(replace(transferred, ticker="920680", list_date=dates[1]))
    rules = {x[1].as_of_date: x[1] for x in fresh}
    for first, following in [(dates[1], dates[2]), (dates[4], dates[5])]:
        assert rules[first].price_limit_pct is None
        assert "market" not in rules[first].order_types_supported
        assert rules[following].price_limit_pct == 0.30


def test_beijing_prelisting_neeq_status_cannot_change_trading_rules():
    listing = CashEquityListing(
        InstrumentId(1005020), "920130", "stock", "BSE", "2023-11-02", None
    )
    days = ["2021-11-15", "2023-11-02", "2023-11-03"]
    actual = stock_trading_history(
        listing,
        start=days[1],
        end=days[-1],
        trading_days=days,
        risk_warning={days[0]: True},
    )
    assert [(r.as_of_date, r.price_limit_pct) for r in actual] == [
        (days[1], None),
        (days[2], 0.30),
    ]


def test_issuer_only_mark_has_no_price_band_and_still_checks_corporate_actions():
    rules = ordinary_equity_rules(
        CashEquityListing(
            InstrumentId(1), "000995", "stock", "SZSE", "2000-08-07", None
        ),
        commission_rate=0.0003,
        start="2019-05-10",
        end="2019-05-14",
        historical_reconstruction=True,
    )
    row = {
        "trade_date": "2019-05-13",
        "_previous_close": 7.47,
        "pre_close": 7.47,
        "_previous_adj": 1.686,
        "adj_factor": 1.686,
        "volume": 0,
        "amount": 0,
        "is_suspended": True,
        "is_valuation_only": True,
        "is_st": None,
        "_verified_issuer_status": True,
        "status_source_snapshot_id": "cninfo:issuer-disclosure:sha256:" + "a" * 64,
    }

    def inspect(**updates):
        return ordinary_execution_fields(
            {**row, **updates}, rules, start_date="2019-05-10"
        )

    assert inspect() == {"limit_up": None, "limit_down": None}
    for invalid in (
        {"_verified_issuer_status": False},
        {"is_valuation_only": False},
        {"is_suspended": False},
        {"volume": 1},
        {"amount": 1},
        {"status_source_snapshot_id": "vendor:missing"},
    ):
        with pytest.raises(ValueError, match="unverified risk-warning"):
            inspect(**invalid)
    with pytest.raises(ExecutionInputConflict, match="corporate action"):
        inspect(adj_factor=2.0)


def test_bse_board_segment_rounding_st_band_and_no_limit_exemption() -> None:
    """BSE equities use floor/ceil rounding, 30% ST band, and no-limit exemption."""
    from ditto_execution.reality.ordinary_equity import stock_execution_bounds
    from ditto_kernel.trading import (
        FeeSchedule,
        InstrumentDefinition,
        TradingRuleSet,
    )

    listing = CashEquityListing(
        InstrumentId(430047), "430047", "stock", "BSE", "2021-11-15", None
    )
    defn = InstrumentDefinition(
        instrument_id=listing.instrument_id,
        asset_class="stock",
        exchange="BSE",
        currency="CNY",
        tick_size=0.01,
        lot_size=100,
        multiplier=1.0,
        board_segment="bse",
        lifecycle_state="active",
        ipo_date="2021-11-15",
    )
    fees = FeeSchedule(
        instrument_id=listing.instrument_id,
        as_of_date="2024-05-06",
        commission_rate=0.0003,
        min_commission=5.0,
        stamp_duty_rate=0.0005,
        transfer_fee_rate=0.00001,
    )
    # 1. BSE floor/ceil rounding:
    #    10.02 * 1.30 = 13.026 -> 13.02; 10.02 * 0.70 = 7.014 -> 7.02
    rule_30 = TradingRuleSet(
        instrument_id=listing.instrument_id,
        as_of_date="2024-05-06",
        settlement_cycle=1,
        fund_settlement_cycle=1,
        price_limit_pct=0.30,
        order_types_supported=("limit", "market"),
        call_auction_sessions=("open", "close"),
    )
    rules_30 = (defn, rule_30, fees)
    ok_row = {
        "trade_date": "2024-05-06",
        "pre_close": 10.02,
        "limit_up": 13.02,
        "limit_down": 7.02,
        "is_suspended": False,
        "is_st": False,
    }
    assert stock_execution_bounds(ok_row, rules_30) == {}
    with pytest.raises(ExecutionInputConflict, match="disagrees with dated rule"):
        stock_execution_bounds({**ok_row, "limit_up": 13.03}, rules_30)
    with pytest.raises(ExecutionInputConflict, match="disagrees with dated rule"):
        stock_execution_bounds({**ok_row, "limit_down": 7.01}, rules_30)

    # 2. BSE ST stock retains 30% band (must not expect 20% growth-board band)
    assert stock_execution_bounds({**ok_row, "is_st": True}, rules_30) == {}

    # 3. BSE no-limit exemption returns explicit None bounds
    rule_exempt = TradingRuleSet(
        instrument_id=listing.instrument_id,
        as_of_date="2021-11-15",
        settlement_cycle=1,
        fund_settlement_cycle=1,
        price_limit_pct=None,
        order_types_supported=("limit", "market"),
        call_auction_sessions=("open", "close"),
    )
    rules_exempt = (defn, rule_exempt, fees)
    assert stock_execution_bounds(
        {**ok_row, "trade_date": "2021-11-15"}, rules_exempt
    ) == {"limit_up": None, "limit_down": None}
