"""Pure zero-I/O 4-level auction and 5-level order-book liquidity prechecker."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "AuctionPointInput",
    "AuctionSnapshotInput",
    "AuctionTrend",
    "AuctionUnmatchedBias",
    "DepthLevel",
    "OrderBookMetrics",
    "OrderBookSnapshotInput",
    "PreOpenEvaluationInput",
    "PreOpenLiquidityAssessment",
    "PrecheckVerdict",
    "compute_order_book_metrics",
    "evaluate_pre_open_and_liquidity",
]

type PrecheckVerdict = Literal[
    "executable",
    "chase_warning",
    "tight_liquidity",
    "halted_or_limit_blocked",
]
type AuctionTrend = Literal["rising", "falling", "flat", "unavailable"]
type AuctionUnmatchedBias = Literal[
    "buy_imbalance",
    "sell_imbalance",
    "balanced",
    "unavailable",
]

_OBI_DECAY_WEIGHTS: Final[tuple[float, ...]] = tuple(
    math.exp(-0.5 * idx) for idx in range(5)
)
_CHASE_GAP_ATR_THRESHOLD: Final = 1.5
_ORDER_TO_DEPTH_WARN_RATIO: Final = 0.25
_SPREAD_WARN_BPS: Final = 30.0
_AUCTION_NON_CANCEL_START_SEC: Final = 9 * 3600 + 20 * 60
_AUCTION_NON_CANCEL_END_SEC: Final = 9 * 3600 + 25 * 60
_TREND_FLAT_THRESHOLD: Final = 0.0005
_LIMIT_TOLERANCE: Final = 0.002
_NEAR_UP_LIMIT_THRESHOLD: Final = 0.005
_ETF_NAV_PREMIUM_WARN_THRESHOLD: Final = 0.015


@dataclass(frozen=True, slots=True)
class DepthLevel:
    """One 5-level order-book price level in shares and CNY."""

    price: float
    volume_shares: float
    amount_cny: float


@dataclass(frozen=True, slots=True)
class AuctionPointInput:
    """One timestamped sample along the 09:15-09:25 call-auction trajectory."""

    time_label: str
    time_seconds: int
    price: float
    matched_volume_shares: float
    unmatched_volume_shares: float
    unmatched_direction: int


@dataclass(frozen=True, slots=True)
class AuctionSnapshotInput:
    """Call-auction summary for pre-open gap and volume evaluation."""

    pre_close: float | None = None
    open_price: float | None = None
    open_volume_shares: float | None = None
    open_amount_cny: float | None = None
    series: tuple[AuctionPointInput, ...] = ()


@dataclass(frozen=True, slots=True)
class OrderBookSnapshotInput:
    """5-level live order book snapshot normalized to shares and CNY."""

    last_price: float
    pre_close: float
    buy_levels: tuple[DepthLevel, ...] = ()
    sell_levels: tuple[DepthLevel, ...] = ()


@dataclass(frozen=True, slots=True)
class OrderBookMetrics:
    """Computed 5-level order-book spread, depth, OBI_5, and 1R impact metrics."""

    spread_bps: float | None
    obi_5: float | None
    bid_depth_5_cny: float
    ask_depth_5_cny: float
    same_side_depth_5_cny: float
    order_to_depth_ratio: float | None
    liquidity_warning: bool
    warning_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PreOpenEvaluationInput:
    """Bundled inputs for 4-level pre-open auction & 5-level depth assessment."""

    side: Literal["buy", "sell"] = "buy"
    auction: AuctionSnapshotInput | None = None
    depth_quote: OrderBookSnapshotInput | None = None
    prev_close: float | None = None
    atr_20: float | None = None
    adv_20_shares: float | None = None
    planned_order_cny: float | None = None
    is_suspended: bool = False
    is_st: bool = False
    limit_pct: float | None = None
    stop_loss_price: float | None = None
    etf_unit_nav: float | None = None


@dataclass(frozen=True, slots=True)
class PreOpenLiquidityAssessment:
    """Four-level auction + 5-level order-book liquidity precheck result."""

    verdict: PrecheckVerdict
    gap_pct: float | None
    gap_atr: float | None
    auction_vol_ratio: float | None
    auction_trend_0920_0925: AuctionTrend
    auction_price_change_0920_0925_pct: float | None
    auction_unmatched_bias: AuctionUnmatchedBias
    spread_bps: float | None
    obi_5: float | None
    bid_depth_5_cny: float
    ask_depth_5_cny: float
    same_side_depth_5_cny: float
    order_to_depth_ratio: float | None
    is_suspended: bool
    is_st: bool
    is_limit_up_blocked: bool
    is_limit_down_blocked: bool
    is_one_word_limit: bool
    reasons: tuple[str, ...]
    has_near_up_limit_warning: bool = False
    etf_nav_premium_rate: float | None = None
    has_etf_nav_premium_warning: bool = False
    has_gap_below_stop_loss_warning: bool = False


def _positive_finite(value: float | None) -> float | None:
    if value is None or not math.isfinite(value) or value <= 0.0:
        return None
    return float(value)


def _depth_cny(levels: tuple[DepthLevel, ...]) -> float:
    total = 0.0
    for lvl in levels[:5]:
        if (
            math.isfinite(lvl.price)
            and lvl.price > 0.0
            and math.isfinite(lvl.volume_shares)
            and lvl.volume_shares > 0.0
        ):
            amt = (
                lvl.amount_cny
                if math.isfinite(lvl.amount_cny) and lvl.amount_cny > 0.0
                else lvl.price * lvl.volume_shares
            )
            total += amt
    return total


def _compute_obi_5(
    buys: tuple[DepthLevel, ...],
    sells: tuple[DepthLevel, ...],
) -> float | None:
    w_bid = 0.0
    w_ask = 0.0
    for idx, weight in enumerate(_OBI_DECAY_WEIGHTS):
        if idx < len(buys) and math.isfinite(buys[idx].volume_shares):
            w_bid += weight * max(0.0, buys[idx].volume_shares)
        if idx < len(sells) and math.isfinite(sells[idx].volume_shares):
            w_ask += weight * max(0.0, sells[idx].volume_shares)
    denom = w_bid + w_ask
    return ((w_bid - w_ask) / denom) if denom > 0.0 else None


def _compute_spread_bps(
    buys: tuple[DepthLevel, ...],
    sells: tuple[DepthLevel, ...],
) -> float | None:
    bid1 = _positive_finite(buys[0].price) if buys else None
    ask1 = _positive_finite(sells[0].price) if sells else None
    if bid1 is None or ask1 is None or ask1 < bid1:
        return None
    mid = 0.5 * (bid1 + ask1)
    return ((ask1 - bid1) / mid) * 10_000.0 if mid > 0.0 else None


def compute_order_book_metrics(
    quote: OrderBookSnapshotInput | None,
    *,
    side: Literal["buy", "sell"] = "buy",
    planned_order_cny: float | None = None,
) -> OrderBookMetrics:
    """
    Compute 5-level spread bps, Cont-Kukanov-Stoikov ``OBI_5``, and 1R depth impact.

    ``same_side_depth_5_cny`` represents executable 5-level counterparty depth for
    the intended side (ask depth when buying, bid depth when selling).
    """
    if quote is None:
        return OrderBookMetrics(
            spread_bps=None,
            obi_5=None,
            bid_depth_5_cny=0.0,
            ask_depth_5_cny=0.0,
            same_side_depth_5_cny=0.0,
            order_to_depth_ratio=None,
            liquidity_warning=False,
            warning_reasons=(),
        )

    buys = quote.buy_levels[:5]
    sells = quote.sell_levels[:5]
    bid_depth = _depth_cny(buys)
    ask_depth = _depth_cny(sells)
    exec_depth = ask_depth if side == "buy" else bid_depth
    spread_bps = _compute_spread_bps(buys, sells)
    obi_5 = _compute_obi_5(buys, sells)

    planned = _positive_finite(planned_order_cny)
    order_to_depth: float | None = None
    warnings: list[str] = []
    if not buys and not sells:
        # A quote without a book (HTTP fallback) is no proof of liquidity.
        warnings.append("5-level depth unavailable; liquidity cannot be assessed")
    if planned is not None:
        if exec_depth > 0.0:
            order_to_depth = planned / exec_depth
            if order_to_depth > _ORDER_TO_DEPTH_WARN_RATIO:
                warnings.append(
                    f"1R order notional is {order_to_depth * 100:.1f}% of 5-level depth"
                    " (> 25% impact warning; split or use limit order)"
                )
        else:
            warnings.append("Zero executable 5-level depth for planned 1R order")

    if spread_bps is not None and spread_bps > _SPREAD_WARN_BPS:
        warnings.append(
            f"Bid-ask spread is {spread_bps:.1f} bps (> 30 bps liquidity warning)"
        )

    return OrderBookMetrics(
        spread_bps=spread_bps,
        obi_5=obi_5,
        bid_depth_5_cny=bid_depth,
        ask_depth_5_cny=ask_depth,
        same_side_depth_5_cny=exec_depth,
        order_to_depth_ratio=order_to_depth,
        liquidity_warning=bool(warnings),
        warning_reasons=tuple(warnings),
    )


def _analyze_auction_trajectory(
    auction: AuctionSnapshotInput | None,
) -> tuple[AuctionTrend, float | None, AuctionUnmatchedBias]:
    if auction is None or not auction.series:
        return "unavailable", None, "unavailable"
    points = sorted(auction.series, key=lambda p: p.time_seconds)
    window = [
        p
        for p in points
        if _AUCTION_NON_CANCEL_START_SEC
        <= p.time_seconds
        <= _AUCTION_NON_CANCEL_END_SEC
        and math.isfinite(p.price)
        and p.price > 0.0
    ]
    if not window:
        window = [p for p in points if math.isfinite(p.price) and p.price > 0.0]
    if not window:
        return "unavailable", None, "unavailable"

    first_px = window[0].price
    last_pt = window[-1]
    pct_change = (last_pt.price - first_px) / first_px if first_px > 0.0 else None
    if pct_change is None:
        trend: AuctionTrend = "unavailable"
    elif pct_change > _TREND_FLAT_THRESHOLD:
        trend = "rising"
    elif pct_change < -_TREND_FLAT_THRESHOLD:
        trend = "falling"
    else:
        trend = "flat"

    if last_pt.unmatched_direction > 0:
        bias: AuctionUnmatchedBias = "buy_imbalance"
    elif last_pt.unmatched_direction < 0:
        bias = "sell_imbalance"
    else:
        bias = "balanced"
    return trend, pct_change, bias


def _detect_limit_state(
    *,
    side: Literal["buy", "sell"],
    ref_price: float | None,
    prev_close: float | None,
    limit_pct: float,
    book: OrderBookMetrics,
    has_book: bool,
) -> tuple[bool, bool, bool]:
    is_limit_up = False
    is_limit_down = False
    is_one_word = False

    if ref_price is not None and prev_close is not None and limit_pct > 0.0:
        up_limit = prev_close * (1.0 + limit_pct - _LIMIT_TOLERANCE)
        down_limit = prev_close * (1.0 - limit_pct + _LIMIT_TOLERANCE)
        if ref_price >= up_limit:
            is_limit_up = True
        if ref_price <= down_limit:
            is_limit_down = True

    if has_book:
        if book.ask_depth_5_cny <= 0.0 and book.bid_depth_5_cny > 0.0:
            is_limit_up = True
            is_one_word = True
        elif book.bid_depth_5_cny <= 0.0 and book.ask_depth_5_cny > 0.0:
            is_limit_down = True
            is_one_word = True

    limit_up_blocked = is_limit_up and side == "buy"
    limit_down_blocked = is_limit_down and side == "sell"
    return limit_up_blocked, limit_down_blocked, is_one_word


def _evaluate_pre_open_micro_warnings(
    *,
    req: PreOpenEvaluationInput,
    resolved_open: float | None,
    resolved_prev: float | None,
    resolved_limit: float,
) -> tuple[bool, float | None, bool, bool, tuple[str, ...]]:
    """Evaluate 09:20 near up-limit, ETF unit_nav premium, and 1R stop gap."""
    extra_reasons: list[str] = []
    has_near_up_limit_warning = False
    if (
        req.side == "buy"
        and resolved_open is not None
        and resolved_prev is not None
        and resolved_limit > 0.0
    ):
        exact_up_limit = resolved_prev * (1.0 + resolved_limit)
        dist_to_up = (exact_up_limit - resolved_open) / exact_up_limit
        if dist_to_up <= _NEAR_UP_LIMIT_THRESHOLD:
            has_near_up_limit_warning = True
            extra_reasons.append(
                f"09:20 auction price is within {max(0.0, dist_to_up) * 100:.2f}%"
                " of up_limit (<= 0.50% chase/unfillable risk)"
            )

    etf_unit_nav = _positive_finite(req.etf_unit_nav)
    etf_nav_premium_rate: float | None = None
    has_etf_nav_premium_warning = False
    if resolved_open is not None and etf_unit_nav is not None:
        etf_nav_premium_rate = (resolved_open - etf_unit_nav) / etf_unit_nav
        if abs(etf_nav_premium_rate) > _ETF_NAV_PREMIUM_WARN_THRESHOLD:
            has_etf_nav_premium_warning = True
            extra_reasons.append(
                "ETF auction premium/discount vs unit_nav is "
                f"{etf_nav_premium_rate * 100:+.2f}% (|rate| > 1.50%)"
            )

    stop_loss_px = _positive_finite(req.stop_loss_price)
    has_gap_below_stop_loss_warning = False
    if (
        stop_loss_px is not None
        and resolved_open is not None
        and resolved_open < stop_loss_px
    ):
        has_gap_below_stop_loss_warning = True
        extra_reasons.append(
            f"Auction price {resolved_open:.2f} gapped below 1R stop {stop_loss_px:.2f}"
        )

    return (
        has_near_up_limit_warning,
        etf_nav_premium_rate,
        has_etf_nav_premium_warning,
        has_gap_below_stop_loss_warning,
        tuple(extra_reasons),
    )


def evaluate_pre_open_and_liquidity(
    req: PreOpenEvaluationInput,
) -> PreOpenLiquidityAssessment:
    """Evaluate 09:20-09:29 auction gap/volume and 5-level depth into 4 verdicts."""
    auction = req.auction
    depth_quote = req.depth_quote
    resolved_prev = (
        _positive_finite(req.prev_close)
        or (_positive_finite(auction.pre_close) if auction is not None else None)
        or (
            _positive_finite(depth_quote.pre_close) if depth_quote is not None else None
        )
    )
    resolved_open = (
        _positive_finite(auction.open_price) if auction is not None else None
    ) or (_positive_finite(depth_quote.last_price) if depth_quote is not None else None)
    resolved_atr = _positive_finite(req.atr_20)
    resolved_adv = _positive_finite(req.adv_20_shares)
    resolved_limit = (
        req.limit_pct
        if req.limit_pct is not None
        and math.isfinite(req.limit_pct)
        and req.limit_pct > 0.0
        else (0.05 if req.is_st else 0.10)
    )

    gap_pct = (
        ((resolved_open - resolved_prev) / resolved_prev)
        if resolved_open is not None and resolved_prev is not None
        else None
    )
    gap_atr = (
        ((resolved_open - resolved_prev) / resolved_atr)
        if resolved_open is not None
        and resolved_prev is not None
        and resolved_atr is not None
        else None
    )
    auction_vol = (
        _positive_finite(auction.open_volume_shares) if auction is not None else None
    )
    auction_vol_ratio = (
        (auction_vol / resolved_adv)
        if auction_vol is not None and resolved_adv is not None
        else None
    )

    trend, trend_pct, unmatched_bias = _analyze_auction_trajectory(auction)
    book = compute_order_book_metrics(
        depth_quote,
        side=req.side,
        planned_order_cny=req.planned_order_cny,
    )
    limit_up_blocked, limit_down_blocked, is_one_word = _detect_limit_state(
        side=req.side,
        ref_price=resolved_open,
        prev_close=resolved_prev,
        limit_pct=resolved_limit,
        book=book,
        has_book=depth_quote is not None,
    )

    reasons: list[str] = []
    if req.is_suspended:
        reasons.append("Instrument is suspended")
    if limit_up_blocked:
        reasons.append("Limit-up / one-word buy lock prevents execution")
    if limit_down_blocked:
        reasons.append("Limit-down / one-word sell lock prevents execution")
    if req.is_st:
        reasons.append("ST/*ST risk warning active")

    is_chase = gap_atr is not None and abs(gap_atr) > _CHASE_GAP_ATR_THRESHOLD
    if is_chase and gap_atr is not None:
        reasons.append(
            f"Gap_ATR is {gap_atr:+.2f} (|Gap_ATR| > 1.5 chase / overextension warning)"
        )

    (
        has_near_up_limit_warning,
        etf_nav_premium_rate,
        has_etf_nav_premium_warning,
        has_gap_below_stop_loss_warning,
        micro_reasons,
    ) = _evaluate_pre_open_micro_warnings(
        req=req,
        resolved_open=resolved_open,
        resolved_prev=resolved_prev,
        resolved_limit=resolved_limit,
    )
    reasons.extend(micro_reasons)
    reasons.extend(book.warning_reasons)

    has_micro_warning = (
        has_near_up_limit_warning
        or has_etf_nav_premium_warning
        or has_gap_below_stop_loss_warning
    )
    if req.is_suspended or limit_up_blocked or limit_down_blocked:
        verdict: PrecheckVerdict = "halted_or_limit_blocked"
    elif is_chase or has_micro_warning:
        verdict = "chase_warning"
    elif resolved_open is None:
        # Without any live price a green light would be a blind guess.
        reasons.append("Live quote unavailable; liquidity not assessed")
        verdict = "tight_liquidity"
    elif book.liquidity_warning:
        verdict = "tight_liquidity"
    else:
        verdict = "executable"

    return PreOpenLiquidityAssessment(
        verdict=verdict,
        gap_pct=gap_pct,
        gap_atr=gap_atr,
        auction_vol_ratio=auction_vol_ratio,
        auction_trend_0920_0925=trend,
        auction_price_change_0920_0925_pct=trend_pct,
        auction_unmatched_bias=unmatched_bias,
        spread_bps=book.spread_bps,
        obi_5=book.obi_5,
        bid_depth_5_cny=book.bid_depth_5_cny,
        ask_depth_5_cny=book.ask_depth_5_cny,
        same_side_depth_5_cny=book.same_side_depth_5_cny,
        order_to_depth_ratio=book.order_to_depth_ratio,
        is_suspended=req.is_suspended,
        is_st=req.is_st,
        is_limit_up_blocked=limit_up_blocked,
        is_limit_down_blocked=limit_down_blocked,
        is_one_word_limit=is_one_word,
        reasons=tuple(reasons),
        has_near_up_limit_warning=has_near_up_limit_warning,
        etf_nav_premium_rate=etf_nav_premium_rate,
        has_etf_nav_premium_warning=has_etf_nav_premium_warning,
        has_gap_below_stop_loss_warning=has_gap_below_stop_loss_warning,
    )
