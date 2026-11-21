"""Dated ETF share coverage for the quoted exchange-traded universe."""

from datetime import date

import polars as pl
from ditto_data.catalog.snapshot_completion import canonical_write_identity
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import MetadataService


def fund_share_coverage_gap(
    frame: pl.DataFrame,
    day: str,
    *,
    source: str,
    market: MarketService,
    metadata: MetadataService,
) -> str | None:
    """Return the latest market response's evidence gap, independent of row count."""
    target = date.fromisoformat(day)
    bars = market.get_etf_bars(start=day, end=day)
    if bars.is_empty():
        return f"{day} ETF coverage pending: no target-day ETF quotes"
    listings = metadata.find_securities(asset_class="etf", is_active=None).filter(
        (pl.col("list_date").cast(pl.Date) <= target)
        & (
            pl.col("delist_date").is_null()
            | (pl.col("delist_date").cast(pl.Date) > target)
        )
    )
    expected = set(bars["instrument_id"]) & set(listings["instrument_id"])
    if not expected:
        return f"{day} ETF coverage pending: no quoted ETF with valid listing identity"

    if frame.is_empty():
        return f"{day} ETF coverage pending: 0/{len(expected)} quoted ETF shares"
    shares = frame.filter(
        (pl.col("trade_date").cast(pl.Date) == target)
        & pl.col("fd_share").is_finite()
        & (pl.col("fd_share") >= 0)
    )
    if "fund_type" in shares:
        shares = shares.filter((pl.col("fund_type") == "ETF").fill_null(True))
    mapping = metadata.instrument.resolve_instrument_ids_batch(
        identifiers=shares["source_ticker"].unique().to_list(),
        source=source,
        asof=day,
    )
    actual = expected.intersection(mapping.values())
    missing = sorted(expected - actual)
    if not missing:
        return None
    labels = [
        metadata.instrument.get_source_ticker(iid, source=source, asof=day) or str(iid)
        for iid in missing
    ]
    return (
        f"{day} ETF coverage pending: {len(actual)}/{len(expected)} quoted ETF shares"
        + f", missing {', '.join(sorted(labels))}"
    )


def stored_fund_share_coverage_gap(
    source: str, day: str, *, market: MarketService, metadata: MetadataService
) -> str | None:
    """Report the current stored day even when historical market proof is inadequate."""
    try:
        stored = market.get_fund_share(day, day)
        if stored is None:
            return "ETF coverage pending: share storage is unavailable"
        return fund_share_coverage_gap(
            stored, day, source=source, market=market, metadata=metadata
        )
    except (OSError, ValueError, pl.exceptions.PolarsError):
        return "ETF coverage pending: target-day evidence is unreadable"


def fund_share_snapshot_qualifies(
    snapshot: ProviderSnapshot,
    day: str,
    *,
    reader: SnapshotReadService,
    market: MarketService,
    metadata: MetadataService,
) -> bool:
    """Requalify historical market receipts against their own retained response."""
    try:
        identity = canonical_write_identity(snapshot)
        if identity is None or identity[1] != snapshot.row_count:
            return False
        stored = market.get_fund_share(day, day)
        if stored is None or stored.is_empty():
            return False
        return all(
            fund_share_coverage_gap(
                frame, day, source=snapshot.source, market=market, metadata=metadata
            )
            is None
            for frame in (reader.read(snapshot.snapshot_id).frame, stored)
        )
    except (OSError, ValueError, pl.exceptions.PolarsError):
        return False
