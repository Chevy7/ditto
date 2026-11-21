"""Dated ETF share coverage for the verified quoted exchange-traded universe."""

from datetime import date

import polars as pl
from ditto_data.catalog.provider_payload import ProviderPayloadReader
from ditto_data.catalog.snapshot_completion import canonical_write_identity
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import (
    ProviderSnapshot,
    ProviderSnapshotReader,
    request_parameters_hash,
)
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import MetadataService

from ditto_application.catalog_freshness import completed_covering_snapshot


class FundShareCoverage:
    """Apply the same dated market denominator at ingestion, read and skip."""

    def __init__(
        self,
        market: MarketService,
        metadata: MetadataService,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        payloads: ProviderPayloadReader,
    ) -> None:
        self._market = market
        self._metadata = metadata
        self._snapshots = snapshots
        self._lifecycle = lifecycle
        self._reader = SnapshotReadService(snapshots, payloads, lifecycle)

    def _quoted_ids(self, source: str, day: str) -> set[int]:
        receipt = completed_covering_snapshot(
            self._snapshots,
            self._lifecycle,
            dataset="etf_daily",
            source=source,
            trade_date=day,
        )
        identity = canonical_write_identity(receipt) if receipt is not None else None
        if (
            receipt is None
            or identity is None
            or identity[1] != receipt.row_count
            or receipt.request_parameters_hash
            != request_parameters_hash(
                "etf_daily", source, receipt.request_start, receipt.request_end, None
            )
        ):
            raise ValueError("缺少完整的市场行情回执")

        target = date.fromisoformat(day)
        quotes = self._reader.read(receipt.snapshot_id).frame.filter(
            pl.col("trade_date").cast(pl.Date) == target
        )
        if quotes.is_empty():
            raise ValueError("市场行情回执缺少当日行情")
        tickers = quotes["source_ticker"].unique().to_list()
        mapping = self._metadata.instrument.resolve_instrument_ids_batch(
            identifiers=tickers,
            source=source,
            asof=day,
        )
        listings = self._metadata.find_securities(
            asset_class="etf", is_active=None
        ).filter(
            (pl.col("list_date").cast(pl.Date) <= target)
            & (
                pl.col("delist_date").is_null()
                | (pl.col("delist_date").cast(pl.Date) > target)
            )
        )
        expected = set(mapping.values())
        stored = self._market.get_etf_bars(start=day, end=day)
        if (
            len(expected) != quotes.height
            or set(mapping) != set(tickers)
            or not expected.issubset(set(listings["instrument_id"]))
            or stored.is_empty()
            or expected != set(stored["instrument_id"])
        ):
            raise ValueError("已存行情、市场回执与有效 ETF 身份不一致")
        return expected

    def gap(self, frame: pl.DataFrame, day: str, *, source: str) -> str | None:
        """Return a qualification gap while allowing verified rows to remain stored."""
        try:
            expected = self._quoted_ids(source, day)
        except (OSError, ValueError, pl.exceptions.PolarsError) as exc:
            return f"{day} ETF 行情分母待验: {exc}"
        return self._share_gap(frame, day, source, expected)

    def _share_gap(
        self, frame: pl.DataFrame, day: str, source: str, expected: set[int]
    ) -> str | None:
        if frame.is_empty():
            return f"{day} ETF coverage pending: 0/{len(expected)} quoted ETF shares"
        shares = frame.filter(
            (pl.col("trade_date").cast(pl.Date) == date.fromisoformat(day))
            & pl.col("fd_share").is_finite()
            & (pl.col("fd_share") >= 0)
        )
        if "fund_type" in shares:
            shares = shares.filter((pl.col("fund_type") == "ETF").fill_null(True))
        if "instrument_id" in shares:
            rows = shares.select("instrument_id", "fd_share")
        else:
            mapping = self._metadata.instrument.resolve_instrument_ids_batch(
                identifiers=shares["source_ticker"].unique().to_list(),
                source=source,
                asof=day,
            )
            rows = shares.select(
                pl.col("source_ticker")
                .replace_strict(
                    mapping,
                    default=None,
                    return_dtype=pl.Int64,
                )
                .alias("instrument_id"),
                "fd_share",
            )
        actual = expected.intersection(rows["instrument_id"])
        conflicts = (
            rows.filter(pl.col("instrument_id").is_in(expected))
            .group_by("instrument_id")
            .agg(pl.col("fd_share").n_unique().alias("values"))
            .filter(pl.col("values") > 1)["instrument_id"]
            .to_list()
        )
        missing = expected - actual
        if not missing and not conflicts:
            return None

        def labels(ids: set[int] | list[int]) -> str:
            return ", ".join(
                sorted(
                    self._metadata.instrument.get_source_ticker(
                        iid, source=source, asof=day
                    )
                    or str(iid)
                    for iid in ids
                )
            )

        return (
            f"{day} ETF coverage pending: {len(actual)}/{len(expected)}"
            + " quoted ETF shares"
            + (f", missing {labels(missing)}" if missing else "")
            + (f", conflicts {labels(conflicts)}" if conflicts else "")
        )

    def stored_gap(self, source: str, day: str) -> str | None:
        """Report physical shares separately from market completion evidence."""
        try:
            stored = self._market.get_fund_share(day, day)
            if stored is None:
                return "ETF coverage pending: share storage is unavailable"
            gap = self.gap(stored, day, source=source)
            if gap is not None and "行情分母待验" in gap:
                return f"已存当日份额 {stored.height} 行。{gap}"
            return gap
        except (OSError, ValueError, pl.exceptions.PolarsError):
            return "ETF coverage pending: target-day evidence is unreadable"

    def qualifies(self, snapshot: ProviderSnapshot, day: str) -> bool:
        """Requalify an exact market response and the current stored day."""
        try:
            identity = canonical_write_identity(snapshot)
            if identity is None or identity[1] != snapshot.row_count:
                return False
            stored = self._market.get_fund_share(day, day)
            if stored is None or stored.is_empty():
                return False
            expected = self._quoted_ids(snapshot.source, day)
            return all(
                self._share_gap(frame, day, snapshot.source, expected) is None
                for frame in (self._reader.read(snapshot.snapshot_id).frame, stored)
            )
        except (OSError, ValueError, pl.exceptions.PolarsError):
            return False
