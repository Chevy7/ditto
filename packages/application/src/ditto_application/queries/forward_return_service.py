"""Offline evaluation forward-return labels over Tier 1 Parquet Lake."""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

import orjson
import polars as pl
from ditto_data.services.market_types import AdjType
from ditto_features.evaluation.research_labels import priced_forward_return
from ditto_features.evaluation.sample import (
    FactorDailyCoverage,
    FactorEvaluationSample,
    FactorLabelExclusion,
)
from ditto_features.materialization.time_evidence import section_membership_refused
from ditto_kernel.query_clock import POST_CLOSE, QueryClock
from ditto_platform.foundation import get_environment

from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.published_history import open_trading_schedule

__all__ = ["ForwardReturnOptions", "ForwardReturnService"]

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _decision_close() -> pl.Expr:
    """UTC close timestamp (15:00 Asia/Shanghai) for each ``trade_date`` row."""
    return (
        pl.col("trade_date")
        .cast(pl.Datetime("us"))
        .dt.replace_time_zone("Asia/Shanghai")
        + pl.duration(hours=15)
    ).dt.convert_time_zone("UTC")


@dataclass(frozen=True, slots=True)
class ForwardReturnOptions:
    """Configuration options for :class:`ForwardReturnService`."""

    asset_class: Literal["stock", "etf"] = "stock"
    data_version_id: str | None = None
    clock: QueryClock | None = None
    saved_diagnostics: bool = False
    cross_section: bool = False
    decision_window: tuple[date | None, date | None] = (None, None)


class ForwardReturnService:
    """Compute PIT-safe forward-return labels from Tier 1 Lake + Tier 2 Calendar."""

    def __init__(
        self,
        *,
        lake_market: LakeMarketReader,
        factor_frame: pl.DataFrame,
        options: ForwardReturnOptions | None = None,
    ) -> None:
        cfg = options or ForwardReturnOptions()
        self._lake_market = lake_market
        self.asset_class: Literal["stock", "etf"] = cfg.asset_class
        self._dataset_key = (
            "etf_bars_nav_daily" if cfg.asset_class == "etf" else "eq_bars_daily"
        )
        self._version_id = cfg.data_version_id or lake_market.version_id(
            self._dataset_key
        )
        self._saved_diagnostics = cfg.saved_diagnostics
        self._cross_section = cfg.cross_section

        normalized = factor_frame.with_columns(
            pl.col("trade_date").cast(pl.Date),
            pl.col("instrument_id").cast(pl.Int64),
        )
        self._factor_frame = normalized

        min_factor_date = (
            normalized["trade_date"].min() if not normalized.is_empty() else None
        )
        max_factor_date = (
            normalized["trade_date"].max() if not normalized.is_empty() else None
        )
        resolved_clock = cfg.clock or lake_market.resolve_clock(
            self._dataset_key,
            as_of_date=max_factor_date if isinstance(max_factor_date, date) else None,
        )
        if resolved_clock is None:
            raise AppQueryError(
                f"Cannot resolve QueryClock for forward returns ({self._dataset_key})"
            )
        self._clock = resolved_clock
        self._cutoff_dt = datetime.combine(
            resolved_clock.as_of_date,
            time(15, 0) if resolved_clock.phase == "POST_CLOSE" else time(9, 0),
            tzinfo=_SHANGHAI,
        ).astimezone(UTC)

        start_win, end_win = cfg.decision_window
        fallback_start = (
            min_factor_date
            if isinstance(min_factor_date, date)
            else resolved_clock.as_of_date
        )
        cal_start = (
            min(start_win, fallback_start)
            if isinstance(start_win, date)
            else fallback_start
        )
        cal_end = max(
            end_win or resolved_clock.as_of_date,
            max_factor_date
            if isinstance(max_factor_date, date)
            else resolved_clock.as_of_date,
            resolved_clock.as_of_date,
        )
        self._window_start = cal_start
        self._window_end = cal_end

        calendar = lake_market.calendar(cal_start, cal_end)
        self._schedule = open_trading_schedule(
            calendar, cal_start.isoformat(), cal_end.isoformat()
        ).with_columns(pl.col("trade_date").str.to_date())

        self._label_cache: (
            tuple[tuple[date, date, int, AdjType], pl.DataFrame] | None
        ) = None
        if (
            self._cross_section
            and not normalized.is_empty()
            and normalized.select(section_membership_refused(normalized.columns)).item()
        ):
            raise AppQueryError(
                "cross-sectional factor has unqualified input membership",
                details={"reason": "MEMBERSHIP_EVIDENCE_MISSING"},
            )

        self.candidate_frame = self._align_cross_sections(normalized)
        self.factor_frame = self.candidate_frame.filter(pl.col("value").is_finite())
        if "effective_date" in self.factor_frame.columns:
            self.factor_frame = self.factor_frame.drop("effective_date")

    def _align_cross_sections(self, frame: pl.DataFrame) -> pl.DataFrame:
        """
        Move each complete cross-section to its first legal decision close.

        When ``availability_time`` is present, every cross-section is aligned
        strictly forward to the first open session close strictly after the
        section's maximum ``availability_time`` (preventing same-close look-ahead).
        """
        if frame.is_empty():
            return frame.sort(["trade_date", "instrument_id"])
        if "availability_time" not in frame.columns:
            open_set = self._schedule.select("trade_date")
            return frame.join(open_set, on="trade_date", how="semi").sort(
                ["trade_date", "instrument_id"]
            )
        dtype = frame.schema.get("availability_time")
        if not isinstance(dtype, pl.Datetime) or dtype.time_zone is None:
            raise AppQueryError("factor availability requires an aware timestamp")
        sessions = self._schedule.select(
            pl.col("trade_date").alias("decision_date"),
            _decision_close().alias("decision_time"),
        ).filter(pl.col("decision_time") <= self._cutoff_dt)
        if sessions.is_empty():
            return frame.head(0)

        avail_col = (
            pl.col("availability_time")
            .dt.convert_time_zone("UTC")
            .dt.cast_time_unit("us")
        )
        per_day = (
            frame.select("trade_date", avail_col.alias("_avail"))
            .group_by("trade_date")
            .agg(
                pl.col("_avail").null_count().alias("_nulls"),
                pl.col("_avail").max().alias("_max_avail"),
            )
        )
        if int(per_day["_nulls"].sum()) > 0:
            raise AppQueryError("eligible factor availability must be complete")

        ready = per_day.select(
            "trade_date",
            pl.max_horizontal(
                pl.col("_max_avail") + pl.duration(microseconds=1),
                pl.col("trade_date")
                .cast(pl.Datetime("us"))
                .dt.replace_time_zone("Asia/Shanghai")
                .dt.convert_time_zone("UTC"),
            ).alias("_ready"),
        ).sort("_ready")
        mapping = (
            ready.join_asof(
                sessions.sort("decision_time"),
                left_on="_ready",
                right_on="decision_time",
                strategy="forward",
            )
            .drop_nulls("decision_date")
            .filter(
                pl.col("trade_date") == pl.col("trade_date").max().over("decision_date")
            )
            .sort("decision_date")
            .filter(pl.col("trade_date") == pl.col("trade_date").cum_max())
        )
        if mapping.is_empty():
            return frame.head(0)
        return (
            frame.join(mapping.select("trade_date", "decision_date"), on="trade_date")
            .rename({"trade_date": "effective_date", "decision_date": "trade_date"})
            .sort(["trade_date", "instrument_id"])
        )

    def _eligible_counts(self, first: date, last: date) -> pl.DataFrame | None:
        """Count active listed instruments of ``asset_class`` per open session."""
        instruments = self._lake_market.reference_store.list_instruments(
            asset_class=self.asset_class
        )
        if not instruments:
            return None
        sessions = self._schedule.filter(
            pl.col("trade_date").is_between(first, last)
            & (_decision_close() <= self._cutoff_dt)
        )
        if sessions.is_empty():
            return pl.DataFrame(
                schema={"trade_date": pl.Date, "eligible_count": pl.UInt32}
            )
        days = sessions["trade_date"].to_list()
        counts = [
            sum(
                1
                for inst in instruments
                if (inst.list_date is None or inst.list_date <= day)
                and (inst.delist_date is None or day < inst.delist_date)
            )
            for day in days
        ]
        return pl.DataFrame(
            {"trade_date": days, "eligible_count": counts},
            schema={"trade_date": pl.Date, "eligible_count": pl.UInt32},
        )

    def align_factor(self, frame: pl.DataFrame) -> pl.DataFrame:
        """Align factor rows to their first legal decision close with finite values."""
        normalized = frame.with_columns(
            pl.col("trade_date").cast(pl.Date),
            pl.col("instrument_id").cast(pl.Int64),
        )
        aligned = self._align_cross_sections(normalized).filter(
            pl.col("value").is_finite()
        )
        if "effective_date" in aligned.columns:
            aligned = aligned.drop("effective_date")
        return aligned.sort(["trade_date", "instrument_id"])

    def label_sessions(self, holding_period: int) -> pl.DataFrame:
        """Map each session D to its exit session D+H within the QueryClock cutoff."""
        exit_visible = (
            pl.col("exit_date") <= self._clock.as_of_date
            if self._clock.phase == POST_CLOSE
            else pl.col("exit_date") < self._clock.as_of_date
        )
        return (
            self._schedule.with_row_index("session_ordinal")
            .with_columns(
                pl.col("trade_date").shift(-holding_period).alias("exit_date")
            )
            .filter(pl.col("exit_date").is_not_null() & exit_visible)
            .select("trade_date", "exit_date", "session_ordinal")
        )

    def diagnostic_dates(self, holding_period: int) -> pl.DataFrame:
        """Keep mature decision dates present in the candidate frame."""
        return (
            self.label_sessions(holding_period)
            .select("trade_date")
            .join(
                self.candidate_frame.select("trade_date"),
                on="trade_date",
                how="semi",
            )
        )

    def sample(
        self, start: str, end: str, holding_period: int, *, adj: str = "none"
    ) -> tuple[
        FactorEvaluationSample, tuple[str, ...], tuple[FactorLabelExclusion, ...] | None
    ]:
        """Describe candidate coverage and forward-return label exclusions."""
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
            .join(
                self._labels(self.asset_class, start, end, holding_period, adj),
                on=["trade_date", "instrument_id"],
                how="left",
                validate="1:1",
            )
            .sort("trade_date", "instrument_id")
        )
        digest = hashlib.sha256()
        keys = candidates.select(
            "trade_date",
            "instrument_id",
            "missing",
            "finite",
            "exit_date",
            "forward_return",
        )
        for batch in keys.iter_slices(n_rows=16_384):
            digest.update(orjson.dumps(batch.rows(), option=orjson.OPT_APPEND_NEWLINE))

        ids = candidates["instrument_id"].unique().to_list()
        ts_map = self._lake_market.reference_store.get_ts_codes_by_ids(ids)
        finite = int(candidates["finite"].sum())
        missing = int(candidates["missing"].sum())
        labeled = (
            candidates["forward_return"].len()
            - candidates["forward_return"].null_count()
        )
        immature = candidates.filter(
            pl.col("finite") & pl.col("exit_date").is_null()
        ).height
        exclusions = (
            self._label_exclusions(candidates) if self._saved_diagnostics else None
        )
        eligible = self._eligible_counts(first, last)
        if eligible is not None and not candidates.is_empty():
            cand_dates = candidates.select("trade_date").unique()
            eligible_used = eligible.join(cand_dates, on="trade_date", how="semi")
            eligible_total = max(
                int(eligible_used["eligible_count"].sum()), candidates.height
            )
        else:
            eligible_used = None
            eligible_total = candidates.height
        return (
            FactorEvaluationSample(
                asset_class=self.asset_class,
                scope_key=self._dataset_key,
                source="lake_v2",
                source_observations=(self._version_id,),
                knowledge_cutoff=self._cutoff_dt,
                sample_hash=digest.hexdigest(),
                instrument_count=len(ids),
                candidate_count=candidates.height,
                valid_value_count=finite,
                labeled_count=labeled,
                null_value_count=missing,
                nonfinite_value_count=candidates.height - finite - missing,
                unaligned_count=0,
                eligible_count=eligible_total,
                missing_row_count=max(0, eligible_total - candidates.height),
                immature_label_count=immature,
                unpriced_label_count=finite - immature - labeled,
                daily_coverage=self._daily_coverage(
                    candidates, eligible_used, exclusions
                )
                if exclusions is not None
                else None,
            ),
            tuple(sorted(ts_map.get(iid, str(iid)) for iid in ids)),
            exclusions,
        )

    @staticmethod
    def _daily_coverage(
        candidates: pl.DataFrame,
        eligible: pl.DataFrame | None,
        exclusions: tuple[FactorLabelExclusion, ...],
    ) -> tuple[FactorDailyCoverage, ...]:
        measured = candidates.group_by("trade_date").agg(
            pl.len().alias("candidate_count"),
            pl.col("finite").sum().alias("valid_value_count"),
            pl.col("forward_return").is_not_null().sum().alias("labeled_count"),
            (pl.col("finite") & pl.col("exit_date").is_null())
            .sum()
            .alias("immature_label_count"),
        )
        if eligible is not None and not eligible.is_empty():
            daily = (
                eligible.join(measured, on="trade_date", how="left", validate="1:1")
                .fill_null(0)
                .with_columns(
                    pl.max_horizontal(
                        pl.col("eligible_count"), pl.col("candidate_count")
                    ).alias("eligible_count"),
                    (
                        pl.col("valid_value_count")
                        - pl.col("labeled_count")
                        - pl.col("immature_label_count")
                    ).alias("unpriced_label_count"),
                )
                .sort("trade_date")
            )
        else:
            daily = measured.with_columns(
                pl.col("candidate_count").alias("eligible_count"),
                (
                    pl.col("valid_value_count")
                    - pl.col("labeled_count")
                    - pl.col("immature_label_count")
                ).alias("unpriced_label_count"),
            ).sort("trade_date")
        untradable: Counter[date] = Counter()
        for group in exclusions:
            if group.reason in ("entry_suspended", "exit_suspended", "exit_delisted"):
                untradable[group.trade_date] += len(group.instrument_ids)
        return tuple(
            FactorDailyCoverage.model_validate(
                {**row, "nontradable_label_count": untradable[row["trade_date"]]}
            )
            for row in daily.iter_rows(named=True)
        )

    def compute(
        self,
        asset_class: str,
        start: str,
        end: str,
        holding_period: int = 5,
        adj: str = "none",
    ) -> pl.DataFrame:
        """Compute Close[D+H]/Close[D]-1 on the Tier 2 trading calendar."""
        return (
            self._labels(asset_class, start, end, holding_period, adj)
            .drop_nulls("forward_return")
            .select("instrument_id", "trade_date", "forward_return")
        )

    def _labels(
        self, asset_class: str, start: str, end: str, holding_period: int, adj: str
    ) -> pl.DataFrame:
        if get_environment().is_production and not self._saved_diagnostics:
            raise AppQueryError(
                "forward_return_service.compute() not available in production "
                + "(uses look-ahead data)"
            )
        if asset_class != self.asset_class:
            raise AppQueryError("label asset class differs from Lake v2 scope")
        if type(holding_period) is not int or holding_period < 1:
            raise AppQueryError("holding_period must be a positive integer")
        adjustment = AdjType(adj)
        start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
        if start_date > end_date:
            raise AppQueryError("label window start exceeds end")
        key = (start_date, end_date, holding_period, adjustment)
        cached = self._label_cache
        if cached is not None and cached[0] == key:
            rows = cached[1]
        else:
            rows = self._mature_labels(*key)
            self._label_cache = (key, rows)
        if not self._saved_diagnostics and rows["forward_return"].null_count():
            raise AppQueryError(
                "Lake v2 label price missing or invalid at an exact session"
            )
        return rows

    def _mature_labels(
        self, start_date: date, end_date: date, holding_period: int, adjustment: AdjType
    ) -> pl.DataFrame:
        dates = self.label_sessions(holding_period).filter(
            pl.col("trade_date").is_between(start_date, end_date)
        )
        candidates = self.factor_frame.select("instrument_id", "trade_date").join(
            dates, on="trade_date"
        )
        if candidates.is_empty():
            return pl.DataFrame(
                schema={
                    "instrument_id": pl.Int64,
                    "trade_date": pl.Date,
                    "forward_return": pl.Float64,
                    "entry_priced": pl.Boolean,
                    "exit_priced": pl.Boolean,
                    "entry_quote": pl.Boolean,
                    "exit_quote": pl.Boolean,
                }
            )
        ids = tuple(sorted(candidates["instrument_id"].unique().to_list()))
        max_exit = dates["exit_date"].max()
        end_bound = max_exit if isinstance(max_exit, date) else end_date
        prices = self._label_prices(ids, start_date, end_bound, adjustment)
        result = candidates.join(
            prices, on=["instrument_id", "trade_date"], how="left", validate="1:1"
        ).join(
            prices.rename(
                {
                    "trade_date": "exit_date",
                    "price": "exit_price",
                    "entry_quote": "exit_quote",
                }
            ),
            on=["instrument_id", "exit_date"],
            how="left",
            validate="m:1",
        )
        return result.select(
            "instrument_id",
            "trade_date",
            pl.col("entry_quote").fill_null(False),
            pl.col("exit_quote").fill_null(False),
            (pl.col("price").is_finite() & (pl.col("price") > 0))
            .fill_null(False)
            .alias("entry_priced"),
            (pl.col("exit_price").is_finite() & (pl.col("exit_price") > 0))
            .fill_null(False)
            .alias("exit_priced"),
            priced_forward_return(pl.col("price"), pl.col("exit_price")).alias(
                "forward_return"
            ),
        )

    def _label_exclusions(
        self, candidates: pl.DataFrame
    ) -> tuple[FactorLabelExclusion, ...]:
        rejected = candidates.filter(
            pl.col("finite") & pl.col("forward_return").is_null()
        )
        if rejected.is_empty():
            return ()
        mature = rejected.drop_nulls("exit_date")
        suspended = self._suspended_endpoints(mature)
        for date_column, label in (
            ("trade_date", "entry_suspended"),
            ("exit_date", "exit_suspended"),
        ):
            rejected = rejected.join(
                suspended.rename({"trade_date": date_column}).with_columns(
                    pl.lit(True).alias(label)
                ),
                on=["instrument_id", date_column],
                how="left",
                validate="m:1",
            )
        ids = rejected["instrument_id"].unique().to_list()
        masters = self._lake_market.reference_store.list_instruments(instrument_ids=ids)
        delisting_dates = {
            row.instrument_id: row.delist_date
            for row in masters
            if row.delist_date is not None
        }
        delist = pl.col("instrument_id").replace_strict(
            delisting_dates, default=None, return_dtype=pl.Date
        )
        groups = (
            rejected.with_columns(
                pl.when(pl.col("exit_date").is_null())
                .then(pl.lit("immature"))
                .when(pl.col("entry_suspended").fill_null(False))
                .then(pl.lit("entry_suspended"))
                .when(~pl.col("entry_priced").fill_null(False))
                .then(pl.lit("entry_unpriced"))
                .when(pl.col("exit_date") >= delist)
                .then(pl.lit("exit_delisted"))
                .when(pl.col("exit_suspended").fill_null(False))
                .then(pl.lit("exit_suspended"))
                .when(~pl.col("exit_priced").fill_null(False))
                .then(pl.lit("exit_unpriced"))
                .otherwise(pl.lit("invalid_return"))
                .alias("reason")
            )
            .group_by("trade_date", "exit_date", "reason")
            .agg(pl.col("instrument_id").sort().alias("instrument_ids"))
            .sort("trade_date", "exit_date", "reason")
        )
        return tuple(
            FactorLabelExclusion.model_validate(row) for row in groups.to_dicts()
        )

    def _suspended_endpoints(self, mature: pl.DataFrame) -> pl.DataFrame:
        empty = pl.DataFrame(schema={"instrument_id": pl.Int64, "trade_date": pl.Date})
        if mature.is_empty():
            return empty
        min_d = mature["trade_date"].min()
        max_d = mature["exit_date"].max()
        if not isinstance(min_d, date) or not isinstance(max_d, date):
            return empty
        ids = tuple(sorted(mature["instrument_id"].unique().to_list()))
        bars = self._lake_market.bars(
            asset_class=self.asset_class,
            clock=self._clock,
            start=min_d,
            end=max_d,
            instrument_ids=ids,
            adj=AdjType.NONE,
        )
        if bars.is_empty():
            return empty
        if "is_suspended" in bars.columns:
            return bars.filter(pl.col("is_suspended").fill_null(False)).select(
                "instrument_id", "trade_date"
            )
        return bars.filter(pl.col("volume").fill_null(0.0) <= 0.0).select(
            "instrument_id", "trade_date"
        )

    def _label_prices(
        self,
        instrument_ids: tuple[int, ...],
        start: date,
        end: date,
        adjustment: AdjType,
    ) -> pl.DataFrame:
        unavailable = AppQueryError(
            f"unable to load label prices from Lake v2 ({self._dataset_key})",
            details={
                "reason": "LABEL_INPUT_UNAVAILABLE",
                "dataset": self._dataset_key,
                "data_version_id": self._version_id,
            },
        )
        try:
            frame = self._lake_market.bars(
                asset_class=self.asset_class,
                clock=self._clock,
                start=start,
                end=end,
                instrument_ids=instrument_ids,
                adj=adjustment,
            )
        except (OSError, ValueError, LookupError, pl.exceptions.PolarsError) as error:
            raise unavailable from error

        if frame.is_empty():
            return pl.DataFrame(
                schema={
                    "instrument_id": pl.Int64,
                    "trade_date": pl.Date,
                    "price": pl.Float64,
                    "entry_quote": pl.Boolean,
                }
            )
        if "is_suspended" in frame.columns:
            frame = frame.filter(~pl.col("is_suspended").fill_null(False))
        return frame.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("close").cast(pl.Float64).alias("price"),
            pl.lit(True).alias("entry_quote"),
        )
