"""
EngineLoop -- 回测引擎主循环.

V1 每日循环 (通过 TradingStep chain 编排):
  1. DataFetchStep: 账户快照 + 数据指纹 + 清除锁定
  2. RiskScanStep: PostTrade 风控扫描 + 锁管理
  3. StrategyStep: 策略 Pipeline -> TargetPortfolio (仅调仓日)
  4. PlanningStep: ExecutionPlanner -> ExecutionPlan (仅调仓日)
  5. PreTradeStep: PreTrade 校验 + 订单提交 (仅调仓日)
  6. ExecutionStep: 订单成交处理
  7. AuditStep: 审计记录 (账户快照 + 成交 + 已平仓交易)

Synchronizer 驱动主循环 — EngineLoop 不知道自己的模式（回测/实盘）。
EngineOptions / assemble_engine_result 已拆至 engine_steps.py。
"""

from __future__ import annotations

import json
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from typing import cast, overload

from ditto_execution.orders.model import Order
from ditto_execution.orders.ticket import OrderTicket
from ditto_execution.targets import TargetPortfolioLike
from ditto_execution.trade_builder import (
    FifoTradeBuilder,
    FlatToFlatTradeBuilder,
    TradeBuilder,
    TradeMatchingMethod,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.synchronizer import TimeSlice
from ditto_portfolio.accounting import AccountView, FillEvent
from ditto_risk.post_trade import CheckpointablePostTradeGuard
from ditto_strategy.alpha.models import TargetPortfolio
from ditto_strategy.alpha.pipeline import StrategyInputBundle

from ditto_backtest._checkpoint_codec import payload_mapping
from ditto_backtest.audit.records import DecisionCoverageRecord
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.config import EngineConfig, EngineMode
from ditto_backtest.data_feed import (
    ExecutionCalendarFeed,
    ProviderBackedDataFeed,
    Slice,
)
from ditto_backtest.engine_runtime import (
    EngineRuntimeCapture,
    capture_runtime_state,
    restore_runtime_collaborators,
    strategy_context_from_runtime,
)
from ditto_backtest.engine_steps import (
    EngineOptions,
    EngineResultAssemblyContext,
    StepDeps,
    assemble_engine_result,
    build_steps,
    is_rebalance_day,
)
from ditto_backtest.engine_support import (
    R4_CHECKPOINT_VERSION,
    EngineLoopDeps,
    canonical_json,
    normalize_engine_loop_deps,
)
from ditto_backtest.errors import SimulationError
from ditto_backtest.manifest import (
    RuleRefCollector,
    RunManifestInputEvidence,
    build_run_manifest,
)
from ditto_backtest.result import (
    BacktestAccountStateSnapshot,
    BacktestCheckpoint,
    BacktestFailureArtifact,
    BacktestRuntimeStateSnapshot,
    BacktestSettlementStateSnapshot,
    EngineResult,
)
from ditto_backtest.runtime_state import BacktestDelayedSignalSnapshot
from ditto_backtest.steps import (
    PlanningStep,
    PortfolioConstructionStep,
    StepContext,
    StepResult,
    StrategyStep,
    TradingStep,
)
from ditto_backtest.steps.input_bundle import build_input_bundle
from ditto_backtest.synchronizer import BacktestSynchronizer

__all__ = [
    "EngineConfig",
    "EngineLoop",
    "EngineLoopDeps",
    "EngineMode",
    "EngineOptions",
    "EngineResult",
    "assemble_engine_result",
]

# ---------------------------------------------------------------------------
# EngineLoop
# ---------------------------------------------------------------------------


def _unvalued_exposures(
    account: AccountView, time_slice: TimeSlice
) -> list[InstrumentId]:
    missing = time_slice.unavailable_marks
    held = {
        iid
        for iid in missing
        if iid in account.positions and account.positions[iid].quantity
    }
    affected_rights = {
        right.event.instrument_id
        for right in account.dividends.rights
        if right.quantity > 0
        and not right.accrued
        and right.event.ex_date.isoformat() == time_slice.time_context.trade_date
        and missing.get(right.event.instrument_id) == "unverified_corporate_action"
    }
    return sorted(held | affected_rights)


class EngineLoop:
    """
    回测引擎主循环 -- 通过 TradingStep chain 编排每日执行流程.

    实现 TradingLoop Protocol（结构化子类型）。

    Step Chain:
      DataFetchStep -> RiskScanStep -> StrategyStep -> PortfolioConstructionStep
      -> PlanningStep
      -> PreTradeStep -> ExecutionStep -> AuditStep

    Parameters
    ----------
        config: 引擎配置
        pipeline: 策略 Pipeline
        planner: 执行计划器
        brokerage: 经纪商 (构造时传入 rules_getter)
        pre_trade_check: 组合 PreTrade 校验
        data_feed: 市场数据源（保留：用于 get_slice 获取 benchmark_close 等）
        synchronizer: 时间同步器（Synchronizer 驱动主循环）
        options: 可选组件 (费率模型、规则提供者、风控、审计、事件总线)

    """

    @overload
    def __init__(self, config: EngineConfig, deps: EngineLoopDeps) -> None: ...

    @overload
    def __init__(self, config: EngineConfig, **legacy_ports: object) -> None: ...

    def __init__(
        self,
        config: EngineConfig,
        deps: object | None = None,
        *legacy_args: object,
        **legacy_ports: object,
    ) -> None:
        loop_deps = normalize_engine_loop_deps(deps, legacy_args, legacy_ports)
        self._config = config
        self._pipeline = loop_deps.pipeline
        self._planner = loop_deps.planner
        self._brokerage = loop_deps.brokerage
        self._pre_trade_check = loop_deps.pre_trade_check
        self._data_feed = loop_deps.data_feed
        self._synchronizer = loop_deps.synchronizer
        self._init_options(loop_deps.options)
        self._init_state(config)
        self._trade_builder = self._create_trade_builder(config)
        restore_runtime_collaborators(
            self._restore_runtime_state,
            planner=self._planner,
            brokerage=self._brokerage,
            trade_builder=self._trade_builder,
            audit_collector=self._audit_collector,
        )
        self._recorded_trade_ids = self._restored_trade_ids()
        self._restore_post_trade_guard()
        self._restore_continuous_risk_state()
        self._steps = self._build_steps()

    # -- R1: __init__ helpers --------------------------------------------------

    @staticmethod
    def _create_trade_builder(config: EngineConfig) -> TradeBuilder:
        """根据 config.trade_matching 创建成交匹配器。"""
        if config.trade_matching == TradeMatchingMethod.FLAT_TO_FLAT:
            return FlatToFlatTradeBuilder()
        return FifoTradeBuilder()

    def _restored_trade_ids(self) -> set[str]:
        """Seed audit de-duplication from restored closed-trade history."""
        if (
            self._audit_collector is None
            or self._restore_runtime_state is None
            or self._restore_runtime_state.audit_state_json is None
        ):
            return set()
        trades = self._audit_collector.get_closed_trades()
        return {trade.trade_id for trade in trades}

    def _init_options(self, options: EngineOptions) -> None:
        """从 EngineOptions 初始化可选组件引用。"""
        self._fee_model = options.fee_model
        self._rule_provider = options.rule_provider
        self._post_trade_guard = options.post_trade_guard
        self._audit_collector = options.audit_collector
        self._event_bus = options.event_bus
        self._input_bundle_builder = options.input_bundle_builder
        self._portfolio_constructor = options.portfolio_constructor
        self._risk_runtime = options.risk_runtime
        self._random_seed = options.random_seed
        self._should_stop = options.should_stop
        self._on_progress = options.on_progress
        self._on_stage = options.on_stage
        self._on_checkpoint = options.on_checkpoint
        self._checkpoint_interval_days = options.checkpoint_interval_days
        self._restore_runtime_state = options.restore_runtime_state
        self._on_step_complete = options.on_step_complete
        self._logger = options.logger

    def _init_state(self, config: EngineConfig) -> None:
        """初始化跨日可变状态。"""
        self._fills: list[FillEvent] = []
        self._orders: list[Order] = []
        self._failure_artifacts: list[BacktestFailureArtifact] = []
        self._strategy_context = strategy_context_from_runtime(
            self._restore_runtime_state,
        )
        self._execution_delay = config.execution_delay
        self._signal_queue: deque[tuple[TargetPortfolioLike, str | None]] = deque()
        self._execution_calendar: tuple[str, ...] = ()
        self._execution_day_index: dict[str, int] = {}
        self._rule_ref_collector = RuleRefCollector(logger=self._logger)
        self._trading_days: tuple[str, ...] = ()
        self._trading_day_index: dict[str, int] = {}
        self._input_instruments: set[InstrumentId] = set()
        self._bar_fingerprints: dict[InstrumentId, list[tuple[str, float]]] = {}
        self._source_snapshot_ids: dict[InstrumentId, set[str]] = {}
        self._portfolio_construction_evidence_json = (
            self._restore_runtime_state.portfolio_construction_evidence_json
            if self._restore_runtime_state is not None
            and self._restore_runtime_state.portfolio_construction_evidence_json
            is not None
            else "{}"
        )
        self._last_checkpoint: BacktestCheckpoint | None = None
        self._decision_coverage: list[DecisionCoverageRecord] = []
        self._validate_restored_state_components()

    def _validate_restored_state_components(self) -> None:
        state = self._restore_runtime_state
        if state is None:
            return
        constructor = self._portfolio_constructor is not None
        runtime = self._risk_runtime is not None
        if state.runtime_state_version != R4_CHECKPOINT_VERSION:
            if constructor or runtime:
                raise ValueError("R4 capabilities require a V3 checkpoint")
            return
        if constructor != (
            state.portfolio_construction_evidence_json not in (None, "null")
        ):
            raise ValueError("checkpoint requires the original portfolio constructor")
        if runtime != (state.risk_state_json not in (None, "null")):
            raise ValueError("checkpoint requires the original risk runtime")

    def _restore_continuous_risk_state(self) -> None:
        """Restore risk-owned state after authoritative accounting is available."""
        if self._risk_runtime is None or self._restore_runtime_state is None:
            return
        risk_state_json = self._restore_runtime_state.risk_state_json
        if risk_state_json is None:
            raise ValueError("R4 checkpoint risk state is missing")
        self._risk_runtime.restore_state_json(
            risk_state_json,
            self._brokerage.get_account(),
        )

    def _restore_post_trade_guard(self) -> None:
        if self._restore_runtime_state is None:
            return
        saved = self._restore_runtime_state.post_trade_guard_state_json
        if saved is None and self._post_trade_guard is None:
            return
        if saved is None or not isinstance(
            self._post_trade_guard, CheckpointablePostTradeGuard
        ):
            raise ValueError(
                "checkpoint requires the original restorable post-trade guard"
            )
        self._post_trade_guard.restore_checkpoint_state(
            payload_mapping(json.loads(saved))
        )

    def _restore_delayed_signals(self) -> None:
        """Restore delayed signal queue from checkpoint runtime state."""
        runtime_state = self._restore_runtime_state
        if runtime_state is None:
            return
        if not self._execution_delay or not self._execution_calendar:
            return
        for signal in runtime_state.delayed_signals:
            due_session = signal.due_session
            if signal.trade_date in self._execution_day_index:
                resolved = self._delayed_due_session(signal.trade_date)
                if (
                    due_session is not None
                    and resolved is not None
                    and due_session != resolved
                ):
                    raise SimulationError(
                        "delayed target differs from its original due session"
                    )
                due_session = due_session or resolved
            elif due_session is None:
                if (
                    self._execution_delay == 1
                    and signal.trade_date < self._execution_calendar[0]
                ):
                    # Legacy one-session checkpoints can predate the retained
                    # calendar. The resume entry validates its next session.
                    due_session = self._execution_calendar[0]
                else:
                    raise SimulationError(
                        "delayed target lacks its original trading session"
                    )
            if (
                due_session is not None
                and self._execution_calendar[0]
                <= due_session
                <= self._execution_calendar[-1]
                and due_session not in self._execution_day_index
            ):
                raise SimulationError(
                    "delayed target due session is absent from the calendar"
                )
            self._signal_queue.append(
                (
                    TargetPortfolio(
                        trade_date=signal.trade_date,
                        strategy_id=signal.strategy_id,
                        run_id=signal.run_id,
                        positions={
                            weight.instrument_id: weight.target_weight
                            for weight in signal.positions
                        },
                        cash_target=signal.cash_target,
                    ),
                    due_session,
                )
            )

    def _build_steps(self) -> tuple[TradingStep, ...]:
        """构建 TradingStep chain — 委托给 engine_steps.build_steps。"""
        has_refs = (
            isinstance(self._data_feed, ProviderBackedDataFeed)
            and self._data_feed.records_input_refs
            and isinstance(self._synchronizer, BacktestSynchronizer)
            and self._synchronizer.uses_feed(self._data_feed)
        )
        return build_steps(
            StepDeps(
                config=self._config,
                pipeline=self._pipeline,
                planner=self._planner,
                brokerage=self._brokerage,
                pre_trade_check=self._pre_trade_check,
                clock=self._synchronizer.clock(),
                fee_model=self._fee_model,
                rule_provider=self._rule_provider,
                post_trade_guard=self._post_trade_guard,
                audit_collector=self._audit_collector,
                event_bus=self._event_bus,
                input_bundle_builder=self._input_bundle_builder,
                portfolio_constructor=self._portfolio_constructor,
                risk_runtime=self._risk_runtime,
                strategy_context=self._strategy_context,
                input_instruments=self._input_instruments,
                bar_fingerprints=None if has_refs else self._bar_fingerprints,
                source_snapshot_ids=None if has_refs else self._source_snapshot_ids,
                rule_ref_collector=self._rule_ref_collector,
                trade_builder=self._trade_builder,
                recorded_trade_ids=self._recorded_trade_ids,
                build_input_bundle_fn=self._build_input_bundle,
            ),
        )

    # -- public ---------------------------------------------------------------

    def _emit_stage(self, stage: str, progress_pct: float) -> None:
        """Emit optional staged progress update without blocking execution."""
        if self._on_stage is not None:
            self._on_stage(stage, progress_pct)

    def run(self) -> EngineResult:
        """
        执行完整回测.

        通过 Synchronizer 驱动主循环，逐日执行策略决策和订单处理.
        """
        run_id = self._config.strategy_run_id or uuid.uuid4().hex[:8]
        self._emit_stage("loading_data", 0.0)
        trading_days = self._build_trading_days()
        start = trading_days[0] if trading_days else self._config.start_date
        end = trading_days[-1] if trading_days else self._config.end_date

        self._emit_stage("simulating_days", 0.0)
        skipped, cancelled = self._run_main_loop(run_id, trading_days)
        self._emit_stage("simulating_days", 100.0)
        valuation_failure = next(
            (
                f
                for f in self._failure_artifacts
                if f.failure_code == "held_valuation_missing"
            ),
            None,
        )
        if valuation_failure is not None:
            if self._last_checkpoint is None:
                raise SimulationError(valuation_failure.message)
            end = self._last_checkpoint.completed_trade_date
        account_view = self._brokerage.get_account()
        if not cancelled and valuation_failure is None:
            self._flush_open_trades()
        # Keep open matching state in delayed-run checkpoints. The report can
        # show its open trades independently of the checkpoint used to continue.
        if not self._execution_delay:
            self._refresh_final_checkpoint(account_view)

        manifest = build_run_manifest(
            run_id=run_id,
            config=self._config,
            spec_hash=self._config.spec_hash,
            input_evidence=RunManifestInputEvidence(
                input_instruments=self._input_instruments,
                bar_fingerprints=self._bar_fingerprints,
                source_snapshot_ids=self._source_snapshot_ids,
                consumed_inputs=(
                    self._data_feed.consumed_input_refs()
                    if isinstance(self._data_feed, ProviderBackedDataFeed)
                    else ()
                ),
            ),
            rule_refs=self._rule_ref_collector.rule_refs,
            random_seed=self._random_seed,
        )
        return assemble_engine_result(
            EngineResultAssemblyContext(
                run_id=run_id,
                start=start,
                end=end,
                account_view=account_view,
                manifest=manifest,
                fills=self._fills,
                orders=self._orders,
                skipped=skipped,
                failure_artifacts=self._failure_artifacts,
                cancelled=cancelled,
                last_checkpoint=self._last_checkpoint,
                strategy_decision_dates=tuple(
                    row.trade_date for row in self._decision_coverage
                ),
                decision_coverage=tuple(self._decision_coverage),
            )
        )

    # -- R2: run helpers ------------------------------------------------------

    def _build_trading_days(self) -> list[str]:
        """构建 trading_days 索引 — 用于 is_rebalance_day() 计算。"""
        days = self._data_feed.trading_days()
        if self._execution_delay:
            self._execution_calendar = (
                self._data_feed.execution_calendar()
                if isinstance(self._data_feed, ExecutionCalendarFeed)
                else tuple(days)
            )
            self._execution_day_index = {
                day: i for i, day in enumerate(self._execution_calendar)
            }
            if any(day not in self._execution_day_index for day in days):
                raise SimulationError(
                    "execution window is missing bound calendar sessions"
                )
            self._restore_delayed_signals()
        calendar_start = self._config.start_date
        if (
            self._restore_runtime_state is not None
            and self._restore_runtime_state.rebalance_calendar_start is not None
        ):
            calendar_start = self._restore_runtime_state.rebalance_calendar_start
        # Resumed runs retain their original frequency/fold phase. Fresh runs
        # still treat the configured start as the first rebalance boundary.
        calendar = self._execution_calendar or days
        self._trading_days = tuple(
            day for day in calendar if calendar_start <= day <= self._config.end_date
        )
        self._trading_day_index = {d: i for i, d in enumerate(self._trading_days)}
        return [
            d for d in days if self._config.start_date <= d <= self._config.end_date
        ]

    def _disputed_registered_holdings(self, day: str) -> set[InstrumentId]:
        if not isinstance(self._data_feed, ProviderBackedDataFeed):
            return set()
        records = self._data_feed.disputed_cash_records(day)
        if not records:
            return set()
        # Restored daily close snapshots carry the pre-resume ownership history.
        history = (
            dict(self._audit_collector.get_daily_snapshots())
            if self._audit_collector
            else {}
        )
        missing: set[InstrumentId] = set()
        for iid, record in records:
            if record < self._trading_days[0]:
                continue
            closing = history.get(record)
            if closing is None or (
                iid in closing.positions and closing.positions[iid].quantity > 0
            ):
                missing.add(iid)
        return missing

    def _missing_valuation(self, time_slice: TimeSlice) -> set[InstrumentId]:
        day = time_slice.time_context.trade_date
        missing = self._disputed_registered_holdings(day)
        if time_slice.unavailable_marks:
            missing.update(
                _unvalued_exposures(self._brokerage.get_account(), time_slice)
            )
        if isinstance(self._brokerage, BacktestBrokerage):
            missing.update(
                self._brokerage.paid_valuations_due(day) - time_slice.bars.keys()
            )
        return missing

    def _run_main_loop(
        self,
        run_id: str,
        trading_days: list[str],
    ) -> tuple[list[str], bool]:
        """执行主循环 — 返回 (skipped_dates, cancelled)。"""
        skipped: list[str] = []
        cancelled = False
        completed_days = 0
        total_days = len(trading_days)
        last_completed: str | None = None

        for time_slice in self._synchronizer.stream():
            trade_date = time_slice.time_context.trade_date
            if trade_date > self._config.end_date:
                break
            self._synchronizer.clock().advance_to(
                time_slice.time_context.decision_time,
            )
            if self._should_stop is not None and self._should_stop():
                cancelled = True
                if (
                    self._checkpoint_interval_days == 0
                    and last_completed is not None
                    and (
                        self._last_checkpoint is None
                        or self._last_checkpoint.completed_trade_date != last_completed
                    )
                ):
                    self._record_checkpoint(
                        run_id=run_id,
                        trade_date=last_completed,
                        completed_days=completed_days,
                        total_days=total_days,
                        force=True,
                    )
                break
            missing = self._missing_valuation(time_slice)
            if missing:
                self._failure_artifacts.append(
                    BacktestFailureArtifact(
                        trade_date=trade_date,
                        step_name="valuation",
                        failure_code="held_valuation_missing",
                        message=(
                            f"{trade_date} 持仓或已登记权益缺少可验证估值"
                            f" {sorted(missing)}。"
                            f"最后可信净值日 {last_completed or '无'}"
                        ),
                    )
                )
                if last_completed:
                    self._record_checkpoint(
                        run_id=run_id,
                        trade_date=last_completed,
                        completed_days=completed_days,
                        total_days=total_days,
                        force=True,
                    )
                break
            if not self._step(time_slice):
                skipped.append(trade_date)
            else:
                completed_days += 1
                last_completed = trade_date
                self._record_checkpoint(
                    run_id=run_id,
                    trade_date=trade_date,
                    completed_days=completed_days,
                    total_days=total_days,
                )
                if self._on_progress is not None:
                    self._on_progress(completed_days, total_days)

        if skipped:
            self._logger.warning(
                "Backtest step chain skipped trading days",
                event="backtest_days_skipped",
                skipped_count=len(skipped),
                skipped_dates=tuple(skipped),
            )
        return skipped, cancelled

    def _record_checkpoint(
        self,
        *,
        run_id: str,
        trade_date: str,
        completed_days: int,
        total_days: int,
        force: bool = False,
    ) -> None:
        """记录最后成功交易日的恢复 checkpoint。"""
        idx = self._trading_day_index.get(trade_date)
        resume_from = None
        if idx is not None and idx + 1 < len(self._trading_days):
            resume_from = self._trading_days[idx + 1]
        if not force and resume_from is not None:
            if self._checkpoint_interval_days == 0:
                return
            if (
                completed_days % self._checkpoint_interval_days != 0
                and completed_days != total_days - 1
            ):
                return

        account_view = self._brokerage.get_account()
        checkpoint = BacktestCheckpoint(
            run_id=run_id,
            strategy_id=self._config.strategy_id,
            completed_trade_date=trade_date,
            resume_from=resume_from,
            completed_days=completed_days,
            total_days=total_days,
            nav=account_view.nav,
            fill_count=len(self._fills),
            order_count=len(self._orders),
            account_state=BacktestAccountStateSnapshot.from_account_view(account_view),
            settlement_state=self._settlement_state_snapshot(),
            runtime_state=self._runtime_state_snapshot(),
        )
        self._last_checkpoint = checkpoint
        # The last execution day is not durable until terminal report and
        # artifacts commit. On a crash, the previously published
        # checkpoint remains a resumable boundary and the last day is replayed.
        if self._on_checkpoint is not None and checkpoint.can_resume:
            self._on_checkpoint(checkpoint)

    def _refresh_final_checkpoint(self, account_view: AccountView) -> None:
        """
        尾部 flush 后刷新仅供结果返回的 terminal checkpoint。

        terminal checkpoint 不通过 durable callback 发布：它出现在 report、
        artifact 和 attempt commit 之前，无法作为独立恢复提交。若此阶段崩溃，
        存储层继续保留上一个可恢复边界并确定性重放最后一个交易日。
        """
        checkpoint = self._last_checkpoint
        if checkpoint is None or checkpoint.resume_from is not None:
            return

        refreshed = replace(
            checkpoint,
            nav=account_view.nav,
            fill_count=len(self._fills),
            order_count=len(self._orders),
            account_state=BacktestAccountStateSnapshot.from_account_view(account_view),
            settlement_state=self._settlement_state_snapshot(),
            runtime_state=self._runtime_state_snapshot(),
        )
        if refreshed == checkpoint:
            return

        self._last_checkpoint = refreshed

    def _flush_open_trades(self) -> None:
        """Flush 未平仓交易 — 回测结束时记录剩余开仓交易。"""
        if self._audit_collector is not None:
            for trade in self._trade_builder.flush():
                if trade.trade_id not in self._recorded_trade_ids:
                    self._audit_collector.record_closed_trade(trade)
                    self._recorded_trade_ids.add(trade.trade_id)

    def _settlement_state_snapshot(self) -> BacktestSettlementStateSnapshot | None:
        """Read optional settlement/frozen queue state from backtest brokerage."""
        method_obj = getattr(self._brokerage, "get_settlement_state_snapshot", None)
        if not callable(method_obj):
            return None
        method = cast(Callable[[], object], method_obj)
        snapshot = method()
        if isinstance(snapshot, BacktestSettlementStateSnapshot):
            return snapshot
        return None

    def _runtime_state_snapshot(self) -> BacktestRuntimeStateSnapshot:
        """Capture all result-determining state needed for exact resume."""
        return capture_runtime_state(
            EngineRuntimeCapture(
                pending_tickets=self._pending_order_tickets(),
                delayed_signals=tuple(
                    BacktestDelayedSignalSnapshot.from_signal(
                        index,
                        target,
                        due_session=due_session,
                    )
                    for index, (target, due_session) in enumerate(self._signal_queue)
                ),
                strategy_context=self._strategy_context,
                planner=self._planner,
                brokerage=self._brokerage,
                trade_builder=self._trade_builder,
                rebalance_calendar_start=(
                    self._trading_days[0] if self._trading_days else None
                ),
                audit_collector=self._audit_collector,
                portfolio_construction_evidence_json=(
                    self._portfolio_construction_evidence_json
                    if self._portfolio_constructor is not None
                    else "null"
                ),
                risk_state_json=(
                    self._risk_runtime.snapshot_state_json()
                    if self._risk_runtime is not None
                    else "null"
                ),
                post_trade_guard_state_json=self._post_trade_guard_state(),
                r4_enabled=(
                    self._portfolio_constructor is not None
                    or self._risk_runtime is not None
                ),
            )
        )

    def _post_trade_guard_state(self) -> str | None:
        if isinstance(self._post_trade_guard, CheckpointablePostTradeGuard):
            return canonical_json(self._post_trade_guard.checkpoint_state())
        return "null" if self._post_trade_guard is not None else None

    def _pending_order_tickets(self) -> tuple[OrderTicket, ...]:
        """Read pending order tickets when the brokerage exposes a real order book."""
        order_book_method = getattr(self._brokerage, "get_order_book", None)
        if not callable(order_book_method):
            return ()
        order_book = order_book_method()
        get_pending = getattr(order_book, "get_pending", None)
        if not callable(get_pending):
            return ()
        pending_obj = get_pending()
        if not isinstance(pending_obj, tuple):
            return ()
        pending_tuple = cast(tuple[object, ...], pending_obj)
        pending_tickets: list[OrderTicket] = []
        for ticket in pending_tuple:
            if not isinstance(ticket, OrderTicket):
                return ()
            pending_tickets.append(ticket)
        return tuple(pending_tickets)

    # -- internals ------------------------------------------------------------

    def _build_input_bundle(self, date: str, slice_: Slice) -> StrategyInputBundle:
        """
        构建 StrategyInputBundle -- 子类可覆盖以注入自定义列.

        默认实现委托给 build_input_bundle() 共享函数。
        """
        return build_input_bundle(
            trade_date=date,
            strategy_id=self._config.strategy_id,
            run_id=self._config.strategy_run_id,
            bars=slice_.strategy_bars,
            benchmark_close=slice_.benchmark_close,
        )

    def _delayed_due_session(self, trade_date: str) -> str | None:
        index = self._execution_day_index[trade_date] + self._execution_delay
        return (
            self._execution_calendar[index]
            if index < len(self._execution_calendar)
            else None
        )

    def _step(self, time_slice: TimeSlice) -> bool:
        """执行单日步骤 -- 通过 Step chain 编排。返回 False 表示某 step 失败。"""
        trade_date = time_slice.time_context.trade_date
        ctx = self._build_step_context(time_slice)
        delay = self._execution_delay

        # 执行 Step chain
        for step in self._steps:
            if self._process_delayed_signal(step, ctx, delay):
                continue
            t0 = time.monotonic()
            result = step.execute(ctx)
            elapsed = time.monotonic() - t0
            if isinstance(step, PortfolioConstructionStep):
                self._portfolio_construction_evidence_json = canonical_json(
                    ctx.portfolio_construction_evidence
                )
            if not result.success:
                self._record_failure_artifact(step, result, ctx)
                self._log_step_failure(step, result, trade_date)
                if self._on_step_complete is not None:
                    self._on_step_complete(type(step).__name__, elapsed, False)
                return False
            if self._on_step_complete is not None:
                self._on_step_complete(type(step).__name__, elapsed, True)
            if isinstance(step, StrategyStep) and ctx.target_portfolio is not None:
                self._record_decision_coverage(trade_date, ctx)
            if (
                isinstance(step, PortfolioConstructionStep)
                and self._config.research_snapshot_id is None
            ):
                self._record_target_turnover(trade_date, ctx)
            self._enqueue_signal(step, ctx, delay)

        # 累积跨日结果
        self._fills.extend(ctx.step_fills)
        self._orders.extend(ctx.step_orders)
        self._record_audit(trade_date, ctx)
        return True

    # -- R3: _step helpers ----------------------------------------------------

    def _record_decision_coverage(self, trade_date: str, ctx: StepContext) -> None:
        target = ctx.require_target_portfolio()
        counts = ctx.selection_counts
        self._decision_coverage.append(
            DecisionCoverageRecord(
                trade_date=trade_date,
                target_count=sum(weight != 0 for weight in target.positions.values()),
                requested_top_k=counts.requested if counts else None,
                ranked_count=counts.ranked if counts else None,
                selected_count=counts.selected if counts else None,
            )
        )

    def _record_target_turnover(self, trade_date: str, ctx: StepContext) -> None:
        if self._audit_collector is None or ctx.target_portfolio is None:
            return
        previous = ctx.require_account_view().position_weights()
        if previous is None:
            return
        target = ctx.target_portfolio.positions
        self._audit_collector.record_target_turnover(
            trade_date,
            sum(
                abs(target.get(iid, 0.0) - previous.get(iid, 0.0))
                for iid in target.keys() | previous.keys()
            ),
        )

    def _build_step_context(self, time_slice: TimeSlice) -> StepContext:
        """
        构建当日 StepContext。

        Synchronizer 产出的 TimeSlice 是每步唯一 PIT 可见行情输入源。
        直接从 TimeSlice 构建 Slice，避免冗余的 DataFeed.get_slice() 调用。
        """
        trade_date = time_slice.time_context.trade_date
        is_rebalance = self._is_rebalance_day(trade_date)
        slice_ = Slice(
            trade_date=trade_date,
            step_time=time_slice.time_context.decision_time,
            bars=time_slice.bars,
            benchmark_close=time_slice.benchmark_close,
            source_snapshot_ids=time_slice.source_snapshot_ids,
            eligible_ids=time_slice.eligible_ids,
            unavailable_marks=time_slice.unavailable_marks,
        )
        return StepContext(
            time_context=time_slice.time_context,
            is_rebalance_day=is_rebalance,
            bars=time_slice.bars,
            source_snapshot_ids=time_slice.source_snapshot_ids,
            slice_=slice_,
        )

    def _log_step_failure(
        self, step: TradingStep, result: object, trade_date: str
    ) -> None:
        """记录 step 失败日志。"""
        step_name = type(step).__name__
        errors = getattr(result, "errors", None)
        msg = "; ".join(errors) if errors else "unknown"
        self._logger.warning(
            "Backtest step execution failed",
            event="backtest_step_failed",
            step_name=step_name,
            trade_date=trade_date,
            error_detail=msg,
        )

    def _record_failure_artifact(
        self,
        step: TradingStep,
        result: StepResult,
        ctx: StepContext,
    ) -> None:
        """Persist structured evidence for a failed day without fallback."""
        evidence = ctx.portfolio_construction_evidence or ctx.daily_risk_evidence
        failure_code = (
            ctx.portfolio_construction_failure
            or type(step).__name__.removesuffix("Step").lower()
        )
        self._failure_artifacts.append(
            BacktestFailureArtifact(
                trade_date=ctx.time_context.trade_date,
                step_name=type(step).__name__,
                failure_code=failure_code,
                message="; ".join(result.errors) or "unknown",
                evidence_json=canonical_json(evidence),
            )
        )

    def _enqueue_signal(
        self,
        step: TradingStep,
        ctx: StepContext,
        delay: int,
    ) -> None:
        """execution_delay: 组合构造完成后将当日目标入队并清除。"""
        if delay > 0 and isinstance(step, PortfolioConstructionStep):
            if ctx.target_portfolio is not None:
                self._signal_queue.append(
                    (
                        ctx.target_portfolio,
                        self._delayed_due_session(ctx.time_context.trade_date),
                    )
                )
            ctx.target_portfolio = None

    def _process_delayed_signal(
        self,
        step: TradingStep,
        ctx: StepContext,
        delay: int,
    ) -> bool:
        """处理延迟信号逻辑 — 返回 True 表示应跳过当前 step。"""
        if delay <= 0 or not isinstance(step, PlanningStep):
            return False
        if not self._signal_queue:
            return True
        target, due_session = self._signal_queue[0]
        if due_session is None or due_session > ctx.time_context.trade_date:
            return True
        self._signal_queue.popleft()
        ctx.target_portfolio = target
        ctx.is_rebalance_day = True
        return False

    def _record_audit(self, trade_date: str, ctx: StepContext) -> None:
        """审计日志: 批量记录 PreTrade 决策。"""
        if self._audit_collector is not None and ctx.pre_trade_decisions:
            self._audit_collector.record_pre_trade_decisions(
                trade_date,
                tuple(ctx.pre_trade_decisions),
            )

    def _is_rebalance_day(self, date: str) -> bool:
        """根据配置判断是否为调仓日 — 委托给 engine_steps.is_rebalance_day。"""
        return is_rebalance_day(
            date,
            self._config.rebalance_freq,
            self._trading_days,
            self._trading_day_index,
            logger=self._logger,
        )
