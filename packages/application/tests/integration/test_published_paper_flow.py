"""Published inputs reach reviewed targets, actual Paper fills and restart recovery."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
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
from ditto_application.exceptions import AppConflictError, AppProcessError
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
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalDataset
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
    _publication,
)
from packages.application.tests.integration.test_signal_package_atomicity import _stores

IID = 2_000_001
EXECUTION = CUTOFF + timedelta(days=1)


def _seed(journal):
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
def _environment(tmp_path, canonical):
    pool, trade, artifacts = _stores(tmp_path)
    try:
        with (
            SqlitePaperSessionStore(str(tmp_path / "paper.sqlite")) as sessions,
            SqliteAccountEventJournal(str(tmp_path / "paper.sqlite")) as journal,
        ):
            metadata = MagicMock(spec=MetadataQueryFacade)
            metadata.list_etf_candidates.return_value = [
                _candidate(IID),
                _candidate(IID + 1),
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
                canonical_data=canonical,
                date_resolver=AShareTradeDateResolver(
                    trading_days=(), canonical_data=canonical
                ),
            )
            ledger = AccountLedgerQuery(journal=journal)
            facts = PublishedETFPaperExecutionFacts(canonical=canonical, ledger=ledger)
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
                        canonical=canonical, ledger=ledger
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


def _handoff(env, identity, *, rotation=False, cutoff=CUTOFF):
    version = env.allocations.save(
        replace(
            _request(),
            asof="2026-01-13",
            knowledge_cutoff=CUTOFF.isoformat(),
            instrument_ids=(IID + 1,) if rotation else (IID,),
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


def _execution_publication(canonical, datasets, inputs):
    bars = datasets["etf_execution"]
    changed = bars.frame.with_columns(
        pl.when(pl.col("trade_date") == EXECUTION.date())
        .then(10.1)
        .otherwise(pl.col("close"))
        .alias("close"),
        pl.lit(10.2).alias("high"),
    )
    return canonical.publish(
        {
            **datasets,
            "etf_execution": CanonicalDataset(
                changed, bars.date_column, bars.key_columns, bars.time_semantics
            ),
        },
        inputs.model_copy(update={"source_cutoff": EXECUTION}),
    )


@pytest.mark.pit
def test_published_paper_fills_and_recovers_receipt_after_restart(
    tmp_path, monkeypatch
):
    canonical, signal, datasets, inputs = _publication(tmp_path)
    execution = _execution_publication(canonical, datasets, inputs)
    with _environment(tmp_path, canonical) as env:
        _seed(env.journal)
        request = replace(_handoff(env, signal), data_version_id=execution)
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
        ) == (11000, 10, 10.1)
        assert facts.settlement_date == "2026-01-15"
        # Latest switches before execution; the two explicit publications remain fixed.
        canonical.publish(datasets, inputs.model_copy(update={"code_hash": "f" * 64}))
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
    # Reopen every store and canonical service. A saved receipt may be replayed
    # after revocation, but no new money event may consume the revoked input.
    fresh = CanonicalDataService(tmp_path / "canonical")
    fresh.revoke(execution, "later data correction")
    with _environment(tmp_path, fresh) as env:
        assert env.execution.execute(request) == first
        assert len(env.journal.list_events("paper")) == 3
        assert len(env.sessions.list_executions("session")) == 1


@pytest.mark.parametrize(
    "failure", ["signal_future", "execution_future", "revoked_during_sizing"]
)
def test_published_paper_refuses_invalid_inputs_before_money_event(
    tmp_path, monkeypatch, failure
):
    canonical, signal, datasets, inputs = _publication(tmp_path)
    execution = _execution_publication(canonical, datasets, inputs)
    with _environment(tmp_path, canonical) as env:
        _seed(env.journal)
        request = replace(_handoff(env, signal), data_version_id=execution)
        if failure == "revoked_during_sizing":
            original = env.execution._governed_quantity

            def revoke(*args):
                result = original(*args)
                canonical.revoke(execution, "revoked during sizing")
                return result

            monkeypatch.setattr(env.execution, "_governed_quantity", revoke)
            with pytest.raises(ValueError, match="revoked"):
                env.execution.execute(request)
        elif failure == "signal_future":
            with pytest.raises(AppProcessError, match="future"):
                env.facts.resolve(
                    request,
                    instrument_id=IID,
                    signal_data_version_id=execution,
                    signal_cutoff=CUTOFF,
                    valuation_cutoff=CUTOFF,
                )
        else:
            invalid = replace(
                request, execution_cutoff=EXECUTION - timedelta(microseconds=1)
            )
            with pytest.raises(AppProcessError, match="future"):
                env.execution.execute(invalid)
        assert len(env.journal.list_events("paper")) == 2
        assert env.sessions.list_executions("session") == ()


@pytest.mark.pit
def test_partial_rotation_cannot_write_before_later_receipt_conflict(tmp_path):
    canonical, signal, datasets, inputs = _publication(tmp_path)
    corrected = _execution_publication(canonical, datasets, inputs)
    bars = datasets["etf_execution"]
    frame = bars.frame.with_columns(
        pl.when(pl.col("instrument_id") == IID)
        .then(0.0)
        .otherwise(pl.col("volume"))
        .alias("volume"),
        pl.when(pl.col("instrument_id") == IID)
        .then(0.0)
        .otherwise(pl.col("amount"))
        .alias("amount"),
    )
    initial = canonical.publish(
        {
            **datasets,
            "etf_execution": CanonicalDataset(
                frame, bars.date_column, bars.key_columns, bars.time_semantics
            ),
        },
        inputs.model_copy(update={"source_cutoff": EXECUTION}),
    )
    with _environment(tmp_path, canonical) as env:
        _seed(env.journal)
        request = replace(_handoff(env, signal, rotation=True), data_version_id=initial)
        result = env.execution.execute(request)
        assert [row.status for row in result] == ["deferred", "filled"]
        before = env.journal.list_events("paper")
        receipts = env.sessions.list_executions("session")
        with pytest.raises(AppConflictError, match="payload conflict"):
            env.execution.execute(replace(request, data_version_id=corrected))
        assert env.journal.list_events("paper") == before
        assert env.sessions.list_executions("session") == receipts


def test_concurrent_fill_publications_pin_one_session_batch(tmp_path):
    canonical, signal, datasets, inputs = _publication(tmp_path)
    execution = _execution_publication(canonical, datasets, inputs)
    with _environment(tmp_path, canonical) as env:
        _seed(env.journal)
        request = replace(_handoff(env, signal), data_version_id=execution)
        env.execution.execute(request)
        record = env.sessions.list_executions("session")[0]
        session = env.sessions.get_session("session")
    race_path = str(tmp_path / "race.sqlite")
    with SqlitePaperSessionStore(race_path) as store:
        store.create_session(session)
    barrier = Barrier(2)

    def append(number):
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


@pytest.mark.pit
def test_production_next_day_knowledge_needs_later_handoff_cutoff(tmp_path):
    canonical, _, datasets, inputs = _publication(tmp_path)
    bars = datasets["etf_execution"]
    datasets["etf_execution"] = CanonicalDataset(
        bars.frame.with_columns(
            (pl.col("trade_date") + timedelta(days=1)).alias("knowledge_date")
        ),
        bars.date_column,
        bars.key_columns,
        bars.time_semantics,
    )
    handoff_cutoff = CUTOFF + timedelta(hours=16)
    signal = canonical.publish(
        datasets, inputs.model_copy(update={"source_cutoff": handoff_cutoff})
    )
    with _environment(tmp_path, canonical) as env:
        _seed(env.journal)
        with pytest.raises(AppProcessError, match="future"):
            _handoff(env, signal)
        # D data becomes knowable on D+1; approval remains bound to the saved
        # D research target, while the handoff records its actual decision day.
        request = _handoff(env, signal, cutoff=handoff_cutoff)
        with pytest.raises(AppProcessError, match="bar"):
            env.execution.execute(request)
        execution_cutoff = CUTOFF + timedelta(hours=40)
        execution = canonical.publish(
            datasets,
            inputs.model_copy(
                update={"source_cutoff": execution_cutoff, "code_hash": "7" * 64}
            ),
        )
        result = env.execution.execute(
            replace(
                request, data_version_id=execution, execution_cutoff=execution_cutoff
            )
        )
        assert [row.status for row in result] == ["filled"]
        assert len(env.journal.list_events("paper")) == 3
