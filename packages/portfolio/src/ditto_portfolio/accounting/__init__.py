"""
Accounting — 共享账户契约层.

纯数据结构，无 I/O。提供 Account（可变状态）和 AccountView（只读快照）。
"""

from ditto_portfolio.accounting.account import Account, AccountView
from ditto_portfolio.accounting.buying_power import (
    BuyingPowerModel,
    CashAccountBuyingPower,
)
from ditto_portfolio.accounting.cash import CashBook
from ditto_portfolio.accounting.fills import FillEvent
from ditto_portfolio.accounting.lots import (
    LotConsumption,
    PositionLot,
    add_position_lot,
    apply_bonus_shares_to_lots,
    consume_lots_fifo,
    rescale_lots_for_conversion,
)
from ditto_portfolio.accounting.position import Position

__all__ = [
    "Account",
    "AccountView",
    "BuyingPowerModel",
    "CashAccountBuyingPower",
    "CashBook",
    "FillEvent",
    "LotConsumption",
    "Position",
    "PositionLot",
    "add_position_lot",
    "apply_bonus_shares_to_lots",
    "consume_lots_fifo",
    "rescale_lots_for_conversion",
]
