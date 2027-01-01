"""Read-only System v2 data health query service (R8 compliant)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Final, Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    DQAnomalyRow,
    HistoricalDriftRow,
    IngestionRunRow,
    LakeCatalogStore,
)
from ditto_data.ingestion.bootstrap_lock import is_bootstrap_lock_active
from ditto_data.ingestion.doctor import CalendarHoleAuditEntry, DataLakeDoctor
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.ingestion.signal_gate import (
    PerStrategyGateDecision,
    StrategyDatasetRequirement,
    evaluate_per_strategy_signal_gate,
)
from ditto_data.ingestion.waves import WAVE_DEFINITIONS
from ditto_data.lake.layout import (
    LAKE_DATASET_SPECS,
    AuthorityTier,
    CriticalityTier,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_runtime import get_upstream_transport_telemetry
from ditto_features.panel.strategy_dependencies import (
    extract_strategy_ast_datasets,
)
from ditto_kernel.query_clock import QueryClock
from ditto_platform.foundation import logger
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupError,
    WorkstationBackupService,
)
from ditto_strategy.specs.models import StrategySpec, matches_spec_hash
from ditto_strategy.specs.store import EodSignalStorePort, StrategySpecStorePort

from ditto_application.queries.signal_dispatch import (
    SignalDispatch,
    describe_dispatch,
    recovered_datasets,
)

__all__ = [
    "BUSINESS_USE_REQUIREMENTS",
    "DATASET_AFFECTED_USES",
    "FRED_STALENESS_THRESHOLDS_DAYS",
    "SILENT_DRIFT_LOOKBACK_DAYS",
    "BusinessUseSpec",
    "DatasetHealthEntry",
    "IngestionTelemetryView",
    "SignalReadinessSources",
    "StaleFredSeriesEntry",
    "SystemDataHealthQueryService",
    "SystemDataHealthView",
    "UpstreamSourceStatusView",
    "UseReadinessEntry",
    "UseReadinessStatus",
    "WaveHealthSummary",
]


type UseReadinessStatus = Literal[
    "ready", "degraded", "lagging", "blocked", "not_initialized"
]

_SHANGHAI_TZ: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")
_DAILY_CUTOFF_TIME_RE: Final[re.Pattern[str]] = re.compile(
    r"^([01]\d|2[0-3]):([0-5]\d)$"
)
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
            "rate_cn_yield_daily",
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
            "rate_cn_yield_daily",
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
            "rate_cn_yield_daily",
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
    "cb_bar_daily": ("cb_screening", "backtest", "factor_screening"),
    "idx_bar_daily": ("market_context", "benchmark", "backtest"),
    "idx_global_bar_daily": ("market_context", "global_macro"),
    "idx_constituent_weight_monthly": ("benchmark_attribution", "sector_rotation"),
    "idx_valuation_daily": ("market_context", "valuation_radar"),
    "fut_cn_bar_daily": ("market_context", "hedging_cost", "futures_research"),
    "fut_global_bar_daily": ("market_context", "global_macro", "futures_research"),
    "fut_index_basis_daily": ("market_context", "hedging_cost"),
    "crypto_bar_daily": ("market_context", "global_macro"),
    "rate_cn_yield_daily": ("market_context", "china_macro", "equity_bond_spread"),
    "rate_exchange_repo_daily": ("cash_sweep_yield", "backtest"),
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
    last_dataset_success_at: str | None = None
    expected_business_date: date | None = None
    cutoff_status: Literal[
        "pending_window", "ready", "caught_up", "overdue", "unknown"
    ] = "unknown"
    lagging_datasets: tuple[str, ...] = ()
    target_date_executed: bool = False


@dataclass(frozen=True, slots=True)
class DatasetHealthEntry:
    """Watermark, storage, and 5D SLO status for one physical lake dataset."""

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
    criticality_tier: CriticalityTier = "C2"
    authority_tier: AuthorityTier = "statutory_exchange"
    data_provenance: str = "tushare"
    calendar_coverage_ratio: float | None = None
    missing_session_count: int = 0
    missing_session_sample: tuple[date, ...] = ()
    staleness_days: int | None = None
    max_staleness_days: int | None = None
    promoted_by_strategies: tuple[str, ...] = ()
    blocked_by_upstream: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class IngestionTelemetryView:
    """Global AIMD, circuit breaker, and bootstrap lock telemetry snapshot."""

    effective_fetch_lanes: int
    configured_fetch_lanes: int
    circuit_breaker_state: Literal["closed", "open", "half_open"]
    bootstrap_lock_active: bool
    waves_deferred_by_bootstrap: tuple[str, ...] = ()
    last_24h_transient_retries: int = 0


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
    target_date: date | None = None
    lagging_datasets: tuple[str, ...] = ()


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
    ingestion_telemetry: IngestionTelemetryView | None = None
    strategy_gate_decisions: tuple[PerStrategyGateDecision, ...] = ()
    signal_dispatches: Mapping[str, SignalDispatch] = field(default_factory=dict)
    blocking_unresolved_count: int = 0
    total_unresolved_count: int = 0
    returned_sample_count: int = 0
    sample_limit: int = 100


def _is_populated_watermark(wm: DatasetWatermarkRow | None) -> bool:
    return wm is not None and wm.latest_business_date is not None and wm.row_count > 0


def _wave_dataset_ready(
    row: DatasetWatermarkRow | None, expected: date | None, anchor: date | None
) -> bool:
    return (
        row is not None
        and row.status in {"ready", "optional_skip"}
        and row.row_count > 0
        and row.latest_business_date is not None
        and anchor is not None
        and (expected is None or expected <= row.latest_business_date)
        and row.latest_business_date <= anchor
    )


def _resolve_use_status_and_action(
    spec: BusinessUseSpec,
    *,
    calendar_seeded: bool,
    any_populated_required: bool,
    fallback_enabled: bool,
    missing_req: list[str],
    failed_req: list[str],
    degraded_req: list[str],
    lagging_req: list[str],
) -> tuple[UseReadinessStatus, str | None]:
    if not calendar_seeded or missing_req:
        if (
            not calendar_seeded
            or not any_populated_required
            or len(missing_req) == len(spec.required_datasets)
        ):
            return "not_initialized", "bootstrap_lake"
        return (
            "not_initialized",
            f"trigger_wave:{LAKE_DATASET_SPECS[missing_req[0]].wave}",
        )
    if failed_req:
        return "blocked", f"refetch:{failed_req[0]}"
    if degraded_req or fallback_enabled:
        action = (
            "restore_primary_source"
            if fallback_enabled
            else f"refetch:{degraded_req[0]}"
        )
        return "degraded", action
    if lagging_req:
        return "lagging", f"trigger_wave:{LAKE_DATASET_SPECS[lagging_req[0]].wave}"
    return "ready", None


def _evaluate_one_use(
    spec: BusinessUseSpec,
    watermarks_by_key: dict[str, DatasetWatermarkRow],
    *,
    calendar_seeded: bool,
    fallback_enabled: bool,
    any_populated_required: bool,
    anchor_date: date,
) -> UseReadinessEntry:
    failed_req: list[str] = []
    missing_req: list[str] = []
    degraded_req: list[str] = []
    lagging_req: list[str] = []
    usable_dates: list[date] = []

    for ds in spec.required_datasets:
        wm = watermarks_by_key.get(ds)
        if wm is None or not _is_populated_watermark(wm):
            missing_req.append(ds)
            continue
        if wm.status in {"failed", "empty_suspect"} or (
            wm.latest_business_date is not None
            and wm.latest_business_date > anchor_date
        ):
            failed_req.append(ds)
            continue
        if wm.latest_business_date is not None and wm.status in {
            "ready",
            "degraded",
            "optional_skip",
        }:
            usable_dates.append(wm.latest_business_date)
            if wm.latest_business_date < anchor_date:
                lagging_req.append(ds)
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
    status, action = _resolve_use_status_and_action(
        spec,
        calendar_seeded=calendar_seeded,
        any_populated_required=any_populated_required,
        fallback_enabled=fallback_enabled,
        missing_req=missing_req,
        failed_req=failed_req,
        degraded_req=degraded_req,
        lagging_req=lagging_req,
    )
    return UseReadinessEntry(
        use_key=spec.use_key,
        label=spec.label,
        status=status,
        latest_available_date=latest_date,
        required_datasets=spec.required_datasets,
        missing_datasets=(*failed_req, *missing_req),
        degraded_datasets=tuple(degraded_req),
        recovery_action=action,
        target_date=anchor_date if calendar_seeded else None,
        lagging_datasets=tuple(lagging_req),
    )


def _pick_recommended_action(
    use_readiness: tuple[UseReadinessEntry, ...],
    *,
    calendar_seeded: bool,
    any_populated_required: bool,
    anchor_date: date,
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
        (
            u.recovery_action
            for u in use_readiness
            if u.status in {"degraded", "lagging"}
        ),
        None,
    )


_DEFAULT_MAX_STALENESS_DAYS_BY_WAVE: Final[dict[str, int]] = {
    "wave1": 3,
    "wave2": 3,
    "wave3": 3,
    "wave4": 5,
    "weekly": 14,
    "monthly": 45,
}
_MISSING_SAMPLE_LIMIT: Final[int] = 10
_UPSTREAM_BLOCK_PREFIX: Final[str] = "BLOCKED_BY_UPSTREAM:"


@dataclass(frozen=True, slots=True)
class SignalReadinessSources:
    """Read dispatch receipts together with the active specs that identify them."""

    strategies: StrategySpecStorePort
    signals: EodSignalStorePort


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
        signal_sources: SignalReadinessSources | None = None,
        backup_service: WorkstationBackupService | None = None,
        cst_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._fallback = fallback_guard
        self._tushare_configured = tushare_configured
        self._fred_configured = fred_configured
        self._lake_reader = lake_reader
        self._signal_sources = signal_sources
        self._backup_service = backup_service
        self._cst_clock = cst_clock or (lambda: datetime.now(_SHANGHAI_TZ))
        self._hole_audit_cache: (
            tuple[
                tuple[
                    date | None,
                    date | None,
                    tuple[tuple[str, int, date | None, int], ...],
                ],
                dict[str, CalendarHoleAuditEntry],
            ]
            | None
        ) = None

    def get_core_backup_outlook(self) -> tuple[int | None, int | None, int | None]:
        """Return ``(estimated_bytes, required_free_bytes, disk_free_bytes)`` safely."""
        if self._backup_service is None:
            return None, None, None
        try:
            return self._backup_service.core_backup_outlook()
        except (WorkstationBackupError, OSError):
            return None, None, None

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
            logger.warning(
                "Failed to read macro_us_indicator_vintages for staleness check",
                event="data_health_fred_read_failed",
                error=str(exc),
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

    def _resolve_wave_cutoff(
        self,
        *,
        wave_name: str,
        schedule_time_shanghai: str,
        now_shanghai: datetime | None,
        anchor_date: date | None,
        dataset_keys: tuple[str, ...],
        watermarks_by_key: dict[str, DatasetWatermarkRow],
        last_run_at: str | None,
    ) -> tuple[
        date | None,
        Literal["pending_window", "ready", "caught_up", "overdue", "unknown"],
    ]:
        if now_shanghai is None or anchor_date is None:
            return None, "unknown"
        expected_date = anchor_date
        if wave_name == "wave4":
            try:
                expected_date = self._reference_store.prev_trading_day(anchor_date)
            except LookupError:
                return None, "unknown"
        all_caught_up = all(
            _wave_dataset_ready(watermarks_by_key.get(ds), expected_date, anchor_date)
            for ds in dataset_keys
        )
        time_match = _DAILY_CUTOFF_TIME_RE.fullmatch(schedule_time_shanghai.strip())
        if time_match is None:
            return expected_date, "ready" if all_caught_up else "unknown"
        cutoff_hour, cutoff_minute = int(time_match.group(1)), int(time_match.group(2))
        tz = now_shanghai.tzinfo
        if tz is None:
            now_aware = now_shanghai.replace(tzinfo=_SHANGHAI_TZ)
        else:
            now_aware = now_shanghai
        cutoff_dt = datetime(
            anchor_date.year,
            anchor_date.month,
            anchor_date.day,
            cutoff_hour,
            cutoff_minute,
            tzinfo=now_aware.tzinfo,
        )
        if all_caught_up:
            if last_run_at:
                try:
                    run_dt = datetime.fromisoformat(last_run_at)
                except ValueError:
                    return expected_date, "unknown"
                run_aware = (
                    run_dt.replace(tzinfo=_SHANGHAI_TZ)
                    if run_dt.tzinfo is None
                    else run_dt
                )
                if run_aware > cutoff_dt:
                    return expected_date, "caught_up"
            return expected_date, "ready"
        if now_aware < cutoff_dt:
            return expected_date, "pending_window"
        return expected_date, "overdue"

    def _build_wave_summaries(
        self,
        watermarks_by_key: dict[str, DatasetWatermarkRow],
        *,
        promoted_by_map: Mapping[str, list[str]] | None = None,
        now_shanghai: datetime | None = None,
        anchor_date: date | None = None,
    ) -> tuple[WaveHealthSummary, ...]:
        promoted = promoted_by_map or {}
        wave_summaries: list[WaveHealthSummary] = []
        last_success = self._catalog_store.last_success_by_wave()
        for wave_name, wave_spec in WAVE_DEFINITIONS.items():
            runs = self._catalog_store.list_ingestion_runs(wave=wave_name, limit=25)
            last_run = runs[0] if runs else None
            failed_ds = tuple(
                ds
                for ds in wave_spec.datasets
                if (wm := watermarks_by_key.get(ds)) is not None
                and wm.status in {"failed", "empty_suspect"}
            )
            blocking_failed = tuple(
                ds
                for ds in failed_ds
                if LAKE_DATASET_SPECS[ds].criticality_tier != "C3" or promoted.get(ds)
            )
            wave_status = (
                "failed"
                if blocking_failed
                else (
                    "degraded"
                    if failed_ds
                    else (last_run.status if last_run is not None else "idle")
                )
            )
            expected_bdate, cutoff_status = self._resolve_wave_cutoff(
                wave_name=wave_name,
                schedule_time_shanghai=wave_spec.schedule_time_shanghai,
                now_shanghai=now_shanghai,
                anchor_date=anchor_date,
                dataset_keys=wave_spec.datasets,
                watermarks_by_key=watermarks_by_key,
                last_run_at=last_success.get(wave_name),
            )
            lagging_ds = tuple(
                ds
                for ds in wave_spec.datasets
                if not _wave_dataset_ready(
                    watermarks_by_key.get(ds), expected_bdate, anchor_date
                )
            )
            ready_cnt = len(wave_spec.datasets) - len(lagging_ds)
            target_date_executed = bool(
                expected_bdate is not None
                and any(run.target_date == expected_bdate for run in runs)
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
                    last_dataset_success_at=last_success.get(wave_name),
                    ready_datasets=ready_cnt,
                    total_datasets=len(wave_spec.datasets),
                    failed_datasets=failed_ds,
                    expected_business_date=expected_bdate,
                    cutoff_status=cutoff_status,
                    lagging_datasets=lagging_ds,
                    target_date_executed=target_date_executed,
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
                active=self._fred_configured,
                status="ready" if self._fred_configured else "unconfigured",
                detail=(
                    "US macro & ALFRED vintage source "
                    + "(macro_us_indicator_vintages only)"
                    if self._fred_configured
                    else (
                        "FRED API key not configured "
                        "(scoped to macro_us_indicator_vintages only)"
                    )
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

    def _load_calendar_hole_map(
        self,
        watermarks_by_key: dict[str, DatasetWatermarkRow],
        *,
        cal_min: date | None,
        cal_max: date | None,
    ) -> dict[str, CalendarHoleAuditEntry]:
        if self._lake_reader is None or cal_max is None:
            return {}
        wm_fingerprint = tuple(
            (k, wm.lake_generation_id, wm.latest_business_date, wm.row_count)
            for k, wm in sorted(watermarks_by_key.items())
        )
        cache_key = (cal_min, cal_max, wm_fingerprint)
        if (
            self._hole_audit_cache is not None
            and self._hole_audit_cache[0] == cache_key
        ):
            return self._hole_audit_cache[1]
        doctor = DataLakeDoctor(
            lake_reader=self._lake_reader,
            catalog_store=self._catalog_store,
            reference_store=self._reference_store,
        )
        try:
            entries = doctor.calendar_hole_audit()
        except Exception as exc:
            logger.warning(
                "Calendar hole audit skipped in data-health",
                event="data_health_hole_audit_skipped",
                error=str(exc),
            )
            return {}
        mapping = {entry.dataset_key: entry for entry in entries}
        self._hole_audit_cache = (cache_key, mapping)
        return mapping

    def _collect_strategy_requirements(
        self,
    ) -> tuple[
        list[StrategyDatasetRequirement], dict[str, list[str]], tuple[StrategySpec, ...]
    ]:
        if self._signal_sources is None:
            return [], {}, ()
        try:
            active_specs = self._signal_sources.strategies.list_active()
        except Exception as exc:
            logger.warning(
                "Failed to list active strategies for data-health",
                event="data_health_active_strategies_failed",
                error=str(exc),
            )
            return [], {}, ()
        reqs: list[StrategyDatasetRequirement] = []
        promoted_by: dict[str, list[str]] = {}
        for raw_spec in active_specs:
            strategy_id = str(raw_spec.strategy_id)
            if not strategy_id:
                continue
            strategy_name = str(raw_spec.name or strategy_id)
            asset_class = str(raw_spec.universe.asset_class or "stock")
            deps = extract_strategy_ast_datasets(raw_spec)
            reqs.append(
                StrategyDatasetRequirement(
                    strategy_id=strategy_id,
                    strategy_name=strategy_name,
                    asset_class=asset_class,
                    required_datasets=deps,
                )
            )
            for ds in deps:
                promoted_by.setdefault(ds, []).append(strategy_id)
        return reqs, promoted_by, active_specs

    def _signal_dispatches(
        self,
        specs: tuple[StrategySpec, ...],
        gates: tuple[PerStrategyGateDecision, ...],
        day: date,
        now: datetime,
    ) -> dict[str, SignalDispatch]:
        if not gates or self._signal_sources is None:
            return {}
        try:
            packages = self._signal_sources.signals.list_by_date(day)
            runs = self._catalog_store.signal_day_runs(day)
        except Exception as exc:
            logger.warning(
                "Signal receipts unavailable",
                event="data_health_signal_receipts_failed",
                error_type=type(exc).__name__,
            )
            return {}
        active = {s.strategy_id: s for s in specs}
        matches = {
            pkg.strategy_id: pkg
            for pkg in packages
            if pkg.signal_date == day
            and (spec := active.get(pkg.strategy_id)) is not None
            and spec.version == pkg.strategy_version
            and matches_spec_hash(spec, pkg.spec_hash)
        }
        # Reuse a single dated read across all strategies and a single
        # projection per publication time. A later failure cannot rewrite a receipt.
        by_cutoff: dict[datetime, dict[str, datetime]] = {}
        dispatches = {}
        for gate in gates:
            package = matches.get(gate.strategy_id)
            cutoff = (
                package.created_at if package and package.created_at.tzinfo else now
            )
            if cutoff not in by_cutoff:
                by_cutoff[cutoff] = recovered_datasets(day, runs, through=cutoff)
            dispatches[gate.strategy_id] = describe_dispatch(
                gate, day, now, by_cutoff[cutoff], package
            )
        return dispatches

    @staticmethod
    def _resolve_blocked_by_upstream_map(
        runs: Sequence[IngestionRunRow],
        watermarks_by_key: dict[str, DatasetWatermarkRow],
    ) -> dict[str, tuple[str, ...]]:
        latest_blocked_run: dict[str, tuple[str, date | None]] = {}
        for run in runs:
            if run.dataset_key in latest_blocked_run:
                continue
            if (
                run.status == "skipped"
                and isinstance(run.error_message, str)
                and run.error_message.startswith(_UPSTREAM_BLOCK_PREFIX)
            ):
                latest_blocked_run[run.dataset_key] = (
                    run.error_message[len(_UPSTREAM_BLOCK_PREFIX) :].strip(),
                    run.target_date,
                )
            else:
                latest_blocked_run[run.dataset_key] = ("", None)

        blocked_map: dict[str, tuple[str, ...]] = {}
        for ds_key, spec in LAKE_DATASET_SPECS.items():
            blockers: set[str] = set()
            run_blocker, run_target = latest_blocked_run.get(ds_key, ("", None))
            ds_wm = watermarks_by_key.get(ds_key)
            recovered_via_watermark = (
                ds_wm is not None
                and ds_wm.status in {"ready", "degraded"}
                and ds_wm.latest_business_date is not None
                and (run_target is None or ds_wm.latest_business_date >= run_target)
            )
            if run_blocker and not recovered_via_watermark:
                blockers.add(run_blocker)
            for dep in spec.hard_dependencies:
                dep_wm = watermarks_by_key.get(dep)
                if dep_wm is not None and dep_wm.status in {"failed", "empty_suspect"}:
                    blockers.add(dep)
            if blockers:
                blocked_map[ds_key] = tuple(sorted(blockers))
        return blocked_map

    @staticmethod
    def _collect_dataset_health(
        watermarks_by_key: dict[str, DatasetWatermarkRow],
        *,
        anchor_date: date | None = None,
        hole_map: Mapping[str, CalendarHoleAuditEntry] | None = None,
        promoted_by_map: Mapping[str, list[str]] | None = None,
        blocked_by_map: Mapping[str, tuple[str, ...]] | None = None,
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
        holes = hole_map or {}
        promoted = promoted_by_map or {}
        blocked_up = blocked_by_map or {}
        for dataset_key in sorted(LAKE_DATASET_SPECS):
            spec = LAKE_DATASET_SPECS[dataset_key]
            wm = watermarks_by_key.get(dataset_key)
            status = wm.status if wm is not None else "pending"
            promoted_ids = tuple(sorted(set(promoted.get(dataset_key, ()))))
            if (
                wm is not None
                and wm.latest_business_date is not None
                and status in {"ready", "degraded"}
                and wm.row_count > 0
                and (anchor_date is None or wm.latest_business_date <= anchor_date)
            ):
                available_dates.append(wm.latest_business_date)
            if status in {"failed", "empty_suspect"}:
                if spec.criticality_tier == "C3" and not promoted_ids:
                    has_degraded = True
                elif spec.criticality_tier == "C2" and not promoted_ids:
                    failed_datasets.append(dataset_key)
                    has_degraded = True
                else:
                    failed_datasets.append(dataset_key)
                    has_critical = True
                affected_uses.update(
                    DATASET_AFFECTED_USES.get(dataset_key, ("data_completeness",))
                )
            elif status == "degraded":
                has_degraded = True
                affected_uses.update(
                    DATASET_AFFECTED_USES.get(dataset_key, ("data_freshness",))
                )
            hole_entry = holes.get(dataset_key)
            missing_count = (
                len(hole_entry.missing_sessions) if hole_entry is not None else 0
            )
            missing_sample = (
                hole_entry.missing_sessions[:_MISSING_SAMPLE_LIMIT]
                if hole_entry is not None
                else ()
            )
            if missing_count > 0:
                if spec.criticality_tier in {"C0", "C1"}:
                    has_critical = True
                    affected_uses.add("calendar_completeness")
                else:
                    has_degraded = True
            max_stale_days = (
                spec.max_staleness.days
                if spec.max_staleness is not None
                else _DEFAULT_MAX_STALENESS_DAYS_BY_WAVE.get(spec.wave, 3)
            )
            staleness_days = (
                max(0, (anchor_date - wm.latest_business_date).days)
                if (
                    anchor_date is not None
                    and wm is not None
                    and wm.latest_business_date is not None
                )
                else None
            )
            provenance = wm.source if wm is not None else "tushare"
            dataset_entries.append(
                DatasetHealthEntry(
                    dataset_key=dataset_key,
                    family=spec.family,
                    wave=spec.wave,
                    latest_business_date=wm.latest_business_date if wm else None,
                    row_count=wm.row_count if wm else 0,
                    lake_generation_id=wm.lake_generation_id if wm else 0,
                    status=status,
                    source=provenance,
                    degraded_reason=wm.degraded_reason if wm else None,
                    optional_skip=wm.optional_skip if wm else False,
                    updated_at=wm.updated_at if wm else None,
                    criticality_tier=spec.criticality_tier,
                    authority_tier=spec.authority_tier,
                    data_provenance=provenance,
                    calendar_coverage_ratio=(
                        hole_entry.coverage_ratio if hole_entry is not None else None
                    ),
                    missing_session_count=missing_count,
                    missing_session_sample=missing_sample,
                    staleness_days=staleness_days,
                    max_staleness_days=max_stale_days,
                    promoted_by_strategies=promoted_ids,
                    blocked_by_upstream=blocked_up.get(dataset_key, ()),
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

    def _resolve_anchor_date(
        self,
        *,
        today_cn: date,
        calendar_seeded: bool,
        cal_max: date | None,
    ) -> date:
        if calendar_seeded:
            try:
                return (
                    today_cn
                    if self._reference_store.is_trading_day(today_cn)
                    else self._reference_store.prev_trading_day(today_cn)
                )
            except LookupError:
                if cal_max is not None and cal_max <= today_cn:
                    return cal_max
        return today_cn

    def _resolve_gate_target_date(
        self,
        *,
        anchor_date: date,
        phase: Literal["PRE_OPEN", "POST_CLOSE"],
        today_cn: date,
        calendar_seeded: bool,
    ) -> date:
        if phase == "PRE_OPEN" and calendar_seeded and anchor_date == today_cn:
            try:
                return self._reference_store.prev_trading_day(anchor_date)
            except LookupError:
                return anchor_date
        return anchor_date

    def _build_telemetry_and_strategy_gates(
        self,
        *,
        strategy_reqs: list[StrategyDatasetRequirement],
        gate_target_date: date,
    ) -> tuple[IngestionTelemetryView, tuple[PerStrategyGateDecision, ...]]:
        transport = get_upstream_transport_telemetry()
        telemetry = IngestionTelemetryView(
            effective_fetch_lanes=transport.effective_fetch_lanes,
            configured_fetch_lanes=transport.configured_fetch_lanes,
            circuit_breaker_state=transport.circuit_breaker_state,
            bootstrap_lock_active=is_bootstrap_lock_active(
                self._catalog_store.state_root
            ),
            waves_deferred_by_bootstrap=(),
            last_24h_transient_retries=transport.last_24h_transient_retries,
        )
        decisions = (
            evaluate_per_strategy_signal_gate(
                target_date=gate_target_date,
                catalog_store=self._catalog_store,
                registered_datasets=frozenset(LAKE_DATASET_SPECS),
                current_wave_statuses={},
                strategy_requirements=strategy_reqs,
            )
            if strategy_reqs
            else ()
        )
        return telemetry, decisions

    def get_data_health(self) -> SystemDataHealthView:
        """Assemble the full read-only System v2 data health snapshot."""
        now_shanghai = self._cst_clock()
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = (
            "POST_CLOSE" if now_shanghai.hour >= _A_SHARE_CLOSE_HOUR else "PRE_OPEN"
        )
        current_clock = QueryClock(as_of_date=now_shanghai.date(), phase=phase)

        watermarks_by_key: dict[str, DatasetWatermarkRow] = {
            row.dataset_key: row for row in self._catalog_store.list_watermarks()
        }
        cal_min, cal_max = self._reference_store.calendar_bounds()
        calendar_seeded = (
            cal_min is not None
            and cal_min <= now_shanghai.date()
            and cal_max is not None
        )
        anchor_date = self._resolve_anchor_date(
            today_cn=now_shanghai.date(),
            calendar_seeded=calendar_seeded,
            cal_max=cal_max,
        )

        visible_through = min(
            anchor_date,
            current_clock.as_of_date - timedelta(days=int(phase == "PRE_OPEN")),
        )
        hole_map = self._load_calendar_hole_map(
            watermarks_by_key, cal_min=cal_min, cal_max=cal_max
        )
        strategy_reqs, promoted_by_map, active_specs = (
            self._collect_strategy_requirements()
        )
        recent_runs = self._catalog_store.list_ingestion_runs(limit=120)
        blocked_by_map = self._resolve_blocked_by_upstream_map(
            recent_runs, watermarks_by_key
        )
        (
            dataset_entries,
            affected_uses,
            failed_datasets,
            available_dates,
            has_critical,
            has_degraded,
        ) = self._collect_dataset_health(
            watermarks_by_key,
            anchor_date=visible_through,
            hole_map=hole_map,
            promoted_by_map=promoted_by_map,
            blocked_by_map=blocked_by_map,
        )

        wave_summaries = self._build_wave_summaries(
            {
                key: row
                for key, row in watermarks_by_key.items()
                if row.latest_business_date is None
                or row.latest_business_date <= visible_through
            },
            promoted_by_map=promoted_by_map,
            now_shanghai=now_shanghai,
            anchor_date=anchor_date,
        )
        sample_limit = 100
        anomalies = tuple(self._catalog_store.list_dq_anomalies(limit=sample_limit))
        blocking_unresolved_count, total_unresolved_count = (
            self._catalog_store.count_dq_anomalies()
        )
        anomaly_iids = [
            a.instrument_id for a in anomalies if a.instrument_id is not None
        ]
        anomaly_tickers = (
            self._reference_store.get_tickers_by_ids(anomaly_iids)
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
                anchor_date=visible_through,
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
            if entry.status in {"blocked", "not_initialized", "degraded", "lagging"}
        )

        upstream_sources = self._build_upstream_sources(
            fallback_enabled=fb_state.enabled,
            fallback_reason=fb_state.reason,
        )
        overall: Literal["healthy", "degraded", "critical"] = (
            "critical" if has_critical else ("degraded" if has_degraded else "healthy")
        )
        gate_day = self._resolve_gate_target_date(
            anchor_date=anchor_date,
            phase=phase,
            today_cn=now_shanghai.date(),
            calendar_seeded=calendar_seeded,
        )
        ingestion_telemetry, strategy_gate_decisions = (
            self._build_telemetry_and_strategy_gates(
                strategy_reqs=strategy_reqs, gate_target_date=gate_day
            )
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
            latest_available_date=max(available_dates)
            if calendar_seeded and available_dates
            else None,
            recommended_action=_pick_recommended_action(
                use_readiness,
                calendar_seeded=calendar_seeded,
                any_populated_required=any_populated_required,
                anchor_date=anchor_date,
                fallback_enabled=fb_state.enabled,
                failed_datasets=failed_datasets,
            ),
            use_readiness=use_readiness,
            stale_fred_series=stale_fred_series,
            silent_historical_drifts=silent_historical_drifts,
            anomaly_tickers=anomaly_tickers,
            ingestion_telemetry=ingestion_telemetry,
            strategy_gate_decisions=strategy_gate_decisions,
            signal_dispatches=self._signal_dispatches(
                active_specs,
                strategy_gate_decisions,
                gate_day,
                now_shanghai,
            )
            if calendar_seeded
            else {},
            blocking_unresolved_count=blocking_unresolved_count,
            total_unresolved_count=total_unresolved_count,
            returned_sample_count=len(anomalies),
            sample_limit=sample_limit,
        )

    def get_open_trading_dates(self, *, exchange: str = "SSE") -> tuple[date, ...]:
        """Return all ordered open exchange trading dates from ``reference.sqlite``."""
        min_d, max_d = self._reference_store.calendar_bounds(exchange=exchange)
        if min_d is None or max_d is None:
            return ()
        return tuple(
            self._reference_store.list_trading_days(min_d, max_d, exchange=exchange)
        )
