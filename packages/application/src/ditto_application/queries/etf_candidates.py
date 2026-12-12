"""ETF exposure and comparable tool evidence from Lake v2 + StateControlStore."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import median
from typing import NamedTuple

from ditto_data.services.market_types import AdjType
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader, clock_from_cutoff

__all__ = [
    "ETFCandidate",
    "ETFCandidateQuery",
    "ETFField",
    "ETFTracking",
    "TrackingLineage",
]

_FIELDS: tuple[str, ...] = (
    "list_status",
    "etf_type",
    "tracking_index",
    "asset_class",
    "fund_currency",
    "trading_currency",
    "aum",
    "management_fee",
    "custody_fee",
    "daily_amount",
    "trading_restriction",
    "distribution",
    "price_close",
    "lot_size",
    "tick_size",
    "settlement_cycle",
    "price_limit_pct",
    "commission_rate",
    "min_commission",
    "stamp_duty_rate",
    "transfer_fee_rate",
    "nav",
    "iopv",
)
_LIQUIDITY_DAYS = 20
_VALID_SORT_FIELDS = frozenset(
    {
        "ticker",
        "aum",
        "management_fee",
        "custody_fee",
        "daily_amount",
        "tracking_error",
    }
)


@dataclass(frozen=True)
class ETFField:
    """One field with its visibility and missing-data evidence."""

    value: str | float | None
    unit: str | None
    observed_on: str | None
    published_at: str | None
    source: str | None
    source_snapshot_id: str | None
    eligibility: str | None
    missing_reason: str | None
    eligibility_reasons: tuple[str, ...] = ()
    sample_count: int | None = None
    effective_from: str | None = None
    effective_to: str | None = None


class TrackingLineage(NamedTuple):
    """Snapshot identities behind one tracking evaluation."""

    source_snapshot_id: str
    calendar_shards: tuple[tuple[str, str, str], ...]

    @property
    def calendar_snapshot_ids(self) -> tuple[str, ...]:
        """Every calendar shard identity in authoritative order."""
        return tuple(shard_id for shard_id, _first, _last in self.calendar_shards)


@dataclass(frozen=True)
class ETFTracking:
    """Aligned total-return comparison with explicit qualification status."""

    status: str
    reason: str | None
    tracking_deviation_pct: float | None = None
    tracking_error_pct: float | None = None
    sample_count: int = 0
    start: str | None = None
    end: str | None = None
    currency: str | None = None
    benchmark_id: str | None = None
    source_snapshot_id: str | None = None
    calendar_snapshot_ids: tuple[str, ...] = ()
    method: str = (
        "dividend-reinvested NAV total return vs same-currency index total return; "
        "formal results require the same UTC valuation time; "
        "252 aligned daily returns; sample std (ddof=1) * sqrt(252)"
    )


@dataclass(frozen=True)
class ETFCandidate:
    """A real ETF instrument and its comparable reference fields."""

    instrument_id: int
    ticker: str
    name: str
    exchange: str
    is_active: bool
    fields: dict[str, ETFField]
    tracking: ETFTracking | None = None


def _validate_cutoff(value: str) -> datetime:
    """Require canonical UTC timestamps."""
    parsed = datetime.fromisoformat(value)
    offset = parsed.utcoffset()
    if (
        parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != value
        or offset is None
        or offset.total_seconds() != 0
    ):
        raise AppQueryError(
            "knowledge cutoff must be canonical UTC (YYYY-MM-DDTHH:MM:SSZ)"
        )
    return parsed


def _missing_field(reason: str = "no_observation") -> ETFField:
    return ETFField(
        value=None,
        unit=None,
        observed_on=None,
        published_at=None,
        source=None,
        source_snapshot_id=None,
        eligibility=None,
        missing_reason=reason,
    )


@dataclass(frozen=True)
class _FieldMeta:
    observed_on: str
    published_at: str
    source_snapshot_id: str
    source: str = "lake_v2_etf_rules"
    effective_from: str | None = None


def _display_field(
    value: str | float,
    *,
    unit: str,
    meta: _FieldMeta,
    sample_count: int | None = None,
) -> ETFField:
    return ETFField(
        value=value,
        unit=unit,
        observed_on=meta.observed_on,
        published_at=meta.published_at,
        source=meta.source,
        source_snapshot_id=meta.source_snapshot_id,
        eligibility="display_allowed",
        missing_reason=None,
        sample_count=sample_count,
        effective_from=meta.effective_from,
    )


def _row_matches_filters(
    row: dict[str, object],
    *,
    asof_iso: str,
    exposure: str | None,
    asset_exposure: str | None,
    search: str | None,
) -> bool:
    list_date_raw = row.get("list_date")
    delist_date_raw = row.get("delist_date")
    if list_date_raw is not None and str(list_date_raw)[:10] > asof_iso:
        return False
    if delist_date_raw is not None and str(delist_date_raw)[:10] <= asof_iso:
        return False
    ticker = str(row["ticker"])
    name = str(row.get("name") or "")
    if search and search.casefold() not in f"{ticker} {name}".casefold():
        return False
    category = str(row.get("etf_category") or "broad_equity")
    if asset_exposure and category != asset_exposure:
        return False
    return not (exposure and category != exposure)


class ETFCandidateQuery:
    """Read-only ETF candidate projection via MetadataService + LakeMarketReader."""

    def __init__(
        self,
        metadata: MetadataService,
        lake_market: LakeMarketReader | None = None,
    ) -> None:
        self._metadata = metadata
        self._lake_market = lake_market

    def snapshots(self, *, cutoff: str) -> list[str]:
        """List ETF reference generation identities visible at ``cutoff``."""
        _validate_cutoff(cutoff)
        entries = self._metadata.instrument.list_etf_reference_snapshots()
        ids = [str(item["snapshot_id"]) for item in entries if item.get("snapshot_id")]
        if not ids and self._lake_market is not None:
            wm = self._lake_market.control_store.get_watermark("etf_daily")
            if wm is not None:
                ids.append(self._lake_market.version_id("etf_daily"))
        return ids

    def list_candidates(
        self,
        *,
        asof: str,
        cutoff: str,
        source_snapshot_id: str,
        exposure: str | None = None,
        asset_exposure: str | None = None,
        search: str | None = None,
        sort_field: str = "ticker",
    ) -> list[ETFCandidate]:
        """Project comparable ETF candidates from Tier 2 master + Tier 1 Lake."""
        decision_day = date.fromisoformat(asof)
        parsed_cutoff = _validate_cutoff(cutoff)
        if parsed_cutoff.date() < decision_day:
            raise AppQueryError("knowledge cutoff must not precede as-of date")
        if not source_snapshot_id:
            raise AppQueryError("source snapshot is required")
        if sort_field not in _VALID_SORT_FIELDS:
            raise AppQueryError("unsupported ETF sort field")

        cutoff_clock = clock_from_cutoff(parsed_cutoff)
        effective_clock = (
            cutoff_clock
            if cutoff_clock.as_of_date <= decision_day
            else QueryClock.post_close(decision_day)
        )

        ref_df = self._metadata.instrument.find_etf_reference()
        if ref_df.is_empty():
            return []

        bars_by_id = self._load_recent_etf_bars(decision_day, effective_clock)
        candidates: list[ETFCandidate] = []
        asof_iso = decision_day.isoformat()
        for row in ref_df.to_dicts():
            if not _row_matches_filters(
                row,
                asof_iso=asof_iso,
                exposure=exposure,
                asset_exposure=asset_exposure,
                search=search,
            ):
                continue

            iid = int(row["instrument_id"])
            fields = self._build_fields(
                row=row,
                bars=bars_by_id.get(iid, []),
                asof_iso=asof_iso,
                cutoff=cutoff,
                source_snapshot_id=source_snapshot_id,
            )
            candidates.append(
                ETFCandidate(
                    instrument_id=iid,
                    ticker=str(row["ticker"]),
                    name=str(row.get("name") or ""),
                    exchange=str(row["exchange"]),
                    is_active=bool(row.get("is_active", True)),
                    fields=fields,
                    tracking=ETFTracking(
                        status="unavailable",
                        reason="benchmark_total_return_series_not_materialized",
                        source_snapshot_id=source_snapshot_id,
                        calendar_snapshot_ids=("lake-v2:trading_calendar:SSE",),
                    ),
                )
            )
        return _sort_candidates(candidates, sort_field)

    def _load_recent_etf_bars(
        self,
        decision_day: date,
        clock: QueryClock,
    ) -> dict[int, list[dict[str, object]]]:
        if self._lake_market is None:
            return {}
        bars = self._lake_market.bars(
            asset_class="etf",
            clock=clock,
            start=decision_day - timedelta(days=60),
            end=decision_day,
            adj=AdjType.NONE,
        )
        if bars.is_empty():
            return {}
        grouped: dict[int, list[dict[str, object]]] = {}
        for row in bars.sort(["instrument_id", "trade_date"]).iter_rows(named=True):
            grouped.setdefault(int(row["instrument_id"]), []).append(row)
        return grouped

    @staticmethod
    def _build_fields(
        *,
        row: dict[str, object],
        bars: list[dict[str, object]],
        asof_iso: str,
        cutoff: str,
        source_snapshot_id: str,
    ) -> dict[str, ETFField]:
        fields: dict[str, ETFField] = {name: _missing_field() for name in _FIELDS}
        list_date = str(row["list_date"])[:10] if row.get("list_date") else None
        is_active = bool(row.get("is_active", True))
        category = str(row.get("etf_category") or "broad_equity")
        rule_meta = _FieldMeta(
            observed_on=asof_iso,
            published_at=cutoff,
            source_snapshot_id=source_snapshot_id,
            effective_from=list_date,
        )

        fields["list_status"] = _display_field(
            "L" if is_active else "D", unit="text", meta=rule_meta
        )
        fields["etf_type"] = _display_field(category, unit="text", meta=rule_meta)
        fields["asset_class"] = _display_field(category, unit="text", meta=rule_meta)
        fields["fund_currency"] = _display_field("CNY", unit="text", meta=rule_meta)
        fields["trading_currency"] = _display_field("CNY", unit="text", meta=rule_meta)
        fields["lot_size"] = _display_field(100.0, unit="count", meta=rule_meta)
        fields["tick_size"] = _display_field(0.001, unit="price", meta=rule_meta)
        fields["trading_restriction"] = _display_field(
            "none", unit="text", meta=rule_meta
        )
        if row.get("settlement_cycle") is not None:
            fields["settlement_cycle"] = _display_field(
                float(str(row["settlement_cycle"])), unit="days", meta=rule_meta
            )
        if row.get("limit_pct") is not None:
            fields["price_limit_pct"] = _display_field(
                float(str(row["limit_pct"])), unit="ratio", meta=rule_meta
            )

        if bars:
            latest = bars[-1]
            latest_day = str(latest["trade_date"])[:10]
            latest_meta = _FieldMeta(
                observed_on=latest_day,
                published_at=cutoff,
                source="etf_daily",
                source_snapshot_id=source_snapshot_id,
            )
            if latest.get("close") is not None:
                fields["price_close"] = _display_field(
                    float(str(latest["close"])), unit="cny", meta=latest_meta
                )
            nav_rows = [b for b in bars if b.get("unit_nav") is not None]
            if nav_rows:
                nav_latest = nav_rows[-1]
                nav_meta = _FieldMeta(
                    observed_on=str(nav_latest["trade_date"])[:10],
                    published_at=cutoff,
                    source="etf_daily",
                    source_snapshot_id=source_snapshot_id,
                )
                fields["nav"] = _display_field(
                    float(str(nav_latest["unit_nav"])), unit="cny", meta=nav_meta
                )
            share_rows = [
                b
                for b in bars
                if b.get("fund_share") is not None and b.get("unit_nav") is not None
            ]
            if share_rows:
                aum_row = share_rows[-1]
                aum_val = float(str(aum_row["fund_share"])) * float(
                    str(aum_row["unit_nav"])
                )
                aum_meta = _FieldMeta(
                    observed_on=str(aum_row["trade_date"])[:10],
                    published_at=cutoff,
                    source="etf_daily",
                    source_snapshot_id=source_snapshot_id,
                )
                fields["aum"] = _display_field(aum_val, unit="cny", meta=aum_meta)
            amounts = [
                float(str(b["amount"]))
                for b in bars[-_LIQUIDITY_DAYS:]
                if b.get("amount") is not None
            ]
            if len(amounts) == _LIQUIDITY_DAYS:
                fields["daily_amount"] = _display_field(
                    float(median(amounts)),
                    unit="cny",
                    meta=latest_meta,
                    sample_count=_LIQUIDITY_DAYS,
                )
            else:
                fields["daily_amount"] = ETFField(
                    value=None,
                    unit=None,
                    observed_on=None,
                    published_at=None,
                    source=None,
                    source_snapshot_id=None,
                    eligibility=None,
                    missing_reason="incomplete_20_session_window",
                    sample_count=len(amounts),
                )
        return fields


def _sort_candidates(
    candidates: list[ETFCandidate], sort_field: str
) -> list[ETFCandidate]:
    if sort_field == "ticker":
        return sorted(candidates, key=lambda item: item.ticker)
    if sort_field == "tracking_error":
        return sorted(
            candidates,
            key=lambda item: (
                item.tracking is None or item.tracking.tracking_error_pct is None,
                item.tracking.tracking_error_pct
                if item.tracking and item.tracking.tracking_error_pct is not None
                else 0.0,
                item.ticker,
            ),
        )
    reverse = sort_field in {"aum", "daily_amount"}
    with_value = [
        item
        for item in candidates
        if isinstance(item.fields[sort_field].value, (int, float))
    ]
    without_value = [
        item
        for item in candidates
        if not isinstance(item.fields[sort_field].value, (int, float))
    ]
    with_value.sort(
        key=lambda item: (
            float(item.fields[sort_field].value or 0.0) * (-1.0 if reverse else 1.0),
            item.ticker,
        )
    )
    without_value.sort(key=lambda item: item.ticker)
    return with_value + without_value
