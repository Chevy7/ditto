"""App 策略服务工厂 — 含 BacktestRuntimeBuilder 与 StrategyServiceFactory."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import partial
from io import BytesIO
from itertools import batched

import polars as pl
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.data_feed import (
    DataFeed,
    FeedInputRequirements,
    ProviderBackedDataFeed,
    SnapshotProviders,
)
from ditto_backtest.delisting_valuation import DelistingValuation
from ditto_backtest.engine_steps import is_rebalance_day
from ditto_backtest.paid_rights import PaidRightsPolicy, PaidRightsTerms
from ditto_backtest.participation import apply_market_participation, daily_participation
from ditto_backtest.result import (
    BacktestAccountStateSnapshot,
    BacktestPendingOrderSnapshot,
    BacktestRuntimeStateSnapshot,
    BacktestSettlementStateSnapshot,
)
from ditto_backtest.simulation import BrokerageModel
from ditto_backtest.simulation.fill import AShareFillModel
from ditto_backtest.simulation.settlement import AShareSettlementModel
from ditto_backtest.simulation.slippage import SlippageModel
from ditto_data.provider import BarQuery, DataProvider
from ditto_data.services.canonical_data import (
    RESTRICTED_VALUATION_PREFIX,
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_data.services.metadata_service import MetadataService
from ditto_execution.brokerage import Brokerage
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_execution.orders.model import Order
from ditto_execution.orders.status import OrderStatus
from ditto_execution.orders.ticket import OrderTicket
from ditto_execution.planner import ExecutionPlanner, SimpleExecutionPlanner
from ditto_execution.reality import AShareFeeModel
from ditto_execution.reality.ordinary_equity import (
    RULES_OBSERVED_AT,
    STOCK_HISTORY_RULES_OBSERVED_AT,
    cash_stock_board,
)
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.trading import FeeModel, InstrumentRuleProvider, InstrumentRules
from ditto_portfolio.accounting import Account, CashBook, Position
from ditto_portfolio.accounting.account import AccountView
from ditto_portfolio.accounting.conversions import ShareConversion
from ditto_portfolio.accounting.dividends import Distribution
from ditto_risk.pre_trade import (
    BuyingPowerCheck,
    CompositePreTradeCheck,
    LotSizeCheck,
    NoShortSellCheck,
    PriceValidityCheck,
)
from ditto_strategy.alpha.parameters import EffectiveParameter
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.selection_evidence import (
    SelectionEvidenceSink,
)
from ditto_strategy.alpha.specs import StrategySpec
from ditto_strategy.models import (
    ArtifactKind,
    StrategyArtifactRecord,
    StrategySpecRecord,
)
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)

from ditto_application.artifact_evidence import (
    ArtifactFileLayout,
    save_historical_inputs_files,
    verify_historical_inputs_files,
)
from ditto_application.builders._resolution import (
    ResolutionResult,
)
from ditto_application.builders.exit_valuation import exit_held_valuation_notes
from ditto_application.builders.runtime_builder import (
    StrategyRuntimeBuilder,
)
from ditto_application.catalog_maturity import assert_strategy_runtime_data_allowed
from ditto_application.contracts import (
    BACKTEST_DATA_BASELINE,
    REGIME_DEFAULT_LOOKBACK,
    CostConfig,
)
from ditto_application.exceptions import AppBuilderError, AppError
from ditto_application.processes.execution._factor_bundle import factor_history_days
from ditto_application.processes.execution.backtest_audit import resolve_run_id
from ditto_application.processes.execution.backtest_process import (
    DEFAULT_KNOWLEDGE_LAG_DAYS,
    BacktestCatalogRequestConfig,
    BacktestService,
    BacktestServiceConfig,
    BacktestServiceOptions,
)
from ditto_application.processes.execution.factor_bridge import CompiledExpressions
from ditto_application.processes.execution.fee_override import build_slippage_model
from ditto_application.processes.execution.strategy_input import StrategyInputAssembler
from ditto_application.processes.execution.strategy_run_process import (
    StrategyRunService,
    StrategyRunServiceConfig,
)
from ditto_application.processes.execution.strategy_runtime import (
    PublishedStrategyRuntime,
    financial_dependencies,
    requires_classification,
    uses_only_stock_momentum,
)
from ditto_application.processes.experiments._prediction_pipeline import (
    build_frozen_prediction_pipeline,
)
from ditto_application.processes.experiments.baseline_registry import (
    BaselinePlanKind,
    BaselineRegistry,
    default_baseline_registry,
)
from ditto_application.processes.experiments.execution_bundle import (
    BaselineExecutorBinding,
)
from ditto_application.processes.ingestion.frozen_history import (
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)
from ditto_application.processes.ingestion.ordinary_market import (
    HistoricalRuleInputs,
    attach_ordinary_rule_descriptions,
    build_ordinary_rules,
)
from ditto_application.published_history import (
    BacktestPublicationCoverage,
    BacktestPublicationRequest,
    BacktestWindowSuggestion,
    PublishedHistoryScope,
    open_trading_schedule,
)
from ditto_application.strategy_spec_legacy_deserialization import (
    ordinary_rebalance_frequency,
)

__all__ = [
    "BacktestRuntimeBuilder",
    "PublishedBacktestRuntime",
    "StrategyServiceFactory",
    "build_frozen_baseline_pipeline",
    "build_frozen_prediction_pipeline",
]


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_BACKTEST_CALENDAR_BUFFER = timedelta(days=31)
_PARTICIPATION_BATCH_CELLS = 400_000
_PARTICIPATION_EVIDENCE_COLUMNS = (
    "instrument_id",
    "symbol",
    "trade_date",
    "status",
    "warmup_available",
    "warmup_required",
)


@dataclass(frozen=True)
class _ParticipationWindow:
    trading_days: list[str]
    lookback: int
    start: str
    rule_start: str
    etf_reference: pl.DataFrame | None
    halts: pl.DataFrame | None
    gaps: pl.DataFrame | None


def _attach_participation_notes(
    participation: pl.DataFrame,
    roster: list[dict[str, object]],
    execution_facts: pl.DataFrame,
    *,
    asset_class: str,
) -> pl.DataFrame:
    """
    Explain participation days from the frozen exit fact per asset class.

    Stocks append their ST/suspension market notes plus the exit note; the ETF
    channel has no ST/suspension columns, so delisted days get only the
    termination sentence from the same authoritative exit-note builder (#764).
    """
    exit_notes = exit_held_valuation_notes(participation, roster, execution_facts)
    if asset_class == "etf":
        if exit_notes.is_empty():
            return participation
        return (
            participation.join(
                exit_notes,
                on=["instrument_id", "trade_date"],
                how="left",
                validate="1:1",
            )
            .with_columns(
                pl.concat_str(
                    "execution_rule",
                    pl.col("_exit_note").fill_null(""),
                ).alias("execution_rule")
            )
            .drop("_exit_note")
            .sort("trade_date", "instrument_id")
        )
    if asset_class != "stock":
        return participation
    notes = execution_facts.select(
        "instrument_id",
        pl.col("trade_date").cast(pl.String),
        pl.concat_str(
            pl.when(pl.col("is_st"))
            .then(pl.lit(" · ST 风险警示"))
            .otherwise(pl.lit("")),
            pl.when(pl.col("is_valuation_only"))
            .then(
                pl.concat_str(
                    pl.lit(" · 停牌估值 "),
                    pl.col("close"),
                    pl.lit(" 元; 报价日期 "),
                    pl.col("valuation_date").cast(pl.String),
                )
            )
            .otherwise(pl.lit("")),
        ).alias("_market_note"),
    )
    return (
        participation.join(
            notes,
            on=["instrument_id", "trade_date"],
            how="left",
            validate="1:1",
        )
        .join(
            exit_notes,
            on=["instrument_id", "trade_date"],
            how="left",
            validate="1:1",
        )
        .with_columns(
            pl.concat_str(
                "execution_rule",
                pl.col("_market_note").fill_null(""),
                pl.col("_exit_note").fill_null(""),
            ).alias("execution_rule")
        )
        .drop("_market_note", "_exit_note")
        .sort("trade_date", "instrument_id")
    )


def build_frozen_baseline_pipeline(
    binding: BaselineExecutorBinding,
    *,
    registry: BaselineRegistry | None = None,
    evidence_sink: SelectionEvidenceSink | None = None,
) -> StrategyPipeline:
    """Build the one registered synthetic baseline without moving lookup."""
    if type(binding) is not BaselineExecutorBinding:
        raise AppBuilderError(
            "frozen baseline execution binding is unsupported or drifted",
            details={
                "code": "REPRODUCIBILITY_FAILED",
                "reason": "baseline_execution_binding_drift",
            },
        )
    resolved_registry = registry or default_baseline_registry()
    if type(resolved_registry) is not BaselineRegistry:
        raise AppBuilderError(
            "frozen baseline execution binding is unsupported or drifted",
            details={
                "code": "REPRODUCIBILITY_FAILED",
                "reason": "baseline_execution_binding_drift",
            },
        )
    matches = tuple(
        descriptor
        for descriptor in resolved_registry.descriptors
        if descriptor.ref.identity == binding.baseline_ref
    )
    descriptor = matches[0] if len(matches) == 1 else None
    if (
        descriptor is None
        or binding.baseline_ref != "stock_universe_equal_weight.v1"
        or binding.kind is not BaselinePlanKind.STOCK_UNIVERSE_EQUAL_WEIGHT
        or binding.implementation_key
        != "research.baseline.stock_universe_equal_weight.v1"
        or binding.executor_contract_version != 1
        or binding.factor_versions != ()
        or resolved_registry.manifest_hash != binding.registry_manifest_hash
        or descriptor.ref.identity != binding.baseline_ref
        or descriptor.kind is not binding.kind
        or descriptor.implementation_key != binding.implementation_key
        or descriptor.executor_contract_version != binding.executor_contract_version
        or descriptor.canonical_hash != binding.descriptor_hash
        or descriptor.requires_exact_strategy
    ):
        raise AppBuilderError(
            "frozen baseline execution binding is unsupported or drifted",
            details={
                "code": "REPRODUCIBILITY_FAILED",
                "reason": "baseline_execution_binding_drift",
            },
        )
    return StrategyPipeline((), evidence_sink=evidence_sink)


def _compute_max_lookback(
    compiled: CompiledExpressions | None,
) -> int:
    """计算因子表达式所需最大 lookback 天数."""
    if compiled is None or not compiled.expressions:
        return REGIME_DEFAULT_LOOKBACK
    return max(1, factor_history_days(compiled.expressions))


def _data_window_start(computed: str) -> str:
    """票 local-043: lookback 回推不得早于数据基线(2013 纯 lookback)。"""
    return max(computed, BACKTEST_DATA_BASELINE)


def _required_financial_tables(runtime: PublishedStrategyRuntime) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            (
                *financial_dependencies(runtime.compiled_expressions),
                *(
                    name
                    for name in runtime.spec.required_datasets
                    if name in {"balance_sheet", "income_statement"}
                ),
            )
        )
    )


def _ordinary_paid_rights_policy(runtime: PublishedStrategyRuntime) -> PaidRightsPolicy:
    policy = runtime.spec.params.get("rights_issue_policy")
    if policy is None:
        return PaidRightsPolicy.DECLINE
    if not isinstance(policy, str):
        raise AppBuilderError("rights_issue_policy requires subscribe or decline")
    try:
        return PaidRightsPolicy(policy)
    except ValueError as exc:
        raise AppBuilderError(
            "rights_issue_policy requires subscribe or decline"
        ) from exc


def _historical_freeze_request(
    runtime: PublishedStrategyRuntime,
    *,
    start: str,
    end: str,
    ticker_ids: dict[str, InstrumentId],
    benchmark: dict[str, InstrumentId] | None,
    calendar_end: str | None = None,
) -> HistoryFreezeRequest:
    return HistoryFreezeRequest(
        ticker_ids=ticker_ids,
        asset_class=runtime.spec.asset_class,
        start=start,
        end=end,
        benchmark=benchmark,
        calendar_end=calendar_end,
        financial_datasets=_required_financial_tables(runtime),
        include_classification=requires_classification(runtime),
        ordinary_replay=True,
    )


def _load_account_state(
    config: BacktestCatalogRequestConfig,
) -> BacktestAccountStateSnapshot | None:
    """Load verified account-state resume evidence from config."""
    if not config.resume_account_state_json:
        return None
    try:
        snapshot = BacktestAccountStateSnapshot.from_json(
            config.resume_account_state_json,
        )
    except ValueError as exc:
        msg = "Invalid resume_account_state_json"
        raise AppBuilderError(msg) from exc
    _assert_resume_hash(
        label="resume_account_state_hash",
        expected=config.resume_account_state_hash,
        actual=snapshot.state_hash,
    )
    return snapshot


def _load_settlement_state(
    config: BacktestCatalogRequestConfig,
) -> BacktestSettlementStateSnapshot | None:
    """Load verified settlement-state resume evidence from config."""
    if not config.resume_settlement_state_json:
        return None
    try:
        snapshot = BacktestSettlementStateSnapshot.from_json(
            config.resume_settlement_state_json,
        )
    except ValueError as exc:
        msg = "Invalid resume_settlement_state_json"
        raise AppBuilderError(msg) from exc
    _assert_resume_hash(
        label="resume_settlement_state_hash",
        expected=config.resume_settlement_state_hash,
        actual=snapshot.state_hash,
    )
    return snapshot


def _load_runtime_state(
    config: BacktestCatalogRequestConfig,
) -> BacktestRuntimeStateSnapshot | None:
    """Load verified runtime-state resume evidence from config."""
    if not config.resume_runtime_state_json:
        return None
    try:
        snapshot = BacktestRuntimeStateSnapshot.from_json(
            config.resume_runtime_state_json,
        )
    except ValueError as exc:
        msg = "Invalid resume_runtime_state_json"
        raise AppBuilderError(msg) from exc
    _assert_resume_hash(
        label="resume_runtime_state_hash",
        expected=config.resume_runtime_state_hash,
        actual=snapshot.state_hash,
    )
    return snapshot


def _assert_resume_hash(*, label: str, expected: str, actual: str) -> None:
    """Validate optional checkpoint hash evidence when provided."""
    if expected and expected != actual:
        msg = f"{label} mismatch: expected {expected}, got {actual}"
        raise AppBuilderError(msg)


def _build_fill_model(config: BacktestCatalogRequestConfig) -> AShareFillModel:
    """Build the configured A-share fill model for backtests."""
    participation_rate = (
        0.0 if config.fill_mode == "all_or_nothing" else config.participation_rate
    )
    return AShareFillModel(participation_rate=participation_rate)


def _build_account(
    *,
    initial_cash: float,
    account_state: BacktestAccountStateSnapshot | None,
    dividends: tuple[Distribution, ...] = (),
    conversions: tuple[ShareConversion, ...] = (),
    floor_fractional_shares: bool = False,
) -> Account:
    """Build a mutable Account from initial cash or checkpoint state."""
    if account_state is None:
        return Account(
            floor_fractional_shares=floor_fractional_shares,
            dividends=dividends,
            conversions=conversions,
            cash=CashBook(
                available=initial_cash,
                settled=initial_cash,
                frozen=0.0,
            ),
        )
    return Account(
        # Checkpoints store the PIT-filtered view book; declarations announced
        # after the checkpoint day must be re-merged or resume silently loses
        # them (identity conflicts still rejected loudly).
        floor_fractional_shares=floor_fractional_shares,
        dividend_state=account_state.dividends.merge_declarations(
            dividends, conversions=conversions
        ),
        positions={
            position.instrument_id: Position(
                instrument_id=position.instrument_id,
                quantity=position.quantity,
                available_quantity=position.available_quantity,
                average_cost=position.average_cost,
                market_value=position.market_value,
                unrealized_pnl=position.unrealized_pnl,
                realized_pnl=position.realized_pnl,
                total_fees=position.total_fees,
            )
            for position in account_state.positions
        },
        cash=CashBook(
            available=account_state.cash_available,
            settled=account_state.cash_settled,
            frozen=account_state.cash_frozen,
        ),
    )


def _build_order_ticket(snapshot: BacktestPendingOrderSnapshot) -> OrderTicket:
    """Build an execution ticket from checkpoint pending-order state."""
    return OrderTicket(
        order=Order(
            client_id=ClientOrderId(snapshot.client_order_id),
            instrument_id=snapshot.instrument_id,
            order_type=OrderType(snapshot.order_type),
            direction=OrderSide(snapshot.direction),
            quantity=snapshot.quantity,
            price=snapshot.price,
            stop_price=snapshot.stop_price,
            trade_date=snapshot.trade_date,
        ),
        status=OrderStatus(snapshot.status),
        filled_quantity=snapshot.filled_quantity,
        filled_price=snapshot.filled_price,
        average_fill_price=snapshot.average_fill_price,
    )


def _build_order_book(
    runtime_state: BacktestRuntimeStateSnapshot | None,
) -> OrderBook:
    """Build an OrderBook and restore pending tickets when provided."""
    order_book = OrderBook(journal=InMemoryOrderEventJournal())
    if runtime_state is None:
        return order_book
    for pending_order in runtime_state.pending_orders:
        order_book.restore_ticket(_build_order_ticket(pending_order))
    return order_book


# ===========================================================================
# PublishedBacktestRuntime
# ===========================================================================


@dataclass(frozen=True)
class PublishedBacktestRuntime:
    """从 published strategy 派生出的完整回测运行时。"""

    record: StrategySpecRecord
    spec: StrategySpec
    pipeline: StrategyPipeline
    planner: SimpleExecutionPlanner
    brokerage: BacktestBrokerage
    pre_trade_check: CompositePreTradeCheck
    data_feed: DataFeed
    display_map: dict[InstrumentId, str]
    fee_model: FeeModel
    config: BacktestServiceConfig
    compiled_expressions: CompiledExpressions | None = None
    rule_provider: InstrumentRuleProvider | None = None
    slippage_model: SlippageModel | None = None
    frozen_inputs_release: Callable[[], None] | None = None
    validate_inputs: Callable[[], None] | None = None
    delisting_valuation: Callable[[AccountView, str], DelistingValuation] | None = None


def _resolve_backtest_catalog_request(
    config: BacktestCatalogRequestConfig,
    *,
    strategy_version: str,
    benchmark_id: InstrumentId | None,
    base_spec_hash: str,
    spec_hash: str,
    parameter_hash: str,
    effective_parameters: tuple[EffectiveParameter, ...],
) -> BacktestServiceConfig:
    """Resolve a catalog launch request without dropping any request field."""
    return BacktestServiceConfig(
        strategy_id=config.strategy_id,
        strategy_version=strategy_version,
        run_id=config.run_id,
        parent_run_id=config.parent_run_id,
        historical_reconstruction=config.historical_reconstruction,
        start_date=config.start_date,
        end_date=config.end_date,
        initial_cash=config.initial_cash,
        benchmark_id=benchmark_id,
        parameter_overrides=(),
        candidate_parameters=config.candidate_parameters,
        research_snapshot_id=config.research_snapshot_id,
        research_snapshot_manifest_hash=config.research_snapshot_manifest_hash,
        context_input_refs=config.context_input_refs,
        rebalance_freq=config.rebalance_freq,
        expected_rebalance_freq=config.expected_rebalance_freq,
        engine_version=config.engine_version,
        random_seed=config.random_seed,
        execution_delay=config.execution_delay,
        knowledge_lag_days=config.knowledge_lag_days,
        code_version=config.code_version,
        data_catalog_identities=config.data_catalog_identities,
        factor_report_refs=config.factor_report_refs,
        recommendation_status=config.recommendation_status,
        participation_rate=config.participation_rate,
        fill_mode=config.fill_mode,
        resume_from_run_id=config.resume_from_run_id,
        resume_checkpoint_trade_date=config.resume_checkpoint_trade_date,
        resume_checkpoint_completed_days=config.resume_checkpoint_completed_days,
        resume_checkpoint_total_days=config.resume_checkpoint_total_days,
        resume_checkpoint_nav=config.resume_checkpoint_nav,
        resume_checkpoint_order_count=config.resume_checkpoint_order_count,
        resume_checkpoint_fill_count=config.resume_checkpoint_fill_count,
        resume_account_state_json=config.resume_account_state_json,
        resume_account_state_hash=config.resume_account_state_hash,
        resume_settlement_state_json=config.resume_settlement_state_json,
        resume_settlement_state_hash=config.resume_settlement_state_hash,
        resume_runtime_state_json=config.resume_runtime_state_json,
        resume_runtime_state_hash=config.resume_runtime_state_hash,
        base_spec_hash=base_spec_hash,
        spec_hash=spec_hash,
        parameter_hash=parameter_hash,
        effective_parameters=effective_parameters,
    )


# ===========================================================================
# BacktestRuntimeBuilder
# ===========================================================================


def _validate_resume_pool(
    universe_ids: list[int],
    account: BacktestAccountStateSnapshot | None,
    runtime: BacktestRuntimeStateSnapshot | None,
) -> None:
    """A frozen pool cannot silently discard held, pending or delayed instruments."""
    carried: set[InstrumentId] = (
        {p.instrument_id for p in account.positions if p.quantity} if account else set()
    )
    if runtime is not None:
        carried.update(order.instrument_id for order in runtime.pending_orders)
        carried.update(
            p.instrument_id
            for signal in runtime.delayed_signals
            for p in signal.positions
        )
    missing = carried.difference(universe_ids)
    if missing:
        raise AppBuilderError(
            f"unresolved exit valuation for resumed instruments: {sorted(missing)}"
        )


def _settlement_calendar(
    provider: DataProvider, config: BacktestCatalogRequestConfig
) -> tuple[str, ...]:
    """Require a real next session, including for last-day T+1 purchases."""
    end = (date.fromisoformat(config.end_date) + _BACKTEST_CALENDAR_BUFFER).isoformat()
    days = tuple(
        sorted(
            str(day)
            for day in provider.get_schedule(config.start_date, end)[
                "trade_date"
            ].to_list()
        )
    )
    if not days or days[-1] <= config.end_date:
        raise AppBuilderError("missing next trading session for T+1 settlement")
    return days


def _verified_replay_publication(
    layout: ArtifactFileLayout,
    retained: StrategyArtifactRecord,
    config: BacktestCatalogRequestConfig,
    runtime: PublishedStrategyRuntime,
    requested_versions: list[str],
) -> str:
    version = retained.metadata.get("data_version_id")
    expected = {
        "input_status": "ready",
        "purpose": "historical_reconstruction"
        if config.historical_reconstruction
        else "ordinary_backtest",
        "strategy_version": runtime.record.version,
        "code_version": config.code_version,
        "spec_hash": runtime.spec_hash,
        "parameter_hash": runtime.parameter_hash,
        "rebalance_freq": config.rebalance_freq,
        "start_date": config.start_date,
        "end_date": config.end_date,
    }
    original = layout.resolve(retained)
    if (
        retained.run_id != config.run_id
        or retained.strategy_id != config.strategy_id
        or retained.artifact_type is not ArtifactKind.HISTORICAL_INPUTS
        or not isinstance(version, str)
        or (requested_versions and requested_versions != [version])
        or any(retained.metadata.get(key) != value for key, value in expected.items())
        or original is None
        or not verify_historical_inputs_files(original)
    ):
        raise AppBuilderError(
            "Backtest takeover requires the verified original frozen inputs"
        )
    return version


def _frozen_engine_version(original: StrategyArtifactRecord) -> str:
    """
    Return the engine version a run was frozen with.

    Runs frozen before the version was recorded in this metadata all ran the
    only engine version of that time, 0.1.0.
    """
    return str(original.metadata.get("engine_version") or "0.1.0")


class BacktestRuntimeBuilder:
    """为 published strategy 组装最小可运行回测依赖。"""

    def __init__(
        self,
        *,
        strategy_runtime_builder: StrategyRuntimeBuilder,
        metadata_service: MetadataService,
        canonical_data: CanonicalDataService | None = None,
        artifact_service: StrategyArtifactService | None = None,
        evidence_layout: ArtifactFileLayout | None = None,
    ) -> None:
        self._strategy_runtime_builder = strategy_runtime_builder
        self._metadata_service = metadata_service
        self._canonical_data = canonical_data
        self._artifact_service = artifact_service
        self._evidence_layout = evidence_layout

    def qualify_publication(
        self, request: BacktestPublicationRequest, *, include_alternatives: bool = False
    ) -> BacktestPublicationCoverage:
        """Check the exact publication without creating a run."""
        runtime = self._strategy_runtime_builder.build_published_runtime(
            request.strategy_id,
            request.strategy_version,
            candidate_parameters=request.candidate_parameters,
        )
        try:
            bound = self._bind_history(
                runtime, request.data_version_id, request.historical_reconstruction
            )
        except AppBuilderError as exc:
            if not include_alternatives or request.data_version_id is not None:
                raise
            alternatives = self._qualified_alternatives(runtime, request, exclude=None)
            if not alternatives:
                raise
            return replace(alternatives[0], reason=str(exc), alternatives=alternatives)

        if request.confirmed_window is not None:
            first, last = request.confirmed_window
            discarded = self._discarded_open_sessions(bound, request, first, last)
            if not discarded:
                raise AppBuilderError("确认区间须以可证开市日为边界且确实舍弃开市日。")
            selected = self._assess_publication(
                bound,
                runtime,
                replace(
                    request,
                    start_date=first,
                    end_date=last,
                    confirmed_window=None,
                ),
            )
            return replace(selected, discarded_sessions=discarded)
        selected = self._assess_publication(bound, runtime, request)
        if include_alternatives and not selected.eligible:
            return replace(
                selected,
                suggested_window=self._suggest_shorter_window(
                    bound, runtime, request, selected
                ),
                alternatives=self._qualified_alternatives(
                    runtime, request, exclude=bound.version_id
                ),
            )
        return selected

    def _discarded_open_sessions(
        self,
        bound: BoundPublication,
        request: BacktestPublicationRequest,
        first: date,
        last: date,
    ) -> tuple[str, ...]:
        start, end = request.start_date, request.end_date
        if start is None or end is None:
            return ()
        frame = self._canonical_service().read(
            bound,
            "calendar",
            CanonicalRead(start=start, end=end, columns=("trade_date", "is_open")),
        )
        days: list[str] = open_trading_schedule(
            frame, start.isoformat(), end.isoformat()
        )["trade_date"].to_list()
        start_key, end_key = first.isoformat(), last.isoformat()
        if start_key not in days or end_key not in days:
            return ()
        return tuple(day for day in days if day < start_key or day > end_key)

    def _suggest_shorter_window(
        self,
        bound: BoundPublication,
        runtime: PublishedStrategyRuntime,
        request: BacktestPublicationRequest,
        coverage: BacktestPublicationCoverage,
    ) -> BacktestWindowSuggestion | None:
        start, end = request.start_date, request.end_date
        if (
            request.preview
            or start is None
            or end is None
            or coverage.start_date is None
            or coverage.missing_datasets
        ):
            return None
        first, last = max(start, coverage.start_date), min(end, coverage.end_date)
        if first > last or (first, last) == (start, end):
            return None
        candidate = self._assess_publication(
            bound, runtime, replace(request, start_date=first, end_date=last)
        )
        first, last = candidate.effective_start_date, candidate.effective_end_date
        if not candidate.eligible or first is None or last is None:
            return None
        try:
            discarded = self._discarded_open_sessions(bound, request, first, last)
        except (AppBuilderError, ValueError):
            return None
        return BacktestWindowSuggestion(first, last, discarded) if discarded else None

    def _qualified_alternatives(
        self,
        runtime: PublishedStrategyRuntime,
        request: BacktestPublicationRequest,
        *,
        exclude: str | None,
    ) -> tuple[BacktestPublicationCoverage, ...]:
        alternatives: list[BacktestPublicationCoverage] = []
        required_financial = _required_financial_tables(runtime)
        try:
            candidates = self._canonical_service().iter_usable_publications(
                runtime.spec.universe,
                historical_valuation=request.historical_reconstruction,
                exclude=exclude,
            )
            for bound in candidates:
                if any(
                    name not in bound.manifest.datasets for name in required_financial
                ):
                    continue
                try:
                    coverage = self._assess_publication(bound, runtime, request)
                except (AppBuilderError, ValueError):
                    continue
                if coverage.eligible:
                    alternatives.append(coverage)
        except ValueError:
            return ()
        return tuple(alternatives)

    def _canonical_service(self) -> CanonicalDataService:
        if self._canonical_data is None:
            raise AppBuilderError("backtest requires a canonical publication service")
        return self._canonical_data

    def _bind_history(
        self,
        runtime: PublishedStrategyRuntime,
        data_version_id: str | None,
        historical_reconstruction: bool,
    ) -> BoundPublication:
        try:
            canonical = self._canonical_service()
            universe = runtime.spec.universe
            if data_version_id is None:
                return canonical.bind_workstation(scope_key=universe)
            return canonical.bind(
                data_version_id,
                scope_key=universe,
                historical_valuation=historical_reconstruction,
            )
        except ValueError as exc:
            raise AppBuilderError(
                f"范围 {runtime.spec.universe} 的规范数据不可用: {exc}。"
                + "请选择可用版本或先准备该范围的数据。"
            ) from exc

    def _assess_publication(
        self,
        bound: BoundPublication,
        runtime: PublishedStrategyRuntime,
        request: BacktestPublicationRequest,
    ) -> BacktestPublicationCoverage:
        history = FrozenHistoryProvider.from_publication(
            self._canonical_service(), bound
        )
        scope = history.published_scope
        frequency = ordinary_rebalance_frequency(
            runtime.record, runtime.spec, runtime.effective_parameters
        )
        coverage = BacktestPublicationCoverage(
            data_version_id=bound.version_id,
            rebalance_freq=frequency,
            scope_key=bound.manifest.inputs.scope_key,
            start_date=None,
            end_date=scope.end,
            limitations=bound.manifest.inputs.limitations,
            preview_only=request.preview and runtime.spec.asset_class == "stock",
        )
        sample = _historical_freeze_request(
            runtime,
            start=scope.start.isoformat(),
            end=(request.end_date or scope.end).isoformat(),
            ticker_ids={},
            benchmark=(
                {
                    runtime.spec.benchmark: InstrumentId(
                        scope.benchmark_ids[runtime.spec.benchmark]
                    )
                }
                if runtime.spec.benchmark in scope.benchmark_ids
                else None
            ),
        )
        # Report all absent tables, even when the selected date also needs correction.
        missing = history.missing_published_datasets(sample)
        if missing:
            coverage = replace(
                coverage,
                missing_datasets=missing,
                reason="规范数据缺少必需数据表: " + ", ".join(missing),
            )
        try:
            if "calendar" not in missing:
                warmup = max(_compute_max_lookback(runtime.compiled_expressions), 5)
                first, end = self._effective_history_dates(
                    bound,
                    scope,
                    warmup=warmup,
                    lag=DEFAULT_KNOWLEDGE_LAG_DAYS,
                    requested_end=request.end_date,
                )
                coverage = replace(
                    coverage, start_date=first, end_date=end, warmup_sessions=warmup
                )
            if missing:
                return coverage
            assert_strategy_runtime_data_allowed(
                runtime.spec,
                allow_experimental_data=request.allow_experimental_data,
                context="catalog-backed backtest",
            )
            if scope.source != "tushare":
                raise AppBuilderError(
                    "requested source differs from canonical publication"
                )
            if coverage.start_date is None:
                raise AppBuilderError("发布没有同时满足预热和执行证据的交易日。")
            start, end = history.published_trading_window(
                (request.start_date or coverage.start_date).isoformat(),
                (request.end_date or coverage.start_date).isoformat(),
            )
            if request.start_date is not None:
                coverage = replace(
                    coverage,
                    effective_start_date=date.fromisoformat(start),
                    effective_end_date=date.fromisoformat(end),
                )
            self._resolve_historical_members(history, start=start, end=end)
            benchmark_id, benchmark_ticker = history.resolve_benchmark(
                runtime.spec.benchmark, None
            )
            config = BacktestCatalogRequestConfig(
                strategy_id=runtime.record.strategy_id,
                rebalance_freq=frequency,
                start_date=start,
                end_date=end,
                historical_reconstruction=request.historical_reconstruction,
            )
            history_request = self._prepare_history_request(
                config=config,
                history_start=start,
                runtime=runtime,
                ticker_ids={
                    str(row["source_ticker"]): InstrumentId(
                        int(str(row["instrument_id"]))
                    )
                    for row in history.roster
                },
                benchmark_id=benchmark_id,
                benchmark_ticker=benchmark_ticker,
                history=history,
            )
            coverage = replace(
                coverage,
                decision_dates=history.decision_dates,
                planned_trading_days=len(history.planned_sessions or ()),
            )
            _settlement_calendar(history, config)
            requested = history.validate_published_request(
                history_request, verify_financial_coverage=not coverage.preview_only
            )
            if not coverage.preview_only:
                history.verify_published_readability(
                    history_request,
                    requested,
                    stock_lookback=(
                        _compute_max_lookback(runtime.compiled_expressions)
                        if runtime.compiled_expressions is not None
                        else 0
                    ),
                    knowledge_lag_days=config.knowledge_lag_days,
                )
        except (AppError, ValueError, OSError, pl.exceptions.PolarsError) as exc:
            return replace(
                coverage,
                financial_coverage=tuple(history.financial_coverage),
                reason=coverage.reason
                or str(exc) + " 请调整日期或选择具备所需证据的发布。",
            )
        finally:
            history.release()
        return replace(coverage, financial_coverage=tuple(history.financial_coverage))

    def _effective_history_dates(
        self,
        bound: BoundPublication,
        scope: PublishedHistoryScope,
        *,
        warmup: int,
        lag: int,
        requested_end: date | None,
    ) -> tuple[date | None, date]:
        calendar = self._canonical_service().read(
            bound, "calendar", CanonicalRead(columns=("trade_date", "is_open"))
        )
        calendar_start = date.fromisoformat(str(calendar["trade_date"].min()))
        calendar_end = date.fromisoformat(str(calendar["trade_date"].max()))
        through = min(scope.end, calendar_end - _BACKTEST_CALENDAR_BUFFER)
        if through < max(scope.start, scope.execution_start, calendar_start):
            return None, through
        # Later calendar gaps cannot affect a dated window's warmup or T+1.
        required_through = min(through, requested_end or through)
        check_end = max(calendar_start, required_through + _BACKTEST_CALENDAR_BUFFER)
        days = [
            date.fromisoformat(day)
            for day in open_trading_schedule(
                calendar, calendar_start.isoformat(), check_end.isoformat()
            )["trade_date"].to_list()
        ]
        for day in days:
            if day < max(scope.execution_start, scope.start):
                continue
            if day > through:
                break
            end_of_warmup = bisect_left(days, day - timedelta(days=lag))
            if (
                end_of_warmup >= warmup
                and date.fromisoformat(
                    _data_window_start(days[end_of_warmup - warmup].isoformat())
                )
                >= scope.start
            ):
                return day, through
        return None, through

    def build_published_runtime(
        self,
        *,
        config: BacktestCatalogRequestConfig,
        version: int | None = None,
        source: str = "tushare",
        fee_model: FeeModel | None = None,
        slippage_model: SlippageModel | None = None,
        allow_experimental_data: bool = False,
        replay_frozen_inputs: bool = False,
    ) -> PublishedBacktestRuntime:
        """Persist the exact frozen-input preflight even when execution is blocked."""
        if config.research_snapshot_id is not None:
            raise AppBuilderError(
                "ordinary catalog rules cannot certify a strict research snapshot"
            )
        strategy_runtime = self._strategy_runtime_builder.build_published_runtime(
            config.strategy_id,
            version,
            candidate_parameters=config.candidate_parameters,
        )
        frequency = ordinary_rebalance_frequency(
            strategy_runtime.record,
            strategy_runtime.spec,
            strategy_runtime.effective_parameters,
        )
        if config.expected_rebalance_freq not in (None, frequency):
            raise AppBuilderError(
                "effective rebalance frequency differs from submission"
            )
        config = replace(
            config, run_id=resolve_run_id(config.run_id), rebalance_freq=frequency
        )
        if (
            not config.run_id
            or self._artifact_service is None
            or self._canonical_data is None
            or self._evidence_layout is None
        ):
            raise AppBuilderError(
                "backtest requires durable " + "run/publication/evidence services"
            )
        evidence_layout = self._evidence_layout
        if config.resume_from_run_id:
            # 续跑沿用父运行的引擎版本，前后两段按同一口径定量。
            config = replace(
                config,
                engine_version=self._resumed_engine_version(config.resume_from_run_id),
            )
        prior = self._artifact_service.get_artifact(
            f"{config.run_id}:historical_inputs"
        )
        if prior is not None and not replay_frozen_inputs:
            raise AppBuilderError(
                "historical inputs already frozen; "
                + "create a new run to refresh evidence"
            )
        # 接管重跑沿用本运行冻结时的引擎版本。
        config = replace(
            config,
            engine_version=(
                _frozen_engine_version(prior)
                if prior is not None
                else config.engine_version
            ),
        )
        try:
            version_id = self._requested_publication(
                config, strategy_runtime, prior, evidence_layout, replay_frozen_inputs
            )
            bound = self._bind_history(
                strategy_runtime, version_id, config.historical_reconstruction
            )
            historical = FrozenHistoryProvider.from_publication(
                self._canonical_data, bound
            )
        except ValueError as exc:
            raise AppBuilderError(str(exc)) from exc
        if source != historical.source:
            raise AppBuilderError("requested source differs from canonical publication")
        config = replace(
            config,
            data_catalog_identities=tuple(
                dict.fromkeys(
                    (
                        *config.data_catalog_identities,
                        f"canonical:{historical.data_version_id}",
                    )
                )
            ),
        )
        restricted = bound.manifest.inputs.scope_key.startswith(
            RESTRICTED_VALUATION_PREFIX
        )
        # Standalone reports carry the same qualified input limitations as the run.
        historical.sample_pool["description"] = " ".join(
            (
                str(historical.sample_pool.get("description") or ""),
                *bound.manifest.inputs.limitations,
            )
        ).strip()
        evidence: dict[str, object] = {
            "purpose": "historical_reconstruction"
            if config.historical_reconstruction
            else "ordinary_backtest",
            "restricted_suspension_valuation": restricted,
            "input_status": "blocked",
            "strategy_version": strategy_runtime.record.version,
            "code_version": config.code_version,
            "spec_hash": strategy_runtime.spec_hash,
            "parameter_hash": strategy_runtime.parameter_hash,
            "rebalance_freq": frequency,
            **(
                {"scope_exclusions": historical.sample_pool["scope_exclusions"]}
                if historical.sample_pool.get("scope_exclusions")
                else {}
            ),
            "frozen_at": historical.frozen_at.isoformat(),
            "data_version_id": historical.data_version_id,
            "engine_version": config.engine_version,
            "start_date": config.start_date,
            "end_date": config.end_date,
            "members": [],
            "sources": historical.sources,
            "historical_availability": "not_certified",
            "limitations": [
                "近期留存事实按原始业务/公告日期重建;真实入库时间保持不变。",
                "按冻结成员区间和上市日期逐日参与;未认证本地历史持有、原始版本完整性或严格快照重放。",
                "规则、公司行动和历史身份缺证仍阻止执行;补证后创建新运行。",
                *bound.manifest.inputs.limitations,
            ],
        }
        try:
            start, end = historical.published_trading_window(
                config.start_date, config.end_date
            )
            evidence.update(effective_start_date=start, effective_end_date=end)
            runtime = self._build_published_runtime(
                config=replace(config, start_date=start, end_date=end),
                runtime=strategy_runtime,
                source=source,
                fee_model=fee_model,
                slippage_model=slippage_model,
                allow_experimental_data=allow_experimental_data,
                historical_provider=historical,
            )
            evidence["factor_precision_differences_in_requested_window"] = (
                historical.precision_window_counts
            )
            evidence["input_status"] = "ready"
            return replace(
                runtime,
                config=replace(
                    runtime.config,
                    requested_start_date=config.start_date
                    if start != config.start_date
                    else None,
                    requested_end_date=config.end_date
                    if end != config.end_date
                    else None,
                ),
            )
        except (AppError, ValueError, OSError, pl.exceptions.PolarsError) as exc:
            evidence["reason"] = str(exc)
            # 构建失败的 provider 不再进入执行；立即回收 scratch 物化。
            historical.release()
            raise
        finally:
            if prior is None:
                plan = historical.planned_sessions
                evidence.update(
                    decision_dates=list(historical.decision_dates),
                    planned_sessions=list(plan) if plan is not None else None,
                    planned_trading_days=len(plan) if plan is not None else None,
                    warmup_sessions=historical.warmup_sessions,
                    warmup_start_date=historical.warmup_start_date,
                    financial_coverage=historical.financial_coverage,
                    rebalance_calendar_start=historical.rebalance_calendar_start,
                    members=list(historical.members),
                    instrument_ids=list(historical.instrument_ids),
                )
                evidence_directory = evidence_layout.artifact_dir(
                    config.run_id, "historical_inputs"
                )
                evidence["evidence_files"] = save_historical_inputs_files(
                    evidence_directory,
                    roster=historical.roster,
                    membership_intervals=historical.membership_intervals,
                    participation=historical.participation,
                )
                self._artifact_service.save_artifact(
                    StrategyArtifactRecord(
                        artifact_id=f"{config.run_id}:historical_inputs",
                        strategy_id=config.strategy_id,
                        run_id=config.run_id,
                        artifact_type=ArtifactKind.HISTORICAL_INPUTS,
                        file_path=str(
                            evidence_directory.relative_to(evidence_layout.root)
                        ),
                        metadata=evidence,
                        created_at=historical.frozen_at.isoformat(),
                    )
                )

    def _requested_publication(
        self,
        config: BacktestCatalogRequestConfig,
        runtime: PublishedStrategyRuntime,
        prior: StrategyArtifactRecord | None,
        layout: ArtifactFileLayout,
        replay_frozen_inputs: bool,
    ) -> str | None:
        versions = [
            identity.removeprefix("canonical:")
            for identity in config.data_catalog_identities
            if identity.startswith("canonical:")
        ]
        if len(versions) > 1:
            raise AppBuilderError("one canonical data version is required per run")
        if config.resume_from_run_id:
            versions = [self._resume_publication(config, runtime, versions)]
        if prior is not None:
            return _verified_replay_publication(
                layout, prior, config, runtime, versions
            )
        if replay_frozen_inputs and not versions:
            raise AppBuilderError(
                "Backtest takeover requires a fixed canonical version"
            )
        return versions[0] if versions else None

    def _resumed_engine_version(self, parent_run_id: str) -> str:
        """Return the engine version a resumed run shares with its parent."""
        service = self._artifact_service
        if service is None:
            raise AppBuilderError("resume requires durable artifact evidence")
        original = service.get_artifact(f"{parent_run_id}:historical_inputs")
        if original is None:
            raise AppBuilderError(
                "resume requires verified original inputs and checkpoint"
            )
        return _frozen_engine_version(original)

    def _resume_publication(
        self,
        config: BacktestCatalogRequestConfig,
        runtime: PublishedStrategyRuntime,
        requested_versions: list[str],
    ) -> str:
        if self._artifact_service is None:
            raise AppBuilderError("resume requires persistent historical inputs")
        original = self._artifact_service.get_artifact(
            f"{config.resume_from_run_id}:historical_inputs"
        )
        checkpoint = _load_runtime_state(config)
        if (
            original is None
            or original.strategy_id != config.strategy_id
            or checkpoint is None
            or checkpoint.rebalance_calendar_start is None
            or not config.resume_runtime_state_hash
            or not config.resume_account_state_hash
            or not config.resume_account_state_json
            or not config.resume_settlement_state_hash
            or not config.resume_settlement_state_json
        ):
            raise AppBuilderError(
                "resume requires verified original inputs and checkpoint"
            )
        expected = {
            "input_status": "ready",
            "strategy_version": runtime.record.version,
            "spec_hash": runtime.spec_hash,
            "parameter_hash": runtime.parameter_hash,
            "rebalance_freq": config.rebalance_freq,
            "end_date": config.end_date,
            "rebalance_calendar_start": checkpoint.rebalance_calendar_start,
        }
        if any(original.metadata.get(key) != value for key, value in expected.items()):
            raise AppBuilderError(
                "resume requires the original strategy and rebalance calendar"
            )
        version = original.metadata.get("data_version_id")
        if not isinstance(version, str) or (
            requested_versions and requested_versions != [version]
        ):
            raise AppBuilderError("resume requires the original canonical data version")
        return version

    def _build_published_runtime(
        self,
        *,
        config: BacktestCatalogRequestConfig,
        runtime: PublishedStrategyRuntime,
        source: str = "tushare",
        fee_model: FeeModel | None = None,
        slippage_model: SlippageModel | None = None,
        allow_experimental_data: bool = False,
        historical_provider: FrozenHistoryProvider,
    ) -> PublishedBacktestRuntime:
        """从 published strategy catalog 构造回测运行时。"""
        if config.research_snapshot_id is not None:
            raise AppBuilderError(
                "ordinary catalog rules cannot certify a strict research snapshot"
            )
        assert_strategy_runtime_data_allowed(
            runtime.spec,
            allow_experimental_data=allow_experimental_data,
            context="catalog-backed backtest",
        )
        resolved_fee_model = fee_model or AShareFeeModel()
        resolved_slippage = slippage_model or build_slippage_model(
            CostConfig(
                slippage_bps=runtime.spec.execution.cost_model.slippage_bps,
                impact_model=runtime.spec.execution.cost_model.impact_model,
            )
        )
        account_state = _load_account_state(config)
        settlement_state = _load_settlement_state(config)
        runtime_state = _load_runtime_state(config)
        # 解析 universe → tickers + id_map + display_map
        # The restored report contains every prior fill. Its fee schedules and
        # rebalance calendar must come from the same original publication.
        history_start = (
            runtime_state.rebalance_calendar_start
            if config.resume_from_run_id
            and runtime_state
            and runtime_state.rebalance_calendar_start
            else config.start_date
        )
        if history_start > config.start_date:
            raise AppBuilderError("checkpoint calendar starts after the resumed window")
        universe_ids = self._resolve_historical_members(
            historical_provider, start=history_start, end=config.end_date
        )
        _validate_resume_pool(universe_ids, account_state, runtime_state)
        identities = {
            int(str(row["instrument_id"])): row for row in historical_provider.roster
        }
        resolution = ResolutionResult(
            tickers=tuple(str(row["source_ticker"]) for row in identities.values()),
            id_map={
                str(row["source_ticker"]): InstrumentId(iid)
                for iid, row in identities.items()
            },
            display_map={
                InstrumentId(iid): f"{row['ticker']}.{row['exchange']}"
                for iid, row in identities.items()
            },
        )
        historical_provider.members = tuple(resolution.tickers)
        display_map = resolution.display_map
        benchmark_id, benchmark_ticker = historical_provider.resolve_benchmark(
            runtime.spec.benchmark, config.benchmark_id
        )
        resolved_config = _resolve_backtest_catalog_request(
            config,
            strategy_version=str(runtime.record.version),
            benchmark_id=benchmark_id,
            base_spec_hash=runtime.base_spec_hash,
            spec_hash=runtime.spec_hash,
            parameter_hash=runtime.parameter_hash,
            effective_parameters=runtime.effective_parameters,
        )

        pool = historical_provider.sample_pool
        pool_description = str(pool.get("description") or "")
        rules_observed_at = (
            STOCK_HISTORY_RULES_OBSERVED_AT
            if runtime.spec.asset_class == "stock"
            else RULES_OBSERVED_AT
        )
        pool_description += (
            " 本次回放按冻结成员区间逐日筛选。"
            + f"普通规则核对时间 {rules_observed_at};仅覆盖已核实名单,"
            + "未认证历史可得性。股票终止上市后持仓保留,"
            + "估值锚定退出前最后已证报价,不虚构清算或回款;"
            + "无报价停牌沿用停牌估值语义。"
            + "ETF 状态以实际正成交量核验,缺报价/零成交量拒绝;"
            + "ETF 终止上市后持仓保留,估值锚定终止前最后已证报价,"
            + "不虚构终止上市清算。"
            + "最低佣金 5 元为保守研究假设;拆并份或退市清算仍缺会计证据。"
            + (
                "股票分红、送转份额、可卖日期与税务假设见保存的分派账本;"
                + "配股和零碎股分配仍需独立会计证据。"
                if runtime.spec.asset_class == "stock"
                else "本路径不模拟现金分配。"
            )
        )
        data_feed, provider, rule_provider = self._build_data_feed(
            config=config,
            history_start=history_start,
            runtime=runtime,
            resolution=resolution,
            benchmark_id=benchmark_id,
            benchmark_ticker=benchmark_ticker,
            historical_provider=historical_provider,
        )
        if counts := historical_provider.precision_window_counts:
            pool_description += (
                f" 本次请求区间有 {counts['securities']} 只证券"
                + f"的 {counts['security_days']} 个证券日符合原生复权精度口径。"
                + f"其中 {counts['price_limit_conflicts']} 格涨跌停冲突,禁止成交。"
            )
        resolved_config = replace(
            resolved_config,
            sample_pool={
                **{key: pool.get(key) for key in ("universe_id", "name", "source_ref")},
                "description": pool_description,
            },
        )
        settlement_days = _settlement_calendar(provider, config)

        def rules_getter(iid: InstrumentId, trade_date: str) -> InstrumentRules:
            rules = rule_provider.get_rules(trade_date, [iid])
            if iid not in rules:
                raise AppBuilderError(f"missing asset rule: {iid} {trade_date}")
            return rules[iid]

        brokerage = BacktestBrokerage(
            account=_build_account(
                initial_cash=config.initial_cash,
                account_state=account_state,
                floor_fractional_shares=True,
                dividends=historical_provider.cash_dividends,
                conversions=historical_provider.share_conversions,
            ),
            order_book=_build_order_book(runtime_state),
            model=BrokerageModel(
                fill_model=_build_fill_model(config),
                fee_model=resolved_fee_model,
                slippage_model=resolved_slippage,
                settlement_model=AShareSettlementModel(
                    trading_calendar=tuple(settlement_days)
                ),
            ),
            rules_getter=rules_getter,
            paid_rights=tuple(
                PaidRightsTerms(
                    issue.identity,
                    InstrumentId(issue.instrument_id),
                    issue.record_date,
                    issue.payment_date,
                    issue.ex_date,
                    issue.sellable_on,
                    issue.subscription_price,
                    issue.share_ratio,
                    tuple(
                        (notice.notice_date, notice.source_snapshot_id)
                        for notice in issue.notices
                    ),
                )
                for issue in historical_provider.paid_rights
                if config.start_date <= str(issue.record_date) <= config.end_date
                or (
                    settlement_state is not None
                    and any(
                        state.issue_id == issue.identity
                        for state in settlement_state.paid_rights
                    )
                )
            ),
            paid_rights_policy=_ordinary_paid_rights_policy(runtime),
            record_execution_gaps=True,
        )
        if settlement_state is not None:
            brokerage.restore_settlement_state(settlement_state)
        return PublishedBacktestRuntime(
            record=runtime.record,
            spec=runtime.spec,
            pipeline=runtime.pipeline,
            planner=SimpleExecutionPlanner(
                default_order_type=runtime.spec.execution.default_order_type
            ),
            brokerage=brokerage,
            pre_trade_check=CompositePreTradeCheck(
                checks=(
                    NoShortSellCheck(),
                    PriceValidityCheck(),
                    LotSizeCheck(),
                    BuyingPowerCheck(),
                ),
            ),
            data_feed=data_feed,
            display_map=display_map,
            fee_model=resolved_fee_model,
            config=resolved_config,
            compiled_expressions=runtime.compiled_expressions,
            rule_provider=rule_provider,
            slippage_model=resolved_slippage,
            validate_inputs=historical_provider.assert_usable,
            delisting_valuation=historical_provider.delisting_valuation,
            frozen_inputs_release=historical_provider.release,
        )

    @staticmethod
    def _resolve_historical_members(
        historical_provider: FrozenHistoryProvider, *, start: str, end: str
    ) -> list[int]:
        """Select members from the bound half-open intervals, never current metadata."""
        historical_provider.membership_intervals = [
            row
            for row in historical_provider.membership_intervals
            if str(row["effective_from"]) <= end
            and (row.get("effective_to") is None or str(row["effective_to"]) > start)
        ]
        universe_ids = sorted(
            {
                int(str(row["instrument_id"]))
                for row in historical_provider.membership_intervals
            }
        )
        if not universe_ids:
            raise AppBuilderError(
                "published universe has no members in the requested window"
            )
        historical_provider.roster = [
            row
            for row in historical_provider.roster
            if int(str(row["instrument_id"])) in universe_ids
        ]
        historical_provider.instrument_ids = tuple(universe_ids)
        return universe_ids

    @staticmethod
    def _prepare_history_request(
        *,
        config: BacktestCatalogRequestConfig,
        history_start: str,
        runtime: PublishedStrategyRuntime,
        ticker_ids: dict[str, InstrumentId],
        benchmark_id: InstrumentId | None,
        benchmark_ticker: str | None,
        history: FrozenHistoryProvider,
    ) -> HistoryFreezeRequest:
        calendar_end = (
            date.fromisoformat(config.end_date) + _BACKTEST_CALENDAR_BUFFER
        ).isoformat()
        warmup = max(_compute_max_lookback(runtime.compiled_expressions), 5)
        warmup_start = history.prepare_calendar(
            start=history_start,
            end=calendar_end,
            warmup=warmup,
            lag=config.knowledge_lag_days,
        )
        data_start = _data_window_start(warmup_start)
        days = tuple(
            history.get_schedule(history_start, config.end_date)["trade_date"].to_list()
        )
        if not days or days[-1] < config.start_date:
            raise AppBuilderError("所选窗口没有开市交易日。")
        history.planned_sessions = days
        history.warmup_sessions = warmup
        history.warmup_start_date = warmup_start
        # Execution evidence applies to actual trading days, including resumes.
        history.execution_required_from = config.start_date
        request = _historical_freeze_request(
            runtime,
            start=data_start,
            end=config.end_date,
            ticker_ids=ticker_ids,
            benchmark=(
                {benchmark_ticker: benchmark_id}
                if benchmark_ticker is not None and benchmark_id is not None
                else None
            ),
            calendar_end=calendar_end,
        )
        if (
            request.asset_class == "stock"
            and _ordinary_paid_rights_policy(runtime) is PaidRightsPolicy.DECLINE
        ):
            request = replace(request, reconstruct_declined_rights=True)
        day_index = {day: index for index, day in enumerate(days)}
        if config.resume_from_run_id:
            checkpoint_index = day_index.get(config.resume_checkpoint_trade_date)
            if checkpoint_index is None or (
                days[checkpoint_index + 1 : checkpoint_index + 2]
                != (config.start_date,)
            ):
                raise AppBuilderError(
                    "resume must start at the next original trading session"
                )
        history.rebalance_calendar_start = days[0]
        history.decision_dates = tuple(
            day
            for day in days
            if day >= config.start_date
            and is_rebalance_day(day, config.rebalance_freq, days, day_index)
        )
        if not request.financial_datasets:
            return request
        return replace(
            request,
            financial_decisions=history.decision_dates,
            knowledge_lag_days=config.knowledge_lag_days,
            financial_lookback=_compute_max_lookback(runtime.compiled_expressions),
            rank_available=runtime.compiled_expressions is not None,
            financial_fields=frozenset(
                field
                for expression in (
                    runtime.compiled_expressions.expressions
                    if runtime.compiled_expressions
                    else ()
                )
                for field in expression.analysis.dependencies
            ),
        )

    def _build_data_feed(
        self,
        *,
        config: BacktestCatalogRequestConfig,
        history_start: str,
        runtime: PublishedStrategyRuntime,
        resolution: ResolutionResult,
        benchmark_id: InstrumentId | None,
        benchmark_ticker: str | None,
        historical_provider: FrozenHistoryProvider,
    ) -> tuple[ProviderBackedDataFeed, DataProvider, InstrumentRuleProvider]:
        """Assemble verified price channels and preflight their consumers."""
        # 计算数据加载起点:考虑因子表达式 lookback + Regime 默认 lookback
        max_lookback = _compute_max_lookback(runtime.compiled_expressions)
        provider: DataProvider = historical_provider
        history_request = self._prepare_history_request(
            config=config,
            history_start=history_start,
            runtime=runtime,
            ticker_ids=resolution.id_map,
            benchmark_id=benchmark_id,
            benchmark_ticker=benchmark_ticker,
            history=historical_provider,
        )
        data_start_date = history_request.start
        historical_provider.freeze(history_request)
        historical_provider.freeze_cash_dividends(
            start=config.start_date, end=config.end_date
        )
        if runtime.spec.asset_class == "etf":
            historical_provider.freeze_share_conversions(
                start=config.start_date, end=config.end_date
            )
        etf_reference = (
            historical_provider.freeze_etf_reference()
            if runtime.spec.asset_class == "etf"
            else None
        )
        trading_days = provider.get_schedule(data_start_date, config.end_date)[
            "trade_date"
        ].to_list()
        batch_size = max(1, _PARTICIPATION_BATCH_CELLS // max(len(trading_days), 1))
        partitioned = (
            len(resolution.tickers) * len(trading_days) > _PARTICIPATION_BATCH_CELLS
        )
        parts: list[pl.LazyFrame] = []
        rule_provider = InMemoryRuleProvider()
        window = _ParticipationWindow(
            trading_days,
            max_lookback,
            data_start_date,
            history_start,
            etf_reference,
            historical_provider.announced_halts(),
            historical_provider.execution_gaps(),
        )
        checked = 0
        for members in batched(resolution.tickers, batch_size, strict=False):
            tickers = {ticker: resolution.id_map[ticker] for ticker in members}
            ids = set(tickers.values())
            roster = [
                row
                for row in historical_provider.roster
                if int(str(row["instrument_id"])) in ids
            ]
            try:
                frame, rules = self._market_participation(
                    historical_provider=historical_provider,
                    config=config,
                    runtime=runtime,
                    tickers=tickers,
                    roster=roster,
                    window=window,
                )
            except (AppError, ValueError, OSError, pl.exceptions.PolarsError) as exc:
                if parts:
                    historical_provider.participation = pl.concat(
                        [
                            *[
                                part.filter(
                                    pl.col("trade_date") >= config.start_date
                                ).select(
                                    *_PARTICIPATION_EVIDENCE_COLUMNS, "execution_rule"
                                )
                                for part in parts
                            ],
                            historical_provider.participation.lazy().filter(
                                pl.col("instrument_id").is_in(ids)
                            ),
                        ],
                        how="diagonal",
                        parallel=False,
                    )
                if partitioned:
                    raise AppBuilderError(
                        f"verified {checked}/{len(resolution.tickers)} securities; "
                        + f"failed batch {members[0]}..{members[-1]}: {exc}"
                    ) from exc
                raise
            checked += len(members)
            rule_provider.add_disjoint(rules)
            if partitioned:
                encoded = BytesIO()
                frame.write_parquet(encoded, row_group_size=max(len(members) * 8, 256))
                parts.append(pl.scan_parquet(encoded.getvalue()))
                encoded.close()
            else:
                parts.append(frame.lazy())
            del frame
        participation = pl.concat(parts, parallel=False)
        historical_provider.participation = participation.filter(
            pl.col("trade_date") >= config.start_date
        ).select(*_PARTICIPATION_EVIDENCE_COLUMNS, "execution_rule")

        # 基本面快照闭包:注入 DataFeed 数据通道,供 quality_roe / value_pe 等因子引用。
        # maturity gate 经 facade 的 allow_experimental_data 生效。
        fundamental_snapshot_fn = (
            historical_provider.financial_snapshot
            if financial_dependencies(runtime.compiled_expressions)
            else None
        )
        classification_snapshot_fn = (
            historical_provider.classification_snapshot
            if requires_classification(runtime)
            else None
        )
        disputed_cash: dict[str, set[tuple[InstrumentId, str]]] = {}
        for claim in historical_provider.late_cash_claims:
            disputed_cash.setdefault(claim.visible_on.isoformat(), set()).add(
                (InstrumentId(claim.instrument_id), claim.record_date.isoformat())
            )
        report_only_benchmark = (
            benchmark_id is not None
            and config.benchmark_id is None
            and config.research_snapshot_id is None
            and not config.context_input_refs
            and uses_only_stock_momentum(runtime)
        )
        snapshot_providers = SnapshotProviders(
            fundamental=fundamental_snapshot_fn,
            classification=classification_snapshot_fn,
            require_source_snapshot_lineage=True,
            participation=participation,
            monthly_execution=partitioned,
            execution_calendar_end=history_request.calendar_end,
            disputed_cash_records=disputed_cash,
            restored_benchmark_closes=(
                partial(
                    historical_provider.restored_benchmark_closes,
                    benchmark_id,
                    allow_missing=report_only_benchmark,
                )
                if config.resume_from_run_id and benchmark_id is not None
                else None
            ),
            requirements=FeedInputRequirements(
                start_date=config.start_date,
                warmup_days=max_lookback,
                knowledge_lag_days=config.knowledge_lag_days,
                benchmark_ticker=benchmark_ticker,
                report_only_benchmark=report_only_benchmark,
                rank_available=runtime.compiled_expressions is not None,
            ),
        )
        data_feed = ProviderBackedDataFeed(
            provider,
            tickers=resolution.tickers,
            start_date=data_start_date,
            end_date=config.end_date,
            id_map=resolution.id_map,
            benchmark_id=benchmark_id,
            snapshot_providers=snapshot_providers,
        )
        data_feed.validate_inputs()
        return data_feed, provider, rule_provider

    def _market_participation(
        self,
        *,
        historical_provider: FrozenHistoryProvider,
        config: BacktestCatalogRequestConfig,
        runtime: PublishedStrategyRuntime,
        tickers: dict[str, InstrumentId],
        roster: list[dict[str, object]],
        window: _ParticipationWindow,
    ) -> tuple[pl.DataFrame, InMemoryRuleProvider]:
        """Prepare complete per-security histories before cross-sectional selection."""
        participation = daily_participation(
            roster,
            window.trading_days,
            warmup_days=window.lookback,
            knowledge_lag_days=config.knowledge_lag_days,
            ipo_covered_ids=frozenset(
                int(str(row["instrument_id"]))
                for row in roster
                if (
                    window.etf_reference is not None
                    and int(str(row["instrument_id"]))
                    in window.etf_reference["instrument_id"]
                )
                or cash_stock_board(
                    str(row["asset_class"]),
                    str(row["exchange"]),
                    str(row["ticker"]),
                )
            ),
        ).with_columns(
            pl.col("instrument_id")
            .replace_strict(
                {int(iid): ticker for ticker, iid in tickers.items()},
                return_dtype=pl.String,
            )
            .alias("symbol")
        )
        historical_provider.participation = participation.filter(
            pl.col("trade_date") >= config.start_date
        ).select(_PARTICIPATION_EVIDENCE_COLUMNS)
        execution_facts = historical_provider.get_bars(
            BarQuery(
                instruments=tuple(tickers),
                start=window.start,
                end=config.end_date,
                with_execution_state=True,
            )
        )
        participation = apply_market_participation(
            participation,
            execution_facts,
            historical_provider.get_bars(
                BarQuery(
                    instruments=tuple(tickers),
                    start=window.start,
                    end=config.end_date,
                )
            ),
            announced_halts=window.halts,
            knowledge_lag_days=config.knowledge_lag_days,
        )
        if window.gaps is not None:
            participation = participation.join(
                window.gaps.select(
                    "instrument_id",
                    "execution_gap",
                    pl.col("trade_date").cast(pl.String),
                ),
                on=["instrument_id", "trade_date"],
                how="left",
                validate="1:1",
            )
        historical_provider.participation = participation.filter(
            pl.col("trade_date") >= config.start_date
        ).select(_PARTICIPATION_EVIDENCE_COLUMNS)
        rule_provider = build_ordinary_rules(
            self._metadata_service,
            [int(iid) for iid in tickers.values()],
            asset_class=runtime.spec.asset_class,
            commission_rate=runtime.spec.execution.cost_model.commission_rate,
            period=(window.rule_start, config.end_date),
            historical_inputs=HistoricalRuleInputs(
                roster,
                window.trading_days,
                execution_facts if runtime.spec.asset_class == "stock" else None,
                window.etf_reference,
                source_cutoff=historical_provider.frozen_at,
            ),
        )
        participation = attach_ordinary_rule_descriptions(rule_provider, participation)
        participation = _attach_participation_notes(
            participation,
            roster,
            execution_facts,
            asset_class=runtime.spec.asset_class,
        )
        if requires_classification(runtime):
            historical_provider.participation = participation.filter(
                pl.col("trade_date") >= config.start_date
            ).select(*_PARTICIPATION_EVIDENCE_COLUMNS, "execution_rule")
            historical_provider.validate_classification(
                participation, start=config.start_date, lag=config.knowledge_lag_days
            )
        return participation, rule_provider


# ===========================================================================
# StrategyServiceFactory
# ===========================================================================


class StrategyServiceFactory:
    """为 App 层策略服务预接控制面依赖的工厂。"""

    def __init__(
        self,
        *,
        services: BacktestServiceOptions,
        runtime_builder: StrategyRuntimeBuilder | None = None,
        backtest_runtime_builder: BacktestRuntimeBuilder | None = None,
        canonical_data: CanonicalDataService | None = None,
    ) -> None:
        if (
            services.audit_service is None
            or services.artifact_service is None
            or services.run_service is None
        ):
            raise AppBuilderError(
                "strategy services require audit, artifact and run persistence"
            )
        self._audit_service = services.audit_service
        self._artifact_service = services.artifact_service
        self._run_service = services.run_service
        self._evidence_layout = services.evidence_layout
        self._runtime_builder = runtime_builder
        self._backtest_runtime_builder = backtest_runtime_builder
        self._canonical_data = canonical_data
        self._lineage_recorder = services.lineage_recorder
        self._checkpoint_writer = services.checkpoint_writer

    def build_strategy_run_service(
        self,
        *,
        config: StrategyRunServiceConfig,
        pipeline: StrategyPipeline,
        assembler: StrategyInputAssembler | None = None,
    ) -> StrategyRunService:
        """构造带控制面依赖的 StrategyRunService。"""
        resolved_assembler = assembler or self._build_input_assembler(config)
        return StrategyRunService(
            config=config,
            pipeline=pipeline,
            assembler=resolved_assembler,
            canonical_data=self._canonical_data,
            artifact_service=self._artifact_service,
            run_service=self._run_service,
        )

    def build_strategy_run_service_from_catalog(
        self,
        *,
        config: StrategyRunServiceConfig,
        version: int | None = None,
        assembler: StrategyInputAssembler | None = None,
    ) -> StrategyRunService:
        """从 published strategy catalog 直接构造 ``StrategyRunService``。"""
        if self._runtime_builder is None:
            msg = "StrategyRuntimeBuilder 未配置, 无法从 catalog 构造运行服务"
            raise AppBuilderError(msg)
        resolved_version = version
        if resolved_version is None:
            resolved_version = self._parse_catalog_version(config.strategy_version)
        runtime = self._runtime_builder.build_published_runtime(
            config.strategy_id,
            resolved_version,
        )
        resolved_config = replace(
            config,
            strategy_version=str(runtime.record.version),
            spec=runtime.spec,
        )
        return self.build_strategy_run_service(
            config=resolved_config,
            pipeline=runtime.pipeline,
            assembler=assembler,
        )

    def build_backtest_service(
        self,
        *,
        config: BacktestServiceConfig,
        pipeline: StrategyPipeline,
        planner: ExecutionPlanner,
        brokerage: Brokerage,
        pre_trade_check: CompositePreTradeCheck,
        data_feed: DataFeed,
        options: BacktestServiceOptions | None = None,
    ) -> BacktestService:
        """构造带控制面依赖的 BacktestService。"""
        resolved_options = self._build_backtest_options(options)
        return BacktestService(
            config=config,
            pipeline=pipeline,
            planner=planner,
            brokerage=brokerage,
            pre_trade_check=pre_trade_check,
            data_feed=data_feed,
            options=resolved_options,
        )

    def build_backtest_service_from_catalog(
        self,
        *,
        config: BacktestCatalogRequestConfig,
        version: int | None = None,
        options: BacktestServiceOptions | None = None,
        source: str = "tushare",
    ) -> BacktestService:
        """从 published strategy catalog 直接构造 ``BacktestService``。"""
        if self._backtest_runtime_builder is None:
            msg = "BacktestRuntimeBuilder 未配置, 无法从 catalog 构造回测服务"
            raise AppBuilderError(msg)
        resolved_version = version
        if resolved_version is None:
            resolved_version = self._parse_catalog_version(config.strategy_version)
        if resolved_version is None or resolved_version <= 0:
            msg = (
                "Backtest catalog execution requires an exact positive catalog version"
            )
            raise AppBuilderError(msg)
        resolved_options = options or BacktestServiceOptions()
        runtime = self._backtest_runtime_builder.build_published_runtime(
            config=config,
            version=resolved_version,
            source=source,
            fee_model=resolved_options.fee_model,
            slippage_model=resolved_options.slippage_model,
            allow_experimental_data=resolved_options.allow_experimental_data,
            replay_frozen_inputs=resolved_options.replay_frozen_inputs,
        )
        resolved_options = replace(
            resolved_options,
            rule_provider=runtime.rule_provider,
            slippage_model=runtime.slippage_model or resolved_options.slippage_model,
            frozen_inputs_release=runtime.frozen_inputs_release,
            validate_inputs=runtime.validate_inputs,
            delisting_valuation=runtime.delisting_valuation,
        )
        if resolved_options.fee_model is None:
            resolved_options = replace(
                resolved_options,
                fee_model=runtime.fee_model,
            )
        if resolved_options.display_map is None:
            resolved_options = replace(
                resolved_options,
                display_map=runtime.display_map,
            )
        if resolved_options.compiled_expressions is None:
            resolved_options = replace(
                resolved_options,
                compiled_expressions=runtime.compiled_expressions,
            )
        return self.build_backtest_service(
            config=runtime.config,
            pipeline=runtime.pipeline,
            planner=runtime.planner,
            brokerage=runtime.brokerage,
            pre_trade_check=runtime.pre_trade_check,
            data_feed=runtime.data_feed,
            options=resolved_options,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _build_input_assembler(
        self,
        config: StrategyRunServiceConfig,
    ) -> StrategyInputAssembler:
        """按运行配置创建默认输入组装器。"""
        parameters: dict[str, object] | None = None
        if config.spec is not None:
            parameters = dict(config.spec.params)
        return StrategyInputAssembler(
            strategy_id=config.strategy_id,
            run_id=config.run_id,
            parameters=parameters,
        )

    def _build_backtest_options(
        self,
        options: BacktestServiceOptions | None,
    ) -> BacktestServiceOptions:
        """将容器内控制面服务并入 BacktestServiceOptions。"""
        options = options or BacktestServiceOptions()
        return replace(
            options,
            audit_service=options.audit_service or self._audit_service,
            artifact_service=options.artifact_service or self._artifact_service,
            evidence_layout=options.evidence_layout or self._evidence_layout,
            run_service=options.run_service or self._run_service,
            checkpoint_writer=options.checkpoint_writer or self._checkpoint_writer,
            lineage_recorder=options.lineage_recorder or self._lineage_recorder,
        )

    @staticmethod
    def _parse_catalog_version(strategy_version: str) -> int | None:
        """将 run lifecycle 中的版本字符串尽量解析成 catalog version。"""
        if strategy_version == "":
            return None
        try:
            return int(strategy_version)
        except ValueError:
            return None
