"""Deterministic publication reader for account-query unit tests.

Real hashing, file ownership and revocation are exercised by the publication
integration tests; this reader isolates ledger and target replay arithmetic.
"""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import polars as pl
from ditto_data.services.canonical_data import CanonicalDataService

_FRIDAY = 5


def valuation_service(
    bars,
    version_id,
    *,
    source_cutoff=datetime(2026, 3, 1, tzinfo=UTC),
    start="2026-03-01",
    end="2026-03-31",
    asset="stock",
    anchors=None,
):
    """Read fixed bars with an independent weekday calendar and exact identity."""
    dates = pl.DataFrame(
        {
            "trade_date": pl.date_range(
                date.fromisoformat(start), date.fromisoformat(end), eager=True
            )
        }
    ).with_columns((pl.col("trade_date").dt.weekday() <= _FRIDAY).alias("is_open"))
    rows = [
        {
            "instrument_id": iid,
            "trade_date": bar.occurred_at.date(),
            "knowledge_date": bar.knowledge_at.date(),
            "published_at": bar.publication_at,
            "close": bar.close,
            "source_snapshot_id": bar.source_snapshot_id,
            "is_suspended": bar.suspended,
            "valuation_date": (anchors or {}).get(
                (iid, bar.occurred_at.date().isoformat()), bar.occurred_at.date()
            ),
        }
        for iid, values in bars.items()
        for bar in values
    ]
    frame = (
        pl.DataFrame(rows, schema_overrides={"valuation_date": pl.Date})
        if rows
        else pl.DataFrame(schema={"instrument_id": pl.Int64, "trade_date": pl.Date})
    )
    service = MagicMock(spec=CanonicalDataService)
    bound = SimpleNamespace(
        version_id=version_id,
        manifest=SimpleNamespace(
            inputs=SimpleNamespace(
                source_cutoff=source_cutoff,
                limitations=(),
                context={
                    "asset_class": asset,
                    "execution_start": start,
                    "end": end,
                    "roster": [
                        {"instrument_id": iid, "delist_date": None} for iid in bars
                    ],
                    "benchmark_ids": {},
                },
            )
        ),
    )

    def bind(identity):
        if identity != version_id:
            raise ValueError("publication not found")
        return bound

    def read(publication, dataset, request=None):
        assert publication is bound
        if dataset == "calendar":
            return dates
        assert dataset == f"{asset}_execution"
        result = frame
        if request is not None:
            if request.instrument_ids is not None:
                result = result.filter(
                    pl.col("instrument_id").is_in(request.instrument_ids)
                )
            if request.start is not None:
                result = result.filter(pl.col("trade_date") >= request.start)
            if request.end is not None:
                result = result.filter(pl.col("trade_date") <= request.end)
        return result

    service.bind.side_effect = bind
    service.read.side_effect = read
    return service
