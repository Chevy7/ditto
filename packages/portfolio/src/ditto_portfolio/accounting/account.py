"""Account / AccountView — 可变账户 + 只读快照。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from math import isfinite
from types import MappingProxyType

from ditto_kernel.events import EventBus
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide

from ditto_portfolio.accounting.cash import CashBook
from ditto_portfolio.accounting.conversions import ShareConversion
from ditto_portfolio.accounting.dividends import (
    Distribution,
    DividendBook,
    DividendEntry,
    DividendLot,
)
from ditto_portfolio.accounting.fills import FillEvent
from ditto_portfolio.accounting.lots import (
    PositionLot,
    apply_bonus_shares_to_lots,
    consume_lots_fifo,
    rescale_lots_for_conversion,
)
from ditto_portfolio.accounting.paid_rights import PaidShareAllocation
from ditto_portfolio.accounting.position import Position
from ditto_portfolio.events import PositionChanged

__all__ = ["Account", "AccountView"]


def _converted_lots(
    lots: list[DividendLot], conversion: ShareConversion
) -> list[DividendLot]:
    """
    Rescale one instrument's lots to the converted share scale.

    Lots keep their real acquisition dates; only their quantity scales, so
    the daily close never fabricates a phantom lot for the conversion delta.
    Under an announced floor rule the holder's TOTAL is floored once (the
    registrar converts the holder, not each tax lot), so per-lot floors are
    reconciled back to that total by the largest-remainder method — ties
    broken toward the earlier acquisition. Without a rule the historical
    whole-multiple semantics (and its fail-closed refusal) are unchanged.
    """
    if not conversion.floors_odd_lots:
        return [
            replace(lot, quantity=conversion.converted(lot.quantity))
            if lot.instrument_id == conversion.instrument_id
            else lot
            for lot in lots
        ]
    selected = [
        (index, lot)
        for index, lot in enumerate(lots)
        if lot.instrument_id == conversion.instrument_id
    ]
    if not selected:
        return lots
    exact = [conversion.exact_shares(lot.quantity) for _, lot in selected]
    floors = [int(value.to_integral_value(rounding=ROUND_FLOOR)) for value in exact]
    target = conversion.converted(sum(lot.quantity for _, lot in selected))
    residual = target - sum(floors)
    if not 0 <= residual < len(selected):
        raise ValueError("inconsistent conversion lot rounding: " + conversion.identity)
    result = list(lots)
    for i, (index, _) in enumerate(selected):
        result[index] = replace(result[index], quantity=floors[i])
    order = sorted(
        range(len(selected)),
        key=lambda i: (-(exact[i] - floors[i]), selected[i][1].acquired),
    )
    for i in order[:residual]:
        index = selected[i][0]
        result[index] = replace(result[index], quantity=floors[i] + 1)
    # 取整归零的 lot 无剩余线索且会被 checkpoint 校验拒绝，如实移除。
    return [lot for lot in result if lot.quantity > 0]


@dataclass(frozen=True)
class AccountView:
    """
    只读账户快照 — execution/risk/pipeline 通过它读取状态。

    所有字段均为 frozen / 只读引用，只读彻底闭环 (F5)。

    Attributes:
        positions: 持仓映射 (instrument_id -> Position)，只读代理
        cash: 现金账本快照
        total_value: 总资产 = cash.total + exposure
        nav: 净资产值 = cash.total + sum(market_value)
        exposure: 持仓总市值 = sum(market_value)

    """

    positions: MappingProxyType[InstrumentId, Position]
    cash: CashBook
    total_value: float
    nav: float
    exposure: float
    dividends: DividendBook = field(default_factory=DividendBook)
    position_lots: tuple[PositionLot, ...] = field(default=(), compare=False)

    def position_weights(self) -> dict[InstrumentId, float] | None:
        """Value held shares at the account's existing marks and NAV."""
        if not isfinite(self.nav) or self.nav <= 0:
            return None
        return {
            iid: position.market_value / self.nav
            for iid, position in self.positions.items()
            if position.quantity > 0
        }


class Account:
    """
    可变账户状态 — state owner (Brokerage) 持有此实例。

    状态变更通过替换 frozen 引用实现（CashBook），
    或直接修改 dict（positions）。

    Note:
        cash 字段使用 property 封装，内部存储为 _cash。
        外部读写通过 account.cash / account.cash = ... 访问。

    """

    _positions: dict[InstrumentId, Position]
    _cash: CashBook
    _event_bus: EventBus | None

    def __init__(
        self,
        positions: dict[InstrumentId, Position] | None = None,
        cash: CashBook | None = None,
        event_bus: EventBus | None = None,
        dividends: tuple[Distribution, ...] = (),
        dividend_state: DividendBook | None = None,
        conversions: tuple[ShareConversion, ...] = (),
        *,
        floor_fractional_shares: bool = False,
    ) -> None:
        """
        初始化账户。

        Args:
            positions: 持仓映射
            dividends: 已冻结的股票现金分红事实
            dividend_state: 恢复的权益账本
            cash: 现金账本
            event_bus: 事件总线（可选，用于发布 PositionChanged 事件）
            conversions: 已冻结的 ETF 份额折算声明
            floor_fractional_shares: 普通研究按账户登记股数取较低整股。

        """
        object.__setattr__(
            self,
            "_positions",
            positions if positions is not None else {},
        )
        object.__setattr__(
            self,
            "_cash",
            cash
            if cash is not None
            else CashBook(
                available=0.0,
                settled=0.0,
                frozen=0.0,
            ),
        )
        self._event_bus = event_bus
        if dividends and positions and dividend_state is None:
            raise ValueError("dividend tax requires opening acquisition lots")
        self._dividends = dividend_state or DividendBook.start(
            dividends, conversions=conversions
        )
        if (
            dividend_state
            and not floor_fractional_shares
            and dividend_state.fractional_share_allocations()
        ):
            raise ValueError(
                "strict account cannot restore research fractional share allocations"
            )
        self._floor_fractional_shares = floor_fractional_shares
        self._dividend_day_open: DividendBook | None = None
        self._position_lots: list[PositionLot] = []

    def seed_position_lots(self, lots: tuple[PositionLot, ...]) -> None:
        """Restore immutable FIFO ``PositionLot`` entries onto this account."""
        self._position_lots = list(lots)

    @property
    def position_lots(self) -> tuple[PositionLot, ...]:
        """Immutable snapshot of tracked FIFO ``PositionLot`` entries."""
        return tuple(self._position_lots)

    @property
    def positions(self) -> MappingProxyType[InstrumentId, Position]:
        """获取持仓的只读视图（外部不可直接修改）。"""
        return MappingProxyType(self._positions)

    @property
    def cash(self) -> CashBook:
        """获取现金账本。"""
        return self._cash

    @cash.setter
    def cash(self, value: CashBook) -> None:
        """设置现金账本（替换为新的 frozen 实例）。"""
        object.__setattr__(self, "_cash", value)

    def _calc_exposure(self) -> float:
        """计算持仓总市值 (exposure = sum(market_value))。"""
        return sum(p.market_value for p in self._positions.values())

    def get_view(self) -> AccountView:
        """生成只读账户快照。"""
        exposure = self._calc_exposure()
        day = max(self._dividends.settled_day, self._dividends.closed_day)
        cutoff = date.fromisoformat(day) if day else date.min
        visible_events = tuple(
            event
            for event in self._dividends.events
            if event.announcement_date < cutoff
        )
        visible_conversions = tuple(
            conversion
            for conversion in self._dividends.conversions
            if conversion.announcement_date < cutoff
        )
        visible_ids = {event.instrument_id for event in visible_events}
        return AccountView(
            positions=MappingProxyType(dict(self._positions)),
            cash=self.cash,
            total_value=self.cash.total
            + exposure
            + self._dividends.receivable
            - self._dividends.tax_payable,
            nav=self.cash.total
            + exposure
            + self._dividends.receivable
            - self._dividends.tax_payable,
            exposure=exposure,
            dividends=replace(
                self._dividends,
                events=visible_events,
                conversions=visible_conversions,
                lots=tuple(
                    lot
                    for lot in self._dividends.lots
                    if lot.instrument_id in visible_ids
                ),
            )
            if visible_events or visible_conversions
            else DividendBook(),
            position_lots=tuple(self._position_lots),
        )

    def reserve_paid_subscription(self, allocation: PaidShareAllocation) -> None:
        """Exchange spendable cash for a paid, pending allocation at cost."""
        cost = allocation.cost
        if (
            not isfinite(cost)
            or cost <= 0
            or cost > min(self._cash.available, self._cash.settled)
        ):
            raise ValueError(
                f"insufficient cash for paid rights: {allocation.issue_id}"
            )
        self._cash = CashBook(
            available=self._cash.available - cost,
            settled=self._cash.settled - cost,
            frozen=self._cash.frozen + cost,
        )

    def credit_paid_subscription(self, allocation: PaidShareAllocation) -> None:
        """Credit a confirmed allotment with the paid cost, before it can be sold."""
        cost = allocation.cost
        if not isfinite(cost) or not 0 < cost <= self._cash.frozen + 1e-9:
            raise ValueError(
                f"missing reserved cash for paid rights: {allocation.issue_id}"
            )
        iid = allocation.instrument_id
        previous = self._positions.get(iid)
        if previous is None:
            position = Position(
                iid, allocation.quantity, 0, float(allocation.price), cost, 0, 0, 0
            )
        else:
            quantity = previous.quantity + allocation.quantity
            position = replace(
                previous,
                quantity=quantity,
                average_cost=(previous.average_cost * previous.quantity + cost)
                / quantity,
                market_value=previous.market_value + cost,
            )
        book = self._dividends
        if any(event.instrument_id == iid for event in book.events):
            book = replace(
                book,
                lots=(
                    *book.lots,
                    DividendLot(
                        iid,
                        allocation.acquired_on,
                        allocation.quantity,
                        allocation.sellable_on,
                    ),
                ),
            )
        self._cash = replace(self._cash, frozen=max(0.0, self._cash.frozen - cost))
        self._positions[iid] = position
        self._dividends = book
        if allocation.quantity > 0:
            self._position_lots.append(
                PositionLot(
                    lot_id=f"rights:{allocation.issue_id}",
                    instrument_id=int(iid),
                    ticker=allocation.issue_id.split(":", 1)[0] or f"{int(iid):06d}",
                    acquired_date=allocation.acquired_on,
                    shares=Decimal(allocation.quantity),
                    total_cost_cny=Decimal(allocation.quantity) * allocation.price,
                )
            )

    def settle_dividends(self, day: str) -> None:
        """Apply due cash and tax without making pending receivables spendable."""
        state, amount = self._dividends.settle(
            day, floor_fractional=self._floor_fractional_shares
        )
        previously_accrued = {
            right.event.identity for right in self._dividends.rights if right.accrued
        }
        newly_accrued = {
            right.event
            for right in state.rights
            if right.accrued and right.event.identity not in previously_accrued
        }
        positions = dict(self._positions)
        # Credit economic shares at ex date, but unlock only on their own listing
        # date. Preserve the total acquisition cost and the ex-cash market value.
        new_entries = state.entries[len(self._dividends.entries) :]
        for event in newly_accrued:
            position = positions.get(event.instrument_id)
            if position is not None:
                credited = sum(
                    e.quantity
                    for e in new_entries
                    if e.event_id == event.identity and e.kind == "share_credit"
                )
                quantity = position.quantity + credited
                cost = position.quantity * position.average_cost
                value = (
                    position.market_value - position.quantity * event.gross_per_share
                )
                positions[event.instrument_id] = replace(
                    position,
                    quantity=quantity,
                    average_cost=cost / quantity,
                    market_value=value,
                    unrealized_pnl=value - cost,
                )
                if credited > 0:
                    self._position_lots = list(
                        apply_bonus_shares_to_lots(
                            self._position_lots,
                            instrument_id=int(event.instrument_id),
                            credited_shares=credited,
                        )
                    )
        for entry in new_entries:
            if entry.kind == "share_release" and entry.quantity:
                event = next(e for e in state.events if e.identity == entry.event_id)
                position = positions[event.instrument_id]
                positions[event.instrument_id] = replace(
                    position,
                    available_quantity=position.available_quantity + entry.quantity,
                )
        self._positions = positions
        released = self._dividends.tax_payable - state.tax_payable
        self._cash = replace(
            self._cash,
            available=self._cash.available + amount + released,
            settled=self._cash.settled + amount,
            frozen=self._cash.frozen - released,
        )
        self._dividends = state

    def apply_share_conversions(self, day: str) -> tuple[ShareConversion, ...]:
        """
        Rescale held positions once at the declared effective date.

        Runs at the same pre-trading point as :meth:`settle_dividends`. The
        total acquisition cost is preserved and re-spread over the converted
        quantity; the day's published reference price divides by the same
        ratio, so net assets are unchanged. No cash and no tax move. The
        conversion is recorded even without holdings: shares acquired later
        are already post-conversion shares.

        票 local-003：带公告碎份规则（floor_to_integer/fund_property）的非整倍
        折算按持有人总份额向下取整，舍去零头按公告计入基金财产——持有人无
        现金腿，净资产如实减少（不超过 1 份新份额的除权参考价）。
        """
        book = self._dividends
        if not book.conversions:
            return ()
        current = date.fromisoformat(day)
        applied: list[ShareConversion] = []
        entries = list(book.entries)
        positions = dict(self._positions)
        lots = list(book.lots)
        for conversion in book.conversions:
            if current < conversion.effective_date or any(
                entry.event_id == conversion.identity
                and entry.kind == "share_conversion"
                for entry in entries
            ):
                continue
            position = positions.get(conversion.instrument_id)
            held = position if position is not None and position.quantity > 0 else None
            quantity = conversion.converted(held.quantity) if held else 0
            available = (
                conversion.converted(held.available_quantity)
                if held and held.available_quantity > 0
                else 0
            )
            cost = held.quantity * held.average_cost if held else 0.0
            entries.append(
                DividendEntry(
                    conversion.identity,
                    day,
                    "share_conversion",
                    0.0,
                    quantity - (held.quantity if held else 0),
                )
            )
            lots = _converted_lots(lots, conversion)
            if held is not None and quantity == 0:
                # 折算后整仓不足 1 份：全部舍去归基金财产（公告规则），
                # 持仓如实移除——与全额卖出同构，不留零份额幻影仓位。
                del positions[conversion.instrument_id]
                self._position_lots = list(
                    rescale_lots_for_conversion(
                        self._position_lots,
                        instrument_id=int(conversion.instrument_id),
                        target_total_shares=0,
                        exact_shares_fn=conversion.exact_shares,
                    )
                )
            elif held is not None:
                positions[conversion.instrument_id] = replace(
                    held,
                    quantity=quantity,
                    available_quantity=available,
                    average_cost=cost / quantity,
                )
                self._position_lots = list(
                    rescale_lots_for_conversion(
                        self._position_lots,
                        instrument_id=int(conversion.instrument_id),
                        target_total_shares=quantity,
                        exact_shares_fn=conversion.exact_shares,
                    )
                )
            applied.append(conversion)
        self._positions = positions
        self._dividends = replace(book, entries=tuple(entries), lots=tuple(lots))
        return tuple(applied)

    def close_dividend_day(self, day: str) -> None:
        """Freeze daily-net holdings and reserve tax before the daily report."""
        if self._dividends.closed_day != day:
            self._dividend_day_open = self._dividends
        if self._dividend_day_open is None:
            raise ValueError("cannot revise a restored dividend closing boundary")
        # Delayed execution can append fills on the last session. Recompute the
        # daily net change from its opening state, not from an earlier close.
        state = self._dividend_day_open.close(
            day,
            {iid: p.quantity for iid, p in self._positions.items()},
            floor_fractional=self._floor_fractional_shares,
        )
        reserve = state.tax_payable - self._dividends.tax_payable
        self._cash = replace(
            self._cash,
            available=self._cash.available - reserve,
            frozen=self._cash.frozen + reserve,
        )
        self._dividends = state

    def mark_to_market(self, prices: Mapping[InstrumentId, float]) -> None:
        """按最新价格重估已有持仓市值和未实现盈亏。"""
        for iid, position in list(self._positions.items()):
            price = prices.get(iid)
            if price is None:
                continue
            market_value = price * position.quantity
            self._positions[iid] = replace(
                position,
                market_value=market_value,
                unrealized_pnl=(price - position.average_cost) * position.quantity,
            )

    # -- fill application ----------------------------------------------------

    def apply_fill(
        self,
        fill: FillEvent,
        settle_date: str,
        *,
        on_frozen: Callable[[InstrumentId, str, int], None] | None = None,
    ) -> None:
        """
        应用成交事件，原子更新持仓和现金。

        从 BacktestBrokerage 提取的持仓/资金更新逻辑。
        BUY 时通过 on_frozen 回调注册冻结份额（T+1 交收），
        SELL 时扣减 available_quantity 并计算已实现盈亏。

        计算优先，原子赋值：先计算新的持仓状态和现金状态，
        再一次性赋值，避免部分更新导致状态不一致。

        Args:
            fill: 成交事件
            settle_date: 交收日期 (YYYY-MM-DD)，用于冻结份额追踪
            on_frozen: 冻结回调，签名 (instrument_id, settle_date, quantity)。
                BUY 时调用，由 Brokerage 实现 T+1 冻结注册逻辑。

        """
        # Calculate new state first (may raise) — no mutation yet
        position_updates = self._calculate_new_position(fill)
        new_cash = self._calculate_new_cash(fill)
        # Atomic assignment — both succeed or neither
        self._apply_position_updates(position_updates)
        object.__setattr__(self, "_cash", new_cash)
        self._update_position_lots_on_fill(fill)
        # Fire callback after state is committed
        if fill.direction == OrderSide.BUY and on_frozen is not None:
            on_frozen(fill.instrument_id, settle_date, fill.filled_quantity)
        if self._event_bus is not None and position_updates:
            if "upsert" in position_updates:
                new_pos = position_updates["upsert"][1]
                new_quantity = new_pos.quantity if new_pos is not None else 0
            else:
                new_quantity = 0
            quantity_change = (
                fill.filled_quantity
                if fill.direction == OrderSide.BUY
                else -fill.filled_quantity
            )
            self._event_bus.publish(
                PositionChanged(
                    timestamp=fill.event_time,
                    instrument_id=fill.instrument_id,
                    quantity_change=quantity_change,
                    new_quantity=new_quantity,
                ),
            )

    # -- calculation helpers (pure, no mutation) -----------------------------

    def _calculate_new_position(
        self,
        fill: FillEvent,
    ) -> dict[str, tuple[InstrumentId, Position | None]]:
        """
        计算成交后的持仓变更，返回待应用的更新列表。

        Returns:
            dict with key "upsert" for add/update or "remove" for delete.
            Each entry maps instrument_id to new Position (upsert) or None (remove).

        Raises:
            ValueError: SELL 超过持仓数量（超卖）或无持仓卖出（裸卖）——
                计算先于一切状态变更，抛错时持仓/现金均不变（裁决 #681：
                回测 brokerage 与 projector 的裸卖静默入账路径全部封死）。

        """
        iid = fill.instrument_id
        existing = self._positions.get(iid)
        price = fill.fill_price
        qty = fill.filled_quantity

        if fill.direction == OrderSide.BUY:
            if existing is not None:
                total_qty = existing.quantity + qty
                avg_cost = (
                    existing.average_cost * existing.quantity + price * qty
                ) / total_qty
                new_pos = replace(
                    existing,
                    quantity=total_qty,
                    average_cost=avg_cost,
                    market_value=avg_cost * total_qty,
                    total_fees=existing.total_fees + fill.fee,
                )
            else:
                new_pos = Position(
                    instrument_id=iid,
                    quantity=qty,
                    available_quantity=0,
                    average_cost=price,
                    market_value=price * qty,
                    unrealized_pnl=0.0,
                    realized_pnl=0.0,
                    total_fees=fill.fee,
                )
            return {"upsert": (iid, new_pos)}

        # SELL
        if existing is None:
            message = f"naked short rejected: SELL {qty} of {iid} with no position"
            raise ValueError(message)
        if qty > existing.quantity:
            message = (
                f"oversell rejected: SELL {qty} exceeds position "
                f"{existing.quantity} of {iid}"
            )
            raise ValueError(message)
        new_qty = existing.quantity - qty
        new_avail = existing.available_quantity - qty
        realized = (price - existing.average_cost) * qty
        if new_qty == 0:
            return {"remove": (iid, None)}
        new_pos = replace(
            existing,
            quantity=new_qty,
            available_quantity=new_avail,
            market_value=price * new_qty,
            realized_pnl=existing.realized_pnl + realized,
            total_fees=existing.total_fees + fill.fee,
        )
        return {"upsert": (iid, new_pos)}

    def _update_position_lots_on_fill(self, fill: FillEvent) -> None:
        """Keep immutable FIFO ``PositionLot`` records synchronized with fills."""
        iid_int = int(fill.instrument_id)
        if fill.direction == OrderSide.BUY:
            qty_dec = Decimal(fill.filled_quantity)
            cost_dec = Decimal(str(fill.fill_price)) * qty_dec + Decimal(str(fill.fee))
            self._position_lots.append(
                PositionLot(
                    lot_id=f"fill:{fill.fill_id}",
                    instrument_id=iid_int,
                    ticker=f"{iid_int:06d}",
                    acquired_date=fill.event_time.date(),
                    shares=qty_dec,
                    total_cost_cny=max(Decimal("0"), cost_dec),
                )
            )
            return
        tracked = sum(
            (lot.shares for lot in self._position_lots if lot.instrument_id == iid_int),
            Decimal("0"),
        )
        if tracked <= Decimal("0"):
            return
        consume_qty = min(tracked, Decimal(fill.filled_quantity))
        if consume_qty > Decimal("0"):
            res = consume_lots_fifo(
                self._position_lots,
                instrument_id=iid_int,
                shares_to_consume=consume_qty,
            )
            self._position_lots = list(res.remaining_lots)

    def _apply_position_updates(
        self,
        updates: dict[str, tuple[InstrumentId, Position | None]],
    ) -> None:
        """将计算好的持仓变更应用到内部 dict。"""
        if "upsert" in updates:
            iid, pos = updates["upsert"]
            if pos is None:
                raise ValueError(f"upsert entry for {iid} must have a Position")
            self._positions[iid] = pos
        elif "remove" in updates:
            iid = updates["remove"][0]
            self._positions.pop(iid, None)

    def _calculate_new_cash(self, fill: FillEvent) -> CashBook:
        """
        计算成交后的新现金状态（纯计算，无副作用）。

        settled 口径（裁决 #680 A）：A 股当日买入占用不可提现（T+1 可取）
        ——BUY 于 trade_date 从 settled 扣全额（amount+fee）；SELL 即时
        计入 available 与 settled（in-memory 引擎无交收延迟；与 rebuilder
        按 settlement_date<=as_of 的口径在全部交收完成的端态一致）。
        """
        cash = self._cash
        price = fill.fill_price
        qty = fill.filled_quantity
        fee = fill.fee
        amount = price * qty

        if fill.direction == OrderSide.BUY:
            return CashBook(
                available=cash.available - amount - fee,
                settled=cash.settled - amount - fee,
                frozen=cash.frozen,
            )
        # SELL
        return CashBook(
            available=cash.available + amount - fee,
            settled=cash.settled + amount - fee,
            frozen=cash.frozen,
        )

    # -- thaw (解冻 available_quantity, 由 Brokerage 调用) -------------------

    def thaw_position(self, instrument_id: InstrumentId, quantity: int) -> None:
        """
        解冻持仓的 available_quantity — T+N 交收后由 Brokerage 调用.

        仅更新 available_quantity，不改变持仓数量/成本等字段。
        当仓位不存在时静默跳过（仓位已清空的边缘场景）。

        Args:
            instrument_id: 标的 ID
            quantity: 解冻数量

        """
        pos = self._positions.get(instrument_id)
        if pos is not None:
            self._positions[instrument_id] = replace(
                pos,
                available_quantity=pos.available_quantity + quantity,
            )
