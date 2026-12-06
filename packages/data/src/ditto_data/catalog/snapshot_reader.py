"""Exact immutable snapshot reads; never fall back to the mutable canonical asset."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

import polars as pl

from ditto_data.catalog.provider_payload import (
    FilesystemProviderPayloadStore,
    ProviderPayloadArtifact,
    ProviderPayloadReader,
)
from ditto_data.catalog.snapshot_completion import (
    retained_completion_times,
    snapshot_completed,
)
from ditto_data.catalog.source_observation import SourceObservationArchive
from ditto_data.catalog.source_snapshot import (
    ProviderSnapshot,
    ProviderSnapshotReader,
    SourceObservationLinkReader,
)
from ditto_data.ingestion.partition_state import PartitionLifecycleReader

__all__ = [
    "SnapshotContents",
    "SnapshotInstrumentUnavailable",
    "SnapshotReadService",
    "SourceTickerResolver",
]


class SnapshotInstrumentUnavailable(ValueError):
    """The instrument had no visible identity in the ticker-keyed observation."""


class SourceTickerResolver(Protocol):
    """
    Resolve durable instrument identities to one provider's source tickers.

    Retained provider payloads keep the provider's native identity grain
    (``source_ticker``); qualified replay scopes are expressed in resolved
    instrument identities. The caller supplies this port so the catalog reader
    stays free of metadata-store dependencies. Resolution is per qualified
    date under the replay request's knowledge cutoff, so identity changes and
    later-recorded mappings stay PIT-correct.
    """

    def __call__(
        self,
        instrument_ids: Sequence[int],
        *,
        source: str,
        asofs: Sequence[date],
        cutoff: datetime,
    ) -> Mapping[str, Mapping[int, str]]:
        """Return per-ISO-date mappings of instrument identity to source ticker."""
        ...


@dataclass(frozen=True, slots=True)
class SnapshotContents:
    """Pinned raw evidence for audit; qualification is a separate application check."""

    snapshot: ProviderSnapshot
    previous_snapshot_id: str | None
    observed_at: datetime | None
    frame: pl.DataFrame


class SnapshotReadService:
    """Read retained content only after its own ingestion completed."""

    def __init__(
        self,
        snapshots: ProviderSnapshotReader,
        payloads: ProviderPayloadReader,
        lifecycle: PartitionLifecycleReader,
        *,
        source_archive: SourceObservationArchive | None = None,
    ) -> None:
        self._snapshots = snapshots
        self._payloads = payloads
        self._lifecycle = lifecycle
        self._source_archive = source_archive

    def linked_source_pages(
        self, snapshot_id: str, *, cutoff: datetime
    ) -> Iterator[tuple[dict[str, object], dict[str, object]]]:
        """Read hash-verified acquisitions linked by the requested cutoff."""
        archive = self._source_archive
        if archive is None or not isinstance(
            self._snapshots, SourceObservationLinkReader
        ):
            return
        for identity in self._snapshots.get_raw_observation_ids(
            snapshot_id, observed_before=cutoff
        ):
            try:
                record, body = archive.read(identity)
                if datetime.fromisoformat(str(record["acquired_at"])) <= cutoff:
                    yield record, body
            except (OSError, ValueError):
                continue

    def list_snapshots(
        self, *, dataset_id: str | None = None, source: str | None = None
    ) -> tuple[ProviderSnapshot, ...]:
        """Inventory retained identities without reading mutable canonical tables."""
        return self._snapshots.list_snapshots(dataset_id=dataset_id, source=source)

    def completed_ids(
        self, snapshots: Sequence[ProviderSnapshot], cutoff: datetime
    ) -> frozenset[str]:
        """Identify completed windows at the cutoff without replaying payloads."""
        return frozenset(self.completion_times(snapshots, cutoff))

    def completion_times(
        self, snapshots: Sequence[ProviderSnapshot], cutoff: datetime
    ) -> dict[str, datetime]:
        """Return the exact completion times used for as-of availability."""
        return retained_completion_times(snapshots, self._lifecycle, cutoff)

    def etf_delistings(
        self, source: str, *, cutoff: datetime
    ) -> tuple[pl.DataFrame, tuple[ProviderSnapshot, ...]]:
        """Recover each exact retired listing's most recent confirmed exit date."""
        candidates = tuple(
            item
            for item in self.list_snapshots(dataset_id="etf_basic", source=source)
            if item.created_at <= cutoff
            and '"delist_date"' in (item.schema_fingerprint or "")
        )
        complete = self.completed_ids(candidates, cutoff)
        keys = ["source_ticker", "list_date"]
        remaining: pl.DataFrame | None = None
        frames: list[pl.DataFrame] = []
        sources: list[ProviderSnapshot] = []
        for snapshot in sorted(
            (item for item in candidates if item.snapshot_id in complete),
            key=lambda item: (item.created_at, item.snapshot_id),
            reverse=True,
        ):
            closed = self.read(
                snapshot.snapshot_id, completed_before=cutoff
            ).frame.filter(pl.col("list_status") == "D")
            if remaining is None:
                remaining = closed.select(keys).drop_nulls().unique()
                sources.append(snapshot)
            resolved = (
                closed.select(*keys, "delist_date")
                .drop_nulls()
                .unique()
                .unique(subset=keys, keep="none")
                .join(remaining, on=keys, how="semi")
            )
            if not resolved.is_empty():
                frames.append(resolved)
                if sources[-1].snapshot_id != snapshot.snapshot_id:
                    sources.append(snapshot)
                remaining = remaining.join(resolved.select(keys), on=keys, how="anti")
            if remaining.is_empty():
                break
        return (pl.concat(frames) if frames else pl.DataFrame()), tuple(sources)

    def read(
        self,
        snapshot_id: str,
        *,
        completed_before: datetime | None = None,
        row_filter: pl.Expr | None = None,
    ) -> SnapshotContents:
        """Verify the exact content identity and completion before reading bytes."""
        snapshot = self._snapshots.get_snapshot(snapshot_id)
        if snapshot is None or snapshot.snapshot_id != snapshot.expected_snapshot_id():
            raise ValueError("provider snapshot is missing or has invalid identity")
        if completed_before is not None and (
            completed_before.tzinfo is None or snapshot.created_at > completed_before
        ):
            raise ValueError("snapshot was not retained at the freeze cutoff")
        if not snapshot_completed(
            snapshot,
            self._lifecycle,
            completed_before=completed_before,
            snapshot_reader=self._snapshots,
        ):
            raise ValueError("provider snapshot has no COMPLETE checkpoint")
        if not snapshot.payload_retained or snapshot.payload_uri is None:
            raise ValueError("provider snapshot has no retained payload")
        # Sharing one artifact across schema versions is legitimate when the
        # physical bytes are the schema; the payload read pins them via the
        # persisted schema fingerprint, so exactness is proven there.
        artifact = ProviderPayloadArtifact(
            dataset_id=snapshot.dataset_id,
            source=snapshot.source,
            checksum=snapshot.checksum,
            row_count=snapshot.row_count,
            uri=snapshot.payload_uri,
            schema_fingerprint=snapshot.schema_fingerprint,
        )
        if row_filter is not None and isinstance(
            self._payloads, FilesystemProviderPayloadStore
        ):
            frame = self._payloads.read_filtered_payload(artifact, row_filter)
        else:
            frame = self._payloads.read_payload(artifact)
            if row_filter is not None:
                frame = frame.filter(row_filter)
        return SnapshotContents(
            snapshot,
            self._snapshots.get_predecessor(snapshot_id),
            self._snapshots.get_observed_at(snapshot_id),
            frame,
        )

    def read_fields(
        self,
        snapshot_id: str,
        columns: tuple[str, ...],
        *,
        instrument_ids: tuple[int, ...],
        date_range: tuple[date, date],
        knowledge_cutoff: datetime | None = None,
        ticker_resolver: SourceTickerResolver | None = None,
    ) -> pl.DataFrame:
        """
        Project only the caller-qualified instrument, interval and field scope.

        Payloads keyed by resolved ``instrument_id`` filter directly. Payloads
        kept at the provider's native ``source_ticker`` grain filter through
        the supplied resolver, which must resolve every requested instrument
        on at least one qualified date under the request's knowledge cutoff;
        without a resolver the read fails closed because the qualified scope
        cannot be expressed.
        """
        contents = self.read(snapshot_id, completed_before=knowledge_cutoff)
        if contents.snapshot.research_withdrawn:
            raise ValueError("snapshot research qualification was withdrawn")
        frame = contents.frame
        if contents.snapshot.dataset_id == "fund_share":
            if (
                knowledge_cutoff is None
                or frame.schema.get("knowledge_date") != pl.Date
            ):
                raise ValueError(
                    "fund share replay requires a cutoff and dated observations"
                )
            local_day = knowledge_cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date()
            frame = frame.filter(pl.col("knowledge_date") <= local_day)
        if not {"trade_date", *columns}.issubset(frame.columns):
            raise ValueError(
                "snapshot replay requires retained instrument/date/field columns"
            )
        if "instrument_id" in frame.columns:
            identity = pl.col("instrument_id").is_in(instrument_ids)
            selected = tuple(dict.fromkeys(("instrument_id", "trade_date", *columns)))
            return frame.filter(
                identity & pl.col("trade_date").is_between(*date_range)
            ).select(selected)
        if ticker_resolver is None or "source_ticker" not in frame.columns:
            raise ValueError(
                "snapshot replay requires retained instrument/date/field columns"
            )
        selected = tuple(dict.fromkeys(("source_ticker", "trade_date", *columns)))
        if knowledge_cutoff is None:
            raise ValueError("ticker-keyed snapshot replay requires a knowledge cutoff")
        in_range = frame.filter(pl.col("trade_date").is_between(*date_range))
        asofs = sorted(
            value.date() if isinstance(value, datetime) else value
            for value in in_range["trade_date"].unique().to_list()
        )
        resolved_by_date = ticker_resolver(
            instrument_ids,
            source=contents.snapshot.source,
            asofs=asofs,
            cutoff=knowledge_cutoff,
        )
        resolved_anywhere = {
            instrument_id
            for per_date in resolved_by_date.values()
            for instrument_id in per_date
        }
        unresolved = [
            instrument_id
            for instrument_id in instrument_ids
            if instrument_id not in resolved_anywhere
        ]
        if unresolved:
            rendered = ", ".join(str(item) for item in unresolved)
            raise SnapshotInstrumentUnavailable(
                "snapshot replay cannot resolve instrument identities: " + rendered
            )
        pairs = pl.DataFrame(
            {
                "trade_date": [
                    asof
                    for asof in asofs
                    for _ in resolved_by_date.get(asof.isoformat(), {})
                ],
                "source_ticker": [
                    ticker
                    for asof in asofs
                    for ticker in resolved_by_date.get(asof.isoformat(), {}).values()
                ],
            },
            schema={"trade_date": pl.Date, "source_ticker": pl.String},
        ).cast({"trade_date": in_range.schema["trade_date"]})
        return in_range.join(pairs, on=["trade_date", "source_ticker"], how="semi")[
            list(selected)
        ]
