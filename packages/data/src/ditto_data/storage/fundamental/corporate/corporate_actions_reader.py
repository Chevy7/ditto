"""CorporateActions reader for CQRS pattern."""

from datetime import date

import polars as pl
from ditto_platform.foundation import SQLiteClient, logger, traced

from ditto_data.storage.base.sqlite_table_reader import SqliteTableReader
from ditto_data.storage.base.sqlite_table_spec import SqliteTableSpec


class CorporateActionsReader(SqliteTableReader):
    """Reader for corporate actions data."""

    def __init__(self, spec: SqliteTableSpec, client: SQLiteClient) -> None:
        super().__init__(spec, client)

    @traced("data.corporate_actions_query")
    def query(
        self,
        id_value: int | str,
        start_date: date | None = None,
        end_date: date | None = None,
        as_of_date: date | None = None,
    ) -> pl.DataFrame:
        """Query corporate actions with optional filters."""
        logger.debug(
            "Querying corporate actions",
            instrument_id=id_value,
            start_date=start_date,
            end_date=end_date,
            as_of_date=as_of_date,
        )
        return self.get_range(id_value, start_date, end_date, as_of_date)

    def get(self, id_value: int | str, as_of_date: date) -> pl.DataFrame:
        """Read observations known by the requested cutoff."""
        return _observations_at(super().get(id_value, as_of_date), as_of_date)

    def get_range(
        self,
        id_value: int | str,
        start_date: date | None = None,
        end_date: date | None = None,
        as_of_date: date | None = None,
    ) -> pl.DataFrame:
        """Filter a date range by both disclosure and observation availability."""
        return _observations_at(
            super().get_range(id_value, start_date, end_date, as_of_date), as_of_date
        )

    def _finalize(self, df: pl.DataFrame, *, pit: bool) -> pl.DataFrame:
        # There is no stable source event ID for revision selection.
        if df.is_empty():
            return df
        return df.sort(
            "action_date",
            "knowledge_date",
            "effective_from",
            "action_type",
            "source_observation_id",
            "observation_payload",
            "observation_ordinal",
            descending=True,
        ).drop("observation_payload")


def _observations_at(df: pl.DataFrame, as_of_date: date | None) -> pl.DataFrame:
    if df.is_empty() or as_of_date is None:
        return df
    observed = pl.col("source_available_on").cast(pl.Date)
    legacy = pl.col("source_observation_id") == "unattributed"
    return df.filter((legacy & observed.is_null()) | (observed <= as_of_date))
