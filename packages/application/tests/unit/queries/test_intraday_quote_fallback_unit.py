"""Intraday readers keep seeing prices when eltdx drops (local-201 S1B)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, NoReturn, cast
from zoneinfo import ZoneInfo

import pytest
from ditto_application.exceptions import IntradayQuotesUnavailableError
from ditto_application.queries.intraday.alert_evaluators import (
    LivePreopenAnomalyFinding,
    LiveStopBreachFinding,
    WatchlistEntryTarget,
    evaluate_live_intraday_stop_breaches,
    evaluate_live_preopen_anomalies,
    evaluate_live_watchlist_breakouts,
)
from ditto_application.queries.intraday.market_queries import (
    IntradayMarketQueryService,
    fetch_live_full_quotes,
)
from ditto_application.queries.intraday.precheck_query import (
    PreOpenCheckItemInput,
    PreOpenCheckQueryService,
    PreOpenCheckView,
)
from ditto_data.errors import SourceFetchError
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    LiveAuctionData,
    LiveBatchQuote,
    LiveFullQuote,
    LiveQuoteFallbackSourcePort,
    LiveVolumeComparison,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    EodSignalStorePort,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
TRADE_DATE = date(2026, 12, 18)
DEPTH_UNAVAILABLE = "5-level depth unavailable"

_TARGETS = (
    WatchlistEntryTarget(
        instrument_id=1, ticker="600519.SH", name="贵州茅台", entry_price=1400.0
    ),
)


def _quote(last_price: float, *, pre_close: float = 1500.0) -> LiveBatchQuote:
    return LiveBatchQuote(
        symbol="600519.SH",
        last_price=last_price,
        pre_close=pre_close,
        open_price=pre_close,
        high_price=max(last_price, pre_close),
        low_price=min(last_price, pre_close),
        change_rate=None,
        volume_shares=1_000.0,
        amount_cny=1.0,
        inside_dish_shares=0.0,
        outer_disc_shares=0.0,
        fetched_at=datetime(2026, 12, 18, 2, 0, tzinfo=UTC),
    )


class _DeadPrimary:
    """eltdx with its circuit open: every live request fails."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def _fail(self, name: str) -> NoReturn:
        self.calls.append(name)
        raise SourceFetchError("circuit open", source="eltdx")

    def get_batch_quotes(self, symbols: Sequence[str]) -> dict[str, LiveBatchQuote]:
        self._fail("batch")

    def get_full_quotes(self, symbols: Sequence[str]) -> dict[str, LiveFullQuote]:
        self._fail("full")

    def get_auction_data(self, *args: Any, **kwargs: Any) -> LiveAuctionData:
        self._fail("auction")

    def get_volume_comparison(self, symbol: str) -> LiveVolumeComparison:
        self._fail("volume")

    def get_suspended_codes(self) -> frozenset[str]:
        self._fail("suspended")

    def get_st_codes(self) -> frozenset[str]:
        self._fail("st")


class _HealthyPrimary:
    @staticmethod
    def get_batch_quotes(symbols: Sequence[str]) -> dict[str, LiveBatchQuote]:
        return {"600519.SH": _quote(1420.0)}


class _Fallback:
    def __init__(
        self,
        quotes: dict[str, LiveBatchQuote] | None = None,
        *,
        error: str | None = None,
    ) -> None:
        self.quotes = quotes or {}
        self.error = error
        self.calls = 0

    def fetch_live_quotes(
        self, symbols: Sequence[str], *, now_cst: datetime | None = None
    ) -> dict[str, LiveBatchQuote]:
        self.calls += 1
        if self.error is not None:
            raise SourceFetchError(self.error, source="degraded_tencent_live")
        return self.quotes


def _port(fallback: _Fallback | None) -> LiveQuoteFallbackSourcePort | None:
    return cast(LiveQuoteFallbackSourcePort, fallback) if fallback else None


class _Store:
    """Control store double: one listed stock and every day a trading day."""

    @staticmethod
    def is_trading_day(day: date) -> bool:
        return True

    @staticmethod
    def prev_trading_day(day: date) -> date:
        return day.fromordinal(day.toordinal() - 1)

    @staticmethod
    def get_instrument(instrument_id: int) -> InstrumentMasterRow:
        return InstrumentMasterRow(
            instrument_id=instrument_id,
            vendor_code="600519.SH",
            ticker="600519",
            name="贵州茅台",
            asset_class="stock",
            exchange="SSE",
        )


class _NoLake:
    """Lake double without daily bars: reference metrics come back empty."""

    def query(self, *args: Any, **kwargs: Any) -> Any:
        raise LookupError("no lake in test")


# --- 1R stop and watchlist alert evaluators -------------------------------


def _stop_journal(
    tmp_path: Path,
) -> tuple[SqliteAccountEventJournal, ReferenceStore]:
    """One MANUAL account holding 100 shares of 600519.SH with a stop at 1450."""
    journal = SqliteAccountEventJournal(str(tmp_path / "alerts.sqlite"))
    account = AccountDefinition(
        account_id="manual-1",
        kind=AccountKind.MANUAL,
        name="Manual",
        opened_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    journal.create_account(account)
    drafts = [
        AccountEventDraft(
            event_id="opening",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-12-10",
            settlement_date="2026-12-10",
            recorded_at=datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
            idempotency_key="opening",
            actor="trader",
            source=AccountEventSource.MANUAL_ENTRY,
            gross_amount=Decimal("200000"),
            net_cash=Decimal("200000"),
        ),
        AccountEventDraft(
            event_id="buy",
            event_type=AccountEventType.BUY,
            trade_date="2026-12-11",
            settlement_date="2026-12-11",
            recorded_at=datetime(2026, 12, 11, 2, 0, tzinfo=UTC),
            idempotency_key="buy",
            actor="trader",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(1),
            quantity=Decimal("100"),
            price=Decimal("1500.00"),
            gross_amount=Decimal("150000"),
            net_cash=Decimal("-150000"),
            planned_stop=Decimal("1450.00"),
        ),
    ]
    for draft in drafts:
        journal.append(create_account_event(account=account, draft=draft))
    return journal, cast(ReferenceStore, _Store())


def _stop_breaches(
    journal: SqliteAccountEventJournal,
    store: ReferenceStore,
    fallback: _Fallback | None,
) -> tuple[LiveStopBreachFinding, ...]:
    return evaluate_live_intraday_stop_breaches(
        account_journal=journal,
        reference_store=store,
        live_store=cast(EphemeralLiveStore, _DeadPrimary()),
        trade_date=date(2026, 12, 18),
        fallback_quote_source=_port(fallback),
    )


def test_stop_breaches_fall_back_to_tencent_quotes_and_are_marked_degraded(
    tmp_path: Path,
) -> None:
    journal, store = _stop_journal(tmp_path)
    fallback = _Fallback({"600519.SH": _quote(1440.0)})

    breaches = _stop_breaches(journal, store, fallback)

    assert fallback.calls == 1
    assert len(breaches) == 1
    assert breaches[0].last_price == pytest.approx(1440.0)
    assert breaches[0].degraded_source == "degraded_tencent_fallback"
    assert "circuit open" in str(breaches[0].degraded_reason)
    journal.close()


def test_watchlist_breakouts_fall_back_and_are_marked_degraded() -> None:
    fallback = _Fallback({"600519.SH": _quote(1410.0)})

    breakouts = evaluate_live_watchlist_breakouts(
        live_store=cast(EphemeralLiveStore, _DeadPrimary()),
        targets=_TARGETS,
        fallback_quote_source=_port(fallback),
    )

    assert [finding.degraded_source for finding in breakouts] == [
        "degraded_tencent_fallback"
    ]
    assert breakouts[0].last_price == pytest.approx(1410.0)


@pytest.mark.parametrize("fallback", [None, _Fallback(error="qt.gtimg.cn timeout")])
def test_watchlist_breakouts_raise_instead_of_reporting_nothing_when_blind(
    fallback: _Fallback | None,
) -> None:
    # No findings would read as "nothing triggered" while no quote was seen.
    with pytest.raises(IntradayQuotesUnavailableError, match="live quotes unavailable"):
        evaluate_live_watchlist_breakouts(
            live_store=cast(EphemeralLiveStore, _DeadPrimary()),
            targets=_TARGETS,
            fallback_quote_source=_port(fallback),
        )


def test_fallback_that_quotes_nothing_counts_as_blind() -> None:
    with pytest.raises(IntradayQuotesUnavailableError, match="live quotes unavailable"):
        evaluate_live_watchlist_breakouts(
            live_store=cast(EphemeralLiveStore, _DeadPrimary()),
            targets=_TARGETS,
            fallback_quote_source=_port(_Fallback()),
        )


class _SilentPrimary:
    """eltdx behind an open circuit: every live request answers ``{}``, no error."""

    def get_batch_quotes(self, symbols: Sequence[str]) -> dict[str, LiveBatchQuote]:
        return {}

    def get_full_quotes(self, symbols: Sequence[str]) -> dict[str, LiveFullQuote]:
        return {}


def test_silent_primary_is_down_not_live_and_empty() -> None:
    fallback = _Fallback({"600519.SH": _quote(1420.0)})
    breakouts = evaluate_live_watchlist_breakouts(
        live_store=cast(EphemeralLiveStore, _SilentPrimary()),
        targets=_TARGETS,
        fallback_quote_source=_port(fallback),
    )
    assert [finding.last_price for finding in breakouts] == [1420.0]
    assert breakouts[0].degraded_source == "degraded_tencent_fallback"
    assert "no quote for any requested symbol" in (breakouts[0].degraded_reason or "")


@pytest.mark.parametrize("fallback", [None, _Fallback()])
def test_silent_primary_with_nothing_behind_it_counts_as_blind(
    fallback: _Fallback | None,
) -> None:
    with pytest.raises(IntradayQuotesUnavailableError, match="live quotes unavailable"):
        evaluate_live_watchlist_breakouts(
            live_store=cast(EphemeralLiveStore, _SilentPrimary()),
            targets=_TARGETS,
            fallback_quote_source=_port(fallback),
        )
    _quotes, freshness, degraded_reason = fetch_live_full_quotes(
        cast(EphemeralLiveStore, _SilentPrimary()), _port(fallback), ["600519.SH"]
    )
    assert freshness != "intraday_live_ephemeral"
    assert "no quote for any requested symbol" in (degraded_reason or "")


def test_symbols_the_fallback_could_not_quote_are_logged_when_nothing_triggers() -> (
    None
):
    from ditto_platform.foundation import logger

    # The fallback quotes only the first target and it does not trigger: the
    # log is the only trace that the second was never assessed.
    unquoted = WatchlistEntryTarget(
        instrument_id=2, ticker="000001.SZ", name="平安银行", entry_price=100.0
    )
    warnings: list[dict[str, object]] = []
    sink_id = logger.add(
        lambda msg: warnings.append(dict(msg.record["extra"])),
        level="WARNING",
    )
    try:
        breakouts = evaluate_live_watchlist_breakouts(
            live_store=cast(EphemeralLiveStore, _DeadPrimary()),
            targets=(*_TARGETS, unquoted),
            fallback_quote_source=_port(_Fallback({"600519.SH": _quote(1390.0)})),
        )
    finally:
        logger.remove(sink_id)
    assert breakouts == ()
    assert any(
        w.get("event") == "intraday_alerts_missing_quotes"
        and w.get("missing_count") == 1
        and w.get("missing_symbols") == "000001.SZ"
        for w in warnings
    )


def test_primary_quotes_need_no_fallback_and_carry_no_marker() -> None:
    fallback = _Fallback({"600519.SH": _quote(9.0)})
    breakouts = evaluate_live_watchlist_breakouts(
        live_store=cast(EphemeralLiveStore, _HealthyPrimary()),
        targets=_TARGETS,
        fallback_quote_source=_port(fallback),
    )
    assert [finding.last_price for finding in breakouts] == [1420.0]
    assert breakouts[0].degraded_source is None
    assert fallback.calls == 0


# --- quote-only 5-level quotes ---------------------------------------------


def test_full_quotes_fall_back_to_prices_without_depth() -> None:
    quotes, freshness, degraded = fetch_live_full_quotes(
        cast(EphemeralLiveStore, _DeadPrimary()),
        _port(_Fallback({"600519.SH": _quote(1495.0)})),
        ["600519.SH"],
    )

    assert freshness == "degraded_tencent_fallback"
    assert DEPTH_UNAVAILABLE in str(degraded)
    assert quotes is not None
    assert quotes["600519.SH"].last_price == pytest.approx(1495.0)
    assert quotes["600519.SH"].buy_levels == ()
    assert quotes["600519.SH"].sell_levels == ()


def test_full_quotes_report_both_sources_down() -> None:
    quotes, freshness, degraded = fetch_live_full_quotes(
        cast(EphemeralLiveStore, _DeadPrimary()),
        _port(_Fallback(error="qt.gtimg.cn timeout")),
        ["600519.SH"],
    )

    assert quotes is None
    assert freshness == "degraded_daily_fallback"
    assert "eltdx=circuit open" in str(degraded)
    assert "fallback=qt.gtimg.cn timeout" in str(degraded)


# --- pre-open check ---------------------------------------------------------


def _preopen_service(fallback: _Fallback | None) -> PreOpenCheckQueryService:
    return PreOpenCheckQueryService(
        live_store=cast(EphemeralLiveStore, _DeadPrimary()),
        reference_store=cast(ReferenceStore, _Store()),
        lake_query=cast(LakeQueryService, _NoLake()),
        fallback_quote_source=_port(fallback),
        cst_clock=lambda: datetime(2026, 12, 18, 9, 24, tzinfo=SHANGHAI),
    )


def _run_preopen(fallback: _Fallback | None) -> PreOpenCheckView:
    return _preopen_service(fallback).run_pre_open_check(
        as_of_date=TRADE_DATE,
        items=(PreOpenCheckItemInput(instrument_id=1, planned_order_cny=20000.0),),
    )


def test_preopen_check_uses_fallback_prices_and_never_calls_them_executable() -> None:
    view = _run_preopen(_Fallback({"600519.SH": _quote(1495.0)}))

    assert view.freshness_semantics == "degraded_tencent_fallback"
    assert view.short_circuited is False
    assert "full_quotes:" in str(view.degraded_reason)
    assert DEPTH_UNAVAILABLE in str(view.degraded_reason)
    (item,) = view.items
    assert item.last_price == pytest.approx(1495.0)
    assert item.assessment.verdict == "tight_liquidity"
    assert any(DEPTH_UNAVAILABLE in reason for reason in item.assessment.reasons)
    assert view.executable_count == 0
    assert view.tight_liquidity_count == 1


def test_preopen_check_still_detects_a_limit_lock_from_fallback_prices() -> None:
    view = _run_preopen(_Fallback({"600519.SH": _quote(1650.0)}))

    (item,) = view.items
    assert item.assessment.is_limit_up_blocked is True
    assert item.assessment.verdict == "halted_or_limit_blocked"
    assert view.blocked_count == 1


def test_preopen_check_without_any_live_price_is_not_executable() -> None:
    view = _run_preopen(None)

    assert view.freshness_semantics == "degraded_daily_fallback"
    assert view.degraded_reason is not None
    (item,) = view.items
    assert item.last_price is None
    assert item.assessment.verdict == "tight_liquidity"
    assert "Live quote unavailable; liquidity not assessed" in item.assessment.reasons
    assert view.executable_count == 0


# --- microstructure ---------------------------------------------------------


def test_microstructure_serves_fallback_prices_and_marks_missing_depth() -> None:
    dead = _DeadPrimary()
    service = IntradayMarketQueryService(
        bar_store=cast(Any, None),
        tick_store=cast(Any, None),
        live_store=cast(EphemeralLiveStore, dead),
        reference_store=cast(ReferenceStore, _Store()),
        lake_query=cast(LakeQueryService, _NoLake()),
        fallback_quote_source=_port(_Fallback({"600519.SH": _quote(1495.0)})),
        cst_clock=lambda: datetime(2026, 12, 18, 10, 0, tzinfo=SHANGHAI),
    )

    view = service.get_live_microstructure(instrument_ids=[1])

    assert view.freshness_semantics == "degraded_tencent_fallback"
    assert DEPTH_UNAVAILABLE in str(view.degraded_reason)
    (item,) = view.items
    assert item.last_price == pytest.approx(1495.0)
    assert item.buy_levels == ()
    assert item.sell_levels == ()
    assert item.spread_bps is None
    assert item.liquidity_warning is True
    assert any(DEPTH_UNAVAILABLE in reason for reason in item.warning_reasons)
    # Volume pacing and the auction are eltdx-only: not asked for once it is down.
    assert "auction" not in dead.calls
    assert "volume" not in dead.calls


# --- 09:24 pre-open alert evaluator ----------------------------------------


class _SignalStore:
    @staticmethod
    def list_by_date(day: date) -> tuple[EodSignalPackage, ...]:
        return (
            EodSignalPackage(
                package_id="pkg-1",
                strategy_id="strat-1",
                strategy_version=1,
                strategy_name="Momentum",
                signal_date=day,
                intended_trade_date=TRADE_DATE,
                spec_hash="hash-1",
                created_at=datetime(2026, 12, 17, 20, 20, tzinfo=SHANGHAI),
                items=(
                    EodSignalItem(
                        signal_id="sig-1",
                        instrument_id=1,
                        ticker="600519.SH",
                        name="贵州茅台",
                        direction="buy",
                        target_weight=0.1,
                        score=1.5,
                        rank=1,
                        reference_price=1500.0,
                    ),
                ),
            ),
        )


def _preopen_findings(
    fallback: _Fallback | None, dead: _DeadPrimary | None = None
) -> tuple[LivePreopenAnomalyFinding, ...]:
    return evaluate_live_preopen_anomalies(
        signal_store=cast(EodSignalStorePort, _SignalStore()),
        reference_store=cast(ReferenceStore, _Store()),
        lake_query=cast(LakeQueryService, _NoLake()),
        live_store=cast(EphemeralLiveStore, dead or _DeadPrimary()),
        trade_date=TRADE_DATE,
        fallback_quote_source=_port(fallback),
    )


def test_preopen_alert_flags_a_limit_lock_from_fallback_prices() -> None:
    dead = _DeadPrimary()
    findings = _preopen_findings(_Fallback({"600519.SH": _quote(1650.0)}), dead)

    assert len(findings) == 1
    assert findings[0].ticker == "600519.SH"
    assert findings[0].is_one_word_limit is True
    assert any(DEPTH_UNAVAILABLE in part for part in findings[0].reason.split("; "))
    # The finding is marked degraded, and the dead primary is not asked again.
    assert findings[0].degraded_source == "degraded_tencent_fallback"
    assert "circuit open" in (findings[0].degraded_reason or "")
    assert dead.calls == ["full"]


def test_preopen_alert_stays_quiet_when_fallback_prices_show_no_anomaly() -> None:
    assert _preopen_findings(_Fallback({"600519.SH": _quote(1505.0)})) == ()


@pytest.mark.parametrize("fallback", [None, _Fallback(error="qt.gtimg.cn timeout")])
def test_preopen_alert_raises_instead_of_assessing_blind(
    fallback: _Fallback | None,
) -> None:
    # An alert built without any price would pass on last night's flags as if
    # they had been checked against this morning's market.
    with pytest.raises(IntradayQuotesUnavailableError, match="live quotes unavailable"):
        _preopen_findings(fallback)
