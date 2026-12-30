"""Application orchestration for 5-block StrategySpec and Screener v2."""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Literal
from weakref import WeakKeyDictionary

import polars as pl
from ditto_data.services.lake_market import LakeMarketReader
from ditto_execution.paper.session import (
    PaperAutoFollowBinding,
    PaperBindingChangedError,
    PaperSessionStorePort,
)
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.aliases import normalize_dsl_column_name
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_features.panel.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_features.panel.pipeline import (
    PreprocessConfig,
    apply_factor_preprocessing,
    wrap_compile_error,
)
from ditto_features.panel.tradable_mask import (
    TRADABLE_MASK_COL,
    TradableMaskConfig,
    apply_tradable_mask,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import json_dumps_bytes
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventJournalPort,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    AccountLedgerError,
    create_account_event,
)
from ditto_strategy.specs.diff import SpecFieldDiff, compute_spec_diff
from ditto_strategy.specs.lifecycle import StrategyLifecycleError
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    ExecutionAssumptionsBlock,
    PaperPriceModeV3,
    RegimeExitBlock,
    ScreenerFilterRule,
    StrategyDraftPatch,
    StrategyLifecycleState,
    StrategySpec,
    StrategySpecValidationError,
)
from ditto_strategy.specs.screener import (
    ScreenerBlockRunner,
    ScreenerChangeList,
    ScreenerRunSnapshot,
    ScreenerSpec,
    ScreenerTemporalContext,
)
from ditto_strategy.specs.store import (
    ScreenerStorePort,
    StrategySpecStorePort,
)

from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.execution.backtest_process import (
    BacktestServiceOptions,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    CapacityCurveOutput,
    CapacityCurveRequest,
    DualSpeedBacktestService,
    DualSpeedScreenConfig,
    FastScreenOutput,
    FastScreenRequest,
    ScreenInputs,
    TrialSnapshot,
    WalkForwardOutput,
    WalkForwardRequest,
)
from ditto_application.processes.execution.eod_signal_overlays import (
    spec_to_mask_config,
    spec_to_preprocess_config,
)
from ditto_application.processes.strategy.inputs import (
    FullBacktestOutput,
    FullBacktestRequest,
    PaperBindingMode,
    RuleTriggerSummary,
    ScreenerSpecInput,
    StrategyActivationOutput,
    StrategyCreateInput,
    StrategyPaperBindingReceipt,
    StrategyUpdateInput,
    to_allocation_block,
    to_alpha_block,
    to_execution_block,
    to_regime_block,
    to_screener_spec,
    to_universe_block,
)
from ditto_application.processes.strategy.spec_resolution import (
    resolve_backtest_clock_cutoff,
)
from ditto_application.processes.strategy.track2_runner import (
    Track2RunOutput,
    Track2RunRequest,
    run_strategy_track2,
)

__all__ = [
    "ScreenerService",
    "StrategyRuntimeDeps",
    "StrategyService",
    "confirmed_next_session",
]

_WEEKEND_WEEKDAY = 5
# Same horizon as the lake calendar. Require explicit closed days in between.
_MAX_SESSION_GAP_DAYS = 20
_ACTIVATION_LOCKS_GUARD = threading.Lock()
_ACTIVATION_LOCKS: WeakKeyDictionary[object, threading.RLock] = WeakKeyDictionary()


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


@dataclass(frozen=True, slots=True)
class StrategyRuntimeDeps:
    """Optional Track-2 backtest, calendar, and Paper binding runtime dependencies."""

    lake_market: LakeMarketReader | None = None
    backtest_services: BacktestServiceOptions | None = None
    reference_store: ReferenceReaderPort | None = None
    paper_store: PaperSessionStorePort | None = None
    account_journal: AccountEventJournalPort | None = None


@dataclass(frozen=True, slots=True)
class _PaperBindingActivation:
    current: StrategySpec
    now: datetime
    auto_follow_paper: bool | None
    paper_price_mode: PaperPriceModeV3 | None
    paper_binding_mode: Literal["auto_create_dedicated", "bind_existing"]
    target_paper_account_id: str | None
    initial_cash: float
    confirm_rebind: bool
    expected_bound_strategy_id: str | None


class StrategyService:
    """CRUD, diff, 3-state transitions, fast-screen & full-backtest for StrategyV3."""

    def __init__(
        self,
        *,
        store: StrategySpecStorePort,
        dual_speed: DualSpeedBacktestService,
        runtime: StrategyRuntimeDeps | None = None,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        deps = runtime if runtime is not None else StrategyRuntimeDeps()
        self._store = store
        self._dual_speed = dual_speed
        self._lake_market = deps.lake_market
        self._backtest_services = deps.backtest_services
        self._reference_store = deps.reference_store
        self._paper_store = deps.paper_store
        self._account_journal = deps.account_journal
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)
        self._instance_lock = threading.RLock()

    def _get_activation_lock(self) -> threading.RLock:
        key: object = (
            self._paper_store if self._paper_store is not None else self._store
        )
        if not _ACTIVATION_LOCKS_GUARD.acquire(timeout=5):
            raise AppConflictError(
                "策略正在变更。请稍后重试。", code="STRATEGY_CONFLICT"
            )
        try:
            try:
                lock = _ACTIVATION_LOCKS.get(key)
                if lock is None:
                    lock = threading.RLock()
                    _ACTIVATION_LOCKS[key] = lock
                return lock
            except TypeError:
                return self._instance_lock
        finally:
            _ACTIVATION_LOCKS_GUARD.release()

    @contextmanager
    def _activation_guard(self) -> Generator[None]:
        lock = self._get_activation_lock()
        if not lock.acquire(timeout=15):
            raise AppConflictError(
                "策略正在变更。请重新核对后再试。", code="STRATEGY_CONFLICT"
            )
        try:
            yield
        finally:
            lock.release()

    def resolve_strategy_name(self, strategy_id: str) -> str | None:
        """Resolve display name for a StrategySpec without throwing on missing IDs."""
        spec = self._store.get(strategy_id)
        return spec.name if spec is not None else None

    def get_paper_binding(self, strategy_id: str) -> StrategyPaperBindingReceipt | None:
        """Read current Paper account binding for ``strategy_id``, if any."""
        if self._paper_store is None:
            return None
        bindings = self._paper_store.list_auto_follow_bindings(
            enabled_only=False, strategy_id=strategy_id
        )
        if not bindings:
            return None
        chosen = next((b for b in bindings if b.auto_follow), bindings[0])
        return self._receipt_from_binding(chosen)

    def list_paper_bindings(self) -> dict[str, StrategyPaperBindingReceipt]:
        """Map strategy_id -> current Paper account binding receipt."""
        if self._paper_store is None:
            return {}
        result: dict[str, StrategyPaperBindingReceipt] = {}
        for binding in self._paper_store.list_auto_follow_bindings(enabled_only=False):
            existing = result.get(binding.strategy_id)
            if existing is None or (binding.auto_follow and not existing.auto_follow):
                result[binding.strategy_id] = self._receipt_from_binding(binding)
        return result

    def _receipt_from_binding(
        self,
        binding: PaperAutoFollowBinding,
        *,
        account_created: bool = False,
        initial_cash: float | None = None,
        rebound_from_strategy_id: str | None = None,
        rebound_from_strategy_name: str | None = None,
    ) -> StrategyPaperBindingReceipt:
        acct = (
            self._account_journal.get_account(binding.account_id)
            if self._account_journal is not None
            else None
        )
        acct_name = acct.name if acct is not None else binding.account_id
        resolved_cash = initial_cash
        if resolved_cash is None and self._account_journal is not None:
            for ev in self._account_journal.list_events(binding.account_id):
                if ev.event_type is AccountEventType.OPENING_CASH:
                    resolved_cash = float(ev.gross_amount)
                    break
        return StrategyPaperBindingReceipt(
            account_id=binding.account_id,
            account_name=acct_name,
            auto_follow=binding.auto_follow,
            price_mode=binding.price_mode,
            account_created=account_created,
            initial_cash=resolved_cash,
            next_signal_date=self._resolve_next_signal_date(self._clock_fn().date())
            if binding.auto_follow
            else None,
            rebound_from_strategy_id=rebound_from_strategy_id,
            rebound_from_strategy_name=rebound_from_strategy_name,
        )

    def _resolve_next_signal_date(self, ref_date: date) -> str:
        if self._reference_store is not None:
            try:
                if self._reference_store.is_trading_day(ref_date):
                    return ref_date.isoformat()
                return self._reference_store.next_trading_day(ref_date).isoformat()
            except LookupError:
                pass
        cur = ref_date
        while cur.weekday() >= _WEEKEND_WEEKDAY:
            cur += timedelta(days=1)
        return cur.isoformat()

    def _resolve_opening_trade_date(self, ref_date: date) -> str:
        if self._reference_store is not None:
            try:
                if self._reference_store.is_trading_day(ref_date):
                    return ref_date.isoformat()
                return self._reference_store.prev_trading_day(ref_date).isoformat()
            except LookupError:
                cal_min, cal_max = self._reference_store.calendar_bounds()
                if cal_max is not None:
                    return min(ref_date, cal_max).isoformat()
                if cal_min is not None:
                    return cal_min.isoformat()
        return ref_date.isoformat()

    def list_strategies(
        self,
        *,
        state: StrategyLifecycleState | None = None,
    ) -> tuple[StrategySpec, ...]:
        """List latest strategy versions optionally filtered by lifecycle state."""
        return self._store.list_latest(state=state)

    def list_signal_strategies(self) -> tuple[StrategySpec, ...]:
        """Return the actual active versions, even under newer drafts."""
        return self._store.list_active()

    def get_strategy(
        self,
        strategy_id: str,
        *,
        version: int | None = None,
    ) -> StrategySpec:
        """Read one exact StrategySpec or raise AppNotFoundError."""
        try:
            spec = self._store.get(strategy_id, version=version)
        except StrategyLifecycleError as exc:
            raise AppConflictError(
                str(exc), error_code="STRATEGY_VERSION_CONFLICT"
            ) from exc
        if spec is None:
            raise AppNotFoundError(f"strategy v3 not found: {strategy_id}")
        return spec

    def create_from_input(self, data: StrategyCreateInput) -> StrategySpec:
        """Create a fresh version-1 Draft strategy from application DTOs."""
        if self._store.get(data.strategy_id) is not None:
            raise AppConflictError(f"strategy v3 already exists: {data.strategy_id}")
        now = self._clock_fn()
        try:
            spec = StrategySpec(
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
        except StrategySpecValidationError as exc:
            raise AppCommandError(str(exc)) from exc
        try:
            return self._store.create_draft(spec)
        except StrategyLifecycleError as exc:
            raise AppConflictError(str(exc)) from exc

    def update_from_input(
        self,
        strategy_id: str,
        data: StrategyUpdateInput,
        *,
        expected_revision: tuple[int, str] | None = None,
    ) -> StrategySpec:
        """Edit the latest Draft version in place; reject Active/Archived edits."""
        current = self.get_strategy(strategy_id)
        if expected_revision is not None and current.revision != expected_revision:
            raise AppConflictError(
                "草稿已变化。请重新读取并核对策略后再保存。",
                error_code="STRATEGY_VERSION_CONFLICT",
            )
        try:
            patch = StrategyDraftPatch(
                name=data.name,
                description=data.description,
                universe=(
                    to_universe_block(data.universe)
                    if data.universe is not None
                    else None
                ),
                alpha=to_alpha_block(data.alpha) if data.alpha is not None else None,
                regime=(
                    to_regime_block(data.regime) if data.regime is not None else None
                ),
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
        except StrategySpecValidationError as exc:
            raise AppCommandError(str(exc)) from exc
        try:
            updated = current.with_updates(patch, updated_at=self._clock_fn())
        except StrategySpecValidationError as exc:
            raise AppConflictError(str(exc)) from exc
        try:
            return self._store.update_draft(updated, expected=current)
        except StrategyLifecycleError as exc:
            raise AppConflictError(
                str(exc), error_code="STRATEGY_VERSION_CONFLICT"
            ) from exc

    def diff_from_parent(
        self,
        strategy_id: str,
        *,
        version: int | None = None,
    ) -> tuple[StrategySpec, StrategySpec | None, tuple[SpecFieldDiff, ...]]:
        """Compute field-level diff of ``strategy_id`` against its parent version."""
        current = self.get_strategy(strategy_id, version=version)
        parent: StrategySpec | None = None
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
    ) -> StrategySpec:
        """Atomically activate latest Draft and archive any prior Active version."""
        return self.activate_with_binding(
            strategy_id,
            auto_follow_paper=auto_follow_paper,
            paper_price_mode=paper_price_mode,
        ).spec

    def _require_paper_stores(
        self,
    ) -> tuple[PaperSessionStorePort, AccountEventJournalPort]:
        if self._paper_store is None or self._account_journal is None:
            raise AppCommandError(
                "Paper account binding requires paper_store and account_journal"
            )
        return self._paper_store, self._account_journal

    def _activate_metadata_only(
        self,
        *,
        current: StrategySpec,
        now: datetime,
        auto_follow_paper: bool | None,
        paper_price_mode: PaperPriceModeV3 | None,
    ) -> StrategySpec:
        strategy_id = current.strategy_id
        try:
            activated = self._store.activate_version(
                strategy_id,
                now=now,
                expected_revision=current.revision,
                auto_follow_paper=auto_follow_paper,
                paper_price_mode=paper_price_mode,
            )
        except StrategyLifecycleError as exc:
            raise AppConflictError(str(exc)) from exc
        if activated is None:
            raise AppNotFoundError(f"strategy v3 not found: {strategy_id}")
        return activated

    def activate_with_binding(
        self,
        strategy_id: str,
        *,
        auto_follow_paper: bool | None = None,
        paper_price_mode: PaperPriceModeV3 | None = None,
        paper_binding_mode: PaperBindingMode | None = None,
        target_paper_account_id: str | None = None,
        initial_cash: float = 1_000_000.0,
        confirm_rebind: bool = False,
        expected_bound_strategy_id: str | None = None,
        expected_revision: tuple[int, str] | None = None,
    ) -> StrategyActivationOutput:
        """Activate Draft with optional 1:1 Paper account binding and rollback."""
        now = self._clock_fn()
        current = self.get_strategy(strategy_id)
        if expected_revision is not None and current.revision != expected_revision:
            raise AppConflictError(
                "草稿已变化。请重新读取并核对策略后再激活。",
                error_code="STRATEGY_VERSION_CONFLICT",
            )
        if current.state == "archived":
            raise AppConflictError(
                f"cannot activate archived strategy: {strategy_id}",
                code="STRATEGY_CONFLICT",
            )
        if paper_binding_mode in (None, "none"):
            release = paper_binding_mode == "none" and not auto_follow_paper
            with self._activation_guard():
                activated = self._activate_metadata_only(
                    current=current,
                    now=now,
                    auto_follow_paper=False if release else auto_follow_paper,
                    paper_price_mode=paper_price_mode,
                )
                if release:
                    self._release_paper_bindings(strategy_id, now)
                    return StrategyActivationOutput(spec=activated)
                return StrategyActivationOutput(
                    spec=activated, paper_binding=self.get_paper_binding(strategy_id)
                )
        return self._activate_with_paper_binding(
            _PaperBindingActivation(
                current=current,
                now=now,
                auto_follow_paper=auto_follow_paper,
                paper_price_mode=paper_price_mode,
                paper_binding_mode=paper_binding_mode,
                target_paper_account_id=target_paper_account_id,
                initial_cash=initial_cash,
                # A reviewed draft must confirm the very strategy shown in the
                # conflict. Unversioned callers retain the original boolean API.
                confirm_rebind=confirm_rebind
                and (
                    expected_revision is None or expected_bound_strategy_id is not None
                ),
                expected_bound_strategy_id=expected_bound_strategy_id,
            )
        )

    def _apply_paper_binding_updates(
        self,
        *,
        paper_store: PaperSessionStorePort,
        acct_id: str,
        prior_binding: PaperAutoFollowBinding | None,
        current: StrategySpec,
        eff_follow: bool,
        eff_price_mode: PaperPriceModeV3,
        now: datetime,
    ) -> tuple[PaperAutoFollowBinding, tuple[PaperAutoFollowBinding, ...]]:
        # Enforce strict 1:1 active-strategy-to-Paper invariant: capture and
        # disable any OTHER Paper accounts currently auto-following this strategy.
        prior_other_bindings = tuple(
            b
            for b in paper_store.list_auto_follow_bindings(
                enabled_only=True,
                strategy_id=current.strategy_id,
            )
            if b.account_id != acct_id
        )
        disabled_others: list[PaperAutoFollowBinding] = []
        try:
            for old_b in prior_other_bindings:
                paper_store.upsert_auto_follow_binding(
                    replace(old_b, auto_follow=False, updated_at=now), expected=old_b
                )
                disabled_others.append(old_b)
            new_binding = PaperAutoFollowBinding(
                account_id=acct_id,
                strategy_id=current.strategy_id,
                auto_follow=eff_follow,
                price_mode=eff_price_mode,
                slippage_bps=float(current.execution.base_slippage_bps),
                updated_at=now,
            )
            saved_binding = paper_store.upsert_auto_follow_binding(
                new_binding, expected=prior_binding
            )
        except Exception as exc:
            self._restore_disabled_bindings(disabled_others, now)
            if isinstance(exc, PaperBindingChangedError):
                raise AppConflictError(
                    "Paper 绑定已变更。请重新核对目标账户。",
                    code="PAPER_BINDING_CHANGED",
                ) from exc
            raise
        return saved_binding, prior_other_bindings

    def _activate_with_paper_binding(
        self,
        req: _PaperBindingActivation,
    ) -> StrategyActivationOutput:
        paper_store, _ = self._require_paper_stores()
        if req.initial_cash <= 0.0:
            raise AppCommandError("initial_cash must be positive")

        with self._activation_guard():
            current = self._store.get(req.current.strategy_id)
            if current is None or current.revision != req.current.revision:
                raise AppConflictError(
                    "换绑前草稿已变化。请重新读取并核对。",
                    error_code="STRATEGY_VERSION_CONFLICT",
                )
            eff_price_mode: PaperPriceModeV3 = (
                req.paper_price_mode or current.paper_price_mode
            )
            eff_follow = (
                True if req.auto_follow_paper is None else req.auto_follow_paper
            )
            (
                acct_id,
                needs_create,
                prior_binding,
                rebound_from_id,
                rebound_from_name,
            ) = self._preflight_paper_binding(
                spec=current,
                mode=req.paper_binding_mode,
                target_paper_account_id=req.target_paper_account_id,
                confirm_rebind=req.confirm_rebind,
                expected_bound_strategy_id=req.expected_bound_strategy_id,
            )

            # Pre-validate dedicated account & opening event in memory before
            # touching either DB so validation errors leave zero partial writes.
            dedicated_draft = (
                self._build_dedicated_paper_account_draft(
                    account_id=acct_id,
                    account_name=f"模拟盘 · {current.name}",
                    initial_cash=req.initial_cash,
                    now=req.now,
                )
                if needs_create
                else None
            )

            prior_versions = tuple(
                s
                for s in self._store.list_versions(current.strategy_id)
                if s.version == current.version or s.state == "active"
            )

            saved_binding, prior_other_bindings = self._apply_paper_binding_updates(
                paper_store=paper_store,
                acct_id=acct_id,
                prior_binding=prior_binding,
                current=current,
                eff_follow=eff_follow,
                eff_price_mode=eff_price_mode,
                now=req.now,
            )

            try:
                activated = self._store.activate_version(
                    current.strategy_id,
                    now=req.now,
                    expected_revision=current.revision,
                    auto_follow_paper=eff_follow,
                    paper_price_mode=eff_price_mode,
                )
            except Exception as exc:
                self._compensate_paper_binding(
                    prior_binding=prior_binding,
                    written_binding=saved_binding,
                    prior_other_bindings=prior_other_bindings,
                )
                if isinstance(exc, StrategyLifecycleError):
                    raise AppConflictError(str(exc)) from exc
                raise

            if activated is None:
                self._compensate_paper_binding(
                    prior_binding=prior_binding,
                    written_binding=saved_binding,
                    prior_other_bindings=prior_other_bindings,
                )
                raise AppNotFoundError(f"strategy v3 not found: {current.strategy_id}")

            # Commit dedicated Paper account ONLY after strategy activation
            # succeeded; if account creation fails, roll back BOTH the
            # strategy spec versions and paper_store bindings so no partial
            # active+auto_follow state survives.
            account_created = False
            if dedicated_draft is not None:
                try:
                    self._commit_dedicated_paper_account(*dedicated_draft)
                except Exception:
                    for prev_spec in prior_versions:
                        self._store.save(prev_spec)
                    self._compensate_paper_binding(
                        prior_binding=prior_binding,
                        written_binding=saved_binding,
                        prior_other_bindings=prior_other_bindings,
                    )
                    raise
                account_created = True

            # A direct account edit may have committed during the metadata write.
            # Never send a superseded binding as evidence of current ownership.
            if paper_store.get_auto_follow_binding(acct_id) != saved_binding:
                return StrategyActivationOutput(spec=activated)
            receipt = self._receipt_from_binding(
                saved_binding,
                account_created=account_created,
                initial_cash=req.initial_cash if account_created else None,
                rebound_from_strategy_id=rebound_from_id,
                rebound_from_strategy_name=rebound_from_name,
            )
            return StrategyActivationOutput(spec=activated, paper_binding=receipt)

    def _preflight_paper_binding(
        self,
        *,
        spec: StrategySpec,
        mode: Literal["auto_create_dedicated", "bind_existing"],
        target_paper_account_id: str | None,
        confirm_rebind: bool,
        expected_bound_strategy_id: str | None,
    ) -> tuple[
        str,
        bool,
        PaperAutoFollowBinding | None,
        str | None,
        str | None,
    ]:
        paper_store, account_journal = self._require_paper_stores()
        if mode == "auto_create_dedicated":
            acct_id = f"paper:{spec.strategy_id}"
            existing_acct = account_journal.get_account(acct_id)
            if (
                existing_acct is not None
                and existing_acct.kind is not AccountKind.PAPER
            ):
                raise AppConflictError(
                    f"dedicated account '{acct_id}' exists with non-PAPER kind"
                )
            needs_create = existing_acct is None
        else:
            if not target_paper_account_id or not target_paper_account_id.strip():
                raise AppCommandError(
                    "target_paper_account_id is required when "
                    "paper_binding_mode='bind_existing'"
                )
            acct_id = target_paper_account_id.strip()
            existing_acct = account_journal.get_account(acct_id)
            if existing_acct is None:
                raise AppNotFoundError(f"paper account not found: {acct_id}")
            if existing_acct.kind is not AccountKind.PAPER:
                raise AppConflictError(
                    f"target account '{acct_id}' is not a PAPER account"
                )
            needs_create = False

        prior_binding = paper_store.get_auto_follow_binding(acct_id)
        rebound_from_id: str | None = None
        rebound_from_name: str | None = None
        if (
            prior_binding is not None
            and prior_binding.auto_follow
            and prior_binding.strategy_id != spec.strategy_id
        ):
            bound_spec = self._store.get(prior_binding.strategy_id)
            bound_name = (
                bound_spec.name if bound_spec is not None else prior_binding.strategy_id
            )
            if not confirm_rebind or (
                expected_bound_strategy_id is not None
                and expected_bound_strategy_id != prior_binding.strategy_id
            ):
                raise AppConflictError(
                    f"Paper account '{acct_id}' is already bound to strategy "
                    f"'{bound_name}' ({prior_binding.strategy_id}). "
                    "Review the current binding before confirming.",
                    code="PAPER_ACCOUNT_BOUND_CONFLICT",
                    target_paper_account_id=acct_id,
                    bound_strategy_id=prior_binding.strategy_id,
                    bound_strategy_name=bound_name,
                )
            rebound_from_id = prior_binding.strategy_id
            rebound_from_name = bound_name
        elif expected_bound_strategy_id is not None:
            raise AppConflictError(
                "原 Paper 绑定已解除或变更。请重新核对目标账户。",
                code="PAPER_BINDING_CHANGED",
            )

        return acct_id, needs_create, prior_binding, rebound_from_id, rebound_from_name

    def _build_dedicated_paper_account_draft(
        self,
        *,
        account_id: str,
        account_name: str,
        initial_cash: float,
        now: datetime,
    ) -> tuple[AccountDefinition, AccountEventDraft]:
        trade_date_s = self._resolve_opening_trade_date(now.date())
        idem_key = f"strategy-v3-auto:{account_id}"
        event_key = f"paper-opening:{idem_key}"
        digest = sha256(f"{account_id}\x00{idem_key}".encode()).hexdigest()
        try:
            acct = AccountDefinition(
                account_id=account_id,
                kind=AccountKind.PAPER,
                name=account_name,
                opened_at=now,
                currency="CNY",
            )
            draft = AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id=f"account-event:{digest[:32]}",
                trade_date=trade_date_s,
                settlement_date=trade_date_s,
                recorded_at=now,
                idempotency_key=event_key,
                actor="paper-engine:strategy-v3-activate",
                source=AccountEventSource.PAPER_ENGINE,
                gross_amount=Decimal(str(initial_cash)),
            )
            # Validate opening event invariants upfront before DB writes.
            create_account_event(account=acct, draft=draft)
        except AccountLedgerError as exc:
            raise AppCommandError(str(exc)) from exc
        return acct, draft

    def _commit_dedicated_paper_account(
        self,
        acct: AccountDefinition,
        draft: AccountEventDraft,
    ) -> None:
        _, account_journal = self._require_paper_stores()
        try:
            persisted = account_journal.create_account(acct)
            event = create_account_event(account=persisted, draft=draft)
            account_journal.append(event)
        except AccountLedgerError as exc:
            raise AppCommandError(str(exc)) from exc

    def _compensate_paper_binding(
        self,
        *,
        prior_binding: PaperAutoFollowBinding | None,
        written_binding: PaperAutoFollowBinding,
        prior_other_bindings: tuple[PaperAutoFollowBinding, ...] = (),
    ) -> None:
        if self._paper_store is None:
            return
        self._replace_if_current(
            written_binding,
            prior_binding or replace(written_binding, auto_follow=False),
        )
        self._restore_disabled_bindings(
            prior_other_bindings, written_binding.updated_at
        )

    def _replace_if_current(
        self, written: PaperAutoFollowBinding, replacement: PaperAutoFollowBinding
    ) -> None:
        # A later account edit owns the row, even when the strategy ID is unchanged.
        if self._paper_store is not None:
            with suppress(PaperBindingChangedError):
                self._paper_store.upsert_auto_follow_binding(
                    replacement, expected=written
                )

    def _restore_disabled_bindings(
        self, prior: Iterable[PaperAutoFollowBinding], now: datetime
    ) -> None:
        for binding in prior:
            self._replace_if_current(
                replace(binding, auto_follow=False, updated_at=now), binding
            )

    def _release_paper_bindings(self, strategy_id: str, now: datetime) -> None:
        if self._paper_store is not None:
            self._paper_store.disable_auto_follow_for_strategy(strategy_id, now)

    def archive(self, strategy_id: str) -> StrategySpec:
        """Archive the strategy and release only the bindings it still owns."""
        with self._activation_guard():
            now = self._clock_fn()
            try:
                archived = self._store.archive_strategy(strategy_id, now=now)
            except StrategyLifecycleError as exc:
                raise AppConflictError(str(exc)) from exc
            if archived is None:
                raise AppNotFoundError(f"strategy v3 not found: {strategy_id}")
            self._release_paper_bindings(strategy_id, now)
            return archived

    def delete_draft(self, strategy_id: str) -> bool:
        """Delete a draft-only StrategySpec; reject active or archived strategies."""
        deleter = getattr(self._store, "delete_draft_strategy", None)
        if not callable(deleter):
            raise AppCommandError(
                "configured strategy store does not support draft deletion"
            )
        try:
            deleted = bool(deleter(strategy_id))
        except StrategyLifecycleError as exc:
            raise AppCommandError(str(exc), code="STRATEGY_NOT_DRAFT") from exc
        if not deleted:
            raise AppNotFoundError(f"strategy v3 not found: {strategy_id}")
        return True

    def clone(
        self,
        strategy_id: str,
        *,
        new_strategy_id: str | None = None,
        new_name: str | None = None,
    ) -> StrategySpec:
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
        except StrategySpecValidationError as exc:
            raise AppCommandError(str(exc)) from exc
        if cloned is None:
            raise AppNotFoundError(f"strategy v3 not found: {strategy_id}")
        return cloned

    @staticmethod
    def _build_screen_config(
        spec: StrategySpec,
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
            allocation_method=spec.allocation.allocation_method,
            cash_target=spec.allocation.cash_target,
            max_single_weight=spec.allocation.max_single_weight,
            min_weight=spec.allocation.min_weight,
            turnover_penalty_lambda=spec.allocation.turnover_penalty_lambda,
            max_industry_weight=spec.allocation.max_industry_weight,
            macro_regime_filter=spec.regime.macro_regime_filter,
            breadth_min_ratio=spec.regime.breadth_min_ratio,
            april_small_cap_empty=spec.regime.april_small_cap_empty,
            benchmark_ma_window=spec.regime.benchmark_ma_window,
            trailing_stop_rate=spec.regime.trailing_stop_rate,
            trailing_stop_mode=spec.regime.trailing_stop_mode,
            trailing_stop_value=spec.regime.trailing_stop_value,
            target_vol_annual=spec.regime.target_vol_annual,
            defensive_asset_instrument_id=spec.regime.defensive_asset_instrument_id,
            commission_rate=spec.execution.commission_rate,
            stamp_duty_rate=spec.execution.stamp_duty_rate,
            transfer_fee_rate=spec.execution.transfer_fee_rate,
            base_slippage_bps=spec.execution.base_slippage_bps,
            impact_model=spec.execution.impact_model,
            impact_y=(
                spec.execution.impact_y
                if spec.execution.impact_model == "square_root"
                else 0.0
            ),
            max_adv_participation=spec.execution.max_adv_participation,
            is_etf=(spec.universe.asset_class == "etf"),
        )

    def _screen_spec(
        self, strategy_id: str, version: int | None, expected_hash: str | None
    ) -> StrategySpec:
        spec = self.get_strategy(strategy_id, version=version)
        if expected_hash is not None and expected_hash != spec.spec_hash:
            raise AppConflictError(
                "策略版本与提交时的摘要不匹配。请重新读取草稿",
                error_code="STRATEGY_VERSION_CONFLICT",
            )
        return spec

    def _screen_generation(self) -> int | None:
        return (
            self._lake_market.lake_query.latest_generation_id()
            if self._lake_market is not None
            else None
        )

    def _bind_screen(
        self,
        screen: FastScreenOutput,
        spec: StrategySpec,
        *,
        clock: QueryClock,
        start: date,
        end: date,
        cutoff: date,
        cash: float,
        generation: int | None,
    ) -> FastScreenOutput:
        if generation != self._screen_generation():
            raise AppConflictError(
                "研究期间行情代际已改变。请重新计算",
                error_code="RESEARCH_INPUTS_CHANGED",
            )
        days = screen.result.dates
        if days and (min(days) < start.isoformat() or max(days) > cutoff.isoformat()):
            raise AppCommandError(
                "净值日期越过可见行情区间", error_code="RESEARCH_WINDOW_MISMATCH"
            )
        return replace(
            screen,
            inputs=ScreenInputs(
                strategy_id=spec.strategy_id,
                strategy_version=spec.version,
                spec_hash=spec.spec_hash,
                start_date=start,
                end_date=end,
                as_of_date=clock.as_of_date,
                phase=clock.phase,
                effective_start_date=date.fromisoformat(days[0]) if days else None,
                effective_end_date=date.fromisoformat(days[-1]) if days else None,
                initial_cash=cash,
                data_generation=generation,
                price_mode=spec.execution.price_mode,
                cost_hash=sha256(
                    json_dumps_bytes(spec.execution.to_canonical_dict())
                ).hexdigest(),
            ),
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
        version: int | None = None,
        expected_spec_hash: str | None = None,
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
    ) -> FastScreenOutput:
        """Run Track 1 vectorized fast-screen directly from a 5-block StrategySpec."""
        spec = self._screen_spec(strategy_id, version, expected_spec_hash)
        clock, cutoff = resolve_backtest_clock_cutoff(
            start_date, end_date, as_of_date=as_of_date, phase=phase
        )
        generation = self._screen_generation()
        cfg = self._build_screen_config(spec, initial_cash=initial_cash)
        screen = self._dual_speed.run_fast_screen(
            FastScreenRequest(
                expression=spec.alpha.composite_expression,
                clock=clock,
                start_date=start_date,
                end_date=cutoff,
                asset_class=spec.universe.asset_class,
                strategy_family=spec.strategy_id,
                instrument_ids=spec.universe.instrument_ids,
                mask=spec_to_mask_config(spec),
                preprocess=spec_to_preprocess_config(spec),
                config=cfg,
                min_market_cap=spec.universe.min_market_cap,
                max_market_cap=spec.universe.max_market_cap,
                filter_rules=spec.alpha.filter_rules,
                spec_hash=spec.spec_hash,
                record_trial=record_trial,
            )
        )

        return self._bind_screen(
            screen,
            spec,
            clock=clock,
            start=start_date,
            end=end_date,
            cutoff=cutoff,
            cash=initial_cash,
            generation=generation,
        )

    def generate_pit_target_weights(
        self,
        strategy_id: str,
        *,
        start_date: date,
        end_date: date,
        as_of_date: date | None = None,
        version: int | None = None,
        rebalance_dates_override: frozenset[str] | None = None,
    ) -> dict[str, dict[int, float]]:
        """Generate PIT next-session target weights from a StrategySpec on the fly."""
        spec = self.get_strategy(strategy_id, version=version)
        clock = QueryClock.post_close(as_of_date or end_date)
        cfg = self._build_screen_config(spec, initial_cash=1_000_000.0)
        return self._dual_speed.generate_pit_target_weights(
            FastScreenRequest(
                expression=spec.alpha.composite_expression,
                clock=clock,
                start_date=start_date,
                end_date=end_date,
                asset_class=spec.universe.asset_class,
                strategy_family=spec.strategy_id,
                instrument_ids=spec.universe.instrument_ids,
                mask=spec_to_mask_config(spec),
                preprocess=spec_to_preprocess_config(spec),
                config=cfg,
                min_market_cap=spec.universe.min_market_cap,
                max_market_cap=spec.universe.max_market_cap,
                filter_rules=spec.alpha.filter_rules,
                spec_hash=spec.spec_hash,
                record_trial=False,
            ),
            rebalance_dates_override=rebalance_dates_override,
        )

    def run_full_backtest(
        self,
        strategy_id: str,
        request: FullBacktestRequest,
    ) -> FullBacktestOutput:
        """Run realistic Track-2 validation (event-driven engine + WF + Capacity)."""
        spec = self._screen_spec(
            strategy_id, request.strategy_version, request.expected_spec_hash
        )
        generation = self._screen_generation()
        t2 = None
        if self._lake_market is not None and self._backtest_services is not None:
            t2 = run_strategy_track2(
                Track2RunRequest(
                    spec=spec,
                    code_version=request.code_version,
                    start_date=request.start_date,
                    end_date=request.end_date,
                    as_of_date=request.as_of_date,
                    phase=request.phase,
                    initial_cash=request.initial_cash,
                ),
                lake_market=self._lake_market,
                dual_speed=self._dual_speed,
                backtest_services=self._backtest_services,
            )
        return self.complete_validation(
            spec, request, generation=generation, finish_track2=lambda: t2
        )

    def complete_validation(
        self,
        spec: StrategySpec,
        request: FullBacktestRequest,
        *,
        generation: int | None,
        finish_track2: Callable[[], Track2RunOutput | None],
    ) -> FullBacktestOutput:
        """Evaluate the same validation window without resubmitting the simulation."""
        clock, cutoff = resolve_backtest_clock_cutoff(
            request.start_date,
            request.end_date,
            as_of_date=request.as_of_date,
            phase=request.phase,
        )
        cfg = self._build_screen_config(spec, initial_cash=request.initial_cash)

        score_walk_forward: Callable[[TrialSnapshot], WalkForwardOutput] | None = None
        if request.include_walk_forward:
            score_walk_forward = self._dual_speed.prepare_studio_walk_forward(
                WalkForwardRequest(
                    expression_template=spec.alpha.composite_expression,
                    clock=clock,
                    start_date=request.start_date,
                    end_date=cutoff,
                    asset_class=spec.universe.asset_class,
                    strategy_family=spec.strategy_id,
                    instrument_ids=spec.universe.instrument_ids,
                    mask=spec_to_mask_config(spec),
                    preprocess=spec_to_preprocess_config(spec),
                    base_config=cfg,
                    min_market_cap=spec.universe.min_market_cap,
                    max_market_cap=spec.universe.max_market_cap,
                    filter_rules=spec.alpha.filter_rules,
                    spec_hash=spec.spec_hash,
                    record_trials=False,
                )
            )
        cap_out: CapacityCurveOutput | None = None
        if request.include_capacity_curve:
            try:
                cap_out = self._dual_speed.run_capacity_curve(
                    CapacityCurveRequest(
                        expression=spec.alpha.composite_expression,
                        clock=clock,
                        start_date=request.start_date,
                        end_date=cutoff,
                        asset_class=spec.universe.asset_class,
                        instrument_ids=spec.universe.instrument_ids,
                        mask=spec_to_mask_config(spec),
                        preprocess=spec_to_preprocess_config(spec),
                        base_config=cfg,
                        capital_levels=request.capital_tiers,
                        min_market_cap=spec.universe.min_market_cap,
                        max_market_cap=spec.universe.max_market_cap,
                        filter_rules=spec.alpha.filter_rules,
                    )
                )
            except (AppCommandError, ValueError):
                cap_out = None

        # The worker validates every observed input before committing the trial.
        track2 = finish_track2()
        run_id: str | None = None
        engine_track: Literal["track1", "track2"] = "track2"
        verified_spec_hash: str | None = spec.spec_hash
        rule_triggers: RuleTriggerSummary | None = None
        total_trades = 0
        final_nav: float | None = None

        if track2 is not None:
            screen = track2.screen
            run_id = track2.run_id
            engine_track = track2.engine_track
            verified_spec_hash = track2.verified_spec_hash
            rule_triggers = track2.rule_triggers
            total_trades = track2.total_trades
            final_nav = track2.final_nav
        else:
            screen = self.run_fast_screen(
                spec.strategy_id,
                start_date=request.start_date,
                end_date=request.end_date,
                as_of_date=request.as_of_date,
                initial_cash=request.initial_cash,
                record_trial=True,
                phase=request.phase,
                version=spec.version,
                expected_spec_hash=spec.spec_hash,
            )
            res = screen.result
            engine_track = "track1"
            final_nav = res.nav[-1] if res.nav else request.initial_cash
            rule_triggers = RuleTriggerSummary(
                breadth_de_risk_days=res.breadth_de_risk_days,
                macro_de_risk_days=res.macro_defensive_days,
                benchmark_ma_de_risk_days=res.benchmark_ma_off_days,
                april_empty_days=res.april_empty_days,
                trailing_stop_exits=res.trailing_stop_exits,
                single_weight_cap_clips=res.single_weight_cap_clips,
                min_weight_drops=res.min_weight_drops,
                adv_capped_orders=res.adv_capped_orders,
            )

        return FullBacktestOutput(
            strategy_id=spec.strategy_id,
            strategy_version=spec.version,
            spec_hash=spec.spec_hash,
            screen=self._bind_screen(
                screen,
                spec,
                clock=clock,
                start=request.start_date,
                end=request.end_date,
                cutoff=cutoff,
                cash=request.initial_cash,
                generation=generation,
            ),
            walk_forward=score_walk_forward(screen.trials)
            if score_walk_forward is not None
            else None,
            capacity=cap_out,
            run_id=run_id,
            engine_track=engine_track,
            verified_spec_hash=verified_spec_hash,
            rule_triggers=rule_triggers,
            total_trades=total_trades,
            final_nav=final_nav,
        )


def _has_screener_basis(
    panel: pl.DataFrame,
    basis: date,
    instrument_ids: tuple[int, ...] | None,
) -> bool:
    """Check the scheduled close before applying exclusions such as suspension."""
    if panel.is_empty() or panel.get_column("trade_date").max() != basis:
        return False
    if instrument_ids is None:
        return True
    observed = panel.get_column("instrument_id").filter(
        panel.get_column("trade_date") == basis
    )
    return bool(instrument_ids) and set(instrument_ids).issubset(observed)


def _can_evaluate_screener(
    panel: pl.DataFrame,
    basis: date,
    spec: ScreenerSpec,
    rules: tuple[ScreenerFilterRule, ...],
) -> bool:
    """A mask can exclude everyone. Missing inputs for every eligible row cannot."""
    required = {"score"}
    if (
        spec.universe.min_market_cap is not None
        or spec.universe.max_market_cap is not None
    ):
        required.add("eq.total_market_cap")
    for rule in rules:
        name = rule.column.strip()
        required.add(name if name in panel.columns else normalize_dsl_column_name(name))
    eligible = (pl.col("trade_date") == basis) & pl.col(TRADABLE_MASK_COL)
    # Leave unknown column diagnostics to the runner.
    columns = sorted(required.intersection(panel.columns))
    visible = panel.select(pl.col(columns).filter(eligible))
    usable = pl.all_horizontal(pl.all().cast(pl.Float64, strict=False).is_finite())
    return visible.is_empty() or bool(visible.select(usable.any()).item())


class ScreenerService:
    """Block 1+2 Screener v2 execution, change list & lossless draft conversion."""

    def __init__(
        self,
        *,
        screener_store: ScreenerStorePort,
        strategy_store: StrategySpecStorePort,
        panel_builder: FactorPanelBuilder,
        reference_store: ReferenceReaderPort,
        compiler: ExpressionCompiler | None = None,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._screener_store = screener_store
        self._strategy_store = strategy_store
        self._panel_builder = panel_builder
        self._reference_store = reference_store
        self._compiler = compiler if compiler is not None else ExpressionCompiler()
        self._runner = ScreenerBlockRunner(
            score_col="score",
            tradable_col=TRADABLE_MASK_COL,
            column_resolver=normalize_dsl_column_name,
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
            err = wrap_compile_error(exc)
            raise AppValidationError(
                str(err),
                error_code=err.error_code,
                details=err.details,
            ) from exc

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
            exclude_non_standard_audit=u.exclude_non_standard_audit,
            exclude_face_value_delisting_risk=u.exclude_face_value_delisting_risk,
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

        temporal_ctx = self._build_temporal_context(as_of_date, phase=phase)
        if temporal_ctx is None or not _has_screener_basis(
            panel, temporal_ctx.basis_close_date, u.instrument_ids
        ):
            raise AppCommandError(
                f"{as_of_date} 筛选依据不足。请核对交易日历和收盘行情覆盖。",
                error_code="SCREENER_DATA_UNAVAILABLE",
            )
        sparklines: dict[int, tuple[float, ...]] = {}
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
        if not _can_evaluate_screener(
            scored_panel, temporal_ctx.basis_close_date, spec, all_rules
        ):
            raise AppCommandError(
                f"{as_of_date} 筛选依据不足。请核对指标历史窗口和数据覆盖。",
                error_code="SCREENER_DATA_UNAVAILABLE",
            )
        # Attach ticker and name from reference_store instrument_master
        inst_rows = self._reference_store.list_instruments()
        if inst_rows:
            meta_df = pl.DataFrame(
                [
                    {
                        "instrument_id": r.instrument_id,
                        "ticker": r.vendor_code,
                        "name": r.name,
                    }
                    for r in inst_rows
                ],
                schema={
                    "instrument_id": pl.Int64,
                    "ticker": pl.String,
                    "name": pl.String,
                },
            )
            drop_cols = [
                c for c in ("ticker", "ts_code", "name") if c in scored_panel.columns
            ]
            if drop_cols:
                scored_panel = scored_panel.drop(drop_cols)
            scored_panel = scored_panel.join(meta_df, on="instrument_id", how="left")
        # Build 10-day close sparklines strictly <= as_of_date
        if "close" in scored_panel.columns:
            tail10 = (
                scored_panel.filter(pl.col("trade_date") <= as_of_date)
                .sort(["instrument_id", "trade_date"])
                .group_by("instrument_id", maintain_order=True)
                .tail(10)
            )
            for row in tail10.select("instrument_id", "close").iter_rows(named=True):
                if row["close"] is not None:
                    iid = int(row["instrument_id"])
                    sparklines[iid] = (
                        *sparklines.get(iid, ()),
                        float(row["close"]),
                    )

        prior_runs = self._screener_store.list_recent_prior_same_spec_runs(
            spec.screener_id,
            spec_hash=spec.spec_hash,
            before_date=as_of_date,
            as_of_phase="POST_CLOSE",
            limit=30,
        )
        entry_thr, exit_thr = self._resolve_rank_thresholds(spec)
        try:
            raw_snapshot = self._runner.run_on_panel(
                spec=spec,
                scored_panel=scored_panel,
                trade_date=as_of_date,
                as_of_phase=phase,
                created_at=self._clock_fn(),
                sparklines=sparklines,
            )
            snapshot = self._runner.enrich_snapshot(
                raw_snapshot,
                prior_snapshots=prior_runs,
                entry_rank_threshold=entry_thr,
                exit_rank_threshold=exit_thr,
                temporal_context=temporal_ctx,
            )
        except StrategySpecValidationError as exc:
            raise AppCommandError(str(exc)) from exc
        if save_run:
            self._screener_store.save_run(snapshot)
        return snapshot

    def _resolve_rank_thresholds(self, spec: ScreenerSpec) -> tuple[int, int]:
        for active in self._strategy_store.list_active():
            if active.source_screener_id == spec.screener_id:
                return active.allocation.enter_rank, active.allocation.exit_rank
        enter_rank = spec.alpha.top_k
        exit_rank = max(enter_rank, round(enter_rank * 1.5))
        return enter_rank, exit_rank

    def _build_temporal_context(
        self,
        observation_date: date,
        *,
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
    ) -> ScreenerTemporalContext | None:
        calendar = self._reference_store
        try:
            basis = (
                calendar.prev_trading_day(observation_date)
                if phase == "PRE_OPEN"
                else observation_date
            )
        except LookupError:
            return None
        next_exec = confirmed_next_session(calendar, basis)
        if next_exec is None or next_exec < observation_date:
            return None
        return ScreenerTemporalContext(
            observation_date=observation_date,
            basis_close_date=basis,
            earliest_executable_date=next_exec,
        )

    def get_daily_changes(
        self,
        *,
        observation_date: date,
        screener_ids: tuple[str, ...] | None = None,
        phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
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
                as_of_phase=phase,
            )
            prior = self._screener_store.get_latest_prior_same_spec_run(
                spec.screener_id,
                spec_hash=spec.spec_hash,
                before_date=observation_date,
                as_of_phase="POST_CLOSE",
            )
            pairs.append((current, prior))
        # A morning run may already be executable today. A missing snapshot
        # only gives the target for the upcoming close, never a confirmed run.
        contexts = {
            current.temporal_context for current, _ in pairs if current is not None
        }
        if not contexts or contexts == {None}:
            context = self._build_temporal_context(observation_date)
        elif len(contexts) == 1:
            context = contexts.pop()
        else:
            context = None
        return self._runner.compute_change_list(
            observation_date=observation_date,
            watched_pairs=pairs,
            temporal_context=context,
        )

    def upsert_watched_filter_from_input(
        self,
        data: ScreenerSpecInput,
        *,
        enabled: bool = True,
    ) -> ScreenerSpec:
        """Save or update a watched screener from application input."""
        return self.upsert_watched_filter(to_screener_spec(data), enabled=enabled)

    def delete_watched_filter(self, screener_id: str) -> bool:
        """Delete a daily watched screener definition by id."""
        deleter = getattr(self._screener_store, "delete_watched_filter", None)
        if not callable(deleter):
            raise AppCommandError(
                "configured screener store does not support watched screener deletion"
            )
        deleted = bool(deleter(screener_id))
        if not deleted:
            raise AppNotFoundError(f"watched screener not found: {screener_id}")
        return True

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
    ) -> StrategySpec:
        """Convert application-layer Screener input to a saved StrategySpec Draft."""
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
    ) -> StrategySpec:
        """Convert Screener Block 1+2 to a saved StrategySpec Draft with 0% loss."""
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
        deps.append("eq.total_market_cap")
    for rule in filter_rules:
        col = normalize_dsl_column_name(rule.column.strip())
        if col.startswith(("eq.", "fin.", "etf.", "macro.")):
            deps.append(col)
    return tuple(dict.fromkeys(deps))
