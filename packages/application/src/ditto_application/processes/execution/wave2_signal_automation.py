"""
Wave 2 post-close automation coordinator composing deep modules.

Delegates:
- AST dataset readiness, lineage tagging & KillSwitch gating to ``SignalReadinessGate``;
- Active strategy evaluation & joint-pool netting to ``EodSignalGenerator``;
- Paper mechanical fills & dividend-tax booking to ``PaperAutoFollowExecutor``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from ditto_data.catalog.lake_catalog_store import DatasetWatermarkRow
from ditto_data.lake.query_service import LakeQueryService
from ditto_execution.paper.session import (
    PaperAutoFollowBinding,
    PaperAutoFollowPriceMode,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_risk.kill_switch import KillSwitchPolicy
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.store import EodSignalPackage

from ditto_application.processes.execution.eod_signal_generator import (
    EodSignalGenerator,
)
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.paper_auto_follow import (
    PaperAutoFollowExecutor,
    PaperAutoFollowRunReceipt,
)
from ditto_application.processes.execution.portfolio_netting import (
    PortfolioNettingCoordinator,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    SignalPrecheckResult,
    SignalReadinessGate,
    Wave2AutomationStores,
)

__all__ = [
    "Wave2EodSignalAutomation",
    "Wave2SignalRunReceipt",
]


@dataclass(frozen=True, slots=True)
class Wave2SignalRunReceipt:
    """Outcome of running Wave 2 post-close signals and Paper auto-follow."""

    signal_date: date
    generated_packages: tuple[EodSignalPackage, ...]
    paper_receipts: tuple[PaperAutoFollowRunReceipt, ...]
    portfolio_netted_packages: tuple[EodSignalPackage, ...] = ()
    precheck_results: tuple[SignalPrecheckResult, ...] = ()


class Wave2EodSignalAutomation:
    """
    Hooked into ``DataLakeWaveScheduler._on_eod_signal_ready``.

    Coordinates the three post-close deep modules while enforcing strict PIT
    causality at ``POST_CLOSE(target_date)``:
    1. Settles prior-day Paper auto-follow packages via ``PaperAutoFollowExecutor``.
    2. Evaluates Active strategies & joint-pool netting via ``EodSignalGenerator``
       and ``SignalReadinessGate``.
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
        resolved_clock_fn = (
            clock_fn if clock_fn is not None else lambda: datetime.now(UTC)
        )
        self.panel_builder = panel_builder
        self.readiness_gate = SignalReadinessGate(
            strategy_store=stores.strategy_store,
            paper_store=stores.paper_store,
            account_journal=stores.account_journal,
            lake_query=lake_query,
            catalog_store=stores.catalog_store,
            kill_switch_policy=kill_switch_policy,
        )
        self.portfolio_netter = PortfolioNettingCoordinator(
            stores=stores,
            panel_builder=panel_builder,
            lake_query=lake_query,
            clock_fn=resolved_clock_fn,
        )
        self.signal_generator = EodSignalGenerator(
            stores=stores,
            portfolio_netter=self.portfolio_netter,
            readiness_gate=self.readiness_gate,
            panel_builder=panel_builder,
            lake_query=lake_query,
            compiler=compiler,
            clock_fn=resolved_clock_fn,
        )
        self.paper_executor = PaperAutoFollowExecutor(
            signal_store=stores.signal_store,
            reference_store=stores.reference_store,
            paper_store=stores.paper_store,
            account_journal=stores.account_journal,
            lake_query=lake_query,
            operate_paper=operate_paper,
            clock_fn=resolved_clock_fn,
        )

    def on_eod_signal_ready(
        self,
        target_date: date,
        *,
        degraded_datasets: Sequence[str] = (),
        only_strategy_ids: Sequence[str] | None = None,
        only_portfolio_ids: frozenset[str] | None = None,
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
        paper_receipts = self.paper_executor.run_for_date(
            target_date,
            only_strategy_ids=allowed_ids,
        )
        packages, netted_packages, precheck_results = (
            self.signal_generator.generate_for_date(
                target_date,
                degraded_datasets=normalized_degraded,
                only_strategy_ids=allowed_ids,
                only_portfolio_ids=only_portfolio_ids,
                data_provenance=normalized_provenance,
            )
        )
        return Wave2SignalRunReceipt(
            signal_date=target_date,
            generated_packages=packages,
            paper_receipts=paper_receipts,
            portfolio_netted_packages=netted_packages,
            precheck_results=precheck_results,
        )

    def preview_signal_package(
        self,
        spec: StrategySpec,
        *,
        signal_date: date,
        apply_precheck: bool = False,
        watermarks_override: Mapping[str, DatasetWatermarkRow] | None = None,
    ) -> EodSignalPackage:
        """Evaluate one StrategySpec at ``POST_CLOSE(signal_date)`` in memory."""
        return self.signal_generator.preview_strategy(
            spec,
            signal_date=signal_date,
            apply_precheck=apply_precheck,
            watermarks_override=watermarks_override,
        )

    def generate_signal_package(
        self,
        spec: StrategySpec,
        *,
        signal_date: date,
    ) -> EodSignalPackage:
        """Evaluate one Active StrategySpec at POST_CLOSE(signal_date) and persist."""
        return self.signal_generator.generate_strategy_package(
            spec,
            signal_date=signal_date,
        )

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
        return self.readiness_gate.evaluate_precheck(
            pkg,
            current_drawdown=current_drawdown,
            signal_date=signal_date,
            policy=policy,
            max_industry_weight=max_industry_weight,
        )

    def get_paper_auto_follow(self, account_id: str) -> PaperAutoFollowBinding | None:
        """Read Paper auto-follow binding after validating PAPER account identity."""
        return self.paper_executor.get_binding(account_id)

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
        return self.paper_executor.configure_binding(
            account_id=account_id,
            strategy_id=strategy_id,
            auto_follow=auto_follow,
            price_mode=price_mode,
            slippage_bps=slippage_bps,
        )

    def run_paper_auto_follow(
        self,
        *,
        account_id: str,
        trade_date: date,
    ) -> PaperAutoFollowRunReceipt:
        """Deterministically execute due target signals for one auto-follow account."""
        return self.paper_executor.run_account(
            account_id=account_id,
            trade_date=trade_date,
        )

    def sync_paper_corporate_actions(
        self,
        *,
        account_id: str,
        trade_date: date,
    ) -> int:
        """Book PIT-visible ex-date dividends and bonus/transfer shares for Paper."""
        return self.paper_executor.sync_corporate_actions(
            account_id=account_id,
            trade_date=trade_date,
        )
