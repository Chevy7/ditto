"""Raw provider shapes project into PIT intervals for the historical pool."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from sqlite3 import IntegrityError
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.processes.ingestion.prepare_historical_universe import (
    PrepareHistoricalUniverse,
)
from ditto_application.published_history import PublishedHistoryScope
from ditto_application.queries.historical_universe import (
    HistoricalUniverseQuery,
    HistoricalUniverseSources,
)
from ditto_application.queries.snapshot_readiness import SnapshotReadinessQuery
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot_store import SQLiteProviderSnapshotStore
from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.metadata_service import MetadataService
from ditto_data.storage.metadata.universe.universe_reader import UniverseReader
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from ditto_platform.foundation.json_types import JsonValue
from packages.application.tests.integration.historical_universe_support import (
    history_frames,
    retain_history,
)
from packages.data.tests.integration.test_historical_identifier import (
    make_historical_metadata,
)

_AS_OF = date(2026, 9, 30)
_CUTOFF = datetime(2026, 10, 3, 12, tzinfo=UTC)


@pytest.mark.integration
@pytest.mark.pit
def test_explicit_publication_gates_status_at_complete_without_reading_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = SQLitePool(str(tmp_path / "history.sqlite"))
    try:
        client = SQLiteClient(pool)
        master, status = history_frames((1, 2))
        basic = retain_history(client, tmp_path, "stock_basic", master)
        trading = retain_history(
            client,
            tmp_path,
            "stock_status",
            status.filter(pl.col("instrument_id") == 1),
            observed=_CUTOFF - timedelta(minutes=1),
            completed_at=_CUTOFF,
        )
        sources = HistoricalUniverseSources(
            "universe.cn.all", "stock", (basic.snapshot_id,), (trading.snapshot_id,)
        )
        catalog = SQLiteProviderSnapshotStore(client)
        lifecycle = SQLitePartitionLifecycleStore(client)
        reader = SnapshotReadService(
            catalog, FilesystemProviderPayloadStore(tmp_path), lifecycle
        )
        canonical = CanonicalDataService(tmp_path / "canonical")
        publisher = PrepareHistoricalUniverse(
            reader,
            MagicMock(spec=MetadataService),
            canonical,
            ResearchExecutionSettings(
                code_version="test",
                environment_lock_hash="0" * 64,
            ),
        )
        version = publisher.run(sources)
        read_payload = MagicMock(
            side_effect=AssertionError("consumer opened a payload")
        )
        monkeypatch.setattr(reader, "read", read_payload)
        query = HistoricalUniverseQuery(
            reader, SnapshotReadinessQuery(catalog, lifecycle), canonical=canonical
        )
        pinned = query.pin(sources, data_version_id=version)
        for cutoff, observed in [
            (_CUTOFF - timedelta(microseconds=1), None),
            (_CUTOFF, False),
        ]:
            result = pinned.resolve(
                as_of=_AS_OF, knowledge_cutoff=cutoff, publication_cutoff=cutoff
            )
            assert result.evidence["data_version_id"] == version
            assert result.frame.select("instrument_id", "is_suspended").rows() == [
                (1, observed),
                (2, None),
            ]
            assert result.source_snapshot_ids == (
                (basic.snapshot_id,)
                if observed is None
                else (basic.snapshot_id, trading.snapshot_id)
            )
        read_payload.assert_not_called()
    finally:
        pool.close_all()


@pytest.mark.pit
def test_published_roster_retains_uncovered_members_without_provider_reads(
    tmp_path: Path,
) -> None:
    listed = date(2023, 1, 1)
    retired = _AS_OF - timedelta(days=1)
    future = _AS_OF + timedelta(days=1)
    windows = [(listed, None)] * 3 + [(listed, retired), (future, None), (listed, None)]
    freeze = _CUTOFF
    evidence: list[dict[str, JsonValue]] = [
        {
            "dataset": dataset,
            "snapshot_id": source_id,
            "received_at": observed.isoformat(),
            "verified": True,
        }
        for dataset, source_id, observed in (
            ("stock_status", "status-seen", freeze),
            ("stock_status", "status-late", freeze + timedelta(days=1)),
            ("stock_daily", "price-only", freeze),
        )
    ]
    scope = PublishedHistoryScope(
        asset_class="stock",
        source="tushare",
        start=_AS_OF,
        end=_AS_OF,
        execution_start=_AS_OF,
        ticker_ids={},
        benchmark_ids={},
        members=(),
        sample_pool={"source_ref": "instrument_registry"},
        roster=[
            {
                "instrument_id": instrument,
                "list_date": start.isoformat(),
                "delist_date": end.isoformat() if end is not None else None,
            }
            for instrument, (start, end) in enumerate(windows, 1)
        ],
        membership_intervals=[
            {
                "instrument_id": instrument,
                "effective_from": start.isoformat(),
                "effective_to": end.isoformat() if end is not None else None,
            }
            for instrument, (start, end) in enumerate(windows, 1)
        ],
        sources=evidence,
        status_coverage={},
        cash_dividends=(),
        share_conversions=(),
    )
    status = pl.DataFrame(
        {
            "instrument_id": [1, 3, 6],
            "trade_date": [_AS_OF] * 3,
            "is_suspended": [False, False, False],
            "source_snapshot_id": ["status-seen", "status-late", "price-only"],
        }
    )
    canonical = CanonicalDataService(tmp_path)
    version = canonical.publish(
        {
            "stock_status": CanonicalDataset(
                status, "trade_date", ("instrument_id", "trade_date"), "execution"
            )
        },
        PublicationInputs(
            scope_key="csi_a_share",
            source_observations=("status-seen", "status-late", "price-only"),
            source_cutoff=freeze,
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=(),
            context=scope.model_dump(mode="json"),
        ),
    )
    raw = MagicMock(spec=SnapshotReadService)
    query = HistoricalUniverseQuery(
        raw, MagicMock(spec=SnapshotReadinessQuery), canonical=canonical
    )
    decision = datetime(2026, 9, 30, 15, tzinfo=ZoneInfo("Asia/Shanghai"))
    result = query.resolve_published_stock(
        version, as_of=decision, knowledge_cutoff=freeze, publication_cutoff=freeze
    )
    assert result.evidence["data_version_id"] == version
    # A status row is known from its own session close, whenever it was fetched.
    assert result.source_snapshot_ids == ("price-only", "status-late", "status-seen")
    assert result.frame.select(
        "instrument_id", "is_suspended", "investable"
    ).rows() == [
        (1, False, True),
        (2, None, False),
        (3, False, True),
        (6, False, True),
    ]
    with pytest.raises(AppQueryError, match="HISTORY_PUBLICATION_NOT_VISIBLE"):
        query.resolve_published_stock(
            version,
            as_of=decision,
            knowledge_cutoff=freeze,
            publication_cutoff=freeze - timedelta(seconds=1),
        )
    raw.read.assert_not_called()


def _resolver(
    mapping: dict[str, int],
):
    def resolve(tickers: list[str], *, source: str, asof: str) -> dict[str, int]:
        return {ticker: mapping[ticker] for ticker in tickers if ticker in mapping}

    return resolve


@pytest.mark.integration
@pytest.mark.pit
def test_raw_daily_shapes_project_into_same_day_intervals(tmp_path: Path) -> None:
    """Real stock_basic/stock_status payload shapes resolve without golden frames."""
    pool = SQLitePool(str(tmp_path / "history.sqlite"))
    try:
        client = SQLiteClient(pool)
        master = pl.DataFrame(
            {
                "source_ticker": ["000001.SZ", "600000.SH"],
                "name": ["Ping An Bank", "Delisted Corp"],
                "exchange": ["SZSE", "XSHG"],
                "list_date": [date(1991, 4, 3), date(2000, 1, 10)],
                "delist_date": [None, date(2026, 6, 30)],
                "list_status": ["L", "D"],
            }
        )
        status = pl.DataFrame(
            {
                "source_ticker": ["000001.SZ", "600000.SH", "999999.SH"],
                "trade_date": [_AS_OF] * 3,
                "is_suspended": [False, False, True],
                "is_st": [False, False, None],
                "list_status": ["L", "D", "L"],
            }
        )
        master_snapshot = retain_history(client, tmp_path, "stock_basic", master)
        status_snapshot = retain_history(client, tmp_path, "stock_status", status)
        snapshots = SQLiteProviderSnapshotStore(client)
        lifecycle = SQLitePartitionLifecycleStore(client)
        query = HistoricalUniverseQuery(
            SnapshotReadService(
                snapshots, FilesystemProviderPayloadStore(tmp_path), lifecycle
            ),
            SnapshotReadinessQuery(snapshots, lifecycle),
            ticker_resolver=_resolver(
                {"000001.SZ": 1_000_001, "600000.SH": 600_001, "999999.SH": 999_999}
            ),
        )
        result = query.resolve(
            _sources(master_snapshot.snapshot_id, status_snapshot.snapshot_id),
            as_of=_AS_OF,
            knowledge_cutoff=_CUTOFF,
            publication_cutoff=_CUTOFF,
        )
        rows = {row["instrument_id"]: row for row in result.frame.to_dicts()}
        # Delisted members stay in the roster (survivorship bias guard) and
        # carry their honest exclusion; unresolved tickers stay out.
        assert set(rows) == {1_000_001, 600_001}
        assert rows[1_000_001]["investable"] is True
        assert rows[600_001]["investable"] is False
        assert "DELISTED" in rows[600_001]["exclusion_reasons"]
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_later_observation_does_not_leak_into_earlier_cutoff(tmp_path: Path) -> None:
    """A snapshot observed after the cutoff is invisible to that replay."""
    pool = SQLitePool(str(tmp_path / "history.sqlite"))
    try:
        client = SQLiteClient(pool)
        master = pl.DataFrame(
            {
                "source_ticker": ["000001.SZ"],
                "list_date": [date(1991, 4, 3)],
                "delist_date": [None],
                "list_status": ["L"],
            }
        )
        late_master = retain_history(
            client,
            tmp_path,
            "stock_basic",
            master,
            observed=datetime(2026, 10, 5, tzinfo=UTC),
        )
        late_status = retain_history(
            client,
            tmp_path,
            "stock_status",
            pl.DataFrame(
                {
                    "source_ticker": ["000001.SZ"],
                    "trade_date": [_AS_OF],
                    "is_suspended": [False],
                }
            ),
            observed=datetime(2026, 10, 5, tzinfo=UTC),
        )
        snapshots = SQLiteProviderSnapshotStore(client)
        lifecycle = SQLitePartitionLifecycleStore(client)
        query = HistoricalUniverseQuery(
            SnapshotReadService(
                snapshots, FilesystemProviderPayloadStore(tmp_path), lifecycle
            ),
            SnapshotReadinessQuery(snapshots, lifecycle),
            ticker_resolver=_resolver({"000001.SZ": 1_000_001}),
        )
        with pytest.raises(Exception, match="HISTORY_NOT_OBSERVED"):
            query.resolve(
                _sources(late_master.snapshot_id, late_status.snapshot_id),
                as_of=_AS_OF,
                knowledge_cutoff=_CUTOFF,
                publication_cutoff=_CUTOFF,
            )
    finally:
        pool.close_all()


def _sources(master_id: str, status_id: str):
    from ditto_application.queries.historical_universe import HistoricalUniverseSources

    return HistoricalUniverseSources(
        universe_id="universe.cn.all",
        asset_kind="stock",
        master_snapshot_ids=(master_id,),
        status_snapshot_ids=(status_id,),
    )


@pytest.mark.integration
def test_universe_roster_replacement_replays_and_rolls_back(tmp_path: Path) -> None:
    """A replay preserves history and a failed replacement preserves the roster."""
    schema = (
        Path(__file__).parents[4] / "packages/data/src/ditto_data/scripts/schema.sql"
    )
    pool = SQLitePool(str(tmp_path / "universe.sqlite"), schema_path=schema)
    pool.init_schema()
    try:
        client = SQLiteClient(pool)
        universe = make_historical_metadata(client).universe
        reader = UniverseReader(client, DataCache(enable_metrics=False))
        universe.create_universe("u1", "Test")
        records = [
            {"instrument_id": iid, "effective_from": "2026-09-30"} for iid in (3, 4)
        ]
        universe.replace_constituents("u1", records, "2026-09-30")
        known_at = universe.get_constituent_history("u1")[0]["known_at"]
        updated = [
            {
                **records[0],
                "weight": 0.75,
                "source": "index_weight",
                "source_ticker": "920001.BJ",
            }
        ]
        universe.replace_constituents("u1", updated, "2026-09-30")
        retained = universe.get_constituent_history("u1")
        assert retained[0]["known_at"] == known_at
        assert (
            retained[0]["weight"],
            retained[0]["source"],
            retained[0]["source_ticker"],
        ) == (0.75, "index_weight", "920001.BJ")
        assert universe.get_universe("u1") == [3]
        assert retained[1]["effective_to"] == "2026-09-30"
        assert retained[1]["effective_to_known_at"] is not None
        universe.replace_constituents("u1", records[:1], "2026-09-30")
        assert universe.get_constituent_history("u1") == retained
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            universe.replace_constituents("u1", [{"instrument_id": 1000}], "2026-10-01")
        assert universe.get_universe("u1") == [3]
        assert universe.get_constituent_history("u1") == retained

        revision = {
            **updated[0],
            "weight": 0.5,
            "source": "revision",
            "source_ticker": None,
        }
        universe.replace_constituents("u1", [revision], "2026-10-02")
        same_day = {**revision, "weight": 0.6}
        universe.replace_constituents("u1", [same_day], "2026-10-02")
        with pytest.raises(ValueError, match="predates recorded membership"):
            universe.replace_constituents("u1", updated, "2026-09-30")
        selected = ["weight", "source", "source_ticker"]
        assert reader.get_constituents("u1", "2026-10-01").select(selected).rows() == [
            (0.75, "index_weight", "920001.BJ")
        ]
        assert reader.get_constituents("u1", "2026-10-02").select(selected).rows() == [
            (0.6, "revision", None)
        ]
        assert reader.get_constituents("u1").select(selected).rows() == [
            (0.6, "revision", None)
        ]
        assert universe.get_constituent_history("u1")[0]["known_at"] == known_at
    finally:
        pool.close()
