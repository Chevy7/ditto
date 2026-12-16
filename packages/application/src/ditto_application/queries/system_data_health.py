"""Read-only System v2 data health query service (R8 compliant)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Final, Literal
from zoneinfo import ZoneInfo

from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.state.control_store import (
    DatasetWatermarkRow,
    DQAnomalyRow,
    HistoricalDriftRow,
    StateControlStore,
)
from ditto_kernel.query_clock import QueryClock

from ditto_application.data_lake_waves import WAVE_DEFINITIONS

__all__ = [
    "BUSINESS_USE_REQUIREMENTS",
    "DATASET_AFFECTED_USES",
    "BusinessUseSpec",
    "DatasetHealthEntry",
    "SystemDataHealthQueryService",
    "SystemDataHealthView",
    "UpstreamSourceStatusView",
    "UseReadinessEntry",
    "UseReadinessStatus",
    "WaveHealthSummary",
]

type UseReadinessStatus = Literal["ready", "degraded", "blocked", "not_initialized"]

_SHANGHAI_TZ: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")
_A_SHARE_CLOSE_HOUR: Final[int] = 15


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
    optional_datasets: tuple[str, ...] = ()


BUSINESS_USE_REQUIREMENTS: Final[tuple[BusinessUseSpec, ...]] = (
    BusinessUseSpec(
        use_key="market_watch",
        label="看盘",
        required_datasets=(
            "equity_daily",
            "etf_daily",
            "index_daily",
            "macro_cn_macro",
        ),
        optional_datasets=("smart_limit_list", "smart_industry_flow"),
    ),
    BusinessUseSpec(
        use_key="selection",
        label="选股",
        required_datasets=(
            "equity_daily",
            "equity_daily_basic",
            "equity_financial_ttm",
            "etf_daily",
        ),
        optional_datasets=(
            "equity_moneyflow",
            "equity_cyq_perf",
            "smart_holder_number",
        ),
    ),
    BusinessUseSpec(
        use_key="factor_research",
        label="因子研究",
        required_datasets=(
            "equity_daily",
            "equity_daily_basic",
            "equity_financial_raw",
            "equity_financial_ttm",
            "index_daily",
        ),
        optional_datasets=(
            "ref_industry_member",
            "equity_moneyflow",
            "index_weights",
        ),
    ),
    BusinessUseSpec(
        use_key="next_day_signals",
        label="次日信号",
        required_datasets=(
            "equity_daily",
            "equity_daily_basic",
            "etf_daily",
            "index_daily",
            "equity_financial_ttm",
        ),
        optional_datasets=(
            "smart_limit_list",
            "equity_earnings_events",
            "smart_holder_trade",
        ),
    ),
    BusinessUseSpec(
        use_key="review",
        label="复盘",
        required_datasets=(
            "equity_daily",
            "etf_daily",
            "index_daily",
            "index_valuation",
            "macro_cn_macro",
        ),
        optional_datasets=(
            "index_futures_basis",
            "macro_us_fred",
            "macro_fx_commodity",
        ),
    ),
)

DATASET_AFFECTED_USES: Final[dict[str, tuple[str, ...]]] = {
    "equity_daily": ("market_chart", "watchlist", "backtest", "paper_trading"),
    "equity_daily_basic": ("factor_screening", "backtest", "selection"),
    "equity_moneyflow": ("smart_money_radar", "factor_screening"),
    "equity_cyq_perf": ("chip_distribution", "factor_screening"),
    "equity_financial_raw": ("fundamental_factors", "backtest"),
    "equity_financial_ttm": ("fundamental_factors", "backtest", "selection"),
    "equity_earnings_events": ("earnings_monitor", "instrument_risk_flags"),
    "smart_limit_list": ("market_breadth", "sentiment_radar"),
    "smart_top_list_inst": ("smart_money_radar",),
    "smart_industry_flow": ("sector_rotation", "markets_heatmap"),
    "smart_pledge_margin": ("instrument_risk_flags", "leverage_monitor"),
    "smart_share_float": ("instrument_risk_flags", "unlock_calendar"),
    "smart_repurchase": ("corporate_actions", "instrument_risk_flags"),
    "smart_holder_number": ("ownership_concentration", "factor_screening"),
    "smart_holder_trade": ("insider_activity", "instrument_risk_flags"),
    "etf_daily": (
        "market_chart",
        "watchlist",
        "etf_screening",
        "etf_premium_discount",
        "etf_flow_monitor",
        "backtest",
    ),
    "etf_dividend": ("etf_total_return", "backtest"),
    "index_daily": ("market_context", "benchmark", "backtest"),
    "index_weights": ("benchmark_attribution", "sector_rotation"),
    "index_valuation": ("market_context", "valuation_radar"),
    "index_futures_basis": ("market_context", "hedging_cost"),
    "macro_us_fred": ("market_context", "global_macro"),
    "macro_cn_macro": ("market_context", "china_macro", "equity_bond_spread"),
    "macro_fx_commodity": ("market_context", "global_macro"),
    "ref_dividend": ("total_return_adjustment", "backtest"),
    "ref_industry_member": ("sector_rotation", "markets_heatmap", "factor_neutralize"),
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
    """Watermark and storage status for one of the 26 physical lake datasets."""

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


def _evaluate_one_use(
    spec: BusinessUseSpec,
    watermarks_by_key: dict[str, DatasetWatermarkRow],
    *,
    calendar_seeded: bool,
    fallback_enabled: bool,
) -> UseReadinessEntry:
    failed_req: list[str] = []
    missing_req: list[str] = []
    degraded_req: list[str] = []
    available_dates: list[date] = []

    for ds in spec.required_datasets:
        wm = watermarks_by_key.get(ds)
        if wm is not None and wm.latest_business_date is not None:
            available_dates.append(wm.latest_business_date)
        if wm is not None and wm.status in {"failed", "empty_suspect"}:
            failed_req.append(ds)
        elif wm is None or wm.status == "pending" or wm.latest_business_date is None:
            missing_req.append(ds)
        elif wm.status == "degraded":
            degraded_req.append(ds)

    latest_date = min(available_dates) if available_dates else None
    if failed_req:
        status: UseReadinessStatus = "blocked"
        action: str | None = f"refetch:{failed_req[0]}"
    elif not calendar_seeded or missing_req:
        status = "not_initialized"
        if not calendar_seeded or len(missing_req) == len(spec.required_datasets):
            action = "bootstrap_lake"
        else:
            action = f"trigger_wave:{LAKE_DATASET_SPECS[missing_req[0]].wave}"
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
    fallback_enabled: bool,
    failed_datasets: list[str],
) -> str | None:
    blocked_action = next(
        (u.recovery_action for u in use_readiness if u.status == "blocked"), None
    )
    if blocked_action:
        return blocked_action
    if failed_datasets:
        return f"refetch:{failed_datasets[0]}"
    uninit = [entry for entry in use_readiness if entry.status == "not_initialized"]
    if not calendar_seeded or (
        len(uninit) == len(use_readiness)
        and all(entry.recovery_action == "bootstrap_lake" for entry in uninit)
    ):
        return "bootstrap_lake"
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
        control_store: StateControlStore,
        fallback_guard: FuyaoEmergencyFallbackGuard,
        tushare_configured: bool = True,
        fred_configured: bool = True,
    ) -> None:
        self._store = control_store
        self._fallback = fallback_guard
        self._tushare_configured = tushare_configured
        self._fred_configured = fred_configured

    def _build_wave_summaries(
        self,
        watermarks_by_key: dict[str, DatasetWatermarkRow],
    ) -> tuple[WaveHealthSummary, ...]:
        wave_summaries: list[WaveHealthSummary] = []
        for wave_name, wave_spec in WAVE_DEFINITIONS.items():
            runs = self._store.list_ingestion_runs(wave=wave_name, limit=25)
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

    def get_data_health(self) -> SystemDataHealthView:
        """Assemble the full read-only System v2 data health snapshot."""
        now_shanghai = datetime.now(_SHANGHAI_TZ)
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = (
            "POST_CLOSE" if now_shanghai.hour >= _A_SHARE_CLOSE_HOUR else "PRE_OPEN"
        )
        current_clock = QueryClock(as_of_date=now_shanghai.date(), phase=phase)

        watermarks_by_key: dict[str, DatasetWatermarkRow] = {
            row.dataset_key: row for row in self._store.list_watermarks()
        }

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

        wave_summaries = self._build_wave_summaries(watermarks_by_key)
        anomalies = tuple(self._store.list_dq_anomalies(limit=100))
        drift_logs = tuple(self._store.list_drift_logs(limit=50))
        budget = self._store.check_size_budget()
        if not budget.within_budget:
            has_critical = True
            affected_uses.add("state_store_budget")

        fb_state = self._fallback.get_state()
        if fb_state.enabled:
            has_degraded = True
            affected_uses.add("emergency_fallback_active")

        cal_min, cal_max = self._store.calendar_bounds()
        calendar_seeded = cal_min is not None and cal_max is not None
        if not calendar_seeded:
            has_degraded = True
            affected_uses.add("trading_calendar_unseeded")

        use_readiness = tuple(
            _evaluate_one_use(
                spec,
                watermarks_by_key,
                calendar_seeded=calendar_seeded,
                fallback_enabled=fb_state.enabled,
            )
            for spec in BUSINESS_USE_REQUIREMENTS
        )
        lake_initialized = calendar_seeded and all(
            entry.status != "not_initialized" for entry in use_readiness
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
            datasets=tuple(dataset_entries),
            anomalies=anomalies,
            drift_logs=drift_logs,
            sqlite_size_bytes=budget.total_bytes,
            sqlite_budget_bytes=budget.budget_bytes,
            sqlite_within_budget=budget.within_budget,
            upstream_sources=upstream_sources,
            service_alive=True,
            lake_initialized=lake_initialized,
            latest_available_date=max(available_dates) if available_dates else None,
            recommended_action=_pick_recommended_action(
                use_readiness,
                calendar_seeded=calendar_seeded,
                fallback_enabled=fb_state.enabled,
                failed_datasets=failed_datasets,
            ),
            use_readiness=use_readiness,
        )
