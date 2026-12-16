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
    "DATASET_AFFECTED_USES",
    "DatasetHealthEntry",
    "SystemDataHealthQueryService",
    "SystemDataHealthView",
    "UpstreamSourceStatusView",
    "WaveHealthSummary",
]

_SHANGHAI_TZ: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")
_A_SHARE_CLOSE_HOUR: Final[int] = 15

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
        has_critical = False
        has_degraded = False

        for dataset_key in sorted(LAKE_DATASET_SPECS):
            spec = LAKE_DATASET_SPECS[dataset_key]
            wm = watermarks_by_key.get(dataset_key)
            status = wm.status if wm is not None else "pending"
            if status in {"failed", "empty_suspect"}:
                has_critical = True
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
        if cal_min is None or cal_max is None:
            has_degraded = True
            affected_uses.add("trading_calendar_unseeded")

        upstream_sources = (
            UpstreamSourceStatusView(
                provider="tushare",
                role="primary",
                active=not fb_state.enabled,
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
                active=fb_state.enabled,
                status="degraded" if fb_state.enabled else "standby",
                detail=(
                    f"ACTIVE emergency fallback ({fb_state.reason or 'operator'})"
                    if fb_state.enabled
                    else "Standby: manual activation only when Tushare is down"
                ),
            ),
        )

        overall: Literal["healthy", "degraded", "critical"] = (
            "critical" if has_critical else ("degraded" if has_degraded else "healthy")
        )
        return SystemDataHealthView(
            overall_status=overall,
            affected_uses=tuple(sorted(affected_uses)),
            current_clock=current_clock,
            waves=tuple(wave_summaries),
            datasets=tuple(dataset_entries),
            anomalies=anomalies,
            drift_logs=drift_logs,
            sqlite_size_bytes=budget.total_bytes,
            sqlite_budget_bytes=budget.budget_bytes,
            sqlite_within_budget=budget.within_budget,
            upstream_sources=upstream_sources,
        )
