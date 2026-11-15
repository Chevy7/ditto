"""Unit tests for DividendWriter."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import Mock

import polars as pl
import pytest
import pytest_mock
from ditto_data.storage.fundamental.corporate.dividend_writer import (
    DividendWriter,
)
from ditto_data.storage.fundamental.specs import DIVIDEND_SPEC
from ditto_platform.foundation import (
    Metrics,
    OnDuplicate,
    SQLiteClient,
    SQLitePool,
)

SPEC = DIVIDEND_SPEC


@pytest.fixture
def in_memory_db(tmp_path: Path) -> SQLitePool:
    """Provide in-memory SQLite database with dividend table."""
    db_path = tmp_path / "test.db"

    pool = SQLitePool(str(db_path))
    pool.get_connection().execute(
        """CREATE TABLE IF NOT EXISTS dividend (
        instrument_id INTEGER NOT NULL,
        ex_dividend_date DATE,  -- P015: nullable for preliminary stage
        knowledge_date DATE NOT NULL,
        effective_from DATE NOT NULL,
        effective_to DATE,
        dividend_per_share REAL,
        dividend_yield REAL,
        gross_dividend_per_share REAL,
        record_date DATE, pay_date DATE, implementation_date DATE,
        report_date DATE, stock_dividend_ratio REAL,
        bonus_ratio REAL, capitalization_ratio REAL, share_listing_date DATE,
        taxable_share_income REAL, share_tax_basis TEXT, share_tax_knowledge_date DATE,
        div_proc TEXT,  -- P015: implementation progress
        net_ex_date DATE,  -- fund_div 专有(票 local-022)
        base_unit REAL,
        PRIMARY KEY (instrument_id, effective_from, ex_dividend_date)
    )"""
    )
    return pool


@pytest.fixture
def dividend_writer(in_memory_db: SQLitePool) -> DividendWriter:
    """Provide DividendWriter with in-memory database."""
    return DividendWriter(SPEC, SQLiteClient(in_memory_db))


@pytest.mark.unit
class TestDividendWriter:
    """Test cases for DividendWriter."""

    def test_write_success(
        self,
        dividend_writer: DividendWriter,
        in_memory_db: SQLitePool,
        mocker: Mock,
    ) -> None:
        """Test that write successfully inserts data."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [1000001],  # 使用整数 instrument_id
                "ex_dividend_date": [date(2024, 6, 15)],
                "knowledge_date": [date(2024, 6, 10)],
                "effective_from": [date(2024, 6, 11)],
                "effective_to": [None],
                "dividend_per_share": [0.5],
                "dividend_yield": [2.5],
                "div_proc": ["实施"],  # P015: 实施进度
            }
        )

        # Mock Metrics.data_records.add to avoid metric recording issues
        mock_metrics_add = mocker.patch.object(Metrics.data_records, "add")

        # Act
        count = dividend_writer.write(test_df)

        # Assert
        assert count == 1
        mock_metrics_add.assert_called_once_with(
            1, {"dataset": "dividend", "status": "success"}
        )

        # Verify data in database
        client = SQLiteClient(in_memory_db)
        rows = client.fetchall("SELECT * FROM dividend")
        assert len(rows) == 1
        assert rows[0]["instrument_id"] == 1000001
        assert rows[0]["dividend_per_share"] == 0.5
        assert rows[0]["div_proc"] == "实施"

    def test_write_returns_count(
        self,
        dividend_writer: DividendWriter,
        in_memory_db: SQLitePool,
        mocker: Mock,
    ) -> None:
        """Test that write returns correct record count."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [1000001, 1000002, 1000003],  # 使用整数
                "ex_dividend_date": [
                    date(2024, 6, 15),
                    date(2024, 6, 15),
                    date(2024, 6, 15),
                ],
                "knowledge_date": [
                    date(2024, 6, 10),
                    date(2024, 6, 10),
                    date(2024, 6, 10),
                ],
                "effective_from": [
                    date(2024, 6, 11),
                    date(2024, 6, 11),
                    date(2024, 6, 11),
                ],
                "effective_to": [None, None, None],
                "dividend_per_share": [0.5, 0.6, 0.7],
                "dividend_yield": [2.5, 3.0, 3.5],
                "div_proc": ["实施", "实施", "实施"],  # P015
            }
        )

        mocker.patch.object(Metrics.data_records, "add")

        # Act
        count = dividend_writer.write(test_df)

        # Assert
        assert count == 3

    def test_write_empty_dataframe(
        self,
        dividend_writer: DividendWriter,
        in_memory_db: SQLitePool,
        mocker: Mock,
    ) -> None:
        """Test that write handles empty DataFrame."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [],
                "ex_dividend_date": [],
                "knowledge_date": [],
                "effective_from": [],
                "effective_to": [],
                "dividend_per_share": [],
                "dividend_yield": [],
                "div_proc": [],  # P015
            }
        ).cast({"instrument_id": pl.Int64})  # 确保类型正确

        mocker.patch.object(Metrics.data_records, "add")

        # Act
        count = dividend_writer.write(test_df)

        # Assert
        assert count == 0

        # Verify no data in database
        client = SQLiteClient(in_memory_db)
        rows = client.fetchall("SELECT * FROM dividend")
        assert len(rows) == 0

    def test_write_failure_rollback(
        self,
        dividend_writer: DividendWriter,
        in_memory_db: SQLitePool,
        mocker: Mock,
    ) -> None:
        """Test that write rolls back on failure."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [1000001],  # 使用整数
                "ex_dividend_date": [date(2024, 6, 15)],
                "knowledge_date": [date(2024, 6, 10)],
                "effective_from": [date(2024, 6, 11)],
                "effective_to": [None],
                "dividend_per_share": [0.5],
                "dividend_yield": [2.5],
                "div_proc": ["实施"],  # P015
            }
        )

        mocker.patch.object(Metrics.data_records, "add")

        # Force an error by using invalid data type
        # Create a mock client that raises RuntimeError
        mock_client = Mock(spec=SQLiteClient)
        mock_client.executemany.side_effect = RuntimeError("Database error")

        # Create writer with mock client
        mock_writer = DividendWriter(SPEC, mock_client)

        # Act & Assert
        with pytest.raises(RuntimeError, match="Database error"):
            mock_writer.write(test_df)

    def test_write_with_effective_to(
        self,
        dividend_writer: DividendWriter,
        in_memory_db: SQLitePool,
        mocker: Mock,
    ) -> None:
        """Test that write correctly handles effective_to field."""
        # Arrange
        test_df = pl.DataFrame(
            {
                "instrument_id": [1000001],  # 使用整数
                "ex_dividend_date": [date(2024, 6, 15)],
                "knowledge_date": [date(2024, 6, 10)],
                "effective_from": [date(2024, 6, 11)],
                "effective_to": [date(2024, 7, 1)],
                "dividend_per_share": [0.5],
                "dividend_yield": [2.5],
                "div_proc": ["实施"],  # P015
            }
        )

        mocker.patch.object(Metrics.data_records, "add")

        # Act
        count = dividend_writer.write(test_df)

        # Assert
        assert count == 1

        # Verify effective_to was written correctly
        # Note: SQLite returns dates as strings
        client = SQLiteClient(in_memory_db)
        rows = client.fetchall("SELECT * FROM dividend")
        assert len(rows) == 1
        assert rows[0]["effective_to"] == "2024-07-01"


class TestDividendWriterKeepLast:
    """票 local-022：on_duplicate 贯通 SQLite 通路后的 force 收敛语义."""

    def _frame(self, div_yield: float, net_ex: date | None, base_unit: float | None):
        return pl.DataFrame(
            {
                "instrument_id": [1000001],
                "ex_dividend_date": [date(2024, 6, 15)],
                "knowledge_date": [date(2024, 6, 10)],
                "effective_from": [date(2024, 6, 11)],
                "effective_to": [None],
                "gross_dividend_per_share": [0.5],
                "net_ex_date": [net_ex],
                "base_unit": [base_unit],
                "dividend_yield": [div_yield],
                "div_proc": ["实施"],
            }
        )

    def test_keep_last_updates_existing_row(
        self, in_memory_db: SQLitePool, mocker: pytest_mock.MockFixture
    ) -> None:
        """force 重取同事实键行：新列/值修覆盖存量而非冲突忽略."""
        mocker.patch.object(Metrics.data_records, "add")
        writer = DividendWriter(SPEC, SQLiteClient(in_memory_db))
        assert writer.write(self._frame(2.5, None, None)) == 1

        assert (
            writer.write(
                self._frame(3.0, date(2024, 6, 15), 30878.6075),
                on_duplicate=OnDuplicate.KEEP_LAST,
            )
            == 1
        )

        client = SQLiteClient(in_memory_db)
        rows = client.fetchall("SELECT * FROM dividend")
        assert len(rows) == 1
        assert rows[0]["net_ex_date"] == "2024-06-15"
        assert rows[0]["base_unit"] == 30878.6075
        assert rows[0]["dividend_yield"] == 3.0

    def test_keep_first_still_ignores_conflicting_row(
        self, in_memory_db: SQLitePool, mocker: pytest_mock.MockFixture
    ) -> None:
        """默认 KEEP_FIRST 语义不变：冲突行忽略、存量保持."""
        mocker.patch.object(Metrics.data_records, "add")
        writer = DividendWriter(SPEC, SQLiteClient(in_memory_db))
        writer.write(self._frame(2.5, None, None))

        assert writer.write(self._frame(3.0, date(2024, 6, 15), 1.0)) == 1

        client = SQLiteClient(in_memory_db)
        rows = client.fetchall("SELECT * FROM dividend")
        assert len(rows) == 1
        assert rows[0]["dividend_yield"] == 2.5
        assert rows[0]["net_ex_date"] is None
