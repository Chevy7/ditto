"""Retrospective account valuation from Tier 1 Parquet Lake under QueryClock."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import isfinite
from typing import Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_data.services.market_types import AdjType
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import PRE_OPEN, QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort

from ditto_application.exceptions import AppQueryError
from ditto_application.queries._lake_frames import shift_date_clamped

__all__ = [
    "CalendarCloseSeries",
    "CloseQuoteRow",
    "InstrumentValuationMark",
    "PublishedValuation",
    "ValuationBar",
    "ValuationDayStatus",
    "ValuationResolution",
    "ValuationStatus",
    "load_calendar_close_series",
    "resolve_calendar_valuation_date",
    "resolve_instrument_valuations",
    "target_publication_version",
]

type ValuationStatus = Literal[
    "exact_close",
    "suspended_quote",
    "closed_day_carry",
    "missing_quote",
    "calendar_unknown",
    "session_not_closed",
]
type ValuationDayStatus = Literal[
    "open_day",
    "closed_day",
    "calendar_unknown",
    "session_not_closed",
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
                self.data_version_ids = (self._lake_market.version_id("eq_bar_daily"),)
            return

        by_asset = self._group_instruments(unique_ids)
        used_versions: list[str] = []
        for asset_class, ds_key in (
            ("stock", "eq_bar_daily"),
            ("etf", "etf_bar_daily"),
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
            used_versions.append(self._lake_market.version_id("idx_bar_daily"))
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
            for row in self._lake_market.reference_store.list_instruments(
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
        dataset_key = "etf_bar_daily" if asset_class == "etf" else "eq_bar_daily"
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
        id_to_row = {row.instrument_id: row for row in instruments}
        ids = list(id_to_row)
        loaded: dict[int, list[ValuationBar]] = {iid: [] for iid in ids}
        for ds_key in ("idx_bar_daily", "idx_global_bar_daily"):
            version_id = self._lake_market.version_id(ds_key)
            frame = self._lake_market.query_dataset(
                ds_key,
                clock=clock,
                start=start,
                end=end,
                instrument_ids=ids,
            )
            if frame.is_empty():
                continue
            for row in frame.sort("trade_date").iter_rows(named=True):
                iid = int(row["instrument_id"])
                master = id_to_row.get(iid)
                if master is None:
                    continue
                bar = _bar(row, version_id, master.delist_date, cutoff)
                if bar is not None:
                    loaded[iid].append(bar)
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
            if not version_id.startswith("lake:"):
                continue
            parts = version_id.split(":")
            if len(parts) < _MIN_LAKE_VERSION_PARTS:
                continue
            dataset_key = parts[1]
            wm = self._lake_market.catalog_store.get_watermark(dataset_key)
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


@dataclass(frozen=True, slots=True)
class CloseQuoteRow:
    """One non-quarantined published daily close or suspension valuation mark."""

    trade_date: date
    close: Decimal
    suspended: bool


@dataclass(frozen=True, slots=True)
class InstrumentValuationMark:
    """Calendar-aware PIT valuation outcome for one instrument on one date."""

    instrument_id: int
    valuation_status: ValuationStatus
    valued_price: Decimal | None
    quote_date: date | None
    reference_price: Decimal | None = None
    reference_quote_date: date | None = None


@dataclass(frozen=True, slots=True)
class ValuationResolution:
    """Complete calendar-aware valuation result for a target date."""

    target_date: date
    effective_quote_date: date | None
    day_status: ValuationDayStatus
    marks: Mapping[int, InstrumentValuationMark]

    @property
    def priced_map(self) -> dict[InstrumentId, Decimal]:
        """Return ONLY instruments backed by a valid calendar-eligible quote."""
        return {
            InstrumentId(iid): mark.valued_price
            for iid, mark in self.marks.items()
            if mark.valued_price is not None
        }

    def missing_ids(self, instrument_ids: Sequence[int]) -> tuple[int, ...]:
        """Return sorted requested instrument IDs lacking a valid valuation mark."""
        return tuple(
            sorted(
                {
                    int(iid)
                    for iid in instrument_ids
                    if (mark := self.marks.get(int(iid))) is None
                    or mark.valued_price is None
                }
            )
        )


def resolve_calendar_valuation_date(
    reference_store: ReferenceReaderPort,
    clock: QueryClock,
) -> date | None:
    """Return the last completed valuation date visible at ``clock``."""
    if clock.phase != PRE_OPEN:
        return clock.as_of_date
    try:
        return reference_store.prev_trading_day(clock.as_of_date)
    except LookupError:
        return None


def _classify_target_day(
    reference_store: ReferenceReaderPort,
    target_date: date,
    clock: QueryClock,
) -> tuple[ValuationDayStatus, date | None]:
    if clock.phase == PRE_OPEN and target_date == clock.as_of_date:
        return "session_not_closed", None
    try:
        is_open = reference_store.is_trading_day(target_date)
    except LookupError:
        return "calendar_unknown", None
    if is_open:
        return "open_day", target_date
    try:
        prev_open = reference_store.prev_trading_day(target_date)
    except LookupError:
        return "calendar_unknown", None
    return "closed_day", prev_open


def _parse_close_decimal(raw_px: object) -> Decimal | None:
    if raw_px is None or isinstance(raw_px, bool):
        return None
    try:
        val_px = float(str(raw_px))
    except (TypeError, ValueError):
        return None
    if not isfinite(val_px) or val_px <= 0.0:
        return None
    return Decimal(f"{val_px:.4f}")


def _ingest_quote_frame(
    df: pl.DataFrame,
    out: dict[int, dict[date, CloseQuoteRow]],
) -> None:
    if df.is_empty() or "close" not in df.columns:
        return
    has_susp = "is_suspended" in df.columns
    has_vol = "volume" in df.columns
    cols = ["instrument_id", "trade_date", "close"]
    if has_susp:
        cols.append("is_suspended")
    elif has_vol:
        cols.append("volume")
    for row in df.select(cols).iter_rows(named=True):
        raw_iid = row.get("instrument_id")
        raw_day = row.get("trade_date")
        if raw_iid is None or raw_day is None:
            continue
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
        close_dec = _parse_close_decimal(row.get("close"))
        if close_dec is None:
            continue
        if has_susp:
            suspended = bool(row.get("is_suspended", False))
        elif has_vol:
            vol = row.get("volume")
            suspended = vol is None or float(str(vol)) <= 0.0
        else:
            suspended = False
        iid = int(raw_iid)
        out.setdefault(iid, {})[day] = CloseQuoteRow(
            trade_date=day,
            close=close_dec,
            suspended=suspended,
        )


def _load_quote_rows(
    lake_query: LakeQueryService,
    *,
    clock: QueryClock,
    start_date: date | None,
    end_date: date,
    instrument_ids: Sequence[int] | None,
) -> dict[int, tuple[CloseQuoteRow, ...]]:
    by_iid_day: dict[int, dict[date, CloseQuoteRow]] = {}
    unique_ids = (
        sorted({int(iid) for iid in instrument_ids})
        if instrument_ids is not None
        else None
    )
    if instrument_ids is not None and not unique_ids:
        return {}
    for dataset_key in ("eq_bar_daily", "etf_bar_daily", "cb_bar_daily"):
        try:
            frame = lake_query.query(
                dataset_key,
                clock=clock,
                start_date=start_date,
                end_date=end_date,
                instrument_ids=unique_ids,
                include_quarantined=False,
            )
        except FileNotFoundError:
            if dataset_key == "cb_bar_daily":
                continue
            raise
        _ingest_quote_frame(frame, by_iid_day)
    return {
        iid: tuple(day_map[d] for d in sorted(day_map))
        for iid, day_map in by_iid_day.items()
    }


def _lookup_delist_dates(
    reference_store: ReferenceReaderPort,
    instrument_ids: Sequence[int],
) -> dict[int, date | None]:
    if not instrument_ids:
        return {}
    try:
        rows = reference_store.list_instruments(instrument_ids=list(instrument_ids))
    except (AttributeError, LookupError):
        return {}
    return {int(row.instrument_id): row.delist_date for row in rows}


class CalendarCloseSeries:
    """Batch-loaded calendar-aware non-quarantined close series under QueryClock."""

    def __init__(
        self,
        *,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        clock: QueryClock,
        quotes_by_iid: Mapping[int, tuple[CloseQuoteRow, ...]],
        delist_dates: Mapping[int, date | None],
    ) -> None:
        self._lake_query = lake_query
        self._reference_store = reference_store
        self._clock = clock
        self._quotes_by_iid: dict[int, tuple[CloseQuoteRow, ...]] = dict(quotes_by_iid)
        self._delist_dates: dict[int, date | None] = dict(delist_dates)
        self._ref_cache: dict[tuple[int, date], tuple[Decimal, date] | None] = {}

    def _prior_reference(
        self,
        instrument_id: int,
        before_date: date,
    ) -> tuple[Decimal, date] | None:
        series = self._quotes_by_iid.get(instrument_id, ())
        idx = bisect_left(series, before_date, key=lambda r: r.trade_date) - 1
        if idx >= 0:
            row = series[idx]
            return row.close, row.trade_date
        if before_date <= date.min:
            return None
        cache_key = (instrument_id, before_date)
        if cache_key in self._ref_cache:
            return self._ref_cache[cache_key]
        prior_end = before_date - timedelta(days=1)
        prior_rows = _load_quote_rows(
            self._lake_query,
            clock=self._clock,
            start_date=None,
            end_date=prior_end,
            instrument_ids=[instrument_id],
        ).get(instrument_id, ())
        result = (
            (prior_rows[-1].close, prior_rows[-1].trade_date) if prior_rows else None
        )
        self._ref_cache[cache_key] = result
        return result

    def _mark_for_instrument(
        self,
        *,
        iid: int,
        day_status: ValuationDayStatus,
        effective_day: date | None,
        target_date: date,
        include_reference: bool,
    ) -> InstrumentValuationMark:
        if day_status in ("calendar_unknown", "session_not_closed"):
            ref = self._prior_reference(iid, target_date) if include_reference else None
            return InstrumentValuationMark(
                instrument_id=iid,
                valuation_status=day_status,
                valued_price=None,
                quote_date=None,
                reference_price=ref[0] if ref is not None else None,
                reference_quote_date=ref[1] if ref is not None else None,
            )
        if effective_day is None:
            ref = self._prior_reference(iid, target_date) if include_reference else None
            return InstrumentValuationMark(
                instrument_id=iid,
                valuation_status="calendar_unknown",
                valued_price=None,
                quote_date=None,
                reference_price=ref[0] if ref is not None else None,
                reference_quote_date=ref[1] if ref is not None else None,
            )

        delist_d = self._delist_dates.get(iid)
        if delist_d is not None and effective_day >= delist_d:
            ref = (
                self._prior_reference(iid, effective_day) if include_reference else None
            )
            return InstrumentValuationMark(
                instrument_id=iid,
                valuation_status="missing_quote",
                valued_price=None,
                quote_date=None,
                reference_price=ref[0] if ref is not None else None,
                reference_quote_date=ref[1] if ref is not None else None,
            )

        series = self._quotes_by_iid.get(iid, ())
        idx = bisect_right(series, effective_day, key=lambda r: r.trade_date) - 1
        if idx >= 0 and series[idx].trade_date == effective_day:
            row = series[idx]
            status: ValuationStatus
            if day_status == "closed_day":
                status = "closed_day_carry"
            elif row.suspended:
                status = "suspended_quote"
            else:
                status = "exact_close"
            return InstrumentValuationMark(
                instrument_id=iid,
                valuation_status=status,
                valued_price=row.close,
                quote_date=effective_day,
            )

        ref = self._prior_reference(iid, effective_day) if include_reference else None
        return InstrumentValuationMark(
            instrument_id=iid,
            valuation_status="missing_quote",
            valued_price=None,
            quote_date=None,
            reference_price=ref[0] if ref is not None else None,
            reference_quote_date=ref[1] if ref is not None else None,
        )

    def prices_on(
        self,
        target_date: date,
        *,
        instrument_ids: Sequence[int] | None = None,
        include_reference: bool = True,
    ) -> ValuationResolution:
        """Resolve valid marks strictly by trading calendar for ``target_date``."""
        day_status, effective_day = _classify_target_day(
            self._reference_store, target_date, self._clock
        )
        req_ids = (
            sorted({int(iid) for iid in instrument_ids})
            if instrument_ids is not None
            else sorted(self._quotes_by_iid)
        )
        marks = {
            iid: self._mark_for_instrument(
                iid=iid,
                day_status=day_status,
                effective_day=effective_day,
                target_date=target_date,
                include_reference=include_reference,
            )
            for iid in req_ids
        }
        return ValuationResolution(
            target_date=target_date,
            effective_quote_date=effective_day,
            day_status=day_status,
            marks=marks,
        )

    def raw_close_points(self) -> dict[int, tuple[tuple[date, Decimal], ...]]:
        """Expose sorted ``(trade_date, close)`` points for legacy series consumers."""
        return {
            iid: tuple((r.trade_date, r.close) for r in rows)
            for iid, rows in self._quotes_by_iid.items()
        }


def load_calendar_close_series(
    lake_query: LakeQueryService,
    reference_store: ReferenceReaderPort,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
    instrument_ids: Sequence[int] | None,
) -> CalendarCloseSeries:
    """Batch-load calendar-eligible close quotes for ``[start_date, end_date]``."""
    if start_date > end_date:
        raise AppQueryError(
            "valuation start_date must be <= end_date",
            code="VALUATION_RANGE_INVALID",
        )
    if instrument_ids is not None and len(instrument_ids) == 0:
        return CalendarCloseSeries(
            lake_query=lake_query,
            reference_store=reference_store,
            clock=clock,
            quotes_by_iid={},
            delist_dates={},
        )
    try:
        prev_open = reference_store.prev_trading_day(start_date)
    except LookupError:
        prev_open = shift_date_clamped(start_date, -10)
    read_start = min(start_date, prev_open)
    effective_end = min(end_date, clock.as_of_date)
    quotes = _load_quote_rows(
        lake_query,
        clock=clock,
        start_date=read_start,
        end_date=effective_end,
        instrument_ids=instrument_ids,
    )
    all_ids = (
        sorted({int(iid) for iid in instrument_ids})
        if instrument_ids is not None
        else sorted(quotes)
    )
    delist_dates = _lookup_delist_dates(reference_store, all_ids)
    return CalendarCloseSeries(
        lake_query=lake_query,
        reference_store=reference_store,
        clock=clock,
        quotes_by_iid=quotes,
        delist_dates=delist_dates,
    )


def resolve_instrument_valuations(
    lake_query: LakeQueryService,
    reference_store: ReferenceReaderPort,
    *,
    clock: QueryClock,
    target_date: date,
    instrument_ids: Sequence[int],
    include_reference: bool = True,
) -> ValuationResolution:
    """Resolve calendar-aware PIT marks for ``instrument_ids`` on ``target_date``."""
    unique_ids = sorted({int(iid) for iid in instrument_ids})
    day_status, effective_day = _classify_target_day(
        reference_store, target_date, clock
    )
    if not unique_ids:
        return ValuationResolution(
            target_date=target_date,
            effective_quote_date=effective_day,
            day_status=day_status,
            marks={},
        )
    if effective_day is None:
        series = CalendarCloseSeries(
            lake_query=lake_query,
            reference_store=reference_store,
            clock=clock,
            quotes_by_iid={},
            delist_dates=_lookup_delist_dates(reference_store, unique_ids),
        )
        return series.prices_on(
            target_date,
            instrument_ids=unique_ids,
            include_reference=include_reference,
        )
    quotes = _load_quote_rows(
        lake_query,
        clock=clock,
        start_date=effective_day,
        end_date=effective_day,
        instrument_ids=unique_ids,
    )
    series = CalendarCloseSeries(
        lake_query=lake_query,
        reference_store=reference_store,
        clock=clock,
        quotes_by_iid=quotes,
        delist_dates=_lookup_delist_dates(reference_store, unique_ids),
    )
    return series.prices_on(
        target_date,
        instrument_ids=unique_ids,
        include_reference=include_reference,
    )
