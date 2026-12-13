"""Wave 2 post-close Active strategy signal generation and Paper auto-follow."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import Literal, cast
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_execution.paper.session import (
    PaperAutoFollowBinding,
    PaperAutoFollowPriceMode,
    PaperSession,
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
from ditto_strategy.spec_v3 import (
    EodSignalItemV3,
    EodSignalPackageV3,
    SQLiteEodSignalV3Store,
    SQLiteStrategySpecV3Store,
    StrategySpecV3,
    apply_buffer_selection,
    rank_scores,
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
    "PaperAutoFollowRunReceipt",
    "Wave2AutomationStores",
    "Wave2EodSignalAutomation",
    "Wave2SignalRunReceipt",
    "spec_v3_to_mask_config",
    "spec_v3_to_preprocess_config",
]

_LOGGER = logging.getLogger(__name__)
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_APRIL_MONTH = 4
_WEEKEND_WEEKDAY = 5


@dataclass(frozen=True, slots=True)
class Wave2AutomationStores:
    """Persisted store bundle consumed by Wave2EodSignalAutomation."""

    strategy_store: SQLiteStrategySpecV3Store
    signal_store: SQLiteEodSignalV3Store
    control_store: StateControlStore
    paper_store: PaperSessionStorePort
    account_journal: AccountEventJournalPort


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
class Wave2SignalRunReceipt:
    """Outcome of running Wave 2 post-close signals and Paper auto-follow."""

    signal_date: date
    generated_packages: tuple[EodSignalPackageV3, ...]
    paper_receipts: tuple[PaperAutoFollowRunReceipt, ...]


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
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._strategy_store = stores.strategy_store
        self._signal_store = stores.signal_store
        self._control_store = stores.control_store
        self._paper_store = stores.paper_store
        self._account_journal = stores.account_journal
        self._panel_builder = panel_builder
        self._lake_query = lake_query
        self._operate_paper = operate_paper
        self._compiler = compiler if compiler is not None else ExpressionCompiler()
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)
        self._rebuilder = AccountLedgerRebuilder()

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
        for spec in self._strategy_store.list_active():
            pkg = self.generate_signal_package(spec, signal_date=target_date)
            packages.append(pkg)

        return Wave2SignalRunReceipt(
            signal_date=target_date,
            generated_packages=tuple(packages),
            paper_receipts=tuple(paper_receipts),
        )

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

        # Block 3 · April small-cap empty rule
        if (
            spec.regime.april_small_cap_empty
            and intended_trade_date.month == _APRIL_MONTH
        ):
            pkg = EodSignalPackageV3(
                package_id=_package_id(spec.strategy_id, spec.version, signal_date),
                strategy_id=spec.strategy_id,
                strategy_version=spec.version,
                strategy_name=spec.name,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                spec_hash=spec.spec_hash,
                created_at=now,
                items=(),
                regime_active=False,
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
        lookback = max(compiled.analysis.lookback, 20)
        panel = self._panel_builder.build_panel(
            PanelBuildRequest(
                clock=clock,
                start_date=signal_date,
                end_date=signal_date,
                asset_class=spec.universe.asset_class,
                dependencies=compiled.analysis.dependencies,
                lookback_days=lookback,
                instrument_ids=spec.universe.instrument_ids,
                mask_config=mask_cfg,
            )
        )
        if panel.is_empty():
            pkg = EodSignalPackageV3(
                package_id=_package_id(spec.strategy_id, spec.version, signal_date),
                strategy_id=spec.strategy_id,
                strategy_version=spec.version,
                strategy_name=spec.name,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                spec_hash=spec.spec_hash,
                created_at=now,
                items=(),
                regime_active=True,
                regime_note="empty_panel",
            )
            return self._signal_store.save_package(pkg)

        masked, _ = apply_tradable_mask(panel, mask_cfg)
        evaluated = compiled.evaluate(masked, output="__alpha_score__")
        preprocessed = apply_factor_preprocessing(
            evaluated,
            factor_col="__alpha_score__",
            config=spec_v3_to_preprocess_config(spec),
        )
        day_df = preprocessed.filter(pl.col("trade_date") == signal_date)
        if day_df.is_empty():
            pkg = EodSignalPackageV3(
                package_id=_package_id(spec.strategy_id, spec.version, signal_date),
                strategy_id=spec.strategy_id,
                strategy_version=spec.version,
                strategy_name=spec.name,
                signal_date=signal_date,
                intended_trade_date=intended_trade_date,
                spec_hash=spec.spec_hash,
                created_at=now,
                items=(),
                regime_active=True,
                regime_note="no_bars_on_signal_date",
            )
            return self._signal_store.save_package(pkg)

        eligible_df = day_df.filter(pl.col(TRADABLE_MASK_COL).fill_null(False))
        row_by_id: dict[int, dict[str, object]] = {
            int(r["instrument_id"]): r for r in day_df.iter_rows(named=True)
        }
        scores: dict[int, float] = {}
        for row in eligible_df.iter_rows(named=True):
            raw_s = row.get("__alpha_score__")
            if raw_s is not None:
                scores[int(row["instrument_id"])] = float(raw_s)

        ranked = rank_scores(scores)
        buffer_res = apply_buffer_selection(
            current_holdings=prior_holdings,
            ranked_candidates=ranked,
            enter_rank=spec.allocation.enter_rank,
            exit_rank=spec.allocation.exit_rank,
            target_count=spec.allocation.enter_rank,
        )
        rank_by_id = {c.instrument_id: c.rank for c in ranked}
        selected = buffer_res.selected
        investable = 1.0 - spec.allocation.cash_target
        per_w = (
            min(spec.allocation.max_single_weight, investable / len(selected))
            if selected
            else 0.0
        )

        # Look up instrument master metadata and industry labels
        inst_meta = {
            row.instrument_id: row for row in self._control_store.list_instruments()
        }
        ind_map = self._industry_map(signal_date)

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
                    signal_id=_signal_id(spec.strategy_id, signal_date, iid, direction),
                    instrument_id=iid,
                    ts_code=meta.ts_code if meta is not None else f"{iid:06d}",
                    name=meta.name if meta is not None else f"Instrument-{iid}",
                    direction=direction,
                    target_weight=round(per_w, 6),
                    score=round(scores.get(iid, 0.0), 6),
                    rank=rank_by_id.get(iid, 9999),
                    reference_price=max(ref_price, 0.01),
                    is_one_word_limit=bool(row.get("is_one_word_limit", False)),
                    is_suspended=bool(row.get("is_suspended", False)),
                    has_recent_unlock_30d=bool(row.get("has_recent_unlock_30d", False)),
                    industry=ind_map.get(iid, "Unclassified"),
                )
            )
        for iid in buffer_res.exited:
            row = row_by_id.get(iid, {})
            meta = inst_meta.get(iid)
            ref_price = _row_float(row, "close", _row_float(row, "adj_close", 1.0))
            items.append(
                EodSignalItemV3(
                    signal_id=_signal_id(spec.strategy_id, signal_date, iid, "sell"),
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

        pkg = EodSignalPackageV3(
            package_id=_package_id(spec.strategy_id, spec.version, signal_date),
            strategy_id=spec.strategy_id,
            strategy_version=spec.version,
            strategy_name=spec.name,
            signal_date=signal_date,
            intended_trade_date=intended_trade_date,
            spec_hash=spec.spec_hash,
            created_at=now,
            items=tuple(items),
            regime_active=True,
        )
        return self._signal_store.save_package(pkg)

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
            self._paper_store.create_session(session)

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
        equity = self._estimate_auto_follow_equity(snapshot, current_qty, bars)
        sells, buys = self._plan_rebalance_orders(
            all_iids=all_iids,
            current_qty=current_qty,
            target_weights=target_weights,
            equity=equity,
            bars=bars,
            inst_meta=inst_meta,
            price_mode=binding.price_mode,
        )
        filled, deferred, rejected = self._execute_planned_orders(
            session_id=session_id,
            binding=binding,
            pkg_signal_date=pkg.signal_date,
            trade_date=trade_date,
            order_batches=(("sell", sells), ("buy", buys)),
            bars=bars,
            inst_meta=inst_meta,
        )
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

    @staticmethod
    def _estimate_auto_follow_equity(
        snapshot: PortfolioSnapshot,
        current_qty: dict[int, int],
        bars: dict[int, _ExecBar],
    ) -> float:
        cost_by_iid = {
            int(p.instrument_id): float(p.average_cost) for p in snapshot.positions
        }
        equity = float(snapshot.cash.available)
        for iid, qty in current_qty.items():
            bar = bars.get(iid)
            px = (
                bar.open
                if bar is not None and bar.open > 0.0
                else cost_by_iid.get(iid, 0.0)
            )
            equity += qty * px
        return equity

    @staticmethod
    def _plan_rebalance_orders(
        *,
        all_iids: list[int],
        current_qty: dict[int, int],
        target_weights: dict[int, float],
        equity: float,
        bars: dict[int, _ExecBar],
        inst_meta: dict[int, InstrumentMasterRow],
        price_mode: PaperAutoFollowPriceMode,
    ) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
        sells: list[tuple[int, int]] = []
        buys: list[tuple[int, int]] = []
        for iid in all_iids:
            bar = bars.get(iid)
            if bar is None:
                continue
            ref_px = _pick_bar_price(bar, price_mode)
            if ref_px <= 0.0:
                continue
            meta = inst_meta.get(iid)
            lot, _ = board_lot_step(
                instrument_code=meta.ts_code if meta is not None else "",
                board=meta.board if meta is not None else None,
            )
            cur = current_qty.get(iid, 0)
            tgt_w = target_weights.get(iid, 0.0)
            raw_tgt_qty = int((equity * tgt_w) // ref_px)
            tgt_qty = (raw_tgt_qty // lot) * lot if tgt_w > 0.0 else 0
            delta = tgt_qty - cur
            if delta < 0:
                sells.append((iid, abs(delta)))
            elif delta >= lot:
                buys.append((iid, (delta // lot) * lot))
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
                idem = f"auto:{session_id}:{side}:{iid}:{qty}:{binding.price_mode}"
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

    def _industry_map(self, as_of_date: date) -> dict[int, str]:
        try:
            df = self._lake_query.query(
                "ref_industry_member",
                clock=QueryClock.post_close(as_of_date),
            )
        except Exception:
            return {}
        if df.is_empty() or "instrument_id" not in df.columns:
            return {}
        name_col = "l1_name" if "l1_name" in df.columns else "industry_name"
        if name_col not in df.columns:
            return {}
        return {
            int(r["instrument_id"]): str(r[name_col] or "Unclassified")
            for r in df.select("instrument_id", name_col).iter_rows(named=True)
            if r["instrument_id"] is not None
        }

    def _load_execution_bars(
        self,
        trade_date: date,
        instrument_ids: list[int],
    ) -> dict[int, _ExecBar]:
        clock = QueryClock.post_close(trade_date)
        bars: dict[int, _ExecBar] = {}
        for dataset in ("equity_daily", "etf_daily"):
            try:
                df = self._lake_query.query(
                    dataset,
                    clock=clock,
                    start_date=trade_date,
                    end_date=trade_date,
                    instrument_ids=instrument_ids,
                )
            except Exception:
                _LOGGER.debug(
                    "execution bars unavailable for dataset=%s on %s",
                    dataset,
                    trade_date,
                )
                continue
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
    signal_date: date,
    instrument_id: int,
    direction: str,
) -> str:
    digest = sha256(
        f"{strategy_id}\x00{signal_date.isoformat()}\x00{instrument_id}\x00{direction}".encode()
    ).hexdigest()[:16]
    return f"sig-v3:{digest}"
