"""Retrospective account valuation from Tier 1 Parquet Lake under QueryClock."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.market_types import AdjType
from ditto_data.state.control_store import InstrumentMasterRow
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_application.queries._lake_v2_helpers import shift_date_clamped

__all__ = [
    "PublishedValuation",
    "ValuationBar",
    "target_publication_version",
]

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_MIN_LAKE_VERSION_PARTS = 2


def target_publication_version(metadata: Mapping[str, object]) -> str | None:
    """Read saved target provenance without inventing a missing publication."""
    value = metadata.get("data_version_id")
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise AppQueryError("target has an invalid data version")
    return value


@dataclass(frozen=True)
class ValuationBar:
    """A Lake v2 close or suspension valuation mark."""

    occurred_at: datetime
    publication_at: datetime
    close: float
    source_snapshot_id: str
    suspended: bool
    valuation_date: date
    delist_date: date | None


class PublishedValuation:
    """Read PIT-visible close marks and trading calendar from Lake v2."""

    def __init__(
        self,
        lake_market: LakeMarketReader,
        data_version_ids: tuple[str, ...] = (),
        *,
        start: date,
        end: date,
        instrument_ids: tuple[int, ...],
        knowledge_cutoff: datetime,
        publication_cutoff: datetime,
    ) -> None:
        self._lake_market = lake_market
        self.data_version_ids = data_version_ids
        self._target_data_version_ids: set[str] = set()
        self._publication_cutoff = publication_cutoff
        self.bars: dict[int, tuple[ValuationBar, ...]] = {}
        self.trading_days: set[date] = set()
        self.limitations: tuple[str, ...] = ()
        try:
            self._load(start, end, instrument_ids, knowledge_cutoff, publication_cutoff)
        except (
            AppQueryError,
            ValueError,
            LookupError,
            OSError,
            pl.exceptions.PolarsError,
        ) as exc:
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
            or len(set(self.data_version_ids)) != len(self.data_version_ids)
        ):
            raise AppQueryError("valid range and timezone-aware cutoffs are required")

        clock = clock_from_cutoff(publication_cutoff)
        read_start = self._load_calendar(start, end)
        unique_ids = tuple(sorted(set(instrument_ids)))
        if not unique_ids:
            if not self.data_version_ids:
                self.data_version_ids = (self._lake_market.version_id("eq_bars_daily"),)
            return

        by_asset = self._group_instruments(unique_ids)
        used_versions: list[str] = []
        for asset_class, ds_key in (
            ("stock", "eq_bars_daily"),
            ("etf", "etf_bars_nav_daily"),
        ):
            if by_asset[asset_class]:
                used_versions.append(self._lake_market.version_id(ds_key))
                self._load_asset_bars(
                    "etf" if asset_class == "etf" else "stock",
                    by_asset[asset_class],
                    clock=clock,
                    start=read_start,
                    end=end,
                    cutoff=publication_cutoff,
                )
        if by_asset["index"]:
            used_versions.append(self._lake_market.version_id("idx_bars_daily"))
            self._load_index_bars(
                by_asset["index"],
                clock=clock,
                start=read_start,
                end=end,
                cutoff=publication_cutoff,
            )

        if not self.data_version_ids:
            self.data_version_ids = tuple(dict.fromkeys(used_versions))

    def _group_instruments(
        self, unique_ids: tuple[int, ...]
    ) -> dict[str, list[InstrumentMasterRow]]:
        masters = {
            row.instrument_id: row
            for row in self._lake_market.control_store.list_instruments(
                instrument_ids=unique_ids
            )
        }
        missing = sorted(set(unique_ids) - set(masters))
        if missing:
            raise AppQueryError(f"instruments absent from control store: {missing}")

        by_asset: dict[str, list[InstrumentMasterRow]] = {
            "stock": [],
            "etf": [],
            "index": [],
        }
        for row in masters.values():
            if row.asset_class not in by_asset:
                raise AppQueryError(
                    f"unsupported asset class for valuation: {row.asset_class}"
                )
            by_asset[row.asset_class].append(row)
        return by_asset

    def _load_calendar(self, start: date, end: date) -> date:
        cal = self._lake_market.calendar(start, end)
        expected_days = (end - start).days + 1
        if cal.height != expected_days:
            raise AppQueryError("control store lacks complete valuation calendar")
        self.trading_days = set(
            cal.filter(pl.col("is_open") == 1)["trade_date"].to_list()
        )
        prior_days = (
            self._lake_market.open_trading_dates(
                shift_date_clamped(start, -31), start - timedelta(days=1)
            )
            if start > date.min
            else ()
        )
        return prior_days[-1] if prior_days else start

    def _load_asset_bars(
        self,
        asset_class: str,
        instruments: list[InstrumentMasterRow],
        *,
        clock: QueryClock,
        start: date,
        end: date,
        cutoff: datetime,
    ) -> None:
        dataset_key = "etf_bars_nav_daily" if asset_class == "etf" else "eq_bars_daily"
        version_id = self._lake_market.version_id(dataset_key)
        ids = [row.instrument_id for row in instruments]
        exits = {row.instrument_id: row.delist_date for row in instruments}
        frame = self._lake_market.bars(
            asset_class="etf" if asset_class == "etf" else "stock",
            clock=clock,
            start=start,
            end=end,
            instrument_ids=ids,
            adj=AdjType.NONE,
        ).sort("trade_date")
        loaded: dict[int, list[ValuationBar]] = {iid: [] for iid in ids}
        last_traded: dict[int, date] = {}
        for row in frame.iter_rows(named=True):
            iid = int(row["instrument_id"])
            bar = _bar(
                row,
                version_id,
                exits.get(iid),
                cutoff,
                last_traded_date=last_traded.get(iid),
            )
            if bar is not None:
                if not bar.suspended:
                    last_traded[iid] = bar.valuation_date
                loaded[iid].append(bar)
        for iid, rows in loaded.items():
            self.bars[iid] = tuple(rows)

    def _load_index_bars(
        self,
        instruments: list[InstrumentMasterRow],
        *,
        clock: QueryClock,
        start: date,
        end: date,
        cutoff: datetime,
    ) -> None:
        version_id = self._lake_market.version_id("idx_bars_daily")
        code_to_row = {row.ts_code: row for row in instruments}
        frame = self._lake_market.query_dataset(
            "idx_bars_daily",
            clock=clock,
            start=start,
            end=end,
        )
        loaded: dict[int, list[ValuationBar]] = {
            row.instrument_id: [] for row in instruments
        }
        if not frame.is_empty():
            filtered = frame.filter(pl.col("index_code").is_in(list(code_to_row))).sort(
                "trade_date"
            )
            for row in filtered.iter_rows(named=True):
                master = code_to_row.get(str(row["index_code"]))
                if master is None:
                    continue
                bar = _bar(row, version_id, master.delist_date, cutoff)
                if bar is not None:
                    loaded[master.instrument_id].append(bar)
        for iid, rows in loaded.items():
            self.bars[iid] = tuple(rows)

    def bind_targets(self, data_version_ids: tuple[str | None, ...]) -> None:
        """Retain target-origin restrictions independently of revaluation inputs."""
        limitations = set(self.limitations)
        for version_id in set(data_version_ids):
            if version_id is None:
                limitations.add("目标未绑定规范数据版本, 来源资格未经认证。")
                continue
            self._target_data_version_ids.add(version_id)
        self.limitations = tuple(sorted(limitations))

    def assert_usable(self) -> None:
        """Verify Lake v2 datasets backing this valuation are not failed/revoked."""
        for version_id in (*self.data_version_ids, *self._target_data_version_ids):
            if not version_id.startswith("lake-v2:"):
                continue
            parts = version_id.split(":")
            if len(parts) < _MIN_LAKE_VERSION_PARTS:
                continue
            dataset_key = parts[1]
            wm = self._lake_market.control_store.get_watermark(dataset_key)
            if wm is not None and wm.status == "failed":
                raise AppQueryError(
                    f"published valuation dataset {dataset_key!r} is failed or revoked",
                    code="PUBLISHED_VALUATION_UNAVAILABLE",
                )


def _bar(
    row: Mapping[str, object],
    version_id: str,
    exit_day: date | None,
    cutoff: datetime,
    *,
    last_traded_date: date | None = None,
) -> ValuationBar | None:
    raw_day = row["trade_date"]
    day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
    occurred = datetime.combine(day, time(15), tzinfo=_SHANGHAI)
    if occurred > cutoff:
        return None
    raw_close = row.get("close")
    if raw_close is None or isinstance(raw_close, bool):
        raise AppQueryError("published valuation price is invalid")
    close = float(str(raw_close))
    if not isfinite(close) or close <= 0:
        raise AppQueryError("published valuation price is invalid")
    suspended = bool(row.get("is_suspended", False))
    if "is_suspended" not in row and "volume" in row:
        vol = row.get("volume")
        suspended = vol is None or float(str(vol)) <= 0.0
    valuation_day = (
        last_traded_date if suspended and last_traded_date is not None else day
    )
    return ValuationBar(
        occurred_at=occurred,
        publication_at=occurred,
        close=close,
        source_snapshot_id=version_id,
        suspended=suspended,
        valuation_date=valuation_day,
        delist_date=exit_day,
    )
