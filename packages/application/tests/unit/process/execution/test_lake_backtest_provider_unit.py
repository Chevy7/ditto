"""Unit tests for Lake v2 backtest provider dividend filtering and version drift."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_application.processes.backtest_lake import (
    assert_lake_version_usable,
    load_lake_cash_dividends,
)
from ditto_backtest.errors import BacktestError
from ditto_kernel.query_clock import QueryClock
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
)


@pytest.mark.unit
@pytest.mark.pit
def test_load_lake_cash_dividends_filters_implemented_and_deduplicates_latest_ann(
    tmp_path: Path,
) -> None:
    """Proposals are ignored and duplicate implemented rows keep latest ann_date."""
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 3, 1), date(2026, 6, 30))
    seed_instruments(fx.reference_store, [100001], asset_class="stock")

    ex_d = date(2026, 5, 20)
    rec_d = date(2026, 5, 19)
    pay_d = date(2026, 5, 21)
    fx.writer.write_partition(
        "corp_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [100001, 100001, 100001, 100001],
                "ann_date": [
                    date(2026, 3, 20),
                    date(2026, 4, 15),
                    date(2026, 5, 10),
                    date(2026, 5, 12),
                ],
                "available_date": [
                    date(2026, 3, 20),
                    date(2026, 4, 15),
                    date(2026, 5, 10),
                    date(2026, 5, 12),
                ],
                "event_key": ["div-1", "div-2", "div-3", "div-4"],
                "is_cancelled": [False, False, False, False],
                "superseded_date": [date(9999, 12, 31)] * 4,
                "imp_ann_date": [
                    None,
                    None,
                    date(2026, 5, 10),
                    date(2026, 5, 12),
                ],
                "ex_date": [ex_d, ex_d, ex_d, ex_d],
                "record_date": [rec_d, rec_d, rec_d, rec_d],
                "pay_date": [pay_d, pay_d, pay_d, pay_d],
                "cash_div_per_share_pretax": [0.90, 0.95, 1.25, 1.25],
                "stock_div_per_share": [0.0, 0.0, 0.0, 0.0],
                "stage": ["预案", "股东大会通过", "实施", "实施"],
            }
        ),
    )

    # Before implementation announcement (2026-05-01): only proposal/approval visible
    # -> ZERO distributions paid!
    before_impl = load_lake_cash_dividends(
        fx.lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2026, 5, 1)),
        start=date(2026, 5, 1),
        end=date(2026, 6, 1),
        instrument_ids=[100001],
    )
    assert before_impl == ()

    # After both implemented announcements (2026-05-25): deduplicated to single latest!
    after_impl = load_lake_cash_dividends(
        fx.lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2026, 5, 25)),
        start=date(2026, 5, 1),
        end=date(2026, 6, 1),
        instrument_ids=[100001],
    )
    assert len(after_impl) == 1
    assert after_impl[0].gross_per_share == pytest.approx(1.25)
    assert after_impl[0].announcement_date == date(2026, 5, 12)
    assert after_impl[0].ex_date == ex_d


@pytest.mark.unit
def test_assert_lake_version_usable_rejects_both_directions_of_generation_drift(
    tmp_path: Path,
) -> None:
    """In-place mutable Lake partitions must fail closed on any gen != pinned_gen."""
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 15))
    seed_instruments(fx.reference_store, [1], asset_class="stock")

    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {"instrument_id": [1], "trade_date": [date(2026, 1, 5)], "close": [10.0]}
        ),
    )
    gen1 = fx.lake_market.version_id("eq_bar_daily")
    assert assert_lake_version_usable(fx.lake_market, gen1) == ("eq_bar_daily", 1)

    # Future pinned generation (> current) -> fail closed
    with pytest.raises(BacktestError, match="drifted"):
        assert_lake_version_usable(fx.lake_market, "lake:eq_bar_daily:gen-99")

    # Overwrite in place -> advances current_gen to 2; gen-1 pin MUST now fail closed!
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {"instrument_id": [1], "trade_date": [date(2026, 1, 5)], "close": [11.0]}
        ),
    )
    gen2 = fx.lake_market.version_id("eq_bar_daily")
    assert gen2 == "lake:eq_bar_daily:gen-2"
    assert assert_lake_version_usable(fx.lake_market, gen2) == ("eq_bar_daily", 2)
    with pytest.raises(BacktestError, match="drifted"):
        assert_lake_version_usable(fx.lake_market, gen1)


@pytest.mark.unit
@pytest.mark.pit
def test_fundamental_snapshot_handles_holiday_announcements_without_lookahead(
    tmp_path: Path,
) -> None:
    """Holiday announcement is visible on next open; later holiday day never leaks."""
    from datetime import timedelta

    from ditto_application.processes.backtest_lake import (
        LakeBacktestDataProvider,
    )
    from ditto_kernel.identity import InstrumentId

    fx = build_lake_fixture(tmp_path, name="fund_pit")
    all_days = [date(2026, 10, 1) + timedelta(days=i) for i in range(30)]
    fx.reference_store.upsert_trading_calendar(
        "SSE",
        [
            (d, d.weekday() < 5 and not (date(2026, 10, 1) <= d <= date(2026, 10, 7)))
            for d in all_days
        ],
    )
    seed_instruments(
        fx.reference_store,
        [100001],
        asset_class="stock",
        ts_codes={100001: "000001.SZ"},
    )
    # Holiday 2026-10-07 announcement, Sunday 2026-10-11 revision, 2026-12-31 sentinel.
    fx.writer.write_partition(
        "fin_metric_vintages",
        pl.DataFrame(
            {
                "instrument_id": [100001, 100001, 100001],
                "period_end_date": [
                    date(2026, 6, 30),
                    date(2026, 6, 30),
                    date(2026, 9, 30),
                ],
                "ann_date": [date(2026, 10, 7), date(2026, 10, 11), date(2026, 12, 31)],
                "first_ann_date": [
                    date(2026, 10, 7),
                    date(2026, 10, 11),
                    date(2026, 12, 31),
                ],
                "available_date": [
                    date(2026, 10, 7),
                    date(2026, 10, 11),
                    date(2026, 12, 31),
                ],
                "roe_ttm": [0.10, 0.25, 9.99],
                "roe_q": [0.10, 0.25, 9.99],
                "net_margin": [0.10, 0.20, 0.99],
                "eps_ttm": [1.0, 2.0, 99.0],
                "eps_q": [1.0, 2.0, 99.0],
                "revenue_q": [100.0, 100.0, 100.0],
                "net_profit_q": [10.0, 25.0, 999.0],
                "revenue_ttm": [400.0, 400.0, 400.0],
                "net_profit_ttm": [40.0, 100.0, 3996.0],
                "deducted_net_profit_ttm": [40.0, 100.0, 3996.0],
                "fcff_ttm": [30.0, 80.0, 3000.0],
            }
        ),
    )

    provider = LakeBacktestDataProvider(
        lake_market=fx.lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2026, 10, 20)),
        id_map={"000001.SZ": InstrumentId(100001)},
    )

    # Before holiday announcement (2026-10-06): empty.
    before = provider.fundamental_snapshot([InstrumentId(100001)], date(2026, 10, 6))
    assert before.is_empty()

    # Holiday 2026-10-07 (cutoff for 2026-10-08 decision): sees 0.10, NOT 0.25 or 9.99!
    on_holiday = provider.fundamental_snapshot(
        [InstrumentId(100001)], date(2026, 10, 7)
    )
    assert on_holiday.height == 1
    assert on_holiday["roe"][0] == pytest.approx(0.10)

    # Saturday 2026-10-10: MUST NOT leak Sunday 2026-10-11 (same next_open 2026-10-12)!
    on_sat = provider.fundamental_snapshot([InstrumentId(100001)], date(2026, 10, 10))
    assert on_sat.height == 1
    assert on_sat["roe"][0] == pytest.approx(0.10)

    # Sunday 2026-10-11 (cutoff for Monday 2026-10-12): sees 0.25, NOT 9.99 sentinel!
    on_sun = provider.fundamental_snapshot([InstrumentId(100001)], date(2026, 10, 11))
    assert on_sun.height == 1
    assert on_sun["roe"][0] == pytest.approx(0.25)


@pytest.mark.unit
@pytest.mark.pit
def test_load_lake_cash_dividends_applies_bonus_share_tax_and_listing_date(
    tmp_path: Path,
) -> None:
    """Bonus shares (stk_bo_rate) are taxable at face value; stk_co_rate is exempt."""
    fx = build_lake_fixture(tmp_path, name="bonus_div")
    seed_weekday_calendar(fx.reference_store, date(2014, 1, 1), date(2014, 2, 28))
    seed_instruments(
        fx.reference_store,
        [100001],
        asset_class="stock",
        ts_codes={100001: "600000.SH"},
    )
    fx.writer.write_partition(
        "corp_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [100001],
                "ann_date": [date(2014, 1, 10)],
                "available_date": [date(2014, 1, 10)],
                "event_key": ["bonus-div-1"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "imp_ann_date": [date(2014, 1, 10)],
                "ex_date": [date(2014, 1, 22)],
                "record_date": [date(2014, 1, 21)],
                "pay_date": [date(2014, 1, 27)],
                "cash_div_per_share_pretax": [1.0],
                "stock_div_per_share": [0.5],
                "bonus_share_ratio": [0.1],
                "transfer_share_ratio": [0.4],
                "share_listing_date": [date(2014, 1, 24)],
                "stage": ["实施"],
            }
        ),
    )

    loaded = load_lake_cash_dividends(
        fx.lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2014, 1, 29)),
        start=date(2014, 1, 20),
        end=date(2014, 1, 29),
        instrument_ids=[100001],
    )
    assert len(loaded) == 1
    dist = loaded[0]
    assert dist.share_ratio == pytest.approx(0.5)
    assert dist.listing_date == date(2014, 1, 24)
    assert dist.taxable_share_income == pytest.approx(0.1)
    assert dist.share_tax_basis
    assert dist.taxable_per_share == pytest.approx(1.1)
    # 2014 withholding 5%: net receivable per share = 1.0 - 1.1 * 0.05 = 0.945.
    assert dist.gross_per_share - dist.taxable_per_share * dist.withholding_rate == (
        pytest.approx(0.945)
    )


@pytest.mark.unit
@pytest.mark.pit
def test_load_lake_etf_share_conversions_respects_fixture_precedence_and_pit(
    tmp_path: Path,
) -> None:
    """Fixture conversions override config JSON and exclude future announcements."""
    from ditto_application.processes.backtest_lake import (
        load_lake_etf_share_conversions,
    )
    from ditto_kernel.identity import InstrumentId

    fx = build_lake_fixture(tmp_path, name="etf_conv")
    meta_dir = fx.root / "fixture_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    id_map = {
        "159941.SZ": InstrumentId(2008941),
        "159901.SZ": InstrumentId(2008901),
    }

    # fixture_meta exists without parquet -> no fallback to repo config JSON!
    empty_conv, empty_meta = load_lake_etf_share_conversions(
        fx.lake_market,
        clock=QueryClock.post_close(date(2022, 7, 8)),
        start=date(2022, 7, 1),
        end=date(2022, 7, 8),
        id_map=id_map,
    )
    assert empty_conv == ()
    assert empty_meta is None

    # Stage 1 visible conversion + 1 future-announcement sentinel.
    pl.DataFrame(
        [
            {
                "instrument_id": 2008941,
                "source_ticker": "159941.SZ",
                "announcement_date": date(2022, 6, 29),
                "effective_date": date(2022, 7, 5),
                "ratio": 4.0,
            },
            {
                "instrument_id": 2008901,
                "source_ticker": "159901.SZ",
                "announcement_date": date(2022, 7, 10),
                "effective_date": date(2022, 7, 11),
                "ratio": 2.0,
            },
        ]
    ).write_parquet(meta_dir / "etf_share_conversions.parquet")

    loaded, meta = load_lake_etf_share_conversions(
        fx.lake_market,
        clock=QueryClock.post_close(date(2022, 7, 8)),
        start=date(2022, 7, 1),
        end=date(2022, 7, 15),
        id_map=id_map,
    )
    assert meta is not None
    assert meta.source == "config"
    assert len(loaded) == 1
    assert loaded[0].identity == "2008941:2022-07-05"
    assert loaded[0].ratio == pytest.approx(4.0)
    assert loaded[0].rounding_note


@pytest.mark.unit
@pytest.mark.pit
def test_provider_suspension_carry_marks_and_rule_descriptions_and_limits(
    tmp_path: Path,
) -> None:
    """Verify backward carry valuation, STAR/ETF dated rules, and limit conflicts."""
    from ditto_application.processes.backtest_lake import (
        LakeBacktestDataProvider,
        attach_ordinary_rule_descriptions,
        build_lake_etf_instrument_rules,
        build_lake_instrument_rules,
        build_lake_market_transform,
    )
    from ditto_backtest.market_port import BarQuery
    from ditto_kernel.identity import InstrumentId
    from ditto_kernel.reference import InstrumentMasterRow

    fx = build_lake_fixture(tmp_path, name="parity_rules")
    seed_weekday_calendar(fx.reference_store, date(2019, 6, 1), date(2020, 9, 1))
    star_row = InstrumentMasterRow(
        instrument_id=1006881,
        vendor_code="688001.SH",
        ticker="688001",
        name="STAR Sample",
        asset_class="stock",
        exchange="SSE",
        board="star",
        list_date=date(2019, 7, 22),
        delist_date=None,
        is_active=True,
    )
    sse_etf = InstrumentMasterRow(
        instrument_id=2008002,
        vendor_code="511010.SH",
        ticker="511010",
        name="Bond ETF",
        asset_class="etf",
        exchange="SSE",
        board=None,
        list_date=date(2013, 3, 25),
        delist_date=None,
        is_active=True,
        etf_category="bond",
        settlement_cycle=0,
        price_limit_rate=0.10,
    )
    fx.reference_store.upsert_instruments([star_row, sse_etf])

    # Seed 2019-07-22 (12.0), omit 07-23 (suspended), seed 07-29 (bad limit 13.2).
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1006881, 1006881],
                "trade_date": [date(2019, 7, 22), date(2019, 7, 29)],
                "ticker": ["688001.SH", "688001.SH"],
                "close": [12.0, 14.4],
                "pre_close": [10.0, 12.0],
                "up_limit": [12.0, 13.2],
                "down_limit": [8.0, 9.6],
            }
        ),
    )
    stock_status = pl.DataFrame(
        {
            "instrument_id": [1006881, 1006881, 1006881],
            "trade_date": [date(2019, 7, 22), date(2019, 7, 23), date(2019, 7, 29)],
            "is_suspended": [False, True, False],
            "is_st": [False, False, False],
        }
    )
    provider = LakeBacktestDataProvider(
        lake_market=fx.lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2019, 7, 30)),
        id_map={"688001.SH": InstrumentId(1006881)},
    )
    provider.bind_stock_status(
        stock_status,
        roster_bounds={1006881: (date(2019, 7, 22), None)},
    )

    # with_execution_state=False must NOT inject carry valuation bars.
    raw_bars = provider.get_bars(
        BarQuery(
            instruments=("688001.SH",),
            start="2019-07-19",
            end="2019-07-30",
            with_execution_state=False,
        )
    )
    assert date(2019, 7, 23) not in raw_bars["trade_date"].to_list()

    # with_execution_state=True carries prior close 12.0 (never future 14.4).
    exec_bars = provider.get_bars(
        BarQuery(
            instruments=("688001.SH",),
            start="2019-07-19",
            end="2019-07-30",
            with_execution_state=True,
        )
    )
    carry = exec_bars.filter(pl.col("trade_date") == date(2019, 7, 23))
    assert carry.height == 1
    assert carry["close"][0] == pytest.approx(12.0)
    assert carry["is_valuation_only"][0] is True
    assert carry["valuation_date"][0] == date(2019, 7, 22)

    trading_days = [
        d.isoformat()
        for d in fx.lake_market.open_trading_dates(date(2019, 6, 1), date(2019, 7, 30))
    ]
    rules = build_lake_instrument_rules(
        [star_row],
        asset_class="stock",
        start="2019-07-19",
        end="2019-07-30",
        trading_days=trading_days,
    )
    participation = pl.DataFrame(
        {
            "instrument_id": [1006881, 1006881, 1006881],
            "trade_date": ["2019-07-19", "2019-07-26", "2019-07-29"],
            "execution_available": [False, True, True],
        }
    )
    described = attach_ordinary_rule_descriptions(rules, participation)
    by_day = dict(
        zip(
            described["trade_date"].to_list(),
            described["execution_rule"].to_list(),
            strict=True,
        )
    )
    assert by_day["2019-07-19"] is None
    assert "无日涨跌幅限制" in (by_day["2019-07-26"] or "")
    assert "涨跌幅 20%" in (by_day["2019-07-29"] or "")

    # Disputed 10% limit on 6th STAR session isolates unverified_price_limit!
    validated = build_lake_market_transform(
        rules, start_date="2019-07-19", participation=participation
    )(exec_bars)
    day6 = validated.filter(pl.col("trade_date") == date(2019, 7, 29))
    assert day6["execution_gap"][0] == "unverified_price_limit"
    assert day6["limit_up"][0] is None

    # Dated ETF rule rejects market_on_close on SSE before 2026-07-06.
    etf_days = [
        d.isoformat()
        for d in fx.lake_market.open_trading_dates(date(2020, 8, 1), date(2020, 8, 28))
    ]
    etf_ref = pl.DataFrame(
        [
            {
                "instrument_id": 2008002,
                "source_ticker": "511010.SH",
                "field": f,
                "value": v,
                "unit": u,
                "effective_from": "2014-01-01",
                "effective_to": "2026-12-31",
                "basis": "unit-test",
            }
            for f, v, u in (
                ("trading_category", "bond", "text"),
                ("trading_currency", "CNY", "text"),
                ("lot_size", "100", "count"),
                ("tick_size", "0.001", "price"),
                ("settlement_cycle", "0", "days"),
                ("price_limit_pct", "0.1", "ratio"),
            )
        ]
    )
    etf_rules = build_lake_etf_instrument_rules(
        [sse_etf],
        start="2020-08-21",
        end="2020-08-26",
        trading_days=etf_days,
        etf_reference=etf_ref,
    )
    _, tr_etf, _ = etf_rules.get_rules("2020-08-21", [InstrumentId(2008002)])[
        InstrumentId(2008002)
    ]
    assert "market_on_close" not in tr_etf.order_types_supported
    assert tr_etf.settlement_cycle == 0
