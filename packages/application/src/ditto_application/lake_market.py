"""
Unified Data Layer v2 + QueryClock market & reference read helper for application layer.

Replaces the retired ``CanonicalDataService`` / ``CanonicalMarket`` / ``released=True``
stack. Every read is strictly bounded by :class:`ditto_kernel.query_clock.QueryClock`
against Tier 1 Parquet Lake (:class:`LakeQueryService`), ``ReferenceReaderPort``,
and ``LakeCatalogStore``. Wall-clock ``date.today()`` is never substituted.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Final, Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.errors import AdjustmentFactorMissingError
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.market_adjustment import apply_lake_adjustment
from ditto_data.services.market_types import AdjType
from ditto_kernel.query_clock import POST_CLOSE, PRE_OPEN, QueryClock
from ditto_kernel.reference import ReferenceReaderPort

__all__ = [
    "LakeMarketReader",
    "adjusted_closes",
    "clock_from_cutoff",
    "lake_version_id",
    "resolve_query_clock",
]

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_CLOSE_HOUR_SHANGHAI = 15


def clock_from_cutoff(cutoff: datetime | date) -> QueryClock:
    """Convert an aware cutoff timestamp or date into a fail-closed ``QueryClock``."""
    if isinstance(cutoff, datetime):
        if cutoff.tzinfo is None or cutoff.utcoffset() is None:
            msg = "QueryClock cutoff timestamp must be timezone-aware"
            raise ValueError(msg)
        try:
            local = cutoff.astimezone(_SHANGHAI_TZ)
        except OverflowError as exc:
            msg = f"QueryClock cutoff timestamp out of range: {cutoff!r}"
            raise ValueError(msg) from exc
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = (
            POST_CLOSE if local.hour >= _CLOSE_HOUR_SHANGHAI else PRE_OPEN
        )
        return QueryClock(as_of_date=local.date(), phase=phase)
    return QueryClock.post_close(cutoff)


def resolve_query_clock(
    catalog_store: LakeCatalogStore,
    *,
    dataset_key: str = "eq_bars_daily",
    clock: QueryClock | None = None,
    as_of_date: date | str | None = None,
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = POST_CLOSE,
) -> QueryClock | None:
    """Resolve an explicit ``QueryClock`` or fall back to Tier 2 dataset watermark."""
    if clock is not None:
        return clock
    if as_of_date is not None:
        parsed = (
            as_of_date
            if isinstance(as_of_date, date)
            else date.fromisoformat(str(as_of_date)[:10])
        )
        return QueryClock(as_of_date=parsed, phase=phase)
    wm = catalog_store.get_watermark(dataset_key)
    if wm is not None and wm.latest_business_date is not None:
        return QueryClock.post_close(wm.latest_business_date)
    return None


def lake_version_id(
    catalog_store: LakeCatalogStore,
    dataset_key: str = "eq_bars_daily",
) -> str:
    """Return deterministic Lake v2 generation identifier for API provenance."""
    wm = catalog_store.get_watermark(dataset_key)
    gen = wm.lake_generation_id if wm is not None else 0
    return f"lake-v2:{dataset_key}:gen-{gen}"


_SKIPPED_BAR_INSTRUMENTS_SHOWN: Final = 8


def adjusted_closes(
    frame: pl.DataFrame, *, adj: AdjType, asof: date | None = None
) -> tuple[pl.DataFrame | None, str | None]:
    """
    ``frame`` with OHLC adjusted by the lake factors, plus a note.

    Bars without a usable factor (suspended valuations, renamed codes) are
    dropped and named in the note instead of blanking every other bar. The
    note is a failure reason when the adjusted frame is ``None``: a missing
    factor column never degrades to raw prices.
    """
    factor_col = "adj_factor" if "adj_factor" in frame.columns else None
    usable, note = frame, None
    if factor_col is not None:
        factor = pl.col(factor_col).cast(pl.Float64, strict=False)
        # ``fill_null`` keeps a null factor out of the usable set as well.
        usable = frame.filter((factor.is_finite() & (factor > 0)).fill_null(False))
        skipped = frame.height - usable.height
        if skipped:
            unusable = frame.join(usable, on=list(frame.columns), how="anti")
            affected = (
                sorted(str(iid) for iid in unusable["instrument_id"].unique())
                if "instrument_id" in unusable.columns
                else []
            )
            note = f"{skipped} {factor_col} bar(s) skipped" + (
                f", instruments {affected[:_SKIPPED_BAR_INSTRUMENTS_SHOWN]}"
                if affected
                else ""
            )
    try:
        return apply_lake_adjustment(usable, adj=adj, asof=asof), note
    except AdjustmentFactorMissingError as exc:
        return None, str(exc)


class LakeMarketReader:
    """QueryClock-enforced market/reference read boundary for application layer."""

    def __init__(
        self,
        *,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
    ) -> None:
        self._lake = lake_query
        self._reference_store = reference_store
        self._catalog_store = catalog_store

    @property
    def lake_query(self) -> LakeQueryService:
        """Underlying Tier 1 Parquet query service."""
        return self._lake

    @property
    def reference_store(self) -> ReferenceReaderPort:
        """Underlying RPO=0 security master & trading calendar reader."""
        return self._reference_store

    @property
    def catalog_store(self) -> LakeCatalogStore:
        """Underlying rebuildable data lake catalog store."""
        return self._catalog_store

    def version_id(self, dataset_key: str = "eq_bars_daily") -> str:
        """Return deterministic Lake v2 generation token."""
        return lake_version_id(self._catalog_store, dataset_key)

    def resolve_clock(
        self,
        dataset_key: str = "eq_bars_daily",
        *,
        clock: QueryClock | None = None,
        as_of_date: date | str | None = None,
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = POST_CLOSE,
    ) -> QueryClock | None:
        """Resolve explicit ``QueryClock`` or latest watermark, never today."""
        return resolve_query_clock(
            self._catalog_store,
            dataset_key=dataset_key,
            clock=clock,
            as_of_date=as_of_date,
            phase=phase,
        )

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
        """Read PIT-truncated stock or ETF daily bars with optional adjustment."""
        dataset_key = "etf_bars_nav_daily" if asset_class == "etf" else "eq_bars_daily"
        frame = self._lake.query(
            dataset_key,
            clock=clock,
            start_date=start,
            end_date=end,
            instrument_ids=instrument_ids,
            include_quarantined=include_quarantined,
        )
        adj_type = AdjType(adj) if isinstance(adj, str) else adj
        return apply_lake_adjustment(frame, adj=adj_type, asof=clock.as_of_date)

    def calendar(
        self, start: date | str, end: date | str, *, exchange: str = "SSE"
    ) -> pl.DataFrame:
        """Return trading calendar rows in ``[start, end]``."""
        rows = self._reference_store.list_calendar_range(start, end, exchange=exchange)
        if not rows:
            return pl.DataFrame(schema={"trade_date": pl.Date, "is_open": pl.Int64})
        return pl.DataFrame(rows).with_columns(
            pl.col("trade_date").str.to_date("%Y-%m-%d"),
            pl.col("is_open").cast(pl.Int64),
        )

    def open_trading_dates(
        self, start: date | str, end: date | str, *, exchange: str = "SSE"
    ) -> list[date]:
        """Return sorted open trading dates in ``[start, end]``."""
        return self._reference_store.list_trading_days(start, end, exchange=exchange)

    def latest_business_date(self, dataset_key: str) -> date | None:
        """Return latest committed watermark business date for ``dataset_key``."""
        wm = self._catalog_store.get_watermark(dataset_key)
        return wm.latest_business_date if wm is not None else None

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
        """Direct pass-through to :meth:`LakeQueryService.query`."""
        return self._lake.query(
            dataset_key,
            clock=clock,
            start_date=start,
            end_date=end,
            instrument_ids=instrument_ids,
            include_quarantined=include_quarantined,
        )
