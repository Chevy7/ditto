"""Independent hand-calculated ground-truth tests for all 13 Batch 1B-1 math fixes."""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.errors import EvaluationError
from ditto_features.evaluation.evaluator._helpers import (
    compute_quantile_annual_returns,
    estimate_avg_turnover,
)
from ditto_features.evaluation.evaluator._orchestrator import (
    EvaluationConfig,
    FactorEvaluator,
)
from ditto_features.evaluation.metrics.ic_report import ic_momentum, regime_adjusted_ic
from ditto_features.evaluation.metrics.orthogonalization import orthogonalize
from ditto_features.evaluation.metrics.portfolio import (
    long_short_returns,
    turnover,
    turnover_adjusted_ir,
)
from ditto_features.evaluation.metrics.tail_risk import (
    grinold_kahn_ir,
    tail_risk_metrics,
)
from ditto_features.evaluation.series import ls_nav_series, quantile_nav_series
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_features.factors.factor_registry import ALL_FACTOR_SPECS


def _make_spec(expr: str, spec_id: str = "math_check") -> DerivedSpec:
    return DerivedSpec(
        id=spec_id,
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.DERIVE,
        expression=expr,
    )


def _compile_and_eval(expr: str, df: pl.DataFrame) -> pl.Series:
    compiler = ExpressionCompiler()
    compiled = compiler.compile(_make_spec(expr))
    out = compiled.evaluate(df, output="out")
    return out["out"]


@pytest.mark.unit
class TestBatch1B1All13MathFixes:
    """Analytical ground-truth verification of all 13 B4 mathematical fixes."""

    def test_01_vol_ratio_unannualized_no_sqrt252_mismatch(self) -> None:
        """#1: vol_ratio = ts_std(returns_1, 20) / ts_std(returns_1, 60)."""
        spec = ALL_FACTOR_SPECS["vol_ratio"]
        assert "sqrt" not in spec.expression
        rng = np.random.default_rng(7)
        # Constant alternating +/-1% return -> identical 20d/60d std up to Bessel factor
        rets = [0.01 if i % 2 == 0 else -0.01 for i in range(65)]
        df = pl.DataFrame(
            {
                "instrument_id": [1] * 65,
                "trade_date": [date(2025, 1, 1) + timedelta(days=i) for i in range(65)],
                "returns_1": rets,
            }
        )
        vals = _compile_and_eval(spec.expression, df).drop_nulls()
        # Analytical Bessel ratio for +/-0.01: sqrt(20/19) / sqrt(60/59) = sqrt(59/57)
        assert vals[-1] == pytest.approx(math.sqrt(59.0 / 57.0), rel=1e-12)
        _ = rng

    def test_02_rsi_bounded_0_to_100_and_zero_loss_safe(self) -> None:
        """#2: rsi_6 & rsi_14 use avg_gain / (avg_gain + avg_loss) in [0, 100]."""
        spec = ALL_FACTOR_SPECS["rsi_6"]
        # Case A: all positive returns -> RSI == 100.0 (no division by zero)
        # Case B: all negative returns -> RSI == 0.0 (no -inf!)
        # Case C: all zero returns -> RSI == 50.0
        # Case D: 4 gains (+0.02) and 2 losses (-0.01) -> G=0.08/6, L=0.02/6 -> 80.0
        df = pl.DataFrame(
            {
                "instrument_id": [1] * 6 + [2] * 6 + [3] * 6 + [4] * 6,
                "trade_date": [date(2025, 1, 1) + timedelta(days=i) for i in range(6)]
                * 4,
                "returns_1": (
                    [0.01] * 6
                    + [-0.01] * 6
                    + [0.0] * 6
                    + [0.02, 0.02, 0.02, 0.02, -0.01, -0.01]
                ),
            }
        )
        out = _compile_and_eval(spec.expression, df)
        # Last row of each instrument (index 5, 11, 17, 23)
        assert out[5] == pytest.approx(100.0)
        assert out[11] == pytest.approx(0.0)
        assert out[17] == pytest.approx(50.0)
        assert out[23] == pytest.approx(80.0)

    def test_02b_rsi_null_propagation_no_synthetic_50_on_missing_returns(self) -> None:
        """#14: rsi_6 & rsi_14 propagate NULLs instead of coercing to 0.0 -> 50.0."""
        for window in (6, 14):
            spec = ALL_FACTOR_SPECS[f"rsi_{window}"]

            # (a) All-None returns must emit None everywhere (never synthetic 50.0)
            n_all_null = window + 4
            all_null_df = pl.DataFrame(
                {
                    "instrument_id": [1] * n_all_null,
                    "trade_date": [
                        date(2025, 1, 1) + timedelta(days=i) for i in range(n_all_null)
                    ],
                    "returns_1": pl.Series([None] * n_all_null, dtype=pl.Float64),
                }
            )
            all_null_out = _compile_and_eval(spec.expression, all_null_df)
            assert all_null_out.null_count() == n_all_null

            # (b) Leading None: bar (window - 1) has only (window - 1) valid
            # returns -> None; bar (window) has window valid returns -> RSI.
            valid_tail = [0.02] * (window - 2) + [-0.01, -0.01]
            leading_null_rets: list[float | None] = [None, *valid_tail]
            leading_df = pl.DataFrame(
                {
                    "instrument_id": [1] * len(leading_null_rets),
                    "trade_date": [
                        date(2025, 1, 1) + timedelta(days=i)
                        for i in range(len(leading_null_rets))
                    ],
                    "returns_1": pl.Series(leading_null_rets, dtype=pl.Float64),
                }
            )
            leading_out = _compile_and_eval(spec.expression, leading_df)
            assert leading_out[window - 1] is None
            expected_rsi = 100.0 * (0.02 * (window - 2)) / (0.02 * (window - 2) + 0.02)
            assert leading_out[window] == pytest.approx(expected_rsi)

            # (c) Valid constant 0.0 returns -> 50.0; valid all-positive -> exact 100.0
            valid_df = pl.DataFrame(
                {
                    "instrument_id": [1] * window + [2] * window,
                    "trade_date": [
                        date(2025, 1, 1) + timedelta(days=i) for i in range(window)
                    ]
                    * 2,
                    "returns_1": [0.0] * window + [0.09] * window,
                }
            )
            valid_out = _compile_and_eval(spec.expression, valid_df)
            assert valid_out[window - 1] == pytest.approx(50.0)
            assert valid_out[2 * window - 1] == 100.0

    def test_03_overnight_vol_uses_prev_close_not_same_day_close(self) -> None:
        """#3: overnight_vol uses open / ts_delay(close, 1) - 1, not open / close."""
        spec = ALL_FACTOR_SPECS["overnight_vol"]
        assert "ts_delay(market.close, 1)" in spec.expression
        # Construct prices where open[t] == close[t-1] (ZERO overnight gap!),
        # while intraday close[t] moves wildly from open[t].
        # True overnight_vol MUST be 0.0 (old open/close bug gave huge positive vol!).
        n = 25
        opens: list[float] = [100.0]
        closes: list[float] = [100.0]
        for i in range(1, n):
            opens.append(closes[-1])  # zero overnight jump!
            closes.append(opens[-1] * (1.05 if i % 2 == 0 else 0.95))
        df = pl.DataFrame(
            {
                "instrument_id": [1] * n,
                "trade_date": [date(2025, 1, 1) + timedelta(days=i) for i in range(n)],
                "market.open": opens,
                "market.close": closes,
            }
        )
        val = _compile_and_eval(spec.expression, df)[-1]
        assert val == pytest.approx(0.0, abs=1e-12)

    def test_04_nine_quarterly_growth_quality_factors_read_financial_ttm(self) -> None:
        """#4: 9 growth/quality factors read PIT financial_ttm quarterly columns."""
        expected_cols = {
            "delta_roe": "fundamentals.roe_delta_yoy",
            "roe_stability": "fundamentals.roe_stability_8q",
            "operating_leverage": "fundamentals.operating_leverage_yoy",
            "earnings_smoothness": "fundamentals.earnings_smoothness_8q",
            "revenue_growth": "fundamentals.revenue_yoy_q",
            "net_profit_growth": "fundamentals.net_profit_yoy_q",
            "op_profit_growth": "fundamentals.op_profit_yoy_q",
            "growth_stability": "fundamentals.growth_stability_8q",
            "earnings_growth": "fundamentals.eps_yoy_q",
        }
        for factor_id, col in expected_cols.items():
            spec = ALL_FACTOR_SPECS[factor_id]
            assert spec.expression == col
            assert spec.dependencies == (col,)

    def test_05_value_factors_inverted_so_higher_means_cheaper(self) -> None:
        """#5: value_ps/pcf/evebitda and ev_to_sales are yields (higher = cheaper)."""
        df = pl.DataFrame(
            {
                "instrument_id": [
                    1,
                    2,
                ],  # 1 is cheap (close=10), 2 is expensive (close=100)
                "trade_date": [date(2025, 1, 2), date(2025, 1, 2)],
                "market.close": [10.0, 100.0],
                "fundamentals.rvps": [5.0, 5.0],
                "fundamentals.total_shares": [10.0, 10.0],
                "fundamentals.ocf_ttm": [20.0, 20.0],
                "fundamentals.total_debt": [10.0, 10.0],
                "fundamentals.cash": [10.0, 10.0],
                "fundamentals.ebitda": [25.0, 25.0],
                "fundamentals.revenue_ttm": [50.0, 50.0],
            }
        )
        # Stock 1: mcap=100, EV=100 -> ps=0.5, pcf=0.2, evebitda=0.25, ev_to_sales=0.5
        # Stock 2: mcap=1000, EV=1000 -> 10x smaller
        assert _compile_and_eval(
            ALL_FACTOR_SPECS["value_ps"].expression, df
        ).to_list() == pytest.approx([0.5, 0.05])
        assert _compile_and_eval(
            ALL_FACTOR_SPECS["value_pcf"].expression, df
        ).to_list() == pytest.approx([0.2, 0.02])
        assert _compile_and_eval(
            ALL_FACTOR_SPECS["value_evebitda"].expression, df
        ).to_list() == pytest.approx([0.25, 0.025])
        assert _compile_and_eval(
            ALL_FACTOR_SPECS["ev_to_sales"].expression, df
        ).to_list() == pytest.approx([0.5, 0.05])

    def test_06_turnover_uses_real_weights_with_full_join(self) -> None:
        """#6: turnover() uses full join; estimate_avg_turnover uses real weights."""
        d2 = date(2025, 1, 3)
        # Full swap: prev inst 1 (w=1.0), curr inst 2 (w=1.0) -> 0.5*(1+1) = 1.0
        tv = turnover(
            pl.DataFrame({"trade_date": [d2], "instrument_id": [2], "weight": [1.0]}),
            pl.DataFrame({"trade_date": [d2], "instrument_id": [1], "weight": [1.0]}),
        )
        assert tv["turnover_two_way"][0] == pytest.approx(1.0)

        # Stable factor ranking across 3 dates -> 0.0 turnover
        d1, d3 = date(2025, 1, 2), date(2025, 1, 6)
        stable_factor = pl.DataFrame(
            {
                "trade_date": [d1] * 4 + [d2] * 4 + [d3] * 4,
                "instrument_id": [1, 2, 3, 4] * 3,
                "value": [1.0, 2.0, 3.0, 4.0] * 3,
            }
        )
        assert estimate_avg_turnover(stable_factor, n_quantiles=2) == pytest.approx(0.0)

        # Complete flip on day 2 -> 1.0 turnover
        flip_factor = pl.DataFrame(
            {
                "trade_date": [d1] * 4 + [d2] * 4,
                "instrument_id": [1, 2, 3, 4] * 2,
                "value": [1.0, 2.0, 3.0, 4.0, 4.0, 3.0, 2.0, 1.0],
            }
        )
        assert estimate_avg_turnover(flip_factor, n_quantiles=2) == pytest.approx(1.0)

    def test_06b_turnover_respects_rebalance_freq_cadence_on_slowly_drifting_factor(
        self,
    ) -> None:
        """#15: rebalance_freq=20 measures 20-day rebalance turnover, not 1-day."""
        n_dates = 60
        n_inst = 80  # 40 per half for n_quantiles=2
        dates = [date(2025, 1, 2) + timedelta(days=i) for i in range(n_dates)]
        # Cyclic slow drift: 1 instrument shifts per day ->
        # 1-day turnover = 1/40 = 0.025, 20-day turnover = 20/40 = 0.50.
        factor_rows = [
            (d, inst, float((inst + t) % n_inst))
            for t, d in enumerate(dates)
            for inst in range(n_inst)
        ]
        factor_df = pl.DataFrame(
            factor_rows,
            schema=["trade_date", "instrument_id", "value"],
            orient="row",
        )

        tv_1d = estimate_avg_turnover(factor_df, n_quantiles=2, rebalance_freq=1)
        tv_20d = estimate_avg_turnover(factor_df, n_quantiles=2, rebalance_freq=20)
        assert tv_1d == pytest.approx(1.0 / 40.0)
        assert tv_20d == pytest.approx(20.0 / 40.0)

        with pytest.raises(ValueError, match="rebalance_freq"):
            estimate_avg_turnover(factor_df, n_quantiles=2, rebalance_freq=0)

        # End-to-end evaluator: annualized turnover & net return use 20-day cadence
        class _ConstantFR:
            def compute(
                self,
                asset_class: str,
                start: str,
                end: str,
                holding_period: int = 5,
                adj: str = "none",
            ) -> pl.DataFrame:
                _ = (asset_class, start, end, holding_period, adj)
                rows = [
                    (
                        d,
                        inst,
                        0.02 if ((inst + t) % n_inst) >= n_inst // 2 else 0.0,
                    )
                    for t, d in enumerate(dates)
                    for inst in range(n_inst)
                ]
                return pl.DataFrame(
                    rows,
                    schema=["trade_date", "instrument_id", "forward_return"],
                    orient="row",
                )

        evaluator = FactorEvaluator(forward_return_provider=_ConstantFR())
        report = evaluator.evaluate(
            factor_df,
            EvaluationConfig(
                holding_period=5,
                n_quantiles=2,
                rebalance_freq=20,
                cost_bps=20.0,
                periods_per_year=244,
            ),
        )
        assert report.avg_turnover == pytest.approx(0.50)
        expected_annual_tv = 0.50 * (244.0 / 20.0)
        expected_net = report.long_short.annual_return - (
            expected_annual_tv * 20.0 / 10_000.0
        )
        assert report.net_return_after_cost == pytest.approx(expected_net)

    def test_07_and_08_net_return_and_holding_period_normalized(
        self,
    ) -> None:
        """#7 & #8: H=5 returns normalized by 244/H; gross_return not divided by 100."""
        dates = [date(2025, 1, 2) + timedelta(days=i) for i in range(10)]
        # Constant H=5 return of +5% on Q5, 0% on Q1 -> +1%/day -> 244% ann (2.44)
        q_ret = pl.DataFrame(
            {
                "trade_date": dates * 2,
                "quantile": [1] * 10 + [5] * 10,
                "mean_return": [0.0] * 10 + [0.05] * 10,
                "count": [5] * 20,
                "expected_count": [5] * 20,
            }
        )
        # Holding period H=5 -> annual return = 0.05 * (244 / 5) = 2.44 (NOT 12.20!)
        ls = long_short_returns(q_ret, periods_per_year=244, holding_period=5)
        assert ls.annual_return == pytest.approx(0.05 * (244.0 / 5.0))

        q_ann = compute_quantile_annual_returns(
            q_ret, periods_per_year=244, holding_period=5
        )
        assert q_ann[5] == pytest.approx(0.05 * (244.0 / 5.0))

        # Overlapping NAV for H=5 of R_5=0.05 uses step 0.05/5=0.01 -> (1.01)^10
        nav = ls_nav_series(q_ret, top_quantile=5, bottom_quantile=1, holding_period=5)
        assert nav["ls_nav"][-1] == pytest.approx(1.01**10)
        qnav = quantile_nav_series(q_ret, n_quantiles=5, holding_period=5)
        assert qnav["q_5"][-1] == pytest.approx(1.01**10)

        # End-to-end evaluator: verify net_return_after_cost is NOT shrunk by 100x!
        class _StubFR:
            def compute(
                self,
                *,
                asset_class: str,
                start: str,
                end: str,
                holding_period: int,
                adj: str,
            ) -> pl.DataFrame:
                _ = (asset_class, start, end, holding_period, adj)
                rows = []
                for d in dates:
                    for inst in range(1, 11):
                        # Perfect monotonic factor -> Q5 (+0.05), Q1 (0.00)
                        ret = 0.05 if inst >= 9 else (0.0 if inst <= 2 else 0.025)
                        rows.append((d, inst, ret))
                return pl.DataFrame(
                    rows,
                    schema=["trade_date", "instrument_id", "forward_return"],
                    orient="row",
                )

        factor_rows = [(d, inst, float(inst)) for d in dates for inst in range(1, 11)]
        factor_df = pl.DataFrame(
            factor_rows, schema=["trade_date", "instrument_id", "value"], orient="row"
        )
        evaluator = FactorEvaluator(forward_return_provider=_StubFR())  # ty: ignore[invalid-argument-type]
        report = evaluator.evaluate(
            factor_df,
            EvaluationConfig(
                holding_period=5, n_quantiles=5, cost_bps=20.0, rebalance_freq=5
            ),
        )
        # Zero turnover (stable ranks) => net_return_after_cost == annual_return == 2.44
        assert report.avg_turnover == pytest.approx(0.0)
        assert report.long_short.annual_return == pytest.approx(2.44)
        assert report.net_return_after_cost == pytest.approx(2.44)

    def test_09_kurtosis_no_double_minus_3_and_exogenous_regime_ic(self) -> None:
        """#9a: normal excess kurtosis ~ 0; #9b: regime_adjusted_ic needs regimes."""
        rng = np.random.default_rng(123)
        normal_s = pl.Series("r", rng.normal(0.0, 0.01, size=50_000))
        tr = tail_risk_metrics(normal_s)
        assert abs(tr.kurtosis) < 0.1  # Fisher excess kurtosis ~ 0.0, NOT -3.0!

        dates = [date(2025, 1, 2) + timedelta(days=i) for i in range(40)]
        ic_df = pl.DataFrame({"trade_date": dates, "ic": [0.05] * 20 + [-0.02] * 20})
        # Must fail closed without external regime source
        with pytest.raises(EvaluationError):
            regime_adjusted_ic(ic_df)

        # Explicit external macro regime split (bull vs bear)
        regime_df = pl.DataFrame(
            {"trade_date": dates, "regime": ["bull"] * 20 + ["bear"] * 20}
        )
        res = regime_adjusted_ic(ic_df, regime_df=regime_df)
        assert set(res.regimes.keys()) == {"bull", "bear"}
        assert res.regimes["bull"].mean == pytest.approx(0.05)
        assert res.regimes["bear"].mean == pytest.approx(-0.02)

        # Noiseless positive linear trend has p_value == 0.0 (not 1.0!)
        trend_df = pl.DataFrame(
            {"trade_date": dates, "ic": [0.001 * i for i in range(40)]}
        )
        slope, p_val = ic_momentum(trend_df)
        assert slope == pytest.approx(0.001)
        assert p_val == pytest.approx(0.0)

    def test_10_orthogonalize_sequential_and_symmetric_k_ge_2_exact(self) -> None:
        """#10: K=2 controls yield exact N rows & zero corr to BOTH controls."""
        rng = np.random.default_rng(99)
        n = 50
        dt = date(2025, 3, 3)
        eids = list(range(1, n + 1))
        f1 = rng.normal(5.0, 2.0, n)  # non-zero mean tests intercept handling!
        f2 = 0.6 * f1 + rng.normal(-3.0, 1.5, n)  # correlated controls!
        pure_alpha = rng.normal(0.0, 1.0, n)
        y = 10.0 + 2.0 * f1 - 1.5 * f2 + pure_alpha

        target = pl.DataFrame(
            {"trade_date": [dt] * n, "instrument_id": eids, "value": y}
        )
        factors = pl.concat(
            [
                pl.DataFrame(
                    {
                        "trade_date": [dt] * n,
                        "instrument_id": eids,
                        "value": f1,
                        "factor_name": ["size"] * n,
                    }
                ),
                pl.DataFrame(
                    {
                        "trade_date": [dt] * n,
                        "instrument_id": eids,
                        "value": f2,
                        "factor_name": ["beta"] * n,
                    }
                ),
            ]
        )

        for method in ("sequential", "symmetric"):
            out = orthogonalize(target, factors, method=method, min_cross_section=30)
            assert out.height == n  # Strictly 1 row per entity!
            res = out["orthogonalized_value"].to_numpy()
            assert abs(float(np.mean(res))) < 1e-10
            assert abs(float(np.corrcoef(res, f1)[0, 1])) < 1e-10
            assert abs(float(np.corrcoef(res, f2)[0, 1])) < 1e-10

    def test_11_expression_engine_symmetric_window_namespace_252_and_vectorized(
        self,
    ) -> None:
        """#11: symmetric window, lookback 252, dataset.col namespace, vectorized."""
        compiler = ExpressionCompiler()
        # 252-day lookback must compile cleanly (previously E044 because 252+1 > 252!)
        spec_252 = _make_spec("ts_mean(market.close, 252)", spec_id="ma252")
        compiled_252 = compiler.compile(spec_252)
        assert compiled_252.analysis.lookback == 252

        # Namespace preservation: market.close / benchmark.close must not collide!
        df = pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 1],
                "trade_date": [date(2025, 1, 1) + timedelta(days=i) for i in range(4)],
                "market.close": [10.0, 20.0, 30.0, 40.0],
                "benchmark.close": [100.0, 100.0, 100.0, 100.0],
            }
        )
        ratio = _compile_and_eval("market.close / benchmark.close", df).to_list()
        assert ratio == pytest.approx([0.1, 0.2, 0.3, 0.4])

        # Symmetric rolling [T-2, T]: ts_mean([10,20,30,40], 3) = [None, None, 20, 30]
        ma3 = _compile_and_eval("ts_mean(market.close, 3)", df).to_list()
        assert ma3[:2] == [None, None]
        assert ma3[2:] == pytest.approx([20.0, 30.0])

        # Vectorized ts_decay_linear([10,20,30,40], 3): 140/6, 200/6
        wma = _compile_and_eval("ts_decay_linear(market.close, 3)", df).to_list()
        assert wma[:2] == [None, None]
        assert wma[2:] == pytest.approx([140.0 / 6.0, 200.0 / 6.0])

        # Vectorized ts_argmax/argmin on [10,50,20,40] w=3 -> [N,N,1,0] / [N,N,0,1]
        df2 = df.with_columns(pl.Series("market.close", [10.0, 50.0, 20.0, 40.0]))
        assert _compile_and_eval("ts_argmax(market.close, 3)", df2).to_list() == [
            None,
            None,
            1,
            0,
        ]
        assert _compile_and_eval("ts_argmin(market.close, 3)", df2).to_list() == [
            None,
            None,
            0,
            1,
        ]

    def test_12_grinold_kahn_ir_uses_mean_ic_annual_breadth_and_rebalance_decay(
        self,
    ) -> None:
        """#12: GK IR uses mean_ic, shrinks with positive rho and rebalance_freq."""
        # Zero autocorrelation -> exact mean_ic * sqrt(breadth)
        ir_zero = grinold_kahn_ir(
            mean_ic=0.05,
            ic_std=0.01,
            ic_autocorr_lag1=0.0,
            breadth=100.0,
            rebalance_freq=5,
        )
        assert ir_zero == pytest.approx(0.05 * math.sqrt(100.0))

        # Independent of ic_std (uses mean_ic, NOT mean_ic / ic_std!)
        ir_diff_std = grinold_kahn_ir(
            mean_ic=0.05,
            ic_std=0.20,
            ic_autocorr_lag1=0.0,
            breadth=100.0,
            rebalance_freq=5,
        )
        assert ir_diff_std == pytest.approx(ir_zero)

        # Positive autocorrelation strictly shrinks IR (old cos(pi/244) inflated it)
        ir_pos_rho = grinold_kahn_ir(
            mean_ic=0.05,
            ic_std=0.05,
            ic_autocorr_lag1=0.8,
            breadth=100.0,
            rebalance_freq=1,
        )
        assert ir_pos_rho == pytest.approx(
            0.05 * math.sqrt(100.0 * (1 - 0.8) / (1 + 0.8))
        )
        assert ir_pos_rho < ir_zero

        # Longer rebalance_freq reduces rho^R serial correlation across rebalances
        ir_rebal_5 = grinold_kahn_ir(
            mean_ic=0.05,
            ic_std=0.05,
            ic_autocorr_lag1=0.8,
            breadth=100.0,
            rebalance_freq=5,
        )
        rho5 = 0.8**5
        assert ir_rebal_5 == pytest.approx(
            0.05 * math.sqrt(100.0 * (1 - rho5) / (1 + rho5))
        )

        # turnover_adjusted_ir also shrinks under positive autocorrelation
        assert turnover_adjusted_ir(0.05, 0.7, rebalance_freq=5) < turnover_adjusted_ir(
            0.05, 0.0, rebalance_freq=5
        )

    def test_13_cs_winsorize_accepts_float_sigma_and_quantile_floats(self) -> None:
        """#13: cs_winsorize supports float sigma (2.5) and quantile (0.01, 0.99)."""
        dt = date(2025, 1, 2)
        vals = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 100.0]
        df = pl.DataFrame(
            {"instrument_id": list(range(1, 11)), "trade_date": [dt] * 10, "x": vals}
        )
        w20 = _compile_and_eval("cs_winsorize(x, 2)", df)[-1]
        w25 = _compile_and_eval("cs_winsorize(x, 2.5)", df)[-1]
        # 2.5 MUST NOT be truncated to 2!
        assert w25 > w20
        mean_v = float(np.mean(vals))
        std_v = float(np.std(vals, ddof=1))
        assert w25 == pytest.approx(mean_v + 2.5 * std_v)

        # Quantile mode with fractional bounds (0.01, 0.99) compiles and clips
        wq = _compile_and_eval('cs_winsorize(x, "quantile", 0.01, 0.99)', df)
        assert wq.null_count() == 0

        # Invalid mode raises CompileError (not unhandled IndexError)
        with pytest.raises(ExpressionCompileError):
            _compile_and_eval('cs_winsorize(x, "quantile", 0.05)', df)
