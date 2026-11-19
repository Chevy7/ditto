"""SqliteTableWriter — generic SQLite table writer parameterized by SqliteTableSpec."""

from __future__ import annotations

from collections.abc import Sequence
from itertools import batched
from typing import cast

import polars as pl
from ditto_platform.foundation import Metrics, SQLiteClient, logger
from ditto_platform.foundation.storage.types import OnDuplicate

from ditto_data.storage.base.sqlite_table_spec import SqliteTableSpec


class SqliteTableWriter:
    """通用 SQLite 表写入器，通过 spec 参数化表结构和写入逻辑。"""

    def __init__(self, spec: SqliteTableSpec, client: SQLiteClient) -> None:
        self._spec = spec
        self._client = client

    def write(
        self, df: pl.DataFrame, on_duplicate: OnDuplicate = OnDuplicate.KEEP_FIRST
    ) -> int:
        """
        写入数据，失败时自动回滚。

        KEEP_FIRST（默认）= 冲突行忽略；KEEP_LAST = 同主键后写覆盖
        （#625）。声明验证键的表在 VERIFY_IDENTICAL 下检查同键异值；
        其余表保留原有冲突忽略行为。ERROR 和 FLAGGED 不支持。
        """
        all_cols = self._spec.all_columns
        col_names = ", ".join(all_cols)
        placeholders = ", ".join("?" for _ in all_cols)
        if on_duplicate in (OnDuplicate.KEEP_FIRST, OnDuplicate.VERIFY_IDENTICAL):
            # With a verification key the insert and comparison are one transaction.
            conflict_clause = "ON CONFLICT DO NOTHING"
        elif on_duplicate is OnDuplicate.KEEP_LAST:
            if not self._spec.conflict_columns:
                message = (
                    f"KEEP_LAST upsert requires spec.conflict_columns on table "
                    f"'{self._spec.table}'"
                )
                raise ValueError(message)
            update_cols = [
                col for col in all_cols if col not in self._spec.conflict_columns
            ]
            assignments = ", ".join(f"{col} = excluded.{col}" for col in update_cols)
            target = ", ".join(self._spec.conflict_columns)
            conflict_clause = f"ON CONFLICT({target}) DO UPDATE SET {assignments}"
        else:
            message = (
                f"OnDuplicate.{on_duplicate.value} not supported by "
                f"SqliteTableWriter ('{self._spec.table}')"
            )
            raise ValueError(message)
        sql = "".join(
            (
                f"INSERT INTO {self._spec.table} ({col_names}) ",
                f"VALUES ({placeholders}) ",
                conflict_clause,
            )
        )

        logger.info(
            "Starting SQLite table write", table=self._spec.table, record_count=len(df)
        )

        try:
            missing_cols = [
                col
                for col in self._spec.columns
                if col not in self._spec.nullable_columns and col not in df.columns
            ]
            if missing_cols:
                msg = (
                    f"Missing required columns for table '{self._spec.table}': "
                    + f"{missing_cols}. Columns: {list(df.columns)}"
                )
                raise ValueError(msg)
            records = df.to_dicts()
            rows = [
                tuple(
                    r.get(col) if col in self._spec.nullable_columns else r[col]
                    for col in all_cols
                )
                for r in records
            ]
            self._client.executemany(
                sql, cast(list[list[object] | tuple[object, ...]], rows)
            )
            if (
                on_duplicate is OnDuplicate.VERIFY_IDENTICAL
                and self._spec.verification_columns
            ):
                self._verify_same_rows(rows, self._spec.verification_columns)
            self._client.commit()

            logger.info(
                "SQLite table write completed",
                table=self._spec.table,
                record_count=len(records),
            )
            Metrics.data_records.add(
                len(records), {"dataset": self._spec.table, "status": "success"}
            )
            return len(records)

        except Exception as e:
            self._client.rollback()
            logger.error(
                "SQLite table write failed", table=self._spec.table, error=str(e)
            )
            Metrics.data_records.add(
                len(df), {"dataset": self._spec.table, "status": "failed"}
            )
            raise

    def _verify_same_rows(
        self, rows: Sequence[tuple[object, ...]], keys: tuple[str, ...]
    ) -> None:
        """Use the write transaction to compare incoming values atomically."""
        columns = self._spec.all_columns
        placeholders = "(" + ", ".join("?" for _ in columns) + ")"
        join = " AND ".join(f"stored.{key} = incoming.{key}" for key in keys)
        mismatch = " OR ".join(
            (
                f"stored.{keys[0]} IS NULL",
                *(
                    f"stored.{col} IS NOT incoming.{col}"
                    for col in columns
                    if col not in keys
                ),
            )
        )
        key_projection = ", ".join(f"incoming.{key}" for key in keys)
        for batch in batched(rows, 999 // len(columns), strict=False):
            values = ", ".join(placeholders for _ in batch)
            sql = f"""
                WITH incoming ({", ".join(columns)}) AS (VALUES {values})
                SELECT {key_projection}
                FROM incoming LEFT JOIN {self._spec.table} AS stored ON {join}
                WHERE {mismatch}
                LIMIT 1
            """  # noqa: S608 - identifiers come from the table specification; values are bound
            params = tuple(value for row in batch for value in row)
            conflict = self._client.fetchone(sql, params)
            if conflict is not None:
                table = self._spec.table
                raise ValueError(
                    f"Disclosure key has different values in {table}: {conflict}"
                )
