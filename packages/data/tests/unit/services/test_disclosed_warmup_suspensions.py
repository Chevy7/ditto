"""A reviewed lookback gap carries the issuer and vendor evidence for that date."""

from datetime import UTC, date, datetime

import polars as pl
import pytest
from ditto_data.services.warmup_suspensions import disclosed_warmup_suspensions
from pydantic import JsonValue, TypeAdapter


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


@pytest.mark.pit
def test_active_issuer_status_requires_missing_quote_and_dated_vendor_identity():
    from ditto_data.services.issuer_suspensions import (
        issuer_quote_conflicts,
        reviewed_issuer_halts,
        suspension_end_notices,
    )

    days = [date(2017, 5, 4), date(2017, 5, 5), date(2018, 7, 26), date(2018, 8, 24)]
    ticker, iid = "000629.SZ", 1000178
    status = pl.DataFrame(
        {
            "instrument_id": [iid] * 4,
            "trade_date": days,
            "source_ticker": [ticker] * 4,
            "is_suspended": [False] * 4,
            "is_st": [True] * 4,
            "list_status": ["L"] * 4,
            "source_snapshot_id": ["vendor:receipt"] * 4,
        }
    )
    quotes = status.select("instrument_id", "trade_date").slice(1, 1)
    cutoff = datetime(2026, 11, 19, tzinfo=UTC)

    def select(source_id, at):
        return reviewed_issuer_halts(
            status.lazy().select("trade_date", pl.lit(True).alias("is_open")),
            status.lazy(),
            quotes.lazy(),
            {ticker: source_id},
            frozen_at=at,
        )

    got = select(iid, cutoff)
    assert got["trade_date"].to_list() == [days[2]]
    assert got["vendor_status_snapshot_id"].item() == "vendor:receipt"
    assert got["knowledge_date"].item() == days[0]
    assert "end_notice_sha256" not in got.columns
    primary = got["source_snapshot_id"].item()
    pairs = suspension_end_notices({ticker: iid}, cutoff, {primary})
    assert set(pairs) == {primary}
    assert len(pairs[primary]) == 1
    assert pairs[primary][0] != primary
    from ditto_data.catalog.issuer_notice import require_suspension_end_notices

    context: dict[str, JsonValue] = {
        "sources": [{"dataset": "issuer_suspensions", "snapshot_id": primary}]
    }
    with pytest.raises(ValueError, match="prepare data again"):
        require_suspension_end_notices(context, (primary,), set())
    require_suspension_end_notices(
        TypeAdapter(dict[str, JsonValue]).validate_python(
            {**context, "issuer_suspension_end_notices": pairs}
        ),
        (primary, *pairs[primary]),
        {primary},
    )
    with pytest.raises(ValueError, match="prepare data again"):
        require_suspension_end_notices({}, (primary,), {primary})

    assert got["notice_sha256"].item() in got["source_snapshot_id"].item()
    # Published knowledge survives both supplier agreement and missing status.
    sparse = status.filter(pl.col("trade_date") != days[2]).with_columns(
        pl.lit(True).alias("is_suspended")
    )
    independent = reviewed_issuer_halts(
        status.lazy().select("trade_date", pl.lit(True).alias("is_open")),
        sparse.lazy(),
        quotes.clear().lazy(),
        {ticker: iid},
        frozen_at=cutoff,
    ).sort("trade_date")
    assert independent.select("trade_date", "vendor_is_suspended").rows() == [
        (days[1], True),
        (days[2], None),
    ]
    assert independent["knowledge_date"].unique().to_list() == [days[0]]
    assert select(iid + 1, cutoff).is_empty()
    assert select(iid, datetime(2026, 11, 17, tzinfo=UTC)).is_empty()
    conflicts = issuer_quote_conflicts(status.lazy(), {ticker: iid}, frozen_at=cutoff)
    assert sorted(conflicts["trade_date"]) == days[1:3]
    assert conflicts["quote_snapshot_id"].unique().to_list() == ["vendor:receipt"]


@pytest.mark.pit
def test_huangtai_uses_the_april_halt_until_the_may_decision_is_public():
    from ditto_data.services.issuer_suspensions import reviewed_issuer_halts

    ticker, iid = "000995.SZ", 1000410
    days = [date(2019, 5, 10), date(2019, 5, 13), date(2019, 5, 14)]
    calendar = pl.DataFrame({"trade_date": days, "is_open": [1, 1, 1]})
    status = calendar.with_columns(
        pl.lit(iid, dtype=pl.Int64).alias("instrument_id"),
        pl.lit(ticker).alias("source_ticker"),
        pl.lit(False).alias("is_suspended"),
        pl.lit(True).alias("is_st"),
        pl.lit("L").alias("list_status"),
        pl.lit("vendor:status").alias("source_snapshot_id"),
    ).clear()
    result = reviewed_issuer_halts(
        calendar.lazy(),
        status.lazy(),
        status.select("instrument_id", "trade_date").lazy(),
        {ticker: iid},
        frozen_at=datetime(2026, 11, 20, tzinfo=UTC),
    ).sort("trade_date")
    assert result.select(
        "trade_date", "knowledge_date", "vendor_is_suspended"
    ).rows() == [
        (days[0], date(2019, 4, 26), None),
        (days[1], date(2019, 4, 26), None),
        (days[2], date(2019, 5, 13), None),
    ]
