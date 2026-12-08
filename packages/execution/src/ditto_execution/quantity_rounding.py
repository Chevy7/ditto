"""100+1 数量取整 — 买入最小1手, 卖出拆分整手+零股."""

from __future__ import annotations

from collections.abc import Callable

from ditto_kernel.identity import InstrumentId
from ditto_kernel.trading import InstrumentRules

__all__ = [
    "affordable_buy_quantity",
    "get_lot_size",
    "round_buy_qty",
    "sell_quantities",
    "target_quantity",
]


def get_lot_size(
    instrument_rules: dict[InstrumentId, InstrumentRules],
    iid: InstrumentId,
    default_lot_size: int,
) -> int:
    """获取标的 lot_size，优先使用 InstrumentDefinition。"""
    if iid in instrument_rules:
        return instrument_rules[iid][0].lot_size
    return default_lot_size


def round_buy_qty(raw_qty: int, lot_size: int) -> int:
    """买入数量向下取整到整手；不足一手不强行交易。"""
    if raw_qty <= 0:
        return 0
    return (raw_qty // lot_size) * lot_size


def affordable_buy_quantity(
    quantity: int,
    unit_price: float,
    available: float,
    cost_of: Callable[[int], float],
    lot_size: int,
    *,
    truncated_minimum: int = 0,
) -> int:
    """
    可用资金买得起的最大数量；quantity 本身买得起时原样返回。

    cost_of 给出某个数量的总支出（含费用）。买得起的量不强行取整，成交量上限
    可以不是整手。资金不够才向下取整手，截断出的数量不足 truncated_minimum 记 0：
    最低申报量只约束资金截断出的量，不约束买得起的量。
    """

    def exceeds(candidate: int) -> bool:
        return cost_of(candidate) > available

    if not exceeds(quantity):
        return quantity
    # 单价未知时无从按资金折算起点，只能从请求数量逐手向下试。
    reachable = (
        min(quantity, int(available / unit_price)) if unit_price > 0 else quantity
    )
    candidate = round_buy_qty(reachable, lot_size)
    while candidate and exceeds(candidate):
        candidate -= lot_size
    return candidate if candidate >= truncated_minimum else 0


def sell_quantities(raw_qty: int, lot_size: int) -> list[int]:
    """卖出数量拆分 — 整手 + 零股 (100+1 规则)。"""
    if raw_qty <= 0:
        return []
    round_lots = (raw_qty // lot_size) * lot_size
    odd_lots = raw_qty % lot_size
    result: list[int] = []
    if round_lots > 0:
        result.append(round_lots)
    if odd_lots > 0:
        result.append(odd_lots)
    return result


def target_quantity(
    weight: float,
    nav: float,
    lot_size: int,
    price: float = 0.0,
) -> int:
    """将目标权重转换为原始目标股数；买入手数在差额阶段处理。"""
    del lot_size  # 保留稳定调用契约；卖出差额必须保留目标零股。
    target_value = weight * nav
    if target_value < 1:
        return 0
    if price > 0:
        return int(target_value / price)
    return int(target_value)
