"""
Single authoritative Nautilus-style A-share instrument microstructure rules.

Zero I/O, zero third-party dependencies — shared across ``portfolio``, ``risk``,
``execution``, ``backtest``, ``data``, and ``application``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final, Literal

from ditto_kernel.etf_taxonomy import is_t0_etf_category
from ditto_kernel.order import OrderSide
from ditto_kernel.trading import InstrumentDefinition, TradingRuleSet

__all__ = [
    "BSE_EXCHANGE_OPEN_DATE",
    "DEFAULT_ETF_LIMIT_PCT",
    "AssetClassKind",
    "BoardKind",
    "InstrumentMicrostructure",
    "classify_a_share_board",
    "effective_list_bound",
    "etf_limit_pct",
    "etf_price_limits",
    "is_valid_order_quantity",
    "microstructure_from_rules",
    "normalize_board",
    "resolve_instrument_microstructure",
    "round_order_quantity",
]

type AssetClassKind = Literal["stock", "etf", "cb", "index", "futures", "repo"]
type BoardKind = Literal["main", "chinext", "star", "bse", "na"]

BSE_EXCHANGE_OPEN_DATE: Final[str] = "2021-11-15"
"""北交所开市日: 此前精选层/新三板行不是交易所挂牌事实."""

_A_SHARE_CODE_LEN: Final[int] = 6
_BOARD_ALIASES: Final[dict[str, BoardKind]] = {
    "main": "main",
    "sme": "main",
    "mainboard": "main",
    "chinext": "chinext",
    "gem": "chinext",
    "star": "star",
    "kcb": "star",
    "bse": "bse",
    "beijing": "bse",
    "bj": "bse",
    "na": "na",
    "": "na",
}


@dataclass(frozen=True, slots=True)
class InstrumentMicrostructure:
    """Orthogonal exchange trading microstructure for one instrument."""

    asset_class: AssetClassKind
    board: BoardKind
    price_increment: Decimal
    min_buy_qty: int
    buy_step_qty: int
    sell_odd_lot_must_clear: bool
    settlement_days: int
    contract_multiplier: Decimal = Decimal("1")

    def __post_init__(self) -> None:
        """Validate positive price increment, min/step quantities, and multiplier."""
        if self.price_increment <= Decimal("0"):
            msg = f"price_increment must be positive, got {self.price_increment}"
            raise ValueError(msg)
        if self.min_buy_qty <= 0:
            msg = f"min_buy_qty must be positive, got {self.min_buy_qty}"
            raise ValueError(msg)
        if self.buy_step_qty <= 0:
            msg = f"buy_step_qty must be positive, got {self.buy_step_qty}"
            raise ValueError(msg)
        if self.settlement_days < 0:
            msg = f"settlement_days must be non-negative, got {self.settlement_days}"
            raise ValueError(msg)
        if self.contract_multiplier <= Decimal("0"):
            msg = (
                f"contract_multiplier must be positive, got {self.contract_multiplier}"
            )
            raise ValueError(msg)


def normalize_board(board: str | None) -> BoardKind | None:
    """Normalize board name (including legacy ``beijing``) to ``BoardKind``."""
    if board is None:
        return None
    cleaned = board.strip().lower()
    return _BOARD_ALIASES.get(cleaned)


_EXCHANGE_ALIASES: Final[dict[str, str]] = {
    "SH": "SSE",
    "XSHG": "SSE",
    "SSE": "SSE",
    "SZ": "SZSE",
    "XSHE": "SZSE",
    "SZSE": "SZSE",
    "BJ": "BSE",
    "XBSE": "BSE",
    "BSE": "BSE",
}


def effective_list_bound(list_date: str, exchange: str) -> str:
    """Clamp BSE listing lower bound to BSE exchange opening date (2021-11-15)."""
    if exchange == "BSE":
        return max(list_date, BSE_EXCHANGE_OPEN_DATE)
    return list_date


def classify_a_share_board(
    code: str,
    *,
    exchange: str | None = None,
) -> BoardKind | None:
    """Classify a 6-digit A-share stock ticker into canonical ``BoardKind``."""
    raw = code.strip().upper()
    digits, _, suffix = raw.partition(".")
    if len(digits) != _A_SHARE_CODE_LEN or not digits.isascii() or not digits.isdigit():
        return None

    raw_ex = (exchange or "").strip().upper()
    norm_ex = _EXCHANGE_ALIASES.get(raw_ex, raw_ex) or _EXCHANGE_ALIASES.get(suffix, "")

    board: BoardKind | None = None
    if digits.startswith(("688", "689")) and norm_ex in {"", "SSE"}:
        board = "star"
    elif "300000" <= digits <= "309799" and norm_ex in {"", "SZSE"}:
        board = "chinext"
    elif digits.startswith(("43", "83", "87", "920")) and norm_ex in {"", "BSE"}:
        board = "bse"
    elif (
        digits.startswith(("600", "601", "603", "605")) and norm_ex in {"", "SSE"}
    ) or (
        "000001" <= digits <= "004999"
        and not ("001001" <= digits <= "001199")
        and norm_ex in {"", "SZSE"}
    ):
        board = "main"
    return board


def resolve_instrument_microstructure(
    *,
    asset_class: str = "stock",
    board: str | None = None,
    ticker: str = "",
    exchange: str | None = None,
    etf_category: str | None = None,
    settlement_days: int | None = None,
) -> InstrumentMicrostructure:
    """Resolve canonical A-share ``InstrumentMicrostructure`` for an instrument."""
    norm_asset = asset_class.strip().lower()
    if norm_asset == "etf":
        t_days = (
            settlement_days
            if settlement_days is not None
            else (0 if is_t0_etf_category(etf_category) else 1)
        )
        return InstrumentMicrostructure(
            asset_class="etf",
            board="na",
            price_increment=Decimal("0.001"),
            min_buy_qty=100,
            buy_step_qty=100,
            sell_odd_lot_must_clear=True,
            settlement_days=t_days,
        )
    if norm_asset == "cb":
        return InstrumentMicrostructure(
            asset_class="cb",
            board="na",
            price_increment=Decimal("0.001"),
            min_buy_qty=10,
            buy_step_qty=10,
            sell_odd_lot_must_clear=True,
            settlement_days=0 if settlement_days is None else settlement_days,
        )
    if norm_asset == "repo":
        return InstrumentMicrostructure(
            asset_class="repo",
            board="na",
            price_increment=Decimal("0.001"),
            min_buy_qty=10,
            buy_step_qty=10,
            sell_odd_lot_must_clear=True,
            settlement_days=0 if settlement_days is None else settlement_days,
        )
    if norm_asset == "futures":
        return InstrumentMicrostructure(
            asset_class="futures",
            board="na",
            price_increment=Decimal("0.2"),
            min_buy_qty=1,
            buy_step_qty=1,
            sell_odd_lot_must_clear=False,
            settlement_days=0 if settlement_days is None else settlement_days,
        )
    if norm_asset == "index":
        return InstrumentMicrostructure(
            asset_class="index",
            board="na",
            price_increment=Decimal("0.01"),
            min_buy_qty=1,
            buy_step_qty=1,
            sell_odd_lot_must_clear=False,
            settlement_days=0 if settlement_days is None else settlement_days,
        )

    # Stock (A-share equity)
    resolved_board = normalize_board(board)
    if resolved_board in {None, "na"} and ticker:
        resolved_board = classify_a_share_board(ticker, exchange=exchange)
    if resolved_board in {None, "na"}:
        resolved_board = "main"

    if resolved_board == "star":
        min_buy, step = 200, 1
    elif resolved_board == "bse":
        min_buy, step = 100, 1
    else:
        min_buy, step = 100, 100
    return InstrumentMicrostructure(
        asset_class="stock",
        board=resolved_board,
        price_increment=Decimal("0.01"),
        min_buy_qty=min_buy,
        buy_step_qty=step,
        sell_odd_lot_must_clear=True,
        settlement_days=1 if settlement_days is None else settlement_days,
    )


def microstructure_from_rules(
    definition: InstrumentDefinition,
    trading_rule: TradingRuleSet | None = None,
) -> InstrumentMicrostructure:
    """Derive ``InstrumentMicrostructure`` from definition & trading rule."""
    raw_asset = definition.asset_class.strip().lower()
    asset: AssetClassKind = (
        "etf"
        if raw_asset == "etf"
        else "cb"
        if raw_asset == "cb"
        else "repo"
        if raw_asset == "repo"
        else "futures"
        if raw_asset in {"futures", "future"}
        else "index"
        if raw_asset == "index"
        else "stock"
    )
    board: BoardKind = (
        normalize_board(definition.board_segment) or "main"
        if asset == "stock"
        else "na"
    )
    step = max(1, int(definition.lot_size))
    rule_min = (
        max(1, int(trading_rule.min_order_quantity)) if trading_rule is not None else 1
    )
    if asset == "stock" and board == "star":
        min_buy = max(200, rule_min, step)
    elif asset == "stock" and board == "bse":
        min_buy = max(100, rule_min, step)
    else:
        min_buy = max(step, rule_min)
    settlement_days = trading_rule.settlement_cycle if trading_rule is not None else 1
    return InstrumentMicrostructure(
        asset_class=asset,
        board=board,
        price_increment=Decimal(str(definition.tick_size)),
        min_buy_qty=min_buy,
        buy_step_qty=step,
        sell_odd_lot_must_clear=asset in {"stock", "etf", "cb", "repo"},
        settlement_days=max(0, int(settlement_days)),
        contract_multiplier=Decimal(str(definition.multiplier)),
    )


def round_order_quantity(
    side: OrderSide,
    desired_qty: int,
    sellable_qty: int,
    micro: InstrumentMicrostructure,
) -> int:
    """
    Round desired order quantity under canonical A-share microstructure rules.

    - BUY: returns ``0`` when ``desired_qty < micro.min_buy_qty``; otherwise floors to
      ``micro.min_buy_qty + ((desired_qty - micro.min_buy_qty) // micro.buy_step_qty)
      * micro.buy_step_qty``.
    - SELL: clamps to ``max(0, sellable_qty)``; full liquidation of ``sellable_qty``
      is always returned intact (exchange one-shot odd-lot clearance rule); partial
      sells must satisfy ``>= micro.min_buy_qty`` and floor to ``buy_step_qty``.
    """
    if desired_qty <= 0:
        return 0
    if side is OrderSide.BUY:
        if desired_qty < micro.min_buy_qty:
            return 0
        return (
            micro.min_buy_qty
            + ((desired_qty - micro.min_buy_qty) // micro.buy_step_qty)
            * micro.buy_step_qty
        )

    available = max(0, sellable_qty)
    capped = min(desired_qty, available)
    if capped <= 0:
        result = 0
    elif capped == available:
        result = capped
    elif not micro.sell_odd_lot_must_clear:
        result = (capped // micro.buy_step_qty) * micro.buy_step_qty
    elif capped < micro.min_buy_qty:
        result = 0
    else:
        result = (
            micro.min_buy_qty
            + ((capped - micro.min_buy_qty) // micro.buy_step_qty) * micro.buy_step_qty
        )
    return result


def is_valid_order_quantity(
    side: OrderSide,
    quantity: int,
    sellable_qty: int,
    micro: InstrumentMicrostructure,
) -> tuple[bool, str | None]:
    """Validate whether ``quantity`` conforms to ``micro`` without rounding."""
    if quantity <= 0:
        return False, "non_positive_quantity"
    if side is OrderSide.BUY:
        if quantity < micro.min_buy_qty:
            return False, "below_min_buy_qty"
        if (quantity - micro.min_buy_qty) % micro.buy_step_qty != 0:
            return False, "buy_quantity_not_board_lot"
        return True, None

    reason: str | None = None
    if not (sellable_qty >= 0 and quantity == sellable_qty):
        if micro.sell_odd_lot_must_clear:
            if (
                quantity < micro.min_buy_qty
                or (quantity - micro.min_buy_qty) % micro.buy_step_qty != 0
            ):
                reason = "sell_odd_lot_requires_full_liquidation"
        elif quantity % micro.buy_step_qty != 0:
            reason = "sell_quantity_not_board_lot"
    return reason is None, reason


DEFAULT_ETF_LIMIT_PCT: Final[float] = 0.10
_ETF_TICK: Final[Decimal] = Decimal("0.001")


def etf_limit_pct(row_value: object, master_value: float | None) -> float:
    """The bar's valid ``limit_pct``, else the master's, else the default."""
    for candidate in (row_value, master_value):
        if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
            value = float(candidate)
            if math.isfinite(value) and 0 < value < 1:
                return value
    return DEFAULT_ETF_LIMIT_PCT


def etf_price_limits(
    pre_close: float, row_limit_pct: object, master_limit_pct: float | None = None
) -> tuple[float, float]:
    """ETF up/down limit prices: previous close +/- effective ratio, tick-rounded."""
    ratio = etf_limit_pct(row_limit_pct, master_limit_pct)
    if not math.isfinite(pre_close):
        return pre_close, pre_close
    previous = Decimal(str(pre_close))
    move = previous * Decimal(str(ratio))
    up = float((previous + move).quantize(_ETF_TICK, rounding=ROUND_HALF_UP))
    down = float((previous - move).quantize(_ETF_TICK, rounding=ROUND_HALF_UP))
    return up, down
