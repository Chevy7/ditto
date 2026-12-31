"""Read-only query service for `/api/v1/portfolio/risk/overview`."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final, Literal, Protocol

import numpy as np
import polars as pl
from ditto_analysis.review_cockpit.factor_health import (
    FactorDailyIcPoint,
    FactorHealthLight,
    compute_factor_ic_health,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market_lookup import (
    load_adjusted_close_series,
    load_adv_20_cny_map,
    load_cne6_lite_market_panel,
    load_industry_map,
    load_market_cap_cny_map,
)
from ditto_features.panel.pipeline import (
    FactorEvaluationRequest,
    PreprocessConfig,
)
from ditto_features.panel.tradable_mask import TradableMaskConfig
from ditto_features.risk_estimation.cne6_lite import (
    CNE6LiteConfig,
    estimate_cne6_lite_model,
    project_asset_covariance_cne6_lite,
)
from ditto_features.risk_estimation.covariance import (
    ReturnMatrixRequest,
    RiskEstimationError,
    RiskEstimationEvidence,
    ShrinkageCovarianceEstimator,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import PRE_OPEN, QueryClock, QueryPhase
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import logger
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
    AccountKind,
)
from ditto_portfolio.account_projection import (
    CONSOLIDATED_MANUAL_ACCOUNT_ID,
    AccountLedgerRebuilder,
    PortfolioSnapshot,
    consolidate_portfolio_snapshots,
    is_consolidated_manual_account_id,
    resolve_effective_events,
)
from ditto_risk.kill_switch import KillSwitchDecision, KillSwitchPolicy
from ditto_risk.portfolio_risk import (
    MIN_CORNISH_FISHER_DAYS,
    MIN_MOMENT_DAYS,
    MIN_VOL_DAYS,
    AccountEquityPoint,
    FactorCrowdingAlert,
    FactorIcDecayInput,
    HoldingsCorrelationMatrix,
    PortfolioLiquiditySummary,
    PositionLiquidityInput,
    PositionRiskInput,
    RealizedAccountDrawdownSummary,
    ScenarioCovarianceRiskSummary,
    classify_market_cap_cny,
    compute_exposure_bars,
    compute_holdings_correlation_matrix,
    compute_liquidity_days_to_liquidate,
    compute_portfolio_concentration,
    compute_portfolio_tail_risk,
    compute_realized_account_max_drawdown,
    compute_scenario_covariance_risk,
    evaluate_factor_crowding_alerts,
)
from ditto_risk.return_observations import (
    BenchmarkBeta,
    aligned_holding_returns,
    estimate_benchmark_betas,
)
from ditto_strategy.specs.store import StrategySpecStorePort

from ditto_application.contracts.lake_generation import require_lake_generation
from ditto_application.exceptions import AppConflictError, AppQueryError
from ditto_application.queries._lake_frames import shift_date_clamped
from ditto_application.queries.published_valuation import (
    load_calendar_close_series,
    resolve_calendar_valuation_date,
    resolve_instrument_valuations,
)

__all__ = [
    "AccountFundingState",
    "ExposureBarItem",
    "FactorEvaluatorPort",
    "PortfolioRiskOverviewQueryService",
    "PortfolioRiskOverviewView",
    "PortfolioRiskScenarioRecomputeInput",
    "PortfolioRiskScenarioRecomputeView",
    "RiskAccountState",
    "ScenarioTradeDraftInput",
    "SimulatedHoldingsRiskView",
]

type RiskAccountState = Literal[
    "missing_account",
    "empty_positions",
    "missing_valuation",
    "insufficient_history",
    "ready",
]
type AccountFundingState = Literal[
    "missing_account",
    "funded_zero_cash",
    "funded_positive_cash",
]

_EPS: Final[float] = 1e-6
_WEIGHT_TOL: Final[float] = 1e-4
_MIN_CNE6_UNIVERSE: Final[int] = 2
_MIN_COV_OBSERVATIONS: Final[int] = 5
_SIMULATED_WINDOW_DAYS: Final[int] = 120
_SIMULATED_RISK_LABEL: Final[str] = "现仓回推120日模拟风险"


class _IcPointLike(Protocol):
    @property
    def trade_date(self) -> str: ...
    @property
    def ic(self) -> float | None: ...


class _DiagnosticsLike(Protocol):
    @property
    def ic_series(self) -> tuple[_IcPointLike, ...] | list[_IcPointLike]: ...


class _FactorEvalOutLike(Protocol):
    @property
    def diagnostics(self) -> _DiagnosticsLike: ...


class FactorEvaluatorPort(Protocol):
    """Narrow structural port satisfied by FactorLabService for IC evaluation."""

    def evaluate(self, request: FactorEvaluationRequest) -> _FactorEvalOutLike:
        """Evaluate one factor expression under PIT QueryClock."""
        ...


@dataclass(frozen=True, slots=True)
class ExposureBarItem:
    """Industry or market-cap exposure bar."""

    label: str
    market_value: float
    weight: float
    position_count: int


@dataclass(frozen=True, slots=True)
class SimulatedHoldingsRiskView:
    """Explicitly labeled 120d current-holdings back-projected risk simulation."""

    label: str
    window_days: int
    sample_days: int
    max_drawdown_rate: float | None
    annualized_volatility_rate: float | None
    var_95_daily_rate: float | None
    cvar_95_daily_rate: float | None = None
    var_99_daily_rate: float | None = None
    cvar_99_daily_rate: float | None = None
    cornish_fisher_var_95_rate: float | None = None
    return_skewness: float | None = None
    return_excess_kurtosis: float | None = None
    daily_return_rates: tuple[float, ...] = ()
    min_days: int = MIN_VOL_DAYS
    moments_min_days: int = MIN_MOMENT_DAYS
    adjustment_min_days: int = MIN_CORNISH_FISHER_DAYS


@dataclass(frozen=True, slots=True)
class PortfolioRiskOverviewView:
    """Live portfolio concentration, exposures, honest tail risk & factor IC health."""

    account_id: str
    account_state: RiskAccountState
    is_valuation_complete: bool
    phase: QueryPhase
    lake_generation_id: int
    as_of_date: date
    total_equity: float | None
    cash_weight: float | None
    position_count: int
    top1_weight: float | None
    top3_weight: float | None
    top5_weight: float | None
    hhi: float | None
    max_drawdown_rate: float | None
    annualized_volatility_rate: float | None
    var_95_daily_rate: float | None
    realized_account_max_drawdown_rate: float | None
    realized_account_observation_days: int
    current_holdings_simulated_120d_risk: SimulatedHoldingsRiskView
    industry_exposures: tuple[ExposureBarItem, ...]
    market_cap_exposures: tuple[ExposureBarItem, ...]
    factor_health: tuple[FactorHealthLight, ...]
    correlation_matrix_120d: HoldingsCorrelationMatrix | None = None
    liquidity_days_to_liquidate: PortfolioLiquiditySummary | None = None
    scenario_var_status: Literal["uncomputed"] = "uncomputed"
    kill_switch_decision: KillSwitchDecision | None = None
    crowding_alerts: tuple[FactorCrowdingAlert, ...] = ()
    funding_state: AccountFundingState = "missing_account"
    available_cash_cny: float | None = None
    ledger_event_count: int = 0
    ledger_hash: str = ""
    realized_drawdown_min_days: int = 20
    missing_price_instruments: tuple[int, ...] = ()
    unclassified_industry_count: int = 0
    unclassified_industry_weight: float | None = None


@dataclass(frozen=True, slots=True)
class ScenarioTradeDraftInput:
    """Single proposed buy/sell trade delta for custom risk scenario recomputation."""

    instrument_id: int
    side: Literal["buy", "sell"]
    amount_cny: float | None = None
    weight_delta: float | None = None


@dataclass(frozen=True, slots=True)
class PortfolioRiskScenarioRecomputeInput:
    """On-demand custom scenario VaR & 3-tier macro stress recompute request."""

    as_of_date: date
    account_id: str | None = None
    expected_ledger_hash: str | None = None
    trades: tuple[ScenarioTradeDraftInput, ...] = ()
    target_weights: Mapping[int, float] | None = None
    window_days: int = 120
    covariance_method: Literal["cne6_lite", "ledoit_wolf"] = "cne6_lite"


@dataclass(frozen=True, slots=True)
class PortfolioRiskScenarioRecomputeView:
    """On-demand covariance 95% VaR & 3-tier macro stress comparison output."""

    account_id: str
    phase: QueryPhase
    lake_generation_id: int
    ledger_hash: str
    as_of_date: date
    status: Literal["computed", "insufficient_history"]
    covariance_method_requested: Literal["cne6_lite", "ledoit_wolf"]
    covariance_method_used: Literal["cne6_lite", "ledoit_wolf", "insufficient_history"]
    window_days: int
    sample_days: int
    total_equity: float
    baseline_weights: dict[str, float]
    scenario_weights: dict[str, float]
    baseline: ScenarioCovarianceRiskSummary | None
    scenario: ScenarioCovarianceRiskSummary | None
    delta_var_95_daily_rate: float | None
    delta_annualized_volatility_rate: float | None
    scenario_liquidity: PortfolioLiquiditySummary | None
    min_covariance_eigenvalue: float | None
    shrinkage: float | None
    note: str | None = None
    beta_samples: tuple[BenchmarkBeta, ...] = ()
    covariance_min_days: int = _MIN_COV_OBSERVATIONS


class PortfolioRiskOverviewQueryService:
    """Read-only service for `/api/v1/portfolio/risk/overview`."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        strategy_store: StrategySpecStorePort,
        factor_lab: FactorEvaluatorPort | None = None,
        kill_switch_policy: KillSwitchPolicy | None = None,
    ) -> None:
        self._journal = journal
        self._lake_query = lake_query
        self._reference_store = reference_store
        self._strategy_store = strategy_store
        self._factor_lab = factor_lab
        self._kill_switch_policy = (
            kill_switch_policy
            if kill_switch_policy is not None
            else KillSwitchPolicy(
                alert_drawdown=0.10,
                halt_drawdown=0.15,
                liquidate_drawdown=0.25,
                halt_concentration=0.35,
                halt_industry_concentration=0.40,
            )
        )
        self._rebuilder = AccountLedgerRebuilder()

    @staticmethod
    def _resolve_effective_clock(
        as_of_date: date, clock: QueryClock | None
    ) -> QueryClock:
        if clock is None:
            return QueryClock.post_close(as_of_date)
        if clock.as_of_date != as_of_date:
            raise AppQueryError(
                f"clock.as_of_date ({clock.as_of_date}) must match "
                f"as_of_date ({as_of_date})",
                code="PORTFOLIO_RISK_CLOCK_MISMATCH",
            )
        return clock

    @staticmethod
    def _ledger_cutoff_date(clock: QueryClock) -> date:
        """Exclude day-D fills under PRE_OPEN(D) to match bar visibility."""
        if clock.phase == PRE_OPEN:
            return clock.as_of_date - timedelta(days=1)
        return clock.as_of_date

    def _evaluate_kill_switch_gate(
        self,
        *,
        as_of_date: date,
        drawdown_ratio: float,
        max_single_weight: float,
        max_industry_weight: float,
        max_industry_name: str | None,
    ) -> KillSwitchDecision | None:
        return self._kill_switch_policy.evaluate(
            drawdown=max(0.0, drawdown_ratio),
            triggered_at=as_of_date.isoformat(),
            max_concentration=max(0.0, max_single_weight),
            max_industry_weight=max(0.0, max_industry_weight),
            max_industry_name=max_industry_name,
        )

    def _build_scenario_kill_switch_note(
        self,
        *,
        scenario_w: Mapping[int, float],
        clock: QueryClock,
        base_note: str | None,
    ) -> str | None:
        as_of_date = clock.as_of_date
        scen_max_single = max(scenario_w.values(), default=0.0)
        scen_ind_map = load_industry_map(self._lake_query, clock)
        scen_ind_weights: dict[str, float] = {}
        for iid, w in scenario_w.items():
            if w <= 0.0:
                continue
            ind_lbl = scen_ind_map.get(iid, "Unclassified")
            if ind_lbl and ind_lbl != "Unclassified":
                scen_ind_weights[ind_lbl] = scen_ind_weights.get(ind_lbl, 0.0) + w
        top_ind = max(scen_ind_weights.items(), key=lambda kv: kv[1], default=None)
        scen_ks = self._evaluate_kill_switch_gate(
            as_of_date=as_of_date,
            drawdown_ratio=0.0,
            max_single_weight=scen_max_single,
            max_industry_weight=top_ind[1] if top_ind is not None else 0.0,
            max_industry_name=top_ind[0] if top_ind is not None else None,
        )
        if scen_ks is None:
            return base_note
        return f"{base_note}; {scen_ks.reason}" if base_note else scen_ks.reason

    def _resolve_target_snapshot(
        self,
        *,
        account_id: str | None,
        consolidated_manual: bool,
        as_of_date: date,
        val_prices: Mapping[InstrumentId, Decimal],
    ) -> tuple[
        str,
        PortfolioSnapshot | None,
        list[tuple[AccountDefinition, tuple[AccountEvent, ...]]],
    ]:
        use_consolidated = consolidated_manual or is_consolidated_manual_account_id(
            account_id
        )
        if use_consolidated:
            manual_accounts = sorted(
                (
                    acct
                    for acct in self._journal.list_accounts()
                    if acct.kind is AccountKind.MANUAL
                ),
                key=lambda a: a.account_id,
            )
            if not manual_accounts:
                return CONSOLIDATED_MANUAL_ACCOUNT_ID, None, []
            streams: list[tuple[AccountDefinition, tuple[AccountEvent, ...]]] = []
            snaps: list[PortfolioSnapshot] = []
            as_of_iso = as_of_date.isoformat()
            for acct in manual_accounts:
                evs = tuple(
                    ev
                    for ev in self._journal.list_events(acct.account_id)
                    if ev.trade_date <= as_of_iso
                )
                streams.append((acct, evs))
                snaps.append(
                    self._rebuilder.rebuild(
                        account=acct,
                        events=evs,
                        as_of=as_of_iso,
                        valuation_prices=val_prices,
                    )
                )
            return (
                CONSOLIDATED_MANUAL_ACCOUNT_ID,
                consolidate_portfolio_snapshots(snaps, as_of=as_of_iso),
                streams,
            )

        resolved_id = account_id
        if not resolved_id:
            # C1.2: Never auto-select an arbitrary account when unbound.
            return "", None, []
        account = self._journal.get_account(resolved_id)
        if account is None:
            raise AppQueryError(
                f"account not found: {resolved_id}",
                code="ACCOUNT_NOT_FOUND",
            )
        as_of_iso = as_of_date.isoformat()
        events = tuple(
            ev
            for ev in self._journal.list_events(resolved_id)
            if ev.trade_date <= as_of_iso
        )
        snap = self._rebuilder.rebuild(
            account=account,
            events=events,
            as_of=as_of_iso,
            valuation_prices=val_prices,
        )
        return resolved_id, snap, [(account, events)]

    def get_overview(
        self,
        *,
        account_id: str | None,
        as_of_date: date,
        consolidated_manual: bool = False,
        clock: QueryClock | None = None,
        expected_lake_generation_id: int | None = None,
    ) -> PortfolioRiskOverviewView:
        """Compute concentration, exposures, honest tail risk & IC health."""
        resolved_clock = self._resolve_effective_clock(as_of_date, clock)
        generation = require_lake_generation(
            self._lake_query.latest_generation_id(), expected_lake_generation_id
        )
        ledger_cutoff = self._ledger_cutoff_date(resolved_clock)
        factor_health = self._compute_active_factor_health(resolved_clock)
        _, base_snap, _ = self._resolve_target_snapshot(
            account_id=account_id,
            consolidated_manual=consolidated_manual,
            as_of_date=ledger_cutoff,
            val_prices={},
        )
        val_prices: dict[InstrumentId, Decimal] = {}
        if base_snap is not None and base_snap.positions:
            held_iids = sorted({int(p.instrument_id) for p in base_snap.positions})
            val_date = resolve_calendar_valuation_date(
                self._reference_store, resolved_clock
            )
            if val_date is not None:
                val_res = resolve_instrument_valuations(
                    self._lake_query,
                    self._reference_store,
                    clock=resolved_clock,
                    target_date=val_date,
                    instrument_ids=held_iids,
                    include_reference=True,
                )
                val_prices = val_res.priced_map
        resolved_id, snap, account_streams = self._resolve_target_snapshot(
            account_id=account_id,
            consolidated_manual=consolidated_manual,
            as_of_date=ledger_cutoff,
            val_prices=val_prices,
        )

        if snap is None:
            return PortfolioRiskOverviewView(
                phase=resolved_clock.phase,
                lake_generation_id=require_lake_generation(
                    self._lake_query.latest_generation_id(), generation
                ),
                account_id=resolved_id,
                account_state="missing_account",
                is_valuation_complete=False,
                as_of_date=as_of_date,
                total_equity=None,
                cash_weight=None,
                position_count=0,
                top1_weight=None,
                top3_weight=None,
                top5_weight=None,
                hhi=None,
                max_drawdown_rate=None,
                annualized_volatility_rate=None,
                var_95_daily_rate=None,
                realized_account_max_drawdown_rate=None,
                realized_account_observation_days=0,
                current_holdings_simulated_120d_risk=SimulatedHoldingsRiskView(
                    label=_SIMULATED_RISK_LABEL,
                    window_days=_SIMULATED_WINDOW_DAYS,
                    sample_days=0,
                    max_drawdown_rate=None,
                    annualized_volatility_rate=None,
                    var_95_daily_rate=None,
                ),
                industry_exposures=(),
                market_cap_exposures=(),
                factor_health=factor_health,
            )

        available_cash_dec = snap.cash.available.quantize(Decimal("0.01"))
        funding_state: AccountFundingState = (
            "funded_positive_cash"
            if available_cash_dec > Decimal("0.00")
            else "funded_zero_cash"
        )
        all_stream_events = sum(len(evs) for _, evs in account_streams)
        ledger_hash_val = snap.ledger_hash
        realized_dd = (
            self._compute_consolidated_realized_drawdown(
                account_streams=account_streams,
                clock=resolved_clock,
            )
            if len(account_streams) > 1
            else self._compute_realized_account_drawdown(
                account=account_streams[0][0],
                events=account_streams[0][1],
                clock=resolved_clock,
            )
        )
        if snap.positions and not snap.valuation_complete:
            missing_iids = tuple(int(iid) for iid in snap.missing_price_instruments)
            return PortfolioRiskOverviewView(
                phase=resolved_clock.phase,
                lake_generation_id=require_lake_generation(
                    self._lake_query.latest_generation_id(), generation
                ),
                account_id=resolved_id,
                account_state="missing_valuation",
                is_valuation_complete=False,
                as_of_date=as_of_date,
                total_equity=None,
                cash_weight=None,
                position_count=len(snap.positions),
                top1_weight=None,
                top3_weight=None,
                top5_weight=None,
                hhi=None,
                max_drawdown_rate=None,
                annualized_volatility_rate=None,
                var_95_daily_rate=None,
                realized_account_max_drawdown_rate=realized_dd.max_drawdown_rate,
                realized_account_observation_days=realized_dd.observation_days,
                current_holdings_simulated_120d_risk=SimulatedHoldingsRiskView(
                    label=_SIMULATED_RISK_LABEL,
                    window_days=_SIMULATED_WINDOW_DAYS,
                    sample_days=0,
                    max_drawdown_rate=None,
                    annualized_volatility_rate=None,
                    var_95_daily_rate=None,
                ),
                industry_exposures=(),
                market_cap_exposures=(),
                factor_health=factor_health,
                kill_switch_decision=None,
                funding_state=funding_state,
                available_cash_cny=float(available_cash_dec),
                ledger_event_count=all_stream_events,
                ledger_hash=ledger_hash_val,
                realized_drawdown_min_days=realized_dd.min_observation_days,
                missing_price_instruments=missing_iids,
                unclassified_industry_count=0,
                unclassified_industry_weight=None,
            )

        total_equity = float(snap.total_value)
        cash_weight: float | None = None
        risk_positions: list[PositionRiskInput] = []
        weights_by_iid: dict[int, float] = {}
        unclassified_count = 0
        unclassified_mv = 0.0

        ind_map = load_industry_map(self._lake_query, resolved_clock)
        mv_map = load_market_cap_cny_map(self._lake_query, resolved_clock)
        if total_equity > _EPS:
            cash_weight = round(float(snap.cash.available) / total_equity, 4)
            for p in snap.positions:
                iid = int(p.instrument_id)
                mv = float(p.market_value)
                cap_cny = mv_map.get(iid)
                cap_bucket = (
                    classify_market_cap_cny(cap_cny)
                    if cap_cny is not None
                    else "未分类市值"
                )
                ind_label = ind_map.get(iid, "Unclassified")
                if not ind_label or ind_label == "Unclassified":
                    ind_label = "Unclassified"
                    unclassified_count += 1
                    unclassified_mv += mv
                risk_positions.append(
                    PositionRiskInput(
                        instrument_id=iid,
                        market_value=mv,
                        industry=ind_label,
                        market_cap_bucket=cap_bucket,
                    )
                )
                weights_by_iid[iid] = mv / total_equity

        unclassified_weight = (
            round(unclassified_mv / total_equity, 4)
            if (total_equity > _EPS and snap.positions)
            else None
        )
        concentration = compute_portfolio_concentration(
            risk_positions, total_equity=total_equity
        )
        ind_bars, cap_bars = compute_exposure_bars(
            risk_positions, total_equity=total_equity
        )
        sessions = (
            self._risk_sessions(resolved_clock, _SIMULATED_WINDOW_DAYS)
            if weights_by_iid
            else []
        )
        adj_series = (
            load_adjusted_close_series(
                self._lake_query,
                instrument_ids=sorted(weights_by_iid),
                start_date=sessions[0],
                clock=resolved_clock,
            )
            if sessions
            else {}
        )
        tail = compute_portfolio_tail_risk(
            weights_by_instrument=weights_by_iid,
            sessions=sessions,
            adjusted_closes_by_instrument=adj_series,
            window_days=_SIMULATED_WINDOW_DAYS,
        )

        corr_matrix, liquidity_summary = self._build_overview_corr_and_liquidity(
            risk_positions=risk_positions,
            sessions=sessions,
            adj_series=adj_series,
            clock=resolved_clock,
        )

        account_state: RiskAccountState
        if not snap.positions:
            account_state = "empty_positions"
        elif realized_dd.max_drawdown_rate is None and tail.max_drawdown_rate is None:
            account_state = "insufficient_history"
        else:
            account_state = "ready"

        simulated_risk = SimulatedHoldingsRiskView(
            label=_SIMULATED_RISK_LABEL,
            window_days=tail.window_days,
            sample_days=tail.sample_days,
            max_drawdown_rate=tail.max_drawdown_rate,
            annualized_volatility_rate=tail.annualized_volatility_rate,
            var_95_daily_rate=tail.var_95_daily_rate,
            cvar_95_daily_rate=tail.cvar_95_daily_rate,
            var_99_daily_rate=tail.var_99_daily_rate,
            cvar_99_daily_rate=tail.cvar_99_daily_rate,
            cornish_fisher_var_95_rate=tail.cornish_fisher_var_95_rate,
            return_skewness=tail.return_skewness,
            return_excess_kurtosis=tail.return_excess_kurtosis,
            daily_return_rates=tail.daily_return_rates,
        )
        crowding_alerts = evaluate_factor_crowding_alerts(
            tail=tail,
            correlation_matrix=corr_matrix,
            factor_ic_items=tuple(
                FactorIcDecayInput(
                    strategy_id=f.strategy_id,
                    factor_name=f.factor_name,
                    rolling_20d_ic=f.rolling_ic_20d,
                    rolling_60d_ic=f.rolling_ic_60d,
                    evaluation_status=f.evaluation_status,
                )
                for f in factor_health
            ),
        )
        top_ind_bar = max(
            (b for b in ind_bars if b.label and b.label != "Unclassified"),
            key=lambda b: b.weight,
            default=None,
        )
        dd_ratio = (
            abs(realized_dd.max_drawdown_rate)
            if realized_dd.max_drawdown_rate is not None
            else (
                abs(tail.max_drawdown_rate)
                if tail.max_drawdown_rate is not None
                else 0.0
            )
        )
        ks_decision = self._evaluate_kill_switch_gate(
            as_of_date=as_of_date,
            drawdown_ratio=dd_ratio,
            max_single_weight=concentration.top1_weight,
            max_industry_weight=(
                top_ind_bar.weight if top_ind_bar is not None else 0.0
            ),
            max_industry_name=top_ind_bar.label if top_ind_bar is not None else None,
        )
        return PortfolioRiskOverviewView(
            phase=resolved_clock.phase,
            lake_generation_id=require_lake_generation(
                self._lake_query.latest_generation_id(), generation
            ),
            account_id=resolved_id,
            account_state=account_state,
            is_valuation_complete=snap.valuation_complete,
            as_of_date=as_of_date,
            total_equity=round(total_equity, 2),
            cash_weight=cash_weight,
            position_count=concentration.position_count,
            top1_weight=concentration.top1_weight,
            top3_weight=concentration.top3_weight,
            top5_weight=concentration.top5_weight,
            hhi=concentration.hhi,
            max_drawdown_rate=tail.max_drawdown_rate,
            annualized_volatility_rate=tail.annualized_volatility_rate,
            var_95_daily_rate=tail.var_95_daily_rate,
            realized_account_max_drawdown_rate=realized_dd.max_drawdown_rate,
            realized_account_observation_days=realized_dd.observation_days,
            current_holdings_simulated_120d_risk=simulated_risk,
            industry_exposures=tuple(
                ExposureBarItem(
                    label=b.label,
                    market_value=b.market_value,
                    weight=b.weight,
                    position_count=b.position_count,
                )
                for b in ind_bars
            ),
            market_cap_exposures=tuple(
                ExposureBarItem(
                    label=b.label,
                    market_value=b.market_value,
                    weight=b.weight,
                    position_count=b.position_count,
                )
                for b in cap_bars
            ),
            factor_health=factor_health,
            correlation_matrix_120d=corr_matrix,
            liquidity_days_to_liquidate=liquidity_summary,
            scenario_var_status="uncomputed",
            kill_switch_decision=ks_decision,
            crowding_alerts=crowding_alerts,
            funding_state=funding_state,
            available_cash_cny=float(available_cash_dec),
            ledger_event_count=all_stream_events,
            ledger_hash=ledger_hash_val,
            realized_drawdown_min_days=realized_dd.min_observation_days,
            missing_price_instruments=(),
            unclassified_industry_count=unclassified_count,
            unclassified_industry_weight=unclassified_weight,
        )

    def recompute_scenario_risk(
        self,
        request: PortfolioRiskScenarioRecomputeInput,
        *,
        clock: QueryClock | None = None,
        expected_lake_generation_id: int | None = None,
    ) -> PortfolioRiskScenarioRecomputeView:
        """On-demand parametric covariance 95% VaR & 3-tier macro stress recompute."""
        resolved_clock = self._resolve_effective_clock(request.as_of_date, clock)
        generation = require_lake_generation(
            self._lake_query.latest_generation_id(), expected_lake_generation_id
        )
        ledger_cutoff = self._ledger_cutoff_date(resolved_clock)
        _, base_snap, _ = self._resolve_target_snapshot(
            account_id=request.account_id,
            consolidated_manual=False,
            as_of_date=ledger_cutoff,
            val_prices={},
        )
        val_prices: dict[InstrumentId, Decimal] = {}
        if base_snap is not None and base_snap.positions:
            held_iids = sorted({int(p.instrument_id) for p in base_snap.positions})
            val_date = resolve_calendar_valuation_date(
                self._reference_store, resolved_clock
            )
            if val_date is not None:
                val_prices = resolve_instrument_valuations(
                    self._lake_query,
                    self._reference_store,
                    clock=resolved_clock,
                    target_date=val_date,
                    instrument_ids=held_iids,
                    include_reference=False,
                ).priced_map
        resolved_id, snap, _streams = self._resolve_target_snapshot(
            account_id=request.account_id,
            consolidated_manual=False,
            as_of_date=ledger_cutoff,
            val_prices=val_prices,
        )
        if snap is None:
            raise AppQueryError(
                "no account available for scenario recompute", code="ACCOUNT_NOT_FOUND"
            )
        if (
            request.expected_ledger_hash is not None
            and request.expected_ledger_hash != snap.ledger_hash
        ):
            raise AppConflictError(
                "账户流水已更新。请重新核对风险总览", code="SIGNAL_PLAN_LEDGER_CHANGED"
            )
        total_equity = float(snap.total_value)
        baseline_w: dict[int, float] = {}
        if total_equity > _EPS:
            for p in snap.positions:
                w = float(p.market_value) / total_equity
                if w > _EPS:
                    baseline_w[int(p.instrument_id)] = w

        scenario_w = self._resolve_scenario_weights(
            baseline_w=baseline_w,
            total_equity=total_equity,
            request=request,
        )
        ordered_iids = sorted(set(baseline_w) | set(scenario_w))
        baseline_str_w = {str(k): round(v, 6) for k, v in sorted(baseline_w.items())}
        scenario_str_w = {str(k): round(v, 6) for k, v in sorted(scenario_w.items())}

        scenario_liq = self._compute_scenario_liquidity(
            scenario_w=scenario_w,
            total_equity=total_equity,
            clock=resolved_clock,
        )

        if not ordered_iids:
            empty_cov = np.zeros((0, 0), dtype=np.float64)
            zero_risk = compute_scenario_covariance_risk(
                weights=(), covariance=empty_cov, total_equity=total_equity
            )
            return PortfolioRiskScenarioRecomputeView(
                ledger_hash=snap.ledger_hash,
                phase=resolved_clock.phase,
                lake_generation_id=require_lake_generation(
                    self._lake_query.latest_generation_id(), generation
                ),
                account_id=resolved_id,
                as_of_date=request.as_of_date,
                status="computed",
                covariance_method_requested=request.covariance_method,
                covariance_method_used=request.covariance_method,
                window_days=request.window_days,
                sample_days=0,
                total_equity=round(total_equity, 2),
                baseline_weights=baseline_str_w,
                scenario_weights=scenario_str_w,
                baseline=zero_risk,
                scenario=zero_risk,
                delta_var_95_daily_rate=0.0,
                delta_annualized_volatility_rate=0.0,
                scenario_liquidity=scenario_liq,
                min_covariance_eigenvalue=None,
                shrinkage=None,
                note="100% cash baseline and scenario",
            )

        cov_mat, method_used, sample_days, shrinkage, min_eig, betas, note = (
            self._estimate_scenario_covariance_and_betas(
                instrument_ids=ordered_iids,
                clock=resolved_clock,
                window_days=request.window_days,
                method=request.covariance_method,
            )
        )
        if cov_mat is None:
            return PortfolioRiskScenarioRecomputeView(
                ledger_hash=snap.ledger_hash,
                phase=resolved_clock.phase,
                lake_generation_id=require_lake_generation(
                    self._lake_query.latest_generation_id(), generation
                ),
                account_id=resolved_id,
                as_of_date=request.as_of_date,
                status="insufficient_history",
                covariance_method_requested=request.covariance_method,
                covariance_method_used="insufficient_history",
                window_days=request.window_days,
                sample_days=sample_days,
                beta_samples=betas,
                total_equity=round(total_equity, 2),
                baseline_weights=baseline_str_w,
                scenario_weights=scenario_str_w,
                baseline=None,
                scenario=None,
                delta_var_95_daily_rate=None,
                delta_annualized_volatility_rate=None,
                scenario_liquidity=scenario_liq,
                min_covariance_eigenvalue=None,
                shrinkage=None,
                note=note or "insufficient aligned historical return observations",
            )

        base_vec = [baseline_w.get(iid, 0.0) for iid in ordered_iids]
        scen_vec = [scenario_w.get(iid, 0.0) for iid in ordered_iids]
        base_risk = compute_scenario_covariance_risk(
            weights=base_vec,
            covariance=cov_mat,
            total_equity=total_equity,
            asset_betas=tuple(item.value for item in betas),
        )
        scen_risk = compute_scenario_covariance_risk(
            weights=scen_vec,
            covariance=cov_mat,
            total_equity=total_equity,
            asset_betas=tuple(item.value for item in betas),
        )
        final_note = self._build_scenario_kill_switch_note(
            scenario_w=scenario_w,
            clock=resolved_clock,
            base_note=note,
        )
        return PortfolioRiskScenarioRecomputeView(
            ledger_hash=snap.ledger_hash,
            phase=resolved_clock.phase,
            lake_generation_id=require_lake_generation(
                self._lake_query.latest_generation_id(), generation
            ),
            account_id=resolved_id,
            as_of_date=request.as_of_date,
            status="computed",
            covariance_method_requested=request.covariance_method,
            covariance_method_used=method_used,
            window_days=request.window_days,
            sample_days=sample_days,
            beta_samples=betas,
            total_equity=round(total_equity, 2),
            baseline_weights=baseline_str_w,
            scenario_weights=scenario_str_w,
            baseline=base_risk,
            scenario=scen_risk,
            delta_var_95_daily_rate=round(
                scen_risk.var_95_daily_rate - base_risk.var_95_daily_rate, 6
            ),
            delta_annualized_volatility_rate=round(
                scen_risk.annualized_volatility_rate
                - base_risk.annualized_volatility_rate,
                4,
            ),
            scenario_liquidity=scenario_liq,
            min_covariance_eigenvalue=min_eig,
            shrinkage=round(shrinkage, 6) if shrinkage is not None else None,
            note=final_note,
        )

    def _risk_sessions(self, clock: QueryClock, window: int) -> list[date]:
        cutoff = self._ledger_cutoff_date(clock)
        start = shift_date_clamped(cutoff, -max(200, window * 2))
        days = self._reference_store.list_trading_days(start, cutoff)
        return sorted({day for day in days if start <= day <= cutoff})[-(window + 1) :]

    def _build_overview_corr_and_liquidity(
        self,
        *,
        risk_positions: Sequence[PositionRiskInput],
        sessions: Sequence[date],
        adj_series: Mapping[int, Sequence[tuple[date, float]]],
        clock: QueryClock,
    ) -> tuple[HoldingsCorrelationMatrix | None, PortfolioLiquiditySummary | None]:
        if not risk_positions:
            return None, None
        inst_meta = {
            r.instrument_id: r for r in self._reference_store.list_instruments()
        }
        ordered_pos = sorted(
            risk_positions, key=lambda p: (-p.market_value, p.instrument_id)
        )
        instruments_spec = tuple(
            (
                p.instrument_id,
                (
                    inst_meta[p.instrument_id].vendor_code
                    if p.instrument_id in inst_meta
                    else f"{p.instrument_id:06d}"
                ),
                (
                    inst_meta[p.instrument_id].name
                    if p.instrument_id in inst_meta
                    else f"Instrument-{p.instrument_id}"
                ),
            )
            for p in ordered_pos
        )
        corr_matrix = compute_holdings_correlation_matrix(
            instruments=instruments_spec,
            adjusted_closes_by_instrument=adj_series,
            sessions=sessions,
            window_days=_SIMULATED_WINDOW_DAYS,
            top_pairs_limit=3,
        )
        adv_map = load_adv_20_cny_map(
            self._lake_query,
            clock,
            instrument_ids=[p.instrument_id for p in ordered_pos],
            sessions=sessions,
        )
        liq_inputs = tuple(
            PositionLiquidityInput(
                instrument_id=p.instrument_id,
                symbol=sym,
                name=nm,
                industry=p.industry,
                position_value=p.market_value,
                adv_20_cny=adv_map[p.instrument_id].amount_cny
                if p.instrument_id in adv_map
                else None,
                adv_sample_days=adv_map[p.instrument_id].sample_days
                if p.instrument_id in adv_map
                else 0,
            )
            for p, (_iid, sym, nm) in zip(ordered_pos, instruments_spec, strict=True)
        )
        liquidity_summary = compute_liquidity_days_to_liquidate(
            liq_inputs, participation_rate=0.10, adv_window_days=20
        )
        return corr_matrix, liquidity_summary

    @staticmethod
    def _resolve_target_weights(
        target_weights: Mapping[int, float],
    ) -> dict[int, float]:
        resolved: dict[int, float] = {}
        for raw_iid, raw_w in target_weights.items():
            iid = int(raw_iid)
            w = float(raw_w)
            if iid <= 0 or not math.isfinite(w) or w < -_EPS:
                raise AppQueryError(
                    f"invalid target weight for instrument {iid}",
                    code="PORTFOLIO_SCENARIO_INVALID",
                )
            if w > _EPS:
                resolved[iid] = w
        if sum(resolved.values()) > 1.0 + _WEIGHT_TOL:
            raise AppQueryError(
                "scenario target_weights sum exceeds 1.0",
                code="PORTFOLIO_SCENARIO_INVALID",
            )
        return resolved

    @staticmethod
    def _resolve_trade_magnitude(
        trade: ScenarioTradeDraftInput,
        *,
        total_equity: float,
    ) -> float:
        if trade.instrument_id <= 0:
            raise AppQueryError(
                "trade instrument_id must be positive",
                code="PORTFOLIO_SCENARIO_INVALID",
            )
        if trade.weight_delta is not None:
            mag = float(trade.weight_delta)
        elif trade.amount_cny is not None:
            if total_equity <= _EPS:
                raise AppQueryError(
                    "cannot convert amount_cny draft when account equity is zero",
                    code="PORTFOLIO_SCENARIO_INVALID",
                )
            mag = float(trade.amount_cny) / total_equity
        else:
            raise AppQueryError(
                "scenario trade requires either weight_delta or amount_cny",
                code="PORTFOLIO_SCENARIO_INVALID",
            )
        if not math.isfinite(mag) or mag < 0.0:
            raise AppQueryError(
                "scenario trade size must be finite and non-negative",
                code="PORTFOLIO_SCENARIO_INVALID",
            )
        return mag

    @staticmethod
    def _resolve_scenario_weights(
        *,
        baseline_w: Mapping[int, float],
        total_equity: float,
        request: PortfolioRiskScenarioRecomputeInput,
    ) -> dict[int, float]:
        if request.target_weights is not None:
            return PortfolioRiskOverviewQueryService._resolve_target_weights(
                request.target_weights
            )

        updated = dict(baseline_w)
        for trade in request.trades:
            mag = PortfolioRiskOverviewQueryService._resolve_trade_magnitude(
                trade, total_equity=total_equity
            )
            signed = mag if trade.side == "buy" else -mag
            next_w = updated.get(trade.instrument_id, 0.0) + signed
            if next_w < -_WEIGHT_TOL:
                msg = (
                    "scenario sell exceeds holding weight for instrument "
                    f"{trade.instrument_id}"
                )
                raise AppQueryError(msg, code="PORTFOLIO_SCENARIO_INVALID")
            if next_w <= _EPS:
                updated.pop(trade.instrument_id, None)
            else:
                updated[trade.instrument_id] = next_w

        if sum(updated.values()) > 1.0 + _WEIGHT_TOL:
            raise AppQueryError(
                "scenario proposed gross weight exceeds 1.0 (cash exhausted)",
                code="PORTFOLIO_SCENARIO_INVALID",
            )
        return updated

    def _compute_scenario_liquidity(
        self,
        *,
        scenario_w: Mapping[int, float],
        total_equity: float,
        clock: QueryClock,
    ) -> PortfolioLiquiditySummary | None:
        if not scenario_w or total_equity <= _EPS:
            return None
        iids = sorted(scenario_w)
        inst_meta = {
            r.instrument_id: r for r in self._reference_store.list_instruments()
        }
        ind_map = load_industry_map(self._lake_query, clock)
        adv_map = load_adv_20_cny_map(
            self._lake_query,
            clock,
            instrument_ids=iids,
            sessions=self._risk_sessions(clock, 20),
        )
        liq_inputs = tuple(
            PositionLiquidityInput(
                instrument_id=iid,
                symbol=(
                    inst_meta[iid].vendor_code if iid in inst_meta else f"{iid:06d}"
                ),
                name=(inst_meta[iid].name if iid in inst_meta else f"Instrument-{iid}"),
                industry=ind_map.get(iid, "Unclassified"),
                position_value=scenario_w[iid] * total_equity,
                adv_20_cny=adv_map[iid].amount_cny if iid in adv_map else None,
                adv_sample_days=adv_map[iid].sample_days if iid in adv_map else 0,
            )
            for iid in iids
        )
        return compute_liquidity_days_to_liquidate(
            liq_inputs, participation_rate=0.10, adv_window_days=20
        )

    def _try_cne6_lite_covariance(
        self,
        *,
        instrument_ids: Sequence[int],
        clock: QueryClock,
        window_days: int,
        cal_pad: int,
    ) -> tuple[np.ndarray, int, float | None, float] | None:
        as_of_date = clock.as_of_date
        panel, bench_df = load_cne6_lite_market_panel(
            self._lake_query,
            start_date=shift_date_clamped(as_of_date, -max(cal_pad, 380)),
            clock=clock,
        )
        if panel.is_empty():
            return None
        covered = set(panel["instrument_id"].unique().to_list())
        if not (
            set(instrument_ids).issubset(covered) and len(covered) >= _MIN_CNE6_UNIVERSE
        ):
            return None
        mask_expr = pl.lit(True)
        if "is_st" in panel.columns:
            mask_expr = mask_expr & (~pl.col("is_st").fill_null(False))
        if "is_suspended" in panel.columns:
            mask_expr = mask_expr & (~pl.col("is_suspended").fill_null(False))
        panel = panel.with_columns(mask_expr.alias("__cne6_tradable__"))

        model = estimate_cne6_lite_model(
            panel,
            benchmark_returns=bench_df if not bench_df.is_empty() else None,
            config=CNE6LiteConfig(
                min_beta_obs=_MIN_COV_OBSERVATIONS,
                min_momentum_obs=_MIN_COV_OBSERVATIONS,
                min_cross_section=_MIN_CNE6_UNIVERSE,
                covariance_lookback=window_days,
                min_covariance_obs=_MIN_COV_OBSERVATIONS,
            ),
            mask_col="__cne6_tradable__",
            as_of_date=as_of_date,
        )
        proj_cov = project_asset_covariance_cne6_lite(
            model, instrument_ids, as_of_date=as_of_date
        )
        if proj_cov is None or model.n_dates < _MIN_COV_OBSERVATIONS:
            return None
        min_eig = float(np.min(np.linalg.eigvalsh(proj_cov)))
        return proj_cov, min(model.n_dates, window_days), model.shrinkage, min_eig

    @staticmethod
    def _build_asset_return_rows(
        instrument_ids: Sequence[int],
        returns: Mapping[date, tuple[float, ...]],
    ) -> list[dict[str, object]]:
        long_rows: list[dict[str, object]] = []
        for td, values in returns.items():
            obs_dt = datetime(td.year, td.month, td.day, 15, 0, tzinfo=UTC)
            for iid, ret in zip(instrument_ids, values, strict=True):
                long_rows.append(
                    {
                        "instrument_id": iid,
                        "observation_time": obs_dt,
                        "knowledge_time": obs_dt,
                        "publication_time": obs_dt,
                        "source_snapshot_id": "lake_v2_pit",
                        "return": ret,
                    }
                )
        return long_rows

    def _estimate_scenario_covariance_and_betas(
        self,
        *,
        instrument_ids: Sequence[int],
        clock: QueryClock,
        window_days: int,
        method: Literal["cne6_lite", "ledoit_wolf"],
    ) -> tuple[
        np.ndarray | None,
        Literal["cne6_lite", "ledoit_wolf", "insufficient_history"],
        int,
        float | None,
        float | None,
        tuple[BenchmarkBeta, ...],
        str | None,
    ]:
        as_of_date = clock.as_of_date
        note: str | None = None
        cal_pad = max(window_days * 2, 200)
        adj_series = load_adjusted_close_series(
            self._lake_query,
            instrument_ids=instrument_ids,
            start_date=shift_date_clamped(as_of_date, -cal_pad),
            clock=clock,
        )
        sessions = self._risk_sessions(clock, window_days)
        betas = estimate_benchmark_betas(
            sessions=sessions,
            tickers={
                r.instrument_id: r.vendor_code
                for r in self._reference_store.list_instruments()
            },
            instrument_ids=instrument_ids,
            closes=adj_series,
            window_days=window_days,
            benchmark=self._load_csi300_closes(clock=clock, lookback_cal_days=cal_pad),
        )

        if method == "cne6_lite":
            cne6_res = self._try_cne6_lite_covariance(
                instrument_ids=instrument_ids,
                clock=clock,
                window_days=window_days,
                cal_pad=cal_pad,
            )
            if cne6_res is not None:
                proj_cov, n_dates, shrinkage, min_eig = cne6_res
                return proj_cov, "cne6_lite", n_dates, shrinkage, min_eig, betas, None
            note = "cne6_lite_universe_incomplete_fallback_to_ledoit_wolf"

        aligned = aligned_holding_returns(
            instrument_ids, adj_series, window_days, sessions
        )
        if len(aligned) < _MIN_COV_OBSERVATIONS:
            return None, "insufficient_history", len(aligned), None, None, betas, note
        long_rows = self._build_asset_return_rows(instrument_ids, aligned)

        decision_dt = datetime(
            as_of_date.year, as_of_date.month, as_of_date.day, 0, 0, tzinfo=UTC
        ) + timedelta(days=1)
        evidence = RiskEstimationEvidence(
            decision_time=decision_dt,
            knowledge_cutoff=decision_dt,
            publication_cutoff=decision_dt,
            source_snapshot_ids=("lake_v2_pit",),
        )
        estimator = ShrinkageCovarianceEstimator()
        try:
            est = estimator.estimate(
                ReturnMatrixRequest(
                    frame=pl.DataFrame(long_rows, infer_schema_length=None),
                    instrument_ids=tuple(InstrumentId(i) for i in instrument_ids),
                    evidence=evidence,
                    lookback_sessions=window_days,
                    min_observations=_MIN_COV_OBSERVATIONS,
                )
            )
        except RiskEstimationError as exc:
            return (
                None,
                "insufficient_history",
                len(aligned),
                None,
                None,
                betas,
                str(exc),
            )

        min_eig = float(np.min(np.linalg.eigvalsh(est.covariance)))
        return (
            est.covariance,
            "ledoit_wolf",
            est.observation_count,
            est.shrinkage,
            min_eig,
            betas,
            note,
        )

    def _load_csi300_closes(
        self,
        *,
        clock: QueryClock,
        lookback_cal_days: int,
    ) -> list[tuple[date, float]]:
        as_of_date = clock.as_of_date
        csi_iid = self._lake_query.reference_store.resolve_instrument_id("000300.SH")
        if csi_iid is None:
            return []
        idx_df = self._lake_query.query(
            "idx_bar_daily",
            clock=clock,
            start_date=shift_date_clamped(as_of_date, -lookback_cal_days),
            end_date=as_of_date,
            instrument_ids=[csi_iid],
        )
        if idx_df.is_empty() or "close" not in idx_df.columns:
            return []
        return [
            (day, float(close) if close is not None else math.nan)
            for day, close in idx_df.select("trade_date", "close").iter_rows()
            if isinstance(day, date)
        ]

    def _compute_realized_account_drawdown(
        self,
        *,
        account: AccountDefinition,
        events: tuple[AccountEvent, ...],
        clock: QueryClock,
    ) -> RealizedAccountDrawdownSummary:
        as_of_date = self._ledger_cutoff_date(clock)
        cutoff = as_of_date.isoformat()
        visible = tuple(e for e in events if e.trade_date <= cutoff)
        effective = resolve_effective_events(visible)
        if not effective:
            return RealizedAccountDrawdownSummary(
                max_drawdown_rate=None,
                peak_date=None,
                trough_date=None,
                observation_days=0,
            )
        event_dates = [date.fromisoformat(e.trade_date) for e in effective]
        inception = min(event_dates)
        cal_days = self._reference_store.list_trading_days(inception, as_of_date)
        val_dates = sorted(
            d for d in ({*cal_days, *event_dates}) if inception <= d <= as_of_date
        )
        if not val_dates:
            return RealizedAccountDrawdownSummary(
                max_drawdown_rate=None,
                peak_date=None,
                trough_date=None,
                observation_days=0,
            )

        held_iids = sorted(
            {int(e.instrument_id) for e in effective if e.instrument_id is not None}
        )
        val_series = load_calendar_close_series(
            self._lake_query,
            self._reference_store,
            clock=clock,
            start_date=inception,
            end_date=as_of_date,
            instrument_ids=held_iids,
        )
        flow_by_day, pos_by_day = _aggregate_external_flows_by_day(effective)
        points: list[AccountEquityPoint] = []
        for day in val_dates:
            day_prices = val_series.prices_on(
                day, instrument_ids=held_iids, include_reference=False
            ).priced_map
            snap_d = self._rebuilder.rebuild(
                account=account,
                events=visible,
                as_of=day.isoformat(),
                valuation_prices=day_prices,
            )
            if not snap_d.valuation_complete:
                continue
            points.append(
                AccountEquityPoint(
                    trade_date=day,
                    total_equity=float(snap_d.total_value),
                    net_external_flow=flow_by_day.get(day, 0.0),
                    flow_position=pos_by_day.get(day),
                )
            )
        return compute_realized_account_max_drawdown(points)

    def _compute_consolidated_realized_drawdown(
        self,
        *,
        account_streams: Sequence[tuple[AccountDefinition, tuple[AccountEvent, ...]]],
        clock: QueryClock,
    ) -> RealizedAccountDrawdownSummary:
        as_of_date = self._ledger_cutoff_date(clock)
        cutoff = as_of_date.isoformat()
        visible_streams: list[
            tuple[AccountDefinition, tuple[AccountEvent, ...], tuple[AccountEvent, ...]]
        ] = []
        all_effective: list[AccountEvent] = []
        for acct, evs in account_streams:
            vis = tuple(e for e in evs if e.trade_date <= cutoff)
            eff = resolve_effective_events(vis)
            visible_streams.append((acct, vis, eff))
            all_effective.extend(eff)
        if not all_effective:
            return RealizedAccountDrawdownSummary(
                max_drawdown_rate=None,
                peak_date=None,
                trough_date=None,
                observation_days=0,
            )
        event_dates = [date.fromisoformat(e.trade_date) for e in all_effective]
        inception = min(event_dates)
        cal_days = self._reference_store.list_trading_days(inception, as_of_date)
        val_dates = sorted(
            d for d in ({*cal_days, *event_dates}) if inception <= d <= as_of_date
        )
        if not val_dates:
            return RealizedAccountDrawdownSummary(
                max_drawdown_rate=None,
                peak_date=None,
                trough_date=None,
                observation_days=0,
            )
        held_iids = sorted(
            {int(e.instrument_id) for e in all_effective if e.instrument_id is not None}
        )
        val_series = load_calendar_close_series(
            self._lake_query,
            self._reference_store,
            clock=clock,
            start_date=inception,
            end_date=as_of_date,
            instrument_ids=held_iids,
        )
        flow_by_day, pos_by_day = _aggregate_external_flows_by_day(tuple(all_effective))
        points: list[AccountEquityPoint] = []
        for day in val_dates:
            day_prices = val_series.prices_on(
                day, instrument_ids=held_iids, include_reference=False
            ).priced_map
            day_iso = day.isoformat()
            total_eq = 0.0
            all_complete = True
            for acct, vis, _ in visible_streams:
                snap_d = self._rebuilder.rebuild(
                    account=acct,
                    events=vis,
                    as_of=day_iso,
                    valuation_prices=day_prices,
                )
                if not snap_d.valuation_complete:
                    all_complete = False
                    break
                total_eq += float(snap_d.total_value)
            if not all_complete:
                continue
            points.append(
                AccountEquityPoint(
                    trade_date=day,
                    total_equity=total_eq,
                    net_external_flow=flow_by_day.get(day, 0.0),
                    flow_position=pos_by_day.get(day),
                )
            )
        return compute_realized_account_max_drawdown(points)

    def _compute_active_factor_health(
        self, clock: QueryClock
    ) -> tuple[FactorHealthLight, ...]:
        as_of_date = clock.as_of_date
        factor_health: list[FactorHealthLight] = []
        for spec in self._strategy_store.list_active():
            u = spec.universe
            mask_cfg = TradableMaskConfig(
                exclude_st=u.exclude_st,
                exclude_suspended=u.exclude_suspended,
                min_listing_days=u.min_listing_days,
                exclude_one_word_limit=u.exclude_one_word_limit,
                allowed_boards=u.allowed_boards,
                min_adv_20d=u.min_adv_20d,
                exclude_recent_unlock_30d=u.exclude_recent_unlock_30d,
                exclude_recent_holder_reduce_30d=u.exclude_recent_holder_reduce_30d,
                exclude_recent_earnings_loss_30d=u.exclude_recent_earnings_loss_30d,
                exclude_non_standard_audit=u.exclude_non_standard_audit,
                exclude_face_value_delisting_risk=u.exclude_face_value_delisting_risk,
            )
            a = spec.alpha
            pre_cfg = PreprocessConfig(
                winsorize_mad=a.winsorize_mad is not None,
                mad_multiplier=a.winsorize_mad if a.winsorize_mad is not None else 3.0,
                neutralize_industry_size=a.neutralize_industry or a.neutralize_size,
                standardize=a.standardize != "none",
            )
            # Orient 'asc' factors with '-' so positive strategy alpha yields +IC.
            factor_pairs: list[tuple[str, str]] = (
                [
                    (
                        f.name,
                        f"-({f.expression})" if f.direction == "asc" else f.expression,
                    )
                    for f in spec.alpha.factors
                ]
                if spec.alpha.factors
                else [("composite_alpha", spec.alpha.composite_expression)]
            )
            for fname, expr in factor_pairs:
                ic_series: list[FactorDailyIcPoint] = []
                if self._factor_lab is not None and expr.strip():
                    try:
                        eval_out = self._factor_lab.evaluate(
                            FactorEvaluationRequest(
                                expression=expr,
                                clock=clock,
                                start_date=shift_date_clamped(as_of_date, -430),
                                end_date=as_of_date,
                                asset_class=u.asset_class,
                                instrument_ids=u.instrument_ids,
                                mask=mask_cfg,
                                preprocess=pre_cfg,
                                holding_period=1,
                            )
                        )
                        ic_series = [
                            FactorDailyIcPoint(
                                trade_date=date.fromisoformat(pt.trade_date),
                                rank_ic=float(pt.ic),
                            )
                            for pt in eval_out.diagnostics.ic_series
                            if pt.ic is not None and math.isfinite(pt.ic)
                        ]
                    except (AppQueryError, ValueError) as exc:
                        logger.debug(
                            "Factor IC unavailable",
                            event="portfolio_risk_factor_ic_unavailable",
                            strategy_id=spec.strategy_id,
                            factor_name=fname,
                            as_of_date=str(as_of_date),
                            error=str(exc),
                        )
                        ic_series = []
                factor_health.append(
                    compute_factor_ic_health(
                        strategy_id=spec.strategy_id,
                        factor_name=fname,
                        daily_ic=ic_series,
                        as_of_date=as_of_date,
                    )
                )
        return tuple(factor_health)


def _aggregate_external_flows_by_day(
    effective_events: tuple[AccountEvent, ...],
) -> tuple[
    dict[date, float],
    dict[date, Literal["start_of_day", "end_of_day", "intraday"] | None],
]:
    flow_by_day: dict[date, float] = {}
    positions_seen: dict[date, set[str | None]] = {}
    for ev in effective_events:
        eff_type = ev.replacement_event_type or ev.event_type
        day = date.fromisoformat(ev.trade_date)
        if eff_type in {
            AccountEventType.OPENING_CASH,
            AccountEventType.DEPOSIT,
            AccountEventType.WITHDRAWAL,
        }:
            flow_by_day[day] = flow_by_day.get(day, 0.0) + float(ev.net_cash)
            pos_val = ev.flow_position.value if ev.flow_position is not None else None
            positions_seen.setdefault(day, set()).add(pos_val)
        elif eff_type in {
            AccountEventType.OPENING_POSITION,
            AccountEventType.TRANSFER_IN,
        }:
            val = (
                float(ev.gross_amount)
                if ev.gross_amount > 0
                else float(ev.quantity * ev.price)
            )
            flow_by_day[day] = flow_by_day.get(day, 0.0) + val
            positions_seen.setdefault(day, set()).add(None)
        elif eff_type is AccountEventType.TRANSFER_OUT:
            val = (
                float(ev.gross_amount)
                if ev.gross_amount > 0
                else float(ev.quantity * ev.price)
            )
            flow_by_day[day] = flow_by_day.get(day, 0.0) - val
            positions_seen.setdefault(day, set()).add(None)

    pos_by_day: dict[
        date, Literal["start_of_day", "end_of_day", "intraday"] | None
    ] = {}
    for day, seen in positions_seen.items():
        if len(seen) == 1:
            only = next(iter(seen))
            if only in ("start_of_day", "end_of_day", "intraday"):
                pos_by_day[day] = only
            else:
                pos_by_day[day] = None
        else:
            pos_by_day[day] = None
    return flow_by_day, pos_by_day
