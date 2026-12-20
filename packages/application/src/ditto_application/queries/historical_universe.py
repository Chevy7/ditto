"""Qualified historical universe reads over Tier 1 Lake + Tier 2 Control Store."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime
from hashlib import sha256
from typing import Literal

import orjson
import polars as pl
from ditto_data.services.historical_universe import (
    project_historical_universe_from_lake,
)
from ditto_data.services.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_kernel.query_clock import QueryClock
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

from ditto_application.exceptions import AppQueryError

__all__ = [
    "CANONICAL_MEMBERSHIP_PREFIX",
    "HistoricalUniverseQuery",
    "HistoricalUniverseResult",
    "HistoricalUniverseSources",
    "PinnedHistoricalUniverse",
    "empty_published_history",
]

CANONICAL_MEMBERSHIP_PREFIX = "canonical:"


@dataclass(frozen=True, slots=True)
class HistoricalUniverseSources:
    """Universe scope specification for Lake v2 historical projection."""

    universe_id: str
    asset_kind: Literal["stock", "etf"]
    master_snapshot_ids: tuple[str, ...] = ()
    status_snapshot_ids: tuple[str, ...] = ()
    membership_snapshot_ids: tuple[str, ...] = ()
    index_id: str | None = None
    registry_member_ids: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        """Reject incomplete scope and relation bindings."""
        if not self.universe_id or self.asset_kind not in {"stock", "etf"}:
            raise AppQueryError("HISTORY_SCOPE_INVALID")
        chains = (
            self.master_snapshot_ids,
            self.status_snapshot_ids,
            self.membership_snapshot_ids,
        )
        if any(not item.strip() for chain in chains for item in chain):
            raise AppQueryError("HISTORY_SNAPSHOT_MISSING")
        if self.asset_kind == "etf" and self.membership_snapshot_ids:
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
        """All explicit source identifiers attached to the scope."""
        return tuple(
            sorted(
                {
                    *self.master_snapshot_ids,
                    *self.status_snapshot_ids,
                    *self.membership_snapshot_ids,
                }
            )
        )

    @property
    def publication_scope(self) -> str:
        """Deterministic scope key for one historical universe definition."""
        inputs = [
            self.universe_id,
            self.asset_kind,
            self.index_id,
            list(self.snapshot_ids),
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
        """Bind actual roster, exclusions, clock, and qualification identities."""
        payload = {"evidence": self.evidence, "rows": self.frame.to_dicts()}
        digest = sha256(orjson.dumps(payload, option=orjson.OPT_SORT_KEYS)).hexdigest()
        return f"universe:sha256:{digest}"


def _restrict_registry_members(
    frame: pl.DataFrame, member_ids: tuple[int, ...] | None
) -> pl.DataFrame:
    if member_ids is None:
        return frame
    valid_ids = [
        int(item)
        for item in member_ids
        if not isinstance(item, bool) and is_sqlite_int64(int(item))
    ]
    selected = (
        frame.filter(pl.col("instrument_id").is_in(valid_ids))
        if valid_ids
        else frame.head(0)
    )
    if selected.height != len(member_ids):
        raise AppQueryError(
            "fixed master evidence does not cover the observed registry members",
            details={"reason": "ASSEMBLY_MEMBERSHIP_EVIDENCE_MISSING"},
        )
    return selected


def _resolve_clock(
    *,
    as_of: date | datetime | None,
    knowledge_cutoff: datetime | None,
    publication_cutoff: datetime | None,
    clock: QueryClock | None,
) -> QueryClock:
    if clock is not None:
        return clock
    if knowledge_cutoff is None or publication_cutoff is None:
        raise AppQueryError("HISTORY_CUTOFF_INVALID")
    if (
        knowledge_cutoff.utcoffset() is None
        or publication_cutoff.utcoffset() is None
        or publication_cutoff > knowledge_cutoff
    ):
        raise AppQueryError("HISTORY_CUTOFF_INVALID")
    cutoff_clock = clock_from_cutoff(publication_cutoff)
    if as_of is None:
        return cutoff_clock
    if isinstance(as_of, datetime):
        if as_of.utcoffset() is None:
            raise AppQueryError("HISTORY_CUTOFF_INVALID")
        as_of_clock = clock_from_cutoff(as_of)
        return min(as_of_clock, cutoff_clock)
    if cutoff_clock.as_of_date <= as_of:
        return cutoff_clock
    return QueryClock.post_close(as_of)


@dataclass(frozen=True, slots=True)
class PinnedHistoricalUniverse:
    """Pinned Lake v2 universe handle; each resolve projects one exact QueryClock."""

    sources: HistoricalUniverseSources
    lake_market: LakeMarketReader
    publication_version_id: str | None = None

    def resolve(
        self,
        *,
        as_of: date | None = None,
        knowledge_cutoff: datetime | None = None,
        publication_cutoff: datetime | None = None,
        clock: QueryClock | None = None,
    ) -> HistoricalUniverseResult:
        """Project the investable universe at an explicit ``QueryClock``."""
        effective_clock = _resolve_clock(
            as_of=as_of,
            knowledge_cutoff=knowledge_cutoff,
            publication_cutoff=publication_cutoff,
            clock=clock,
        )
        dataset_key = (
            "etf_bars_nav_daily"
            if self.sources.asset_kind == "etf"
            else "eq_bars_daily"
        )
        wm = self.lake_market.catalog_store.get_watermark(dataset_key)
        if wm is not None and wm.status == "failed":
            raise AppQueryError(
                f"HISTORY_DATASET_FAILED: {dataset_key} watermark is in failed status"
            )
        version_id = self.publication_version_id or self.lake_market.version_id(
            dataset_key
        )
        try:
            frame = project_historical_universe_from_lake(
                lake_query=self.lake_market.lake_query,
                reference_store=self.lake_market.reference_store,
                clock=effective_clock,
                asset_class=self.sources.asset_kind,
                index_id=self.sources.index_id,
            )
            frame = _restrict_registry_members(frame, self.sources.registry_member_ids)
        except (ValueError, LookupError, OSError, pl.exceptions.PolarsError) as error:
            raise AppQueryError(str(error)) from error

        source_bindings = {
            key: value
            for key, value in asdict(self.sources).items()
            if key != "registry_member_ids" or value is not None
        }
        sources_evidence = orjson.loads(orjson.dumps(source_bindings))
        snapshot_ids = (version_id,)
        evidence: dict[str, object] = {
            "data_version_id": version_id,
            "sources": sources_evidence,
            "as_of": (as_of or effective_clock.as_of_date).isoformat(),
            "query_clock": {
                "as_of_date": effective_clock.as_of_date.isoformat(),
                "phase": effective_clock.phase,
            },
            "knowledge_cutoff": (
                knowledge_cutoff.isoformat() if knowledge_cutoff is not None else None
            ),
            "publication_cutoff": (
                publication_cutoff.isoformat()
                if publication_cutoff is not None
                else None
            ),
            "rule_version": "historical-universe-lake-v2",
            "observation_count": frame.height,
            "investable_count": frame.filter(pl.col("investable")).height,
        }
        return HistoricalUniverseResult(
            frame=frame,
            evidence=evidence,
            source_snapshot_ids=snapshot_ids,
        )


class HistoricalUniverseQuery:
    """Project historical investable universes from Tier 1 Lake + Tier 2 Store."""

    def __init__(self, lake_market: LakeMarketReader) -> None:
        self._lake_market = lake_market

    def resolve_at_clock(
        self,
        *,
        clock: QueryClock,
        asset_class: Literal["stock", "etf"] = "stock",
        universe_id: str = "csi_a_share",
        index_id: str | None = None,
        registry_member_ids: tuple[int, ...] | None = None,
    ) -> HistoricalUniverseResult:
        """Direct QueryClock historical universe projection."""
        sources = HistoricalUniverseSources(
            universe_id=universe_id,
            asset_kind=asset_class,
            index_id=index_id,
            registry_member_ids=registry_member_ids,
        )
        return self.pin(sources).resolve(clock=clock)

    def resolve_published_stock(
        self,
        version_id: str | None = None,
        *,
        as_of: datetime | date,
        knowledge_cutoff: datetime | None = None,
        publication_cutoff: datetime | None = None,
        clock: QueryClock | None = None,
    ) -> HistoricalUniverseResult:
        """Resolve the PIT stock roster and suspension status at ``clock`` / cutoffs."""
        effective_clock = _resolve_clock(
            as_of=as_of,
            knowledge_cutoff=knowledge_cutoff,
            publication_cutoff=publication_cutoff,
            clock=clock,
        )
        resolved_version = version_id or self._lake_market.version_id("eq_bars_daily")
        try:
            frame = project_historical_universe_from_lake(
                lake_query=self._lake_market.lake_query,
                reference_store=self._lake_market.reference_store,
                clock=effective_clock,
                asset_class="stock",
            )
        except (ValueError, LookupError, OSError, pl.exceptions.PolarsError) as error:
            raise AppQueryError(str(error)) from error
        if frame.is_empty():
            raise AppQueryError("HISTORY_SCOPE_EMPTY")
        return HistoricalUniverseResult(
            frame=frame,
            evidence={
                "data_version_id": resolved_version,
                "universe_id": "csi_a_share",
                "source_snapshot_ids": [resolved_version],
                "as_of": as_of.isoformat(),
                "query_clock": {
                    "as_of_date": effective_clock.as_of_date.isoformat(),
                    "phase": effective_clock.phase,
                },
                "knowledge_cutoff": (
                    knowledge_cutoff.isoformat()
                    if knowledge_cutoff is not None
                    else None
                ),
                "publication_cutoff": (
                    publication_cutoff.isoformat()
                    if publication_cutoff is not None
                    else None
                ),
                "rule_version": "published-stock-universe-lake-v2",
                "observation_count": frame.height,
                "investable_count": frame.filter(pl.col("investable")).height,
            },
            source_snapshot_ids=(resolved_version,),
        )

    def pin(
        self,
        sources: HistoricalUniverseSources,
        *,
        data_version_id: str | None = None,
    ) -> PinnedHistoricalUniverse:
        """Bind a Lake v2 universe handle for repeated clock evaluations."""
        dataset_key = (
            "etf_bars_nav_daily" if sources.asset_kind == "etf" else "eq_bars_daily"
        )
        resolved_version = data_version_id or self._lake_market.version_id(dataset_key)
        return PinnedHistoricalUniverse(
            sources=sources,
            lake_market=self._lake_market,
            publication_version_id=resolved_version,
        )

    def resolve(
        self,
        sources: HistoricalUniverseSources,
        *,
        as_of: date | None = None,
        knowledge_cutoff: datetime | None = None,
        publication_cutoff: datetime | None = None,
        clock: QueryClock | None = None,
    ) -> HistoricalUniverseResult:
        """Pin and project a historical universe at one exact clock/cutoff."""
        return self.pin(sources).resolve(
            as_of=as_of,
            knowledge_cutoff=knowledge_cutoff,
            publication_cutoff=publication_cutoff,
            clock=clock,
        )


def empty_published_history(fields: tuple[str, ...]) -> pl.DataFrame:
    """Construct an empty DataFrame matching the requested projection fields."""
    schema: dict[str, pl.DataType | type[pl.DataType]] = {
        "instrument_id": pl.Int64,
        "list_date": pl.Date,
        "delist_date": pl.Date,
        "is_suspended": pl.Boolean,
        "index_code": pl.String,
        "index_id": pl.String,
        "tracking_index": pl.String,
        "exclusion_reasons": pl.List(pl.String),
        "investable": pl.Boolean,
    }
    return pl.DataFrame(schema={name: schema.get(name, pl.String) for name in fields})
