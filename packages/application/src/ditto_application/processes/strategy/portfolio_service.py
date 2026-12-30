"""Application orchestration for N4B multi-strategy StrategyPortfolio & netting."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

import polars as pl
from ditto_backtest.joint_portfolio_netting import (
    JointCashBacktestConfig,
    JointCashBacktestResult,
    JointMarketData,
    simulate_joint_cash_multi_strategy,
)
from ditto_backtest.multi_asset import (
    FuturesBarPoint,
    FuturesHedgeConfig,
    FuturesHedgeProduct,
    Gc001RepoConfig,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market_lookup import load_industry_map
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort
from ditto_portfolio.strategy_portfolio_netting import (
    compute_portfolio_analytics,
    compute_strategy_member_weights,
)
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.portfolio_store import (
    PortfolioWeightingMode,
    RebalanceSyncMode,
    StrategyPortfolio,
    StrategyPortfolioError,
    StrategyPortfolioMember,
    StrategyPortfolioStatus,
    StrategyPortfolioStorePort,
)
from ditto_strategy.specs.store import (
    EodSignalPackage,
    EodSignalStorePort,
    StrategySpecStorePort,
)

from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.execution.portfolio_netting import (
    NettedPortfolioPackageRequest,
    build_netted_portfolio_package,
    carry_forward_signal_package,
    is_strategy_rebalance_due,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    confirmed_next_session,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)
from ditto_application.processes.strategy._joint_backtest_loader import (
    SleeveTargetLoadRequest,
    build_futures_bar_point,
    collect_or_generate_sleeve_targets,
    load_active_corporate_actions,
    load_causal_warmup_returns,
    load_exchange_repo_rates,
    load_unadjusted_bars_and_microstructures,
    resolve_futures_hedge_config,
)
from ditto_application.processes.strategy.service import (
    StrategyService,
)

__all__ = [
    "CreateStrategyPortfolioInput",
    "JointCashSimulationInput",
    "MemberSymbolContributionView",
    "NettedSignalItemView",
    "NettedSymbolDetailView",
    "PortfolioMemberInput",
    "PortfolioMemberView",
    "RollingCorrelationView",
    "StrategyPortfolioAnalyticsView",
    "StrategyPortfolioDeps",
    "StrategyPortfolioNettedSignalsView",
    "StrategyPortfolioService",
    "StrategyPortfolioView",
    "UpdateStrategyPortfolioInput",
]


@dataclass(frozen=True, slots=True)
class PortfolioMemberInput:
    """Member strategy payload for creating or updating a StrategyPortfolio."""

    strategy_id: str
    fixed_weight: float | None = None
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class CreateStrategyPortfolioInput:
    """Command payload for creating a multi-strategy StrategyPortfolio."""

    name: str
    weighting_mode: PortfolioWeightingMode
    members: tuple[PortfolioMemberInput, ...]
    rebalance_sync_mode: RebalanceSyncMode = "unified"
    portfolio_id: str | None = None


@dataclass(frozen=True, slots=True)
class UpdateStrategyPortfolioInput:
    """Command payload for updating an existing StrategyPortfolio."""

    name: str
    weighting_mode: PortfolioWeightingMode
    members: tuple[PortfolioMemberInput, ...]
    rebalance_sync_mode: RebalanceSyncMode = "unified"
    status: StrategyPortfolioStatus = "active"


@dataclass(frozen=True, slots=True)
class PortfolioMemberView:
    """Application-plane read model for a StrategyPortfolio member."""

    strategy_id: str
    strategy_name: str
    strategy_state: str
    fixed_weight: float | None
    enabled: bool


@dataclass(frozen=True, slots=True)
class StrategyPortfolioView:
    """Application-plane read model for a persisted StrategyPortfolio."""

    portfolio_id: str
    name: str
    weighting_mode: PortfolioWeightingMode
    rebalance_sync_mode: RebalanceSyncMode
    status: StrategyPortfolioStatus
    members: tuple[PortfolioMemberView, ...]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class RollingCorrelationView:
    """One strictly causal rolling pairwise correlation observation."""

    trade_date: str
    strategy_a: str
    strategy_b: str
    correlation: float


@dataclass(frozen=True, slots=True)
class StrategyPortfolioAnalyticsView:
    """Member weights, N x N correlation matrix & synthetic combined performance."""

    portfolio_id: str
    weighting_mode: PortfolioWeightingMode
    as_of_date: date
    lookback_days: int
    rolling_window: int
    strategy_ids: tuple[str, ...]
    member_weights: dict[str, float]
    correlation_matrix: tuple[tuple[float, ...], ...]
    rolling_correlations: tuple[RollingCorrelationView, ...]
    total_return: float
    annual_return: float
    annual_volatility: float
    sharpe: float
    max_drawdown: float
    calmar: float
    diversification_ratio: float
    nav_series: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class MemberSymbolContributionView:
    """Per-strategy contribution to a symbol's cross-strategy netted delta."""

    strategy_id: str
    strategy_weight: float
    strategy_current_weight: float
    strategy_target_weight: float
    weighted_current_weight: float
    weighted_target_weight: float
    weighted_delta_weight: float


@dataclass(frozen=True, slots=True)
class NettedSymbolDetailView:
    """Per-symbol cross-strategy netting breakdown and offset savings."""

    instrument_id: int
    ticker: str
    name: str
    current_net_weight: float
    target_net_weight: float
    net_delta_weight: float
    gross_buy_weight: float
    gross_sell_weight: float
    offset_weight: float
    gross_turnover_weight: float
    net_turnover_weight: float
    saved_turnover_weight: float
    saved_notional_cny: float
    contributions: tuple[MemberSymbolContributionView, ...]


@dataclass(frozen=True, slots=True)
class NettedSignalItemView:
    """Unified netted signal item emitted for a StrategyPortfolio."""

    signal_id: str
    instrument_id: int
    ticker: str
    name: str
    direction: Literal["buy", "sell", "hold"]
    target_weight: float
    score: float
    rank: int
    reference_price: float
    is_one_word_limit: bool
    is_suspended: bool
    has_recent_unlock_30d: bool
    industry: str


@dataclass(frozen=True, slots=True)
class StrategyPortfolioNettedSignalsView:
    """Full netted signal package and turnover offset report for one signal_date."""

    portfolio_id: str
    portfolio_name: str
    package_id: str
    signal_date: date
    intended_trade_date: date
    weighting_mode: PortfolioWeightingMode
    total_capital_cny: float
    member_weights: dict[str, float]
    gross_turnover: float
    net_turnover: float
    saved_turnover: float
    netting_saved_cny: float
    netting_efficiency_ratio: float
    items: tuple[NettedSignalItemView, ...]
    symbol_details: tuple[NettedSymbolDetailView, ...]
    netting_saved_cost_cny: float = 0.0


@dataclass(frozen=True, slots=True)
class JointCashSimulationInput:
    """Parameters for true joint-cash multi-strategy Track 2 netting simulation."""

    start_date: date
    end_date: date
    as_of_date: date | None = None
    initial_cash_cny: float = 1_000_000.0
    commission_rate: float = 0.00025
    slippage_bps: float = 5.0
    enable_gc001: bool = False
    gc001_default_annual_rate: float = 0.018
    hedge_product: FuturesHedgeProduct | None = None
    target_beta: float = 0.0
    futures_margin_ratio: float | None = None


@dataclass(frozen=True, slots=True)
class StrategyPortfolioDeps:
    """Persisted store and service dependencies for StrategyPortfolioService."""

    portfolio_store: StrategyPortfolioStorePort
    strategy_store: StrategySpecStorePort
    signal_store: EodSignalStorePort
    reference_store: ReferenceReaderPort
    lake_query: LakeQueryService
    strategy_service: StrategyService
    wave2_automation: Wave2EodSignalAutomation


class StrategyPortfolioService:
    """Orchestrates CRUD, PIT-safe analytics & cross-strategy netting."""

    def __init__(
        self,
        deps: StrategyPortfolioDeps,
        *,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._portfolio_store = deps.portfolio_store
        self._strategy_store = deps.strategy_store
        self._signal_store = deps.signal_store
        self._reference_store = deps.reference_store
        self._lake_query = deps.lake_query
        self._strategy_v3 = deps.strategy_service
        self._wave2 = deps.wave2_automation
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)

    def list_portfolios(
        self, *, status: StrategyPortfolioStatus | None = None
    ) -> tuple[StrategyPortfolioView, ...]:
        """List all persisted StrategyPortfolios enriched with strategy metadata."""
        return tuple(
            self._to_view(p) for p in self._portfolio_store.list_all(status=status)
        )

    def get_portfolio(self, portfolio_id: str) -> StrategyPortfolioView:
        """Load one StrategyPortfolio by id or raise AppNotFoundError."""
        portfolio = self._require_portfolio(portfolio_id)
        return self._to_view(portfolio)

    def create_portfolio(
        self, cmd: CreateStrategyPortfolioInput
    ) -> StrategyPortfolioView:
        """Create a validated 2-5 Active-strategy portfolio."""
        portfolio_id = (
            cmd.portfolio_id.strip()
            if cmd.portfolio_id and cmd.portfolio_id.strip()
            else f"sp-{uuid.uuid4().hex[:10]}"
        )
        if self._portfolio_store.get(portfolio_id) is not None:
            raise AppConflictError(
                f"strategy portfolio already exists: {portfolio_id}",
                details={"code": "STRATEGY_PORTFOLIO_EXISTS"},
            )
        members = self._validate_members(cmd.members, require_active=True)
        now = self._clock_fn()
        try:
            portfolio = StrategyPortfolio(
                portfolio_id=portfolio_id,
                name=cmd.name.strip(),
                weighting_mode=cmd.weighting_mode,
                rebalance_sync_mode=cmd.rebalance_sync_mode,
                status="active",
                members=members,
                created_at=now,
                updated_at=now,
            )
            saved = self._portfolio_store.create(portfolio)
        except StrategyPortfolioError as exc:
            raise AppValidationError(str(exc)) from exc
        return self._to_view(saved)

    def update_portfolio(
        self,
        portfolio_id: str,
        cmd: UpdateStrategyPortfolioInput,
    ) -> StrategyPortfolioView:
        """Update portfolio name, weighting mode, sync mode, status & members."""
        existing = self._require_portfolio(portfolio_id)
        require_active = cmd.status == "active"
        members = self._validate_members(cmd.members, require_active=require_active)
        now = self._clock_fn()
        try:
            updated = StrategyPortfolio(
                portfolio_id=existing.portfolio_id,
                name=cmd.name.strip(),
                weighting_mode=cmd.weighting_mode,
                rebalance_sync_mode=cmd.rebalance_sync_mode,
                status=cmd.status,
                members=members,
                created_at=existing.created_at,
                updated_at=now,
            )
            saved = self._portfolio_store.update(updated)
        except StrategyPortfolioError as exc:
            raise AppValidationError(str(exc)) from exc
        return self._to_view(saved)

    def delete_portfolio(self, portfolio_id: str) -> bool:
        """Delete a portfolio and its members; raise AppNotFoundError if absent."""
        deleted = self._portfolio_store.delete(portfolio_id)
        if not deleted:
            raise AppNotFoundError(f"strategy portfolio not found: {portfolio_id}")
        return True

    def get_analytics(
        self,
        portfolio_id: str,
        *,
        as_of_date: date | None = None,
        lookback_days: int = 60,
        rolling_window: int = 20,
    ) -> StrategyPortfolioAnalyticsView:
        """Compute PIT-safe member weights, correlation matrix & combined NAV."""
        portfolio = self._require_portfolio(portfolio_id)
        effective_as_of = self._resolve_as_of_date(portfolio, as_of_date)
        start_d = effective_as_of - timedelta(
            days=max(30, int(lookback_days * 1.8) + 20)
        )
        enabled = portfolio.enabled_members
        strategy_ids = tuple(m.strategy_id for m in enabled)
        fixed_map = {
            m.strategy_id: float(m.fixed_weight)
            for m in enabled
            if m.fixed_weight is not None
        }

        per_strategy_returns: dict[str, dict[str, float]] = {}
        for sid in strategy_ids:
            try:
                active_spec = self._get_active_spec(sid)
                out = self._strategy_v3.run_fast_screen(
                    sid,
                    start_date=start_d,
                    end_date=effective_as_of,
                    as_of_date=effective_as_of,
                    record_trial=False,
                    version=active_spec.version if active_spec is not None else None,
                )
                per_strategy_returns[sid] = {
                    d: float(r)
                    for d, r in zip(
                        out.result.dates, out.result.daily_returns, strict=True
                    )
                }
            except (AppCommandError, AppNotFoundError, AppValidationError):
                per_strategy_returns[sid] = {}

        common_dates: list[str] = []
        if per_strategy_returns and all(per_strategy_returns.values()):
            date_sets = [set(m.keys()) for m in per_strategy_returns.values()]
            common_dates = sorted(set.intersection(*date_sets))[-lookback_days:]

        aligned_series = {
            sid: [per_strategy_returns[sid][d] for d in common_dates]
            for sid in strategy_ids
        }
        analytics = compute_portfolio_analytics(
            strategy_ids=strategy_ids,
            weighting_mode=portfolio.weighting_mode,
            aligned_dates=common_dates,
            return_series=aligned_series,
            fixed_weights=fixed_map if fixed_map else None,
            rolling_window=rolling_window,
        )
        return StrategyPortfolioAnalyticsView(
            portfolio_id=portfolio.portfolio_id,
            weighting_mode=portfolio.weighting_mode,
            as_of_date=effective_as_of,
            lookback_days=lookback_days,
            rolling_window=rolling_window,
            strategy_ids=analytics.strategy_ids,
            member_weights=analytics.member_weights,
            correlation_matrix=analytics.correlation_matrix,
            rolling_correlations=tuple(
                RollingCorrelationView(
                    trade_date=pt.trade_date,
                    strategy_a=pt.strategy_a,
                    strategy_b=pt.strategy_b,
                    correlation=pt.correlation,
                )
                for pt in analytics.rolling_correlations
            ),
            total_return=analytics.combined.total_return,
            annual_return=analytics.combined.annual_return,
            annual_volatility=analytics.combined.annual_volatility,
            sharpe=analytics.combined.sharpe,
            max_drawdown=analytics.combined.max_drawdown,
            calmar=analytics.combined.calmar,
            diversification_ratio=analytics.combined.diversification_ratio,
            nav_series=analytics.combined.nav_series,
        )

    def generate_netted_signals(
        self,
        portfolio_id: str,
        *,
        signal_date: date | None = None,
        total_capital_cny: float = 1_000_000.0,
        persist: bool = True,
    ) -> StrategyPortfolioNettedSignalsView:
        """Generate unified cross-strategy netted signal package & turnover savings."""
        portfolio = self._require_portfolio(portfolio_id)
        effective_date = self._resolve_as_of_date(
            portfolio, signal_date, require_ready=True
        )
        intended_date = confirmed_next_session(self._reference_store, effective_date)
        if intended_date is None:
            raise AppValidationError(f"无法确认 {effective_date} 信号日及下一交易日。")
        enabled = portfolio.enabled_members
        strategy_ids = tuple(m.strategy_id for m in enabled)

        if portfolio.weighting_mode == "fixed":
            fixed_map = {
                m.strategy_id: float(m.fixed_weight)
                for m in enabled
                if m.fixed_weight is not None
            }
            member_weights = compute_strategy_member_weights(
                strategy_ids,
                weighting_mode="fixed",
                fixed_weights=fixed_map,
            )
        else:
            analytics = self.get_analytics(
                portfolio_id,
                as_of_date=effective_date,
                lookback_days=60,
            )
            member_weights = analytics.member_weights

        member_packages: dict[str, EodSignalPackage] = {}
        generated: list[EodSignalPackage] = []
        prior_packages: dict[str, EodSignalPackage | None] = {}
        now = self._clock_fn()
        for sid in strategy_ids:
            prior_p = self._signal_store.latest_for_strategy(
                sid, on_or_before=effective_date - timedelta(days=1)
            )
            prior_packages[sid] = prior_p
            spec = self._get_active_spec(sid) or self._strategy_store.get(sid)
            existing = self._signal_store.list_by_date(effective_date, strategy_id=sid)
            if (
                portfolio.rebalance_sync_mode == "independent"
                and prior_p is not None
                and spec is not None
                and not is_strategy_rebalance_due(
                    spec.allocation.rebalance_freq,
                    signal_date=effective_date,
                    prior_signal_date=prior_p.signal_date,
                )
            ):
                member_packages[sid] = carry_forward_signal_package(
                    prior_p,
                    current=existing[0] if existing else None,
                    signal_date=effective_date,
                    intended_trade_date=intended_date,
                    now=now,
                )
                continue
            if existing:
                member_packages[sid] = existing[0]
            else:
                if spec is None:
                    raise AppNotFoundError(f"member strategy not found: {sid}")
                member_packages[sid] = self._wave2.preview_signal_package(
                    spec, signal_date=effective_date
                )
                generated.append(member_packages[sid])

        inst_meta = {
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        ind_map = load_industry_map(
            self._lake_query, QueryClock.post_close(effective_date)
        )
        pkg, netting = build_netted_portfolio_package(
            NettedPortfolioPackageRequest(
                portfolio=portfolio,
                member_weights=member_weights,
                member_packages=member_packages,
                prior_packages=prior_packages,
                signal_date=effective_date,
                intended_trade_date=intended_date,
                now=self._clock_fn(),
                inst_meta=inst_meta,
                industry_map=ind_map,
                total_capital_cny=total_capital_cny,
            ),
            panel_builder=self._wave2.panel_builder,
        )
        if persist:
            for member_pkg in generated:
                self._signal_store.save_package(member_pkg)
            pkg = self._signal_store.save_package(pkg)

        item_by_iid = {item.instrument_id: item for item in pkg.items}
        symbol_details = tuple(
            NettedSymbolDetailView(
                instrument_id=d.instrument_id,
                ticker=(
                    item_by_iid[d.instrument_id].ticker
                    if d.instrument_id in item_by_iid
                    else (
                        inst_meta[d.instrument_id].vendor_code
                        if d.instrument_id in inst_meta
                        else f"{d.instrument_id:06d}"
                    )
                ),
                name=(
                    item_by_iid[d.instrument_id].name
                    if d.instrument_id in item_by_iid
                    else (
                        inst_meta[d.instrument_id].name
                        if d.instrument_id in inst_meta
                        else f"Instrument-{d.instrument_id}"
                    )
                ),
                current_net_weight=d.current_net_weight,
                target_net_weight=d.target_net_weight,
                net_delta_weight=d.net_delta_weight,
                gross_buy_weight=d.gross_buy_weight,
                gross_sell_weight=d.gross_sell_weight,
                offset_weight=d.offset_weight,
                gross_turnover_weight=d.gross_turnover_weight,
                net_turnover_weight=d.net_turnover_weight,
                saved_turnover_weight=d.saved_turnover_weight,
                saved_notional_cny=d.saved_notional_cny,
                contributions=tuple(
                    MemberSymbolContributionView(
                        strategy_id=c.strategy_id,
                        strategy_weight=c.strategy_weight,
                        strategy_current_weight=c.strategy_current_weight,
                        strategy_target_weight=c.strategy_target_weight,
                        weighted_current_weight=c.weighted_current_weight,
                        weighted_target_weight=c.weighted_target_weight,
                        weighted_delta_weight=c.weighted_delta_weight,
                    )
                    for c in d.contributions
                ),
            )
            for d in netting.symbol_details
        )
        items = tuple(
            NettedSignalItemView(
                signal_id=i.signal_id,
                instrument_id=i.instrument_id,
                ticker=i.ticker,
                name=i.name,
                direction=i.direction,
                target_weight=i.target_weight,
                score=i.score,
                rank=i.rank,
                reference_price=i.reference_price,
                is_one_word_limit=i.is_one_word_limit,
                is_suspended=i.is_suspended,
                has_recent_unlock_30d=i.has_recent_unlock_30d,
                industry=i.industry,
            )
            for i in pkg.items
        )
        return StrategyPortfolioNettedSignalsView(
            portfolio_id=portfolio.portfolio_id,
            portfolio_name=portfolio.name,
            package_id=pkg.package_id,
            signal_date=pkg.signal_date,
            intended_trade_date=pkg.intended_trade_date,
            weighting_mode=portfolio.weighting_mode,
            total_capital_cny=netting.total_capital_cny,
            member_weights=netting.member_weights,
            gross_turnover=netting.gross_turnover,
            net_turnover=netting.net_turnover,
            saved_turnover=netting.saved_turnover,
            netting_saved_cny=netting.netting_saved_cny,
            netting_saved_cost_cny=netting.netting_saved_cost_cny,
            netting_efficiency_ratio=netting.netting_efficiency_ratio,
            items=items,
            symbol_details=symbol_details,
        )

    def _require_portfolio(self, portfolio_id: str) -> StrategyPortfolio:
        portfolio = self._portfolio_store.get(portfolio_id)
        if portfolio is None:
            raise AppNotFoundError(f"strategy portfolio not found: {portfolio_id}")
        return portfolio

    def _get_active_spec(self, strategy_id: str) -> StrategySpec | None:
        return self._strategy_store.get_active(strategy_id)

    def _validate_members(
        self,
        members_in: tuple[PortfolioMemberInput, ...],
        *,
        require_active: bool,
    ) -> tuple[StrategyPortfolioMember, ...]:
        out: list[StrategyPortfolioMember] = []
        for item in members_in:
            sid = item.strategy_id.strip()
            latest = self._strategy_store.get(sid)
            if latest is None:
                raise AppNotFoundError(f"member strategy not found: {sid}")
            if require_active and item.enabled:
                active = self._get_active_spec(sid)
                if active is None:
                    raise AppConflictError(
                        f"member strategy must be active: {sid} "
                        f"(current state={latest.state})",
                        details={"code": "STRATEGY_NOT_ACTIVE", "strategy_id": sid},
                    )
            try:
                out.append(
                    StrategyPortfolioMember(
                        strategy_id=sid,
                        fixed_weight=item.fixed_weight,
                        enabled=item.enabled,
                    )
                )
            except StrategyPortfolioError as exc:
                raise AppValidationError(str(exc)) from exc
        return tuple(out)

    def _resolve_as_of_date(
        self,
        portfolio: StrategyPortfolio,
        explicit: date | None,
        *,
        require_ready: bool = False,
    ) -> date:
        if explicit is not None:
            return explicit
        specs: list[StrategySpec] = []
        for member in portfolio.enabled_members:
            sid = member.strategy_id
            spec = self._get_active_spec(sid) or self._strategy_store.get(sid)
            if spec is None:
                raise AppNotFoundError(f"member strategy not found: {sid}")
            specs.append(spec)
        latest = self._wave2.readiness_gate.latest_common_bar_date(
            specs, require_ready=require_ready
        )
        if latest is None:
            raise AppValidationError("组合成员的最新行情尚未就绪。请核对数据。")
        return latest

    def _resolve_futures_product_lookup(
        self, frame: pl.DataFrame
    ) -> tuple[dict[int, str], dict[int, str]]:
        if "instrument_id" not in frame.columns:
            return {}, {}
        iids = [
            int(iid)
            for iid in frame.get_column("instrument_id").drop_nulls().unique().to_list()
        ]
        if not iids:
            return {}, {}
        ref = self._reference_store
        products = (
            ref.list_futures_products() if hasattr(ref, "list_futures_products") else {}
        )
        iid_to_prod = {
            p.instrument_id: p.product_code.upper() for p in products.values()
        }
        ticker_map = (
            ref.get_tickers_by_ids(iids) if hasattr(ref, "get_tickers_by_ids") else {}
        )
        prod_by_iid: dict[int, str] = {}
        for iid in iids:
            if iid in iid_to_prod:
                prod_by_iid[iid] = iid_to_prod[iid]
            elif iid in ticker_map:
                prod_by_iid[iid] = ticker_map[iid].upper().split(".", 1)[0]
        return prod_by_iid, ticker_map

    def _load_futures_hedge_bars(
        self,
        *,
        product: FuturesHedgeProduct,
        product_instrument_id: int | None,
        clock: QueryClock,
        start_date: date,
        end_date: date,
    ) -> dict[str, FuturesBarPoint]:
        frame = self._lake_query.query(
            "fut_index_basis_daily",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=(
                [product_instrument_id] if product_instrument_id is not None else None
            ),
        )
        if not isinstance(frame, pl.DataFrame) or frame.is_empty():
            return {}
        prod_by_iid, ticker_map = (
            ({}, {})
            if "product" in frame.columns
            else self._resolve_futures_product_lookup(frame)
        )
        out: dict[str, FuturesBarPoint] = {}
        for row in frame.iter_rows(named=True):
            iid_raw = row.get("instrument_id")
            iid = int(iid_raw) if isinstance(iid_raw, int) else None
            if product_instrument_id is not None and iid is not None:
                if iid != product_instrument_id:
                    continue
            else:
                row_prod = str(
                    row.get("product")
                    or (prod_by_iid.get(iid, "") if iid is not None else "")
                ).upper()
                if row_prod != product:
                    continue
            td = row.get("trade_date")
            if td is None:
                continue
            iso = td.isoformat() if isinstance(td, date) else str(td)[:10]
            contract_code = str(
                row.get("dominant_contract")
                or row.get("ticker")
                or (ticker_map.get(iid, "") if iid is not None else "")
                or product
            )
            pt = build_futures_bar_point(row, iso=iso, contract_code=contract_code)
            if pt is not None:
                out[iso] = pt
        return out

    def simulate_joint_cash_backtest(
        self,
        portfolio_id: str,
        req: JointCashSimulationInput,
    ) -> JointCashBacktestResult:
        """Run true single-pool joint-cash multi-strategy Track 2 netting simulation."""
        portfolio = self._require_portfolio(portfolio_id)
        effective_as_of = req.as_of_date or req.end_date
        cutoff = min(req.end_date, effective_as_of)
        if cutoff < req.start_date:
            raise AppValidationError("end_date/as_of_date cannot precede start_date")
        clock = QueryClock.post_close(effective_as_of)

        enabled = portfolio.enabled_members
        strategy_ids = tuple(m.strategy_id for m in enabled)
        fixed_map = {
            m.strategy_id: float(m.fixed_weight)
            for m in enabled
            if m.fixed_weight is not None
        }
        member_return_history = (
            load_causal_warmup_returns(
                strategy_ids=strategy_ids,
                start_date=req.start_date,
                lookback_days=60,
                strategy_store=self._strategy_store,
                strategy_service=self._strategy_v3,
            )
            if portfolio.weighting_mode != "fixed"
            else {}
        )
        warmup_sets = [
            set(member_return_history.get(sid, {}).keys()) for sid in strategy_ids
        ]
        common_warmup = (
            sorted(set.intersection(*warmup_sets))[-60:]
            if warmup_sets and all(warmup_sets)
            else []
        )
        warmup_series = (
            {
                sid: [member_return_history[sid][d] for d in common_warmup]
                for sid in strategy_ids
            }
            if common_warmup
            else {}
        )
        member_weights = compute_strategy_member_weights(
            strategy_ids=strategy_ids,
            weighting_mode=portfolio.weighting_mode,
            fixed_weights=fixed_map if fixed_map else None,
            return_series=warmup_series if warmup_series else None,
        )

        loaded_targets = collect_or_generate_sleeve_targets(
            SleeveTargetLoadRequest(
                strategy_ids=strategy_ids,
                rebalance_sync_mode=portfolio.rebalance_sync_mode,
                start_date=req.start_date,
                cutoff=cutoff,
                effective_as_of=effective_as_of,
                signal_store=self._signal_store,
                strategy_store=self._strategy_store,
                strategy_service=self._strategy_v3,
                reference_store=self._reference_store,
            )
        )
        market_ctx = load_unadjusted_bars_and_microstructures(
            instrument_ids=loaded_targets.instrument_ids,
            clock=clock,
            start_date=req.start_date,
            cutoff=cutoff,
            lake_query=self._lake_query,
            reference_store=self._reference_store,
        )
        corp_actions = load_active_corporate_actions(
            instrument_ids=loaded_targets.instrument_ids,
            clock=clock,
            start_date=req.start_date,
            cutoff=cutoff,
            lake_query=self._lake_query,
        )
        sim_dates = sorted(
            set(market_ctx.prices_by_date.keys())
            | set(loaded_targets.sleeve_targets_by_date.keys())
            | set(corp_actions.keys())
        )
        if not sim_dates:
            raise AppValidationError(
                f"no historical bars found for portfolio {portfolio_id} "
                f"in [{req.start_date.isoformat()}, {cutoff.isoformat()}]"
            )

        futures_bars: dict[str, FuturesBarPoint] = {}
        hedge_cfg: FuturesHedgeConfig | None = None
        if req.hedge_product is not None:
            hedge_cfg, prod_iid = resolve_futures_hedge_config(
                product=req.hedge_product,
                target_beta=req.target_beta,
                margin_ratio_override=req.futures_margin_ratio,
                reference_store=self._reference_store,
            )
            futures_bars = self._load_futures_hedge_bars(
                product=req.hedge_product,
                product_instrument_id=prod_iid,
                clock=clock,
                start_date=req.start_date,
                end_date=cutoff,
            )

        gc001_cfg = (
            Gc001RepoConfig(
                enabled=True,
                default_annual_rate=req.gc001_default_annual_rate,
            )
            if req.enable_gc001
            else None
        )
        gc001_rates = (
            load_exchange_repo_rates(
                clock=clock,
                start_date=req.start_date,
                cutoff=cutoff,
                lake_query=self._lake_query,
                reference_store=self._reference_store,
            )
            if req.enable_gc001
            else None
        )
        return simulate_joint_cash_multi_strategy(
            dates=sim_dates,
            member_weights=member_weights,
            sleeve_targets_by_date=loaded_targets.sleeve_targets_by_date,
            prices_by_date=market_ctx.prices_by_date,
            config=JointCashBacktestConfig(
                initial_cash_cny=req.initial_cash_cny,
                commission_rate=req.commission_rate,
                slippage_bps=req.slippage_bps,
                gc001=gc001_cfg,
                futures_hedge=hedge_cfg,
                weighting_mode=portfolio.weighting_mode,
                rebalance_sync_mode=portfolio.rebalance_sync_mode,
                enforce_t_plus_1=True,
                market_data=JointMarketData(
                    bars_by_date=market_ctx.bars_by_date or None,
                    microstructures=market_ctx.microstructures or None,
                    corporate_actions_by_date=corp_actions or None,
                    member_return_history=member_return_history or None,
                    signal_source=loaded_targets.signal_source,
                ),
            ),
            futures_bars=futures_bars or None,
            gc001_rates_by_date=gc001_rates or None,
        )

    def _to_view(self, portfolio: StrategyPortfolio) -> StrategyPortfolioView:
        member_views: list[PortfolioMemberView] = []
        for m in portfolio.members:
            spec = self._get_active_spec(m.strategy_id) or (
                self._strategy_store.get(m.strategy_id)
            )
            member_views.append(
                PortfolioMemberView(
                    strategy_id=m.strategy_id,
                    strategy_name=spec.name if spec is not None else m.strategy_id,
                    strategy_state=spec.state if spec is not None else "unknown",
                    fixed_weight=m.fixed_weight,
                    enabled=m.enabled,
                )
            )
        return StrategyPortfolioView(
            portfolio_id=portfolio.portfolio_id,
            name=portfolio.name,
            weighting_mode=portfolio.weighting_mode,
            rebalance_sync_mode=portfolio.rebalance_sync_mode,
            status=portfolio.status,
            members=tuple(member_views),
            created_at=portfolio.created_at,
            updated_at=portfolio.updated_at,
        )
