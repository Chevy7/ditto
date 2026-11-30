"""#395 ETF/index 扩展与 etf_reference_observation 生产写侧集成测试。

实际摄取调用链（IngestionDataWriter.write_data("etf_basic")）验证：
- instrument/instrument_mapping 注册（幂等）
- instrument_etf 扩展表接通
- etf_reference_observation 观察行（绑定确定性 source_snapshot_id）
- 读侧 find_etf_reference 能消费新事实（Paper 参考链路入口）
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import polars as pl
import pytest
import time_machine
from ditto_application.fund_share_coverage import FundShareCoverage
from ditto_application.processes.ingestion.data_writer import IngestionDataWriter
from ditto_application.processes.ingestion.evidence_commit import (
    IngestionEvidenceCommitter,
)
from ditto_application.processes.ingestion.frozen_history import FrozenHistoryProvider
from ditto_application.processes.ingestion.post_ingest import (
    PostIngestContext,
    process_fetched_data,
)
from ditto_application.queries.etf_candidates import ETFCandidateQuery
from ditto_application.queries.snapshot_readiness import SnapshotReadinessQuery
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotDraft
from ditto_data.models.ingestion import IngestionResult
from ditto_data.runtime.instrument_id_allocator import InstrumentIdAllocator
from ditto_data.services.metadata_service import MetadataService
from ditto_data.storage.metadata.instrument import (
    EtfReferenceObservationWriter,
    InstrumentReader,
    InstrumentWriter,
    NameHistoryReader,
    NameHistoryWriter,
)
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from packages.application.tests.integration.test_ingestion_evidence_recovery import (
    _pipeline,
)


@pytest.mark.integration
class TestEtfReferenceWriteSideIntegration:
    """etf_basic 摄取 → 扩展表 + 参考观察行。"""

    @pytest.fixture
    def pool(self, tmp_path: Path) -> SQLitePool:
        schema_path = (
            Path(__file__).parents[3]
            / "data"
            / "src"
            / "ditto_data"
            / "scripts"
            / "schema.sql"
        )
        pool = SQLitePool(":memory:", schema_path=schema_path)
        pool.init_schema()
        return pool

    @pytest.fixture
    def client(self, pool: SQLitePool) -> SQLiteClient:
        return SQLiteClient(pool)

    @pytest.fixture
    def metadata(self, client: SQLiteClient, pool: SQLitePool) -> MetadataService:
        cache: DataCache[Any] = DataCache[Any](ttl_seconds=60, max_size=100)
        return MetadataService(
            instrument_reader=InstrumentReader(client),
            instrument_writer=InstrumentWriter(client, cache),
            name_history_reader=NameHistoryReader(client, cache),
            name_history_writer=NameHistoryWriter(client, cache),
            calendar_reader=MagicMock(),
            calendar_writer=MagicMock(),
            industry_reader=MagicMock(),
            industry_writer=MagicMock(),
            industry_mapping_reader=MagicMock(),
            industry_mapping_writer=MagicMock(),
            universe_reader=MagicMock(),
            universe_writer=MagicMock(),
            rebalance_reader=MagicMock(),
            rebalance_writer=MagicMock(),
            instrument_id_allocator=InstrumentIdAllocator(pool),
            index_composition_reader=MagicMock(),
            exchange_transformers=MagicMock(),
            etf_reference_writer=EtfReferenceObservationWriter(client, cache),
        )

    @pytest.fixture
    def writer(self, metadata: MetadataService) -> IngestionDataWriter:
        return IngestionDataWriter(
            metadata_service=metadata,
            market_write_service=None,  # type: ignore[arg-type] — etf_basic 不触发行情写
            fundamental_store=None,  # type: ignore[arg-type] — 未用写侧
            capital_store=None,  # type: ignore[arg-type] — 未用写侧
            macro_service=None,  # type: ignore[arg-type] — 未用写侧
            source_name="tushare",
        )

    @pytest.fixture
    def ingest(
        self, writer: IngestionDataWriter, client: SQLiteClient, tmp_path: Path
    ) -> Iterator[Callable[[], IngestionResult]]:
        with _pipeline(tmp_path, "etf_basic") as pipeline:
            frame = self._etf_basic_frame().with_columns(pl.lit(1.0).alias("close"))
            ctx = replace(
                pipeline.context,
                data_writer=writer,
                snapshot_reader=pipeline.ports.snapshot_reader,
                list_date_inference=MagicMock(),
            )

            def run() -> IngestionResult:
                result = process_fetched_data(
                    frame, "etf_basic", "2026-09-18", True, ctx=ctx
                )
                assert result.status == "success", result
                rows = client.fetchall(
                    "SELECT DISTINCT source_snapshot_id FROM etf_reference_observation"
                )
                for row in rows:
                    snapshot = pipeline.ports.snapshot_reader.get_snapshot(
                        str(row["source_snapshot_id"])
                    )
                    assert snapshot is not None
                    assert snapshot.payload_retained
                    assert snapshot.checksum != result.checksum
                return result

            yield run

    @staticmethod
    def _etf_basic_frame() -> pl.DataFrame:
        return pl.DataFrame(
            {
                "source_ticker": ["510300.SH", "159915.SZ"],
                "ticker": ["510300", "159915"],
                "name": ["沪深300ETF", "创业板ETF"],
                "exchange": ["SSE", "SZSE"],
                "list_date": [date(2012, 5, 28), date(2011, 12, 9)],
            }
        )

    def test_etf_basic_ingestion_registers_extension_and_observations(
        self, ingest: Callable[[], IngestionResult], client: SQLiteClient
    ) -> None:
        """一次 etf_basic 摄取：注册 + instrument_etf 行 + 参考观察行。"""
        result = ingest()

        assert result.row_count == 2

        # instrument 主表 + ETF 扩展表接通
        instruments = client.fetchall(
            "SELECT instrument_id, ticker FROM instrument WHERE asset_class = 'etf'"
        )
        assert instruments is not None
        assert len(instruments) == 2
        etf_rows = client.fetchall("SELECT instrument_id FROM instrument_etf")
        assert etf_rows is not None
        assert len(etf_rows) == 2

        # 参考观察行：2 标的 × (name/exchange/list_date) = 6 行，
        # 均带确定性 snapshot 身份
        observations = client.fetchall(
            """SELECT instrument_id, field, value, unit, observed_on, published_at,
                      effective_from, source, source_snapshot_id
            FROM etf_reference_observation ORDER BY instrument_id, field"""
        )
        assert observations is not None
        assert len(observations) == 6
        fields = {(row["instrument_id"], row["field"]) for row in observations}
        assert all(
            (row["instrument_id"], expected) in fields
            for row in instruments
            for expected in ("name", "exchange", "list_date")
        )
        for row in observations:
            assert row["observed_on"] == "2026-09-18"
            assert row["source"] == "tushare"
            # CHECK 约束：published_at 必须是 ISO Z 时刻
            assert row["published_at"].endswith("Z")
            assert row["source_snapshot_id"].startswith("snapshot:tushare:etf_basic:")

    def test_etf_basic_reregistration_is_idempotent(
        self, ingest: Callable[[], IngestionResult], client: SQLiteClient
    ) -> None:
        """重复摄取同帧：注册幂等（跳过），观察行整行替换不膨胀。"""
        ingest()
        first = client.fetchall(
            "SELECT * FROM etf_reference_observation ORDER BY instrument_id, field"
        )
        ingest()
        assert (
            client.fetchall(
                "SELECT * FROM etf_reference_observation ORDER BY instrument_id, field"
            )
            == first
        )

        instruments = client.fetchall(
            "SELECT instrument_id FROM instrument WHERE asset_class = 'etf'"
        )
        assert instruments is not None
        assert len(instruments) == 2
        observations = client.fetchall(
            "SELECT COUNT(*) AS n FROM etf_reference_observation"
        )
        assert observations is not None
        assert observations[0]["n"] == 6  # 同 snapshot 身份整行替换

    def test_find_etf_reference_consumes_new_observations(
        self, ingest: Callable[[], IngestionResult], metadata: MetadataService
    ) -> None:
        """Paper 读侧入口（find_etf_reference）能消费新观察事实。"""
        ingest()

        snapshots = metadata.instrument.list_etf_reference_snapshots(
            cutoff="2999-01-01T00:00:00Z"
        )
        assert snapshots, "观察行绑定的快照身份可被发现"
        instruments, observations = metadata.instrument.find_etf_reference(
            asof="2026-09-20",
            cutoff="2999-01-01T00:00:00Z",
            source_snapshot_id=snapshots[0],
            observed_since="2000-01-01",
        )
        assert len(instruments) == 2
        assert len(observations) == 6
        names = {
            row["instrument_id"]: row["value"]
            for row in observations
            if row["field"] == "name"
        }
        assert "沪深300ETF" in names.values()
        assert "创业板ETF" in names.values()

    def test_etf_candidate_query_consumes_new_observations(
        self, ingest: Callable[[], IngestionResult], metadata: MetadataService
    ) -> None:
        """Paper 候选查询（ETFCandidateQuery）消费新观察事实生成候选。"""
        ingest()

        query = ETFCandidateQuery(metadata=metadata)
        snapshots = query.snapshots(cutoff="2999-01-01T00:00:00Z")
        assert snapshots, "ETFCandidateQuery 可发现新写入的参考快照"

        candidates = query.list_candidates(
            asof="2026-09-20",
            cutoff="2999-01-01T00:00:00Z",
            source_snapshot_id=snapshots[0],
        )
        tickers = {candidate.ticker for candidate in candidates}
        assert {"510300", "159915"} <= tickers
        names = {candidate.ticker: candidate.name for candidate in candidates}
        assert names["510300"] == "沪深300ETF"
        assert names["159915"] == "创业板ETF"

    @pytest.mark.pit
    def test_exit_date_requires_completion_at_the_cutoff(
        self, writer: IngestionDataWriter, metadata: MetadataService, tmp_path: Path
    ) -> None:
        older = datetime(2026, 9, 18, 10, tzinfo=UTC)
        observed = datetime(2026, 11, 30, 10, tzinfo=UTC)
        completed = datetime(2026, 11, 30, 10, 5, tzinfo=UTC)
        frame = self._etf_basic_frame().with_columns(pl.lit(1.0).alias("close"))
        with _pipeline(tmp_path, "etf_basic") as pipeline:
            snapshots = pipeline.ports.snapshot_reader
            lifecycle = pipeline.ports.lifecycle_reader
            context = replace(
                pipeline.context,
                data_writer=writer,
                snapshot_reader=snapshots,
                list_date_inference=MagicMock(),
            )
            reader = SnapshotReadService(
                snapshots, FilesystemProviderPayloadStore(tmp_path), lifecycle
            )
            query = ETFCandidateQuery(
                metadata, SnapshotReadinessQuery(snapshots, lifecycle), snapshots
            )

            def active(snapshot_id: str, cutoff: str, asof: str) -> dict[str, bool]:
                return {
                    item.ticker: item.is_active
                    for item in query.list_candidates(
                        asof=asof,
                        cutoff=cutoff,
                        source_snapshot_id=snapshot_id,
                    )
                }

            with time_machine.travel(older, tick=False):
                result = process_fetched_data(
                    frame, "etf_basic", "2026-09-18", True, ctx=context
                )
                assert result.status == "success"
            (original,) = snapshots.list_snapshots(dataset_id="etf_basic")
            old_cutoff = "2026-09-21T00:00:00Z"
            assert active(original.snapshot_id, old_cutoff, "2026-09-20")["159915"]

            delistings = frame.with_columns(
                pl.Series("list_status", ["D", "D"]),
                pl.Series("list_date", [date(2012, 5, 29), date(2011, 12, 9)]),
                pl.lit(date(2026, 9, 20)).alias("delist_date"),
            )
            later_context = replace(
                context,
                evidence_committer=IngestionEvidenceCommitter(
                    ports=pipeline.ports, now=lambda: completed
                ),
            )
            with time_machine.travel(observed, tick=False):
                result = process_fetched_data(
                    delistings, "etf_basic", "2026-11-30", True, ctx=later_context
                )
                assert result.status == "success"
            later = next(
                item
                for item in snapshots.list_snapshots(dataset_id="etf_basic")
                if item.request_start == "2026-11-30"
            )
            assert active(original.snapshot_id, old_cutoff, "2026-09-20")["159915"]
            assert active(later.snapshot_id, "2026-11-30T10:02:00Z", "2026-09-20")[
                "159915"
            ]
            assert active(later.snapshot_id, "2026-11-30T10:02:00Z", "2026-11-30")[
                "159915"
            ]
            assert active(later.snapshot_id, "2026-11-30T10:06:00Z", "2026-09-19")[
                "159915"
            ]
            assert "159915" not in active(
                later.snapshot_id, "2026-11-30T10:06:00Z", "2026-09-20"
            )
            assert active(later.snapshot_id, "2026-11-30T10:06:00Z", "2026-11-30")[
                "510300"
            ]
            assert not FrozenHistoryProvider(
                reader, frozen_at=observed
            ).etf_delisting_dates()
            later_observation = datetime(2026, 11, 30, 10, 8, tzinfo=UTC)
            with time_machine.travel(later_observation, tick=False):
                pipeline.ports.snapshot_writer.append_snapshot(later)
            provider = FrozenHistoryProvider(reader, frozen_at=completed)
            assert provider.etf_delisting_dates() == {
                ("159915.SZ", "2011-12-09"): "2026-09-20",
                ("510300.SH", "2012-05-29"): "2026-09-20",
            }
            assert provider.sources[0]["snapshot_id"] == later.snapshot_id
            assert provider.sources[0]["verified"] is True
            assert provider.sources[0]["observed_at"] == observed.isoformat()

            mapped = metadata.instrument.resolve_instrument_ids_batch(
                ["159915.SZ", "510300.SH"], "tushare", None
            )
            identities = pl.DataFrame(
                {"source_ticker": list(mapped), "instrument_id": list(mapped.values())}
            )
            coverage = FundShareCoverage(
                MagicMock(),
                metadata,
                snapshots,
                lifecycle,
                FilesystemProviderPayloadStore(tmp_path),
            )
            before = coverage.listings(identities, source="tushare", cutoff=observed)
            after = coverage.listings(identities, source="tushare", cutoff=completed)
            assert before["delist_date"].null_count() == before.height
            assert dict(after.select("ticker", "delist_date").iter_rows()) == {
                "159915": date(2026, 9, 20),
                "510300": None,
            }

            self._assert_share_batch_cutoffs(
                coverage, identities, mapped["159915.SZ"], later, completed
            )
            self._assert_partial_exit_date_refresh(frame, context, reader)

    @staticmethod
    def _assert_share_batch_cutoffs(
        coverage: FundShareCoverage,
        identities: pl.DataFrame,
        instrument_id: int,
        earlier: ProviderSnapshot,
        completed: datetime,
    ) -> None:
        days = (date(2026, 11, 29), date(2026, 11, 30))
        batch = pl.concat(
            [identities.with_columns(pl.lit(day).alias("trade_date")) for day in days]
        )
        with patch.object(
            coverage,
            "_quote_receipt",
            side_effect=[
                earlier,
                replace(earlier, created_at=completed, observations=(completed,)),
            ],
        ):
            listings = coverage.listings_for_share_rows(batch, source="tushare")
        assert dict(
            listings.filter(pl.col("instrument_id") == instrument_id)
            .select("trade_date", "delist_date")
            .iter_rows()
        ) == {days[0]: None, days[1]: date(2026, 9, 20)}

    @staticmethod
    def _assert_partial_exit_date_refresh(
        frame: pl.DataFrame,
        context: PostIngestContext,
        reader: SnapshotReadService,
    ) -> None:
        newest = datetime(2026, 12, 1, 1, tzinfo=UTC)
        partial = frame.with_columns(
            pl.lit("D").alias("list_status"),
            pl.Series("delist_date", [date(2026, 9, 20), None], dtype=pl.Date),
        )
        with time_machine.travel(newest, tick=False):
            result = process_fetched_data(
                partial, "etf_basic", "2026-12-01", True, ctx=context
            )
            assert result.status == "success"
        provider = FrozenHistoryProvider(reader, frozen_at=newest)
        assert provider.etf_delisting_dates() == {
            ("510300.SH", "2012-05-28"): "2026-09-20",
            ("159915.SZ", "2011-12-09"): "2026-09-20",
        }
        assert {row["request_start"] for row in provider.sources} == {
            "2026-11-30",
            "2026-12-01",
        }

        latest = datetime(2026, 12, 2, 1, tzinfo=UTC)
        roster = frame.with_columns(
            pl.Series("list_status", ["L", "D"]),
            pl.lit(None, dtype=pl.Date).alias("delist_date"),
        )
        with time_machine.travel(latest, tick=False):
            result = process_fetched_data(
                roster, "etf_basic", "2026-12-02", True, ctx=context
            )
            assert result.status == "success"
        provider = FrozenHistoryProvider(reader, frozen_at=latest)
        assert provider.etf_delisting_dates() == {
            ("159915.SZ", "2011-12-09"): "2026-09-20",
        }
        assert {row["request_start"] for row in provider.sources} == {
            "2026-11-30",
            "2026-12-02",
        }

    def test_config_projection_keeps_current_rule_and_retains_its_end(
        self, ingest: Callable[[], IngestionResult], metadata: MetadataService
    ) -> None:
        ingest()
        writer = IngestionDataWriter(
            metadata_service=metadata,
            market_write_service=MagicMock(),
            fundamental_store=MagicMock(),
            capital_store=MagicMock(),
            macro_service=MagicMock(),
            source_name="config",
        )
        frame = pl.DataFrame(
            {
                "source_ticker": ["159915.SZ"] * 3,
                "field": ["price_limit_pct"] * 3,
                "value": ["0.1", "0.2", "0.1"],
                "unit": ["ratio"] * 3,
                "effective_from": ["2011-12-09", "2020-08-24", "2027-01-01"],
                "effective_to": ["2020-08-24", "2027-01-01", None],
                "basis": ["old", "current", "future sentinel"],
            }
        )
        writer.write_data("etf_reference", frame, "2026-09-18")
        snapshot = ProviderSnapshot.create(
            ProviderSnapshotDraft(
                dataset_id="etf_reference",
                source="config",
                request_start="2026-09-18",
                request_end="2026-09-18",
                schema_version="synthetic.etf_reference.v1",
                checksum="f" * 64,
                canonical_asset=DataAssetRef("etf_reference", "metadata"),
                request_parameters_hash="f" * 64,
                response_metadata=(),
                row_count=3,
                payload_uri="synthetic.parquet",
                payload_retained=True,
                created_at=datetime(2026, 9, 18, tzinfo=UTC),
            )
        )
        writer.write_etf_reference(frame, snapshot)
        _, rows = metadata.instrument.find_etf_reference(
            asof="2026-09-18",
            cutoff="2999-01-01T00:00:00Z",
            source_snapshot_id=snapshot.snapshot_id,
            observed_since="2000-01-01",
        )
        assert [(row["value"], row["effective_to"]) for row in rows] == [
            ("0.2", "2027-01-01")
        ]
