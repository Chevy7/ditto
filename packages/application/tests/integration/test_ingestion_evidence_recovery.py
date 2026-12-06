"""Integration proof for the durable R2 ingestion evidence chain."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Literal, cast
from unittest.mock import Mock

import polars as pl
import pytest
from ditto_application.catalog_freshness import PersistedIngestionEvidenceVerifier
from ditto_application.commands.quality_check import CheckDataQualityHandler
from ditto_application.contracts import CheckDataQualityCommand
from ditto_application.exceptions import AppProcessError
from ditto_application.fund_share_coverage import FundShareCoverage
from ditto_application.processes.ingestion.backfill_manager import (
    BackfillCompletionReaders,
    BackfillManager,
)
from ditto_application.processes.ingestion.bootstrap_planner import BootstrapPlanner
from ditto_application.processes.ingestion.config import IngestionCoordinatorConfig
from ditto_application.processes.ingestion.coordinator import (
    IngestionCoordinator,
    IngestionServices,
    MarketServices,
)
from ditto_application.processes.ingestion.data_writer import IngestionDataWriter
from ditto_application.processes.ingestion.evidence_commit import (
    EvidenceCommitPorts,
    EvidenceCommitRequest,
    IngestionEvidenceCommitter,
    PartitionWriteIntent,
)
from ditto_application.processes.ingestion.list_date_inference import (
    ListDateInferenceService,
)
from ditto_application.processes.ingestion.ports import QualityCheckerProtocol
from ditto_application.processes.ingestion.post_ingest import (
    PostIngestContext,
    RequestWindow,
    process_fetched_data,
)
from ditto_application.processes.ingestion.result_handler import IngestionResultHandler
from ditto_application.processes.ingestion.types import SourceFetchers
from ditto_data.catalog import (
    DataAssetRef,
    DataCatalogEntry,
    DataSchemaFingerprint,
    default_dataset_metadata,
)
from ditto_data.catalog.dataset_spec import (
    ETF_DAILY_MARKET_CLASSIFIED_DATES,
    resolve_dataset_spec,
)
from ditto_data.catalog.provider_payload import (
    FilesystemProviderPayloadStore,
    ProviderPayloadArtifact,
)
from ditto_data.catalog.snapshot_completion import attests_empty_provider_response
from ditto_data.catalog.source_observation import SourceObservationArchive
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotDraft
from ditto_data.catalog.source_snapshot_store import SQLiteProviderSnapshotStore
from ditto_data.catalog.sqlite_store import SQLiteDataCatalog
from ditto_data.ingestion.ingestion_log_store import IngestionLogStore
from ditto_data.ingestion.partition_state import PartitionLifecycleStatus
from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
from ditto_data.models.ingestion import IngestionLog, IngestionStatus
from ditto_data.observability.metrics import register_metrics
from ditto_data.quality.engine import QualityEngine
from ditto_data.quality.quality_types import DQResult
from ditto_data.quality.spec import DQSpec
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.deps import MarketWriters
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_data.services.macro_service import MacroService
from ditto_data.services.market_service import MarketService
from ditto_data.services.market_write_service import MarketWriteService
from ditto_data.services.metadata_service import MetadataService
from ditto_data.sources.protocols import (
    CapitalFetcher,
    FundamentalFetcher,
    MacroFetcher,
    MarketFetcher,
    MetadataFetcher,
)
from ditto_data.storage.market.etf.bars import EtfBarsWriter
from ditto_data.storage.market.etf.fund_share.writer import FundShareWriter
from ditto_data.storage.market.etf.status import EtfStatusWriter
from ditto_data.storage.market.stock.adj import StockAdjFactorWriter
from ditto_data.storage.market.stock.bars import StockBarsWriter
from ditto_data.storage.market.stock.status import StockStatusWriter
from ditto_data.storage.runtime.ingestion import IngestionLogReader, IngestionLogWriter
from ditto_platform.foundation import (
    ParquetStore,
    SQLiteClient,
    SQLitePool,
)
from ditto_platform.foundation.storage import parquet_store


def _request() -> EvidenceCommitRequest:
    now = datetime(2026, 7, 18, 8, 30, tzinfo=UTC)
    asset = DataAssetRef(dataset_id="stock_daily", namespace="market")
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="stock_daily",
            source="tushare",
            request_start="2026-07-17",
            request_end="2026-07-17",
            schema_version="market.stock_daily.v1",
            checksum="sha256:payload",
            canonical_asset=asset,
            request_parameters_hash="sha256:request",
            response_metadata=(("snapshot_layer", "normalized_provider_payload"),),
            row_count=1,
            payload_uri="stock_daily/2026/07/17.parquet",
            payload_retained=True,
            created_at=now,
        )
    )
    return EvidenceCommitRequest(
        chunk_id="chunk:tushare:stock_daily:2026-07-17",
        dataset_id="stock_daily",
        source="tushare",
        request_start="2026-07-17",
        request_end="2026-07-17",
        provider_snapshot=snapshot,
        catalog_entry=DataCatalogEntry(
            asset=asset,
            storage_uri="stock_daily/2026/07/17.parquet",
            schema=DataSchemaFingerprint(
                schema_hash="schema:sha256:stock-daily",
                row_count=1,
                created_at=now,
                schema_version="market.stock_daily.v1",
                columns=("instrument_id", "trade_date", "close"),
            ),
            source="tushare",
            freshness_at=now,
            source_snapshot_id=snapshot.snapshot_id,
        ),
        quality_levels=("l1", "l2"),
        # #394:log 内容与 provider snapshot 的 checksum/row_count 逐字节一致。
        success_log=IngestionLog(
            dataset="stock_daily",
            source="tushare",
            trade_date="2026-07-17",
            status=IngestionStatus.SUCCESS,
            checksum="sha256:payload",
            rows=1,
        ),
    )


@pytest.mark.integration
def test_evidence_chain_persists_and_completed_replay_is_idempotent(
    tmp_path: Path,
) -> None:
    """Persist every evidence port, then prove a completed replay writes nothing."""
    register_metrics()
    pool = SQLitePool(str(tmp_path / "runtime.sqlite"))
    client = SQLiteClient(pool)
    lifecycle = SQLitePartitionLifecycleStore(client)
    store_now = datetime(2026, 7, 18, 9, 0, tzinfo=UTC)
    snapshots = SQLiteProviderSnapshotStore(client, now=lambda: store_now)
    catalog = SQLiteDataCatalog(client)
    logs = IngestionLogStore(IngestionLogReader(client), IngestionLogWriter(client))
    request = _request()
    committer = IngestionEvidenceCommitter(
        ports=EvidenceCommitPorts(
            lifecycle_reader=lifecycle,
            lifecycle_writer=lifecycle,
            snapshot_writer=snapshots,
            snapshot_reader=snapshots,
            catalog_writer=catalog,
            ingestion_log_store=logs,
        ),
        now=lambda: store_now,
    )

    try:
        first = committer.commit(request)
        event_count_after_first = len(lifecycle.list_events(request.chunk_id))
        second = committer.commit(request)

        assert first.completed is True
        assert second.completed is True
        checkpoint = lifecycle.get_checkpoint(request.chunk_id)
        assert checkpoint is not None
        assert checkpoint.status is PartitionLifecycleStatus.COMPLETE
        assert len(lifecycle.list_events(request.chunk_id)) == event_count_after_first
        # 首次本地观察即首条观察事件(追加时钟,不早于首次可见)。
        assert snapshots.get_snapshot(request.provider_snapshot.snapshot_id) == (
            replace(
                request.provider_snapshot,
                observations=(store_now,),
                response_metadata=(
                    ("canonical_checksum", "sha256:payload"),
                    ("canonical_row_count", "1"),
                    ("snapshot_layer", "normalized_provider_payload"),
                ),
            )
        )
        observed_again = request.provider_snapshot.created_at.replace(hour=10)
        replay = replace(
            request,
            provider_snapshot=replace(
                request.provider_snapshot, created_at=observed_again
            ),
        )
        assert committer.commit(replay).completed
        stored = snapshots.get_snapshot(request.provider_snapshot.snapshot_id)
        assert stored is not None
        # 首次观察与重观察都作为有序事件保留。
        assert stored.observations == (store_now, observed_again)
        unattested = replace(
            replay,
            quality_levels=(),
            provider_snapshot=replace(
                replay.provider_snapshot, created_at=observed_again.replace(hour=11)
            ),
        )
        rejected = committer.commit(unattested)
        assert not rejected.completed
        assert rejected.error_code == "DQ_EVIDENCE_MISSING"
        assert snapshots.get_snapshot(request.provider_snapshot.snapshot_id) == stored
        assert catalog.get_asset(request.catalog_entry.asset) == request.catalog_entry
        saved_log = logs.get_log("stock_daily", "tushare", "2026-07-17")
        assert saved_log is not None
        assert saved_log.attempts == 1
        IngestionResultHandler(logs, "tushare").handle_unknown_error(
            "stock_daily", "2026-07-17", ValueError("rejected conflicting retry")
        )
        assert committer.commit(request).completed
        restored = logs.get_log("stock_daily", "tushare", "2026-07-17")
        assert restored is not None
        assert restored.status is IngestionStatus.SUCCESS

    finally:
        pool.close()


@pytest.mark.integration
def test_completed_payload_relocation_creates_idempotent_revision(
    tmp_path: Path,
) -> None:
    register_metrics()
    pool = SQLitePool(str(tmp_path / "runtime.sqlite"))
    client = SQLiteClient(pool)
    lifecycle = SQLitePartitionLifecycleStore(client)
    snapshots = SQLiteProviderSnapshotStore(client)
    logs = IngestionLogStore(IngestionLogReader(client), IngestionLogWriter(client))
    committer = IngestionEvidenceCommitter(
        ports=EvidenceCommitPorts(
            lifecycle_reader=lifecycle,
            lifecycle_writer=lifecycle,
            snapshot_writer=snapshots,
            snapshot_reader=snapshots,
            catalog_writer=SQLiteDataCatalog(client),
            ingestion_log_store=logs,
        )
    )
    request = _request()
    try:
        assert committer.commit(request).completed
        checkpoint = lifecycle.get_checkpoint(request.chunk_id)
        # A repeated annual calendar payload can have a different ingestion-day
        # storage URI. Preserve the old binding and attest a separate revision.
        relocated = replace(
            request,
            ingestion_date="2026-07-18",
            catalog_entry=replace(
                request.catalog_entry, storage_uri="stock_daily/relocated.parquet"
            ),
            success_log=replace(request.success_log, trade_date="2026-07-18"),
        )
        moved = committer.commit(relocated)
        assert moved.completed
        assert moved.chunk_id != request.chunk_id
        assert lifecycle.get_checkpoint(request.chunk_id) == checkpoint
        moved_checkpoint = lifecycle.get_checkpoint(moved.chunk_id)
        assert moved_checkpoint is not None
        assert moved_checkpoint.status is PartitionLifecycleStatus.COMPLETE
        event_count = len(lifecycle.list_events(moved.chunk_id))
        assert committer.commit(relocated) == moved
        assert len(lifecycle.list_events(moved.chunk_id)) == event_count
        assert logs.get_log("stock_daily", "tushare", "2026-07-18") is not None
    finally:
        pool.close()


@pytest.mark.integration
@pytest.mark.parametrize(
    "failed_stage",
    [
        PartitionLifecycleStatus.PAYLOAD_COMMITTED,
        PartitionLifecycleStatus.COMPLETE,
    ],
)
def test_retry_after_evidence_write_before_checkpoint_does_not_duplicate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed_stage: PartitionLifecycleStatus,
) -> None:

    register_metrics()
    pool = SQLitePool(str(tmp_path / "runtime.sqlite"))
    client = SQLiteClient(pool)
    lifecycle = SQLitePartitionLifecycleStore(client)
    snapshots = SQLiteProviderSnapshotStore(client)
    catalog = SQLiteDataCatalog(client)
    logs = IngestionLogStore(IngestionLogReader(client), IngestionLogWriter(client))
    request = _request()
    committer = IngestionEvidenceCommitter(
        ports=EvidenceCommitPorts(
            lifecycle_reader=lifecycle,
            lifecycle_writer=lifecycle,
            snapshot_writer=snapshots,
            snapshot_reader=snapshots,
            catalog_writer=catalog,
            ingestion_log_store=logs,
        )
    )
    advance = lifecycle.advance_partition
    should_fail = True

    def fail_once(
        chunk_id: str,
        to_status: PartitionLifecycleStatus,
        *,
        occurred_at: datetime,
        evidence_id: str | None = None,
    ):
        nonlocal should_fail
        if should_fail and to_status is failed_stage:
            should_fail = False
            raise OSError("injected checkpoint persistence failure")
        return advance(
            chunk_id, to_status, occurred_at=occurred_at, evidence_id=evidence_id
        )

    monkeypatch.setattr(lifecycle, "advance_partition", fail_once)
    try:
        assert not committer.commit(request).completed
        failure = logs.get_log("stock_daily", "tushare", "2026-07-17")
        assert failure is not None
        assert failure.status is IngestionStatus.FAIL
        assert failure.attempts == 1
        assert failure.rows == 1
        retry = replace(
            request,
            provider_snapshot=replace(
                request.provider_snapshot, created_at=datetime(2026, 7, 19, tzinfo=UTC)
            ),
        )
        assert committer.commit(retry).completed
        assert len(snapshots.list_snapshots()) == 1
        log = logs.get_log("stock_daily", "tushare", "2026-07-17")
        assert log is not None
        assert log.attempts == 2
        events = lifecycle.list_events(request.chunk_id)
        assert committer.commit(retry).completed
        assert logs.get_log("stock_daily", "tushare", "2026-07-17") == log
        assert lifecycle.list_events(request.chunk_id) == events
    finally:
        pool.close()


@dataclass(frozen=True)
class _Pipeline:
    context: PostIngestContext
    writer: IngestionDataWriter
    store: ParquetStore
    market: MarketWriteService
    ports: EvidenceCommitPorts
    logs: IngestionLogStore


@contextmanager
def _pipeline(
    tmp_path: Path,
    dataset: str,
    *,
    display: Literal["allowed", "restricted"] = "restricted",
    snapshot_now: Callable[[], datetime] | None = None,
    quality_checker: QualityCheckerProtocol | None = None,
) -> Iterator[_Pipeline]:
    class QualityChecker:
        def handle(self, cmd: CheckDataQualityCommand) -> tuple[pl.DataFrame, DQResult]:
            minimum = cmd.df["close"].min()
            assert minimum is not None
            # close 列最小值是数值字面量（运行时校验窄化 PythonLiteral 联合）.
            assert isinstance(minimum, (int, float))
            assert minimum > 0
            return cmd.df, DQResult(cmd.dataset, passed=True, write_levels=("l1", "l2"))

    register_metrics()
    pool = SQLitePool(str(tmp_path / "runtime.sqlite"))
    client = SQLiteClient(pool)
    lifecycle = SQLitePartitionLifecycleStore(client)
    snapshots = SQLiteProviderSnapshotStore(client, now=snapshot_now)
    catalog = SQLiteDataCatalog(client)
    logs = IngestionLogStore(IngestionLogReader(client), IngestionLogWriter(client))
    ports = EvidenceCommitPorts(
        lifecycle_reader=lifecycle,
        lifecycle_writer=lifecycle,
        snapshot_writer=snapshots,
        snapshot_reader=snapshots,
        catalog_writer=catalog,
        ingestion_log_store=logs,
    )
    committer = IngestionEvidenceCommitter(ports=ports, now=snapshot_now)
    store = ParquetStore(
        tmp_path, key_columns=("instrument_id", "trade_date"), date_column="trade_date"
    )
    market = MarketWriteService(
        MarketWriters(
            stock_bars=StockBarsWriter(store),
            stock_status=StockStatusWriter(store),
            stock_adj=StockAdjFactorWriter(store),
            etf_bars=EtfBarsWriter(store),
            etf_status=EtfStatusWriter(store),
            fund_share=FundShareWriter(
                ParquetStore(
                    tmp_path,
                    key_columns=resolve_dataset_spec(dataset).primary_key,
                    date_column="trade_date",
                )
            )
            if dataset == "fund_share"
            else None,
        ),
    )
    writer = IngestionDataWriter(
        metadata_service=cast(MetadataService, None),
        market_write_service=market,
        fundamental_store=cast(FundamentalStore, None),
        capital_store=cast(CapitalStore, None),
        macro_service=cast(MacroService, None),
        source_name="tushare",
    )
    payloads = FilesystemProviderPayloadStore(tmp_path)
    ctx = PostIngestContext(
        result_handler=IngestionResultHandler(logs, "tushare"),
        data_writer=writer,
        list_date_inference=cast(ListDateInferenceService, None),
        source_name="tushare",
        catalog_reader=catalog,
        quality_checker=quality_checker or QualityChecker(),
        evidence_committer=committer,
        provider_payload_writer=payloads,
        provider_payload_reader=payloads,
    )
    try:
        yield _Pipeline(ctx, writer, store, market, ports, logs)
    finally:
        pool.close()


def _bars() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1000001, 1000001],
            "trade_date": [date(2026, 7, 16), date(2026, 7, 17)],
            "close": [10.0, 20.0],
        }
    )


@pytest.mark.integration
def test_no_rules_cannot_complete_write_but_verified_zero_event_can(tmp_path):
    day = "2026-07-16"
    gate = CheckDataQualityHandler(QualityEngine(DQSpec()))
    with _pipeline(tmp_path, "stock_daily", quality_checker=gate) as runtime:
        df = _bars().head(1)
        result = process_fetched_data(
            df, "stock_daily", day, False, ctx=runtime.context
        )
        assert result.error == "DQ_NOT_CONFIGURED"
        assert result.quality_evidence is None
        assert runtime.ports.snapshot_reader.list_snapshots() == ()
        assert runtime.ports.lifecycle_reader.list_complete() == ()
        assert list(tmp_path.rglob("*.parquet")) == []
        log = runtime.logs.get_log("stock_daily", "tushare", day)
        assert log is not None
        assert log.error_code == "DQ_NOT_CONFIGURED"

        result = process_fetched_data(
            pl.DataFrame(), "top_list", day, False, ctx=runtime.context
        )
        assert result.status == "success", result
        assert result.quality_evidence is not None
        assert result.quality_evidence.status == "not_applicable_no_new_rows"
        assert result.quality_evidence.levels == ()
        (snapshot,) = runtime.ports.snapshot_reader.list_snapshots()
        (checkpoint,) = runtime.ports.lifecycle_reader.list_complete()
        assert attests_empty_provider_response(snapshot)
        assert checkpoint.complete_evidence_id == snapshot.snapshot_id


@pytest.mark.integration
@pytest.mark.parametrize(
    ("dataset", "instrument_source"),
    [
        ("etf_daily", "tushare"),
        ("fund_adj", "tushare"),
        ("etf_nav", "tushare"),
        ("balance_sheet", "cninfo"),
        ("balance_sheet", "neeq"),
        ("balance_sheet", "sse"),
    ],
)
def test_instrument_completion_preserves_market_day_evidence(
    tmp_path, dataset, instrument_source
):
    original = _request()
    day = original.request_start
    with _pipeline(tmp_path, dataset) as runtime:
        committer = IngestionEvidenceCommitter(ports=runtime.ports)
        metadata = default_dataset_metadata()[dataset]
        asset = DataAssetRef(dataset_id=dataset, namespace=metadata.domain)
        schema_version = metadata.schema_version
        assert schema_version is not None

        def request(ticker=None):
            source = instrument_source if ticker else "tushare"
            checksum = "instrument" if ticker else "market"
            rows = 1 if ticker else 1721
            snapshot = ProviderSnapshot.create(
                ProviderSnapshotDraft(
                    dataset_id=dataset,
                    source=source,
                    request_start=day,
                    request_end=day,
                    schema_version=schema_version,
                    checksum=checksum,
                    canonical_asset=asset,
                    request_parameters_hash=checksum,
                    response_metadata=(
                        (("source_ticker", ticker),)
                        if ticker
                        else (
                            ((ETF_DAILY_MARKET_CLASSIFIED_DATES, day),)
                            if dataset == "etf_daily"
                            else ()
                        )
                    ),
                    row_count=rows,
                    payload_retained=True,
                    payload_uri=f"{checksum}.parquet",
                    created_at=original.provider_snapshot.created_at,
                )
            )
            return replace(
                original,
                chunk_id=(
                    f"partition:{source}:{dataset}:{ticker}:{day}:{day}"
                    if ticker
                    else f"partition:tushare:{dataset}:{day}:{day}"
                ),
                dataset_id=dataset,
                source=source,
                provider_snapshot=snapshot,
                catalog_entry=replace(
                    original.catalog_entry,
                    asset=asset,
                    storage_uri=f"{metadata.storage_uri_prefixes[0]}2026",
                    schema=replace(
                        original.catalog_entry.schema, schema_version=schema_version
                    ),
                    source_snapshot_id=snapshot.snapshot_id,
                    source=source,
                ),
                success_log=replace(
                    original.success_log,
                    dataset=dataset,
                    source=source,
                    checksum=checksum,
                    rows=rows,
                ),
            )

        market = request()
        assert committer.commit(market).completed
        before = runtime.logs.get_log(dataset, "tushare", day)
        assert before is not None
        catalog = runtime.context.catalog_reader
        assert catalog is not None
        catalog_before = catalog.get_asset(asset)
        assert catalog_before is not None
        instrument = request("000040.SZ" if dataset == "balance_sheet" else "562720.SH")
        if instrument_source != "tushare":
            unscoped = replace(
                instrument,
                provider_snapshot=replace(
                    instrument.provider_snapshot, response_metadata=()
                ),
            )
            with pytest.raises(AppProcessError, match="exactly one instrument"):
                committer.commit(unscoped)
        assert committer.commit(instrument).completed
        assert committer.commit(instrument).completed
        assert catalog.get_asset(asset) == catalog_before
        checkpoint = runtime.ports.lifecycle_reader.get_checkpoint(instrument.chunk_id)
        assert checkpoint is not None
        assert checkpoint.status is PartitionLifecycleStatus.COMPLETE
        committer.prepare_payload_write(
            PartitionWriteIntent(
                instrument.chunk_id,
                day,
                day,
                FilesystemProviderPayloadStore(tmp_path).retain_payload(
                    dataset_id=dataset,
                    source=instrument_source,
                    payload=_bars().head(1),
                ),
            )
        )
        assert runtime.ports.lifecycle_reader.list_incomplete(dataset_id=dataset)
        assert runtime.logs.get_log(dataset, "tushare", day) == before
        if instrument_source != "tushare":
            assert runtime.logs.get_log(dataset, instrument_source, day) is None
        verifier = PersistedIngestionEvidenceVerifier(
            runtime.ports.snapshot_reader,
            runtime.ports.lifecycle_reader,
            runtime.logs,
        )
        assert verifier.verify_exact_date(
            dataset=dataset,
            source="tushare",
            trade_date=day,
            checksum="market",
            row_count=1721,
        )
        assert not verifier.verify_exact_date(
            dataset=dataset,
            source="tushare",
            trade_date=day,
            checksum="instrument",
            row_count=1,
        )


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("dataset", ["stock_daily", "etf_daily"])
def test_partial_backfill_recovery_and_revision_preserve_old_payload(
    tmp_path: Path,
    dataset: str,
) -> None:
    with _pipeline(tmp_path, dataset) as runtime:
        snapshots = runtime.ports.snapshot_reader
        lifecycle = runtime.ports.lifecycle_reader
        logs = runtime.ports.ingestion_log_store
        original = _bars()

        def ingest(frame: pl.DataFrame, force: bool = False):
            return process_fetched_data(
                frame,
                dataset,
                "2026-07-16",
                force,
                ctx=runtime.context,
                request_window=RequestWindow(None, "2026-07-17"),
                chunk_id="test-backfill",
            )

        runtime.writer.write_data(dataset, original.head(1), "2026-07-16")
        recovered = ingest(original)
        assert recovered.status == "success", recovered
        assert recovered.row_count == 2
        first = snapshots.list_snapshots()[0]
        first_events = lifecycle.list_events("test-backfill")
        assert ingest(original).checksum == recovered.checksum
        assert lifecycle.list_events("test-backfill") == first_events
        first_log = logs.get_log(dataset, "tushare", "2026-07-16")
        assert first_log is not None
        assert first_log.attempts == 1
        revised = original.with_columns(pl.lit(999.0).alias("close"))
        assert ingest(revised).status == "failed"
        assert ingest(original).status == "success"
        assert ingest(revised, force=True).status == "success"
        assert len(snapshots.list_snapshots()) == 2
        # Recovering A after an uncertain B intent is also a durable recovery.
        assert len(lifecycle.list_complete()) == 3
        assert lifecycle.list_incomplete() == ()
        reobserved = snapshots.get_snapshot(first.snapshot_id)
        assert reobserved is not None
        # 重观察保留内容与首次可见时间，只推进最后观察时间。
        assert replace(reobserved, observations=first.observations) == first
        assert first.payload_uri is not None
        old = FilesystemProviderPayloadStore(tmp_path).read_payload(
            ProviderPayloadArtifact(
                dataset_id=dataset,
                source="tushare",
                checksum=first.checksum,
                row_count=first.row_count,
                uri=first.payload_uri,
            )
        )
        assert old.equals(original)
        current = runtime.store.read(
            "market/stock/bars" if dataset == "stock_daily" else "market/etf/bars"
        )
        assert current.equals(revised)
        assert ingest(original, force=True).status == "success"
        restored = logs.get_log(dataset, "tushare", "2026-07-16")
        assert restored is not None
        assert restored.checksum == recovered.checksum
        assert len(lifecycle.list_complete()) == 4


class _MarketSource:
    def __init__(self) -> None:
        self.payload = _bars()

    def fetch_stock_daily(self, trade_date: str) -> pl.DataFrame:
        return self.payload.filter(
            pl.col("trade_date") == date.fromisoformat(trade_date)
        )


def _coordinator(
    runtime: _Pipeline,
    source: _MarketSource,
    metadata: MetadataService | None = None,
    *,
    fundamental_store: FundamentalStore | None = None,
    fundamental_fetcher: FundamentalFetcher | None = None,
    capital_store: CapitalStore | None = None,
    capital_fetcher: CapitalFetcher | None = None,
    market_fetcher: MarketFetcher | None = None,
    market_query: MarketService | None = None,
    fund_share_archive: SourceObservationArchive | None = None,
):
    metadata = metadata or cast(
        MetadataService,
        SimpleNamespace(
            list_trading_days=lambda start, end: ["2026-07-16", "2026-07-17"],
            is_trading_day=lambda day: True,
            calendar=SimpleNamespace(get_first_trading_day=lambda: "2026-07-16"),
            get_last_trading_day=lambda: "2026-07-17",
        ),
    )
    payloads = runtime.context.provider_payload_reader
    fund_share_coverage = (
        FundShareCoverage(
            market_query,
            metadata,
            runtime.ports.snapshot_reader,
            runtime.ports.lifecycle_reader,
            payloads,
            source_archive=fund_share_archive,
        )
        if fund_share_archive is not None
        and payloads is not None
        and market_query is not None
        else None
    )
    coordinator = IngestionCoordinator(
        IngestionServices(
            metadata=metadata,
            market=MarketServices(
                query=market_query or cast(MarketService, None), write=runtime.market
            ),
            fundamental=fundamental_store or cast(FundamentalStore, None),
            capital=capital_store or cast(CapitalStore, None),
            macro=cast(MacroService, None),
        ),
        fetchers=SourceFetchers(
            metadata=Mock(spec=MetadataFetcher),
            market=market_fetcher
            or Mock(spec=MarketFetcher, fetch_stock_daily=source.fetch_stock_daily),
            fundamental=fundamental_fetcher or Mock(spec=FundamentalFetcher),
            capital=capital_fetcher or Mock(spec=CapitalFetcher),
            macro=Mock(spec=MacroFetcher),
        ),
        config=IngestionCoordinatorConfig(
            ingestion_log_store=cast(
                IngestionLogStore, runtime.ports.ingestion_log_store
            ),
            catalog_reader=runtime.context.catalog_reader,
            quality_checker=runtime.context.quality_checker,
            evidence_committer=runtime.context.evidence_committer,
            provider_payload_writer=runtime.context.provider_payload_writer,
            provider_payload_reader=runtime.context.provider_payload_reader,
            snapshot_reader=runtime.ports.snapshot_reader,
            lifecycle_reader=runtime.ports.lifecycle_reader,
            fund_share_coverage=fund_share_coverage,
        ),
    )
    return coordinator, metadata


@pytest.mark.integration
@pytest.mark.parametrize(
    "failure_boundary",
    ["complete_checkpoint", "payload_checksum"],
)
def test_normal_backfill_resumes_failed_revision_after_original_completed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_boundary: str,
) -> None:
    with _pipeline(tmp_path, "stock_daily") as runtime:
        source = _MarketSource()
        coordinator, metadata = _coordinator(runtime, source)
        manager = BackfillManager(
            coordinator,
            metadata,
            bootstrap_planner=BootstrapPlanner(
                metadata_service=metadata,
                partition_lifecycle_reader=runtime.ports.lifecycle_reader,
            ),
            completion_readers=BackfillCompletionReaders(
                runtime.ports.snapshot_reader, runtime.ports.lifecycle_reader
            ),
        )
        initial = manager.backfill_range("stock_daily", "2026-07-16", "2026-07-17")
        assert initial.success_count == 1
        chunk_id = runtime.ports.lifecycle_reader.list_complete()[0].chunk_id
        advance = runtime.ports.lifecycle_writer.advance_partition
        should_fail = True

        def fail_once(
            chunk: str,
            stage: PartitionLifecycleStatus,
            *,
            occurred_at: datetime,
            evidence_id: str | None = None,
        ):
            nonlocal should_fail
            if (
                should_fail
                and failure_boundary == "complete_checkpoint"
                and stage is PartitionLifecycleStatus.COMPLETE
            ):
                should_fail = False
                raise OSError("injected revision checkpoint failure")
            return advance(
                chunk, stage, occurred_at=occurred_at, evidence_id=evidence_id
            )

        monkeypatch.setattr(
            runtime.ports.lifecycle_writer, "advance_partition", fail_once
        )
        digest = parquet_store.file_md5

        def fail_checksum(path: Path) -> str:
            nonlocal should_fail
            if should_fail and failure_boundary == "payload_checksum":
                should_fail = False
                raise OSError("injected failure after atomic payload write")
            return digest(path)

        monkeypatch.setattr(parquet_store, "file_md5", fail_checksum)
        source.payload = source.payload.with_columns(pl.lit(999.0).alias("close"))
        failed = coordinator.ingest_chunk(
            "stock_daily",
            chunk_id=chunk_id,
            request_start="2026-07-16",
            request_end="2026-07-17",
            partition_dates=("2026-07-16", "2026-07-17"),
            force=True,
        )
        assert failed.status == "failed"
        assert len(runtime.ports.lifecycle_reader.list_incomplete()) == 1
        recovered = manager.backfill_range("stock_daily", "2026-07-16", "2026-07-17")
        assert recovered.success_count == 1
        assert recovered.results[0].row_count == 2
        assert runtime.ports.lifecycle_reader.list_incomplete() == ()
        assert len(runtime.ports.snapshot_reader.list_snapshots()) == 2
        assert (
            manager.backfill_range(
                "stock_daily", "2026-07-16", "2026-07-17"
            ).total_dates
            == 0
        )


@pytest.mark.integration
def test_enriched_success_is_attested_by_its_payload_binding(tmp_path):
    from ditto_application.catalog_freshness import PersistedIngestionEvidenceVerifier

    with _pipeline(tmp_path, "stock_daily") as runtime:
        request = _request()
        request = replace(
            request,
            success_log=replace(request.success_log, checksum="canonical:enriched"),
        )
        committer = runtime.context.evidence_committer
        assert committer is not None
        assert committer.commit(request).completed
        assert committer.commit(request).completed
        assert len(runtime.ports.snapshot_reader.list_snapshots()) == 1
        ports = runtime.ports
        verifier = PersistedIngestionEvidenceVerifier(
            ports.snapshot_reader, ports.lifecycle_reader, runtime.logs
        )
        assert verifier.verify_exact_date(
            dataset="stock_daily",
            source="tushare",
            trade_date="2026-07-17",
            checksum="canonical:enriched",
            row_count=1,
        )
        assert not verifier.verify_exact_date(
            dataset="stock_daily",
            source="tushare",
            trade_date="2026-07-17",
            checksum="different-content",
            row_count=1,
        )


@pytest.mark.integration
def test_instrument_snapshot_does_not_complete_market_dates(tmp_path: Path) -> None:
    from ditto_application.catalog_freshness import source_coverage_evidence
    from ditto_application.processes.ingestion.metadata_manager import MetadataManager

    with _pipeline(tmp_path, "stock_daily") as runtime:
        from ditto_application.processes.ingestion.ingestion_evidence import (
            CatalogWriteContext,
            build_evidence_commit_request,
        )

        frame = _bars()
        written = runtime.writer.write_data("stock_daily", frame, "2026-07-16")
        payload_writer = runtime.context.provider_payload_writer
        assert payload_writer is not None
        payload = payload_writer.retain_payload(
            dataset_id="stock_daily",
            source="tushare",
            payload=frame,
        )
        request = build_evidence_commit_request(
            CatalogWriteContext(
                dataset="stock_daily",
                trade_date="2026-07-16",
                source_name="tushare",
                write_result=written,
                df=frame,
                source_ticker="600000.SH",
                end_date="2026-07-17",
                quality_levels=("l1", "l2"),
                provider_payload=payload,
            )
        )
        committer = runtime.context.evidence_committer
        assert committer is not None
        assert committer.commit(request).completed
        assert committer.commit(request).completed
        assert len(runtime.ports.snapshot_reader.list_snapshots()) == 1
        ports = runtime.ports
        manager = MetadataManager(
            cast(IngestionLogStore, ports.ingestion_log_store),
            snapshot_reader=ports.snapshot_reader,
            lifecycle_reader=ports.lifecycle_reader,
        )
        assert not manager.should_skip("stock_daily", "2026-07-16")[0]
        for day in ("2026-07-16", "2026-07-17"):
            assert (
                source_coverage_evidence(
                    ports.snapshot_reader,
                    ports.lifecycle_reader,
                    dataset="stock_daily",
                    source="tushare",
                    trade_date=day,
                ).status
                != "fresh"
            )
        coordinator, metadata = _coordinator(runtime, _MarketSource())
        backfill = BackfillManager(
            coordinator,
            metadata,
            completion_readers=BackfillCompletionReaders(
                ports.snapshot_reader, ports.lifecycle_reader
            ),
        )
        repaired = backfill.backfill_missing("stock_daily")
        assert repaired.success_count == 2


@pytest.mark.integration
@pytest.mark.parametrize("recovery", ["daily", "missing"])
@pytest.mark.parametrize("interruption", ["checksum", "snapshot"])
def test_daily_retry_recovers_pending_revision_over_old_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    recovery: str,
    interruption: str,
) -> None:
    from ditto_application.catalog_freshness import source_coverage_evidence

    with _pipeline(tmp_path, "stock_daily") as runtime:
        source = _MarketSource()
        coordinator, metadata = _coordinator(runtime, source)
        manager = BackfillManager(
            coordinator,
            metadata,
            bootstrap_planner=BootstrapPlanner(
                metadata_service=metadata,
                partition_lifecycle_reader=runtime.ports.lifecycle_reader,
            ),
            completion_readers=BackfillCompletionReaders(
                runtime.ports.snapshot_reader, runtime.ports.lifecycle_reader
            ),
        )
        assert (
            manager.backfill_range(
                "stock_daily", "2026-07-16", "2026-07-17"
            ).success_count
            == 1
        )
        ports = runtime.ports
        source.payload = source.payload.with_columns(pl.lit(999.0).alias("close"))
        with monkeypatch.context() as patch:
            if interruption == "checksum":

                def fail_checksum(path: Path) -> str:
                    raise OSError("crash after canonical replacement")

                patch.setattr(parquet_store, "file_md5", fail_checksum)
                assert (
                    coordinator.ingest_date(
                        "stock_daily", "2026-07-17", force=True
                    ).status
                    == "failed"
                )
            else:

                class HaltAfterWrite(BaseException):
                    pass

                def halt_append(snapshot: ProviderSnapshot) -> None:
                    raise HaltAfterWrite()

                patch.setattr(ports.snapshot_writer, "append_snapshot", halt_append)
                with pytest.raises(HaltAfterWrite):
                    coordinator.ingest_date("stock_daily", "2026-07-17", force=True)
                assert any(
                    item.status is PartitionLifecycleStatus.PAYLOAD_COMMITTED
                    for item in ports.lifecycle_reader.list_incomplete()
                )
        assert (
            source_coverage_evidence(
                ports.snapshot_reader,
                ports.lifecycle_reader,
                dataset="stock_daily",
                source="tushare",
                trade_date="2026-07-17",
            ).status
            == "stale"
        )
        if recovery == "daily":
            assert (
                coordinator.ingest_date("stock_daily", "2026-07-17").status == "success"
            )
        else:
            result = manager.backfill_missing("stock_daily")
            assert result.failed_count == 0
            assert any(
                item.trade_date == "2026-07-17" and item.status == "success"
                for item in result.results
            )
        assert ports.lifecycle_reader.list_incomplete() == ()
        assert coordinator.ingest_date("stock_daily", "2026-07-17").status == "skipped"


@pytest.mark.integration
@pytest.mark.parametrize("chunk", [False, True])
def test_ingestion_evidence_keeps_raw_observations_before_dropped_fields(
    tmp_path, chunk
):
    from ditto_data.catalog.source_observation import (
        SourceObservationArchive,
        source_observation_ids,
    )

    archive = SourceObservationArchive(tmp_path / "source_observations")

    class ObservedMarket(_MarketSource):
        def fetch_stock_daily(self, trade_date):
            archive.retain(
                api_name="daily",
                fields="ts_code,close,vendor_annotation",
                parameters={"trade_date": trade_date},
                data={
                    "fields": ["ts_code", "close", "vendor_annotation"],
                    "items": [["000001.SZ", 10.0, "original-business-value"]],
                },
            )
            return super().fetch_stock_daily(trade_date)

    with _pipeline(tmp_path, "stock_daily") as runtime:
        coordinator, _ = _coordinator(runtime, ObservedMarket())
        for _ in range(2):
            result = (
                coordinator.ingest_chunk(
                    "stock_daily",
                    chunk_id="raw-chunk",
                    request_start="2026-07-16",
                    request_end="2026-07-17",
                    partition_dates=("2026-07-16", "2026-07-17"),
                    force=True,
                )
                if chunk
                else coordinator.ingest_date("stock_daily", "2026-07-16", force=True)
            )
            assert result.status == "success"
        snapshots = runtime.ports.snapshot_reader.list_snapshots(
            dataset_id="stock_daily"
        )
        assert len(snapshots) == 1
        store = runtime.ports.snapshot_reader
        assert isinstance(store, SQLiteProviderSnapshotStore)
        observations = store.get_raw_observation_ids(snapshots[0].snapshot_id)
        assert "raw_observation_ids" not in dict(snapshots[0].response_metadata)
        assert len(observations) == (4 if chunk else 2)
        assert len(snapshots[0].observations) == 2
        before = snapshots[0].created_at - timedelta(microseconds=1)
        for cutoff in (before, before.astimezone(timezone(timedelta(hours=8)))):
            assert (
                store.get_raw_observation_ids(
                    snapshots[0].snapshot_id, observed_before=cutoff
                )
                == ()
            )
        with pytest.raises(ValueError, match="timezone-aware"):
            store.get_raw_observation_ids(
                snapshots[0].snapshot_id, observed_before=before.replace(tzinfo=None)
            )
        for identity in observations:
            record, payload = archive.read(identity)
            assert record["source_schema"] == ["ts_code", "close", "vendor_annotation"]
            assert payload["items"] == [["000001.SZ", 10.0, "original-business-value"]]
        assert (
            "vendor_annotation" not in runtime.store.read("market/stock/bars").columns
        )
        assert source_observation_ids() == ()
