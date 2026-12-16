"""Read-only query service for `/api/v1/portfolio/risk/overview`."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal, Protocol

from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import StateControlStore
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    resolve_effective_events,
)
from ditto_risk.portfolio_risk import (
    AccountEquityPoint,
    PositionRiskInput,
    RealizedAccountDrawdownSummary,
    classify_market_cap_cny,
    compute_exposure_bars,
    compute_portfolio_concentration,
    compute_portfolio_tail_risk,
    compute_realized_account_max_drawdown,
)
from ditto_strategy.spec_v3.store import StrategySpecV3StorePort

from ditto_application.exceptions import AppQueryError
from ditto_application.factor_engine.pipeline import (
    FactorEvaluationRequest,
    PreprocessConfig,
)
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_application.lake_market_lookup import (
    latest_series_value_on_or_before,
    load_adjusted_close_series,
    load_close_prices_on,
    load_industry_map,
    load_market_cap_cny_map,
    load_raw_close_series,
)
from ditto_application.queries._lake_v2_helpers import shift_date_clamped
from ditto_application.review_cockpit_contracts import (
    AppFactorDailyIcPoint,
    AppFactorHealthLight,
    ReviewCockpitMathPort,
)

__all__ = [
    "ExposureBarItem",
    "FactorEvaluatorPort",
    "PortfolioRiskOverviewQueryService",
    "PortfolioRiskOverviewView",
    "RiskAccountState",
    "SimulatedHoldingsRiskView",
]

type RiskAccountState = Literal[
    "missing_account",
    "empty_positions",
    "insufficient_history",
    "ready",
]

_LOGGER: Final = logging.getLogger(__name__)
_EPS: Final[float] = 1e-6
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
    weight_pct: float
    position_count: int


@dataclass(frozen=True, slots=True)
class SimulatedHoldingsRiskView:
    """Explicitly labeled 120d current-holdings back-projected risk simulation."""

    label: str
    window_days: int
    sample_days: int
    max_drawdown_pct: float | None
    annualized_volatility_pct: float | None
    var_95_daily_pct: float | None


@dataclass(frozen=True, slots=True)
class PortfolioRiskOverviewView:
    """Live portfolio concentration, exposures, honest tail risk & factor IC health."""

    account_id: str
    account_state: RiskAccountState
    as_of_date: date
    total_equity: float
    cash_weight_pct: float | None
    position_count: int
    top1_weight_pct: float
    top3_weight_pct: float
    top5_weight_pct: float
    hhi: float
    max_drawdown_pct: float | None
    annualized_volatility_pct: float | None
    var_95_daily_pct: float | None
    realized_account_max_drawdown: float | None
    realized_account_observation_days: int
    current_holdings_simulated_120d_risk: SimulatedHoldingsRiskView
    industry_exposures: tuple[ExposureBarItem, ...]
    market_cap_exposures: tuple[ExposureBarItem, ...]
    factor_health: tuple[AppFactorHealthLight, ...]


class PortfolioRiskOverviewQueryService:
    """Read-only service for `/api/v1/portfolio/risk/overview`."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        control_store: StateControlStore,
        strategy_store: StrategySpecV3StorePort,
        math_port: ReviewCockpitMathPort,
        factor_lab: FactorEvaluatorPort | None = None,
    ) -> None:
        self._journal = journal
        self._lake_query = lake_query
        self._control_store = control_store
        self._strategy_store = strategy_store
        self._math = math_port
        self._factor_lab = factor_lab
        self._rebuilder = AccountLedgerRebuilder()

    def get_overview(
        self,
        *,
        account_id: str | None,
        as_of_date: date,
    ) -> PortfolioRiskOverviewView:
        """Compute concentration, exposures, honest tail risk & IC health."""
        resolved_id = account_id
        if resolved_id is None:
            accounts = self._journal.list_accounts()
            resolved_id = accounts[0].account_id if accounts else ""

        factor_health = self._compute_active_factor_health(as_of_date)

        if not resolved_id:
            return PortfolioRiskOverviewView(
                account_id="",
                account_state="missing_account",
                as_of_date=as_of_date,
                total_equity=0.0,
                cash_weight_pct=None,
                position_count=0,
                top1_weight_pct=0.0,
                top3_weight_pct=0.0,
                top5_weight_pct=0.0,
                hhi=0.0,
                max_drawdown_pct=None,
                annualized_volatility_pct=None,
                var_95_daily_pct=None,
                realized_account_max_drawdown=None,
                realized_account_observation_days=0,
                current_holdings_simulated_120d_risk=SimulatedHoldingsRiskView(
                    label=_SIMULATED_RISK_LABEL,
                    window_days=_SIMULATED_WINDOW_DAYS,
                    sample_days=0,
                    max_drawdown_pct=None,
                    annualized_volatility_pct=None,
                    var_95_daily_pct=None,
                ),
                industry_exposures=(),
                market_cap_exposures=(),
                factor_health=factor_health,
            )

        account = self._journal.get_account(resolved_id)
        if account is None:
            raise AppQueryError(
                f"account not found: {resolved_id}",
                code="ACCOUNT_NOT_FOUND",
            )
        events = tuple(self._journal.list_events(resolved_id))
        val_prices = load_close_prices_on(self._lake_query, as_of_date)
        snap = self._rebuilder.rebuild(
            account=account,
            events=events,
            as_of=as_of_date.isoformat(),
            valuation_prices=val_prices,
        )
        total_equity = float(snap.total_value)
        cash_weight_pct: float | None = None
        risk_positions: list[PositionRiskInput] = []
        weights_by_iid: dict[int, float] = {}

        ind_map = load_industry_map(self._lake_query, as_of_date)
        mv_map = load_market_cap_cny_map(self._lake_query, as_of_date)
        if total_equity > _EPS:
            cash_weight_pct = round(
                (float(snap.cash.available) / total_equity) * 100.0, 2
            )
            for p in snap.positions:
                iid = int(p.instrument_id)
                mv = float(p.market_value)
                cap_cny = mv_map.get(iid)
                cap_bucket = (
                    classify_market_cap_cny(cap_cny)
                    if cap_cny is not None
                    else "未分类市值"
                )
                risk_positions.append(
                    PositionRiskInput(
                        instrument_id=iid,
                        market_value=mv,
                        industry=ind_map.get(iid, "Unclassified"),
                        market_cap_bucket=cap_bucket,
                    )
                )
                weights_by_iid[iid] = mv / total_equity

        concentration = compute_portfolio_concentration(
            risk_positions, total_equity=total_equity
        )
        ind_bars, cap_bars = compute_exposure_bars(
            risk_positions, total_equity=total_equity
        )
        realized_dd = self._compute_realized_account_drawdown(
            account=account,
            events=events,
            as_of_date=as_of_date,
        )
        adj_series = (
            load_adjusted_close_series(
                self._lake_query,
                instrument_ids=sorted(weights_by_iid),
                start_date=shift_date_clamped(as_of_date, -_SIMULATED_WINDOW_DAYS),
                end_date=as_of_date,
            )
            if weights_by_iid
            else {}
        )
        tail = compute_portfolio_tail_risk(
            weights_by_instrument=weights_by_iid,
            adjusted_closes_by_instrument=adj_series,
            window_days=_SIMULATED_WINDOW_DAYS,
        )

        account_state: RiskAccountState
        if not weights_by_iid:
            account_state = "empty_positions"
        elif tail.max_drawdown_pct is None:
            account_state = "insufficient_history"
        else:
            account_state = "ready"

        simulated_risk = SimulatedHoldingsRiskView(
            label=_SIMULATED_RISK_LABEL,
            window_days=tail.window_days,
            sample_days=tail.sample_days,
            max_drawdown_pct=tail.max_drawdown_pct,
            annualized_volatility_pct=tail.annualized_volatility_pct,
            var_95_daily_pct=tail.var_95_daily_pct,
        )
        return PortfolioRiskOverviewView(
            account_id=resolved_id,
            account_state=account_state,
            as_of_date=as_of_date,
            total_equity=round(total_equity, 2),
            cash_weight_pct=cash_weight_pct,
            position_count=concentration.position_count,
            top1_weight_pct=concentration.top1_weight_pct,
            top3_weight_pct=concentration.top3_weight_pct,
            top5_weight_pct=concentration.top5_weight_pct,
            hhi=concentration.hhi,
            max_drawdown_pct=tail.max_drawdown_pct,
            annualized_volatility_pct=tail.annualized_volatility_pct,
            var_95_daily_pct=tail.var_95_daily_pct,
            realized_account_max_drawdown=realized_dd.max_drawdown_pct,
            realized_account_observation_days=realized_dd.observation_days,
            current_holdings_simulated_120d_risk=simulated_risk,
            industry_exposures=tuple(
                ExposureBarItem(
                    label=b.label,
                    market_value=b.market_value,
                    weight_pct=b.weight_pct,
                    position_count=b.position_count,
                )
                for b in ind_bars
            ),
            market_cap_exposures=tuple(
                ExposureBarItem(
                    label=b.label,
                    market_value=b.market_value,
                    weight_pct=b.weight_pct,
                    position_count=b.position_count,
                )
                for b in cap_bars
            ),
            factor_health=factor_health,
        )

    def _compute_realized_account_drawdown(
        self,
        *,
        account: AccountDefinition,
        events: tuple[AccountEvent, ...],
        as_of_date: date,
    ) -> RealizedAccountDrawdownSummary:
        cutoff = as_of_date.isoformat()
        visible = tuple(e for e in events if e.trade_date <= cutoff)
        effective = resolve_effective_events(visible)
        if not effective:
            return RealizedAccountDrawdownSummary(
                max_drawdown_pct=None,
                peak_date=None,
                trough_date=None,
                observation_days=0,
            )
        event_dates = [date.fromisoformat(e.trade_date) for e in effective]
        inception = min(event_dates)
        cal_days = self._control_store.list_trading_days(inception, as_of_date)
        val_dates = sorted(
            d for d in ({*cal_days, *event_dates}) if inception <= d <= as_of_date
        )
        if not val_dates:
            return RealizedAccountDrawdownSummary(
                max_drawdown_pct=None,
                peak_date=None,
                trough_date=None,
                observation_days=0,
            )

        held_iids = sorted(
            {int(e.instrument_id) for e in effective if e.instrument_id is not None}
        )
        raw_closes = (
            load_raw_close_series(
                self._lake_query,
                instrument_ids=held_iids,
                start_date=shift_date_clamped(inception, -10),
                end_date=as_of_date,
            )
            if held_iids
            else {}
        )
        flow_by_day, pos_by_day = _aggregate_external_flows_by_day(effective)
        points: list[AccountEquityPoint] = []
        for day in val_dates:
            day_prices: dict[InstrumentId, Decimal] = {}
            for iid in held_iids:
                px = latest_series_value_on_or_before(raw_closes.get(iid, ()), day)
                if px is not None:
                    day_prices[InstrumentId(iid)] = px
            snap_d = self._rebuilder.rebuild(
                account=account,
                events=visible,
                as_of=day.isoformat(),
                valuation_prices=day_prices,
            )
            points.append(
                AccountEquityPoint(
                    trade_date=day,
                    total_equity=float(snap_d.total_value),
                    net_external_flow=flow_by_day.get(day, 0.0),
                    flow_position=pos_by_day.get(day),
                )
            )
        return compute_realized_account_max_drawdown(points)

    def _compute_active_factor_health(
        self, as_of_date: date
    ) -> tuple[AppFactorHealthLight, ...]:
        factor_health: list[AppFactorHealthLight] = []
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
                ic_series: list[AppFactorDailyIcPoint] = []
                if self._factor_lab is not None and expr.strip():
                    try:
                        eval_out = self._factor_lab.evaluate(
                            FactorEvaluationRequest(
                                expression=expr,
                                clock=QueryClock.post_close(as_of_date),
                                start_date=shift_date_clamped(as_of_date, -380),
                                end_date=as_of_date,
                                asset_class=u.asset_class,
                                instrument_ids=u.instrument_ids,
                                mask=mask_cfg,
                                preprocess=pre_cfg,
                                holding_period=1,
                            )
                        )
                        ic_series = [
                            AppFactorDailyIcPoint(
                                trade_date=date.fromisoformat(pt.trade_date),
                                rank_ic=float(pt.ic),
                            )
                            for pt in eval_out.diagnostics.ic_series
                            if pt.ic is not None and math.isfinite(pt.ic)
                        ]
                    except (AppQueryError, ValueError) as exc:
                        _LOGGER.debug(
                            "Factor IC unavailable for %s/%s on %s: %s",
                            spec.strategy_id,
                            fname,
                            as_of_date,
                            exc,
                        )
                        ic_series = []
                factor_health.append(
                    self._math.compute_factor_health(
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
