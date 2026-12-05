"""Dated ETF share coverage for the verified quoted exchange-traded universe."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import polars as pl
from ditto_data.catalog.exchange_fund_share import (
    EXCHANGE_FUND_SHARE_SOURCE,
    read_exchange_share_batch,
)
from ditto_data.catalog.provider_payload import ProviderPayloadReader
from ditto_data.catalog.snapshot_completion import (
    canonical_write_identity,
    completed_snapshots,
)
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_observation import SourceObservationArchive
from ditto_data.catalog.source_snapshot import (
    FUND_SHARE_QUOTE_SNAPSHOT,
    ProviderSnapshot,
    ProviderSnapshotReader,
    SourceObservationLinkReader,
    request_parameters_hash,
)
from ditto_data.ingestion.partition_state import (
    PartitionLifecycleReader,
    ingestion_partition_id,
)
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import MetadataService
from ditto_platform.foundation import logger

from ditto_application.catalog_freshness import (
    completed_covering_snapshot,
    covering_snapshots,
    observed_at,
)

FUND_SHARE_PENDING_ERRORS = frozenset({"EMPTY_DATA_UNEXPECTED", "ETF_COVERAGE_PENDING"})


def fund_share_market_sources(source: str) -> tuple[str, ...]:
    """Include the official archive when repairing the scheduled share dataset."""
    return (source, EXCHANGE_FUND_SHARE_SOURCE) if source == "tushare" else (source,)


def fund_share_quote_source(source: str) -> str:
    """Use the certified quote roster to check the independent exchange archive."""
    return "tushare" if source == EXCHANGE_FUND_SHARE_SOURCE else source


class FundShareCoverage:
    """Apply the same dated market denominator at ingestion, read and skip."""

    def __init__(
        self,
        market: MarketService,
        metadata: MetadataService,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        payloads: ProviderPayloadReader,
        *,
        source_archive: SourceObservationArchive | None = None,
    ) -> None:
        self._market = market
        self._metadata = metadata
        self._snapshots = snapshots
        self._lifecycle = lifecycle
        self._reader = SnapshotReadService(snapshots, payloads, lifecycle)
        self._source_archive = source_archive

    def listings(
        self, identities: pl.DataFrame, *, source: str, cutoff: datetime | None = None
    ) -> pl.DataFrame:
        """Join listed identities to ETF exits confirmed by the cutoff."""
        listings = self._metadata.find_securities(asset_class="etf", is_active=None)
        dates, _ = self._reader.etf_delistings(
            source, cutoff=cutoff if cutoff is not None else datetime.now(UTC)
        )
        if listings.is_empty() or dates.is_empty() or identities.is_empty():
            return listings
        resolved = (
            identities.drop_nulls()
            .unique()
            .join(dates.rename({"delist_date": "_confirmed_exit"}), on="source_ticker")
        )
        return (
            listings.with_columns(pl.col("list_date", "delist_date").cast(pl.Date))
            .join(
                resolved.select(
                    "instrument_id", "list_date", "_confirmed_exit"
                ).unique(),
                on=["instrument_id", "list_date"],
                how="left",
                validate="m:1",
            )
            .with_columns(
                pl.coalesce("delist_date", "_confirmed_exit").alias("delist_date")
            )
            .drop("_confirmed_exit")
        )

    def listings_for_share_rows(
        self, identities: pl.DataFrame, *, source: str
    ) -> pl.DataFrame:
        """Use the same quote receipt cutoff for share writes and coverage checks."""
        results: list[pl.DataFrame] = []
        for (day,), rows in identities.partition_by("trade_date", as_dict=True).items():
            receipt = self._quote_receipt(source, str(day))
            listings = self.listings(
                rows.select("source_ticker", "instrument_id"),
                source=source,
                cutoff=receipt.created_at if receipt is not None else None,
            )
            if not listings.is_empty():
                results.append(
                    listings.select(
                        "instrument_id",
                        "list_date",
                        "delist_date",
                        pl.lit(day).cast(pl.Date).alias("trade_date"),
                    )
                )
        return pl.concat(results, how="vertical_relaxed") if results else pl.DataFrame()

    def _quote_receipt(self, source: str, day: str) -> ProviderSnapshot | None:
        return completed_covering_snapshot(
            self._snapshots,
            self._lifecycle,
            dataset="etf_daily",
            source=fund_share_quote_source(source),
            trade_date=day,
        )

    def exclude_prelisting_shares(
        self, frame: pl.DataFrame, day: str, *, source: str
    ) -> pl.DataFrame:
        """Remove proven pre-listing ETF shares from a quoted-market request."""
        if frame.is_empty() or not {
            "source_ticker",
            "trade_date",
            "fund_type",
            "exchange",
        }.issubset(frame.columns):
            return frame
        ticker = pl.col("source_ticker")
        venue = pl.col("exchange")
        reported_etf = frame.filter(
            pl.col("trade_date").cast(pl.String) == day,
            pl.col("fund_type") == "ETF",
            ((venue == "SH") & ticker.str.contains(r"^[0-9]{6}\.SH$"))
            | ((venue == "SZ") & ticker.str.contains(r"^[0-9]{6}\.SZ$")),
        )
        codes = set(reported_etf["source_ticker"])
        if not codes:
            return frame
        identity = self._metadata.instrument
        trading = identity.resolve_instrument_ids_batch(
            identifiers=sorted(codes), source=source, asof=day
        )
        unresolved = sorted(codes - trading.keys())
        if not unresolved:
            return frame
        registered = identity.resolve_instrument_ids_batch(
            identifiers=unresolved, source=source, asof=None
        )
        known_at = datetime.now(UTC)
        exclusions: dict[str, str] = {}
        for code, instrument_id in registered.items():
            listing = identity.get_instrument(instrument_id)
            exchanges = ("SSE", "XSHG") if code.endswith(".SH") else ("SZSE", "XSHE")
            if (
                listing is None
                or listing.get("asset_class") != "etf"
                or listing.get("exchange") not in exchanges
            ):
                continue
            list_date = listing.get("list_date")
            if (
                isinstance(list_date, str)
                and day < list_date
                and identity.has_etf_identity_during(
                    code,
                    list_date=list_date,
                    start=list_date,
                    end=(date.fromisoformat(list_date) + timedelta(days=1)).isoformat(),
                    observed_at=known_at,
                )
            ):
                exclusions[code] = list_date
        if not exclusions:
            return frame
        logger.info(
            "Excluded certified pre-listing ETF share rows",
            trade_date=day,
            listing_dates=exclusions,
        )
        return frame.filter(
            ~(
                (pl.col("trade_date").cast(pl.String) == day)
                & ticker.is_in(list(exclusions))
                & (pl.col("fund_type") == "ETF")
                & (ticker.str.split(".").list.last() == venue)
            ).fill_null(False)
        )

    def _quoted_ids(self, source: str, day: str) -> tuple[set[int], str]:
        return self._verified_quoted_ids(self._quote_receipt(source, day), source, day)

    def _verified_quoted_ids(
        self, receipt: ProviderSnapshot | None, source: str, day: str
    ) -> tuple[set[int], str]:
        source = fund_share_quote_source(source)
        identity = canonical_write_identity(receipt) if receipt is not None else None
        if (
            receipt is None
            or receipt.dataset_id != "etf_daily"
            or receipt.source != source
            or not receipt.market_wide
            or not receipt.request_start <= day <= receipt.request_end
            or identity is None
            or identity[1] != receipt.row_count
            or receipt.request_parameters_hash
            != request_parameters_hash(
                "etf_daily", source, receipt.request_start, receipt.request_end, None
            )
        ):
            raise ValueError("缺少原始候选已分类的完整市场行情回执")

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
        identities = pl.DataFrame(
            {"source_ticker": list(mapping), "instrument_id": list(mapping.values())}
        )
        listings = self.listings(
            identities, source=source, cutoff=receipt.created_at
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
        return expected, receipt.snapshot_id

    def gap(self, frame: pl.DataFrame, day: str, *, source: str) -> str | None:
        """Return a qualification gap while allowing verified rows to remain stored."""
        try:
            expected, _ = self._quoted_ids(source, day)
        except (OSError, ValueError, pl.exceptions.PolarsError) as exc:
            return f"{day} ETF 行情分母待验: {exc}"
        provided = self._share_rows(frame, day, source)
        if gap := self._share_gap(provided, day, source, expected):
            return gap
        stored = self._market.get_fund_share(day, day)
        if stored is None or self._values(provided) != self._values(
            self._current_share_rows(stored, day, source), provided
        ):
            return f"{day} ETF coverage pending: response and stored values differ"
        return None

    @staticmethod
    def _values(
        rows: pl.DataFrame, covered: pl.DataFrame | None = None
    ) -> set[tuple[int, date, float]]:
        if covered is not None:
            rows = rows.filter(
                pl.col("instrument_id").is_in(set(covered["instrument_id"]))
            )
        return set(rows.iter_rows())

    def _share_rows(self, frame: pl.DataFrame, day: str, source: str) -> pl.DataFrame:
        return self.resolve_share_rows(frame, day, source).select(
            "instrument_id", "knowledge_date", "fd_share"
        )

    def resolve_share_rows(
        self,
        frame: pl.DataFrame,
        day: str,
        source: str,
        *,
        cutoff: datetime | None = None,
    ) -> pl.DataFrame:
        """Project listing identities on the target session using eligible mappings."""
        if frame.is_empty():
            return pl.DataFrame(
                schema={
                    "instrument_id": pl.Int64,
                    "knowledge_date": pl.Date,
                    "fd_share": pl.Float64,
                }
            )
        shares = frame.filter(
            (pl.col("trade_date").cast(pl.Date) == date.fromisoformat(day))
            & pl.col("fd_share").is_finite()
            & (pl.col("fd_share") >= 0)
        ).with_columns(pl.col("knowledge_date").cast(pl.Date))
        if "fund_type" in shares:
            shares = shares.filter((pl.col("fund_type") == "ETF").fill_null(True))
        if "instrument_id" not in shares:
            mapping = self._metadata.instrument.resolve_instrument_ids_batch(
                identifiers=shares["source_ticker"].unique().to_list(),
                source=source,
                asof=day,
                cutoff=cutoff.isoformat() if cutoff is not None else None,
            )
            shares = shares.with_columns(
                pl.col("source_ticker")
                .replace_strict(mapping, default=None, return_dtype=pl.Int64)
                .alias("instrument_id")
            )
        return shares

    def verify_exchange_write(
        self,
        frame: pl.DataFrame,
        day: str,
        quote_id: str | None,
        shares: dict[str, Decimal],
        earliest_knowledge: date,
    ) -> None:
        """Check the complete payload against the exchange census before any write."""
        expected, certified_quote = self._quoted_ids(EXCHANGE_FUND_SHARE_SOURCE, day)
        if quote_id != certified_quote or frame.height != len(expected):
            raise ValueError("交易所份额与行情回执范围不一致")
        symbols = frame.get_column("source_ticker").to_list()
        mapping = self._metadata.instrument.resolve_instrument_ids_batch(
            identifiers=symbols,
            source=fund_share_quote_source(EXCHANGE_FUND_SHARE_SOURCE),
            asof=day,
        )
        if len(mapping) != len(expected) or set(mapping.values()) != expected:
            raise ValueError("交易所份额未覆盖全部有效 ETF 身份")
        target = date.fromisoformat(day)
        for ticker, iid, when, units in frame.select(
            "source_ticker", "instrument_id", "trade_date", "fd_share"
        ).iter_rows():
            if (
                when != target
                or mapping.get(ticker) != iid
                or ticker not in shares
                or Decimal(str(units)) != shares[ticker]
            ):
                raise ValueError(f"{ticker} 的交易所份额记录与同日原件不一致")
        knowledge = frame["knowledge_date"]
        if knowledge.null_count() or knowledge.dtype != pl.Date:
            raise ValueError("交易所份额缺少有效知识日")
        older = frame.filter(pl.col("knowledge_date") < earliest_knowledge)
        stored = self._market.get_fund_share(day, day)
        if stored is None or stored.is_empty():
            if not older.is_empty():
                raise ValueError("交易所原件的新值早于实际取得后可见日")
            return
        matches = frame.join(stored, on=frame.columns, how="semi", nulls_equal=True)
        if (
            matches.filter(pl.col("knowledge_date") < earliest_knowledge).height
            != older.height
        ):
            raise ValueError("交易所原件的新值早于实际取得后可见日")
        vintage = ["instrument_id", "trade_date", "knowledge_date"]
        if frame.join(stored, on=vintage, how="semi").height != matches.height:
            raise ValueError("新的修订需要与已存份额使用不同的知识日")

    def _current_share_rows(
        self, frame: pl.DataFrame, day: str, source: str
    ) -> pl.DataFrame:
        """Select the stored revisions that a current market receipt must attest."""
        rows = self._share_rows(frame, day, source)
        known = pl.col("knowledge_date")
        return rows.filter(
            known.is_null() | (known == known.max().over("instrument_id"))
        )

    def _share_gap(
        self, rows: pl.DataFrame, day: str, source: str, expected: set[int]
    ) -> str | None:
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

    def catalog_coverage(
        self,
        snapshot: ProviderSnapshot | None,
        quoted_snapshot: ProviderSnapshot | None,
        source: str,
        day: str,
    ) -> tuple[bool, str | None]:
        """Check physical shares against the report’s selected market receipts."""
        try:
            stored = self._market.get_fund_share(day, day)
            if stored is None:
                return False, "ETF coverage pending: share storage is unavailable"
            try:
                expected, quotes_id = self._verified_quoted_ids(
                    quoted_snapshot, source, day
                )
            except (OSError, ValueError, pl.exceptions.PolarsError) as exc:
                return (
                    False,
                    f"已存当日份额 {stored.height} 行。{day} ETF 行情分母待验: {exc}",
                )
            current = self._current_share_rows(stored, day, source)
            if gap := self._share_gap(current, day, source, expected):
                return False, gap
            market = self._market_rows(snapshot, day) if snapshot is not None else None
            if (
                market is None
                or snapshot is None
                or snapshot.source != source
                or not self._exchange_scope_matches(
                    snapshot, market, expected, quotes_id
                )
            ):
                gap = "ETF coverage pending: invalid market receipt scope"
                return False, gap if snapshot is not None else None
            gap = self._market_value_gap(snapshot, day, current, market, quotes_id)
            return (
                gap is None and self._share_gap(market, day, source, expected) is None,
                gap,
            )
        except (OSError, ValueError, pl.exceptions.PolarsError):
            return False, "ETF coverage pending: target-day evidence is unreadable"

    def stored_gap(self, source: str, day: str) -> str | None:
        """Report physical shares separately from market completion evidence."""
        return self.catalog_coverage(
            self.market_receipt(source, day),
            self._quote_receipt(source, day),
            source,
            day,
        )[1]

    def market_receipt(self, source: str, day: str) -> ProviderSnapshot | None:
        """Read the latest completed share receipt for the given origin."""
        return completed_covering_snapshot(
            self._snapshots,
            self._lifecycle,
            dataset="fund_share",
            source=source,
            trade_date=day,
        )

    def has_exchange_history(self, day: str) -> bool:
        """Protect completed history while a later exchange revision is pending."""
        return self._has_market_history(EXCHANGE_FUND_SHARE_SOURCE, day)

    def can_replace_pending_tushare_rows(self, day: str) -> bool:
        """Revise an unqualified first snapshot without changing completed history."""
        source = "tushare"
        latest = self._lifecycle.get_latest_checkpoint(
            ingestion_partition_id(
                source=source, dataset="fund_share", start=day, end=day
            )
        )
        return (
            latest is not None
            and latest.error_code == "ETF_COVERAGE_PENDING"
            and not self._has_market_history(source, day)
        )

    def _has_market_history(self, source: str, day: str) -> bool:
        return bool(
            completed_snapshots(
                covering_snapshots(
                    self._snapshots,
                    dataset="fund_share",
                    source=source,
                    trade_date=day,
                ),
                self._lifecycle,
            )
        )

    def _market_value_gap(
        self,
        snapshot: ProviderSnapshot,
        day: str,
        current: pl.DataFrame,
        market: pl.DataFrame,
        quotes_id: str,
    ) -> str | None:
        current_values, market_values = (
            self._values(current, market),
            self._values(market),
        )
        if current_values == market_values:
            return None
        added = current_values - market_values
        revisions = self._targeted_revisions(snapshot, day, added) if added else ()
        identified = ", ".join(revisions) if revisions else "无可核验定点修订"
        return (
            f"{day} ETF 份额与市场回执 {snapshot.snapshot_id} 不一致。"
            f"行情分母: {quotes_id}。已核对定点修订: {identified}。市场范围待复核。"
        )

    def _market_rows(self, snapshot: ProviderSnapshot, day: str) -> pl.DataFrame | None:
        identity = canonical_write_identity(snapshot)
        if (
            snapshot.dataset_id != "fund_share"
            or not snapshot.market_wide
            or not snapshot.request_start <= day <= snapshot.request_end
            or (
                snapshot.source == EXCHANGE_FUND_SHARE_SOURCE
                and (snapshot.request_start != day or snapshot.request_end != day)
            )
            or snapshot.request_parameters_hash
            != request_parameters_hash(
                "fund_share",
                snapshot.source,
                snapshot.request_start,
                snapshot.request_end,
                None,
            )
            or identity is None
            or identity[1] != snapshot.row_count
        ):
            return None
        current = self._lifecycle.get_latest_checkpoint(
            ingestion_partition_id(
                source=snapshot.source, dataset="fund_share", start=day, end=day
            )
        )
        if current is not None and current.error_code == "ETF_COVERAGE_PENDING":
            return None
        return self._share_rows(
            self._reader.read(snapshot.snapshot_id).frame, day, snapshot.source
        )

    def _exchange_scope_matches(
        self,
        snapshot: ProviderSnapshot,
        rows: pl.DataFrame,
        expected: set[int],
        quote_id: str,
    ) -> bool:
        if snapshot.source != EXCHANGE_FUND_SHARE_SOURCE:
            return True
        if (
            dict(snapshot.response_metadata).get(FUND_SHARE_QUOTE_SNAPSHOT) != quote_id
            or rows.height != len(expected)
            or set(rows["instrument_id"]) != expected
            or self._source_archive is None
            or not isinstance(self._snapshots, SourceObservationLinkReader)
        ):
            return False
        day = snapshot.request_start
        shares = read_exchange_share_batch(
            self._source_archive.read,
            self._snapshots.get_raw_observation_batches(snapshot.snapshot_id),
            day,
        )
        mapping = self._metadata.instrument.resolve_instrument_ids_batch(
            identifiers=list(shares),
            source=fund_share_quote_source(snapshot.source),
            asof=day,
        )
        original = {
            (iid, shares[ticker]) for ticker, iid in mapping.items() if iid in expected
        }
        received = {
            (iid, Decimal(str(units)))
            for iid, units in rows.select("instrument_id", "fd_share").iter_rows()
        }
        return received == original

    def _targeted_revisions(
        self, market: ProviderSnapshot, day: str, values: set[tuple[int, date, float]]
    ) -> tuple[str, ...]:
        candidates = self._snapshots.list_snapshots(
            dataset_id="fund_share",
            source=market.source,
            covering_date=date.fromisoformat(day),
        )
        revisions: set[str] = set()
        for candidate in completed_snapshots(candidates, self._lifecycle):
            scope = candidate.source_ticker_scope
            identity = canonical_write_identity(candidate)
            if (
                len(scope) != 1
                or observed_at(candidate) < observed_at(market)
                or identity is None
                or identity[1] != candidate.row_count
            ):
                continue
            ticker = next(iter(scope))
            if candidate.request_parameters_hash != request_parameters_hash(
                "fund_share",
                candidate.source,
                candidate.request_start,
                candidate.request_end,
                ticker,
            ):
                continue
            frame = self._reader.read(candidate.snapshot_id).frame
            if not frame.select(
                pl.col("source_ticker").eq(ticker).fill_null(False).all()
            ).item():
                continue
            rows = self._share_rows(frame, day, market.source)
            if values.intersection(self._values(rows)):
                revisions.add(candidate.snapshot_id)
        return tuple(sorted(revisions))

    def qualifies(self, snapshot: ProviderSnapshot, day: str) -> bool:
        """Bind complete market evidence to the exact share values currently read."""
        try:
            market = self._market_rows(snapshot, day)
            stored = self._market.get_fund_share(day, day)
            if market is None or stored is None or stored.is_empty():
                return False
            expected, quote_id = self._quoted_ids(snapshot.source, day)
            if not self._exchange_scope_matches(snapshot, market, expected, quote_id):
                return False
            current = self._current_share_rows(stored, day, snapshot.source)
            return self._share_gap(
                market, day, snapshot.source, expected
            ) is None and self._values(market) == self._values(current, market)
        except (OSError, ValueError, pl.exceptions.PolarsError):
            return False
