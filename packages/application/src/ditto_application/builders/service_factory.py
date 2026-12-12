"""App 策略服务工厂 — BacktestRuntimeBuilder 与 StrategyServiceFactory (Lake v2)."""

from __future__ import annotations

import hashlib
import math
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal

import polars as pl
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.data_feed import (
    DataFeed,
    FeedInputRequirements,
    ProviderBackedDataFeed,
    SnapshotProviders,
)
from ditto_backtest.delisting_valuation import (
    DelistingValuation,
    RetainedDelistedPosition,
)
from ditto_backtest.engine_steps import is_rebalance_day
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
from ditto_data.services.market_types import AdjType
from ditto_data.services.metadata_service import MetadataService
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_execution.brokerage import Brokerage
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_execution.orders.model import Order
from ditto_execution.orders.status import OrderStatus
from ditto_execution.orders.ticket import OrderTicket
from ditto_execution.planner import ExecutionPlanner, SimpleExecutionPlanner
from ditto_execution.reality import AShareFeeModel
from ditto_execution.reality.ordinary_equity import cash_stock_board
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.query_clock import QueryClock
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
from ditto_strategy.alpha.selection_evidence import SelectionEvidenceSink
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
from ditto_application.builders._resolution import ResolutionResult
from ditto_application.builders.exit_valuation import exit_held_valuation_notes
from ditto_application.builders.runtime_builder import StrategyRuntimeBuilder
from ditto_application.catalog_maturity import assert_strategy_runtime_data_allowed
from ditto_application.contracts import (
    BACKTEST_DATA_BASELINE,
    REGIME_DEFAULT_LOOKBACK,
    CostConfig,
)
from ditto_application.exceptions import AppBuilderError, AppError, AppQueryError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.processes.execution._factor_bundle import factor_history_days
from ditto_application.processes.execution._lake_backtest_provider import (
    FULL_MARKET_UNIVERSES,
    LakeBacktestDataProvider,
    ShareConversionsSourceMeta,
    assert_lake_version_usable,
    attach_ordinary_rule_descriptions,
    build_lake_etf_instrument_rules,
    build_lake_instrument_rules,
    build_lake_market_transform,
    financial_knowledge_clock,
    load_lake_announced_halts,
    load_lake_cash_dividends,
    load_lake_etf_reference,
    load_lake_etf_share_conversions,
    load_lake_stock_status,
    resolve_lake_benchmark,
    resolve_lake_roster,
)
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
from ditto_application.published_history import (
    BacktestPublicationCoverage,
    BacktestPublicationRequest,
    BacktestWindowSuggestion,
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

_BACKTEST_CALENDAR_BUFFER = timedelta(days=31)
_PARTICIPATION_EVIDENCE_COLUMNS = (
    "instrument_id",
    "symbol",
    "trade_date",
    "status",
    "warmup_available",
    "warmup_required",
)


def _attach_participation_notes(
    participation: pl.DataFrame,
    roster: list[dict[str, object]],
    execution_facts: pl.DataFrame,
    *,
    asset_class: str,
) -> pl.DataFrame:
    """Attach exit and ST/suspension annotations to participation rows."""
    if "execution_rule" not in participation.columns:
        participation = participation.with_columns(
            pl.lit(None, dtype=pl.String).alias("execution_rule")
        )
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
    if asset_class != "stock" or "is_st" not in execution_facts.columns:
        return participation
    st_note = (
        pl.when(pl.col("is_st").fill_null(False))
        .then(pl.lit(" · ST 风险警示"))
        .otherwise(pl.lit(""))
    )
    has_valuation = {"is_valuation_only", "valuation_date", "close"}.issubset(
        execution_facts.columns
    )
    if has_valuation:
        valuation_note = (
            pl.when(pl.col("is_valuation_only").fill_null(False))
            .then(
                pl.concat_str(
                    pl.lit(" · 停牌估值 "),
                    pl.col("close"),
                    pl.lit(" 元; 报价日期 "),
                    pl.col("valuation_date").cast(pl.String),
                )
            )
            .otherwise(pl.lit(""))
        )
        market_note_expr = pl.concat_str(st_note, valuation_note).alias("_market_note")
    else:
        market_note_expr = st_note.alias("_market_note")
    notes = execution_facts.select(
        "instrument_id",
        pl.col("trade_date").cast(pl.String),
        market_note_expr,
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


def _compute_max_lookback(compiled: CompiledExpressions | None) -> int:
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


def _load_account_state(
    config: BacktestCatalogRequestConfig,
) -> BacktestAccountStateSnapshot | None:
    if not config.resume_account_state_json:
        return None
    try:
        snapshot = BacktestAccountStateSnapshot.from_json(
            config.resume_account_state_json,
        )
    except ValueError as exc:
        raise AppBuilderError("Invalid resume_account_state_json") from exc
    _assert_resume_hash(
        label="resume_account_state_hash",
        expected=config.resume_account_state_hash,
        actual=snapshot.state_hash,
    )
    return snapshot


def _load_settlement_state(
    config: BacktestCatalogRequestConfig,
) -> BacktestSettlementStateSnapshot | None:
    if not config.resume_settlement_state_json:
        return None
    try:
        snapshot = BacktestSettlementStateSnapshot.from_json(
            config.resume_settlement_state_json,
        )
    except ValueError as exc:
        raise AppBuilderError("Invalid resume_settlement_state_json") from exc
    _assert_resume_hash(
        label="resume_settlement_state_hash",
        expected=config.resume_settlement_state_hash,
        actual=snapshot.state_hash,
    )
    return snapshot


def _load_runtime_state(
    config: BacktestCatalogRequestConfig,
) -> BacktestRuntimeStateSnapshot | None:
    if not config.resume_runtime_state_json:
        return None
    try:
        snapshot = BacktestRuntimeStateSnapshot.from_json(
            config.resume_runtime_state_json,
        )
    except ValueError as exc:
        raise AppBuilderError("Invalid resume_runtime_state_json") from exc
    _assert_resume_hash(
        label="resume_runtime_state_hash",
        expected=config.resume_runtime_state_hash,
        actual=snapshot.state_hash,
    )
    return snapshot


def _assert_resume_hash(*, label: str, expected: str, actual: str) -> None:
    if expected and expected != actual:
        raise AppBuilderError(f"{label} mismatch: expected {expected}, got {actual}")


def _build_fill_model(config: BacktestCatalogRequestConfig) -> AShareFillModel:
    participation_rate = (
        0.0 if config.fill_mode == "all_or_nothing" else config.participation_rate
    )
    return AShareFillModel(
        participation_rate=participation_rate,
        price_mode=config.price_mode,
        max_adv_participation=config.max_adv_participation,
    )


def _build_account(
    *,
    initial_cash: float,
    account_state: BacktestAccountStateSnapshot | None,
    dividends: tuple[Distribution, ...] = (),
    conversions: tuple[ShareConversion, ...] = (),
    floor_fractional_shares: bool = False,
) -> Account:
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
    order_book = OrderBook(journal=InMemoryOrderEventJournal())
    if runtime_state is None:
        return order_book
    for pending_order in runtime_state.pending_orders:
        order_book.restore_ticket(_build_order_ticket(pending_order))
    return order_book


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
        price_mode=config.price_mode,
        max_adv_participation=config.max_adv_participation,
        simplified_corporate_actions=config.simplified_corporate_actions,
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


def _validate_resume_pool(
    universe_ids: list[int],
    account: BacktestAccountStateSnapshot | None,
    runtime: BacktestRuntimeStateSnapshot | None,
) -> None:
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


def _verified_replay_version(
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
    return str(original.metadata.get("engine_version") or "0.1.0")


def _roster_dicts(rows: list[InstrumentMasterRow]) -> list[dict[str, object]]:
    return [
        {
            "instrument_id": row.instrument_id,
            "source_ticker": row.ts_code,
            "ticker": row.ticker,
            "exchange": row.exchange,
            "asset_class": row.asset_class,
            "list_date": (
                row.list_date.isoformat() if row.list_date else BACKTEST_DATA_BASELINE
            ),
            "delist_date": row.delist_date.isoformat() if row.delist_date else None,
            "effective_from": (
                row.list_date.isoformat() if row.list_date else BACKTEST_DATA_BASELINE
            ),
            "effective_to": row.delist_date.isoformat() if row.delist_date else None,
        }
        for row in rows
    ]


def _intersect_universe_roster(
    rows: list[InstrumentMasterRow],
    membership_by_id: dict[int, list[tuple[str, str | None]]] | None,
    *,
    start_date: str,
    end_date: str,
) -> tuple[
    list[InstrumentMasterRow],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    if membership_by_id is None:
        roster_dicts = _roster_dicts(rows)
        intervals: list[dict[str, object]] = [
            {
                "instrument_id": item["instrument_id"],
                "effective_from": item["effective_from"],
                "effective_to": item["effective_to"],
            }
            for item in roster_dicts
        ]
        return rows, roster_dicts, intervals

    active_rows: list[InstrumentMasterRow] = []
    participation_roster: list[dict[str, object]] = []
    membership_intervals: list[dict[str, object]] = []
    for row in rows:
        list_str = (
            row.list_date.isoformat() if row.list_date else BACKTEST_DATA_BASELINE
        )
        delist_str = row.delist_date.isoformat() if row.delist_date else None
        matched_any = False
        for u_from, u_to in membership_by_id.get(row.instrument_id, ()):
            eff_from = max(u_from, list_str)
            if u_to is not None and delist_str is not None:
                eff_to: str | None = min(u_to, delist_str)
            else:
                eff_to = u_to if u_to is not None else delist_str
            if eff_to is not None and eff_to <= eff_from:
                continue
            if eff_from > end_date or (eff_to is not None and eff_to <= start_date):
                continue
            matched_any = True
            participation_roster.append(
                {
                    "instrument_id": row.instrument_id,
                    "source_ticker": row.ts_code,
                    "ticker": row.ticker,
                    "exchange": row.exchange,
                    "asset_class": row.asset_class,
                    "list_date": list_str,
                    "delist_date": delist_str,
                    "effective_from": eff_from,
                    "effective_to": eff_to,
                }
            )
            membership_intervals.append(
                {
                    "instrument_id": row.instrument_id,
                    "effective_from": eff_from,
                    "effective_to": eff_to,
                }
            )
        if matched_any:
            active_rows.append(row)
    return active_rows, participation_roster, membership_intervals


@dataclass(frozen=True)
class _LakeParticipationContext:
    asset_class: Literal["stock", "etf"]
    start_date: str
    history_start: str
    data_start_date: str
    end_date: str
    trading_days: list[str]
    max_lookback: int
    knowledge_lag_days: int
    commission_rate: float
    etf_reference: pl.DataFrame | None = None
    stock_status: pl.DataFrame | None = None
    announced_halts: pl.DataFrame | None = None


def _missing_canonical_message(scope_key: str) -> str:
    base = "no completed canonical data; prepare data first"
    return f"范围 {scope_key} 尚无规范数据: {base}" if scope_key else base


def _missing_lake_datasets(
    store: StateControlStore,
    *,
    primary_dataset: str,
    runtime: PublishedStrategyRuntime,
) -> list[str]:
    required_datasets = [primary_dataset]
    if _required_financial_tables(runtime):
        required_datasets.append("equity_financial_ttm")
    if requires_classification(runtime):
        required_datasets.append("ref_industry_member")
    missing: list[str] = []
    for dataset_key in required_datasets:
        wm = store.get_watermark(dataset_key)
        if wm is None or wm.status == "failed" or wm.row_count <= 0:
            missing.append(dataset_key)
    return missing


def _coerce_trade_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        return date.fromisoformat(value[:10])
    return None


def _primary_dataset_bounds(
    lake_market: LakeMarketReader,
    *,
    primary_dataset: str,
    through: date,
    start_date: date | None,
    end_date: date | None,
    scope_key: str = "",
) -> tuple[date, date]:
    missing_msg = _missing_canonical_message(scope_key)
    frame = lake_market.query_dataset(
        primary_dataset, clock=QueryClock.post_close(through)
    )
    if frame.is_empty() or "trade_date" not in frame.columns:
        raise AppQueryError(missing_msg)
    trade_col = frame.get_column("trade_date")
    trade_dates = (
        trade_col.str.to_date("%Y-%m-%d")
        if trade_col.dtype == pl.String
        else trade_col.cast(pl.Date)
    )
    data_min = _coerce_trade_date(trade_dates.min())
    data_max = _coerce_trade_date(trade_dates.max())
    if data_min is None or data_max is None:
        raise AppQueryError(missing_msg)
    if start_date is not None and end_date is not None:
        if end_date < data_min or start_date > data_max:
            raise AppQueryError(missing_msg)
        in_window = trade_dates.filter(
            (trade_dates >= start_date) & (trade_dates <= end_date)
        )
        if in_window.is_empty() and lake_market.open_trading_dates(
            start_date, end_date
        ):
            raise AppQueryError(missing_msg)
    return data_min, data_max


def _find_first_eligible_date(
    open_days: list[date],
    *,
    through: date,
    warmup: int,
    data_start: date | None = None,
) -> date | None:
    baseline_date = date.fromisoformat(BACKTEST_DATA_BASELINE)
    floor_date = (
        max(baseline_date, data_start) if data_start is not None else baseline_date
    )
    for day in open_days:
        if day > through:
            break
        end_of_warmup = bisect_left(
            open_days, day - timedelta(days=DEFAULT_KNOWLEDGE_LAG_DAYS)
        )
        if end_of_warmup >= warmup and open_days[end_of_warmup - warmup] >= floor_date:
            return day
    return None


def _build_lake_sources(
    lake_market: LakeMarketReader,
    *,
    primary_dataset: str,
    asset_class: Literal["stock", "etf"],
    runtime: PublishedStrategyRuntime,
    benchmark_id: InstrumentId | None,
    window: tuple[str, str],
    conversions_meta: ShareConversionsSourceMeta | None = None,
) -> list[dict[str, object]]:
    data_start_date, end_date = window
    store = lake_market.control_store
    sources: list[dict[str, object]] = []

    def _append_dataset(
        ds_key: str,
        *,
        label: str | None = None,
        source_override: str | None = None,
    ) -> None:
        wm = store.get_watermark(ds_key)
        if wm is None:
            return
        snapshot_id = f"lake-v2:{ds_key}:gen-{wm.lake_generation_id}"
        part_checksums = store.latest_partition_checksums(ds_key)
        checksum_input = (
            "|".join(f"{k}={v}" for k, v in sorted(part_checksums.items()))
            if part_checksums
            else snapshot_id
        )
        checksum = hashlib.sha256(checksum_input.encode("utf-8")).hexdigest()
        sources.append(
            {
                "dataset": label or ds_key,
                "snapshot_id": snapshot_id,
                "checksum": checksum,
                "received_at": wm.updated_at,
                "observed_at": wm.updated_at,
                "verified": wm.status in {"ready", "degraded"},
                "source": source_override or wm.source,
                "request_start": data_start_date,
                "request_end": end_date,
                "rows": wm.row_count,
            }
        )

    _append_dataset(primary_dataset)
    if benchmark_id is not None:
        _append_dataset("index_daily")
    financial_tables = _required_financial_tables(runtime)
    if financial_tables:
        _append_dataset("equity_financial_ttm")
        for table_name in financial_tables:
            _append_dataset("equity_financial_ttm", label=table_name)
    if requires_classification(runtime):
        _append_dataset("ref_industry_member")
    if asset_class == "etf":
        if store.get_watermark("etf_reference") is not None:
            _append_dataset("etf_reference", source_override="config")
        else:
            _append_dataset(
                primary_dataset, label="etf_reference", source_override="config"
            )
        if conversions_meta is not None:
            sources.append(
                {
                    "dataset": "etf_share_conversions",
                    "snapshot_id": conversions_meta.snapshot_id,
                    "checksum": conversions_meta.checksum,
                    "received_at": conversions_meta.received_at,
                    "observed_at": conversions_meta.received_at,
                    "verified": True,
                    "source": conversions_meta.source,
                    "request_start": data_start_date,
                    "request_end": end_date,
                    "rows": conversions_meta.rows,
                }
            )
    return sources


def _evaluate_lake_financial_coverage(
    lake_market: LakeMarketReader,
    *,
    coverage: BacktestPublicationCoverage,
    membership_intervals: list[dict[str, object]],
    decision_dates: tuple[str, ...],
) -> BacktestPublicationCoverage:
    evidence_rows: list[dict[str, object]] = []
    first_blocker: str | None = None
    for day in decision_dates:
        cutoff = date.fromisoformat(day) - timedelta(days=DEFAULT_KNOWLEDGE_LAG_DAYS)
        members = {
            int(str(iv["instrument_id"]))
            for iv in membership_intervals
            if str(iv["effective_from"]) <= day
            and (iv["effective_to"] is None or str(iv["effective_to"]) > day)
        }
        row: dict[str, object] = {
            "decision_date": day,
            "knowledge_cutoff": cutoff.isoformat(),
            "candidate_count": len(members),
            "eligible_candidate_count": len(members),
            "common_count": 0,
            "statement_qualification": [],
        }
        evidence_rows.append(row)
        if not members:
            continue
        clock = financial_knowledge_clock(lake_market.control_store, cutoff)
        frame = lake_market.query_dataset(
            "equity_financial_ttm",
            clock=clock,
            instrument_ids=sorted(members),
        )
        ann_cols = [col for col in ("f_ann_date", "ann_date") if col in frame.columns]
        if ann_cols and not frame.is_empty():
            anchor = pl.coalesce(ann_cols) if len(ann_cols) > 1 else pl.col(ann_cols[0])
            frame = frame.filter(anchor.is_not_null() & (anchor <= cutoff))
        visible_ids: set[int] = (
            {int(x) for x in frame["instrument_id"].to_list()}
            if not frame.is_empty()
            else set()
        )
        common_count = len(members & visible_ids)
        row["common_count"] = common_count
        if common_count == 0 and first_blocker is None:
            first_blocker = (
                f"财务输入缺证, 决策日 {day}, 信息截止 {cutoff.isoformat()}。"
                f"可参与证券 {len(members)}, 财务共同覆盖 {common_count}。"
            )
    if first_blocker is not None:
        return replace(
            coverage,
            financial_coverage=tuple(evidence_rows),
            reason=first_blocker,
        )
    return replace(coverage, financial_coverage=tuple(evidence_rows))


def _evaluate_lake_window(
    lake_market: LakeMarketReader,
    *,
    coverage: BacktestPublicationCoverage,
    runtime: PublishedStrategyRuntime,
    request: BacktestPublicationRequest,
    first_eligible: date,
    resolve_membership_intervals: Callable[[str, str], list[dict[str, object]]]
    | None = None,
) -> BacktestPublicationCoverage:
    through = coverage.end_date
    frequency = coverage.rebalance_freq or "daily"
    try:
        assert_strategy_runtime_data_allowed(
            runtime.spec,
            allow_experimental_data=request.allow_experimental_data,
            context="lake-v2 backtest",
        )
        req_start = request.start_date or first_eligible
        req_end = request.end_date or through
        if req_start > req_end:
            raise AppBuilderError("开始日期不能晚于结束日期。")
        _, cal_max = lake_market.control_store.calendar_bounds()
        if cal_max is not None and req_end > cal_max:
            raise AppBuilderError(
                f"请求结束日 {req_end.isoformat()} 超出交易日历范围。"
                + f"本次规范数据覆盖至 {through.isoformat()}。"
            )
        open_dates = lake_market.open_trading_dates(req_start, req_end)
        if not open_dates:
            if req_end > through:
                raise AppBuilderError(
                    f"请求区间 {req_start.isoformat()}..{req_end.isoformat()} "
                    + f"无可用开市日。本次规范数据覆盖至 {through.isoformat()}。"
                )
            raise AppBuilderError("所选窗口没有开市交易日。")
        first_uncovered = next((day for day in open_dates if day > through), None)
        if first_uncovered is not None:
            raise AppBuilderError(
                f"首个尚未覆盖的开市日为 {first_uncovered.isoformat()}。"
                + f"本次规范数据覆盖至 {through.isoformat()}。"
            )
        if open_dates[0] < first_eligible:
            raise AppBuilderError(
                f"请求区间 {req_start.isoformat()}..{req_end.isoformat()} "
                + f"早于可用起点 {first_eligible.isoformat()}。"
                + f"本次规范数据覆盖至 {through.isoformat()}。"
            )
        sessions = tuple(d.isoformat() for d in open_dates)
        day_index = {d: i for i, d in enumerate(sessions)}
        decision_dates = tuple(
            d for d in sessions if is_rebalance_day(d, frequency, sessions, day_index)
        )
        evaluated = replace(
            coverage,
            effective_start_date=date.fromisoformat(sessions[0]),
            effective_end_date=date.fromisoformat(sessions[-1]),
            decision_dates=decision_dates,
            planned_trading_days=len(sessions),
        )
        if (
            _required_financial_tables(runtime)
            and not evaluated.preview_only
            and decision_dates
            and resolve_membership_intervals is not None
        ):
            intervals = resolve_membership_intervals(sessions[0], sessions[-1])
            return _evaluate_lake_financial_coverage(
                lake_market,
                coverage=evaluated,
                membership_intervals=intervals,
                decision_dates=decision_dates,
            )
        return evaluated
    except (AppError, ValueError, OSError, pl.exceptions.PolarsError) as exc:
        return replace(
            coverage,
            reason=str(exc) + " 请调整日期或补齐 Lake v2 数据。",
        )


def _resolve_lake_warmup_start(
    lake_market: LakeMarketReader,
    start_d: date,
    *,
    warmup: int,
    lag_days: int,
) -> str:
    try:
        warmup_start_date = lake_market.control_store.offset_trading_days(
            start_d, -(warmup + lag_days)
        )
    except LookupError:
        warmup_start_date = start_d - timedelta(days=warmup * 2 + 31)
    return _data_window_start(warmup_start_date.isoformat())


def _resolve_planned_sessions(
    provider: LakeBacktestDataProvider,
    *,
    config: BacktestCatalogRequestConfig,
    history_start: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    planned_sessions = tuple(
        provider.get_schedule(history_start, config.end_date)["trade_date"].to_list()
    )
    if not planned_sessions or planned_sessions[-1] < config.start_date:
        raise AppBuilderError("所选窗口没有开市交易日。")

    day_index = {day: index for index, day in enumerate(planned_sessions)}
    if config.resume_from_run_id:
        checkpoint_index = day_index.get(config.resume_checkpoint_trade_date)
        if checkpoint_index is None or (
            planned_sessions[checkpoint_index + 1 : checkpoint_index + 2]
            != (config.start_date,)
        ):
            raise AppBuilderError(
                "resume must start at the next original trading session"
            )
    decision_dates = tuple(
        day
        for day in planned_sessions
        if day >= config.start_date
        and is_rebalance_day(day, config.rebalance_freq, planned_sessions, day_index)
    )
    return planned_sessions, decision_dates


def _extract_risk_warning_map(
    execution_facts: pl.DataFrame,
    *,
    asset_class: Literal["stock", "etf"],
    stock_status: pl.DataFrame | None = None,
) -> dict[int, dict[str, bool]]:
    if asset_class != "stock":
        return {}
    risk_warning_map: dict[int, dict[str, bool]] = {}
    frames = [
        frame
        for frame in (execution_facts, stock_status)
        if frame is not None and not frame.is_empty() and "is_st" in frame.columns
    ]
    for frame in frames:
        for row in frame.select("instrument_id", "trade_date", "is_st").iter_rows(
            named=True
        ):
            if row["is_st"] is not None:
                day_str = (
                    row["trade_date"].isoformat()
                    if hasattr(row["trade_date"], "isoformat")
                    else str(row["trade_date"])
                )
                iid = int(row["instrument_id"])
                risk_warning_map.setdefault(iid, {})[day_str] = bool(row["is_st"])
    return risk_warning_map


def _collect_lake_execution_gaps(
    participation: pl.DataFrame,
    validated_facts: pl.DataFrame,
    *,
    ctx: _LakeParticipationContext,
) -> pl.DataFrame | None:
    gap_frames: list[pl.DataFrame] = []
    if "execution_gap" in validated_facts.columns and not validated_facts.is_empty():
        conflict_gaps = validated_facts.filter(
            pl.col("execution_gap").is_not_null()
        ).select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.String),
            pl.col("execution_gap").cast(pl.String),
        )
        if not conflict_gaps.is_empty():
            gap_frames.append(conflict_gaps)

    if (
        ctx.asset_class == "stock"
        and ctx.stock_status is not None
        and not ctx.stock_status.is_empty()
    ):
        required = participation.filter(
            pl.col("requires_quote") & (pl.col("trade_date") >= ctx.start_date)
        ).select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.String),
        )
        present = (
            validated_facts.select(
                pl.col("instrument_id").cast(pl.Int64),
                pl.col("trade_date").cast(pl.String),
            )
            if not validated_facts.is_empty()
            else pl.DataFrame(
                schema={"instrument_id": pl.Int64, "trade_date": pl.String}
            )
        )
        missing_rows = required.join(
            present, on=["instrument_id", "trade_date"], how="anti"
        )
        if not missing_rows.is_empty():
            attested_open = ctx.stock_status.filter(~pl.col("is_suspended")).select(
                pl.col("instrument_id").cast(pl.Int64),
                pl.col("trade_date").cast(pl.String),
            )
            verified_missing = missing_rows.join(
                attested_open, on=["instrument_id", "trade_date"], how="inner"
            ).with_columns(
                pl.lit("missing_quote", dtype=pl.String).alias("execution_gap")
            )
            if not verified_missing.is_empty():
                gap_frames.append(verified_missing)

    if not gap_frames:
        return None
    return (
        pl.concat(gap_frames, how="vertical")
        .unique(subset=["instrument_id", "trade_date"], keep="first")
        .sort(["instrument_id", "trade_date"])
    )


def _build_lake_participation_and_rules(
    *,
    provider: LakeBacktestDataProvider,
    roster_rows: list[InstrumentMasterRow],
    participation_roster: list[dict[str, object]],
    resolution: ResolutionResult,
    ctx: _LakeParticipationContext,
) -> tuple[
    pl.DataFrame,
    InMemoryRuleProvider,
    Callable[[pl.DataFrame], pl.DataFrame],
    pl.DataFrame,
]:
    ipo_covered_ids = frozenset(
        row.instrument_id
        for row in roster_rows
        if ctx.asset_class == "etf"
        or cash_stock_board(row.asset_class, row.exchange, row.ticker) is not None
    )
    participation = daily_participation(
        participation_roster,
        ctx.trading_days,
        warmup_days=ctx.max_lookback,
        knowledge_lag_days=ctx.knowledge_lag_days,
        ipo_covered_ids=ipo_covered_ids,
    ).with_columns(
        pl.col("instrument_id")
        .replace_strict(
            {int(iid): ticker for ticker, iid in resolution.id_map.items()},
            return_dtype=pl.String,
        )
        .alias("symbol")
    )
    execution_facts = provider.get_bars(
        BarQuery(
            instruments=resolution.tickers,
            start=ctx.data_start_date,
            end=ctx.end_date,
            with_execution_state=True,
        )
    )
    participation = apply_market_participation(
        participation,
        execution_facts,
        provider.get_bars(
            BarQuery(
                instruments=resolution.tickers,
                start=ctx.data_start_date,
                end=ctx.end_date,
            )
        ),
        announced_halts=ctx.announced_halts,
        knowledge_lag_days=ctx.knowledge_lag_days,
    )
    risk_warning_map = _extract_risk_warning_map(
        execution_facts,
        asset_class=ctx.asset_class,
        stock_status=ctx.stock_status,
    )
    if ctx.asset_class == "etf":
        rule_provider = build_lake_etf_instrument_rules(
            roster_rows,
            start=ctx.history_start,
            end=ctx.end_date,
            trading_days=ctx.trading_days,
            commission_rate=ctx.commission_rate,
            etf_reference=ctx.etf_reference,
        )
    else:
        rule_provider = build_lake_instrument_rules(
            roster_rows,
            asset_class="stock",
            start=ctx.history_start,
            end=ctx.end_date,
            trading_days=ctx.trading_days,
            commission_rate=ctx.commission_rate,
            risk_warning_by_instrument=risk_warning_map,
        )
    market_transform = build_lake_market_transform(
        rule_provider,
        start_date=ctx.start_date,
        participation=participation,
    )
    validated_facts = market_transform(execution_facts)
    gaps = _collect_lake_execution_gaps(participation, validated_facts, ctx=ctx)
    if gaps is not None:
        participation = participation.join(
            gaps,
            on=["instrument_id", "trade_date"],
            how="left",
            validate="1:1",
        )
    participation = attach_ordinary_rule_descriptions(rule_provider, participation)
    participation = _attach_participation_notes(
        participation,
        participation_roster,
        validated_facts,
        asset_class=ctx.asset_class,
    )
    return participation, rule_provider, market_transform, validated_facts


def _build_lake_delisting_valuation(
    *,
    roster_rows: list[InstrumentMasterRow],
    execution_facts: pl.DataFrame,
) -> Callable[[AccountView, str], DelistingValuation]:
    delisted_rows = [row for row in roster_rows if row.delist_date is not None]

    def disclose(account: AccountView, as_of: str) -> DelistingValuation:
        positions: dict[InstrumentId, RetainedDelistedPosition] = {}
        for row in delisted_rows:
            delist_date = row.delist_date
            if delist_date is None:
                continue
            iid = InstrumentId(row.instrument_id)
            position = account.positions.get(iid)
            exit_str = delist_date.isoformat()
            if (
                iid in positions
                or position is None
                or position.quantity <= 0
                or exit_str > as_of
            ):
                continue
            prior = (
                execution_facts.filter(
                    (pl.col("instrument_id") == row.instrument_id)
                    & (pl.col("trade_date").cast(pl.Date) < delist_date)
                )
                .sort("trade_date")
                .tail(1)
                if not execution_facts.is_empty()
                else pl.DataFrame()
            )
            if prior.is_empty():
                raise AppBuilderError(
                    f"missing retained delisting mark: {iid} {exit_str}"
                )
            mark = prior.row(0, named=True)
            mark_day = str(mark["trade_date"])
            quote_day = str(mark.get("valuation_date") or mark_day)
            close = mark["close"]
            source = str(mark.get("source_snapshot_id") or "")
            if (
                not source
                or not isinstance(close, (int, float))
                or not math.isclose(
                    position.market_value,
                    float(close) * position.quantity,
                    rel_tol=0,
                    abs_tol=1e-6,
                )
            ):
                raise AppBuilderError(
                    f"retained delisting mark differs from account: {iid} {exit_str}"
                )
            positions[iid] = RetainedDelistedPosition(
                instrument_id=iid,
                ticker=row.ts_code,
                delisted_on=exit_str,
                last_quote_date=quote_day,
                valuation_date=mark_day,
                quantity=position.quantity,
                mark=float(close),
                market_value=position.market_value,
                source_snapshot_id=source,
            )
        holdings = tuple(positions[iid] for iid in sorted(positions))
        retained = math.fsum(pos.market_value for pos in holdings)
        return DelistingValuation(as_of, holdings, retained, account.nav - retained)

    return disclose


class BacktestRuntimeBuilder:
    """为 published strategy 组装基于 Data Layer v2 + QueryClock 的回测运行时。"""

    def __init__(
        self,
        *,
        strategy_runtime_builder: StrategyRuntimeBuilder,
        metadata_service: MetadataService,
        lake_market: LakeMarketReader | None = None,
        artifact_service: StrategyArtifactService | None = None,
        evidence_layout: ArtifactFileLayout | None = None,
    ) -> None:
        self._strategy_runtime_builder = strategy_runtime_builder
        self._metadata_service = metadata_service
        self._lake_market = lake_market
        self._artifact_service = artifact_service
        self._evidence_layout = evidence_layout

    def _require_lake_market(self) -> LakeMarketReader:
        if self._lake_market is None:
            raise AppBuilderError("backtest requires a LakeMarketReader service")
        return self._lake_market

    def qualify_publication(
        self, request: BacktestPublicationRequest, *, include_alternatives: bool = False
    ) -> BacktestPublicationCoverage:
        """Check Lake v2 dataset readiness and trading calendar coverage."""
        lake_market = self._require_lake_market()
        runtime = self._strategy_runtime_builder.build_published_runtime(
            request.strategy_id,
            request.strategy_version,
            candidate_parameters=request.candidate_parameters,
        )
        asset_class: Literal["stock", "etf"] = (
            "etf" if runtime.spec.asset_class == "etf" else "stock"
        )
        primary_dataset = "etf_daily" if asset_class == "etf" else "equity_daily"
        version_id = request.data_version_id or lake_market.version_id(primary_dataset)
        if request.data_version_id is not None:
            try:
                assert_lake_version_usable(lake_market, request.data_version_id)
            except AppError as exc:
                raise AppBuilderError(str(exc)) from exc

        if request.confirmed_window is not None:
            first, last = request.confirmed_window
            discarded = self._discarded_open_sessions(lake_market, request, first, last)
            if not discarded:
                raise AppBuilderError("确认区间须以可证开市日为边界且确实舍弃开市日。")
            selected = self._assess_lake_coverage(
                lake_market,
                version_id=version_id,
                primary_dataset=primary_dataset,
                runtime=runtime,
                request=replace(
                    request,
                    start_date=first,
                    end_date=last,
                    confirmed_window=None,
                ),
            )
            return replace(selected, discarded_sessions=discarded)

        selected = self._assess_lake_coverage(
            lake_market,
            version_id=version_id,
            primary_dataset=primary_dataset,
            runtime=runtime,
            request=request,
        )
        if include_alternatives and not selected.eligible:
            return replace(
                selected,
                suggested_window=self._suggest_shorter_window(
                    lake_market,
                    version_id=version_id,
                    primary_dataset=primary_dataset,
                    runtime=runtime,
                    request=request,
                    coverage=selected,
                ),
            )
        return selected

    def _discarded_open_sessions(
        self,
        lake_market: LakeMarketReader,
        request: BacktestPublicationRequest,
        first: date,
        last: date,
    ) -> tuple[str, ...]:
        start, end = request.start_date, request.end_date
        if start is None or end is None:
            return ()
        days = [d.isoformat() for d in lake_market.open_trading_dates(start, end)]
        start_key, end_key = first.isoformat(), last.isoformat()
        if start_key not in days or end_key not in days:
            return ()
        return tuple(day for day in days if day < start_key or day > end_key)

    def _suggest_shorter_window(
        self,
        lake_market: LakeMarketReader,
        *,
        version_id: str,
        primary_dataset: str,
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
        candidate = self._assess_lake_coverage(
            lake_market,
            version_id=version_id,
            primary_dataset=primary_dataset,
            runtime=runtime,
            request=replace(request, start_date=first, end_date=last),
        )
        eff_first, eff_last = (
            candidate.effective_start_date,
            candidate.effective_end_date,
        )
        if not candidate.eligible or eff_first is None or eff_last is None:
            return None
        try:
            discarded = self._discarded_open_sessions(
                lake_market, request, eff_first, eff_last
            )
        except (AppBuilderError, ValueError):
            return None
        return (
            BacktestWindowSuggestion(eff_first, eff_last, discarded)
            if discarded
            else None
        )

    def _assess_lake_coverage(
        self,
        lake_market: LakeMarketReader,
        *,
        version_id: str,
        primary_dataset: str,
        runtime: PublishedStrategyRuntime,
        request: BacktestPublicationRequest,
    ) -> BacktestPublicationCoverage:
        store = lake_market.control_store
        frequency = ordinary_rebalance_frequency(
            runtime.record, runtime.spec, runtime.effective_parameters
        )
        cal_min, cal_max = store.calendar_bounds()
        primary_wm = store.get_watermark(primary_dataset)
        if (
            primary_wm is None
            or primary_wm.status == "failed"
            or primary_wm.row_count <= 0
            or primary_wm.latest_business_date is None
            or cal_min is None
            or cal_max is None
        ):
            raise AppQueryError(_missing_canonical_message(runtime.spec.universe))

        latest_date = primary_wm.latest_business_date
        data_min, _data_max = _primary_dataset_bounds(
            lake_market,
            primary_dataset=primary_dataset,
            through=latest_date,
            start_date=request.start_date,
            end_date=request.end_date,
            scope_key=runtime.spec.universe,
        )
        missing = _missing_lake_datasets(
            store, primary_dataset=primary_dataset, runtime=runtime
        )
        coverage = BacktestPublicationCoverage(
            data_version_id=version_id,
            rebalance_freq=frequency,
            scope_key=runtime.spec.universe,
            start_date=None,
            end_date=latest_date,
            preview_only=request.preview and runtime.spec.asset_class == "stock",
        )
        if missing:
            deduped = tuple(dict.fromkeys(missing))
            return replace(
                coverage,
                missing_datasets=deduped,
                reason="Lake v2 缺少必需数据集: " + ", ".join(deduped),
            )

        warmup = max(_compute_max_lookback(runtime.compiled_expressions), 5)
        through = min(latest_date, cal_max - _BACKTEST_CALENDAR_BUFFER)
        if through < max(cal_min, data_min):
            return replace(
                coverage,
                end_date=through,
                warmup_sessions=warmup,
                reason="交易日历不足以满足 T+1 结算缓冲。",
            )

        open_days = lake_market.open_trading_dates(cal_min, cal_max)
        first_eligible = _find_first_eligible_date(
            open_days, through=through, warmup=warmup, data_start=data_min
        )
        coverage = replace(
            coverage,
            start_date=first_eligible,
            end_date=through,
            warmup_sessions=warmup,
        )
        if first_eligible is None:
            return replace(coverage, reason="可用历史区间不足以满足预热窗口。")

        def _membership_intervals(start_s: str, end_s: str) -> list[dict[str, object]]:
            _, _, intervals = self._resolve_lake_scoped_roster(
                lake_market=lake_market,
                runtime=runtime,
                asset_class="stock",
                history_start=start_s,
                end_date=end_s,
            )
            return intervals

        return _evaluate_lake_window(
            lake_market,
            coverage=coverage,
            runtime=runtime,
            request=request,
            first_eligible=first_eligible,
            resolve_membership_intervals=_membership_intervals,
        )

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
        """Assemble complete Data Layer v2 + QueryClock backtest runtime."""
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
            or self._lake_market is None
            or self._evidence_layout is None
        ):
            raise AppBuilderError(
                "backtest requires durable run, LakeMarketReader, and evidence services"
            )
        evidence_layout = self._evidence_layout
        lake_market = self._lake_market

        if config.resume_from_run_id:
            config = replace(
                config,
                engine_version=self._resumed_engine_version(config.resume_from_run_id),
            )
        prior = self._artifact_service.get_artifact(
            f"{config.run_id}:historical_inputs"
        )
        if prior is not None and not replay_frozen_inputs:
            raise AppBuilderError(
                "historical inputs already frozen; create a new run to refresh evidence"
            )
        config = replace(
            config,
            engine_version=(
                _frozen_engine_version(prior)
                if prior is not None
                else config.engine_version
            ),
        )

        asset_class: Literal["stock", "etf"] = (
            "etf" if strategy_runtime.spec.asset_class == "etf" else "stock"
        )
        primary_dataset = "etf_daily" if asset_class == "etf" else "equity_daily"
        requested_version = self._requested_version(
            config, strategy_runtime, prior, evidence_layout, replay_frozen_inputs
        )
        version_id = requested_version or lake_market.version_id(primary_dataset)
        try:
            assert_lake_version_usable(lake_market, version_id)
        except AppError as exc:
            raise AppBuilderError(str(exc)) from exc

        config = replace(
            config,
            data_catalog_identities=tuple(
                dict.fromkeys((*config.data_catalog_identities, version_id))
            ),
        )
        frozen_at = datetime.now(UTC)
        evidence: dict[str, object] = {
            "purpose": "historical_reconstruction"
            if config.historical_reconstruction
            else "ordinary_backtest",
            "input_status": "blocked",
            "strategy_version": strategy_runtime.record.version,
            "code_version": config.code_version,
            "spec_hash": strategy_runtime.spec_hash,
            "parameter_hash": strategy_runtime.parameter_hash,
            "rebalance_freq": frequency,
            "frozen_at": frozen_at.isoformat(),
            "data_version_id": version_id,
            "engine_version": config.engine_version,
            "start_date": config.start_date,
            "end_date": config.end_date,
            "source": source,
            "members": [],
        }
        roster_records: list[dict[str, object]] = []
        membership_intervals: list[dict[str, object]] = []
        participation_frame: pl.DataFrame | None = None
        try:
            runtime, meta, roster_records, membership_intervals, participation_frame = (
                self._build_lake_runtime(
                    config=config,
                    runtime=strategy_runtime,
                    asset_class=asset_class,
                    version_id=version_id,
                    fee_model=fee_model,
                    slippage_model=slippage_model,
                    allow_experimental_data=allow_experimental_data,
                )
            )
            evidence.update(meta)
            evidence["input_status"] = "ready"
            return runtime
        except (AppError, ValueError, OSError, pl.exceptions.PolarsError) as exc:
            evidence["reason"] = str(exc)
            raise
        finally:
            if prior is None:
                evidence_directory = evidence_layout.artifact_dir(
                    config.run_id, "historical_inputs"
                )
                empty_participation = pl.DataFrame(
                    schema=dict.fromkeys(_PARTICIPATION_EVIDENCE_COLUMNS, pl.String)
                )
                evidence["evidence_files"] = save_historical_inputs_files(
                    evidence_directory,
                    roster=roster_records,
                    membership_intervals=membership_intervals,
                    participation=(
                        participation_frame
                        if participation_frame is not None
                        else empty_participation
                    ),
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
                        created_at=frozen_at.isoformat(),
                    )
                )

    def _requested_version(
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
            if identity.startswith(("lake-v2:", "canonical:lake-v2:"))
        ]
        if len(versions) > 1:
            raise AppBuilderError("one Lake v2 data version is required per run")
        if config.resume_from_run_id:
            versions = [self._resume_version(config, runtime, versions)]
        if prior is not None:
            return _verified_replay_version(layout, prior, config, runtime, versions)
        if replay_frozen_inputs and not versions:
            raise AppBuilderError("Backtest takeover requires a fixed Lake v2 version")
        return versions[0] if versions else None

    def _resumed_engine_version(self, parent_run_id: str) -> str:
        service = self._artifact_service
        if service is None:
            raise AppBuilderError("resume requires durable artifact evidence")
        original = service.get_artifact(f"{parent_run_id}:historical_inputs")
        if original is None:
            raise AppBuilderError(
                "resume requires verified original inputs and checkpoint"
            )
        return _frozen_engine_version(original)

    def _resume_version(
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
            raise AppBuilderError("resume requires the original Lake v2 data version")
        return version

    def _resolve_universe_membership(
        self,
        runtime: PublishedStrategyRuntime,
        *,
        start_date: str,
        end_date: str,
    ) -> dict[int, list[tuple[str, str | None]]] | None:
        universe_id = runtime.spec.universe
        if not universe_id or universe_id in FULL_MARKET_UNIVERSES:
            return None
        try:
            history = self._metadata_service.universe.get_constituent_history(
                universe_id
            )
        except (RuntimeError, ValueError, LookupError) as exc:
            raise AppBuilderError(
                f"failed to resolve custom universe {universe_id!r}: {exc}"
            ) from exc

        intervals_by_id: dict[int, list[tuple[str, str | None]]] = {}
        for record in history:
            raw_iid = record.get("instrument_id")
            raw_from = record.get("effective_from")
            raw_to = record.get("effective_to")
            if raw_iid is None or raw_from is None:
                continue
            eff_from = (
                raw_from.isoformat()
                if isinstance(raw_from, date)
                else str(raw_from)[:10]
            )
            eff_to = (
                None
                if raw_to is None
                else (
                    raw_to.isoformat() if isinstance(raw_to, date) else str(raw_to)[:10]
                )
            )
            if eff_to is not None and eff_to <= eff_from:
                continue
            if eff_from > end_date or (eff_to is not None and eff_to <= start_date):
                continue
            intervals_by_id.setdefault(int(raw_iid), []).append((eff_from, eff_to))

        if not intervals_by_id:
            raise AppBuilderError(
                f"custom universe {universe_id!r} has no constituents in "
                + f"{start_date}..{end_date}"
            )
        for intervals in intervals_by_id.values():
            intervals.sort(key=lambda iv: (iv[0], iv[1] or "9999-12-31"))
        return intervals_by_id

    def _resolve_lake_scoped_roster(
        self,
        *,
        lake_market: LakeMarketReader,
        runtime: PublishedStrategyRuntime,
        asset_class: Literal["stock", "etf"],
        history_start: str,
        end_date: str,
    ) -> tuple[
        list[InstrumentMasterRow],
        list[dict[str, object]],
        list[dict[str, object]],
    ]:
        membership_by_id = self._resolve_universe_membership(
            runtime, start_date=history_start, end_date=end_date
        )
        scoped_ids = sorted(membership_by_id) if membership_by_id is not None else None
        raw_roster_rows = resolve_lake_roster(
            lake_market,
            asset_class=asset_class,
            start=date.fromisoformat(history_start),
            end=date.fromisoformat(end_date),
            instrument_ids=scoped_ids,
        )
        roster_rows, participation_roster, membership_intervals = (
            _intersect_universe_roster(
                raw_roster_rows,
                membership_by_id,
                start_date=history_start,
                end_date=end_date,
            )
        )
        if not roster_rows:
            raise AppBuilderError(
                f"custom universe {runtime.spec.universe!r} has no active "
                + f"{asset_class} constituents in {history_start}..{end_date}"
            )
        return roster_rows, participation_roster, membership_intervals

    def _load_lake_runtime_overlays(
        self,
        *,
        lake_market: LakeMarketReader,
        asset_class: Literal["stock", "etf"],
        clock: QueryClock,
        window: tuple[date, date],
        id_map: dict[str, InstrumentId],
        universe_ids: list[int],
    ) -> tuple[pl.DataFrame | None, pl.DataFrame | None, pl.DataFrame | None]:
        data_start_d, end_d = window
        if asset_class == "etf":
            etf_ref = load_lake_etf_reference(
                lake_market,
                id_map=id_map,
                instrument_ids=universe_ids,
            )
            return None, None, etf_ref
        stock_status = load_lake_stock_status(
            lake_market,
            clock=clock,
            start=data_start_d,
            end=end_d,
            instrument_ids=universe_ids,
        )
        announced_halts = load_lake_announced_halts(
            lake_market,
            clock=clock,
            start=data_start_d,
            end=end_d,
            instrument_ids=universe_ids,
        )
        return stock_status, announced_halts, None

    def _load_lake_corporate_actions(
        self,
        *,
        lake_market: LakeMarketReader,
        asset_class: Literal["stock", "etf"],
        clock: QueryClock,
        window: tuple[date, date],
        id_map: dict[str, InstrumentId],
        universe_ids: list[int],
        simplified: bool = False,
    ) -> tuple[
        tuple[Distribution, ...],
        tuple[ShareConversion, ...],
        ShareConversionsSourceMeta | None,
    ]:
        if simplified:
            return (), (), None
        start_d, end_d = window
        dividends = load_lake_cash_dividends(
            lake_market,
            asset_class=asset_class,
            clock=clock,
            start=start_d,
            end=end_d,
            instrument_ids=universe_ids,
        )
        if asset_class != "etf":
            return dividends, (), None
        conversions, conversions_meta = load_lake_etf_share_conversions(
            lake_market,
            clock=clock,
            start=start_d,
            end=end_d,
            id_map=id_map,
        )
        return dividends, conversions, conversions_meta

    def _build_lake_brokerage(
        self,
        *,
        config: BacktestCatalogRequestConfig,
        rule_provider: InMemoryRuleProvider,
        settlement_days: tuple[str, ...],
        fee_model: FeeModel,
        slippage_model: SlippageModel,
        actions: tuple[tuple[Distribution, ...], tuple[ShareConversion, ...]],
    ) -> BacktestBrokerage:
        dividends, conversions = actions
        account_state = _load_account_state(config)
        settlement_state = _load_settlement_state(config)
        runtime_state = _load_runtime_state(config)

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
                dividends=dividends,
                conversions=conversions,
            ),
            order_book=_build_order_book(runtime_state),
            model=BrokerageModel(
                fill_model=_build_fill_model(config),
                fee_model=fee_model,
                slippage_model=slippage_model,
                settlement_model=AShareSettlementModel(
                    trading_calendar=settlement_days
                ),
            ),
            rules_getter=rules_getter,
            record_execution_gaps=True,
        )
        if settlement_state is not None:
            brokerage.restore_settlement_state(settlement_state)
        return brokerage

    def _build_lake_runtime(
        self,
        *,
        config: BacktestCatalogRequestConfig,
        runtime: PublishedStrategyRuntime,
        asset_class: Literal["stock", "etf"],
        version_id: str,
        fee_model: FeeModel | None,
        slippage_model: SlippageModel | None,
        allow_experimental_data: bool,
    ) -> tuple[
        PublishedBacktestRuntime,
        dict[str, object],
        list[dict[str, object]],
        list[dict[str, object]],
        pl.DataFrame,
    ]:
        assert_strategy_runtime_data_allowed(
            runtime.spec,
            allow_experimental_data=allow_experimental_data,
            context="lake-v2 backtest",
        )
        lake_market = self._require_lake_market()
        resolved_fee_model = fee_model or AShareFeeModel()
        resolved_slippage = slippage_model or build_slippage_model(
            CostConfig(
                slippage_bps=runtime.spec.execution.cost_model.slippage_bps,
                impact_model=runtime.spec.execution.cost_model.impact_model,
                price_mode=config.price_mode,
            )
        )
        account_state = _load_account_state(config)
        runtime_state = _load_runtime_state(config)

        history_start = (
            runtime_state.rebalance_calendar_start
            if config.resume_from_run_id
            and runtime_state
            and runtime_state.rebalance_calendar_start
            else config.start_date
        )
        if history_start > config.start_date:
            raise AppBuilderError("checkpoint calendar starts after the resumed window")

        start_d = date.fromisoformat(history_start)
        end_d = date.fromisoformat(config.end_date)
        clock = QueryClock.post_close(end_d)

        roster_rows, participation_roster, membership_intervals = (
            self._resolve_lake_scoped_roster(
                lake_market=lake_market,
                runtime=runtime,
                asset_class=asset_class,
                history_start=history_start,
                end_date=config.end_date,
            )
        )
        universe_ids = sorted(row.instrument_id for row in roster_rows)
        _validate_resume_pool(universe_ids, account_state, runtime_state)

        resolution = ResolutionResult(
            tickers=tuple(row.ts_code for row in roster_rows),
            id_map={
                row.ts_code: InstrumentId(row.instrument_id) for row in roster_rows
            },
            display_map={
                InstrumentId(row.instrument_id): f"{row.ticker}.{row.exchange}"
                for row in roster_rows
            },
        )
        benchmark_id, benchmark_ticker = resolve_lake_benchmark(
            lake_market, runtime.spec.benchmark, config.benchmark_id
        )

        max_lookback = _compute_max_lookback(runtime.compiled_expressions)
        warmup = max(max_lookback, 5)
        data_start_date = _resolve_lake_warmup_start(
            lake_market, start_d, warmup=warmup, lag_days=config.knowledge_lag_days
        )
        calendar_end = (end_d + _BACKTEST_CALENDAR_BUFFER).isoformat()

        data_start_d = date.fromisoformat(data_start_date)
        stock_status, announced_halts, etf_reference = self._load_lake_runtime_overlays(
            lake_market=lake_market,
            asset_class=asset_class,
            clock=clock,
            window=(data_start_d, end_d),
            id_map=resolution.id_map,
            universe_ids=universe_ids,
        )
        provider = LakeBacktestDataProvider(
            lake_market=lake_market,
            asset_class=asset_class,
            clock=clock,
            id_map=resolution.id_map,
            benchmark_ticker=benchmark_ticker,
            benchmark_id=benchmark_id,
            default_adj=(
                AdjType.HFQ if config.simplified_corporate_actions else AdjType.NONE
            ),
        )
        if stock_status is not None:
            provider.bind_stock_status(
                stock_status,
                roster_bounds={
                    row.instrument_id: (row.list_date, row.delist_date)
                    for row in roster_rows
                },
            )
        planned_sessions, decision_dates = _resolve_planned_sessions(
            provider, config=config, history_start=history_start
        )

        trading_days = provider.get_schedule(data_start_date, config.end_date)[
            "trade_date"
        ].to_list()
        participation, rule_provider, market_transform, validated_facts = (
            _build_lake_participation_and_rules(
                provider=provider,
                roster_rows=roster_rows,
                participation_roster=participation_roster,
                resolution=resolution,
                ctx=_LakeParticipationContext(
                    asset_class=asset_class,
                    start_date=config.start_date,
                    history_start=history_start,
                    data_start_date=data_start_date,
                    end_date=config.end_date,
                    trading_days=trading_days,
                    max_lookback=max_lookback,
                    knowledge_lag_days=config.knowledge_lag_days,
                    commission_rate=runtime.spec.execution.cost_model.commission_rate,
                    etf_reference=etf_reference,
                    stock_status=stock_status,
                    announced_halts=announced_halts,
                ),
            )
        )

        report_only_benchmark = (
            benchmark_id is not None
            and config.benchmark_id is None
            and config.research_snapshot_id is None
            and not config.context_input_refs
            and uses_only_stock_momentum(runtime)
        )
        snapshot_providers = SnapshotProviders(
            fundamental=(
                provider.fundamental_snapshot
                if financial_dependencies(runtime.compiled_expressions)
                else None
            ),
            classification=(
                provider.classification_snapshot
                if requires_classification(runtime)
                else None
            ),
            market=market_transform,
            require_source_snapshot_lineage=True,
            participation=participation,
            execution_calendar_end=calendar_end,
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
        settlement_days = _settlement_calendar(provider, config)

        dividends, conversions, conversions_meta = self._load_lake_corporate_actions(
            lake_market=lake_market,
            asset_class=asset_class,
            clock=clock,
            window=(date.fromisoformat(config.start_date), end_d),
            id_map=resolution.id_map,
            universe_ids=universe_ids,
            simplified=config.simplified_corporate_actions,
        )
        brokerage = self._build_lake_brokerage(
            config=config,
            rule_provider=rule_provider,
            settlement_days=settlement_days,
            fee_model=resolved_fee_model,
            slippage_model=resolved_slippage,
            actions=(dividends, conversions),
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
        resolved_config = replace(
            resolved_config,
            sample_pool={
                "universe_id": runtime.spec.universe,
                "name": runtime.spec.universe,
                "source_ref": f"lake_v2:{version_id}",
                "description": (
                    f"Data Layer v2 ({version_id}) "
                    f"QueryClock={clock.to_cache_key()} 回测。"
                ),
            },
        )
        primary_dataset = "etf_daily" if asset_class == "etf" else "equity_daily"
        sources = _build_lake_sources(
            lake_market,
            primary_dataset=primary_dataset,
            asset_class=asset_class,
            runtime=runtime,
            benchmark_id=benchmark_id,
            window=(data_start_date, config.end_date),
            conversions_meta=conversions_meta,
        )
        meta: dict[str, object] = {
            "effective_start_date": planned_sessions[0],
            "effective_end_date": planned_sessions[-1],
            "decision_dates": list(decision_dates),
            "planned_sessions": list(planned_sessions),
            "planned_trading_days": len(planned_sessions),
            "warmup_sessions": warmup,
            "warmup_start_date": data_start_date,
            "rebalance_calendar_start": planned_sessions[0],
            "members": list(resolution.tickers),
            "instrument_ids": list(universe_ids),
            "sources": sources,
            "query_clock": clock.to_cache_key(),
        }
        evidence_cols = [*_PARTICIPATION_EVIDENCE_COLUMNS, "execution_rule"]
        if "execution_gap" in participation.columns:
            evidence_cols.append("execution_gap")
        evidence_participation = participation.filter(
            pl.col("trade_date") >= config.start_date
        ).select(evidence_cols)

        def _validate_inputs() -> None:
            assert_lake_version_usable(lake_market, version_id)

        delisting_valuation = _build_lake_delisting_valuation(
            roster_rows=roster_rows,
            execution_facts=validated_facts,
        )

        roster_dicts = _roster_dicts(roster_rows)
        return (
            PublishedBacktestRuntime(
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
                display_map=resolution.display_map,
                fee_model=resolved_fee_model,
                config=resolved_config,
                compiled_expressions=runtime.compiled_expressions,
                rule_provider=rule_provider,
                slippage_model=resolved_slippage,
                validate_inputs=_validate_inputs,
                delisting_valuation=delisting_valuation,
            ),
            meta,
            roster_dicts,
            membership_intervals,
            evidence_participation,
        )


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
        lake_market: LakeMarketReader | None = None,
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
        self._lake_market = lake_market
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
            lake_market=self._lake_market,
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
            raise AppBuilderError(
                "StrategyRuntimeBuilder 未配置, 无法从 catalog 构造运行服务"
            )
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
            raise AppBuilderError(
                "BacktestRuntimeBuilder 未配置, 无法从 catalog 构造回测服务"
            )
        resolved_version = version
        if resolved_version is None:
            resolved_version = self._parse_catalog_version(config.strategy_version)
        if resolved_version is None or resolved_version <= 0:
            raise AppBuilderError(
                "Backtest catalog execution requires an exact positive catalog version"
            )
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
            resolved_options = replace(resolved_options, fee_model=runtime.fee_model)
        if resolved_options.display_map is None:
            resolved_options = replace(
                resolved_options, display_map=runtime.display_map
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

    def _build_input_assembler(
        self,
        config: StrategyRunServiceConfig,
    ) -> StrategyInputAssembler:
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
        if strategy_version == "":
            return None
        try:
            return int(strategy_version)
        except ValueError:
            return None
