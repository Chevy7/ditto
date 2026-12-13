"""Rolling 20d/60d/252d Rank IC & decay health light for Active strategy factors."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

__all__ = [
    "FactorDailyIcPoint",
    "FactorHealthLight",
    "FactorHealthStatus",
    "compute_factor_ic_health",
]

type FactorHealthStatus = Literal[
    "healthy",
    "degrading",
    "broken",
    "insufficient_history",
]


@dataclass(frozen=True, slots=True)
class FactorDailyIcPoint:
    """One dated cross-sectional Rank IC observation."""

    trade_date: date
    rank_ic: float


@dataclass(frozen=True, slots=True)
class FactorHealthLight:
    """Rolling IC, ICIR, 60d/252d decay ratio, and discrete health status."""

    strategy_id: str
    factor_name: str
    as_of_date: date
    sample_count: int
    rolling_ic_20d: float | None
    rolling_ic_60d: float | None
    rolling_ic_252d: float | None
    icir_60d: float | None
    decay_ratio_60d_vs_252d: float | None
    status: FactorHealthStatus


_MIN_STD_SAMPLES = 2
_WINDOW_20D = 20
_WINDOW_60D = 60
_WINDOW_252D = 252
_ZERO_TOL = 1e-12
_BROKEN_IC20_THRESHOLD = -0.02
_BROKEN_IC60_CAP = 0.01
_DEGRADING_DECAY_RATIO = 0.5
_DEGRADING_ICIR_60D = 0.3


def _mean(values: Sequence[float]) -> float:
    return sum(values) / float(len(values))


def _sample_std(values: Sequence[float]) -> float:
    n = len(values)
    if n < _MIN_STD_SAMPLES:
        return 0.0
    mu = _mean(values)
    var = sum((v - mu) ** 2 for v in values) / float(n - 1)
    return math.sqrt(max(var, 0.0))


def compute_factor_ic_health(
    *,
    strategy_id: str,
    factor_name: str,
    daily_ic: Sequence[FactorDailyIcPoint],
    as_of_date: date,
) -> FactorHealthLight:
    """
    Compute PIT-safe rolling 20d/60d/252d Rank IC, 60d ICIR & decay health light.

    Strictly excludes any IC point with ``trade_date > as_of_date``.
    """
    visible = sorted(
        (
            p
            for p in daily_ic
            if p.trade_date <= as_of_date and math.isfinite(p.rank_ic)
        ),
        key=lambda p: p.trade_date,
    )
    vals = [p.rank_ic for p in visible]
    n = len(vals)
    if n < _WINDOW_20D:
        return FactorHealthLight(
            strategy_id=strategy_id,
            factor_name=factor_name,
            as_of_date=as_of_date,
            sample_count=n,
            rolling_ic_20d=_mean(vals) if n > 0 else None,
            rolling_ic_60d=None,
            rolling_ic_252d=None,
            icir_60d=None,
            decay_ratio_60d_vs_252d=None,
            status="insufficient_history",
        )

    w20 = vals[-_WINDOW_20D:]
    w60 = vals[-_WINDOW_60D:] if n >= _WINDOW_60D else vals
    w252 = vals[-_WINDOW_252D:] if n >= _WINDOW_252D else vals

    ic_20 = _mean(w20)
    ic_60 = _mean(w60)
    ic_252 = _mean(w252)
    std_60 = _sample_std(w60)
    icir_60 = (
        (ic_60 / std_60)
        if std_60 > _ZERO_TOL
        else (0.0 if abs(ic_60) < _ZERO_TOL else math.copysign(10.0, ic_60))
    )
    decay_ratio = (ic_60 / ic_252) if abs(ic_252) > _ZERO_TOL else None

    status: FactorHealthStatus
    if ic_60 <= 0.0 or (ic_20 < _BROKEN_IC20_THRESHOLD and ic_60 < _BROKEN_IC60_CAP):
        status = "broken"
    elif (
        decay_ratio is not None
        and ic_252 > 0.0
        and decay_ratio < _DEGRADING_DECAY_RATIO
    ) or icir_60 < _DEGRADING_ICIR_60D:
        status = "degrading"
    else:
        status = "healthy"

    return FactorHealthLight(
        strategy_id=strategy_id,
        factor_name=factor_name,
        as_of_date=as_of_date,
        sample_count=n,
        rolling_ic_20d=ic_20,
        rolling_ic_60d=ic_60,
        rolling_ic_252d=ic_252,
        icir_60d=icir_60,
        decay_ratio_60d_vs_252d=decay_ratio,
        status=status,
    )
