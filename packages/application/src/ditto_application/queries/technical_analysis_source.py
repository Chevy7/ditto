"""Technical bars loaded from Tier 1 Parquet Lake under QueryClock."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from math import isfinite
from typing import Literal, NamedTuple
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.models import InstrumentIdRange
from ditto_data.query.contracts import PITQueryContext
from ditto_data.services.lake_market import (
    LakeMarketReader,
    clock_from_cutoff,
    parse_lake_version_id,
)
from ditto_data.services.market_types import AdjType
from ditto_features.technical_analysis.contracts import TechnicalBar
from ditto_kernel.identity import InstrumentId

from ditto_application.exceptions import AppQueryError

__all__ = [
    "AdjustmentFactor",
    "PublishedTechnicalAnalysisSource",
    "SuspensionEvidence",
    "technical_bar_source",
    "technical_bar_version",
]

_SHANGHAI = ZoneInfo("Asia/Shanghai")


class AdjustmentFactor(NamedTuple):
    """Per-session adjustment factor metadata."""

    value: float
    snapshot_id: str
    available_at: datetime
    published_at: datetime


class SuspensionEvidence(NamedTuple):
    """Per-session suspension evidence metadata."""

    snapshot_id: str
    available_at: datetime
    published_at: datetime


def _finite_non_negative(value: object, default: float = 0.0) -> float | None:
    if value is None or isinstance(value, bool):
        return default
    parsed = float(str(value))
    if not isfinite(parsed) or parsed < 0.0:
        return None
    return parsed


def technical_bar_source(
    lake_market: LakeMarketReader,
    instrument_id: int,
) -> tuple[Literal["stock", "etf"], str]:
    """Use the same instrument identity for the publication and the prices."""
    master = lake_market.reference_store.get_instrument(instrument_id)
    if master is not None:
        asset_class = master.asset_class
    else:
        try:
            asset_class = InstrumentIdRange.detect_asset_class([instrument_id])
        except ValueError as exc:
            raise AppQueryError("无法确认技术分析标的类别") from exc
    if asset_class == "stock":
        return "stock", "eq_bar_daily"
    if asset_class == "etf":
        return "etf", "etf_bar_daily"
    raise AppQueryError("技术分析标的仅支持股票与 ETF")


def technical_bar_version(lake_market: LakeMarketReader, dataset_key: str) -> str:
    """The reader reports generation zero when the catalog has no publication."""
    version = lake_market.version_id(dataset_key)
    parsed = parse_lake_version_id(version)
    if parsed is None or parsed[0] != dataset_key or parsed[1] <= 0:
        raise AppQueryError("行情版本尚未发布。无法确认技术分析依据")
    return version


class PublishedTechnicalAnalysisSource:
    """Load PIT-visible equity/ETF daily bars via ``LakeMarketReader``."""

    def __init__(self, lake_market: LakeMarketReader) -> None:
        self._lake_market = lake_market

    def load(
        self,
        context: PITQueryContext,
        *,
        instrument_id: InstrumentId,
        instrument_code: str,
        window: tuple[date, date] | None = None,
    ) -> tuple[TechnicalBar, ...]:
        """Return PIT-visible OHLCV bars for ``instrument_id`` at ``context``."""
        del instrument_code
        iid = int(instrument_id)
        asset_class, dataset_key = technical_bar_source(self._lake_market, iid)
        snapshot = context.snapshot_for(dataset_key)
        clock = clock_from_cutoff(min(context.as_of, context.publication_cutoff))
        start_date = window[0] if window is not None else None
        end_date = (
            min(window[1], clock.as_of_date) if window is not None else clock.as_of_date
        )

        try:
            frame = self._lake_market.bars(
                asset_class=asset_class,
                clock=clock,
                start=start_date,
                end=end_date,
                instrument_ids=[iid],
                adj=AdjType.NONE,
            ).sort("trade_date")
        except (OSError, ValueError, LookupError, pl.exceptions.PolarsError) as exc:
            raise AppQueryError(f"technical analysis lake query failed: {exc}") from exc

        # An empty result must carry the same evidence as a populated one.
        snapshot_id = technical_bar_version(self._lake_market, dataset_key)
        if snapshot.source_snapshot_ids != (snapshot_id,):
            raise AppQueryError("行情版本已变化。请按原业务时间重新读取")
        if frame.is_empty():
            return ()

        adj_col = "adj_factor"
        bars: list[TechnicalBar] = []
        for row in frame.iter_rows(named=True):
            raw_day = row["trade_date"]
            day = (
                raw_day
                if isinstance(raw_day, date)
                else date.fromisoformat(str(raw_day)[:10])
            )
            occurred = datetime.combine(day, time(15), tzinfo=_SHANGHAI).astimezone(UTC)
            if occurred > context.as_of:
                continue

            open_p = _finite_non_negative(row.get("open"), default=-1.0)
            high_p = _finite_non_negative(row.get("high"), default=-1.0)
            low_p = _finite_non_negative(row.get("low"), default=-1.0)
            close_p = _finite_non_negative(row.get("close"), default=-1.0)
            if (
                open_p is None
                or high_p is None
                or low_p is None
                or close_p is None
                or min(open_p, high_p, low_p, close_p) <= 0.0
            ):
                continue
            volume = _finite_non_negative(row.get("volume"), default=0.0) or 0.0
            turnover = _finite_non_negative(row.get("amount"), default=0.0) or 0.0
            raw_adj = row.get(adj_col)
            adj_val = (
                float(str(raw_adj))
                if raw_adj is not None
                and not isinstance(raw_adj, bool)
                and isfinite(float(str(raw_adj)))
                and float(str(raw_adj)) > 0.0
                else 1.0
            )
            suspended = (
                bool(row["is_suspended"])
                if "is_suspended" in row and row["is_suspended"] is not None
                else volume <= 0.0
            )
            bars.append(
                TechnicalBar(
                    occurred_at=occurred,
                    knowledge_at=occurred,
                    publication_at=occurred,
                    source_snapshot_id=snapshot_id,
                    open=open_p,
                    high=max(high_p, open_p, close_p),
                    low=min(low_p, open_p, close_p),
                    close=close_p,
                    volume=volume,
                    turnover=turnover,
                    adjustment_factor=adj_val,
                    suspended=suspended,
                )
            )
        return tuple(bars)
