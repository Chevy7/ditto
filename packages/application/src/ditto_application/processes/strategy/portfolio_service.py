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
from ditto_application.processes.execution.wave2_signal_automation import (
    NettedPortfolioPackageRequest,
    Wave2EodSignalAutomation,
    build_netted_portfolio_package,
    carry_forward_signal_package,
    is_strategy_rebalance_due,
)
from ditto_application.processes.strategy.service import StrategyService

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

_WEEKEND_WEEKDAY = 5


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
    ts_code: str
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
    ts_code: str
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
    netting_efficiency_pct: float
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


@dataclass(frozen=True, slots=True)
class StrategyPortfolioDeps:
    """Persisted store and service dependencies for StrategyPortfolioService."""

    portfolio_store: StrategyPortfolioStorePort
    strategy_store: StrategySpecStorePort
    signal_store: EodSignalStorePort
    reference_store: ReferenceReaderPort
    lake_query: LakeQueryService
    strategy_v3_service: StrategyService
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
        self._strategy_v3 = deps.strategy_v3_service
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
        effective_as_of = self._resolve_as_of_date(as_of_date)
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
        effective_date = self._resolve_as_of_date(signal_date)
        intended_date = self._next_session_date(effective_date)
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
        prior_packages: dict[str, EodSignalPackage | None] = {}
        now = self._clock_fn()
        for sid in strategy_ids:
            prior_p = self._signal_store.latest_for_strategy(
                sid, on_or_before=effective_date - timedelta(days=1)
            )
            prior_packages[sid] = prior_p
            spec = self._get_active_spec(sid) or self._strategy_store.get(sid)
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
                    signal_date=effective_date,
                    intended_trade_date=intended_date,
                    now=now,
                )
                continue
            existing = self._signal_store.list_by_date(effective_date, strategy_id=sid)
            if existing:
                member_packages[sid] = existing[0]
            else:
                if spec is None:
                    raise AppNotFoundError(f"member strategy not found: {sid}")
                member_packages[sid] = self._wave2.generate_signal_package(
                    spec, signal_date=effective_date
                )

        inst_meta = {
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        ind_map = load_industry_map(self._lake_query, effective_date)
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
            )
        )
        if persist:
            pkg = self._signal_store.save_package(pkg)

        item_by_iid = {item.instrument_id: item for item in pkg.items}
        symbol_details = tuple(
            NettedSymbolDetailView(
                instrument_id=d.instrument_id,
                ts_code=(
                    item_by_iid[d.instrument_id].ts_code
                    if d.instrument_id in item_by_iid
                    else (
                        inst_meta[d.instrument_id].ts_code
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
                ts_code=i.ts_code,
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
            netting_efficiency_pct=netting.netting_efficiency_pct,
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

    def _resolve_as_of_date(self, explicit: date | None) -> date:
        if explicit is not None:
            return explicit
        _, cal_max = self._reference_store.calendar_bounds()
        if cal_max is not None:
            return cal_max
        raise AppCommandError("trading calendar is empty; explicit as_of_date required")

    def _next_session_date(self, day: date) -> date:
        try:
            return self._reference_store.next_trading_day(day)
        except LookupError:
            nxt = day + timedelta(days=1)
            while nxt.weekday() >= _WEEKEND_WEEKDAY:
                nxt += timedelta(days=1)
            return nxt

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
            ref.get_ts_codes_by_ids(iids) if hasattr(ref, "get_ts_codes_by_ids") else {}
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
        clock: QueryClock,
        start_date: date,
        end_date: date,
    ) -> dict[str, FuturesBarPoint]:
        frame = self._lake_query.query(
            "fut_index_basis_daily",
            clock=clock,
            start_date=start_date,
            end_date=end_date,
        )
        if frame.is_empty():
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
            row_prod = str(
                row.get("product")
                or (prod_by_iid.get(iid, "") if iid is not None else "")
            ).upper()
            if row_prod != product:
                continue
            td = row.get("trade_date")
            f_close = row.get("futures_close")
            s_close = row.get("spot_close")
            if td is None or f_close is None or s_close is None:
                continue
            iso = td.isoformat() if isinstance(td, date) else str(td)[:10]
            contract_code = str(
                row.get("dominant_contract")
                or row.get("ticker")
                or (ticker_map.get(iid, "") if iid is not None else "")
                or product
            )
            out[iso] = FuturesBarPoint(
                trade_date=iso,
                contract_code=contract_code,
                futures_close=float(f_close),
                spot_close=float(s_close),
                annualized_basis_rate=float(row.get("annualized_basis_rate") or 0.0),
            )
        return out

    def _collect_pit_sleeve_targets(
        self,
        *,
        strategy_ids: tuple[str, ...],
        start_date: date,
        cutoff: date,
    ) -> tuple[dict[str, dict[str, dict[int, float]]], set[int]]:
        sleeve_targets: dict[str, dict[str, dict[int, float]]] = {}
        instrument_ids: set[int] = set()
        for sid in strategy_ids:
            pkgs = self._signal_store.list_for_strategy_range(
                sid,
                start_date=start_date,
                end_date=cutoff,
            )
            for pkg in pkgs:
                if pkg.signal_date > cutoff:
                    continue
                # Execute POST_CLOSE(D) signal on intended_trade_date (D+1),
                # never at day D's own close (prevents same-day EOD look-ahead).
                intended = getattr(pkg, "intended_trade_date", None)
                exec_date = intended if isinstance(intended, date) else pkg.signal_date
                if exec_date > cutoff or exec_date < start_date:
                    continue
                d_iso = exec_date.isoformat()
                by_iid = {
                    int(item.instrument_id): float(item.target_weight)
                    for item in pkg.items
                    if item.target_weight > 0.0
                }
                instrument_ids.update(by_iid.keys())
                sleeve_targets.setdefault(d_iso, {})[sid] = by_iid
        return sleeve_targets, instrument_ids

    def _load_pit_close_prices(
        self,
        *,
        instrument_ids: set[int],
        clock: QueryClock,
        start_date: date,
        cutoff: date,
    ) -> dict[str, dict[int, float]]:
        prices_by_date: dict[str, dict[int, float]] = {}
        if not instrument_ids:
            return prices_by_date
        iid_list = sorted(instrument_ids)
        for dataset_key in ("eq_bar_daily", "etf_bar_daily"):
            px_df = self._lake_query.query(
                dataset_key,
                clock=clock,
                start_date=start_date,
                end_date=cutoff,
                instrument_ids=iid_list,
            )
            if px_df.is_empty():
                continue
            adj_col = "adj_factor"
            has_adj = adj_col in px_df.columns
            for row in px_df.iter_rows(named=True):
                td = row.get("trade_date")
                close = row.get("close")
                iid = row.get("instrument_id")
                if td is None or close is None or iid is None:
                    continue
                px_val = float(close)
                if has_adj:
                    adj_raw = row.get(adj_col)
                    if adj_raw is None or float(adj_raw) <= 0.0:
                        continue  # fail closed on missing/non-positive split factor
                    px_val *= float(adj_raw)
                iso = td.isoformat() if isinstance(td, date) else str(td)[:10]
                prices_by_date.setdefault(iso, {})[int(iid)] = px_val
        return prices_by_date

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
        member_weights = compute_strategy_member_weights(
            strategy_ids=strategy_ids,
            weighting_mode=portfolio.weighting_mode,
            fixed_weights=fixed_map if fixed_map else None,
        )

        sleeve_targets_by_date, instrument_ids = self._collect_pit_sleeve_targets(
            strategy_ids=strategy_ids,
            start_date=req.start_date,
            cutoff=cutoff,
        )
        prices_by_date = self._load_pit_close_prices(
            instrument_ids=instrument_ids,
            clock=clock,
            start_date=req.start_date,
            cutoff=cutoff,
        )
        sim_dates = sorted(
            set(prices_by_date.keys()) | set(sleeve_targets_by_date.keys())
        )
        if not sim_dates:
            raise AppValidationError(
                f"no historical bars found for portfolio {portfolio_id} "
                f"in [{req.start_date.isoformat()}, {cutoff.isoformat()}]"
            )

        futures_bars: dict[str, FuturesBarPoint] = {}
        hedge_cfg: FuturesHedgeConfig | None = None
        if req.hedge_product is not None:
            hedge_cfg = FuturesHedgeConfig(
                product=req.hedge_product,
                target_beta=req.target_beta,
            )
            futures_bars = self._load_futures_hedge_bars(
                product=req.hedge_product,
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
        return simulate_joint_cash_multi_strategy(
            dates=sim_dates,
            member_weights=member_weights,
            sleeve_targets_by_date=sleeve_targets_by_date,
            prices_by_date=prices_by_date,
            config=JointCashBacktestConfig(
                initial_cash_cny=req.initial_cash_cny,
                commission_rate=req.commission_rate,
                slippage_bps=req.slippage_bps,
                gc001=gc001_cfg,
                futures_hedge=hedge_cfg,
            ),
            futures_bars=futures_bars or None,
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
