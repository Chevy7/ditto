"""Instrument Risk-Minefield Profile query service backed by Data Layer v2."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

import polars as pl
from ditto_data.catalog.lake_catalog_store import DQAnomalyRow, LakeCatalogStore
from ditto_data.lake.corporate_events import (
    active_unlock_versions,
    aggregate_share_float_by_unlock_date,
    classify_and_dedup_repurchases,
    unresolved_repurchase,
)
from ditto_data.lake.holder_trade import (
    HolderTradeStage,
    classify_holder_trade_stage,
    filter_active_reduction_risk,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_features.market_context.etf_rotation import (
    latest_visible_unit_nav_for_date,
    resolve_lagged_etf_premium,
)
from ditto_kernel.etf_taxonomy import classify_etf_record
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_kernel.scalars import finite_float as safe_float

from ditto_application.contracts.markets_calendar import (
    format_repurchase_stage,
    is_large_unlock,
)
from ditto_application.exceptions import AppQueryError
from ditto_application.queries._lake_frames import (
    get_instrument_master,
    list_visible_instrument_dq_anomalies,
    query_recent_with_fallback,
    resolve_default_clock,
    shift_date_clamped,
)

__all__ = [
    "EarningsEventView",
    "HolderTradeEventView",
    "InstrumentDQAnomalyView",
    "InstrumentRiskProfileQueryService",
    "InstrumentRiskProfileView",
    "RepurchaseEventView",
    "RiskLevel",
    "ShareFloatEventView",
]

type RiskLevel = Literal["normal", "elevated", "high"]

_ADJ_QUARANTINED_STATUS: Final[str] = "SUSPECT_JUMP"
_OPEN_DQ_DISPOSITIONS: Final[frozenset[str]] = frozenset({"open", "quarantined"})
_HIGH_RISK_FLAGS: Final[frozenset[str]] = frozenset(
    {"ADJ_QUARANTINED", "ST_WARNING", "OPEN_DQ_ANOMALY", "LARGE_SHARE_UNLOCK"}
)
_ETF_LOOKBACK_DAYS: Final[int] = 45


@dataclass(frozen=True, slots=True)
class ShareFloatEventView:
    """PIT-visible restricted-share unlock event from ``smart_share_float``."""

    ann_date: date
    float_date: date
    float_share: float | None
    float_ratio: float | None
    holder_name: str
    share_type: str


@dataclass(frozen=True, slots=True)
class HolderTradeEventView:
    """PIT-visible insider / major-shareholder trade from ``smart_holder_trade``."""

    ann_date: date
    holder_name: str
    holder_type: str | None
    in_de: str
    change_vol: float | None
    change_ratio: float | None
    after_share: float | None
    after_ratio: float | None
    avg_price: float | None
    begin_date: date | None = None
    close_date: date | None = None
    trade_stage: HolderTradeStage = "actual"


@dataclass(frozen=True, slots=True)
class RepurchaseEventView:
    """PIT-visible share buyback disclosure from ``smart_repurchase``."""

    ann_date: date
    end_date: date | None
    exp_date: date | None
    proc: str
    vol: float | None
    amount: float | None
    event_key: str | None = None
    disclosure_status: str | None = None


@dataclass(frozen=True, slots=True)
class EarningsEventView:
    """PIT-visible earnings forecast / express disclosure."""

    ann_date: date
    end_date: date | None
    event_type: str
    p_change_min: float | None
    p_change_max: float | None
    net_profit_min: float | None
    net_profit_max: float | None
    revenue: float | None
    n_income: float | None
    summary: str | None


@dataclass(frozen=True, slots=True)
class InstrumentDQAnomalyView:
    """Open or quarantined data-quality anomaly affecting this instrument."""

    anomaly_id: int
    dataset_key: str
    trade_date: date | None
    severity: Literal["L1_REJECT_WRITE", "L2_QUARANTINE_ROW", "L3_DEGRADE_WITH_BADGE"]
    rule_code: str
    reason: str
    disposition: Literal["open", "quarantined", "resolved", "ignored"]
    detected_at: str


@dataclass(frozen=True, slots=True)
class InstrumentRiskProfileView:
    """Complete risk-minefield read model for one instrument at ``clock``."""

    clock: QueryClock | None
    data_available: bool
    window_days: int
    instrument_id: int
    ticker: str
    name: str
    asset_class: str
    exchange: str
    board: str | None
    etf_category: str | None
    settlement_cycle: int | None
    limit_pct: float | None
    nav_lag_days: int | None
    nav_as_of_date: date | None
    nav_premium_rate: float | None
    lagged_premium_rate: float | None
    latest_trade_date: date | None
    latest_close: float | None
    is_st: bool
    is_suspended: bool
    adj_status: str | None
    is_quarantined: bool
    quarantine_reasons: tuple[str, ...]
    risk_level: RiskLevel
    risk_flags: tuple[str, ...]
    share_float_events: tuple[ShareFloatEventView, ...]
    holder_trade_events: tuple[HolderTradeEventView, ...]
    repurchase_events: tuple[RepurchaseEventView, ...]
    earnings_events: tuple[EarningsEventView, ...]
    open_dq_anomalies: tuple[InstrumentDQAnomalyView, ...]


@dataclass(frozen=True, slots=True)
class _BarRiskSnapshot:
    latest_trade_date: date | None
    latest_close: float | None
    is_st: bool
    is_suspended: bool
    adj_status: str | None
    has_quarantined_bar: bool
    nav_as_of_date: date | None
    nav_premium_rate: float | None
    lagged_premium_rate: float | None
    etf_category: str | None
    settlement_cycle: int | None
    limit_pct: float | None
    ts_code_fallback: str | None


def _empty_bar_snapshot() -> _BarRiskSnapshot:
    return _BarRiskSnapshot(
        latest_trade_date=None,
        latest_close=None,
        is_st=False,
        is_suspended=False,
        adj_status=None,
        has_quarantined_bar=False,
        nav_as_of_date=None,
        nav_premium_rate=None,
        lagged_premium_rate=None,
        etf_category=None,
        settlement_cycle=None,
        limit_pct=None,
        ts_code_fallback=None,
    )


def _to_dq_view(row: DQAnomalyRow) -> InstrumentDQAnomalyView:
    return InstrumentDQAnomalyView(
        anomaly_id=row.anomaly_id,
        dataset_key=row.dataset_key,
        trade_date=row.trade_date,
        severity=row.severity,
        rule_code=row.rule_code,
        reason=row.reason,
        disposition=row.disposition,
        detected_at=row.detected_at,
    )


def _collect_event_risk_flags(
    *,
    share_floats: Sequence[ShareFloatEventView],
    has_active_reduction: bool,
    earnings: Sequence[EarningsEventView],
) -> list[str]:
    flags: list[str] = []
    if share_floats:
        flags.append("SHARE_UNLOCK")
        if any(is_large_unlock(ev.float_ratio) for ev in share_floats):
            flags.append("LARGE_SHARE_UNLOCK")
    if has_active_reduction:
        flags.append("INSIDER_REDUCTION")
    if earnings:
        flags.append("EARNINGS_EVENT")
        if any(
            (ev.p_change_min is not None and ev.p_change_min < 0.0)
            or (ev.net_profit_min is not None and ev.net_profit_min < 0.0)
            for ev in earnings
        ):
            flags.append("EARNINGS_NEGATIVE_ALERT")
    return flags


def _derive_risk_flags(
    *,
    is_quarantined: bool,
    is_st: bool,
    nav_lag_days: int | None,
    share_floats: Sequence[ShareFloatEventView],
    has_active_reduction: bool,
    earnings: Sequence[EarningsEventView],
    anomalies: Sequence[InstrumentDQAnomalyView],
) -> tuple[RiskLevel, tuple[str, ...]]:
    flags: list[str] = []
    if is_quarantined:
        flags.append("ADJ_QUARANTINED")
    if is_st:
        flags.append("ST_WARNING")
    flags.extend(
        _collect_event_risk_flags(
            share_floats=share_floats,
            has_active_reduction=has_active_reduction,
            earnings=earnings,
        )
    )
    if anomalies:
        flags.append("OPEN_DQ_ANOMALY")
    if nav_lag_days is not None and nav_lag_days > 0:
        flags.append("QDII_NAV_LAG")

    dedup = tuple(dict.fromkeys(flags))
    if any(flag in _HIGH_RISK_FLAGS for flag in dedup):
        level: RiskLevel = "high"
    elif dedup:
        level = "elevated"
    else:
        level = "normal"
    return level, dedup


class InstrumentRiskProfileQueryService:
    """PIT-enforced instrument risk-minefield profile query service."""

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

    def get_risk_profile(
        self,
        instrument_id: int,
        *,
        clock: QueryClock | None = None,
        window_days: int = 30,
    ) -> InstrumentRiskProfileView:
        """Assemble PIT-visible minefields, quarantine status, and QDII NAV lag."""
        if window_days < 1:
            raise AppQueryError(
                "window_days must be >= 1",
                code="RISK_PROFILE_INVALID_WINDOW",
                window_days=window_days,
            )

        meta = get_instrument_master(self._reference_store, instrument_id)
        clock_order = (
            ("etf_bar_daily", "eq_bar_daily")
            if meta is not None and meta.asset_class == "etf"
            else ("eq_bar_daily", "etf_bar_daily")
        )
        resolved_clock = resolve_default_clock(
            self._catalog_store, clock_order, clock=clock
        )

        if resolved_clock is None:
            if meta is None:
                raise AppQueryError(
                    "Instrument not found",
                    code="INSTRUMENT_NOT_FOUND",
                    instrument_id=instrument_id,
                )
            return self._empty_profile(meta, window_days=window_days)

        bar_snap = self._read_bar_snapshot(
            instrument_id=instrument_id,
            meta=meta,
            clock=resolved_clock,
        )
        if meta is None and bar_snap.latest_trade_date is None:
            raise AppQueryError(
                "Instrument not found",
                code="INSTRUMENT_NOT_FOUND",
                instrument_id=instrument_id,
            )

        share_floats = self._read_share_floats(
            instrument_id=instrument_id,
            clock=resolved_clock,
            window_days=window_days,
        )
        holder_trades, has_active_reduction = self._read_holder_trades(
            instrument_id=instrument_id,
            clock=resolved_clock,
            window_days=window_days,
        )
        repurchases = self._read_repurchases(
            instrument_id=instrument_id,
            clock=resolved_clock,
            window_days=window_days,
        )
        earnings = self._read_earnings_events(
            instrument_id=instrument_id,
            clock=resolved_clock,
            window_days=window_days,
        )
        anomalies = self._read_open_dq_anomalies(
            instrument_id=instrument_id,
            clock=resolved_clock,
        )

        is_quarantined = bar_snap.has_quarantined_bar or any(
            a.disposition == "quarantined" or a.rule_code == "ADJ_SUSPECT_JUMP"
            for a in anomalies
        )
        quarantine_reasons = self._collect_quarantine_reasons(
            is_quarantined=is_quarantined,
            bar_snap=bar_snap,
            anomalies=anomalies,
        )

        canonical_ticker = (
            meta.vendor_code
            if meta is not None
            else (bar_snap.ts_code_fallback or str(instrument_id))
        )
        name = meta.name if meta is not None else canonical_ticker
        asset_class = meta.asset_class if meta is not None else "stock"
        exchange = meta.exchange if meta is not None else "UNKNOWN"
        board = meta.board if meta is not None else None

        etf_category = (
            meta.etf_category
            if meta is not None and meta.etf_category is not None
            else bar_snap.etf_category
        )
        settlement_cycle = (
            bar_snap.settlement_cycle
            if bar_snap.settlement_cycle is not None
            else (meta.settlement_cycle if meta is not None else None)
        )
        limit_pct = (
            bar_snap.limit_pct
            if bar_snap.limit_pct is not None
            else (meta.price_limit_rate if meta is not None else None)
        )
        nav_lag_days = meta.nav_lag_days if meta is not None else None
        if asset_class == "etf" and nav_lag_days is None:
            nav_lag_days = classify_etf_record(
                ticker=canonical_ticker, name=name
            ).nav_lag_days

        risk_level, risk_flags = _derive_risk_flags(
            is_quarantined=is_quarantined,
            is_st=bar_snap.is_st,
            nav_lag_days=nav_lag_days,
            share_floats=share_floats,
            has_active_reduction=has_active_reduction,
            earnings=earnings,
            anomalies=anomalies,
        )
        effective_adj_status = (
            _ADJ_QUARANTINED_STATUS
            if bar_snap.has_quarantined_bar
            else bar_snap.adj_status
        )
        data_available = bool(
            bar_snap.latest_trade_date is not None
            or share_floats
            or holder_trades
            or repurchases
            or earnings
            or anomalies
        )
        return InstrumentRiskProfileView(
            clock=resolved_clock,
            data_available=data_available,
            window_days=window_days,
            instrument_id=instrument_id,
            ticker=canonical_ticker,
            name=name,
            asset_class=asset_class,
            exchange=exchange,
            board=board,
            etf_category=etf_category,
            settlement_cycle=settlement_cycle,
            limit_pct=limit_pct,
            nav_lag_days=nav_lag_days,
            nav_as_of_date=bar_snap.nav_as_of_date,
            nav_premium_rate=bar_snap.nav_premium_rate,
            lagged_premium_rate=bar_snap.lagged_premium_rate,
            latest_trade_date=bar_snap.latest_trade_date,
            latest_close=bar_snap.latest_close,
            is_st=bar_snap.is_st,
            is_suspended=bar_snap.is_suspended,
            adj_status=effective_adj_status,
            is_quarantined=is_quarantined,
            quarantine_reasons=quarantine_reasons,
            risk_level=risk_level,
            risk_flags=risk_flags,
            share_float_events=share_floats,
            holder_trade_events=holder_trades,
            repurchase_events=repurchases,
            earnings_events=earnings,
            open_dq_anomalies=anomalies,
        )

    @staticmethod
    def _empty_profile(
        meta: InstrumentMasterRow,
        *,
        window_days: int,
    ) -> InstrumentRiskProfileView:
        return InstrumentRiskProfileView(
            clock=None,
            data_available=False,
            window_days=window_days,
            instrument_id=meta.instrument_id,
            ticker=meta.vendor_code,
            name=meta.name,
            asset_class=meta.asset_class,
            exchange=meta.exchange,
            board=meta.board,
            etf_category=meta.etf_category,
            settlement_cycle=meta.settlement_cycle,
            limit_pct=meta.price_limit_rate,
            nav_lag_days=meta.nav_lag_days,
            nav_as_of_date=None,
            nav_premium_rate=None,
            lagged_premium_rate=None,
            latest_trade_date=None,
            latest_close=None,
            is_st=False,
            is_suspended=False,
            adj_status=None,
            is_quarantined=False,
            quarantine_reasons=(),
            risk_level="normal",
            risk_flags=(),
            share_float_events=(),
            holder_trade_events=(),
            repurchase_events=(),
            earnings_events=(),
            open_dq_anomalies=(),
        )

    def _lookup_is_st(
        self,
        *,
        instrument_id: int,
        target_date: date | None,
        clock: QueryClock,
    ) -> bool:
        if target_date is None:
            return False
        st_df = self._lake.query(
            "ref_security_status_intervals",
            clock=clock,
            instrument_ids=[instrument_id],
        )
        if st_df.is_empty():
            return False
        matched = st_df.filter(
            (pl.col("effective_from") <= target_date)
            & (pl.col("effective_to") > target_date)
        )
        if matched.is_empty():
            return False
        return bool(matched.sort("effective_from").get_column("is_st")[-1])

    def _read_bar_snapshot(
        self,
        *,
        instrument_id: int,
        meta: InstrumentMasterRow | None,
        clock: QueryClock,
    ) -> _BarRiskSnapshot:
        dataset_order = (
            ("etf_bar_daily", "eq_bar_daily")
            if meta is not None and meta.asset_class == "etf"
            else ("eq_bar_daily", "etf_bar_daily")
        )
        for dataset_key in dataset_order:
            df = query_recent_with_fallback(
                self._lake,
                dataset_key,
                clock=clock,
                lookback_days=_ETF_LOOKBACK_DAYS,
                instrument_ids=[instrument_id],
                include_quarantined=True,
            )
            if df.is_empty():
                continue
            ordered = df.sort("trade_date")
            rows = ordered.to_dicts()
            latest = rows[-1]
            td_raw = latest.get("trade_date")
            latest_td = td_raw if isinstance(td_raw, date) else None
            latest_close = safe_float(latest.get("close"))
            adj_status = (
                str(latest["adj_status"])
                if latest.get("adj_status") is not None
                else None
            )
            has_quarantined = any(
                str(r.get("adj_status") or "") == _ADJ_QUARANTINED_STATUS for r in rows
            )
            is_st = (
                self._lookup_is_st(
                    instrument_id=instrument_id, target_date=latest_td, clock=clock
                )
                if dataset_key == "eq_bar_daily"
                else False
            )
            is_susp = (
                bool(latest.get("is_suspended"))
                if dataset_key == "eq_bar_daily"
                else False
            )

            nav_as_of: date | None = None
            nav_prem: float | None = None
            lagged_prem: float | None = None
            etf_cat: str | None = None
            settle_cyc: int | None = None
            lim_pct: float | None = None
            if dataset_key == "etf_bar_daily":
                etf_prof = self._reference_store.get_etf_profile(instrument_id)
                if etf_prof is not None:
                    etf_cat = etf_prof.etf_category
                    settle_cyc = etf_prof.settlement_days
                    lim_pct = etf_prof.price_limit_rate
                    lag_days = etf_prof.nav_lag_days
                else:
                    lag_days = (
                        meta.nav_lag_days
                        if meta is not None and meta.nav_lag_days is not None
                        else 0
                    )
                nav_df = query_recent_with_fallback(
                    self._lake,
                    "etf_nav_daily",
                    clock=clock,
                    lookback_days=_ETF_LOOKBACK_DAYS,
                    instrument_ids=[instrument_id],
                )
                nav_rows = (
                    nav_df.sort("trade_date").to_dicts()
                    if not nav_df.is_empty()
                    else []
                )
                nav_as_of, lagged_prem = resolve_lagged_etf_premium(
                    nav_rows,
                    latest_close=latest_close,
                    latest_trade_date=latest_td,
                    existing_lagged_premium=None,
                    clock=clock,
                )
                if lag_days == 0 and lagged_prem is not None:
                    nav_prem = lagged_prem
                    lagged_prem = None
                elif (
                    lag_days == 0
                    and nav_as_of is not None
                    and latest_td is not None
                    and nav_as_of == latest_td
                    and latest_close is not None
                ):
                    latest_nav = latest_visible_unit_nav_for_date(
                        nav_rows, nav_as_of, clock=clock
                    )
                    if latest_nav is not None and latest_nav > 0.0:
                        nav_prem = (latest_close - latest_nav) / latest_nav

            return _BarRiskSnapshot(
                latest_trade_date=latest_td,
                latest_close=latest_close,
                is_st=is_st,
                is_suspended=is_susp,
                adj_status=adj_status,
                has_quarantined_bar=has_quarantined,
                nav_as_of_date=nav_as_of,
                nav_premium_rate=nav_prem,
                lagged_premium_rate=lagged_prem,
                etf_category=etf_cat,
                settlement_cycle=settle_cyc,
                limit_pct=lim_pct,
                ts_code_fallback=(
                    meta.vendor_code if meta is not None else str(instrument_id)
                ),
            )
        return _empty_bar_snapshot()

    def _read_share_floats(
        self,
        *,
        instrument_id: int,
        clock: QueryClock,
        window_days: int,
    ) -> tuple[ShareFloatEventView, ...]:
        df = self._lake.query(
            "corp_share_unlock_events",
            clock=clock,
            instrument_ids=[instrument_id],
        )
        if df.is_empty():
            return ()
        df = aggregate_share_float_by_unlock_date(
            active_unlock_versions(df, as_of=clock.as_of_date)
        )
        win_start = shift_date_clamped(clock.as_of_date, -window_days)
        win_end = shift_date_clamped(clock.as_of_date, window_days)
        filtered = df.filter(
            ((pl.col("unlock_date") >= win_start) & (pl.col("unlock_date") <= win_end))
            | (pl.col("ann_date") >= win_start)
        ).sort(["unlock_date", "ann_date"], descending=[False, True])
        events: list[ShareFloatEventView] = []
        for row in filtered.to_dicts():
            ann_d = row.get("ann_date")
            flt_d = row.get("unlock_date")
            if not isinstance(ann_d, date) or not isinstance(flt_d, date):
                continue
            events.append(
                ShareFloatEventView(
                    ann_date=ann_d,
                    float_date=flt_d,
                    float_share=safe_float(row.get("unlock_shares")),
                    float_ratio=safe_float(row.get("unlock_share_ratio")),
                    holder_name=str(row.get("holder_name") or ""),
                    share_type=str(row.get("share_type") or ""),
                )
            )
        return tuple(events)

    def _read_holder_trades(
        self,
        *,
        instrument_id: int,
        clock: QueryClock,
        window_days: int,
    ) -> tuple[tuple[HolderTradeEventView, ...], bool]:
        win_start = shift_date_clamped(clock.as_of_date, -window_days)
        win_horizon = shift_date_clamped(clock.as_of_date, window_days)
        # Query without start_date so reduction/increase plans announced > window_days
        # ago remain visible while their execution window [begin_date, close_date] is
        # still active on clock.as_of_date (aligned with TodaySummary & PanelBuilder).
        df = self._lake.query(
            "corp_insider_trade_events",
            clock=clock,
            instrument_ids=[instrument_id],
        )
        if df.is_empty():
            return (), False
        classified = classify_holder_trade_stage(df)
        has_active_reduction = not filter_active_reduction_risk(
            classified,
            as_of_date=clock.as_of_date,
            lookback_days=window_days,
        ).is_empty()
        events: list[HolderTradeEventView] = []
        for row in classified.sort("ann_date", descending=True).to_dicts():
            ann_d = row.get("ann_date")
            if not isinstance(ann_d, date):
                continue
            begin_d = row.get("begin_date")
            close_d = row.get("close_date")
            raw_stage = str(row.get("trade_stage") or "actual")
            stage: HolderTradeStage = (
                "plan"
                if raw_stage == "plan"
                else "plan_summary"
                if raw_stage == "plan_summary"
                else "actual"
            )
            is_active_plan = (
                stage == "plan"
                and isinstance(close_d, date)
                and close_d >= clock.as_of_date
                and (not isinstance(begin_d, date) or begin_d <= win_horizon)
            )
            if ann_d < win_start and not is_active_plan:
                continue
            events.append(
                HolderTradeEventView(
                    ann_date=ann_d,
                    holder_name=str(row.get("holder_name") or ""),
                    holder_type=(
                        str(row["holder_type"])
                        if row.get("holder_type") is not None
                        else None
                    ),
                    in_de=str(row.get("trade_direction") or ""),
                    change_vol=safe_float(row.get("change_shares")),
                    change_ratio=safe_float(row.get("change_ratio")),
                    after_share=safe_float(row.get("post_trade_shares")),
                    after_ratio=safe_float(row.get("post_trade_holding_ratio")),
                    avg_price=safe_float(row.get("avg_price")),
                    begin_date=begin_d if isinstance(begin_d, date) else None,
                    close_date=close_d if isinstance(close_d, date) else None,
                    trade_stage=stage,
                )
            )
        return tuple(events), has_active_reduction

    def _read_repurchases(
        self,
        *,
        instrument_id: int,
        clock: QueryClock,
        window_days: int,
    ) -> tuple[RepurchaseEventView, ...]:
        win_start = shift_date_clamped(clock.as_of_date, -window_days)
        df = self._lake.query(
            "corp_repurchase_events",
            clock=clock,
            start_date=win_start,
            instrument_ids=[instrument_id],
        )
        if df.is_empty():
            return ()
        df = classify_and_dedup_repurchases(df).with_columns(
            unresolved_repurchase().alias("_ambiguous")
        )
        events: list[RepurchaseEventView] = []
        for row in df.sort("ann_date", descending=True).to_dicts():
            ann_d = row.get("ann_date")
            if not isinstance(ann_d, date):
                continue
            end_d = row.get("cutoff_date")
            exp_d = row.get("expiration_date")
            stage = format_repurchase_stage(row.get("stage"))
            raw_event_key = row.get("event_key")
            event_key = (
                str(raw_event_key)
                if raw_event_key is not None and str(raw_event_key).strip()
                else None
            )
            if row["_ambiguous"]:
                stage += " · 披露关系待核"
                disclosure_status: str | None = "ambiguous"
            elif row["superseded_date"] and row["superseded_date"] <= clock.as_of_date:
                stage += " · 原披露已更正"
                disclosure_status = "superseded"
            else:
                disclosure_status = "effective"
            events.append(
                RepurchaseEventView(
                    ann_date=ann_d,
                    end_date=end_d if isinstance(end_d, date) else None,
                    exp_date=exp_d if isinstance(exp_d, date) else None,
                    proc=stage,
                    vol=safe_float(row.get("repurchased_shares")),
                    amount=safe_float(row.get("amount")),
                    event_key=event_key,
                    disclosure_status=disclosure_status,
                )
            )
        return tuple(events)

    def _read_earnings_events(
        self,
        *,
        instrument_id: int,
        clock: QueryClock,
        window_days: int,
    ) -> tuple[EarningsEventView, ...]:
        win_start = shift_date_clamped(clock.as_of_date, -window_days)
        df = self._lake.query(
            "fin_earnings_events",
            clock=clock,
            start_date=win_start,
            instrument_ids=[instrument_id],
        )
        if df.is_empty():
            return ()
        events: list[EarningsEventView] = []
        for row in df.sort("ann_date", descending=True).to_dicts():
            ann_d = row.get("ann_date")
            if not isinstance(ann_d, date):
                continue
            end_d = row.get("period_end_date")
            events.append(
                EarningsEventView(
                    ann_date=ann_d,
                    end_date=end_d if isinstance(end_d, date) else None,
                    event_type=str(row.get("event_type") or ""),
                    p_change_min=safe_float(row.get("net_profit_yoy_min")),
                    p_change_max=safe_float(row.get("net_profit_yoy_max")),
                    net_profit_min=safe_float(row.get("net_profit_min")),
                    net_profit_max=safe_float(row.get("net_profit_max")),
                    revenue=safe_float(row.get("total_revenue")),
                    n_income=safe_float(row.get("net_profit_parent")),
                    summary=(
                        str(row["summary"]) if row.get("summary") is not None else None
                    ),
                )
            )
        return tuple(events)

    def _read_open_dq_anomalies(
        self,
        *,
        instrument_id: int,
        clock: QueryClock,
    ) -> tuple[InstrumentDQAnomalyView, ...]:
        rows = list_visible_instrument_dq_anomalies(
            self._catalog_store,
            instrument_id,
            clock=clock,
            dispositions=_OPEN_DQ_DISPOSITIONS,
        )
        return tuple(_to_dq_view(row) for row in rows)

    @staticmethod
    def _collect_quarantine_reasons(
        *,
        is_quarantined: bool,
        bar_snap: _BarRiskSnapshot,
        anomalies: Sequence[InstrumentDQAnomalyView],
    ) -> tuple[str, ...]:
        reasons = [
            a.reason
            for a in anomalies
            if a.disposition == "quarantined" or a.rule_code == "ADJ_SUSPECT_JUMP"
        ]
        if is_quarantined and not reasons and bar_snap.has_quarantined_bar:
            reasons.append(
                "Unexplained adjustment-factor jump detected (adj_status=SUSPECT_JUMP)"
            )
        return tuple(dict.fromkeys(reasons))
