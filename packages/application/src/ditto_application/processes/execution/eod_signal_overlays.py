"""
Pure strategy overlays, weight solvers, and cross-strategy netting helpers.

Shared by ``EodSignalGenerator``, ``StrategyService``, ``StrategyPortfolioService``,
``BacktestRobustnessService``, and ``track2_runner`` with zero store mutations.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from typing import Final, Literal, cast

import numpy as np
import polars as pl
from ditto_backtest.vectorized.models import TRADING_DAYS_PER_YEAR
from ditto_data.lake.query_service import LakeQueryService
from ditto_features.expression.aliases import normalize_dsl_column_name
from ditto_features.panel.pipeline import PreprocessConfig
from ditto_features.panel.tradable_mask import TRADABLE_MASK_COL, TradableMaskConfig
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import logger
from ditto_portfolio.account_ledger import AccountEvent, AccountEventType
from ditto_portfolio.account_projection import resolve_effective_events
from ditto_portfolio.rebalancing.turnover_optimizer import (
    TurnoverOptimizationInput,
    estimate_causal_covariance,
    extract_causal_return_scenarios,
    solve_turnover_penalized_weights,
)
from ditto_strategy.decision_core import (
    DEFAULT_RISK_PARITY_LOOKBACK,
    CoreAllocationMethod,
    clamp_target_weights,
    compute_raw_allocation_weights,
    compute_risk_parity_weights,
)
from ditto_strategy.macro_regime import MacroRegimeSnapshot
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.store import EodSignalItem, EodSignalPackage

__all__ = [
    "spec_to_mask_config",
    "spec_to_preprocess_config",
]

_MIN_COV_OBSERVATIONS: Final[int] = 5
_RISK_ON_MIN_SAMPLES: Final[int] = 5
_EPS: Final[float] = 1e-12


def spec_to_mask_config(spec: StrategySpec) -> TradableMaskConfig:
    """Translate StrategySpec Block 1 into Factor Engine TradableMaskConfig."""
    u = spec.universe
    return TradableMaskConfig(
        exclude_st=u.exclude_st,
        exclude_suspended=u.exclude_suspended,
        min_listing_days=u.min_listing_days,
        exclude_one_word_limit=u.exclude_one_word_limit,
        allowed_boards=u.allowed_boards,
        min_adv_20d=u.min_adv_20d,
        exclude_recent_unlock_30d=u.exclude_recent_unlock_30d,
        exclude_recent_holder_reduce_30d=u.exclude_recent_holder_reduce_30d,
        exclude_recent_earnings_loss_30d=u.exclude_recent_earnings_loss_30d,
        exclude_non_standard_audit=u.exclude_non_standard_audit,
        exclude_face_value_delisting_risk=u.exclude_face_value_delisting_risk,
    )


def spec_to_preprocess_config(spec: StrategySpec) -> PreprocessConfig:
    """Translate StrategySpec Block 2 preprocessing knobs."""
    a = spec.alpha
    return PreprocessConfig(
        winsorize_mad=a.winsorize_mad is not None,
        mad_multiplier=a.winsorize_mad if a.winsorize_mad is not None else 3.0,
        neutralize_industry_size=a.neutralize_industry or a.neutralize_size,
        standardize=a.standardize != "none",
    )


def _package_id(strategy_id: str, version: int, signal_date: date) -> str:
    digest = sha256(
        f"{strategy_id}\x00{version}\x00{signal_date.isoformat()}".encode()
    ).hexdigest()[:16]
    return f"eod-sig-v3:{signal_date.isoformat()}:{digest}"


def _signal_id(
    strategy_id: str,
    strategy_version: int,
    signal_date: date,
    instrument_id: int,
    direction: str,
) -> str:
    digest = sha256(
        f"{strategy_id}\x00{strategy_version}\x00{signal_date.isoformat()}\x00{instrument_id}\x00{direction}".encode()
    ).hexdigest()[:16]
    return f"sig-v3:{digest}"


def _row_float(row: dict[str, object], key: str, default: float) -> float:
    raw = row.get(key)
    if raw is None:
        return default
    return float(cast(float | int | str, raw))


def _empty_package(
    *,
    spec: StrategySpec,
    signal_date: date,
    intended_trade_date: date,
    now: datetime,
    regime_active: bool,
    regime_note: str,
) -> EodSignalPackage:
    return EodSignalPackage(
        package_id=_package_id(spec.strategy_id, spec.version, signal_date),
        strategy_id=spec.strategy_id,
        strategy_version=spec.version,
        strategy_name=spec.name,
        signal_date=signal_date,
        intended_trade_date=intended_trade_date,
        spec_hash=spec.spec_hash,
        created_at=now,
        items=(),
        regime_active=regime_active,
        regime_note=regime_note,
    )


def _extract_open_entry_dates(
    raw_events: tuple[AccountEvent, ...],
    open_iids: set[int],
) -> dict[int, date]:
    entry_date_by_iid: dict[int, date] = {}
    qty_by_iid: dict[int, float] = {}
    for ev in resolve_effective_events(raw_events):
        if ev.instrument_id is None:
            continue
        iid = int(ev.instrument_id)
        if iid not in open_iids:
            continue
        if ev.event_type is AccountEventType.BUY:
            if qty_by_iid.get(iid, 0.0) <= _EPS:
                entry_date_by_iid[iid] = date.fromisoformat(ev.trade_date)
            qty_by_iid[iid] = qty_by_iid.get(iid, 0.0) + max(0.0, float(ev.quantity))
        elif ev.event_type is AccountEventType.SELL:
            rem = qty_by_iid.get(iid, 0.0) - max(0.0, float(ev.quantity))
            if rem <= _EPS:
                qty_by_iid[iid] = 0.0
                entry_date_by_iid.pop(iid, None)
            else:
                qty_by_iid[iid] = rem
    return entry_date_by_iid


def _adj_price_col(frame: pl.DataFrame) -> str | None:
    """Prefer split/dividend-adjusted close over raw close for signal & risk math."""
    for col in ("adj_close", "market.close", "eq.close", "etf.close", "close"):
        if col in frame.columns:
            return col
    return None


def _load_peak_and_latest_closes(
    lake_query: LakeQueryService,
    *,
    entry_date_by_iid: dict[int, date],
    clock: QueryClock,
) -> tuple[dict[int, float], dict[int, float]]:
    min_entry = min(entry_date_by_iid.values())
    signal_date = clock.as_of_date
    peak_by_iid: dict[int, float] = {}
    latest_by_iid: dict[int, float] = {}
    for ds in ("eq_bar_daily", "etf_bar_daily"):
        try:
            hist_df = lake_query.query(
                ds,
                clock=clock,
                start_date=min_entry,
                end_date=signal_date,
                instrument_ids=sorted(entry_date_by_iid),
            )
        except Exception as exc:
            logger.debug(
                "Skipping close lookup in trailing stop",
                event="wave2_trailing_stop_close_lookup_skipped",
                dataset=ds,
                error=str(exc),
            )
            continue
        if hist_df.is_empty() or "close" not in hist_df.columns:
            continue
        adj_col = "adj_factor"
        if adj_col in hist_df.columns:
            px_expr = (
                pl.when(
                    pl.col(adj_col).cast(pl.Float64, strict=False).is_not_null()
                    & (pl.col(adj_col).cast(pl.Float64, strict=False) > 0.0)
                )
                .then(
                    pl.col("close").cast(pl.Float64, strict=False)
                    * pl.col(adj_col).cast(pl.Float64, strict=False)
                )
                .otherwise(pl.lit(None, dtype=pl.Float64))
                .alias("_adj_px")
            )
        else:
            px_expr = pl.col("close").cast(pl.Float64, strict=False).alias("_adj_px")
        for row in (
            hist_df.select("instrument_id", "trade_date", px_expr)
            .sort("trade_date")
            .iter_rows(named=True)
        ):
            iid = int(row["instrument_id"])
            ed = entry_date_by_iid.get(iid)
            td_raw = row["trade_date"]
            td_d = (
                td_raw if isinstance(td_raw, date) else date.fromisoformat(str(td_raw))
            )
            px = row.get("_adj_px")
            if (
                ed is None
                or td_d < ed
                or not isinstance(px, (int, float))
                or isinstance(px, bool)
                or px <= 0.0
            ):
                continue
            px_f = float(px)
            peak_by_iid[iid] = max(peak_by_iid.get(iid, 0.0), px_f)
            if td_d == signal_date:
                latest_by_iid[iid] = px_f
    return peak_by_iid, latest_by_iid


def _compute_atr20_by_iid(
    masked_panel: pl.DataFrame,
    *,
    instrument_ids: list[int],
    signal_date: date,
) -> dict[int, float]:
    cols = set(masked_panel.columns)
    close_c = _adj_price_col(masked_panel)
    high_c = next(
        (c for c in ("eq.high", "etf.high", "market.high", "high") if c in cols), None
    )
    low_c = next(
        (c for c in ("eq.low", "etf.low", "market.low", "low") if c in cols), None
    )
    if close_c is None or high_c is None or low_c is None:
        return {}
    sub_atr = (
        masked_panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(instrument_ids)
        )
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            pl.col(close_c).shift(1).over("instrument_id").alias("__prev_c__")
        )
        .with_columns(
            pl.max_horizontal(
                pl.col(high_c) - pl.col(low_c),
                (pl.col(high_c) - pl.col("__prev_c__")).abs(),
                (pl.col(low_c) - pl.col("__prev_c__")).abs(),
            ).alias("__tr__")
        )
        .with_columns(
            pl.col("__tr__")
            .rolling_mean(window_size=20, min_samples=5)
            .over("instrument_id")
            .alias("__atr20__")
        )
        .filter(pl.col("trade_date") == signal_date)
    )
    atr_by_iid: dict[int, float] = {}
    for row in sub_atr.iter_rows(named=True):
        val = row.get("__atr20__")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0.0:
            atr_by_iid[int(row["instrument_id"])] = float(val)
    return atr_by_iid


def _is_trailing_stop_breached(
    *,
    spec: StrategySpec,
    peak_px: float,
    cur_px: float,
    atr_v: float,
) -> bool:
    if peak_px <= _EPS or cur_px <= _EPS:
        return False
    mode = spec.regime.trailing_stop_mode
    if mode == "atr_multiple":
        mult = spec.regime.trailing_stop_value
        return (
            mult is not None
            and mult > 0.0
            and atr_v > _EPS
            and cur_px <= peak_px - float(mult) * atr_v + _EPS
        )
    stop_rate = (
        spec.regime.trailing_stop_value
        if mode == "hwm_pct" and spec.regime.trailing_stop_value is not None
        else spec.regime.trailing_stop_rate
    )
    return stop_rate is not None and cur_px <= peak_px * (1.0 - float(stop_rate)) + _EPS


def _apply_defensive_and_vol_target(
    *,
    weights_by_id: dict[int, float],
    spec: StrategySpec,
    masked_panel: pl.DataFrame,
    signal_date: date,
    stopped_set: set[int],
    prior_weights: dict[int, float] | None,
) -> tuple[dict[int, float], float]:
    out = dict(weights_by_id)
    def_id = spec.regime.defensive_asset_instrument_id
    defensive_alloc = 0.0
    if stopped_set and def_id is not None and prior_weights:
        stopped_freed = sum(float(prior_weights.get(iid, 0.0)) for iid in stopped_set)
        investable = max(0.0, 1.0 - float(spec.allocation.cash_target))
        cur_eq_sum = sum(out.values())
        if cur_eq_sum + stopped_freed > investable + _EPS and cur_eq_sum > _EPS:
            keep_scale = max(0.0, investable - stopped_freed) / cur_eq_sum
            out = {iid: w * keep_scale for iid, w in out.items()}
        defensive_alloc = min(investable, stopped_freed)

    target_vol = spec.regime.target_vol_annual
    if target_vol is not None and target_vol > _EPS and out:
        pre_sum = sum(out.values())
        realized_vol = _compute_realized_portfolio_vol_annual(
            weights_by_id=out,
            panel=masked_panel,
            signal_date=signal_date,
        )
        if realized_vol > target_vol + _EPS:
            scale = target_vol / realized_vol
            out = {iid: w * scale for iid, w in out.items()}
            defensive_alloc += max(0.0, pre_sum - sum(out.values()))
    return out, defensive_alloc


@dataclass(frozen=True, slots=True)
class _EquitySignalRowInput:
    iid: int
    direction: Literal["buy", "sell", "hold"]
    target_weight: float
    score: float
    rank: int
    row: dict[str, object]
    meta: InstrumentMasterRow | None
    industry: str


def _build_equity_signal_item(
    *,
    spec: StrategySpec,
    signal_date: date,
    data: _EquitySignalRowInput,
) -> EodSignalItem:
    ref_price = _row_float(data.row, "close", _row_float(data.row, "adj_close", 1.0))
    return EodSignalItem(
        signal_id=_signal_id(
            spec.strategy_id, spec.version, signal_date, data.iid, data.direction
        ),
        instrument_id=data.iid,
        ts_code=data.meta.ts_code if data.meta is not None else f"{data.iid:06d}",
        name=data.meta.name if data.meta is not None else f"Instrument-{data.iid}",
        direction=data.direction,
        target_weight=round(data.target_weight, 6),
        score=round(data.score, 6),
        rank=data.rank,
        reference_price=max(ref_price, 0.01),
        is_one_word_limit=bool(data.row.get("is_one_word_limit", False)),
        is_suspended=bool(data.row.get("is_suspended", False)),
        has_recent_unlock_30d=bool(data.row.get("has_recent_unlock_30d", False)),
        industry=data.industry,
    )


def _check_breadth_overlay(
    hist: pl.DataFrame,
    *,
    breadth_min_ratio: float,
    signal_date: date,
) -> str | None:
    pcol = _adj_price_col(hist)
    if pcol is None:
        return None
    with_ma = hist.sort(["instrument_id", "trade_date"]).with_columns(
        pl.col(pcol)
        .rolling_mean(window_size=20, min_samples=5)
        .over("instrument_id")
        .alias("__ma20__")
    )
    day_b = with_ma.filter(
        (pl.col("trade_date") == signal_date)
        & pl.col(TRADABLE_MASK_COL).fill_null(False)
        & pl.col("__ma20__").is_not_null()
        & pl.col(pcol).is_not_null()
    )
    if day_b.is_empty():
        return None
    above = int(day_b.filter(pl.col(pcol) > pl.col("__ma20__")).height)
    breadth_ratio = above / day_b.height
    if breadth_ratio < breadth_min_ratio:
        return f"breadth_below_min:{breadth_ratio:.3f}<{breadth_min_ratio:.3f}"
    return None


def _check_index_below_ma(
    hist: pl.DataFrame,
    *,
    window: int,
    min_samples: int,
    reason: str,
    benchmark_vals: Sequence[float] | None = None,
) -> str | None:
    if benchmark_vals is not None and len(benchmark_vals) >= min_samples:
        vals = [float(v) for v in benchmark_vals[-window:] if math.isfinite(float(v))]
        if len(vals) >= min_samples and vals[-1] < (sum(vals) / len(vals)):
            return reason
        return None
    pcol = _adj_price_col(hist)
    if pcol is None:
        return None
    rets = (
        hist.select(
            "instrument_id",
            "trade_date",
            pl.col(pcol).cast(pl.Float64, strict=False).alias("_px"),
        )
        .filter(pl.col("_px").is_not_null() & (pl.col("_px") > _EPS))
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            (pl.col("_px") / pl.col("_px").shift(1).over("instrument_id") - 1.0).alias(
                "_ret"
            )
        )
        .group_by("trade_date")
        .agg(pl.col("_ret").mean().alias("_mean_ret"))
        .sort("trade_date")
    )
    if rets.is_empty():
        return None
    levels: list[float] = []
    lvl = 1.0
    for r in rets["_mean_ret"].to_list():
        if r is not None and math.isfinite(float(r)):
            lvl *= max(1e-6, 1.0 + float(r))
        levels.append(lvl)
    vals = levels[-window:]
    if len(vals) >= min_samples and vals[-1] < (sum(vals) / len(vals)):
        return reason
    return None


def _evaluate_macro_risk_on(
    hist: pl.DataFrame,
    *,
    benchmark_vals: Sequence[float] | None,
    macro_snapshot: MacroRegimeSnapshot | None,
) -> str | None:
    if macro_snapshot is not None and (
        macro_snapshot.regime_mode == "full_macro"
        or macro_snapshot.breadth_ratio is not None
    ):
        if not macro_snapshot.is_risk_on:
            return (
                f"macro_risk_on_only:{macro_snapshot.state}"
                f":{macro_snapshot.regime_mode}"
            )
        return None
    return _check_index_below_ma(
        hist,
        window=60,
        min_samples=_RISK_ON_MIN_SAMPLES,
        reason="macro_risk_on_only_below_ma60",
        benchmark_vals=benchmark_vals,
    )


def _evaluate_regime_overlay(
    panel: pl.DataFrame,
    *,
    spec: StrategySpec,
    signal_date: date,
    benchmark_vals: Sequence[float] | None = None,
    macro_snapshot: MacroRegimeSnapshot | None = None,
) -> str | None:
    pcol = _adj_price_col(panel)
    if (
        spec.regime.breadth_min_ratio is None
        and spec.regime.benchmark_ma_window is None
        and spec.regime.macro_regime_filter != "risk_on_only"
    ) or (pcol is None and benchmark_vals is None and macro_snapshot is None):
        return None
    hist = panel.filter(pl.col("trade_date") <= signal_date)
    if hist.is_empty() and macro_snapshot is None:
        return None
    if spec.regime.breadth_min_ratio is not None and not hist.is_empty():
        note = _check_breadth_overlay(
            hist,
            breadth_min_ratio=spec.regime.breadth_min_ratio,
            signal_date=signal_date,
        )
        if note is not None:
            return note
    if spec.regime.benchmark_ma_window is not None and (
        not hist.is_empty() or benchmark_vals is not None
    ):
        win = spec.regime.benchmark_ma_window
        note = _check_index_below_ma(
            hist,
            window=win,
            min_samples=win,
            reason=f"benchmark_below_ma{win}",
            benchmark_vals=benchmark_vals,
        )
        if note is not None:
            return note
    if spec.regime.macro_regime_filter == "risk_on_only":
        return _evaluate_macro_risk_on(
            hist,
            benchmark_vals=benchmark_vals,
            macro_snapshot=macro_snapshot,
        )
    return None


def _apply_industry_weight_cap(
    capped: dict[int, float],
    *,
    ind_cap: float | None,
    industry_map: dict[int, str] | None,
) -> dict[int, float]:
    if ind_cap is None or not industry_map:
        return capped
    out = dict(capped)
    ind_totals: dict[str, float] = {}
    for iid, w in out.items():
        if w <= _EPS:
            continue
        ind_s = (industry_map.get(iid) or "").strip()
        if ind_s and ind_s != "Unclassified":
            ind_totals[ind_s] = ind_totals.get(ind_s, 0.0) + w
    for ind_s, ind_sum in ind_totals.items():
        if ind_sum > ind_cap + _EPS:
            scale = ind_cap / ind_sum
            for iid in list(out):
                if (industry_map.get(iid) or "").strip() == ind_s:
                    out[iid] *= scale
    return out


def _compute_target_weights(
    *,
    selected: tuple[int, ...],
    scores: dict[int, float],
    panel: pl.DataFrame,
    signal_date: date,
    spec: StrategySpec,
    prior_weights: dict[int, float] | None = None,
    industry_map: dict[int, str] | None = None,
) -> dict[int, float]:
    if not selected:
        return {}
    method = spec.allocation.allocation_method
    if method in {
        "cvxpy_turnover_penalized",
        "cvxpy_cvar",
        "cvxpy_risk_parity",
    }:
        return _compute_cvxpy_turnover_weights(
            selected=selected,
            scores=scores,
            panel=panel,
            signal_date=signal_date,
            spec=spec,
            prior_weights=prior_weights or {},
            industry_map=industry_map or {},
        )
    has_px = _adj_price_col(panel) is not None
    core_method: CoreAllocationMethod = (
        method
        if method in ("equal_weight", "score_weight", "inverse_vol", "risk_parity")
        else "equal_weight"
    )
    if core_method in ("risk_parity", "inverse_vol") and not has_px:
        core_method = "equal_weight"

    score_arr = np.asarray(
        [float(scores.get(iid, 0.0)) for iid in selected], dtype=np.float64
    )
    vol_arr: np.ndarray | None = None
    close_win: np.ndarray | None = None
    if core_method in ("inverse_vol", "risk_parity"):
        vol_arr = _extract_selected_vol20_arr(
            selected=selected, panel=panel, signal_date=signal_date
        )
    if core_method == "risk_parity":
        close_win = _extract_selected_close_window_60d(
            selected=selected, panel=panel, signal_date=signal_date
        )

    raw_arr = compute_raw_allocation_weights(
        method=core_method,
        scores=score_arr,
        volatilities=vol_arr,
        close_window=close_win,
        risk_parity_lookback=DEFAULT_RISK_PARITY_LOOKBACK,
    )
    industries = (
        tuple((industry_map or {}).get(iid) for iid in selected)
        if spec.allocation.max_industry_weight is not None and industry_map
        else None
    )
    clamped = clamp_target_weights(
        raw_arr,
        cash_target=spec.allocation.cash_target,
        max_single_weight=spec.allocation.max_single_weight,
        min_weight=spec.allocation.min_weight,
        max_industry_weight=spec.allocation.max_industry_weight,
        industries=industries,
        redistribute_cap_excess=True,
    )
    return {
        int(iid): float(w)
        for iid, w in zip(selected, clamped.weights.tolist(), strict=True)
        if float(w) > _EPS
    }


def _extract_selected_vol20_arr(
    *,
    selected: tuple[int, ...],
    panel: pl.DataFrame,
    signal_date: date,
) -> np.ndarray:
    pcol = _adj_price_col(panel) or "close"
    sub = (
        panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(list(selected))
        )
        .select("trade_date", "instrument_id", pl.col(pcol).alias("_px"))
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            (pl.col("_px") / pl.col("_px").shift(1).over("instrument_id") - 1.0).alias(
                "ret"
            )
        )
        .drop_nulls("ret")
        .group_by("instrument_id")
        .agg(pl.col("ret").tail(20).std().alias("volatility"))
    )
    vol_map = {
        int(r["instrument_id"]): float(r["volatility"])
        for r in sub.iter_rows(named=True)
        if r["volatility"] is not None
        and math.isfinite(float(r["volatility"]))
        and float(r["volatility"]) > _EPS
    }
    return np.asarray([vol_map.get(iid, 0.02) for iid in selected], dtype=np.float64)


def _extract_selected_close_window_60d(
    *,
    selected: tuple[int, ...],
    panel: pl.DataFrame,
    signal_date: date,
) -> np.ndarray:
    pcol = _adj_price_col(panel) or "close"
    n = len(selected)
    sub = (
        panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(list(selected))
        )
        .select("trade_date", "instrument_id", pl.col(pcol).alias("_px"))
        .sort("trade_date")
    )
    if sub.is_empty():
        return np.empty((0, n), dtype=np.float64)
    pivoted = (
        sub.pivot(values="_px", index="trade_date", on="instrument_id")
        .sort("trade_date")
        .tail(DEFAULT_RISK_PARITY_LOOKBACK + 1)
    )
    cols_arr: list[np.ndarray] = []
    for iid in selected:
        cname = str(iid)
        if cname in pivoted.columns:
            cols_arr.append(
                pivoted[cname]
                .cast(pl.Float64, strict=False)
                .fill_null(float("nan"))
                .to_numpy()
            )
        else:
            cols_arr.append(np.full(pivoted.height, np.nan, dtype=np.float64))
    return np.column_stack(cols_arr)


def _compute_cvxpy_turnover_weights(
    *,
    selected: tuple[int, ...],
    scores: dict[int, float],
    panel: pl.DataFrame,
    signal_date: date,
    spec: StrategySpec,
    prior_weights: dict[int, float],
    industry_map: dict[int, str],
) -> dict[int, float]:
    investable = max(0.0, 1.0 - spec.allocation.cash_target)
    n = len(selected)
    close_mat = np.empty((0, n), dtype=np.float64)
    pcol = _adj_price_col(panel)
    if pcol is not None:
        sub = (
            panel.filter(
                (pl.col("trade_date") <= signal_date)
                & pl.col("instrument_id").is_in(list(selected))
            )
            .select("trade_date", "instrument_id", pl.col(pcol).alias("_px"))
            .sort("trade_date")
        )
        if not sub.is_empty():
            pivoted = (
                sub.pivot(values="_px", index="trade_date", on="instrument_id")
                .sort("trade_date")
                .tail(61)
            )
            col_names = [str(iid) for iid in selected]
            cols_arr: list[np.ndarray] = []
            for cname in col_names:
                if cname in pivoted.columns:
                    cols_arr.append(
                        pivoted[cname]
                        .cast(pl.Float64, strict=False)
                        .fill_null(float("nan"))
                        .to_numpy()
                    )
                else:
                    cols_arr.append(np.full(pivoted.height, np.nan, dtype=np.float64))
            close_mat = np.column_stack(cols_arr)
    cov = estimate_causal_covariance(close_mat)
    scenario_returns = (
        extract_causal_return_scenarios(close_mat)
        if spec.allocation.allocation_method == "cvxpy_cvar"
        else None
    )
    opt_method: Literal["mvo", "historical_cvar", "risk_parity"] = (
        "historical_cvar"
        if spec.allocation.allocation_method == "cvxpy_cvar"
        else (
            "risk_parity"
            if spec.allocation.allocation_method == "cvxpy_risk_parity"
            else "mvo"
        )
    )
    industries = tuple(industry_map.get(iid) or None for iid in selected)
    res = solve_turnover_penalized_weights(
        TurnoverOptimizationInput(
            instrument_ids=tuple(int(iid) for iid in selected),
            scores=tuple(float(scores.get(iid, 0.0)) for iid in selected),
            covariance=cov,
            current_weights=tuple(
                float(prior_weights.get(iid, 0.0)) for iid in selected
            ),
            industries=industries,
            cash_target=max(0.0, 1.0 - investable),
            max_single_weight=spec.allocation.max_single_weight,
            min_weight=spec.allocation.min_weight,
            max_industry_weight=spec.allocation.max_industry_weight,
            turnover_penalty_lambda=spec.allocation.turnover_penalty_lambda,
            source_snapshot_id=f"wave2:{spec.strategy_id}:{signal_date.isoformat()}",
            method=opt_method,
            scenario_returns=scenario_returns,
        )
    )
    return {
        iid: float(w)
        for iid, w in zip(selected, res.weights, strict=True)
        if float(w) > _EPS
    }


def _compute_realized_portfolio_vol_annual(
    *,
    weights_by_id: dict[int, float],
    panel: pl.DataFrame,
    signal_date: date,
) -> float:
    active_ids = [iid for iid, w in weights_by_id.items() if w > _EPS]
    pcol = _adj_price_col(panel)
    if not active_ids or pcol is None:
        return 0.0
    w_vec = np.asarray([weights_by_id[iid] for iid in active_ids], dtype=np.float64)
    sub = (
        panel.filter(
            (pl.col("trade_date") <= signal_date)
            & pl.col("instrument_id").is_in(active_ids)
        )
        .select("trade_date", "instrument_id", pl.col(pcol).alias("_px"))
        .sort("trade_date")
    )
    if sub.is_empty():
        return 0.0
    pivoted = (
        sub.pivot(values="_px", index="trade_date", on="instrument_id")
        .sort("trade_date")
        .tail(21)
    )
    if pivoted.height < _MIN_COV_OBSERVATIONS + 1:
        return 0.0
    cols_arr: list[np.ndarray] = []
    for iid in active_ids:
        cname = str(iid)
        if cname in pivoted.columns:
            cols_arr.append(
                pivoted[cname]
                .cast(pl.Float64, strict=False)
                .fill_null(float("nan"))
                .to_numpy()
            )
        else:
            cols_arr.append(np.full(pivoted.height, np.nan, dtype=np.float64))
    close_win = np.column_stack(cols_arr)
    prev = close_win[:-1]
    curr = close_win[1:]
    valid = np.isfinite(prev) & np.isfinite(curr) & (prev > _EPS)
    if int(np.count_nonzero(np.any(valid, axis=1))) < _MIN_COV_OBSERVATIONS:
        return 0.0
    rets = np.where(valid, (curr - prev) / np.where(valid, prev, 1.0), 0.0)
    port_rets = rets @ w_vec
    daily_std = float(np.std(port_rets, ddof=1))
    if not math.isfinite(daily_std) or daily_std <= _EPS:
        return 0.0
    return daily_std * math.sqrt(TRADING_DAYS_PER_YEAR)


def _compute_risk_parity_weights(
    *,
    selected: tuple[int, ...],
    panel: pl.DataFrame,
    signal_date: date,
    cash_target: float,
) -> dict[int, float]:
    if not selected:
        return {}
    close_win = _extract_selected_close_window_60d(
        selected=selected, panel=panel, signal_date=signal_date
    )
    vol_arr = _extract_selected_vol20_arr(
        selected=selected, panel=panel, signal_date=signal_date
    )
    raw = compute_risk_parity_weights(
        close_win,
        vol_arr,
        lookback_days=DEFAULT_RISK_PARITY_LOOKBACK,
    )
    investable = max(0.0, 1.0 - cash_target)
    return {
        int(iid): float(w) * investable
        for iid, w in zip(selected, raw.tolist(), strict=True)
    }


def _compute_inverse_vol_weights(
    *,
    selected: tuple[int, ...],
    panel: pl.DataFrame,
    signal_date: date,
    cash_target: float,
) -> dict[int, float]:
    if not selected:
        return {}
    vol_arr = _extract_selected_vol20_arr(
        selected=selected, panel=panel, signal_date=signal_date
    )
    raw = compute_raw_allocation_weights(
        method="inverse_vol",
        scores=np.zeros(len(selected), dtype=np.float64),
        volatilities=vol_arr,
    )
    investable = max(0.0, 1.0 - cash_target)
    return {
        int(iid): float(w) * investable
        for iid, w in zip(selected, raw.tolist(), strict=True)
    }


def _resolve_signal_lookback_and_deps(
    spec: StrategySpec,
    *,
    expr_lookback: int,
    expr_deps: tuple[str, ...],
) -> tuple[int, tuple[str, ...]]:
    min_lookback = (
        60
        if spec.allocation.allocation_method
        in {
            "risk_parity",
            "cvxpy_turnover_penalized",
            "cvxpy_cvar",
            "cvxpy_risk_parity",
        }
        else 20
    )
    if spec.regime.target_vol_annual is not None:
        min_lookback = max(min_lookback, 25)
    if spec.regime.trailing_stop_mode == "atr_multiple":
        min_lookback = max(min_lookback, 25)
    if spec.regime.macro_regime_filter == "risk_on_only":
        min_lookback = max(min_lookback, 65)
    if spec.regime.benchmark_ma_window is not None:
        min_lookback = max(min_lookback, spec.regime.benchmark_ma_window)
    lookback = max(expr_lookback, min_lookback)
    deps_list = list(expr_deps)
    if (
        spec.universe.min_market_cap is not None
        or spec.universe.max_market_cap is not None
    ):
        deps_list.append("eq.total_market_cap")
    for rule in spec.alpha.filter_rules:
        col = normalize_dsl_column_name(rule.column.strip())
        if col.startswith(("eq.", "fin.", "etf.", "macro.")):
            deps_list.append(col)
    return lookback, tuple(dict.fromkeys(deps_list))
