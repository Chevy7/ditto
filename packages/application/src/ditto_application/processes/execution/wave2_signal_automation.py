"""Wave 2 post-close Active strategy signal generation and Paper auto-follow."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import Final, Literal, cast
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
from ditto_backtest.vectorized.models import TRADING_DAYS_PER_YEAR
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_execution.paper.session import (
    PaperAutoFollowBinding,
    PaperAutoFollowPriceMode,
    PaperSession,
    PaperSessionMutation,
    PaperSessionStatus,
    PaperSessionStorePort,
)
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_kernel.query_clock import QueryClock
from ditto_portfolio.account_ledger import AccountEventJournalPort, AccountKind
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    PortfolioSnapshot,
)
from ditto_portfolio.position_sizing import board_lot_step
from ditto_portfolio.rebalancing.allocation import (
    InverseVolAllocator,
    RiskParityAllocator,
)
from ditto_portfolio.rebalancing.turnover_optimizer import (
    TurnoverOptimizationInput,
    estimate_causal_covariance,
    solve_turnover_penalized_weights,
)
from ditto_portfolio.strategy_portfolio_netting import (
    StrategyPortfolioNettingResult,
    compute_strategy_member_weights,
    net_strategy_targets,
)
from ditto_risk.kill_switch import (
    KillSwitchDecision,
    KillSwitchLevel,
    KillSwitchPolicy,
)
from ditto_strategy.spec_v3.buffer import apply_buffer_selection, rank_scores
from ditto_strategy.spec_v3.models import StrategySpecV3
from ditto_strategy.spec_v3.portfolio_store import (
    StrategyPortfolio,
    StrategyPortfolioStorePort,
)
from ditto_strategy.spec_v3.screener import (
    apply_filter_rules,
    apply_market_cap_bounds,
)
from ditto_strategy.spec_v3.store import (
    EodSignalItemV3,
    EodSignalPackageV3,
    EodSignalV3StorePort,
    StrategySpecV3StorePort,
)

from ditto_application.exceptions import AppConflictError, AppNotFoundError
from ditto_application.factor_engine.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_application.factor_engine.pipeline import (
    PreprocessConfig,
    apply_factor_preprocessing,
)
from ditto_application.factor_engine.tradable_mask import (
    TRADABLE_MASK_COL,
    TradableMaskConfig,
    apply_tradable_mask,
)
from ditto_application.lake_market_lookup import (
    load_close_prices_on,
    load_industry_map,
)
from ditto_application.paper_contracts import (
    PaperFillAssumptionInput,
    PaperInstrumentRulesInput,
    PaperMarketSnapshotInput,
)
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperOrderCommand,
    OperatePaperSession,
)

__all__ = [
    "NettedPortfolioPackageRequest",
    "PaperAutoFollowRunReceipt",
    "SignalPrecheckResult",
    "Wave2AutomationStores",
    "Wave2EodSignalAutomation",
    "Wave2SignalRunReceipt",
    "build_netted_portfolio_package",
    "default_wave2_kill_switch_policy",
    "spec_v3_to_mask_config",
    "spec_v3_to_preprocess_config",
]

_LOGGER: Final = logging.getLogger(__name__)
_SHANGHAI: Final = ZoneInfo("Asia/Shanghai")
_APRIL_MONTH: Final[int] = 4
_WEEKEND_WEEKDAY: Final[int] = 5
_AUTO_FOLLOW_COMPLETED_REASON: Final[str] = "auto_follow_completed"
_STOCK_COMMISSION_RATE: Final[float] = 0.0003
_STOCK_MIN_COMMISSION: Final[float] = 5.0
_STOCK_STAMP_DUTY: Final[float] = 0.0005
_STOCK_TRANSFER_FEE: Final[float] = 0.00001
_MIN_COV_OBSERVATIONS: Final[int] = 5
_EPS: Final[float] = 1e-12
_WEIGHT_DELTA_TOL: Final[float] = 1e-6


@dataclass(frozen=True, slots=True)
class NettedPortfolioPackageRequest:
    """Bundled inputs for assembling a cross-strategy netted EodSignalPackageV3."""

    portfolio: StrategyPortfolio
    member_weights: dict[str, float]
    member_packages: dict[str, EodSignalPackageV3]
    prior_packages: dict[str, EodSignalPackageV3 | None]
    signal_date: date
    intended_trade_date: date
    now: datetime
    inst_meta: dict[int, InstrumentMasterRow]
    industry_map: dict[int, str]
    total_capital_cny: float = 1_000_000.0


@dataclass(frozen=True, slots=True)
class Wave2AutomationStores:
    """Persisted store bundle consumed by Wave2EodSignalAutomation."""

    strategy_store: StrategySpecV3StorePort
    signal_store: EodSignalV3StorePort
    control_store: StateControlStore
    paper_store: PaperSessionStorePort
    account_journal: AccountEventJournalPort
    portfolio_store: StrategyPortfolioStorePort | None = None


@dataclass(frozen=True, slots=True)
class PaperAutoFollowRunReceipt:
    """Deterministic outcome of running mechanical auto-follow for one PAPER account."""

    account_id: str
    strategy_id: str
    trade_date: date
    session_id: str
    price_mode: PaperAutoFollowPriceMode
    filled_count: int
    deferred_count: int
    rejected_count: int
    skipped_reason: str | None = None


@dataclass(frozen=True, slots=True)
class _ExecBar:
    open: float
    high: float
    low: float
    close: float
    prev_close: float
    volume: float
    amount: float
    is_suspended: bool = False
    limit_up: float | None = None
    limit_down: float | None = None


@dataclass(frozen=True, slots=True)
class _RebalancePlanRequest:
    """Bundled inputs for mechanical Paper auto-follow order planning."""

    all_iids: list[int]
    current_qty: dict[int, int]
    target_weights: dict[int, float]
    available_cash: float
    equity: float
    bars: dict[int, _ExecBar]
    inst_meta: dict[int, InstrumentMasterRow]
    binding: PaperAutoFollowBinding


@dataclass(frozen=True, slots=True)
class SignalPrecheckResult:
    """Result of running KillSwitch & concentration precheck on a signal package."""

    passed: bool
    kill_switch_decision: KillSwitchDecision | None
    blocked_buy_count: int
    max_industry_weight: float
    max_industry_name: str | None


@dataclass(frozen=True, slots=True)
class Wave2SignalRunReceipt:
    """Outcome of running Wave 2 post-close signals and Paper auto-follow."""

    signal_date: date
    generated_packages: tuple[EodSignalPackageV3, ...]
    paper_receipts: tuple[PaperAutoFollowRunReceipt, ...]
    portfolio_netted_packages: tuple[EodSignalPackageV3, ...] = ()
    precheck_results: tuple[SignalPrecheckResult, ...] = ()


def default_wave2_kill_switch_policy() -> KillSwitchPolicy:
    """Return production default 3-tier drawdown KillSwitchPolicy for Wave 2."""
    return KillSwitchPolicy(
        alert_drawdown=0.10,
        halt_drawdown=0.15,
        liquidate_drawdown=0.25,
    )


def spec_v3_to_mask_config(spec: StrategySpecV3) -> TradableMaskConfig:
    """Translate StrategySpecV3 Block 1 into Factor Engine TradableMaskConfig."""
    u = spec.universe
    return TradableMaskConfig(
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


def spec_v3_to_preprocess_config(spec: StrategySpecV3) -> PreprocessConfig:
    """Translate StrategySpecV3 Block 2 preprocessing knobs."""
    a = spec.alpha
    return PreprocessConfig(
        winsorize_mad=a.winsorize_mad is not None,
        mad_multiplier=a.winsorize_mad if a.winsorize_mad is not None else 3.0,
        neutralize_industry_size=a.neutralize_industry or a.neutralize_size,
        standardize=a.standardize != "none",
    )


class Wave2EodSignalAutomation:
    """
    Hooked into ``DataLakeWaveScheduler._on_eod_signal_ready``.

    Strictly respects PIT causality:
    1. At ``POST_CLOSE(target_date)``, evaluates every Active ``StrategySpecV3``
       strictly on data visible at ``POST_CLOSE(target_date)`` and persists its
       next-day ``EodSignalPackageV3`` (with limit/suspension/30d-unlock flags).
    2. For Paper accounts with ``auto_follow=True``, settles any prior signal
       package whose ``intended_trade_date == target_date`` using day
       ``target_date``'s mechanical ``open`` (``next_open``) or ``vwap``
       (``next_vwap``) bar through the audited ``OperatePaperSession`` lane.
    """

    def __init__(
        self,
        *,
        stores: Wave2AutomationStores,
        panel_builder: FactorPanelBuilder,
        lake_query: LakeQueryService,
        operate_paper: OperatePaperSession,
        compiler: ExpressionCompiler | None = None,
        kill_switch_policy: KillSwitchPolicy | None = None,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._strategy_store = stores.strategy_store
        self._signal_store = stores.signal_store
        self._control_store = stores.control_store
        self._paper_store = stores.paper_store
        self._account_journal = stores.account_journal
        self._portfolio_store = stores.portfolio_store
        self._panel_builder = panel_builder
        self._lake_query = lake_query
        self._operate_paper = operate_paper
        self._compiler = compiler if compiler is not None else ExpressionCompiler()
        self._kill_switch_policy = kill_switch_policy
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)
        self._rebuilder = AccountLedgerRebuilder()

    def evaluate_signal_precheck(
        self,
        pkg: EodSignalPackageV3,
        *,
        current_drawdown: float = 0.0,
        signal_date: date | None = None,
        policy: KillSwitchPolicy | None = None,
    ) -> SignalPrecheckResult:
        """Evaluate KillSwitchPolicy & SW L1 concentration on a signal package."""
        ind_weights: dict[str, float] = {}
        max_single = 0.0
        buy_ids: list[str] = []
        for item in pkg.items:
            if item.direction == "buy":
                buy_ids.append(item.signal_id)
            if item.target_weight > 0.0:
                max_single = max(max_single, item.target_weight)
                ind_label = item.industry.strip()
                if ind_label and ind_label != "Unclassified":
                    ind_weights[ind_label] = (
                        ind_weights.get(ind_label, 0.0) + item.target_weight
                    )

        max_ind_name: str | None = None
        max_ind_weight = 0.0
        for name, total_w in ind_weights.items():
            if total_w > max_ind_weight:
                max_ind_weight = total_w
                max_ind_name = name

        active_policy = policy if policy is not None else self._kill_switch_policy
        if active_policy is None:
            return SignalPrecheckResult(
                passed=True,
                kill_switch_decision=None,
                blocked_buy_count=0,
                max_industry_weight=max_ind_weight,
                max_industry_name=max_ind_name,
            )

        triggered_at = (
            signal_date.isoformat()
            if signal_date is not None
            else pkg.signal_date.isoformat()
        )
        decision = active_policy.evaluate(
            drawdown=current_drawdown,
            triggered_at=triggered_at,
            max_concentration=max_single,
            max_industry_weight=max_ind_weight,
            max_industry_name=max_ind_name,
            order_ids=tuple(buy_ids),
        )
        if decision is not None and decision.level in {
            KillSwitchLevel.HALT_NEW_ORDERS,
            KillSwitchLevel.LIQUIDATE_ALL,
        }:
            return SignalPrecheckResult(
                passed=False,
                kill_switch_decision=decision,
                blocked_buy_count=len(buy_ids),
                max_industry_weight=max_ind_weight,
                max_industry_name=max_ind_name,
            )
        return SignalPrecheckResult(
            passed=True,
            kill_switch_decision=decision,
            blocked_buy_count=0,
            max_industry_weight=max_ind_weight,
            max_industry_name=max_ind_name,
        )

    def _compute_strategy_drawdown(
        self,
        strategy_id: str,
        *,
        as_of_date: date,
    ) -> float:
        """Compute current realized drawdown ratio in [0, 1] for bound Paper account."""
        bindings = self._paper_store.list_auto_follow_bindings(
            enabled_only=True,
            strategy_id=strategy_id,
        )
        if not bindings:
            return 0.0
        acct_id = bindings[0].account_id
        acct = self._account_journal.get_account(acct_id)
        if acct is None:
            return 0.0
        events = tuple(
            ev
            for ev in self._account_journal.list_events(acct_id)
            if ev.trade_date <= as_of_date.isoformat()
        )
        if not events:
            return 0.0
        # Build lightweight mark-to-market equity curve over event dates + as_of_date.
        dates = sorted({ev.trade_date for ev in events} | {as_of_date.isoformat()})
        close_prices = load_close_prices_on(self._lake_query, as_of_date)
        peak_eq = 0.0
        last_eq = 0.0
        as_of_iso = as_of_date.isoformat()
        for d_iso in dates:
            snap = self._rebuilder.rebuild(
                account=acct,
                events=events,
                as_of=d_iso,
                valuation_prices=close_prices if d_iso == as_of_iso else None,
            )
            eq = float(snap.total_value)
            peak_eq = max(peak_eq, eq)
            last_eq = eq
        if peak_eq <= 0.0 or last_eq >= peak_eq:
            return 0.0
        return min(1.0, max(0.0, (peak_eq - last_eq) / peak_eq))

    @staticmethod
    def _apply_kill_switch_to_package(
        pkg: EodSignalPackageV3,
        precheck: SignalPrecheckResult,
    ) -> EodSignalPackageV3:
        decision = precheck.kill_switch_decision
        if precheck.passed or decision is None:
            return pkg
        note_parts = [p for p in (pkg.regime_note.strip(), decision.reason) if p]
        merged_note = "; ".join(note_parts)
        if decision.level is KillSwitchLevel.LIQUIDATE_ALL:
            gated_items = tuple(
                replace(item, direction="sell", target_weight=0.0)
                for item in pkg.items
                if item.direction != "buy"
            )
        else:
            gated_items = tuple(item for item in pkg.items if item.direction != "buy")
        return replace(
            pkg,
            items=gated_items,
            regime_active=False,
            regime_note=merged_note,
        )

    def on_eod_signal_ready(self, target_date: date) -> Wave2SignalRunReceipt:
        """Wave 2 post-close hook: settle Paper orders and emit tomorrow's signals."""
        paper_receipts: list[PaperAutoFollowRunReceipt] = []
        for binding in self._paper_store.list_auto_follow_bindings(enabled_only=True):
            paper_receipts.append(
                self.run_paper_auto_follow(
                    account_id=binding.account_id,
                    trade_date=target_date,
                )
            )

        packages: list[EodSignalPackageV3] = []
        precheck_results: list[SignalPrecheckResult] = []
        pkg_by_strategy: dict[str, EodSignalPackageV3] = {}
        for spec in self._strategy_store.list_active():
            pkg = self.generate_signal_package(spec, signal_date=target_date)
            current_dd = self._compute_strategy_drawdown(
                spec.strategy_id,
                as_of_date=target_date,
            )
            precheck = self.evaluate_signal_precheck(
                pkg,
                current_drawdown=current_dd,
                signal_date=target_date,
            )
            precheck_results.append(precheck)
            if not precheck.passed and precheck.kill_switch_decision is not None:
                _LOGGER.warning(
                    "Wave 2 KillSwitch gated strategy %s on %s "
                    "(level=%s, blocked_buys=%d): %s",
                    spec.strategy_id,
                    target_date.isoformat(),
                    precheck.kill_switch_decision.level.value,
                    precheck.blocked_buy_count,
                    precheck.kill_switch_decision.reason,
                )
                pkg = self._apply_kill_switch_to_package(pkg, precheck)
                pkg = self._signal_store.save_package(pkg)
            packages.append(pkg)
            pkg_by_strategy[spec.strategy_id] = pkg

        netted_packages = self._generate_active_portfolio_packages(
            target_date=target_date,
            pkg_by_strategy=pkg_by_strategy,
        )
        return Wave2SignalRunReceipt(
            signal_date=target_date,
            generated_packages=tuple(packages),
            paper_receipts=tuple(paper_receipts),
            portfolio_netted_packages=netted_packages,
            precheck_results=tuple(precheck_results),
        )

    def _generate_active_portfolio_packages(
        self,
        *,
        target_date: date,
        pkg_by_strategy: dict[str, EodSignalPackageV3],
    ) -> tuple[EodSignalPackageV3, ...]:
        if self._portfolio_store is None:
            return ()
        intended_date = self._next_session_date(target_date)
        now = self._clock_fn()
        inst_meta = {
            row.instrument_id: row for row in self._control_store.list_instruments()
        }
        ind_map = load_industry_map(self._lake_query, target_date)
        netted_packages: list[EodSignalPackageV3] = []
        for portfolio in self._portfolio_store.list_all(status="active"):
            enabled_sids = tuple(m.strategy_id for m in portfolio.enabled_members)
            member_pkgs, prior_pkgs = self._collect_portfolio_member_packages(
                enabled_sids=enabled_sids,
                target_date=target_date,
                pkg_by_strategy=pkg_by_strategy,
            )
            if not member_pkgs:
                continue
            fixed_map = {
                m.strategy_id: float(m.fixed_weight)
                for m in portfolio.enabled_members
                if m.fixed_weight is not None
            }
            return_series = (
                self._estimate_member_return_series(
                    enabled_sids, as_of_date=target_date
                )
                if portfolio.weighting_mode != "fixed"
                else None
            )
            member_weights = compute_strategy_member_weights(
                enabled_sids,
                weighting_mode=portfolio.weighting_mode,
                fixed_weights=fixed_map if fixed_map else None,
                return_series=return_series,
            )
            netted_pkg, _ = build_netted_portfolio_package(
                NettedPortfolioPackageRequest(
                    portfolio=portfolio,
                    member_weights=member_weights,
                    member_packages=member_pkgs,
                    prior_packages=prior_pkgs,
                    signal_date=target_date,
                    intended_trade_date=intended_date,
                    now=now,
                    inst_meta=inst_meta,
                    industry_map=ind_map,
                )
            )
            netted_packages.append(self._signal_store.save_package(netted_pkg))
        return tuple(netted_packages)

    def _collect_portfolio_member_packages(
        self,
        *,
        enabled_sids: tuple[str, ...],
        target_date: date,
        pkg_by_strategy: dict[str, EodSignalPackageV3],
    ) -> tuple[dict[str, EodSignalPackageV3], dict[str, EodSignalPackageV3 | None]]:
        member_pkgs: dict[str, EodSignalPackageV3] = {}
        prior_pkgs: dict[str, EodSignalPackageV3 | None] = {}
        for sid in enabled_sids:
            cur_p = pkg_by_strategy.get(sid)
            if cur_p is None:
                existing = self._signal_store.list_by_date(target_date, strategy_id=sid)
                cur_p = existing[0] if existing else None
            if cur_p is not None:
                member_pkgs[sid] = cur_p
            prior_pkgs[sid] = self._signal_store.latest_for_strategy(
                sid, on_or_before=target_date - timedelta(days=1)
            )
        return member_pkgs, prior_pkgs

    def generate_signal_package(
        self,
        spec: StrategySpecV3,
        *,
        signal_date: date,
    ) -> EodSignalPackageV3:
        """Evaluate one Active StrategySpecV3 at POST_CLOSE(signal_date)."""
        now = self._clock_fn()
        intended_trade_date = self._next_session_date(signal_date)
        prior_pkg = self._signal_store.latest_for_strategy(
            spec.strategy_id,
            on_or_before=signal_date - timedelta(days=1),
        )
        prior_holdings: set[int] = (
            {i.instrument_id for i in prior_pkg.items if i.target_weight > 0.0}
            if prior_pkg is not None
            else set()
        )
        prior_weights: dict[int, float] = (
            {
                i.instrument_id: float(i.target_weight)
                for i in prior_pkg.items
                if i.target_weight > 0.0
            }
            if prior_pkg is not None
            else {}
        )

        # Block 3 · Macro defensive cash & April small-cap empty rule
        if spec.regime.macro_regime_filter == "defensive_cash":
            pkg = self._defensive_or_empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                prior_holdings=prior_holdings,
                regime_note="macro_defensive_cash_active",
            )
            return self._signal_store.save_package(pkg)
        if (
            spec.regime.april_small_cap_empty
            and intended_trade_date.month == _APRIL_MONTH
        ):
            pkg = self._defensive_or_empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                prior_holdings=prior_holdings,
                regime_note="april_small_cap_empty_rule_active",
            )
            return self._signal_store.save_package(pkg)

        compiled = self._compiler.get_or_compile(
            DerivedSpec(
                id=f"strat_v3.{spec.strategy_id}",
                version=spec.version,
                role=DerivedRole.FACTOR,
                materialization_profile=MaterializationProfile.SERIES,
                expression=spec.alpha.composite_expression,
            ),
            membership_column=TRADABLE_MASK_COL,
        )
        mask_cfg = spec_v3_to_mask_config(spec)
        # Keep PIT clock strictly POST_CLOSE(signal_date).
        clock = QueryClock.post_close(signal_date)
        lookback, deps = _resolve_signal_lookback_and_deps(
            spec,
            expr_lookback=compiled.analysis.lookback,
            expr_deps=compiled.analysis.dependencies,
        )
        panel = self._panel_builder.build_panel(
            PanelBuildRequest(
                clock=clock,
                start_date=signal_date,
                end_date=signal_date,
                asset_class=spec.universe.asset_class,
                dependencies=deps,
                lookback_days=lookback,
                instrument_ids=spec.universe.instrument_ids,
                mask_config=mask_cfg,
            )
        )
        if panel.is_empty():
            pkg = _empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                regime_active=True,
                regime_note="empty_panel",
            )
            return self._signal_store.save_package(pkg)

        masked, _ = apply_tradable_mask(panel, mask_cfg)
        # Block 3 · Market breadth & benchmark MA overlays (strictly PIT <= signal_date)
        regime_off_note = _evaluate_regime_overlay(
            masked, spec=spec, signal_date=signal_date
        )
        if regime_off_note is not None:
            pkg = self._defensive_or_empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                prior_holdings=prior_holdings,
                regime_note=regime_off_note,
            )
            return self._signal_store.save_package(pkg)

        evaluated = compiled.evaluate(masked, output="__alpha_score__")
        preprocessed = apply_factor_preprocessing(
            evaluated,
            factor_col="__alpha_score__",
            config=spec_v3_to_preprocess_config(spec),
        )
        day_df = preprocessed.filter(pl.col("trade_date") == signal_date)
        if day_df.is_empty():
            pkg = _empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                regime_active=True,
                regime_note="no_bars_on_signal_date",
            )
            return self._signal_store.save_package(pkg)

        items = self._build_signal_items(
            spec=spec,
            signal_date=signal_date,
            masked_panel=masked,
            day_df=day_df,
            prior_holdings=prior_holdings,
            prior_weights=prior_weights,
        )
        pkg = EodSignalPackageV3(
            package_id=_package_id(spec.strategy_id, spec.version, signal_date),
            strategy_id=spec.strategy_id,
            strategy_version=spec.version,
            strategy_name=spec.name,
            signal_date=signal_date,
            intended_trade_date=intended_trade_date,
            spec_hash=spec.spec_hash,
            created_at=now,
            items=items,
            regime_active=True,
        )
        return self._signal_store.save_package(pkg)

    def _estimate_member_return_series(
        self,
        strategy_ids: tuple[str, ...],
        *,
        as_of_date: date,
        lookback_days: int = 60,
    ) -> dict[str, list[float]]:
        """Estimate PIT-safe daily proxy returns for portfolio weighting in Wave 2."""
        weights_by_strat: dict[str, dict[int, float]] = {}
        all_iids: set[int] = set()
        for sid in strategy_ids:
            pkg = self._signal_store.latest_for_strategy(sid, on_or_before=as_of_date)
            if pkg is None:
                continue
            w_map = {
                i.instrument_id: float(i.target_weight)
                for i in pkg.items
                if i.target_weight > 0.0
            }
            if w_map:
                weights_by_strat[sid] = w_map
                all_iids.update(w_map.keys())
        if not all_iids:
            return {}
        pivoted = self._load_pivoted_daily_returns(
            all_iids=sorted(all_iids),
            as_of_date=as_of_date,
            lookback_days=lookback_days,
        )
        if pivoted is None or pivoted.is_empty():
            return {}
        return _project_strategy_proxy_returns(
            strategy_ids=strategy_ids,
            weights_by_strat=weights_by_strat,
            pivoted=pivoted,
        )

    def _load_pivoted_daily_returns(
        self,
        *,
        all_iids: list[int],
        as_of_date: date,
        lookback_days: int,
    ) -> pl.DataFrame | None:
        start_d = as_of_date - timedelta(days=int(lookback_days * 1.8) + 10)
        clock = QueryClock.post_close(as_of_date)
        frames: list[pl.DataFrame] = []
        for dataset in ("equity_daily", "etf_daily"):
            df = self._lake_query.query(
                dataset,
                clock=clock,
                start_date=start_d,
                end_date=as_of_date,
                instrument_ids=all_iids,
            )
            if not df.is_empty() and "close" in df.columns:
                frames.append(df.select("trade_date", "instrument_id", "close"))
        if not frames:
            return None
        combined = pl.concat(frames, how="vertical").sort(
            ["instrument_id", "trade_date"]
        )
        with_ret = combined.with_columns(
            (
                pl.col("close").cast(pl.Float64, strict=False)
                / pl.col("close")
                .cast(pl.Float64, strict=False)
                .shift(1)
                .over("instrument_id")
                - 1.0
            ).alias("ret")
        ).drop_nulls("ret")
        if with_ret.is_empty():
            return None
        return (
            with_ret.pivot(values="ret", index="trade_date", on="instrument_id")
            .sort("trade_date")
            .tail(lookback_days)
        )

    def _load_latest_close(self, instrument_id: int, signal_date: date) -> float:
        """Load strictly PIT-visible close price on or before ``signal_date``."""
        clock = QueryClock.post_close(signal_date)
        start = signal_date - timedelta(days=15)
        for dataset in ("etf_daily", "equity_daily"):
            df = self._lake_query.query(
                dataset,
                clock=clock,
                start_date=start,
                end_date=signal_date,
                instrument_ids=[instrument_id],
            )
            if df.is_empty() or "close" not in df.columns:
                continue
            latest = (
                df.filter(pl.col("close").is_not_null() & (pl.col("close") > 0.0))
                .sort("trade_date")
                .tail(1)
            )
            if not latest.is_empty():
                val = float(latest["close"][0])
                if math.isfinite(val) and val > 0.0:
                    return val
        return 1.0

    def _build_defensive_item(
        self,
        *,
        spec: StrategySpecV3,
        signal_date: date,
        def_id: int,
        weight: float,
        prior_holdings: set[int],
        inst_meta: dict[int, InstrumentMasterRow],
    ) -> EodSignalItemV3:
        meta = inst_meta.get(def_id)
        ref_price = self._load_latest_close(def_id, signal_date)
        direction: Literal["buy", "sell", "hold"] = (
            "hold" if def_id in prior_holdings else "buy"
        )
        return EodSignalItemV3(
            signal_id=_signal_id(
                spec.strategy_id, spec.version, signal_date, def_id, direction
            ),
            instrument_id=def_id,
            ts_code=meta.ts_code if meta is not None else f"{def_id:06d}",
            name=meta.name if meta is not None else f"Instrument-{def_id}",
            direction=direction,
            target_weight=round(weight, 6),
            score=0.0,
            rank=1,
            reference_price=max(ref_price, 0.01),
            is_one_word_limit=False,
            is_suspended=False,
            has_recent_unlock_30d=False,
            industry=(
                meta.etf_category
                if meta is not None and meta.etf_category
                else "DefensiveETF"
            ),
        )

    def _defensive_or_empty_package(
        self,
        *,
        spec: StrategySpecV3,
        signal_date: date,
        intended_trade_date: date,
        now: datetime,
        prior_holdings: set[int],
        regime_note: str,
    ) -> EodSignalPackageV3:
        def_id = spec.regime.defensive_asset_instrument_id
        if def_id is None:
            return _empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                regime_active=False,
                regime_note=regime_note,
            )
        inst_meta = {
            row.instrument_id: row for row in self._control_store.list_instruments()
        }
        investable = max(0.0, 1.0 - spec.allocation.cash_target)
        items: list[EodSignalItemV3] = []
        if investable > _EPS:
            items.append(
                self._build_defensive_item(
                    spec=spec,
                    signal_date=signal_date,
                    def_id=def_id,
                    weight=investable,
                    prior_holdings=prior_holdings,
                    inst_meta=inst_meta,
                )
            )
        ind_map = load_industry_map(self._lake_query, signal_date)
        for iid in sorted(prior_holdings):
            if iid == def_id:
                continue
            meta = inst_meta.get(iid)
            ref_price = self._load_latest_close(iid, signal_date)
            items.append(
                EodSignalItemV3(
                    signal_id=_signal_id(
                        spec.strategy_id, spec.version, signal_date, iid, "sell"
                    ),
                    instrument_id=iid,
                    ts_code=meta.ts_code if meta is not None else f"{iid:06d}",
                    name=meta.name if meta is not None else f"Instrument-{iid}",
                    direction="sell",
                    target_weight=0.0,
                    score=0.0,
                    rank=9999,
                    reference_price=max(ref_price, 0.01),
                    is_one_word_limit=False,
                    is_suspended=False,
                    has_recent_unlock_30d=False,
                    industry=ind_map.get(iid, "Unclassified"),
                )
            )
        return EodSignalPackageV3(
            package_id=_package_id(spec.strategy_id, spec.version, signal_date),
            strategy_id=spec.strategy_id,
            strategy_version=spec.version,
            strategy_name=spec.name,
            signal_date=signal_date,
            intended_trade_date=intended_trade_date,
            spec_hash=spec.spec_hash,
            created_at=now,
            items=tuple(items),
            regime_active=False,
            regime_note=f"{regime_note}|defensive_asset:{def_id}",
        )

    def _build_signal_items(
        self,
        *,
        spec: StrategySpecV3,
        signal_date: date,
        masked_panel: pl.DataFrame,
        day_df: pl.DataFrame,
        prior_holdings: set[int],
        prior_weights: dict[int, float] | None = None,
    ) -> tuple[EodSignalItemV3, ...]:
        eligible_df = day_df.filter(pl.col(TRADABLE_MASK_COL).fill_null(False))
        eligible_df = apply_market_cap_bounds(
            eligible_df,
            min_market_cap=spec.universe.min_market_cap,
            max_market_cap=spec.universe.max_market_cap,
        )
        eligible_df = apply_filter_rules(eligible_df, spec.alpha.filter_rules)
        row_by_id: dict[int, dict[str, object]] = {
            int(r["instrument_id"]): r for r in day_df.iter_rows(named=True)
        }
        def_id = spec.regime.defensive_asset_instrument_id
        scores: dict[int, float] = {}
        for row in eligible_df.iter_rows(named=True):
            iid = int(row["instrument_id"])
            if def_id is not None and iid == def_id:
                continue
            raw_s = row.get("__alpha_score__")
            if raw_s is not None:
                scores[iid] = float(raw_s)

        equity_prior = {i for i in prior_holdings if def_id is None or i != def_id}
        ranked = rank_scores(scores)
        buffer_res = apply_buffer_selection(
            current_holdings=equity_prior,
            ranked_candidates=ranked,
            enter_rank=spec.allocation.enter_rank,
            exit_rank=spec.allocation.exit_rank,
            target_count=spec.allocation.enter_rank,
        )
        rank_by_id = {c.instrument_id: c.rank for c in ranked}
        selected = buffer_res.selected
        inst_meta = {
            row.instrument_id: row for row in self._control_store.list_instruments()
        }
        ind_map = load_industry_map(self._lake_query, signal_date)
        weights_by_id = _compute_target_weights(
            selected=selected,
            scores=scores,
            panel=masked_panel,
            signal_date=signal_date,
            spec=spec,
            prior_weights=prior_weights,
            industry_map=ind_map,
        )

        # Block 3 · Volatility targeting (strictly causal <= signal_date)
        defensive_alloc = 0.0
        target_vol = spec.regime.target_vol_annual
        if target_vol is not None and target_vol > _EPS and weights_by_id:
            pre_sum = sum(weights_by_id.values())
            realized_vol = _compute_realized_portfolio_vol_annual(
                weights_by_id=weights_by_id,
                panel=masked_panel,
                signal_date=signal_date,
            )
            if realized_vol > target_vol + _EPS:
                scale = target_vol / realized_vol
                weights_by_id = {iid: w * scale for iid, w in weights_by_id.items()}
                defensive_alloc = max(0.0, pre_sum - sum(weights_by_id.values()))

        items: list[EodSignalItemV3] = []
        for iid in selected:
            row = row_by_id.get(iid, {})
            meta = inst_meta.get(iid)
            ref_price = _row_float(row, "close", _row_float(row, "adj_close", 1.0))
            direction: Literal["buy", "sell", "hold"] = (
                "hold" if iid in prior_holdings else "buy"
            )
            items.append(
                EodSignalItemV3(
                    signal_id=_signal_id(
                        spec.strategy_id, spec.version, signal_date, iid, direction
                    ),
                    instrument_id=iid,
                    ts_code=meta.ts_code if meta is not None else f"{iid:06d}",
                    name=meta.name if meta is not None else f"Instrument-{iid}",
                    direction=direction,
                    target_weight=round(weights_by_id.get(iid, 0.0), 6),
                    score=round(scores.get(iid, 0.0), 6),
                    rank=rank_by_id.get(iid, 9999),
                    reference_price=max(ref_price, 0.01),
                    is_one_word_limit=bool(row.get("is_one_word_limit", False)),
                    is_suspended=bool(row.get("is_suspended", False)),
                    has_recent_unlock_30d=bool(row.get("has_recent_unlock_30d", False)),
                    industry=ind_map.get(iid, "Unclassified"),
                )
            )
        if def_id is not None and defensive_alloc > _EPS:
            items.append(
                self._build_defensive_item(
                    spec=spec,
                    signal_date=signal_date,
                    def_id=def_id,
                    weight=defensive_alloc,
                    prior_holdings=prior_holdings,
                    inst_meta=inst_meta,
                )
            )
        elif def_id is not None and def_id in prior_holdings:
            meta = inst_meta.get(def_id)
            ref_price = self._load_latest_close(def_id, signal_date)
            items.append(
                EodSignalItemV3(
                    signal_id=_signal_id(
                        spec.strategy_id, spec.version, signal_date, def_id, "sell"
                    ),
                    instrument_id=def_id,
                    ts_code=meta.ts_code if meta is not None else f"{def_id:06d}",
                    name=meta.name if meta is not None else f"Instrument-{def_id}",
                    direction="sell",
                    target_weight=0.0,
                    score=0.0,
                    rank=9999,
                    reference_price=max(ref_price, 0.01),
                    is_one_word_limit=False,
                    is_suspended=False,
                    has_recent_unlock_30d=False,
                    industry=(
                        meta.etf_category
                        if meta is not None and meta.etf_category
                        else "DefensiveETF"
                    ),
                )
            )
        for iid in buffer_res.exited:
            row = row_by_id.get(iid, {})
            meta = inst_meta.get(iid)
            ref_price = _row_float(row, "close", _row_float(row, "adj_close", 1.0))
            items.append(
                EodSignalItemV3(
                    signal_id=_signal_id(
                        spec.strategy_id, spec.version, signal_date, iid, "sell"
                    ),
                    instrument_id=iid,
                    ts_code=meta.ts_code if meta is not None else f"{iid:06d}",
                    name=meta.name if meta is not None else f"Instrument-{iid}",
                    direction="sell",
                    target_weight=0.0,
                    score=round(scores.get(iid, 0.0), 6),
                    rank=rank_by_id.get(iid, 9999),
                    reference_price=max(ref_price, 0.01),
                    is_one_word_limit=bool(row.get("is_one_word_limit", False)),
                    is_suspended=bool(row.get("is_suspended", False)),
                    has_recent_unlock_30d=bool(row.get("has_recent_unlock_30d", False)),
                    industry=ind_map.get(iid, "Unclassified"),
                )
            )
        return tuple(items)

    def get_paper_auto_follow(self, account_id: str) -> PaperAutoFollowBinding | None:
        """Read Paper auto-follow binding after validating PAPER account identity."""
        account = self._account_journal.get_account(account_id)
        if account is None:
            raise AppNotFoundError(f"paper account not found: {account_id}")
        if account.kind is not AccountKind.PAPER:
            raise AppConflictError(f"account is not a PAPER account: {account_id}")
        return self._paper_store.get_auto_follow_binding(account_id)

    def configure_paper_auto_follow(
        self,
        *,
        account_id: str,
        strategy_id: str,
        auto_follow: bool,
        price_mode: PaperAutoFollowPriceMode = "next_open",
        slippage_bps: float = 2.0,
    ) -> PaperAutoFollowBinding:
        """Persist Paper auto-follow binding after validating PAPER account identity."""
        account = self._account_journal.get_account(account_id)
        if account is None:
            raise AppNotFoundError(f"paper account not found: {account_id}")
        if account.kind is not AccountKind.PAPER:
            raise AppConflictError(f"account is not a PAPER account: {account_id}")
        binding = PaperAutoFollowBinding(
            account_id=account_id,
            strategy_id=strategy_id,
            auto_follow=auto_follow,
            price_mode=price_mode,
            slippage_bps=slippage_bps,
            updated_at=self._clock_fn(),
        )
        return self._paper_store.upsert_auto_follow_binding(binding)

    def run_paper_auto_follow(
        self,
        *,
        account_id: str,
        trade_date: date,
    ) -> PaperAutoFollowRunReceipt:
        """Deterministically execute due target signals for one auto-follow account."""
        binding = self._paper_store.get_auto_follow_binding(account_id)
        if binding is None or not binding.auto_follow:
            return PaperAutoFollowRunReceipt(
                account_id=account_id,
                strategy_id=binding.strategy_id if binding is not None else "",
                trade_date=trade_date,
                session_id="",
                price_mode=binding.price_mode if binding is not None else "next_open",
                filled_count=0,
                deferred_count=0,
                rejected_count=0,
                skipped_reason="auto_follow_disabled",
            )
        account = self._account_journal.get_account(account_id)
        if account is None:
            raise AppNotFoundError(f"paper account not found: {account_id}")

        # Find latest signal package strictly before trade_date whose
        # intended_trade_date matches trade_date.
        pkg = self._signal_store.latest_for_strategy(
            binding.strategy_id,
            on_or_before=trade_date - timedelta(days=1),
        )
        session_id = f"auto-follow:{account_id}:{trade_date.isoformat()}"
        if pkg is None or pkg.intended_trade_date != trade_date:
            return PaperAutoFollowRunReceipt(
                account_id=account_id,
                strategy_id=binding.strategy_id,
                trade_date=trade_date,
                session_id=session_id,
                price_mode=binding.price_mode,
                filled_count=0,
                deferred_count=0,
                rejected_count=0,
                skipped_reason="no_due_signal_package",
            )

        now = self._clock_fn()
        existing_session = self._paper_store.get_session(session_id)
        if (
            existing_session is not None
            and existing_session.status is PaperSessionStatus.PAUSED
            and existing_session.pause_reason == _AUTO_FOLLOW_COMPLETED_REASON
        ):
            return PaperAutoFollowRunReceipt(
                account_id=account_id,
                strategy_id=binding.strategy_id,
                trade_date=trade_date,
                session_id=session_id,
                price_mode=binding.price_mode,
                filled_count=0,
                deferred_count=0,
                rejected_count=0,
                skipped_reason="already_executed",
            )
        if existing_session is None:
            session = PaperSession(
                session_id=session_id,
                account_id=account_id,
                strategy_id=f"auto:{binding.strategy_id}",
                trade_date=trade_date.isoformat(),
                status=PaperSessionStatus.RUNNING,
                revision=1,
                created_at=now,
                updated_at=now,
            )
            session = self._paper_store.create_session(session)
        else:
            session = existing_session

        prior_keys = {
            rec.idempotency_key for rec in self._paper_store.list_executions(session_id)
        }

        events = tuple(self._account_journal.list_events(account_id))
        snapshot = self._rebuilder.rebuild(
            account=account,
            events=events,
            as_of=trade_date.isoformat(),
        )
        current_qty = {
            int(p.instrument_id): int(p.quantity) for p in snapshot.positions
        }
        target_weights = {
            item.instrument_id: item.target_weight
            for item in pkg.items
            if item.target_weight > 0.0
        }
        all_iids = sorted(set(current_qty) | set(target_weights))
        if not all_iids:
            self._mark_session_completed(session)
            return PaperAutoFollowRunReceipt(
                account_id=account_id,
                strategy_id=binding.strategy_id,
                trade_date=trade_date,
                session_id=session_id,
                price_mode=binding.price_mode,
                filled_count=0,
                deferred_count=0,
                rejected_count=0,
                skipped_reason="no_target_positions",
            )

        bars = self._load_execution_bars(trade_date, all_iids)
        inst_meta = {
            row.instrument_id: row for row in self._control_store.list_instruments()
        }
        equity = self._estimate_auto_follow_equity(
            snapshot, current_qty, bars, binding.price_mode
        )
        sells, buys = self._plan_rebalance_orders(
            _RebalancePlanRequest(
                all_iids=all_iids,
                current_qty=current_qty,
                target_weights=target_weights,
                available_cash=float(snapshot.cash.available),
                equity=equity,
                bars=bars,
                inst_meta=inst_meta,
                binding=binding,
            )
        )
        # Skip any order leg already recorded before an interrupted run.
        sells = [
            (iid, qty)
            for iid, qty in sells
            if _auto_order_idem(session_id, "sell", iid, binding.price_mode)
            not in prior_keys
        ]
        buys = [
            (iid, qty)
            for iid, qty in buys
            if _auto_order_idem(session_id, "buy", iid, binding.price_mode)
            not in prior_keys
        ]
        filled, deferred, rejected = self._execute_planned_orders(
            session_id=session_id,
            binding=binding,
            pkg_signal_date=pkg.signal_date,
            trade_date=trade_date,
            order_batches=(("sell", sells), ("buy", buys)),
            bars=bars,
            inst_meta=inst_meta,
        )
        self._mark_session_completed(session)
        return PaperAutoFollowRunReceipt(
            account_id=account_id,
            strategy_id=binding.strategy_id,
            trade_date=trade_date,
            session_id=session_id,
            price_mode=binding.price_mode,
            filled_count=filled,
            deferred_count=deferred,
            rejected_count=rejected,
        )

    def _mark_session_completed(self, session: PaperSession) -> None:
        if session.status is not PaperSessionStatus.RUNNING:
            return
        paused = session.pause(
            updated_at=self._clock_fn(),
            reason=_AUTO_FOLLOW_COMPLETED_REASON,
        )
        self._paper_store.update_session(
            paused,
            expected_revision=session.revision,
            mutation=PaperSessionMutation(
                session_id=session.session_id,
                idempotency_key=f"complete:{session.session_id}",
                action="pause",
                request_hash=sha256(
                    f"complete:{session.session_id}".encode()
                ).hexdigest(),
                resulting_session=paused,
            ),
        )

    @staticmethod
    def _estimate_auto_follow_equity(
        snapshot: PortfolioSnapshot,
        current_qty: dict[int, int],
        bars: dict[int, _ExecBar],
        price_mode: PaperAutoFollowPriceMode,
    ) -> float:
        cost_by_iid = {
            int(p.instrument_id): float(p.average_cost) for p in snapshot.positions
        }
        equity = float(snapshot.cash.available)
        for iid, qty in current_qty.items():
            bar = bars.get(iid)
            px = (
                _pick_bar_price(bar, price_mode)
                if bar is not None
                else cost_by_iid.get(iid, 0.0)
            )
            if px <= 0.0:
                px = cost_by_iid.get(iid, 0.0)
            equity += qty * px
        return equity

    @staticmethod
    def _plan_rebalance_orders(
        plan: _RebalancePlanRequest,
    ) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
        sells: list[tuple[int, int]] = []
        raw_buys: list[tuple[int, int, float, int, bool]] = []
        slip = plan.binding.slippage_bps / 10_000.0
        projected_cash = plan.available_cash

        for iid in plan.all_iids:
            bar = plan.bars.get(iid)
            if bar is None:
                continue
            ref_px = _pick_bar_price(bar, plan.binding.price_mode)
            if ref_px <= 0.0:
                continue
            meta = plan.inst_meta.get(iid)
            is_etf = meta is not None and meta.asset_class == "etf"
            lot, _ = board_lot_step(
                instrument_code=meta.ts_code if meta is not None else "",
                board=meta.board if meta is not None else None,
            )
            cur = plan.current_qty.get(iid, 0)
            tgt_w = plan.target_weights.get(iid, 0.0)
            xfer_rate = 0.0 if is_etf else _STOCK_TRANSFER_FEE
            buy_unit_cost = ref_px * (1.0 + slip + _STOCK_COMMISSION_RATE + xfer_rate)
            if tgt_w > 0.0:
                raw_tgt_qty = int((plan.equity * tgt_w) // max(buy_unit_cost, _EPS))
                tgt_qty = (raw_tgt_qty // lot) * lot
            else:
                tgt_qty = 0
            delta = tgt_qty - cur
            if delta < 0:
                sell_qty = abs(delta)
                sells.append((iid, sell_qty))
                sell_px = ref_px * max(0.0, 1.0 - slip)
                gross_proceeds = sell_qty * sell_px
                comm = max(
                    0.0 if is_etf else _STOCK_MIN_COMMISSION,
                    gross_proceeds * _STOCK_COMMISSION_RATE,
                )
                tax = 0.0 if is_etf else gross_proceeds * _STOCK_STAMP_DUTY
                xfer = 0.0 if is_etf else gross_proceeds * _STOCK_TRANSFER_FEE
                projected_cash += max(0.0, gross_proceeds - comm - tax - xfer)
            elif delta >= lot:
                raw_buys.append((iid, (delta // lot) * lot, ref_px, lot, is_etf))

        buys: list[tuple[int, int]] = []
        for iid, desired_qty, ref_px, lot, is_etf in raw_buys:
            buy_px = ref_px * (1.0 + slip)
            min_comm = 0.0 if is_etf else _STOCK_MIN_COMMISSION
            rate = _STOCK_COMMISSION_RATE + (0.0 if is_etf else _STOCK_TRANSFER_FEE)
            # Cap desired_qty to what projected_cash can genuinely fund after fees.
            affordable_qty = desired_qty
            while affordable_qty >= lot:
                gross = affordable_qty * buy_px
                fee = max(min_comm, gross * _STOCK_COMMISSION_RATE) + (
                    0.0 if is_etf else gross * _STOCK_TRANSFER_FEE
                )
                total_need = gross + fee
                if total_need <= projected_cash + 1e-9:
                    projected_cash -= total_need
                    buys.append((iid, affordable_qty))
                    break
                # Step down by lots rather than looping one lot at a time.
                max_gross = max(0.0, (projected_cash - min_comm) / (1.0 + rate))
                next_qty = (int(max_gross // max(buy_px, _EPS)) // lot) * lot
                affordable_qty = (
                    min(affordable_qty - lot, next_qty)
                    if next_qty < affordable_qty
                    else affordable_qty - lot
                )
        return sells, buys

    def _execute_planned_orders(
        self,
        *,
        session_id: str,
        binding: PaperAutoFollowBinding,
        pkg_signal_date: date,
        trade_date: date,
        order_batches: tuple[tuple[str, list[tuple[int, int]]], ...],
        bars: dict[int, _ExecBar],
        inst_meta: dict[int, InstrumentMasterRow],
    ) -> tuple[int, int, int]:
        settlement_date = self._next_session_date(trade_date).isoformat()
        ref_field = "vwap" if binding.price_mode == "next_vwap" else "open"
        decision_at = datetime(
            pkg_signal_date.year,
            pkg_signal_date.month,
            pkg_signal_date.day,
            16,
            0,
            tzinfo=_SHANGHAI,
        ).astimezone(UTC)
        execution_at = datetime(
            trade_date.year,
            trade_date.month,
            trade_date.day,
            15,
            5,
            tzinfo=_SHANGHAI,
        ).astimezone(UTC)

        filled = 0
        deferred = 0
        rejected = 0
        for side, orders in order_batches:
            for iid, qty in orders:
                bar = bars.get(iid)
                if bar is None or qty <= 0:
                    continue
                meta = inst_meta.get(iid)
                is_etf = meta is not None and meta.asset_class == "etf"
                lot, is_star = board_lot_step(
                    instrument_code=meta.ts_code if meta is not None else "",
                    board=meta.board if meta is not None else None,
                )
                idem = _auto_order_idem(session_id, side, iid, binding.price_mode)
                cmd = OperatePaperOrderCommand(
                    session_id=session_id,
                    idempotency_key=idem,
                    order_id=f"ord:{sha256(idem.encode()).hexdigest()[:16]}",
                    instrument_id=iid,
                    side=side,
                    order_type="market",
                    quantity=qty,
                    price=None,
                    trade_date=trade_date.isoformat(),
                    settlement_date=settlement_date,
                    decision_at=decision_at,
                    execution_at=execution_at,
                    market=PaperMarketSnapshotInput(
                        dataset_id="etf_daily" if is_etf else "equity_daily",
                        source="lake_v2",
                        source_snapshot_id=f"lake-v2:{trade_date.isoformat()}",
                        observed_at=execution_at,
                        publication_cutoff=execution_at,
                        open=bar.open,
                        high=bar.high,
                        low=bar.low,
                        close=bar.close,
                        prev_close=bar.prev_close,
                        volume=bar.volume,
                        amount=bar.amount,
                        is_suspended=bar.is_suspended,
                        limit_up=bar.limit_up,
                        limit_down=bar.limit_down,
                    ),
                    rules=PaperInstrumentRulesInput(
                        asset_class="etf" if is_etf else "stock",
                        exchange=meta.exchange if meta is not None else "SSE",
                        tick_size=0.001 if is_etf else 0.01,
                        lot_size=lot,
                        board_segment="star" if is_star else "main",
                        settlement_cycle=0 if is_etf else 1,
                        commission_rate=0.0003,
                        min_commission=0.0 if is_etf else 5.0,
                        stamp_duty_rate=0.0 if is_etf else 0.0005,
                        transfer_fee_rate=0.0 if is_etf else 0.00001,
                    ),
                    assumption=PaperFillAssumptionInput(
                        assumption_id=f"auto-follow-{binding.price_mode}",
                        version=1,
                        reference_price_field=ref_field,
                        slippage_bps=binding.slippage_bps,
                    ),
                )
                receipt = self._operate_paper.execute(cmd)
                status = receipt.execution.reality_status
                if status == "filled":
                    filled += 1
                elif status == "deferred":
                    deferred += 1
                else:
                    rejected += 1
        return filled, deferred, rejected

    def _next_session_date(self, day: date) -> date:
        try:
            return self._control_store.next_trading_day(day)
        except LookupError:
            nxt = day + timedelta(days=1)
            while nxt.weekday() >= _WEEKEND_WEEKDAY:
                nxt += timedelta(days=1)
            return nxt

    def _load_execution_bars(
        self,
        trade_date: date,
        instrument_ids: list[int],
    ) -> dict[int, _ExecBar]:
        clock = QueryClock.post_close(trade_date)
        bars: dict[int, _ExecBar] = {}
        for dataset in ("equity_daily", "etf_daily"):
            df = self._lake_query.query(
                dataset,
                clock=clock,
                start_date=trade_date,
                end_date=trade_date,
                instrument_ids=instrument_ids,
            )
            if df.is_empty():
                continue
            for row in df.iter_rows(named=True):
                iid = int(row["instrument_id"])
                close_p = float(row.get("close") or 0.0)
                open_p = float(row.get("open") or close_p)
                vol = float(row.get("volume") or 0.0)
                amt = float(row.get("amount") or 0.0)
                raw_lu = row.get("limit_up")
                raw_ld = row.get("limit_down")
                bars[iid] = _ExecBar(
                    open=open_p,
                    high=float(row.get("high") or max(open_p, close_p)),
                    low=float(row.get("low") or min(open_p, close_p)),
                    close=close_p,
                    prev_close=float(row.get("pre_close") or open_p),
                    volume=vol,
                    amount=amt,
                    is_suspended=bool(row.get("is_suspended", False)),
                    limit_up=float(raw_lu) if raw_lu is not None else None,
                    limit_down=float(raw_ld) if raw_ld is not None else None,
                )
        return bars


def _empty_package(
    *,
    spec: StrategySpecV3,
    signal_date: date,
    intended_trade_date: date,
    now: datetime,
    regime_active: bool,
    regime_note: str,
) -> EodSignalPackageV3:
    return EodSignalPackageV3(
        package_id=_package_id(spec.strategy_id, spec.version, signal_date),
        strategy_id=spec.strategy_id,
        strategy_version=spec.version,
        strategy_name=spec.name,
        signal_date=signal_date,
        intended_trade_date=intended_trade_date,
        spec_hash=spec.spec_hash,
        created_at=now,
        items=(),
        regime_active=regime_active,
        regime_note=regime_note,
    )


def _evaluate_regime_overlay(
    panel: pl.DataFrame,
    *,
    spec: StrategySpecV3,
    signal_date: date,
) -> str | None:
    if (
        spec.regime.breadth_min_pct is None and spec.regime.benchmark_ma_window is None
    ) or "close" not in panel.columns:
        return None
    hist = panel.filter(pl.col("trade_date") <= signal_date)
    if hist.is_empty():
        return None
    if spec.regime.breadth_min_pct is not None:
        with_ma = hist.sort(["instrument_id", "trade_date"]).with_columns(
            pl.col("close")
            .rolling_mean(window_size=20, min_samples=5)
            .over("instrument_id")
            .alias("__ma20__")
        )
        day_b = with_ma.filter(
            (pl.col("trade_date") == signal_date)
            & pl.col(TRADABLE_MASK_COL).fill_null(False)
            & pl.col("__ma20__").is_not_null()
            & pl.col("close").is_not_null()
        )
        if not day_b.is_empty():
            above = int(day_b.filter(pl.col("close") > pl.col("__ma20__")).height)
            breadth_pct = (above / day_b.height) * 100.0
            if breadth_pct < spec.regime.breadth_min_pct:
                return (
                    f"breadth_below_min:{breadth_pct:.1f}"
                    f"<{spec.regime.breadth_min_pct:.1f}"
                )
    if spec.regime.benchmark_ma_window is not None:
        win = spec.regime.benchmark_ma_window
        idx_df = (
            hist.group_by("trade_date")
            .agg(pl.col("close").mean().alias("idx_close"))
            .sort("trade_date")
            .tail(win)
        )
        if idx_df.height >= win:
            vals = [float(v) for v in idx_df["idx_close"].to_list() if v is not None]
            if len(vals) >= win and vals[-1] < (sum(vals) / len(vals)):
                return f"benchmark_below_ma{win}"
    return None


def _compute_target_weights(
    *,
    selected: tuple[int, ...],
    scores: dict[int, float],
    panel: pl.DataFrame,
    signal_date: date,
    spec: StrategySpecV3,
    prior_weights: dict[int, float] | None = None,
    industry_map: dict[int, str] | None = None,
) -> dict[int, float]:
    if not selected:
        return {}
    investable = max(0.0, 1.0 - spec.allocation.cash_target)
    method = spec.allocation.allocation_method
    raw_weights: dict[int, float]

    if method == "cvxpy_turnover_penalized":
        return _compute_cvxpy_turnover_weights(
            selected=selected,
            scores=scores,
            panel=panel,
            signal_date=signal_date,
            spec=spec,
            prior_weights=prior_weights or {},
            industry_map=industry_map or {},
        )
    if method == "risk_parity" and "close" in panel.columns:
        raw_weights = _compute_risk_parity_weights(
            selected=selected,
            panel=panel,
            signal_date=signal_date,
            cash_target=spec.allocation.cash_target,
        )
    elif method == "inverse_vol" and "close" in panel.columns:
        raw_weights = _compute_inverse_vol_weights(
            selected=selected,
            panel=panel,
            signal_date=signal_date,
            cash_target=spec.allocation.cash_target,
        )
    elif method == "score_weight":
        vals = [scores.get(iid, 0.0) for iid in selected]
        shift = -min(vals) + 1.0 if min(vals) <= 0.0 else 0.0
        pos = [v + shift for v in vals]
        total_s = sum(pos)
        raw_weights = (
            {
                iid: (p / total_s) * investable
                for iid, p in zip(selected, pos, strict=True)
            }
            if total_s > _EPS
            else {iid: investable / len(selected) for iid in selected}
        )
    else:
        raw_weights = {iid: investable / len(selected) for iid in selected}

    # Enforce max_single_weight cap iteratively.
    cap = spec.allocation.max_single_weight
    return {iid: min(cap, max(0.0, w)) for iid, w in raw_weights.items()}


def _compute_cvxpy_turnover_weights(
    *,
    selected: tuple[int, ...],
    scores: dict[int, float],
    panel: pl.DataFrame,
    signal_date: date,
    spec: StrategySpecV3,
    prior_weights: dict[int, float],
    industry_map: dict[int, str],
) -> dict[int, float]:
    investable = max(0.0, 1.0 - spec.allocation.cash_target)
    n = len(selected)
    close_mat = np.empty((0, n), dtype=np.float64)
    if "close" in panel.columns:
        sub = (
            panel.filter(
                (pl.col("trade_date") <= signal_date)
                & pl.col("instrument_id").is_in(list(selected))
            )
            .select("trade_date", "instrument_id", "close")
            .sort("trade_date")
        )
        if not sub.is_empty():
            pivoted = (
                sub.pivot(values="close", index="trade_date", on="instrument_id")
                .sort("trade_date")
                .tail(61)
            )
            col_names = [str(iid) for iid in selected]
            cols_arr: list[np.ndarray] = []
            for cname in col_names:
                if cname in pivoted.columns:
                    cols_arr.append(
                        pivoted[cname]
                        .cast(pl.Float64, strict=False)
                        .fill_null(float("nan"))
                        .to_numpy()
                    )
                else:
                    cols_arr.append(np.full(pivoted.height, np.nan, dtype=np.float64))
            close_mat = np.column_stack(cols_arr)
    cov = estimate_causal_covariance(close_mat)
    industries = tuple(industry_map.get(iid) or None for iid in selected)
    res = solve_turnover_penalized_weights(
        TurnoverOptimizationInput(
            instrument_ids=tuple(int(iid) for iid in selected),
            scores=tuple(float(scores.get(iid, 0.0)) for iid in selected),
            covariance=cov,
            current_weights=tuple(
                float(prior_weights.get(iid, 0.0)) for iid in selected
            ),
            industries=industries,
            cash_target=max(0.0, 1.0 - investable),
            max_single_weight=spec.allocation.max_single_weight,
            min_weight=spec.allocation.min_weight,
            max_industry_weight=spec.allocation.max_industry_weight,
            turnover_penalty_lambda=spec.allocation.turnover_penalty_lambda,
            source_snapshot_id=f"wave2:{spec.strategy_id}:{signal_date.isoformat()}",
        )
    )
    return {
        iid: float(w)
        for iid, w in zip(selected, res.weights, strict=True)
        if float(w) > _EPS
    }


def _compute_realized_portfolio_vol_annual(
    *,
    weights_by_id: dict[int, float],
    panel: pl.DataFrame,
    signal_date: date,
) -> float:
    active_ids = [iid for iid, w in weights_by_id.items() if w > _EPS]
    if not active_ids or "close" not in panel.columns:
        return 0.0
    w_vec = np.asarray([weights_by_id[iid] for iid in active_ids], dtype=np.float64)
    sub = (
        panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(active_ids)
        )
        .select("trade_date", "instrument_id", "close")
        .sort("trade_date")
    )
    if sub.is_empty():
        return 0.0
    pivoted = (
        sub.pivot(values="close", index="trade_date", on="instrument_id")
        .sort("trade_date")
        .tail(21)
    )
    if pivoted.height < _MIN_COV_OBSERVATIONS + 1:
        return 0.0
    cols_arr: list[np.ndarray] = []
    for iid in active_ids:
        cname = str(iid)
        if cname in pivoted.columns:
            cols_arr.append(
                pivoted[cname]
                .cast(pl.Float64, strict=False)
                .fill_null(float("nan"))
                .to_numpy()
            )
        else:
            cols_arr.append(np.full(pivoted.height, np.nan, dtype=np.float64))
    close_win = np.column_stack(cols_arr)
    prev = close_win[:-1]
    curr = close_win[1:]
    valid = np.isfinite(prev) & np.isfinite(curr) & (prev > _EPS)
    if int(np.count_nonzero(np.any(valid, axis=1))) < _MIN_COV_OBSERVATIONS:
        return 0.0
    rets = np.where(valid, (curr - prev) / np.where(valid, prev, 1.0), 0.0)
    port_rets = rets @ w_vec
    daily_std = float(np.std(port_rets, ddof=1))
    if not math.isfinite(daily_std) or daily_std <= _EPS:
        return 0.0
    return daily_std * math.sqrt(TRADING_DAYS_PER_YEAR)


def _compute_risk_parity_weights(
    *,
    selected: tuple[int, ...],
    panel: pl.DataFrame,
    signal_date: date,
    cash_target: float,
) -> dict[int, float]:
    sub = (
        panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(list(selected))
        )
        .select("trade_date", "instrument_id", "close")
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            (
                pl.col("close") / pl.col("close").shift(1).over("instrument_id") - 1.0
            ).alias("ret")
        )
        .drop_nulls("ret")
    )
    pivoted = sub.pivot(values="ret", index="trade_date", on="instrument_id").sort(
        "trade_date"
    )
    col_names = [str(iid) for iid in selected]
    present = [c for c in col_names if c in pivoted.columns]
    n = len(selected)
    if len(present) == n and pivoted.height >= _MIN_COV_OBSERVATIONS:
        mat = pivoted.select(col_names).fill_null(0.0).to_numpy().astype(np.float64)
        cov = np.atleast_2d(np.cov(mat, rowvar=False))
        cov = cov + np.eye(n, dtype=np.float64) * 1e-6
    else:
        cov = np.eye(n, dtype=np.float64) * 0.04
    frame = pl.DataFrame({"instrument_id": list(selected)})
    allocated = RiskParityAllocator(
        cash_target=cash_target,
        covariance=tuple(tuple(float(v) for v in row) for row in cov.tolist()),
    ).allocate(frame)
    return {
        int(row["instrument_id"]): float(row["weight"])
        for row in allocated.iter_rows(named=True)
    }


def _compute_inverse_vol_weights(
    *,
    selected: tuple[int, ...],
    panel: pl.DataFrame,
    signal_date: date,
    cash_target: float,
) -> dict[int, float]:
    sub = (
        panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(list(selected))
        )
        .select("trade_date", "instrument_id", "close")
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            (
                pl.col("close") / pl.col("close").shift(1).over("instrument_id") - 1.0
            ).alias("ret")
        )
        .drop_nulls("ret")
        .group_by("instrument_id")
        .agg(pl.col("ret").tail(20).std().alias("volatility"))
    )
    vol_map = {
        int(r["instrument_id"]): float(r["volatility"])
        for r in sub.iter_rows(named=True)
        if r["volatility"] is not None
        and math.isfinite(float(r["volatility"]))
        and float(r["volatility"]) > _EPS
    }
    frame = pl.DataFrame(
        {
            "instrument_id": list(selected),
            "volatility": [vol_map.get(iid, 0.02) for iid in selected],
        }
    )
    allocated = InverseVolAllocator(cash_target=cash_target).allocate(frame)
    return {
        int(row["instrument_id"]): float(row["weight"])
        for row in allocated.iter_rows(named=True)
    }


def _auto_order_idem(
    session_id: str,
    side: str,
    instrument_id: int,
    price_mode: PaperAutoFollowPriceMode,
) -> str:
    return f"auto:{session_id}:{side}:{instrument_id}:{price_mode}"


def _row_float(row: dict[str, object], key: str, default: float) -> float:
    raw = row.get(key)
    if raw is None:
        return default
    return float(cast(float | int | str, raw))


def _pick_bar_price(
    bar: _ExecBar,
    price_mode: PaperAutoFollowPriceMode,
) -> float:
    if price_mode == "next_vwap" and bar.volume > 0.0 and bar.amount > 0.0:
        return bar.amount / bar.volume
    return bar.open if bar.open > 0.0 else bar.close


def _package_id(strategy_id: str, version: int, signal_date: date) -> str:
    digest = sha256(
        f"{strategy_id}\x00{version}\x00{signal_date.isoformat()}".encode()
    ).hexdigest()[:16]
    return f"eod-sig-v3:{signal_date.isoformat()}:{digest}"


def _signal_id(
    strategy_id: str,
    strategy_version: int,
    signal_date: date,
    instrument_id: int,
    direction: str,
) -> str:
    digest = sha256(
        f"{strategy_id}\x00{strategy_version}\x00{signal_date.isoformat()}\x00{instrument_id}\x00{direction}".encode()
    ).hexdigest()[:16]
    return f"sig-v3:{digest}"


def _resolve_signal_lookback_and_deps(
    spec: StrategySpecV3,
    *,
    expr_lookback: int,
    expr_deps: tuple[str, ...],
) -> tuple[int, tuple[str, ...]]:
    min_lookback = (
        60
        if spec.allocation.allocation_method
        in {"risk_parity", "cvxpy_turnover_penalized"}
        else 20
    )
    if spec.regime.target_vol_annual is not None:
        min_lookback = max(min_lookback, 25)
    if spec.regime.benchmark_ma_window is not None:
        min_lookback = max(min_lookback, spec.regime.benchmark_ma_window)
    lookback = max(expr_lookback, min_lookback)
    deps_list = list(expr_deps)
    if (
        spec.universe.min_market_cap is not None
        or spec.universe.max_market_cap is not None
    ):
        deps_list.append("eq.total_mv")
    for rule in spec.alpha.filter_rules:
        col = rule.column.strip()
        if col.startswith(("eq.", "fin.", "etf.", "macro.")):
            deps_list.append(col)
    return lookback, tuple(dict.fromkeys(deps_list))


def _project_strategy_proxy_returns(
    *,
    strategy_ids: tuple[str, ...],
    weights_by_strat: dict[str, dict[int, float]],
    pivoted: pl.DataFrame,
) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for sid in strategy_ids:
        w_map = weights_by_strat.get(sid)
        if not w_map:
            out[sid] = []
            continue
        acc = np.zeros(pivoted.height, dtype=np.float64)
        for iid, weight in w_map.items():
            col_name = str(iid)
            if col_name in pivoted.columns:
                col_vals = (
                    pivoted[col_name]
                    .cast(pl.Float64, strict=False)
                    .fill_null(0.0)
                    .to_numpy()
                )
                acc += weight * col_vals
        out[sid] = [float(x) for x in acc.tolist()]
    return out


def _extract_netting_weight_maps(
    req: NettedPortfolioPackageRequest,
) -> tuple[
    dict[str, dict[int, float]],
    dict[str, dict[int, float]],
    dict[int, EodSignalItemV3],
    dict[int, float],
]:
    strategy_targets: dict[str, dict[int, float]] = {}
    strategy_currents: dict[str, dict[int, float]] = {}
    sample_item_by_iid: dict[int, EodSignalItemV3] = {}
    weighted_scores: dict[int, float] = {}

    for sid, w_s in req.member_weights.items():
        pkg = req.member_packages.get(sid)
        tgt: dict[int, float] = {}
        if pkg is not None:
            for item in pkg.items:
                sample_item_by_iid.setdefault(item.instrument_id, item)
                if item.target_weight > 0.0:
                    tgt[item.instrument_id] = item.target_weight
                    weighted_scores[item.instrument_id] = (
                        weighted_scores.get(item.instrument_id, 0.0) + w_s * item.score
                    )
        strategy_targets[sid] = tgt

        prior = req.prior_packages.get(sid)
        cur: dict[int, float] = {}
        if prior is not None:
            for item in prior.items:
                sample_item_by_iid.setdefault(item.instrument_id, item)
                if item.target_weight > 0.0:
                    cur[item.instrument_id] = item.target_weight
        strategy_currents[sid] = cur
    return strategy_targets, strategy_currents, sample_item_by_iid, weighted_scores


def _netted_direction(
    target_net_weight: float, net_delta_weight: float
) -> Literal["buy", "sell", "hold"]:
    if target_net_weight <= _EPS or net_delta_weight < -_WEIGHT_DELTA_TOL:
        return "sell"
    if net_delta_weight > _WEIGHT_DELTA_TOL:
        return "buy"
    return "hold"


def build_netted_portfolio_package(
    req: NettedPortfolioPackageRequest,
) -> tuple[EodSignalPackageV3, StrategyPortfolioNettingResult]:
    """Assemble a unified cross-strategy netted EodSignalPackageV3 for a portfolio."""
    strategy_targets, strategy_currents, sample_by_iid, weighted_scores = (
        _extract_netting_weight_maps(req)
    )
    netting = net_strategy_targets(
        member_weights=req.member_weights,
        strategy_target_weights=strategy_targets,
        strategy_current_weights=strategy_currents,
        total_capital_cny=req.total_capital_cny,
    )

    synthetic_sid = f"portfolio:{req.portfolio.portfolio_id}"
    ranked_iids = sorted(
        (d.instrument_id for d in netting.symbol_details if d.target_net_weight > _EPS),
        key=lambda iid: (-netting.net_target_weights.get(iid, 0.0), iid),
    )
    rank_map = {iid: idx + 1 for idx, iid in enumerate(ranked_iids)}

    items: list[EodSignalItemV3] = []
    for detail in netting.symbol_details:
        iid = detail.instrument_id
        if detail.target_net_weight <= _EPS and detail.current_net_weight <= _EPS:
            continue
        direction = _netted_direction(detail.target_net_weight, detail.net_delta_weight)
        sample = sample_by_iid.get(iid)
        meta = req.inst_meta.get(iid)
        ts_code = (
            sample.ts_code
            if sample is not None
            else (meta.ts_code if meta is not None else f"{iid:06d}")
        )
        name = (
            sample.name
            if sample is not None
            else (meta.name if meta is not None else f"Instrument-{iid}")
        )
        industry = (
            sample.industry
            if sample is not None and sample.industry
            else req.industry_map.get(iid, "Unclassified")
        )
        items.append(
            EodSignalItemV3(
                signal_id=_signal_id(synthetic_sid, 1, req.signal_date, iid, direction),
                instrument_id=iid,
                ts_code=ts_code,
                name=name,
                direction=direction,
                target_weight=round(detail.target_net_weight, 6),
                score=round(weighted_scores.get(iid, 0.0), 6),
                rank=rank_map.get(iid, 9999),
                reference_price=max(
                    sample.reference_price if sample is not None else 1.0, 0.01
                ),
                is_one_word_limit=(
                    sample.is_one_word_limit if sample is not None else False
                ),
                is_suspended=sample.is_suspended if sample is not None else False,
                has_recent_unlock_30d=(
                    sample.has_recent_unlock_30d if sample is not None else False
                ),
                industry=industry,
            )
        )

    pkg = EodSignalPackageV3(
        package_id=_package_id(synthetic_sid, 1, req.signal_date),
        strategy_id=synthetic_sid,
        strategy_version=1,
        strategy_name=req.portfolio.name,
        signal_date=req.signal_date,
        intended_trade_date=req.intended_trade_date,
        spec_hash=(
            f"strategy-portfolio:{req.portfolio.portfolio_id}:"
            f"{req.portfolio.weighting_mode}"
        ),
        created_at=req.now,
        items=tuple(items),
        regime_active=True,
        regime_note=(
            f"netted_portfolio|gross={netting.gross_turnover:.4f}"
            f"|net={netting.net_turnover:.4f}"
            f"|saved_cny={netting.netting_saved_cny:.2f}"
        ),
    )
    return pkg, netting
