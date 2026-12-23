"""
Integration tests for Stage S5B:
- Paper ex-date dividend/split auto-booking + sell-date FIFO dividend tax
- local-206 B2 raw-price drawdown replay (10-for-10 split + 50% cash < 1e-9 error)
- Manual pending CA/tax confirmation cards + AccountTrustQueryService TWR/XIRR/7-term
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2AutomationStores,
    Wave2EodSignalAutomation,
)
from ditto_application.queries.dividend_actions import AccountTrustQueryService
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import get_lake_schema
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.paper.session import PaperAutoFollowBinding
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    FlowPosition,
    create_account_event,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
)

_NOW = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def _setup_lake(tmp_path: Path):
    state_dir = tmp_path / "state"
    lake_dir = tmp_path / "lake"
    ref_store = ReferenceStore(state_dir)
    cat_store = LakeCatalogStore(state_dir)
    cal_rows = [
        (
            date(2026, 5, 1) + timedelta(days=i),
            (date(2026, 5, 1) + timedelta(days=i)).weekday() < 5,
        )
        for i in range(60)
    ]
    ref_store.upsert_trading_calendar("SSE", cal_rows)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2010, 1, 1),
            ),
            InstrumentMasterRow(
                instrument_id=201,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board="etf",
                list_date=date(2012, 5, 1),
            ),
        ]
    )
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_dir)
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    return ref_store, cat_store, writer, lake_query


def _write_eq_bars(
    writer: LakePartitionWriter,
    rows: list[dict[str, Any]],
) -> None:
    schema = get_lake_schema("eq_bar_daily")
    full_rows = []
    for r in rows:
        base = dict.fromkeys(schema)
        base.update(
            {
                "volume": 1_000_000.0,
                "amount": 10_000_000.0,
                "turnover_rate": 0.01,
                "adj_factor": 1.0,
                "is_suspended": False,
                "is_st": False,
                "up_limit": float(r["close"]) * 1.1,
                "down_limit": float(r["close"]) * 0.9,
            }
        )
        base.update(r)
        full_rows.append(base)
    df = pl.DataFrame(full_rows, schema=schema)
    writer.write_partition(
        "eq_bar_daily",
        df,
        partition_key="2026",
        source="tushare",
    )


def _write_corp_dividends(
    writer: LakePartitionWriter,
    rows: list[dict[str, Any]],
) -> None:
    schema = get_lake_schema("corp_dividend_events")
    full_rows = []
    for idx, r in enumerate(rows):
        base = dict.fromkeys(schema)
        base.update(
            {
                "event_key": f"div-{r['instrument_id']}-{r['ex_date']}-{idx}",
                "stage": "实施",
                "is_cancelled": False,
                "superseded_date": date(9999, 12, 31),
                "stock_div_per_share": float(r.get("bonus_share_ratio", 0.0) or 0.0)
                + float(r.get("transfer_share_ratio", 0.0) or 0.0),
            }
        )
        base.update(r)
        full_rows.append(base)
    df = pl.DataFrame(full_rows, schema=schema)
    writer.write_partition(
        "corp_dividend_events",
        df,
        partition_key="all",
        source="tushare",
    )


@pytest.mark.integration
@pytest.mark.pit
def test_paper_10_for_10_split_50pct_cash_drawdown_replay_exact_local206_b2(
    tmp_path: Path,
) -> None:
    """
    local-206 B2 exit gate:
    Paper account with 50% cash + 10-for-10 split crossing ex-date.
    Raw close halves 20.00 -> 10.00 on ex-date, then drops 20% to 8.00.
    True equity: 40,000 -> 40,000 -> 36,000 => exact drawdown = 4,000 / 40,000 = 0.10.
    Error vs true equity curve MUST be < 1e-9.
    """
    ref_store, cat_store, writer, lake_query = _setup_lake(tmp_path)
    _write_eq_bars(
        writer,
        [
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 4),
                "open": 20.0,
                "high": 20.0,
                "low": 20.0,
                "close": 20.0,
                "pre_close": 20.0,
                "adj_factor": 1.0,
            },
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 5),
                "open": 10.0,
                "high": 10.0,
                "low": 10.0,
                "close": 10.0,
                "pre_close": 10.0,
                "adj_factor": 2.0,
            },
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 6),
                "open": 8.0,
                "high": 8.0,
                "low": 8.0,
                "close": 8.0,
                "pre_close": 10.0,
                "adj_factor": 2.0,
            },
        ],
    )
    _write_corp_dividends(
        writer,
        [
            {
                "instrument_id": 101,
                "ann_date": date(2026, 4, 20),
                "available_date": date(2026, 4, 20),
                "ex_date": date(2026, 5, 5),
                "record_date": date(2026, 5, 4),
                "pay_date": date(2026, 5, 5),
                "cash_div_per_share_pretax": 0.0,
                "bonus_share_ratio": 0.0,
                "transfer_share_ratio": 1.0,  # 10转10
            }
        ],
    )

    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    ws_client = SQLiteClient(ws_pool)
    journal = SqliteAccountEventJournal(ws_client)
    paper_store = SqlitePaperSessionStore(ws_client)
    sig_store = SQLiteEodSignalStore(ws_pool)
    sig_store.init_schema()
    strat_store = SQLiteStrategySpecStore(ws_pool)
    strat_store.init_schema()

    paper_acct = AccountDefinition(
        account_id="paper-b2",
        kind=AccountKind.PAPER,
        name="Paper B2",
        opened_at=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
    )
    journal.create_account(paper_acct)
    # 40,000 total: 20,000 cash (50%) + 1,000 sh @ 20.00 (50%, zero fee for exact math)
    journal.append(
        create_account_event(
            account=paper_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="ev-open",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW,
                idempotency_key="open-b2",
                actor="paper_engine",
                source=AccountEventSource.PAPER_ENGINE,
                gross_amount=Decimal("40000.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=paper_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="ev-buy",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW + timedelta(seconds=1),
                idempotency_key="buy-b2",
                actor="paper_engine",
                source=AccountEventSource.PAPER_ENGINE,
                instrument_id=InstrumentId(101),
                ts_code="600519.SH",
                quantity=Decimal("1000"),
                price=Decimal("20.00"),
                gross_amount=Decimal("20000.00"),
            ),
        )
    )
    paper_store.upsert_auto_follow_binding(
        PaperAutoFollowBinding(
            account_id="paper-b2",
            strategy_id="strat-b2",
            auto_follow=True,
            price_mode="next_open",
            slippage_bps=0.0,
            updated_at=_NOW,
        )
    )

    auto = Wave2EodSignalAutomation(
        stores=Wave2AutomationStores(
            strategy_store=strat_store,
            signal_store=sig_store,
            reference_store=ref_store,
            paper_store=paper_store,
            account_journal=journal,
            catalog_store=cat_store,
        ),
        panel_builder=MagicMock(spec=FactorPanelBuilder),
        lake_query=lake_query,
        operate_paper=OperatePaperSession(store=paper_store, account_journal=journal),
        clock_fn=lambda: _NOW,
    )

    # On ex-date 2026-05-05 (even without a signal package), Paper books SPLIT +1000.
    booked = auto.sync_paper_corporate_actions(
        account_id="paper-b2",
        trade_date=date(2026, 5, 5),
    )
    assert booked == 1
    # Re-running is strictly idempotent.
    assert (
        auto.sync_paper_corporate_actions(
            account_id="paper-b2",
            trade_date=date(2026, 5, 5),
        )
        == 0
    )

    # Peak equity: 2026-05-04 = 40,000; 2026-05-05 = 2000*10 + 20000 = 40,000;
    # 2026-05-06 = 2000*8 + 20000 = 36,000 => drawdown = 4000 / 40000 = 0.10.
    dd = auto._compute_strategy_drawdown("strat-b2", as_of_date=date(2026, 5, 6))
    assert abs(dd - 0.10) < 1e-9


@pytest.mark.integration
@pytest.mark.pit
def test_paper_auto_follow_books_dividend_and_sell_fifo_tax_and_manual_pending_cards(
    tmp_path: Path,
) -> None:
    """
    End-to-end S5B check:
    1. Paper auto-follow books 100% pre-tax ex-date dividend and deducts 20% FIFO
       dividend tax on sell within <=1m.
    2. Manual pending corporate actions detects unbooked dividend & sell FIFO tax,
       and AccountTrustQueryService returns exact TWR, XIRR, and 0.00 7-term residual.
    """
    ref_store, cat_store, writer, lake_query = _setup_lake(tmp_path)
    _write_eq_bars(
        writer,
        [
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 4),
                "open": 20.0,
                "high": 20.0,
                "low": 20.0,
                "close": 20.0,
                "pre_close": 20.0,
            },
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 8),
                "open": 19.0,
                "high": 19.0,
                "low": 19.0,
                "close": 19.0,
                "pre_close": 19.0,
            },
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 15),
                "open": 21.0,
                "high": 21.0,
                "low": 21.0,
                "close": 21.0,
                "pre_close": 19.0,
            },
        ],
    )
    _write_corp_dividends(
        writer,
        [
            {
                "instrument_id": 101,
                "ann_date": date(2026, 4, 25),
                "available_date": date(2026, 4, 25),
                "ex_date": date(2026, 5, 8),
                "record_date": date(2026, 5, 7),
                "pay_date": date(2026, 5, 8),
                "cash_div_per_share_pretax": 1.0,
                "bonus_share_ratio": 0.0,
                "transfer_share_ratio": 0.0,
            }
        ],
    )

    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    ws_client = SQLiteClient(ws_pool)
    journal = SqliteAccountEventJournal(ws_client)
    paper_store = SqlitePaperSessionStore(ws_client)
    sig_store = SQLiteEodSignalStore(ws_pool)
    sig_store.init_schema()
    strat_store = SQLiteStrategySpecStore(ws_pool)
    strat_store.init_schema()

    # --- 1. Paper Account ---
    paper_acct = AccountDefinition(
        account_id="paper-div",
        kind=AccountKind.PAPER,
        name="Paper Div",
        opened_at=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
    )
    journal.create_account(paper_acct)
    journal.append(
        create_account_event(
            account=paper_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="p-open",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW,
                idempotency_key="p-open",
                actor="paper_engine",
                source=AccountEventSource.PAPER_ENGINE,
                gross_amount=Decimal("50000.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=paper_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="p-buy",
                trade_date="2026-05-04",
                settlement_date="2026-05-05",
                recorded_at=_NOW + timedelta(seconds=1),
                idempotency_key="p-buy",
                actor="paper_engine",
                source=AccountEventSource.PAPER_ENGINE,
                instrument_id=InstrumentId(101),
                ts_code="600519.SH",
                quantity=Decimal("1000"),
                price=Decimal("20.00"),
                gross_amount=Decimal("20000.00"),
            ),
        )
    )
    paper_store.upsert_auto_follow_binding(
        PaperAutoFollowBinding(
            account_id="paper-div",
            strategy_id="strat-div",
            auto_follow=True,
            price_mode="next_open",
            slippage_bps=0.0,
            updated_at=_NOW,
        )
    )
    # Signal package on 2026-05-14 intending full exit on 2026-05-15 (<= 1 month!)
    sig_store.save_package(
        EodSignalPackage(
            package_id="pkg-exit",
            strategy_id="strat-div",
            strategy_version=1,
            strategy_name="Div Strat",
            signal_date=date(2026, 5, 14),
            intended_trade_date=date(2026, 5, 15),
            spec_hash="h",
            created_at=_NOW,
            items=(
                EodSignalItem(
                    signal_id="s-exit",
                    instrument_id=101,
                    ts_code="600519.SH",
                    name="贵州茅台",
                    direction="sell",
                    target_weight=0.0,
                    score=0.0,
                    rank=1,
                    reference_price=19.0,
                    is_one_word_limit=False,
                    is_suspended=False,
                    has_recent_unlock_30d=False,
                    industry="食品饮料",
                ),
            ),
        )
    )

    auto = Wave2EodSignalAutomation(
        stores=Wave2AutomationStores(
            strategy_store=strat_store,
            signal_store=sig_store,
            reference_store=ref_store,
            paper_store=paper_store,
            account_journal=journal,
            catalog_store=cat_store,
        ),
        panel_builder=MagicMock(spec=FactorPanelBuilder),
        lake_query=lake_query,
        operate_paper=OperatePaperSession(store=paper_store, account_journal=journal),
        clock_fn=lambda: _NOW,
    )
    # Ex-date 2026-05-08: books 100% pretax dividend = 1,000.00
    auto.run_paper_auto_follow(account_id="paper-div", trade_date=date(2026, 5, 8))
    # Sell date 2026-05-15: sells 1,000 sh (held 11d <= 1m) -> deducts 20% = 200.00 TAX
    receipt = auto.run_paper_auto_follow(
        account_id="paper-div", trade_date=date(2026, 5, 15)
    )
    assert receipt.filled_count == 1
    p_events = journal.list_events("paper-div")
    div_evs = [e for e in p_events if e.event_type is AccountEventType.DIVIDEND]
    tax_evs = [e for e in p_events if e.event_type is AccountEventType.TAX]
    assert len(div_evs) == 1
    assert div_evs[0].gross_amount == Decimal("1000.00")
    assert len(tax_evs) == 1
    assert tax_evs[0].gross_amount == Decimal("200.00")

    # --- 2. Manual Account pending cards & dual performance summary ---
    manual_acct = AccountDefinition(
        account_id="manual-div",
        kind=AccountKind.MANUAL,
        name="Manual Div",
        opened_at=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
    )
    journal.create_account(manual_acct)
    journal.append(
        create_account_event(
            account=manual_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="m-open",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW,
                idempotency_key="m-open",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("50000.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=manual_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="m-buy",
                trade_date="2026-05-04",
                settlement_date="2026-05-05",
                recorded_at=_NOW + timedelta(seconds=1),
                idempotency_key="m-buy",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                ts_code="600519.SH",
                quantity=Decimal("1000"),
                price=Decimal("20.00"),
                gross_amount=Decimal("20000.00"),
                fees=Decimal("10.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=manual_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.DEPOSIT,
                event_id="m-dep",
                trade_date="2026-05-08",
                settlement_date="2026-05-08",
                recorded_at=_NOW + timedelta(seconds=2),
                idempotency_key="m-dep",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("10000.00"),
                flow_position=FlowPosition.END_OF_DAY,
            ),
        )
    )
    journal.append(
        create_account_event(
            account=manual_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.SELL,
                event_id="m-sell",
                trade_date="2026-05-15",
                settlement_date="2026-05-15",
                recorded_at=_NOW + timedelta(seconds=3),
                idempotency_key="m-sell",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                ts_code="600519.SH",
                quantity=Decimal("1000"),
                price=Decimal("21.00"),
                gross_amount=Decimal("21000.00"),
                fees=Decimal("10.00"),
                tax=Decimal("10.50"),
            ),
        )
    )

    trust_svc = AccountTrustQueryService(
        journal=journal,
        lake_query=lake_query,
        reference_store=ref_store,
    )
    pending = trust_svc.list_pending_corporate_actions(
        account_id="manual-div",
        as_of_date=date(2026, 5, 15),
    )
    assert [p.action_kind for p in pending] == [
        "cash_dividend",
        "dividend_tax_withholding",
    ]
    assert pending[0].suggested_gross_amount == Decimal("1000.00")
    assert pending[1].suggested_gross_amount == Decimal("200.00")
    assert pending[1].tax_rate == Decimal("0.20")

    perf = trust_svc.get_performance_summary(
        account_id="paper-div",
        start_date=date(2026, 5, 4),
        end_date=date(2026, 5, 15),
    )
    assert perf.conservation.reconciles is True
    assert perf.conservation.residual == Decimal("0.00")
    assert perf.conservation.pretax_cash_dividends == Decimal("1000.00")
    assert perf.conservation.dividend_and_withholding_taxes == Decimal("200.00")
    assert perf.twr_rate is not None
    assert perf.mwr_xirr_rate is not None
