"""Raw provider shapes project into PIT intervals for the historical pool."""

from datetime import UTC, date, datetime
from pathlib import Path
from sqlite3 import IntegrityError

import polars as pl
import pytest
from ditto_application.queries.historical_universe import HistoricalUniverseQuery
from ditto_application.queries.snapshot_readiness import SnapshotReadinessQuery
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot_store import SQLiteProviderSnapshotStore
from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
from ditto_data.storage.metadata.universe.universe_reader import UniverseReader
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from packages.application.tests.integration.historical_universe_support import (
    retain_history,
)
from packages.data.tests.integration.test_historical_identifier import (
    make_historical_metadata,
)

_AS_OF = date(2026, 9, 30)
_CUTOFF = datetime(2026, 10, 3, 12, tzinfo=UTC)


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
