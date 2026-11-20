"""SQLite income statement writer."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import polars as pl
from ditto_platform.foundation import ChecksumCompute

from ditto_data.storage.base.sqlite_table_writer import SqliteTableWriter

_DISCLOSURE_KEY = ("instrument_id", "report_date", "knowledge_date")


class IncomeStatementWriter(SqliteTableWriter):
    """Preserve changes at a disclosure anchor as separate observed versions."""

    def write_observation(
        self, df: pl.DataFrame, *, observation_ids: tuple[str, ...] = ()
    ) -> int:
        """Append changed values in one transaction, starting visibility at receipt."""
        columns = self._spec.all_columns
        if "effective_to" not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=pl.Date).alias("effective_to"))
        if df["effective_to"].is_not_null().any():
            raise ValueError("Income statement observations require open versions")
        incoming = df.select(columns).unique(maintain_order=True)
        conflicts = incoming.select(_DISCLOSURE_KEY).is_duplicated()
        if conflicts.any():
            key = incoming.filter(conflicts).select(_DISCLOSURE_KEY).row(0)
            raise ValueError(
                f"Income statement observation has conflicting values: {key}"
            )

        source_receipt = ",".join(sorted(set(observation_ids)))
        checksum = (
            ChecksumCompute.from_dataframe(incoming, _DISCLOSURE_KEY)
            if source_receipt
            else ""
        )
        col_names = ", ".join(columns)
        join = " AND ".join(f"stored.{col} = incoming.{col}" for col in _DISCLOSURE_KEY)
        unchanged = " AND ".join(
            f"latest.{col} IS incoming.{col}"
            for col in columns
            if col not in (*_DISCLOSURE_KEY, "effective_from")
        )
        projection = ", ".join(
            "max(incoming.effective_from, incoming.knowledge_date, available_on)"
            if col == "effective_from"
            else f"incoming.{col}"
            for col in columns
        )
        params = ", ".join("?" for _ in (*columns, "observed_at", "available_on"))
        sql = f"""
            WITH incoming ({col_names}, observed_at, available_on) AS (
                VALUES ({params})
            )
            INSERT INTO income_statement ({col_names}, observed_at)
            SELECT {projection}, incoming.observed_at
            FROM incoming
            LEFT JOIN income_statement AS latest ON latest.rowid = (
                SELECT stored.rowid FROM income_statement AS stored
                WHERE {join}
                ORDER BY stored.observed_at DESC, stored.effective_from DESC
                LIMIT 1
            )
            WHERE latest.rowid IS NULL OR NOT ({unchanged})
        """  # noqa: S608 - identifiers are from the table specification
        # SQLite serializes observations with the write lock. This is the
        # first time these values are accepted by this store.
        self._client.execute("BEGIN IMMEDIATE")
        try:
            observed_at = datetime.now(UTC)
            available_on = observed_at.astimezone(
                ZoneInfo("Asia/Shanghai")
            ).date() + timedelta(days=1)
            receipt = observed_at.isoformat(timespec="microseconds")
            if source_receipt:
                existing = self._client.fetchone(
                    """SELECT normalized_checksum FROM income_statement_receipts
                       WHERE source_observation_ids = ?""",
                    (source_receipt,),
                )
                if existing is not None:
                    if existing["normalized_checksum"] != checksum:
                        raise ValueError("Income statement replay has different values")
                    self._client.commit()
                    return len(df)
                self._client.execute(
                    "INSERT INTO income_statement_receipts VALUES (?, ?, ?)",
                    (source_receipt, checksum, receipt),
                )
            rows: list[list[object] | tuple[object, ...]] = [
                (*row, receipt, available_on.isoformat())
                for row in incoming.iter_rows()
            ]
            self._client.executemany(sql, rows)
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise
        return len(df)
