"""Unit tests for CorporateActionsWriter."""

from datetime import date
from importlib.resources import files
from pathlib import Path
from sqlite3 import IntegrityError, connect

import polars as pl
import pytest
import pytest_mock
from ditto_data.storage.fundamental.corporate.corporate_actions_reader import (
    CorporateActionsReader,
)
from ditto_data.storage.fundamental.corporate.corporate_actions_writer import (
    CorporateActionsWriter,
)
from ditto_data.storage.fundamental.specs import CORPORATE_ACTIONS_SPEC
from ditto_platform.foundation import Metrics, SQLiteClient, SQLitePool

SPEC = CORPORATE_ACTIONS_SPEC


@pytest.fixture
def in_memory_db(tmp_path: Path) -> SQLitePool:
    """Provide in-memory SQLite database with corporate_actions table."""
    db_path = tmp_path / "test.db"

    pool = SQLitePool(str(db_path))
    pool.get_connection().execute(
        """CREATE TABLE IF NOT EXISTS corporate_actions (
        instrument_id INTEGER NOT NULL,
        action_type TEXT NOT NULL,
        action_date DATE NOT NULL,
        knowledge_date DATE NOT NULL,
        effective_from DATE NOT NULL,
        effective_to DATE,
        description TEXT,
        source_observation_id TEXT NOT NULL DEFAULT 'unattributed',
        source_available_on DATE,
        observation_payload TEXT NOT NULL DEFAULT '',
        observation_ordinal INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (
            instrument_id, action_type, action_date, effective_from,
            source_observation_id, observation_payload, observation_ordinal
        )
    )"""
    )
    return pool


@pytest.fixture
def corporate_actions_writer(in_memory_db: SQLitePool) -> CorporateActionsWriter:
    """Provide CorporateActionsWriter with in-memory database."""
    return CorporateActionsWriter(SPEC, SQLiteClient(in_memory_db))


@pytest.mark.unit
class TestCorporateActionsWriter:
    """Test cases for CorporateActionsWriter."""

    def test_write_success(
        self,
        corporate_actions_writer: CorporateActionsWriter,
        in_memory_db: SQLitePool,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test that write successfully inserts data."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [600000],
                "action_type": ["DIVIDEND"],
                "action_date": [date(2024, 5, 1)],
                "knowledge_date": [date(2024, 4, 25)],
                "effective_from": [date(2024, 4, 25)],
                "effective_to": [None],
                "description": ["Cash dividend 0.5 per share"],
            }
        )

        # Mock Metrics.data_records.add to avoid metric recording issues
        mock_metrics_add = mocker.patch.object(Metrics.data_records, "add")

        # Act
        count = corporate_actions_writer.write(test_df)

        # Assert
        assert count == 1
        mock_metrics_add.assert_called_once_with(
            1, {"dataset": "corporate_actions", "status": "success"}
        )

        # Verify data in database
        client = SQLiteClient(in_memory_db)
        rows = client.fetchall("SELECT * FROM corporate_actions")
        assert len(rows) == 1
        assert rows[0]["instrument_id"] == 600000
        assert rows[0]["action_type"] == "DIVIDEND"

    def test_write_returns_count(
        self,
        corporate_actions_writer: CorporateActionsWriter,
        in_memory_db: SQLitePool,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test that write returns correct record count."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [600000, 600001, 600002],
                "action_type": ["DIVIDEND", "SPLIT", "BUYBACK"],
                "action_date": [
                    date(2024, 5, 1),
                    date(2024, 6, 15),
                    date(2024, 7, 1),
                ],
                "knowledge_date": [
                    date(2024, 4, 25),
                    date(2024, 6, 10),
                    date(2024, 6, 25),
                ],
                "effective_from": [
                    date(2024, 4, 25),
                    date(2024, 6, 10),
                    date(2024, 6, 25),
                ],
                "effective_to": [None, None, None],
                "description": [
                    "Cash dividend",
                    "Stock split 2:1",
                    "Share buyback",
                ],
            }
        )

        mocker.patch.object(Metrics.data_records, "add")

        # Act
        count = corporate_actions_writer.write(test_df)

        # Assert
        assert count == 3

    def test_write_empty_dataframe(
        self,
        corporate_actions_writer: CorporateActionsWriter,
        in_memory_db: SQLitePool,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test that write handles empty DataFrame."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [],
                "action_type": [],
                "action_date": [],
                "knowledge_date": [],
                "effective_from": [],
                "effective_to": [],
                "description": [],
            }
        )

        mocker.patch.object(Metrics.data_records, "add")

        # Act
        count = corporate_actions_writer.write(test_df)

        # Assert
        assert count == 0

        # Verify no data in database
        client = SQLiteClient(in_memory_db)
        rows = client.fetchall("SELECT * FROM corporate_actions")
        assert len(rows) == 0

    def test_write_failure_rollback(
        self,
        corporate_actions_writer: CorporateActionsWriter,
        in_memory_db: SQLitePool,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test that write rolls back on failure."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [600000],
                "action_type": ["DIVIDEND"],
                "action_date": [date(2024, 5, 1)],
                "knowledge_date": [date(2024, 4, 25)],
                "effective_from": [date(2024, 4, 25)],
                "effective_to": [None],
                "description": ["Cash dividend 0.5 per share"],
            }
        )

        mocker.patch.object(Metrics.data_records, "add")

        # Force an error by using invalid data type
        # Create a mock client that raises RuntimeError
        mock_client = mocker.Mock(spec=SQLiteClient)
        mock_client.executemany.side_effect = RuntimeError("Database error")

        # Create writer with mock client
        mock_writer = CorporateActionsWriter(SPEC, mock_client)

        # Act & Assert
        with pytest.raises(RuntimeError, match="Database error"):
            mock_writer.write(test_df)

    def test_write_with_nullable_effective_to(
        self,
        corporate_actions_writer: CorporateActionsWriter,
        in_memory_db: SQLitePool,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test that write correctly handles nullable effective_to (current version)."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [600000],
                "action_type": ["DIVIDEND"],
                "action_date": [date(2024, 5, 1)],
                "knowledge_date": [date(2024, 4, 25)],
                "effective_from": [date(2024, 4, 25)],
                "effective_to": [None],
                "description": ["Cash dividend (current version)"],
            }
        )

        mocker.patch.object(Metrics.data_records, "add")

        # Act
        count = corporate_actions_writer.write(test_df)

        # Assert
        assert count == 1

        # Verify effective_to was written as NULL
        client = SQLiteClient(in_memory_db)
        rows = client.fetchall("SELECT * FROM corporate_actions")
        assert len(rows) == 1
        assert rows[0]["effective_to"] is None

    def test_write_multiple_actions_same_instrument(
        self,
        corporate_actions_writer: CorporateActionsWriter,
        in_memory_db: SQLitePool,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test that write handles multiple actions for same instrument."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [600000, 600000, 600000],
                "action_type": ["DIVIDEND", "SPLIT", "BUYBACK"],
                "action_date": [
                    date(2024, 5, 1),
                    date(2024, 6, 15),
                    date(2024, 7, 1),
                ],
                "knowledge_date": [
                    date(2024, 4, 25),
                    date(2024, 6, 10),
                    date(2024, 6, 25),
                ],
                "effective_from": [
                    date(2024, 4, 25),
                    date(2024, 6, 10),
                    date(2024, 6, 25),
                ],
                "effective_to": [None, None, None],
                "description": [
                    "Cash dividend",
                    "Stock split 2:1",
                    "Share buyback",
                ],
            }
        )

        mocker.patch.object(Metrics.data_records, "add")

        # Act
        count = corporate_actions_writer.write(test_df)

        # Assert
        assert count == 3

        # Verify all three actions were written
        client = SQLiteClient(in_memory_db)
        rows = client.fetchall(
            "SELECT * FROM corporate_actions WHERE instrument_id = ? "
            "ORDER BY action_date",
            [600000],
        )
        assert len(rows) == 3
        assert rows[0]["action_type"] == "DIVIDEND"
        assert rows[1]["action_type"] == "SPLIT"
        assert rows[2]["action_type"] == "BUYBACK"

    def test_write_on_conflict_do_nothing(
        self,
        corporate_actions_writer: CorporateActionsWriter,
        in_memory_db: SQLitePool,
        mocker: pytest_mock.MockFixture,
    ) -> None:
        """Test that write uses ON CONFLICT DO NOTHING correctly."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [600000],
                "action_type": ["DIVIDEND"],
                "action_date": [date(2024, 5, 1)],
                "knowledge_date": [date(2024, 4, 25)],
                "effective_from": [date(2024, 4, 25)],
                "effective_to": [None],
                "description": ["Cash dividend 0.5 per share"],
            }
        )

        mocker.patch.object(Metrics.data_records, "add")

        # Act - First write
        count1 = corporate_actions_writer.write(test_df)
        assert count1 == 1

        # Act - Second write with same data (should do nothing)
        count2 = corporate_actions_writer.write(test_df)
        assert count2 == 1  # SQLite reports 1 row inserted even with ON CONFLICT

        # Verify only one record exists
        client = SQLiteClient(in_memory_db)
        rows = client.fetchall("SELECT * FROM corporate_actions")
        assert len(rows) == 1


@pytest.mark.pit
def test_legacy_corporate_action_migration_preserves_and_replays(tmp_path):
    scripts = files("ditto_data.scripts")
    schema = Path(str(scripts / "schema.sql"))
    db_path = tmp_path / "legacy.sqlite"
    conn = connect(db_path)
    conn.executescript("""
        CREATE TABLE corporate_actions (
            instrument_id INTEGER NOT NULL,
            action_type TEXT NOT NULL,
            action_date DATE NOT NULL,
            knowledge_date DATE NOT NULL,
            effective_from DATE NOT NULL,
            effective_to DATE,
            description TEXT,
            PRIMARY KEY (instrument_id, action_type, action_date, effective_from)
        );
    """)
    conn.executescript(schema.read_text())
    conn.execute("""
        INSERT INTO instrument
        (instrument_id, ticker, exchange, asset_class, list_date, is_active)
        VALUES (1, '600000', 'XSHG', 'stock', '2000-01-01', 1)
    """)
    conn.execute("""
        INSERT INTO corporate_actions
        VALUES (1, 'restricted_share_release', '2026-11-23', '2026-11-19',
                '2026-11-19', NULL, 'holder=甲')
    """)
    conn.commit()

    migration = (scripts / "migration_corporate_actions_observations.sql").read_text()
    conn.executescript(migration)
    with pytest.raises(IntegrityError, match="CHECK constraint failed"):
        conn.executescript(migration)
    conn.rollback()
    conn.close()

    pool = SQLitePool(str(db_path), schema_path=schema, validate_schema_shape=True)
    try:
        pool.init_schema()
        client = SQLiteClient(pool)
        writer = CorporateActionsWriter(SPEC, client)
        reader = CorporateActionsReader(SPEC, client)
        prior = reader.query(1, as_of_date=date(2026, 11, 19))
        assert prior["description"].to_list() == ["holder=甲"]
        writer.write(prior)
        assert reader.query(1, as_of_date=date(2026, 11, 19)).equals(prior)
    finally:
        pool.close()
