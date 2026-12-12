"""Unit tests for DSL v2, vectorized ops, LRU compiler, ETF factors, & combiner."""

from __future__ import annotations

import math

import numpy as np
import polars as pl
import pytest
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_features.factors.factor_registry import ALL_FACTOR_SPECS
from ditto_features.factors.validate import validate_factor_specs


def _spec(expression: str, derived_id: str = "factor.dsl_v2_test") -> DerivedSpec:
    return DerivedSpec(
        id=derived_id,
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression=expression,
    )


class TestDSLv2SyntaxAndCompilerCache:
    """Power operator, local bindings, Span diagnostics, and cachebox LRU."""

    def test_right_associative_power_and_unary_precedence(self) -> None:
        compiler = ExpressionCompiler()
        df = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": ["2025-01-02", "2025-01-03"],
                "x": [2.0, 3.0],
            }
        )
        # 2 ^ 3 ^ 2 = 2 ^ (3 ^ 2) = 512; -x ^ 2 = -(x^2)
        compiled_pow = compiler.compile(_spec("2 ^ 3 ^ 2"))
        out_pow = compiled_pow.evaluate(df)["value"].to_list()
        assert out_pow == [512.0, 512.0]

        compiled_neg = compiler.compile(_spec("-x ^ 2"))
        out_neg = compiled_neg.evaluate(df)["value"].to_list()
        assert out_neg == [-4.0, -9.0]

        compiled_neg_exp = compiler.compile(_spec("x ^ -1"))
        out_neg_exp = compiled_neg_exp.evaluate(df)["value"].to_list()
        assert out_neg_exp == pytest.approx([0.5, 1.0 / 3.0])

    def test_local_bindings_materialize_steps_without_leaking_dependencies(
        self,
    ) -> None:
        compiler = ExpressionCompiler()
        expr = (
            "ret = ts_pct_change(eq.close, 1);\n"
            "vol = ts_std(ret, 3);\n"
            "ret / (vol + 1e-12)"
        )
        compiled = compiler.compile(_spec(expr))
        # Local variables 'ret' and 'vol' must not appear in external dependencies
        assert compiled.analysis.dependencies == ("eq.close",)
        assert compiled.analysis.lookback == 4  # 1 + 3

        df = pl.DataFrame(
            {
                "instrument_id": [1] * 5,
                "trade_date": [f"2025-01-0{i}" for i in range(1, 6)],
                "eq.close": [10.0, 11.0, 12.1, 13.0, 14.5],
            }
        )
        out = compiled.evaluate(df)["value"].to_list()
        assert out[0] is None
        assert out[1] is None
        assert out[2] is None
        # Manual truth for row 3 (index 3): rets = [0.1, 0.1, 0.9/12.1]
        rets_3 = [0.1, 0.1, (13.0 / 12.1) - 1.0]
        expected_3 = rets_3[-1] / float(np.std(rets_3, ddof=1))
        assert out[3] == pytest.approx(expected_3, rel=1e-9)

    def test_syntax_error_carries_exact_line_and_column_span(self) -> None:
        compiler = ExpressionCompiler()
        bad_expr = "ret = ts_pct_change(eq.close, 1);\nunknown_op(ret, 5)"
        with pytest.raises(ExpressionCompileError) as exc_info:
            compiler.compile(_spec(bad_expr))
        diag = exc_info.value.diagnostic
        assert diag.span.start.line == 2
        assert diag.span.start.column == 1

    def test_duplicate_binding_and_missing_body_rejected_with_span(self) -> None:
        compiler = ExpressionCompiler()
        with pytest.raises(ExpressionCompileError) as dup_exc:
            compiler.compile(_spec("a = eq.close;\na = eq.open;\na"))
        assert dup_exc.value.diagnostic.span.start.line == 2

        with pytest.raises(ExpressionCompileError) as empty_body_exc:
            compiler.compile(_spec("a = eq.close;"))
        assert empty_body_exc.value.diagnostic.error_code == "E011_UNEXPECTED_TOKEN"

    def test_expression_compiler_uses_cachebox_lru(self) -> None:
        compiler = ExpressionCompiler(max_cache_size=2)
        s1 = _spec("eq.close * 2", "f1")
        s2 = _spec("eq.close * 3", "f2")
        s3 = _spec("eq.close * 4", "f3")

        c1 = compiler.get_or_compile(s1)
        assert compiler.get_or_compile(s1) is c1
        assert compiler.cache_size == 1

        c1_forced = compiler.get_or_compile(s1, force_recompile=True)
        assert c1_forced is not c1

        compiler.get_or_compile(s2)
        compiler.get_or_compile(s3)
        assert compiler.cache_size == 2
        compiler.clear_cache()
        assert compiler.cache_size == 0


class TestDSLv2VectorizedOperators:
    """Hand-computed truth checks for the 6+ new Polars-native operators."""

    def test_ts_slope_and_ts_r2_match_ols_truth(self) -> None:
        compiler = ExpressionCompiler()
        xs = [1.0, 3.0, 5.0, 7.0, 9.0, 11.0, 10.0, 10.0, 10.0, 10.0]
        df = pl.DataFrame(
            {
                "instrument_id": [1] * len(xs),
                "trade_date": [f"2025-01-{i + 1:02d}" for i in range(len(xs))],
                "x": xs,
            }
        )
        slope_out = (
            compiler.compile(_spec("ts_slope(x, 4)")).evaluate(df)["value"].to_list()
        )
        r2_out = compiler.compile(_spec("ts_r2(x, 4)")).evaluate(df)["value"].to_list()

        assert slope_out[:3] == [None, None, None]
        assert r2_out[:3] == [None, None, None]
        # Pure linear ramp [1,3,5,7]: slope=2.0, r2=1.0
        assert slope_out[3] == pytest.approx(2.0, abs=1e-12)
        assert r2_out[3] == pytest.approx(1.0, abs=1e-12)
        # Non-linear window [7,9,11,10]: compare against numpy polyfit/corrcoef
        win = np.array([7.0, 9.0, 11.0, 10.0])
        t = np.arange(4, dtype=float)
        expected_slope = float(np.polyfit(t, win, 1)[0])
        expected_r2 = float(np.corrcoef(t, win)[0, 1] ** 2)
        assert slope_out[6] == pytest.approx(expected_slope, rel=1e-10)
        assert r2_out[6] == pytest.approx(expected_r2, rel=1e-10)
        # Constant window [10,10,10,10]: slope=0.0, r2=0.0 (no NaN)
        assert slope_out[9] == pytest.approx(0.0, abs=1e-12)
        assert r2_out[9] == pytest.approx(0.0, abs=1e-12)

    def test_ts_skew_and_ts_zscore_match_truth_and_guard_zero_std(self) -> None:
        compiler = ExpressionCompiler()
        xs = [1.0, 1.0, 1.0, 10.0, 5.0, 5.0, 5.0, 5.0]
        df = pl.DataFrame(
            {
                "instrument_id": [1] * len(xs),
                "trade_date": [f"2025-01-{i + 1:02d}" for i in range(len(xs))],
                "x": xs,
            }
        )
        skew_out = (
            compiler.compile(_spec("ts_skew(x, 4)")).evaluate(df)["value"].to_list()
        )
        z_out = (
            compiler.compile(_spec("ts_zscore(x, 4)")).evaluate(df)["value"].to_list()
        )

        # Positively skewed window [1, 1, 1, 10]
        assert skew_out[3] is not None
        assert skew_out[3] > 1.0
        # Constant window [5, 5, 5, 5]: skew is None (not NaN), zscore is 0.0
        assert skew_out[7] is None
        assert z_out[7] == pytest.approx(0.0, abs=1e-12)

        win = np.array([1.0, 1.0, 1.0, 10.0])
        expected_z = (10.0 - win.mean()) / win.std(ddof=1)
        assert z_out[3] == pytest.approx(expected_z, rel=1e-10)

    def test_cs_winsorize_mad_matches_formula(self) -> None:
        compiler = ExpressionCompiler()
        # Median = 3.0, abs deviations = [2,1,0,1,97] -> MAD = 1.0, scaled = 1.4826
        # Upper bound (n=3.0) = 3.0 + 3 * 1.4826 = 7.4478
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3, 4, 5],
                "trade_date": ["2025-01-02"] * 5,
                "x": [1.0, 2.0, 3.0, 4.0, 100.0],
            }
        )
        out = (
            compiler.compile(_spec("cs_winsorize_mad(x, 3.0)"))
            .evaluate(df)["value"]
            .to_list()
        )
        assert out[:4] == pytest.approx([1.0, 2.0, 3.0, 4.0])
        assert out[4] == pytest.approx(3.0 + 3.0 * 1.4826, rel=1e-9)

    def test_cs_fill_industry_median_with_market_fallback(self) -> None:
        compiler = ExpressionCompiler()
        df = pl.DataFrame(
            {
                "instrument_id": [1, 2, 3, 4, 5],
                "trade_date": ["2025-01-02"] * 5,
                "x": [10.0, 20.0, None, 100.0, None],
                "ind": ["bank", "bank", "bank", "tech", "auto"],
            }
        )
        out = (
            compiler.compile(_spec("cs_fill_industry_median(x, ind)"))
            .evaluate(df)["value"]
            .to_list()
        )
        # id=3 in bank gets bank median (15.0)
        # id=5 in auto (all null) falls back to market median [10, 20, 100] = 20.0
        assert out == pytest.approx([10.0, 20.0, 15.0, 100.0, 20.0])

    def test_cs_neutralize_matches_numpy_ols_residual_to_1e10(self) -> None:
        compiler = ExpressionCompiler()
        rng = np.random.default_rng(42)
        industries = ["bank", "bank", "bank", "tech", "tech", "tech", "med", "med"]
        log_mcap = rng.normal(22.0, 1.5, size=8)
        ind_effect = np.array([1.0, 1.0, 1.0, -2.0, -2.0, -2.0, 0.5, 0.5])
        noise = rng.normal(0.0, 0.3, size=8)
        y = ind_effect + 0.75 * log_mcap + noise

        df = pl.DataFrame(
            {
                "instrument_id": list(range(1, 9)),
                "trade_date": ["2025-01-02"] * 8,
                "x": y.tolist(),
                "ind": industries,
                "log_mcap": log_mcap.tolist(),
            }
        )
        out = np.array(
            compiler.compile(_spec("cs_neutralize(x, ind, log_mcap)"))
            .evaluate(df)["value"]
            .to_list()
        )
        # Ground-truth OLS design matrix: [D_bank, D_tech, D_med, log_mcap]
        unique_ind = ["bank", "tech", "med"]
        X = np.column_stack(
            [
                *[
                    np.array([1.0 if g == u else 0.0 for g in industries])
                    for u in unique_ind
                ],
                log_mcap,
            ]
        )
        coef, *_ = np.linalg.lstsq(X, y, rcond=None)
        expected = y - X @ coef
        np.testing.assert_allclose(out, expected, atol=1e-10, rtol=1e-10)
        # Residual must be orthogonal to log_mcap and zero-mean within each industry
        assert abs(float(np.dot(out, log_mcap))) < 1e-10
        assert abs(float(out[:3].mean())) < 1e-10
        assert abs(float(out[3:6].mean())) < 1e-10


class TestBuiltinETFFactors:
    """Ensure the 5 new ETF & flow built-in factors are registered and valid."""

    @pytest.mark.parametrize(
        "factor_id",
        [
            "etf_slope_r2_momentum_20d",
            "etf_slope_r2_momentum_60d",
            "etf_inv_vol_20d",
            "etf_premium_discount",
            "etf_share_flow_accel_5d",
            "industry_flow_strength_5d",
        ],
    )
    def test_builtin_etf_and_flow_factors_registered_and_compile(
        self, factor_id: str
    ) -> None:
        assert factor_id in ALL_FACTOR_SPECS
        spec = ALL_FACTOR_SPECS[factor_id]
        compiled = ExpressionCompiler().compile(_spec(spec.expression, factor_id))
        assert compiled is not None
        assert math.isfinite(float(compiled.analysis.lookback))

    def test_all_factor_specs_pass_validation(self) -> None:
        assert validate_factor_specs() == []


class TestPracticalDiagnosticsAndCombiner:
    """Hand-computed truth tests for A-share practical diagnostics & combiner."""

    def _synthetic_panel(self) -> tuple[pl.DataFrame, pl.DataFrame]:
        rng = np.random.default_rng(12345)
        n_dates = 40
        n_stocks = 20
        from datetime import date, timedelta

        d_list = [date(2025, 1, 2) + timedelta(days=i) for i in range(n_dates)]
        rows: list[dict[str, object]] = []
        industries = ["bank", "tech", "med", "cons"]
        # f1 strongly predicts return; f2 is weak positive; f3 is pure noise
        prices = np.full(n_stocks, 100.0, dtype=np.float64)
        for _t, dt in enumerate(d_list):
            f1 = rng.normal(0.0, 1.0, size=n_stocks)
            f2 = 0.5 * f1 + rng.normal(0.0, 0.8, size=n_stocks)
            f3 = rng.normal(0.0, 1.0, size=n_stocks)
            fwd_ret = 0.02 * f1 + 0.01 * f2 + rng.normal(0.0, 0.005, size=n_stocks)
            for i in range(n_stocks):
                rows.append(
                    {
                        "trade_date": dt,
                        "instrument_id": 1000 + i,
                        "ts_code": f"00{1000 + i}.SZ",
                        "name": f"Stock{i}",
                        "industry": industries[i % len(industries)],
                        "circ_mv": float(1e9 * (i + 1)),
                        "adj_close": float(prices[i]),
                        "pct_change": 0.0,
                        "factor_value": float(f1[i]),
                        "f1": float(f1[i]),
                        "f2": float(f2[i]),
                        "f3": float(f3[i]),
                        "forward_return": float(fwd_ret[i]),
                    }
                )
            prices = prices * (1.0 + fwd_ret)
        panel = pl.DataFrame(rows)
        fwd = panel.select("trade_date", "instrument_id", "forward_return")
        return panel, fwd

    def test_practical_diagnostics_long_only_excess_monotonicity_decay_and_top_bottom(
        self,
    ) -> None:
        from ditto_features.evaluation.practical_diagnostics import (
            PracticalDiagnosticsConfig,
            compute_practical_factor_diagnostics,
        )

        panel, _ = self._synthetic_panel()
        diag = compute_practical_factor_diagnostics(
            panel,
            factor_col="factor_value",
            price_col="adj_close",
            config=PracticalDiagnosticsConfig(
                holding_period=1,
                n_quantiles=5,
                rolling_ir_window=10,
                cost_bps_one_way=10.0,
                decay_horizons=(1, 5, 10),
                autocorr_lags=(1, 5),
                top_k=5,
            ),
        )
        assert diag.n_dates >= 35
        assert diag.mean_rank_ic > 0.5
        assert diag.ic_ir > 5.0
        assert diag.long_only_excess_annual > 0.0
        assert diag.long_only_net_excess_annual <= diag.long_only_excess_annual
        assert diag.avg_top_turnover > 0.0
        assert diag.monotonicity == pytest.approx(1.0, abs=1e-9)
        assert len(diag.quantiles) == 5
        assert diag.quantiles[-1].annual_return > diag.quantiles[0].annual_return
        assert len(diag.horizon_decay) == 3
        assert len(diag.rank_autocorrelation) == 2
        assert len(diag.regime_ic) >= 1
        assert len(diag.top_holdings) == 5
        assert len(diag.bottom_holdings) == 5
        assert diag.top_holdings[0].factor_value >= diag.bottom_holdings[0].factor_value
        assert len(diag.industry_deviations) >= 1
        assert len(diag.mcap_deviations) == 5

    def test_correlation_matrix_is_symmetric_with_unit_diagonal(self) -> None:
        from ditto_features.evaluation.practical_diagnostics import (
            compute_factor_correlation_matrix,
        )

        panel, _ = self._synthetic_panel()
        corr = compute_factor_correlation_matrix(panel, ("f1", "f2", "f3"))
        assert corr.factor_names == ("f1", "f2", "f3")
        assert corr.n_dates == 40
        for i in range(3):
            assert corr.matrix[i][i] == pytest.approx(1.0)
            for j in range(3):
                assert corr.matrix[i][j] == pytest.approx(corr.matrix[j][i], abs=1e-12)
        # f2 = 0.5*f1 + noise -> strong positive correlation with f1
        assert corr.matrix[0][1] > 0.3
        # f3 is independent noise -> near-zero correlation with f1
        assert abs(corr.matrix[0][2]) < 0.25

    @pytest.mark.parametrize(
        "method",
        ["equal_weight", "icir_weighted", "sequential_orthogonalize"],
    )
    def test_combine_factors_drop_one_matches_manual_ablation(
        self,
        method: str,
    ) -> None:
        from ditto_features.evaluation.practical_diagnostics import (
            combine_factors_with_drop_one,
        )

        panel, fwd = self._synthetic_panel()
        res = combine_factors_with_drop_one(
            panel,
            fwd,
            factor_names=("f1", "f2", "f3"),
            method=method,  # type: ignore[arg-type]
            holding_period=1,
            n_quantiles=5,
        )
        assert res.method == method
        assert len(res.drop_one) == 3
        by_name = {item.factor_name: item for item in res.drop_one}
        # Exact identity: delta_ic == full_ic - without_ic
        for item in res.drop_one:
            assert item.full_ic == pytest.approx(res.composite_ic, abs=1e-12)
            assert item.delta_ic == pytest.approx(
                item.full_ic - item.without_ic, abs=1e-12
            )
            assert item.delta_ir == pytest.approx(
                item.full_ir - item.without_ir, abs=1e-12
            )
            assert item.delta_long_only_excess == pytest.approx(
                item.full_long_only_excess - item.without_long_only_excess,
                abs=1e-12,
            )
        # Dropping strong f1 hurts composite IC far more than dropping noise f3
        assert by_name["f1"].delta_ic > by_name["f3"].delta_ic
        if method == "icir_weighted":
            # Strongest signal f1 receives largest absolute weight
            assert abs(res.weights["f1"]) > abs(res.weights["f3"])
