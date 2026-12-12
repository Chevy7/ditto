"""Lake v2 inputs reach reviewed targets, actual Paper fills and restart recovery."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.commands.paper_session import PaperSessionCommandHandler
from ditto_application.etf_paper_contracts import (
    ETFPaperExecutionRequest,
    ETFPaperHandoffRequest,
)
from ditto_application.etf_paper_execution import ETFPaperExecution
from ditto_application.etf_paper_handoff import ETFPaperHandoff
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
)
from ditto_application.lake_market import LakeMarketReader
from ditto_application.processes.execution.manual_sizing import (
    AShareTradeDateResolver,
    ManualSizingService,
)
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.signal_package import SignalPackagePublisher
from ditto_application.processes.execution.signal_snapshot import (
    PositionReader,
    SignalSnapshotProcess,
)
from ditto_application.processes.portfolio.etf_allocation import (
    ETFAllocationCommand,
    ETFAllocationReviewRequest,
    ETFPaperAuthorizationRequest,
)
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.etf_paper_execution_facts import (
    PublishedETFPaperExecutionFacts,
)
from ditto_application.queries.etf_paper_handoff_facts import (
    PublishedETFPaperHandoffFacts,
)
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_execution.paper.session import PaperSessionConflictError
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from packages.application.tests.integration.test_etf_allocation import (
    _candidate,
    _request,
)
from packages.application.tests.integration.test_published_paper_inputs import (
    CUTOFF,
    IID_1,
    IID_2,
    seed_etf_paper_lake,
)
from packages.application.tests.integration.test_signal_package_atomicity import _stores
from packages.application.tests.lake_v2_test_support import write_etf_bars

IID = IID_1
EXECUTION = CUTOFF + timedelta(days=1)


def _seed(journal: SqliteAccountEventJournal) -> None:
    account = journal.create_account(
        AccountDefinition(
            account_id="paper",
            kind=AccountKind.PAPER,
            name="synthetic Paper",
            opened_at=CUTOFF,
        )
    )
    for kind in (AccountEventType.OPENING_CASH, AccountEventType.OPENING_POSITION):
        holding = kind is AccountEventType.OPENING_POSITION
        journal.append(
            create_account_event(
                account=account,
                draft=AccountEventDraft(
                    event_id=kind.value,
                    event_type=kind,
                    trade_date="2026-01-13",
                    settlement_date="2026-01-13",
                    recorded_at=CUTOFF,
                    idempotency_key=kind.value,
                    actor="test",
                    source=AccountEventSource.PAPER_ENGINE,
                    instrument_id=InstrumentId(IID) if holding else None,
                    quantity=Decimal(100) if holding else Decimal(0),
                    price=Decimal(10) if holding else Decimal(0),
                    gross_amount=Decimal(1000) if holding else Decimal(10000),
                ),
            )
        )


@contextmanager
def _environment(tmp_path: Path, lake_market: LakeMarketReader):
    pool, trade, artifacts = _stores(tmp_path)
    try:
        with (
            SqlitePaperSessionStore(str(tmp_path / "paper.sqlite")) as sessions,
            SqliteAccountEventJournal(str(tmp_path / "paper.sqlite")) as journal,
        ):
            metadata = MagicMock(spec=MetadataQueryFacade)
            metadata.list_etf_candidates.return_value = [
                _candidate(IID),
                _candidate(IID_2),
            ]
            allocations = ETFAllocationCommand(metadata, artifacts)
            packages = SignalPackagePublisher(
                snapshot_process=SignalSnapshotProcess(
                    position_reader=MagicMock(spec=PositionReader),
                    sizing_service=ManualSizingService(),
                ),
                intent_port=trade,
                fill_port=trade,
                artifact_service=artifacts,
                lake_market=lake_market,
                date_resolver=AShareTradeDateResolver(
                    trading_days=(), lake_market=lake_market
                ),
            )
            ledger = AccountLedgerQuery(journal=journal)
            facts = PublishedETFPaperExecutionFacts(
                lake_market=lake_market, ledger=ledger
            )
            operator = OperatePaperSession(store=sessions, account_journal=journal)
            yield SimpleNamespace(
                journal=journal,
                sessions=sessions,
                packages=packages,
                allocations=allocations,
                ledger=ledger,
                handoff=ETFPaperHandoff(
                    allocations=allocations,
                    facts=PublishedETFPaperHandoffFacts(
                        lake_market=lake_market, ledger=ledger
                    ),
                    packages=packages,
                    sessions=PaperSessionCommandHandler(
                        store=sessions, account_journal=journal, clock=lambda: CUTOFF
                    ),
                ),
                execution=ETFPaperExecution(
                    allocations=allocations,
                    packages=packages,
                    sessions=sessions,
                    facts=facts,
                    operator=operator,
                ),
                facts=facts,
                operator=operator,
            )
    finally:
        pool.close_all()


def _handoff(
    env,
    identity: str,
    *,
    rotation: bool = False,
    cutoff: datetime = CUTOFF,
) -> ETFPaperExecutionRequest:
    version = env.allocations.save(
        replace(
            _request(),
            asof="2026-01-13",
            knowledge_cutoff=CUTOFF.isoformat(),
            instrument_ids=(IID_2,) if rotation else (IID,),
            cash_weight=Decimal("0.5"),
        )
    )
    for action in ("submit", "approve"):
        env.allocations.review(
            ETFAllocationReviewRequest(
                allocation_id="demo",
                version_id=version.version_id,
                action=action,
                actor="test",
                reason="synthetic reviewed target",
                idempotency_key=action,
            )
        )
    authorization = env.allocations.authorize_paper(
        ETFPaperAuthorizationRequest(
            allocation_id="demo",
            version_id=version.version_id,
            account_id="paper",
            session_id="session",
            intended_trade_date="2026-01-14",
            actor="test",
            reason="synthetic approval",
            idempotency_key="authorize",
        )
    )
    request = ETFPaperHandoffRequest(
        allocation_id="demo",
        version_id=version.version_id,
        authorization_id=authorization.artifact_id,
        account_id="paper",
        session_id="session",
        idempotency_key="handoff",
        signal_date="2026-01-13",
        decision_date=cutoff.date().isoformat(),
        intended_trade_date="2026-01-14",
        knowledge_cutoff=cutoff,
        data_version_id=identity,
    )
    env.handoff.handoff(request)
    return ETFPaperExecutionRequest(
        allocation_id="demo",
        version_id=version.version_id,
        authorization_id=authorization.artifact_id,
        account_id="paper",
        session_id="session",
        signal_date="2026-01-13",
        intended_trade_date="2026-01-14",
        execution_cutoff=EXECUTION,
        data_version_id=identity,
        idempotency_key="execute",
    )


@pytest.mark.integration
@pytest.mark.pit
def test_published_paper_fills_and_recovers_receipt_after_restart(
    tmp_path: Path,
) -> None:
    fx, signal = seed_etf_paper_lake(tmp_path, day_14_close=10.1)
    with _environment(tmp_path, fx.lake_market) as env:
        _seed(env.journal)
        request = _handoff(env, signal)
        facts = env.facts.resolve(
            request,
            instrument_id=IID,
            signal_data_version_id=signal,
            signal_cutoff=CUTOFF,
            valuation_cutoff=CUTOFF,
        )
        assert (
            facts.signal_nav,
            facts.signal_reference_price,
            facts.execution_market.close,
        ) == (11000.0, 10.0, 10.1)
        assert facts.settlement_date == "2026-01-15"
        first = env.execution.execute(request)
        assert len(first) == 1
        assert first[0].status == "filled"
        event = env.journal.list_events("paper")[-1]
        snapshot = env.ledger.get_paper(account_id="paper", as_of="2026-01-14").snapshot
        assert snapshot.positions[0].quantity == 500
        assert (
            snapshot.cash.available == Decimal(10000) - event.gross_amount - event.fees
        )
        assert len(env.journal.list_events("paper")) == 3

    # Restarted environment replays the saved receipt idempotently without
    # new ledger writes.
    with _environment(tmp_path, fx.lake_market) as env:
        assert env.execution.execute(request) == first
        assert len(env.journal.list_events("paper")) == 3
        assert len(env.sessions.list_executions("session")) == 1


@pytest.mark.integration
@pytest.mark.pit
def test_published_paper_refuses_pre_close_execution_cutoff_before_money_event(
    tmp_path: Path,
) -> None:
    fx, signal = seed_etf_paper_lake(tmp_path, day_14_close=10.1)
    with _environment(tmp_path, fx.lake_market) as env:
        _seed(env.journal)
        request = _handoff(env, signal)
        # 2026-01-14 06:00 UTC = 14:00 Asia/Shanghai (PRE_OPEN / before 15:00 close)
        too_early = replace(request, execution_cutoff=EXECUTION - timedelta(hours=2))
        with pytest.raises(AppCommandError, match="market close"):
            env.execution.execute(too_early)
        assert len(env.journal.list_events("paper")) == 2
        assert env.sessions.list_executions("session") == ()


@pytest.mark.integration
@pytest.mark.pit
def test_partial_rotation_cannot_write_before_later_receipt_conflict(
    tmp_path: Path,
) -> None:
    fx, initial = seed_etf_paper_lake(
        tmp_path, day_14_close=10.1, day_14_suspend_first=True
    )
    with _environment(tmp_path, fx.lake_market) as env:
        _seed(env.journal)
        request = _handoff(env, initial, rotation=True)
        result = env.execution.execute(request)
        assert [row.status for row in result] == ["deferred", "filled"]
        before = env.journal.list_events("paper")
        receipts = env.sessions.list_executions("session")
        # Write a second Lake generation so data_version_id changes -> payload conflict.
        write_etf_bars(
            fx.writer,
            pl.DataFrame(
                {
                    "instrument_id": [IID, IID_2],
                    "trade_date": [CUTOFF.date(), CUTOFF.date()],
                    "close": [10.0, 10.0],
                }
            ),
        )
        corrected = fx.lake_market.version_id("etf_daily")
        assert corrected != initial
        with pytest.raises(AppConflictError, match="payload conflict"):
            env.execution.execute(replace(request, data_version_id=corrected))
        assert env.journal.list_events("paper") == before
        assert env.sessions.list_executions("session") == receipts


@pytest.mark.integration
def test_concurrent_fill_publications_pin_one_session_batch(tmp_path: Path) -> None:
    fx, signal = seed_etf_paper_lake(tmp_path, day_14_close=10.1)
    with _environment(tmp_path, fx.lake_market) as env:
        _seed(env.journal)
        request = _handoff(env, signal)
        env.execution.execute(request)
        record = env.sessions.list_executions("session")[0]
        session = env.sessions.get_session("session")
        assert session is not None
    race_path = str(tmp_path / "race.sqlite")
    with SqlitePaperSessionStore(race_path) as store:
        store.create_session(session)
    barrier = Barrier(2)

    def append(number: int):
        with SqlitePaperSessionStore(race_path) as store:
            barrier.wait(timeout=10)
            try:
                return store.append_execution(
                    replace(
                        record,
                        execution_id=f"fill-{number}",
                        idempotency_key=f"order-{number}",
                        request_hash=f"request-{number}",
                        batch_request_hash=f"batch-{number}",
                        ledger_event_id=None,
                    )
                )
            except PaperSessionConflictError:
                return None

    with ThreadPoolExecutor(max_workers=2) as threads:
        outcomes = list(threads.map(append, (1, 2)))
    assert sum(row is not None for row in outcomes) == 1
    with SqlitePaperSessionStore(race_path) as store:
        assert len(store.list_executions("session")) == 1
