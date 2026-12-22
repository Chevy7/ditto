"""Materialization inputs bound to Data Layer v2 Parquet Lake + QueryClock."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.lake_market import (
    LakeMarketReader,
    open_trading_schedule,
    parse_lake_version_id,
)
from ditto_data.services.market_adjustment import apply_lake_adjustment
from ditto_data.services.market_types import AdjType
from ditto_features.materialization.dependency_registry import dependency_contracts
from ditto_features.materialization.provenance import (
    SourceSnapshotProvenance,
)
from ditto_features.materialization.time_evidence import (
    MEMBERSHIP_EXPIRES_AT,
    REFUSED_MEMBERSHIP_INPUT,
    requires_membership_evidence,
)
from ditto_features.services.derived.artifact_reader import DerivedArtifactReader
from ditto_features.services.derived_catalog_service import DerivedCatalogService
from ditto_kernel.lake_alignment import EvaluationSpine
from ditto_kernel.query_clock import ClockPhase, QueryClock

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.materialization.dependencies import (
    classify_dependencies,
    join_frames,
    prepare_derived_frame,
    prepare_market_frame,
    resolve_adj_type,
)
from ditto_application.processes.materialization.types import DerivedInput, InputContext

__all__ = [
    "LAST_SECTION_DECISION",
    "RuntimeDerivedInputProvider",
]

LAST_SECTION_DECISION = "__ditto_last_section_decision"
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _decision_close_expr(column: str = "trade_date") -> pl.Expr:
    return (
        pl.col(column).cast(pl.Datetime).dt.replace_time_zone("Asia/Shanghai")
        + pl.duration(hours=15)
    ).dt.convert_time_zone("UTC")


def _uses_decision_membership(manifest: Mapping[str, object]) -> bool:
    try:
        return requires_membership_evidence(manifest)
    except ValueError as exc:
        raise AppProcessError(
            str(exc), details={"reason": "MEMBERSHIP_EVIDENCE_MISSING"}
        ) from exc


class RuntimeDerivedInputProvider:
    """Return QueryClock-bounded Tier 1 lake facts and derived inputs."""

    def __init__(
        self,
        *,
        lake_market: LakeMarketReader,
        catalog_service: DerivedCatalogService,
        artifact_root: Path,
    ) -> None:
        self._lake_market = lake_market
        self._catalog = catalog_service
        self._artifact_reader = DerivedArtifactReader(
            catalog_service=catalog_service,
            artifact_root=artifact_root,
        )

    def close_members(
        self,
        data_version_id: str,
        scope_key: str,
        trade_date: str,
    ) -> tuple[pl.DataFrame, datetime]:
        """Return active listed members at ``POST_CLOSE(trade_date)``."""
        _ = scope_key
        dataset_key = self._assert_version_usable(data_version_id)
        day = date.fromisoformat(trade_date)
        calendar = self._lake_market.calendar(trade_date, trade_date)
        sessions = open_trading_schedule(calendar, trade_date, trade_date)
        if sessions.is_empty():
            msg = f"close factor date is not an open session: {trade_date}"
            raise AppProcessError(msg)
        asset_class = "etf" if dataset_key == "etf_bar_daily" else "stock"
        active_ids = sorted(
            row.instrument_id
            for row in self._lake_market.reference_store.list_instruments(
                asset_class=asset_class
            )
            if (row.list_date is None or row.list_date <= day)
            and (row.delist_date is None or row.delist_date > day)
        )
        keys = pl.DataFrame(
            {
                "instrument_id": active_ids,
                "trade_date": [day] * len(active_ids),
            },
            schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
        )
        cutoff = datetime.combine(
            day + timedelta(days=1), time(0, 0), tzinfo=_SHANGHAI
        ).astimezone(UTC)
        return keys, cutoff

    def load_input(self, context: InputContext) -> DerivedInput:
        """Load QueryClock-enforced Tier 1 lake frames and upstream artifacts."""
        if context.spec.entity_keys != (
            "instrument_id",
        ) or context.spec.effective_time_keys != ("trade_date",):
            raise AppProcessError(
                "lake materialization requires daily instrument inputs"
            )
        req_start = date.fromisoformat(context.request.request_start)
        end = date.fromisoformat(context.plan.compute_end)
        if req_start > end:
            raise AppProcessError("materialization window start precedes end")

        market, etf, derived = classify_dependencies(context.dependencies)
        if market and etf:
            raise AppProcessError("cannot mix stock and ETF base dependencies")
        primary_asset: str = "etf" if etf else "stock"
        primary_dataset = "etf_bar_daily" if primary_asset == "etf" else "eq_bar_daily"
        clock = QueryClock.post_close(end)

        data_version_id, dataset_key = self._resolve_input_version(
            context, primary_dataset
        )
        min_open, _max_open = self._lake_market.reference_store.calendar_bounds()
        warmup_start = self._resolve_warmup_start(
            req_start, lookback=context.plan.lookback
        )
        scan_start = (
            min(min_open, warmup_start) if min_open is not None else warmup_start
        )
        instrument_ids = self._active_instrument_ids(primary_asset, end)
        keys = [*context.spec.entity_keys, *context.spec.effective_time_keys]
        frames, identities = self._load_contract_frames(
            context=context,
            clock=clock,
            scan_start=scan_start,
            end=end,
            instrument_ids=instrument_ids,
            keys=keys,
            initial_version_id=data_version_id,
        )
        derived_start = self._resolve_prefix_start(
            dataset_key=dataset_key,
            clock=clock,
            scan_start=scan_start,
            end=end,
            fallback=warmup_start,
            loaded_frames=frames,
        )
        cross_section = False
        for derived_id in derived:
            upstream, used, ranked = self._load_derived(
                derived_id,
                data_version_id=data_version_id,
                start=derived_start,
                end=end,
            )
            cross_section |= ranked
            identities.extend(used)
            frames.append(
                prepare_derived_frame(upstream, join_keys=keys, column_name=derived_id)
            )

        if not frames:
            raise AppProcessError("materialization has no input dependencies")
        frame = join_frames(frames, join_keys=keys)
        if context.plan.requires_full_day or cross_section:
            frame = self._attach_listing_membership(frame, asset_class=primary_asset)
        provenance = SourceSnapshotProvenance.from_ids(identities)
        loaded = DerivedInput(
            frame=frame,
            source_snapshot_id=provenance.source_snapshot_id,
            source_snapshot_ids=provenance.source_snapshot_ids,
            data_version_id=data_version_id,
            data_limitations=(),
            knowledge_cutoff=self._resolve_knowledge_cutoff_iso(dataset_key, end),
            history_start=_resolve_actual_history_start(frame, derived_start),
            history_end=end.isoformat(),
            cross_section=cross_section,
            membership_clock_steps=(),
        )
        self.assert_usable(loaded)
        return loaded

    def _resolve_input_version(
        self, context: InputContext, primary_dataset: str
    ) -> tuple[str, str]:
        requested_identity = context.request.source_snapshot_id
        data_version_id = (
            requested_identity.removeprefix("canonical:")
            if requested_identity is not None
            else self._lake_market.version_id(primary_dataset)
        )
        dataset_key = self._assert_version_usable(data_version_id)
        return data_version_id, dataset_key

    def _active_instrument_ids(self, asset_class: str, end: date) -> list[int]:
        return sorted(
            row.instrument_id
            for row in self._lake_market.reference_store.list_instruments(
                asset_class=asset_class
            )
            if row.list_date is None or row.list_date <= end
        )

    def _load_contract_frames(
        self,
        *,
        context: InputContext,
        clock: QueryClock,
        scan_start: date,
        end: date,
        instrument_ids: list[int],
        keys: list[str],
        initial_version_id: str,
    ) -> tuple[list[pl.DataFrame], list[str]]:
        frames: list[pl.DataFrame] = []
        identities: list[str] = [initial_version_id]
        adj = AdjType(resolve_adj_type(context.spec))
        for contract in dependency_contracts(context.dependencies):
            raw, dataset_version = self._load_lake_contract(
                catalog_dataset_id=contract.catalog_dataset_id,
                clock=clock,
                start=scan_start,
                end=end,
                instrument_ids=instrument_ids,
                adj=adj,
            )
            if dataset_version not in identities:
                identities.append(dataset_version)
            frames.append(
                prepare_market_frame(
                    raw,
                    join_keys=keys,
                    value_columns=set(contract.required_columns),
                    availability_column="availability_time",
                    contract=contract,
                )
            )
        return frames, identities

    def _resolve_knowledge_cutoff_iso(self, dataset_key: str, end: date) -> str:
        wm = self._lake_market.catalog_store.get_watermark(dataset_key)
        cutoff_day = (
            wm.latest_business_date
            if wm is not None and wm.latest_business_date is not None
            else end
        )
        return (
            datetime.combine(
                cutoff_day + timedelta(days=1), time(0, 0), tzinfo=_SHANGHAI
            )
            .astimezone(UTC)
            .isoformat()
        )

    def assert_usable(self, loaded: DerivedInput) -> None:
        """Refuse failed or revoked Lake v2 datasets before publishing."""
        if loaded.data_version_id is None:
            msg = "materialization input lacks Lake v2 version identity"
            raise AppProcessError(msg)
        self._assert_version_usable(loaded.data_version_id)

    def _assert_version_usable(self, data_version_id: str) -> str:
        parsed = parse_lake_version_id(data_version_id)
        if parsed is None:
            msg = (
                "materialization requires a Lake v2 version id, "
                f"got {data_version_id!r}"
            )
            raise AppProcessError(msg)
        dataset_key, pinned_gen = parsed
        wm = self._lake_market.catalog_store.get_watermark(dataset_key)
        if wm is None:
            raise AppProcessError(
                f"Lake v2 dataset watermark not found for {dataset_key!r}"
            )
        if wm.status == "failed":
            raise AppProcessError(
                f"Lake v2 dataset {dataset_key!r} is in failed status"
            )
        current_gen = max(
            self._lake_market.catalog_store.latest_generation_id(dataset_key),
            wm.lake_generation_id,
        )
        if current_gen != pinned_gen:
            msg = (
                f"Lake v2 dataset {dataset_key!r} generation drifted "
                f"(pinned={pinned_gen}, current={current_gen})"
            )
            raise AppProcessError(msg)
        return dataset_key

    def _resolve_prefix_start(
        self,
        *,
        dataset_key: str,
        clock: QueryClock,
        scan_start: date,
        end: date,
        fallback: date,
        loaded_frames: list[pl.DataFrame],
    ) -> date:
        for item in loaded_frames:
            if not item.is_empty() and "trade_date" in item.columns:
                earliest = item["trade_date"].min()
                if isinstance(earliest, date):
                    return earliest
        probe = self._lake_market.query_dataset(
            dataset_key,
            clock=clock,
            start=scan_start,
            end=end,
        )
        if not probe.is_empty() and "trade_date" in probe.columns:
            earliest = probe["trade_date"].min()
            if isinstance(earliest, date):
                return earliest
        return fallback

    def _resolve_warmup_start(self, start: date, *, lookback: int) -> date:
        if lookback <= 0:
            return start
        try:
            return self._lake_market.reference_store.offset_trading_days(
                start, -lookback
            )
        except LookupError:
            min_open, _max_open = self._lake_market.reference_store.calendar_bounds()
            fallback = start - timedelta(days=lookback * 2 + 31)
            return max(min_open, fallback) if min_open is not None else fallback

    def _load_lake_contract(
        self,
        *,
        catalog_dataset_id: str,
        clock: QueryClock,
        start: date,
        end: date,
        instrument_ids: list[int],
        adj: AdjType,
    ) -> tuple[pl.DataFrame, str]:
        if catalog_dataset_id == "stock_daily":
            frame = self._lake_market.bars(
                asset_class="stock",
                clock=clock,
                start=start,
                end=end,
                instrument_ids=instrument_ids or None,
                adj=adj,
            )
            return self._with_availability(frame), self._lake_market.version_id(
                "eq_bar_daily"
            )
        if catalog_dataset_id == "etf_daily":
            return self._load_etf_daily_contract(
                clock=clock,
                start=start,
                end=end,
                instrument_ids=instrument_ids,
                adj=adj,
            )
        if catalog_dataset_id in {"adj_factor", "stock_status"}:
            return self._load_stock_status_contract(
                catalog_dataset_id=catalog_dataset_id,
                clock=clock,
                start=start,
                end=end,
                instrument_ids=instrument_ids,
            )
        if catalog_dataset_id == "valuation_metrics":
            raw = self._lake_market.query_dataset(
                "eq_valuation_daily",
                clock=clock,
                start=start,
                end=end,
                instrument_ids=instrument_ids or None,
            )
            if (
                not raw.is_empty()
                and "free_share" in raw.columns
                and "free_float_shares" not in raw.columns
            ):
                raw = raw.with_columns(pl.col("free_share").alias("free_float_shares"))
            calendar = self._lake_market.calendar(start, end)
            shifted = _previous_session_free_float(raw, calendar)
            return self._with_availability(shifted), self._lake_market.version_id(
                "eq_valuation_daily"
            )
        frame = self._lake_market.query_dataset(
            catalog_dataset_id,
            clock=clock,
            start=start,
            end=end,
            instrument_ids=instrument_ids or None,
        )
        return self._with_availability(frame), self._lake_market.version_id(
            catalog_dataset_id
        )

    def _load_etf_daily_contract(
        self,
        *,
        clock: QueryClock,
        start: date,
        end: date,
        instrument_ids: list[int],
        adj: AdjType,
    ) -> tuple[pl.DataFrame, str]:
        frame = self._lake_market.query_dataset(
            "etf_bar_daily",
            clock=clock,
            start=start,
            end=end,
            instrument_ids=instrument_ids or None,
        )
        if not frame.is_empty() and adj != AdjType.NONE:
            frame = apply_lake_adjustment(frame, adj=adj, asof=clock.as_of_date)
        if not frame.is_empty() and "pct_change" not in frame.columns:
            valid_pre_close = pl.col("pre_close").is_not_null() & (
                pl.col("pre_close") > 0
            )
            frame = frame.with_columns(
                pl.when(valid_pre_close)
                .then(pl.col("close") / pl.col("pre_close") - 1.0)
                .otherwise(None)
                .alias("pct_change")
            )
        return self._with_availability(frame), self._lake_market.version_id(
            "etf_bar_daily"
        )

    def _load_stock_status_contract(
        self,
        *,
        catalog_dataset_id: str,
        clock: QueryClock,
        start: date,
        end: date,
        instrument_ids: list[int],
    ) -> tuple[pl.DataFrame, str]:
        frame = self._lake_market.query_dataset(
            "eq_bar_daily",
            clock=clock,
            start=start,
            end=end,
            instrument_ids=instrument_ids or None,
        )
        if catalog_dataset_id == "stock_status" and not frame.is_empty():
            if "is_st" not in frame.columns:
                spine = EvaluationSpine(
                    frame=frame.select("instrument_id", "trade_date"),
                    decision_phase=ClockPhase.POST_CLOSE,
                )
                st_aligned = self._lake_market.query_aligned(
                    "ref_security_status_intervals",
                    spine=spine,
                    clock=clock,
                    columns=("is_st",),
                )
                is_st_series = (
                    st_aligned.get_column("is_st")
                    .cast(pl.Boolean, strict=False)
                    .fill_null(False)
                    if "is_st" in st_aligned.columns
                    else pl.Series("is_st", [False] * frame.height, dtype=pl.Boolean)
                )
                frame = frame.with_columns(is_st_series.alias("is_st"))
            extras: list[pl.Expr] = []
            if "suspend_timing" not in frame.columns:
                extras.append(pl.lit(None, dtype=pl.String).alias("suspend_timing"))
            if "st_type" not in frame.columns:
                extras.append(
                    pl.when(pl.col("is_st"))
                    .then(pl.lit("ST"))
                    .otherwise(pl.lit(None, dtype=pl.String))
                    .alias("st_type")
                )
            if "list_status" not in frame.columns:
                extras.append(pl.lit("L").alias("list_status"))
            if extras:
                frame = frame.with_columns(extras)
        return self._with_availability(frame), self._lake_market.version_id(
            "eq_bar_daily"
        )

    @staticmethod
    def _with_availability(frame: pl.DataFrame) -> pl.DataFrame:
        if "availability_time" in frame.columns:
            return frame
        if "trade_date" in frame.columns:
            return frame.with_columns(
                _decision_close_expr("trade_date").alias("availability_time")
            )
        if "available_date" in frame.columns:
            return frame.with_columns(
                _decision_close_expr("available_date").alias("availability_time")
            )
        return frame.with_columns(
            pl.lit(None, dtype=pl.Datetime(time_zone="UTC")).alias("availability_time")
        )

    def _load_derived(
        self,
        derived_id: str,
        *,
        data_version_id: str,
        start: date,
        end: date,
    ) -> tuple[pl.DataFrame, list[str], bool]:
        version = self._artifact_reader.resolve_offline_version(derived_id)
        remaining = {str(year) for year in range(start.year, end.year + 1)}
        frames: list[pl.DataFrame] = []
        identities: list[str] = []
        cross_section = False
        for run in reversed(self._catalog.list_successful_runs(derived_id, version)):
            manifest = self._artifact_reader.read_run_manifest(
                derived_id, version, run.run_id
            )
            if manifest is None or manifest.get("data_version_id") != data_version_id:
                continue
            years = {
                item.partition_key
                for item in self._catalog.list_partitions(
                    derived_id, version, run.run_id
                )
            } & remaining
            if not years:
                continue
            for year in years:
                required_start = max(start, date(int(year), 1, 1)).isoformat()
                required_end = min(end, date(int(year), 12, 31)).isoformat()
                if run.request_start > required_start or run.request_end < required_end:
                    raise AppProcessError(
                        f"upstream {derived_id} lacks the required published prefix"
                    )
            frame = self._artifact_reader.read_run_frame(
                derived_id, version, run.run_id
            )
            frame = frame.filter(
                pl.col("trade_date").cast(pl.String).str.slice(0, 4).is_in(years)
                & pl.col("trade_date").is_between(start, end)
            )
            if _uses_decision_membership(manifest):
                cross_section = True
                if REFUSED_MEMBERSHIP_INPUT not in frame.columns:
                    frame = frame.with_columns(
                        pl.lit(False).alias(REFUSED_MEMBERSHIP_INPUT)
                    )
            frames.append(frame)
            identities.append(
                f"derived:{derived_id}:v{version}:{run.run_id}:{manifest['manifest_hash']}"
            )
            remaining -= years
            if not remaining:
                break
        if remaining:
            raise AppProcessError(
                f"upstream {derived_id} lacks this Lake v2 version's history"
            )
        return pl.concat(frames, how="diagonal_relaxed"), identities, cross_section

    def _attach_listing_membership(
        self, frame: pl.DataFrame, *, asset_class: str
    ) -> pl.DataFrame:
        instruments = self._lake_market.reference_store.list_instruments(
            asset_class=asset_class
        )
        bounds = pl.DataFrame(
            {
                "instrument_id": [row.instrument_id for row in instruments],
                "_list_date": [row.list_date for row in instruments],
                "_delist_date": [row.delist_date for row in instruments],
            },
            schema={
                "instrument_id": pl.Int64,
                "_list_date": pl.Date,
                "_delist_date": pl.Date,
            },
        )
        return (
            frame.join(bounds, on="instrument_id", how="left")
            .with_columns(
                (
                    (
                        pl.col("_list_date").is_null()
                        | (pl.col("_list_date") <= pl.col("trade_date"))
                    )
                    & (
                        pl.col("_delist_date").is_null()
                        | (pl.col("_delist_date") > pl.col("trade_date"))
                    )
                )
                .fill_null(False)
                .alias("__ditto_member"),
                pl.lit(None, dtype=pl.Datetime(time_zone="UTC")).alias(
                    MEMBERSHIP_EXPIRES_AT
                ),
            )
            .drop("_list_date", "_delist_date")
        )


def _resolve_actual_history_start(frame: pl.DataFrame, fallback: date) -> str:
    observed_start = (
        frame["trade_date"].min()
        if not frame.is_empty() and "trade_date" in frame.columns
        else None
    )
    return (
        observed_start.isoformat()
        if isinstance(observed_start, date)
        else fallback.isoformat()
    )


def _previous_session_free_float(
    valuation: pl.DataFrame, calendar: pl.DataFrame
) -> pl.DataFrame:
    """Use only the previous open session's shares visible at each signal close."""
    if valuation.is_empty() or calendar.is_empty():
        return valuation
    sessions = (
        calendar.filter(pl.col("is_open") == 1)
        .select("trade_date")
        .sort("trade_date")
        .with_columns(pl.col("trade_date").shift(1).alias("valuation_date"))
        .filter(pl.col("valuation_date").is_not_null())
    )
    return (
        valuation.rename({"trade_date": "valuation_date"})
        .join(sessions, on="valuation_date", how="inner")
        .drop("valuation_date")
    )
