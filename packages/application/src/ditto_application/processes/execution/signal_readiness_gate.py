"""
AST Signal Readiness Gate & KillSwitch Precheck deep module.

Encapsulates:
- Strategy expression AST dataset dependency extraction and ``C0-C3`` watermark
  alignment / per-strategy zero-collateral release metadata;
- Emergency source provenance and ``EodDataLineageSummary`` attachment;
- Flow-adjusted bound-Paper drawdown scanning and ContinuousRiskGate /
  KillSwitchPolicy + IndustryConcentration prechecks.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from types import MappingProxyType
from typing import Final

from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    LakeCatalogStore,
)
from ditto_data.ingestion.signal_gate import (
    C0_CORE_DATASETS_BY_ASSET_CLASS,
    StrategyDatasetRequirement,
    evaluate_cross_wave_signal_gate,
)
from ditto_data.lake.lineage import (
    build_dataset_lineage_summary,
    expand_dataset_hard_dependencies,
    snapshot_dataset_generations,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_execution.paper.session import PaperSessionStorePort
from ditto_features.panel.strategy_dependencies import (
    extract_strategies_ast_datasets,
    extract_strategy_ast_datasets,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import PRE_OPEN, QueryClock
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import logger
from ditto_portfolio.account_ledger import (
    AccountEventJournalPort,
    AccountEventType,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    resolve_effective_events,
)
from ditto_portfolio.accounting.account import AccountView
from ditto_portfolio.accounting.cash import CashBook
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
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.portfolio_store import StrategyPortfolioStorePort
from ditto_strategy.specs.store import (
    EodDataLineageSummary,
    EodSignalPackage,
    EodSignalStorePort,
    StrategySpecStorePort,
)

from ditto_application.exceptions import AppProcessError

__all__ = [
    "SignalPrecheckResult",
    "SignalReadinessGate",
    "Wave2AutomationStores",
    "apply_kill_switch_to_package",
    "confirmed_next_session",
    "default_wave2_kill_switch_policy",
    "evaluate_signal_precheck",
    "extract_active_strategy_datasets",
    "extract_active_strategy_requirements",
    "next_session_date",
]

_EPS: Final[float] = 1e-12
_MAX_SESSION_GAP_DAYS: Final[int] = 20


def confirmed_next_session(calendar: ReferenceReaderPort, basis: date) -> date | None:
    """Open-day lookups skip missing rows. Never infer a holiday across a gap."""
    try:
        if not calendar.is_trading_day(basis):
            return None
        next_day = calendar.next_trading_day(basis)
        span = (next_day - basis).days
        if not 0 < span <= _MAX_SESSION_GAP_DAYS or any(
            calendar.is_trading_day(basis + timedelta(days=offset))
            for offset in range(1, span)
        ):
            return None
    except LookupError:
        return None
    return next_day


def next_session_date(reference_store: ReferenceReaderPort, day: date) -> date:
    """Require the full exchange calendar before issuing or settling a signal."""
    session = confirmed_next_session(reference_store, day)
    if session is None:
        raise AppProcessError(f"无法确认 {day} 及下一交易日。请补齐交易日历。")
    return session


@dataclass(frozen=True, slots=True)
class Wave2AutomationStores:
    """Persisted store bundle shared across Wave 2 post-close deep modules."""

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
class SignalPrecheckResult:
    """Result of running KillSwitch & concentration precheck on a signal package."""

    passed: bool
    kill_switch_decision: KillSwitchDecision | None
    blocked_buy_count: int
    max_industry_weight: float
    max_industry_name: str | None


def default_wave2_kill_switch_policy() -> KillSwitchPolicy:
    """Return production default 3-tier drawdown KillSwitchPolicy for Wave 2."""
    return KillSwitchPolicy(
        alert_drawdown=0.10,
        halt_drawdown=0.15,
        liquidate_drawdown=0.25,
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
    clock: QueryClock,
) -> dict[str, dict[int, float]]:
    prices_by_date: dict[str, dict[int, float]] = {}
    if not instrument_ids:
        return prices_by_date
    end_date = clock.as_of_date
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
            # Fail-closed when lake_query raises on non-empty holdings so a
            # storage outage never feeds fake 0.0 drawdown into the KillSwitch.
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
        # Paper ledger books ex-date corporate actions directly (DIVIDEND /
        # SPLIT / TAX), so drawdown replay uses raw unadjusted closes with
        # AccountLedgerRebuilder — avoiding end-date QFQ bias on cash accounts.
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


def evaluate_signal_precheck(
    pkg: EodSignalPackage,
    *,
    current_drawdown: float = 0.0,
    signal_date: date | None = None,
    policy: KillSwitchPolicy | None = None,
    max_industry_weight: float | None = None,
) -> SignalPrecheckResult:
    """Evaluate ContinuousRiskGate, IndustryConcentration & KillSwitchPolicy."""
    buy_ids, max_single, max_ind_name, max_ind_weight = _summarize_package_weights(pkg)
    active_policy, eff_ind_cap = _resolve_precheck_policy(
        base_policy=policy,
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
        (IndustryConcentrationPreCheck(eff_ind_cap),) if eff_ind_cap is not None else ()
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


def apply_kill_switch_to_package(
    pkg: EodSignalPackage,
    precheck: SignalPrecheckResult,
) -> EodSignalPackage:
    """Gate or liquidate buys on ``pkg`` when a KillSwitch precheck blocks it."""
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


def extract_active_strategy_datasets(
    strategy_store: StrategySpecStorePort,
) -> frozenset[str]:
    """Return union of AST-required datasets across all Active strategies."""
    return extract_strategies_ast_datasets(strategy_store.list_active())


def extract_active_strategy_requirements(
    strategy_store: StrategySpecStorePort,
) -> tuple[StrategyDatasetRequirement, ...]:
    """Return per-strategy AST dataset requirements for zero-collateral gating."""
    return tuple(
        StrategyDatasetRequirement(
            strategy_id=spec.strategy_id,
            strategy_name=spec.name,
            asset_class=spec.universe.asset_class,
            required_datasets=extract_strategy_ast_datasets(spec),
        )
        for spec in strategy_store.list_active()
    )


class SignalReadinessGate:
    """
    Deep module for AST dataset readiness, watermark lineage, and risk gating.

    Hides AST extraction, ``C0-C3`` calendar watermark checks, emergency source
    lineage tagging, and bound-Paper drawdown KillSwitch prechecks behind a
    narrow interface shared by the Wave 2 scheduler and signal generator.
    """

    def __init__(
        self,
        *,
        strategy_store: StrategySpecStorePort,
        paper_store: PaperSessionStorePort,
        account_journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore | None = None,
        kill_switch_policy: KillSwitchPolicy | None = None,
    ) -> None:
        self._strategy_store = strategy_store
        self._paper_store = paper_store
        self._account_journal = account_journal
        self._lake_query = lake_query
        self._catalog_store = catalog_store
        self._kill_switch_policy = kill_switch_policy
        self._rebuilder = AccountLedgerRebuilder()

    def active_datasets(self) -> frozenset[str]:
        """Return union of AST-required datasets across all Active strategies."""
        return extract_active_strategy_datasets(self._strategy_store)

    def active_requirements(self) -> tuple[StrategyDatasetRequirement, ...]:
        """Return per-strategy AST dataset requirements for zero-collateral gating."""
        return extract_active_strategy_requirements(self._strategy_store)

    def latest_common_bar_date(
        self, specs: list[StrategySpec], *, require_ready: bool
    ) -> date | None:
        """A failed refresh may leave the previous business date in the catalog."""
        if self._catalog_store is None:
            return None
        datasets = frozenset(
            key
            for spec in specs
            for key in C0_CORE_DATASETS_BY_ASSET_CLASS[spec.universe.asset_class]
        )
        day = self._catalog_store.get_aligned_business_date(sorted(datasets))
        if day is None or not require_ready:
            return day
        decision = evaluate_cross_wave_signal_gate(
            target_date=day,
            catalog_store=self._catalog_store,
            registered_datasets=datasets,
            current_wave_statuses={},
        )
        return day if decision.can_trigger else None

    def snapshot_watermarks(self) -> dict[str, DatasetWatermarkRow] | None:
        """Snapshot current Tier 2 lake watermarks before panel evaluation."""
        if self._catalog_store is None:
            return None
        return {wm.dataset_key: wm for wm in self._catalog_store.list_watermarks()}

    def attach_lineage(
        self,
        pkg: EodSignalPackage,
        *,
        spec: StrategySpec,
        watermarks: Mapping[str, DatasetWatermarkRow] | None = None,
        preserve_generations: bool = False,
    ) -> EodSignalPackage:
        """Attach AST-scoped dataset_generations and EodDataLineageSummary."""
        resolved_wms = (
            watermarks if watermarks is not None else self.snapshot_watermarks()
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

    def apply_metadata(
        self,
        pkg: EodSignalPackage,
        *,
        spec: StrategySpec | None = None,
        normalized_degraded: tuple[str, ...],
        normalized_provenance: tuple[tuple[str, str], ...],
        watermarks: Mapping[str, DatasetWatermarkRow] | None = None,
    ) -> EodSignalPackage:
        """Merge degraded datasets & non-primary provenance onto ``pkg``."""
        updated = pkg
        merged_degraded = tuple(
            sorted(set(updated.degraded_datasets) | set(normalized_degraded))
        )
        if merged_degraded != updated.degraded_datasets:
            updated = replace(updated, degraded_datasets=merged_degraded)
        if normalized_provenance and updated.data_provenance != normalized_provenance:
            updated = replace(updated, data_provenance=normalized_provenance)
        if spec is not None and updated is not pkg:
            updated = self.attach_lineage(
                updated,
                spec=spec,
                watermarks=watermarks,
                preserve_generations=True,
            )
        return updated

    def evaluate_precheck(
        self,
        pkg: EodSignalPackage,
        *,
        current_drawdown: float = 0.0,
        signal_date: date | None = None,
        policy: KillSwitchPolicy | None = None,
        max_industry_weight: float | None = None,
    ) -> SignalPrecheckResult:
        """Evaluate KillSwitch & industry concentration precheck on ``pkg``."""
        return evaluate_signal_precheck(
            pkg,
            current_drawdown=current_drawdown,
            signal_date=signal_date,
            policy=policy if policy is not None else self._kill_switch_policy,
            max_industry_weight=max_industry_weight,
        )

    def compute_strategy_drawdown(
        self,
        strategy_id: str,
        *,
        clock: QueryClock,
    ) -> float:
        """Compute flow-adjusted mark-to-market drawdown ratio for bound Paper."""
        ledger_cutoff = (
            clock.as_of_date - timedelta(days=1)
            if clock.phase == PRE_OPEN
            else clock.as_of_date
        )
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
            if ev.trade_date <= ledger_cutoff.isoformat()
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
            clock=clock,
        )
        all_dates = sorted(
            {ev.trade_date for ev in effective_events}
            | set(prices_by_date)
            | {ledger_cutoff.isoformat()}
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
