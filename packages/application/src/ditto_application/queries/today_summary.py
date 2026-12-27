"""Today v2 workstation summary query service backed by Data Layer v2."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final, Protocol, cast

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.holder_trade import filter_active_reduction_risk
from ditto_data.lake.lineage import (
    DataLineageSummary,
    build_dataset_lineage_summary,
    expand_dataset_hard_dependencies,
    merge_data_lineage_summaries,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_features.market_context.macro_quadrants import (
    count_limit_list_on_date,
    extract_fred_series,
    normalize_usd_billions,
    normalize_yield_decimal,
)
from ditto_features.panel.strategy_dependencies import (
    extract_strategy_ast_datasets,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import POST_CLOSE, QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_kernel.scalars import finite_float as safe_float
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventJournalPort,
    AccountKind,
)
from ditto_portfolio.daily_pnl import compute_daily_pnl_reconciliation
from ditto_strategy.models import ArtifactKind
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.specs.store import (
    EodSignalStorePort,
    StrategySpecStorePort,
)

from ditto_application.exceptions import AppNotFoundError, AppQueryError
from ditto_application.queries._lake_frames import (
    latest_visible_date,
    list_visible_instrument_dq_anomalies,
    load_instrument_master,
    query_recent_with_fallback,
    resolve_default_clock,
    shift_date_clamped,
)
from ditto_application.queries.dividend_actions import (
    AccountTrustQueryService,
    PendingCorporateActionItem,
)

__all__ = [
    "CORE_INDEX_DEFINITIONS",
    "CoreIndexQuoteView",
    "MacroSentimentPulseView",
    "MarketBreadthView",
    "TodayAccountPnlView",
    "TodayHoldingContributionView",
    "TodayStrategyDeps",
    "TodayStrategySignalView",
    "TodaySummaryQueryService",
    "TodaySummaryView",
    "WatchlistAlertView",
]

CORE_INDEX_DEFINITIONS: Final[tuple[tuple[str, str], ...]] = (
    ("000300.SH", "沪深300"),
    ("000905.SH", "中证500"),
    ("000852.SH", "中证1000"),
    ("399006.SZ", "创业板指"),
)

_DEFAULT_CLOCK_DATASETS: Final[tuple[str, ...]] = (
    "eq_bar_daily",
    "etf_bar_daily",
    "idx_bar_daily",
)
_CSI300_CODE: Final[str] = "000300.SH"
_LARGE_MOVE_THRESHOLD: Final[float] = 0.05
_LIMIT_PRICE_EPS: Final[float] = 1e-4
_ETF_LIMIT_PRICE_EPS: Final[float] = 5e-4
_WATCHLIST_MINEFIELD_DAYS: Final[int] = 30
_PRICE_CARRY_FORWARD_LOOKBACK_DAYS: Final[int] = 90
_ACTIVE_SIGNAL_MODES: Final[frozenset[str]] = frozenset(
    {"recommendation", "live", "paper", "signal"}
)
_ACTIVE_SIGNAL_STATUSES: Final[frozenset[str]] = frozenset({"completed", "running"})
_MAX_ACTIVE_SIGNALS: Final[int] = 10
_STRATEGY_RUN_SCAN_LIMIT: Final[int] = 50
_ADJ_QUARANTINED_STATUS: Final[str] = "SUSPECT_JUMP"
_OPEN_DQ_DISPOSITIONS: Final[frozenset[str]] = frozenset({"open", "quarantined"})


class _StrategyRunListPort(Protocol):
    def list_runs(
        self,
        *,
        strategy_id: str | None = None,
        status: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[StrategyRunRecord]: ...


@dataclass(frozen=True, slots=True)
class CoreIndexQuoteView:
    """Latest visible quote for one core China benchmark index."""

    index_code: str
    name: str
    trade_date: date | None
    close: float | None
    pre_close: float | None
    pct_change: float | None
    amount: float | None


@dataclass(frozen=True, slots=True)
class MarketBreadthView:
    """Market-wide A-share breadth, turnover, limit sentiment, and core indices."""

    trade_date: date | None
    up_count: int
    down_count: int
    flat_count: int
    valid_count: int
    suspended_count: int
    up_ratio: float | None
    total_turnover_cny: float | None
    limit_up_count: int
    limit_down_count: int
    broken_limit_count: int
    core_indices: tuple[CoreIndexQuoteView, ...]


@dataclass(frozen=True, slots=True)
class TodayHoldingContributionView:
    """Per-holding reconciled pre-fee daily contribution for Today v2."""

    instrument_id: int
    ticker: str | None
    name: str | None
    prev_quantity: Decimal
    curr_quantity: Decimal
    prev_price: Decimal | None
    curr_price: Decimal | None
    sold_contribution: Decimal
    held_contribution: Decimal
    pre_fee_pnl: Decimal
    fees_and_taxes_for_instrument: Decimal


@dataclass(frozen=True, slots=True)
class TodayAccountPnlView:
    """Reconciled daily holding P&L vs equity change for the selected account."""

    account_id: str
    account_name: str
    account_kind: str
    currency: str
    prev_as_of: str | None
    as_of: str
    prev_equity: Decimal
    curr_equity: Decimal
    equity_change: Decimal
    gross_holding_pnl: Decimal
    fees_and_taxes: Decimal
    daily_holding_pnl_after_fees: Decimal
    cash_income: Decimal
    net_external_flow: Decimal
    net_security_transfers: Decimal
    reconciles: bool
    valuation_complete: bool
    missing_price_instruments: tuple[int, ...]
    contributions: tuple[TodayHoldingContributionView, ...]


@dataclass(frozen=True, slots=True)
class MacroSentimentPulseView:
    """Latest PIT-visible global macro & China equity sentiment pulse."""

    cn_10y_yield: float | None
    cn_10y_date: date | None
    us_10y_yield: float | None
    us_10y_date: date | None
    cn_us_10y_spread: float | None
    fed_net_liquidity_bn_usd: float | None
    fed_liquidity_date: date | None
    csi300_pe_ttm: float | None
    csi300_erp: float | None
    csi300_valuation_date: date | None
    a_share_turnover_cny: float | None
    limit_up_count: int
    limit_down_count: int


@dataclass(frozen=True, slots=True)
class WatchlistAlertView:
    """Latest PIT-visible quote and risk/move flags for one watchlist instrument."""

    instrument_id: int
    ticker: str
    name: str
    asset_class: str
    trade_date: date | None
    close: float | None
    pre_close: float | None
    pct_change: float | None
    amount: float | None
    adj_status: str | None
    is_suspended: bool
    is_limit_up: bool
    is_limit_down: bool
    alert_flags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TodayStrategySignalView:
    """PIT-visible active strategy run/signal summary for Today v2."""

    strategy_id: str
    strategy_name: str
    run_id: str
    signal_date: str
    summary: str
    target_count: int = 0
    status: str = "completed"


@dataclass(frozen=True, slots=True)
class TodaySummaryView:
    """Complete read model powering ``GET /api/v1/today/summary``."""

    clock: QueryClock | None
    data_available: bool
    market_breadth: MarketBreadthView
    account_pnl: TodayAccountPnlView | None
    macro_pulse: MacroSentimentPulseView
    watchlist_alerts: tuple[WatchlistAlertView, ...]
    active_strategy_signals: tuple[TodayStrategySignalView, ...] = ()
    data_lineage_summary: DataLineageSummary | None = None
    pending_corporate_actions: tuple[PendingCorporateActionItem, ...] = ()


def _empty_breadth() -> MarketBreadthView:
    return MarketBreadthView(
        trade_date=None,
        up_count=0,
        down_count=0,
        flat_count=0,
        valid_count=0,
        suspended_count=0,
        up_ratio=None,
        total_turnover_cny=None,
        limit_up_count=0,
        limit_down_count=0,
        broken_limit_count=0,
        core_indices=(),
    )


def _empty_macro_pulse() -> MacroSentimentPulseView:
    return MacroSentimentPulseView(
        cn_10y_yield=None,
        cn_10y_date=None,
        us_10y_yield=None,
        us_10y_date=None,
        cn_us_10y_spread=None,
        fed_net_liquidity_bn_usd=None,
        fed_liquidity_date=None,
        csi300_pe_ttm=None,
        csi300_erp=None,
        csi300_valuation_date=None,
        a_share_turnover_cny=None,
        limit_up_count=0,
        limit_down_count=0,
    )


def _count_equity_limits_fallback(day_df: pl.DataFrame) -> tuple[int, int]:
    up_cnt = 0
    down_cnt = 0
    cols = [
        c
        for c in ("close", "up_limit", "down_limit", "is_suspended")
        if c in day_df.columns
    ]
    if "close" not in cols:
        return 0, 0
    for row in day_df.select(cols).iter_rows(named=True):
        close_val = safe_float(row.get("close"))
        up_lim = safe_float(row.get("up_limit"))
        down_lim = safe_float(row.get("down_limit"))
        is_susp = (
            bool(row.get("is_suspended"))
            if row.get("is_suspended") is not None
            else False
        )
        if is_susp:
            continue
        hit_up = (
            close_val is not None
            and up_lim is not None
            and up_lim > 0.0
            and close_val >= up_lim - _LIMIT_PRICE_EPS
        )
        hit_down = (
            close_val is not None
            and down_lim is not None
            and down_lim > 0.0
            and close_val <= down_lim + _LIMIT_PRICE_EPS
        )
        if hit_up:
            up_cnt += 1
        if hit_down:
            down_cnt += 1
    return up_cnt, down_cnt


def _latest_fred_point(
    fred_df: pl.DataFrame,
    *,
    series_id: str,
    indicator_codes: Sequence[str],
) -> tuple[date | None, float | None, str | None]:
    series = extract_fred_series(
        fred_df,
        series_id=series_id,
        indicator_codes=indicator_codes,
    )
    if series.is_empty():
        return None, None, None
    last_row = series.row(-1, named=True)
    obs = last_row["obs_date"]
    val = safe_float(last_row["value"])
    unit = str(last_row["unit"]) if last_row.get("unit") is not None else None
    return (obs if isinstance(obs, date) else None), val, unit


def _to_decimal_price(value: float) -> Decimal:
    return Decimal(str(value))


@dataclass(frozen=True, slots=True)
class TodayStrategyDeps:
    """Optional strategy and signal store bundle for Today v2 summary."""

    strategy_run_store: _StrategyRunListPort | None = None
    strategy_artifacts: StrategyArtifactService | None = None
    strategy_store: StrategySpecStorePort | None = None
    signal_store: EodSignalStorePort | None = None


class TodaySummaryQueryService:
    """PIT-enforced Today v2 summary query service over Tier 1 lake + Tier 2 state."""

    def __init__(
        self,
        *,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
        account_journal: AccountEventJournalPort | None = None,
        strategy_deps: TodayStrategyDeps | None = None,
    ) -> None:
        self._lake = lake_query
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._journal = account_journal
        deps = strategy_deps if strategy_deps is not None else TodayStrategyDeps()
        self._strategy_runs = deps.strategy_run_store
        self._strategy_artifacts = deps.strategy_artifacts
        self._strategy_store = deps.strategy_store
        self._signal_store = deps.signal_store
        self._exchange = lake_query.exchange

    def get_summary(
        self,
        *,
        clock: QueryClock | None = None,
        working_ledger_date: date | None = None,
        historical_at: datetime | None = None,
        account_id: str | None = None,
        watchlist_ids: Sequence[int] = (),
    ) -> TodaySummaryView:
        """Assemble Market Breadth, Account P&L, Macro Pulse, Alerts, and Signals."""
        if working_ledger_date is not None and (
            clock is not None or historical_at is not None
        ):
            raise AppQueryError("working ledger date conflicts with a historical clock")
        resolved_clock = resolve_default_clock(
            self._catalog_store,
            _DEFAULT_CLOCK_DATASETS,
            clock=clock,
        )
        if resolved_clock is None:
            return TodaySummaryView(
                clock=None,
                data_available=False,
                market_breadth=_empty_breadth(),
                account_pnl=None,
                macro_pulse=_empty_macro_pulse(),
                watchlist_alerts=(),
                active_strategy_signals=(),
            )

        breadth = self._build_market_breadth(resolved_clock)
        account_pnl = self._build_account_pnl(
            resolved_clock,
            account_id=account_id,
            latest_market_date=breadth.trade_date,
            historical_at=historical_at,
        )
        macro_pulse = self._build_macro_pulse(resolved_clock, breadth=breadth)
        watchlist_alerts = self._build_watchlist_alerts(
            resolved_clock,
            watchlist_ids=watchlist_ids,
        )
        active_strategy_signals = self._build_active_strategy_signals(resolved_clock)
        data_lineage_summary = self._build_data_lineage_summary(resolved_clock)

        has_macro = any(
            v is not None
            for v in (
                macro_pulse.cn_10y_yield,
                macro_pulse.us_10y_yield,
                macro_pulse.fed_net_liquidity_bn_usd,
                macro_pulse.csi300_pe_ttm,
            )
        )
        data_available = (
            breadth.trade_date is not None
            or bool(breadth.core_indices)
            or account_pnl is not None
            or has_macro
            or bool(watchlist_alerts)
            or bool(active_strategy_signals)
        )
        pending_corporate_actions: tuple[PendingCorporateActionItem, ...] = ()
        if self._journal is not None:
            as_of_ca = (
                resolved_clock.as_of_date
                if resolved_clock.phase == POST_CLOSE
                else resolved_clock.as_of_date - timedelta(days=1)
            )
            trust_svc = AccountTrustQueryService(
                journal=self._journal,
                lake_query=self._lake,
                reference_store=self._reference_store,
            )
            try:
                pending_corporate_actions = trust_svc.list_pending_corporate_actions(
                    account_id=account_id,
                    as_of_date=as_of_ca,
                    ledger_date=working_ledger_date,
                    historical_at=historical_at,
                )
            except (AppNotFoundError, FileNotFoundError):
                pending_corporate_actions = ()
        return TodaySummaryView(
            clock=resolved_clock,
            data_available=data_available,
            market_breadth=breadth,
            account_pnl=account_pnl,
            macro_pulse=macro_pulse,
            watchlist_alerts=watchlist_alerts,
            active_strategy_signals=active_strategy_signals,
            data_lineage_summary=data_lineage_summary,
            pending_corporate_actions=pending_corporate_actions,
        )

    def _build_data_lineage_summary(
        self,
        clock: QueryClock,
    ) -> DataLineageSummary:
        watermarks = {
            wm.dataset_key: wm for wm in self._catalog_store.list_watermarks()
        }
        active_specs = (
            self._strategy_store.list_active()
            if self._strategy_store is not None
            else ()
        )
        # Strictly obey PIT phase cutoff: PRE_OPEN(D) cannot see POST_CLOSE(D) signals.
        signal_cutoff = (
            clock.as_of_date
            if clock.phase == POST_CLOSE
            else clock.as_of_date - timedelta(days=1)
        )
        if active_specs:
            per_strat_summaries: list[DataLineageSummary] = []
            union_req: set[str] = set()
            for spec in active_specs:
                req = expand_dataset_hard_dependencies(
                    tuple(sorted(extract_strategy_ast_datasets(spec)))
                )
                union_req.update(req)
                pkg = (
                    self._signal_store.latest_for_strategy(
                        spec.strategy_id,
                        on_or_before=signal_cutoff,
                    )
                    if self._signal_store is not None
                    else None
                )
                if (
                    pkg is not None
                    and pkg.data_lineage_summary is not None
                    and pkg.signal_date == signal_cutoff
                ):
                    snap = pkg.data_lineage_summary
                    per_strat_summaries.append(
                        DataLineageSummary(
                            aligned_business_date=snap.aligned_business_date,
                            max_lake_generation_id=snap.max_lake_generation_id,
                            referenced_dataset_count=snap.referenced_dataset_count,
                            authority_tiers=snap.authority_tiers,
                            emergency_provenance_datasets=(
                                snap.emergency_provenance_datasets
                            ),
                            emergency_provenance_sources=(
                                snap.emergency_provenance_sources
                            ),
                            degraded_datasets=snap.degraded_datasets,
                            has_core_degradation=snap.has_core_degradation,
                            macro_carry_forward_days=snap.macro_carry_forward_days,
                        )
                    )
                else:
                    extra_deg = pkg.degraded_datasets if pkg is not None else ()
                    extra_prov = pkg.data_provenance if pkg is not None else ()
                    per_strat_summaries.append(
                        build_dataset_lineage_summary(
                            req,
                            watermarks,
                            as_of_date=clock.as_of_date,
                            extra_degraded_datasets=extra_deg,
                            extra_provenance=extra_prov,
                            clamp_future_watermarks=True,
                        )
                    )
            merged = merge_data_lineage_summaries(
                per_strat_summaries,
                referenced_dataset_count=len(union_req),
            )
            if merged is not None:
                return merged
        return build_dataset_lineage_summary(
            _DEFAULT_CLOCK_DATASETS,
            watermarks,
            as_of_date=clock.as_of_date,
            clamp_future_watermarks=True,
        )

    def _build_market_breadth(self, clock: QueryClock) -> MarketBreadthView:
        eq_df = query_recent_with_fallback(self._lake, "eq_bar_daily", clock=clock)
        latest_trade_date = latest_visible_date(eq_df, "trade_date")

        up_cnt = 0
        down_cnt = 0
        flat_cnt = 0
        susp_cnt = 0
        turnover_sum = 0.0
        has_turnover = False
        day_df = eq_df.head(0)

        if latest_trade_date is not None:
            day_df = eq_df.filter(pl.col("trade_date") == latest_trade_date)
            for row in day_df.select(
                ["close", "pre_close", "amount", "is_suspended"]
            ).iter_rows():
                close_v = safe_float(row[0])
                pre_v = safe_float(row[1])
                amt_v = safe_float(row[2])
                is_susp = bool(row[3]) if row[3] is not None else False
                if amt_v is not None:
                    turnover_sum += amt_v
                    has_turnover = True
                if is_susp:
                    susp_cnt += 1
                    continue
                if close_v is None or pre_v is None or pre_v <= 0.0:
                    continue
                if close_v > pre_v:
                    up_cnt += 1
                elif close_v < pre_v:
                    down_cnt += 1
                else:
                    flat_cnt += 1

        valid_cnt = up_cnt + down_cnt + flat_cnt
        up_ratio = (up_cnt / valid_cnt) if valid_cnt > 0 else None

        limit_df = query_recent_with_fallback(
            self._lake, "eq_limit_hit_daily", clock=clock
        )
        limit_date = latest_trade_date or latest_visible_date(limit_df, "trade_date")
        limit_up, limit_down, broken = count_limit_list_on_date(limit_df, limit_date)
        if limit_up == 0 and limit_down == 0 and not day_df.is_empty():
            limit_up, limit_down = _count_equity_limits_fallback(day_df)

        core_indices = self._build_core_indices(clock)
        return MarketBreadthView(
            trade_date=latest_trade_date,
            up_count=up_cnt,
            down_count=down_cnt,
            flat_count=flat_cnt,
            valid_count=valid_cnt,
            suspended_count=susp_cnt,
            up_ratio=up_ratio,
            total_turnover_cny=turnover_sum if has_turnover else None,
            limit_up_count=limit_up,
            limit_down_count=limit_down,
            broken_limit_count=broken,
            core_indices=core_indices,
        )

    def _build_core_indices(self, clock: QueryClock) -> tuple[CoreIndexQuoteView, ...]:
        code_to_iid: dict[str, int] = {}
        for code, _ in CORE_INDEX_DEFINITIONS:
            iid = self._reference_store.resolve_instrument_id(code)
            if iid is not None:
                code_to_iid[code] = int(iid)
        if not code_to_iid:
            return ()
        idx_df = query_recent_with_fallback(
            self._lake,
            "idx_bar_daily",
            clock=clock,
            instrument_ids=list(code_to_iid.values()),
        )
        if idx_df.is_empty():
            return ()
        latest_by_iid = idx_df.sort(["instrument_id", "trade_date"]).unique(
            subset=["instrument_id"], keep="last"
        )
        row_by_iid: dict[int, dict[str, object]] = {
            int(r["instrument_id"]): r for r in latest_by_iid.to_dicts()
        }

        quotes: list[CoreIndexQuoteView] = []
        for code, label in CORE_INDEX_DEFINITIONS:
            iid = code_to_iid.get(code)
            row = row_by_iid.get(iid) if iid is not None else None
            if row is None:
                continue
            td_raw = row.get("trade_date")
            td = td_raw if isinstance(td_raw, date) else None
            close_v = safe_float(row.get("close"))
            pre_v = safe_float(row.get("pre_close"))
            pct_v = safe_float(row.get("change_rate"))
            if (
                pct_v is None
                and close_v is not None
                and pre_v is not None
                and pre_v > 0.0
            ):
                pct_v = (close_v - pre_v) / pre_v
            amt_v = safe_float(row.get("amount"))
            quotes.append(
                CoreIndexQuoteView(
                    index_code=code,
                    name=label,
                    trade_date=td,
                    close=close_v,
                    pre_close=pre_v,
                    pct_change=pct_v,
                    amount=amt_v,
                )
            )
        return tuple(quotes)

    def _select_account(self, account_id: str | None) -> AccountDefinition | None:
        if self._journal is None:
            return None
        if account_id is not None:
            found = self._journal.get_account(account_id)
            if found is None:
                raise AppQueryError(
                    "account not found",
                    code="ACCOUNT_NOT_FOUND",
                    account_id=account_id,
                )
            return found
        candidates = [
            acct
            for acct in self._journal.list_accounts()
            if acct.kind in {AccountKind.MANUAL, AccountKind.PAPER}
        ]
        if not candidates:
            return None
        candidates.sort(
            key=lambda a: (0 if a.kind is AccountKind.MANUAL else 1, a.account_id)
        )
        return candidates[0]

    def _resolve_valuation_as_of(
        self,
        clock: QueryClock,
        latest_market_date: date | None,
    ) -> date | None:
        if latest_market_date is not None:
            return latest_market_date
        if clock.phase == POST_CLOSE:
            return clock.as_of_date
        try:
            return self._reference_store.prev_trading_day(
                clock.as_of_date, exchange=self._exchange
            )
        except LookupError:
            return None

    @staticmethod
    def _ingest_close_frame(
        df: pl.DataFrame,
        closes_by_id: dict[int, dict[date, float]],
    ) -> None:
        if df.is_empty():
            return
        for iid_raw, td_raw, close_raw in df.select(
            ["instrument_id", "trade_date", "close"]
        ).iter_rows():
            if not isinstance(td_raw, date):
                continue
            close_v = safe_float(close_raw)
            if close_v is not None and close_v > 0.0:
                closes_by_id.setdefault(int(iid_raw), {})[td_raw] = close_v

    @staticmethod
    def _carry_forward_close(
        ordered_points: Sequence[tuple[date, float]],
        target_d: date,
    ) -> float | None:
        latest_close: float | None = None
        for td, close_v in ordered_points:
            if td <= target_d:
                latest_close = close_v
            else:
                break
        return latest_close

    def _load_close_prices_on_dates(
        self,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int],
        target_dates: Sequence[date],
    ) -> dict[date, dict[InstrumentId, Decimal]]:
        prices_by_date: dict[date, dict[InstrumentId, Decimal]] = {
            d: {} for d in target_dates
        }
        if not instrument_ids or not target_dates:
            return prices_by_date
        min_d = min(target_dates)
        max_d = max(target_dates)
        recent_start = shift_date_clamped(min_d, -_PRICE_CARRY_FORWARD_LOOKBACK_DAYS)
        closes_by_id: dict[int, dict[date, float]] = {}

        for dataset_key in ("eq_bar_daily", "etf_bar_daily"):
            self._ingest_close_frame(
                self._lake.query(
                    dataset_key,
                    clock=clock,
                    start_date=recent_start,
                    end_date=max_d,
                    instrument_ids=instrument_ids,
                    include_quarantined=True,
                ),
                closes_by_id,
            )

        missing_for_min = [
            iid
            for iid in instrument_ids
            if not any(td <= min_d for td in closes_by_id.get(iid, ()))
        ]
        if missing_for_min:
            for dataset_key in ("eq_bar_daily", "etf_bar_daily"):
                self._ingest_close_frame(
                    self._lake.query(
                        dataset_key,
                        clock=clock,
                        end_date=max_d,
                        instrument_ids=missing_for_min,
                        include_quarantined=True,
                    ),
                    closes_by_id,
                )

        for iid, day_map in closes_by_id.items():
            ordered = sorted(day_map.items())
            inst_id = InstrumentId(iid)
            for target_d in target_dates:
                latest_close = self._carry_forward_close(ordered, target_d)
                if latest_close is not None:
                    prices_by_date[target_d][inst_id] = _to_decimal_price(latest_close)
        return prices_by_date

    def _build_account_pnl(
        self,
        clock: QueryClock,
        *,
        account_id: str | None,
        latest_market_date: date | None,
        historical_at: datetime | None = None,
    ) -> TodayAccountPnlView | None:
        account = self._select_account(account_id)
        if account is None or self._journal is None:
            return None

        as_of_day = self._resolve_valuation_as_of(clock, latest_market_date)
        if as_of_day is None:
            return None

        try:
            prev_as_of_day: date | None = self._reference_store.prev_trading_day(
                as_of_day, exchange=self._exchange
            )
        except LookupError:
            prev_as_of_day = None

        events = tuple(
            e
            for e in self._journal.list_events(account.account_id)
            if historical_at is None or e.recorded_at <= historical_at
        )
        involved_ids = sorted(
            {int(e.instrument_id) for e in events if e.instrument_id is not None}
        )
        price_dates = (
            [prev_as_of_day, as_of_day] if prev_as_of_day is not None else [as_of_day]
        )
        prices_by_date = self._load_close_prices_on_dates(
            clock=clock,
            instrument_ids=involved_ids,
            target_dates=price_dates,
        )
        curr_prices = prices_by_date.get(as_of_day, {})
        prev_prices = (
            prices_by_date.get(prev_as_of_day, {}) if prev_as_of_day is not None else {}
        )

        rec = compute_daily_pnl_reconciliation(
            account=account,
            events=events,
            as_of=as_of_day.isoformat(),
            prev_as_of=prev_as_of_day.isoformat() if prev_as_of_day else None,
            curr_prices=curr_prices,
            prev_prices=prev_prices,
        )

        meta_map: dict[int, InstrumentMasterRow] = {
            row.instrument_id: row
            for row in load_instrument_master(
                self._reference_store,
                instrument_ids=[int(c.instrument_id) for c in rec.contributions],
            )
        }
        contrib_views = tuple(
            TodayHoldingContributionView(
                instrument_id=int(c.instrument_id),
                ticker=(
                    meta.vendor_code
                    if (meta := meta_map.get(int(c.instrument_id))) is not None
                    else None
                ),
                name=(
                    meta.name
                    if (meta := meta_map.get(int(c.instrument_id))) is not None
                    else None
                ),
                prev_quantity=c.prev_quantity,
                curr_quantity=c.curr_quantity,
                prev_price=c.prev_price,
                curr_price=c.curr_price,
                sold_contribution=c.sold_contribution,
                held_contribution=c.held_contribution,
                pre_fee_pnl=c.pre_fee_pnl,
                fees_and_taxes_for_instrument=c.fees_and_taxes_for_instrument,
            )
            for c in rec.contributions
        )
        return TodayAccountPnlView(
            account_id=rec.account_id,
            account_name=account.name,
            account_kind=account.kind.value,
            currency=rec.currency,
            prev_as_of=rec.prev_as_of,
            as_of=rec.as_of,
            prev_equity=rec.prev_equity,
            curr_equity=rec.curr_equity,
            equity_change=rec.equity_change,
            gross_holding_pnl=rec.gross_holding_pnl,
            fees_and_taxes=rec.fees_and_taxes,
            daily_holding_pnl_after_fees=rec.daily_holding_pnl_after_fees,
            cash_income=rec.cash_income,
            net_external_flow=rec.net_external_flow,
            net_security_transfers=rec.net_security_transfers,
            reconciles=rec.reconciles,
            valuation_complete=rec.valuation_complete,
            missing_price_instruments=tuple(
                int(iid) for iid in rec.missing_price_instruments
            ),
            contributions=contrib_views,
        )

    def _latest_rate_point(
        self,
        dataset_key: str,
        codes: Sequence[str],
        *,
        clock: QueryClock,
    ) -> tuple[date | None, float | None]:
        for code in codes:
            iid = self._reference_store.resolve_instrument_id(code)
            if iid is None:
                continue
            df = self._lake.query(dataset_key, clock=clock, instrument_ids=[iid])
            if df.is_empty() or "yield_rate" not in df.columns:
                continue
            valid = df.filter(pl.col("yield_rate").is_not_null()).sort("trade_date")
            if valid.is_empty():
                continue
            last_row = valid.row(-1, named=True)
            val = safe_float(last_row.get("yield_rate"))
            td = last_row.get("trade_date")
            if val is not None:
                return (
                    td if isinstance(td, date) else None,
                    normalize_yield_decimal(val),
                )
        return None, None

    def _build_macro_pulse(
        self,
        clock: QueryClock,
        *,
        breadth: MarketBreadthView,
    ) -> MacroSentimentPulseView:
        cn_10y_date, cn_10y = self._latest_rate_point(
            "rate_cn_yield_daily",
            ("CN10Y", "CN_BOND_YIELD_10Y"),
            clock=clock,
        )
        if cn_10y is None:
            cn_df = self._lake.query("macro_cn_indicator_vintages", clock=clock)
            if not cn_df.is_empty():
                cn_rows = cn_df.filter(
                    (pl.col("indicator_code") == "CN_BOND_YIELD_10Y")
                    & pl.col("value").is_not_null()
                ).sort("obs_date")
                if not cn_rows.is_empty():
                    last_cn = cn_rows.row(-1, named=True)
                    raw_cn = safe_float(last_cn["value"])
                    if raw_cn is not None:
                        cn_10y = normalize_yield_decimal(raw_cn)
                    obs_cn = last_cn["obs_date"]
                    cn_10y_date = obs_cn if isinstance(obs_cn, date) else None

        us_10y_date, us_10y = self._latest_rate_point(
            "rate_us_yield_daily",
            ("US10Y", "DGS10", "US_BOND_YIELD_10Y"),
            clock=clock,
        )
        fred_df = self._lake.query("macro_us_indicator_vintages", clock=clock)
        if us_10y is None:
            us_10y_date, us_10y_raw, us_10y_unit = _latest_fred_point(
                fred_df,
                series_id="DGS10",
                indicator_codes=("US_BOND_YIELD_10Y",),
            )
            us_10y = (
                normalize_yield_decimal(us_10y_raw, us_10y_unit)
                if us_10y_raw is not None
                else None
            )
        spread = (
            (cn_10y - us_10y) if (cn_10y is not None and us_10y is not None) else None
        )

        walcl_d, walcl_v, walcl_u = _latest_fred_point(
            fred_df,
            series_id="WALCL",
            indicator_codes=("US_FED_BALANCE_SHEET",),
        )
        tga_d, tga_v, tga_u = _latest_fred_point(
            fred_df,
            series_id="WTREGEN",
            indicator_codes=("US_TREASURY_TGA",),
        )
        rrp_d, rrp_v, rrp_u = _latest_fred_point(
            fred_df,
            series_id="RRPONTSYD",
            indicator_codes=("US_FED_ON_RRP",),
        )
        fed_net_liq: float | None = None
        fed_liq_date: date | None = None
        if walcl_v is not None and tga_v is not None and rrp_v is not None:
            walcl_bn = normalize_usd_billions(walcl_v, series_id="WALCL", unit=walcl_u)
            tga_bn = normalize_usd_billions(tga_v, series_id="WTREGEN", unit=tga_u)
            rrp_bn = normalize_usd_billions(rrp_v, series_id="RRPONTSYD", unit=rrp_u)
            fed_net_liq = walcl_bn - tga_bn - rrp_bn
            liq_dates = [d for d in (walcl_d, tga_d, rrp_d) if d is not None]
            fed_liq_date = max(liq_dates) if liq_dates else None

        csi300_iid = self._reference_store.resolve_instrument_id(_CSI300_CODE)
        val_df = (
            self._lake.query(
                "idx_valuation_daily", clock=clock, instrument_ids=[csi300_iid]
            )
            if csi300_iid is not None
            else pl.DataFrame()
        )
        csi300_pe: float | None = None
        csi300_val_date: date | None = None
        if not val_df.is_empty():
            v_rows = val_df.filter(
                pl.col("pe_ttm").is_not_null() & (pl.col("pe_ttm") > 0.0)
            ).sort("trade_date")
            if not v_rows.is_empty():
                last_v = v_rows.row(-1, named=True)
                csi300_pe = safe_float(last_v["pe_ttm"])
                td_v = last_v["trade_date"]
                csi300_val_date = td_v if isinstance(td_v, date) else None

        csi300_erp = (
            ((1.0 / csi300_pe) - cn_10y)
            if (csi300_pe is not None and csi300_pe > 0.0 and cn_10y is not None)
            else None
        )

        return MacroSentimentPulseView(
            cn_10y_yield=cn_10y,
            cn_10y_date=cn_10y_date,
            us_10y_yield=us_10y,
            us_10y_date=us_10y_date,
            cn_us_10y_spread=spread,
            fed_net_liquidity_bn_usd=fed_net_liq,
            fed_liquidity_date=fed_liq_date,
            csi300_pe_ttm=csi300_pe,
            csi300_erp=csi300_erp,
            csi300_valuation_date=csi300_val_date,
            a_share_turnover_cny=breadth.total_turnover_cny,
            limit_up_count=breadth.limit_up_count,
            limit_down_count=breadth.limit_down_count,
        )

    def _collect_watchlist_minefields(
        self,
        clock: QueryClock,
        ordered_ids: Sequence[int],
    ) -> dict[int, set[str]]:
        flags_by_id: dict[int, set[str]] = {iid: set() for iid in ordered_ids}
        window_start = shift_date_clamped(clock.as_of_date, -_WATCHLIST_MINEFIELD_DAYS)
        window_end = shift_date_clamped(clock.as_of_date, _WATCHLIST_MINEFIELD_DAYS)

        float_df = self._lake.query(
            "corp_share_unlock_events",
            clock=clock,
            instrument_ids=ordered_ids,
        )
        if not float_df.is_empty():
            active_unlocks = float_df.filter(
                (pl.col("unlock_date") >= window_start)
                & (pl.col("unlock_date") <= window_end)
            )
            for iid in active_unlocks.get_column("instrument_id").unique().to_list():
                flags_by_id.setdefault(int(iid), set()).add("SHARE_UNLOCK")

        holder_df = self._lake.query(
            "corp_insider_trade_events",
            clock=clock,
            instrument_ids=ordered_ids,
        )
        if not holder_df.is_empty():
            active_reductions = filter_active_reduction_risk(
                holder_df,
                as_of_date=clock.as_of_date,
                lookback_days=30,
            )
            for iid in active_reductions.get_column("instrument_id").unique().to_list():
                flags_by_id.setdefault(int(iid), set()).add("INSIDER_REDUCTION")

        for iid in ordered_ids:
            if list_visible_instrument_dq_anomalies(
                self._catalog_store,
                iid,
                clock=clock,
                dispositions=_OPEN_DQ_DISPOSITIONS,
            ):
                flags_by_id[iid].add("DQ_ANOMALY")

        return flags_by_id

    @staticmethod
    def _parse_iso_day(raw: object) -> date | None:
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            return date.fromisoformat(raw.strip()[:10])
        except ValueError:
            return None

    def _extract_run_signal_meta(
        self,
        run: StrategyRunRecord,
        signal_metadata: Mapping[str, object] | None,
    ) -> tuple[date | None, int]:
        raw_date: object = (
            signal_metadata.get("trade_date") if signal_metadata is not None else None
        )
        target_count = 0
        if signal_metadata is not None:
            raw_positions = signal_metadata.get("positions")
            if isinstance(raw_positions, Mapping):
                typed_positions = cast("Mapping[object, object]", raw_positions)
                target_count = sum(
                    1
                    for w in typed_positions.values()
                    if (val := safe_float(w)) is not None and val > 0.0
                )
        if raw_date is None and run.config_json:
            try:
                cfg: object = json.loads(run.config_json)
            except ValueError:
                cfg = None
            if isinstance(cfg, Mapping):
                typed_cfg = cast("Mapping[str, object]", cfg)
                raw_date = typed_cfg.get("trade_date") or typed_cfg.get("signal_date")
        if raw_date is None:
            raw_date = run.completed_at or run.started_at
        return self._parse_iso_day(raw_date), target_count

    def _resolve_strategy_name(self, strategy_id: str) -> str:
        if self._strategy_store is None:
            return strategy_id
        spec = self._strategy_store.get(strategy_id)
        return spec.name if spec is not None and spec.name else strategy_id

    @staticmethod
    def _is_signal_date_visible(sig_day: date, clock: QueryClock) -> bool:
        if clock.phase == POST_CLOSE:
            return sig_day <= clock.as_of_date
        return sig_day < clock.as_of_date

    def _load_signal_artifacts_by_run(
        self,
        eligible_runs: Sequence[StrategyRunRecord],
    ) -> dict[str, Mapping[str, object]]:
        if self._strategy_artifacts is None:
            return {}
        run_ids = tuple(run.run_id for run in eligible_runs)
        artifacts = self._strategy_artifacts.list_for_runs(
            run_ids, ArtifactKind.SIGNAL_SNAPSHOT
        )
        return {art.run_id: art.metadata for art in artifacts}

    def _build_active_strategy_signals(
        self,
        clock: QueryClock,
    ) -> tuple[TodayStrategySignalView, ...]:
        if self._strategy_runs is None:
            return ()
        runs = self._strategy_runs.list_runs(limit=_STRATEGY_RUN_SCAN_LIMIT)
        eligible_runs = [
            run
            for run in runs
            if str(run.mode).lower() in _ACTIVE_SIGNAL_MODES
            and str(run.status).lower() in _ACTIVE_SIGNAL_STATUSES
        ]
        if not eligible_runs:
            return ()

        artifact_by_run = self._load_signal_artifacts_by_run(eligible_runs)
        latest_by_strategy: dict[str, tuple[date, TodayStrategySignalView]] = {}
        for run in eligible_runs:
            sig_day, target_count = self._extract_run_signal_meta(
                run, artifact_by_run.get(run.run_id)
            )
            if sig_day is None or not self._is_signal_date_visible(sig_day, clock):
                continue
            existing = latest_by_strategy.get(run.strategy_id)
            if existing is not None and existing[0] >= sig_day:
                continue

            sig_iso = sig_day.isoformat()
            summary = (
                f"{sig_iso} 目标持仓 {target_count} 只"
                if target_count > 0
                else f"{sig_iso} 空仓/无新增目标"
            )
            latest_by_strategy[run.strategy_id] = (
                sig_day,
                TodayStrategySignalView(
                    strategy_id=run.strategy_id,
                    strategy_name=self._resolve_strategy_name(run.strategy_id),
                    run_id=run.run_id,
                    signal_date=sig_iso,
                    summary=summary,
                    target_count=target_count,
                    status=str(run.status),
                ),
            )

        ordered = sorted(
            latest_by_strategy.values(),
            key=lambda item: (-item[0].toordinal(), item[1].strategy_id),
        )
        return tuple(view for _, view in ordered[:_MAX_ACTIVE_SIGNALS])

    def _build_watchlist_alerts(
        self,
        clock: QueryClock,
        *,
        watchlist_ids: Sequence[int],
    ) -> tuple[WatchlistAlertView, ...]:
        ordered_ids = list(dict.fromkeys(int(iid) for iid in watchlist_ids))
        if not ordered_ids:
            return ()

        meta_map: Mapping[int, InstrumentMasterRow] = {
            row.instrument_id: row
            for row in load_instrument_master(
                self._reference_store, instrument_ids=ordered_ids
            )
        }
        latest_bars: dict[int, dict[str, object]] = {}
        for dataset_key in ("eq_bar_daily", "etf_bar_daily"):
            df = query_recent_with_fallback(
                self._lake,
                dataset_key,
                clock=clock,
                instrument_ids=ordered_ids,
                include_quarantined=True,
            )
            if df.is_empty():
                continue
            latest_df = df.sort(["instrument_id", "trade_date"]).unique(
                subset=["instrument_id"], keep="last"
            )
            for row in latest_df.to_dicts():
                iid = int(row["instrument_id"])
                existing = latest_bars.get(iid)
                if existing is None:
                    latest_bars[iid] = row
                else:
                    old_d = existing.get("trade_date")
                    new_d = row.get("trade_date")
                    if (
                        isinstance(new_d, date)
                        and isinstance(old_d, date)
                        and new_d > old_d
                    ):
                        latest_bars[iid] = row

        minefields = self._collect_watchlist_minefields(clock, ordered_ids)

        alerts: list[WatchlistAlertView] = []
        for iid in ordered_ids:
            meta = meta_map.get(iid)
            bar = latest_bars.get(iid)
            ts_code = (
                meta.vendor_code
                if meta is not None
                else (str(bar["ticker"]) if bar and bar.get("ticker") else str(iid))
            )
            name = meta.name if meta is not None else ts_code
            asset_class = meta.asset_class if meta is not None else "unknown"
            alerts.append(
                self._build_single_watchlist_alert(
                    instrument_id=iid,
                    ticker=ts_code,
                    name=name,
                    asset_class=asset_class,
                    bar=bar,
                    extra_flags=minefields.get(iid, set()),
                )
            )
        return tuple(alerts)

    @staticmethod
    def _build_single_watchlist_alert(
        *,
        instrument_id: int,
        ticker: str,
        name: str,
        asset_class: str,
        bar: dict[str, object] | None,
        extra_flags: set[str],
    ) -> WatchlistAlertView:
        flags: list[str] = []
        if bar is None:
            flags.append("NO_QUOTE")
            flags.extend(sorted(extra_flags))
            return WatchlistAlertView(
                instrument_id=instrument_id,
                ticker=ticker,
                name=name,
                asset_class=asset_class,
                trade_date=None,
                close=None,
                pre_close=None,
                pct_change=None,
                amount=None,
                adj_status=None,
                is_suspended=False,
                is_limit_up=False,
                is_limit_down=False,
                alert_flags=tuple(dict.fromkeys(flags)),
            )

        td_raw = bar.get("trade_date")
        td = td_raw if isinstance(td_raw, date) else None
        close_v = safe_float(bar.get("close"))
        pre_v = safe_float(bar.get("pre_close"))
        amt_v = safe_float(bar.get("amount"))
        adj_status = (
            str(bar["adj_status"]) if bar.get("adj_status") is not None else None
        )
        is_susp = bool(bar.get("is_suspended"))
        up_lim = safe_float(bar.get("up_limit"))
        down_lim = safe_float(bar.get("down_limit"))
        lim_eps = _ETF_LIMIT_PRICE_EPS if asset_class == "etf" else _LIMIT_PRICE_EPS
        is_lim_up = bool(
            not is_susp
            and close_v is not None
            and up_lim is not None
            and up_lim > 0.0
            and close_v >= up_lim - lim_eps
        )
        is_lim_down = bool(
            not is_susp
            and close_v is not None
            and down_lim is not None
            and down_lim > 0.0
            and close_v <= down_lim + lim_eps
        )

        pct_v: float | None = None
        if not is_susp and close_v is not None and pre_v is not None and pre_v > 0.0:
            pct_v = (close_v - pre_v) / pre_v

        if is_susp:
            flags.append("SUSPENDED")
        if is_lim_up:
            flags.append("LIMIT_UP")
        if is_lim_down:
            flags.append("LIMIT_DOWN")
        if pct_v is not None and pct_v >= _LARGE_MOVE_THRESHOLD:
            flags.append("LARGE_MOVE_UP")
        elif pct_v is not None and pct_v <= -_LARGE_MOVE_THRESHOLD:
            flags.append("LARGE_MOVE_DOWN")
        if adj_status == _ADJ_QUARANTINED_STATUS:
            flags.append("ADJ_QUARANTINED")
        flags.extend(sorted(extra_flags))

        return WatchlistAlertView(
            instrument_id=instrument_id,
            ticker=ticker,
            name=name,
            asset_class=asset_class,
            trade_date=td,
            close=close_v,
            pre_close=pre_v,
            pct_change=pct_v,
            amount=amt_v,
            adj_status=adj_status,
            is_suspended=is_susp,
            is_limit_up=is_lim_up,
            is_limit_down=is_lim_down,
            alert_flags=tuple(dict.fromkeys(flags)),
        )
