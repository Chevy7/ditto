"""
Unified Data Layer v2 + QueryClock market & reference read helper for application layer.

Replaces the retired ``CanonicalDataService`` / ``CanonicalMarket`` / ``released=True``
stack. Every read is strictly bounded by :class:`ditto_kernel.query_clock.QueryClock`
against Tier 1 Parquet Lake (:class:`LakeQueryService`), ``ReferenceReaderPort``,
and ``LakeCatalogStore``. Wall-clock ``date.today()`` is never substituted.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Final, Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_kernel.exceptions import DataError
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    EventWindowSpec,
    VintageAlignSpec,
)
from ditto_kernel.query_clock import POST_CLOSE, PRE_OPEN, QueryClock
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.errors import AdjustmentFactorMissingError
from ditto_data.lake.corporate_events import filter_implemented_etf_dividends
from ditto_data.lake.dividends import resolve_implemented_dividends
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.market_adjustment import apply_lake_adjustment
from ditto_data.services.market_types import AdjType

__all__ = [
    "LakeMarketReader",
    "adjusted_closes",
    "clock_from_cutoff",
    "lake_version_id",
    "lake_version_token",
    "open_trading_schedule",
    "parse_lake_version_id",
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
    dataset_key: str = "eq_bar_daily",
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


def lake_version_token(dataset_key: str, generation: int) -> str:
    """Format an already observed publication without consulting the catalog again."""
    return f"lake:{dataset_key}:gen-{generation}"


def lake_version_id(
    catalog_store: LakeCatalogStore,
    dataset_key: str = "eq_bar_daily",
) -> str:
    """Return deterministic Lake v2 generation identifier for API provenance."""
    wm = catalog_store.get_watermark(dataset_key)
    gen = wm.lake_generation_id if wm is not None else 0
    return lake_version_token(dataset_key, gen)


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

    def version_id(self, dataset_key: str = "eq_bar_daily") -> str:
        """Return deterministic Lake v2 generation token."""
        return lake_version_id(self._catalog_store, dataset_key)

    def resolve_clock(
        self,
        dataset_key: str = "eq_bar_daily",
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
        dataset_key = "etf_bar_daily" if asset_class == "etf" else "eq_bar_daily"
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
        return pl.DataFrame(rows, infer_schema_length=None).with_columns(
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

    def query_aligned(
        self,
        dataset_key: str,
        *,
        spine: EvaluationSpine[pl.DataFrame],
        clock: QueryClock,
        columns: Sequence[str] | None = None,
        partition_filter: Mapping[str, str] | None = None,
        vintage_spec: VintageAlignSpec | None = None,
        event_window: EventWindowSpec[pl.Expr] | None = None,
    ) -> pl.DataFrame:
        """Align ``dataset_key`` onto ``spine`` via ``AlignedLakeReader``."""
        return self._lake.query_aligned(
            dataset_key,
            spine=spine,
            clock=clock,
            columns=columns,
            partition_filter=partition_filter,
            vintage_spec=vintage_spec,
            event_window=event_window,
        )

    def query_active_events(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        """Read PIT-visible active events via ``AlignedLakeReader``."""
        return self._lake.query_active_events(
            dataset_key,
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
            columns=columns,
        )

    def resolve_implemented_dividends(
        self,
        frame: pl.DataFrame,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None = None,
    ) -> pl.DataFrame:
        """Resolve PIT-visible implemented stock dividend rows."""
        return resolve_implemented_dividends(
            frame,
            clock=clock,
            reference_store=self._reference_store,
            instrument_ids=instrument_ids,
        ).frame

    def filter_implemented_etf_dividends(self, frame: pl.DataFrame) -> pl.DataFrame:
        """Filter ETF dividend rows to implemented stage events."""
        return filter_implemented_etf_dividends(frame)

    def apply_adjustment(
        self,
        frame: pl.DataFrame,
        *,
        adj: AdjType | str,
        asof: date | None = None,
    ) -> pl.DataFrame:
        """Apply raw/qfq/hfq price adjustment to a lake bar frame."""
        adj_type = AdjType(adj) if isinstance(adj, str) else adj
        return apply_lake_adjustment(frame, adj=adj_type, asof=asof)

    def open_trading_schedule(
        self,
        calendar: pl.DataFrame | pl.LazyFrame,
        start: str,
        end: str,
    ) -> pl.DataFrame:
        """Validate calendar completeness and return open trading sessions."""
        return open_trading_schedule(calendar, start, end)


def parse_lake_version_id(identity: str) -> tuple[str, int] | None:
    """Parse ``lake:{dataset_key}:gen-{gen}`` into ``(dataset_key, generation)``."""
    prefix = "lake:"
    if not identity.startswith(prefix):
        return None
    rest = identity.removeprefix(prefix)
    dataset_key, sep, gen_part = rest.rpartition(":gen-")
    if not sep or not dataset_key or not gen_part.isdecimal():
        return None
    try:
        return dataset_key, int(gen_part)
    except ValueError:
        return None


def open_trading_schedule(
    frame: pl.DataFrame | pl.LazyFrame, start: str, end: str
) -> pl.DataFrame:
    """Check every calendar day, including closures, before selecting sessions."""
    frame = frame.filter(
        pl.col("trade_date").is_between(
            date.fromisoformat(start), date.fromisoformat(end)
        )
    )
    if isinstance(frame, pl.LazyFrame):
        frame = frame.collect()
    if (
        frame["trade_date"].n_unique()
        != (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        or "is_open" not in frame.columns
        or not set(frame["is_open"].unique()).issubset({0, 1})
    ):
        raise DataError(f"incomplete trading calendar: {start}..{end}")
    return (
        frame.filter(pl.col("is_open") == 1)
        .select(pl.col("trade_date").cast(pl.String))
        .sort("trade_date")
    )
