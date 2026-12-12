"""Manual D+1 rules use Lake v2 dated facts while valuation retains D prices."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.execution_dto import TradeIntent
from ditto_application.processes.execution.manual_sizing import ManualSizingService
from ditto_application.processes.execution.manual_sizing_context import (
    ManualSizingContextBuilder,
    ManualSizingQuery,
)
from packages.application.tests.lake_v2_test_support import (
    LakeV2Fixture,
    build_lake_fixture,
    fail_lake_dataset,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
)
from packages.application.tests.unit.process.execution.test_manual_sizing_unit import (
    _AccountBaselineQuery,
    _baseline,
    _MarketQuery,
)

_INSTRUMENT = 1_000_001


def _seed_stock_lake(
    tmp_path: Path,
    signal: date,
    *,
    is_st: bool = False,
) -> tuple[LakeV2Fixture, str]:
    trade = signal + timedelta(days=1)
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(
        fx.store, signal - timedelta(days=14), trade + timedelta(days=5)
    )
    seed_instruments(
        fx.store,
        [_INSTRUMENT],
        asset_class="stock",
        list_dates={_INSTRUMENT: date(2010, 1, 1)},
        ts_codes={_INSTRUMENT: "600000.SH"},
    )
    bars = pl.DataFrame(
        {
            "instrument_id": [_INSTRUMENT, _INSTRUMENT],
            "trade_date": [signal, trade],
            "close": [10.0, 999.0],
            "pre_close": [10.0, 10.0],
            "up_limit": [11.0, 1000.0],
            "down_limit": [9.0, 998.0],
            "is_st": [is_st, is_st],
            "is_suspended": [False, False],
            "volume": [1_000_000.0, 1_000_000.0],
            "amount": [10_000_000.0, 999_000_000.0],
        }
    )
    write_equity_bars(fx.writer, bars)
    return fx, fx.lake_market.version_id("equity_daily")


def _sizing(fx: LakeV2Fixture, *, holding: bool = False) -> ManualSizingContextBuilder:
    baseline = replace(
        _baseline(),
        account=replace(
            _baseline().account, total_value=4005.05, cash_available=4005.05
        ),
        positions=(),
    )
    if holding:
        baseline = replace(
            baseline,
            positions=(
                replace(
                    _baseline().positions[0],
                    instrument_id=_INSTRUMENT,
                    quantity=100,
                    available_quantity=100,
                    market_value=1100,
                ),
            ),
        )
    return ManualSizingContextBuilder(
        account_query=_AccountBaselineQuery(baseline),
        market_query=_MarketQuery(pl.DataFrame()),
        lake_market=fx.lake_market,
    )


def _next_session_request(signal: date, identity: str) -> ManualSizingQuery:
    return ManualSizingQuery(
        account_id="paper-a",
        strategy_id="strategy-a",
        signal_date=signal.isoformat(),
        intended_trade_date=(signal + timedelta(days=1)).isoformat(),
        instrument_ids=(_INSTRUMENT,),
        data_version_id=identity,
        knowledge_cutoff=datetime(
            signal.year, signal.month, signal.day, 10, 0, tzinfo=UTC
        ),
    )


@pytest.mark.integration
@pytest.mark.pit
def test_next_session_fee_change_keeps_signal_price_and_applies_new_transfer_fee(
    tmp_path: Path,
) -> None:
    """2022-04-29 transfer fee cut applies to D+1 sizing while pricing at D close."""
    signal = date(2022, 4, 28)
    fx, identity = _seed_stock_lake(tmp_path, signal)
    builder = _sizing(fx)
    context = builder.build(_next_session_request(signal, identity)).contexts[
        _INSTRUMENT
    ]
    assert context.reference_price == 10.0
    assert context.intended_trade_date == "2022-04-29"
    assert context.instrument_rules is not None
    assert context.instrument_rules[2].transfer_fee_rate == 0.00001
    intent = TradeIntent(
        intent_id="next-day",
        strategy_id="strategy-a",
        signal_date=signal.isoformat(),
        instrument_id=_INSTRUMENT,
        direction="buy",
        target_weight=1,
        current_weight=0,
        delta_weight=1,
    )
    result = ManualSizingService().size_intent(intent, context)
    assert (result.rounded_quantity, result.readiness) == (400, "ready")
    assert result.cash_required == pytest.approx(4005.04)


@pytest.mark.integration
@pytest.mark.pit
def test_holding_valuation_uses_signal_close_not_future_d_plus_1_price(
    tmp_path: Path,
) -> None:
    """Holding NAV must reflect D close (10.0), never leaking D+1 close (999.0)."""
    signal = date(2022, 4, 28)
    fx, identity = _seed_stock_lake(tmp_path, signal)
    context = (
        _sizing(fx, holding=True)
        .build(_next_session_request(signal, identity))
        .contexts[_INSTRUMENT]
    )
    assert (context.reference_price, context.tradability_reason) == (10.0, None)
    assert context.nav == pytest.approx(4005.05 - 1100 + 100 * 10.0)


@pytest.mark.integration
@pytest.mark.pit
def test_manual_sizing_rejects_failed_lake_dataset_and_non_next_session(
    tmp_path: Path,
) -> None:
    signal = date(2022, 4, 28)
    fx, identity = _seed_stock_lake(tmp_path, signal)
    builder = _sizing(fx)

    wrong_day = replace(
        _next_session_request(signal, identity),
        intended_trade_date="2022-05-05",
    )
    with pytest.raises(AppProcessError, match="next open trading session"):
        builder.build(wrong_day)

    fail_lake_dataset(fx, "equity_daily")
    with pytest.raises(AppProcessError, match="failed"):
        builder.build(_next_session_request(signal, identity))
