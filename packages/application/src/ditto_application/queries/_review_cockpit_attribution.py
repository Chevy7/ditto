"""PIT multi-period Brinson, rebalancing Model & veto counterfactual helpers."""

from __future__ import annotations

import itertools
import math
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final, Literal, Protocol

import polars as pl
from ditto_analysis.review_cockpit.alpha_waterfall import VetoSignalInput
from ditto_analysis.review_cockpit.brinson import (
    BrinsonBucketInput,
    BrinsonPeriodInput,
    StyleAttributionPeriodInput,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market_lookup import (
    latest_series_value_on_or_before,
    load_adjusted_close_series,
    load_cne6_lite_market_panel,
    load_index_weights_history,
    load_industry_history_intervals,
    load_raw_close_series,
    resolve_industry_on,
)
from ditto_execution.signal_vetoes import SignalVetoRow
from ditto_features.risk_estimation.cne6_lite import (
    CNE6_STYLE_NAMES,
    CNE6LiteConfig,
    estimate_cne6_lite_model,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventType,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    PortfolioSnapshot,
)
from ditto_portfolio.ledger_capital import LedgerMovement
from ditto_strategy.specs.store import EodSignalPackage, EodSignalStorePort

from ditto_application.queries._lake_frames import shift_date_clamped

__all__ = [
    "BrinsonAssemblyContext",
    "BrinsonPeriodsResult",
    "ReviewStrategySpecLike",
    "VetoCounterfactualEvaluation",
    "VetoCounterfactualPolicy",
    "build_multi_period_brinson_inputs",
    "build_multi_period_style_attribution_inputs",
    "build_veto_counterfactual_inputs",
    "compute_rebalancing_model_return",
    "instrument_performance",
    "resolve_benchmark_index_code",
    "resolve_veto_policy",
]


class _UniverseLike(Protocol):
    @property
    def universe_id(self) -> str | None: ...
    @property
    def max_market_cap(self) -> float | None: ...


class _AllocationLike(Protocol):
    @property
    def rebalance_freq(self) -> str: ...
    @property
    def rebalance_interval_days(self) -> int | None: ...


class _ExecutionLike(Protocol):
    @property
    def base_slippage_bps(self) -> float: ...
    @property
    def commission_rate(self) -> float: ...
    @property
    def stamp_duty_rate(self) -> float: ...
    @property
    def transfer_fee_rate(self) -> float: ...


class ReviewStrategySpecLike(Protocol):
    """Narrow structural view of a StrategySpec for review attribution."""

    @property
    def universe(self) -> _UniverseLike: ...
    @property
    def allocation(self) -> _AllocationLike: ...
    @property
    def execution(self) -> _ExecutionLike: ...


_EPS: Final[float] = 1e-6
_DEFAULT_BENCHMARK_INDEX: Final[str] = "000300.SH"
_CSI500_INDEX: Final[str] = "000905.SH"
_CSI1000_INDEX: Final[str] = "000852.SH"
_SMALL_CAP_BOUND_CNY: Final[float] = 15_000_000_000.0
_MID_CAP_BOUND_CNY: Final[float] = 50_000_000_000.0
_DEFAULT_HORIZON_DAYS: Final[int] = 5
_REBALANCE_FREQ_DAYS: Final[dict[str, int]] = {
    "daily": 1,
    "weekly": 5,
    "monthly": 20,
}
_DEFAULT_SLIPPAGE_BPS: Final[float] = 2.0
_DEFAULT_COMMISSION_RATE: Final[float] = 0.0003
_DEFAULT_STAMP_DUTY_RATE: Final[float] = 0.0005
_DEFAULT_TRANSFER_FEE_RATE: Final[float] = 0.00001
_PRICE_LOOKBACK_DAYS: Final[int] = 15


@dataclass(frozen=True, slots=True)
class VetoCounterfactualPolicy:
    """Explicit horizon & Paper-parity cost policy for veto counterfactuals."""

    horizon_days: int
    slippage_bps: float
    commission_rate: float
    stamp_duty_rate: float
    transfer_fee_rate: float
    rule_text: str


@dataclass(frozen=True, slots=True)
class VetoCounterfactualEvaluation:
    """Evaluated veto inputs paired with honest coverage counts."""

    inputs: tuple[VetoSignalInput, ...]
    total_count: int
    evaluated_count: int
    coverage_ratio: float | None


@dataclass(frozen=True, slots=True)
class BrinsonAssemblyContext:
    """Bundled read-only inputs for multi-period PIT Brinson assembly."""

    account: AccountDefinition
    visible_events: tuple[AccountEvent, ...]
    movements: tuple[LedgerMovement, ...]
    rebuilder: AccountLedgerRebuilder
    lake_query: LakeQueryService
    reference_store: ReferenceReaderPort
    start_date: date
    end_date: date
    benchmark_index_code: str

    def movements_between(
        self, previous: date, current: date
    ) -> tuple[LedgerMovement, ...]:
        # ledger_movements is sorted by date. Each attribution period consumes
        # just its own (previous, current] entries, including same-day controls.
        def day(movement: LedgerMovement) -> str:
            return movement.on_date

        first = bisect_right(self.movements, previous.isoformat(), key=day)
        last = bisect_right(self.movements, current.isoformat(), lo=first, key=day)
        return self.movements[first:last]


@dataclass(frozen=True, slots=True)
class BrinsonPeriodsResult:
    """Assembled multi-period Carino inputs plus honest benchmark caliber."""

    periods: tuple[BrinsonPeriodInput, ...]
    benchmark_index_code: str
    benchmark_caliber: Literal["index_weights", "equal_weight_fallback"]
    benchmark_fallback_reason: str | None


def _benchmark_from_strategy(strategy_spec: ReviewStrategySpecLike) -> str:
    uid = (strategy_spec.universe.universe_id or "").strip().lower()
    uid_rules = (
        (("000852", "1000", "zz1000", "csi1000"), _CSI1000_INDEX),
        (("000905", "500", "zz500", "csi500"), _CSI500_INDEX),
        (("000300", "300", "hs300", "csi300"), _DEFAULT_BENCHMARK_INDEX),
    )
    for tokens, code in uid_rules:
        if any(tok in uid for tok in tokens):
            return code
    max_cap = strategy_spec.universe.max_market_cap
    if max_cap is not None and max_cap <= _SMALL_CAP_BOUND_CNY:
        return _CSI1000_INDEX
    if max_cap is not None and max_cap <= _MID_CAP_BOUND_CNY:
        return _CSI500_INDEX
    return _DEFAULT_BENCHMARK_INDEX


def resolve_benchmark_index_code(
    benchmark_index_code: str | None,
    strategy_spec: ReviewStrategySpecLike | None,
) -> str:
    """Resolve Brinson benchmark index from query param or strategy universe."""
    if benchmark_index_code is not None and benchmark_index_code.strip():
        return benchmark_index_code.strip().upper()
    if strategy_spec is None:
        return _DEFAULT_BENCHMARK_INDEX
    return _benchmark_from_strategy(strategy_spec)


def resolve_veto_policy(
    strategy_spec: ReviewStrategySpecLike | None,
) -> VetoCounterfactualPolicy:
    """Resolve veto counterfactual exit horizon and Paper-parity fee rates."""
    horizon = _DEFAULT_HORIZON_DAYS
    slip = _DEFAULT_SLIPPAGE_BPS
    comm = _DEFAULT_COMMISSION_RATE
    stamp = _DEFAULT_STAMP_DUTY_RATE
    transfer = _DEFAULT_TRANSFER_FEE_RATE

    if strategy_spec is not None:
        alloc = strategy_spec.allocation
        if (
            alloc.rebalance_interval_days is not None
            and alloc.rebalance_interval_days > 0
        ):
            horizon = alloc.rebalance_interval_days
        else:
            horizon = _REBALANCE_FREQ_DAYS.get(
                alloc.rebalance_freq, _DEFAULT_HORIZON_DAYS
            )
        exe = strategy_spec.execution
        slip = exe.base_slippage_bps
        comm = exe.commission_rate
        stamp = exe.stamp_duty_rate
        transfer = exe.transfer_fee_rate

    rule_text = (
        f"T+{horizon} trading_days close (clamped to end_date); "
        f"paper_parity_costs(slippage_bps={slip:g}, commission={comm:g}, "
        f"stamp_duty={stamp:g}, transfer_fee={transfer:g}, etf_tax_exempt=true)"
    )
    return VetoCounterfactualPolicy(
        horizon_days=horizon,
        slippage_bps=slip,
        commission_rate=comm,
        stamp_duty_rate=stamp,
        transfer_fee_rate=transfer,
        rule_text=rule_text,
    )


def _build_model_segments(
    *,
    prior_pkg: EodSignalPackage | None,
    in_period_pkgs: tuple[EodSignalPackage, ...],
    prior_day: date,
    end_date: date,
) -> list[tuple[date, date, EodSignalPackage]]:
    milestones: list[tuple[date, EodSignalPackage]] = []
    if prior_pkg is not None:
        milestones.append((prior_day, prior_pkg))
    for pkg in in_period_pkgs:
        if pkg.signal_date >= end_date:
            continue
        if milestones and milestones[-1][0] == pkg.signal_date:
            milestones[-1] = (pkg.signal_date, pkg)
        else:
            milestones.append((pkg.signal_date, pkg))
    if not milestones:
        return []

    segments: list[tuple[date, date, EodSignalPackage]] = []
    for idx, (seg_start, pkg) in enumerate(milestones):
        seg_end = milestones[idx + 1][0] if idx + 1 < len(milestones) else end_date
        if seg_start < seg_end:
            segments.append((seg_start, seg_end, pkg))
    return segments


def _evaluate_model_segment(
    *,
    seg_start: date,
    seg_end: date,
    pkg: EodSignalPackage,
    adj_closes: Mapping[int, Sequence[tuple[date, float]]],
) -> float | None:
    positive_items = [item for item in pkg.items if item.target_weight > _EPS]
    if not positive_items:
        # Explicit 100%-cash / defensive-regime signal package earns 0.0%.
        return 0.0

    weighted_ret = 0.0
    priced_weight = 0.0
    for item in positive_items:
        series = adj_closes.get(item.instrument_id, ())
        p0 = latest_series_value_on_or_before(series, seg_start)
        p1 = latest_series_value_on_or_before(series, seg_end)
        if p0 is not None and p1 is not None and p0 > _EPS and p1 > _EPS:
            # Cash weight (1 - sum(w)) earns 0.0 automatically without re-scaling.
            weighted_ret += item.target_weight * ((p1 - p0) / p0)
            priced_weight += item.target_weight
    if priced_weight <= _EPS:
        return None
    return weighted_ret


def compute_rebalancing_model_return(
    *,
    signal_store: EodSignalStorePort,
    lake_query: LakeQueryService,
    strategy_id: str,
    start_date: date,
    end_date: date,
) -> tuple[float | None, str]:
    """Chain Model signal packages across ``[start_date, end_date]`` including cash."""
    prior_day = start_date - timedelta(days=1)
    prior_pkg = signal_store.latest_for_strategy(strategy_id, on_or_before=prior_day)
    in_period = signal_store.list_for_strategy_range(
        strategy_id, start_date=start_date, end_date=end_date
    )
    segments = _build_model_segments(
        prior_pkg=prior_pkg,
        in_period_pkgs=in_period,
        prior_day=prior_day,
        end_date=end_date,
    )
    if not segments:
        return None, "unavailable"

    all_iids = sorted(
        {
            item.instrument_id
            for _s, _e, pkg in segments
            for item in pkg.items
            if item.target_weight > _EPS
        }
    )
    adj_closes = (
        load_adjusted_close_series(
            lake_query,
            instrument_ids=all_iids,
            start_date=shift_date_clamped(segments[0][0], -_PRICE_LOOKBACK_DAYS),
            clock=QueryClock.post_close(end_date),
        )
        if all_iids
        else {}
    )

    nav = 1.0
    for seg_start, seg_end, pkg in segments:
        seg_ret = _evaluate_model_segment(
            seg_start=seg_start,
            seg_end=seg_end,
            pkg=pkg,
            adj_closes=adj_closes,
        )
        if seg_ret is None or not math.isfinite(seg_ret):
            return None, "unavailable"
        nav *= max(0.0, 1.0 + seg_ret)

    pkg_count = len({pkg.package_id for _s, _e, pkg in segments})
    basis = (
        f"rebalanced_signal_packages(packages={pkg_count}, "
        f"segments={len(segments)}, cash_included=true)"
    )
    return nav - 1.0, basis


def _resolve_veto_exit_price(
    *,
    veto: SignalVetoRow,
    exit_date: date,
    adj_series: Sequence[tuple[date, float]],
    raw_series: Sequence[tuple[date, Decimal]],
) -> float | None:
    adj_entry = latest_series_value_on_or_before(adj_series, veto.signal_date)
    adj_exit = latest_series_value_on_or_before(adj_series, exit_date)
    has_post_bar = any(veto.signal_date < d <= exit_date for d, _px in adj_series)
    if (
        has_post_bar
        and adj_entry is not None
        and adj_exit is not None
        and adj_entry > _EPS
        and adj_exit > _EPS
    ):
        return veto.reference_price * (adj_exit / adj_entry)

    post_raw = [px for d, px in raw_series if veto.signal_date < d <= exit_date]
    if post_raw:
        val = float(post_raw[-1])
        return val if val > _EPS else None
    return None


def build_veto_counterfactual_inputs(
    *,
    veto_rows: Sequence[SignalVetoRow],
    reference_store: ReferenceReaderPort,
    lake_query: LakeQueryService,
    end_date: date,
    inst_meta: Mapping[int, InstrumentMasterRow],
    policy: VetoCounterfactualPolicy,
) -> VetoCounterfactualEvaluation:
    """Evaluate veto counterfactuals at T+horizon close with Paper-parity costs."""
    total = len(veto_rows)
    if total == 0:
        return VetoCounterfactualEvaluation(
            inputs=(), total_count=0, evaluated_count=0, coverage_ratio=None
        )

    min_sig_date = min(v.signal_date for v in veto_rows)
    cal_days = reference_store.list_trading_days(min_sig_date, end_date)
    veto_iids = sorted({v.instrument_id for v in veto_rows})
    lookback_start = shift_date_clamped(min_sig_date, -_PRICE_LOOKBACK_DAYS)
    end_clock = QueryClock.post_close(end_date)
    adj_closes = load_adjusted_close_series(
        lake_query,
        instrument_ids=veto_iids,
        start_date=lookback_start,
        clock=end_clock,
    )
    raw_closes = load_raw_close_series(
        lake_query,
        instrument_ids=veto_iids,
        start_date=lookback_start,
        clock=end_clock,
    )

    evaluated: list[VetoSignalInput] = []
    for v in veto_rows:
        if v.reference_price <= _EPS:
            continue
        after_days = [d for d in cal_days if v.signal_date < d <= end_date]
        if not after_days:
            continue
        exit_idx = min(policy.horizon_days, len(after_days)) - 1
        exit_date = after_days[exit_idx]
        exit_px = _resolve_veto_exit_price(
            veto=v,
            exit_date=exit_date,
            adj_series=adj_closes.get(v.instrument_id, ()),
            raw_series=raw_closes.get(v.instrument_id, ()),
        )
        if exit_px is None or exit_px <= _EPS:
            continue
        meta = inst_meta.get(v.instrument_id)
        is_etf = meta is not None and meta.asset_class == "etf"
        evaluated.append(
            VetoSignalInput(
                veto_id=v.veto_id,
                signal_id=v.signal_id,
                instrument_id=v.instrument_id,
                direction=v.direction,
                signal_weight=v.signal_weight,
                reference_price=v.reference_price,
                period_end_price=exit_px,
                cash_return=0.0,
                slippage_bps=policy.slippage_bps,
                commission_rate=policy.commission_rate,
                stamp_duty_rate=0.0 if is_etf else policy.stamp_duty_rate,
                transfer_fee_rate=0.0 if is_etf else policy.transfer_fee_rate,
            )
        )
    cov = round(len(evaluated) / float(total), 4)
    return VetoCounterfactualEvaluation(
        inputs=tuple(evaluated),
        total_count=total,
        evaluated_count=len(evaluated),
        coverage_ratio=cov,
    )


def _index_baskets_by_visibility(
    *,
    iw_history: Mapping[date, dict[int, float]],
    reference_store: ReferenceReaderPort,
) -> list[tuple[date, date, dict[int, float]]]:
    entries: list[tuple[date, date, dict[int, float]]] = []
    for obs_date, basket in sorted(iw_history.items()):
        try:
            next_open = reference_store.next_trading_day(obs_date)
        except LookupError:
            continue
        entries.append((next_open, obs_date, basket))
    entries.sort(key=lambda row: (row[0], row[1]))
    return entries


def _visible_basket_for_day(
    entries: Sequence[tuple[date, date, dict[int, float]]],
    trade_day: date,
) -> dict[int, float] | None:
    chosen: dict[int, float] | None = None
    for next_open, _obs_date, basket in entries:
        if next_open <= trade_day:
            chosen = basket
        else:
            break
    return chosen


def _build_subperiod_pairs(
    *,
    trading_days: Sequence[date],
    adj_closes: Mapping[int, Sequence[tuple[date, float]]],
    start_date: date,
    end_date: date,
) -> list[tuple[date, date]]:
    prior_day = start_date - timedelta(days=1)
    has_prior_prices = any(
        latest_series_value_on_or_before(series, prior_day) is not None
        for series in adj_closes.values()
    )
    if not trading_days:
        return [(prior_day, end_date)] if has_prior_prices else []
    pairs: list[tuple[date, date]] = []
    if has_prior_prices:
        pairs.append((prior_day, trading_days[0]))
    for prev_d, curr_d in itertools.pairwise(trading_days):
        pairs.append((prev_d, curr_d))
    return pairs


def _day_external_inflow(day_events: Sequence[LedgerMovement]) -> float:
    return sum(
        float(m.capital.signed_value) for m in day_events if m.capital is not None
    )


def _instrument_flows(
    day_events: Sequence[LedgerMovement],
) -> tuple[dict[int, float], dict[int, float], dict[int, float]]:
    buy_cost: dict[int, float] = {}
    sell_proc: dict[int, float] = {}
    div_cash: dict[int, float] = {}
    for movement in day_events:
        ev = movement.event
        if ev.instrument_id is None:
            continue
        iid = int(ev.instrument_id)
        eff = ev.replacement_event_type or ev.event_type
        if eff in {
            AccountEventType.BUY,
            AccountEventType.OPENING_POSITION,
            AccountEventType.TRANSFER_IN,
        }:
            value = float(
                -ev.net_cash
                if eff is AccountEventType.BUY
                else ev.security_transfer_value
            )
            target = buy_cost
        elif eff in (AccountEventType.SELL, AccountEventType.TRANSFER_OUT):
            value = float(
                ev.net_cash
                if eff is AccountEventType.SELL
                else ev.security_transfer_value
            )
            target = sell_proc
        elif eff is AccountEventType.DIVIDEND:
            value = float(ev.net_cash)
            target = div_cash
        else:
            continue
        target[iid] = target.get(iid, 0.0) + (-value if movement.is_removed else value)
    return buy_cost, sell_proc, div_cash


@dataclass(frozen=True, slots=True)
class InstrumentPerformance:
    instrument_id: int
    capital: float
    pnl: float


def instrument_performance(
    open_snap: PortfolioSnapshot,
    end_snap: PortfolioSnapshot,
    events: Sequence[LedgerMovement],
) -> tuple[InstrumentPerformance, ...]:
    """Apply market values and signed flows consistently across attribution views."""
    opening = {int(p.instrument_id): float(p.market_value) for p in open_snap.positions}
    ending = {int(p.instrument_id): float(p.market_value) for p in end_snap.positions}
    cost, proceeds, dividends = _instrument_flows(events)
    instruments = sorted(
        opening.keys()
        | ending.keys()
        | cost.keys()
        | proceeds.keys()
        | dividends.keys()
    )
    result: list[InstrumentPerformance] = []
    for iid in instruments:
        invested = opening.get(iid, 0.0) + cost.get(iid, 0.0)
        end_value = ending.get(iid, 0.0)
        result.append(
            InstrumentPerformance(
                instrument_id=iid,
                capital=(opening.get(iid, 0.0) + max(0.0, cost.get(iid, 0.0)))
                or end_value,
                pnl=end_value
                + proceeds.get(iid, 0.0)
                + dividends.get(iid, 0.0)
                - invested,
            )
        )
    return tuple(result)


def _build_day_portfolio_buckets(
    *,
    open_snap: PortfolioSnapshot,
    end_snap: PortfolioSnapshot,
    day_events: Sequence[LedgerMovement],
    ind_intervals: Mapping[int, Sequence[tuple[date, date | None, str]]],
    curr_d: date,
) -> tuple[BrinsonBucketInput, ...] | None:
    nav_basis = float(open_snap.total_value) + max(
        _day_external_inflow(day_events), 0.0
    )
    if nav_basis <= _EPS:
        return None
    ind_cap: dict[str, float] = {}
    ind_pnl: dict[str, float] = {}
    unallocated = 0.0
    for item in instrument_performance(open_snap, end_snap, day_events):
        if item.capital <= _EPS:
            # Post-sale price corrections or dividends have no security return base.
            unallocated += item.pnl
            continue
        ind = resolve_industry_on(ind_intervals, item.instrument_id, curr_d)
        ind_cap[ind] = ind_cap.get(ind, 0.0) + item.capital
        ind_pnl[ind] = ind_pnl.get(ind, 0.0) + item.pnl

    sum_ind_cap = sum(ind_cap.values())
    if sum_ind_cap <= nav_basis + _EPS:
        buckets = [
            BrinsonBucketInput(
                bucket=ind,
                weight=cap_w / nav_basis,
                period_return=ind_pnl[ind] / cap_w,
            )
            for ind, cap_w in sorted(ind_cap.items())
            if cap_w > _EPS
        ]
    else:
        # Full/partial same-day rebalance recycles proceeds: keep exact daily
        # portfolio return (sum(w * r) == total_pnl / nav_basis) without halving!
        min_cash = max(
            0.0, min(float(open_snap.cash.total), float(end_snap.cash.total))
        )
        invested_frac = max(0.0, min(1.0, 1.0 - min_cash / nav_basis))
        if invested_frac <= _EPS:
            invested_frac = 1.0
        buckets = []
        for ind, cap_w in sorted(ind_cap.items()):
            if cap_w <= _EPS:
                continue
            w_ind = invested_frac * (cap_w / sum_ind_cap)
            denom = w_ind * nav_basis
            buckets.append(
                BrinsonBucketInput(
                    bucket=ind,
                    weight=w_ind,
                    period_return=(ind_pnl[ind] / denom) if denom > _EPS else 0.0,
                )
            )
    cash_w = max(0.0, 1.0 - sum(b.weight for b in buckets))
    if cash_w > _EPS:
        label = "现金及未分配损益" if abs(unallocated) > _EPS else "Cash"
        buckets.append(
            BrinsonBucketInput(label, cash_w, unallocated / (nav_basis * cash_w))
        )
    elif abs(unallocated) > _EPS:
        # No residual weight. Preserve NAV without attributing the adjustment
        # to a currently held security or inventing a zero-capital return.
        total_return = (sum(ind_pnl.values()) + unallocated) / nav_basis
        return (
            BrinsonBucketInput(
                "组合总收益含未分配损益 · 当日行业拆分不可用", 1.0, total_return
            ),
        )
    return tuple(buckets)


def _benchmark_change(
    series: Sequence[tuple[date, float]], prev_d: date, curr_d: date
) -> tuple[float, bool] | None:
    """Keep PIT marks, but distinguish one carried quote from two equal prints."""
    end = bisect_right(series, curr_d, key=lambda point: point[0])
    if not end:
        return None
    day, close = series[end - 1]
    if not math.isfinite(close) or close <= _EPS:
        return None
    if day <= prev_d:
        return 0.0, False
    previous = latest_series_value_on_or_before(series, prev_d)
    if previous is None or not math.isfinite(previous) or previous <= _EPS:
        return None
    return (close - previous) / previous, True


def _build_day_index_benchmark_buckets(
    *,
    basket: Mapping[int, float] | None,
    adj_closes: Mapping[int, Sequence[tuple[date, float]]],
    ind_intervals: Mapping[int, Sequence[tuple[date, date | None, str]]],
    prev_d: date,
    curr_d: date,
) -> tuple[tuple[BrinsonBucketInput, ...] | None, str | None, bool]:
    if not basket:
        return None, "no_pit_visible_index_weights", False
    observed = False
    ind_w: dict[str, float] = {}
    ind_wr: dict[str, float] = {}
    for iid, w in basket.items():
        if w <= _EPS:
            continue
        change = _benchmark_change(adj_closes.get(iid, ()), prev_d, curr_d)
        if change is None:
            continue
        ret, fresh = change
        observed |= fresh
        ind = resolve_industry_on(ind_intervals, iid, curr_d)
        ind_w[ind] = ind_w.get(ind, 0.0) + w
        ind_wr[ind] = ind_wr.get(ind, 0.0) + w * ret

    covered_w = sum(ind_w.values())
    if covered_w <= _EPS:
        return None, "index_constituent_prices_missing", False
    buckets = tuple(
        BrinsonBucketInput(
            bucket=ind,
            weight=w / covered_w,
            period_return=ind_wr[ind] / w,
        )
        for ind, w in sorted(ind_w.items())
        if w > _EPS
    )
    return buckets, None, observed


def _build_day_equal_weight_fallback_buckets(
    *,
    adj_closes: Mapping[int, Sequence[tuple[date, float]]],
    ind_intervals: Mapping[int, Sequence[tuple[date, date | None, str]]],
    prev_d: date,
    curr_d: date,
) -> tuple[tuple[BrinsonBucketInput, ...], bool]:
    observed = False
    univ_rets: dict[str, list[float]] = {}
    for iid, series in adj_closes.items():
        change = _benchmark_change(series, prev_d, curr_d)
        if change is not None:
            ret, fresh = change
            observed |= fresh
            ind = resolve_industry_on(ind_intervals, iid, curr_d)
            univ_rets.setdefault(ind, []).append(ret)
    bench_ret = {ind: sum(vals) / len(vals) for ind, vals in univ_rets.items() if vals}
    # The benchmark depends only on observable market prices. Portfolio-only
    # cash, corrections and industries without quotes cannot provide its returns.
    bench_inds = sorted(bench_ret)
    if not bench_inds:
        return (), False
    bw = 1.0 / len(bench_inds)
    return tuple(
        BrinsonBucketInput(
            bucket=ind,
            weight=bw,
            period_return=bench_ret[ind],
        )
        for ind in bench_inds
    ), observed


def _prices_on_day(
    raw_closes: Mapping[int, Sequence[tuple[date, Decimal]]],
    iids: Sequence[int],
    on_date: date,
) -> dict[InstrumentId, Decimal]:
    out: dict[InstrumentId, Decimal] = {}
    for iid in iids:
        px = latest_series_value_on_or_before(raw_closes.get(iid, ()), on_date)
        if px is not None:
            out[InstrumentId(iid)] = px
    return out


def build_multi_period_brinson_inputs(
    ctx: BrinsonAssemblyContext,
) -> BrinsonPeriodsResult:
    """Assemble PIT multi-period Carino Brinson inputs using real index weights."""
    end_clock = QueryClock.post_close(ctx.end_date)
    ind_intervals = load_industry_history_intervals(ctx.lake_query, clock=end_clock)
    iw_history = load_index_weights_history(
        ctx.lake_query,
        index_code=ctx.benchmark_index_code,
        clock=end_clock,
    )
    visible_baskets = _index_baskets_by_visibility(
        iw_history=iw_history, reference_store=ctx.reference_store
    )
    lookback_start = shift_date_clamped(ctx.start_date, -_PRICE_LOOKBACK_DAYS)
    adj_closes = load_adjusted_close_series(
        ctx.lake_query,
        instrument_ids=None,
        start_date=lookback_start,
        clock=end_clock,
    )
    acct_iids = sorted(
        {
            int(e.instrument_id)
            for e in ctx.visible_events
            if e.instrument_id is not None
        }
    )
    raw_closes = (
        load_raw_close_series(
            ctx.lake_query,
            instrument_ids=acct_iids,
            start_date=lookback_start,
            clock=end_clock,
        )
        if acct_iids
        else {}
    )
    trading_days = ctx.reference_store.list_trading_days(ctx.start_date, ctx.end_date)
    pairs = _build_subperiod_pairs(
        trading_days=trading_days,
        adj_closes=adj_closes,
        start_date=ctx.start_date,
        end_date=ctx.end_date,
    )

    periods: list[BrinsonPeriodInput] = []
    fallback_reasons: list[str] = []
    cash_proxy_days = 0
    carried_days = 0
    for prev_d, curr_d in pairs:
        open_snap = ctx.rebuilder.rebuild(
            account=ctx.account,
            events=ctx.visible_events,
            as_of=prev_d.isoformat(),
            valuation_prices=_prices_on_day(raw_closes, acct_iids, prev_d),
        )
        end_snap = ctx.rebuilder.rebuild(
            account=ctx.account,
            events=ctx.visible_events,
            as_of=curr_d.isoformat(),
            valuation_prices=_prices_on_day(raw_closes, acct_iids, curr_d),
        )
        day_events = ctx.movements_between(prev_d, curr_d)
        p_buckets = _build_day_portfolio_buckets(
            open_snap=open_snap,
            end_snap=end_snap,
            day_events=day_events,
            ind_intervals=ind_intervals,
            curr_d=curr_d,
        )
        if p_buckets is None:
            continue
        basket = _visible_basket_for_day(visible_baskets, curr_d)
        b_buckets, fb_reason, observed = _build_day_index_benchmark_buckets(
            basket=basket,
            adj_closes=adj_closes,
            ind_intervals=ind_intervals,
            prev_d=prev_d,
            curr_d=curr_d,
        )
        if b_buckets is None:
            fallback_reasons.append(fb_reason or "index_weights_missing")
            b_buckets, observed = _build_day_equal_weight_fallback_buckets(
                adj_closes=adj_closes,
                ind_intervals=ind_intervals,
                prev_d=prev_d,
                curr_d=curr_d,
            )
        if not b_buckets:
            cash_proxy_days += 1
            b_buckets = (BrinsonBucketInput("Cash", 1.0, 0.0),)
        elif not observed:
            carried_days += 1
        periods.append(
            BrinsonPeriodInput(
                period_label=curr_d.isoformat(),
                portfolio=p_buckets,
                benchmark=b_buckets,
            )
        )

    if not periods:
        return BrinsonPeriodsResult(
            periods=(),
            benchmark_index_code=ctx.benchmark_index_code,
            benchmark_caliber="equal_weight_fallback",
            benchmark_fallback_reason="no_active_portfolio_periods",
        )
    total = len(periods)
    fallback_count = len(fallback_reasons)
    reason_text: str | None = None
    if cash_proxy_days or carried_days:
        # The first three categories partition the window. Carried prices are
        # a subset of the index/equal-weight periods, never extra periods.
        counts = (
            ("cash_proxy_missing_prices", cash_proxy_days),
            ("equal_weight_fallback", fallback_count - cash_proxy_days),
            ("index_weights", total - fallback_count),
            ("previous_prices_only", carried_days),
        )
        reason_text = "+".join(
            f"{code}({count}/{total} periods)" for code, count in counts if count
        )
    elif fallback_reasons:
        reason_text = f"{fallback_reasons[0]}({fallback_count}/{total} periods)"
    return BrinsonPeriodsResult(
        periods=tuple(periods),
        benchmark_index_code=ctx.benchmark_index_code,
        benchmark_caliber="equal_weight_fallback"
        if fallback_reasons
        else "index_weights",
        benchmark_fallback_reason=reason_text,
    )


def _portfolio_day_weights_and_return(
    *,
    open_snap: PortfolioSnapshot,
    end_snap: PortfolioSnapshot,
    day_events: Sequence[LedgerMovement],
) -> tuple[dict[int, float], float] | None:
    nav_basis = float(open_snap.total_value) + max(
        _day_external_inflow(day_events), 0.0
    )
    if nav_basis <= _EPS:
        return None
    open_pos = {
        int(p.instrument_id): float(p.market_value) for p in open_snap.positions
    }
    end_pos = {int(p.instrument_id): float(p.market_value) for p in end_snap.positions}
    total_pnl = sum(
        item.pnl for item in instrument_performance(open_snap, end_snap, day_events)
    )

    # Always evaluate daily portfolio return against nav_basis (never divide
    # by 2x nav_basis on full-rebalance days!). Use beginning-of-day exposure
    # weights (falling back to end-of-day on inception day) so cash drag stays
    # cleanly separated rather than inflating equity weight denominators.
    port_ret = total_pnl / nav_basis
    open_total = sum(v for v in open_pos.values() if v > _EPS)
    if open_total > _EPS:
        weights = {iid: mv / nav_basis for iid, mv in open_pos.items() if mv > _EPS}
    else:
        end_total = sum(v for v in end_pos.values() if v > _EPS)
        denom = max(nav_basis, end_total)
        weights = (
            {iid: mv / denom for iid, mv in end_pos.items() if mv > _EPS}
            if denom > _EPS
            else {}
        )
    return weights, port_ret


def _benchmark_day_weights_and_return(
    *,
    basket: Mapping[int, float] | None,
    adj_closes: Mapping[int, Sequence[tuple[date, float]]],
    prev_d: date,
    curr_d: date,
) -> tuple[dict[int, float], float]:
    if basket:
        priced: dict[int, tuple[float, float]] = {}
        for iid, w in basket.items():
            if w <= _EPS:
                continue
            series = adj_closes.get(iid, ())
            p0 = latest_series_value_on_or_before(series, prev_d)
            p1 = latest_series_value_on_or_before(series, curr_d)
            if p0 is not None and p1 is not None and p0 > _EPS and p1 > _EPS:
                priced[iid] = (w, (p1 - p0) / p0)
        covered_w = sum(w for w, _ in priced.values())
        if covered_w > _EPS:
            norm_w = {iid: w / covered_w for iid, (w, _) in priced.items()}
            ret = sum((w / covered_w) * r for w, r in priced.values())
            return norm_w, ret

    # Equal-weight universe fallback matching Brinson fallback
    univ_rets: dict[int, float] = {}
    for iid, series in adj_closes.items():
        p0 = latest_series_value_on_or_before(series, prev_d)
        p1 = latest_series_value_on_or_before(series, curr_d)
        if p0 is not None and p1 is not None and p0 > _EPS and p1 > _EPS:
            univ_rets[iid] = (p1 - p0) / p0
    if not univ_rets:
        return {}, 0.0
    bw = 1.0 / float(len(univ_rets))
    return dict.fromkeys(univ_rets, bw), sum(univ_rets.values()) * bw


_MIN_STYLE_UNIVERSE: Final[int] = 2


def _index_cne6_factor_returns(
    factor_returns: Sequence[Mapping[str, object]],
) -> dict[date, dict[str, float]]:
    out: dict[date, dict[str, float]] = {}
    for row in factor_returns:
        td = row["trade_date"]
        if isinstance(td, date):
            out[td] = {
                k: float(v)
                for k, v in row.items()
                if k != "trade_date" and isinstance(v, int | float) and math.isfinite(v)
            }
    return out


def _index_cne6_exposures(
    exposure_rows: Sequence[Mapping[str, object]],
) -> dict[int, list[tuple[date, str, dict[str, float]]]]:
    exp_by_iid: dict[int, list[tuple[date, str, dict[str, float]]]] = {}
    for row in exposure_rows:
        td = row["trade_date"]
        if not isinstance(td, date):
            continue
        raw_iid = row["instrument_id"]
        if not isinstance(raw_iid, int):
            continue
        ind_label = str(row.get("industry") or "Unclassified")
        s_vals = {
            s_name: (
                float(raw_v)
                if isinstance(raw_v := row.get(f"cne6_{s_name}"), int | float)
                and math.isfinite(float(raw_v))
                else 0.0
            )
            for s_name in CNE6_STYLE_NAMES
        }
        exp_by_iid.setdefault(raw_iid, []).append((td, ind_label, s_vals))
    return exp_by_iid


def _lookup_lagged_exposure(
    exp_series: Sequence[tuple[date, str, dict[str, float]]],
    prev_d: date,
) -> tuple[str, dict[str, float]] | None:
    chosen: tuple[str, dict[str, float]] | None = None
    for exp_d, ind_label, s_map in exp_series:
        if exp_d <= prev_d:
            chosen = (ind_label, s_map)
        else:
            break
    return chosen


def _compute_active_style_contributions(
    *,
    w_p: Mapping[int, float],
    w_b: Mapping[int, float],
    prev_d: date,
    f_row: Mapping[str, float],
    exp_by_iid: Mapping[int, Sequence[tuple[date, str, dict[str, float]]]],
) -> tuple[float, dict[str, float], dict[str, float]]:
    active_ind: dict[str, float] = {}
    active_styles: dict[str, float] = dict.fromkeys(CNE6_STYLE_NAMES, 0.0)
    for iid in set(w_p) | set(w_b):
        dw = w_p.get(iid, 0.0) - w_b.get(iid, 0.0)
        if abs(dw) <= _EPS:
            continue
        exp_series = exp_by_iid.get(iid)
        chosen = _lookup_lagged_exposure(exp_series, prev_d) if exp_series else None
        if chosen is None:
            continue
        ind_label, s_map = chosen
        active_ind[ind_label] = active_ind.get(ind_label, 0.0) + dw
        for s_name in CNE6_STYLE_NAMES:
            active_styles[s_name] += dw * s_map.get(s_name, 0.0)

    ind_contrib = sum(
        dw_ind * f_row.get(f"ind:{ind_name}", 0.0)
        for ind_name, dw_ind in active_ind.items()
    )
    style_contribs = {
        s_name: active_styles[s_name] * f_row.get(f"style:{s_name}", 0.0)
        for s_name in CNE6_STYLE_NAMES
    }
    return ind_contrib, style_contribs, active_styles


def build_multi_period_style_attribution_inputs(
    ctx: BrinsonAssemblyContext,
) -> tuple[StyleAttributionPeriodInput, ...]:
    """Assemble PIT daily CNE6-Lite industry + 6-style active attribution inputs."""
    end_clock = QueryClock.post_close(ctx.end_date)
    panel_start = shift_date_clamped(ctx.start_date, -380)
    panel, bench_df = load_cne6_lite_market_panel(
        ctx.lake_query,
        start_date=panel_start,
        clock=end_clock,
        benchmark_code=ctx.benchmark_index_code,
    )
    if (
        panel.is_empty()
        or panel.select("instrument_id").n_unique() < _MIN_STYLE_UNIVERSE
    ):
        return ()

    # Filter ST and suspended observations out of the CNE6-Lite WLS cross-section.
    mask_expr = pl.lit(True)
    if "is_st" in panel.columns:
        mask_expr = mask_expr & (~pl.col("is_st").fill_null(False))
    if "is_suspended" in panel.columns:
        mask_expr = mask_expr & (~pl.col("is_suspended").fill_null(False))
    panel = panel.with_columns(mask_expr.alias("__cne6_tradable__"))

    model = estimate_cne6_lite_model(
        panel,
        benchmark_returns=bench_df if not bench_df.is_empty() else None,
        config=CNE6LiteConfig(
            min_beta_obs=5,
            min_momentum_obs=5,
            min_cross_section=_MIN_STYLE_UNIVERSE,
            min_covariance_obs=_MIN_STYLE_UNIVERSE,
        ),
        mask_col="__cne6_tradable__",
        as_of_date=ctx.end_date,
    )
    if model.factor_returns.is_empty():
        return ()

    factor_ret_by_day = _index_cne6_factor_returns(model.factor_returns.to_dicts())
    exp_by_iid = _index_cne6_exposures(
        model.exposures.sort(["instrument_id", "trade_date"]).to_dicts()
    )

    iw_history = load_index_weights_history(
        ctx.lake_query,
        index_code=ctx.benchmark_index_code,
        clock=end_clock,
    )
    visible_baskets = _index_baskets_by_visibility(
        iw_history=iw_history, reference_store=ctx.reference_store
    )
    lookback_start = shift_date_clamped(ctx.start_date, -_PRICE_LOOKBACK_DAYS)
    adj_closes = load_adjusted_close_series(
        ctx.lake_query,
        instrument_ids=None,
        start_date=lookback_start,
        clock=end_clock,
    )
    acct_iids = sorted(
        {
            int(e.instrument_id)
            for e in ctx.visible_events
            if e.instrument_id is not None
        }
    )
    raw_closes = (
        load_raw_close_series(
            ctx.lake_query,
            instrument_ids=acct_iids,
            start_date=lookback_start,
            clock=end_clock,
        )
        if acct_iids
        else {}
    )
    pairs = _build_subperiod_pairs(
        trading_days=ctx.reference_store.list_trading_days(
            ctx.start_date, ctx.end_date
        ),
        adj_closes=adj_closes,
        start_date=ctx.start_date,
        end_date=ctx.end_date,
    )

    out_periods: list[StyleAttributionPeriodInput] = []
    for prev_d, curr_d in pairs:
        f_row = factor_ret_by_day.get(curr_d)
        if f_row is None:
            continue
        open_snap = ctx.rebuilder.rebuild(
            account=ctx.account,
            events=ctx.visible_events,
            as_of=prev_d.isoformat(),
            valuation_prices=_prices_on_day(raw_closes, acct_iids, prev_d),
        )
        end_snap = ctx.rebuilder.rebuild(
            account=ctx.account,
            events=ctx.visible_events,
            as_of=curr_d.isoformat(),
            valuation_prices=_prices_on_day(raw_closes, acct_iids, curr_d),
        )
        day_events = ctx.movements_between(prev_d, curr_d)
        port_res = _portfolio_day_weights_and_return(
            open_snap=open_snap,
            end_snap=end_snap,
            day_events=day_events,
        )
        if port_res is None or port_res[1] <= -1.0:
            continue
        w_p, r_p = port_res
        w_b, r_b = _benchmark_day_weights_and_return(
            basket=_visible_basket_for_day(visible_baskets, curr_d),
            adj_closes=adj_closes,
            prev_d=prev_d,
            curr_d=curr_d,
        )
        if r_b <= -1.0:
            continue

        ind_contrib, style_contribs, active_styles = (
            _compute_active_style_contributions(
                w_p=w_p,
                w_b=w_b,
                prev_d=prev_d,
                f_row=f_row,
                exp_by_iid=exp_by_iid,
            )
        )
        out_periods.append(
            StyleAttributionPeriodInput(
                period_label=curr_d.isoformat(),
                portfolio_return=r_p,
                benchmark_return=r_b,
                industry_contribution=ind_contrib,
                style_contributions=style_contribs,
                style_active_exposures=active_styles,
            )
        )
    return tuple(out_periods)
