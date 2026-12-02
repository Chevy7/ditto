"""Margin trading writer for CQRS pattern."""

import polars as pl
from ditto_platform.foundation import SQLiteClient
from ditto_platform.foundation.storage.types import OnDuplicate

from ditto_data.storage.base.sqlite_table_spec import SqliteTableSpec
from ditto_data.storage.base.sqlite_table_writer import SqliteTableWriter


class MarginTradingWriter(SqliteTableWriter):
    """Writer for margin trading data."""

    def __init__(self, spec: SqliteTableSpec, client: SQLiteClient) -> None:
        super().__init__(spec, client)

    def validate_rows(self, df: pl.DataFrame) -> None:
        """Validate canonical rows before a SQLite write is attempted."""
        keys = self._spec.verification_columns
        if (
            keys
            and set(keys).issubset(df.columns)
            and df.select(keys).is_duplicated().any()
        ):
            raise ValueError(
                "margin_trading: duplicate canonical keys after identity resolution"
            )
        metrics = [column for column in self._spec.columns if column in df.columns]
        nonfinite = ~pl.col(metrics).is_finite().fill_null(True)
        if metrics and df.select(pl.any_horizontal(nonfinite).any()).item():
            raise ValueError("margin_trading: non-finite values in canonical rows")

    def write(
        self, df: pl.DataFrame, on_duplicate: OnDuplicate = OnDuplicate.KEEP_FIRST
    ) -> int:
        """Verify accepted rows at the canonical PIT grain after alias resolution."""
        self.validate_rows(df)
        return super().write(df, on_duplicate=on_duplicate)

    def verify_existing_rows(self, df: pl.DataFrame) -> None:
        """Compare the full stored PIT keys and values without inserting rows."""
        keys = self._spec.verification_columns
        if keys is None:
            raise ValueError(
                "margin requalification requires canonical verification keys"
            )
        self.validate_rows(df)
        self._verify_same_rows(
            list(df.select(self._spec.all_columns).iter_rows()),
            keys,
        )
