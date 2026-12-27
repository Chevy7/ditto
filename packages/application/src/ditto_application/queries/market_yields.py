"""PIT-visible sovereign yields and source evidence for Today and Markets."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore, WatermarkStatus
from ditto_data.lake.query_service import LakeQueryService
from ditto_features.market_context.macro_quadrants import (
    cn_yield_points,
    fred_normalized_yield_points,
    normalize_yield_decimal,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort
from ditto_kernel.scalars import finite_float

type YieldDataset = Literal[
    "rate_cn_yield_daily",
    "rate_us_yield_daily",
    "macro_cn_indicator_vintages",
    "macro_us_indicator_vintages",
]


@dataclass(frozen=True, slots=True)
class YieldEvidence:
    """Visible sample bounds and current publication state of the selected source."""

    source: YieldDataset
    first_date: date | None
    last_date: date | None
    observations: int
    status: WatermarkStatus | None
    generation_id: int | None


@dataclass(frozen=True, slots=True)
class YieldSeries:
    points: tuple[tuple[date, float], ...]
    evidence: YieldEvidence

    @property
    def latest(self) -> tuple[date | None, float | None]:
        return self.points[-1] if self.points else (None, None)


class MarketYieldReader:
    """Use the dedicated series when available, otherwise a single vintage source."""

    def __init__(
        self,
        lake: LakeQueryService,
        reference: ReferenceReaderPort,
        catalog: LakeCatalogStore,
    ) -> None:
        self._lake = lake
        self._reference = reference
        self._catalog = catalog

    def _series(
        self, source: YieldDataset, points: Sequence[tuple[date, float]]
    ) -> YieldSeries:
        mark = self._catalog.get_watermark(source)
        return YieldSeries(
            tuple(points),
            YieldEvidence(
                source=source,
                first_date=points[0][0] if points else None,
                last_date=points[-1][0] if points else None,
                observations=len(points),
                status=mark.status if mark else None,
                generation_id=mark.lake_generation_id if mark else None,
            ),
        )

    def _daily(
        self, dataset: YieldDataset, codes: tuple[str, ...], clock: QueryClock
    ) -> list[tuple[date, float]]:
        for code in codes:
            iid = self._reference.resolve_instrument_id(code)
            if iid is None:
                continue
            frame = self._lake.query(dataset, clock=clock, instrument_ids=[iid])
            if frame.is_empty() or "yield_rate" not in frame.columns:
                continue
            rows = frame.select("trade_date", "yield_rate").sort("trade_date")
            points = [
                (day, normalize_yield_decimal(value))
                for day, raw in rows.iter_rows()
                if isinstance(day, date) and (value := finite_float(raw)) is not None
            ]
            if points:
                return points
        return []

    def china(self, clock: QueryClock) -> YieldSeries:
        points = self._daily(
            "rate_cn_yield_daily", ("CN10Y", "CN_BOND_YIELD_10Y"), clock
        )
        if not points:
            macro = self._lake.query("macro_cn_indicator_vintages", clock=clock)
            if fallback := cn_yield_points(macro):
                return self._series("macro_cn_indicator_vintages", fallback)
        return self._series("rate_cn_yield_daily", points)

    def us(self, clock: QueryClock, fred: pl.DataFrame) -> YieldSeries:
        points = self._daily(
            "rate_us_yield_daily", ("US10Y", "DGS10", "US_BOND_YIELD_10Y"), clock
        )
        if not points:
            fallback = fred_normalized_yield_points(
                fred, series_id="DGS10", indicator_codes=("US_BOND_YIELD_10Y",)
            )
            if fallback:
                return self._series("macro_us_indicator_vintages", fallback)
        return self._series("rate_us_yield_daily", points)
