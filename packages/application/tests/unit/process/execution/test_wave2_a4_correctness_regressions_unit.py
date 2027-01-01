"""Correctness regression tests for Wave 2 atomic gating & PRE_OPEN ledger cutoffs."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError, AppQueryError
from ditto_application.processes.execution.eod_signal_generator import (
    EodSignalGenerator,
)
from ditto_application.processes.execution.eod_signal_overlays import (
    EquitySignalRowInput,
    build_equity_signal_item,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    SignalReadinessGate,
    Wave2AutomationStores,
)
from ditto_application.queries.portfolio_risk import (
    PortfolioRiskOverviewQueryService,
    PortfolioRiskScenarioRecomputeInput,
)
from ditto_data.catalog.lake_catalog_store import DatasetWatermarkRow
from ditto_execution.paper.session import PaperAutoFollowBinding
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.schema import EXECUTION_DDL
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.specs.models import (
    AlphaRankingBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
)


def _make_workstation_pool(tmp_path: Path) -> SQLitePool:
    pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    client = SQLiteClient(pool)
    client.executescript(EXECUTION_DDL)
    return pool


@pytest.mark.unit
@pytest.mark.parametrize(
    ("price", "expected"),
    [
        (None, None),
        (0, None),
        (-1, None),
        (True, None),
        ("1", None),
        (float("nan"), None),
        (float("inf"), None),
        pytest.param(10**400, None, id="overflow"),
        (1.0, 1.0),
        (0.01, 0.01),
        (0.007, 0.007),
    ],
)
def test_equity_exit_requires_a_raw_finite_positive_price(
    price: object, expected: float | None
) -> None:
    now = datetime(2026, 6, 10, 8, 0, tzinfo=UTC)
    spec = StrategySpec(
        strategy_id="strat-exit",
        version=1,
        name="Exit",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(composite_expression="cs_rank(eq.close)"),
        state="active",
        created_at=now,
        updated_at=now,
    )
    data = EquitySignalRowInput(
        iid=101,
        direction="sell",
        target_weight=0.0,
        score=0.0,
        rank=4,
        row={"close": price, "adj_close": 27.5},
        meta=None,
        industry="Unclassified",
    )
    if expected is None:
        with pytest.raises(AppProcessError, match="101"):
            build_equity_signal_item(spec=spec, signal_date=now.date(), data=data)
        return
    item = build_equity_signal_item(spec=spec, signal_date=now.date(), data=data)
    assert item.reference_price == expected
    assert item.direction == "sell"


@pytest.mark.unit
def test_eod_signal_generator_persists_once_after_kill_switch_and_reuses_watermarks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Crash/error in compute_strategy_drawdown must leave zero ungated packages in
    signal_store, and preview_strategy must receive the single pre-read watermark
    snapshot rather than re-snapshotting.
    """
    pool = _make_workstation_pool(tmp_path)
    try:
        strategy_store = SQLiteStrategySpecStore(pool)
        strategy_store.init_schema()
        signal_store = SQLiteEodSignalStore(pool)
        signal_store.init_schema()
        paper_store = SqlitePaperSessionStore(SQLiteClient(pool), ensure_schema=False)
        journal = SqliteAccountEventJournal(SQLiteClient(pool), ensure_schema=False)
        now = datetime(2026, 6, 10, 8, 0, tzinfo=UTC)
        spec = StrategySpec(
            strategy_id="strat-atomic",
            version=1,
            name="Atomic",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(composite_expression="cs_rank(eq.close)"),
            state="active",
            created_at=now,
            updated_at=now,
        )
        strategy_store.save(spec)

        wm_g1 = DatasetWatermarkRow(
            dataset_key="eq_bar_daily",
            wave="wave2",
            latest_business_date=date(2026, 6, 10),
            lake_generation_id=1,
            status="ready",
            source="tushare",
            degraded_reason=None,
            optional_skip=False,
            row_count=10,
            updated_at=now.isoformat(),
        )
        catalog = MagicMock()
        catalog.list_watermarks.return_value = [wm_g1]
        gate = SignalReadinessGate(
            strategy_store=strategy_store,
            paper_store=paper_store,
            account_journal=journal,
            lake_query=MagicMock(),
            catalog_store=catalog,
        )
        stores = Wave2AutomationStores(
            strategy_store=strategy_store,
            signal_store=signal_store,
            reference_store=MagicMock(),
            paper_store=paper_store,
            account_journal=journal,
            catalog_store=catalog,
        )
        gen = EodSignalGenerator(
            stores=stores,
            readiness_gate=gate,
            panel_builder=MagicMock(),
            lake_query=MagicMock(),
            clock_fn=lambda: now,
        )

        seen_overrides: list[object] = []

        def _fake_preview(
            s: StrategySpec,
            *,
            signal_date: date,
            watermarks_override: object = None,
            **_kw: object,
        ) -> EodSignalPackage:
            seen_overrides.append(watermarks_override)
            return EodSignalPackage(
                package_id="pkg-atomic",
                strategy_id=s.strategy_id,
                strategy_version=s.version,
                strategy_name=s.name,
                signal_date=signal_date,
                intended_trade_date=date(2026, 6, 11),
                spec_hash="h",
                created_at=now,
                items=(
                    EodSignalItem(
                        signal_id="sig-1",
                        instrument_id=101,
                        ticker="600519.SH",
                        name="茅台",
                        direction="buy",
                        target_weight=0.5,
                        score=1.0,
                        rank=1,
                        reference_price=100.0,
                        is_one_word_limit=False,
                        is_suspended=False,
                        has_recent_unlock_30d=False,
                        industry="Food",
                    ),
                ),
            )

        monkeypatch.setattr(gen, "preview_strategy", _fake_preview)
        monkeypatch.setattr(
            gate,
            "compute_strategy_drawdown",
            MagicMock(side_effect=OSError("lake read failed")),
        )

        with pytest.raises(OSError, match="lake read failed"):
            gen.generate_for_date(date(2026, 6, 10))

        # Fail-closed: zero ungated packages saved before KillSwitch ran
        assert signal_store.list_by_date(date(2026, 6, 10)) == ()
        # Single watermark snapshot passed through to preview_strategy
        assert seen_overrides == [{"eq_bar_daily": wm_g1}]
    finally:
        pool.close_all()


@pytest.mark.unit
@pytest.mark.pit
def test_pre_open_clock_excludes_same_day_fills_and_rejects_mismatched_clock(
    tmp_path: Path,
) -> None:
    """
    PRE_OPEN(D) must exclude day-D ledger events in both PortfolioRiskOverview
    and SignalReadinessGate drawdown, and mismatched clock.as_of_date must fail.
    """
    pool = _make_workstation_pool(tmp_path)
    try:
        strategy_store = SQLiteStrategySpecStore(pool)
        strategy_store.init_schema()
        paper_store = SqlitePaperSessionStore(SQLiteClient(pool), ensure_schema=False)
        journal = SqliteAccountEventJournal(SQLiteClient(pool), ensure_schema=False)
        now = datetime(2026, 6, 10, 8, 0, tzinfo=UTC)
        acct = AccountDefinition(
            account_id="acct-pit",
            name="PIT Account",
            kind=AccountKind.PAPER,
            opened_at=now,
        )
        journal.create_account(acct)
        journal.append(
            create_account_event(
                account=acct,
                draft=AccountEventDraft(
                    event_id="ev-open",
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date="2026-06-08",
                    settlement_date="2026-06-08",
                    recorded_at=now,
                    idempotency_key="pit-open",
                    actor="system",
                    source=AccountEventSource.PAPER_ENGINE,
                    gross_amount=Decimal("100000"),
                    net_cash=Decimal("100000"),
                ),
            )
        )
        # Same-day D=2026-06-09 BUY fill must NOT be visible at PRE_OPEN(2026-06-09)
        journal.append(
            create_account_event(
                account=acct,
                draft=AccountEventDraft(
                    event_id="ev-buy-d2",
                    event_type=AccountEventType.BUY,
                    trade_date="2026-06-09",
                    settlement_date="2026-06-10",
                    recorded_at=now,
                    idempotency_key="pit-buy-d2",
                    actor="system",
                    source=AccountEventSource.PAPER_ENGINE,
                    instrument_id=InstrumentId(101),
                    ticker="600519.SH",
                    quantity=Decimal("100"),
                    price=Decimal("100"),
                    gross_amount=Decimal("10000"),
                    net_cash=Decimal("-10000"),
                ),
            )
        )
        paper_store.upsert_auto_follow_binding(
            PaperAutoFollowBinding(
                account_id="acct-pit",
                strategy_id="strat-pit",
                auto_follow=True,
                price_mode="next_open",
                slippage_bps=1.0,
                updated_at=now,
            )
        )

        lake_q = MagicMock()
        lake_q.reference_store = SimpleNamespace(
            list_taxonomy_sectors=lambda **_kw: [],
            resolve_instrument_id=lambda _c: None,
        )
        lake_q.query.return_value = pl.DataFrame()
        ref = MagicMock()
        ref.list_trading_days.return_value = [date(2026, 6, 8), date(2026, 6, 9)]
        ref.prev_trading_day.return_value = date(2026, 6, 8)
        ref.is_trading_day.side_effect = lambda d: (
            d
            in {
                date(2026, 6, 8),
                date(2026, 6, 9),
            }
        )
        ref.list_instruments.return_value = []

        svc = PortfolioRiskOverviewQueryService(
            journal=journal,
            lake_query=lake_q,
            reference_store=ref,
            strategy_store=strategy_store,
        )

        # 1. Mismatched clock.as_of_date vs as_of_date fails closed
        with pytest.raises(AppQueryError, match="must match"):
            svc.get_overview(
                account_id="acct-pit",
                as_of_date=date(2026, 6, 9),
                clock=QueryClock.post_close(date(2026, 6, 8)),
            )
        with pytest.raises(AppQueryError, match="must match"):
            svc.recompute_scenario_risk(
                PortfolioRiskScenarioRecomputeInput(
                    account_id="acct-pit",
                    as_of_date=date(2026, 6, 9),
                ),
                clock=QueryClock.post_close(date(2026, 6, 8)),
            )

        # 2. PRE_OPEN(2026-06-09) sees 0 positions (excludes 2026-06-09 BUY)
        pre_view = svc.get_overview(
            account_id="acct-pit",
            as_of_date=date(2026, 6, 9),
            clock=QueryClock.pre_open(date(2026, 6, 9)),
        )
        assert pre_view.position_count == 0
        assert pre_view.total_equity == pytest.approx(100_000.0)

        # 3. POST_CLOSE(2026-06-09) sees 1 position
        post_view = svc.get_overview(
            account_id="acct-pit",
            as_of_date=date(2026, 6, 9),
            clock=QueryClock.post_close(date(2026, 6, 9)),
        )
        assert post_view.position_count == 1

        # 4. SignalReadinessGate drawdown under PRE_OPEN excludes day-D fill
        gate = SignalReadinessGate(
            strategy_store=strategy_store,
            paper_store=paper_store,
            account_journal=journal,
            lake_query=lake_q,
        )
        assert (
            gate.compute_strategy_drawdown(
                "strat-pit", clock=QueryClock.pre_open(date(2026, 6, 9))
            )
            == 0.0
        )
    finally:
        pool.close_all()
