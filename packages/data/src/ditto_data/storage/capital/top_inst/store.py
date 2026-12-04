"""Store stock disclosure groups with one row per reported seat."""

from pathlib import Path

import polars as pl
from ditto_platform.foundation import FileLockManager, OnDuplicate, ParquetStore
from ditto_platform.foundation.storage.parquet_write import MergeResult

_SEAT_ORDINAL = "seat_ordinal"


class TopInstStore(ParquetStore):
    """Merge whole seat groups inside the existing year-partition write lock."""

    def __init__(
        self,
        data_root: Path,
        key_columns: tuple[str, ...],
        *,
        file_lock: FileLockManager | None = None,
    ) -> None:
        super().__init__(
            data_root,
            key_columns=key_columns,
            date_column="trade_date",
            instrument_column="instrument_id",
            file_lock=file_lock,
        )
        self._disclosure_key = tuple(key for key in key_columns if key != _SEAT_ORDINAL)

    def _scan_paths(self, paths: list[Path]) -> pl.LazyFrame:
        schema = pl.read_parquet_schema(paths[0])
        return pl.scan_parquet(
            paths,
            schema=pl.Schema({**schema, _SEAT_ORDINAL: pl.UInt32}),
            missing_columns="insert",
        )

    def _validate_data(self, df: pl.DataFrame) -> None:
        ordinals = df[_SEAT_ORDINAL]
        if ordinals.null_count() or (ordinals <= 0).any():
            raise ValueError("top_inst requires a positive seat ordinal")
        if df.select(self._get_key_columns()).n_unique() != df.height:
            raise ValueError("Duplicate data: top_inst seat keys must be unique")

    def _merge_with_existing(
        self, df: pl.DataFrame, existing: pl.DataFrame, on_duplicate: OnDuplicate
    ) -> MergeResult:
        if _SEAT_ORDINAL not in existing.columns:
            existing = existing.with_columns(
                pl.lit(None, dtype=pl.UInt32).alias(_SEAT_ORDINAL)
            )
        if dict(df.schema) != dict(existing.schema):
            raise ValueError("top_inst partition schema mismatch")
        df = df.select(existing.columns)
        groups = df.select(*self._disclosure_key).unique()
        overlap = existing.join(
            groups, on=self._disclosure_key, how="semi", nulls_equal=True
        )
        if overlap.is_empty():
            return super()._merge_with_existing(df, existing, on_duplicate)
        if on_duplicate is OnDuplicate.ERROR:
            raise ValueError("Duplicate data: top_inst disclosure already stored")
        if on_duplicate is OnDuplicate.KEEP_FIRST:
            new = df.join(
                overlap.select(*self._disclosure_key).unique(),
                on=self._disclosure_key,
                how="anti",
                nulls_equal=True,
            )
            return MergeResult(pl.concat([existing, new]), new.height, 0)
        if on_duplicate is OnDuplicate.VERIFY_IDENTICAL:
            self._verify_retained_seats(df, overlap)
            if df.height == overlap.height:
                return MergeResult(existing, 0, 0)
        elif on_duplicate is not OnDuplicate.KEEP_LAST:
            raise ValueError(f"Unsupported top_inst duplicate policy: {on_duplicate}")

        untouched = existing.join(
            groups, on=self._disclosure_key, how="anti", nulls_equal=True
        )
        combined = pl.concat([untouched, df])
        added = max(0, df.height - overlap.height)
        updated = (
            min(df.height, overlap.height)
            if on_duplicate is OnDuplicate.KEEP_LAST
            else 0
        )
        return MergeResult(combined, added, updated)

    @staticmethod
    def _verify_retained_seats(incoming: pl.DataFrame, stored: pl.DataFrame) -> None:
        # Old partitions only held one member of a group. A fuller response
        # may replace it if it still contains every retained seat and count.
        columns = [
            name
            for name in stored.columns
            if name not in {_SEAT_ORDINAL, "source_ticker"}
        ]
        counts = stored.group_by(columns).len()
        incoming_counts = incoming.group_by(columns).len()
        compared = counts.join(
            incoming_counts, on=columns, how="left", nulls_equal=True
        )
        if compared.filter(pl.col("len") > pl.col("len_right").fill_null(0)).height:
            raise ValueError(
                "Duplicate data conflict: top_inst retry removed or changed seats"
            )
