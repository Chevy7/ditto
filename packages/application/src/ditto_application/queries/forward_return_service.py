"""Offline evaluation labels over one fixed canonical publication."""

from __future__ import annotations

from datetime import date

import polars as pl
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_data.services.market_adjustment import adjust_retained_bars
from ditto_data.services.market_types import AdjType
from ditto_platform.foundation import get_environment

from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import (
    PublishedHistoryScope,
    open_trading_schedule,
    visible_daily_facts,
)


class ForwardReturnService:
    """Use complete sessions for labels, and actual availability for signal dates."""

    def __init__(
        self,
        *,
        canonical: CanonicalDataService,
        publication: BoundPublication,
        factor_frame: pl.DataFrame,
    ) -> None:
        self._canonical = canonical
        self._publication = publication
        self._scope = PublishedHistoryScope.model_validate(
            publication.manifest.inputs.context
        )
        calendar = canonical.read(publication, "calendar")
        self._schedule = open_trading_schedule(
            calendar, self._scope.start.isoformat(), self._scope.end.isoformat()
        ).with_columns(pl.col("trade_date").str.to_date())
        self.factor_frame = self.align_factor(factor_frame)

    def align_factor(self, frame: pl.DataFrame) -> pl.DataFrame:
        """
        Move each complete cross-section to its first usable session close.

        If delayed cross-sections land on the same session, use the latest
        effective cross-section as a whole, never a mixture of their members.
        """
        self._canonical.assert_usable(self._publication.version_id)
        dtype = frame.schema.get("availability_time")
        if not isinstance(dtype, pl.Datetime) or dtype.time_zone is None:
            raise AppQueryError("factor availability requires an aware timestamp")
        frame = frame.with_columns(pl.col("trade_date").cast(pl.Date))
        if frame["availability_time"].null_count():
            raise AppQueryError("factor availability must be complete")
        sessions = self._schedule.select(
            pl.col("trade_date").alias("decision_date"),
            _close_time().alias("decision_time"),
        )
        ready = (
            frame.group_by("trade_date")
            .agg(
                pl.col("availability_time")
                .max()
                .dt.convert_time_zone("UTC")
                .alias("ready")
            )
            .with_columns(
                pl.max_horizontal("ready", _close_time() - pl.duration(hours=15)).alias(
                    "ready"
                )
            )
        )
        mapping = (
            ready.sort("ready")
            .join_asof(
                sessions.sort("decision_time"),
                left_on="ready",
                right_on="decision_time",
                strategy="forward",
                allow_exact_matches=False,
            )
            .drop_nulls("decision_date")
            .filter(
                pl.col("trade_date") == pl.col("trade_date").max().over("decision_date")
            )
            .sort("decision_date")
            .filter(pl.col("trade_date") == pl.col("trade_date").cum_max())
        )
        result = (
            frame.filter(pl.col("value").is_finite())
            .join(mapping.select("trade_date", "decision_date"), on="trade_date")
            .drop("trade_date")
            .rename({"decision_date": "trade_date"})
            .sort(["trade_date", "instrument_id"])
        )
        self._canonical.assert_usable(self._publication.version_id)
        return result

    def compute(
        self,
        asset_class: str,
        start: str,
        end: str,
        holding_period: int = 5,
        adj: str = "none",
    ) -> pl.DataFrame:
        """
        Close[D+T]/close[D]-1, with D+T counted on the published calendar.

        Unmatured tail sessions have no label. A mature label missing either
        endpoint is refused instead of silently extending its holding period.
        """
        if get_environment().is_production:
            raise AppQueryError(
                "forward_return_service.compute() not available in production "
                + "(uses look-ahead data)"
            )
        if asset_class != self._scope.asset_class:
            raise AppQueryError("label asset class differs from canonical scope")
        if type(holding_period) is not int or holding_period < 1:
            raise AppQueryError("holding_period must be a positive integer")
        adjustment = AdjType(adj)
        start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
        if not self._scope.start <= start_date <= end_date <= self._scope.end:
            raise AppQueryError("label window exceeds canonical coverage")
        dates = (
            self._schedule.with_columns(
                pl.col("trade_date").shift(-holding_period).alias("exit_date")
            )
            .filter(pl.col("trade_date").is_between(start_date, end_date))
            .drop_nulls("exit_date")
        )
        candidates = self.factor_frame.select("instrument_id", "trade_date").join(
            dates, on="trade_date"
        )
        if candidates.is_empty():
            self._canonical.assert_usable(self._publication.version_id)
            return pl.DataFrame(
                schema={
                    "instrument_id": pl.Int64,
                    "trade_date": pl.Date,
                    "forward_return": pl.Float64,
                }
            )
        ids = tuple(sorted(candidates["instrument_id"].unique().to_list()))
        query = CanonicalRead(
            start=start_date,
            end=date.fromisoformat(str(dates["exit_date"].max())),
            instrument_ids=ids,
        )
        cutoff = self._publication.manifest.inputs.source_cutoff
        bars = visible_daily_facts(
            self._canonical.read(self._publication, f"{asset_class}_daily", query),
            cutoff,
        )
        if adjustment != AdjType.NONE:
            factors = self._canonical.read(
                self._publication,
                "adj_factor" if asset_class == "stock" else "fund_adj",
                query,
            )
            bars = adjust_retained_bars(
                bars, visible_daily_facts(factors, cutoff), adj=adjustment, asof=None
            )
        prices = bars.select("instrument_id", "trade_date", "close")
        result = candidates.join(
            prices, on=["instrument_id", "trade_date"], how="left", validate="1:1"
        ).join(
            prices.rename({"trade_date": "exit_date", "close": "exit_close"}),
            on=["instrument_id", "exit_date"],
            how="left",
            validate="m:1",
        )
        if result.filter(
            pl.any_horizontal(
                pl.col("close", "exit_close").is_null()
                | ~pl.col("close", "exit_close").is_finite()
                | (pl.col("close", "exit_close") <= 0)
            )
        ).height:
            raise AppQueryError(
                "canonical label price missing or invalid at an exact session"
            )
        self._canonical.assert_usable(self._publication.version_id)
        return result.select(
            "instrument_id",
            "trade_date",
            (pl.col("exit_close") / pl.col("close") - 1).alias("forward_return"),
        )


def _close_time() -> pl.Expr:
    return (
        pl.col("trade_date").cast(pl.Datetime).dt.replace_time_zone("Asia/Shanghai")
        + pl.duration(hours=15)
    ).dt.convert_time_zone("UTC")
