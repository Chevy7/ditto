"""Application orchestration for 5-block StrategySpecV3 and Screener v2."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Literal

import polars as pl
from ditto_data.state.control_store import StateControlStore
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_kernel.query_clock import QueryClock
from ditto_strategy.spec_v3.diff import SpecFieldDiff, compute_spec_diff
from ditto_strategy.spec_v3.lifecycle import StrategyLifecycleError
from ditto_strategy.spec_v3.models import (
    AllocationRebalanceBlock,
    ExecutionAssumptionsBlock,
    PaperPriceModeV3,
    RegimeExitBlock,
    ScreenerFilterRule,
    StrategyDraftPatch,
    StrategyLifecycleState,
    StrategySpecV3,
    StrategySpecV3Error,
)
from ditto_strategy.spec_v3.screener import (
    ScreenerBlockRunner,
    ScreenerChangeList,
    ScreenerRunSnapshot,
    ScreenerSpec,
)
from ditto_strategy.spec_v3.store import (
    ScreenerV2StorePort,
    StrategySpecV3StorePort,
)

from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
)
from ditto_application.factor_engine.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_application.factor_engine.pipeline import (
    PreprocessConfig,
    apply_factor_preprocessing,
    wrap_compile_error,
)
from ditto_application.factor_engine.tradable_mask import (
    TRADABLE_MASK_COL,
    TradableMaskConfig,
    apply_tradable_mask,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    CapacityCurveOutput,
    CapacityCurveRequest,
    DualSpeedBacktestService,
    DualSpeedScreenConfig,
    FastScreenOutput,
    FastScreenRequest,
    WalkForwardOutput,
    WalkForwardRequest,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    spec_v3_to_mask_config,
    spec_v3_to_preprocess_config,
)
from ditto_application.processes.strategy_v3.inputs import (
    FullBacktestV3Output,
    FullBacktestV3Request,
    ScreenerSpecInput,
    StrategyV3CreateInput,
    StrategyV3UpdateInput,
    to_allocation_block,
    to_alpha_block,
    to_execution_block,
    to_regime_block,
    to_screener_spec,
    to_universe_block,
)

__all__ = [
    "ScreenerV2Service",
    "StrategyV3Service",
]


class StrategyV3Service:
    """CRUD, diff, 3-state transitions, fast-screen & full-backtest for StrategyV3."""

    def __init__(
        self,
        *,
        store: StrategySpecV3StorePort,
        dual_speed: DualSpeedBacktestService,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._dual_speed = dual_speed
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)

    def list_strategies(
        self,
        *,
        state: StrategyLifecycleState | None = None,
    ) -> tuple[StrategySpecV3, ...]:
        """List latest strategy versions optionally filtered by lifecycle state."""
        return self._store.list_latest(state=state)

    def get_strategy(
        self,
        strategy_id: str,
        *,
        version: int | None = None,
    ) -> StrategySpecV3:
        """Read one exact StrategySpecV3 or raise AppNotFoundError."""
        spec = self._store.get(strategy_id, version=version)
        if spec is None:
            raise AppNotFoundError(f"strategy v3 not found: {strategy_id}")
        return spec

    def create_from_input(self, data: StrategyV3CreateInput) -> StrategySpecV3:
        """Create a fresh version-1 Draft strategy from application DTOs."""
        if self._store.get(data.strategy_id) is not None:
            raise AppConflictError(f"strategy v3 already exists: {data.strategy_id}")
        now = self._clock_fn()
        try:
            spec = StrategySpecV3(
                strategy_id=data.strategy_id,
                version=1,
                name=data.name,
                description=data.description,
                universe=to_universe_block(data.universe),
                alpha=to_alpha_block(data.alpha),
                regime=(
                    to_regime_block(data.regime)
                    if data.regime is not None
                    else RegimeExitBlock()
                ),
                allocation=(
                    to_allocation_block(data.allocation)
                    if data.allocation is not None
                    else AllocationRebalanceBlock()
                ),
                execution=(
                    to_execution_block(data.execution)
                    if data.execution is not None
                    else ExecutionAssumptionsBlock()
                ),
                state="draft",
                auto_follow_paper=data.auto_follow_paper,
                paper_price_mode=data.paper_price_mode,
                source_screener_id=data.source_screener_id,
                created_at=now,
                updated_at=now,
            )
        except StrategySpecV3Error as exc:
            raise AppCommandError(str(exc)) from exc
        try:
            return self._store.create_draft(spec)
        except StrategyLifecycleError as exc:
            raise AppConflictError(str(exc)) from exc

    def update_from_input(
        self, strategy_id: str, data: StrategyV3UpdateInput
    ) -> StrategySpecV3:
        """Edit the latest Draft version in place; reject Active/Archived edits."""
        current = self.get_strategy(strategy_id)
        patch = StrategyDraftPatch(
            name=data.name,
            description=data.description,
            universe=(
                to_universe_block(data.universe) if data.universe is not None else None
            ),
            alpha=to_alpha_block(data.alpha) if data.alpha is not None else None,
            regime=to_regime_block(data.regime) if data.regime is not None else None,
            allocation=(
                to_allocation_block(data.allocation)
                if data.allocation is not None
                else None
            ),
            execution=(
                to_execution_block(data.execution)
                if data.execution is not None
                else None
            ),
            auto_follow_paper=data.auto_follow_paper,
            paper_price_mode=data.paper_price_mode,
        )
        try:
            updated = current.with_updates(patch, updated_at=self._clock_fn())
        except StrategySpecV3Error as exc:
            raise AppConflictError(str(exc)) from exc
        try:
            return self._store.update_draft(updated)
        except StrategyLifecycleError as exc:
            raise AppConflictError(str(exc)) from exc

    def diff_from_parent(
        self,
        strategy_id: str,
        *,
        version: int | None = None,
    ) -> tuple[StrategySpecV3, StrategySpecV3 | None, tuple[SpecFieldDiff, ...]]:
        """Compute field-level diff of ``strategy_id`` against its parent version."""
        current = self.get_strategy(strategy_id, version=version)
        parent: StrategySpecV3 | None = None
        if current.parent_version is not None:
            parent = self._store.get(strategy_id, version=current.parent_version)
        elif current.version > 1:
            parent = self._store.get(strategy_id, version=current.version - 1)
        if parent is None:
            return current, None, ()
        return current, parent, compute_spec_diff(parent, current)

    def activate(
        self,
        strategy_id: str,
        *,
        auto_follow_paper: bool | None = None,
        paper_price_mode: PaperPriceModeV3 | None = None,
    ) -> StrategySpecV3:
        """Atomically activate latest Draft and archive any prior Active version."""
        try:
            activated = self._store.activate_version(
                strategy_id,
                now=self._clock_fn(),
                auto_follow_paper=auto_follow_paper,
                paper_price_mode=paper_price_mode,
            )
        except StrategyLifecycleError as exc:
            raise AppConflictError(str(exc)) from exc
        if activated is None:
            raise AppNotFoundError(f"strategy v3 not found: {strategy_id}")
        return activated

    def archive(self, strategy_id: str) -> StrategySpecV3:
        """Atomically archive latest version AND any remaining Active versions."""
        archived = self._store.archive_strategy(strategy_id, now=self._clock_fn())
        if archived is None:
            raise AppNotFoundError(f"strategy v3 not found: {strategy_id}")
        return archived

    def clone(
        self,
        strategy_id: str,
        *,
        new_strategy_id: str | None = None,
        new_name: str | None = None,
    ) -> StrategySpecV3:
        """Atomically clone latest version into a fresh sequential Draft version."""
        try:
            cloned = self._store.clone_latest(
                strategy_id,
                now=self._clock_fn(),
                new_strategy_id=new_strategy_id,
                new_name=new_name,
            )
        except StrategyLifecycleError as exc:
            raise AppConflictError(str(exc)) from exc
        if cloned is None:
            raise AppNotFoundError(f"strategy v3 not found: {strategy_id}")
        return cloned

    @staticmethod
    def _build_screen_config(
        spec: StrategySpecV3,
        *,
        initial_cash: float,
    ) -> DualSpeedScreenConfig:
        return DualSpeedScreenConfig(
            initial_cash=initial_cash,
            rebalance_freq=spec.allocation.rebalance_freq,
            rebalance_interval_days=spec.allocation.rebalance_interval_days,
            price_mode=spec.execution.price_mode,
            top_k=spec.allocation.enter_rank,
            exit_rank=spec.allocation.exit_rank,
            commission_rate=spec.execution.commission_rate,
            stamp_duty_rate=spec.execution.stamp_duty_rate,
            transfer_fee_rate=spec.execution.transfer_fee_rate,
            base_slippage_bps=spec.execution.base_slippage_bps,
            impact_y=(
                spec.execution.impact_y
                if spec.execution.impact_model == "square_root"
                else 0.0
            ),
            max_adv_participation=spec.execution.max_adv_participation,
            is_etf=(spec.universe.asset_class == "etf"),
        )

    def run_fast_screen(
        self,
        strategy_id: str,
        *,
        start_date: date,
        end_date: date,
        as_of_date: date | None = None,
        initial_cash: float = 1_000_000.0,
        record_trial: bool = True,
    ) -> FastScreenOutput:
        """Run Track 1 vectorized fast-screen directly from a 5-block StrategySpecV3."""
        spec = self.get_strategy(strategy_id)
        clock = QueryClock.post_close(as_of_date or end_date)
        cfg = self._build_screen_config(spec, initial_cash=initial_cash)
        return self._dual_speed.run_fast_screen(
            FastScreenRequest(
                expression=spec.alpha.composite_expression,
                clock=clock,
                start_date=start_date,
                end_date=end_date,
                asset_class=spec.universe.asset_class,
                strategy_family=spec.strategy_id,
                instrument_ids=spec.universe.instrument_ids,
                mask=spec_v3_to_mask_config(spec),
                preprocess=spec_v3_to_preprocess_config(spec),
                config=cfg,
                record_trial=record_trial,
            )
        )

    def run_full_backtest(
        self,
        strategy_id: str,
        request: FullBacktestV3Request,
    ) -> FullBacktestV3Output:
        """Run realistic Track-2 validation (impact + ADV + Buffer + WF + Capacity)."""
        spec = self.get_strategy(strategy_id)
        screen = self.run_fast_screen(
            strategy_id,
            start_date=request.start_date,
            end_date=request.end_date,
            as_of_date=request.as_of_date,
            initial_cash=request.initial_cash,
            record_trial=True,
        )
        clock = QueryClock.post_close(request.as_of_date or request.end_date)
        cfg = self._build_screen_config(spec, initial_cash=request.initial_cash)
        wf_out: WalkForwardOutput | None = None
        if request.include_walk_forward:
            try:
                wf_out = self._dual_speed.run_walk_forward(
                    WalkForwardRequest(
                        expression_template=spec.alpha.composite_expression,
                        clock=clock,
                        start_date=request.start_date,
                        end_date=request.end_date,
                        asset_class=spec.universe.asset_class,
                        strategy_family=spec.strategy_id,
                        instrument_ids=spec.universe.instrument_ids,
                        mask=spec_v3_to_mask_config(spec),
                        preprocess=spec_v3_to_preprocess_config(spec),
                        base_config=cfg,
                    )
                )
            except (AppCommandError, ValueError):
                wf_out = None
        cap_out: CapacityCurveOutput | None = None
        if request.include_capacity_curve:
            try:
                cap_out = self._dual_speed.run_capacity_curve(
                    CapacityCurveRequest(
                        expression=spec.alpha.composite_expression,
                        clock=clock,
                        start_date=request.start_date,
                        end_date=request.end_date,
                        asset_class=spec.universe.asset_class,
                        instrument_ids=spec.universe.instrument_ids,
                        mask=spec_v3_to_mask_config(spec),
                        preprocess=spec_v3_to_preprocess_config(spec),
                        base_config=cfg,
                        capital_levels=request.capital_tiers,
                    )
                )
            except (AppCommandError, ValueError):
                cap_out = None
        return FullBacktestV3Output(
            strategy_id=spec.strategy_id,
            strategy_version=spec.version,
            spec_hash=spec.spec_hash,
            screen=screen,
            walk_forward=wf_out,
            capacity=cap_out,
        )


class ScreenerV2Service:
    """Block 1+2 Screener v2 execution, change list & lossless draft conversion."""

    def __init__(
        self,
        *,
        screener_store: ScreenerV2StorePort,
        strategy_store: StrategySpecV3StorePort,
        panel_builder: FactorPanelBuilder,
        control_store: StateControlStore,
        compiler: ExpressionCompiler | None = None,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._screener_store = screener_store
        self._strategy_store = strategy_store
        self._panel_builder = panel_builder
        self._control_store = control_store
        self._compiler = compiler if compiler is not None else ExpressionCompiler()
        self._runner = ScreenerBlockRunner(
            score_col="score", tradable_col=TRADABLE_MASK_COL
        )
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)

    def upsert_watched_filter(
        self,
        spec: ScreenerSpec,
        *,
        enabled: bool = True,
    ) -> ScreenerSpec:
        """Save or update a daily watched screener."""
        return self._screener_store.upsert_watched_filter(
            spec, updated_at=self._clock_fn(), enabled=enabled
        )

    def list_watched_filters(
        self, *, enabled_only: bool = True
    ) -> tuple[ScreenerSpec, ...]:
        """List watched screeners."""
        return self._screener_store.list_watched_filters(enabled_only=enabled_only)

    def run_screener(
        self,
        *,
        spec: ScreenerSpec,
        as_of_date: date,
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
        save_run: bool = True,
    ) -> ScreenerRunSnapshot:
        """Run Block 1+2 on Lake v2 PIT panel and optionally persist the snapshot."""
        try:
            compiled = self._compiler.get_or_compile(
                DerivedSpec(
                    id=f"screener_v2.{spec.screener_id}",
                    version=1,
                    role=DerivedRole.FACTOR,
                    materialization_profile=MaterializationProfile.SERIES,
                    expression=spec.alpha.composite_expression,
                ),
                membership_column=TRADABLE_MASK_COL,
            )
        except ExpressionCompileError as exc:
            raise wrap_compile_error(exc) from exc

        clock = (
            QueryClock.pre_open(as_of_date)
            if phase == "PRE_OPEN"
            else QueryClock.post_close(as_of_date)
        )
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
        lookback = max(compiled.analysis.lookback, 20)
        all_rules = tuple(dict.fromkeys((*spec.alpha.filter_rules, *spec.filter_rules)))
        panel_deps = _collect_panel_dependencies(
            compiled.analysis.dependencies,
            min_market_cap=u.min_market_cap,
            max_market_cap=u.max_market_cap,
            filter_rules=all_rules,
        )
        panel = self._panel_builder.build_panel(
            PanelBuildRequest(
                clock=clock,
                start_date=as_of_date - timedelta(days=20),
                end_date=as_of_date,
                asset_class=u.asset_class,
                dependencies=panel_deps,
                lookback_days=lookback,
                instrument_ids=u.instrument_ids,
                mask_config=mask_cfg,
            )
        )

        sparklines: dict[int, tuple[float, ...]] = {}
        scored_panel = panel
        if not panel.is_empty():
            masked, _ = apply_tradable_mask(panel, mask_cfg)
            evaluated = compiled.evaluate(masked, output="score")
            a = spec.alpha
            pre_cfg = PreprocessConfig(
                winsorize_mad=a.winsorize_mad is not None,
                mad_multiplier=a.winsorize_mad if a.winsorize_mad is not None else 3.0,
                neutralize_industry_size=a.neutralize_industry or a.neutralize_size,
                standardize=a.standardize != "none",
            )
            scored_panel = apply_factor_preprocessing(
                evaluated, factor_col="score", config=pre_cfg
            )
            # Attach ts_code and name from control_store instrument_master
            inst_rows = self._control_store.list_instruments()
            if inst_rows:
                meta_df = pl.DataFrame(
                    [
                        {
                            "instrument_id": r.instrument_id,
                            "ts_code": r.ts_code,
                            "name": r.name,
                        }
                        for r in inst_rows
                    ]
                )
                drop_cols = [
                    c for c in ("ts_code", "name") if c in scored_panel.columns
                ]
                if drop_cols:
                    scored_panel = scored_panel.drop(drop_cols)
                scored_panel = scored_panel.join(
                    meta_df, on="instrument_id", how="left"
                )
            # Build 10-day close sparklines strictly <= as_of_date
            if "close" in scored_panel.columns:
                tail10 = (
                    scored_panel.filter(pl.col("trade_date") <= as_of_date)
                    .sort(["instrument_id", "trade_date"])
                    .group_by("instrument_id", maintain_order=True)
                    .tail(10)
                )
                for row in tail10.select("instrument_id", "close").iter_rows(
                    named=True
                ):
                    if row["close"] is not None:
                        iid = int(row["instrument_id"])
                        sparklines[iid] = (
                            *sparklines.get(iid, ()),
                            float(row["close"]),
                        )

        try:
            snapshot = self._runner.run_on_panel(
                spec=spec,
                scored_panel=scored_panel,
                trade_date=as_of_date,
                as_of_phase=phase,
                created_at=self._clock_fn(),
                sparklines=sparklines,
            )
        except StrategySpecV3Error as exc:
            raise AppCommandError(str(exc)) from exc
        if save_run:
            self._screener_store.save_run(snapshot)
        return snapshot

    def get_daily_changes(
        self,
        *,
        observation_date: date,
        screener_ids: tuple[str, ...] | None = None,
    ) -> ScreenerChangeList:
        """Compute multi-screener Added/Exited change list on ``observation_date``."""
        watched = self._screener_store.list_watched_filters(enabled_only=True)
        if screener_ids is not None:
            allowed = set(screener_ids)
            watched = tuple(w for w in watched if w.screener_id in allowed)

        pairs: list[tuple[ScreenerRunSnapshot | None, ScreenerRunSnapshot | None]] = []
        for spec in watched:
            current = self._screener_store.get_run(
                spec.screener_id,
                spec_hash=spec.spec_hash,
                trade_date=observation_date,
                as_of_phase="POST_CLOSE",
            )
            prior = self._screener_store.get_latest_prior_same_spec_run(
                spec.screener_id,
                spec_hash=spec.spec_hash,
                before_date=observation_date,
                as_of_phase="POST_CLOSE",
            )
            pairs.append((current, prior))
        return self._runner.compute_change_list(
            observation_date=observation_date,
            watched_pairs=pairs,
        )

    def upsert_watched_filter_from_input(
        self,
        data: ScreenerSpecInput,
        *,
        enabled: bool = True,
    ) -> ScreenerSpec:
        """Save or update a watched screener from application input."""
        return self.upsert_watched_filter(to_screener_spec(data), enabled=enabled)

    def run_screener_from_input(
        self,
        *,
        data: ScreenerSpecInput,
        as_of_date: date,
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
        save_run: bool = True,
    ) -> ScreenerRunSnapshot:
        """Execute Block 1+2 Screener v2 from application input."""
        return self.run_screener(
            spec=to_screener_spec(data),
            as_of_date=as_of_date,
            phase=phase,
            save_run=save_run,
        )

    def to_strategy_draft_from_input(
        self,
        *,
        data: ScreenerSpecInput,
        strategy_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> StrategySpecV3:
        """Convert application-layer Screener input to a saved StrategySpecV3 Draft."""
        return self.to_strategy_draft(
            spec=to_screener_spec(data),
            strategy_id=strategy_id,
            name=name,
            description=description,
        )

    def to_strategy_draft(
        self,
        *,
        spec: ScreenerSpec,
        strategy_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> StrategySpecV3:
        """Convert Screener Block 1+2 to a saved StrategySpecV3 Draft with 0% loss."""
        if self._strategy_store.get(strategy_id) is not None:
            raise AppConflictError(f"strategy v3 already exists: {strategy_id}")
        draft = self._runner.to_strategy_draft(
            spec,
            strategy_id=strategy_id,
            now=self._clock_fn(),
            name=name,
            description=description,
        )
        try:
            return self._strategy_store.create_draft(draft)
        except StrategyLifecycleError as exc:
            raise AppConflictError(str(exc)) from exc


def _collect_panel_dependencies(
    compiled_deps: tuple[str, ...],
    *,
    min_market_cap: float | None,
    max_market_cap: float | None,
    filter_rules: tuple[ScreenerFilterRule, ...],
) -> tuple[str, ...]:
    deps: list[str] = list(compiled_deps)
    if min_market_cap is not None or max_market_cap is not None:
        deps.append("eq.total_mv")
    for rule in filter_rules:
        col = rule.column.strip()
        if col.startswith(("eq.", "fin.", "etf.", "macro.")):
            deps.append(col)
    return tuple(dict.fromkeys(deps))
