"""
Causal China Macro Regime Evaluator strictly over ``AlignedLakeReader`` (local-204 S4A).

Physically injects a narrow read-only protocol matching ``AlignedLakeReader``
(``query_aligned`` + ``query_bar_spine`` ONLY — never ``RawLakeReader.query``):
- ``rate_cn_yield_daily`` (``POST_CLOSE``): CGB 10Y yield (``CN10Y``)
- ``idx_valuation_daily`` (``NEXT_PRE_OPEN``): CSI 300 ``pe_ttm`` ->
  ``ERP = 1/pe_ttm - cn10y`` and its causal trailing historical percentile
- ``rate_us_yield_daily`` (``NEXT_PRE_OPEN``, ``max_staleness=15d``): US 10Y
  yield (``US10Y``) -> ``cn_us_10y_spread = cn10y - us10y``
- ``fx_bar_daily`` (``NEXT_PRE_OPEN``, ``bounded_asof``): optional ``DXY`` / ``USDCNH``
- ``eq_bar_daily`` (``POST_CLOSE`` via ``query_bar_spine``): active-market
  ``close > MA20`` breadth ratio

Outputs deterministic ``"risk_on" | "neutral" | "risk_off"`` regime snapshots
and explicitly degrades to ``regime_mode="breadth_only_fallback"`` in early
historical windows where macro curves are absent.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Literal, Protocol

import polars as pl
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    EventWindowSpec,
    VintageAlignSpec,
)
from ditto_kernel.query_clock import ClockPhase, QueryClock

__all__ = [
    "MacroAlignedLakePort",
    "MacroReferencePort",
    "MacroRegimeConfig",
    "MacroRegimeEvaluator",
    "MacroRegimeMode",
    "MacroRegimeSnapshot",
    "MacroRegimeState",
]

type MacroRegimeState = Literal["risk_on", "neutral", "risk_off"]
type MacroRegimeMode = Literal["full_macro", "breadth_only_fallback"]

_ZERO_TOL: Final[float] = 1e-12
_BREADTH_MA_WINDOW: Final[int] = 20
_BREADTH_MIN_SAMPLES: Final[int] = 5
_ERP_PERCENTILE_WINDOW: Final[int] = 252
_ERP_MIN_HISTORY: Final[int] = 20
_BREADTH_STRESS_MAX_PCT: Final[float] = 45.0
_BREADTH_ERP_MIN_PCT: Final[float] = 40.0
_WEEKEND_WEEKDAY: Final[int] = 5
_CN10Y_ALIASES: Final[tuple[str, ...]] = ("CN10Y", "CN_BOND_YIELD_10Y")
_US10Y_ALIASES: Final[tuple[str, ...]] = ("US10Y", "US_BOND_YIELD_10Y", "DGS10")
_CSI300_ALIASES: Final[tuple[str, ...]] = ("000300.SH", "000300")
_DXY_ALIASES: Final[tuple[str, ...]] = ("DXY", "DX-Y.NYB")
_USDCNH_ALIASES: Final[tuple[str, ...]] = ("USDCNH", "USDCNY")


class MacroAlignedLakePort(Protocol):
    """Narrow ``AlignedLakeReader`` port — physically forbids raw ``query()``."""

    def query_aligned(
        self,
        dataset_key: str,
        *,
        spine: EvaluationSpine[pl.DataFrame],
        clock: QueryClock,
        columns: Sequence[str] | None = None,
        partition_filter: Mapping[str, str] | None = None,
        vintage_spec: VintageAlignSpec | None = None,
        event_window: EventWindowSpec[pl.Expr] | None = None,
    ) -> pl.DataFrame:
        """Align ``dataset_key`` onto ``spine`` under ``clock``."""
        ...

    def query_bar_spine(
        self,
        dataset_key: Literal["eq_bar_daily", "etf_bar_daily"],
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        include_quarantined: bool = False,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        """Read equity/ETF bar spine under ``clock``."""
        ...


class MacroReferencePort(Protocol):
    """Minimal reference lookup port for resolving canonical macro instrument IDs."""

    def resolve_instrument_id(self, code: str, /) -> int | None:
        """Resolve canonical ticker/ts_code/alias to ``instrument_id``."""
        ...


@dataclass(frozen=True, slots=True)
class MacroRegimeConfig:
    """Thresholds for deterministic causal China macro regime classification."""

    breadth_ma_window: int = _BREADTH_MA_WINDOW
    breadth_min_samples: int = _BREADTH_MIN_SAMPLES
    breadth_risk_on_pct: float = 50.0
    breadth_risk_off_pct: float = 30.0
    fallback_breadth_risk_off_pct: float = 35.0
    erp_attractive_floor: float = 0.03
    erp_stressed_ceiling: float = 0.01
    erp_attractive_pctile: float = 0.50
    erp_stressed_pctile: float = 0.20
    cn_us_spread_pressured_floor: float = -0.025
    erp_lookback_days: int = _ERP_PERCENTILE_WINDOW


@dataclass(frozen=True, slots=True)
class MacroRegimeSnapshot:
    """PIT-causal China macro regime state and feature snapshot on ``trade_date``."""

    trade_date: date
    state: MacroRegimeState
    regime_mode: MacroRegimeMode
    breadth_pct: float | None = None
    cgb_10y_yield: float | None = None
    us_10y_yield: float | None = None
    cn_us_10y_spread: float | None = None
    csi300_pe_ttm: float | None = None
    csi300_erp: float | None = None
    erp_percentile: float | None = None
    dxy_close: float | None = None
    usdcnh_close: float | None = None
    reason: str = ""

    @property
    def allows_risk_on_only(self) -> bool:
        """Return True iff ``macro_regime_filter='risk_on_only'`` remains invested."""
        return self.state == "risk_on"


def _resolve_first_id(
    ref: MacroReferencePort,
    aliases: tuple[str, ...],
) -> int | None:
    for alias in aliases:
        iid = ref.resolve_instrument_id(alias)
        if iid is not None:
            return int(iid)
    return None


def _safe_float(val: object) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        f = float(val)
        return f if math.isfinite(f) else None
    return None


def _aligned_single_instrument_series(
    lake: MacroAlignedLakePort,
    *,
    dataset_key: str,
    instrument_id: int | None,
    dates: list[date],
    clock: QueryClock,
    value_col: str,
) -> dict[date, float]:
    if instrument_id is None or not dates:
        return {}
    spine_df = pl.DataFrame(
        {
            "trade_date": dates,
            "instrument_id": [instrument_id] * len(dates),
        },
        schema={"trade_date": pl.Date, "instrument_id": pl.Int64},
    )
    spine = EvaluationSpine(frame=spine_df, decision_phase=ClockPhase.POST_CLOSE)
    try:
        aligned = lake.query_aligned(
            dataset_key,
            spine=spine,
            clock=clock,
            columns=(value_col,),
        )
    except Exception:
        return {}
    if aligned.is_empty() or value_col not in aligned.columns:
        return {}
    out: dict[date, float] = {}
    for row in aligned.select("trade_date", value_col).iter_rows(named=True):
        td = row["trade_date"]
        v = _safe_float(row[value_col])
        if isinstance(td, date) and v is not None:
            out[td] = v
    return out


def _compute_causal_breadth_series(
    lake: MacroAlignedLakePort,
    *,
    start_date: date,
    end_date: date,
    clock: QueryClock,
    ma_window: int,
    min_samples: int,
) -> dict[date, float]:
    warmup_start = start_date - timedelta(days=int(ma_window * 2.5) + 15)
    try:
        bars = lake.query_bar_spine(
            "eq_bar_daily",
            clock=clock,
            start_date=warmup_start,
            end_date=end_date,
            columns=(
                "instrument_id",
                "trade_date",
                "close",
                "adj_factor",
                "is_suspended",
            ),
        )
    except Exception:
        return {}
    if bars.is_empty() or not {"instrument_id", "trade_date", "close"}.issubset(
        bars.columns
    ):
        return {}
    if "adj_factor" in bars.columns:
        px_expr = (
            pl.when(
                pl.col("adj_factor").cast(pl.Float64, strict=False).is_not_null()
                & (pl.col("adj_factor").cast(pl.Float64, strict=False) > 0.0)
            )
            .then(
                pl.col("close").cast(pl.Float64, strict=False)
                * pl.col("adj_factor").cast(pl.Float64, strict=False)
            )
            .otherwise(pl.col("close").cast(pl.Float64, strict=False))
            .alias("_px")
        )
    else:
        px_expr = pl.col("close").cast(pl.Float64, strict=False).alias("_px")

    active_filter = (
        ~pl.col("is_suspended").fill_null(False)
        if "is_suspended" in bars.columns
        else pl.lit(True)
    )
    frame = (
        bars.filter(
            active_filter
            & pl.col("close").is_not_null()
            & (pl.col("close").cast(pl.Float64, strict=False) > _ZERO_TOL)
        )
        .select("instrument_id", "trade_date", px_expr)
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            pl.col("_px")
            .rolling_mean(window_size=ma_window, min_samples=min_samples)
            .over("instrument_id")
            .alias("_ma")
        )
        .filter(
            (pl.col("trade_date") >= start_date)
            & (pl.col("trade_date") <= end_date)
            & pl.col("_ma").is_not_null()
            & pl.col("_px").is_not_null()
        )
    )
    if frame.is_empty():
        return {}
    grouped = (
        frame.with_columns(
            (pl.col("_px") > pl.col("_ma")).cast(pl.Float64).alias("_up")
        )
        .group_by("trade_date")
        .agg((pl.col("_up").mean() * 100.0).alias("_breadth"))
        .sort("trade_date")
    )
    out: dict[date, float] = {}
    for row in grouped.iter_rows(named=True):
        td = row["trade_date"]
        b = _safe_float(row["_breadth"])
        if isinstance(td, date) and b is not None:
            out[td] = b
    return out


@dataclass(frozen=True, slots=True)
class _MacroDayInputs:
    day: date
    breadth_pct: float | None
    cgb_10y: float | None
    us_10y: float | None
    pe_ttm: float | None
    erp: float | None
    erp_pctile: float | None
    dxy_close: float | None
    usdcnh_close: float | None


def _classify_day(
    inp: _MacroDayInputs,
    cfg: MacroRegimeConfig,
) -> MacroRegimeSnapshot:
    spread = (
        inp.cgb_10y - inp.us_10y
        if inp.cgb_10y is not None and inp.us_10y is not None
        else None
    )
    has_macro = inp.erp is not None or spread is not None

    if not has_macro:
        mode: MacroRegimeMode = "breadth_only_fallback"
        if inp.breadth_pct is None:
            state: MacroRegimeState = "neutral"
            reason = "breadth_only_fallback:no_breadth"
        elif inp.breadth_pct < cfg.fallback_breadth_risk_off_pct:
            state = "risk_off"
            reason = (
                f"breadth_only_fallback:breadth={inp.breadth_pct:.1f}"
                f"<{cfg.fallback_breadth_risk_off_pct:.1f}"
            )
        elif inp.breadth_pct >= cfg.breadth_risk_on_pct:
            state = "risk_on"
            reason = (
                f"breadth_only_fallback:breadth={inp.breadth_pct:.1f}"
                f">={cfg.breadth_risk_on_pct:.1f}"
            )
        else:
            state = "neutral"
            reason = f"breadth_only_fallback:breadth={inp.breadth_pct:.1f}"
        return MacroRegimeSnapshot(
            trade_date=inp.day,
            state=state,
            regime_mode=mode,
            breadth_pct=inp.breadth_pct,
            cgb_10y_yield=inp.cgb_10y,
            us_10y_yield=inp.us_10y,
            cn_us_10y_spread=spread,
            csi300_pe_ttm=inp.pe_ttm,
            csi300_erp=inp.erp,
            erp_percentile=inp.erp_pctile,
            dxy_close=inp.dxy_close,
            usdcnh_close=inp.usdcnh_close,
            reason=reason,
        )

    erp_attractive = (inp.erp is not None and inp.erp >= cfg.erp_attractive_floor) or (
        inp.erp_pctile is not None and inp.erp_pctile >= cfg.erp_attractive_pctile
    )
    erp_stressed = (inp.erp is not None and inp.erp < cfg.erp_stressed_ceiling) or (
        inp.erp_pctile is not None and inp.erp_pctile < cfg.erp_stressed_pctile
    )
    spread_pressured = spread is not None and spread < cfg.cn_us_spread_pressured_floor

    if inp.breadth_pct is not None and inp.breadth_pct < cfg.breadth_risk_off_pct:
        state = "risk_off"
        reason = f"full_macro:breadth_weak({inp.breadth_pct:.1f})"
    elif (
        (inp.breadth_pct is None or inp.breadth_pct < _BREADTH_STRESS_MAX_PCT)
        and erp_stressed
        and spread_pressured
    ):
        state = "risk_off"
        reason = "full_macro:erp_and_spread_stressed"
    elif (
        inp.breadth_pct is not None
        and inp.breadth_pct >= cfg.breadth_risk_on_pct
        and not (erp_stressed and spread_pressured)
    ):
        state = "risk_on"
        reason = "full_macro:breadth_strong"
    elif (
        (inp.breadth_pct is None or inp.breadth_pct >= _BREADTH_ERP_MIN_PCT)
        and erp_attractive
        and not spread_pressured
    ):
        state = "risk_on"
        reason = "full_macro:erp_attractive"
    else:
        state = "neutral"
        reason = "full_macro:mixed_signals"

    return MacroRegimeSnapshot(
        trade_date=inp.day,
        state=state,
        regime_mode="full_macro",
        breadth_pct=inp.breadth_pct,
        cgb_10y_yield=inp.cgb_10y,
        us_10y_yield=inp.us_10y,
        cn_us_10y_spread=spread,
        csi300_pe_ttm=inp.pe_ttm,
        csi300_erp=inp.erp,
        erp_percentile=inp.erp_pctile,
        dxy_close=inp.dxy_close,
        usdcnh_close=inp.usdcnh_close,
        reason=reason,
    )


class MacroRegimeEvaluator:
    """
    Strictly PIT-causal China macro regime evaluator over ``AlignedLakeReader``.

    Never calls ``RawLakeReader.query``; all reads pass explicit ``EvaluationSpine``
    and ``QueryClock`` to ``query_aligned`` or ``query_bar_spine``.
    """

    def __init__(
        self,
        *,
        lake_reader: MacroAlignedLakePort,
        reference_store: MacroReferencePort,
        config: MacroRegimeConfig | None = None,
    ) -> None:
        self._lake = lake_reader
        self._ref = reference_store
        self._cfg = config if config is not None else MacroRegimeConfig()

    def evaluate_series(
        self,
        *,
        dates: Sequence[date],
        clock: QueryClock,
        breadth_override: Mapping[date, float] | None = None,
    ) -> dict[date, MacroRegimeSnapshot]:
        """Evaluate causal macro regime snapshots for every date <= clock."""
        ordered_dates = sorted({d for d in dates if d <= clock.as_of_date})
        if not ordered_dates:
            return {}

        start_date = ordered_dates[0]
        end_date = ordered_dates[-1]

        # Build warmup dates for causal ERP percentile history.
        warmup_start = start_date - timedelta(
            days=int(self._cfg.erp_lookback_days * 1.6) + 30
        )
        # Collect calendar dates strictly <= clock.as_of_date.
        cn10y_id = _resolve_first_id(self._ref, _CN10Y_ALIASES)
        us10y_id = _resolve_first_id(self._ref, _US10Y_ALIASES)
        csi300_id = _resolve_first_id(self._ref, _CSI300_ALIASES)
        dxy_id = _resolve_first_id(self._ref, _DXY_ALIASES)
        usdcnh_id = _resolve_first_id(self._ref, _USDCNH_ALIASES)

        # Include warmup weekdays so causal ERP percentile has history.
        eval_date_set = set(ordered_dates)
        cur = warmup_start
        while cur < start_date:
            if cur.weekday() < _WEEKEND_WEEKDAY:
                eval_date_set.add(cur)
            cur += timedelta(days=1)
        all_dates = sorted(d for d in eval_date_set if d <= clock.as_of_date)

        cn10y_map = _aligned_single_instrument_series(
            self._lake,
            dataset_key="rate_cn_yield_daily",
            instrument_id=cn10y_id,
            dates=all_dates,
            clock=clock,
            value_col="yield_rate",
        )
        us10y_map = _aligned_single_instrument_series(
            self._lake,
            dataset_key="rate_us_yield_daily",
            instrument_id=us10y_id,
            dates=all_dates,
            clock=clock,
            value_col="yield_rate",
        )
        pe_map = _aligned_single_instrument_series(
            self._lake,
            dataset_key="idx_valuation_daily",
            instrument_id=csi300_id,
            dates=all_dates,
            clock=clock,
            value_col="pe_ttm",
        )
        dxy_map = _aligned_single_instrument_series(
            self._lake,
            dataset_key="fx_bar_daily",
            instrument_id=dxy_id,
            dates=ordered_dates,
            clock=clock,
            value_col="close",
        )
        usdcnh_map = _aligned_single_instrument_series(
            self._lake,
            dataset_key="fx_bar_daily",
            instrument_id=usdcnh_id,
            dates=ordered_dates,
            clock=clock,
            value_col="close",
        )
        breadth_map = (
            dict(breadth_override)
            if breadth_override is not None
            else _compute_causal_breadth_series(
                self._lake,
                start_date=start_date,
                end_date=end_date,
                clock=clock,
                ma_window=self._cfg.breadth_ma_window,
                min_samples=self._cfg.breadth_min_samples,
            )
        )

        # Build strictly causal rolling ERP history.
        erp_history: list[float] = []
        erp_pctile_by_date: dict[date, float] = {}
        erp_by_date: dict[date, float] = {}
        for day in all_dates:
            pe = pe_map.get(day)
            cn = cn10y_map.get(day)
            if pe is not None and pe > _ZERO_TOL and cn is not None:
                erp_val = (1.0 / pe) - cn
                erp_by_date[day] = erp_val
                erp_history.append(erp_val)
                win = erp_history[-self._cfg.erp_lookback_days :]
                if len(win) >= _ERP_MIN_HISTORY:
                    less_or_eq = sum(1 for v in win if v <= erp_val + _ZERO_TOL)
                    erp_pctile_by_date[day] = less_or_eq / float(len(win))

        out: dict[date, MacroRegimeSnapshot] = {}
        for day in ordered_dates:
            out[day] = _classify_day(
                _MacroDayInputs(
                    day=day,
                    breadth_pct=breadth_map.get(day),
                    cgb_10y=cn10y_map.get(day),
                    us_10y=us10y_map.get(day),
                    pe_ttm=pe_map.get(day),
                    erp=erp_by_date.get(day),
                    erp_pctile=erp_pctile_by_date.get(day),
                    dxy_close=dxy_map.get(day),
                    usdcnh_close=usdcnh_map.get(day),
                ),
                self._cfg,
            )
        return out

    def evaluate_date(
        self,
        *,
        trade_date: date,
        clock: QueryClock,
        breadth_override: Mapping[date, float] | None = None,
    ) -> MacroRegimeSnapshot | None:
        """Evaluate causal macro regime snapshot for a single ``trade_date``."""
        res = self.evaluate_series(
            dates=(trade_date,),
            clock=clock,
            breadth_override=breadth_override,
        )
        return res.get(trade_date)
