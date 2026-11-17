"""Publish deterministic account valuation inputs in isolated fixture stores."""

from datetime import date, datetime
from pathlib import Path

import polars as pl
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)

_FRIDAY = 5


def publish_fixture_prices(
    root: Path, payload: pl.DataFrame, source_id: str, cutoff: datetime
) -> str:
    """Keep prices, identities and calendar explicit for real-DI query fixtures."""
    frame = payload.with_columns(
        pl.col("trade_date").cast(pl.Date),
        pl.lit(source_id).alias("source_snapshot_id"),
    ).with_columns(pl.col("available_at").dt.date().alias("knowledge_date"))
    start = date.fromisoformat(str(frame["trade_date"].min()))
    end = date.fromisoformat(str(frame["trade_date"].max()))
    calendar = pl.DataFrame(
        {"trade_date": pl.date_range(start, end, eager=True)}
    ).with_columns(
        (pl.col("trade_date").dt.weekday() <= _FRIDAY).alias("is_open"),
        pl.lit(source_id).alias("source_snapshot_id"),
    )
    return CanonicalDataService(root / "canonical").publish(
        {
            "stock_execution": CanonicalDataset(
                frame, "trade_date", ("instrument_id", "trade_date"), "execution"
            ),
            "calendar": CanonicalDataset(
                calendar, "trade_date", ("trade_date",), "calendar"
            ),
        },
        PublicationInputs(
            source_observations=(source_id,),
            source_cutoff=cutoff,
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=("synthetic query fixture; no market coverage claim",),
            context={
                "asset_class": "stock",
                "execution_start": start.isoformat(),
                "end": end.isoformat(),
                "roster": [
                    {"instrument_id": iid, "delist_date": None}
                    for iid in sorted(frame["instrument_id"].unique())
                ],
                "benchmark_ids": {},
            },
        ),
    )
