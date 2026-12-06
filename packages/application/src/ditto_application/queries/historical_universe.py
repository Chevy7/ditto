"""Qualified historical universe reads shared by research and selection."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
from typing import Literal
from zoneinfo import ZoneInfo

import orjson
import polars as pl
from ditto_data.catalog.snapshot_reader import SnapshotContents, SnapshotReadService
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead
from ditto_data.services.historical_universe import (
    MASTER_FIELDS,
    MEMBERSHIP_FIELDS,
    STATUS_FIELDS,
    project_basic_master_intervals,
    project_daily_status_intervals,
    project_historical_universe,
    visible_history,
)

from ditto_application.canonical_market import CanonicalMarket
from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import (
    PublishedHistoryScope,
    publication_dataset_sources,
)
from ditto_application.published_membership import member_at, membership_timeline
from ditto_application.queries.snapshot_readiness import (
    FieldRequirement,
    SnapshotReadinessQuery,
    SnapshotReadinessRequest,
)

CANONICAL_MEMBERSHIP_PREFIX = "canonical:"
_SHANGHAI = ZoneInfo("Asia/Shanghai")

type _HistorySlot = tuple[str, str, tuple[str, ...], tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class HistoricalUniverseSources:
    """
    Explicit retained source chains; mutable metadata is never a fallback.

    Each chain is pinned up front; a resolution picks, per dataset, the latest
    member already observed locally by that point's knowledge cutoff, so a
    multi-day build replays exactly what the local catalog could see each day.
    """

    universe_id: str
    asset_kind: Literal["stock", "etf"]
    master_snapshot_ids: tuple[str, ...]
    status_snapshot_ids: tuple[str, ...]
    membership_snapshot_ids: tuple[str, ...] = ()
    index_id: str | None = None
    registry_member_ids: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        """Reject incomplete source and relation bindings."""
        if not self.universe_id or self.asset_kind not in {"stock", "etf"}:
            raise AppQueryError("HISTORY_SCOPE_INVALID")
        chains = (
            self.master_snapshot_ids,
            self.status_snapshot_ids,
            self.membership_snapshot_ids,
        )
        if not self.master_snapshot_ids or not self.status_snapshot_ids:
            raise AppQueryError("HISTORY_SNAPSHOT_MISSING")
        if any(not item.strip() for chain in chains for item in chain):
            raise AppQueryError("HISTORY_SNAPSHOT_MISSING")
        if self.asset_kind == "stock":
            if bool(self.membership_snapshot_ids) != (self.index_id is not None):
                raise AppQueryError("MEMBERSHIP_SCOPE_MISSING")
        elif self.membership_snapshot_ids:
            raise AppQueryError("ETF_INDEX_MEMBERSHIP_UNSUPPORTED")
        if self.index_id is not None and not self.index_id.strip():
            raise AppQueryError("MEMBERSHIP_SCOPE_MISSING")
        if self.registry_member_ids is not None and (
            self.asset_kind != "stock"
            or self.index_id is not None
            or not self.registry_member_ids
        ):
            raise AppQueryError("MEMBERSHIP_SCOPE_MISSING")

    @property
    def snapshot_ids(self) -> tuple[str, ...]:
        """All immutable identities entering the projection."""
        return tuple(
            sorted(
                {
                    *self.master_snapshot_ids,
                    *self.status_snapshot_ids,
                    *self.membership_snapshot_ids,
                }
            )
        )

    def slots(self) -> tuple[_HistorySlot, ...]:
        """Describe the exact input chain and projected fields for each role."""
        master_fields = (
            (*MASTER_FIELDS, "tracking_index")
            if self.asset_kind == "etf"
            else MASTER_FIELDS
        )
        roles: tuple[_HistorySlot, ...] = (
            (
                "master",
                f"{self.asset_kind}_basic",
                master_fields,
                self.master_snapshot_ids,
            ),
            (
                "status",
                "stock_status" if self.asset_kind == "stock" else "etf_daily",
                STATUS_FIELDS,
                self.status_snapshot_ids,
            ),
        )
        if self.membership_snapshot_ids:
            roles += (
                (
                    "membership",
                    "index_weight",
                    MEMBERSHIP_FIELDS,
                    self.membership_snapshot_ids,
                ),
            )
        return roles

    @property
    def publication_scope(self) -> str:
        """Share one publication across requests with the same source chains."""
        inputs = [
            self.index_id,
            [(dataset, sorted(set(ids))) for _, dataset, _, ids in self.slots()],
        ]
        return f"historical-universe-{sha256(orjson.dumps(inputs)).hexdigest()}"


@dataclass(frozen=True, slots=True)
class HistoricalUniverseResult:
    """Observation roster plus independently derived investment eligibility."""

    frame: pl.DataFrame
    evidence: dict[str, object]
    source_snapshot_ids: tuple[str, ...] = ()

    @property
    def snapshot_id(self) -> str:
        """Bind actual roster, exclusions, cutoffs and qualification identities."""
        payload = {"evidence": self.evidence, "rows": self.frame.to_dicts()}
        digest = sha256(orjson.dumps(payload, option=orjson.OPT_SORT_KEYS)).hexdigest()
        return f"universe:sha256:{digest}"


def _restrict_registry_members(
    frame: pl.DataFrame, member_ids: tuple[int, ...] | None
) -> pl.DataFrame:
    if member_ids is None:
        return frame
    selected = frame.filter(pl.col("instrument_id").is_in(member_ids))
    if selected.height != len(member_ids):
        raise AppQueryError(
            "fixed master evidence does not cover the observed registry members",
            details={"reason": "ASSEMBLY_MEMBERSHIP_EVIDENCE_MISSING"},
        )
    return selected


@dataclass(frozen=True, slots=True)
class PinnedHistoricalUniverse:
    """Pinned evidence loaded once; each resolve projects one exact time point."""

    sources: HistoricalUniverseSources
    readiness: SnapshotReadinessQuery
    master: tuple[SnapshotContents, ...]
    status: tuple[SnapshotContents, ...]
    membership: tuple[SnapshotContents, ...] = ()
    ticker_resolver: Callable[..., dict[str, int]] | None = None
    publication_version_id: str | None = None
    unmapped_tickers: dict[str, tuple[str, ...]] | None = None

    def resolve(
        self,
        *,
        as_of: date,
        knowledge_cutoff: datetime,
        publication_cutoff: datetime,
    ) -> HistoricalUniverseResult:
        """Return an auditable scope or refuse unproven historical evidence."""
        if (
            knowledge_cutoff.utcoffset() is None
            or publication_cutoff.utcoffset() is None
            or publication_cutoff > knowledge_cutoff
        ):
            raise AppQueryError("HISTORY_CUTOFF_INVALID")
        chains = {
            "master": self.master,
            "status": self.status,
            "membership": self.membership,
        }
        frames: dict[str, pl.DataFrame] = {}
        reports: list[dict[str, object]] = []
        scope_ids: tuple[int, ...] = ()
        try:
            for slot, dataset_id, fields, _ids in self.sources.slots():
                chain = chains[slot]
                contents = self._select_observation(
                    slot, chain, as_of, knowledge_cutoff, publication_cutoff
                )
                if contents is None:
                    frames[slot] = chain[0].frame.select(fields).head(0)
                    continue
                frame = self._project_slot(slot, contents, knowledge_cutoff)
                if not scope_ids:
                    ids = visible_history(
                        frame,
                        fields=fields,
                        as_of=as_of,
                        knowledge_cutoff=knowledge_cutoff,
                        publication_cutoff=publication_cutoff,
                    )["instrument_id"]
                    if ids.dtype != pl.Int64 or ids.null_count():
                        raise AppQueryError("HISTORY_INSTRUMENT_INVALID")
                    scope_ids = tuple(sorted(set(ids.to_list())))
                    if not scope_ids:
                        raise AppQueryError("HISTORY_SCOPE_EMPTY")
                # Coverage self-attests against the snapshot's own request
                # interval: daily datasets only cover their trade date, and
                # cross-date honesty is carried by the projected row filter
                # (missing status rows surface as TRADING_STATUS_MISSING).
                report = self.readiness.assess(
                    SnapshotReadinessRequest(
                        fields=tuple(
                            FieldRequirement(
                                dataset_id, field, contents.snapshot.snapshot_id
                            )
                            for field in fields
                        ),
                        required_from=date.fromisoformat(
                            contents.snapshot.request_start
                        ),
                        required_to=date.fromisoformat(contents.snapshot.request_end),
                    )
                )
                if not report.ready:
                    reasons = "; ".join(
                        f"{item.dataset_id}.{item.field}: "
                        + ", ".join(item.reason_codes)
                        for item in report.fields
                        if item.reason_codes
                    )
                    raise AppQueryError(
                        f"HISTORY_DATA_INCOMPLETE: {reasons}", report=report
                    )
                reports.append(
                    {
                        "snapshot_id": contents.snapshot.snapshot_id,
                        "rule_version": report.rule_version,
                    }
                )
                frames[slot] = frame.select(fields)
            frame = project_historical_universe(
                frames["master"],
                frames["status"],
                as_of=as_of,
                knowledge_cutoff=knowledge_cutoff,
                publication_cutoff=publication_cutoff,
                membership=frames.get("membership"),
                index_id=self.sources.index_id,
            )
            frame = _restrict_registry_members(frame, self.sources.registry_member_ids)
        except ValueError as error:
            raise AppQueryError(str(error)) from error
        # Evidence is persisted as JSON (spine manifests): normalize tuple chains
        # to lists so the round-tripped manifest still compares equal.
        source_bindings = {
            key: value
            for key, value in asdict(self.sources).items()
            if key != "registry_member_ids" or value is not None
        }
        sources_evidence = orjson.loads(orjson.dumps(source_bindings))
        publication_evidence = (
            {
                "data_version_id": self.publication_version_id,
                "unmapped_tickers": {
                    str(item["snapshot_id"]): list(codes)
                    for item in reports
                    if (
                        codes := (self.unmapped_tickers or {}).get(
                            str(item["snapshot_id"])
                        )
                    )
                },
            }
            if self.publication_version_id is not None
            else {}
        )
        return HistoricalUniverseResult(
            frame,
            {
                **publication_evidence,
                "sources": sources_evidence,
                "as_of": as_of.isoformat(),
                "knowledge_cutoff": knowledge_cutoff.isoformat(),
                "publication_cutoff": publication_cutoff.isoformat(),
                "rule_version": (
                    "historical-universe-v2"
                    if self.publication_version_id is not None
                    else "historical-universe-v1"
                ),
                "readiness": reports,
                "observation_count": frame.height,
                "investable_count": frame.filter(pl.col("investable")).height,
            },
            tuple(str(item["snapshot_id"]) for item in reports),
        )

    def _select_observation(
        self,
        slot: str,
        chain: tuple[SnapshotContents, ...],
        as_of: date,
        knowledge_cutoff: datetime,
        publication_cutoff: datetime,
    ) -> SnapshotContents | None:
        if self.publication_version_id is None:
            return self._observed_by(chain, knowledge_cutoff)
        cutoff = min(knowledge_cutoff, publication_cutoff)
        available = tuple(
            item
            for item in chain
            if item.observed_at is not None and item.observed_at <= cutoff
        )
        if slot == "status":
            day = as_of.isoformat()
            covering = tuple(
                item
                for item in available
                if item.snapshot.request_start <= day <= item.snapshot.request_end
            )
            return self._observed_by(covering, cutoff) if covering else None
        if slot == "membership":
            available = tuple(
                item
                for item in available
                if item.frame.filter(
                    pl.col("effective_from") <= as_of,
                    pl.col("effective_to").is_null() | (pl.col("effective_to") > as_of),
                    pl.col("available_at") <= knowledge_cutoff.astimezone(UTC),
                    pl.col("publication_at") <= publication_cutoff.astimezone(UTC),
                ).height
            )
        return self._observed_by(available, cutoff)

    def _project_slot(
        self,
        slot: str,
        contents: SnapshotContents,
        knowledge_cutoff: datetime,
    ) -> pl.DataFrame:
        """
        Project raw provider frames into the PIT interval shape per slot.

        Real stock_basic/stock_status payloads carry the provider's native
        daily shapes; the projection is an honest same-observation mapping
        (no retroactive facts). Frames already carrying PIT intervals pass
        through unchanged, so golden fixtures keep their exact semantics.
        """
        # Golden PIT frames pass through; only source_ticker-keyed raw
        # payloads take the projection path.
        if "source_ticker" not in contents.frame.columns:
            return contents.frame
        resolver = self._resolver(contents)
        if resolver is None:
            return contents.frame
        observed_at = contents.observed_at or contents.snapshot.created_at
        if slot == "master":
            return project_basic_master_intervals(
                contents.frame,
                observed_at=observed_at,
                resolve_instrument=resolver,
            )
        if slot == "status":
            return project_daily_status_intervals(
                contents.frame,
                observed_at=observed_at,
                resolve_instrument=resolver,
            )
        return contents.frame

    def _resolver(
        self, contents: SnapshotContents
    ) -> Callable[[list[str], str], dict[str, int]] | None:
        if self.ticker_resolver is None:
            return None
        source = contents.snapshot.source
        ticker_resolver = self.ticker_resolver

        def resolve(tickers: list[str], asof: str) -> dict[str, int]:
            return ticker_resolver(tickers, source=source, asof=asof)

        return resolve

    @staticmethod
    def _observed_by(
        chain: tuple[SnapshotContents, ...], knowledge_cutoff: datetime
    ) -> SnapshotContents:
        """Pick the latest member already observed locally by the cutoff."""
        observed = [
            (contents.observed_at, contents.snapshot.snapshot_id, contents)
            for contents in chain
            if contents.observed_at is not None
            and contents.observed_at <= knowledge_cutoff
        ]
        if not observed:
            raise AppQueryError("HISTORY_NOT_OBSERVED")
        return max(observed, key=lambda item: (item[0], item[1]))[2]


def _validate_contents(
    contents: SnapshotContents,
    dataset_id: str,
    fields: tuple[str, ...],
) -> None:
    if contents.snapshot.dataset_id != dataset_id:
        raise AppQueryError("HISTORY_SNAPSHOT_CONFLICT")
    if contents.snapshot.schema_fingerprint is None:
        raise AppQueryError("HISTORY_SCHEMA_EVIDENCE_MISSING")
    # Raw provider shapes (source_ticker-keyed payloads) are validated after
    # their PIT projection at resolve time; golden PIT frames validate here.
    if "source_ticker" in contents.frame.columns:
        return
    if not set(fields).issubset(contents.frame.columns):
        raise AppQueryError("HISTORY_FIELDS_MISSING")


class HistoricalUniverseQuery:
    """Read exact completed artifacts, qualify fields, then project historical rows."""

    def __init__(
        self,
        reader: SnapshotReadService,
        readiness: SnapshotReadinessQuery,
        *,
        ticker_resolver: Callable[..., dict[str, int]] | None = None,
        canonical: CanonicalDataService | None = None,
    ) -> None:
        self._reader = reader
        self._readiness = readiness
        self._ticker_resolver = ticker_resolver
        self._canonical = canonical

    def resolve_published_stock(
        self,
        version_id: str,
        *,
        as_of: datetime,
        knowledge_cutoff: datetime,
        publication_cutoff: datetime,
    ) -> HistoricalUniverseResult:
        """Resolve the exact roster and status published alongside market prices."""
        if self._canonical is None:
            raise AppQueryError("HISTORY_PUBLICATION_MISSING")
        if (
            any(
                value.utcoffset() is None
                for value in (as_of, knowledge_cutoff, publication_cutoff)
            )
            or publication_cutoff > knowledge_cutoff
        ):
            raise AppQueryError("HISTORY_CUTOFF_INVALID")
        try:
            bound = self._canonical.bind(version_id, scope_key="csi_a_share")
            freeze = bound.manifest.inputs.source_cutoff.astimezone(UTC)
            if freeze > publication_cutoff:
                raise AppQueryError("HISTORY_PUBLICATION_NOT_VISIBLE")
            scope = PublishedHistoryScope.model_validate(bound.manifest.inputs.context)
            day = as_of.astimezone(_SHANGHAI).date()
            if not scope.start <= day <= scope.end:
                raise AppQueryError("HISTORY_PUBLICATION_COVERAGE_MISSING")
            members = (
                membership_timeline(scope)
                .filter(
                    member_at(pl.lit(min(as_of, publication_cutoff).astimezone(UTC)))
                )
                .select("instrument_id")
            )
            if members.is_empty():
                raise AppQueryError("HISTORY_SCOPE_EMPTY")
            identities = (
                pl.DataFrame(
                    scope.roster,
                    schema={
                        "instrument_id": pl.Int64,
                        "list_date": pl.String,
                        "delist_date": pl.String,
                    },
                )
                .join(members, on="instrument_id", how="semi")
                .with_columns(pl.col("list_date", "delist_date").cast(pl.Date))
                .with_columns(
                    pl.col("list_date").alias("effective_from"),
                    pl.lit(None, dtype=pl.Date).alias("effective_to"),
                    pl.lit(freeze).alias("publication_at"),
                    pl.lit(freeze).alias("available_at"),
                )
            )
            market = CanonicalMarket(
                self._canonical, bound, publication_cutoff, "stock"
            )
            status_sources = publication_dataset_sources(scope.sources).get(
                "stock_status", set()
            )
            status = _published_stock_status(market, day, status_sources).join(
                members, on="instrument_id", how="semi"
            )
            frame = project_historical_universe(
                identities,
                status,
                as_of=day,
                knowledge_cutoff=knowledge_cutoff,
                publication_cutoff=publication_cutoff,
            )
            self._canonical.assert_usable(bound.version_id)
        except (OSError, ValueError, pl.exceptions.PolarsError) as error:
            raise AppQueryError(str(error)) from error
        status_ids = tuple(sorted(set(status["source_snapshot_id"])))
        return HistoricalUniverseResult(
            frame,
            {
                "data_version_id": bound.version_id,
                "universe_id": bound.manifest.inputs.scope_key,
                "source_snapshot_ids": list(status_ids),
                "as_of": as_of.isoformat(),
                "knowledge_cutoff": knowledge_cutoff.isoformat(),
                "publication_cutoff": publication_cutoff.isoformat(),
                "rule_version": "published-stock-universe-v1",
                "observation_count": frame.height,
                "investable_count": frame.filter(pl.col("investable")).height,
            },
            status_ids,
        )

    def pin(
        self, sources: HistoricalUniverseSources, *, data_version_id: str | None = None
    ) -> PinnedHistoricalUniverse:
        """Load and structurally validate every pinned member exactly once."""
        if self._canonical is not None:
            return self._pin_standard(sources, data_version_id)
        if data_version_id is not None:
            raise AppQueryError("HISTORY_PUBLICATION_MISSING")
        chains: dict[str, tuple[SnapshotContents, ...]] = {}
        try:
            for slot, dataset_id, fields, snapshot_ids in sources.slots():
                members: list[SnapshotContents] = []
                for snapshot_id in snapshot_ids:
                    contents = self._reader.read(snapshot_id)
                    _validate_contents(contents, dataset_id, fields)
                    members.append(contents)
                chains[slot] = tuple(members)
        except ValueError as error:
            raise AppQueryError(str(error)) from error
        return PinnedHistoricalUniverse(
            sources=sources,
            readiness=self._readiness,
            master=chains["master"],
            status=chains["status"],
            membership=chains.get("membership", ()),
            ticker_resolver=self._ticker_resolver,
        )

    def _pin_standard(
        self, sources: HistoricalUniverseSources, version_id: str | None
    ) -> PinnedHistoricalUniverse:
        canonical = self._canonical
        if canonical is None:
            raise AppQueryError("HISTORY_PUBLICATION_MISSING")
        try:
            bound = canonical.bind(version_id, scope_key=sources.publication_scope)
            inputs = bound.manifest.inputs
            if inputs.source_observations != sources.snapshot_ids:
                raise AppQueryError("HISTORY_SNAPSHOT_CONFLICT")
            receipt_times = inputs.context.get("receipt_times")
            if not isinstance(receipt_times, dict) or set(receipt_times) != set(
                sources.snapshot_ids
            ):
                raise AppQueryError("HISTORY_TIME_EVIDENCE_MISSING")
            raw_unmapped = inputs.context.get("unmapped_tickers", {})
            unmapped = (
                {
                    sid: tuple(str(code) for code in codes)
                    for sid, codes in raw_unmapped.items()
                    if isinstance(codes, list)
                }
                if isinstance(raw_unmapped, dict)
                else {}
            )
            chains: dict[str, tuple[SnapshotContents, ...]] = {}
            for slot, dataset, fields, ids in sources.slots():
                catalog = {
                    snapshot.snapshot_id: snapshot
                    for snapshot in self._reader.list_snapshots(dataset_id=dataset)
                    if snapshot.snapshot_id in ids
                }
                frame = (
                    canonical.read(bound, slot)
                    if slot in bound.manifest.datasets
                    else empty_published_history(fields)
                )
                groups = frame.partition_by("source_snapshot_id", as_dict=True)
                if set(groups) - {(sid,) for sid in ids}:
                    raise AppQueryError("HISTORY_SNAPSHOT_CONFLICT")
                observations: list[SnapshotContents] = []
                for sid in dict.fromkeys(ids):
                    if sid not in catalog:
                        raise AppQueryError("HISTORY_SNAPSHOT_MISSING")
                    stamp = datetime.fromisoformat(str(receipt_times[sid]))
                    if stamp.utcoffset() is None or stamp > inputs.source_cutoff:
                        raise AppQueryError("HISTORY_TIME_EVIDENCE_MISSING")
                    contents = SnapshotContents(
                        catalog[sid], None, stamp, groups.get((sid,), frame.head(0))
                    )
                    _validate_contents(contents, dataset, fields)
                    observations.append(contents)
                chains[slot] = tuple(observations)
            canonical.assert_usable(bound.version_id)
        except (ValueError, OSError, pl.exceptions.PolarsError) as error:
            raise AppQueryError(str(error)) from error
        return PinnedHistoricalUniverse(
            sources=sources,
            readiness=self._readiness,
            master=chains["master"],
            status=chains["status"],
            membership=chains.get("membership", ()),
            publication_version_id=bound.version_id,
            unmapped_tickers=unmapped,
        )

    def resolve(
        self,
        sources: HistoricalUniverseSources,
        *,
        as_of: date,
        knowledge_cutoff: datetime,
        publication_cutoff: datetime,
    ) -> HistoricalUniverseResult:
        """Return an auditable scope or refuse unproven historical evidence."""
        return self.pin(sources).resolve(
            as_of=as_of,
            knowledge_cutoff=knowledge_cutoff,
            publication_cutoff=publication_cutoff,
        )


def _published_stock_status(
    market: CanonicalMarket, day: date, status_sources: set[str]
) -> pl.DataFrame:
    """Keep attributable daily observations and leave uncovered identities unknown."""
    dataset = market.publication.manifest.datasets.get("stock_status")
    schema = {
        "source_snapshot_id": pl.String,
        "instrument_id": pl.Int64,
        "trade_date": pl.Date,
        "is_suspended": pl.Boolean,
    }
    status = (
        market.read(
            "stock_status", CanonicalRead(start=day, end=day, columns=tuple(schema))
        )
        if dataset is not None and dataset.files_for_window(day, day)
        else pl.DataFrame(schema=schema)
    )
    declared = set(market.publication.manifest.inputs.source_observations)
    observations = {
        key: received.astimezone(UTC)
        for key, received in market.source_observations().items()
        if key in status_sources and key in declared
    }
    return (
        status.with_columns(
            pl.col("trade_date").alias("effective_from"),
            (pl.col("trade_date") + pl.duration(days=1)).alias("effective_to"),
            pl.col("source_snapshot_id")
            .replace_strict(
                observations, default=None, return_dtype=pl.Datetime(time_zone="UTC")
            )
            .alias("publication_at"),
        )
        .filter(pl.col("publication_at") <= market.cutoff)
        .with_columns(pl.col("publication_at").alias("available_at"))
    )


def empty_published_history(fields: tuple[str, ...]) -> pl.DataFrame:
    """Preserve the normalized schema for a completed empty observation."""
    schema = {
        "source_snapshot_id": pl.String,
        "instrument_id": pl.Int64,
        "effective_from": pl.Date,
        "effective_to": pl.Date,
        "publication_at": pl.Datetime(time_zone="UTC"),
        "available_at": pl.Datetime(time_zone="UTC"),
        "list_date": pl.Date,
        "delist_date": pl.Date,
        "is_suspended": pl.Boolean,
        "index_id": pl.String,
        "tracking_index": pl.String,
    }
    return pl.DataFrame(
        schema={name: schema[name] for name in (*fields, "source_snapshot_id")}
    )
