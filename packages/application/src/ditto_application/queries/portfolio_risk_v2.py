"""Read-only query service for `/api/v1/portfolio/risk/overview`."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date
from typing import Final, Protocol

from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import StateControlStore
from ditto_kernel.query_clock import QueryClock
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_risk.portfolio_risk import (
    PositionRiskInput,
    classify_market_cap_cny,
    compute_exposure_bars,
    compute_portfolio_concentration,
    compute_portfolio_tail_risk,
)
from ditto_strategy.spec_v3.store import StrategySpecV3StorePort

from ditto_application.exceptions import AppQueryError
from ditto_application.factor_engine.pipeline import (
    FactorEvaluationRequest,
    PreprocessConfig,
)
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_application.lake_market_lookup import (
    load_adjusted_close_series,
    load_close_prices_on,
    load_industry_map,
    load_market_cap_cny_map,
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
]

_LOGGER: Final = logging.getLogger(__name__)
_EPS: Final[float] = 1e-6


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
class PortfolioRiskOverviewView:
    """Live portfolio concentration, exposures, tail metrics & factor IC health."""

    account_id: str
    as_of_date: date
    total_equity: float
    cash_weight_pct: float
    position_count: int
    top1_weight_pct: float
    top3_weight_pct: float
    top5_weight_pct: float
    hhi: float
    max_drawdown_pct: float
    annualized_volatility_pct: float
    var_95_daily_pct: float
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
        """Compute concentration, industry/cap exposures, tail risk & IC health."""
        resolved_id = account_id
        if resolved_id is None:
            accounts = self._journal.list_accounts()
            resolved_id = accounts[0].account_id if accounts else ""

        total_equity = 0.0
        cash_weight_pct = 100.0
        risk_positions: list[PositionRiskInput] = []
        weights_by_iid: dict[int, float] = {}

        if resolved_id:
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
        adj_series = load_adjusted_close_series(
            self._lake_query,
            instrument_ids=sorted(weights_by_iid),
            start_date=shift_date_clamped(as_of_date, -120),
            end_date=as_of_date,
        )
        tail = compute_portfolio_tail_risk(
            weights_by_instrument=weights_by_iid,
            adjusted_closes_by_instrument=adj_series,
        )
        factor_health = self._compute_active_factor_health(as_of_date)
        return PortfolioRiskOverviewView(
            account_id=resolved_id,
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
