"""Adjacent, observable session returns shared by portfolio risk estimators."""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

import numpy as np

from ditto_risk.errors import RiskContractError

__all__ = [
    "BenchmarkBeta",
    "aligned_holding_returns",
    "estimate_benchmark_betas",
    "return_maps",
]

_MIN_BETA_OBSERVATIONS: Final[int] = 10
_BETA_VAR_TOL: Final[float] = 1e-12


def return_maps(
    series: Sequence[Sequence[tuple[date, float]]],
    window_days: int,
    sessions: Sequence[date] | None = None,
) -> list[dict[date, float]]:
    """Use a common date axis. A missing close invalidates both adjacent moves."""
    if window_days < 1:
        raise RiskContractError("window_days must be positive")
    axis = (
        set(sessions)
        if sessions is not None
        else {d for rows in series for d, _ in rows}
    )
    dates = sorted(axis)[-(window_days + 1) :]
    result: list[dict[date, float]] = []
    for rows in series:
        prices = dict(rows)
        returns: dict[date, float] = {}
        for start, end in itertools.pairwise(dates):
            prev, px = prices.get(start), prices.get(end)
            if prev is None or px is None or min(prev, px) <= 0:
                continue
            if not math.isfinite(prev) or not math.isfinite(px):
                continue
            move = px / prev - 1.0
            if math.isfinite(move):
                returns[end] = move
        result.append(returns)
    return result


def aligned_holding_returns(
    instrument_ids: Sequence[int],
    closes: Mapping[int, Sequence[tuple[date, float]]],
    window_days: int,
    sessions: Sequence[date] | None = None,
) -> dict[date, tuple[float, ...]]:
    """Complete returns in instrument order, without backfilling missed dates."""
    if not instrument_ids:
        return {}
    returns = return_maps(
        [closes.get(iid, ()) for iid in instrument_ids], window_days, sessions
    )
    dates = set.intersection(*(set(row) for row in returns))
    return {day: tuple(row[day] for row in returns) for day in sorted(dates)}


@dataclass(frozen=True, slots=True)
class BenchmarkBeta:
    instrument_id: int
    overlap_days: int
    value: float | None
    reason: (
        Literal["missing_benchmark", "insufficient_overlap", "flat_benchmark"] | None
    )
    ticker: str | None = None
    min_days: int = _MIN_BETA_OBSERVATIONS

    def __post_init__(self) -> None:
        if (self.value is None) == (self.reason is None) or (
            self.value is not None
            and (not math.isfinite(self.value) or self.overlap_days < self.min_days)
        ):
            raise RiskContractError("Invalid benchmark beta observation")


def estimate_benchmark_betas(
    *,
    instrument_ids: Sequence[int],
    closes: Mapping[int, Sequence[tuple[date, float]]],
    benchmark: Sequence[tuple[date, float]],
    window_days: int,
    sessions: Sequence[date] | None = None,
    tickers: Mapping[int, str] | None = None,
) -> tuple[BenchmarkBeta, ...]:
    market, *assets = return_maps(
        [benchmark, *(closes.get(i, ()) for i in instrument_ids)], window_days, sessions
    )
    results: list[BenchmarkBeta] = []
    for iid, asset in zip(instrument_ids, assets, strict=True):
        dates = sorted(asset.keys() & market.keys())
        n = len(dates)
        ticker = tickers.get(iid) if tickers else None
        if not market:
            results.append(BenchmarkBeta(iid, n, None, "missing_benchmark", ticker))
        elif n < _MIN_BETA_OBSERVATIONS:
            results.append(BenchmarkBeta(iid, n, None, "insufficient_overlap", ticker))
        else:
            xs = np.array([market[d] for d in dates], dtype=np.float64)
            ys = np.array([asset[d] for d in dates], dtype=np.float64)
            xs -= xs.mean()
            ys -= ys.mean()
            variance = float(xs @ xs)
            if variance <= _BETA_VAR_TOL:
                results.append(BenchmarkBeta(iid, n, None, "flat_benchmark", ticker))
            else:
                beta = max(0.2, min(2.5, float(xs @ ys) / variance))
                results.append(BenchmarkBeta(iid, n, beta, None, ticker))
    return tuple(results)
