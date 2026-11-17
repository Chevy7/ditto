"""Real canonical publications shared by materialization integration tests."""

from datetime import UTC, datetime

import polars as pl
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_platform.foundation.json_types import JsonValue


def publish_market_inputs(
    service: CanonicalDataService,
    frames: dict[str, pl.DataFrame],
    *,
    asset_class: str = "stock",
    scope_key: str = "equities",
    membership: list[dict[str, JsonValue]] | None = None,
    source_observations: tuple[str, ...] = ("test-source",),
) -> str:
    """Publish actual immutable bytes with explicit knowledge and scope."""
    enriched = {
        name: frame.with_columns(
            *(
                []
                if "knowledge_date" in frame.columns
                else [
                    (pl.col("trade_date") + pl.duration(days=1)).alias("knowledge_date")
                ]
            ),
            *(
                []
                if "source_snapshot_id" in frame.columns
                else [pl.lit(source_observations[0]).alias("source_snapshot_id")]
            ),
        )
        for name, frame in frames.items()
    }
    days = sorted(
        {day for frame in frames.values() for day in frame["trade_date"].to_list()}
    )
    ids = sorted(
        {
            iid
            for frame in frames.values()
            if "instrument_id" in frame.columns
            for iid in frame["instrument_id"].to_list()
        }
    )
    first, last = str(days[0]), str(days[-1])
    return service.publish(
        {
            name: CanonicalDataset(
                frame,
                "trade_date",
                ("trade_date",)
                if name == "calendar"
                else ("instrument_id", "trade_date"),
                time_semantics="calendar" if name == "calendar" else "publication",
            )
            for name, frame in enriched.items()
        },
        PublicationInputs(
            source_observations=source_observations,
            source_cutoff=datetime(2027, 1, 1, tzinfo=UTC),
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=("historical reconstruction",),
            scope_key=scope_key,
            context={
                "asset_class": asset_class,
                "source": "test",
                "start": first,
                "end": last,
                "execution_start": first,
                "ticker_ids": {str(iid): iid for iid in ids},
                "benchmark_ids": {},
                "members": [str(iid) for iid in ids],
                "sample_pool": {},
                "roster": [{"instrument_id": iid} for iid in ids],
                "membership_intervals": list[JsonValue](membership)
                if membership is not None
                else [
                    {
                        "instrument_id": iid,
                        "effective_from": first,
                        "effective_to": None,
                    }
                    for iid in ids
                ],
                "sources": [],
                "status_coverage": {},
                "cash_dividends": [],
                "share_conversions": [],
            },
        ),
    )
