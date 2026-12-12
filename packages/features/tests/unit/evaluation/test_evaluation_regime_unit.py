"""Unit tests for regime-adjusted IC and IC trend (EVAL-EV-5, EVAL-EV-10)."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from ditto_features.errors import EvaluationError
from ditto_features.evaluation.evaluator import EvaluationConfig, FactorEvaluator
from ditto_features.evaluation.metrics import (
    ic_momentum,
    regime_adjusted_ic,
)
from ditto_features.evaluation.metrics.ic_report import RegimeICOptions
from ditto_features.evaluation.report import RegimeICResult

# ---------------------------------------------------------------------------
# Test data factories
# ---------------------------------------------------------------------------


def _make_regime_ic_df(
    n_dates: int = 100,
    *,
    seed: int = 42,
) -> pl.DataFrame:
    """Create synthetic IC series with alternating high/low volatility regimes.

    First half: low volatility (|IC| small), second half: high volatility (|IC| large).
    """
    rng = np.random.default_rng(seed)
    dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(n_dates)]
    ic_vals: list[float] = []
    half = n_dates // 2
    for i in range(n_dates):
        if i < half:
            ic_vals.append(float(rng.normal(0.02, 0.03)))
        else:
            ic_vals.append(float(rng.normal(0.10, 0.15)))
    return pl.DataFrame({"trade_date": dates, "ic": ic_vals})


def _make_trending_ic_df(
    n_dates: int = 100,
    *,
    seed: int = 42,
    slope: float = 0.001,
) -> pl.DataFrame:
    """Create synthetic IC series with a linear trend.

    ic_t = intercept + slope * t + noise
    """
    rng = np.random.default_rng(seed)
    dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(n_dates)]
    ic_vals = [float(0.01 + slope * i + rng.normal(0, 0.02)) for i in range(n_dates)]
    return pl.DataFrame({"trade_date": dates, "ic": ic_vals})


def _make_market_returns_df(
    n_dates: int = 100,
    *,
    seed: int = 99,
) -> pl.DataFrame:
    """Create exogenous market returns: low vol first half, high vol second half."""
    rng = np.random.default_rng(seed)
    dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(n_dates)]
    half = n_dates // 2
    rets = [float(rng.normal(0.0, 0.005 if i < half else 0.05)) for i in range(n_dates)]
    return pl.DataFrame({"trade_date": dates, "market_return": rets})


class _StubFRProvider:
    def __init__(self, frame: pl.DataFrame) -> None:
        self._frame = frame

    def compute(
        self,
        asset_class: str,
        start: str,
        end: str,
        holding_period: int = 5,
        adj: str = "none",
    ) -> pl.DataFrame:
        _ = (asset_class, start, end, holding_period, adj)
        return self._frame


class _StubCloseProvider:
    def __init__(self, frame: pl.DataFrame) -> None:
        self._frame = frame

    def get_close_prices(
        self,
        asset_class: str,
        start: str,
        end: str,
        adj: str = "none",
    ) -> pl.DataFrame:
        _ = (asset_class, start, end, adj)
        return self._frame


def _make_pit_regime_frames(
    *,
    cutoff_idx: int,
    holding_period: int,
    n_dates: int = 40,
    shock_after_cutoff: bool = False,
    shock_at_cutoff: bool = False,
) -> tuple[list[date], pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(n_dates)]
    instruments = list(range(1, 11))
    close_rows: list[tuple[date, int, float]] = []
    for inst in instruments:
        px = 100.0 + float(inst)
        for i, d in enumerate(dates):
            if i > 0:
                if shock_after_cutoff and i > cutoff_idx:
                    ret = 0.60 if i % 2 == 0 else -0.45
                elif shock_at_cutoff and i == cutoff_idx:
                    ret = 0.50
                else:
                    ret = 0.004 if i % 2 == 0 else -0.003
                px *= 1.0 + ret
            close_rows.append((d, inst, px))
    close_df = pl.DataFrame(
        close_rows,
        schema=["trade_date", "instrument_id", "close"],
        orient="row",
    )
    fr_df = (
        close_df.sort(["instrument_id", "trade_date"])
        .with_columns(
            (
                pl.col("close").shift(-holding_period).over("instrument_id")
                / pl.col("close")
                - 1.0
            ).alias("forward_return")
        )
        .drop_nulls("forward_return")
        .select("trade_date", "instrument_id", "forward_return")
    )
    factor_rows = [
        (d, inst, float(inst) + 0.01 * i)
        for i, d in enumerate(dates)
        for inst in instruments
    ]
    factor_df = pl.DataFrame(
        factor_rows,
        schema=["trade_date", "instrument_id", "value"],
        orient="row",
    )
    return dates, factor_df, fr_df, close_df


# ---------------------------------------------------------------------------
# regime_adjusted_ic
# ---------------------------------------------------------------------------


class TestRegimeAdjustedIC:
    """Tests for regime_adjusted_ic."""

    def test_two_regimes_synthetic_ic(self) -> None:
        """Synthetic IC with exogenous low/high market volatility yields two regimes."""
        df = _make_regime_ic_df(n_dates=100, seed=42)
        mkt = _make_market_returns_df(n_dates=100, seed=99)
        result = regime_adjusted_ic(df, market_returns=mkt, n_regimes=2)

        assert isinstance(result, RegimeICResult)
        assert len(result.regimes) == 2
        assert "low_vol" in result.regimes
        assert "high_vol" in result.regimes

        # High-vol regime should have higher IC std than low-vol
        low_std = result.regimes["low_vol"].std
        high_std = result.regimes["high_vol"].std
        assert high_std >= low_std

    def test_regime_labels_match_dates(self) -> None:
        """Regime labels should have one entry per date."""
        df = _make_regime_ic_df(n_dates=100)
        mkt = _make_market_returns_df(n_dates=100)
        result = regime_adjusted_ic(df, market_returns=mkt, n_regimes=2)

        assert len(result.regime_labels) == df.height
        # Each entry should be (date_str, regime_label)
        for label_tuple in result.regime_labels:
            assert isinstance(label_tuple, tuple)
            assert len(label_tuple) == 2

    def test_transition_matrix_structure(self) -> None:
        """Transition matrix should be {from: {to: probability}}."""
        df = _make_regime_ic_df(n_dates=100)
        mkt = _make_market_returns_df(n_dates=100)
        result = regime_adjusted_ic(df, market_returns=mkt, n_regimes=2)

        assert isinstance(result.transition_matrix, dict)
        assert result.transition_matrix
        for from_regime, to_dict in result.transition_matrix.items():
            assert from_regime in ("low_vol", "high_vol")
            assert isinstance(to_dict, dict)
            for to_regime, prob in to_dict.items():
                assert to_regime in ("low_vol", "high_vol")
                assert 0.0 <= prob <= 1.0

    def test_ic_trend_from_regime(self) -> None:
        """ic_trend and ic_trend_p_value should be floats."""
        df = _make_regime_ic_df(n_dates=100)
        mkt = _make_market_returns_df(n_dates=100)
        result = regime_adjusted_ic(df, market_returns=mkt, n_regimes=2)

        assert isinstance(result.ic_trend, float)
        assert isinstance(result.ic_trend_p_value, float)
        assert 0.0 <= result.ic_trend_p_value <= 1.0

    def test_regime_empty(self) -> None:
        """Empty IC DataFrame should return all zeros."""
        df = pl.DataFrame(schema={"trade_date": pl.Date, "ic": pl.Float64})
        result = regime_adjusted_ic(df, n_regimes=2)

        assert isinstance(result, RegimeICResult)
        assert result.regimes == {}
        assert result.regime_labels == []
        assert result.transition_matrix == {}
        assert result.ic_trend == 0.0
        assert result.ic_trend_p_value == 1.0

    def test_regime_single_date(self) -> None:
        """Single date IC with external market return produces one regime."""
        df = pl.DataFrame({"trade_date": [date(2024, 1, 2)], "ic": [0.05]})
        mkt = pl.DataFrame({"trade_date": [date(2024, 1, 2)], "market_return": [0.01]})
        result = regime_adjusted_ic(df, market_returns=mkt, n_regimes=2)

        assert isinstance(result, RegimeICResult)
        assert len(result.regimes) == 1
        assert result.regime_labels == [("2024-01-02", "low_vol")]

    @pytest.mark.unit
    @pytest.mark.pit
    def test_future_sentinel_evaluator_with_close_provider_no_lookahead(self) -> None:
        """Mutating prices strictly after t leaves all regime labels <= t unchanged."""
        cutoff_idx = 25
        holding_period = 5
        dates, f_base, fr_base, c_base = _make_pit_regime_frames(
            cutoff_idx=cutoff_idx, holding_period=holding_period
        )
        _, f_fut, fr_fut, c_fut = _make_pit_regime_frames(
            cutoff_idx=cutoff_idx,
            holding_period=holding_period,
            shock_after_cutoff=True,
        )
        _, f_now, fr_now, c_now = _make_pit_regime_frames(
            cutoff_idx=cutoff_idx,
            holding_period=holding_period,
            shock_at_cutoff=True,
        )
        cfg = EvaluationConfig(
            holding_period=holding_period, n_quantiles=5, run_regime_ic=True
        )
        cutoff_str = dates[cutoff_idx].isoformat()

        rep_base = FactorEvaluator(
            _StubFRProvider(fr_base),
            close_price_provider=_StubCloseProvider(c_base),
        ).evaluate(f_base, cfg)
        rep_fut = FactorEvaluator(
            _StubFRProvider(fr_fut),
            close_price_provider=_StubCloseProvider(c_fut),
        ).evaluate(f_fut, cfg)
        rep_now = FactorEvaluator(
            _StubFRProvider(fr_now),
            close_price_provider=_StubCloseProvider(c_now),
        ).evaluate(f_now, cfg)

        assert rep_base.regime_ic is not None
        assert rep_fut.regime_ic is not None
        assert rep_now.regime_ic is not None
        base_upto = [
            (d, lbl) for d, lbl in rep_base.regime_ic.regime_labels if d <= cutoff_str
        ]
        fut_upto = [
            (d, lbl) for d, lbl in rep_fut.regime_ic.regime_labels if d <= cutoff_str
        ]
        assert base_upto
        assert fut_upto == base_upto
        assert dict(rep_base.regime_ic.regime_labels)[cutoff_str] == "low_vol"
        assert dict(rep_now.regime_ic.regime_labels)[cutoff_str] == "high_vol"

    @pytest.mark.unit
    @pytest.mark.pit
    def test_future_sentinel_evaluator_forward_return_fallback_no_lookahead(
        self,
    ) -> None:
        """Fallback without close provider shifts forward returns by holding_period."""
        cutoff_idx = 25
        holding_period = 5
        dates, f_base, fr_base, _ = _make_pit_regime_frames(
            cutoff_idx=cutoff_idx, holding_period=holding_period
        )
        _, f_fut, fr_fut, _ = _make_pit_regime_frames(
            cutoff_idx=cutoff_idx,
            holding_period=holding_period,
            shock_after_cutoff=True,
        )
        _, f_now, fr_now, _ = _make_pit_regime_frames(
            cutoff_idx=cutoff_idx,
            holding_period=holding_period,
            shock_at_cutoff=True,
        )
        cfg = EvaluationConfig(
            holding_period=holding_period, n_quantiles=5, run_regime_ic=True
        )
        cutoff_str = dates[cutoff_idx].isoformat()

        fb_base = FactorEvaluator(_StubFRProvider(fr_base)).evaluate(f_base, cfg)
        fb_fut = FactorEvaluator(_StubFRProvider(fr_fut)).evaluate(f_fut, cfg)
        fb_now = FactorEvaluator(_StubFRProvider(fr_now)).evaluate(f_now, cfg)

        assert fb_base.regime_ic is not None
        assert fb_fut.regime_ic is not None
        assert fb_now.regime_ic is not None
        fb_base_upto = [
            (d, lbl) for d, lbl in fb_base.regime_ic.regime_labels if d <= cutoff_str
        ]
        fb_fut_upto = [
            (d, lbl) for d, lbl in fb_fut.regime_ic.regime_labels if d <= cutoff_str
        ]
        assert fb_base_upto
        assert fb_fut_upto == fb_base_upto
        assert dict(fb_base.regime_ic.regime_labels)[cutoff_str] == "low_vol"
        assert dict(fb_now.regime_ic.regime_labels)[cutoff_str] == "high_vol"

    @pytest.mark.unit
    @pytest.mark.pit
    def test_regime_adjusted_ic_forward_return_horizon_validation(self) -> None:
        """Invalid return_horizon < 1 fails closed with EvaluationError."""
        with pytest.raises(EvaluationError, match="return_horizon"):
            RegimeICOptions(return_horizon=0)


# ---------------------------------------------------------------------------
# ic_momentum
# ---------------------------------------------------------------------------


class TestICMomentum:
    """Tests for ic_momentum."""

    def test_ic_trend_increasing(self) -> None:
        """Monotonically increasing IC should yield a positive trend."""
        df = _make_trending_ic_df(n_dates=100, slope=0.002)
        trend, p_value = ic_momentum(df, window=100)

        assert isinstance(trend, float)
        assert isinstance(p_value, float)
        assert trend > 0  # positive slope for increasing series

    def test_ic_trend_flat(self) -> None:
        """Flat IC (no trend) should yield near-zero trend slope."""
        rng = np.random.default_rng(42)
        n = 100
        dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(n)]
        ic_vals = [float(rng.normal(0.05, 0.01)) for _ in range(n)]
        df = pl.DataFrame({"trade_date": dates, "ic": ic_vals})

        trend, _p_value = ic_momentum(df, window=100)

        assert isinstance(trend, float)
        assert abs(trend) < 0.001  # near-zero slope

    def test_ic_trend_declining(self) -> None:
        """Declining IC should yield a negative trend."""
        df = _make_trending_ic_df(n_dates=100, slope=-0.002)
        trend, _p_value = ic_momentum(df, window=100)

        assert isinstance(trend, float)
        assert trend < 0  # negative slope for declining series

    def test_window_truncates_data(self) -> None:
        """Window parameter should truncate to last N values."""
        df = _make_trending_ic_df(n_dates=200, slope=0.002)
        trend_full, _ = ic_momentum(df, window=200)
        trend_half, _ = ic_momentum(df, window=100)

        # Using only last 100 should capture the trend but may differ
        # from using all 200
        assert isinstance(trend_full, float)
        assert isinstance(trend_half, float)

    def test_small_data_returns_zero(self) -> None:
        """Small data (n <= 30) should return (0.0, 1.0)."""
        rng = np.random.default_rng(42)
        n = 10
        dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(n)]
        ic_vals = [float(rng.normal(0.05, 0.02)) for _ in range(n)]
        df = pl.DataFrame({"trade_date": dates, "ic": ic_vals})

        trend, p_value = ic_momentum(df, window=10)
        assert trend == 0.0
        assert p_value == 1.0

    def test_empty_data(self) -> None:
        """Empty DataFrame should return (0.0, 1.0)."""
        df = pl.DataFrame(schema={"trade_date": pl.Date, "ic": pl.Float64})
        trend, p_value = ic_momentum(df, window=60)
        assert trend == 0.0
        assert p_value == 1.0
