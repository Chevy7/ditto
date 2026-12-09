"""Manual D+1 rules use known dated facts while valuation retains D prices."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.execution_dto import TradeIntent
from ditto_application.processes.execution.manual_sizing import ManualSizingService
from ditto_application.processes.execution.manual_sizing_context import (
    ManualSizingContextBuilder,
    ManualSizingQuery,
)
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalDataset
from packages.application.tests.unit.process.execution.test_manual_sizing_unit import (
    _AccountBaselineQuery,
    _baseline,
    _MarketQuery,
)
from packages.data.tests.integration.test_canonical_publication import _inputs

_INSTRUMENT = 1_000_001


def _stock_release(
    tmp_path,
    signal: date,
    *,
    bar_stamp: date | None = None,
    release_hour: int = 8,
    known_status: bool = True,
    late_publication: bool = False,
    price_evidence: str = "native",
) -> tuple[CanonicalDataService, str]:
    """One stock's signal bar and the next session's status in one release."""
    trade = signal + timedelta(days=1)
    iid = _INSTRUMENT
    bars = pl.DataFrame(
        {
            "instrument_id": [iid, iid],
            "trade_date": [signal, trade],
            "knowledge_date": [bar_stamp or signal, trade],
            "close": [10.0, 999.0],
            "is_st": [False, False],
            "is_suspended": [False, False],
            "limit_up": [11.0 if price_evidence == "native" else None, 1000.0],
            "limit_down": [9.0 if price_evidence == "native" else None, 998.0],
            "execution_gap": [
                "unverified_price_limit" if price_evidence == "conflicting" else None,
                None,
            ],
            "volume": [1e6, 1e6],
            "amount": [1e7, 999e6],
            "source_snapshot_id": ["snapshot:original"] * 2,
        }
    )
    # An explicit status declaration for D+1 can be known on D. Do not infer it
    # from D's status or read a future D+1 price to manufacture that evidence.
    status = bars.filter(pl.col("trade_date") == trade).select(
        "instrument_id",
        "trade_date",
        "is_st",
        "source_snapshot_id",
        pl.lit(signal if known_status else trade).alias("knowledge_date"),
    )
    calendar = pl.DataFrame(
        {"trade_date": [signal + timedelta(days=i) for i in range(-10, 2)]}
    ).with_columns(
        (pl.col("trade_date").dt.weekday() <= 5).alias("is_open"),
        pl.lit("snapshot:original").alias("source_snapshot_id"),
    )
    inputs = _inputs().model_copy(
        update={
            # 8 UTC is 16:00 Shanghai, after the close; 6 UTC is before it.
            "source_cutoff": datetime(
                signal.year, signal.month, signal.day, release_hour, tzinfo=UTC
            )
            + timedelta(days=2 if late_publication else 0),
            "context": {
                "asset_class": "stock",
                "source": "tushare",
                "execution_start": signal.isoformat(),
                "end": trade.isoformat(),
                "roster": [
                    {
                        "instrument_id": iid,
                        "ticker": "600000",
                        "asset_class": "stock",
                        "exchange": "SSE",
                        "list_date": "2010-01-01",
                        "delist_date": None,
                    }
                ],
            },
        }
    )
    canonical = CanonicalDataService(tmp_path / "canonical")
    identity = canonical.publish(
        {
            "stock_execution": CanonicalDataset(
                bars, "trade_date", ("instrument_id", "trade_date"), "execution"
            ),
            "stock_status": CanonicalDataset(
                status, "trade_date", ("instrument_id", "trade_date"), "publication"
            ),
            "calendar": CanonicalDataset(
                calendar, "trade_date", ("trade_date",), "calendar"
            ),
        },
        inputs,
    )
    return canonical, identity


def _sizing(
    canonical: CanonicalDataService, *, holding: bool = False
) -> ManualSizingContextBuilder:
    """A sizing builder over an account with 4005.05 in cash and nothing else."""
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
        canonical_data=canonical,
    )


def _next_session_request(signal: date, identity: str) -> ManualSizingQuery:
    return ManualSizingQuery(
        account_id="paper-a",
        strategy_id="strategy-a",
        signal_date=signal.isoformat(),
        intended_trade_date=(signal + timedelta(days=1)).isoformat(),
        instrument_ids=(_INSTRUMENT,),
        data_version_id=identity,
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("known_status", "late_publication", "signal", "price_evidence"),
    [
        (True, False, date(2022, 4, 28), "native"),
        (True, False, date(2022, 4, 28), "conflicting"),
        (True, False, date(2022, 4, 28), "unlimited"),
        (False, False, date(2022, 4, 28), "native"),
        (False, True, date(2022, 4, 28), "native"),
        (True, False, date(2026, 11, 12), "native"),
    ],
)
def test_next_session_fee_change_keeps_signal_price_and_requires_known_status(
    tmp_path, known_status, late_publication, signal, price_evidence
):
    iid = _INSTRUMENT
    canonical, identity = _stock_release(
        tmp_path,
        signal,
        known_status=known_status,
        late_publication=late_publication,
        price_evidence=price_evidence,
    )
    builder = _sizing(canonical)
    request = _next_session_request(signal, identity)
    if signal == date(2026, 11, 12):
        with pytest.raises(AppProcessError, match="manual sizing rule coverage"):
            builder.build(request)
        return
    if not known_status:
        with pytest.raises(
            AppProcessError, match="future" if late_publication else "risk-warning"
        ):
            builder.build(request)
        return
    context = builder.build(request).contexts[iid]
    assert context.reference_price == 10
    assert context.intended_trade_date == (signal + timedelta(days=1)).isoformat()
    assert context.instrument_rules is not None
    assert context.instrument_rules[2].transfer_fee_rate == 0.00001
    intent = TradeIntent(
        intent_id="next-day",
        strategy_id="strategy-a",
        signal_date=signal.isoformat(),
        instrument_id=iid,
        direction="buy",
        target_weight=1,
        current_weight=0,
        delta_weight=1,
    )
    result = ManualSizingService().size_intent(intent, context)
    if price_evidence == "conflicting":
        assert context.tradability_reason == "tradability_unverified"
        assert (result.rounded_quantity, result.readiness) == (0, "blocked")
        return
    assert (result.rounded_quantity, result.readiness) == (400, "ready")
    assert result.cash_required == pytest.approx(4005.04)


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize(
    ("stamp_days", "release_hour", "priced"),
    [(1, 8, True), (0, 8, True), (1, 6, False), (0, 6, False), (2, 8, False)],
)
def test_evening_sizing_values_a_holding_at_the_session_the_release_closed_with(
    tmp_path, stamp_days, release_hour, priced
):
    """
    The provider stamps a session for the next day, so the knowledge clock hides
    the signal bar all evening. A release built after the close carries it.
    """
    signal = date(2022, 4, 28)
    canonical, identity = _stock_release(
        tmp_path,
        signal,
        bar_stamp=signal + timedelta(days=stamp_days),
        release_hour=release_hour,
    )
    build = _sizing(canonical, holding=True).build

    if not priced:
        # Released before the close, or stamped later than the day after: not
        # vouched, whatever the stamp says.
        with pytest.raises(AppProcessError, match="holding valuation price missing"):
            build(_next_session_request(signal, identity))
        return
    context = build(_next_session_request(signal, identity)).contexts[_INSTRUMENT]
    assert (context.reference_price, context.tradability_reason) == (10.0, None)
    # The 100 shares at the signal close, in place of their recorded value.
    assert context.nav == pytest.approx(4005.05 - 1100 + 100 * 10)
