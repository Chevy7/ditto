"""ETF net asset value reader."""

from collections.abc import Sequence

import polars as pl
from ditto_platform.foundation import ParquetStore

from ditto_data.errors.persistence import ValidationError
from ditto_data.storage.base.dataset_reader import ParquetDatasetReader


class EtfNavReader(ParquetDatasetReader):
    """Reader for ETF net asset value data."""

    def __init__(self, store: ParquetStore) -> None:
        super().__init__(store, "market/etf/nav")

    def read(
        self,
        instrument_ids: list[int] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        filters: pl.Expr | Sequence[pl.Expr] | None = None,
    ) -> pl.DataFrame:
        """Read disclosed versions without silently selecting a conflicting row."""
        frame = super().read(instrument_ids, start_date, end_date, filters)
        if frame.is_empty():
            return frame
        keys = ("instrument_id", "trade_date", "knowledge_date")
        distinct = frame.unique()
        conflicts = distinct.select(keys).is_duplicated()
        if conflicts.any():
            sample = distinct.filter(conflicts).select(keys).unique().sort(keys).row(0)
            raise ValidationError(
                f"ETF NAV conflicting disclosure for instrument_id={sample[0]}, "
                + f"trade_date={sample[1]}, knowledge_date={sample[2]}"
            )
        return distinct.sort(keys)
