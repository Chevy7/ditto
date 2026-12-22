"""Read-only System v2 data health query service (R8 compliant)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Final, Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    DQAnomalyRow,
    HistoricalDriftRow,
    LakeCatalogStore,
)
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.ingestion.waves import WAVE_DEFINITIONS
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.query_clock import QueryClock

__all__ = [
    "BUSINESS_USE_REQUIREMENTS",
    "DATASET_AFFECTED_USES",
    "FRED_STALENESS_THRESHOLDS_DAYS",
    "SILENT_DRIFT_LOOKBACK_DAYS",
    "BusinessUseSpec",
    "DatasetHealthEntry",
    "StaleFredSeriesEntry",
    "SystemDataHealthQueryService",
    "SystemDataHealthView",
    "UpstreamSourceStatusView",
    "UseReadinessEntry",
    "UseReadinessStatus",
    "WaveHealthSummary",
]

type UseReadinessStatus = Literal["ready", "degraded", "blocked", "not_initialized"]

_LOGGER: Final = logging.getLogger(__name__)
_SHANGHAI_TZ: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")
_A_SHARE_CLOSE_HOUR: Final[int] = 15
FRED_STALENESS_THRESHOLDS_DAYS: Final[dict[str, int]] = {
    "daily": 7,
    "weekly": 16,
    "monthly": 48,
    "quarterly": 115,
}
SILENT_DRIFT_LOOKBACK_DAYS: Final[int] = 3


@dataclass(frozen=True, slots=True)
class BusinessUseSpec:
    """Dataset dependency specification for one workstation business use."""

    use_key: Literal[
        "market_watch",
        "selection",
        "factor_research",
        "next_day_signals",
        "review",
    ]
    label: str
    required_datasets: tuple[str, ...]


BUSINESS_USE_REQUIREMENTS: Final[tuple[BusinessUseSpec, ...]] = (
    BusinessUseSpec(
        use_key="market_watch",
        label="看盘",
        required_datasets=(
            "eq_bar_daily",
            "etf_bar_daily",
            "idx_bar_daily",
            "macro_cn_indicator_vintages",
        ),
    ),
    BusinessUseSpec(
        use_key="selection",
        label="选股",
        required_datasets=(
            "eq_bar_daily",
            "eq_valuation_daily",
            "fin_metric_vintages",
            "etf_bar_daily",
        ),
    ),
    BusinessUseSpec(
        use_key="factor_research",
        label="因子研究",
        required_datasets=(
            "eq_bar_daily",
            "eq_valuation_daily",
            "fin_statement_vintages",
            "fin_metric_vintages",
            "idx_bar_daily",
        ),
    ),
    BusinessUseSpec(
        use_key="next_day_signals",
        label="次日信号",
        required_datasets=(
            "eq_bar_daily",
            "eq_valuation_daily",
            "etf_bar_daily",
            "idx_bar_daily",
            "fin_metric_vintages",
        ),
    ),
    BusinessUseSpec(
        use_key="review",
        label="复盘",
        required_datasets=(
            "eq_bar_daily",
            "etf_bar_daily",
            "idx_bar_daily",
            "idx_valuation_daily",
            "macro_cn_indicator_vintages",
        ),
    ),
)

DATASET_AFFECTED_USES: Final[dict[str, tuple[str, ...]]] = {
    "eq_bar_daily": ("market_chart", "watchlist", "backtest", "paper_trading"),
    "eq_valuation_daily": ("factor_screening", "backtest", "selection"),
    "eq_moneyflow_daily": ("smart_money_radar", "factor_screening"),
    "eq_chip_distribution_daily": ("chip_distribution", "factor_screening"),
    "fin_statement_vintages": ("fundamental_factors", "backtest"),
    "fin_metric_vintages": ("fundamental_factors", "backtest", "selection"),
    "fin_earnings_events": ("earnings_monitor", "instrument_risk_flags"),
    "eq_limit_hit_daily": ("market_breadth", "sentiment_radar"),
    "eq_dragon_tiger_seat_daily": ("smart_money_radar",),
    "idx_sector_moneyflow_daily": ("sector_rotation", "markets_heatmap"),
    "eq_margin_daily": ("instrument_risk_flags", "leverage_monitor"),
    "corp_equity_pledge_weekly": ("instrument_risk_flags", "leverage_monitor"),
    "corp_share_unlock_events": ("instrument_risk_flags", "unlock_calendar"),
    "corp_repurchase_events": ("corporate_actions", "instrument_risk_flags"),
    "corp_holder_count_events": ("ownership_concentration", "factor_screening"),
    "corp_insider_trade_events": ("insider_activity", "instrument_risk_flags"),
    "etf_bar_daily": (
        "market_chart",
        "watchlist",
        "etf_screening",
        "backtest",
    ),
    "etf_nav_daily": (
        "etf_screening",
        "etf_premium_discount",
        "etf_flow_monitor",
    ),
    "etf_dividend_events": ("etf_total_return", "backtest"),
    "idx_bar_daily": ("market_context", "benchmark", "backtest"),
    "idx_global_bar_daily": ("market_context", "global_macro"),
    "idx_constituent_weight_monthly": ("benchmark_attribution", "sector_rotation"),
    "idx_valuation_daily": ("market_context", "valuation_radar"),
    "fut_index_basis_daily": ("market_context", "hedging_cost"),
    "rate_cn_yield_daily": ("market_context", "china_macro", "equity_bond_spread"),
    "rate_us_yield_daily": ("market_context", "global_macro"),
    "fx_bar_daily": ("market_context", "global_macro"),
    "commodity_spot_bar_daily": ("market_context", "global_macro"),
    "macro_us_indicator_vintages": ("market_context", "global_macro"),
    "macro_cn_indicator_vintages": (
        "market_context",
        "china_macro",
        "equity_bond_spread",
    ),
    "corp_dividend_events": ("total_return_adjustment", "backtest"),
    "ref_industry_intervals": (
        "sector_rotation",
        "markets_heatmap",
        "factor_neutralize",
    ),
    "ref_security_status_intervals": (
        "tradable_mask",
        "instrument_risk_flags",
        "backtest",
    ),
    "ref_margin_eligibility_intervals": (
        "instrument_risk_flags",
        "leverage_monitor",
    ),
}


@dataclass(frozen=True, slots=True)
class WaveHealthSummary:
    """Timeline status for one decoupled ingestion wave."""

    wave: str
    label: str
    schedule_time_shanghai: str
    cron: str
    latest_status: str
    last_run_at: str | None
    last_duration_ms: float | None
    ready_datasets: int
    total_datasets: int
    failed_datasets: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DatasetHealthEntry:
    """Watermark and storage status for one of the 34 physical lake datasets."""

    dataset_key: str
    family: str
    wave: str
    latest_business_date: date | None
    row_count: int
    lake_generation_id: int
    status: str
    source: str
    degraded_reason: str | None
    optional_skip: bool
    updated_at: str | None


@dataclass(frozen=True, slots=True)
class UpstreamSourceStatusView:
    """Read-only status of one external provider (never exposes credentials)."""

    provider: str
    role: Literal["primary", "secondary", "emergency_fallback"]
    active: bool
    status: Literal["ready", "degraded", "standby", "unconfigured"]
    detail: str


@dataclass(frozen=True, slots=True)
class UseReadinessEntry:
    """Readiness projection for one workstation business use."""

    use_key: str
    label: str
    status: UseReadinessStatus
    latest_available_date: date | None
    required_datasets: tuple[str, ...]
    missing_datasets: tuple[str, ...]
    degraded_datasets: tuple[str, ...]
    recovery_action: str | None = None


@dataclass(frozen=True, slots=True)
class StaleFredSeriesEntry:
    """FRED indicator whose latest observation age exceeds its frequency threshold."""

    indicator_code: str
    frequency: str
    latest_obs_date: date | None
    age_days: int | None
    threshold_days: int


@dataclass(frozen=True, slots=True)
class SystemDataHealthView:
    """Complete read-only projection powering ``GET /api/v1/system/data-health``."""

    overall_status: Literal["healthy", "degraded", "critical"]
    affected_uses: tuple[str, ...]
    current_clock: QueryClock
    waves: tuple[WaveHealthSummary, ...]
    datasets: tuple[DatasetHealthEntry, ...]
    anomalies: tuple[DQAnomalyRow, ...]
    drift_logs: tuple[HistoricalDriftRow, ...]
    sqlite_size_bytes: int
    sqlite_budget_bytes: int
    sqlite_within_budget: bool
    upstream_sources: tuple[UpstreamSourceStatusView, ...]
    service_alive: bool = True
    lake_initialized: bool = True
    latest_available_date: date | None = None
    recommended_action: str | None = None
    use_readiness: tuple[UseReadinessEntry, ...] = ()
    stale_fred_series: tuple[StaleFredSeriesEntry, ...] = ()
    silent_historical_drifts: tuple[HistoricalDriftRow, ...] = ()
    anomaly_tickers: Mapping[int, str] = field(default_factory=dict)


def _is_populated_watermark(wm: DatasetWatermarkRow | None) -> bool:
    return wm is not None and wm.latest_business_date is not None and wm.row_count > 0


def _evaluate_one_use(
    spec: BusinessUseSpec,
    watermarks_by_key: dict[str, DatasetWatermarkRow],
    *,
    calendar_seeded: bool,
    fallback_enabled: bool,
    any_populated_required: bool,
) -> UseReadinessEntry:
    failed_req: list[str] = []
    missing_req: list[str] = []
    degraded_req: list[str] = []
    usable_dates: list[date] = []

    for ds in spec.required_datasets:
        wm = watermarks_by_key.get(ds)
        if wm is None or not _is_populated_watermark(wm):
            missing_req.append(ds)
            continue
        if wm.status in {"failed", "empty_suspect"}:
            failed_req.append(ds)
            continue
        if wm.latest_business_date is not None and wm.status in {
            "ready",
            "degraded",
            "optional_skip",
        }:
            usable_dates.append(wm.latest_business_date)
        if wm.status == "degraded":
            degraded_req.append(ds)

    latest_date = (
        min(usable_dates)
        if (
            calendar_seeded
            and not missing_req
            and not failed_req
            and len(usable_dates) == len(spec.required_datasets)
        )
        else None
    )
    if not calendar_seeded or missing_req:
        status: UseReadinessStatus = "not_initialized"
        if (
            not calendar_seeded
            or not any_populated_required
            or len(missing_req) == len(spec.required_datasets)
        ):
            action: str | None = "bootstrap_lake"
        else:
            action = f"trigger_wave:{LAKE_DATASET_SPECS[missing_req[0]].wave}"
    elif failed_req:
        status = "blocked"
        action = f"refetch:{failed_req[0]}"
    elif degraded_req or fallback_enabled:
        status = "degraded"
        action = (
            "restore_primary_source"
            if fallback_enabled
            else f"refetch:{degraded_req[0]}"
        )
    else:
        status = "ready"
        action = None

    return UseReadinessEntry(
        use_key=spec.use_key,
        label=spec.label,
        status=status,
        latest_available_date=latest_date,
        required_datasets=spec.required_datasets,
        missing_datasets=(*failed_req, *missing_req),
        degraded_datasets=tuple(degraded_req),
        recovery_action=action,
    )


def _pick_recommended_action(
    use_readiness: tuple[UseReadinessEntry, ...],
    *,
    calendar_seeded: bool,
    any_populated_required: bool,
    fallback_enabled: bool,
    failed_datasets: list[str],
) -> str | None:
    if not calendar_seeded or not any_populated_required:
        return "bootstrap_lake"
    blocked_action = next(
        (u.recovery_action for u in use_readiness if u.status == "blocked"), None
    )
    if blocked_action:
        return blocked_action
    if failed_datasets:
        return f"refetch:{failed_datasets[0]}"
    uninit = [entry for entry in use_readiness if entry.status == "not_initialized"]
    if uninit:
        return uninit[0].recovery_action
    if fallback_enabled:
        return "restore_primary_source"
    return next(
        (u.recovery_action for u in use_readiness if u.status == "degraded"),
        None,
    )


class SystemDataHealthQueryService:
    """Read-only System v2 data health facade backed by Tier 2 SQLite control store."""

    def __init__(
        self,
        *,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        fallback_guard: FuyaoEmergencyFallbackGuard,
        tushare_configured: bool = True,
        fred_configured: bool = True,
        lake_reader: LakePartitionReader | None = None,
    ) -> None:
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._fallback = fallback_guard
        self._tushare_configured = tushare_configured
        self._fred_configured = fred_configured
        self._lake_reader = lake_reader

    def _detect_stale_fred_series(
        self,
        *,
        today: date,
    ) -> tuple[StaleFredSeriesEntry, ...]:
        """Flag FRED indicators exceeding frequency-aware staleness thresholds."""
        if self._lake_reader is None or not self._fred_configured:
            return ()
        if "all" not in self._lake_reader.list_partitions(
            "macro_us_indicator_vintages"
        ):
            return ()
        try:
            fred_df = self._lake_reader.read_partition(
                "macro_us_indicator_vintages",
                "all",
                columns=["indicator_code", "obs_date", "frequency"],
            )
        except (OSError, pl.exceptions.PolarsError, RuntimeError, ValueError) as exc:
            _LOGGER.warning(
                "Failed to read macro_us_indicator_vintages for staleness check: %s",
                exc,
            )
            return (
                StaleFredSeriesEntry(
                    indicator_code="__FRED_LAKE_READ_ERROR__",
                    frequency="daily",
                    latest_obs_date=None,
                    age_days=None,
                    threshold_days=0,
                ),
            )
        if fred_df.is_empty():
            return ()
        grouped = (
            fred_df.sort(["indicator_code", "obs_date"])
            .group_by("indicator_code")
            .agg(
                pl.col("obs_date").max().alias("max_obs"),
                pl.col("frequency").drop_nulls().last().alias("freq"),
            )
            .sort("indicator_code")
        )
        stale: list[StaleFredSeriesEntry] = []
        for row in grouped.iter_rows(named=True):
            code = str(row["indicator_code"] or "").strip()
            if not code:
                continue
            freq = str(row["freq"] or "monthly").strip().lower()
            threshold = FRED_STALENESS_THRESHOLDS_DAYS.get(freq, 48)
            latest_obs = row["max_obs"]
            if not isinstance(latest_obs, date):
                stale.append(
                    StaleFredSeriesEntry(
                        indicator_code=code,
                        frequency=freq,
                        latest_obs_date=None,
                        age_days=None,
                        threshold_days=threshold,
                    )
                )
                continue
            age = (today - latest_obs).days
            if age > threshold:
                stale.append(
                    StaleFredSeriesEntry(
                        indicator_code=code,
                        frequency=freq,
                        latest_obs_date=latest_obs,
                        age_days=age,
                        threshold_days=threshold,
                    )
                )
        return tuple(stale)

    @staticmethod
    def _detect_silent_historical_drifts(
        drift_logs: tuple[HistoricalDriftRow, ...],
        *,
        fallback_anchor: date,
    ) -> tuple[HistoricalDriftRow, ...]:
        """Highlight retroactive edits/deletions affecting >3-day-old dates."""
        flagged: list[HistoricalDriftRow] = []
        for row in drift_logs:
            if row.rows_modified <= 0 and row.rows_removed <= 0:
                continue
            if row.business_date_min is None:
                continue
            anchor = fallback_anchor
            if row.recorded_at:
                try:
                    anchor = datetime.fromisoformat(row.recorded_at).date()
                except ValueError:
                    anchor = row.business_date_max or fallback_anchor
            elif row.business_date_max is not None:
                anchor = row.business_date_max
            if (anchor - row.business_date_min).days > SILENT_DRIFT_LOOKBACK_DAYS:
                flagged.append(row)
        return tuple(flagged)

    def _build_wave_summaries(
        self,
        watermarks_by_key: dict[str, DatasetWatermarkRow],
    ) -> tuple[WaveHealthSummary, ...]:
        wave_summaries: list[WaveHealthSummary] = []
        for wave_name, wave_spec in WAVE_DEFINITIONS.items():
            runs = self._catalog_store.list_ingestion_runs(wave=wave_name, limit=25)
            last_run = runs[0] if runs else None
            ready_cnt = sum(
                1
                for ds in wave_spec.datasets
                if (wm := watermarks_by_key.get(ds)) is not None
                and wm.status in {"ready", "optional_skip"}
            )
            failed_ds = tuple(
                ds
                for ds in wave_spec.datasets
                if (wm := watermarks_by_key.get(ds)) is not None
                and wm.status in {"failed", "empty_suspect"}
            )
            wave_status = (
                "failed"
                if failed_ds
                else (last_run.status if last_run is not None else "idle")
            )
            wave_summaries.append(
                WaveHealthSummary(
                    wave=wave_name,
                    label=wave_spec.label,
                    schedule_time_shanghai=wave_spec.schedule_time_shanghai,
                    cron=wave_spec.cron,
                    latest_status=wave_status,
                    last_run_at=last_run.started_at if last_run else None,
                    last_duration_ms=last_run.duration_ms if last_run else None,
                    ready_datasets=ready_cnt,
                    total_datasets=len(wave_spec.datasets),
                    failed_datasets=failed_ds,
                )
            )
        return tuple(wave_summaries)

    def _build_upstream_sources(
        self,
        *,
        fallback_enabled: bool,
        fallback_reason: str | None,
    ) -> tuple[UpstreamSourceStatusView, ...]:
        return (
            UpstreamSourceStatusView(
                provider="tushare",
                role="primary",
                active=not fallback_enabled,
                status="ready" if self._tushare_configured else "unconfigured",
                detail=(
                    "Primary A-share, ETF, index, futures, and financial source"
                    if self._tushare_configured
                    else "Tushare token not configured"
                ),
            ),
            UpstreamSourceStatusView(
                provider="fred",
                role="secondary",
                active=True,
                status="ready" if self._fred_configured else "unconfigured",
                detail=(
                    "US macro & ALFRED vintage source "
                    + "(9 PIT + daily/weekly liquidity series)"
                    if self._fred_configured
                    else "FRED API key not configured"
                ),
            ),
            UpstreamSourceStatusView(
                provider="cn_bond_yield",
                role="secondary",
                active=True,
                status="ready",
                detail=(
                    "Eastmoney DataCenter + ChinaBond official sovereign yield curve"
                ),
            ),
            UpstreamSourceStatusView(
                provider="fuyao_fallback",
                role="emergency_fallback",
                active=fallback_enabled,
                status="degraded" if fallback_enabled else "standby",
                detail=(
                    f"ACTIVE emergency fallback ({fallback_reason or 'operator'})"
                    if fallback_enabled
                    else "Standby: manual activation only when Tushare is down"
                ),
            ),
        )

    @staticmethod
    def _collect_dataset_health(
        watermarks_by_key: dict[str, DatasetWatermarkRow],
    ) -> tuple[
        tuple[DatasetHealthEntry, ...],
        set[str],
        list[str],
        list[date],
        bool,
        bool,
    ]:
        dataset_entries: list[DatasetHealthEntry] = []
        affected_uses: set[str] = set()
        failed_datasets: list[str] = []
        available_dates: list[date] = []
        has_critical = False
        has_degraded = False
        for dataset_key in sorted(LAKE_DATASET_SPECS):
            spec = LAKE_DATASET_SPECS[dataset_key]
            wm = watermarks_by_key.get(dataset_key)
            status = wm.status if wm is not None else "pending"
            if (
                wm is not None
                and wm.latest_business_date is not None
                and status in {"ready", "degraded"}
            ):
                available_dates.append(wm.latest_business_date)
            if status in {"failed", "empty_suspect"}:
                has_critical = True
                failed_datasets.append(dataset_key)
                affected_uses.update(
                    DATASET_AFFECTED_USES.get(dataset_key, ("data_completeness",))
                )
            elif status == "degraded":
                has_degraded = True
                affected_uses.update(
                    DATASET_AFFECTED_USES.get(dataset_key, ("data_freshness",))
                )
            dataset_entries.append(
                DatasetHealthEntry(
                    dataset_key=dataset_key,
                    family=spec.family,
                    wave=spec.wave,
                    latest_business_date=wm.latest_business_date if wm else None,
                    row_count=wm.row_count if wm else 0,
                    lake_generation_id=wm.lake_generation_id if wm else 0,
                    status=status,
                    source=wm.source if wm else "tushare",
                    degraded_reason=wm.degraded_reason if wm else None,
                    optional_skip=wm.optional_skip if wm else False,
                    updated_at=wm.updated_at if wm else None,
                )
            )
        return (
            tuple(dataset_entries),
            affected_uses,
            failed_datasets,
            available_dates,
            has_critical,
            has_degraded,
        )

    def get_data_health(self) -> SystemDataHealthView:
        """Assemble the full read-only System v2 data health snapshot."""
        now_shanghai = datetime.now(_SHANGHAI_TZ)
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = (
            "POST_CLOSE" if now_shanghai.hour >= _A_SHARE_CLOSE_HOUR else "PRE_OPEN"
        )
        current_clock = QueryClock(as_of_date=now_shanghai.date(), phase=phase)

        watermarks_by_key: dict[str, DatasetWatermarkRow] = {
            row.dataset_key: row for row in self._catalog_store.list_watermarks()
        }
        (
            dataset_entries,
            affected_uses,
            failed_datasets,
            available_dates,
            has_critical,
            has_degraded,
        ) = self._collect_dataset_health(watermarks_by_key)

        wave_summaries = self._build_wave_summaries(watermarks_by_key)
        anomalies = tuple(self._catalog_store.list_dq_anomalies(limit=100))
        anomaly_iids = [
            a.instrument_id for a in anomalies if a.instrument_id is not None
        ]
        anomaly_tickers = (
            self._reference_store.get_ts_codes_by_ids(anomaly_iids)
            if anomaly_iids
            else {}
        )
        drift_logs = tuple(self._catalog_store.list_drift_logs(limit=50))
        stale_fred_series = self._detect_stale_fred_series(today=now_shanghai.date())
        silent_historical_drifts = self._detect_silent_historical_drifts(
            drift_logs, fallback_anchor=now_shanghai.date()
        )
        if stale_fred_series:
            has_degraded = True
            affected_uses.add("global_macro")
        if silent_historical_drifts:
            has_degraded = True
            affected_uses.add("historical_drift_audit")
        ref_budget = self._reference_store.check_size_budget()
        cat_budget = self._catalog_store.check_size_budget()
        sqlite_total_bytes = ref_budget.total_bytes + cat_budget.total_bytes
        sqlite_budget_bytes = cat_budget.budget_bytes
        sqlite_within_budget = sqlite_total_bytes <= sqlite_budget_bytes
        if not sqlite_within_budget:
            has_critical = True
            affected_uses.add("state_store_budget")

        fb_state = self._fallback.get_state()
        if fb_state.enabled:
            has_degraded = True
            affected_uses.add("emergency_fallback_active")

        cal_min, cal_max = self._reference_store.calendar_bounds()
        calendar_seeded = cal_min is not None and cal_max is not None
        if not calendar_seeded:
            has_degraded = True
            affected_uses.add("trading_calendar_unseeded")

        all_required = {
            ds for spec in BUSINESS_USE_REQUIREMENTS for ds in spec.required_datasets
        }
        any_populated_required = any(
            _is_populated_watermark(watermarks_by_key.get(ds)) for ds in all_required
        )
        use_readiness = tuple(
            _evaluate_one_use(
                spec,
                watermarks_by_key,
                calendar_seeded=calendar_seeded,
                fallback_enabled=fb_state.enabled,
                any_populated_required=any_populated_required,
            )
            for spec in BUSINESS_USE_REQUIREMENTS
        )
        lake_initialized = calendar_seeded and all(
            _is_populated_watermark(watermarks_by_key.get(ds)) for ds in all_required
        )
        if not lake_initialized:
            has_degraded = True
        affected_uses.update(
            entry.use_key
            for entry in use_readiness
            if entry.status in {"blocked", "not_initialized", "degraded"}
        )

        upstream_sources = self._build_upstream_sources(
            fallback_enabled=fb_state.enabled,
            fallback_reason=fb_state.reason,
        )
        overall: Literal["healthy", "degraded", "critical"] = (
            "critical" if has_critical else ("degraded" if has_degraded else "healthy")
        )
        return SystemDataHealthView(
            overall_status=overall,
            affected_uses=tuple(sorted(affected_uses)),
            current_clock=current_clock,
            waves=wave_summaries,
            datasets=dataset_entries,
            anomalies=anomalies,
            drift_logs=drift_logs,
            sqlite_size_bytes=sqlite_total_bytes,
            sqlite_budget_bytes=sqlite_budget_bytes,
            sqlite_within_budget=sqlite_within_budget,
            upstream_sources=upstream_sources,
            service_alive=True,
            lake_initialized=lake_initialized,
            latest_available_date=max(available_dates) if available_dates else None,
            recommended_action=_pick_recommended_action(
                use_readiness,
                calendar_seeded=calendar_seeded,
                any_populated_required=any_populated_required,
                fallback_enabled=fb_state.enabled,
                failed_datasets=failed_datasets,
            ),
            use_readiness=use_readiness,
            stale_fred_series=stale_fred_series,
            silent_historical_drifts=silent_historical_drifts,
            anomaly_tickers=anomaly_tickers,
        )
