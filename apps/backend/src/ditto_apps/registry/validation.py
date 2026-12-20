"""Composition adapter wiring isolated ditto_analysis.validation to Application."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from dishka import Provider, Scope, provide
from ditto_analysis.validation.cscv_pbo import compute_cscv_pbo
from ditto_analysis.validation.deflated_sharpe import compute_deflated_sharpe
from ditto_analysis.validation.walk_forward import (
    WalkForwardFoldMetrics,
    build_walk_forward_splits,
    summarize_walk_forward,
)
from ditto_application.contracts.validation import (
    CscvPboView,
    DeflatedSharpeView,
    ValidationToolsPort,
    WalkForwardFoldSpec,
    WalkForwardSplitView,
    WalkForwardSummaryView,
    WalkForwardVerificationStatus,
)

__all__ = [
    "AnalysisValidationAdapter",
    "ValidationCompositionProvider",
]


@dataclass(frozen=True, slots=True)
class _WalkForwardSummaryAdapter:
    """Wrap WalkForwardSummary with Application-typed WalkForwardFoldSpec entries."""

    folds: tuple[WalkForwardFoldSpec, ...]
    oos_sharpe_mean: float
    oos_sharpe_median: float
    oos_positive_fold_ratio: float
    is_oos_sharpe_ratio: float
    combined_oos_return_pct: float
    combined_oos_sharpe: float
    verification_status: WalkForwardVerificationStatus = "verified"
    required_min_days: int | None = None
    observed_days: int | None = None


class AnalysisValidationAdapter:
    """Concrete ValidationToolsPort backed by ditto_analysis.validation."""

    def compute_deflated_sharpe(
        self,
        daily_returns: Sequence[float],
        *,
        n_trials: int = 1,
        trial_sharpes: Sequence[float] = (),
    ) -> DeflatedSharpeView:
        """Compute Deflated Sharpe Ratio via ditto_analysis.validation."""
        return compute_deflated_sharpe(
            daily_returns,
            n_trials=n_trials,
            trial_sharpes=trial_sharpes,
        )

    def compute_cscv_pbo(
        self,
        trial_returns: Sequence[Sequence[float]],
        *,
        n_partitions: int = 8,
    ) -> CscvPboView:
        """Compute CSCV PBO via ditto_analysis.validation."""
        return compute_cscv_pbo(trial_returns, n_partitions=n_partitions)

    def build_walk_forward_splits(
        self,
        dates: Sequence[str],
        *,
        train_days: int,
        test_days: int,
        step_days: int | None = None,
        purge_days: int = 5,
        embargo_days: int = 5,
        expanding: bool = False,
    ) -> tuple[WalkForwardSplitView, ...]:
        """Build Purge/Embargo Walk-Forward splits via ditto_analysis.validation."""
        return build_walk_forward_splits(
            dates,
            train_days=train_days,
            test_days=test_days,
            step_days=step_days,
            purge_days=purge_days,
            embargo_days=embargo_days,
            expanding=expanding,
        )

    def summarize_walk_forward(
        self,
        folds: Sequence[WalkForwardFoldSpec],
        *,
        combined_oos_daily_returns: Sequence[float],
        required_min_days: int | None = None,
        observed_days: int | None = None,
    ) -> WalkForwardSummaryView:
        """Aggregate Walk-Forward OOS folds via ditto_analysis.validation."""
        analysis_folds = [
            WalkForwardFoldMetrics(
                fold_index=f.fold_index,
                train_start=f.train_start,
                train_end=f.train_end,
                test_start=f.test_start,
                test_end=f.test_end,
                in_sample_sharpe=f.in_sample_sharpe,
                out_of_sample_sharpe=f.out_of_sample_sharpe,
                out_of_sample_annual_return_pct=f.out_of_sample_annual_return_pct,
                out_of_sample_max_drawdown_pct=f.out_of_sample_max_drawdown_pct,
                best_params=f.best_params,
            )
            for f in folds
        ]
        summary = summarize_walk_forward(
            analysis_folds,
            combined_oos_daily_returns=combined_oos_daily_returns,
            required_min_days=required_min_days,
            observed_days=observed_days,
        )
        return _WalkForwardSummaryAdapter(
            folds=tuple(folds),
            oos_sharpe_mean=summary.oos_sharpe_mean,
            oos_sharpe_median=summary.oos_sharpe_median,
            oos_positive_fold_ratio=summary.oos_positive_fold_ratio,
            is_oos_sharpe_ratio=summary.is_oos_sharpe_ratio,
            combined_oos_return_pct=summary.combined_oos_return_pct,
            combined_oos_sharpe=summary.combined_oos_sharpe,
            verification_status=summary.verification_status,
            required_min_days=summary.required_min_days,
            observed_days=summary.observed_days,
        )


class ValidationCompositionProvider(Provider):
    """Bind Analysis validation math to the Application ValidationToolsPort."""

    scope = Scope.APP

    @provide
    def validation_tools_port(self) -> ValidationToolsPort:
        """Provide the isolated validation statistics adapter."""
        return AnalysisValidationAdapter()
