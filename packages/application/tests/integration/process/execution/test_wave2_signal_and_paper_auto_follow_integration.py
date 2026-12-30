"""Unit & PIT-sentinel tests for Wave 2 EOD signal automation & Paper auto-follow."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    Wave2AutomationStores,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_kernel.reference import InstrumentMasterRow, TaxonomySectorRow
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_strategy.specs import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
    StrategySpec,
    UniverseMaskBlock,
    activate_strategy,
)

_NOW = datetime(2026, 3, 25, 16, 0, tzinfo=UTC)


def _trading_days(start: date, count: int) -> list[date]:
    out: list[date] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _build_env(
    tmp_path: Path,
    *,
    days: list[date],
    mutate_future_day: date | None = None,
    one_word_stock4_day: date | None = None,
) -> tuple[
    Wave2EodSignalAutomation,
    SQLiteStrategySpecStore,
    SQLiteEodSignalStore,
    SqliteAccountEventJournal,
    SqlitePaperSessionStore,
    list[SQLitePool],
]:
    state_dir = tmp_path / "state"
    lake_dir = tmp_path / "lake"
    ref_store = ReferenceStore(state_dir)
    cat_store = LakeCatalogStore(state_dir)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_dir)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)

    # Cover weekends and the settlement session following the last execution.
    next_open = _trading_days(days[-1], 2)[1]
    open_days = {*days, next_open}
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (day, day in open_days)
            for day in (
                days[0] + timedelta(days=i)
                for i in range((next_open - days[0]).days + 1)
            )
        ],
    )
    masters = [
        InstrumentMasterRow(
            instrument_id=i,
            vendor_code=f"60000{i}.SH",
            ticker=f"60000{i}",
            name=f"Stock{i}",
            asset_class="stock",
            exchange="SSE",
            board="MAIN",
            list_date=date(2020, 1, 1),
            is_active=True,
        )
        for i in range(1, 5)
    ]
    ref_store.upsert_instruments(masters)
    ref_store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_pit", sector_code="SW_TECH", sector_name="Tech", level=1
            )
        ]
    )

    eq_rows: list[dict[str, object]] = []
    for i in range(1, 5):
        # Monotonic slopes yield deterministic rank: Stock4 > Stock3 > Stock2 > Stock1
        px = 10.0 + i
        for d in days:
            pre_close = px
            growth = 1.002 + 0.004 * i
            if mutate_future_day is not None and d > mutate_future_day:
                # Future mutation MUST NOT leak into signal_date <= mutate_future_day
                growth = 1.09 if i == 1 else 0.91
            up_lim = round(pre_close * 1.10, 2)
            down_lim = round(pre_close * 0.90, 2)
            one_word = (
                i == 4 and one_word_stock4_day is not None and d == one_word_stock4_day
            )
            if one_word:
                open_p = high_p = low_p = close = up_lim
                vwap_p = up_lim
            else:
                close = round(pre_close * growth, 4)
                open_p = round(pre_close * 1.001, 4)
                # Deliberately differentiate VWAP (amount / volume) from open_p
                vwap_p = round(open_p * 1.02, 4)
                high_p = round(max(open_p, close, vwap_p) * 1.01, 4)
                low_p = round(min(open_p, close, vwap_p) * 0.99, 4)
            vol = 1_000_000.0
            amt = round(vwap_p * vol, 2)
            eq_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "close": close,
                    "pre_close": pre_close,
                    "volume": vol,
                    "amount": amt,
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                    "limit_rule": "10pct",
                    "up_limit": up_lim,
                    "down_limit": down_lim,
                    "is_suspended": False,
                }
            )
            px = close

    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2026")
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            [
                {
                    "taxonomy": "sw_pit",
                    "instrument_id": i,
                    "l1_code": "SW_TECH",
                    "raw_effective_from": date(2020, 1, 1),
                    "effective_from": date(2020, 1, 1),
                    "effective_to": date(9999, 12, 31),
                    "available_date": date(2020, 1, 1),
                }
                for i in range(1, 5)
            ]
        ),
        partition_key="all",
    )

    strat_pool = SQLitePool(str(tmp_path / "strategy.sqlite"))
    strategy_store = SQLiteStrategySpecStore(strat_pool)
    strategy_store.init_schema()
    signal_store = SQLiteEodSignalStore(strat_pool)
    signal_store.init_schema()

    trading_pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    trading_client = SQLiteClient(trading_pool)
    account_journal = SqliteAccountEventJournal(trading_client)
    paper_store = SqlitePaperSessionStore(trading_client)
    operate_paper = OperatePaperSession(
        store=paper_store,
        account_journal=account_journal,
    )
    panel_builder = FactorPanelBuilder(
        lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
    )
    automation = Wave2EodSignalAutomation(
        stores=Wave2AutomationStores(
            strategy_store=strategy_store,
            signal_store=signal_store,
            reference_store=ref_store,
            paper_store=paper_store,
            account_journal=account_journal,
        ),
        panel_builder=panel_builder,
        lake_query=lake_query,
        operate_paper=operate_paper,
        clock_fn=lambda: _NOW,
    )
    return (
        automation,
        strategy_store,
        signal_store,
        account_journal,
        paper_store,
        [strat_pool, trading_pool],
    )


def _create_funded_paper_account(
    journal: SqliteAccountEventJournal,
    *,
    account_id: str,
    trade_date: date,
    initial_cash: Decimal = Decimal("200000"),
) -> None:
    acct = AccountDefinition(
        account_id=account_id,
        kind=AccountKind.PAPER,
        name=f"Paper {account_id}",
        opened_at=_NOW,
    )
    journal.create_account(acct)
    opening = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id=f"open-{account_id}",
            event_type=AccountEventType.OPENING_CASH,
            trade_date=trade_date.isoformat(),
            settlement_date=trade_date.isoformat(),
            recorded_at=_NOW,
            idempotency_key=f"open:{account_id}",
            actor="paper-engine",
            source=AccountEventSource.PAPER_ENGINE,
            gross_amount=initial_cash,
            net_cash=initial_cash,
        ),
    )
    journal.append(opening)


def _active_strategy(
    strategy_id: str = "strat-mom-v3",
    *,
    april_empty: bool = False,
) -> StrategySpec:
    draft = StrategySpec(
        strategy_id=strategy_id,
        version=1,
        name="Momentum V3",
        universe=UniverseMaskBlock(
            asset_class="stock",
            min_listing_days=60,
            exclude_one_word_limit=False,
        ),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="mom5",
                    expression="ts_pct_change(eq.close, 5)",
                    weight=1.0,
                ),
            ),
            top_k=2,
        ),
        regime=RegimeExitBlock(april_small_cap_empty=april_empty),
        allocation=AllocationRebalanceBlock(enter_rank=2, exit_rank=3),
        execution=ExecutionAssumptionsBlock(price_mode="next_open"),
        created_at=_NOW,
        updated_at=_NOW,
    )
    return activate_strategy(draft, now=_NOW, auto_follow_paper=True)


def test_wave2_signal_generation_and_paper_auto_follow_next_open_vs_vwap_idempotent(
    tmp_path: Path,
) -> None:
    """Wave 2 emits signals on T and settles Paper auto-follow deterministically."""
    days = _trading_days(date(2026, 2, 2), 35)
    signal_day = days[-2]
    exec_day = days[-1]

    (
        automation,
        strategy_store,
        signal_store,
        journal,
        _paper_store,
        pools,
    ) = _build_env(tmp_path, days=days, one_word_stock4_day=signal_day)
    try:
        spec = _active_strategy()
        strategy_store.save(spec)

        _create_funded_paper_account(
            journal, account_id="paper-open", trade_date=days[0]
        )
        _create_funded_paper_account(
            journal, account_id="paper-vwap", trade_date=days[0]
        )

        automation.configure_paper_auto_follow(
            account_id="paper-open",
            strategy_id=spec.strategy_id,
            auto_follow=True,
            price_mode="next_open",
            slippage_bps=0.0,
        )
        automation.configure_paper_auto_follow(
            account_id="paper-vwap",
            strategy_id=spec.strategy_id,
            auto_follow=True,
            price_mode="next_vwap",
            slippage_bps=0.0,
        )

        # Day T post-close: emit signal package for intended_trade_date = exec_day
        receipt_t = automation.on_eod_signal_ready(signal_day)
        assert len(receipt_t.generated_packages) == 1
        pkg = receipt_t.generated_packages[0]
        assert pkg.signal_date == signal_day
        assert pkg.intended_trade_date == exec_day
        assert len(pkg.items) == 2
        # Top-2 momentum stocks are Stock4 and Stock3
        assert {item.instrument_id for item in pkg.items} == {3, 4}
        # Minefield flag on Stock4 (is_one_word_limit=True on signal_day) is captured.
        stock4_item = next(item for item in pkg.items if item.instrument_id == 4)
        assert stock4_item.is_one_word_limit is True
        assert signal_store.list_by_date(signal_day) == (pkg,)

        # Day T+1 post-close: settle mechanical auto-follow for both Paper accounts
        receipt_t1 = automation.on_eod_signal_ready(exec_day)
        by_acct = {r.account_id: r for r in receipt_t1.paper_receipts}
        assert by_acct["paper-open"].filled_count == 2
        assert by_acct["paper-vwap"].filled_count == 2

        # Verify next_vwap fills strictly above next_open (vwap = 1.02 * open).
        open_buys = [
            e
            for e in journal.list_events("paper-open")
            if e.event_type is AccountEventType.BUY
        ]
        vwap_buys = [
            e
            for e in journal.list_events("paper-vwap")
            if e.event_type is AccountEventType.BUY
        ]
        assert len(open_buys) == 2
        assert len(vwap_buys) == 2
        open_px_by_iid = {
            int(e.instrument_id): e.price for e in open_buys if e.instrument_id
        }
        vwap_px_by_iid = {
            int(e.instrument_id): e.price for e in vwap_buys if e.instrument_id
        }
        for iid in (3, 4):
            assert vwap_px_by_iid[iid] > open_px_by_iid[iid]

        # Idempotent replay yields identical ledger_hash and zero duplicate events.
        rebuilder = AccountLedgerRebuilder()
        acct_open = journal.get_account("paper-open")
        assert acct_open is not None
        snap_before = rebuilder.rebuild(
            account=acct_open,
            events=journal.list_events("paper-open"),
            as_of=exec_day.isoformat(),
        )
        replay_receipt = automation.run_paper_auto_follow(
            account_id="paper-open",
            trade_date=exec_day,
        )
        assert replay_receipt.filled_count == 0
        assert replay_receipt.deferred_count == 0
        assert replay_receipt.rejected_count == 0
        assert replay_receipt.skipped_reason == "already_executed"
        snap_after = rebuilder.rebuild(
            account=acct_open,
            events=journal.list_events("paper-open"),
            as_of=exec_day.isoformat(),
        )
        assert snap_after.ledger_hash == snap_before.ledger_hash
        assert len(journal.list_events("paper-open")) == 3  # opening + 2 buys only
    finally:
        for pool in pools:
            pool.close_all()


@pytest.mark.integration
def test_paper_waits_for_settlement_calendar_before_starting_session(
    tmp_path: Path,
) -> None:
    days = _trading_days(date(2026, 2, 2), 35)
    friday = days[-1]
    tuesday = friday + timedelta(days=4)
    automation, strategies, _, journal, paper, pools = _build_env(tmp_path, days=days)
    try:
        strategy = _active_strategy()
        strategies.save(strategy)
        account = "paper-holiday"
        _create_funded_paper_account(journal, account_id=account, trade_date=days[0])
        automation.configure_paper_auto_follow(
            account_id=account, strategy_id=strategy.strategy_id, auto_follow=True
        )
        automation.generate_signal_package(strategy, signal_date=days[-2])
        opening = journal.list_events(account)
        # Friday has a due package. Monday is closed and Tuesday is not known yet.
        calendar = ReferenceStore(tmp_path / "state")
        calendar.upsert_trading_calendar("SSE", [(friday + timedelta(days=3), False)])
        with pytest.raises(AppProcessError, match="交易日历"):
            automation.run_paper_auto_follow(account_id=account, trade_date=friday)
        assert journal.list_events(account) == opening
        assert paper.list_sessions(account) == ()

        calendar.upsert_trading_calendar("SSE", [(tuesday, True)])
        filled = automation.run_paper_auto_follow(account_id=account, trade_date=friday)
        assert filled.filled_count == 2
        settled = journal.list_events(account)
        assert [
            e.settlement_date for e in settled if e.event_type is AccountEventType.BUY
        ] == [tuesday.isoformat()] * 2
        replay = automation.run_paper_auto_follow(account_id=account, trade_date=friday)
        assert replay.skipped_reason == "already_executed"
        assert len(paper.list_sessions(account)) == 1
        assert len(paper.list_executions(filled.session_id)) == 2
        assert journal.list_events(account) == settled
    finally:
        for pool in pools:
            pool.close_all()


def test_wave2_full_allocation_cost_reserve_and_risk_parity_overlay(
    tmp_path: Path,
) -> None:
    """Full-allocation cash_target=0 fills without insufficient_cash & ERC runs."""
    days = _trading_days(date(2026, 2, 2), 35)
    signal_day = days[-3]
    exec_day = days[-2]
    automation, strategy_store, _sig_store, journal, paper_store, pools = _build_env(
        tmp_path, days=days
    )
    try:
        erc_spec = StrategySpec(
            strategy_id="strat-erc-full",
            version=1,
            name="ERC Full Allocation",
            universe=UniverseMaskBlock(
                asset_class="stock",
                exclude_st=True,
                exclude_suspended=True,
                min_listing_days=60,
                exclude_one_word_limit=False,
            ),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="mom5", expression="ts_pct_change(eq.close, 5)"
                    ),
                ),
                top_k=4,
            ),
            regime=RegimeExitBlock(),
            allocation=AllocationRebalanceBlock(
                allocation_method="risk_parity",
                enter_rank=4,
                exit_rank=4,
                cash_target=0.0,
                max_single_weight=0.5,
            ),
            execution=ExecutionAssumptionsBlock(),
            state="active",
            auto_follow_paper=True,
            paper_price_mode="next_open",
            created_at=_NOW,
            updated_at=_NOW,
        )
        strategy_store.save(erc_spec)

        # Open a 100k PAPER account with slippage_bps=2.0 on full allocation!
        acct = AccountDefinition(
            account_id="paper-full-alloc",
            kind=AccountKind.PAPER,
            name="Full Alloc Paper",
            opened_at=_NOW,
        )
        journal.create_account(acct)
        journal.append(
            create_account_event(
                account=acct,
                draft=AccountEventDraft(
                    event_id="evt-open-full",
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date=days[0].isoformat(),
                    settlement_date=days[0].isoformat(),
                    recorded_at=_NOW,
                    idempotency_key="open-full",
                    actor="test",
                    source=AccountEventSource.PAPER_ENGINE,
                    gross_amount=Decimal("100000"),
                    net_cash=Decimal("100000"),
                ),
            )
        )
        automation.configure_paper_auto_follow(
            account_id="paper-full-alloc",
            strategy_id="strat-erc-full",
            auto_follow=True,
            price_mode="next_open",
            slippage_bps=2.0,
        )

        # Day T: emits ERC-weighted targets summing <= 1.0
        pkg = automation.generate_signal_package(erc_spec, signal_date=signal_day)
        assert len(pkg.items) == 4
        assert sum(i.target_weight for i in pkg.items) <= 1.0001

        # Day T+1: full-allocation buys reserve slippage/fees -> ZERO rejected!
        run1 = automation.run_paper_auto_follow(
            account_id="paper-full-alloc", trade_date=exec_day
        )
        assert run1.rejected_count == 0
        assert run1.filled_count == 4
        execs_after_run1 = len(paper_store.list_executions(run1.session_id))

        # Retry on same trade_date is strictly idempotent (0 fills, 0 deferred).
        run2 = automation.run_paper_auto_follow(
            account_id="paper-full-alloc", trade_date=exec_day
        )
        assert run2.filled_count == 0
        assert run2.deferred_count == 0
        assert run2.rejected_count == 0
        assert run2.skipped_reason == "already_executed"
        assert len(paper_store.list_executions(run1.session_id)) == execs_after_run1

        # Block 3 defensive_cash emits empty risk-off package.
        def_spec = StrategySpec(
            strategy_id="strat-defensive",
            version=1,
            name="Defensive Cash",
            universe=erc_spec.universe,
            alpha=erc_spec.alpha,
            regime=RegimeExitBlock(macro_regime_filter="defensive_cash"),
            allocation=erc_spec.allocation,
            execution=erc_spec.execution,
            state="active",
            created_at=_NOW,
            updated_at=_NOW,
        )
        def_pkg = automation.generate_signal_package(def_spec, signal_date=signal_day)
        assert def_pkg.regime_active is False
        assert def_pkg.items == ()
    finally:
        for pool in pools:
            pool.close_all()


def test_wave2_april_small_cap_empty_rule(tmp_path: Path) -> None:
    """april_small_cap_empty=True yields empty holdings when trade date is in April."""
    days = _trading_days(date(2026, 3, 2), 25)
    # Find last March trading day whose next session falls in April
    march_last = max(d for d in days if d.month == 3)
    april_first = min(d for d in days if d.month == 4)
    assert april_first > march_last

    automation, strategy_store, _sig_store, _journal, _paper, pools = _build_env(
        tmp_path, days=days
    )
    try:
        spec = _active_strategy("strat-april-empty", april_empty=True)
        strategy_store.save(spec)
        pkg = automation.generate_signal_package(spec, signal_date=march_last)
        assert pkg.intended_trade_date.month == 4
        assert pkg.items == ()
        assert pkg.regime_active is False
        assert pkg.regime_note == "april_small_cap_empty_rule_active"
    finally:
        for pool in pools:
            pool.close_all()


@pytest.mark.pit
def test_wave2_signal_generation_pit_future_sentinel(tmp_path: Path) -> None:
    """Mutating equity_daily after signal_date MUST NOT change emitted signals."""
    days = _trading_days(date(2026, 2, 2), 35)
    signal_day = days[-5]

    auto_base, strat_base, _, _, _, pools_base = _build_env(
        tmp_path / "base", days=days, mutate_future_day=None
    )
    auto_mut, strat_mut, _, _, _, pools_mut = _build_env(
        tmp_path / "mutated", days=days, mutate_future_day=signal_day
    )
    try:
        spec = _active_strategy("strat-pit-sentinel")
        strat_base.save(spec)
        strat_mut.save(spec)

        pkg_base = auto_base.generate_signal_package(spec, signal_date=signal_day)
        pkg_mut = auto_mut.generate_signal_package(spec, signal_date=signal_day)

        assert len(pkg_base.items) == 2
        assert pkg_mut.items == pkg_base.items
        assert pkg_mut.spec_hash == pkg_base.spec_hash
    finally:
        for pool in (*pools_base, *pools_mut):
            pool.close_all()
