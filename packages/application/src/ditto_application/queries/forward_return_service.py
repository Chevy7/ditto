"""Offline evaluation labels over one fixed canonical publication."""

from __future__ import annotations

import hashlib
from datetime import date
from typing import Literal

import orjson
import polars as pl
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_data.services.market_types import AdjType
from ditto_features.evaluation.research_labels import priced_forward_return
from ditto_features.evaluation.sample import FactorEvaluationSample
from ditto_features.materialization.time_evidence import section_membership_refused
from ditto_platform.foundation import get_environment

from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import (
    PublishedHistoryScope,
    open_trading_schedule,
    visible_daily_facts,
)
from ditto_application.published_membership import (
    active_member_keys,
    assert_aligned_membership,
    decision_close,
    eligible_member_count,
    member_at,
    membership_timeline,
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
        cross_section: bool = False,
        decision_window: tuple[date | None, date | None] = (None, None),
    ) -> None:
        self._canonical = canonical
        self._publication = publication
        self._saved_diagnostics = saved_diagnostics
        self._cross_section = cross_section
        self._scope = PublishedHistoryScope.model_validate(
            publication.manifest.inputs.context
        )
        start, end = decision_window
        self._decision_window = start or self._scope.start, end or self._scope.end
        calendar = canonical.read(publication, "calendar")
        self._schedule = open_trading_schedule(
            calendar, self._scope.start.isoformat(), self._scope.end.isoformat()
        ).with_columns(pl.col("trade_date").str.to_date())
        self.asset_class: Literal["stock", "etf"] = self._scope.asset_class
        self._factor_frame = factor_frame
        self._label_cache: (
            tuple[tuple[date, date, int, AdjType], pl.DataFrame] | None
        ) = None
        self._membership = membership_timeline(self._scope)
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
        sessions = self._schedule.select(
            pl.col("trade_date").alias("decision_date"),
            decision_close().alias("decision_time"),
        ).filter(
            pl.col("decision_time") <= self._publication.manifest.inputs.source_cutoff
        )
        pending = (
            frame.select("trade_date")
            .unique()
            .sort("trade_date")
            .join_asof(
                sessions.sort("decision_date"),
                left_on="trade_date",
                right_on="decision_date",
                strategy="forward",
            )
            .drop_nulls("decision_date")
        )
        rows = frame.select(
            "trade_date",
            "instrument_id",
            pl.col("availability_time")
            .dt.convert_time_zone("UTC")
            .dt.cast_time_unit("us"),
        ).join(self._membership, on="instrument_id")
        accepted: list[pl.DataFrame] = []
        ordered_sessions = sessions.sort("decision_time")
        while not pending.is_empty():
            eligible = rows.join(
                pending.select("trade_date", "decision_time"), on="trade_date"
            ).filter(member_at(pl.col("decision_time")))
            if eligible["availability_time"].null_count():
                raise AppQueryError("eligible factor availability must be complete")
            blockers = (
                eligible.filter(pl.col("availability_time") >= pl.col("decision_time"))
                .group_by("trade_date")
                .agg(
                    pl.min_horizontal(
                        pl.col("availability_time") + pl.duration(microseconds=1),
                        "membership_exit",
                    )
                    .max()
                    .alias("ready")
                )
            )
            accepted.append(
                pending.join(
                    eligible.select("trade_date"), on="trade_date", how="semi"
                ).join(blockers, on="trade_date", how="anti")
            )
            # Every current blocker must either be usable or have left. Recheck
            # the destination, where new arrivals can impose a later cutoff.
            pending = (
                blockers.sort("ready")
                .join_asof(
                    ordered_sessions,
                    left_on="ready",
                    right_on="decision_time",
                    strategy="forward",
                )
                .drop_nulls("decision_date")
                .select("trade_date", "decision_date", "decision_time")
            )
        mapping = (
            (pl.concat(accepted) if accepted else pending)
            .filter(
                pl.col("trade_date") == pl.col("trade_date").max().over("decision_date")
            )
            .sort("decision_date")
            .filter(pl.col("trade_date") == pl.col("trade_date").cum_max())
        )
        if self._cross_section:
            requested = mapping.filter(
                pl.col("decision_date").is_between(*self._decision_window)
            )
            assert_aligned_membership(self._membership, requested)
            if (
                frame.join(requested.select("trade_date"), on="trade_date", how="semi")
                .select(section_membership_refused(frame.columns))
                .item()
            ):
                raise AppQueryError(
                    "cross-sectional factor has unqualified input membership",
                    details={"reason": "MEMBERSHIP_EVIDENCE_MISSING"},
                )
        return (
            frame.join(mapping.select("trade_date", "decision_date"), on="trade_date")
            .rename({"trade_date": "effective_date", "decision_date": "trade_date"})
            .sort(["trade_date", "instrument_id"])
        )

    def _select_decision_members(self, aligned: pl.DataFrame) -> pl.DataFrame:
        """Apply half-open membership at each aligned session close."""
        active = active_member_keys(self._membership, aligned)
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
            self._schedule.with_row_index("session_ordinal")
            .with_columns(
                pl.col("trade_date").shift(-holding_period).alias("exit_date"),
                decision_close().shift(-holding_period).alias("exit_time"),
            )
            .filter(pl.col("exit_time") <= cutoff)
            .select("trade_date", "exit_date", "session_ordinal")
        )

    def diagnostic_dates(self, holding_period: int) -> pl.DataFrame:
        """Keep mature decision dates even when every endpoint lacks a price."""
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
            .join(
                self.compute(self.asset_class, start, end, holding_period, adj),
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
        tickers = {
            instrument_id: ticker
            for ticker, instrument_id in (
                self._scope.benchmark_ids | self._scope.ticker_ids
            ).items()
        }
        finite = int(candidates["finite"].sum())
        missing = int(candidates["missing"].sum())
        labeled = (
            candidates["forward_return"].len()
            - candidates["forward_return"].null_count()
        )
        immature = candidates.filter(
            pl.col("finite") & pl.col("exit_date").is_null()
        ).height
        original = self._factor_frame.select(
            pl.col("trade_date").cast(pl.Date),
            pl.col("instrument_id").cast(pl.Int64),
        ).filter(pl.col("trade_date").is_between(first, last))
        unaligned = (
            active_member_keys(self._membership, original)
            .join(self._aligned_dates, on="trade_date", how="anti")
            .height
        )
        inputs = self._publication.manifest.inputs
        coverage_sessions = self._schedule.filter(
            pl.col("trade_date").is_between(first, last)
            & (decision_close() <= inputs.source_cutoff)
        )
        eligible = eligible_member_count(self._membership, coverage_sessions)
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
            labeled_count=labeled,
            null_value_count=missing,
            nonfinite_value_count=candidates.height - finite - missing,
            unaligned_count=unaligned,
            eligible_count=eligible,
            missing_row_count=eligible - candidates.height,
            immature_label_count=immature,
            unpriced_label_count=finite - immature - labeled,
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

        Unmatured or unpriced rows have no label. Saved diagnostics count the
        excluded rows separately and never extend the holding period.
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
        key = (start_date, end_date, holding_period, adjustment)
        self._canonical.assert_usable(self._publication.version_id)
        cached = self._label_cache
        if cached is not None and cached[0] == key:
            rows = cached[1]
        else:
            rows = self._mature_labels(*key)
            self._label_cache = (key, rows)
        priced = rows.drop_nulls("forward_return")
        if not self._saved_diagnostics and priced.height != rows.height:
            raise AppQueryError(
                "canonical label price missing or invalid at an exact session"
            )
        self._canonical.assert_usable(self._publication.version_id)
        return priced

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
        prices = self._label_prices(query, adjustment)
        result = candidates.join(
            prices, on=["instrument_id", "trade_date"], how="left", validate="1:1"
        ).join(
            prices.rename({"trade_date": "exit_date", "price": "exit_price"}),
            on=["instrument_id", "exit_date"],
            how="left",
            validate="m:1",
        )
        return result.select(
            "instrument_id",
            "trade_date",
            priced_forward_return(pl.col("price"), pl.col("exit_price")).alias(
                "forward_return"
            ),
        )

    def _label_prices(self, query: CanonicalRead, adjustment: AdjType) -> pl.DataFrame:
        bars = self._visible_label_dataset(
            f"{self.asset_class}_daily", query, price_column="close"
        ).rename({"close": "price"})
        if adjustment == AdjType.NONE:
            return bars
        dataset = "adj_factor" if self.asset_class == "stock" else "fund_adj"
        factors = self._visible_label_dataset(dataset, query, price_column="adj_factor")
        factor = pl.col("adj_factor")
        # QFQ and HFQ give the same return: the common baseline cancels.
        return bars.join(
            factors, on=["instrument_id", "trade_date"], how="left", validate="1:1"
        ).select(
            "instrument_id",
            "trade_date",
            pl.when(factor.is_finite() & (factor > 0))
            .then(pl.col("price") * factor)
            .alias("price"),
        )

    def _visible_label_dataset(
        self, dataset: str, query: CanonicalRead, *, price_column: str
    ) -> pl.DataFrame:
        try:
            frame = self._canonical.read(self._publication, dataset, query)
            columns = ("instrument_id", "trade_date", price_column)
            if (
                not set(columns).issubset(frame.columns)
                or not frame.schema[price_column].is_numeric()
            ):
                raise ValueError(
                    f"label frame requires {columns} with numeric {price_column}"
                )
            return visible_daily_facts(
                frame,
                self._publication.manifest.inputs.source_cutoff,
            ).select(*columns)
        except (
            OSError,
            ValueError,
            pl.exceptions.ComputeError,
            pl.exceptions.InvalidOperationError,
        ) as error:
            version = self._publication.version_id
            raise AppQueryError(
                f"unable to verify label input {dataset} from publication {version}",
                details={
                    "reason": "LABEL_INPUT_UNAVAILABLE",
                    "dataset": dataset,
                    "data_version_id": version,
                },
            ) from error
