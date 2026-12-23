"""
LEAN 5-stage zero-I/O StrategyDecisionCore (local-204 S4A).

Single authoritative pure-function decision pipeline shared identically across:
- Track 1 vectorized screening (``ditto_backtest.vectorized``)
- Track 2 event-driven backtest (``ditto_application.processes.strategy.track2_runner``)
- Wave 2 post-close EOD signal generation (``wave2_signal_automation``)
- Paper mechanical auto-follow (``wave2_signal_automation``)

Five orthogonal zero-I/O stages:
1. ``UniverseMaskStage`` — filter eligible candidates by tradable mask & exclusions
2. ``AlphaRankerStage`` — deterministic score ranking & K1/K2 buffer selection
3. ``PortfolioConstructorStage`` — equal / score / inverse-vol / 60d causal risk-parity
4. ``RiskClampStage`` — deterministic order: ``min_weight`` prune -> iterative
   ``max_single_weight`` cap (optional proportional redistribution) ->
   ``max_industry_weight`` (SW L1 ``'sw_pit'``) cap -> ``cash_target`` conservation
5. ``TargetDiffExecutionPlannerStage`` — microstructure-aware target-to-order diff
   with unified historical date-segmented fee calculation.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

import numpy as np
import numpy.typing as npt
from ditto_kernel.microstructure import (
    AssetClassKind,
    BoardKind,
    InstrumentMicrostructure,
    normalize_board,
    resolve_instrument_microstructure,
    round_order_quantity,
)
from ditto_kernel.order import OrderSide

from ditto_strategy.specs.buffer import (
    BufferSelectionResult,
    apply_buffer_selection,
    rank_scores,
)

__all__ = [
    "DEFAULT_RISK_PARITY_LOOKBACK",
    "STAMP_DUTY_HALVING_DATE",
    "AlphaRankerStage",
    "DecisionExecutionOrder",
    "DecisionPipelineInput",
    "DecisionPipelineOutput",
    "DecisionWeightConfig",
    "PortfolioConstructorStage",
    "RiskClampResult",
    "RiskClampStage",
    "StrategyDecisionCore",
    "TargetDiffExecutionPlannerStage",
    "TargetDiffPlanRequest",
    "TradeFeeBreakdown",
    "TradeFeeConfig",
    "UniverseMaskStage",
    "clamp_target_weights",
    "compute_raw_allocation_weights",
    "compute_risk_parity_weights",
    "compute_trade_fees",
    "historical_stamp_duty_rate",
    "historical_transfer_fee_rate",
]

type FloatArray1D = npt.NDArray[np.float64]
type FloatArray2D = npt.NDArray[np.float64]
type CoreAllocationMethod = Literal[
    "equal_weight",
    "score_weight",
    "inverse_vol",
    "risk_parity",
]

_ZERO_TOL: Final[float] = 1e-12
_MIN_VOL_FLOOR: Final[float] = 1e-6
_DEFAULT_FALLBACK_VOL: Final[float] = 0.02
_SCORE_SHIFT_EPS: Final[float] = 1e-6
_RISK_PARITY_MIN_OBS: Final[int] = 5
_RISK_PARITY_ITERS: Final[int] = 30
DEFAULT_RISK_PARITY_LOOKBACK: Final[int] = 60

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

    - ETFs, convertible bonds (``cb``), repo, and futures are permanently exempt (0.0).
    - A-share stocks: 0.10% strictly before 2023-08-28, 0.05% on and after 2023-08-28.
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


def compute_trade_fees(
    notional_cny: float,
    *,
    side: OrderSide,
    trade_date: date | str,
    asset_class: AssetClassKind | str = "stock",
    board: BoardKind | str | None = None,
    config: TradeFeeConfig | None = None,
) -> TradeFeeBreakdown:
    """
    Compute unified commission, historical stamp duty, and transfer fee.

    Honors canonical lowercase board (``"main" | "chinext" | "star" | "bse"``)
    and asset class (``"stock" | "etf" | "cb"``) exemptions identically across
    all four engines.
    """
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


@dataclass(frozen=True, slots=True)
class DecisionWeightConfig:
    """Canonical weight construction and clamping configuration."""

    allocation_method: CoreAllocationMethod = "equal_weight"
    cash_target: float = 0.0
    max_single_weight: float = 1.0
    min_weight: float = 0.0
    max_industry_weight: float | None = None
    redistribute_cap_excess: bool = True
    risk_parity_lookback: int = DEFAULT_RISK_PARITY_LOOKBACK
    industry_taxonomy: str = "sw_pit"


@dataclass(frozen=True, slots=True)
class RiskClampResult:
    """Deterministic post-processed weights and diagnostic clip/drop counters."""

    weights: FloatArray1D
    single_weight_cap_clips: int
    min_weight_drops: int
    industry_cap_clips: int
    retained_cash: float


def compute_risk_parity_weights(
    close_window: FloatArray2D,
    fallback_vol: FloatArray1D,
    *,
    lookback_days: int = DEFAULT_RISK_PARITY_LOOKBACK,
) -> FloatArray1D:
    """
    Canonical causal risk-parity weights over the trailing ``lookback_days`` (60d).

    Always truncates ``close_window`` to at most ``lookback_days + 1`` rows so
    return covariance is identically computed over at most 60 trading days across
    Track 1, Track 2, and Wave 2.
    """
    k = fallback_vol.size
    if k == 0:
        return np.zeros(0, dtype=np.float64)
    if k == 1:
        return np.ones(1, dtype=np.float64)

    max_rows = max(2, int(lookback_days) + 1)
    trimmed = (
        close_window[-max_rows:] if close_window.shape[0] > max_rows else close_window
    )
    if trimmed.shape[0] < _RISK_PARITY_MIN_OBS + 1:
        inv_v = 1.0 / np.where(
            np.isfinite(fallback_vol) & (fallback_vol > _MIN_VOL_FLOOR),
            fallback_vol,
            _DEFAULT_FALLBACK_VOL,
        )
        return inv_v / float(np.sum(inv_v))

    prev = trimmed[:-1]
    curr = trimmed[1:]
    valid = np.isfinite(prev) & np.isfinite(curr) & (prev > _ZERO_TOL)
    if int(np.count_nonzero(np.any(valid, axis=1))) < _RISK_PARITY_MIN_OBS:
        inv_v = 1.0 / np.where(
            np.isfinite(fallback_vol) & (fallback_vol > _MIN_VOL_FLOOR),
            fallback_vol,
            _DEFAULT_FALLBACK_VOL,
        )
        return inv_v / float(np.sum(inv_v))

    rets = np.where(valid, (curr - prev) / np.where(valid, prev, 1.0), 0.0)
    cov = np.atleast_2d(np.cov(rets, rowvar=False)).astype(np.float64)
    cov = np.where(np.isfinite(cov), cov, 0.0)
    cov = cov + np.eye(k, dtype=np.float64) * 1e-6

    w = np.full(k, 1.0 / float(k), dtype=np.float64)
    for _ in range(_RISK_PARITY_ITERS):
        sigma_w = cov @ w
        port_var = float(np.dot(w, sigma_w))
        if port_var <= _ZERO_TOL:
            break
        rc = w * sigma_w
        target = port_var / float(k)
        w = w * np.sqrt(np.maximum(target / np.maximum(rc, _ZERO_TOL), 1e-6))
        w_sum = float(np.sum(w))
        if w_sum <= _ZERO_TOL:
            return np.full(k, 1.0 / float(k), dtype=np.float64)
        w /= w_sum
    return w


def compute_raw_allocation_weights(
    *,
    method: CoreAllocationMethod,
    scores: FloatArray1D,
    volatilities: FloatArray1D | None = None,
    close_window: FloatArray2D | None = None,
    risk_parity_lookback: int = DEFAULT_RISK_PARITY_LOOKBACK,
) -> FloatArray1D:
    """Compute un-clamped unit-sum allocation weights for selected candidates."""
    k = scores.size
    if k == 0:
        return np.zeros(0, dtype=np.float64)

    if method == "score_weight":
        finite_scores = np.where(np.isfinite(scores), scores, 0.0)
        min_val = float(finite_scores.min().item())
        shifted = finite_scores - min_val + _SCORE_SHIFT_EPS
        total = float(shifted.sum().item())
        if total > _ZERO_TOL:
            return shifted / total
        return np.full(k, 1.0 / float(k), dtype=np.float64)

    if method == "inverse_vol":
        vol = (
            volatilities
            if volatilities is not None and volatilities.size == k
            else np.full(k, _DEFAULT_FALLBACK_VOL, dtype=np.float64)
        )
        safe_vol = np.where(
            np.isfinite(vol) & (vol > _MIN_VOL_FLOOR), vol, _DEFAULT_FALLBACK_VOL
        )
        inv = 1.0 / safe_vol
        return inv / float(np.sum(inv))

    if method == "risk_parity":
        fallback = (
            volatilities
            if volatilities is not None and volatilities.size == k
            else np.full(k, _DEFAULT_FALLBACK_VOL, dtype=np.float64)
        )
        cwin = (
            close_window
            if close_window is not None and close_window.shape[1] == k
            else np.empty((0, k), dtype=np.float64)
        )
        return compute_risk_parity_weights(
            cwin,
            fallback,
            lookback_days=risk_parity_lookback,
        )

    return np.full(k, 1.0 / float(k), dtype=np.float64)


def _prune_min_weight(
    w: FloatArray1D,
    *,
    min_weight: float,
    investable: float,
) -> tuple[FloatArray1D, int, bool]:
    if min_weight <= _ZERO_TOL:
        return w, 0, False
    below = (w > _ZERO_TOL) & (w < min_weight - _ZERO_TOL)
    min_drops = int(np.count_nonzero(below))
    if min_drops <= 0:
        return w, 0, False
    w[below] = 0.0
    rem_sum = float(np.sum(w))
    if rem_sum <= _ZERO_TOL:
        return np.zeros_like(w), min_drops, True
    return (w / rem_sum) * investable, min_drops, False


def _cap_single_weights(
    w: FloatArray1D,
    *,
    max_single_weight: float,
    redistribute_cap_excess: bool,
) -> tuple[FloatArray1D, int]:
    cap = min(1.0, max(_ZERO_TOL, float(max_single_weight)))
    capped = np.zeros(w.size, dtype=np.bool_)
    if not redistribute_cap_excess:
        over = w > cap + _ZERO_TOL
        w[over] = cap
        return w, int(np.count_nonzero(over))
    for _ in range(w.size + 1):
        over = (~capped) & (w > cap + _ZERO_TOL)
        if not np.any(over):
            break
        excess = float(np.sum(w[over] - cap))
        w[over] = cap
        capped |= over
        free = (~capped) & (w > _ZERO_TOL)
        free_sum = float(np.sum(w[free]))
        if free_sum <= _ZERO_TOL:
            break
        w[free] += excess * (w[free] / free_sum)
    return w, int(np.count_nonzero(capped))


def _cap_industry_weights(
    w: FloatArray1D,
    *,
    max_industry_weight: float | None,
    industries: Sequence[str | None] | None,
) -> int:
    if (
        max_industry_weight is None
        or max_industry_weight <= _ZERO_TOL
        or industries is None
        or len(industries) != w.size
    ):
        return 0
    ind_cap = float(max_industry_weight)
    ind_totals: dict[str, float] = {}
    norm_inds: list[str] = []
    for idx, raw_ind in enumerate(industries):
        ind_s = (raw_ind or "").strip()
        norm_inds.append(ind_s)
        if ind_s and ind_s != "Unclassified" and w[idx] > _ZERO_TOL:
            ind_totals[ind_s] = ind_totals.get(ind_s, 0.0) + float(w[idx])
    ind_clips = 0
    for ind_s, ind_sum in ind_totals.items():
        if ind_sum > ind_cap + _ZERO_TOL:
            scale = ind_cap / ind_sum
            for idx, label in enumerate(norm_inds):
                if label == ind_s and w[idx] > _ZERO_TOL:
                    w[idx] *= scale
                    ind_clips += 1
    return ind_clips


def clamp_target_weights(
    raw_weights: FloatArray1D,
    *,
    cash_target: float = 0.0,
    max_single_weight: float = 1.0,
    min_weight: float = 0.0,
    max_industry_weight: float | None = None,
    industries: Sequence[str | None] | None = None,
    redistribute_cap_excess: bool = True,
) -> RiskClampResult:
    """
    Deterministic RiskClamp pipeline in canonical order.

    1. Normalize positive weights to ``investable = max(0, 1 - cash_target)``.
    2. Prune weights strictly below ``min_weight`` and renormalize remaining.
    3. Iteratively cap positions above ``max_single_weight``.
    4. Cap each non-empty SW L1 industry group to ``max_industry_weight``.
    5. Verify ``sum(weights) <= investable`` and report ``retained_cash``.
    """
    n = raw_weights.size
    investable = max(0.0, 1.0 - max(0.0, float(cash_target)))
    empty = RiskClampResult(
        weights=np.zeros(n, dtype=np.float64),
        single_weight_cap_clips=0,
        min_weight_drops=0,
        industry_cap_clips=0,
        retained_cash=1.0,
    )
    if n == 0 or investable <= _ZERO_TOL:
        return empty

    w = np.where(
        np.isfinite(raw_weights) & (raw_weights > _ZERO_TOL), raw_weights, 0.0
    ).astype(np.float64, copy=True)
    total = float(np.sum(w))
    if total <= _ZERO_TOL:
        return empty
    w = (w / total) * investable

    w, min_drops, all_dropped = _prune_min_weight(
        w, min_weight=min_weight, investable=investable
    )
    if all_dropped:
        return RiskClampResult(
            weights=w,
            single_weight_cap_clips=0,
            min_weight_drops=min_drops,
            industry_cap_clips=0,
            retained_cash=1.0,
        )

    w, cap_clips = _cap_single_weights(
        w,
        max_single_weight=max_single_weight,
        redistribute_cap_excess=redistribute_cap_excess,
    )
    ind_clips = _cap_industry_weights(
        w,
        max_industry_weight=max_industry_weight,
        industries=industries,
    )

    final_sum = float(np.sum(w))
    if final_sum > investable + _ZERO_TOL:
        w *= investable / final_sum
        final_sum = float(np.sum(w))

    return RiskClampResult(
        weights=w,
        single_weight_cap_clips=cap_clips,
        min_weight_drops=min_drops,
        industry_cap_clips=ind_clips,
        retained_cash=max(0.0, 1.0 - final_sum),
    )


class UniverseMaskStage:
    """Stage 1: Filter candidate alpha scores by tradable mask and exclusions."""

    @staticmethod
    def filter_candidates(
        scores: Mapping[int, float],
        *,
        tradable_ids: set[int] | frozenset[int] | None = None,
        excluded_ids: set[int] | frozenset[int] | None = None,
    ) -> dict[int, float]:
        """Return finite eligible candidate scores."""
        excluded = excluded_ids or frozenset()
        out: dict[int, float] = {}
        for iid, score in scores.items():
            if iid in excluded:
                continue
            if tradable_ids is not None and iid not in tradable_ids:
                continue
            if math.isfinite(score):
                out[int(iid)] = float(score)
        return out


class AlphaRankerStage:
    """Stage 2: Deterministic ranking and K1/K2 turnover buffer selection."""

    @staticmethod
    def select(
        eligible_scores: Mapping[int, float],
        *,
        current_holdings: set[int] | frozenset[int],
        enter_rank: int,
        exit_rank: int,
        target_count: int | None = None,
    ) -> BufferSelectionResult:
        """Rank scores descending (tie-break by ``instrument_id`` asc) and buffer."""
        ranked = rank_scores(eligible_scores)
        return apply_buffer_selection(
            current_holdings=current_holdings,
            ranked_candidates=ranked,
            enter_rank=enter_rank,
            exit_rank=exit_rank,
            target_count=target_count if target_count is not None else enter_rank,
        )


class PortfolioConstructorStage:
    """Stage 3: Compute un-clamped unit-sum weights for selected instruments."""

    @staticmethod
    def construct(
        selected_ids: Sequence[int],
        *,
        scores: Mapping[int, float],
        config: DecisionWeightConfig,
        volatilities: Mapping[int, float] | None = None,
        close_window: FloatArray2D | None = None,
    ) -> FloatArray1D:
        """Compute raw allocation weights using unified method semantics."""
        if not selected_ids:
            return np.zeros(0, dtype=np.float64)
        score_arr = np.asarray(
            [float(scores.get(iid, 0.0)) for iid in selected_ids], dtype=np.float64
        )
        vol_arr = (
            np.asarray(
                [
                    float(volatilities.get(iid, _DEFAULT_FALLBACK_VOL))
                    for iid in selected_ids
                ],
                dtype=np.float64,
            )
            if volatilities is not None
            else None
        )
        return compute_raw_allocation_weights(
            method=config.allocation_method,
            scores=score_arr,
            volatilities=vol_arr,
            close_window=close_window,
            risk_parity_lookback=config.risk_parity_lookback,
        )


class RiskClampStage:
    """Stage 4: Apply min_weight, max_single_weight, SW L1 industry cap, cash_target."""

    @staticmethod
    def apply(
        raw_weights: FloatArray1D,
        *,
        config: DecisionWeightConfig,
        industries: Sequence[str | None] | None = None,
    ) -> RiskClampResult:
        """Apply deterministic clamping rules in canonical order."""
        return clamp_target_weights(
            raw_weights,
            cash_target=config.cash_target,
            max_single_weight=config.max_single_weight,
            min_weight=config.min_weight,
            max_industry_weight=config.max_industry_weight,
            industries=industries,
            redistribute_cap_excess=config.redistribute_cap_excess,
        )


@dataclass(frozen=True, slots=True)
class DecisionExecutionOrder:
    """One planned order from Stage 5 with microstructure & fee estimate."""

    instrument_id: int
    side: OrderSide
    quantity: int
    reference_price: float
    estimated_notional_cny: float
    estimated_fee_cny: float


@dataclass(frozen=True, slots=True)
class TargetDiffPlanRequest:
    """Bundled inputs for Stage 5 microstructure- and fee-aware order planning."""

    target_weights: Mapping[int, float]
    current_qty: Mapping[int, int]
    available_qty: Mapping[int, int] | None
    prices: Mapping[int, float]
    equity_cny: float
    available_cash_cny: float
    trade_date: date | str
    microstructures: Mapping[int, InstrumentMicrostructure] | None = None
    fee_config: TradeFeeConfig | None = None
    slippage_bps: float = 0.0


def _effective_transfer_rate(
    micro: InstrumentMicrostructure,
    trade_date: date | str,
    fee_cfg: TradeFeeConfig,
) -> float:
    if micro.asset_class in _TRANSFER_EXEMPT_ASSETS:
        return 0.0
    if fee_cfg.transfer_fee_override is not None:
        return fee_cfg.transfer_fee_override
    return historical_transfer_fee_rate(trade_date, asset_class=micro.asset_class)


def _affordable_buy_order(
    *,
    iid: int,
    desired_qty: int,
    ref_px: float,
    micro: InstrumentMicrostructure,
    projected_cash: float,
    request: TargetDiffPlanRequest,
    fee_cfg: TradeFeeConfig,
) -> tuple[DecisionExecutionOrder | None, float]:
    slip = max(0.0, float(request.slippage_bps)) / 10_000.0
    trade_date = request.trade_date
    buy_px = ref_px * (1.0 + slip)
    min_comm = (
        fee_cfg.min_commission_cny
        if fee_cfg.min_commission_cny is not None
        else (
            _DEFAULT_ETF_MIN_COMMISSION
            if micro.asset_class in {"etf", "cb"}
            else _DEFAULT_STOCK_MIN_COMMISSION
        )
    )
    rate = max(0.0, fee_cfg.commission_rate) + _effective_transfer_rate(
        micro, trade_date, fee_cfg
    )
    affordable_qty = desired_qty
    while affordable_qty >= micro.min_buy_qty:
        gross = affordable_qty * buy_px
        fees = compute_trade_fees(
            gross,
            side=OrderSide.BUY,
            trade_date=trade_date,
            asset_class=micro.asset_class,
            board=micro.board,
            config=fee_cfg,
        )
        total_need = gross + fees.total_fee_cny
        if total_need <= projected_cash + 1e-9:
            order = DecisionExecutionOrder(
                instrument_id=iid,
                side=OrderSide.BUY,
                quantity=affordable_qty,
                reference_price=ref_px,
                estimated_notional_cny=gross,
                estimated_fee_cny=fees.total_fee_cny,
            )
            return order, max(0.0, projected_cash - total_need)
        max_gross = max(0.0, (projected_cash - min_comm) / (1.0 + rate))
        next_qty = round_order_quantity(
            OrderSide.BUY,
            int(max_gross // max(buy_px, _ZERO_TOL)),
            0,
            micro,
        )
        stepped = affordable_qty - micro.buy_step_qty
        affordable_qty = (
            min(stepped, next_qty) if next_qty < affordable_qty else stepped
        )
    return None, projected_cash


class TargetDiffExecutionPlannerStage:
    """Stage 5: Pure microstructure- and fee-aware target-weight diff planner."""

    @staticmethod
    def plan_orders(
        request: TargetDiffPlanRequest,
    ) -> tuple[tuple[DecisionExecutionOrder, ...], tuple[DecisionExecutionOrder, ...]]:
        """
        Compute sells and cash-funded buys in canonical board-lot quantities.

        Returns ``(sell_orders, buy_orders)`` with guaranteed non-negative cash.
        """
        sells: list[DecisionExecutionOrder] = []
        raw_buys: list[tuple[int, int, float, InstrumentMicrostructure]] = []
        slip = max(0.0, float(request.slippage_bps)) / 10_000.0
        projected_cash = max(0.0, float(request.available_cash_cny))
        micro_map = request.microstructures or {}
        fee_cfg = (
            request.fee_config if request.fee_config is not None else TradeFeeConfig()
        )
        default_micro = resolve_instrument_microstructure(asset_class="stock")
        all_iids = sorted(
            set(request.current_qty.keys()) | set(request.target_weights.keys())
        )

        for iid in all_iids:
            ref_px = float(request.prices.get(iid, 0.0))
            if not math.isfinite(ref_px) or ref_px <= _ZERO_TOL:
                continue
            micro = micro_map.get(iid, default_micro)
            cur = max(0, int(request.current_qty.get(iid, 0)))
            sellable = (
                max(0, int(request.available_qty.get(iid, cur)))
                if request.available_qty is not None
                else cur
            )
            tgt_w = max(0.0, float(request.target_weights.get(iid, 0.0)))
            xfer = _effective_transfer_rate(micro, request.trade_date, fee_cfg)
            buy_unit_cost = ref_px * (
                1.0 + slip + max(0.0, fee_cfg.commission_rate) + xfer
            )
            raw_tgt_qty = (
                int((request.equity_cny * tgt_w) // max(buy_unit_cost, _ZERO_TOL))
                if tgt_w > _ZERO_TOL and request.equity_cny > _ZERO_TOL
                else 0
            )
            tgt_qty = round_order_quantity(OrderSide.BUY, raw_tgt_qty, 0, micro)
            delta = tgt_qty - cur
            if delta < 0:
                sell_qty = round_order_quantity(
                    OrderSide.SELL, abs(delta), sellable, micro
                )
                if sell_qty <= 0:
                    continue
                gross = sell_qty * ref_px * max(0.0, 1.0 - slip)
                fees = compute_trade_fees(
                    gross,
                    side=OrderSide.SELL,
                    trade_date=request.trade_date,
                    asset_class=micro.asset_class,
                    board=micro.board,
                    config=fee_cfg,
                )
                if fees.total_fee_cny > gross and (
                    projected_cash + gross - fees.total_fee_cny < 0.0
                ):
                    continue
                projected_cash += gross - fees.total_fee_cny
                sells.append(
                    DecisionExecutionOrder(
                        instrument_id=iid,
                        side=OrderSide.SELL,
                        quantity=sell_qty,
                        reference_price=ref_px,
                        estimated_notional_cny=gross,
                        estimated_fee_cny=fees.total_fee_cny,
                    )
                )
            elif delta > 0:
                buy_qty = round_order_quantity(OrderSide.BUY, delta, 0, micro)
                if buy_qty > 0:
                    raw_buys.append((iid, buy_qty, ref_px, micro))

        buys: list[DecisionExecutionOrder] = []
        for iid, desired_qty, ref_px, micro in raw_buys:
            order, projected_cash = _affordable_buy_order(
                iid=iid,
                desired_qty=desired_qty,
                ref_px=ref_px,
                micro=micro,
                projected_cash=projected_cash,
                request=request,
                fee_cfg=fee_cfg,
            )
            if order is not None:
                buys.append(order)

        return tuple(sells), tuple(buys)


@dataclass(frozen=True, slots=True)
class DecisionPipelineInput:
    """Bundled zero-I/O inputs for one StrategyDecisionCore rebalance evaluation."""

    scores: Mapping[int, float]
    current_holdings: set[int] | frozenset[int]
    enter_rank: int
    exit_rank: int
    weight_config: DecisionWeightConfig
    tradable_ids: set[int] | frozenset[int] | None = None
    excluded_ids: set[int] | frozenset[int] | None = None
    target_count: int | None = None
    volatilities: Mapping[int, float] | None = None
    close_window: FloatArray2D | None = None
    close_window_ids: Sequence[int] | None = None
    industry_map: Mapping[int, str] | None = None


@dataclass(frozen=True, slots=True)
class DecisionPipelineOutput:
    """Deterministic output of running Stages 1-4 of StrategyDecisionCore."""

    selected_ids: tuple[int, ...]
    exited_ids: tuple[int, ...]
    target_weights: dict[int, float]
    clamp_result: RiskClampResult


class StrategyDecisionCore:
    """LEAN 5-stage zero-I/O strategy decision facade."""

    @staticmethod
    def evaluate_targets(inp: DecisionPipelineInput) -> DecisionPipelineOutput:
        """Execute Stages 1-4 (Mask -> Rank/Buffer -> Construct -> RiskClamp)."""
        eligible = UniverseMaskStage.filter_candidates(
            inp.scores,
            tradable_ids=inp.tradable_ids,
            excluded_ids=inp.excluded_ids,
        )
        selection = AlphaRankerStage.select(
            eligible,
            current_holdings=inp.current_holdings,
            enter_rank=inp.enter_rank,
            exit_rank=inp.exit_rank,
            target_count=inp.target_count,
        )
        selected = selection.selected
        if not selected:
            empty_clamp = RiskClampResult(
                weights=np.zeros(0, dtype=np.float64),
                single_weight_cap_clips=0,
                min_weight_drops=0,
                industry_cap_clips=0,
                retained_cash=1.0,
            )
            return DecisionPipelineOutput(
                selected_ids=(),
                exited_ids=selection.exited,
                target_weights={},
                clamp_result=empty_clamp,
            )

        selected_close_win: FloatArray2D | None = None
        if inp.close_window is not None and inp.close_window_ids is not None:
            col_by_id = {int(iid): idx for idx, iid in enumerate(inp.close_window_ids)}
            if all(iid in col_by_id for iid in selected):
                cols = [col_by_id[iid] for iid in selected]
                selected_close_win = inp.close_window[:, cols]
        elif inp.close_window is not None and inp.close_window.shape[1] == len(
            selected
        ):
            selected_close_win = inp.close_window

        raw_w = PortfolioConstructorStage.construct(
            selected,
            scores=eligible,
            config=inp.weight_config,
            volatilities=inp.volatilities,
            close_window=selected_close_win,
        )
        industries = (
            tuple(inp.industry_map.get(iid) for iid in selected)
            if inp.industry_map is not None
            else None
        )
        clamp = RiskClampStage.apply(
            raw_w,
            config=inp.weight_config,
            industries=industries,
        )
        weights_map = {
            int(iid): float(w)
            for iid, w in zip(selected, clamp.weights.tolist(), strict=True)
            if float(w) > _ZERO_TOL
        }
        return DecisionPipelineOutput(
            selected_ids=selected,
            exited_ids=selection.exited,
            target_weights=weights_map,
            clamp_result=clamp,
        )
