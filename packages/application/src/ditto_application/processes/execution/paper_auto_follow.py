"""
Paper Mechanical Auto-Follow Executor deep module.

Encapsulates Paper auto-follow binding management, deterministic
``next_open`` / ``next_vwap`` execution fills using the authoritative
``ditto_execution.reality.price_limits.resolve_bar_price_limits`` rule, and
two-stage statutory ex-date dividend & FIFO dividend-tax ledger booking.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import Final
from zoneinfo import ZoneInfo

from ditto_data.lake.query_service import LakeQueryService
from ditto_execution.paper.session import (
    PaperAutoFollowBinding,
    PaperAutoFollowPriceMode,
    PaperSession,
    PaperSessionMutation,
    PaperSessionStatus,
    PaperSessionStorePort,
)
from ditto_execution.reality.price_limits import resolve_bar_price_limits
from ditto_kernel.microstructure import (
    InstrumentMicrostructure,
    resolve_instrument_microstructure,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_platform.foundation import logger
from ditto_portfolio.account_ledger import (
    AccountEventJournalPort,
    AccountKind,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    PortfolioSnapshot,
)
from ditto_strategy.decision_core import (
    TargetDiffExecutionPlannerStage,
    TargetDiffPlanRequest,
    TradeFeeConfig,
    historical_stamp_duty_rate,
    historical_transfer_fee_rate,
)
from ditto_strategy.specs.store import EodSignalStorePort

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
from ditto_application.processes.execution.paper_corporate_actions import (
    PaperCorporateActionsBooker,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    next_session_date,
)

__all__ = [
    "PaperAutoFollowExecutor",
    "PaperAutoFollowRunReceipt",
]

_SHANGHAI: Final = ZoneInfo("Asia/Shanghai")
_AUTO_FOLLOW_COMPLETED_REASON: Final[str] = "auto_follow_completed"
_STOCK_COMMISSION_RATE: Final[float] = 0.0003
_STOCK_MIN_COMMISSION: Final[float] = 5.0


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
    available_qty: dict[int, int]
    target_weights: dict[int, float]
    available_cash: float
    equity: float
    bars: dict[int, _ExecBar]
    inst_meta: dict[int, InstrumentMasterRow]
    binding: PaperAutoFollowBinding


def _auto_order_idem(
    session_id: str,
    side: str,
    instrument_id: int,
    price_mode: PaperAutoFollowPriceMode,
) -> str:
    return f"auto:{session_id}:{side}:{instrument_id}:{price_mode}"


def _pick_bar_price(
    bar: _ExecBar,
    price_mode: PaperAutoFollowPriceMode,
) -> float:
    if price_mode == "next_vwap" and bar.volume > 0.0 and bar.amount > 0.0:
        return bar.amount / bar.volume
    return bar.open if bar.open > 0.0 else bar.close


class PaperAutoFollowExecutor:
    """
    Deep module executing deterministic Paper auto-follow sessions and dividends.

    Primary entrypoints:
    - ``run_for_date`` / ``run_account``: settles due target signals via
      ``OperatePaperSession`` with crash-safe idempotency and FIFO tax booking;
    - ``sync_corporate_actions``: catches up PIT-visible ex-date cash dividends
      and bonus/transfer shares chronologically.
    """

    def __init__(
        self,
        *,
        signal_store: EodSignalStorePort,
        reference_store: ReferenceReaderPort,
        paper_store: PaperSessionStorePort,
        account_journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        operate_paper: OperatePaperSession,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        resolved_clock_fn = (
            clock_fn if clock_fn is not None else lambda: datetime.now(UTC)
        )
        self._signal_store = signal_store
        self._reference_store = reference_store
        self._paper_store = paper_store
        self._account_journal = account_journal
        self._lake_query = lake_query
        self._operate_paper = operate_paper
        self._clock_fn = resolved_clock_fn
        self._rebuilder = AccountLedgerRebuilder()
        self._corporate_actions = PaperCorporateActionsBooker(
            reference_store=reference_store,
            paper_store=paper_store,
            account_journal=account_journal,
            lake_query=lake_query,
            clock_fn=resolved_clock_fn,
        )

    def get_binding(self, account_id: str) -> PaperAutoFollowBinding | None:
        """Read Paper auto-follow binding after validating PAPER account identity."""
        account = self._account_journal.get_account(account_id)
        if account is None:
            raise AppNotFoundError(f"paper account not found: {account_id}")
        if account.kind is not AccountKind.PAPER:
            raise AppConflictError(f"account is not a PAPER account: {account_id}")
        return self._paper_store.get_auto_follow_binding(account_id)

    def configure_binding(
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

    def run_for_date(
        self,
        trade_date: date,
        *,
        only_strategy_ids: frozenset[str] | None = None,
    ) -> tuple[PaperAutoFollowRunReceipt, ...]:
        """Run mechanical auto-follow for all enabled Paper bindings on a date."""
        receipts: list[PaperAutoFollowRunReceipt] = []
        for binding in self._paper_store.list_auto_follow_bindings(enabled_only=True):
            if (
                only_strategy_ids is not None
                and binding.strategy_id not in only_strategy_ids
            ):
                continue
            receipts.append(
                self.run_account(account_id=binding.account_id, trade_date=trade_date)
            )
        return tuple(receipts)

    def run_account(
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

        # Book PIT-visible ex-date dividends/splits before rebalance eligibility
        # checks so corporate actions are never missed on hold-only days.
        self.sync_corporate_actions(account_id=account_id, trade_date=trade_date)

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
        # An empty book needs no settlement. For a rebalance, pin the date
        # before persisting RUNNING so a calendar gap leaves no phantom session.
        settlement_date = (
            next_session_date(self._reference_store, trade_date) if all_iids else None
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

        if settlement_date is None:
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

        clock = QueryClock.post_close(trade_date)
        bars = self._load_execution_bars(clock, all_iids)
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
        prior_keys = {
            rec.idempotency_key for rec in self._paper_store.list_executions(session_id)
        }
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
            settlement_date=settlement_date,
            clock=clock,
            order_batches=(("sell", sells), ("buy", buys)),
            bars=bars,
            inst_meta=inst_meta,
        )
        self._corporate_actions.reconcile_session_sell_dividend_taxes(
            account=account,
            session_id=session_id,
            clock=clock,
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

    def sync_corporate_actions(
        self,
        *,
        account_id: str,
        trade_date: date,
    ) -> int:
        """Book PIT-visible ex-date dividends and bonus/transfer shares for Paper."""
        return self._corporate_actions.sync_corporate_actions(
            account_id=account_id,
            trade_date=trade_date,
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
            ticker=meta.vendor_code if meta is not None else "",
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

    def _execute_planned_orders(
        self,
        *,
        session_id: str,
        binding: PaperAutoFollowBinding,
        pkg_signal_date: date,
        settlement_date: date,
        clock: QueryClock,
        order_batches: tuple[tuple[str, list[tuple[int, int]]], ...],
        bars: dict[int, _ExecBar],
        inst_meta: dict[int, InstrumentMasterRow],
    ) -> tuple[int, int, int]:
        trade_date = clock.as_of_date
        journal = self._account_journal
        account = journal.get_account(binding.account_id)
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
                    ticker=meta.vendor_code if meta is not None else "",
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
                    settlement_date=settlement_date.isoformat(),
                    decision_at=decision_at,
                    execution_at=execution_at,
                    market=PaperMarketSnapshotInput(
                        dataset_id="etf_bar_daily" if is_etf else "eq_bar_daily",
                        source="lake_v2",
                        source_snapshot_id=f"lake:{trade_date.isoformat()}",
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
                    if side == "sell" and account is not None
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
                        self._corporate_actions.book_sell_dividend_tax(
                            account=account,
                            session_id=session_id,
                            instrument_id=iid,
                            sold_quantity=filled_qty,
                            clock=clock,
                            pre_sell_events=pre_sell_events,
                            inst_meta=inst_meta,
                        )
                elif status == "deferred":
                    deferred += 1
                else:
                    rejected += 1
        return filled, deferred, rejected

    def _load_execution_bars(
        self,
        clock: QueryClock,
        instrument_ids: list[int],
    ) -> dict[int, _ExecBar]:
        trade_date = clock.as_of_date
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
                limit_up, limit_down = resolve_bar_price_limits(
                    dataset,
                    row,
                    master_limit_rate=(
                        prof.price_limit_rate if prof is not None else None
                    ),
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
            logger.warning(
                "Wave 2 execution bars carry no price limits; interception is off",
                event="wave2_execution_bars_missing_limits",
                trade_date=trade_date.isoformat(),
                instrument_count=len(without_limits),
                instrument_ids=without_limits[:20],
            )
        return bars
