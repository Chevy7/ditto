"""Wave 2 post-close Active strategy signal generation and Paper auto-follow."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from types import MappingProxyType
from typing import Final, Literal, cast
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
from ditto_backtest.vectorized.models import TRADING_DAYS_PER_YEAR
from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    LakeCatalogStore,
)
from ditto_data.lake.dividends import (
    ImplementedDividendRecord,
    load_implemented_statutory_dividends,
)
from ditto_data.lake.lineage import (
    build_dataset_lineage_summary,
    expand_dataset_hard_dependencies,
    snapshot_dataset_generations,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market import adjusted_closes
from ditto_data.services.lake_market_lookup import (
    load_close_prices_on,
    load_industry_map,
)
from ditto_data.services.market_types import AdjType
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
from ditto_features.expression.aliases import normalize_dsl_column_name
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.panel.etf_price_limits import etf_price_limits
from ditto_features.panel.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_features.panel.pipeline import (
    PreprocessConfig,
    apply_factor_preprocessing,
)
from ditto_features.panel.strategy_dependencies import (
    extract_strategy_ast_datasets,
)
from ditto_features.panel.tradable_mask import (
    TRADABLE_MASK_COL,
    TradableMaskConfig,
    apply_tradable_mask,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.microstructure import (
    InstrumentMicrostructure,
    resolve_instrument_microstructure,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_platform.foundation import logger
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventJournalPort,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    PortfolioSnapshot,
    resolve_effective_events,
)
from ditto_portfolio.accounting.account import AccountView
from ditto_portfolio.accounting.cash import CashBook
from ditto_portfolio.accounting.dividend_tax import (
    AssetTaxClass,
    ExDateDistributionInput,
    StatutoryDividendEvent,
    apply_ex_date_distribution_to_lots,
    compute_fifo_sell_dividend_tax,
    replay_account_lots_with_dividends,
)
from ditto_portfolio.rebalancing.turnover_optimizer import (
    TurnoverOptimizationInput,
    estimate_causal_covariance,
    extract_causal_return_scenarios,
    solve_turnover_penalized_weights,
)
from ditto_portfolio.strategy_portfolio_netting import (
    StrategyPortfolioNettingResult,
    compute_strategy_member_weights,
    net_strategy_targets,
)
from ditto_risk.continuous_gate import (
    ContinuousRiskGate,
    DailyRiskInput,
    RiskGateContext,
)
from ditto_risk.exposure.checks import IndustryConcentrationPreCheck
from ditto_risk.kill_switch import (
    KillSwitchDecision,
    KillSwitchLevel,
    KillSwitchPolicy,
)
from ditto_strategy.decision_core import (
    DEFAULT_RISK_PARITY_LOOKBACK,
    CoreAllocationMethod,
    TargetDiffExecutionPlannerStage,
    TargetDiffPlanRequest,
    TradeFeeConfig,
    clamp_target_weights,
    compute_raw_allocation_weights,
    compute_risk_parity_weights,
    historical_stamp_duty_rate,
    historical_transfer_fee_rate,
)
from ditto_strategy.macro_regime import MacroRegimeEvaluator, MacroRegimeSnapshot
from ditto_strategy.specs.buffer import apply_buffer_selection, rank_scores
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.portfolio_store import (
    StrategyPortfolio,
    StrategyPortfolioStorePort,
)
from ditto_strategy.specs.screener import (
    apply_filter_rules,
    apply_market_cap_bounds,
)
from ditto_strategy.specs.store import (
    EodDataLineageSummary,
    EodSignalItem,
    EodSignalPackage,
    EodSignalStorePort,
    StrategySpecStorePort,
)

from ditto_application.contracts.paper import (
    PaperFillAssumptionInput,
    PaperInstrumentRulesInput,
    PaperMarketSnapshotInput,
)
from ditto_application.exceptions import AppConflictError, AppNotFoundError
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
    "carry_forward_signal_package",
    "default_wave2_kill_switch_policy",
    "is_strategy_rebalance_due",
    "spec_to_mask_config",
    "spec_to_preprocess_config",
]

_SHANGHAI: Final = ZoneInfo("Asia/Shanghai")
_APRIL_MONTH: Final[int] = 4
_WEEKEND_WEEKDAY: Final[int] = 5
_AUTO_FOLLOW_COMPLETED_REASON: Final[str] = "auto_follow_completed"
_STOCK_COMMISSION_RATE: Final[float] = 0.0003
_STOCK_MIN_COMMISSION: Final[float] = 5.0
_MIN_COV_OBSERVATIONS: Final[int] = 5
_RISK_ON_MIN_SAMPLES: Final[int] = 5
_BIWEEKLY_DAYS: Final[int] = 10
_EPS: Final[float] = 1e-12
_WEIGHT_DELTA_TOL: Final[float] = 1e-6


@dataclass(frozen=True, slots=True)
class NettedPortfolioPackageRequest:
    """Bundled inputs for assembling a cross-strategy netted EodSignalPackage."""

    portfolio: StrategyPortfolio
    member_weights: dict[str, float]
    member_packages: dict[str, EodSignalPackage]
    prior_packages: dict[str, EodSignalPackage | None]
    signal_date: date
    intended_trade_date: date
    now: datetime
    inst_meta: dict[int, InstrumentMasterRow]
    industry_map: dict[int, str]
    total_capital_cny: float = 1_000_000.0


@dataclass(frozen=True, slots=True)
class Wave2AutomationStores:
    """Persisted store bundle consumed by Wave2EodSignalAutomation."""

    strategy_store: StrategySpecStorePort
    signal_store: EodSignalStorePort
    reference_store: ReferenceReaderPort
    paper_store: PaperSessionStorePort
    account_journal: AccountEventJournalPort
    portfolio_store: StrategyPortfolioStorePort | None = None
    catalog_store: LakeCatalogStore | None = None
    member_returns_loader: (
        Callable[[tuple[str, ...], date, int], dict[str, list[float]]] | None
    ) = None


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


def _limit_number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _bar_price_limits(
    dataset: str,
    row: dict[str, object],
    *,
    master_limit_pct: float | None = None,
) -> tuple[float | None, float | None]:
    """
    Exchange limit prices for one lake bar.

    Both ``eq_bar_daily`` and ``etf_bar_daily`` persist ``up_limit``/``down_limit``;
    ETF bars without persisted limits fall back to the shared ``etf_price_limits``
    rule with ``master_limit_pct`` from ``reference.etf_profile``.
    """
    up_lim = _limit_number(row.get("up_limit"))
    down_lim = _limit_number(row.get("down_limit"))
    if dataset == "eq_bar_daily" or (up_lim is not None and down_lim is not None):
        return up_lim, down_lim
    pre_close = _limit_number(row.get("pre_close"))
    if pre_close is None:
        return None, None
    return etf_price_limits(pre_close, row.get("price_limit_rate"), master_limit_pct)


@dataclass(frozen=True, slots=True)
class _RebalancePlanRequest:
    """Bundled inputs for mechanical Paper auto-follow order planning."""

    all_iids: list[int]
    current_qty: dict[int, int]
    available_qty: dict[int, int]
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
    generated_packages: tuple[EodSignalPackage, ...]
    paper_receipts: tuple[PaperAutoFollowRunReceipt, ...]
    portfolio_netted_packages: tuple[EodSignalPackage, ...] = ()
    precheck_results: tuple[SignalPrecheckResult, ...] = ()


def default_wave2_kill_switch_policy() -> KillSwitchPolicy:
    """Return production default 3-tier drawdown KillSwitchPolicy for Wave 2."""
    return KillSwitchPolicy(
        alert_drawdown=0.10,
        halt_drawdown=0.15,
        liquidate_drawdown=0.25,
    )


def spec_to_mask_config(spec: StrategySpec) -> TradableMaskConfig:
    """Translate StrategySpec Block 1 into Factor Engine TradableMaskConfig."""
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
        exclude_non_standard_audit=u.exclude_non_standard_audit,
        exclude_face_value_delisting_risk=u.exclude_face_value_delisting_risk,
    )


def spec_to_preprocess_config(spec: StrategySpec) -> PreprocessConfig:
    """Translate StrategySpec Block 2 preprocessing knobs."""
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
    1. At ``POST_CLOSE(target_date)``, evaluates every Active ``StrategySpec``
       strictly on data visible at ``POST_CLOSE(target_date)`` and persists its
       next-day ``EodSignalPackage`` (with limit/suspension/30d-unlock flags).
    2. For Paper accounts with ``auto_follow=True``, settles any prior signal
       package whose ``intended_trade_date == target_date`` using day
       ``target_date``'s mechanical ``open`` (``next_open``) or ``vwap``
       (``next_vwap``) bar through the audited ``OperatePaperSession`` lane.
    """

    _catalog_store: LakeCatalogStore | None = None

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
        self._reference_store = stores.reference_store
        self._paper_store = stores.paper_store
        self._account_journal = stores.account_journal
        self._portfolio_store = stores.portfolio_store
        self._catalog_store = stores.catalog_store
        self._member_returns_loader = stores.member_returns_loader
        self._panel_builder = panel_builder
        self._lake_query = lake_query
        self._operate_paper = operate_paper
        self._compiler = compiler if compiler is not None else ExpressionCompiler()
        self._kill_switch_policy = kill_switch_policy
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)
        self._rebuilder = AccountLedgerRebuilder()

    def evaluate_signal_precheck(
        self,
        pkg: EodSignalPackage,
        *,
        current_drawdown: float = 0.0,
        signal_date: date | None = None,
        policy: KillSwitchPolicy | None = None,
        max_industry_weight: float | None = None,
    ) -> SignalPrecheckResult:
        """Evaluate ContinuousRiskGate, IndustryConcentration & KillSwitchPolicy."""
        buy_ids, max_single, max_ind_name, max_ind_weight = _summarize_package_weights(
            pkg
        )
        active_policy, eff_ind_cap = _resolve_precheck_policy(
            base_policy=policy if policy is not None else self._kill_switch_policy,
            max_industry_weight=max_industry_weight,
        )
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
        pre_checks = (
            (IndustryConcentrationPreCheck(eff_ind_cap),)
            if eff_ind_cap is not None
            else ()
        )
        gate = ContinuousRiskGate(
            account_id=f"wave2:{pkg.strategy_id}",
            sleeve_id=pkg.strategy_id,
            pre_trade_checks=pre_checks,
            kill_switch=active_policy,
        )
        gate_nav = max(1e-6, 1.0 - max(0.0, min(0.999999, current_drawdown)))
        gate.daily_scan(
            DailyRiskInput(
                context=RiskGateContext(
                    account_id=f"wave2:{pkg.strategy_id}",
                    sleeve_id=pkg.strategy_id,
                    trade_date=triggered_at,
                    account_view=AccountView(
                        positions=MappingProxyType({}),
                        cash=CashBook(available=gate_nav, settled=gate_nav, frozen=0.0),
                        total_value=gate_nav,
                        nav=gate_nav,
                        exposure=0.0,
                    ),
                    position_fingerprint=pkg.package_id,
                ),
                nav=gate_nav,
            )
        )
        decision = active_policy.evaluate(
            drawdown=current_drawdown,
            triggered_at=triggered_at,
            max_concentration=max_single,
            max_industry_weight=max_ind_weight,
            max_industry_name=max_ind_name,
            order_ids=tuple(buy_ids),
        )
        if decision is not None:
            gate.trigger_kill_switch(decision)
        blocked = decision is not None and decision.level in {
            KillSwitchLevel.HALT_NEW_ORDERS,
            KillSwitchLevel.LIQUIDATE_ALL,
        }
        return SignalPrecheckResult(
            passed=not blocked,
            kill_switch_decision=decision,
            blocked_buy_count=len(buy_ids) if blocked else 0,
            max_industry_weight=max_ind_weight,
            max_industry_name=max_ind_name,
        )

    def _compute_strategy_drawdown(
        self,
        strategy_id: str,
        *,
        as_of_date: date,
    ) -> float:
        """Compute flow-adjusted mark-to-market drawdown ratio for bound Paper."""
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
        raw_events = tuple(
            ev
            for ev in self._account_journal.list_events(acct_id)
            if ev.trade_date <= as_of_date.isoformat()
        )
        effective_events = resolve_effective_events(raw_events) if raw_events else ()
        if not effective_events:
            return 0.0

        min_date = date.fromisoformat(min(ev.trade_date for ev in effective_events))
        held_iids = sorted(
            {
                int(ev.instrument_id)
                for ev in effective_events
                if ev.instrument_id is not None
            }
        )
        prices_by_date = _load_daily_closes_by_date(
            self._lake_query,
            instrument_ids=held_iids,
            start_date=min_date,
            end_date=as_of_date,
        )
        all_dates = sorted(
            {ev.trade_date for ev in effective_events}
            | set(prices_by_date)
            | {as_of_date.isoformat()}
        )
        external_flows = _accumulate_external_flows(effective_events)

        last_known_prices: dict[InstrumentId, Decimal] = {}
        unit_nav = 1.0
        peak_nav = 1.0
        prev_eq: float | None = None
        for d_iso in all_dates:
            day_prices = prices_by_date.get(d_iso)
            if day_prices:
                last_known_prices.update(
                    {
                        InstrumentId(iid): Decimal(f"{px_val:.4f}")
                        for iid, px_val in day_prices.items()
                    }
                )
            snap = self._rebuilder.rebuild(
                account=acct,
                events=raw_events,
                as_of=d_iso,
                valuation_prices=last_known_prices if last_known_prices else None,
            )
            eq = float(snap.total_value)
            ext_flow = external_flows.get(d_iso, 0.0)
            if prev_eq is not None and prev_eq > _EPS:
                denom = prev_eq + max(0.0, ext_flow)
                if denom > _EPS:
                    daily_ret = (eq - prev_eq - ext_flow) / denom
                    unit_nav = max(_EPS, unit_nav * (1.0 + daily_ret))
            peak_nav = max(peak_nav, unit_nav)
            if eq > _EPS:
                prev_eq = eq

        if peak_nav <= _EPS or unit_nav >= peak_nav:
            return 0.0
        return min(1.0, max(0.0, (peak_nav - unit_nav) / peak_nav))

    @staticmethod
    def _apply_kill_switch_to_package(
        pkg: EodSignalPackage,
        precheck: SignalPrecheckResult,
    ) -> EodSignalPackage:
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

    def _snapshot_watermarks(self) -> dict[str, DatasetWatermarkRow] | None:
        if self._catalog_store is None:
            return None
        return {wm.dataset_key: wm for wm in self._catalog_store.list_watermarks()}

    def _attach_lineage(
        self,
        pkg: EodSignalPackage,
        *,
        spec: StrategySpec,
        watermarks: Mapping[str, DatasetWatermarkRow] | None = None,
        preserve_generations: bool = False,
    ) -> EodSignalPackage:
        """Attach AST-scoped dataset_generations and data_lineage_summary."""
        resolved_wms = (
            watermarks if watermarks is not None else self._snapshot_watermarks()
        )
        if resolved_wms is None:
            return pkg
        req_datasets = expand_dataset_hard_dependencies(
            tuple(sorted(extract_strategy_ast_datasets(spec)))
        )
        generations = (
            pkg.dataset_generations
            if preserve_generations and pkg.dataset_generations
            else snapshot_dataset_generations(req_datasets, resolved_wms)
        )
        lineage = build_dataset_lineage_summary(
            req_datasets,
            resolved_wms,
            as_of_date=pkg.signal_date,
            extra_degraded_datasets=pkg.degraded_datasets,
            extra_provenance=pkg.data_provenance,
        )
        return replace(
            pkg,
            dataset_generations=generations,
            data_lineage_summary=EodDataLineageSummary(
                aligned_business_date=lineage.aligned_business_date,
                max_lake_generation_id=lineage.max_lake_generation_id,
                referenced_dataset_count=lineage.referenced_dataset_count,
                authority_tiers=lineage.authority_tiers,
                emergency_provenance_datasets=lineage.emergency_provenance_datasets,
                emergency_provenance_sources=lineage.emergency_provenance_sources,
                degraded_datasets=lineage.degraded_datasets,
                has_core_degradation=lineage.has_core_degradation,
                macro_carry_forward_days=lineage.macro_carry_forward_days,
            ),
        )

    def _apply_signal_metadata(
        self,
        pkg: EodSignalPackage,
        *,
        spec: StrategySpec | None = None,
        normalized_degraded: tuple[str, ...],
        normalized_provenance: tuple[tuple[str, str], ...],
        watermarks: Mapping[str, DatasetWatermarkRow] | None = None,
    ) -> EodSignalPackage:
        """Merge runtime degraded datasets and non-primary provenance onto a package."""
        updated = pkg
        merged_degraded = tuple(
            sorted(set(updated.degraded_datasets) | set(normalized_degraded))
        )
        if merged_degraded != updated.degraded_datasets:
            updated = replace(updated, degraded_datasets=merged_degraded)
        if normalized_provenance and updated.data_provenance != normalized_provenance:
            updated = replace(updated, data_provenance=normalized_provenance)
        if spec is not None and updated is not pkg:
            updated = self._attach_lineage(
                updated,
                spec=spec,
                watermarks=watermarks,
                preserve_generations=True,
            )
        return updated

    def on_eod_signal_ready(
        self,
        target_date: date,
        *,
        degraded_datasets: Sequence[str] = (),
        only_strategy_ids: Sequence[str] | None = None,
        data_provenance: Mapping[str, str] | None = None,
    ) -> Wave2SignalRunReceipt:
        """Wave 2/3 post-close hook: settle Paper orders and emit tomorrow's signals."""
        normalized_degraded = tuple(sorted({str(ds) for ds in degraded_datasets if ds}))
        normalized_provenance = tuple(
            sorted(
                (str(k), str(v)) for k, v in (data_provenance or {}).items() if k and v
            )
        )
        allowed_ids = (
            frozenset(str(sid) for sid in only_strategy_ids)
            if only_strategy_ids is not None
            else None
        )
        paper_receipts: list[PaperAutoFollowRunReceipt] = []
        for binding in self._paper_store.list_auto_follow_bindings(enabled_only=True):
            if allowed_ids is not None and binding.strategy_id not in allowed_ids:
                continue
            paper_receipts.append(
                self.run_paper_auto_follow(
                    account_id=binding.account_id,
                    trade_date=target_date,
                )
            )

        packages: list[EodSignalPackage] = []
        precheck_results: list[SignalPrecheckResult] = []
        pkg_by_strategy: dict[str, EodSignalPackage] = {}
        for spec in self._strategy_store.list_active():
            if allowed_ids is not None and spec.strategy_id not in allowed_ids:
                continue
            pre_read_wms = self._snapshot_watermarks()
            pkg = self.generate_signal_package(spec, signal_date=target_date)
            updated_pkg = self._apply_signal_metadata(
                pkg,
                spec=spec,
                normalized_degraded=normalized_degraded,
                normalized_provenance=normalized_provenance,
                watermarks=pre_read_wms,
            )
            if updated_pkg != pkg:
                pkg = self._signal_store.save_package(updated_pkg)
            current_dd = self._compute_strategy_drawdown(
                spec.strategy_id,
                as_of_date=target_date,
            )
            precheck = self.evaluate_signal_precheck(
                pkg,
                current_drawdown=current_dd,
                signal_date=target_date,
                max_industry_weight=spec.allocation.max_industry_weight,
            )
            precheck_results.append(precheck)
            if not precheck.passed and precheck.kill_switch_decision is not None:
                logger.warning(
                    "Wave 2 KillSwitch gated strategy",
                    event="wave2_kill_switch_gated",
                    strategy_id=spec.strategy_id,
                    target_date=target_date.isoformat(),
                    level=precheck.kill_switch_decision.level.value,
                    blocked_buy_count=precheck.blocked_buy_count,
                    reason=precheck.kill_switch_decision.reason,
                )
                pkg = self._apply_signal_metadata(
                    self._apply_kill_switch_to_package(pkg, precheck),
                    spec=spec,
                    normalized_degraded=normalized_degraded,
                    normalized_provenance=normalized_provenance,
                    watermarks=pre_read_wms,
                )
                pkg = self._signal_store.save_package(pkg)
            packages.append(pkg)
            pkg_by_strategy[spec.strategy_id] = pkg

        netted_packages = self._generate_active_portfolio_packages(
            target_date=target_date,
            pkg_by_strategy=pkg_by_strategy,
            degraded_datasets=normalized_degraded,
            data_provenance=normalized_provenance,
            is_partial_emission=allowed_ids is not None,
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
        pkg_by_strategy: dict[str, EodSignalPackage],
        degraded_datasets: tuple[str, ...] = (),
        data_provenance: tuple[tuple[str, str], ...] = (),
        is_partial_emission: bool = False,
    ) -> tuple[EodSignalPackage, ...]:
        if self._portfolio_store is None:
            return ()
        hydrated_pkgs = dict(pkg_by_strategy)
        if is_partial_emission:
            for existing_pkg in self._signal_store.list_by_date(target_date):
                hydrated_pkgs.setdefault(existing_pkg.strategy_id, existing_pkg)
        intended_date = self._next_session_date(target_date)
        now = self._clock_fn()
        inst_meta = {
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        ind_map = load_industry_map(self._lake_query, target_date)
        netted_packages: list[EodSignalPackage] = []
        for portfolio in self._portfolio_store.list_all(status="active"):
            enabled_sids = tuple(m.strategy_id for m in portfolio.enabled_members)
            if is_partial_emission and not all(
                sid in hydrated_pkgs for sid in enabled_sids
            ):
                logger.info(
                    "Deferring netted portfolio until all members emit",
                    event="wave2_netted_portfolio_deferred",
                    portfolio_id=portfolio.portfolio_id,
                    target_date=target_date.isoformat(),
                )
                continue
            member_pkgs, prior_pkgs = self._collect_portfolio_member_packages(
                portfolio=portfolio,
                enabled_sids=enabled_sids,
                target_date=target_date,
                intended_date=intended_date,
                now=now,
                pkg_by_strategy=hydrated_pkgs,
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
            total_capital_cny = self._resolve_portfolio_capital_cny(
                enabled_sids, as_of_date=target_date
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
                    total_capital_cny=total_capital_cny,
                )
            )
            if degraded_datasets and netted_pkg.degraded_datasets != degraded_datasets:
                netted_pkg = replace(netted_pkg, degraded_datasets=degraded_datasets)
            if data_provenance and netted_pkg.data_provenance != data_provenance:
                netted_pkg = replace(netted_pkg, data_provenance=data_provenance)
            netted_packages.append(self._signal_store.save_package(netted_pkg))
        return tuple(netted_packages)

    def _resolve_portfolio_capital_cny(
        self,
        enabled_sids: tuple[str, ...],
        *,
        as_of_date: date,
    ) -> float:
        """Resolve real combined capital from bound Paper accounts (fallback 1M CNY)."""
        total_eq = 0.0
        for sid in enabled_sids:
            bindings = self._paper_store.list_auto_follow_bindings(
                enabled_only=True, strategy_id=sid
            )
            if not bindings:
                continue
            acct = self._account_journal.get_account(bindings[0].account_id)
            if acct is None:
                continue
            events = tuple(
                ev
                for ev in self._account_journal.list_events(acct.account_id)
                if ev.trade_date <= as_of_date.isoformat()
            )
            if not events:
                continue
            close_prices = load_close_prices_on(self._lake_query, as_of_date)
            snap = self._rebuilder.rebuild(
                account=acct,
                events=events,
                as_of=as_of_date.isoformat(),
                valuation_prices=close_prices if close_prices else None,
            )
            if float(snap.total_value) > _EPS:
                total_eq += float(snap.total_value)
        return total_eq if total_eq > _EPS else 1_000_000.0

    def _collect_portfolio_member_packages(
        self,
        *,
        portfolio: StrategyPortfolio,
        enabled_sids: tuple[str, ...],
        target_date: date,
        intended_date: date,
        now: datetime,
        pkg_by_strategy: dict[str, EodSignalPackage],
    ) -> tuple[dict[str, EodSignalPackage], dict[str, EodSignalPackage | None]]:
        member_pkgs: dict[str, EodSignalPackage] = {}
        prior_pkgs: dict[str, EodSignalPackage | None] = {}
        for sid in enabled_sids:
            prior_p = self._signal_store.latest_for_strategy(
                sid, on_or_before=target_date - timedelta(days=1)
            )
            prior_pkgs[sid] = prior_p
            if portfolio.rebalance_sync_mode == "independent" and prior_p is not None:
                spec = self._strategy_store.get_active(sid) or self._strategy_store.get(
                    sid
                )
                if spec is not None and not is_strategy_rebalance_due(
                    spec.allocation.rebalance_freq,
                    signal_date=target_date,
                    prior_signal_date=prior_p.signal_date,
                ):
                    member_pkgs[sid] = carry_forward_signal_package(
                        prior_p,
                        signal_date=target_date,
                        intended_trade_date=intended_date,
                        now=now,
                    )
                    continue
            cur_p = pkg_by_strategy.get(sid)
            if cur_p is None:
                existing = self._signal_store.list_by_date(target_date, strategy_id=sid)
                cur_p = existing[0] if existing else None
            if cur_p is not None:
                member_pkgs[sid] = cur_p
        return member_pkgs, prior_pkgs

    def preview_signal_package(
        self,
        spec: StrategySpec,
        *,
        signal_date: date,
        apply_precheck: bool = False,
        watermarks_override: Mapping[str, DatasetWatermarkRow] | None = None,
    ) -> EodSignalPackage:
        """
        Evaluate one StrategySpec at ``POST_CLOSE(signal_date)`` in memory.

        Never persists the resulting package or mutates downstream stores.
        Snapshots watermarks BEFORE panel evaluation to prevent post-read
        generation races.
        """
        pre_read_wms = (
            watermarks_override
            if watermarks_override is not None
            else self._snapshot_watermarks()
        )
        pkg = self._evaluate_signal_package_core(spec, signal_date=signal_date)
        pkg = self._attach_lineage(pkg, spec=spec, watermarks=pre_read_wms)
        if apply_precheck:
            current_dd = self._compute_strategy_drawdown(
                spec.strategy_id,
                as_of_date=signal_date,
            )
            precheck = self.evaluate_signal_precheck(
                pkg,
                current_drawdown=current_dd,
                signal_date=signal_date,
                max_industry_weight=spec.allocation.max_industry_weight,
            )
            if not precheck.passed and precheck.kill_switch_decision is not None:
                pkg = self._apply_kill_switch_to_package(pkg, precheck)
        return pkg

    def generate_signal_package(
        self,
        spec: StrategySpec,
        *,
        signal_date: date,
    ) -> EodSignalPackage:
        """Evaluate one Active StrategySpec at POST_CLOSE(signal_date) and persist."""
        pkg = self.preview_signal_package(spec, signal_date=signal_date)
        return self._signal_store.save_package(pkg)

    def _evaluate_signal_package_core(
        self,
        spec: StrategySpec,
        *,
        signal_date: date,
    ) -> EodSignalPackage:
        """Pure in-memory Wave 2 evaluation at POST_CLOSE(signal_date)."""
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
            return self._defensive_or_empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                prior_holdings=prior_holdings,
                regime_note="macro_defensive_cash_active",
            )
        if (
            spec.regime.april_small_cap_empty
            and intended_trade_date.month == _APRIL_MONTH
        ):
            return self._defensive_or_empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                prior_holdings=prior_holdings,
                regime_note="april_small_cap_empty_rule_active",
            )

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
        mask_cfg = spec_to_mask_config(spec)
        # Keep PIT clock strictly POST_CLOSE(signal_date).
        clock = QueryClock.post_close(signal_date)
        lookback, deps = _resolve_signal_lookback_and_deps(
            spec,
            expr_lookback=compiled.analysis.lookback,
            expr_deps=compiled.analysis.dependencies,
        )
        panel_degraded: list[str] = []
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
                degraded_datasets_out=panel_degraded,
            )
        )
        if panel.is_empty():
            return _empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                regime_active=True,
                regime_note="empty_panel",
            )

        masked, _ = apply_tradable_mask(panel, mask_cfg)
        bench_vals: tuple[float, ...] | None = None
        macro_snapshot: MacroRegimeSnapshot | None = None
        if (
            spec.regime.benchmark_ma_window is not None
            or spec.regime.macro_regime_filter == "risk_on_only"
        ):
            bench_vals = self._load_benchmark_regime_series(
                signal_date=signal_date,
                window=max(60, int(spec.regime.benchmark_ma_window or 60)),
            )
        if spec.regime.macro_regime_filter == "risk_on_only":
            macro_snapshot = MacroRegimeEvaluator(
                lake_reader=self._panel_builder.aligned_lake_reader,
                reference_store=self._reference_store,
            ).evaluate_date(trade_date=signal_date, clock=clock)
        # Block 3 · Market breadth, macro regime & benchmark MA (strictly PIT)
        regime_off_note = _evaluate_regime_overlay(
            masked,
            spec=spec,
            signal_date=signal_date,
            benchmark_vals=bench_vals,
            macro_snapshot=macro_snapshot,
        )
        if regime_off_note is not None:
            return self._defensive_or_empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                prior_holdings=prior_holdings,
                regime_note=regime_off_note,
            )

        evaluated = compiled.evaluate(masked, output="__alpha_score__")
        preprocessed = apply_factor_preprocessing(
            evaluated,
            factor_col="__alpha_score__",
            config=spec_to_preprocess_config(spec),
        )
        day_df = preprocessed.filter(pl.col("trade_date") == signal_date)
        if day_df.is_empty():
            return _empty_package(
                spec=spec,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                now=now,
                regime_active=True,
                regime_note="no_bars_on_signal_date",
            )

        stopped_ids = self._evaluate_bound_paper_trailing_stops(
            spec=spec,
            signal_date=signal_date,
            masked_panel=masked,
        )
        items = self._build_signal_items(
            spec=spec,
            signal_date=signal_date,
            masked_panel=masked,
            day_df=day_df,
            prior_holdings=prior_holdings,
            prior_weights=prior_weights,
            stopped_ids=stopped_ids,
        )
        return EodSignalPackage(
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
            regime_note=(
                f"trailing_stop_exits:{len(stopped_ids)}" if stopped_ids else ""
            ),
            degraded_datasets=tuple(sorted(set(panel_degraded))),
        )

    def _evaluate_bound_paper_trailing_stops(
        self,
        *,
        spec: StrategySpec,
        signal_date: date,
        masked_panel: pl.DataFrame,
    ) -> set[int]:
        """Evaluate Block 3 HWM / ATR trailing stops against bound Paper holdings."""
        mode = spec.regime.trailing_stop_mode
        if mode == "none" and spec.regime.trailing_stop_rate is None:
            return set()
        entry_date_by_iid = self._resolve_bound_paper_open_entries(
            spec=spec,
            signal_date=signal_date,
        )
        if not entry_date_by_iid:
            return set()
        peak_close_by_iid, latest_close_by_iid = _load_peak_and_latest_closes(
            self._lake_query,
            entry_date_by_iid=entry_date_by_iid,
            signal_date=signal_date,
        )
        atr_by_iid = (
            _compute_atr20_by_iid(
                masked_panel,
                instrument_ids=sorted(entry_date_by_iid),
                signal_date=signal_date,
            )
            if mode == "atr_multiple"
            else {}
        )
        return {
            iid
            for iid in entry_date_by_iid
            if _is_trailing_stop_breached(
                spec=spec,
                peak_px=peak_close_by_iid.get(iid, 0.0),
                cur_px=latest_close_by_iid.get(iid, 0.0),
                atr_v=atr_by_iid.get(iid, 0.0),
            )
        }

    def _resolve_bound_paper_open_entries(
        self,
        *,
        spec: StrategySpec,
        signal_date: date,
    ) -> dict[int, date]:
        bindings = self._paper_store.list_auto_follow_bindings(
            enabled_only=True, strategy_id=spec.strategy_id
        )
        if not bindings:
            return {}
        acct_id = bindings[0].account_id
        acct = self._account_journal.get_account(acct_id)
        if acct is None:
            return {}
        raw_events = tuple(
            ev
            for ev in self._account_journal.list_events(acct_id)
            if ev.trade_date <= signal_date.isoformat()
        )
        if not raw_events:
            return {}
        snap = self._rebuilder.rebuild(
            account=acct, events=raw_events, as_of=signal_date.isoformat()
        )
        def_id = spec.regime.defensive_asset_instrument_id
        open_iids = {
            int(pos.instrument_id)
            for pos in snap.positions
            if pos.quantity > 0 and (def_id is None or int(pos.instrument_id) != def_id)
        }
        if not open_iids:
            return {}
        return _extract_open_entry_dates(raw_events, open_iids)

    def _estimate_member_return_series(
        self,
        strategy_ids: tuple[str, ...],
        *,
        as_of_date: date,
        lookback_days: int = 60,
    ) -> dict[str, list[float]]:
        """Compute PIT-safe daily returns matching Track 1 portfolio analytics."""
        if self._member_returns_loader is not None:
            loaded = self._member_returns_loader(
                strategy_ids, as_of_date, lookback_days
            )
            if loaded and all(loaded.get(sid) for sid in strategy_ids):
                return loaded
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
        for dataset in ("eq_bar_daily", "etf_bar_daily"):
            df = self._lake_query.query(
                dataset,
                clock=clock,
                start_date=start_d,
                end_date=as_of_date,
                instrument_ids=all_iids,
            )
            if df.is_empty() or "close" not in df.columns:
                continue
            # Raw closes read a split or dividend as a crash; adjusted ones do not.
            adjusted, note = adjusted_closes(df, adj=AdjType.HFQ)
            if adjusted is None:
                logger.warning(
                    "Wave 2 member proxy returns unavailable",
                    event="wave2_proxy_returns_unavailable",
                    dataset=dataset,
                    note=note,
                )
                return None
            if note:
                # A skipped bar leaves a gap in its member's return series.
                logger.warning(
                    "Wave 2 member proxy returns degraded",
                    event="wave2_proxy_returns_note",
                    dataset=dataset,
                    note=note,
                )
            frames.append(adjusted.select("trade_date", "instrument_id", "close"))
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
        for dataset in ("etf_bar_daily", "eq_bar_daily"):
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
        spec: StrategySpec,
        signal_date: date,
        def_id: int,
        weight: float,
        prior_holdings: set[int],
        inst_meta: dict[int, InstrumentMasterRow],
    ) -> EodSignalItem:
        meta = inst_meta.get(def_id)
        ref_price = self._load_latest_close(def_id, signal_date)
        direction: Literal["buy", "sell", "hold"] = (
            "hold" if def_id in prior_holdings else "buy"
        )
        return EodSignalItem(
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
        spec: StrategySpec,
        signal_date: date,
        intended_trade_date: date,
        now: datetime,
        prior_holdings: set[int],
        regime_note: str,
    ) -> EodSignalPackage:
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
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        investable = max(0.0, 1.0 - spec.allocation.cash_target)
        items: list[EodSignalItem] = []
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
                EodSignalItem(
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
        return EodSignalPackage(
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
        spec: StrategySpec,
        signal_date: date,
        masked_panel: pl.DataFrame,
        day_df: pl.DataFrame,
        prior_holdings: set[int],
        prior_weights: dict[int, float] | None = None,
        stopped_ids: set[int] | None = None,
    ) -> tuple[EodSignalItem, ...]:
        stopped_set = stopped_ids or set()
        eligible_df = day_df.filter(pl.col(TRADABLE_MASK_COL).fill_null(False))
        eligible_df = apply_market_cap_bounds(
            eligible_df,
            min_market_cap=spec.universe.min_market_cap,
            max_market_cap=spec.universe.max_market_cap,
        )
        eligible_df = apply_filter_rules(
            eligible_df,
            spec.alpha.filter_rules,
            column_resolver=normalize_dsl_column_name,
        )
        row_by_id: dict[int, dict[str, object]] = {
            int(r["instrument_id"]): r for r in day_df.iter_rows(named=True)
        }
        def_id = spec.regime.defensive_asset_instrument_id
        scores: dict[int, float] = {}
        for row in eligible_df.iter_rows(named=True):
            iid = int(row["instrument_id"])
            if (def_id is not None and iid == def_id) or iid in stopped_set:
                continue
            raw_s = row.get("__alpha_score__")
            if raw_s is not None:
                scores[iid] = float(raw_s)

        equity_prior = {
            i
            for i in prior_holdings
            if (def_id is None or i != def_id) and i not in stopped_set
        }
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
            row.instrument_id: row for row in self._reference_store.list_instruments()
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

        weights_by_id, defensive_alloc = _apply_defensive_and_vol_target(
            weights_by_id=weights_by_id,
            spec=spec,
            masked_panel=masked_panel,
            signal_date=signal_date,
            stopped_set=stopped_set,
            prior_weights=prior_weights,
        )

        kept_selected = tuple(
            iid for iid in selected if weights_by_id.get(iid, 0.0) > _EPS
        )
        dropped_holdings = tuple(
            iid
            for iid in selected
            if weights_by_id.get(iid, 0.0) <= _EPS and iid in prior_holdings
        )
        items: list[EodSignalItem] = [
            _build_equity_signal_item(
                spec=spec,
                signal_date=signal_date,
                data=_EquitySignalRowInput(
                    iid=iid,
                    direction="hold" if iid in prior_holdings else "buy",
                    target_weight=weights_by_id.get(iid, 0.0),
                    score=scores.get(iid, 0.0),
                    rank=rank_by_id.get(iid, 9999),
                    row=row_by_id.get(iid, {}),
                    meta=inst_meta.get(iid),
                    industry=ind_map.get(iid, "Unclassified"),
                ),
            )
            for iid in kept_selected
        ]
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
            items.append(
                self._build_defensive_exit_item(
                    spec=spec,
                    signal_date=signal_date,
                    def_id=def_id,
                    inst_meta=inst_meta,
                )
            )
        exited_all = tuple(
            dict.fromkeys((*buffer_res.exited, *dropped_holdings, *sorted(stopped_set)))
        )
        items.extend(
            _build_equity_signal_item(
                spec=spec,
                signal_date=signal_date,
                data=_EquitySignalRowInput(
                    iid=iid,
                    direction="sell",
                    target_weight=0.0,
                    score=scores.get(iid, 0.0),
                    rank=rank_by_id.get(iid, 9999),
                    row=row_by_id.get(iid, {}),
                    meta=inst_meta.get(iid),
                    industry=ind_map.get(iid, "Unclassified"),
                ),
            )
            for iid in exited_all
        )
        return tuple(items)

    def _build_defensive_exit_item(
        self,
        *,
        spec: StrategySpec,
        signal_date: date,
        def_id: int,
        inst_meta: dict[int, InstrumentMasterRow],
    ) -> EodSignalItem:
        meta = inst_meta.get(def_id)
        ref_price = self._load_latest_close(def_id, signal_date)
        return EodSignalItem(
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

        # Stage S5B: Book any PIT-visible ex-date dividends and bonus/transfer
        # shares into the Paper ledger before checking rebalance eligibility so
        # corporate actions are never missed on hold-only days.
        self.sync_paper_corporate_actions(account_id=account_id, trade_date=trade_date)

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
        available_qty = {
            int(p.instrument_id): int(p.available_quantity) for p in snapshot.positions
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
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        equity = self._estimate_auto_follow_equity(
            snapshot, current_qty, bars, binding.price_mode
        )
        sells, buys = self._plan_rebalance_orders(
            _RebalancePlanRequest(
                all_iids=all_iids,
                current_qty=current_qty,
                available_qty=available_qty,
                target_weights=target_weights,
                available_cash=float(snapshot.cash.available),
                equity=equity,
                bars=bars,
                inst_meta=inst_meta,
                binding=binding,
            ),
            trade_date=trade_date,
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
        # Crash-recovery reconciliation: ensure every filled SELL in this
        # session has its Stage-2 FIFO dividend tax booked before completion.
        self._reconcile_session_sell_dividend_taxes(
            account=account,
            session_id=session_id,
            trade_date=trade_date,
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
    def _resolve_rebalance_micro(
        meta: InstrumentMasterRow | None,
    ) -> tuple[InstrumentMicrostructure, bool]:
        raw_asset = (meta.asset_class if meta is not None else "stock").strip().lower()
        asset_class = raw_asset if raw_asset in {"etf", "cb", "stock"} else "stock"
        is_etf = asset_class == "etf"
        micro = resolve_instrument_microstructure(
            asset_class=asset_class,
            board=meta.board if meta is not None else None,
            ticker=meta.ts_code if meta is not None else "",
            exchange=meta.exchange if meta is not None else None,
            etf_category=meta.etf_category if meta is not None else None,
            settlement_days=(
                int(meta.settlement_cycle)
                if (meta is not None and meta.settlement_cycle is not None)
                else None
            ),
        )
        return micro, is_etf

    @classmethod
    def _plan_rebalance_orders(
        cls,
        plan: _RebalancePlanRequest,
        *,
        trade_date: date,
    ) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
        prices: dict[int, float] = {}
        microstructures: dict[int, InstrumentMicrostructure] = {}
        for iid in plan.all_iids:
            bar = plan.bars.get(iid)
            if bar is None:
                continue
            ref_px = _pick_bar_price(bar, plan.binding.price_mode)
            if ref_px <= 0.0:
                continue
            prices[iid] = ref_px
            micro, _ = cls._resolve_rebalance_micro(plan.inst_meta.get(iid))
            microstructures[iid] = micro

        sell_orders, buy_orders = TargetDiffExecutionPlannerStage.plan_orders(
            TargetDiffPlanRequest(
                target_weights=plan.target_weights,
                current_qty=plan.current_qty,
                available_qty=plan.available_qty,
                prices=prices,
                equity_cny=plan.equity,
                available_cash_cny=plan.available_cash,
                trade_date=trade_date,
                microstructures=microstructures,
                fee_config=TradeFeeConfig(
                    commission_rate=_STOCK_COMMISSION_RATE,
                    use_historical_segmented_rates=True,
                ),
                slippage_bps=plan.binding.slippage_bps,
            )
        )
        return (
            [(o.instrument_id, o.quantity) for o in sell_orders],
            [(o.instrument_id, o.quantity) for o in buy_orders],
        )

    def _append_paper_ca_if_absent(
        self,
        *,
        account: AccountDefinition,
        draft: AccountEventDraft,
    ) -> int:
        if (
            self._account_journal.find_by_idempotency_key(
                account.account_id, draft.idempotency_key
            )
            is not None
        ):
            return 0
        self._account_journal.append(create_account_event(account=account, draft=draft))
        return 1

    def _book_ex_date_record_for_paper(
        self,
        *,
        account: AccountDefinition,
        rec: ImplementedDividendRecord,
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> int:
        rec_iid = rec.instrument_id
        ex_date = rec.ex_date
        cash_div = rec.cash_div_per_share_pretax
        bonus_ratio = rec.bonus_share_ratio
        transfer_ratio = rec.transfer_share_ratio
        raw_events = tuple(self._account_journal.list_events(account.account_id))
        prior_day = ex_date - timedelta(days=1)
        prior_events = tuple(
            ev for ev in raw_events if ev.trade_date <= prior_day.isoformat()
        )
        if not prior_events:
            return 0
        prior_lots = replay_account_lots_with_dividends(
            prior_events,
            as_of=prior_day,
            ticker_by_iid={iid: m.ts_code for iid, m in inst_meta.items()},
        )
        meta = inst_meta.get(rec_iid)
        raw_cls = (meta.asset_class if meta is not None else rec.asset_class).lower()
        asset_cls: AssetTaxClass = (
            "etf" if raw_cls == "etf" else "cb" if raw_cls == "cb" else "stock"
        )
        dist = apply_ex_date_distribution_to_lots(
            prior_lots,
            ExDateDistributionInput(
                instrument_id=rec_iid,
                asset_class=asset_cls,
                ex_date=ex_date,
                cash_div_per_share_pretax=Decimal(str(cash_div)),
                bonus_share_ratio=Decimal(str(bonus_ratio)),
                transfer_share_ratio=Decimal(str(transfer_ratio)),
            ),
        )
        if dist.eligible_shares <= Decimal("0"):
            return 0
        now = self._clock_fn()
        d_iso = ex_date.isoformat()
        ticker = meta.ts_code if meta is not None else str(rec_iid)
        booked = 0
        if dist.pretax_cash_dividend_cny > Decimal("0.00"):
            div_idem = f"paper-ca:div:{account.account_id}:{rec_iid}:{d_iso}"
            div_note = (
                f"Ex-date 100% pretax dividend ({int(dist.eligible_shares)} "
                f"sh x {cash_div})"
            )
            booked += self._append_paper_ca_if_absent(
                account=account,
                draft=AccountEventDraft(
                    event_type=AccountEventType.DIVIDEND,
                    event_id=f"ca-div:{sha256(div_idem.encode()).hexdigest()[:16]}",
                    trade_date=d_iso,
                    settlement_date=d_iso,
                    recorded_at=now,
                    idempotency_key=div_idem,
                    actor="paper_auto_follow",
                    source=AccountEventSource.PAPER_ENGINE,
                    instrument_id=InstrumentId(rec_iid),
                    ts_code=ticker,
                    gross_amount=dist.pretax_cash_dividend_cny,
                    note=div_note,
                ),
            )
        if dist.total_new_shares_credited > 0:
            split_idem = f"paper-ca:split:{account.account_id}:{rec_iid}:{d_iso}"
            split_note = (
                f"Ex-date shares +{dist.total_new_shares_credited} "
                f"(bonus={dist.bonus_shares_credited}, "
                f"transfer={dist.transfer_shares_credited})"
            )
            booked += self._append_paper_ca_if_absent(
                account=account,
                draft=AccountEventDraft(
                    event_type=AccountEventType.SPLIT,
                    event_id=f"ca-spl:{sha256(split_idem.encode()).hexdigest()[:16]}",
                    trade_date=d_iso,
                    settlement_date=d_iso,
                    recorded_at=now,
                    idempotency_key=split_idem,
                    actor="paper_auto_follow",
                    source=AccountEventSource.PAPER_ENGINE,
                    instrument_id=InstrumentId(rec_iid),
                    ts_code=ticker,
                    quantity=Decimal(dist.total_new_shares_credited),
                    note=split_note,
                ),
            )
        return booked

    def sync_paper_corporate_actions(
        self,
        *,
        account_id: str,
        trade_date: date,
    ) -> int:
        """
        Book PIT-visible ex-date dividends and bonus/transfer shares for Paper.

        Catches up any missed ex-dates chronologically up to ``trade_date`` so
        workstation sleep never causes unadjusted-close drawdown cliffs.
        """
        account = self._account_journal.get_account(account_id)
        if account is None or account.kind is not AccountKind.PAPER:
            return 0
        raw_events = tuple(self._account_journal.list_events(account_id))
        visible = tuple(
            ev for ev in raw_events if ev.trade_date <= trade_date.isoformat()
        )
        touched_iids = sorted(
            {int(ev.instrument_id) for ev in visible if ev.instrument_id is not None}
        )
        if not touched_iids:
            return 0
        min_ev_date = date.fromisoformat(min(ev.trade_date for ev in visible))
        div_records = load_implemented_statutory_dividends(
            self._lake_query,
            clock=QueryClock.post_close(trade_date),
            reference_store=self._reference_store,
            instrument_ids=touched_iids,
        )
        due_records = [
            rec for rec in div_records if min_ev_date < rec.ex_date <= trade_date
        ]
        if not due_records:
            return 0

        inst_meta = {
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        booked_count = 0
        for rec in due_records:
            booked_count += self._book_ex_date_record_for_paper(
                account=account,
                rec=rec,
                inst_meta=inst_meta,
            )
        return booked_count

    def _reconcile_session_sell_dividend_taxes(
        self,
        *,
        account: AccountDefinition,
        session_id: str,
        trade_date: date,
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> None:
        """Idempotently recover missing Stage-2 FIFO tax for filled session SELLs."""
        d_iso = trade_date.isoformat()
        for rec in self._paper_store.list_executions(session_id):
            fill = rec.result.fill
            if fill is None or str(fill.direction).lower() != "sell":
                continue
            iid = int(fill.instrument_id)
            tax_idem = f"paper-ca:divtax:{session_id}:{iid}:{d_iso}"
            if (
                self._account_journal.find_by_idempotency_key(
                    account.account_id, tax_idem
                )
                is not None
            ):
                continue
            # Exclude this session's SELL event(s) on trade_date so FIFO replay
            # sees the exact pre-sell lots.
            all_evs = tuple(self._account_journal.list_events(account.account_id))
            pre_sell_evs = tuple(
                ev
                for ev in all_evs
                if not (
                    (rec.ledger_event_id and ev.event_id == rec.ledger_event_id)
                    or (
                        ev.trade_date == d_iso
                        and ev.instrument_id is not None
                        and int(ev.instrument_id) == iid
                        and ev.event_type is AccountEventType.SELL
                    )
                )
            )
            if fill.quantity > 0:
                self._book_paper_sell_dividend_tax(
                    account=account,
                    session_id=session_id,
                    instrument_id=iid,
                    sold_quantity=fill.quantity,
                    trade_date=trade_date,
                    pre_sell_events=pre_sell_evs,
                    inst_meta=inst_meta,
                )

    def _book_paper_sell_dividend_tax(
        self,
        *,
        account: AccountDefinition,
        session_id: str,
        instrument_id: int,
        sold_quantity: int,
        trade_date: date,
        pre_sell_events: tuple[AccountEvent, ...],
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> Decimal:
        """Stage-2 FIFO dividend tax withholding on Paper stock SELL fills."""
        meta = inst_meta.get(instrument_id)
        raw_cls = (meta.asset_class if meta is not None else "stock").lower()
        if raw_cls != "stock" or sold_quantity <= 0:
            return Decimal("0.00")
        d_iso = trade_date.isoformat()
        tax_idem = f"paper-ca:divtax:{session_id}:{instrument_id}:{d_iso}"
        if (
            self._account_journal.find_by_idempotency_key(account.account_id, tax_idem)
            is not None
        ):
            return Decimal("0.00")
        div_records = load_implemented_statutory_dividends(
            self._lake_query,
            clock=QueryClock.post_close(trade_date),
            reference_store=self._reference_store,
            instrument_ids=[instrument_id],
        )
        stat_divs = tuple(
            StatutoryDividendEvent(
                instrument_id=r.instrument_id,
                asset_class=r.asset_class,
                ex_date=r.ex_date,
                cash_div_per_share_pretax=Decimal(str(r.cash_div_per_share_pretax)),
                bonus_share_ratio=Decimal(str(r.bonus_share_ratio)),
                transfer_share_ratio=Decimal(str(r.transfer_share_ratio)),
            )
            for r in div_records
        )
        lots_before_sell = replay_account_lots_with_dividends(
            pre_sell_events,
            as_of=trade_date,
            dividend_events=stat_divs,
            asset_class_by_iid={instrument_id: "stock"},
            ticker_by_iid={iid: m.ts_code for iid, m in inst_meta.items()},
        )
        try:
            tax_res = compute_fifo_sell_dividend_tax(
                lots_before_sell,
                instrument_id=instrument_id,
                asset_class="stock",
                shares_to_sell=Decimal(sold_quantity),
                sell_date=trade_date,
            )
        except ValueError:
            return Decimal("0.00")
        if tax_res.total_tax_cny <= Decimal("0.00"):
            return Decimal("0.00")
        # Guard cash non-negativity so extreme post-dividend price drops never
        # push Paper cash negative and corrupt subsequent ledger replays.
        current_events = tuple(self._account_journal.list_events(account.account_id))
        current_snap = self._rebuilder.rebuild(
            account=account,
            events=current_events,
            as_of=d_iso,
        )
        payable_tax = min(tax_res.total_tax_cny, current_snap.cash.available)
        if payable_tax <= Decimal("0.00"):
            logger.warning(
                "Skipped Paper FIFO dividend tax due to zero available cash",
                event="paper_dividend_tax_cash_shortfall",
                account_id=account.account_id,
                instrument_id=instrument_id,
                computed_tax=str(tax_res.total_tax_cny),
                available_cash=str(current_snap.cash.available),
            )
            return Decimal("0.00")
        if payable_tax < tax_res.total_tax_cny:
            logger.warning(
                "Capped Paper FIFO dividend tax to available cash",
                event="paper_dividend_tax_capped_to_cash",
                account_id=account.account_id,
                instrument_id=instrument_id,
                computed_tax=str(tax_res.total_tax_cny),
                booked_tax=str(payable_tax),
            )
        ticker = meta.ts_code if meta is not None else str(instrument_id)
        ev = create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.TAX,
                event_id=f"ca-tax:{sha256(tax_idem.encode()).hexdigest()[:16]}",
                trade_date=d_iso,
                settlement_date=d_iso,
                recorded_at=self._clock_fn(),
                idempotency_key=tax_idem,
                actor="paper_auto_follow",
                source=AccountEventSource.PAPER_ENGINE,
                instrument_id=InstrumentId(instrument_id),
                ts_code=ticker,
                gross_amount=payable_tax,
                note=(
                    f"FIFO dividend withholding tax on {sold_quantity} sh sell "
                    f"(base={tax_res.total_taxable_dividend_base_cny})"
                ),
            ),
        )
        self._account_journal.append(ev)
        return payable_tax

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
        journal = getattr(self, "_account_journal", None)
        account = (
            journal.get_account(binding.account_id) if journal is not None else None
        )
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
                micro = resolve_instrument_microstructure(
                    asset_class="etf" if is_etf else "stock",
                    board=meta.board if meta is not None else None,
                    ticker=meta.ts_code if meta is not None else "",
                    exchange=meta.exchange if meta is not None else None,
                    etf_category=meta.etf_category if meta is not None else None,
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
                        dataset_id="etf_bar_daily" if is_etf else "eq_bar_daily",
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
                        tick_size=float(micro.price_increment),
                        lot_size=micro.buy_step_qty,
                        board_segment=micro.board,
                        min_order_quantity=micro.min_buy_qty,
                        settlement_cycle=(
                            int(meta.settlement_cycle)
                            if (meta is not None and meta.settlement_cycle is not None)
                            else 1
                        ),
                        commission_rate=_STOCK_COMMISSION_RATE,
                        min_commission=0.0 if is_etf else _STOCK_MIN_COMMISSION,
                        stamp_duty_rate=historical_stamp_duty_rate(
                            trade_date, asset_class=micro.asset_class
                        ),
                        transfer_fee_rate=historical_transfer_fee_rate(
                            trade_date, asset_class=micro.asset_class
                        ),
                    ),
                    assumption=PaperFillAssumptionInput(
                        assumption_id=f"auto-follow-{binding.price_mode}",
                        version=1,
                        reference_price_field=ref_field,
                        slippage_bps=binding.slippage_bps,
                    ),
                )
                pre_sell_events = (
                    tuple(journal.list_events(account.account_id))
                    if side == "sell" and journal is not None and account is not None
                    else ()
                )
                receipt = self._operate_paper.execute(cmd)
                status = receipt.execution.reality_status
                if status == "filled":
                    filled += 1
                    if side == "sell" and account is not None:
                        filled_qty = int(
                            getattr(receipt.execution, "filled_quantity", qty) or qty
                        )
                        self._book_paper_sell_dividend_tax(
                            account=account,
                            session_id=session_id,
                            instrument_id=iid,
                            sold_quantity=filled_qty,
                            trade_date=trade_date,
                            pre_sell_events=pre_sell_events,
                            inst_meta=inst_meta,
                        )
                elif status == "deferred":
                    deferred += 1
                else:
                    rejected += 1
        return filled, deferred, rejected

    def _load_benchmark_regime_series(
        self,
        *,
        signal_date: date,
        window: int,
    ) -> tuple[float, ...] | None:
        csi_iid = self._reference_store.resolve_instrument_id("000300.SH")
        if csi_iid is None:
            return None
        try:
            idx_df = self._lake_query.query(
                "idx_bar_daily",
                clock=QueryClock.post_close(signal_date),
                start_date=signal_date - timedelta(days=int(window * 2) + 30),
                end_date=signal_date,
                instrument_ids=[csi_iid],
            )
        except Exception:
            return None
        if idx_df.is_empty() or not {"trade_date", "close"}.issubset(idx_df.columns):
            return None
        sub = (
            idx_df.sort("trade_date")
            .unique(subset=["trade_date"], keep="last")
            .sort("trade_date")
        )
        if sub.is_empty():
            return None
        vals = [
            float(v)
            for v in sub["close"].to_list()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0.0
        ]
        return tuple(vals) if vals else None

    def _next_session_date(self, day: date) -> date:
        try:
            return self._reference_store.next_trading_day(day)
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
        without_limits: list[int] = []
        ref_store = getattr(self, "_reference_store", None)
        etf_profiles = (
            ref_store.list_etf_profiles()
            if ref_store is not None and hasattr(ref_store, "list_etf_profiles")
            else {}
        )
        for dataset in ("eq_bar_daily", "etf_bar_daily"):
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
                prof = etf_profiles.get(iid) if dataset == "etf_bar_daily" else None
                limit_up, limit_down = _bar_price_limits(
                    dataset,
                    row,
                    master_limit_pct=prof.price_limit_rate
                    if prof is not None
                    else None,
                )
                if limit_up is None or limit_down is None:
                    without_limits.append(iid)
                bars[iid] = _ExecBar(
                    open=open_p,
                    high=float(row.get("high") or max(open_p, close_p)),
                    low=float(row.get("low") or min(open_p, close_p)),
                    close=close_p,
                    prev_close=float(row.get("pre_close") or open_p),
                    volume=vol,
                    amount=amt,
                    is_suspended=bool(row.get("is_suspended", False)),
                    limit_up=limit_up,
                    limit_down=limit_down,
                )
        if without_limits:
            # The matcher skips limit interception when a limit is unknown.
            logger.warning(
                "Wave 2 execution bars carry no price limits; interception is off",
                event="wave2_execution_bars_missing_limits",
                trade_date=trade_date.isoformat(),
                instrument_count=len(without_limits),
                instrument_ids=without_limits[:20],
            )
        return bars


def _empty_package(
    *,
    spec: StrategySpec,
    signal_date: date,
    intended_trade_date: date,
    now: datetime,
    regime_active: bool,
    regime_note: str,
) -> EodSignalPackage:
    return EodSignalPackage(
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


def _summarize_package_weights(
    pkg: EodSignalPackage,
) -> tuple[list[str], float, str | None, float]:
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
    return buy_ids, max_single, max_ind_name, max_ind_weight


def _resolve_precheck_policy(
    *,
    base_policy: KillSwitchPolicy | None,
    max_industry_weight: float | None,
) -> tuple[KillSwitchPolicy | None, float | None]:
    eff_ind_cap = (
        max_industry_weight
        if max_industry_weight is not None
        else (
            base_policy.halt_industry_concentration if base_policy is not None else None
        )
    )
    if base_policy is not None:
        active = (
            replace(base_policy, halt_industry_concentration=eff_ind_cap)
            if eff_ind_cap != base_policy.halt_industry_concentration
            else base_policy
        )
        return active, eff_ind_cap
    if eff_ind_cap is not None:
        return KillSwitchPolicy(halt_industry_concentration=eff_ind_cap), eff_ind_cap
    return None, None


def _load_daily_closes_by_date(
    lake_query: LakeQueryService,
    *,
    instrument_ids: list[int],
    start_date: date,
    end_date: date,
) -> dict[str, dict[int, float]]:
    prices_by_date: dict[str, dict[int, float]] = {}
    if not instrument_ids:
        return prices_by_date
    clock = QueryClock.post_close(end_date)
    for ds in ("eq_bar_daily", "etf_bar_daily", "cb_bar_daily"):
        try:
            df = lake_query.query(
                ds,
                clock=clock,
                start_date=start_date,
                end_date=end_date,
                instrument_ids=instrument_ids,
            )
        except Exception as exc:
            # local-206 B3 / local-214 D2.5: fail-closed when lake_query raises
            # on non-empty holdings — never silently swallow and feed fake 0.0
            # drawdown into the KillSwitch.
            logger.exception(
                "Drawdown scan failed to query closes",
                event="wave2_drawdown_scan_query_failed",
                dataset=ds,
                instrument_count=len(instrument_ids),
                start_date=start_date.isoformat(),
                end_date=end_date.isoformat(),
                error=str(exc),
            )
            raise
        if df.is_empty() or "close" not in df.columns:
            continue
        # local-206 B2 / local-216 D2: Paper ledger books ex-date corporate
        # actions directly (DIVIDEND / SPLIT / TAX), so drawdown replay uses
        # raw unadjusted closes with AccountLedgerRebuilder — eliminating the
        # end-date QFQ scaling bias on cash-heavy accounts.
        for row in df.select("instrument_id", "trade_date", "close").iter_rows(
            named=True
        ):
            td_raw = row["trade_date"]
            d_s = td_raw.isoformat() if isinstance(td_raw, date) else str(td_raw)
            px = row.get("close")
            if isinstance(px, (int, float)) and not isinstance(px, bool) and px > 0:
                prices_by_date.setdefault(d_s, {})[int(row["instrument_id"])] = float(
                    px
                )
    return prices_by_date


def _accumulate_external_flows(
    effective_events: tuple[object, ...],
) -> dict[str, float]:
    flows: dict[str, float] = {}
    for ev in effective_events:
        et = getattr(ev, "event_type", None)
        td = str(getattr(ev, "trade_date", ""))
        amt = float(getattr(ev, "gross_amount", 0.0))
        if et in {AccountEventType.OPENING_CASH, AccountEventType.DEPOSIT}:
            flows[td] = flows.get(td, 0.0) + amt
        elif et is AccountEventType.WITHDRAWAL:
            flows[td] = flows.get(td, 0.0) - amt
    return flows


def _extract_open_entry_dates(
    raw_events: tuple[AccountEvent, ...],
    open_iids: set[int],
) -> dict[int, date]:
    entry_date_by_iid: dict[int, date] = {}
    qty_by_iid: dict[int, float] = {}
    for ev in resolve_effective_events(raw_events):
        if ev.instrument_id is None:
            continue
        iid = int(ev.instrument_id)
        if iid not in open_iids:
            continue
        if ev.event_type is AccountEventType.BUY:
            if qty_by_iid.get(iid, 0.0) <= _EPS:
                entry_date_by_iid[iid] = date.fromisoformat(ev.trade_date)
            qty_by_iid[iid] = qty_by_iid.get(iid, 0.0) + max(0.0, float(ev.quantity))
        elif ev.event_type is AccountEventType.SELL:
            rem = qty_by_iid.get(iid, 0.0) - max(0.0, float(ev.quantity))
            if rem <= _EPS:
                qty_by_iid[iid] = 0.0
                entry_date_by_iid.pop(iid, None)
            else:
                qty_by_iid[iid] = rem
    return entry_date_by_iid


def _adj_price_col(frame: pl.DataFrame) -> str | None:
    """Prefer split/dividend-adjusted close over raw close for signal & risk math."""
    for col in ("adj_close", "market.close", "eq.close", "etf.close", "close"):
        if col in frame.columns:
            return col
    return None


def _load_peak_and_latest_closes(
    lake_query: LakeQueryService,
    *,
    entry_date_by_iid: dict[int, date],
    signal_date: date,
) -> tuple[dict[int, float], dict[int, float]]:
    min_entry = min(entry_date_by_iid.values())
    peak_by_iid: dict[int, float] = {}
    latest_by_iid: dict[int, float] = {}
    clock = QueryClock.post_close(signal_date)
    for ds in ("eq_bar_daily", "etf_bar_daily"):
        try:
            hist_df = lake_query.query(
                ds,
                clock=clock,
                start_date=min_entry,
                end_date=signal_date,
                instrument_ids=sorted(entry_date_by_iid),
            )
        except Exception as exc:
            logger.debug(
                "Skipping close lookup in trailing stop",
                event="wave2_trailing_stop_close_lookup_skipped",
                dataset=ds,
                error=str(exc),
            )
            continue
        if hist_df.is_empty() or "close" not in hist_df.columns:
            continue
        adj_col = "adj_factor"
        if adj_col in hist_df.columns:
            px_expr = (
                pl.when(
                    pl.col(adj_col).cast(pl.Float64, strict=False).is_not_null()
                    & (pl.col(adj_col).cast(pl.Float64, strict=False) > 0.0)
                )
                .then(
                    pl.col("close").cast(pl.Float64, strict=False)
                    * pl.col(adj_col).cast(pl.Float64, strict=False)
                )
                .otherwise(pl.lit(None, dtype=pl.Float64))
                .alias("_adj_px")
            )
        else:
            px_expr = pl.col("close").cast(pl.Float64, strict=False).alias("_adj_px")
        for row in (
            hist_df.select("instrument_id", "trade_date", px_expr)
            .sort("trade_date")
            .iter_rows(named=True)
        ):
            iid = int(row["instrument_id"])
            ed = entry_date_by_iid.get(iid)
            td_raw = row["trade_date"]
            td_d = (
                td_raw if isinstance(td_raw, date) else date.fromisoformat(str(td_raw))
            )
            px = row.get("_adj_px")
            if (
                ed is None
                or td_d < ed
                or not isinstance(px, (int, float))
                or isinstance(px, bool)
                or px <= 0.0
            ):
                continue
            px_f = float(px)
            peak_by_iid[iid] = max(peak_by_iid.get(iid, 0.0), px_f)
            if td_d == signal_date:
                latest_by_iid[iid] = px_f
    return peak_by_iid, latest_by_iid


def _compute_atr20_by_iid(
    masked_panel: pl.DataFrame,
    *,
    instrument_ids: list[int],
    signal_date: date,
) -> dict[int, float]:
    cols = set(masked_panel.columns)
    close_c = _adj_price_col(masked_panel)
    high_c = next(
        (c for c in ("eq.high", "etf.high", "market.high", "high") if c in cols), None
    )
    low_c = next(
        (c for c in ("eq.low", "etf.low", "market.low", "low") if c in cols), None
    )
    if close_c is None or high_c is None or low_c is None:
        return {}
    sub_atr = (
        masked_panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(instrument_ids)
        )
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            pl.col(close_c).shift(1).over("instrument_id").alias("__prev_c__")
        )
        .with_columns(
            pl.max_horizontal(
                pl.col(high_c) - pl.col(low_c),
                (pl.col(high_c) - pl.col("__prev_c__")).abs(),
                (pl.col(low_c) - pl.col("__prev_c__")).abs(),
            ).alias("__tr__")
        )
        .with_columns(
            pl.col("__tr__")
            .rolling_mean(window_size=20, min_samples=5)
            .over("instrument_id")
            .alias("__atr20__")
        )
        .filter(pl.col("trade_date") == signal_date)
    )
    atr_by_iid: dict[int, float] = {}
    for row in sub_atr.iter_rows(named=True):
        val = row.get("__atr20__")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0.0:
            atr_by_iid[int(row["instrument_id"])] = float(val)
    return atr_by_iid


def _is_trailing_stop_breached(
    *,
    spec: StrategySpec,
    peak_px: float,
    cur_px: float,
    atr_v: float,
) -> bool:
    if peak_px <= _EPS or cur_px <= _EPS:
        return False
    mode = spec.regime.trailing_stop_mode
    if mode == "atr_multiple":
        mult = spec.regime.trailing_stop_value
        return (
            mult is not None
            and mult > 0.0
            and atr_v > _EPS
            and cur_px <= peak_px - float(mult) * atr_v + _EPS
        )
    stop_rate = (
        spec.regime.trailing_stop_value
        if mode == "hwm_pct" and spec.regime.trailing_stop_value is not None
        else spec.regime.trailing_stop_rate
    )
    return stop_rate is not None and cur_px <= peak_px * (1.0 - float(stop_rate)) + _EPS


def _apply_defensive_and_vol_target(
    *,
    weights_by_id: dict[int, float],
    spec: StrategySpec,
    masked_panel: pl.DataFrame,
    signal_date: date,
    stopped_set: set[int],
    prior_weights: dict[int, float] | None,
) -> tuple[dict[int, float], float]:
    out = dict(weights_by_id)
    def_id = spec.regime.defensive_asset_instrument_id
    defensive_alloc = 0.0
    if stopped_set and def_id is not None and prior_weights:
        stopped_freed = sum(float(prior_weights.get(iid, 0.0)) for iid in stopped_set)
        investable = max(0.0, 1.0 - float(spec.allocation.cash_target))
        cur_eq_sum = sum(out.values())
        if cur_eq_sum + stopped_freed > investable + _EPS and cur_eq_sum > _EPS:
            keep_scale = max(0.0, investable - stopped_freed) / cur_eq_sum
            out = {iid: w * keep_scale for iid, w in out.items()}
        defensive_alloc = min(investable, stopped_freed)

    target_vol = spec.regime.target_vol_annual
    if target_vol is not None and target_vol > _EPS and out:
        pre_sum = sum(out.values())
        realized_vol = _compute_realized_portfolio_vol_annual(
            weights_by_id=out,
            panel=masked_panel,
            signal_date=signal_date,
        )
        if realized_vol > target_vol + _EPS:
            scale = target_vol / realized_vol
            out = {iid: w * scale for iid, w in out.items()}
            defensive_alloc += max(0.0, pre_sum - sum(out.values()))
    return out, defensive_alloc


@dataclass(frozen=True, slots=True)
class _EquitySignalRowInput:
    iid: int
    direction: Literal["buy", "sell", "hold"]
    target_weight: float
    score: float
    rank: int
    row: dict[str, object]
    meta: InstrumentMasterRow | None
    industry: str


def _build_equity_signal_item(
    *,
    spec: StrategySpec,
    signal_date: date,
    data: _EquitySignalRowInput,
) -> EodSignalItem:
    ref_price = _row_float(data.row, "close", _row_float(data.row, "adj_close", 1.0))
    return EodSignalItem(
        signal_id=_signal_id(
            spec.strategy_id, spec.version, signal_date, data.iid, data.direction
        ),
        instrument_id=data.iid,
        ts_code=data.meta.ts_code if data.meta is not None else f"{data.iid:06d}",
        name=data.meta.name if data.meta is not None else f"Instrument-{data.iid}",
        direction=data.direction,
        target_weight=round(data.target_weight, 6),
        score=round(data.score, 6),
        rank=data.rank,
        reference_price=max(ref_price, 0.01),
        is_one_word_limit=bool(data.row.get("is_one_word_limit", False)),
        is_suspended=bool(data.row.get("is_suspended", False)),
        has_recent_unlock_30d=bool(data.row.get("has_recent_unlock_30d", False)),
        industry=data.industry,
    )


def _check_breadth_overlay(
    hist: pl.DataFrame,
    *,
    breadth_min_ratio: float,
    signal_date: date,
) -> str | None:
    pcol = _adj_price_col(hist)
    if pcol is None:
        return None
    with_ma = hist.sort(["instrument_id", "trade_date"]).with_columns(
        pl.col(pcol)
        .rolling_mean(window_size=20, min_samples=5)
        .over("instrument_id")
        .alias("__ma20__")
    )
    day_b = with_ma.filter(
        (pl.col("trade_date") == signal_date)
        & pl.col(TRADABLE_MASK_COL).fill_null(False)
        & pl.col("__ma20__").is_not_null()
        & pl.col(pcol).is_not_null()
    )
    if day_b.is_empty():
        return None
    above = int(day_b.filter(pl.col(pcol) > pl.col("__ma20__")).height)
    breadth_ratio = above / day_b.height
    if breadth_ratio < breadth_min_ratio:
        return f"breadth_below_min:{breadth_ratio:.3f}<{breadth_min_ratio:.3f}"
    return None


def _check_index_below_ma(
    hist: pl.DataFrame,
    *,
    window: int,
    min_samples: int,
    reason: str,
    benchmark_vals: Sequence[float] | None = None,
) -> str | None:
    if benchmark_vals is not None and len(benchmark_vals) >= min_samples:
        vals = [float(v) for v in benchmark_vals[-window:] if math.isfinite(float(v))]
        if len(vals) >= min_samples and vals[-1] < (sum(vals) / len(vals)):
            return reason
        return None
    pcol = _adj_price_col(hist)
    if pcol is None:
        return None
    rets = (
        hist.select(
            "instrument_id",
            "trade_date",
            pl.col(pcol).cast(pl.Float64, strict=False).alias("_px"),
        )
        .filter(pl.col("_px").is_not_null() & (pl.col("_px") > _EPS))
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            (pl.col("_px") / pl.col("_px").shift(1).over("instrument_id") - 1.0).alias(
                "_ret"
            )
        )
        .group_by("trade_date")
        .agg(pl.col("_ret").mean().alias("_mean_ret"))
        .sort("trade_date")
    )
    if rets.is_empty():
        return None
    levels: list[float] = []
    lvl = 1.0
    for r in rets["_mean_ret"].to_list():
        if r is not None and math.isfinite(float(r)):
            lvl *= max(1e-6, 1.0 + float(r))
        levels.append(lvl)
    vals = levels[-window:]
    if len(vals) >= min_samples and vals[-1] < (sum(vals) / len(vals)):
        return reason
    return None


def _evaluate_macro_risk_on(
    hist: pl.DataFrame,
    *,
    benchmark_vals: Sequence[float] | None,
    macro_snapshot: MacroRegimeSnapshot | None,
) -> str | None:
    if macro_snapshot is not None and (
        macro_snapshot.regime_mode == "full_macro"
        or macro_snapshot.breadth_ratio is not None
    ):
        if not macro_snapshot.is_risk_on:
            return (
                f"macro_risk_on_only:{macro_snapshot.state}"
                f":{macro_snapshot.regime_mode}"
            )
        return None
    return _check_index_below_ma(
        hist,
        window=60,
        min_samples=_RISK_ON_MIN_SAMPLES,
        reason="macro_risk_on_only_below_ma60",
        benchmark_vals=benchmark_vals,
    )


def _evaluate_regime_overlay(
    panel: pl.DataFrame,
    *,
    spec: StrategySpec,
    signal_date: date,
    benchmark_vals: Sequence[float] | None = None,
    macro_snapshot: MacroRegimeSnapshot | None = None,
) -> str | None:
    pcol = _adj_price_col(panel)
    if (
        spec.regime.breadth_min_ratio is None
        and spec.regime.benchmark_ma_window is None
        and spec.regime.macro_regime_filter != "risk_on_only"
    ) or (pcol is None and benchmark_vals is None and macro_snapshot is None):
        return None
    hist = panel.filter(pl.col("trade_date") <= signal_date)
    if hist.is_empty() and macro_snapshot is None:
        return None
    if spec.regime.breadth_min_ratio is not None and not hist.is_empty():
        note = _check_breadth_overlay(
            hist,
            breadth_min_ratio=spec.regime.breadth_min_ratio,
            signal_date=signal_date,
        )
        if note is not None:
            return note
    if spec.regime.benchmark_ma_window is not None and (
        not hist.is_empty() or benchmark_vals is not None
    ):
        win = spec.regime.benchmark_ma_window
        note = _check_index_below_ma(
            hist,
            window=win,
            min_samples=win,
            reason=f"benchmark_below_ma{win}",
            benchmark_vals=benchmark_vals,
        )
        if note is not None:
            return note
    if spec.regime.macro_regime_filter == "risk_on_only":
        return _evaluate_macro_risk_on(
            hist,
            benchmark_vals=benchmark_vals,
            macro_snapshot=macro_snapshot,
        )
    return None


def _apply_industry_weight_cap(
    capped: dict[int, float],
    *,
    ind_cap: float | None,
    industry_map: dict[int, str] | None,
) -> dict[int, float]:
    if ind_cap is None or not industry_map:
        return capped
    out = dict(capped)
    ind_totals: dict[str, float] = {}
    for iid, w in out.items():
        if w <= _EPS:
            continue
        ind_s = (industry_map.get(iid) or "").strip()
        if ind_s and ind_s != "Unclassified":
            ind_totals[ind_s] = ind_totals.get(ind_s, 0.0) + w
    for ind_s, ind_sum in ind_totals.items():
        if ind_sum > ind_cap + _EPS:
            scale = ind_cap / ind_sum
            for iid in list(out):
                if (industry_map.get(iid) or "").strip() == ind_s:
                    out[iid] *= scale
    return out


def _compute_target_weights(
    *,
    selected: tuple[int, ...],
    scores: dict[int, float],
    panel: pl.DataFrame,
    signal_date: date,
    spec: StrategySpec,
    prior_weights: dict[int, float] | None = None,
    industry_map: dict[int, str] | None = None,
) -> dict[int, float]:
    if not selected:
        return {}
    method = spec.allocation.allocation_method
    if method in {
        "cvxpy_turnover_penalized",
        "cvxpy_cvar",
        "cvxpy_risk_parity",
    }:
        return _compute_cvxpy_turnover_weights(
            selected=selected,
            scores=scores,
            panel=panel,
            signal_date=signal_date,
            spec=spec,
            prior_weights=prior_weights or {},
            industry_map=industry_map or {},
        )
    has_px = _adj_price_col(panel) is not None
    core_method: CoreAllocationMethod = (
        method
        if method in ("equal_weight", "score_weight", "inverse_vol", "risk_parity")
        else "equal_weight"
    )
    if core_method in ("risk_parity", "inverse_vol") and not has_px:
        core_method = "equal_weight"

    score_arr = np.asarray(
        [float(scores.get(iid, 0.0)) for iid in selected], dtype=np.float64
    )
    vol_arr: np.ndarray | None = None
    close_win: np.ndarray | None = None
    if core_method in ("inverse_vol", "risk_parity"):
        vol_arr = _extract_selected_vol20_arr(
            selected=selected, panel=panel, signal_date=signal_date
        )
    if core_method == "risk_parity":
        close_win = _extract_selected_close_window_60d(
            selected=selected, panel=panel, signal_date=signal_date
        )

    raw_arr = compute_raw_allocation_weights(
        method=core_method,
        scores=score_arr,
        volatilities=vol_arr,
        close_window=close_win,
        risk_parity_lookback=DEFAULT_RISK_PARITY_LOOKBACK,
    )
    industries = (
        tuple((industry_map or {}).get(iid) for iid in selected)
        if spec.allocation.max_industry_weight is not None and industry_map
        else None
    )
    clamped = clamp_target_weights(
        raw_arr,
        cash_target=spec.allocation.cash_target,
        max_single_weight=spec.allocation.max_single_weight,
        min_weight=spec.allocation.min_weight,
        max_industry_weight=spec.allocation.max_industry_weight,
        industries=industries,
        redistribute_cap_excess=True,
    )
    return {
        int(iid): float(w)
        for iid, w in zip(selected, clamped.weights.tolist(), strict=True)
        if float(w) > _EPS
    }


def _extract_selected_vol20_arr(
    *,
    selected: tuple[int, ...],
    panel: pl.DataFrame,
    signal_date: date,
) -> np.ndarray:
    pcol = _adj_price_col(panel) or "close"
    sub = (
        panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(list(selected))
        )
        .select("trade_date", "instrument_id", pl.col(pcol).alias("_px"))
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            (pl.col("_px") / pl.col("_px").shift(1).over("instrument_id") - 1.0).alias(
                "ret"
            )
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
    return np.asarray([vol_map.get(iid, 0.02) for iid in selected], dtype=np.float64)


def _extract_selected_close_window_60d(
    *,
    selected: tuple[int, ...],
    panel: pl.DataFrame,
    signal_date: date,
) -> np.ndarray:
    pcol = _adj_price_col(panel) or "close"
    n = len(selected)
    sub = (
        panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(list(selected))
        )
        .select("trade_date", "instrument_id", pl.col(pcol).alias("_px"))
        .sort("trade_date")
    )
    if sub.is_empty():
        return np.empty((0, n), dtype=np.float64)
    pivoted = (
        sub.pivot(values="_px", index="trade_date", on="instrument_id")
        .sort("trade_date")
        .tail(DEFAULT_RISK_PARITY_LOOKBACK + 1)
    )
    cols_arr: list[np.ndarray] = []
    for iid in selected:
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
    return np.column_stack(cols_arr)


def _compute_cvxpy_turnover_weights(
    *,
    selected: tuple[int, ...],
    scores: dict[int, float],
    panel: pl.DataFrame,
    signal_date: date,
    spec: StrategySpec,
    prior_weights: dict[int, float],
    industry_map: dict[int, str],
) -> dict[int, float]:
    investable = max(0.0, 1.0 - spec.allocation.cash_target)
    n = len(selected)
    close_mat = np.empty((0, n), dtype=np.float64)
    pcol = _adj_price_col(panel)
    if pcol is not None:
        sub = (
            panel.filter(
                (pl.col("trade_date") <= signal_date)
                & pl.col("instrument_id").is_in(list(selected))
            )
            .select("trade_date", "instrument_id", pl.col(pcol).alias("_px"))
            .sort("trade_date")
        )
        if not sub.is_empty():
            pivoted = (
                sub.pivot(values="_px", index="trade_date", on="instrument_id")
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
    scenario_returns = (
        extract_causal_return_scenarios(close_mat)
        if spec.allocation.allocation_method == "cvxpy_cvar"
        else None
    )
    opt_method: Literal["mvo", "historical_cvar", "risk_parity"] = (
        "historical_cvar"
        if spec.allocation.allocation_method == "cvxpy_cvar"
        else (
            "risk_parity"
            if spec.allocation.allocation_method == "cvxpy_risk_parity"
            else "mvo"
        )
    )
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
            method=opt_method,
            scenario_returns=scenario_returns,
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
    pcol = _adj_price_col(panel)
    if not active_ids or pcol is None:
        return 0.0
    w_vec = np.asarray([weights_by_id[iid] for iid in active_ids], dtype=np.float64)
    sub = (
        panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(active_ids)
        )
        .select("trade_date", "instrument_id", pl.col(pcol).alias("_px"))
        .sort("trade_date")
    )
    if sub.is_empty():
        return 0.0
    pivoted = (
        sub.pivot(values="_px", index="trade_date", on="instrument_id")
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
    if not selected:
        return {}
    close_win = _extract_selected_close_window_60d(
        selected=selected, panel=panel, signal_date=signal_date
    )
    vol_arr = _extract_selected_vol20_arr(
        selected=selected, panel=panel, signal_date=signal_date
    )
    raw = compute_risk_parity_weights(
        close_win,
        vol_arr,
        lookback_days=DEFAULT_RISK_PARITY_LOOKBACK,
    )
    investable = max(0.0, 1.0 - cash_target)
    return {
        int(iid): float(w) * investable
        for iid, w in zip(selected, raw.tolist(), strict=True)
    }


def _compute_inverse_vol_weights(
    *,
    selected: tuple[int, ...],
    panel: pl.DataFrame,
    signal_date: date,
    cash_target: float,
) -> dict[int, float]:
    if not selected:
        return {}
    vol_arr = _extract_selected_vol20_arr(
        selected=selected, panel=panel, signal_date=signal_date
    )
    raw = compute_raw_allocation_weights(
        method="inverse_vol",
        scores=np.zeros(len(selected), dtype=np.float64),
        volatilities=vol_arr,
    )
    investable = max(0.0, 1.0 - cash_target)
    return {
        int(iid): float(w) * investable
        for iid, w in zip(selected, raw.tolist(), strict=True)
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
    spec: StrategySpec,
    *,
    expr_lookback: int,
    expr_deps: tuple[str, ...],
) -> tuple[int, tuple[str, ...]]:
    min_lookback = (
        60
        if spec.allocation.allocation_method
        in {
            "risk_parity",
            "cvxpy_turnover_penalized",
            "cvxpy_cvar",
            "cvxpy_risk_parity",
        }
        else 20
    )
    if spec.regime.target_vol_annual is not None:
        min_lookback = max(min_lookback, 25)
    if spec.regime.trailing_stop_mode == "atr_multiple":
        min_lookback = max(min_lookback, 25)
    if spec.regime.macro_regime_filter == "risk_on_only":
        min_lookback = max(min_lookback, 65)
    if spec.regime.benchmark_ma_window is not None:
        min_lookback = max(min_lookback, spec.regime.benchmark_ma_window)
    lookback = max(expr_lookback, min_lookback)
    deps_list = list(expr_deps)
    if (
        spec.universe.min_market_cap is not None
        or spec.universe.max_market_cap is not None
    ):
        deps_list.append("eq.total_market_cap")
    for rule in spec.alpha.filter_rules:
        col = normalize_dsl_column_name(rule.column.strip())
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
    dict[int, EodSignalItem],
    dict[int, float],
]:
    strategy_targets: dict[str, dict[int, float]] = {}
    strategy_currents: dict[str, dict[int, float]] = {}
    sample_item_by_iid: dict[int, EodSignalItem] = {}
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


def is_strategy_rebalance_due(
    rebalance_freq: str,
    *,
    signal_date: date,
    prior_signal_date: date | None,
) -> bool:
    """Return True when a member strategy is due to rebalance on ``signal_date``."""
    if prior_signal_date is None or rebalance_freq == "daily":
        return True
    if rebalance_freq == "weekly":
        return signal_date.isocalendar()[:2] != prior_signal_date.isocalendar()[:2]
    if rebalance_freq == "biweekly":
        return (signal_date - prior_signal_date).days >= _BIWEEKLY_DAYS
    if rebalance_freq == "monthly":
        return (signal_date.year, signal_date.month) != (
            prior_signal_date.year,
            prior_signal_date.month,
        )
    return True


def carry_forward_signal_package(
    prior_pkg: EodSignalPackage,
    *,
    signal_date: date,
    intended_trade_date: date,
    now: datetime,
) -> EodSignalPackage:
    """Hold prior weights unchanged on non-rebalance days (independent sync)."""
    held_items = tuple(
        replace(
            item,
            signal_id=_signal_id(
                prior_pkg.strategy_id,
                prior_pkg.strategy_version,
                signal_date,
                item.instrument_id,
                "hold",
            ),
            direction="hold",
        )
        for item in prior_pkg.items
        if item.target_weight > _EPS
    )
    return EodSignalPackage(
        package_id=_package_id(
            prior_pkg.strategy_id, prior_pkg.strategy_version, signal_date
        ),
        strategy_id=prior_pkg.strategy_id,
        strategy_version=prior_pkg.strategy_version,
        strategy_name=prior_pkg.strategy_name,
        signal_date=signal_date,
        intended_trade_date=intended_trade_date,
        spec_hash=prior_pkg.spec_hash,
        created_at=now,
        items=held_items,
        regime_active=prior_pkg.regime_active,
        regime_note="carried_forward_independent_sync",
    )


def build_netted_portfolio_package(
    req: NettedPortfolioPackageRequest,
) -> tuple[EodSignalPackage, StrategyPortfolioNettingResult]:
    """Assemble a unified cross-strategy netted EodSignalPackage for a portfolio."""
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

    items: list[EodSignalItem] = []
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
            EodSignalItem(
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

    pkg = EodSignalPackage(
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
            f"|saved_cost_cny={netting.netting_saved_cost_cny:.2f}"
        ),
    )
    return pkg, netting
