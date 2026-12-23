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
    CbToStockConversionSpec,
    LotConsumption,
    PositionLot,
    add_position_lot,
    consume_lots_fifo,
    convert_cb_lots_to_stock_lot,
)
from ditto_portfolio.accounting.position import Position

__all__ = [
    "Account",
    "AccountView",
    "BuyingPowerModel",
    "CashAccountBuyingPower",
    "CashBook",
    "CbToStockConversionSpec",
    "FillEvent",
    "LotConsumption",
    "Position",
    "PositionLot",
    "add_position_lot",
    "consume_lots_fifo",
    "convert_cb_lots_to_stock_lot",
]
