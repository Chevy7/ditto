"""Stream 3 coverage tests for TodaySummaryQueryService and MarketsQueryFacade."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.markets import (
    IndustryHeatmapConstituentView,
    MarketsQueryFacade,
    _compute_weighted_pct,
)
from ditto_application.queries.today_summary import (
    TodayStrategyDeps,
    TodaySummaryQueryService,
)
from ditto_data.catalog.lake_catalog_store import DQAnomalyInput
from ditto_features.market_context.etf_rotation import (
    compute_annualized_vol_20d as _compute_annualized_vol_20d,
)
from ditto_features.market_context.etf_rotation import (
    compute_log_ols_slope_r2 as _compute_log_ols_slope_r2,
)
from ditto_features.market_context.etf_rotation import (
    compute_trailing_return as _compute_trailing_return,
)
from ditto_features.market_context.etf_rotation import (
    compute_ytd_return as _compute_ytd_return,
)
from ditto_features.market_context.macro_quadrants import (
    align_series_backward as _align_series_backward,
)
from ditto_features.market_context.macro_quadrants import (
    cn_yield_points as _cn_yield_points,
)
from ditto_features.market_context.macro_quadrants import (
    fred_normalized_billions_points as _fred_normalized_billions_points,
)
from ditto_features.market_context.macro_quadrants import (
    fred_normalized_yield_points as _fred_normalized_yield_points,
)
from ditto_features.market_context.macro_quadrants import (
    pick_first_matching_symbol as _pick_first_matching_symbol,
)
from ditto_kernel.etf_taxonomy import (
    resolve_etf_asset_class_group as _normalize_etf_asset_group,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.models import (
    ArtifactKind,
    StrategyArtifactRecord,
)
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import StrategySpecStorePort
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
    write_index_bars,
)


class _StubAccountJournal:
    """Minimal AccountEventJournalPort for TodaySummaryQueryService tests."""

    def __init__(self) -> None:
        self._accounts: dict[str, AccountDefinition] = {}
        self._events: dict[str, list[AccountEvent]] = {}

    def create_account(self, account: AccountDefinition) -> AccountDefinition:
        self._accounts[account.account_id] = account
        self._events.setdefault(account.account_id, [])
        return account

    def get_account(self, account_id: str) -> AccountDefinition | None:
        return self._accounts.get(account_id)

    def list_accounts(self) -> tuple[AccountDefinition, ...]:
        return tuple(self._accounts[k] for k in sorted(self._accounts))

    def append(self, event: AccountEvent) -> AccountEvent:
        self._events.setdefault(event.account_id, []).append(event)
        return event

    def append_manual_if_revision(
        self, events: tuple[AccountEvent, ...], *, expected_ledger_hash: str
    ) -> None:
        raise AssertionError("read-only journal cannot post manual events")

    def append_if_revision(
        self, event: AccountEvent, *, expected_ledger_hash: str
    ) -> AccountEvent:
        del expected_ledger_hash
        return self.append(event)

    def get_event(self, account_id: str, event_id: str) -> AccountEvent | None:
        return next(
            (ev for ev in self._events.get(account_id, ()) if ev.event_id == event_id),
            None,
        )

    def find_by_idempotency_key(
        self, account_id: str, idempotency_key: str
    ) -> AccountEvent | None:
        return next(
            (
                ev
                for ev in self._events.get(account_id, ())
                if ev.idempotency_key == idempotency_key
            ),
            None,
        )

    def list_events(self, account_id: str) -> tuple[AccountEvent, ...]:
        return tuple(self._events.get(account_id, ()))


class _StubRunStore:
    def __init__(self, runs: Sequence[StrategyRunRecord]) -> None:
        self._runs = list(runs)

    def list_runs(
        self,
        *,
        strategy_id: str | None = None,
        status: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[StrategyRunRecord]:
        del strategy_id, status, start_date, end_date, offset
        return self._runs[:limit] if limit is not None else list(self._runs)


class _StubStrategySpecStore:
    def __init__(self, specs: dict[str, StrategySpec]) -> None:
        self._specs = specs

    def get(
        self, strategy_id: str, *, version: int | None = None
    ) -> StrategySpec | None:
        del version
        return self._specs.get(strategy_id)

    def list_active(self) -> tuple[StrategySpec, ...]:
        return ()


def _make_cash_account(account_id: str = "manual-1") -> AccountDefinition:
    return AccountDefinition(
        account_id=account_id,
        kind=AccountKind.MANUAL,
        name="手工账户",
        currency="CNY",
        opened_at=datetime(2026, 1, 2, tzinfo=UTC),
    )


def _make_event(
    account: AccountDefinition,
    event_id: str,
    event_type: AccountEventType,
    trade_date: str,
    *,
    instrument_id: InstrumentId | None = None,
    quantity: Decimal = Decimal("0"),
    price: Decimal = Decimal("0"),
    gross_amount: Decimal = Decimal("0"),
    net_cash: Decimal = Decimal("0"),
) -> AccountEvent:
    return create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_id=event_id,
            event_type=event_type,
            trade_date=trade_date,
            settlement_date=trade_date,
            recorded_at=datetime(2026, 6, 2, 16, 0, tzinfo=UTC),
            idempotency_key=f"idem-{event_id}",
            actor="user",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=instrument_id,
            quantity=quantity,
            price=price,
            gross_amount=gross_amount,
            net_cash=net_cash,
        ),
    )


# ---------------------------------------------------------------------------
# TodaySummaryQueryService
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_today_breadth_fallback_limits_suspended_and_core_indices(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="today_breadth")
    d2 = date(2026, 6, 2)
    seed_weekday_calendar(fx.reference_store, date(2026, 6, 1), date(2026, 6, 5))

    # Empty lake with clock=None fails closed to data_available=False
    empty_svc = TodaySummaryQueryService(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
    )
    empty_view = empty_svc.get_summary()
    assert empty_view.clock is None
    assert empty_view.data_available is False

    # No smart_limit_list -> triggers _count_equity_limits_fallback
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [
                    1_000_001,
                    1_000_002,
                    1_000_003,
                    1_000_004,
                    1_000_005,
                ],
                "trade_date": [d2] * 5,
                "close": [11.0, 9.0, 10.0, 10.0, 10.0],
                "pre_close": [10.0, 10.0, 10.0, 0.0, 10.0],
                "amount": [5e8, None, 1e8, 1e7, 0.0],
                "up_limit": [11.0, 11.0, 11.0, 11.0, 11.0],
                "down_limit": [9.0, 9.0, 9.0, 9.0, 9.0],
                "is_suspended": [False, False, False, False, True],
                "is_limit_up": [True, False, False, False, False],
                "is_limit_down": [False, True, False, False, False],
            }
        ),
    )
    # 2 core indices: one with pct_change=None (computed), one explicit pct_change
    seed_instruments(
        fx.reference_store,
        [300001, 300002],
        asset_class="index",
        ts_codes={300001: "000300.SH", 300002: "000905.SH"},
    )
    write_index_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [300001, 300002],
                "trade_date": [d2, d2],
                "close": [3570.0, 5252.0],
                "pre_close": [3500.0, 5200.0],
                "change_rate": [None, 0.01],
            },
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "close": pl.Float64,
                "pre_close": pl.Float64,
                "change_rate": pl.Float64,
            },
        ),
    )

    summary = empty_svc.get_summary(clock=QueryClock.post_close(d2))
    b = summary.market_breadth
    assert (b.up_count, b.down_count, b.flat_count, b.suspended_count) == (1, 1, 1, 1)
    assert (b.limit_up_count, b.limit_down_count) == (1, 1)
    assert len(b.core_indices) == 2
    assert b.core_indices[0].pct_change == pytest.approx(0.02)

    # Non-core index only + empty equity_daily -> empty core_indices & trade_date=None
    fx2 = build_lake_fixture(tmp_path, name="today_non_core")
    seed_weekday_calendar(fx2.reference_store, date(2026, 6, 1), date(2026, 6, 5))
    seed_instruments(
        fx2.reference_store,
        [300016],
        asset_class="index",
        ts_codes={300016: "000016.SH"},
    )
    write_index_bars(
        fx2.writer,
        pl.DataFrame(
            {"instrument_id": [300016], "trade_date": [d2], "close": [2500.0]}
        ),
    )
    svc2 = TodaySummaryQueryService(
        lake_query=fx2.lake_query,
        reference_store=fx2.reference_store,
        catalog_store=fx2.catalog_store,
    )
    s2 = svc2.get_summary(clock=QueryClock.post_close(d2))
    assert s2.market_breadth.trade_date is None
    assert s2.market_breadth.core_indices == ()


@pytest.mark.unit
def test_today_account_pnl_edge_paths_and_carry_forward(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="today_acct_edges")
    d_old, d1, d2 = date(2025, 11, 3), date(2026, 6, 1), date(2026, 6, 2)

    empty_journal = _StubAccountJournal()
    svc_empty = TodaySummaryQueryService(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        account_journal=empty_journal,
    )
    assert svc_empty.get_summary(clock=QueryClock.post_close(d2)).account_pnl is None
    with pytest.raises(AppQueryError, match="account not found"):
        svc_empty.get_summary(clock=QueryClock.post_close(d2), account_id="missing")

    journal = _StubAccountJournal()
    acct = _make_cash_account()
    journal.create_account(acct)
    journal.append(
        _make_event(
            acct,
            "c1",
            AccountEventType.OPENING_CASH,
            "2026-06-01",
            gross_amount=Decimal("5000"),
            net_cash=Decimal("5000"),
        )
    )
    svc = TodaySummaryQueryService(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        account_journal=journal,
    )
    assert svc.get_summary(clock=QueryClock.pre_open(d2)).account_pnl is None

    # POST_CLOSE without calendar -> prev_as_of=None + empty instrument_ids branch
    pnl_cash = svc.get_summary(
        clock=QueryClock.post_close(d2), account_id=acct.account_id
    ).account_pnl
    assert pnl_cash is not None
    assert pnl_cash.prev_as_of is None
    assert pnl_cash.curr_equity == Decimal("5000")

    seed_weekday_calendar(fx.reference_store, date(2025, 11, 1), date(2026, 6, 5))
    pnl_pre = svc.get_summary(clock=QueryClock.pre_open(d2)).account_pnl
    assert pnl_pre is not None
    assert pnl_pre.as_of == "2026-06-01"

    # 1_000_001 bar >90d ago (fallback query); 1_000_002 bar only on d2 (no prev price)
    journal.append(
        _make_event(
            acct,
            "p1",
            AccountEventType.OPENING_POSITION,
            "2025-11-03",
            instrument_id=InstrumentId(1_000_001),
            quantity=Decimal("100"),
            price=Decimal("10.00"),
            gross_amount=Decimal("1000"),
        )
    )
    journal.append(
        _make_event(
            acct,
            "p2",
            AccountEventType.OPENING_POSITION,
            "2026-06-02",
            instrument_id=InstrumentId(1_000_002),
            quantity=Decimal("10"),
            price=Decimal("20.00"),
            gross_amount=Decimal("200"),
        )
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_002],
                "trade_date": [d_old, d2],
                "close": [12.0, 20.0],
            }
        ),
    )
    pnl_full = svc.get_summary(clock=QueryClock.post_close(d2)).account_pnl
    assert pnl_full is not None
    # local-240 R01 / D01: >90d old quote must NOT carry forward onto open days.
    assert pnl_full.valuation_complete is False
    assert pnl_full.reconciles is False
    assert pnl_full.missing_price_instruments == (1_000_001,)
    by_id = {c.instrument_id: c for c in pnl_full.contributions}
    assert by_id[1_000_002].prev_price is None

    # Also test recent-window hit (no fallback) and _ingest_close_frame invalid rows
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_002],
                "trade_date": [d1, d1],
                "close": [12.0, 19.0],
            }
        ),
    )
    assert svc.get_summary(clock=QueryClock.post_close(d2)).account_pnl is not None

    from ditto_application.queries.published_valuation import (
        CloseQuoteRow,
        _ingest_quote_frame,
    )

    closes: dict[int, dict[date, CloseQuoteRow]] = {}
    _ingest_quote_frame(
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_001],
                "trade_date": [None, d1],
                "close": [10.0, -1.0],
            },
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "close": pl.Float64,
            },
        ),
        closes,
    )
    assert closes == {}


@pytest.mark.unit
def test_today_macro_and_watchlist_minefields_and_alerts(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="today_macro_wl")
    d1, d2 = date(2026, 6, 1), date(2026, 6, 2)
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 25), date(2026, 6, 10))
    seed_instruments(
        fx.reference_store, [1_000_001, 1_000_002, 1_000_003, 1_000_004, 1_000_005]
    )
    seed_instruments(
        fx.reference_store,
        [300002],
        asset_class="index",
        ts_codes={300002: "000905.SH"},
    )

    # Non-matching indicator & index codes first
    fx.writer.write_partition(
        "macro_cn_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["CN_CPI"],
                "obs_date": [d2],
                "period_end_date": [d2],
                "available_date": [d2],
                "value": [1.5],
                "frequency": ["monthly"],
            }
        ),
    )
    fx.writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300002],
                "trade_date": [d2],
                "available_date": [date(2026, 6, 3)],
                "total_market_cap": [1e13],
                "float_market_cap": [5e12],
                "pe": [20.0],
                "pe_ttm": [20.0],
                "pb": [1.5],
                "turnover_rate": [0.02],
            }
        ),
        partition_key="2026",
    )

    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_002, 1_000_004, 1_000_005],
                "trade_date": [d1, d2, d2, d2],
                "close": [10.0, 9.0, 10.0, 11.0],
                "pre_close": [10.0, 10.0, 10.0, 10.0],
                "up_limit": [11.0, 11.0, 11.0, 11.0],
                "down_limit": [9.0, 9.0, 9.0, 9.0],
                "is_suspended": [False, False, True, False],
                "adj_status": ["OK", "OK", "SUSPECT_JUMP", "OK"],
            }
        ),
    )
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_002],
                "trade_date": [d2, d1],
                "close": [8.5, 10.0],
                "pre_close": [10.0, 10.0],
            }
        ),
    )
    fx.writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_002],
                "ann_date": [d1, d1],
                "available_date": [d2, d2],
                "event_key": ["u-1", "u-2"],
                "is_cancelled": [False, True],
                "superseded_date": [date.max, date.max],
                "unlock_date": [date(2026, 6, 15)] * 2,
                "unlock_shares": [1e6, 2e6],
                "unlock_share_ratio": [0.05, 0.1],
                "holder_name": ["股东A", "股东B"],
                "share_type": ["定增解禁"] * 2,
            }
        ),
    )
    fx.writer.write_partition(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_003],
                "ann_date": [d1, d1],
                "available_date": [d2, d2],
                "event_key": ["it-1", "it-2"],
                "event_stage": ["actual", "actual"],
                "is_cancelled": [False, False],
                "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
                "holder_name": ["增持股东", "减持股东"],
                "holder_type": ["P", "P"],
                "trade_direction": ["increase", "decrease"],
                "change_shares": [1000.0, 2000.0],
                "change_ratio": [0.01, 0.02],
                "post_trade_shares": [5000.0, 3000.0],
                "post_trade_holding_ratio": [0.05, 0.03],
                "avg_price": [10.0, 10.0],
                "begin_date": [d1, d1],
                "close_date": [d1, d1],
            }
        ),
    )
    fx.catalog_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bar_daily",
            trade_date=d2,
            instrument_id=1_000_004,
            severity="L2_QUARANTINE_ROW",
            rule_code="ADJ_JUMP",
            reason="jump",
            disposition="open",
        )
    )

    svc = TodaySummaryQueryService(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
    )
    summary = svc.get_summary(
        clock=QueryClock.post_close(d2),
        watchlist_ids=[1_000_001, 1_000_002, 1_000_003, 1_000_004, 1_000_005],
    )
    assert summary.macro_pulse.cn_10y_yield is None
    assert summary.macro_pulse.csi300_pe_ttm is None

    alerts = {a.instrument_id: a for a in summary.watchlist_alerts}
    assert "SHARE_UNLOCK" in alerts[1_000_001].alert_flags
    assert "LARGE_MOVE_DOWN" in alerts[1_000_001].alert_flags
    assert "INSIDER_REDUCTION" not in alerts[1_000_001].alert_flags
    assert "SHARE_UNLOCK" not in alerts[1_000_002].alert_flags
    assert "LIMIT_DOWN" in alerts[1_000_002].alert_flags
    assert alerts[1_000_003].alert_flags == ("NO_QUOTE", "INSIDER_REDUCTION")
    assert {"SUSPENDED", "ADJ_QUARANTINED", "DQ_ANOMALY"}.issubset(
        alerts[1_000_004].alert_flags
    )
    assert "LIMIT_UP" in alerts[1_000_005].alert_flags


@pytest.mark.unit
def test_today_macro_pulse_full_and_nan_yield(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="today_macro_full")
    d1, d2 = date(2026, 6, 1), date(2026, 6, 2)
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 25), date(2026, 6, 10))
    seed_instruments(fx.reference_store, [1_000_001])
    fx.reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                300001, "000300.SH", "000300", "沪深300", "index", "SSE"
            ),
            InstrumentMasterRow(
                400001, "CN_BOND_YIELD_10Y", "CN_BOND_YIELD_10Y", "CN10Y", "rate", "CGB"
            ),
            InstrumentMasterRow(400002, "DGS10", "DGS10", "US10Y", "rate", "FRED"),
        ]
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1_000_001],
                "trade_date": [d2],
                "close": [11.0],
                "pre_close": [10.0],
            }
        ),
    )
    fx.writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [400001],
                "trade_date": [d2],
                "yield_rate": [0.02],
            }
        ),
    )
    fx.writer.write_partition(
        "rate_us_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [400002],
                "trade_date": [d1],
                "available_date": [d2],
                "yield_rate": [0.0425],
            }
        ),
    )
    fx.writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": [
                    "US_FED_BALANCE_SHEET",
                    "US_TREASURY_TGA",
                    "US_FED_ON_RRP",
                ],
                "series_id": ["WALCL", "WTREGEN", "RRPONTSYD"],
                "obs_date": [d1] * 3,
                "available_date": [d2] * 3,
                "realtime_start": [d1] * 3,
                "value": [7_200_000.0, 700_000.0, 300.0],
                "is_pit_revised": [False] * 3,
                "frequency": ["weekly", "weekly", "daily"],
                "unit": ["百万美元", "百万美元", "十亿美元"],
            }
        ),
    )
    fx.writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001],
                "trade_date": [d1],
                "available_date": [d2],
                "total_market_cap": [5e13],
                "float_market_cap": [3e13],
                "pe": [12.0],
                "pe_ttm": [12.5],
                "pb": [1.3],
                "turnover_rate": [0.01],
            }
        ),
        partition_key="2026",
    )
    svc = TodaySummaryQueryService(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
    )
    s = svc.get_summary(clock=QueryClock.post_close(d2), watchlist_ids=[1_000_001])
    assert s.macro_pulse.fed_net_liquidity_bn_usd == pytest.approx(6200.0)
    # The only rate follows the valuation date. Keep both visible without backdating it.
    assert s.macro_pulse.cn_10y_date == d2
    assert s.macro_pulse.cn_10y_yield == pytest.approx(0.02)
    assert s.macro_pulse.csi300_valuation_date == d1
    assert s.macro_pulse.csi300_pe_ttm == pytest.approx(12.5)
    assert s.macro_pulse.csi300_erp is None
    assert s.macro_pulse.erp_yield_date is None
    assert "LARGE_MOVE_UP" in s.watchlist_alerts[0].alert_flags

    # A non-finite rate cannot support either reading.
    fx.writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [400001],
                "trade_date": [d2],
                "yield_rate": [float("nan")],
            }
        ),
    )
    assert (
        svc.get_summary(clock=QueryClock.post_close(d2)).macro_pulse.cn_10y_yield
        is None
    )


@pytest.mark.unit
def test_today_active_strategy_signals_config_fallbacks_and_dedup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = build_lake_fixture(tmp_path, name="today_signals")
    d2 = date(2026, 6, 2)
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 25), date(2026, 6, 10))

    ineligible = [
        StrategyRunRecord(
            run_id="r-bt", strategy_id="s0", mode="backtest", status="completed"
        )
    ]
    svc_none = TodaySummaryQueryService(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        strategy_deps=TodayStrategyDeps(
            strategy_run_store=_StubRunStore(ineligible),
        ),
    )
    assert (
        svc_none.get_summary(clock=QueryClock.post_close(d2)).active_strategy_signals
        == ()
    )

    runs = [
        StrategyRunRecord(
            run_id="r-new",
            strategy_id="s-dedup",
            mode="paper",
            status="completed",
            config_json='{"signal_date": "2026-06-02"}',
        ),
        StrategyRunRecord(
            run_id="r-old",
            strategy_id="s-dedup",
            mode="paper",
            status="completed",
            config_json='{"trade_date": "2026-06-01"}',
        ),
        StrategyRunRecord(
            run_id="r-badjson",
            strategy_id="s-fallback",
            mode="signal",
            status="completed",
            config_json="{invalid-json",
            completed_at="2026-06-01T15:30:00Z",
        ),
        StrategyRunRecord(
            run_id="r-bad-date",
            strategy_id="s-skip",
            mode="live",
            status="running",
            config_json="[1, 2]",
            started_at="not-a-date",
        ),
        StrategyRunRecord(
            run_id="r-empty",
            strategy_id="s-empty",
            mode="recommendation",
            status="completed",
            completed_at="   ",
        ),
    ]
    svc_no_art = TodaySummaryQueryService(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        strategy_deps=TodayStrategyDeps(
            strategy_run_store=_StubRunStore(runs),
        ),
    )
    sigs = svc_no_art.get_summary(
        clock=QueryClock.post_close(d2)
    ).active_strategy_signals
    assert [
        (s.strategy_id, s.strategy_name, s.run_id, s.signal_date) for s in sigs
    ] == [
        ("s-dedup", "s-dedup", "r-new", "2026-06-02"),
        ("s-fallback", "s-fallback", "r-badjson", "2026-06-01"),
    ]
    # PRE_OPEN(d2) hides d2 run (r-new) while keeping d1 runs (r-old, r-badjson)
    pre_sigs = svc_no_art.get_summary(
        clock=QueryClock.pre_open(d2)
    ).active_strategy_signals
    assert [s.run_id for s in pre_sigs] == ["r-old", "r-badjson"]

    # Artifact metadata with valid mapping positions + non-mapping positions + catalog
    mock_artifacts = MagicMock(spec=StrategyArtifactService)
    mock_artifacts.list_for_runs.return_value = [
        StrategyArtifactRecord(
            artifact_id="a1",
            strategy_id="s-dedup",
            run_id="r-new",
            artifact_type=ArtifactKind.SIGNAL_SNAPSHOT,
            file_path="p.json",
            metadata={
                "trade_date": "2026-06-02",
                "positions": {"100001": 0.5, "100002": 0.0},
            },
        ),
        StrategyArtifactRecord(
            artifact_id="a2",
            strategy_id="s-fallback",
            run_id="r-badjson",
            artifact_type=ArtifactKind.SIGNAL_SNAPSHOT,
            file_path="p2.json",
            metadata={"trade_date": "2026-06-01", "positions": ["bad"]},
        ),
    ]
    from typing import cast

    ts_now = datetime(2026, 6, 1, tzinfo=UTC)
    strategy_store = _StubStrategySpecStore(
        {
            "s-dedup": StrategySpec(
                strategy_id="s-dedup",
                version=1,
                name="动量策略",
                universe=UniverseMaskBlock(),
                alpha=AlphaRankingBlock(
                    factors=(AlphaFactorTerm(name="mom", expression="close"),)
                ),
                created_at=ts_now,
                updated_at=ts_now,
            )
        }
    )
    svc_with_art = TodaySummaryQueryService(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        strategy_deps=TodayStrategyDeps(
            strategy_run_store=_StubRunStore([runs[0], runs[2]]),
            strategy_artifacts=mock_artifacts,
            strategy_store=cast(StrategySpecStorePort, strategy_store),
        ),
    )
    art_sigs = svc_with_art.get_summary(
        clock=QueryClock.post_close(d2)
    ).active_strategy_signals
    assert [(s.strategy_name, s.target_count) for s in art_sigs] == [
        ("动量策略", 1),
        ("s-fallback", 0),
    ]


# ---------------------------------------------------------------------------
# MarketsQueryFacade — Pure Helpers
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_markets_v2_pure_stat_alignment_and_classification_helpers() -> None:
    d1, d2 = date(2025, 1, 2), date(2026, 6, 2)

    df_old = pl.DataFrame({"obs_date": [d1], "v": [1.0]})
    assert _align_series_backward({"v": df_old}, start_date=d2).is_empty()

    sym_df = pl.DataFrame(
        {
            "symbol": ["OTHER", "USDCNY"],
            "trade_date": [d2, d2],
            "close": [1.0, float("nan")],
        }
    )
    assert _pick_first_matching_symbol(
        sym_df,
        code_col="symbol",
        date_col="trade_date",
        value_col="close",
        candidates=("NOPE", "USDCNY"),
    ) == (None, [])

    fred_mix = pl.DataFrame(
        {
            "series_id": ["DGS10", "DGS10", "WALCL", "WALCL"],
            "indicator_code": [
                "US_BOND_YIELD_10Y",
                "US_BOND_YIELD_10Y",
                "US_FED_BALANCE_SHEET",
                "US_FED_BALANCE_SHEET",
            ],
            "obs_date": [d1, d2, d1, d2],
            "realtime_start": [d1, d2, d1, d2],
            "value": [float("nan"), 4.2, float("nan"), 7_000_000.0],
            "unit": ["%", "%", "millions", "millions"],
        }
    )
    assert _fred_normalized_yield_points(
        fred_mix, series_id="DGS10", indicator_codes=("US_BOND_YIELD_10Y",)
    ) == [(d2, pytest.approx(0.042))]
    assert _fred_normalized_billions_points(
        fred_mix, series_id="WALCL", indicator_codes=("US_FED_BALANCE_SHEET",)
    ) == [(d2, pytest.approx(7000.0))]

    cn_nan = pl.DataFrame(
        {
            "indicator_code": ["CN_BOND_YIELD_10Y"],
            "obs_date": [d2],
            "value": [float("nan")],
        }
    )
    assert _cn_yield_points(cn_nan) == []

    # Momentum / volatility / trailing / YTD
    growth = [math.exp(0.01 * i) for i in range(25)]
    assert _compute_log_ols_slope_r2([1.0] * 19 + [0.0]) is None
    assert _compute_log_ols_slope_r2([10.0] * 20) == pytest.approx(0.0)
    assert _compute_log_ols_slope_r2(growth) == pytest.approx(0.01, rel=1e-6)
    assert _compute_annualized_vol_20d([1.0] * 20 + [0.0]) is None
    assert _compute_annualized_vol_20d(growth) == pytest.approx(0.0, abs=1e-12)
    assert _compute_trailing_return([0.0, 1.0, 2.0], 2) is None
    assert _compute_trailing_return([1.0, 1.5, 2.0], 2) == pytest.approx(1.0)
    assert _compute_ytd_return([(d2, 0.0)]) is None
    assert _compute_ytd_return([(d2, 10.0)]) is None
    assert _compute_ytd_return([(d1, 10.0), (d2, 12.0)]) == pytest.approx(0.2)

    assert (
        _normalize_etf_asset_group(None, ticker="518880.SH", name="黄金ETF")
        == "gold_commodity"
    )
    assert (
        _normalize_etf_asset_group("mystery", ticker="511010.SH", name="国债ETF")
        == "bond"
    )

    no_trade = IndustryHeatmapConstituentView(
        1,
        "600001.SH",
        "A",
        "801",
        "银",
        "missing_quote",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )
    assert _compute_weighted_pct([no_trade]) is None
    mv_c = IndustryHeatmapConstituentView(
        1,
        "600001.SH",
        "A",
        "801",
        "银",
        "active",
        11.0,
        10.0,
        0.10,
        100.0,
        500.0,
        None,
        None,
    )
    amt_c = IndustryHeatmapConstituentView(
        2,
        "600002.SH",
        "B",
        "801",
        "银",
        "active",
        12.0,
        10.0,
        0.20,
        200.0,
        None,
        None,
        None,
    )
    unw_c = IndustryHeatmapConstituentView(
        3,
        "600003.SH",
        "C",
        "801",
        "银",
        "active",
        11.0,
        10.0,
        0.10,
        None,
        None,
        None,
        None,
    )
    assert _compute_weighted_pct([mv_c]) == pytest.approx(0.10)
    assert _compute_weighted_pct([amt_c]) == pytest.approx(0.20)
    assert _compute_weighted_pct([unw_c]) == pytest.approx(0.10)


# ---------------------------------------------------------------------------
# MarketsQueryFacade — Macro Q1-Q4, Heatmap, ETF Rotation
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_markets_v2_macro_q1_q2_q3_fallbacks_and_invalid_lookback(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="mkt_macro_fb")
    d1, d2 = date(2026, 6, 1), date(2026, 6, 2)
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 25), date(2026, 6, 10))
    svc = MarketsQueryFacade(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
    )

    # Empty lake fail-closed views
    assert svc.get_macro_quadrants().data_available is False
    assert svc.get_industry_heatmap().data_available is False
    assert svc.get_etf_rotation().data_available is False

    with pytest.raises(AppQueryError, match="lookback_years must be >= 1"):
        svc.get_macro_quadrants(clock=QueryClock.post_close(d2), lookback_years=0)

    fx.reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                300001, "000300.SH", "000300", "沪深300", "index", "SSE"
            ),
            InstrumentMasterRow(
                300002, "000905.SH", "000905", "中证500", "index", "SSE"
            ),
            InstrumentMasterRow(310001, "IXIC", "IXIC", "纳斯达克", "index", "NASDAQ"),
            InstrumentMasterRow(
                400001, "CN_BOND_YIELD_10Y", "CN_BOND_YIELD_10Y", "CN10Y", "rate", "CGB"
            ),
        ]
    )
    fx.writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [400001],
                "trade_date": [d2],
                "yield_rate": [0.02],
            }
        ),
    )
    fx.writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300002],
                "trade_date": [d2],
                "available_date": [date(2026, 6, 3)],
                "total_market_cap": [1e13],
                "float_market_cap": [5e12],
                "pe": [15.0],
                "pe_ttm": [15.0],
                "pb": [1.5],
                "turnover_rate": [0.01],
            }
        ),
        partition_key="2026",
    )
    fx.writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["FX_USDCNY_H10"],
                "series_id": ["DEXCHUS"],
                "obs_date": [d1],
                "available_date": [d2],
                "realtime_start": [d1],
                "value": [7.25],
                "is_pit_revised": [False],
                "frequency": ["daily"],
                "unit": ["CNY/USD"],
            }
        ),
    )
    fx.writer.write_partition(
        "idx_global_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [310001],
                "trade_date": [d1],
                "available_date": [d2],
                "open": [17400.0],
                "high": [17550.0],
                "low": [17380.0],
                "close": [17500.0],
                "pre_close": [17325.0],
                "change_rate": [0.01],
            }
        ),
        partition_key="2026",
    )
    quad = svc.get_macro_quadrants(clock=QueryClock.post_close(d2), lookback_years=1)
    assert quad.q1_erp_bands.points == ()
    assert quad.q2_cn_us_spread.fx_symbol == "DEXCHUS"
    assert quad.q3_fed_liquidity.nasdaq_symbol == "IXIC"

    # Q1 joined.is_empty(): CSI300 date strictly earlier than CN 10Y date
    fx.writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001],
                "trade_date": [d1],
                "available_date": [d2],
                "total_market_cap": [1e13],
                "float_market_cap": [5e12],
                "pe": [12.0],
                "pe_ttm": [12.0],
                "pb": [1.2],
                "turnover_rate": [0.01],
            }
        ),
        partition_key="2026",
    )
    assert (
        svc.get_macro_quadrants(
            clock=QueryClock.post_close(d2), lookback_years=1
        ).q1_erp_bands.points
        == ()
    )

    # Q1 inf pe_ttm -> lines 888 & 902; then valid pe_ttm -> lines 889-922
    fx.writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001],
                "trade_date": [d2],
                "available_date": [date(2026, 6, 3)],
                "total_market_cap": [1e13],
                "float_market_cap": [5e12],
                "pe": [12.0],
                "pe_ttm": [float("inf")],
                "pb": [1.2],
                "turnover_rate": [0.01],
            }
        ),
        partition_key="2026",
    )
    assert (
        svc.get_macro_quadrants(
            clock=QueryClock.post_close(d2), lookback_years=1
        ).q1_erp_bands.points
        == ()
    )

    fx.writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001],
                "trade_date": [d2],
                "available_date": [date(2026, 6, 3)],
                "total_market_cap": [1e13],
                "float_market_cap": [5e12],
                "pe": [12.0],
                "pe_ttm": [12.5],
                "pb": [1.2],
                "turnover_rate": [0.01],
            }
        ),
        partition_key="2026",
    )
    q1_ok = svc.get_macro_quadrants(
        clock=QueryClock.pre_open(date(2026, 6, 3)), lookback_years=1
    ).q1_erp_bands
    assert q1_ok.latest_erp == pytest.approx(0.06)


@pytest.mark.unit
def test_markets_v2_q4_basis_turnover_limit_and_alfred_vintages(
    tmp_path: Path,
) -> None:
    fx = build_lake_fixture(tmp_path, name="mkt_q4")
    open_days = seed_weekday_calendar(
        fx.reference_store, date(2026, 3, 1), date(2026, 6, 15)
    )
    d1, d2, d3 = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)
    svc = MarketsQueryFacade(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
    )

    fx.reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                300001, "000300.SH", "000300", "沪深300", "index", "SSE"
            ),
            InstrumentMasterRow(
                300003, "000852.SH", "000852", "中证1000", "index", "SSE"
            ),
            InstrumentMasterRow(
                700000, "TF.CFX", "TF", "5年期国债期货", "futures", "CFFEX"
            ),
            InstrumentMasterRow(
                700001, "IM.CFX", "IM", "中证1000期指", "futures", "CFFEX"
            ),
        ]
    )
    fx.writer.write_partition(
        "fut_index_basis_daily",
        pl.DataFrame(
            {
                "instrument_id": [700000],
                "trade_date": [d2],
                "dominant_contract": ["TF2606.CFX"],
                "futures_close": [100.0],
                "futures_settle": [100.0],
                "spot_close": [100.0],
                "basis": [0.0],
                "basis_rate": [0.0],
                "annualized_basis_rate": [0.0],
                "volume": [1000.0],
                "open_interest": [1000.0],
            }
        ),
    )
    # d1: CSI300 only; d2: CSI1000 + equity turnover; d3: CSI1000 -> idx_sum fallback
    write_index_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [300001, 300003, 300001, 300003],
                "trade_date": [d1, d2, d2, d3],
                "close": [3500.0, 5600.0, 3510.0, 5620.0],
                "amount": [1e11, 2e11, 0.0, 3e11],
            }
        ),
    )
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_002],
                "trade_date": [d1, d2],
                "close": [10.0, 10.0],
                "amount": [0.0, 1e12],
            }
        ),
    )
    fx.writer.write_partition(
        "eq_limit_hit_daily",
        pl.DataFrame(
            {
                "instrument_id": [1_000_002],
                "trade_date": [d2],
                "limit_type": ["U"],
                "limit_turnover_amount": [1e7],
                "open_times": [0],
                "limit_times": [1],
            }
        ),
        partition_key="2026",
    )
    quad0 = svc.get_macro_quadrants(clock=QueryClock.post_close(d3), lookback_years=1)
    assert quad0.q4_futures_sentiment.latest_basis == ()
    assert quad0.q4_futures_sentiment.latest_small_cap_turnover_share == pytest.approx(
        1.0
    )

    fx.writer.write_partition(
        "fut_index_basis_daily",
        pl.DataFrame(
            {
                "instrument_id": [700001],
                "trade_date": [d2],
                "dominant_contract": ["IM2606.CFX"],
                "futures_close": [5580.0],
                "futures_settle": [5580.0],
                "spot_close": [5600.0],
                "basis": [-20.0],
                "basis_rate": [-0.003],
                "annualized_basis_rate": [-0.05],
                "volume": [1e5],
                "open_interest": [1e5],
            }
        ),
    )
    # ALFRED: realtime_start past calendar end -> LookupError -> empty visible_rt
    fx.writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["US_PAYEMS"],
                "series_id": ["PAYEMS"],
                "obs_date": [date(2026, 4, 1)],
                "available_date": [date(2026, 7, 1)],
                "realtime_start": [date(2026, 6, 30)],
                "value": [150_000.0],
                "is_pit_revised": [True],
                "frequency": ["monthly"],
                "unit": ["k"],
            }
        ),
    )
    # Also exercise lake_reader=None path (reads via self._lake._cache)
    svc_cache = MarketsQueryFacade(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
    )
    quad1 = svc_cache.get_macro_quadrants(
        clock=QueryClock.post_close(d2), lookback_years=1
    )
    assert [b.product for b in quad1.q4_futures_sentiment.latest_basis] == ["IM"]
    assert quad1.q4_futures_sentiment.alfred_vintages == ()

    # Single vintage + NaN latest vintage -> _pair_latest_alfred_revision returns None
    fx.writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["US_PAYEMS", "US_CPI", "US_CPI"],
                "series_id": ["PAYEMS", "CPIAUCSL", "CPIAUCSL"],
                "obs_date": [date(2026, 4, 1)] * 3,
                "available_date": [
                    open_days[0] + timedelta(days=1),
                    open_days[0] + timedelta(days=1),
                    open_days[1] + timedelta(days=1),
                ],
                "realtime_start": [open_days[0], open_days[0], open_days[1]],
                "value": [150_000.0, 310.0, float("nan")],
                "is_pit_revised": [True, True, True],
                "frequency": ["monthly"] * 3,
                "unit": ["k", "idx", "idx"],
            }
        ),
    )
    assert (
        svc.get_macro_quadrants(
            clock=QueryClock.post_close(d2), lookback_years=1
        ).q4_futures_sentiment.alfred_vintages
        == ()
    )

    # 32 distinct visible revision dates -> capped to 30 most recent
    rt_dates = open_days[:33]
    rows_32: list[dict[str, object]] = []
    for idx in range(32):
        obs_d = date(2025, 1, 1) + timedelta(days=idx)
        for shift, rt_d in ((0.0, rt_dates[idx]), (1.0, rt_dates[idx + 1])):
            rows_32.append(
                {
                    "indicator_code": "US_PAYEMS",
                    "series_id": "PAYEMS",
                    "obs_date": obs_d,
                    "available_date": rt_d + timedelta(days=1),
                    "realtime_start": rt_d,
                    "value": 100.0 + idx + shift,
                    "is_pit_revised": True,
                    "frequency": "monthly",
                    "unit": "k",
                }
            )
    fx.writer.write_partition("macro_us_indicator_vintages", pl.DataFrame(rows_32))
    vintages = svc.get_macro_quadrants(
        clock=QueryClock.post_close(date(2026, 6, 10)), lookback_years=2
    ).q4_futures_sentiment.alfred_vintages
    assert len({v.realtime_start for v in vintages}) == 30


@pytest.mark.pit
@pytest.mark.parametrize(
    ("invalid_price", "invalid_amount"),
    [(math.inf, math.nan), (0.0, -20.0), (-1.0, -10.0)],
)
def test_heatmap_ranks_visible_turnover_and_keeps_missing_values(
    tmp_path: Path,
    invalid_price: float,
    invalid_amount: float,
) -> None:
    fx = build_lake_fixture(tmp_path, name="industry_rank")
    prior, day = date(2026, 6, 1), date(2026, 6, 2)
    ids = [1_000_000 + i for i in range(1, 7)]
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [*ids, ids[0]],
                "trade_date": [prior] * len(ids) + [day],
                "close": [11.0, 10.0, 9.0, 12.0, invalid_price, 10.0, 15.0],
                "pre_close": [10.0] * 7,
                "amount": [10.0, 30.0, 20.0, 40.0, invalid_amount, 0.0, 900.0],
                "volume": [100.0] * 5 + [0.0, 100.0],
            }
        ),
    )
    fx.writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit"] * 6,
                "instrument_id": ids,
                "l1_code": ["801010.SI"] * 6,
                "raw_effective_from": [prior] * 6,
                "effective_from": [prior] * 6,
                "effective_to": [date.max] * 6,
                "available_date": [prior] * 6,
            }
        ),
    )
    svc = MarketsQueryFacade(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
    )
    result = svc.get_industry_heatmap(clock=QueryClock.pre_open(day))
    (group,) = result.industries
    assert result.trade_date == prior
    assert group.industry_name == "801010.SI"
    assert group.total_amount == 100.0
    assert group.leader_concentration == pytest.approx(0.9)
    assert [c.instrument_id for c in group.constituents] == [
        ids[i] for i in (3, 1, 2, 0, 5, 4)
    ]
    suspended, missing = group.constituents[-2:]
    assert (suspended.status, suspended.amount) == ("suspended", 0.0)
    assert (missing.status, missing.close, missing.amount) == (
        "missing_quote",
        None,
        None,
    )
    assert missing.ticker == str(ids[4])
    close = svc.get_industry_heatmap(clock=QueryClock.post_close(day))
    assert close.lake_generation_id == result.lake_generation_id
    assert close.total_amount == 900.0
    assert close.industries[0].missing_quote_count == 5


@pytest.mark.unit
def test_markets_v2_heatmap_and_etf_rotation_edge_cases(tmp_path: Path) -> None:
    fx = build_lake_fixture(tmp_path, name="mkt_hm_etf")
    d1, d2 = date(2026, 6, 1), date(2026, 6, 2)
    seed_weekday_calendar(fx.reference_store, date(2026, 5, 25), date(2026, 6, 10))
    svc = MarketsQueryFacade(
        lake_query=fx.lake_query,
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
    )

    # Explicit clock on empty equity_daily -> trade_date=None
    empty_hm = svc.get_industry_heatmap(clock=QueryClock.post_close(d2))
    assert empty_hm.data_available is False
    assert empty_hm.trade_date is None

    # Empty ref_industry_member + smart_industry_flow with null & valid net_amount
    write_equity_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [1_000_001, 1_000_002, 1_000_003, 1_000_004],
                "trade_date": [d2] * 4,
                "close": [10.0, 11.0, 10.0, 10.0],
                "pre_close": [0.0, 10.0, 10.0, 10.0],
                "is_suspended": [False, False, False, True],
            }
        ),
    )
    fx.writer.write_partition(
        "idx_sector_moneyflow_daily",
        pl.DataFrame(
            {
                "taxonomy": ["ths", "ths"],
                "trade_date": [d2, d2],
                "sector_code": ["801780.SI", "801010.SI"],
                "change_rate": [0.01, 0.02],
                "constituent_count": [1, 1],
                "net_buy_amount": [1e7, 2e7],
                "net_sell_amount": [1e7, 1e7],
                "net_amount": [None, 1e7],
            },
            schema={
                "taxonomy": pl.String,
                "trade_date": pl.Date,
                "sector_code": pl.String,
                "change_rate": pl.Float64,
                "constituent_count": pl.Int64,
                "net_buy_amount": pl.Float64,
                "net_sell_amount": pl.Float64,
                "net_amount": pl.Float64,
            },
        ),
        partition_key="2026",
    )
    fx.writer.write_partition(
        "eq_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [1_000_002],
                "trade_date": [d2],
                "pe": [10.0],
                "pe_ttm": [10.0],
                "pb": [1.0],
                "ps": [1.0],
                "ps_ttm": [1.0],
                "dividend_yield": [0.03],
                "dividend_yield_ttm": [0.03],
                "total_market_cap": [1e10],
                "float_market_cap": [5e9],
                "free_float_shares": [1e8],
                "free_float_turnover_rate": [0.02],
                "volume_ratio": [1.0],
            }
        ),
        partition_key="2026",
    )
    hm_unclass = svc.get_industry_heatmap(clock=QueryClock.post_close(d2))
    assert hm_unclass.industries == ()
    assert hm_unclass.top_formal_industry_code is None
    assert hm_unclass.unclassified_summary is not None
    assert hm_unclass.unclassified_summary.stock_count >= 1

    # Classified members: missing_quote (pre_close=0), active, flat_zero, suspended,
    # and missing_quote (no quote row for 1_000_005)
    fx.writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit"] * 5,
                "instrument_id": [
                    1_000_001,
                    1_000_002,
                    1_000_003,
                    1_000_004,
                    1_000_005,
                ],
                "l1_code": ["801010.SI"] * 5,
                "raw_effective_from": [date(2020, 1, 1)] * 5,
                "effective_from": [date(2020, 1, 1)] * 5,
                "effective_to": [date(9999, 12, 31)] * 5,
                "available_date": [date(2020, 1, 1)] * 5,
            }
        ),
    )
    hm_all = svc.get_industry_heatmap(clock=QueryClock.post_close(d2))
    st_map = {c.instrument_id: c.status for c in hm_all.industries[0].constituents}
    assert st_map == {
        1_000_001: "missing_quote",
        1_000_002: "active",
        1_000_003: "flat_zero",
        1_000_004: "suspended",
        1_000_005: "missing_quote",
    }

    # ETF rotation: no bars, invalid closes, null fund_adj, mixed fund_adj suffix
    fx.reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                2_000_001,
                "510300.SH",
                "510300",
                "沪深300ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="broad_equity",
            ),
            InstrumentMasterRow(
                2_000_002,
                "510500.SH",
                "510500",
                "中证500ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="broad_equity",
            ),
            InstrumentMasterRow(
                2_000_003,
                "518880.SH",
                "518880",
                "黄金ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="gold_commodity",
            ),
            InstrumentMasterRow(
                2_000_004,
                "511010.SH",
                "511010",
                "国债ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="bond",
            ),
        ]
    )
    write_etf_bars(
        fx.writer,
        pl.DataFrame(
            {
                "instrument_id": [
                    2_000_002,
                    2_000_003,
                    2_000_003,
                    2_000_004,
                    2_000_004,
                ],
                "trade_date": [d2, d1, d2, d1, d2],
                "close": [0.0, 4.0, 4.4, 100.0, 101.0],
                "adj_factor": [None, None, None, None, 2.0],
            },
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "close": pl.Float64,
                "adj_factor": pl.Float64,
            },
        ),
    )
    rot = svc.get_etf_rotation(clock=QueryClock.post_close(d2))
    by_id = {it.instrument_id: it for grp in rot.groups for it in grp.items}
    excluded_by_id = {ex.instrument_id: ex for ex in rot.excluded_items}
    assert excluded_by_id[2_000_001].first_exclusion_reason == "missing_quote"
    assert excluded_by_id[2_000_002].first_exclusion_reason == "invalid_quote"
    assert by_id[2_000_003].return_ytd == pytest.approx(0.10)
    assert by_id[2_000_004].return_ytd is None
