"""Regression tests for local-219 adversarial correctness review findings."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import polars as pl
import pytest
from ditto_application.commands.paper_account import CreatePaperAccountHandler
from ditto_application.commands.paper_session import PaperSessionCommandHandler
from ditto_application.exceptions import AppError, AppErrorCategory
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.reconcile_paper_account import (
    ReconcilePaperAccount,
)
from ditto_apps.api.query_clock import (
    SHANGHAI_TZ,
    clock_daily_end_bound,
    clock_to_close_cutoff,
)
from ditto_apps.api.routes.account_ledger import get_manual_account_ledger
from ditto_apps.api.routes.capital import (
    _CapitalProfileQueryParams,
    get_capital_profile,
)
from ditto_apps.api.routes.market import (
    _IndicatorSeriesQueryParams,
    get_instrument_etf_nav,
    get_instrument_indicator_series,
)
from ditto_apps.api.routes.market_intraday import (
    get_instrument_intraday_volume_profile,
    post_market_live_microstructure,
)
from ditto_apps.api.routes.paper import (
    create_paper_account,
    create_paper_session,
    get_paper_account_history,
    operate_paper_order,
)
from ditto_apps.api.routes.risk_routes import get_portfolio_risk_overview
from ditto_apps.api.routes.signals_routes import get_today_signals
from ditto_apps.api.routes.strategy_portfolios import get_strategy_portfolio_analytics
from ditto_apps.errors import DateRangeError, UnprocessableEntityError
from ditto_apps.models.capital import PledgeProfileRow
from ditto_apps.models.intraday import LiveMicrostructureRequest
from ditto_apps.models.paper import (
    CreatePaperAccountRequest,
    CreatePaperSessionRequest,
    OperatePaperOrderRequest,
    PaperFillAssumptionRequest,
    PaperHistoryQueryParams,
    PaperInstrumentRulesRequest,
    PaperMarketSnapshotRequest,
)
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from pydantic import ValidationError


async def _inline(function: Any, /, *args: Any, **kwargs: Any) -> Any:
    return function(*args, **kwargs)


def _orig(func: Any) -> Any:
    return func.__dict__["__dishka_orig_func__"]


def test_live_microstructure_scales_auction_open_change_rate_to_decimal() -> None:
    """Correctness #1: open_change_rate scales to 0..1, matching change_rate."""
    now = datetime(2026, 5, 10, 9, 25, tzinfo=SHANGHAI_TZ)
    view = SimpleNamespace(
        as_of_date=None,
        clock_mode="live",
        freshness_semantics="intraday_live_ephemeral",
        market_session="PRE_OPEN",
        short_circuited=False,
        short_circuit_reason=None,
        degraded_reason=None,
        fetched_at=now,
        items=(
            SimpleNamespace(
                instrument_id=101,
                ticker="000001",
                name="PingAn",
                last_price=10.25,
                pre_close=10.0,
                change_rate=0.025,
                buy_levels=(),
                sell_levels=(),
                spread_bps=10.0,
                obi_5=0.1,
                bid_depth_5_cny=100_000.0,
                ask_depth_5_cny=100_000.0,
                same_side_depth_5_cny=100_000.0,
                order_to_depth_ratio=0.1,
                liquidity_warning=False,
                warning_reasons=(),
                volume_ratio=1.2,
                volume_comparison_points=(),
                auction_summary=SimpleNamespace(
                    trade_date=date(2026, 5, 10),
                    pre_close=10.0,
                    open_price=10.25,
                    open_volume_shares=100_000.0,
                    open_amount_cny=1_025_000.0,
                    open_change_rate=0.025,
                    scale_normalized=1.0,
                    frozen=False,
                ),
                fetched_at=now,
            ),
        ),
    )
    service = MagicMock()
    service.get_live_microstructure.return_value = view

    with patch(
        "ditto_apps.api.routes.market_intraday.asyncio.to_thread",
        side_effect=_inline,
    ):
        resp = asyncio.run(
            _orig(post_market_live_microstructure)(
                body=LiveMicrostructureRequest(instrument_ids=[101]),
                service=service,
            )
        )

    item = resp.data.items[0]
    assert item.change_rate == pytest.approx(0.025)
    assert item.auction_summary is not None
    assert item.auction_summary.open_change_rate == pytest.approx(0.025)


def test_pre_open_phase_clamps_as_of_date_and_strategy_portfolio_read_semantics() -> (
    None
):
    """Correctness #2: PRE_OPEN(D) uses D-1; None as_of_date -> latest_available."""
    assert clock_daily_end_bound(date(2026, 5, 10), "PRE_OPEN") == date(2026, 5, 9)
    assert clock_daily_end_bound(date(2026, 5, 10), "POST_CLOSE") == date(2026, 5, 10)

    # 1. Volume profile forwards effective D-1 under PRE_OPEN
    vp_svc = MagicMock()
    vp_svc.get_volume_profile.return_value = SimpleNamespace(
        instrument_id=101,
        ticker="000001",
        name="PingAn",
        trade_date=date(2026, 5, 9),
        freshness_semantics="intraday_cached_non_pit",
        source="eltdx",
        fetched_at=datetime(2026, 5, 10, 9, 0, tzinfo=SHANGHAI_TZ),
        degraded_reason=None,
        cache_hit=True,
        profile=SimpleNamespace(
            trade_date=date(2026, 5, 9),
            num_bins=32,
            total_volume=1000.0,
            total_amount=10_000.0,
            tick_vwap=10.0,
            vpoc_price=10.0,
            vah_price=10.1,
            val_price=9.9,
            value_area_pct=0.7,
            tick_count=100,
            bins=(),
        ),
    )
    with patch(
        "ditto_apps.api.routes.market_intraday.asyncio.to_thread",
        side_effect=_inline,
    ):
        asyncio.run(
            _orig(get_instrument_intraday_volume_profile)(
                instrument_id=101,
                trade_date=date(2026, 5, 9),
                service=vp_svc,
                as_of_date=date(2026, 5, 10),
                phase="PRE_OPEN",
            )
        )
    assert vp_svc.get_volume_profile.call_args.kwargs["as_of_date"] == date(2026, 5, 9)

    # Risk uses an explicit PRE_OPEN clock. The ledger cutoff stays in the service.
    risk_q = MagicMock()
    risk_q.get_overview.side_effect = ValueError("probe")
    with (
        patch(
            "ditto_apps.api.routes.risk_routes.asyncio.to_thread",
            side_effect=_inline,
        ),
        pytest.raises(ValueError, match="probe"),
    ):
        asyncio.run(
            _orig(get_portfolio_risk_overview)(
                as_of_date=date(2026, 5, 10),
                query=risk_q,
                phase="PRE_OPEN",
            )
        )
    assert risk_q.get_overview.call_args.kwargs["as_of_date"] == date(2026, 5, 10)
    assert risk_q.get_overview.call_args.kwargs["clock"].phase == "PRE_OPEN"

    sig_q = MagicMock()
    sig_q.get_today_signals.side_effect = ValueError("probe")
    with (
        patch(
            "ditto_apps.api.routes.signals_routes.asyncio.to_thread",
            side_effect=_inline,
        ),
        pytest.raises(ValueError, match="probe"),
    ):
        asyncio.run(
            _orig(get_today_signals)(
                signal_date=date(2026, 5, 10),
                query=sig_q,
                phase="PRE_OPEN",
            )
        )
    assert sig_q.get_today_signals.call_args.kwargs["signal_date"] == date(2026, 5, 9)

    # 3. Manual ledger forwards D-1 under PRE_OPEN
    ledger_q = MagicMock()
    ledger_q.get_for_display.side_effect = ValueError("probe")
    with (
        patch(
            "ditto_apps.api.routes.account_ledger.asyncio.to_thread",
            side_effect=_inline,
        ),
        pytest.raises(ValueError, match="probe"),
    ):
        asyncio.run(
            _orig(get_manual_account_ledger)(
                query=ledger_q,
                account_id="m1",
                as_of_date=date(2026, 5, 10),
                phase="PRE_OPEN",
            )
        )
    assert ledger_q.get_for_display.call_args.kwargs["as_of"] == "2026-05-09"

    assert ledger_q.get_for_display.call_args.kwargs["kind"] == "manual"
    assert ledger_q.get_for_display.call_args.kwargs["valuation_clock"] is None

    # 4. Strategy portfolio analytics: None -> latest_available; PRE_OPEN -> D-1
    sp_svc = MagicMock()
    sp_svc.get_analytics.return_value = {
        "portfolio_id": "sp-1",
        "name": "Demo",
        "weighting_mode": "fixed",
        "as_of_date": date(2026, 5, 9),
        "lookback_days": 60,
        "rolling_window": 20,
        "strategy_ids": (),
        "member_weights": {},
        "correlation_matrix": (),
        "rolling_correlations": (),
        "total_return": 0.0,
        "annual_return": 0.0,
        "annual_volatility": 0.0,
        "sharpe": 0.0,
        "max_drawdown": 0.0,
        "calmar": 0.0,
        "diversification_ratio": 1.0,
        "nav_series": (),
        "data_limitations": (),
    }
    with patch(
        "ditto_apps.api.routes.strategy_portfolios.asyncio.to_thread",
        side_effect=_inline,
    ):
        latest = asyncio.run(
            _orig(get_strategy_portfolio_analytics)(
                portfolio_id="sp-1",
                service=sp_svc,
                as_of_date=None,
            )
        )
        pit = asyncio.run(
            _orig(get_strategy_portfolio_analytics)(
                portfolio_id="sp-1",
                service=sp_svc,
                as_of_date=date(2026, 5, 10),
                phase="PRE_OPEN",
            )
        )
    assert latest.read_semantics == "latest_available"
    assert pit.read_semantics == "pit_asof"
    assert sp_svc.get_analytics.call_args.kwargs["as_of_date"] == date(2026, 5, 9)


def test_paper_order_accepts_1500_cst_post_close_and_rejects_145959(
    tmp_path: Path,
) -> None:
    """Correctness #3: POST_CLOSE order succeeds at 15:00 CST, fails at 14:59:59."""
    assert clock_to_close_cutoff(date(2026, 5, 10), "POST_CLOSE") == datetime(
        2026, 5, 10, 15, 0, tzinfo=SHANGHAI_TZ
    )
    db = str(tmp_path / "paper-cutoff.sqlite")
    journal = SqliteAccountEventJournal(db)
    store = SqlitePaperSessionStore(db)
    reconciler = ReconcilePaperAccount(store=store, account_journal=journal)
    close_dt = datetime(2026, 5, 10, 15, 0, tzinfo=SHANGHAI_TZ)
    pre_close_dt = datetime(2026, 5, 10, 14, 59, 59, tzinfo=SHANGHAI_TZ)
    session_handler = PaperSessionCommandHandler(
        store=store,
        account_journal=journal,
        clock=lambda: close_dt.astimezone(UTC),
        reconciler=reconciler,
    )
    account_handler = CreatePaperAccountHandler(
        journal=journal, clock=lambda: close_dt.astimezone(UTC)
    )
    operator = OperatePaperSession(store=store, account_journal=journal)

    def _order_body(exec_at: datetime, order_id: str) -> OperatePaperOrderRequest:
        return OperatePaperOrderRequest(
            order_id=order_id,
            instrument_id=600519,
            side="buy",
            order_type="market",
            quantity=100,
            trade_date=date(2026, 5, 10),
            settlement_date=date(2026, 5, 11),
            decision_at=exec_at,
            execution_at=exec_at,
            market=PaperMarketSnapshotRequest(
                dataset_id="stock_daily",
                source="operator-snapshot",
                source_snapshot_id="snap-1",
                observed_at=exec_at,
                as_of_date=date(2026, 5, 10),
                phase="POST_CLOSE",
                open=10.0,
                high=10.1,
                low=9.9,
                close=10.0,
                prev_close=9.9,
                volume=1_000_000,
                amount=10_000_000,
                limit_up=10.89,
                limit_down=8.91,
            ),
            rules=PaperInstrumentRulesRequest(
                asset_class="stock",
                exchange="XSHG",
                tick_size=0.01,
                lot_size=100,
                board_segment="main",
                settlement_cycle=1,
                commission_rate=0.0003,
                min_commission=5,
                stamp_duty_rate=0.0005,
                transfer_fee_rate=0.00001,
            ),
            assumption=PaperFillAssumptionRequest(
                assumption_id="paper-default-v1",
                version=1,
                reference_price_field="close",
                slippage_bps=1,
            ),
        )

    try:
        with patch(
            "ditto_apps.api.routes.paper.asyncio.to_thread", side_effect=_inline
        ):
            asyncio.run(
                _orig(create_paper_account)(
                    body=CreatePaperAccountRequest(
                        account_id="p-close",
                        name="Close Test",
                        opened_at=close_dt,
                        trade_date=date(2026, 5, 10),
                        initial_cash=Decimal("100000"),
                    ),
                    handler=account_handler,
                    idempotency_key="p-close-acct",
                )
            )
            asyncio.run(
                _orig(create_paper_session)(
                    body=CreatePaperSessionRequest(
                        session_id="p-close-sess",
                        account_id="p-close",
                        strategy_id="s1",
                        trade_date=date(2026, 5, 10),
                        start_immediately=True,
                    ),
                    handler=session_handler,
                    idempotency_key="p-close-sess",
                )
            )
            ok = asyncio.run(
                _orig(operate_paper_order)(
                    session_id="p-close-sess",
                    body=_order_body(close_dt, "ord-1500"),
                    process=operator,
                    idempotency_key="idem-1500",
                )
            )
            assert ok.data.status == "created"
            with pytest.raises(AppError, match="publication_cutoff") as cutoff_err:
                asyncio.run(
                    _orig(operate_paper_order)(
                        session_id="p-close-sess",
                        body=_order_body(pre_close_dt, "ord-1459"),
                        process=operator,
                        idempotency_key="idem-1459",
                    )
                )
            assert cutoff_err.value.category is AppErrorCategory.VALIDATION
    finally:
        store.close()
        journal.close()


def test_capital_profile_rejects_over_366_days_and_pre_open_inverted_window() -> None:
    """Correctness #4: >366d window -> 422; PRE_OPEN effective_end < start -> 400."""
    with pytest.raises(UnprocessableEntityError):
        asyncio.run(
            _orig(get_capital_profile)(
                instrument_id=1,
                params=_CapitalProfileQueryParams(
                    start_date=date(2025, 1, 1),
                    end_date=date(2026, 6, 1),
                ),
                profile_facade=MagicMock(),
                coverage_facade=MagicMock(),
                metadata_facade=MagicMock(),
            )
        )
    with pytest.raises(DateRangeError):
        asyncio.run(
            _orig(get_capital_profile)(
                instrument_id=1,
                params=_CapitalProfileQueryParams(
                    start_date=date(2026, 5, 10),
                    end_date=date(2026, 5, 15),
                    as_of_date=date(2026, 5, 10),
                    phase="PRE_OPEN",
                ),
                profile_facade=MagicMock(),
                coverage_facade=MagicMock(),
                metadata_facade=MagicMock(),
            )
        )


def test_paper_history_honors_pre_open_phase_when_as_of_date_omitted() -> None:
    """Correctness #5: phase=PRE_OPEN without as_of_date still sets 09:00 cutoff."""
    query = MagicMock()
    query.resolve_and_history.side_effect = ValueError("probe")
    with (
        patch("ditto_apps.api.routes.paper.asyncio.to_thread", side_effect=_inline),
        pytest.raises(ValueError, match="probe"),
    ):
        asyncio.run(
            _orig(get_paper_account_history)(
                account_id="p1",
                params=PaperHistoryQueryParams(
                    start_date=date(2026, 5, 1),
                    end_date=date(2026, 5, 10),
                    phase="PRE_OPEN",
                ),
                query=query,
            )
        )
    req = query.resolve_and_history.call_args.args[0]
    assert req.knowledge_cutoff == datetime(2026, 5, 10, 9, 0, tzinfo=SHANGHAI_TZ)


def test_indicator_series_and_etf_nav_validate_dates_and_avoid_unsolicited_ma() -> None:
    """Correctness #6: start > end -> 422; indicators=[macd] does not inject MA."""
    facade = MagicMock()
    facade.indicator_series.return_value = pl.DataFrame()
    with pytest.raises(UnprocessableEntityError):
        asyncio.run(
            _orig(get_instrument_indicator_series)(
                instrument_id=1,
                params=_IndicatorSeriesQueryParams(
                    start_date=date(2026, 6, 1),
                    end_date=date(2026, 5, 1),
                ),
                facade=facade,
            )
        )
    with pytest.raises(UnprocessableEntityError):
        asyncio.run(
            _orig(get_instrument_etf_nav)(
                instrument_id=1,
                facade=facade,
                start_date=date(2026, 6, 1),
                end_date=date(2026, 5, 1),
            )
        )
    with patch("ditto_apps.api.routes.market.asyncio.to_thread", side_effect=_inline):
        asyncio.run(
            _orig(get_instrument_indicator_series)(
                instrument_id=1,
                params=_IndicatorSeriesQueryParams(indicators=["macd"]),
                facade=facade,
            )
        )
    assert facade.indicator_series.call_args.kwargs["ma_windows"] == []


def test_pledge_profile_row_enforces_zero_to_one_decimal_rate() -> None:
    """Correctness #7: PledgeProfileRow rejects unscaled 0..100 values."""
    now = datetime(2026, 5, 10, 15, 0, tzinfo=SHANGHAI_TZ)
    ok = PledgeProfileRow(
        report_date=date(2026, 5, 8),
        pledge_ratio=0.25,
        observed_at=now,
        available_at=now,
        source_snapshot_id="s1",
        data_version_id="v1",
    )
    assert ok.pledge_ratio == pytest.approx(0.25)
    with pytest.raises(ValidationError):
        PledgeProfileRow(
            report_date=date(2026, 5, 8),
            pledge_ratio=25.0,
            observed_at=now,
            available_at=now,
            source_snapshot_id="s1",
            data_version_id="v1",
        )
