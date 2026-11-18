"""A reviewed lookback gap carries the issuer and vendor evidence for that date."""

from datetime import UTC, date, datetime

import polars as pl
import pytest
from ditto_data.services.warmup_suspensions import disclosed_warmup_suspensions


@pytest.mark.pit
def test_issuer_suspension_is_scoped_to_known_missing_warmup_dates():
    iid = 1005655
    ticker = "000693.SZ"
    days = [date(2013, 1, n) for n in (4, 5, 7, 8, 9)]
    missing = pl.DataFrame({"instrument_id": [iid] * len(days), "trade_date": days})
    status = (
        missing.filter(pl.col("trade_date") != days[2])
        .with_columns(
            pl.lit(ticker).alias("source_ticker"),
            pl.lit(False).alias("is_suspended"),
            pl.lit(True).alias("is_st"),
            pl.lit("L").alias("list_status"),
            pl.when(pl.col("trade_date") == days[3])
            .then(pl.lit(" "))
            .otherwise(pl.lit("vendor:retained"))
            .alias("source_snapshot_id"),
        )
        .lazy()
    )
    receipt = datetime(2026, 11, 19, tzinfo=UTC)

    def select(identity, cutoff):
        return disclosed_warmup_suspensions(
            missing,
            status,
            {ticker: identity},
            execution_start=days[4],
            frozen_at=cutoff,
        ).sort("trade_date")

    result = select(iid, receipt)
    assert result.select(
        "trade_date", "vendor_status_conflict", "vendor_status_snapshot_id"
    ).rows() == [
        (days[0], True, "vendor:retained"),
        (days[2], False, None),
    ]
    assert result["knowledge_date"].unique().to_list() == [date(2007, 5, 22)]
    assert result["source_snapshot_id"].unique().to_list() == [
        "cninfo:issuer-disclosure:sha256:1c0f898aa8ea747632413a6e4d87831500e0706b88530b6110d3062968e01f6e"
    ]
    assert select(iid + 1, receipt).is_empty()
    assert select(iid, datetime(2026, 11, 17, tzinfo=UTC)).is_empty()
