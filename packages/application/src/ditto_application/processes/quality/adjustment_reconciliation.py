"""Pin and compare the two observed inputs to one A-share close diagnostic."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.snapshot_completion import (
    attests_empty_provider_response,
    market_response_missing_required_rows,
)
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.quality.checkers.adjustment_events import (
    derive_event_adjustment_ratios,
    factor_ratio_observations,
)
from ditto_data.quality.protocols import QualityEngineProtocol
from ditto_data.services.market_status import is_full_day_suspension
from ditto_data.services.metadata_service import MetadataService
from ditto_platform.foundation import logger

from ditto_application.exceptions import AppProcessError

LOOKBACK_DAYS = 40
RULE_VERSION = "adj-factor-tushare-fuyao-v5"

type AdjustmentStatus = Literal["consistent", "partial", "conflict", "pending"]


@dataclass(frozen=True)
class AdjustmentPrimary:
    """Market-wide Tushare factors and unadjusted closes visible at the cutoff."""

    factors: pl.DataFrame
    closes: pl.DataFrame
    calendar: pl.DataFrame
    stock_status: pl.DataFrame
    snapshot_ids: tuple[str, ...]
    target_factor_snapshot_id: str | None
    first_listings: frozenset[str]


@dataclass(frozen=True)
class AdjustmentFinding:
    """A security and the comparison fact requiring investigation."""

    ticker: str
    reason: str
    primary_ratio: float | None = None
    secondary_ratio: float | None = None


@dataclass(frozen=True)
class AdjustmentCloseAnchor:
    """Raw Tushare close used to derive an event ratio."""

    ticker: str
    trade_date: date
    close: float


@dataclass(frozen=True)
class AdjustmentComparison:
    """Candidates are counted before mapping, deduplicating or pairing."""

    status: AdjustmentStatus
    primary_changes: int
    secondary_events: int
    paired: int
    comparable: int
    within_tolerance: int
    conflicts: int
    findings: tuple[AdjustmentFinding, ...]
    previous_closes: tuple[AdjustmentCloseAnchor, ...]
    reason: str | None = None


def _observation_by(snapshot: ProviderSnapshot, cutoff: datetime) -> datetime | None:
    if snapshot.created_at > cutoff:
        return None
    return max(
        (t for t in snapshot.observations or (snapshot.created_at,) if t <= cutoff),
        default=None,
    )


def _select_primary_days(
    reader: SnapshotReadService,
    dataset: str,
    start: date,
    target: date,
    cutoff: datetime,
) -> tuple[dict[ProviderSnapshot, list[date]], str | None]:
    first, last = start.isoformat(), target.isoformat()
    candidates: dict[str, tuple[datetime, ProviderSnapshot]] = {}
    for snapshot in reader.list_snapshots(dataset_id=dataset, source="tushare"):
        if (
            not snapshot.market_wide
            or not (
                snapshot.payload_retained or attests_empty_provider_response(snapshot)
            )
            or snapshot.request_end < first
            or snapshot.request_start > last
        ):
            continue
        if seen := _observation_by(snapshot, cutoff):
            candidates[snapshot.snapshot_id] = (seen, snapshot)
    completed = reader.completed_ids(
        tuple(snapshot for _, snapshot in candidates.values()), cutoff
    )
    # An observed empty calendar revision voids that day's earlier session claim.
    empty_calendar = {
        identity
        for identity, (_, snapshot) in candidates.items()
        if dataset == "calendar" and market_response_missing_required_rows(snapshot)
    }
    by_day: dict[str, tuple[datetime, str]] = {}
    ambiguous: set[str] = set()
    for identity in sorted(
        completed | empty_calendar, key=lambda item: candidates[item][0]
    ):
        seen, snapshot = candidates[identity]
        lo = max(start, date.fromisoformat(snapshot.request_start))
        hi = min(target, date.fromisoformat(snapshot.request_end))
        for offset in range((hi - lo).days + 1):
            day = (lo + timedelta(days=offset)).isoformat()
            prior = by_day.get(day)
            if prior is not None and prior[0] == seen:
                ambiguous.add(day)
            if prior is None or prior[0] < seen:
                by_day[day] = (seen, identity)
                ambiguous.discard(day)
    if ambiguous:
        raise AppProcessError(
            f"conflicting {dataset} observations for {sorted(ambiguous)}"
        )

    days_by_snapshot: dict[ProviderSnapshot, list[date]] = {}
    for day, (_, identity) in by_day.items():
        snapshot = candidates[identity][1]
        days_by_snapshot.setdefault(snapshot, []).append(date.fromisoformat(day))
    target_observation = by_day.get(last)
    target_snapshot = (
        candidates[target_observation[1]][1] if target_observation else None
    )
    return (
        days_by_snapshot,
        target_snapshot.snapshot_id
        if target_snapshot
        and target_snapshot.payload_retained
        and not market_response_missing_required_rows(target_snapshot)
        else None,
    )


def _load_primary_window(
    reader: SnapshotReadService,
    dataset: str,
    schema: pl.Schema,
    start: date,
    target: date,
    cutoff: datetime,
) -> tuple[pl.DataFrame, tuple[str, ...], str | None]:
    days_by_snapshot, target_identity = _select_primary_days(
        reader, dataset, start, target, cutoff
    )
    source_columns = {
        field: "source_ticker" if field == "ticker" else field for field in schema
    }
    columns = [
        pl.col(source_columns[field]).cast(dtype, strict=False).alias(field)
        for field, dtype in schema.items()
    ]
    frames: list[pl.DataFrame] = []
    for snapshot, days in sorted(
        days_by_snapshot.items(), key=lambda item: item[0].snapshot_id
    ):
        # An attested empty revision leaves its selected dates without rows.
        if not snapshot.payload_retained or market_response_missing_required_rows(
            snapshot
        ):
            continue
        frame = reader.read(snapshot.snapshot_id, completed_before=cutoff).frame
        if any(
            source_columns[field] not in frame.columns
            or (
                dtype == pl.Boolean
                and frame.schema[source_columns[field]] != pl.Boolean
            )
            for field, dtype in schema.items()
        ):
            continue
        eligible = pl.col("trade_date").cast(pl.Date).is_in(days)
        # The observation/completion timestamps establish when the payload
        # arrived. An explicit row-level knowledge date can further withhold it.
        if "knowledge_date" in frame.columns:
            eligible &= (
                pl.col("knowledge_date").cast(pl.Date)
                <= cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date()
            )
        frames.append(frame.filter(eligible).select(*columns))
    empty = pl.DataFrame(schema=schema)
    return (
        pl.concat(frames) if frames else empty,
        tuple(sorted(snapshot.snapshot_id for snapshot in days_by_snapshot)),
        target_identity,
    )


def _load_first_listings(
    reader: SnapshotReadService, target: date, cutoff: datetime
) -> tuple[frozenset[str], str | None]:
    """Read the independently retained listing facts, even without a local mapping."""
    try:
        _, identity = _select_primary_days(
            reader, "stock_basic", target, target, cutoff
        )
        if identity is None:
            return frozenset(), None
        frame = reader.read(identity, completed_before=cutoff).frame
        if "knowledge_date" in frame.columns:
            frame = frame.filter(
                pl.col("knowledge_date").cast(pl.Date)
                <= cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date()
            )
        active_listing = (
            (pl.len().over("source_ticker") == 1)
            & (pl.col("list_date") == target)
            & (pl.col("list_status") == "L")
        )
        if "delist_date" in frame.columns:
            active_listing &= pl.col("delist_date").is_null() | (
                pl.col("delist_date") > target
            )
        listings = frame.filter(active_listing)
    except (AppProcessError, ValueError, OSError, pl.exceptions.PolarsError):
        logger.warning(
            "Unverified listing evidence for close reconciliation", target=target
        )
        return frozenset(), None
    return frozenset(listings["source_ticker"].drop_nulls()), identity


def load_adjustment_primary(
    reader: SnapshotReadService, target: date, cutoff: datetime
) -> AdjustmentPrimary:
    """Pin the most recent completed, cutoff-visible market observation per day."""
    if cutoff.utcoffset() is None:
        raise AppProcessError("adjustment reconciliation requires a zoned cutoff")
    start = target - timedelta(days=LOOKBACK_DAYS)
    prior_day = target - timedelta(days=1)
    keys = {"ticker": pl.String, "trade_date": pl.Date}
    factors, factor_ids, target_id = _load_primary_window(
        reader,
        "adj_factor",
        pl.Schema({**keys, "adj_factor": pl.Float64}),
        start,
        target,
        cutoff,
    )
    closes, price_ids, _ = _load_primary_window(
        reader,
        "stock_daily",
        pl.Schema({**keys, "close": pl.Float64}),
        start,
        prior_day,
        cutoff,
    )
    calendar, calendar_ids, _ = _load_primary_window(
        reader,
        "calendar",
        pl.Schema({"trade_date": pl.Date, "is_open": pl.Boolean}),
        start,
        prior_day,
        cutoff,
    )
    statuses, status_ids, _ = _load_primary_window(
        reader,
        "stock_status",
        pl.Schema({**keys, "is_suspended": pl.Boolean, "suspend_timing": pl.String}),
        start,
        prior_day,
        cutoff,
    )
    first_listings, stock_basic_id = _load_first_listings(reader, target, cutoff)
    return AdjustmentPrimary(
        factors,
        closes,
        calendar,
        statuses,
        (*factor_ids, *price_ids, *calendar_ids, *status_ids)
        + ((stock_basic_id,) if stock_basic_id else ()),
        target_id,
        first_listings,
    )


def _mapping(identities: dict[str, int]) -> pl.DataFrame:
    return pl.DataFrame(
        {"ticker": list(identities), "instrument_id": list(identities.values())},
        schema={"ticker": pl.String, "instrument_id": pl.Int64},
    )


def _previous_open_session(
    calendar: dict[date, bool | None], target: date
) -> date | None:
    day = target - timedelta(days=1)
    while calendar.get(day) is False:
        day -= timedelta(days=1)
    return day if calendar.get(day) is True else None


def _previous_closes(
    primary: AdjustmentPrimary,
    mapping: pl.DataFrame,
    calendar: dict[date, bool | None],
    target: date,
) -> pl.DataFrame:
    """Require an actual close and explicit evidence for every skipped date."""
    suspensions = {
        (ticker, day)
        for ticker, day, suspended, timing in primary.stock_status.filter(
            (pl.len().over("ticker", "trade_date") == 1) & pl.col("is_suspended")
        ).iter_rows()
        if is_full_day_suspension(suspended, timing)
    }
    candidates = (
        primary.closes.filter(pl.col("trade_date") < target)
        .join(mapping, on="ticker", how="inner")
        .filter(
            pl.col("trade_date") == pl.col("trade_date").max().over("instrument_id")
        )
        .filter(
            (pl.len().over("instrument_id") == 1)
            & pl.col("close").is_finite()
            & (pl.col("close") > 0)
        )
        .select("ticker", "trade_date", "instrument_id", "close")
    )

    factors = {
        (ticker, day): factor
        for ticker, day, factor in primary.factors.filter(
            pl.col("ticker").is_in(list(candidates["ticker"].unique()))
            & (pl.col("trade_date") < target)
            & (pl.len().over("ticker", "trade_date") == 1)
            & pl.col("adj_factor").is_finite()
            & (pl.col("adj_factor") > 0)
        ).iter_rows()
    }

    def known_anchor(ticker: str, day: date) -> bool:
        if calendar.get(day) is not True or (ticker, day) in suspensions:
            return False
        factor = factors.get((ticker, day))
        day += timedelta(days=1)
        while day < target:
            opened = calendar.get(day)
            if opened is None:
                return False
            if opened and (
                (ticker, day) not in suspensions
                or factor is None
                or factors.get((ticker, day)) != factor
            ):
                return False
            day += timedelta(days=1)
        return True

    return pl.DataFrame(
        [
            (sid, day, close)
            for ticker, day, sid, close in candidates.iter_rows()
            if known_anchor(ticker, day)
        ],
        schema={
            "instrument_id": pl.Int64,
            "trade_date": pl.Date,
            "prev_close": pl.Float64,
        },
        orient="row",
    )


def _first_factor_tickers(
    primary: AdjustmentPrimary,
    target: date,
    target_rows: pl.DataFrame,
    events: pl.DataFrame,
    excluded: pl.Series,
) -> set[str]:
    # A target-day row bounds this explanation to observations in this dump.
    # The vendor supplies no cutoff attesting complete event coverage.
    if (
        not primary.first_listings
        or not primary.target_factor_snapshot_id
        or events.is_empty()
    ):
        return set()
    prior = set(primary.factors.filter(pl.col("trade_date") < target)["ticker"])
    blocked = prior | set(events["ticker"]) | set(excluded)
    return set(
        target_rows.filter(
            (pl.len().over("ticker") == 1)
            & pl.col("ticker").is_in(primary.first_listings - blocked)
            & pl.col("adj_factor").is_finite()
            & (pl.col("adj_factor") > 0)
        )["ticker"]
    )


def compare_adjustment_observations(
    engine: QualityEngineProtocol,
    target: date,
    primary: AdjustmentPrimary,
    events: pl.DataFrame,
    resolve: Callable[[list[str], str], dict[str, int]],
) -> AdjustmentComparison:
    """Count both sides and compare only unique, derivable event pairs."""
    target_rows = primary.factors.filter(pl.col("trade_date") == target)
    primary_ids_by_ticker = resolve(
        sorted(set(target_rows["ticker"].drop_nulls()) | set(events["ticker"])),
        "tushare",
    )
    primary_mapping = _mapping(primary_ids_by_ticker)
    secondary_mapping = _mapping(resolve(sorted(set(events["ticker"])), "fuyao"))
    calendar: dict[date, bool | None] = dict(
        primary.calendar.filter(pl.len().over("trade_date") == 1).iter_rows()
    )
    previous_session = _previous_open_session(calendar, target)
    factor_window = (
        primary.factors.filter(pl.col("trade_date").is_in([previous_session, target]))
        if previous_session is not None
        else target_rows
    )
    observations = factor_ratio_observations(factor_window, target, key="ticker")
    factors = observations.join(primary_mapping, on="ticker", how="inner")
    changed = factors.filter(pl.col("changed"))
    missing = observations.filter(pl.col("adjustment_ratio").is_null())
    mapped_events = events.join(secondary_mapping, on="ticker", how="inner")
    primary_duplicates = set(
        factors.filter(pl.len().over("instrument_id") > 1)["instrument_id"]
    )
    secondary_ids = set(mapped_events["instrument_id"])
    first_listings = _first_factor_tickers(
        primary,
        target,
        target_rows,
        events,
        primary_mapping.filter(
            pl.col("instrument_id").is_in(secondary_ids | primary_duplicates)
        )["ticker"],
    )
    findings = [
        AdjustmentFinding(ticker, reason)
        for reason, frame in (
            (
                "primary_unmapped",
                target_rows.join(primary_mapping, on="ticker", how="anti"),
            ),
            (
                "secondary_unmapped",
                events.join(secondary_mapping, on="ticker", how="anti"),
            ),
            (
                "primary_underivable",
                missing.filter(
                    ~pl.col("ticker").is_in(first_listings, nulls_equal=True)
                ),
            ),
        )
        for ticker in sorted(set(frame["ticker"].fill_null("未知")))
    ]
    findings.extend(
        AdjustmentFinding(ticker, reason)
        for reason, frame in (
            ("primary_duplicate", target_rows),
            ("secondary_duplicate", events),
        )
        for ticker in sorted(
            set(frame.filter(pl.len().over("ticker") > 1)["ticker"].fill_null("未知"))
        )
    )
    secondary_duplicates = set(
        mapped_events.filter(pl.len().over("instrument_id") > 1)["instrument_id"]
    )
    for reason, duplicates, frame in (
        ("primary_duplicate", primary_duplicates, factors),
        ("secondary_duplicate", secondary_duplicates, mapped_events),
    ):
        findings.extend(
            AdjustmentFinding(ticker, reason)
            for ticker in sorted(
                set(frame.filter(pl.col("instrument_id").is_in(duplicates))["ticker"])
            )
        )
    primary_ids = set(changed["instrument_id"])
    findings.extend(
        AdjustmentFinding(ticker, reason)
        for reason, ids, frame in (
            ("primary_only", primary_ids - secondary_ids, changed),
            ("secondary_only", secondary_ids - primary_ids, mapped_events),
        )
        for ticker in sorted(
            set(frame.filter(pl.col("instrument_id").is_in(ids))["ticker"])
        )
    )
    excluded = primary_duplicates | secondary_duplicates
    anchors = _previous_closes(
        primary,
        primary_mapping.filter(pl.col("instrument_id").is_in(secondary_ids - excluded)),
        calendar,
        target,
    )
    secondary = derive_event_adjustment_ratios(
        mapped_events.filter(~pl.col("instrument_id").is_in(excluded)), anchors
    )
    previous_closes: list[AdjustmentCloseAnchor] = []
    if not secondary.is_empty():
        qualified = (
            secondary.filter(pl.col("adjustment_ratio").is_finite())
            .select("instrument_id", "ticker")
            .join(anchors, on="instrument_id")
            .select("ticker", "trade_date", "prev_close")
            .sort("ticker")
        )
        previous_closes.extend(
            AdjustmentCloseAnchor(ticker, day, close)
            for ticker, day, close in qualified.iter_rows()
        )
        findings.extend(
            AdjustmentFinding(ticker, reason or "secondary_underivable")
            for ticker, reason in secondary.filter(
                ~pl.col("adjustment_ratio").is_finite().fill_null(False)
            )
            .select("ticker", "underivable_reason")
            .iter_rows()
        )
    comparison = engine.compare_cross_source(
        primary=changed.filter(~pl.col("instrument_id").is_in(excluded)),
        secondary=secondary,
        dataset="adj_factor",
        context={"ex_dividend_instruments": frozenset(secondary_ids)},
    )
    ticker_by_id = {sid: ticker for ticker, sid in primary_ids_by_ticker.items()}
    findings.extend(
        AdjustmentFinding(
            ticker_by_id[row["instrument_id"]],
            "ratio_conflict",
            row["primary_value"],
            row["secondary_value"],
        )
        for row in comparison.diff_rows
    )
    status: AdjustmentStatus
    reason = None
    if comparison.diff_count:
        status = "conflict"
    elif target_rows.is_empty() or primary.target_factor_snapshot_id is None:
        status = "pending"
        reason = "PRIMARY_TARGET_MISSING"
    elif findings:
        status = "partial"
    elif changed.is_empty() and events.is_empty():
        status = "pending"
        reason = "FUYAO_COVERAGE_UNVERIFIED"
    elif comparison.matched_count:
        status = "consistent"
    else:
        status = "partial"
    findings.extend(
        AdjustmentFinding(ticker, "first_listing_no_prior_factor")
        for ticker in first_listings
    )
    return AdjustmentComparison(
        status=status,
        primary_changes=observations.filter(pl.col("changed")).height,
        secondary_events=events.height,
        paired=len((primary_ids & secondary_ids) - excluded),
        comparable=comparison.matched_count,
        within_tolerance=comparison.matched_count - comparison.diff_count,
        conflicts=comparison.diff_count,
        findings=tuple(sorted(set(findings), key=lambda row: (row.ticker, row.reason))),
        previous_closes=tuple(previous_closes),
        reason=reason,
    )


@dataclass(frozen=True)
class AdjustmentReconciler:
    """Read cutoff-bound source inputs and qualify their instrument identities."""

    reader: SnapshotReadService
    engine: QualityEngineProtocol
    metadata: MetadataService

    def load(self, target: date, cutoff: datetime) -> AdjustmentPrimary:
        """Pin the factor and price snapshots used by this comparison."""
        return load_adjustment_primary(self.reader, target, cutoff)

    def compare(
        self,
        target: date,
        cutoff: datetime,
        primary: AdjustmentPrimary,
        events: pl.DataFrame,
    ) -> AdjustmentComparison:
        """Apply the provider mapping visible at each observation date."""
        instruments = self.metadata.instrument
        day = target.isoformat()
        cutoff_text = cutoff.isoformat()
        codes = sorted(
            set(
                primary.factors.filter(pl.col("trade_date") == target)[
                    "ticker"
                ].drop_nulls()
            )
            | set(events["ticker"])
        )
        candidates = instruments.resolve_instrument_ids_batch(codes, "tushare", day)
        dates = sorted(
            {
                day,
                *(value.isoformat() for value in primary.factors["trade_date"]),
                *(value.isoformat() for value in primary.closes["trade_date"]),
                *(value.isoformat() for value in primary.stock_status["trade_date"]),
            }
        )
        identities: dict[str, int] = {}
        history: list[tuple[str, date, str]] = []
        for ticker, sid in candidates.items():
            known = instruments.get_source_tickers(
                sid, source="tushare", asofs=dates, cutoff=cutoff_text
            )
            if known.get(day) != ticker:
                continue
            identities[ticker] = sid
            history.extend(
                (code, date.fromisoformat(when), ticker)
                for when, code in known.items()
                if code is not None
            )
        event_codes = sorted(set(events["ticker"]))
        secondary: dict[str, int] = {}
        for ticker, sid in instruments.resolve_fuyao_instrument_ids(
            event_codes,
            evidence_dates=dict.fromkeys(event_codes, day),
            register_missing=False,
        ).items():
            verified = instruments.get_source_tickers(
                sid, source="fuyao", asofs=[day], cutoff=cutoff_text
            ).get(day)
            if verified == ticker:
                secondary[ticker] = sid

        keys = ["ticker", "trade_date"]
        visible = pl.DataFrame(
            history,
            schema={
                "ticker": pl.String,
                "trade_date": pl.Date,
                "target_ticker": pl.String,
            },
            orient="row",
        ).filter(pl.len().over(keys) == 1)

        def qualify_history(frame: pl.DataFrame) -> pl.DataFrame:
            return (
                frame.join(visible, on=keys, how="inner")
                .with_columns(pl.col("target_ticker").alias("ticker"))
                .drop("target_ticker")
            )

        target_rows = primary.factors.filter(pl.col("trade_date") == target)
        history_rows = primary.factors.filter(pl.col("trade_date") < target)
        qualified = replace(
            primary,
            factors=pl.concat([qualify_history(history_rows), target_rows]),
            closes=qualify_history(primary.closes),
            stock_status=qualify_history(primary.stock_status),
            first_listings=primary.first_listings - set(history_rows["ticker"]),
        )
        return compare_adjustment_observations(
            self.engine,
            target,
            qualified,
            events,
            lambda _codes, source: identities if source == "tushare" else secondary,
        )
