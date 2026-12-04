"""CashFlow writer for CQRS pattern."""

from collections.abc import Sequence

from ditto_platform.foundation import SQLiteClient

from ditto_data.storage.base.sqlite_table_spec import SqliteTableSpec
from ditto_data.storage.base.sqlite_table_writer import SqliteTableWriter


class CashFlowWriter(SqliteTableWriter):
    """Writer for cash flow data."""

    def __init__(self, spec: SqliteTableSpec, client: SQLiteClient) -> None:
        super().__init__(spec, client)

    def _verify_same_rows(
        self, rows: Sequence[tuple[object, ...]], keys: tuple[str, ...]
    ) -> None:
        """Complete the two previously missing fields within strict verification."""
        columns = self._spec.all_columns
        fields = ("financing_cash_flow", "net_cash_flow", *keys)
        indexes = tuple(columns.index(field) for field in fields)
        self._client.executemany(
            """
            UPDATE cash_flow
            SET financing_cash_flow = COALESCE(financing_cash_flow, ?),
                net_cash_flow = COALESCE(net_cash_flow, ?)
            WHERE instrument_id = ? AND report_date = ? AND effective_from = ?
              AND (financing_cash_flow IS NULL OR net_cash_flow IS NULL)
            """,
            [tuple(row[index] for index in indexes) for row in rows],
        )
        super()._verify_same_rows(rows, keys)
