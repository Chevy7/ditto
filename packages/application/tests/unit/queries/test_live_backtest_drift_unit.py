"""Unit tests for LiveBacktestDriftQueryService edge, error & drift branches."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_application.queries.live_backtest_drift import (
    DriftBacktestBackends,
    LiveBacktestDriftQueryService,
    _is_halt_limit_reason,
    _overlaps_window,
)
from ditto_application.review_cockpit_contracts import (
    AppLiveBacktestDriftInput,
    AppLiveBacktestDriftReport,
    IsolatedTrack2Snapshot,
)
from ditto_data.catalog.lake_catalog_store import (
    HistoricalDriftRow,
    LakeCatalogStore,
    LakeCommitRecord,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.reference.store import ReferenceStore
from ditto_execution.paper.session import (
    InMemoryPaperSessionStore,
    PaperAutoFollowBinding,
    PaperExecutionRecord,
    PaperSession,
    PaperSessionStatus,
)
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.spec_v3.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    StrategySpecV3,
    UniverseMaskBlock,
)
from ditto_strategy.spec_v3.store import (
    EodSignalItemV3,
    EodSignalPackageV3,
    SQLiteEodSignalV3Store,
    SQLiteStrategySpecV3Store,
)

NOW = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)


class _StubDriftMath:
    def __init__(self) -> None:
        self.last_input: AppLiveBacktestDriftInput | None = None

    def compute_live_backtest_drift(
        self, inputs: AppLiveBacktestDriftInput
    ) -> AppLiveBacktestDriftReport:
        self.last_input = inputs
        return AppLiveBacktestDriftReport(
            aligned_days=len(inputs.daily_navs),
            paper_cumulative_return=0.05,
            backtest_cumulative_return=0.04,
            total_cumulative_drift=0.01,
            data_revision_drift=0.0,
            fill_price_spread_drift=0.005,
            missed_fill_drift=0.005,
            unexplained_residual=0.0,
            identity_error=0.0,
            dominant_cause="fill_price_spread",
            daily_points=(),
            trade_mismatches=(),
            revision_events=tuple(inputs.revision_events),
        )


class _StubLakeQuery:
    def __init__(
        self,
        frames: dict[str, pl.DataFrame] | None = None,
        *,
        reference_store: object | None = None,
    ) -> None:
        self._frames = frames or {}
        self.reference_store = reference_store

    def query(
        self,
        dataset_key: str,
        **_kwargs: object,
    ) -> pl.DataFrame:
        return self._frames.get(dataset_key, pl.DataFrame())


class _StubBacktestQuery:
    def __init__(
        self,
        nav_rows: list[dict[str, object]],
        trades: list[object],
    ) -> None:
        self._nav_rows = nav_rows
        self._trades = trades

    def get_nav_series(self, _run_id: str) -> list[dict[str, object]]:
        return self._nav_rows

    def get_trades(self, **_kwargs: object) -> list[object]:
        return self._trades


def _make_spec(strategy_id: str, *, version: int = 1) -> StrategySpecV3:
    return StrategySpecV3(
        strategy_id=strategy_id,
        version=version,
        name=f"Strat {strategy_id} v{version}",
        state="draft",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="f1", expression="ts_pct_change(close, 5)"),),
            top_k=5,
        ),
        created_at=NOW,
        updated_at=NOW,
    )


def _setup_stores(
    tmp_path: Path,
) -> tuple[
    ReferenceStore,
    LakeCatalogStore,
    SqliteAccountEventJournal,
    InMemoryPaperSessionStore,
    SQLiteStrategySpecV3Store,
    SQLiteEodSignalV3Store,
    SQLitePool,
]:
    control = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    control.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2001, 8, 27),
                is_active=True,
                price_limit_rate=0.10,
            )
        ]
    )
    pool = SQLitePool(str(tmp_path / "meta.sqlite"))
    journal = SqliteAccountEventJournal(SQLiteClient(pool))
    paper_store = InMemoryPaperSessionStore()
    spec_store = SQLiteStrategySpecV3Store(pool)
    spec_store.init_schema()
    sig_store = SQLiteEodSignalV3Store(pool)
    sig_store.init_schema()
    return control, cat_store, journal, paper_store, spec_store, sig_store, pool


def test_drift_helpers_halt_keywords_and_overlap_window() -> None:
    """Exercise halt/limit keyword detection and drift row window filtering."""
    assert _is_halt_limit_reason("股票停牌无法成交") is True
    assert _is_halt_limit_reason("hit limit_up") is True
    assert _is_halt_limit_reason("insufficient cash") is False

    zero_diff = HistoricalDriftRow(
        drift_id=0,
        dataset_key="eq_bars_daily",
        partition_key="2026",
        business_date_min=date(2026, 5, 1),
        business_date_max=date(2026, 5, 10),
        rows_added=0,
        rows_removed=0,
        rows_modified=0,
        sample_keys=(),
        recorded_at=NOW.isoformat(),
    )
    assert _overlaps_window(zero_diff, date(2026, 5, 1), date(2026, 5, 10)) is False
    non_drift_ds = HistoricalDriftRow(
        drift_id=1,
        dataset_key="macro_cpi",
        partition_key="2026",
        business_date_min=date(2026, 5, 1),
        business_date_max=date(2026, 5, 10),
        rows_added=1,
        rows_removed=0,
        rows_modified=0,
        sample_keys=(),
        recorded_at=NOW.isoformat(),
    )
    assert _overlaps_window(non_drift_ds, date(2026, 5, 1), date(2026, 5, 10)) is False


def test_drift_account_strategy_window_and_spec_resolution_errors(
    tmp_path: Path,
) -> None:
    """Cover non-paper account, missing strategy/spec, empty window, and bad range."""
    control, cat_store, journal, paper_store, spec_store, sig_store, pool = (
        _setup_stores(tmp_path)
    )
    try:
        math_port = _StubDriftMath()
        svc = LiveBacktestDriftQueryService(
            journal=journal,
            paper_store=paper_store,
            lake_query=cast(LakeQueryService, _StubLakeQuery(reference_store=control)),
            catalog_store=cat_store,
            strategy_store=spec_store,
            drift_math=math_port,
            backends=DriftBacktestBackends(signal_store=sig_store),
        )

        # Missing account
        with pytest.raises(AppQueryError, match="not found"):
            svc.get_drift(paper_account_id="missing-acct")

        # Non-paper account kind mismatch
        journal.create_account(
            AccountDefinition(
                account_id="manual-1",
                name="Manual",
                kind=AccountKind.MANUAL,
                opened_at=NOW,
                currency="CNY",
            )
        )
        with pytest.raises(AppQueryError, match="not a PAPER"):
            svc.get_drift(paper_account_id="manual-1")

        # Paper account without strategy binding or sessions
        paper_acct_1 = journal.create_account(
            AccountDefinition(
                account_id="paper-1",
                name="Paper",
                kind=AccountKind.PAPER,
                opened_at=NOW,
                currency="CNY",
            )
        )
        with pytest.raises(AppQueryError, match="cannot resolve strategy_id"):
            svc.get_drift(paper_account_id="paper-1")

        # Empty events/sessions cannot infer start_date
        with pytest.raises(AppQueryError, match="infer start_date"):
            svc.get_drift(paper_account_id="paper-1", strategy_id="s-missing")

        # Explicit start_date, no end_date and no watermark/events
        with pytest.raises(AppQueryError, match="infer end_date"):
            svc.get_drift(
                paper_account_id="paper-1",
                strategy_id="s-missing",
                start_date=date(2026, 5, 4),
            )

        # end_date precedes start_date
        with pytest.raises(AppQueryError, match="precede"):
            svc.get_drift(
                paper_account_id="paper-1",
                strategy_id="s-missing",
                start_date=date(2026, 5, 10),
                end_date=date(2026, 5, 4),
            )

        # Strategy not found
        with pytest.raises(AppQueryError, match="strategy v3 not found"):
            svc.get_drift(
                paper_account_id="paper-1",
                strategy_id="s-missing",
                start_date=date(2026, 5, 4),
                end_date=date(2026, 5, 6),
            )

        # Archived non-draft spec, empty calendar & events -> DRIFT_WINDOW_EMPTY
        spec_v1 = _make_spec("s-arch", version=1)
        spec_store.create_draft(spec_v1)
        spec_store.activate_version("s-arch", now=NOW)
        spec_store.archive_strategy("s-arch", now=NOW)
        with pytest.raises(AppQueryError, match="no trading days"):
            svc.get_drift(
                paper_account_id="paper-1",
                strategy_id="s-arch",
                start_date=date(2026, 5, 4),
                end_date=date(2026, 5, 6),
            )

        # Add an opening cash event + buy event to populate effective events;
        # without isolated_track2_runner -> DRIFT_TRACK2_UNAVAILABLE
        ev_open = create_account_event(
            account=paper_acct_1,
            draft=AccountEventDraft(
                event_id="ev-open",
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-05-01",
                settlement_date="2026-05-01",
                recorded_at=NOW,
                idempotency_key="open-1",
                actor="paper",
                source=AccountEventSource.PAPER_ENGINE,
                gross_amount=Decimal("100000"),
                net_cash=Decimal("100000"),
            ),
        )
        ev_buy = create_account_event(
            account=paper_acct_1,
            draft=AccountEventDraft(
                event_id="ev-buy",
                event_type=AccountEventType.BUY,
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=NOW,
                idempotency_key="buy-1",
                actor="paper",
                source=AccountEventSource.PAPER_ENGINE,
                instrument_id=InstrumentId(101),
                quantity=Decimal("100"),
                price=Decimal("100"),
                gross_amount=Decimal("10000"),
                fees=Decimal("5"),
                net_cash=Decimal("-10005"),
            ),
        )
        journal.append(ev_open)
        journal.append(ev_buy)

        with pytest.raises(AppQueryError, match="isolated Track 2"):
            svc.get_drift(
                paper_account_id="paper-1",
                strategy_id="s-arch",
                start_date=date(2026, 5, 4),
                end_date=date(2026, 5, 6),
            )

        # Persisted backtest run_id requested when backtest_query is None
        with pytest.raises(AppQueryError, match="backtest query facade"):
            svc.get_drift(
                paper_account_id="paper-1",
                strategy_id="s-arch",
                start_date=date(2026, 5, 4),
                end_date=date(2026, 5, 6),
                backtest_run_id="run-1",
            )
    finally:
        pool.close_all()


def test_drift_persisted_backtest_blocked_orders_signal_version_and_halts(
    tmp_path: Path,
) -> None:
    """Exercise persisted run, blocked orders, signal version fallback & halts."""
    control, cat_store, journal, paper_store, spec_store, sig_store, pool = (
        _setup_stores(tmp_path)
    )
    try:
        # Stale spec_hash forces fallback from get_by_spec_hash to get_version
        spec_v1 = _make_spec("s-live", version=1)
        spec_store.create_draft(spec_v1)
        spec_store.activate_version("s-live", now=NOW)
        sig_store.save_package(
            EodSignalPackageV3(
                package_id="pkg-1",
                strategy_id="s-live",
                strategy_version=1,
                strategy_name="Strat s-live v1",
                signal_date=date(2026, 5, 4),
                intended_trade_date=date(2026, 5, 5),
                spec_hash="stale-hash-not-in-store",
                created_at=NOW,
                items=(
                    EodSignalItemV3(
                        signal_id="sig-1",
                        instrument_id=101,
                        ts_code="600519.SH",
                        name="贵州茅台",
                        direction="buy",
                        target_weight=0.5,
                        score=1.0,
                        rank=1,
                        reference_price=100.0,
                    ),
                ),
            )
        )

        paper_acct_2 = journal.create_account(
            AccountDefinition(
                account_id="paper-2",
                name="Paper 2",
                kind=AccountKind.PAPER,
                opened_at=NOW,
                currency="CNY",
            )
        )
        journal.append(
            create_account_event(
                account=paper_acct_2,
                draft=AccountEventDraft(
                    event_id="ev-open-2",
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date="2026-05-01",
                    settlement_date="2026-05-01",
                    recorded_at=NOW,
                    idempotency_key="open-2",
                    actor="paper",
                    source=AccountEventSource.PAPER_ENGINE,
                    gross_amount=Decimal("100000"),
                    net_cash=Decimal("100000"),
                ),
            )
        )
        journal.append(
            create_account_event(
                account=paper_acct_2,
                draft=AccountEventDraft(
                    event_id="ev-buy-2",
                    event_type=AccountEventType.BUY,
                    trade_date="2026-05-05",
                    settlement_date="2026-05-05",
                    recorded_at=NOW,
                    idempotency_key="buy-2",
                    actor="paper",
                    source=AccountEventSource.PAPER_ENGINE,
                    instrument_id=InstrumentId(101),
                    quantity=Decimal("100"),
                    price=Decimal("100"),
                    gross_amount=Decimal("10000"),
                    fees=Decimal("5"),
                    net_cash=Decimal("-10005"),
                ),
            )
        )

        # Register a paper session (used to infer strategy_id and blocked orders)
        sess = PaperSession(
            session_id="sess-1",
            account_id="paper-2",
            strategy_id="s-live",
            trade_date="2026-05-05",
            status=PaperSessionStatus.RUNNING,
            revision=1,
            created_at=NOW,
            updated_at=NOW,
        )
        paper_store.create_session(sess)
        # Mix of filled, bad date, out-of-window, missing iid, and blocked sell
        fake_execs = [
            SimpleNamespace(result=SimpleNamespace(fill=object())),
            SimpleNamespace(
                result=SimpleNamespace(fill=None, trade_date=123, order=None)
            ),
            SimpleNamespace(
                result=SimpleNamespace(fill=None, trade_date="2026-04-01", order=None)
            ),
            SimpleNamespace(
                result=SimpleNamespace(
                    fill=None,
                    trade_date="2026-05-05",
                    order=SimpleNamespace(instrument_id=None),
                )
            ),
            SimpleNamespace(
                result=SimpleNamespace(
                    fill=None,
                    trade_date="2026-05-05",
                    rejection_reason="股票跌停一字板",
                    order=SimpleNamespace(
                        instrument_id=101,
                        direction=SimpleNamespace(value="sell"),
                        quantity=100,
                    ),
                )
            ),
        ]
        for idx, rec in enumerate(fake_execs):
            paper_store._executions[f"ex-{idx}"] = cast(
                PaperExecutionRecord,
                SimpleNamespace(
                    execution_id=f"ex-{idx}",
                    session_id="sess-1",
                    result=rec.result,
                ),
            )

        # Lake frame with suspended bar, limit-up bar, normal bar without pre_close
        eq_df = pl.DataFrame(
            {
                "trade_date": [
                    date(2026, 5, 4),
                    date(2026, 5, 5),
                    date(2026, 5, 6),
                ],
                "instrument_id": [101, 101, 101],
                "close": [100.0, 110.0, 111.0],
                "pre_close": [100.0, 100.0, None],
                "volume": [0.0, 1000.0, 500.0],
                "is_suspended": [True, False, False],
            }
        )
        lake = _StubLakeQuery({"eq_bars_daily": eq_df}, reference_store=control)

        # Empty persisted NAV raises BACKTEST_RUN_NOT_FOUND
        empty_bt = _StubBacktestQuery(nav_rows=[], trades=[])
        math_port = _StubDriftMath()
        svc_empty = LiveBacktestDriftQueryService(
            journal=journal,
            paper_store=paper_store,
            lake_query=cast(LakeQueryService, lake),
            catalog_store=cat_store,
            strategy_store=spec_store,
            drift_math=math_port,
            backends=DriftBacktestBackends(
                backtest_query=cast(BacktestQueryFacade, empty_bt),
                signal_store=sig_store,
            ),
        )
        with pytest.raises(AppQueryError, match="NAV series not found"):
            svc_empty.get_drift(
                paper_account_id="paper-2",
                start_date=date(2026, 5, 4),
                end_date=date(2026, 5, 6),
                backtest_run_id="run-empty",
            )

        # Persisted NAV rows (invalid + valid) & trades with inferred window
        cat_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="eq_bars_daily",
                partition_key="2026",
                wave="wave1",
                latest_business_date=date(2026, 5, 6),
                row_count=3,
                checksum_sha256="abc123",
            )
        )
        bt_query = _StubBacktestQuery(
            nav_rows=[
                {"trade_date": None, "nav": 100000.0},
                {"trade_date": "2026-05-04", "nav": True},
                {"trade_date": "2026-05-04", "nav": float("nan")},
                {"trade_date": "2026-05-05", "nav": 101000.0},
                {"trade_date": "2026-05-06", "nav": 102000.0},
            ],
            trades=[
                SimpleNamespace(
                    instrument_id=101,
                    symbol="600519.SH",
                    total_fee=5.0,
                    entry_date="2026-05-05",
                    entry_price=100.0,
                    exit_date="",
                    exit_price=0.0,
                    quantity=100.0,
                )
            ],
        )
        svc = LiveBacktestDriftQueryService(
            journal=journal,
            paper_store=paper_store,
            lake_query=cast(LakeQueryService, lake),
            catalog_store=cat_store,
            strategy_store=spec_store,
            drift_math=math_port,
            backends=DriftBacktestBackends(
                backtest_query=cast(BacktestQueryFacade, bt_query),
                signal_store=sig_store,
            ),
        )
        view = svc.get_drift(paper_account_id="paper-2", backtest_run_id="run-ok")
        assert view.backtest_source == "persisted_run"
        assert view.strategy_id == "s-live"
        assert math_port.last_input is not None
        assert len(math_port.last_input.blocked_orders) == 1
        assert math_port.last_input.blocked_orders[0].is_halt_or_limit is True
        assert (date(2026, 5, 4), 101) in math_port.last_input.halt_or_limit_days
        assert (date(2026, 5, 5), 101) in math_port.last_input.halt_or_limit_days

        # Non-overlapping isolated Track 2 snapshot triggers aligned_days fallback
        paper_store.upsert_auto_follow_binding(
            PaperAutoFollowBinding(
                account_id="paper-2",
                strategy_id="s-live",
                auto_follow=True,
                updated_at=NOW,
            )
        )
        svc_iso = LiveBacktestDriftQueryService(
            journal=journal,
            paper_store=paper_store,
            lake_query=cast(LakeQueryService, lake),
            catalog_store=cat_store,
            strategy_store=spec_store,
            drift_math=math_port,
            backends=DriftBacktestBackends(
                isolated_track2_runner=lambda *_a, **_kw: IsolatedTrack2Snapshot(
                    run_id="iso-empty-align",
                    nav_series=(("2026-06-01", 100000.0),),
                    fills=(),
                    blocked_orders=(),
                ),
            ),
        )
        iso_view = svc_iso.get_drift(
            paper_account_id="paper-2",
            start_date=date(2026, 5, 5),
            end_date=date(2026, 5, 6),
        )
        assert iso_view.backtest_source == "isolated_track2"
        assert iso_view.report.aligned_days >= 1
    finally:
        pool.close_all()
