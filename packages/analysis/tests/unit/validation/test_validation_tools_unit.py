"""Unit tests for standalone Walk-Forward, Deflated Sharpe Ratio, and CSCV PBO."""

from __future__ import annotations

import math

import numpy as np
import pytest
from ditto_analysis.validation.cscv_pbo import compute_cscv_pbo
from ditto_analysis.validation.deflated_sharpe import (
    compute_deflated_sharpe,
    expected_max_sharpe_under_null,
)
from ditto_analysis.validation.walk_forward import (
    WalkForwardFoldMetrics,
    build_walk_forward_splits,
    summarize_walk_forward,
)


class TestWalkForwardSplitter:
    def test_short_2y_etf_window_with_purge_and_embargo(self) -> None:
        # 500 trading days (~2y ETF/STAR horizon — zero 96m/37m hard gate!)
        dates = [f"2023-D{i:03d}" for i in range(500)]
        splits = build_walk_forward_splits(
            dates,
            train_days=200,
            test_days=60,
            step_days=60,
            purge_days=5,
            embargo_days=5,
            expanding=False,
        )
        assert len(splits) >= 4
        for sp in splits:
            assert len(sp.train_indices) == 195  # 200 - 5 purged
            assert len(sp.test_indices) == 60
            # Strict chronological purge gap: test_start - train_end == purge_days + 1
            assert sp.test_indices[0] - sp.train_indices[-1] == 6
            assert sp.purged_days == 5
            assert sp.embargo_days == 5
        # Continuous OOS tiling: next fold shifts by step_days = 60 (no OOS holes)
        assert splits[1].train_indices[0] - splits[0].train_indices[0] == 60
        assert splits[1].test_indices[0] == splits[0].test_indices[-1] + 1

    def test_expanding_window_keeps_origin_and_summarizes(self) -> None:
        dates = [f"2024-D{i:03d}" for i in range(300)]
        splits = build_walk_forward_splits(
            dates,
            train_days=120,
            test_days=40,
            purge_days=3,
            embargo_days=2,
            expanding=True,
        )
        assert len(splits) >= 3
        assert splits[0].train_indices[0] == 0
        assert splits[1].train_indices[0] == 0
        assert len(splits[1].train_indices) > len(splits[0].train_indices)

        folds = [
            WalkForwardFoldMetrics(
                fold_index=sp.fold_index,
                train_start=sp.train_start,
                train_end=sp.train_end,
                test_start=sp.test_start,
                test_end=sp.test_end,
                in_sample_sharpe=1.5,
                out_of_sample_sharpe=0.9 if sp.fold_index % 2 == 0 else 0.6,
                out_of_sample_annual_return_rate=0.12,
                out_of_sample_max_drawdown_rate=-0.06,
                best_params={"window": 20},
            )
            for sp in splits
        ]
        summary = summarize_walk_forward(
            folds,
            combined_oos_daily_returns=[0.002, -0.001, 0.003, 0.001, -0.0005],
        )
        assert summary.oos_positive_fold_ratio == pytest.approx(1.0)
        assert summary.is_oos_sharpe_ratio == pytest.approx(
            summary.oos_sharpe_mean / 1.5
        )
        assert summary.combined_oos_return_rate > 0.0
        assert summary.combined_oos_sharpe > 0.0


class TestDeflatedSharpeRatio:
    def test_dsr_decreases_monotonically_with_trial_count(self) -> None:
        rng = np.random.default_rng(42)
        rets = rng.normal(0.0008, 0.01, 244 * 3)

        dsr_1 = compute_deflated_sharpe(rets, n_trials=1, periods_per_year=244)
        dsr_10 = compute_deflated_sharpe(rets, n_trials=10, periods_per_year=244)
        dsr_100 = compute_deflated_sharpe(rets, n_trials=100, periods_per_year=244)

        assert dsr_1.observed_sharpe == pytest.approx(dsr_10.observed_sharpe)
        assert (
            dsr_1.expected_max_sharpe
            < dsr_10.expected_max_sharpe
            < dsr_100.expected_max_sharpe
        )
        assert (
            dsr_1.deflated_sharpe_prob
            > dsr_10.deflated_sharpe_prob
            > dsr_100.deflated_sharpe_prob
        )
        assert 0.0 <= dsr_100.deflated_sharpe_prob <= 1.0

    def test_dsr_hand_checked_244_annualization(self) -> None:
        rets = [0.002, -0.001, 0.003, 0.001, -0.0005] * 60
        res = compute_deflated_sharpe(rets, n_trials=1, periods_per_year=244)
        arr = np.asarray(rets, dtype=np.float64)
        expected_sr = math.sqrt(244) * float(np.mean(arr)) / float(np.std(arr, ddof=1))
        assert res.observed_sharpe == pytest.approx(expected_sr, rel=1e-12)
        assert res.is_statistically_significant is True
        assert expected_max_sharpe_under_null(1, sharpe_variance=0.01) == 0.0


class TestCscvPbo:
    def test_persistent_alpha_has_low_pbo_and_pure_noise_has_high_pbo(self) -> None:
        rng = np.random.default_rng(123)
        t_len, m_trials = 400, 12

        # Case 1: One genuinely superior strategy + 11 zero-alpha noise strategies
        persistent = rng.normal(0.0, 0.01, size=(t_len, m_trials))
        persistent[:, 0] = rng.normal(0.0025, 0.008, size=t_len)
        res_good = compute_cscv_pbo(persistent, n_partitions=8)
        assert res_good.n_combinations == 70
        assert res_good.pbo < 0.25
        assert res_good.oos_rank_mean > 0.7

        # Case 2: All pure i.i.d. noise trials -> PBO near ~0.5 (often >= 0.35)
        noise = rng.normal(0.0, 0.01, size=(t_len, m_trials))
        res_noise = compute_cscv_pbo(noise, n_partitions=8)
        assert 0.25 <= res_noise.pbo <= 0.85
        assert res_noise.pbo > res_good.pbo

    def test_rejects_invalid_shapes_and_odd_partitions(self) -> None:
        with pytest.raises(ValueError, match="even integer >= 4"):
            compute_cscv_pbo(np.zeros((100, 4)), n_partitions=5)
        with pytest.raises(ValueError, match="at least 2"):
            compute_cscv_pbo(np.zeros((100, 1)), n_partitions=4)

    def test_nearly_tied_high_sharpe_trials_never_double_count_rank(self) -> None:
        """Regression #7: disjoint less/equal avoids rtol=1e-5 rank inflation."""
        # Construct 4 partitions (6 combos); force trial 0 to win IS marginally
        # while ranking strictly 2nd-worst OOS by ~1e-5 Sharpe differences.
        n_per_block = 40
        rng = np.random.default_rng(99)
        base = rng.normal(0.01, 0.001, size=n_per_block)
        # Repeat identical base in all 4 blocks, then perturb slightly so
        # trial 0 is best on half the blocks and 2nd-worst on the other half.
        blocks = [np.tile(base[:, None], (1, 5)) for _ in range(4)]
        # Trial 3 wins IS (high on blocks 0,1) but loses OOS (low on blocks 2,3)
        # with gaps ~1e-5 in Sharpe.
        offsets_is = np.array([0.0, 1e-6, 2e-6, 5e-6, 3e-6])
        offsets_oos = np.array([4e-6, 3e-6, 2e-6, 1e-6, 0.0])
        for b in (0, 1):
            blocks[b] = blocks[b] + offsets_is[None, :]
        for b in (2, 3):
            blocks[b] = blocks[b] + offsets_oos[None, :]
        mat = np.vstack(blocks)
        res = compute_cscv_pbo(mat, n_partitions=4)
        # On IS=(0,1), OOS=(2,3), trial 3 is 2nd worst -> omega = 2/6 < 0.5;
        # relative rank stays in (0, 1) and PBO is strictly positive.
        assert 0.0 < res.oos_rank_mean < 1.0
        assert res.pbo > 0.0

    def test_cscv_edge_branches_stride_sampling_constant_and_invalid_inputs(
        self,
    ) -> None:
        # 1D array and too-few observations must fail closed
        with pytest.raises(ValueError, match="2D array"):
            compute_cscv_pbo(np.zeros(20), n_partitions=4)
        with pytest.raises(ValueError, match="at least 16 observations"):
            compute_cscv_pbo(np.zeros((10, 3)), n_partitions=8)

        # Stride sampling when C(S, S/2) > max_combinations (C(8,4)=70 > 5)
        # plus constant zero returns (is_var == 0) hits zero-variance guard.
        zero_mat = np.zeros((32, 3), dtype=np.float64)
        res = compute_cscv_pbo(zero_mat, n_partitions=8, max_combinations=5)
        assert res.n_combinations == 5
        assert res.is_oos_rank_corr == 0.0

    def test_walk_forward_validation_guards_and_empty_summary(self) -> None:
        dates = [f"2024-D{i:03d}" for i in range(40)]
        with pytest.raises(ValueError, match="train_days"):
            build_walk_forward_splits(dates, train_days=0, test_days=5)
        with pytest.raises(ValueError, match="test_days"):
            build_walk_forward_splits(dates, train_days=10, test_days=0)
        with pytest.raises(ValueError, match="purge_days"):
            build_walk_forward_splits(dates, train_days=10, test_days=5, purge_days=-1)
        with pytest.raises(ValueError, match="embargo_days"):
            build_walk_forward_splits(
                dates, train_days=10, test_days=5, embargo_days=-1
            )
        with pytest.raises(ValueError, match="step_days"):
            build_walk_forward_splits(dates, train_days=10, test_days=5, step_days=0)
        with pytest.raises(ValueError, match="exceed purge_days"):
            build_walk_forward_splits(dates, train_days=5, test_days=5, purge_days=5)

        empty = summarize_walk_forward((), required_min_days=304, observed_days=35)
        assert empty.folds == ()
        assert empty.oos_sharpe_mean == 0.0
        assert empty.combined_oos_sharpe == 0.0
        assert empty.verification_status == "insufficient_window"
        assert empty.required_min_days == 304
        assert empty.observed_days == 35

        verified = summarize_walk_forward(
            [
                WalkForwardFoldMetrics(
                    fold_index=0,
                    train_start="2024-01-02",
                    train_end="2024-06-01",
                    test_start="2024-06-10",
                    test_end="2024-09-01",
                    in_sample_sharpe=1.2,
                    out_of_sample_sharpe=0.8,
                    out_of_sample_annual_return_rate=0.10,
                    out_of_sample_max_drawdown_rate=-0.04,
                    best_params={"top_k": 10},
                )
            ],
            required_min_days=120,
            observed_days=200,
        )
        assert verified.verification_status == "verified"
        assert verified.required_min_days == 120
        assert verified.observed_days == 200
