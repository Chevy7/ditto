"""Offline evaluation labels over one fixed canonical publication."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import orjson
import polars as pl
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_data.services.market_adjustment import adjust_retained_bars
from ditto_data.services.market_types import AdjType
from ditto_features.evaluation.sample import FactorEvaluationSample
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
        saved_diagnostics: bool = False,
    ) -> None:
        self._canonical = canonical
        self._publication = publication
        self._saved_diagnostics = saved_diagnostics
        self._scope = PublishedHistoryScope.model_validate(
            publication.manifest.inputs.context
        )
        calendar = canonical.read(publication, "calendar")
        self._schedule = open_trading_schedule(
            calendar, self._scope.start.isoformat(), self._scope.end.isoformat()
        ).with_columns(pl.col("trade_date").str.to_date())
        self.asset_class: Literal["stock", "etf"] = self._scope.asset_class
        self._factor_frame = factor_frame
        self._membership = _membership_frame(self._scope)
        aligned = self._align_cross_sections(factor_frame)
        self._aligned_dates = aligned.select(
            pl.col("effective_date").alias("trade_date")
        ).unique()
        self.candidate_frame = self._select_decision_members(aligned)
        self.factor_frame = self.candidate_frame.filter(
            pl.col("value").is_finite()
        ).drop("effective_date")

    def align_factor(self, frame: pl.DataFrame) -> pl.DataFrame:
        """Return finite factor values at their first usable decision close."""
        return (
            self._select_decision_members(self._align_cross_sections(frame))
            .filter(pl.col("value").is_finite())
            .drop("effective_date")
        )

    def _align_cross_sections(self, frame: pl.DataFrame) -> pl.DataFrame:
        """
        Move each complete cross-section to its first usable session close.

        If delayed cross-sections land on the same session, use the latest
        effective cross-section as a whole, never a mixture of their members.
        """
        self._canonical.assert_usable(self._publication.version_id)
        dtype = frame.schema.get("availability_time")
        if not isinstance(dtype, pl.Datetime) or dtype.time_zone is None:
            raise AppQueryError("factor availability requires an aware timestamp")
        frame = frame.with_columns(
            pl.col("trade_date").cast(pl.Date), pl.col("instrument_id").cast(pl.Int64)
        )
        if frame["availability_time"].null_count():
            raise AppQueryError("factor availability must be complete")
        sessions = self._schedule.select(
            pl.col("trade_date").alias("decision_date"),
            _close_time().alias("decision_time"),
        ).filter(
            pl.col("decision_time") <= self._publication.manifest.inputs.source_cutoff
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
        return (
            frame.join(mapping.select("trade_date", "decision_date"), on="trade_date")
            .rename({"trade_date": "effective_date", "decision_date": "trade_date"})
            .sort(["trade_date", "instrument_id"])
        )

    def _select_decision_members(self, aligned: pl.DataFrame) -> pl.DataFrame:
        """Apply half-open membership at each aligned session close."""
        active = (
            aligned.select("instrument_id", "trade_date")
            .join(self._membership, on="instrument_id")
            .filter(
                (pl.col("effective_from") <= pl.col("trade_date"))
                & (
                    pl.col("effective_to").is_null()
                    | (pl.col("trade_date") < pl.col("effective_to"))
                )
                & (pl.col("known_at").is_null() | (pl.col("known_at") <= _close_time()))
            )
            .select("instrument_id", "trade_date")
            .unique()
        )
        self._canonical.assert_usable(self._publication.version_id)
        return aligned.join(
            active,
            on=["instrument_id", "trade_date"],
            how="semi",
            maintain_order="left",
        )

    def label_sessions(self, holding_period: int) -> pl.DataFrame:
        """D and D+H exact closes within the publication's information cutoff."""
        cutoff = self._publication.manifest.inputs.source_cutoff
        return (
            self._schedule.with_columns(
                pl.col("trade_date").shift(-holding_period).alias("exit_date"),
                _close_time().shift(-holding_period).alias("exit_time"),
            )
            .filter(pl.col("exit_time") <= cutoff)
            .select("trade_date", "exit_date")
        )

    def sample(
        self, start: str, end: str, holding_period: int
    ) -> tuple[FactorEvaluationSample, tuple[str, ...]]:
        """Describe the exact aligned candidates and the subset used for labels."""
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        candidates = (
            self.candidate_frame.filter(pl.col("trade_date").is_between(first, last))
            .select(
                "trade_date",
                "instrument_id",
                pl.col("value").is_null().alias("missing"),
                pl.col("value").is_finite().fill_null(False).alias("finite"),
            )
            .join(self.label_sessions(holding_period), on="trade_date", how="left")
            .sort("trade_date", "instrument_id")
        )
        digest = hashlib.sha256()
        keys = candidates.select(
            "trade_date", "instrument_id", "missing", "finite", "exit_date"
        )
        for batch in keys.iter_slices(n_rows=16_384):
            digest.update(orjson.dumps(batch.rows(), option=orjson.OPT_APPEND_NEWLINE))
        ids = candidates["instrument_id"].unique().to_list()
        tickers = {
            instrument_id: ticker
            for ticker, instrument_id in (
                self._scope.benchmark_ids | self._scope.ticker_ids
            ).items()
        }
        finite = int(candidates["finite"].sum())
        missing = int(candidates["missing"].sum())
        labeled = candidates.filter(
            pl.col("finite") & pl.col("exit_date").is_not_null()
        )
        unaligned = (
            self._factor_frame.with_columns(pl.col("trade_date").cast(pl.Date))
            .filter(pl.col("trade_date").is_between(first, last))
            .join(
                self._aligned_dates,
                on="trade_date",
                how="anti",
            )
            .height
        )
        inputs = self._publication.manifest.inputs
        return FactorEvaluationSample(
            asset_class=self.asset_class,
            scope_key=inputs.scope_key,
            source=self._scope.source,
            source_observations=inputs.source_observations,
            knowledge_cutoff=inputs.source_cutoff,
            sample_hash=digest.hexdigest(),
            instrument_count=len(ids),
            candidate_count=candidates.height,
            valid_value_count=finite,
            labeled_count=labeled.height,
            null_value_count=missing,
            nonfinite_value_count=candidates.height - finite - missing,
            unaligned_count=unaligned,
        ), tuple(sorted(tickers.get(iid, str(iid)) for iid in ids))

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
        if get_environment().is_production and not self._saved_diagnostics:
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
        dates = self.label_sessions(holding_period).filter(
            pl.col("trade_date").is_between(start_date, end_date)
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
        labels = result.select(
            "instrument_id",
            "trade_date",
            (pl.col("exit_close") / pl.col("close") - 1).alias("forward_return"),
        )
        if not labels["forward_return"].is_finite().all():
            raise AppQueryError("canonical forward label is not finite")
        self._canonical.assert_usable(self._publication.version_id)
        return labels


def _close_time() -> pl.Expr:
    return (
        pl.col("trade_date").cast(pl.Datetime).dt.replace_time_zone("Asia/Shanghai")
        + pl.duration(hours=15)
    ).dt.convert_time_zone("UTC")


def _membership_frame(scope: PublishedHistoryScope) -> pl.DataFrame:
    """Read the membership dates and any observation time from the bound version."""
    details = {"reason": "MEMBERSHIP_EVIDENCE_MISSING"}
    if not scope.membership_intervals:
        raise AppQueryError(
            "canonical decision membership evidence is missing", details=details
        )
    rows: list[tuple[int, date, date | None, datetime | None]] = []
    for row in scope.membership_intervals:
        try:
            instrument = int(str(row["instrument_id"]))
            first = date.fromisoformat(str(row["effective_from"]))
            raw_end = row.get("effective_to")
            last = date.fromisoformat(str(raw_end)) if raw_end is not None else None
            observed = row.get("known_at")
            if observed is None and scope.sample_pool.get("universe_type") in (
                "index",
                "sector",
            ):
                raise AppQueryError(
                    "canonical decision membership lacks a disclosure time",
                    details=details,
                )
            known_at = (
                _membership_known_at(str(observed)) if observed is not None else None
            )
            if instrument <= 0 or (last is not None and first >= last):
                raise ValueError("invalid membership interval")
        except (KeyError, ValueError) as exc:
            raise AppQueryError(
                "canonical decision membership evidence is invalid"
            ) from exc
        rows.append((instrument, first, last, known_at))
    roster_ids: set[int] = set()
    for row in scope.roster:
        instrument = row.get("instrument_id")
        if type(instrument) is not int:
            raise AppQueryError(
                "canonical decision membership evidence is invalid", details=details
            )
        roster_ids.add(instrument)
    if not roster_ids or not roster_ids.issubset({row[0] for row in rows}):
        raise AppQueryError(
            "canonical decision membership evidence is incomplete", details=details
        )
    return pl.DataFrame(
        rows,
        schema={
            "instrument_id": pl.Int64,
            "effective_from": pl.Date,
            "effective_to": pl.Date,
            "known_at": pl.Datetime(time_zone="UTC"),
        },
        orient="row",
    )


def _membership_known_at(value: str) -> datetime:
    """A dated disclosure without an hour is usable after that local date."""
    try:
        day = date.fromisoformat(value)
    except ValueError:
        timestamp = datetime.fromisoformat(value)
    else:
        return datetime.combine(
            day + timedelta(days=1), time.min, ZoneInfo("Asia/Shanghai")
        ).astimezone(UTC)
    if timestamp.tzinfo is None:
        raise ValueError("membership disclosure timestamp must be timezone aware")
    return timestamp.astimezone(UTC)
