"""Historical identity -> normal DQ/write -> durable provider evidence."""

import base64
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import cast
from unittest.mock import Mock
from zipfile import ZipFile

import ditto_data.catalog.exchange_fund_share as exchange_share
import polars as pl
import pytest
import yaml
from ditto_application.catalog_freshness import (
    completed_covering_snapshot,
    covering_snapshots,
    observed_snapshot_ids,
    source_coverage_evidence,
)
from ditto_application.commands.quality_check import CheckDataQualityHandler
from ditto_application.contracts import CheckDataQualityCommand
from ditto_application.exceptions import AppProcessError
from ditto_application.fund_share_coverage import FundShareCoverage
from ditto_application.processes.ingestion.backfill_manager import (
    BackfillCompletionReaders,
    BackfillManager,
)
from ditto_application.processes.ingestion.data_writer import IngestionDataWriter
from ditto_application.processes.ingestion.historical_members import (
    freeze_membership_intervals,
    freeze_roster,
)
from ditto_application.processes.ingestion.ingestion_evidence import (
    CatalogWriteContext,
    build_evidence_commit_request,
)
from ditto_application.processes.ingestion.post_ingest import process_fetched_data
from ditto_application.processes.ingestion.published_refresh import MarginReadinessQuery
from ditto_application.processes.ingestion.result_handler import IngestionResultHandler
from ditto_application.processes.ingestion.retry_manager import RetryManager
from ditto_application.providers_selection import (
    _index_universe_discovery,
    completed_snapshot_index,
)
from ditto_application.queries.catalog import CatalogQueryFacade
from ditto_application.queries.forward_return_service import ForwardReturnService
from ditto_application.queries.snapshot_readiness import (
    FieldRequirement,
    SnapshotReadinessQuery,
    SnapshotReadinessRequest,
)
from ditto_data.catalog import DataCatalogReader
from ditto_data.catalog.dataset_spec import ETF_DAILY_MARKET_RAW_ROWS
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.snapshot_completion import attests_empty_provider_response
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_observation import (
    SourceObservationArchive,
    source_observation_scope,
)
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.catalog.source_snapshot_store import verify_recovery_payloads
from ditto_data.config.dataset_checksum import dataset_sort_keys
from ditto_data.errors import SourceRateLimitError
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleStatus,
    ingestion_partition_id,
)
from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
from ditto_data.models.ingestion import IngestionStatus
from ditto_data.quality import QualityEngine
from ditto_data.quality.spec import DatasetRules, DQSpec
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.deps import CapitalWriters, FundamentalWriters
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_data.sources.protocols import (
    CapitalFetcher,
    FundamentalFetcher,
    MarketFetcher,
)
from ditto_data.sources.tushare.adapters.capital import CapitalTushareAdapter
from ditto_data.sources.tushare.adapters.etf import ETFTushareAdapter
from ditto_data.sources.tushare.fundamental_source import fetch_margin_trading
from ditto_data.sources.tushare.processors.transformer import TushareDataTransformer
from ditto_data.storage.capital.margin.margin_trading_writer import MarginTradingWriter
from ditto_data.storage.capital.specs import MARGIN_TRADING_SPEC
from ditto_data.storage.fundamental.corporate.corporate_actions_reader import (
    CorporateActionsReader,
)
from ditto_data.storage.fundamental.corporate.corporate_actions_writer import (
    CorporateActionsWriter,
)
from ditto_data.storage.fundamental.corporate.dividend_writer import DividendWriter
from ditto_data.storage.fundamental.financial.balance_sheet_writer import (
    BalanceSheetWriter,
)
from ditto_data.storage.fundamental.financial.cash_flow_writer import CashFlowWriter
from ditto_data.storage.fundamental.financial.income_statement_reader import (
    IncomeStatementReader,
)
from ditto_data.storage.fundamental.financial.income_statement_writer import (
    IncomeStatementWriter,
)
from ditto_data.storage.fundamental.specs import (
    BALANCE_SHEET_SPEC,
    CASH_FLOW_SPEC,
    CORPORATE_ACTIONS_SPEC,
    DIVIDEND_SPEC,
    INCOME_STATEMENT_SPEC,
)
from ditto_kernel.instrument import InstrumentIngestParams
from ditto_platform.foundation import (
    ChecksumCompute,
    OnDuplicate,
    SQLiteClient,
    SQLitePool,
    WriteResult,
)
from ditto_platform.foundation.json_types import JsonValue
from packages.application.tests.integration.test_ingestion_evidence_recovery import (
    _coordinator,
    _MarketSource,
    _pipeline,
)
from packages.application.tests.published_materialization_support import (
    publish_market_inputs,
)
from packages.data.tests.integration.test_historical_identifier import (
    make_historical_metadata,
)


@pytest.fixture
def metadata_db(tmp_path):
    schema = (
        Path(__file__).parents[4] / "packages/data/src/ditto_data/scripts/schema.sql"
    )
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"), schema_path=schema)
    pool.init_schema()
    try:
        yield SQLiteClient(pool)
    finally:
        pool.close()


@pytest.fixture
def service(metadata_db):
    return make_historical_metadata(metadata_db)


@pytest.fixture
def fundamental_store(metadata_db):
    return FundamentalStore(
        Mock(),
        FundamentalWriters(
            balance_sheet=BalanceSheetWriter(BALANCE_SHEET_SPEC, metadata_db),
            income_statement=IncomeStatementWriter(INCOME_STATEMENT_SPEC, metadata_db),
            cash_flow=CashFlowWriter(CASH_FLOW_SPEC, metadata_db),
            dividend=DividendWriter(DIVIDEND_SPEC, metadata_db),
            corporate_actions=CorporateActionsWriter(
                CORPORATE_ACTIONS_SPEC, metadata_db
            ),
        ),
    )


def _quality_checker(*datasets: str) -> CheckDataQualityHandler:
    rules_dir = Path(__file__).parents[4] / "config/default/dq_rules"
    rules = {
        dataset: DatasetRules.model_validate(
            yaml.safe_load((rules_dir / f"{dataset}.yml").read_text())
        )
        for dataset in datasets
    }
    return CheckDataQualityHandler(QualityEngine(DQSpec(datasets=rules)))


@pytest.fixture
def margin_capital(metadata_db):
    metadata_db.execute(
        "INSERT INTO instrument (instrument_id, ticker, exchange, asset_class, "
        "list_date, is_active) VALUES (5, '000001', 'XSHE', 'stock', '2000-01-01', 1)"
    )
    metadata_db.execute(
        "INSERT INTO instrument_mapping (instrument_id, source, source_ticker, "
        "effective_from, is_primary) "
        "VALUES (5, 'tushare', '000001.SZ', '2000-01-01', 1)"
    )
    metadata_db.commit()
    return CapitalStore(
        Mock(),
        CapitalWriters(
            margin_trading=MarginTradingWriter(MARGIN_TRADING_SPEC, metadata_db),
            pledge_ratio=Mock(),
            valuation_metrics=Mock(),
            index_composition=Mock(),
        ),
    )


@pytest.mark.pit
def test_requalify_exact_margin_receipt_without_moving_its_original_cutoff(
    tmp_path, service, margin_capital, time_machine
):
    dataset = "margin_trading"
    day = "2026-11-27"
    frame = pl.DataFrame(
        {
            "source_ticker": ["600247.SH", "000001.SZ"],
            "trade_date": [date(2026, 11, 27)] * 2,
            "knowledge_date": [date(2026, 11, 30)] * 2,
            "effective_from": [date(2026, 11, 30)] * 2,
            "effective_to": [None] * 2,
            "margin_buy_balance": [100.0, 150.0],
            "short_sell_balance": [200.0, 250.0],
            "margin_buy_amount": [30.0, 35.0],
            "short_sell_volume": [40.0, 45.0],
        }
    )
    canonical = frame.with_columns(
        pl.Series("instrument_id", [4, 5]), pl.lit("tushare").alias("source")
    )
    payloads = FilesystemProviderPayloadStore(tmp_path)
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset)
    ) as runtime:
        coordinator, _ = _coordinator(
            runtime, _MarketSource(), service, capital_store=margin_capital
        )
        time_machine.move_to("2026-12-01 09:00:00+08:00", tick=False)
        retained = payloads.retain_payload(
            dataset_id=dataset, source="tushare", payload=frame
        )
        prior = build_evidence_commit_request(
            CatalogWriteContext(
                dataset,
                day,
                "tushare",
                WriteResult(
                    "margin_trading/2026",
                    ChecksumCompute.from_dataframe(
                        canonical, dataset_sort_keys(dataset)
                    ),
                    2,
                    2,
                    False,
                ),
                frame,
                quality_levels=("l1", "l2"),
                provider_payload=retained,
            )
        )
        committer = runtime.context.evidence_committer
        assert committer is not None
        assert committer.commit(prior).completed
        original_id = prior.provider_snapshot.snapshot_id
        reader = SnapshotReadService(
            runtime.ports.snapshot_reader, payloads, runtime.ports.lifecycle_reader
        )
        original = reader.read(original_id).snapshot
        cutoff = datetime.now(UTC)
        margin_capital.save_margin_trading(canonical.head(1))
        time_machine.move_to("2026-12-03 06:00:00+08:00", tick=False)
        with pytest.raises(AppProcessError, match="different values"):
            coordinator.requalify_margin_session(original_id)
        margin_capital.save_margin_trading(canonical.tail(1))

        qualified = coordinator.requalify_margin_session(original_id)

        assert reader.read(original_id).snapshot == original
        contents = reader.read(qualified)
        assert contents.frame.equals(frame)
        assert contents.observed_at is None
        with pytest.raises(ValueError, match="freeze cutoff"):
            reader.read(qualified, completed_before=cutoff)
        assert coordinator.requalify_margin_session(original_id) == qualified
        coverage = source_coverage_evidence(
            runtime.ports.snapshot_reader,
            runtime.ports.lifecycle_reader,
            dataset="margin_trading",
            source="tushare",
            trade_date=day,
        )
        assert coverage.snapshot is not None
        assert coverage.snapshot.snapshot_id == qualified
        assert coverage.latest_observation == original
        acquisition = MarginReadinessQuery(
            runtime.ports.snapshot_reader, runtime.ports.lifecycle_reader, reader.read
        )
        now = datetime.now(UTC)
        report = acquisition.read(
            day, now - timedelta(minutes=1), now + timedelta(minutes=1), cutoff=now
        )
        assert report["on_time"] is False
        assert report["latest_ready"] is False
        observed = observed_snapshot_ids(
            runtime.ports.snapshot_reader,
            runtime.ports.lifecycle_reader,
            dataset_ids=(dataset,),
            knowledge_cutoff=now,
        )
        assert observed == (original_id,)
        without_original = Mock(wraps=runtime.ports.snapshot_reader)
        without_original.get_snapshot.side_effect = lambda identity: (
            contents.snapshot if identity == qualified else None
        )
        without_original.list_snapshots.return_value = (contents.snapshot,)
        recovery = SnapshotReadService(
            without_original, payloads, runtime.ports.lifecycle_reader
        )
        with pytest.raises(ValueError, match="no COMPLETE checkpoint"):
            recovery.read(qualified)
        broken = source_coverage_evidence(
            without_original,
            runtime.ports.lifecycle_reader,
            dataset=dataset,
            source="tushare",
            trade_date=day,
        )
        assert broken.status == "stale"
        _assert_margin_recovery_requires_origin(
            tmp_path / "runtime.sqlite", payloads, original_id, qualified, now
        )


def _assert_margin_recovery_requires_origin(
    database: Path,
    payloads: FilesystemProviderPayloadStore,
    original: str,
    qualified: str,
    cutoff: datetime,
) -> None:
    verify_recovery_payloads(database, payloads, (qualified,), cutoff)
    with sqlite3.connect(database) as conn:
        statement = "DELETE FROM provider_snapshots WHERE snapshot_id = ?"
        conn.execute(statement, (original,))
    with pytest.raises(ValueError, match="no COMPLETE checkpoint"):
        verify_recovery_payloads(database, payloads, (qualified,), cutoff)


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("chunked", [False, True])
@pytest.mark.parametrize("initial", ["empty", "sh_only", "unmapped_sz", "duplicate"])
def test_margin_requires_verified_rows_from_both_markets_per_day(
    tmp_path,
    service,
    metadata_db,
    margin_capital,
    monkeypatch,
    time_machine,
    chunked,
    initial,
):
    dataset = "margin_trading"
    day = "2026-11-27"
    earlier = "2026-11-26"
    next_open = "2026-11-30"
    trading_days = (earlier, day, next_open)
    monkeypatch.setattr(service.calendar, "is_trading_day", trading_days.__contains__)
    monkeypatch.setattr(
        service.calendar,
        "list_trading_days",
        lambda start, end, only_open=True: [
            date for date in trading_days if start <= date <= end
        ],
    )
    ready = False

    def query(**params):
        trade_date = params["trade_date"]
        frame = pl.DataFrame(
            {
                "ts_code": ["600247.SH", "000001.SZ"],
                "trade_date": [trade_date] * 2,
                "rzye": [100.0, 150.0],
                "rqye": [200.0, 250.0],
                "rzmre": [30.0, 35.0],
                "rqmcl": [40.0, 45.0],
            }
        )
        if ready or trade_date == "20261126":
            return frame
        if initial == "empty":
            return frame.clear()
        if initial == "sh_only":
            return frame.head(1).with_columns(rzye=pl.lit(888.0))
        if initial == "duplicate":
            return pl.concat([frame, frame.head(1)])
        return frame.with_columns(ts_code=pl.Series(["600247.SH", "999999.SZ"]))

    adapter = CapitalTushareAdapter(_client=Mock(query=Mock(side_effect=query)))
    fetcher = Mock(
        spec=CapitalFetcher,
        fetch_margin_trading=lambda trade_date: fetch_margin_trading(
            adapter, trade_date=trade_date
        ),
    )
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset)
    ) as runtime:
        coordinator, _ = _coordinator(
            runtime,
            _MarketSource(),
            service,
            capital_fetcher=fetcher,
            capital_store=margin_capital,
        )

        def ingest():
            if not chunked:
                return coordinator.ingest_date(dataset, day)
            return coordinator.ingest_chunk(
                dataset,
                chunk_id=f"chunk:tushare:{dataset}:2026-11:{earlier}:{day}",
                request_start=earlier,
                request_end=day,
                partition_dates=(earlier, day),
            )

        time_machine.move_to(f"{next_open} 09:14:59+08:00", tick=False)
        incomplete = ingest()
        assert incomplete.status == "failed", incomplete
        ports = runtime.ports
        assert ports.lifecycle_reader.list_complete(dataset_id=dataset) == ()
        observations = ports.snapshot_reader.list_snapshots(
            dataset_id=dataset, covering_date=date.fromisoformat(day)
        )
        audit = SnapshotReadService(
            ports.snapshot_reader,
            FilesystemProviderPayloadStore(tmp_path),
            ports.lifecycle_reader,
        )
        margin = MarginReadinessQuery(
            ports.snapshot_reader, ports.lifecycle_reader, audit.read
        )
        release = datetime.fromisoformat(f"{next_open}T08:30:00+08:00")
        deadline = datetime.fromisoformat(f"{next_open}T09:15:00+08:00")
        at_deadline = margin.read(day, release, deadline, cutoff=deadline)
        _assert_incomplete_margin(
            runtime,
            margin,
            day,
            initial,
            chunked,
            incomplete,
            at_deadline,
            observations,
        )
        assert (
            source_coverage_evidence(
                ports.snapshot_reader,
                ports.lifecycle_reader,
                dataset=dataset,
                source="tushare",
                trade_date=day,
            ).status
            != "fresh"
        )

        ready = True
        time_machine.move_to(f"{next_open} 09:16:00+08:00", tick=False)
        # A failed chunk can heal one date through the regular daily repair entry.
        result = (
            coordinator.ingest_date(dataset, day, force=True)
            if chunked and initial in {"sh_only", "unmapped_sz"}
            else ingest()
        )
        assert result.status == "success", result
        (complete,) = ports.lifecycle_reader.list_complete(dataset_id=dataset)
        for observation in observations:
            assert complete.complete_evidence_id != observation.snapshot_id
            assert (
                ports.snapshot_reader.get_snapshot(observation.snapshot_id)
                == observation
            )
        _assert_late_margin_recovery(margin, day, release, deadline, at_deadline)
        _assert_margin_source_health(ports, day)
        assert metadata_db.fetchone(
            "SELECT margin_buy_balance, knowledge_date FROM margin_trading "
            "WHERE trade_date = ? AND instrument_id = 4",
            [day],
        ) == {"margin_buy_balance": 100.0, "knowledge_date": next_open}
        _assert_margin_skip(coordinator.ingest_date(dataset, day))
        if initial == "sh_only":
            ready = False
            _assert_partial_margin_preserves_recovery(
                coordinator, metadata_db, margin, day, release, deadline, time_machine
            )


def _assert_incomplete_margin(
    runtime, margin, day, initial, chunked, result, at_deadline, observations
):
    assert at_deadline["latest_ready"] is False
    log = runtime.logs.get_log("margin_trading", "tushare", day)
    if initial == "empty":
        assert result.error == (
            "CHUNK_DAY_FETCH_FAILED" if chunked else "EMPTY_DATA_UNEXPECTED"
        )
        (observation,) = observations
        assert attests_empty_provider_response(observation)
        _assert_empty_margin_readback(margin, day, observation)
        assert log is not None
        assert log.status is IngestionStatus.FAIL
        assert log.error_code == "EMPTY_DATA_UNEXPECTED"
    elif initial == "sh_only":
        assert result.error == "MARGIN_COVERAGE_PENDING"
        assert at_deadline["latest_status"] == "incomplete_market"
        assert log is not None
        assert log.status is IngestionStatus.FAIL
        assert "缺少交易所 ['SZ']" in (log.error_message or "")
    elif initial == "duplicate":
        assert result.error == "DQ_BLOCKED"
    elif initial == "unmapped_sz":
        assert result.error == "WRITE_ERROR"
        assert "unresolved identities" in (result.message or "")


def _assert_late_margin_recovery(margin, day, release, deadline, at_deadline):
    assert margin.read(day, release, deadline, cutoff=deadline) == at_deadline
    recovered = margin.read(
        day, release, deadline, cutoff=deadline + timedelta(minutes=1)
    )
    assert recovered["ready"] is False
    assert recovered["latest_ready"] is True
    assert recovered["latest_status"] == "late_complete"
    assert recovered["rows"] == 2
    assert recovered["exchanges"] == ("SH", "SZ")


def _assert_margin_source_health(ports, day):
    catalog = CatalogQueryFacade(
        ports.catalog_writer,
        snapshot_reader=ports.snapshot_reader,
        lifecycle_reader=ports.lifecycle_reader,
    )
    source_health = catalog.get_source_health_report(
        dataset_id="margin_trading", trade_date=day, available_sources=("tushare",)
    )
    assert source_health.selected_source_health is not None
    assert source_health.selected_source_health.row_count == 2


def _assert_margin_skip(skipped):
    assert skipped.status == "skipped", skipped
    assert skipped.quality_evidence is not None
    assert skipped.quality_evidence.kind == "persisted_ingestion_l1_l2"
    assert skipped.quality_evidence.levels == ("l1", "l2")


def _assert_partial_margin_preserves_recovery(
    coordinator, metadata_db, margin, day, release, deadline, time_machine
):
    cutoff = deadline + timedelta(minutes=2)
    time_machine.move_to(cutoff, tick=False)
    rejected = coordinator.ingest_date("margin_trading", day, force=True)
    assert rejected.error == "MARGIN_COVERAGE_PENDING"
    assert metadata_db.fetchone(
        "SELECT margin_buy_balance FROM margin_trading "
        "WHERE trade_date = ? AND instrument_id = 4",
        [day],
    ) == {"margin_buy_balance": 100.0}
    readback = margin.read(day, release, deadline, cutoff=cutoff)
    assert readback["ready"] is False
    assert readback["latest_ready"] is False
    assert readback["latest_status"] == "incomplete_market"


def _assert_empty_margin_readback(
    query: MarginReadinessQuery, day: str, snapshot: ProviderSnapshot
) -> None:
    observed = min(snapshot.observations)
    release = observed - timedelta(minutes=20)
    deadline = observed + timedelta(minutes=25)
    early = query.read(day, release, deadline, cutoff=observed - timedelta(seconds=1))
    pending = query.read(day, release, deadline, cutoff=observed)
    assert early["empty_observations"] == []
    assert pending["ready"] is False
    assert pending["morning"] is None
    assert pending["empty_observations"] == [
        {
            "snapshot_id": snapshot.snapshot_id,
            "observed_at": observed.isoformat(),
            "rows": 0,
        }
    ]


@pytest.mark.parametrize(
    ("dataset", "row", "nullable_key"),
    [
        (
            "stock_daily",
            {
                "source_ticker": "600247.SH",
                "trade_date": date(2026, 11, 19),
                "open": 10.0,
                "high": 10.0,
                "low": 10.0,
                "close": 10.0,
                "volume": 100.0,
                "amount": 1000.0,
            },
            None,
        ),
        (
            "fund_share",
            {
                "source_ticker": "159915.SZ",
                "trade_date": date(2026, 11, 19),
                "knowledge_date": date(2026, 11, 20),
                "fd_share": 4.0,
                "fund_type": "股票型",
            },
            None,
        ),
        (
            "dividend",
            {
                "source_ticker": "600247.SH",
                "knowledge_date": date(2026, 11, 19),
                "ex_dividend_date": date(2026, 11, 20),
                "dividend_per_share": 0.1,
                "dividend_yield": 0.0,
                "div_proc": "实施",
                "report_date": date(2026, 6, 30),
                "implementation_date": date(2026, 11, 19),
            },
            "implementation_date",
        ),
    ],
)
def test_ingestion_quality_requires_identity_and_unique_key_columns(
    dataset, row, nullable_key
):
    gate = _quality_checker(dataset)
    valid = pl.DataFrame([row])

    def blocked(frame: pl.DataFrame) -> bool:
        _, rejected = gate.handle(CheckDataQualityCommand(df=frame, dataset=dataset))
        return rejected.has_errors

    assert not blocked(valid)
    assert blocked(pl.DataFrame({"unrelated": [1, 2]}))
    assert blocked(valid.drop("source_ticker"))
    assert blocked(valid.with_columns(pl.lit(None).alias("source_ticker")))
    assert blocked(pl.concat([valid, valid]))
    if nullable_key is not None:
        assert blocked(valid.drop(nullable_key))
        assert not blocked(
            valid.with_columns(pl.lit(None).cast(pl.Date).alias(nullable_key))
        )


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize(
    ("created_day", "late_observation"),
    [("2026-11-18", False), ("2026-11-20", False), ("2026-11-18", True)],
)
def test_market_statement_rejects_missing_previously_completed_periods(
    tmp_path,
    service,
    metadata_db,
    fundamental_store,
    time_machine,
    created_day,
    late_observation,
    monkeypatch,
):
    dataset = "income_statement"
    periods = [date(2025, 12, 31), date(2026, 6, 30), date(2026, 9, 30)]
    disclosures = [date(2026, 4, 20), date(2026, 8, 28), date(2026, 10, 27)]
    complete = pl.DataFrame(
        {
            "source_ticker": ["600247.SH"] * 3,
            "report_date": periods,
            "knowledge_date": disclosures,
            "effective_from": disclosures,
            "effective_to": pl.Series([None] * 3, dtype=pl.Date),
            "revenue": [100.0, 200.0, 300.0],
            "operating_revenue": [90.0, 180.0, 270.0],
            "operating_profit": [20.0, 40.0, 60.0],
            "net_profit": [10.0, 20.0, 30.0],
            "eps": [1.0, 2.0, 3.0],
        }
    )
    source = Mock(spec=FundamentalFetcher)
    source.fetch_income_statement.side_effect = [
        complete,
        complete.tail(1),
        complete,
    ]

    def later_observation_time():
        return datetime(2026, 11, 20, 14, tzinfo=UTC)

    with _pipeline(
        tmp_path,
        dataset,
        quality_checker=_quality_checker(dataset),
        snapshot_now=later_observation_time if late_observation else None,
    ) as runtime:
        coordinator, _ = _coordinator(
            runtime,
            _MarketSource(),
            service,
            fundamental_store=fundamental_store,
            fundamental_fetcher=source,
        )
        time_machine.move_to(f"{created_day} 22:00:00+08:00", tick=False)
        first = coordinator.ingest_date(dataset, "2026-11-18")
        assert first.status == "success", first
        before = runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset)
        assert len(before) == 1

        time_machine.move_to("2026-11-19 22:00:00+08:00", tick=False)
        blocked = coordinator.ingest_date(dataset, "2026-11-19")
        if created_day == "2026-11-20" or late_observation:
            # Only the future run observed those older quarters. It cannot
            # obligate their coverage at the earlier 11/19 cutoff.
            assert blocked.status == "success", blocked
            return
        assert blocked.error == "EMPTY_DATA_UNEXPECTED", blocked
        assert "2025-12-31" in (blocked.message or "")
        assert "2026-06-30" in (blocked.message or "")
        baseline_id = before[0].complete_evidence_id
        assert baseline_id is not None
        assert baseline_id in blocked.message
        assert (
            runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset) == before
        )
        assert metadata_db.fetchone("SELECT COUNT(*) AS n FROM income_statement") == {
            "n": 3
        }

        recovered = coordinator.ingest_date(dataset, "2026-11-19")
        assert recovered.status == "success", recovered
        assert (
            len(runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset)) == 2
        )

        # Simulate an adjudicated legacy receipt without altering its stored bytes.
        ports = runtime.ports
        receipt = next(
            snap
            for snap in ports.snapshot_reader.list_snapshots(dataset_id=dataset)
            if snap.request_end == "2026-11-19"
        )
        monkeypatch.setattr(
            ProviderSnapshot,
            "known_report_period_gaps",
            property(lambda snap: ("2025-12-31",) if snap == receipt else ()),
        )
        audit = SnapshotReadService(
            ports.snapshot_reader,
            FilesystemProviderPayloadStore(tmp_path),
            ports.lifecycle_reader,
        )
        assert audit.read(receipt.snapshot_id).frame.equals(complete)
        readiness = SnapshotReadinessQuery(
            ports.snapshot_reader, ports.lifecycle_reader
        )
        day = date(2026, 11, 19)
        result = readiness.assess(
            SnapshotReadinessRequest(
                (FieldRequirement(dataset, "revenue", receipt.snapshot_id),),
                day,
                day,
            )
        )
        assert result.fields[0].reason_codes == ("SNAPSHOT_COVERAGE_MISSING",)
        index = completed_snapshot_index(ports.lifecycle_reader, ports.snapshot_reader)
        assert receipt.snapshot_id not in index.snapshot_ids(dataset)
        source.fetch_income_statement.side_effect = SourceRateLimitError(
            message="re-ingestion attempted", source="tushare"
        )
        assert coordinator.ingest_date(dataset, "2026-11-19").error == "RATE_LIMIT"


@pytest.mark.integration
@pytest.mark.pit
def test_income_repair_appends_observed_values_at_their_own_cutoff(
    tmp_path, service, metadata_db, fundamental_store, time_machine
):
    dataset = "income_statement"
    disclosure = date(2026, 4, 11)
    period = date(2025, 6, 30)
    original = pl.DataFrame(
        {
            "source_ticker": ["600247.SH"],
            "report_date": [period],
            "knowledge_date": [disclosure],
            "effective_from": [disclosure],
            "effective_to": pl.Series([None], dtype=pl.Date),
            "revenue": [100.0],
            "operating_revenue": [100.0],
            "operating_profit": [40.0],
            "net_profit": [20.0],
            "eps": [0.032],
        }
    )
    revised = original.with_columns(eps=pl.lit(0.033))
    source = Mock(spec=FundamentalFetcher)
    source.fetch_income_statement.side_effect = [
        original,
        SourceRateLimitError(message="recorded rate limit", source="tushare"),
        revised,
        revised,
        original,
    ]
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset)
    ) as runtime:
        coordinator, _ = _coordinator(
            runtime,
            _MarketSource(),
            service,
            fundamental_store=fundamental_store,
            fundamental_fetcher=source,
        )
        time_machine.move_to("2026-11-18 22:00:00+08:00", tick=False)
        assert coordinator.ingest_date(dataset, "2026-11-18").status == "success"
        time_machine.move_to("2026-11-19 22:00:00+08:00", tick=False)
        assert coordinator.ingest_date(dataset, "2026-11-19").error == "RATE_LIMIT"
        retry = RetryManager(coordinator=coordinator, ingestion_log_store=runtime.logs)
        assert retry.retry_failed(dataset).success_count == 1
        assert (
            coordinator.ingest_date(dataset, "2026-11-19", force=True).status
            == "success"
        )
        assert (
            len(runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset)) == 2
        )

        stored = metadata_db.fetchall(
            "SELECT instrument_id, eps, knowledge_date, effective_from "
            "FROM income_statement ORDER BY effective_from"
        )
        assert [row["eps"] for row in stored] == [0.032, 0.033]
        assert [row["knowledge_date"] for row in stored] == [disclosure.isoformat()] * 2
        instrument_id = stored[0]["instrument_id"]
        reader = IncomeStatementReader(INCOME_STATEMENT_SPEC, metadata_db)
        assert reader.get(instrument_id, disclosure).is_empty()
        assert reader.get(instrument_id, date(2026, 11, 19))["eps"].item() == 0.032
        assert reader.get(instrument_id, date(2026, 11, 20))["eps"].item() == 0.033

        # A same-day observation can restore a prior value and preserve both rows.
        time_machine.move_to("2026-11-19 23:00:00+08:00", tick=False)
        result = coordinator.ingest_date(dataset, "2026-11-19", force=True)
        assert result.status == "success", result
        assert reader.get(instrument_id, date(2026, 11, 20))["eps"].item() == 0.032
        assert (
            reader.get_range(
                instrument_id, period, period, as_of_date=date(2026, 11, 20)
            )["eps"].item()
            == 0.032
        )
        assert reader.get_range(instrument_id, period, period).height == 3

        captured = original.drop("source_ticker").with_columns(
            pl.lit(instrument_id).alias("instrument_id")
        )
        writer = IncomeStatementWriter(INCOME_STATEMENT_SPEC, metadata_db)
        time_machine.move_to("2026-11-20 10:00:00+08:00", tick=False)
        assert writer.write_observation(captured, observation_ids=("a" * 64,)) == 1
        time_machine.move_to("2026-11-20 12:00:00+08:00", tick=False)
        changed = captured.with_columns(eps=pl.lit(0.033))
        assert writer.write_observation(changed, observation_ids=("b" * 64,)) == 1
        time_machine.move_to("2026-11-21 10:00:00+08:00", tick=False)
        assert writer.write_observation(captured, observation_ids=("a" * 64,)) == 1
        assert reader.get(instrument_id, date(2026, 11, 22))["eps"].item() == 0.033
        with pytest.raises(ValueError, match="replay has different values"):
            writer.write_observation(changed, observation_ids=("a" * 64,))
        assert writer.write_observation(captured, observation_ids=("c" * 64,)) == 1
        assert reader.get(instrument_id, date(2026, 11, 22))["eps"].item() == 0.032


@pytest.mark.integration
@pytest.mark.pit
def test_statement_repair_inserts_versions_without_overwriting_disclosure(
    tmp_path,
    service,
    metadata_db,
    fundamental_store,
    time_machine,
):
    dataset = "cash_flow"
    first_disclosure = date(2026, 10, 31)
    original = pl.DataFrame(
        {
            "source_ticker": ["600247.SH"],
            "report_date": [date(2026, 9, 30)],
            "knowledge_date": [first_disclosure],
            "effective_from": [first_disclosure],
            "effective_to": pl.Series([None], dtype=pl.Date),
            "operating_cash_flow": [40.0],
            "investing_cash_flow": [-10.0],
            "financing_cash_flow": [10.0],
            "net_cash_flow": [40.0],
        }
    )
    disclosed_later = original.with_columns(
        knowledge_date=pl.lit(date(2026, 11, 19)),
        effective_from=pl.lit(date(2026, 11, 19)),
        operating_cash_flow=pl.lit(60.0),
        net_cash_flow=pl.lit(60.0),
    )
    complete = pl.concat([original, disclosed_later])
    conflict = original.with_columns(
        operating_cash_flow=pl.lit(999.0), net_cash_flow=pl.lit(999.0)
    )
    new_at_conflict = disclosed_later.with_columns(
        knowledge_date=pl.lit(date(2026, 11, 20)),
        effective_from=pl.lit(date(2026, 11, 20)),
    )
    source = Mock(spec=FundamentalFetcher)
    source.fetch_cash_flow.side_effect = [
        original,
        SourceRateLimitError(message="recorded rate limit", source="tushare"),
        complete,
        complete,
        pl.concat([new_at_conflict, conflict]),
    ]
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset)
    ) as runtime:
        coordinator, _ = _coordinator(
            runtime,
            _MarketSource(),
            service,
            fundamental_store=fundamental_store,
            fundamental_fetcher=source,
        )
        time_machine.move_to("2026-11-18 22:00:00+08:00", tick=False)
        assert coordinator.ingest_date(dataset, "2026-11-18").status == "success"
        time_machine.move_to("2026-11-19 22:00:00+08:00", tick=False)
        assert coordinator.ingest_date(dataset, "2026-11-19").error == "RATE_LIMIT"
        retry = RetryManager(coordinator=coordinator, ingestion_log_store=runtime.logs)
        assert retry.retry_failed(dataset).success_count == 1
        assert (
            coordinator.ingest_date(dataset, "2026-11-19", force=True).status
            == "success"
        )

        before = runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset)
        assert len(before) == 2
        time_machine.move_to("2026-11-20 22:00:00+08:00", tick=False)
        blocked = coordinator.ingest_date(dataset, "2026-11-20")
        assert blocked.status == "failed", blocked
        assert "different values" in blocked.message
        assert (
            runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset) == before
        )
        assert metadata_db.fetchall(
            "SELECT net_cash_flow FROM cash_flow ORDER BY effective_from"
        ) == [{"net_cash_flow": 40.0}, {"net_cash_flow": 60.0}]

    # Inspect committed evidence and versions through fresh connections.
    data_pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    evidence_pool = SQLitePool(str(tmp_path / "runtime.sqlite"))
    try:
        restarted = SQLitePartitionLifecycleStore(SQLiteClient(evidence_pool))
        assert restarted.list_complete(dataset_id=dataset) == before
        assert SQLiteClient(data_pool).fetchall(
            "SELECT net_cash_flow FROM cash_flow ORDER BY effective_from"
        ) == [{"net_cash_flow": 40.0}, {"net_cash_flow": 60.0}]
    finally:
        data_pool.close()
        evidence_pool.close()


@pytest.mark.integration
@pytest.mark.parametrize("archive_observations", [False, True])
def test_corporate_action_retry_preserves_same_day_observations(
    tmp_path,
    service,
    metadata_db,
    fundamental_store,
    archive_observations,
):
    dataset = "corporate_actions"
    day = "2026-11-19"
    source = Mock(spec=FundamentalFetcher)
    rows = pl.DataFrame(
        {
            "source_ticker": ["600247.SH"] * 3,
            "knowledge_date": [date(2026, 11, 19)] * 3,
            "effective_from": [date(2026, 11, 19)] * 3,
            "effective_to": pl.Series([None] * 3, dtype=pl.Date),
            "action_date": [date(2026, 11, 30)] * 3,
            "action_type": ["restricted_share_release"] * 3,
            "description": ["holder=A", "holder=B", "holder=A"],
        }
    )
    if archive_observations:
        receipts = [
            rows.with_row_index("observation_ordinal", offset=1).with_columns(
                pl.lit(identity).alias("source_observation_id"),
                pl.lit(available).alias("source_available_on"),
            )
            for identity, available in (
                ("a" * 64, date(2026, 11, 20)),
                ("b" * 64, date(2026, 11, 22)),
            )
        ]
    else:
        receipts = [rows, rows.reverse()]
    source.fetch_corporate_actions.side_effect = receipts
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset)
    ) as runtime:
        coordinator, _ = _coordinator(
            runtime,
            _MarketSource(),
            service,
            fundamental_store=fundamental_store,
            fundamental_fetcher=source,
        )
        for force in (False, True):
            result = coordinator.ingest_date(dataset, day, force=force)
            assert result.status == "success", result

        reader = CorporateActionsReader(CORPORATE_ACTIONS_SPEC, metadata_db)
        assert reader.query(4, as_of_date=date(2026, 11, 18)).is_empty()
        if archive_observations:
            assert reader.query(4, as_of_date=date(2026, 11, 19)).is_empty()
            assert (
                reader.get(4, date(2026, 11, 21))["source_observation_id"].to_list()
                == ["a" * 64] * 3
            )
        visible = reader.query(4, as_of_date=date(2026, 11, 22))
        count = 2 if archive_observations else 1
        assert visible["source_observation_id"].n_unique() == count
        assert visible["description"].sort().to_list() == [
            *(["holder=A"] * (2 * count)),
            *(["holder=B"] * count),
        ]


@pytest.fixture
def fund_share_repair_source(
    tmp_path,
    service,
    metadata_db,
    monkeypatch,
    time_machine,
):
    metadata_db.execute("""INSERT INTO instrument
        (instrument_id, ticker, exchange, asset_class, list_date, is_active)
        VALUES (5, '159915', 'XSHE', 'etf', '2012-01-01', 1)""")
    metadata_db.execute("""INSERT INTO instrument_mapping
        (instrument_id, source, source_ticker, effective_from, is_primary)
        VALUES (5, 'tushare', '159915.SZ', '2012-01-01', 1)""")
    metadata_db.commit()
    dataset = "fund_share"
    day = "2026-11-19"
    time_machine.move_to("2026-11-20 02:00:00+08:00", tick=False)
    monkeypatch.setattr(service.calendar, "get_first_trading_day", lambda: day)
    monkeypatch.setattr(service, "get_last_trading_day", lambda: day)
    monkeypatch.setattr(service, "list_trading_days", lambda start, end: [day])
    monkeypatch.setattr(service, "is_trading_day", lambda target: target == day)
    rows = pl.DataFrame(
        {
            "ts_code": [
                "508000.SH",
                "508600.SH",
                "180101.SZ",
                "159915.SZ",
                "562720.SH",
                "508100.SH",
                "159916.SZ",
            ],
            "trade_date": ["20261119"] * 7,
            "total_share": [2.0, 3.0, 5.0, 4.0, 6.0, 7.0, 8.0],
            "exchange": ["SSE", "SSE", "SZSE", "SZSE", "SSE", "SSE", "SZSE"],
        }
    )
    metadata_db.execute("""INSERT INTO instrument
        (instrument_id, ticker, exchange, asset_class, list_date, is_active)
        VALUES (6, '159916', 'XSHE', 'etf', '2026-11-20', 1)""")
    metadata_db.execute("""INSERT INTO instrument_mapping
        (instrument_id, source, source_ticker, effective_from, is_primary)
        VALUES (6, 'tushare', '159916.SZ', '2026-11-19', 1)""")
    metadata_db.commit()
    archive = SourceObservationArchive(tmp_path / "observations")
    observations = []
    responses = iter(
        [
            rows.head(0),
            rows.head(3),
            rows.head(0),
            rows,
            rows.head(4).with_columns(pl.lit(float("inf")).alias("total_share")),
            rows.head(4),
        ]
    )

    def query(*, api_name, fields, **params):
        assert api_name == "etf_share_size"
        response = next(responses)
        observations.append(
            archive.retain(
                api_name=api_name,
                fields=fields,
                parameters=params,
                data={"fields": response.columns, "items": response.rows()},
            )
        )
        return response

    client = Mock()
    client.query.side_effect = query
    market = Mock(
        spec=MarketFetcher,
        fetch_fund_share=ETFTushareAdapter(_client=client).fetch_fund_share,
    )
    return dataset, day, rows, archive, observations, market


def _quote_rows(day, tickers):
    return pl.DataFrame({"source_ticker": tickers}).with_columns(
        pl.lit(date.fromisoformat(day)).alias("trade_date"),
        *(
            pl.lit(10.0).alias(field)
            for field in ("open", "high", "low", "close", "pre_close")
        ),
        pl.lit(1000.0).alias("volume"),
        pl.lit(10000.0).alias("amount"),
    )


@pytest.mark.pit
@pytest.mark.integration
def test_fund_share_repair_waits_for_etf_coverage(
    tmp_path, service, monkeypatch, time_machine, fund_share_repair_source
):
    dataset, day, rows, archive, observations, market = fund_share_repair_source
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset, "etf_daily")
    ) as runtime:
        market.fetch_etf_daily.return_value = _quote_rows(
            day, ["159915.SZ"]
        ).with_columns(pl.lit(1, dtype=pl.UInt32).alias(ETF_DAILY_MARKET_RAW_ROWS))
        coordinator, _ = _coordinator(
            runtime,
            _MarketSource(),
            service,
            market_fetcher=market,
            market_query=Mock(
                get_etf_bars=Mock(return_value=pl.DataFrame({"instrument_id": [5]})),
                get_fund_share=lambda *_: runtime.store.read("market/etf/fund_share"),
            ),
        )
        assert coordinator.ingest_date("etf_daily", day).status == "success"
        with monkeypatch.context() as legacy:
            legacy.setattr(
                "ditto_application.processes.ingestion.post_ingest.expects_rows_for_market_request",
                lambda dataset, date: False,
            )
            old = coordinator.ingest_date(dataset, day)
        assert old.status == "success"
        assert old.row_count == 0
        ports = runtime.ports
        recorded = ports.lifecycle_reader.list_complete(dataset_id=dataset)
        assert len(recorded) == 1
        assert (
            covering_snapshots(
                ports.snapshot_reader,
                dataset=dataset,
                source="tushare",
                trade_date=day,
            )
            == ()
        )
        pending = coordinator.ingest_date(dataset, day)
        assert pending.error == "ETF_COVERAGE_PENDING"
        assert "ETF coverage pending" in pending.message
        assert "3 out-of-scope fund rows" in pending.message
        assert observations[1] in pending.message
        assert archive.read(observations[1])[1]["items"] == [
            list(row) for row in rows.head(3).rows()
        ]
        assert ports.lifecycle_reader.list_complete(dataset_id=dataset) == recorded
        refresh = BackfillManager(
            coordinator,
            service,
            completion_readers=BackfillCompletionReaders(
                runtime.ports.snapshot_reader, runtime.ports.lifecycle_reader
            ),
        )
        empty_retry = refresh.backfill_missing(dataset, force_refresh_days=5)
        assert empty_retry.results[0].error == "EMPTY_DATA_UNEXPECTED"
        assert ports.lifecycle_reader.list_complete(dataset_id=dataset) == recorded
        bad_identity = coordinator.ingest_date(dataset, day, force=True)
        assert bad_identity.error == "WRITE_ERROR"
        assert "valid_etf_rows=1" in bad_identity.message
        assert all(
            count in bad_identity.message
            for count in (
                "unmapped_etf_rows=2",
                "invalid_listing_rows=1",
            )
        )
        assert all(
            item in bad_identity.message
            for item in ("562720.SH", "159916.SZ", "508100.SH", observations[3])
        )
        assert ports.lifecycle_reader.list_complete(dataset_id=dataset) == recorded

        bad_share = coordinator.ingest_date(dataset, day, force=True)
        assert bad_share.error == "WRITE_ERROR"
        assert "invalid_share_rows=1" in bad_share.message
        assert ports.lifecycle_reader.list_complete(dataset_id=dataset) == recorded

        time_machine.move_to("2026-11-20 08:00:00+08:00", tick=False)
        healed = refresh.backfill_missing(dataset, force_refresh_days=5)
        assert healed.success_count == 1
        frame = runtime.store.read("market/etf/fund_share")
        assert frame.select("instrument_id", "fd_share").rows() == [(5, 4.0)]
        recovered = covering_snapshots(
            ports.snapshot_reader, dataset=dataset, source="tushare", trade_date=day
        )
        assert len(recovered) == 1
        assert recovered[0].created_at == datetime(2026, 11, 20, 0, tzinfo=UTC)
        assert archive.read(observations[3])[1]["items"] == [
            list(row) for row in rows.rows()
        ]
        assert archive.read(observations[5])[0]["request_parameters"] == {
            "trade_date": "20261119"
        }
        repeated = coordinator.ingest_date(dataset, day)
        assert repeated.status == "skipped"
        assert len(observations) == 6
        assert runtime.store.read("market/etf/fund_share").equals(frame)
        assert len(ports.lifecycle_reader.list_complete(dataset_id=dataset)) == 2


@pytest.mark.integration
def test_unresolved_fund_daily_roster_prevents_legacy_market_receipt_reuse(
    tmp_path, service, metadata_db, fund_share_repair_source, monkeypatch, time_machine
):
    dataset, day, shares, archive, _, _ = fund_share_repair_source
    metadata_db.execute("""INSERT INTO instrument
        (instrument_id, ticker, exchange, asset_class, list_date, is_active)
        VALUES (7, '562720', 'XSHG', 'etf', '2026-11-19', 1)""")
    metadata_db.execute("""INSERT INTO instrument_mapping
        (instrument_id, source, source_ticker, effective_from, is_primary)
        VALUES (7, 'tushare', '562720.SH', '2026-11-19', 1)""")
    metadata_db.commit()
    fund_daily = (
        _quote_rows(day, ["159915.SZ", "562720.SH", "160707.SZ"])
        .with_columns(
            pl.col("trade_date").dt.strftime("%Y%m%d"), pl.lit(0.0).alias("pct_chg")
        )
        .rename({"source_ticker": "ts_code", "volume": "vol"})
    )
    roster = pl.DataFrame(
        {
            "ts_code": ["159915.SZ", "562720.SH"],
            "csname": ["A", "B"],
            "list_date": ["20120101", "20261119"],
            "list_status": ["L", "L"],
            "index_code": ["399006.SZ", "000300.SH"],
            "etf_type": ["指数型", "指数型"],
        }
    )
    known_rosters = iter((roster.head(1), roster))
    observations: dict[str, list[str]] = {}

    def query(*, api_name, fields, **params):
        if api_name == "fund_daily":
            response = fund_daily
        elif api_name == "etf_basic":
            response = next(known_rosters)
        else:
            response = shares.slice(3, 2)
            if not observations.get(api_name):
                response = response.with_columns(
                    pl.lit(None, dtype=pl.Float64).alias("total_share")
                )
        observations.setdefault(api_name, []).append(
            archive.retain(
                api_name=api_name,
                fields=fields,
                parameters=params,
                data={"fields": response.columns, "items": response.rows()},
            )
        )
        return response

    adapter = ETFTushareAdapter(_client=Mock(query=Mock(side_effect=query)))
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset, "etf_daily")
    ) as runtime:
        market = Mock(
            spec=MarketFetcher,
            fetch_fund_share=adapter.fetch_fund_share,
            fetch_etf_daily=adapter.fetch_etf_daily,
        )
        read_market = Mock(
            get_etf_bars=lambda *_args, **_kwargs: runtime.store.read(
                "market/etf/bars"
            ),
            get_fund_share=lambda *_: runtime.store.read("market/etf/fund_share"),
        )
        coordinator, _ = _coordinator(
            runtime,
            _MarketSource(),
            service,
            market_fetcher=market,
            market_query=read_market,
        )
        dq_blocked = coordinator.ingest_date(dataset, day)
        assert dq_blocked.error == "DQ_BLOCKED"
        assert not runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset)

        def legacy_quotes(_: str) -> pl.DataFrame:
            query(
                api_name="fund_daily",
                fields="ts_code,trade_date",
                trade_date="20261119",
            )
            return TushareDataTransformer.transform_daily_ohlcv(
                fund_daily.filter(pl.col("ts_code") == "159915.SZ"), "etf_daily"
            )

        with monkeypatch.context() as legacy:
            legacy.setattr(market, "fetch_etf_daily", legacy_quotes)
            legacy.setattr(
                market,
                "fetch_fund_share",
                lambda _: adapter.fetch_fund_share(
                    source_ticker="159915.SZ", start_date=day, end_date=day
                ).filter(pl.col("source_ticker") == "159915.SZ"),
            )
            legacy.setattr(
                "ditto_application.processes.ingestion.post_ingest._fund_share_coverage_gaps",
                lambda *_: (),
            )
            assert coordinator.ingest_date("etf_daily", day).status == "success"
            assert coordinator.ingest_date(dataset, day).status == "success"

        _assert_legacy_etf_scope_repair(
            runtime,
            coordinator,
            read_market,
            service,
            tmp_path,
            day,
            observations,
            archive,
            fund_daily,
            time_machine,
        )


def _assert_legacy_etf_scope_repair(
    runtime,
    coordinator,
    read_market,
    service,
    tmp_path,
    day,
    observations,
    archive,
    fund_daily,
    time_machine,
):
    ports = runtime.ports
    payloads = FilesystemProviderPayloadStore(tmp_path)
    reader = SnapshotReadService(
        ports.snapshot_reader, payloads, ports.lifecycle_reader
    )
    prior_id = ports.lifecycle_reader.list_complete(dataset_id="etf_daily")[
        0
    ].complete_evidence_id
    assert isinstance(prior_id, str)
    assert reader.read(prior_id).frame["source_ticker"].to_list() == ["159915.SZ"]
    time_machine.move_to("2026-11-30 02:00:00+08:00", tick=False)

    rejected = coordinator.ingest_date("etf_daily", day)
    assert rejected.error == "FETCH_ERROR"
    assert "562720.SH" in rejected.message
    assert observations["fund_daily"][-1] in rejected.message
    assert archive.read(observations["fund_daily"][0])[1]["items"] == [
        list(row) for row in fund_daily.rows()
    ]
    coverage = FundShareCoverage(
        read_market, service, ports.snapshot_reader, ports.lifecycle_reader, payloads
    )
    facade = CatalogQueryFacade(
        ports.catalog_writer,
        snapshot_reader=ports.snapshot_reader,
        lifecycle_reader=ports.lifecycle_reader,
        fund_share_assess=coverage.catalog_coverage,
    )
    for dataset in ("etf_daily", "fund_share"):
        health = facade.get_source_health_report(
            dataset_id=dataset, trade_date=day, available_sources=("tushare",)
        )
        assert health.selected_freshness_status == "stale"

    manager = BackfillManager(
        coordinator,
        service,
        completion_readers=BackfillCompletionReaders(
            ports.snapshot_reader, ports.lifecycle_reader
        ),
        fund_share_qualifies=coverage.qualifies,
    )
    pending = manager.backfill_missing("fund_share")
    assert pending.total_dates == 1
    assert pending.results[0].error == "ETF_COVERAGE_PENDING"
    assert manager.backfill_missing("etf_daily").success_count == 1
    records = covering_snapshots(
        ports.snapshot_reader, dataset="etf_daily", source="tushare", trade_date=day
    )
    qualified = next(item for item in records if item.snapshot_id != prior_id)
    assert reader.read(qualified.snapshot_id).frame[
        ETF_DAILY_MARKET_RAW_ROWS
    ].to_list() == [3, 3]
    assert ETF_DAILY_MARKET_RAW_ROWS not in read_market.get_etf_bars().columns
    assert coordinator.ingest_date("etf_daily", day).status == "skipped"
    assert manager.backfill_missing("fund_share").success_count == 1
    assert manager.backfill_missing("fund_share").total_dates == 0
    assert reader.read(prior_id).frame["source_ticker"].to_list() == ["159915.SZ"]


@pytest.mark.integration
@pytest.mark.pit
def test_fund_share_market_coverage_uses_quoted_identities(
    tmp_path, service, metadata_db, fund_share_repair_source, time_machine
):
    dataset, day, rows, _, _, _ = fund_share_repair_source
    metadata_db.execute("""INSERT INTO instrument
        (instrument_id, ticker, exchange, asset_class, list_date, is_active)
        VALUES (7, '562720', 'XSHG', 'etf', '2026-11-19', 1),
               (8, '159917', 'XSHE', 'etf', '2026-11-19', 1),
               (9, '158079', 'XSHE', 'etf', '2026-12-01', 1)""")
    metadata_db.execute("""INSERT INTO instrument_mapping
        (instrument_id, source, source_ticker, effective_from, is_primary, created_at)
        VALUES (7, 'tushare', '562720.SH', '2026-11-19', 1, '2026-11-19T00:00:00Z'),
               (8, 'tushare', '159917.SZ', '2026-11-19', 1, '2026-11-19T00:00:00Z'),
               (9, 'tushare', '158079.SZ', '2026-12-01', 1, '2026-11-19T00:00:00Z')""")
    metadata_db.commit()
    early = rows.with_columns(
        pl.when(pl.col("ts_code") == "159915.SZ")
        .then(3.0)
        .otherwise(pl.col("total_share"))
        .alias("total_share")
    )
    equal_count = pl.concat(
        [
            early.head(4),
            rows.slice(4, 1).with_columns(
                pl.lit("159917.SZ").alias("ts_code"), pl.lit("SZSE").alias("exchange")
            ),
        ]
    )
    complete = rows.slice(3, 2)
    complete_with_prelisting = pl.concat(
        [
            complete,
            complete.head(1).with_columns(
                pl.lit("158079.SZ").alias("ts_code"),
                pl.lit("SZSE").alias("exchange"),
            ),
        ]
    )
    revised = complete.with_columns(
        pl.when(pl.col("ts_code") == "159915.SZ")
        .then(74.0)
        .otherwise(pl.col("total_share"))
        .alias("total_share")
    )
    client = Mock()
    client.query.side_effect = [
        early.slice(3, 1),
        equal_count,
        complete_with_prelisting,
        revised.head(1),
        complete,
        revised,
    ]
    market = Mock(
        spec=MarketFetcher,
        fetch_fund_share=ETFTushareAdapter(_client=client).fetch_fund_share,
    )
    market.fetch_etf_daily.return_value = _quote_rows(
        day, ["159915.SZ", "562720.SH"]
    ).with_columns(pl.lit(2, dtype=pl.UInt32).alias(ETF_DAILY_MARKET_RAW_ROWS))
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset, "etf_daily")
    ) as runtime:
        stored_quotes = Mock(return_value=pl.DataFrame({"instrument_id": [5]}))
        coordinator, _ = _coordinator(
            runtime,
            _MarketSource(),
            service,
            market_fetcher=market,
            market_query=Mock(
                get_etf_bars=stored_quotes,
                get_fund_share=lambda *_: runtime.store.read("market/etf/fund_share"),
            ),
        )
        unverified = coordinator.ingest_date(dataset, day)
        assert unverified.error == "ETF_COVERAGE_PENDING"
        assert "行情分母待验" in unverified.message
        assert runtime.store.read("market/etf/fund_share")["fd_share"].to_list() == [
            3.0
        ]
        assert not runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset)
        quotes = coordinator.ingest_date("etf_daily", day)
        assert quotes.status == "success", quotes
        stored_quotes.return_value = pl.DataFrame({"instrument_id": [5, 7]})
        partial = coordinator.ingest_date(dataset, day)
        assert partial.error == "ETF_COVERAGE_PENDING"
        assert "1/2" in partial.message
        assert "562720.SH" in partial.message
        logs = runtime.ports.ingestion_log_store
        partial_log = logs.get_log(dataset, "tushare", day)
        assert partial_log is not None
        assert partial_log.error_message == partial.message
        assert not runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset)

        time_machine.move_to("2026-11-20 10:45:00+08:00", tick=False)
        repaired = coordinator.ingest_date(dataset, day)
        assert repaired.status == "success", repaired
        assert repaired.row_count == 2
        market_log = logs.get_log(dataset, "tushare", day)
        assert market_log is not None
        assert market_log.checksum == repaired.checksum
        assert market_log.first_attempt_at is not None
        assert coordinator.ingest_date(dataset, day).status == "skipped"

        original = completed_covering_snapshot(
            runtime.ports.snapshot_reader,
            runtime.ports.lifecycle_reader,
            dataset=dataset,
            source="tushare",
            trade_date=day,
        )
        assert original is not None
        time_machine.move_to("2026-11-30 02:00:00+08:00", tick=False)
        targeted = coordinator.ingest_by_instrument(
            dataset,
            InstrumentIngestParams(ticker="159915.SZ", start_date=day, end_date=day),
            force=True,
        )
        assert targeted.status == "success", targeted
        assert logs.get_log(dataset, "tushare", day) == market_log
        assert (
            len(runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset)) == 2
        )

        _verify_share_revision_and_stale_day_repair(
            runtime,
            coordinator,
            service,
            tmp_path,
            day,
            original,
            stored_quotes,
            client,
            revised,
        )


def _verify_share_revision_and_stale_day_repair(
    runtime,
    coordinator,
    service,
    tmp_path,
    day,
    original,
    stored_quotes,
    client,
    revised,
):
    dataset = "fund_share"
    ports = runtime.ports
    payloads = FilesystemProviderPayloadStore(tmp_path)
    reader = SnapshotReadService(
        ports.snapshot_reader, payloads, ports.lifecycle_reader
    )
    assert reader.read(original.snapshot_id).frame["fd_share"][0] == 4.0
    revised_snapshot = next(
        item
        for item in ports.snapshot_reader.list_snapshots(dataset_id=dataset)
        if item.source_ticker_scope == frozenset({"159915.SZ"})
    )
    assert reader.read(revised_snapshot.snapshot_id).frame["fd_share"][0] == 74.0
    coverage = FundShareCoverage(
        Mock(
            get_etf_bars=stored_quotes,
            get_fund_share=lambda *_: runtime.store.read("market/etf/fund_share"),
        ),
        service,
        ports.snapshot_reader,
        ports.lifecycle_reader,
        payloads,
    )
    assert not coverage.qualifies(original, day)
    assert revised_snapshot.snapshot_id in (coverage.stored_gap("tushare", day) or "")
    assert coordinator.ingest_date(dataset, day).status == "failed"
    assert pl.read_parquet(tmp_path / "market/etf/fund_share/2026.parquet").filter(
        pl.col("instrument_id") == 5
    ).sort("knowledge_date").select("knowledge_date", "fd_share").rows() == [
        (date(2026, 11, 20), 4.0),
        (date(2026, 11, 30), 74.0),
    ]

    manager = BackfillManager(
        coordinator,
        service,
        completion_readers=BackfillCompletionReaders(
            ports.snapshot_reader, ports.lifecycle_reader
        ),
        fund_share_qualifies=coverage.qualifies,
    )
    assert manager.backfill_missing(dataset).success_count == 1
    assert manager.backfill_missing(dataset).total_dates == 0
    assert coverage.stored_gap("tushare", day) is None
    assert reader.read(original.snapshot_id).frame["fd_share"][0] == 4.0

    # The old date becomes a coverage hole even though its share receipt remains.
    stored_quotes.return_value = pl.DataFrame({"instrument_id": [5]})
    client.query.side_effect = [revised, revised]
    missing = manager.backfill_missing(dataset)
    assert missing.total_dates == 1
    assert missing.results[0].error == "ETF_COVERAGE_PENDING"
    stored_quotes.return_value = pl.DataFrame({"instrument_id": [5, 7]})
    assert manager.backfill_missing(dataset).success_count == 1
    assert manager.backfill_missing(dataset).total_dates == 0


@pytest.mark.pit
@pytest.mark.integration
def test_fund_share_complete_market_revision_preserves_older_vintage(
    tmp_path, service, time_machine, fund_share_repair_source
):
    dataset, day, _, _, _, market = fund_share_repair_source
    legacy = pl.DataFrame(
        {
            "source_ticker": ["159915.SZ"],
            "trade_date": [date.fromisoformat(day)],
            "knowledge_date": [date(2026, 11, 20)],
            "fd_share": [4.0],
            "fund_type": ["ETF"],
            "exchange": ["SZ"],
        }
    )
    revised = legacy.with_columns(
        pl.lit(date(2026, 11, 30)).alias("knowledge_date"),
        pl.lit(74.0).alias("fd_share"),
    )
    targeted = revised.with_columns(
        pl.lit(date(2026, 12, 1)).alias("knowledge_date"),
        pl.lit(75.0).alias("fd_share"),
    )
    market.fetch_fund_share = Mock(side_effect=[legacy, revised, targeted])
    market.fetch_etf_daily.return_value = _quote_rows(day, ["159915.SZ"]).with_columns(
        pl.lit(1, dtype=pl.UInt32).alias(ETF_DAILY_MARKET_RAW_ROWS)
    )
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset, "etf_daily")
    ) as runtime:
        market_query = Mock(
            get_etf_bars=Mock(return_value=pl.DataFrame({"instrument_id": [5]})),
            get_fund_share=lambda *_: pl.read_parquet(
                tmp_path / "market/etf/fund_share/2026.parquet"
            ),
        )
        coordinator, _ = _coordinator(
            runtime,
            _MarketSource(),
            service,
            market_fetcher=market,
            market_query=market_query,
        )
        assert coordinator.ingest_date("etf_daily", day).status == "success"
        assert coordinator.ingest_date(dataset, day).status == "success"
        time_machine.move_to("2026-11-30 10:00:00+08:00", tick=False)
        result = coordinator.ingest_date(dataset, day, force=True)
        assert result.status == "success", result

        ports = runtime.ports
        payloads = FilesystemProviderPayloadStore(tmp_path)
        coverage = FundShareCoverage(
            market_query,
            service,
            ports.snapshot_reader,
            ports.lifecycle_reader,
            payloads,
        )
        snapshots = covering_snapshots(
            ports.snapshot_reader, dataset=dataset, source="tushare", trade_date=day
        )
        original, latest = sorted(snapshots, key=lambda item: item.created_at)
        assert coverage.qualifies(latest, day)
        assert not coverage.qualifies(original, day)
        assert coverage.stored_gap("tushare", day) is None
        raw = market_query.get_fund_share(day, day)
        assert raw.select("knowledge_date", "fd_share").sort(
            "knowledge_date"
        ).rows() == [
            (date(2026, 11, 20), 4.0),
            (date(2026, 11, 30), 74.0),
        ]
        reader = SnapshotReadService(
            ports.snapshot_reader, payloads, ports.lifecycle_reader
        )
        assert reader.read(original.snapshot_id).frame["fd_share"].to_list() == [4.0]

        time_machine.move_to("2026-12-01 10:00:00+08:00", tick=False)
        result = coordinator.ingest_by_instrument(
            dataset,
            InstrumentIngestParams(ticker="159915.SZ", start_date=day, end_date=day),
        )
        assert result.status == "success", result
        assert not coverage.qualifies(latest, day)
        assert coverage.stored_gap("tushare", day) is not None


@pytest.mark.integration
@pytest.mark.pit
def test_exchange_share_archive_qualifies_only_with_its_quote_receipt(
    tmp_path, service, time_machine, fund_share_repair_source, monkeypatch
):
    dataset, day, _, _, _, market = fund_share_repair_source
    market.fetch_etf_daily.return_value = _quote_rows(day, ["159915.SZ"]).with_columns(
        pl.lit(1, dtype=pl.UInt32).alias(ETF_DAILY_MARKET_RAW_ROWS)
    )
    share_path = tmp_path / "market/etf/fund_share/2026.parquet"
    archive_path = tmp_path / "source_observations"
    archive = SourceObservationArchive(archive_path)
    market_query = Mock(
        get_etf_bars=Mock(return_value=pl.DataFrame({"instrument_id": [5]})),
        get_fund_share=lambda *_: (
            pl.read_parquet(share_path) if share_path.exists() else None
        ),
    )
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset, "etf_daily")
    ) as runtime:
        coordinator, _ = _coordinator(
            runtime,
            _MarketSource(),
            service,
            market_fetcher=market,
            market_query=market_query,
            fund_share_archive=archive,
        )
        assert coordinator.ingest_date("etf_daily", day).status == "success"
        ports = runtime.ports
        (quote,) = covering_snapshots(
            ports.snapshot_reader, dataset="etf_daily", source="tushare", trade_date=day
        )
        coverage = FundShareCoverage(
            market_query,
            service,
            ports.snapshot_reader,
            ports.lifecycle_reader,
            FilesystemProviderPayloadStore(tmp_path),
            source_archive=archive,
        )
        archive_source = "sse_szse"
        context = replace(
            coordinator._post_ingest_context(),
            source_name=archive_source,
            result_handler=IngestionResultHandler(None, archive_source),
            fund_share_quote_snapshot_id=quote.snapshot_id,
            fund_share_archive=archive,
        )
        time_machine.move_to("2026-11-30 10:00:00+08:00", tick=False)
        shares = pl.DataFrame(
            {
                "source_ticker": ["159915.SZ"],
                "instrument_id": [5],
                "trade_date": [date.fromisoformat(day)],
                "knowledge_date": [date(2026, 12, 1)],
                "fd_share": [74.0],
                "fund_type": ["ETF"],
                "exchange": ["SZ"],
                "source": ["szse"],
            }
        )
        missing = process_fetched_data(
            shares,
            dataset,
            day,
            False,
            ctx=context,
            partition_days=(day,),
        )
        assert missing.status == "failed"
        assert not share_path.exists()
        with source_observation_scope():
            raw_ids = _retain_exchange_share_fixture(archive_path, day)
            bad = process_fetched_data(
                shares,
                dataset,
                day,
                False,
                ctx=replace(context, fund_share_quote_snapshot_id="other"),
                partition_days=(day,),
            )
            assert bad.status == "failed"
            for altered in (
                shares.with_columns(pl.lit(75.0).alias("fd_share")),
                shares.with_columns(pl.lit(date(2026, 11, 20)).alias("knowledge_date")),
                shares.with_columns(pl.lit(date(2026, 11, 20)).alias("trade_date")),
            ):
                assert (
                    process_fetched_data(
                        altered, dataset, day, False, ctx=context, partition_days=(day,)
                    ).status
                    == "failed"
                )
            assert not share_path.exists()
            result = process_fetched_data(
                shares, dataset, day, False, ctx=context, partition_days=(day,)
            )
        assert result.status == "success", result
        time_machine.move_to("2026-11-30 10:01:00+08:00", tick=False)
        with source_observation_scope():
            repeat_ids = _retain_exchange_share_fixture(archive_path, day)
            repeat = process_fetched_data(
                shares, dataset, day, False, ctx=context, partition_days=(day,)
            )
        assert repeat.status == "success", repeat
        (receipt,) = covering_snapshots(
            ports.snapshot_reader,
            dataset=dataset,
            source=archive_source,
            trade_date=day,
        )
        assert coverage.qualifies(receipt, day)
        assert not coverage.qualifies(replace(receipt, response_metadata=()), day)
        assert coverage.stored_gap(archive_source, day) is None
        report = CatalogQueryFacade(
            Mock(spec=DataCatalogReader),
            snapshot_reader=ports.snapshot_reader,
            lifecycle_reader=ports.lifecycle_reader,
            fund_share_assess=coverage.catalog_coverage,
        ).get_source_health_report(
            dataset_id=dataset, trade_date=day, available_sources=("tushare",)
        )
        assert report.selected_source == archive_source
        assert report.selected_freshness_status == "fresh"
        assert coordinator.ingest_date(dataset, day).status == "skipped"
        assert coordinator.ingest_date(dataset, day, force=True).status == "skipped"
        assert (
            BackfillManager(
                coordinator,
                service,
                completion_readers=BackfillCompletionReaders(
                    ports.snapshot_reader, ports.lifecycle_reader
                ),
                fund_share_qualifies=coverage.qualifies,
            )
            .backfill_missing(dataset)
            .total_dates
            == 0
        )
        _assert_mixed_share_chunk(
            coordinator, ports, market, service, shares, day, monkeypatch
        )
        _verify_recovery_requires_an_intact_batch(
            archive, tmp_path / "runtime.sqlite", raw_ids[-1], repeat_ids[-1]
        )
        assert not coverage.qualifies(receipt, day)
        assert coverage.stored_gap(archive_source, day) is not None
        _assert_incomplete_archive_protects_history(
            coordinator, ports, coverage, day, time_machine
        )


def _assert_mixed_share_chunk(
    coordinator, ports, market, service, shares, day, monkeypatch
):
    following = date.fromisoformat(day) + timedelta(days=1)
    target = following.isoformat()
    monkeypatch.setattr(
        service, "is_trading_day", lambda selected: selected in (day, target)
    )
    market.fetch_etf_daily.return_value = _quote_rows(
        target, ["159915.SZ"]
    ).with_columns(pl.lit(1, dtype=pl.UInt32).alias(ETF_DAILY_MARKET_RAW_ROWS))
    assert coordinator.ingest_date("etf_daily", target).status == "success"
    market.fetch_fund_share = Mock(
        return_value=shares.with_columns(
            pl.lit(following).alias("trade_date"), pl.lit("tushare").alias("source")
        )
    )
    result = coordinator.ingest_chunk(
        "fund_share",
        chunk_id="protected-month",
        request_start=day,
        request_end=target,
        partition_dates=(day, target),
    )
    assert result.status == "success", result
    market.fetch_fund_share.assert_called_once()
    assert ports.ingestion_log_store.get_log("fund_share", "tushare", day) is None
    log = ports.ingestion_log_store.get_log("fund_share", "tushare", target)
    assert log is not None
    assert log.status is IngestionStatus.SUCCESS


def _assert_incomplete_archive_protects_history(
    coordinator, ports, coverage, day, time_machine
):
    source = "sse_szse"
    dataset = "fund_share"
    time_machine.move_to("2026-11-30 10:02:00+08:00", tick=False)
    partition = ingestion_partition_id(
        source=source, dataset=dataset, start=day, end=day
    )
    ports.lifecycle_writer.plan_partition(
        PartitionCheckpoint(
            chunk_id=f"{partition}:revision:interrupted",
            dataset_id=dataset,
            source=source,
            request_start=day,
            request_end=day,
            status=PartitionLifecycleStatus.PLANNED,
            payload_id=None,
            complete_evidence_id=None,
            error_code=None,
            updated_at=datetime.now(UTC),
        )
    )
    assert coverage.market_receipt(source, day) is None
    assert coverage.has_exchange_history(day)
    assert (
        coordinator.ingest_date(dataset, day, force=True).error
        == "ETF_COVERAGE_PENDING"
    )
    result = coordinator.ingest_chunk(
        dataset,
        chunk_id="pending-archive-month",
        request_start=day,
        request_end=day,
        partition_dates=(day,),
        force=True,
    )
    assert result.error == "ETF_COVERAGE_PENDING"


def _verify_recovery_requires_an_intact_batch(
    archive, database, first_link, repeat_link
):
    with closing(sqlite3.connect(database)) as connection:
        delete = "DELETE FROM provider_snapshot_raw_observations WHERE observation_id=?"
        with connection:
            connection.execute(delete, (first_link,))
        archive.verify(metadata_database=database)
        with connection:
            connection.execute(delete, (repeat_link,))
    with pytest.raises(ValueError, match="No complete exchange share disclosure batch"):
        archive.verify(metadata_database=database)


def _retain_exchange_share_fixture(archive_path: Path, day: str) -> tuple[str, ...]:
    def retain(source: str, url: str, body: bytes, form: str = "json") -> str:
        return SourceObservationArchive(archive_path, source=source).retain(
            api_name="published_etf_share_census",
            fields="units",
            parameters={"trade_date": day, "url": url},
            data={
                "encoding": "base64",
                "format": form,
                "content": base64.b64encode(body).decode("ascii"),
                "source_sha256": sha256(body).hexdigest(),
                "source_acquired_at": datetime.now(UTC).isoformat(),
            },
        )

    sse = (
        "https://query.sse.com.cn/commonQuery.do?"
        f"isPagination=true&pageHelp.pageNo=1&STAT_DATE={day}&sqlId=COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM"
    )
    ordinary = [{"STAT_DATE": day, "SEC_CODE": "562720", "TOT_VOL": "6.0"}]
    standard = retain(
        "sse",
        sse + "_SEARCH_L",
        json.dumps(
            {"pageHelp": {"pageNo": 1, "pageCount": 1, "total": 1}, "result": ordinary}
        ).encode(),
    )
    cash = retain(
        "sse",
        sse + "_JYXJJ_SEARCH_L",
        json.dumps(
            {"pageHelp": {"pageNo": 1, "pageCount": 0, "total": 0}, "result": []}
        ).encode(),
    )
    szse = "https://www.szse.cn/api/report/ShowReport"
    scope = f"CATALOGID=scsj_fund_jjgm&jjlb=ETF&TABKEY=tab1&txtStart={day}&txtEnd={day}"
    workbook = BytesIO()
    rows = [
        ("日期", "基金代码", "基金简称", "基金规模(份)"),
        (day, "159915  ", "ETF", "740,000"),
    ]
    xml = "".join(
        "<row>" + "".join(f"<c><is><t>{field}</t></is></c>" for field in row) + "</row>"
        for row in rows
    )
    with ZipFile(workbook, "w") as zipped:
        zipped.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{xml}</sheetData></worksheet>',
        )
    export = retain(
        "szse", f"{szse}?SHOWTYPE=xlsx&{scope}", workbook.getvalue(), "xlsx"
    )
    count = retain(
        "szse",
        f"{szse}/data?SHOWTYPE=JSON&{scope}",
        b'[{"metadata":{"recordcount":1}}]',
    )
    return standard, cash, export, count


@pytest.mark.pit
@pytest.mark.parametrize(
    ("day", "ticker", "units"),
    [
        ("2018-02-13", "159927.SZ", "819.2168"),
        ("2018-11-05", "159942.SZ", "1549.3705"),
        ("2023-11-24", "159853.SZ", "925.1992"),
    ],
)
def test_share_archive_accepts_only_verified_issuer_supplement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    time_machine,
    day: str,
    ticker: str,
    units: str,
):
    time_machine.move_to("2026-11-30 10:00:00+08:00", tick=False)
    exchange = _retain_exchange_share_fixture(tmp_path, day)
    document = exchange_share._FINAL_SHARE_REPORTS[day]
    archive = SourceObservationArchive(tmp_path, source=document.source)
    report = b"%PDF-verified liquidation fixture"
    monkeypatch.setitem(
        exchange_share._FINAL_SHARE_REPORTS,
        day,
        replace(document, digest=sha256(report).hexdigest()),
    )
    url = f"https://{document.host}{document.path}"
    if document.download_path:
        url = f"{url}?filePath={document.download_path}"

    def retain(pdf: bytes, source_ticker: str) -> str:
        return archive.retain(
            api_name=document.api,
            fields=document.fields,
            parameters={
                "trade_date": day,
                "source_ticker": source_ticker,
                "url": url,
            },
            data={
                "encoding": "base64",
                "format": "pdf",
                "content": base64.b64encode(pdf).decode("ascii"),
                "source_sha256": sha256(pdf).hexdigest(),
                "source_acquired_at": datetime.now(UTC).isoformat(),
                "source_publication_date": document.published.isoformat(),
            },
        )

    proof = retain(report, ticker)
    shares, earliest = exchange_share.read_exchange_fund_shares(
        archive.read, (*exchange, proof), day
    )
    assert shares == {
        "562720.SH": Decimal("6"),
        "159915.SZ": Decimal("74"),
        ticker: Decimal(units),
    }
    assert earliest == date(2026, 12, 1)
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript("""
            CREATE TABLE provider_snapshots (
                snapshot_id, request_start, dataset_id, source
            );
            CREATE TABLE ingestion_partition_checkpoints (complete_evidence_id, status);
            CREATE TABLE provider_snapshot_raw_observations (
                snapshot_id, observation_id, observed_at
            );
        """)
        snapshot = "snapshot:sse_szse:fund_share:sha256:liquidation"
        connection.execute(
            "INSERT INTO provider_snapshots VALUES (?, ?, 'fund_share', 'sse_szse')",
            (snapshot, day),
        )
        connection.execute(
            "INSERT INTO ingestion_partition_checkpoints VALUES (?, 'COMPLETE')",
            (snapshot,),
        )
        connection.executemany(
            "INSERT INTO provider_snapshot_raw_observations VALUES (?, ?, ?)",
            [(snapshot, raw_id, "2026-11-30") for raw_id in (*exchange, proof)],
        )
        exchange_share.verify_exchange_share_recovery(connection, archive.read)
        connection.execute(
            "DELETE FROM provider_snapshot_raw_observations WHERE observation_id=?",
            (proof,),
        )
        with pytest.raises(
            ValueError, match="No complete exchange share disclosure batch"
        ):
            exchange_share.verify_exchange_share_recovery(connection, archive.read)
    with pytest.raises(ValueError, match="Missing SSE ETF share disclosure"):
        exchange_share.read_exchange_fund_shares(
            archive.read, (*exchange[1:], proof), day
        )
    for invalid in (
        retain(report, "159915.SZ"),
        retain(report + b"tampered", ticker),
    ):
        with pytest.raises(ValueError, match="Unverified ETF final-day share report"):
            exchange_share.read_exchange_fund_shares(
                archive.read, (*exchange, invalid), day
            )


@pytest.mark.integration
@pytest.mark.parametrize("dataset", ["etf_daily", "fund_adj", "etf_nav"])
def test_etf_ingestion_rejects_wrong_instrument_on_each_attempt(
    tmp_path, service, fund_share_repair_source, dataset
):
    _, day, _, _, _, market = fund_share_repair_source
    wrong = _quote_rows(day, ["562720.SH"]).with_columns(
        pl.lit(1.0).alias("adj_factor"),
        pl.lit(1.0).alias("unit_nav"),
        pl.lit(date.fromisoformat(day)).alias("knowledge_date"),
    )
    fetch = {
        "etf_daily": market.fetch_etf_daily,
        "fund_adj": market.fetch_fund_adj,
        "etf_nav": market.fetch_fund_nav,
    }[dataset]
    fetch.return_value = wrong
    with _pipeline(tmp_path, dataset) as runtime:
        coordinator, _ = _coordinator(
            runtime, _MarketSource(), service, market_fetcher=market
        )
        request = InstrumentIngestParams(
            ticker="159915.SZ", start_date=day, end_date=day
        )
        for force in (False, True):
            rejected = coordinator.ingest_by_instrument(dataset, request, force=force)
            assert rejected.error == "SOURCE_CONTRACT_ERROR"
            assert "outside the requested instrument or dates" in rejected.message
        assert not runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset)


@pytest.mark.parametrize("wrong_ticker", [True, False])
def test_fund_share_rejects_rows_outside_instrument_request(
    tmp_path, service, fund_share_repair_source, wrong_ticker
):
    dataset, day, rows, _, _, market = fund_share_repair_source
    source_ticker = "159916.SZ" if wrong_ticker else "159915.SZ"
    response = rows.slice(3, 1).with_columns(
        pl.lit(source_ticker).alias("ts_code"),
        pl.lit("20261119" if wrong_ticker else "20261120").alias("trade_date"),
    )
    market.fetch_fund_share = ETFTushareAdapter(
        _client=Mock(query=Mock(return_value=response))
    ).fetch_fund_share
    with _pipeline(
        tmp_path, dataset, quality_checker=_quality_checker(dataset)
    ) as runtime:
        coordinator, _ = _coordinator(
            runtime, _MarketSource(), service, market_fetcher=market
        )
        rejected = coordinator.ingest_by_instrument(
            dataset,
            InstrumentIngestParams(ticker="159915", start_date=day, end_date=day),
        )
        assert rejected.error == "SOURCE_CONTRACT_ERROR"
        assert "outside the requested instrument or dates" in rejected.message
        assert not runtime.ports.lifecycle_reader.list_complete(dataset_id=dataset)


@pytest.mark.parametrize(("ticker", "instrument_id"), [("600247", 1), ("000760", 2)])
def test_retired_ingestion_repeats_without_duplicate_or_reassigned_rows(
    tmp_path, service, ticker, instrument_id
):
    with _pipeline(tmp_path, "stock_daily") as runtime:
        symbol = f"{ticker}.{'SH' if ticker == '600247' else 'SZ'}"
        source = Mock(spec=_MarketSource)
        source.fetch_stock_daily.return_value = pl.DataFrame(
            {
                "source_ticker": [symbol],
                "trade_date": [date(2012, 11, 15)],
                "knowledge_date": [date(2012, 11, 16)],
                "close": [10.0],
            }
        )
        coordinator, _ = _coordinator(runtime, source, service)
        params = InstrumentIngestParams(
            ticker=ticker, start_date="2012-01-01", end_date="2012-12-31"
        )
        first = coordinator.ingest_by_instrument("stock_daily", params)
        assert first.status == "success", first
        source.fetch_stock_daily.assert_called_once_with(
            source_ticker=symbol, start_date=params.start_date, end_date=params.end_date
        )
        rows = runtime.store.read("market/stock/bars")
        assert rows["instrument_id"].to_list() == [instrument_id]
        evidence = runtime.ports.lifecycle_reader.list_complete()
        snapshots = runtime.ports.snapshot_reader.list_snapshots()
        assert evidence
        assert len(snapshots) == 1
        repeated = coordinator.ingest_by_instrument("stock_daily", params)
        assert repeated.status == "success", repeated
        assert runtime.store.read("market/stock/bars").equals(rows)
        assert runtime.ports.lifecycle_reader.list_complete() == evidence
        assert len(runtime.ports.snapshot_reader.list_snapshots()) == 1

        source.fetch_stock_daily.return_value = (
            source.fetch_stock_daily.return_value.with_columns(
                pl.lit(-1.0).alias("close")
            )
        )
        with pytest.raises(AssertionError):
            coordinator.ingest_by_instrument("stock_daily", params)
        assert runtime.store.read("market/stock/bars").equals(rows)
        assert runtime.ports.lifecycle_reader.list_complete() == evidence

        source.fetch_stock_daily.return_value = (
            source.fetch_stock_daily.return_value.head(0)
        )
        empty_params = InstrumentIngestParams(
            ticker=ticker, start_date="2012-12-29", end_date="2012-12-30"
        )
        empty = coordinator.ingest_by_instrument("stock_daily", empty_params)
        # A zero-row observation is not full-market coverage or a transport failure.
        assert empty.status == "success", empty
        empty_snapshot = next(
            item
            for item in runtime.ports.snapshot_reader.list_snapshots()
            if item.row_count == 0
        )
        assert empty_snapshot.request_start == empty_params.start_date
        before_failure = runtime.ports.lifecycle_reader.list_complete()
        source.fetch_stock_daily.side_effect = SourceRateLimitError(
            message="injected provider rate limit", source="tushare"
        )
        failed = coordinator.ingest_by_instrument("stock_daily", empty_params)
        assert failed.status == "failed"
        assert failed.error == "RATE_LIMIT"
        assert runtime.ports.lifecycle_reader.list_complete() == before_failure
        assert runtime.store.read("market/stock/bars").equals(rows)


@pytest.mark.pit
@pytest.mark.parametrize(
    "dataset", ["income_statement", "balance_sheet", "cash_flow", "dividend"]
)
def test_historical_disclosures_use_announcement_identity(
    service, dataset, metadata_db, fundamental_store
):
    specs = {
        "income_statement": INCOME_STATEMENT_SPEC,
        "balance_sheet": BALANCE_SHEET_SPEC,
        "cash_flow": CASH_FLOW_SPEC,
        "dividend": DIVIDEND_SPEC,
    }
    writer = IngestionDataWriter(
        service, Mock(), fundamental_store, Mock(), Mock(), "tushare"
    )
    row: dict[str, object] = dict.fromkeys(specs[dataset].columns, 1.0)
    row.update(
        source_ticker="600247.SH",
        report_date=date(2012, 9, 30),
        knowledge_date=date(2012, 11, 15),
        effective_from=date(2012, 11, 15),
        effective_to=None,
    )
    if dataset == "dividend":
        row.update(ex_dividend_date=date(2012, 12, 5), div_proc="实施")
    frame = pl.DataFrame([row])
    result = writer.write_data(dataset, frame, "2012-11-15", OnDuplicate.KEEP_FIRST)
    assert result.rows_written == 1
    # Dataset names are the fixed test parameter set above.
    records = metadata_db.fetchall(f"SELECT instrument_id FROM {dataset}")
    assert [record["instrument_id"] for record in records] == [1]
    with pytest.raises(AppProcessError, match="identity date"):
        writer.write_data(dataset, frame.drop("knowledge_date"), "2012-11-15")
    with pytest.raises(AppProcessError, match="identity date"):
        writer.write_data(
            dataset,
            frame.with_columns(pl.lit(None).alias("knowledge_date")),
            "2012-11-15",
        )
    with pytest.raises(AppProcessError, match="invalid identity date"):
        writer.write_data(
            dataset,
            frame.with_columns(pl.lit("").alias("knowledge_date")),
            "2012-11-15",
        )
    assert [
        record["instrument_id"]
        for record in metadata_db.fetchall(f"SELECT instrument_id FROM {dataset}")
    ] == [1]

    # The reused code's later announcement maps to the new issuer even when
    # its report period or ex-dividend date still points back to 2012.
    announced = date(2025, 1, 15)
    later = frame.with_columns(
        pl.lit(announced).alias("knowledge_date"),
        pl.lit(announced).alias("effective_from"),
    )
    later_result = writer.write_data(
        dataset, later, announced.isoformat(), OnDuplicate.KEEP_FIRST
    )
    assert later_result.rows_written == 1
    assert sorted(
        record["instrument_id"]
        for record in metadata_db.fetchall(f"SELECT instrument_id FROM {dataset}")
    ) == [1, 4]


def _assert_membership_projection(service, reenter: bool) -> None:
    pool = service.universe
    # A same-day exit takes effect at that close whenever it was observed (ADR 0020);
    # only a later observed re-entry effective the same day keeps the member in.
    members = [3, 4] if reenter else [4]
    for cutoff, expected in (
        ("2026-01-05T14:59:59+08:00", []),
        ("2026-01-05T15:00:00+08:00", members),
        ("2026-01-05T15:00:01+08:00", members),
        ("2026-01-06T15:59:59+08:00", members),
        ("2026-01-06T16:00:00+08:00", members),
    ):
        assert (
            pool.get_members_at("sector-evidence", datetime.fromisoformat(cutoff))
            == expected
        )

    discover = _index_universe_discovery(Mock(), service)
    for instant in ("15:00:00", "15:00:01"):
        with pytest.raises(AppProcessError) as refusal:
            discover(
                universe_id="sector-evidence",
                asset_kind="stock",
                knowledge_cutoff=datetime.fromisoformat(f"2026-01-05T{instant}+08:00"),
            )
        assert refusal.value.details["reason"] == "ASSEMBLY_UNIVERSE_SCOPE_UNSUPPORTED"
        assert refusal.value.details["member_count"] == len(members)


@pytest.mark.pit
@pytest.mark.parametrize("reenter", [False, True])
def test_same_day_membership_exit_takes_effect_at_that_close(
    tmp_path, service, time_machine, reenter: bool
) -> None:
    pool = service.universe
    pool.create_universe("sector-evidence", "Sector", universe_type="sector")
    time_machine.move_to("2026-01-05T14:59:59+08:00", tick=False)
    members = [{"instrument_id": iid, "effective_from": "2026-01-05"} for iid in (3, 4)]
    pool.add_constituents("sector-evidence", members)

    time_machine.move_to("2026-01-05T15:00:01+08:00", tick=False)
    pool.replace_constituents("sector-evidence", members[1:], "2026-01-05")
    retained = pool.get_constituent_history("sector-evidence")
    assert [row["instrument_id"] for row in retained] == [3, 4]
    assert retained[0]["effective_to"] == "2026-01-05"

    # Replaying the roster does not move the original entry/exit observations.
    time_machine.move_to("2026-01-06T16:00:00+08:00", tick=False)
    pool.replace_constituents("sector-evidence", members[1:], "2026-01-05")
    assert pool.get_constituent_history("sector-evidence") == retained
    first_spell = retained[0]
    assert first_spell["known_at"] == "2026-01-05T06:59:59+00:00"
    assert first_spell["effective_to_known_at"] == "2026-01-05T07:00:01+00:00"
    assert first_spell["known_at_source"] == first_spell["effective_to_known_at_source"]
    assert str(first_spell["known_at_source"]).startswith("local:")
    if reenter:
        with pytest.raises(ValueError, match="disjoint observed exit"):
            pool.add_constituents(
                "sector-evidence",
                [
                    {
                        **members[0],
                        "known_at": "2026-01-05T15:00:00+08:00",
                        "known_at_source": "provider:earlier-notice",
                    }
                ],
            )
        assert pool.get_constituent_history("sector-evidence") == retained
        pool.replace_constituents("sector-evidence", members, "2026-01-05")
        with pytest.raises(ValueError, match="exit observation predates entry"):
            pool.remove_constituent(
                "sector-evidence",
                3,
                "2026-01-05",
                known_at="2026-01-06T15:59:59+08:00",
                known_at_source="provider:earlier-notice",
            )
        assert pool.get_universe("sector-evidence") == [3, 4]

    _assert_membership_projection(service, reenter)

    intervals = freeze_membership_intervals(
        service, "sector-evidence", start="2026-01-05", end="2026-01-07"
    )
    roster = list(
        freeze_roster(service, intervals, start="2026-01-05", source="tushare")
    )
    # The same-day spell spans no decision close, so the freeze leaves it out.
    spells = [row for row in roster if row["instrument_id"] == 3]
    assert len(spells) == reenter
    if reenter:
        assert spells[0]["effective_from"] == "2026-01-05"
        assert spells[0]["known_at"] == "2026-01-06T08:00:00+00:00"

    dates = [date(2026, 1, day) for day in (5, 6, 7, 8)]
    kept = sorted({int(str(row["instrument_id"])) for row in intervals})
    canonical = CanonicalDataService(tmp_path / "canonical")
    label_cutoff = datetime(2026, 1, 9, tzinfo=UTC)
    identity = publish_market_inputs(
        canonical,
        {
            "calendar": pl.DataFrame({"trade_date": dates, "is_open": [1] * 4}),
            "stock_daily": pl.DataFrame(
                {
                    "trade_date": dates * 2,
                    "instrument_id": [3] * 4 + [4] * 4,
                    "close": [10.0, 11.0, 12.0, 18.0, 10.0, 12.0, 15.0, 21.0],
                    "knowledge_date": dates * 2,
                }
            ),
        },
        roster=[{"instrument_id": iid} for iid in kept],
        membership=cast(list[dict[str, JsonValue]], intervals),
        scope_key="sector-evidence",
        source_cutoff=label_cutoff,
    )
    factor = pl.DataFrame(
        {
            "instrument_id": [3, 4] * 3,
            "trade_date": [day for day in dates[:3] for _ in range(2)],
            "value": [1.0, 2.0, 900.0, 2.0, 1.0, 2.0],
            "availability_time": [
                datetime(2026, 1, day, 6, tzinfo=UTC) for day in (5, 5, 6, 6, 7, 7)
            ],
        }
    ).filter(pl.col("instrument_id").is_in(kept))
    evaluation = ForwardReturnService(
        canonical=canonical, publication=canonical.bind(identity), factor_frame=factor
    )
    expected = [(dates[0], 4), (dates[1], 4), (dates[2], 4)]
    returns = [0.2, 0.25, 0.4]
    if reenter:
        # The re-entry is effective from 01-05, so the member is in on every close.
        expected = [(day, iid) for day in dates[:3] for iid in (3, 4)]
        returns = [0.1, 0.2, 1 / 11, 0.25, 0.5, 0.4]
    assert (
        evaluation.factor_frame.select("trade_date", "instrument_id").rows() == expected
    )
    assert evaluation.compute("stock", "2026-01-05", "2026-01-07", 1)[
        "forward_return"
    ].to_list() == pytest.approx(returns)


@pytest.mark.pit
def test_index_sync_records_only_actual_local_observations(
    service, metadata_db, time_machine
) -> None:
    universe_id = "000300.SH"
    pool = service.universe
    pool.create_universe(universe_id, "Test index", universe_type="index")
    metadata_db.executemany(
        "INSERT INTO index_weight (index_id, instrument_id, trade_date, weight) "
        "VALUES (?, ?, ?, ?)",
        [
            (universe_id, iid, day, 1.0)
            for iid, day in ((3, "2026-01-05"), (4, "2026-01-06"))
        ],
    )
    metadata_db.commit()

    time_machine.move_to("2026-01-05T14:30:00+08:00", tick=False)
    assert pool.sync_index_universe(universe_id, date(2026, 1, 5)) == 1
    time_machine.move_to("2026-01-07T10:00:00+08:00", tick=False)
    assert pool.sync_index_universe(universe_id, date(2026, 1, 6)) == 1

    pool.remove_constituent(
        universe_id,
        4,
        "2026-01-08",
        known_at="2026-01-07T09:30:00+08:00",
        known_at_source="provider:retained-notice",
    )
    by_id = {
        row["instrument_id"]: row
        for row in freeze_membership_intervals(
            service, universe_id, start="2026-01-05", end="2026-01-08"
        )
    }
    assert by_id[3]["effective_to"] == "2026-01-06"
    assert by_id[3]["effective_to_known_at"] == "2026-01-07T02:00:00+00:00"
    assert by_id[3]["known_at_source"] == "local:index_weight:000300.SH:2026-01-05"
    assert by_id[3]["effective_to_known_at_source"] == (
        "local:index_weight:000300.SH:2026-01-06"
    )
    assert by_id[4]["known_at"] == "2026-01-07T02:00:00+00:00"
    assert by_id[4]["effective_to_known_at"] == "2026-01-07T01:30:00+00:00"
    assert by_id[4]["effective_to_known_at_source"] == "provider:retained-notice"


@pytest.mark.pit
def test_legacy_membership_schema_upgrade_keeps_unproved_exit_unknown(
    tmp_path: Path,
) -> None:
    schema = (
        Path(__file__).parents[4] / "packages/data/src/ditto_data/scripts/schema.sql"
    )
    db_path = tmp_path / "legacy-metadata.sqlite"
    old_pool = SQLitePool(str(db_path), schema_path=schema)
    old_pool.init_schema()
    try:
        client = SQLiteClient(old_pool)
        service = make_historical_metadata(client)
        service.universe.create_universe(
            "legacy-sector", "Legacy", universe_type="sector"
        )
        client.execute("DROP TABLE universe_membership_observation")
        client.execute("DROP TABLE universe_constituent_prior_metadata")
        client.execute(
            "INSERT INTO universe_constituent "
            "(universe_id,instrument_id,effective_from,effective_to,created_at) "
            "VALUES ('legacy-sector',3,'2026-01-05','2026-01-06','2026-01-05 06:00:00')"
        )
        client.commit()
    finally:
        old_pool.close()
    upgraded = SQLitePool(str(db_path), schema_path=schema, validate_schema_shape=True)
    upgraded.init_schema()
    try:
        client = SQLiteClient(upgraded)
        retained = client.fetchall(
            "SELECT instrument_id, effective_from, effective_to, created_at "
            "FROM universe_constituent WHERE universe_id='legacy-sector'"
        )
        assert retained[0]["effective_to"] == "2026-01-06"
        assert retained[0]["created_at"] == "2026-01-05 06:00:00"
        assert (
            client.fetchval("SELECT COUNT(*) FROM universe_membership_observation") == 0
        )
        assert (
            client.fetchval("SELECT COUNT(*) FROM universe_constituent_prior_metadata")
            == 0
        )
    finally:
        upgraded.close()


@pytest.mark.pit
def test_legacy_created_at_is_not_a_membership_observation(
    service, metadata_db
) -> None:
    universe = service.universe
    universe.create_universe("legacy-index", "Legacy", universe_type="index")
    metadata_db.execute(
        "INSERT INTO universe_constituent "
        "(universe_id,instrument_id,effective_from,created_at) "
        "VALUES ('legacy-index',3,'2026-01-05','2026-01-05 06:30:00')"
    )
    metadata_db.commit()
    frozen = freeze_membership_intervals(
        service,
        "legacy-index",
        start="2026-01-05",
        end="2026-01-09",
    )
    assert frozen[0].get("known_at") is None
    with pytest.raises(ValueError, match="no observation time"):
        universe.get_members_at("legacy-index", datetime(2026, 1, 5, 7, tzinfo=UTC))


@pytest.mark.pit
def test_governance_discovers_the_registered_market_at_the_cutoff(
    service, time_machine
):
    pool = service.universe
    pool.create_universe(
        "csi_a_share",
        "All A shares",
        universe_type="derived",
        source_ref="instrument_registry",
    )
    time_machine.move_to("2026-01-05T14:59:59+08:00", tick=False)
    pool.add_constituents(
        "csi_a_share",
        [
            {
                "instrument_id": iid,
                "effective_from": "2026-01-05",
                "known_at": "2026-01-05T14:59:59+08:00",
                "known_at_source": "provider:registry-observation",
            }
            for iid in (3, 4)
        ],
    )
    time_machine.move_to("2026-01-05T15:00:01+08:00", tick=False)
    pool.remove_constituent(
        "csi_a_share",
        3,
        "2026-01-05",
        known_at="2026-01-05T15:00:01+08:00",
        known_at_source="provider:registry-observation",
    )

    index = Mock()
    index.snapshot_ids.side_effect = lambda dataset: (f"pinned:{dataset}",)
    discover = _index_universe_discovery(index, service)
    # The same-day exit took effect at the close, whenever it was observed.
    for instant in ("15:00:00", "15:00:01"):
        cutoff = datetime.fromisoformat(f"2026-01-05T{instant}+08:00")
        expected = [4]
        assert pool.get_members_at("csi_a_share", cutoff) == expected
        sources = discover(
            universe_id="csi_a_share", asset_kind="stock", knowledge_cutoff=cutoff
        )
        assert sources.master_snapshot_ids == ("pinned:stock_basic",)
        assert sources.status_snapshot_ids == ("pinned:stock_status",)
        assert sources.registry_member_ids == tuple(expected)

    pool.add_constituents(
        "csi_a_share",
        [
            {
                "instrument_id": 3,
                "effective_from": "2026-01-06",
                "known_at": "2026-01-05T16:00:00+08:00",
                "known_at_source": "provider:registry-observation",
            }
        ],
    )
    cutoff = datetime.fromisoformat("2026-01-06T16:00:00+08:00")
    before_reentry = discover(
        universe_id="csi_a_share",
        asset_kind="stock",
        as_of=date(2026, 1, 5),
        knowledge_cutoff=cutoff,
    )
    after_reentry = discover(
        universe_id="csi_a_share",
        asset_kind="stock",
        as_of=date(2026, 1, 6),
        knowledge_cutoff=cutoff,
    )
    assert before_reentry.registry_member_ids == (4,)
    assert after_reentry.registry_member_ids == (3, 4)
