"""
Unified historical date-segmented China exchange fee model (local-204 S4A).

Single authoritative implementation consumed by Track 1, Track 2, Wave 2,
Paper auto-follow, and Joint-Cash multi-strategy backtests.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Final

from ditto_kernel.microstructure import AssetClassKind, BoardKind, normalize_board
from ditto_kernel.order import OrderSide

__all__ = [
    "STAMP_DUTY_HALVING_DATE",
    "TradeFeeBreakdown",
    "TradeFeeConfig",
    "compute_trade_fees",
    "historical_stamp_duty_rate",
    "historical_transfer_fee_rate",
    "sell_fee_would_overdraft_cash",
]

_ZERO_TOL: Final[float] = 1e-12
STAMP_DUTY_HALVING_DATE: Final[date] = date(2023, 8, 28)
_TRANSFER_FEE_CUT_DATE: Final[date] = date(2022, 4, 29)
_STOCK_DEFAULT_STAMP_MODERN: Final[float] = 0.0005
_STOCK_DEFAULT_STAMP_HISTORICAL: Final[float] = 0.001
_STOCK_DEFAULT_TRANSFER_MODERN: Final[float] = 0.00001
_STOCK_DEFAULT_TRANSFER_HISTORICAL: Final[float] = 0.00002
_STAMP_EXEMPT_ASSETS: Final[frozenset[str]] = frozenset(
    {"etf", "cb", "repo", "futures"}
)
_TRANSFER_EXEMPT_ASSETS: Final[frozenset[str]] = frozenset(
    {"etf", "cb", "repo", "futures"}
)
_DEFAULT_STOCK_MIN_COMMISSION: Final[float] = 5.0
_DEFAULT_ETF_MIN_COMMISSION: Final[float] = 0.0


def _coerce_date(value: date | str) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(value[:10])


def historical_stamp_duty_rate(
    trade_date: date | str,
    *,
    asset_class: AssetClassKind | str = "stock",
) -> float:
    """
    Authoritative China exchange sell-side stamp duty rate on ``trade_date``.

    - ETFs, convertible bonds (``cb``), repo, and futures are exempt (0.0).
    - A-share stocks: 0.10% before 2023-08-28, 0.05% on and after 2023-08-28.
    """
    norm_asset = str(asset_class).strip().lower()
    if norm_asset in _STAMP_EXEMPT_ASSETS:
        return 0.0
    day = _coerce_date(trade_date)
    return (
        _STOCK_DEFAULT_STAMP_MODERN
        if day >= STAMP_DUTY_HALVING_DATE
        else _STOCK_DEFAULT_STAMP_HISTORICAL
    )


def historical_transfer_fee_rate(
    trade_date: date | str,
    *,
    asset_class: AssetClassKind | str = "stock",
) -> float:
    """
    Authoritative China CSDC transfer fee rate on ``trade_date``.

    - ETFs, convertible bonds (``cb``), repo, and futures are exempt (0.0).
    - A-share stocks: 0.002% before 2022-04-29, 0.001% on and after 2022-04-29.
    """
    norm_asset = str(asset_class).strip().lower()
    if norm_asset in _TRANSFER_EXEMPT_ASSETS:
        return 0.0
    day = _coerce_date(trade_date)
    return (
        _STOCK_DEFAULT_TRANSFER_MODERN
        if day >= _TRANSFER_FEE_CUT_DATE
        else _STOCK_DEFAULT_TRANSFER_HISTORICAL
    )


@dataclass(frozen=True, slots=True)
class TradeFeeConfig:
    """Unified fee configuration shared across Track 1, Track 2, Wave 2, and Paper."""

    commission_rate: float = 0.0003
    min_commission_cny: float | None = None
    stamp_duty_override: float | None = None
    transfer_fee_override: float | None = None
    use_historical_segmented_rates: bool = True


@dataclass(frozen=True, slots=True)
class TradeFeeBreakdown:
    """Exact component breakdown of one trade's explicit fees in CNY."""

    commission_cny: float
    stamp_duty_cny: float
    transfer_fee_cny: float
    effective_stamp_rate: float
    effective_transfer_rate: float

    @property
    def total_fee_cny(self) -> float:
        """Return sum of commission, stamp duty, and transfer fee in CNY."""
        return self.commission_cny + self.stamp_duty_cny + self.transfer_fee_cny


def sell_fee_would_overdraft_cash(
    *,
    available_cash_cny: float,
    gross_proceeds_cny: float,
    fee_cny: float,
) -> bool:
    """Return True iff a dust sell's fee exceeds proceeds and drains cash < 0."""
    return fee_cny > gross_proceeds_cny and (
        available_cash_cny + gross_proceeds_cny - fee_cny < 0.0
    )


def compute_trade_fees(
    notional_cny: float,
    *,
    side: OrderSide,
    trade_date: date | str,
    asset_class: AssetClassKind | str = "stock",
    board: BoardKind | str | None = None,
    config: TradeFeeConfig | None = None,
) -> TradeFeeBreakdown:
    """Compute unified commission, historical stamp duty, and transfer fee."""
    _ = normalize_board(board)
    if not math.isfinite(notional_cny) or notional_cny <= _ZERO_TOL:
        return TradeFeeBreakdown(
            commission_cny=0.0,
            stamp_duty_cny=0.0,
            transfer_fee_cny=0.0,
            effective_stamp_rate=0.0,
            effective_transfer_rate=0.0,
        )

    cfg = config if config is not None else TradeFeeConfig()
    norm_asset = str(asset_class).strip().lower()
    is_stamp_exempt = norm_asset in _STAMP_EXEMPT_ASSETS
    is_transfer_exempt = norm_asset in _TRANSFER_EXEMPT_ASSETS

    if cfg.min_commission_cny is not None:
        min_comm = max(0.0, float(cfg.min_commission_cny))
    elif norm_asset in {"etf", "cb"}:
        min_comm = _DEFAULT_ETF_MIN_COMMISSION
    else:
        min_comm = _DEFAULT_STOCK_MIN_COMMISSION

    commission = max(min_comm, notional_cny * max(0.0, float(cfg.commission_rate)))

    if is_stamp_exempt:
        stamp_rate = 0.0
    elif cfg.stamp_duty_override is not None:
        stamp_rate = max(0.0, float(cfg.stamp_duty_override))
    elif cfg.use_historical_segmented_rates:
        stamp_rate = historical_stamp_duty_rate(trade_date, asset_class=norm_asset)
    else:
        stamp_rate = _STOCK_DEFAULT_STAMP_MODERN
    stamp_duty = notional_cny * stamp_rate if side is OrderSide.SELL else 0.0

    if is_transfer_exempt:
        transfer_rate = 0.0
    elif cfg.transfer_fee_override is not None:
        transfer_rate = max(0.0, float(cfg.transfer_fee_override))
    elif cfg.use_historical_segmented_rates:
        transfer_rate = historical_transfer_fee_rate(trade_date, asset_class=norm_asset)
    else:
        transfer_rate = _STOCK_DEFAULT_TRANSFER_MODERN
    transfer_fee = notional_cny * transfer_rate

    return TradeFeeBreakdown(
        commission_cny=commission,
        stamp_duty_cny=stamp_duty,
        transfer_fee_cny=transfer_fee,
        effective_stamp_rate=stamp_rate,
        effective_transfer_rate=transfer_rate,
    )
