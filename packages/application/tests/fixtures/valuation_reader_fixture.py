"""Deterministic Lake v2 valuation reader fixture for account-query unit tests.

Real hashing, Parquet partition I/O and control-store integrity are exercised by
the Lake v2 integration tests; this reader isolates ledger and target replay
arithmetic behind the :class:`LakeMarketReader` surface.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Literal, Protocol
from unittest.mock import MagicMock

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.services.market_types import AdjType
from ditto_kernel.query_clock import POST_CLOSE, QueryClock
from ditto_kernel.reference import InstrumentMasterRow

_FRIDAY = 5


class _BarLike(Protocol):
    @property
    def occurred_at(self) -> datetime: ...
    @property
    def close(self) -> float: ...
    @property
    def suspended(self) -> bool: ...


def _parse_date(value: date | str) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(value[:10])


_EMPTY_BARS_SCHEMA = {
    "instrument_id": pl.Int64,
    "index_code": pl.String,
    "trade_date": pl.Date,
    "close": pl.Float64,
    "volume": pl.Float64,
    "is_suspended": pl.Boolean,
    "adj_factor": pl.Float64,
}


def _build_calendar_frame(start: str, end: str) -> pl.DataFrame:
    cal_start = _parse_date(start)
    cal_end = _parse_date(end)
    return pl.DataFrame(
        {"trade_date": pl.date_range(cal_start, cal_end, eager=True)}
    ).with_columns(
        (pl.col("trade_date").dt.weekday() <= _FRIDAY).cast(pl.Int64).alias("is_open")
    )


def _build_bars_frame(bars: Mapping[int, Sequence[_BarLike]]) -> pl.DataFrame:
    rows = [
        {
            "instrument_id": int(iid),
            "index_code": f"{iid:06d}.SH",
            "trade_date": bar.occurred_at.date(),
            "close": float(bar.close),
            "volume": 0.0 if bool(bar.suspended) else 1000.0,
            "is_suspended": bool(bar.suspended),
            "adj_factor": float(getattr(bar, "adjustment_factor", 1.0)),
        }
        for iid, values in bars.items()
        for bar in values
    ]
    return pl.DataFrame(rows) if rows else pl.DataFrame(schema=_EMPTY_BARS_SCHEMA)


def _build_instruments(
    bars: Mapping[int, Sequence[_BarLike]],
    *,
    asset: Literal["stock", "etf", "index"],
    delist_dates: Mapping[int, date] | None,
) -> dict[int, InstrumentMasterRow]:
    exits = dict(delist_dates or {})
    return {
        int(iid): InstrumentMasterRow(
            instrument_id=int(iid),
            ts_code=f"{int(iid):06d}.SH",
            ticker=f"{int(iid):06d}",
            name=f"Fixture {iid}",
            asset_class=asset,
            exchange="SSE",
            delist_date=exits.get(int(iid)),
        )
        for iid in bars
    }


def _filter_instruments(
    instruments: Mapping[int, InstrumentMasterRow],
    *,
    asset_class: str | None = None,
    instrument_ids: Sequence[int] | None = None,
) -> list[InstrumentMasterRow]:
    items = list(instruments.values())
    if asset_class is not None:
        items = [row for row in items if row.asset_class == asset_class]
    if instrument_ids is not None:
        wanted = {int(i) for i in instrument_ids}
        items = [row for row in items if row.instrument_id in wanted]
    return items


def _slice_calendar(
    dates: pl.DataFrame,
    req_start: date | str,
    req_end: date | str,
) -> pl.DataFrame:
    s = _parse_date(req_start)
    e = _parse_date(req_end)
    return dates.filter((pl.col("trade_date") >= s) & (pl.col("trade_date") <= e))


def _filter_bars(
    frame: pl.DataFrame,
    *,
    clock: QueryClock,
    req_start: date | None,
    req_end: date | None,
    instrument_ids: Sequence[int] | None,
) -> pl.DataFrame:
    cutoff_expr = (
        pl.col("trade_date") <= clock.as_of_date
        if clock.phase == POST_CLOSE
        else pl.col("trade_date") < clock.as_of_date
    )
    result = frame.filter(cutoff_expr)
    if instrument_ids is not None:
        result = result.filter(
            pl.col("instrument_id").is_in([int(i) for i in instrument_ids])
        )
    if req_start is not None:
        result = result.filter(pl.col("trade_date") >= req_start)
    if req_end is not None:
        result = result.filter(pl.col("trade_date") <= req_end)
    return result


class _FixtureReaderBackend:
    def __init__(
        self,
        *,
        dates: pl.DataFrame,
        frame: pl.DataFrame,
        instruments: Mapping[int, InstrumentMasterRow],
        version_id: str,
    ) -> None:
        self._dates = dates
        self._frame = frame
        self._instruments = instruments
        self._version_id = version_id

    def list_instruments(
        self,
        *,
        asset_class: str | None = None,
        instrument_ids: Sequence[int] | None = None,
        only_active: bool = False,
    ) -> list[InstrumentMasterRow]:
        _ = only_active
        return _filter_instruments(
            self._instruments,
            asset_class=asset_class,
            instrument_ids=instrument_ids,
        )

    def version_id(self, dataset_key: str = "eq_bars_daily") -> str:
        _ = dataset_key
        return self._version_id

    def calendar(
        self,
        req_start: date | str,
        req_end: date | str,
        *,
        exchange: str = "SSE",
    ) -> pl.DataFrame:
        _ = exchange
        return _slice_calendar(self._dates, req_start, req_end)

    def open_trading_dates(
        self,
        req_start: date | str,
        req_end: date | str,
        *,
        exchange: str = "SSE",
    ) -> list[date]:
        cal = self.calendar(req_start, req_end, exchange=exchange)
        return cal.filter(pl.col("is_open") == 1)["trade_date"].to_list()

    def bars(
        self,
        *,
        asset_class: Literal["stock", "etf"] = "stock",
        clock: QueryClock,
        start: date | None = None,
        end: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        adj: AdjType | str = AdjType.NONE,
        include_quarantined: bool = False,
    ) -> pl.DataFrame:
        _ = (asset_class, adj, include_quarantined)
        return _filter_bars(
            self._frame,
            clock=clock,
            req_start=start,
            req_end=end,
            instrument_ids=instrument_ids,
        )

    def query_dataset(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start: date | None = None,
        end: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        include_quarantined: bool = False,
    ) -> pl.DataFrame:
        _ = (dataset_key, include_quarantined)
        return _filter_bars(
            self._frame,
            clock=clock,
            req_start=start,
            req_end=end,
            instrument_ids=instrument_ids,
        )


def valuation_service(
    bars: Mapping[int, Sequence[_BarLike]],
    version_id: str = "lake-v2:eq_bars_daily:gen-1",
    *,
    source_cutoff: datetime = datetime(2026, 3, 1, tzinfo=UTC),
    start: str = "2026-03-01",
    end: str = "2026-03-31",
    asset: Literal["stock", "etf", "index"] = "stock",
    delist_dates: Mapping[int, date] | None = None,
) -> LakeMarketReader:
    """Build a deterministic ``LakeMarketReader`` double over fixed bars."""
    _ = source_cutoff
    backend = _FixtureReaderBackend(
        dates=_build_calendar_frame(start, end),
        frame=_build_bars_frame(bars),
        instruments=_build_instruments(bars, asset=asset, delist_dates=delist_dates),
        version_id=version_id,
    )
    reference_store = MagicMock(spec=ReferenceStore)
    reference_store.list_instruments.side_effect = backend.list_instruments

    reader = MagicMock(spec=LakeMarketReader)
    reader.reference_store = reference_store
    reader.catalog_store = MagicMock(spec=LakeCatalogStore)
    reader.version_id.side_effect = backend.version_id
    reader.calendar.side_effect = backend.calendar
    reader.open_trading_dates.side_effect = backend.open_trading_dates
    reader.bars.side_effect = backend.bars
    reader.query_dataset.side_effect = backend.query_dataset
    return reader
