"""CorporateActions writer for CQRS pattern."""

import orjson
import polars as pl
from ditto_platform.foundation import OnDuplicate, SQLiteClient

from ditto_data.storage.base.sqlite_table_spec import SqliteTableSpec
from ditto_data.storage.base.sqlite_table_writer import SqliteTableWriter
from ditto_data.storage.fundamental.specs import CORPORATE_ACTION_OBSERVATION_KEY


class CorporateActionsWriter(SqliteTableWriter):
    """Writer for corporate actions data."""

    def __init__(self, spec: SqliteTableSpec, client: SQLiteClient) -> None:
        super().__init__(spec, client)

    def write(
        self, df: pl.DataFrame, on_duplicate: OnDuplicate = OnDuplicate.KEEP_FIRST
    ) -> int:
        """Keep repeated source lines within a batch and replay them idempotently."""
        if df.is_empty():
            return 0
        if "effective_to" not in df.columns:
            df = df.with_columns(pl.lit(None, dtype=pl.Date).alias("effective_to"))
        if "source_observation_id" not in df.columns:
            df = df.with_columns(
                pl.lit(None, dtype=pl.String).alias("source_observation_id")
            )
        if "observation_ordinal" not in df.columns:
            df = df.with_columns(
                pl.lit(None, dtype=pl.UInt32).alias("observation_ordinal")
            )
        if "source_available_on" not in df.columns:
            df = df.with_columns(
                pl.lit(None, dtype=pl.Date).alias("source_available_on")
            )
        captured = (
            pl.col("source_observation_id").fill_null("unattributed") != "unattributed"
        )
        missing_proof = (
            pl.col("source_available_on").is_null()
            | pl.col("observation_ordinal").is_null()
        )
        if not df.filter(captured & missing_proof).is_empty():
            raise ValueError(
                "captured corporate action requires its page row and available date"
            )
        payload = [
            orjson.dumps(values).decode()
            for values in df.select(
                "knowledge_date", "effective_to", "description"
            ).iter_rows()
        ]
        ordinal = pl.col("observation_ordinal")
        observations = df.with_columns(
            pl.when(captured)
            .then(pl.lit(""))
            .otherwise(pl.Series(payload))
            .alias("observation_payload")
        )
        observations = observations.with_columns(
            pl.when(captured)
            .then(ordinal)
            .otherwise(
                pl.int_range(1, pl.len() + 1).over(
                    CORPORATE_ACTION_OBSERVATION_KEY[:-1]
                )
            )
            .alias("observation_ordinal"),
            pl.col("source_observation_id").fill_null("unattributed"),
        )
        return super().write(observations, on_duplicate=on_duplicate)
