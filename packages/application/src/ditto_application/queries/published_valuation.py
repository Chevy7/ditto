"""Retrospective account valuation from fixed, prepared market publications."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from math import isfinite
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)

from ditto_application.exceptions import AppQueryError

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def target_publication_version(metadata: Mapping[str, object]) -> str | None:
    """Read saved target provenance without inventing a missing publication."""
    value = metadata.get("data_version_id")
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise AppQueryError("target has an invalid data version")
    return value


@dataclass(frozen=True)
class ValuationBar:
    """A published close or independently prepared suspension valuation mark."""

    occurred_at: datetime
    publication_at: datetime
    close: float
    source_snapshot_id: str
    suspended: bool
    valuation_date: date
    delist_date: date | None


class PublishedValuation:
    """Read one exact publication per asset class, with a common verified calendar."""

    def __init__(
        self,
        service: CanonicalDataService,
        data_version_ids: tuple[str, ...],
        *,
        start: date,
        end: date,
        instrument_ids: tuple[int, ...],
        knowledge_cutoff: datetime,
        publication_cutoff: datetime,
    ) -> None:
        self._service = service
        self.data_version_ids = data_version_ids
        self._target_data_version_ids: set[str] = set()
        self._publication_cutoff = publication_cutoff
        self.bars: dict[int, tuple[ValuationBar, ...]] = {}
        self.trading_days: set[date] = set()
        self._calendar: pl.DataFrame | None = None
        self.limitations: tuple[str, ...] = ()
        try:
            self._load(start, end, instrument_ids, knowledge_cutoff, publication_cutoff)
        except (AppQueryError, ValueError) as exc:
            raise AppQueryError(
                f"published valuation unavailable: {exc}",
                code="PUBLISHED_VALUATION_UNAVAILABLE",
            ) from exc

    def _load(
        self,
        start: date,
        end: date,
        instrument_ids: tuple[int, ...],
        knowledge_cutoff: datetime,
        publication_cutoff: datetime,
    ) -> None:
        if (
            start > end
            or knowledge_cutoff.utcoffset() is None
            or publication_cutoff.utcoffset() is None
            or publication_cutoff > knowledge_cutoff
            or not self.data_version_ids
            or len(set(self.data_version_ids)) != len(self.data_version_ids)
        ):
            raise AppQueryError(
                "explicit versions and valid aware cutoffs are required"
            )
        assets: set[str] = set()
        matched: set[int] = set()
        limitations: set[str] = set()
        for version_id in self.data_version_ids:
            bound = self._service.bind(version_id)
            inputs = bound.manifest.inputs
            scope = inputs.context
            asset = str(scope.get("asset_class"))
            if asset not in {"stock", "etf"} or asset in assets:
                raise AppQueryError("select one market publication per asset class")
            assets.add(asset)
            read_start = self._read_calendar(bound, start, end, publication_cutoff)
            roster = scope.get("roster")
            if not isinstance(roster, list) or not all(
                isinstance(row, dict) for row in roster
            ):
                raise AppQueryError("publication lacks its instrument roster")
            identities = {
                int(str(row["instrument_id"])): row
                for row in roster
                if isinstance(row, dict)
            }
            benchmarks = scope.get("benchmark_ids", {})
            if not isinstance(benchmarks, dict):
                raise AppQueryError("publication benchmark identities are invalid")
            index_ids = {int(str(iid)) for iid in benchmarks.values()}
            for dataset, available in (
                (f"{asset}_execution", set(identities)),
                ("index_daily", index_ids),
            ):
                wanted = set(instrument_ids) & available
                if not wanted:
                    continue
                if wanted & matched:
                    raise AppQueryError(
                        "instrument belongs to multiple selected inputs"
                    )
                matched.update(wanted)
                self.bars.update(
                    self._read_bars(
                        bound,
                        dataset,
                        start=read_start,
                        end=end,
                        instrument_ids=wanted,
                        exits={
                            iid: date.fromisoformat(str(value)) if value else None
                            for iid in wanted
                            for value in [identities.get(iid, {}).get("delist_date")]
                        },
                        cutoff=publication_cutoff,
                    )
                )
            limitations.update(inputs.limitations)
        if set(instrument_ids) != matched:
            raise AppQueryError(
                "instruments absent from publications: "
                + str(sorted(set(instrument_ids) - matched))
            )
        self.limitations = tuple(sorted(limitations))
        self.assert_usable()

    def _read_calendar(
        self, bound: BoundPublication, start: date, end: date, cutoff: datetime
    ) -> date:
        inputs = bound.manifest.inputs
        scope = inputs.context
        if inputs.source_cutoff > cutoff:
            raise AppQueryError("publication inputs are future at the cutoff")
        if not (
            str(scope.get("execution_start")) <= start.isoformat()
            and end.isoformat() <= str(scope.get("end"))
        ):
            raise AppQueryError("publication lacks the requested valuation range")
        dates = self._service.read(bound, "calendar").sort("trade_date")
        current = dates.filter(pl.col("trade_date").is_between(start, end))
        if current.height != (end - start).days + 1:
            raise AppQueryError("publication lacks the complete valuation calendar")
        current = current.select("trade_date", "is_open")
        if self._calendar is not None and not current.equals(self._calendar):
            raise AppQueryError("selected publications disagree on the calendar")
        self._calendar = current
        self.trading_days = set(current.filter(pl.col("is_open"))["trade_date"])
        prior = dates.filter(
            pl.col("is_open")
            & (pl.col("trade_date") <= start)
            & (
                pl.col("trade_date")
                >= date.fromisoformat(str(scope["execution_start"]))
            )
        )
        return (
            date.fromisoformat(str(prior["trade_date"].max()))
            if prior.height
            else start
        )

    def _read_bars(
        self,
        bound: BoundPublication,
        dataset: str,
        *,
        start: date,
        end: date,
        instrument_ids: set[int],
        exits: Mapping[int, date | None],
        cutoff: datetime,
    ) -> dict[int, tuple[ValuationBar, ...]]:
        frame = self._service.read(
            bound,
            dataset,
            CanonicalRead(
                start=start, end=end, instrument_ids=tuple(sorted(instrument_ids))
            ),
        ).sort("trade_date")
        loaded: dict[int, list[ValuationBar]] = {iid: [] for iid in instrument_ids}
        for row in frame.iter_rows(named=True):
            iid = int(row["instrument_id"])
            bar = _bar(row, bound.version_id, exits[iid], cutoff)
            if bar is not None:
                loaded[iid].append(bar)
        return {iid: tuple(rows) for iid, rows in loaded.items()}

    def bind_targets(self, data_version_ids: tuple[str | None, ...]) -> None:
        """Retain target-origin restrictions independently of revaluation inputs."""
        limitations = set(self.limitations)
        try:
            for version_id in set(data_version_ids):
                if version_id is None:
                    limitations.add("目标未绑定规范数据版本, 来源资格未经认证。")
                    continue
                origin = self._service.bind(version_id).manifest.inputs
                if origin.source_cutoff > self._publication_cutoff:
                    raise AppQueryError(
                        "target publication inputs are future at the cutoff"
                    )
                limitations.update(origin.limitations)
                self._target_data_version_ids.add(version_id)
            self.assert_usable()
        except (AppQueryError, ValueError) as exc:
            raise AppQueryError(f"target publication unavailable: {exc}") from exc
        self.limitations = tuple(sorted(limitations))

    def assert_usable(self) -> None:
        """Recheck fixed versions before returning a completed analysis."""
        for version_id in {*self.data_version_ids, *self._target_data_version_ids}:
            self._service.assert_usable(version_id)


def _bar(
    row: Mapping[str, object],
    version_id: str,
    exit_day: date | None,
    cutoff: datetime,
) -> ValuationBar | None:
    day = date.fromisoformat(str(row["trade_date"]))
    occurred = datetime.combine(day, time(15), tzinfo=_SHANGHAI)
    published = datetime.combine(
        date.fromisoformat(str(row["knowledge_date"])), time(), tzinfo=_SHANGHAI
    )
    for field in ("published_at", "available_at"):
        if row.get(field) is not None:
            instant = datetime.fromisoformat(str(row[field]).replace("Z", "+00:00"))
            if instant.utcoffset() is None:
                raise AppQueryError(f"{field} requires a timezone")
            published = max(published, instant)
    published = max(published, occurred)
    if published > cutoff:
        return None
    close = float(str(row["close"]))
    if not isfinite(close) or close <= 0:
        raise AppQueryError("published valuation price is invalid")
    if not row.get("source_snapshot_id"):
        raise AppQueryError("published valuation lacks source evidence")
    return ValuationBar(
        occurred_at=occurred,
        publication_at=published,
        close=close,
        source_snapshot_id=f"canonical:{version_id}",
        suspended=bool(row.get("is_suspended", False)),
        valuation_date=date.fromisoformat(str(row.get("valuation_date") or day)),
        delist_date=exit_day,
    )
