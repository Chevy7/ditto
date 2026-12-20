"""Application-owned validation statistics ports decoupled from ditto_analysis."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

__all__ = [
    "CscvPboView",
    "DeflatedSharpeView",
    "ValidationToolsPort",
    "WalkForwardFoldSpec",
    "WalkForwardSplitView",
    "WalkForwardSummaryView",
    "WalkForwardVerificationStatus",
]

type WalkForwardVerificationStatus = Literal["verified", "insufficient_window"]


class DeflatedSharpeView(Protocol):
    """Structural view of a Deflated Sharpe Ratio result."""

    @property
    def observed_sharpe(self) -> float:
        """Observed annualized Sharpe ratio."""
        ...

    @property
    def expected_max_sharpe(self) -> float:
        """Expected maximum Sharpe under the zero-alpha null."""
        ...

    @property
    def sharpe_std_error(self) -> float:
        """Non-normal standard error of the Sharpe estimate."""
        ...

    @property
    def deflated_sharpe_prob(self) -> float:
        """Deflated Sharpe probability in [0, 1]."""
        ...

    @property
    def n_trials(self) -> int:
        """Cumulative trial count across this strategy family."""
        ...

    @property
    def n_observations(self) -> int:
        """Number of finite daily return observations."""
        ...

    @property
    def skewness(self) -> float:
        """Sample return skewness."""
        ...

    @property
    def excess_kurtosis(self) -> float:
        """Sample excess kurtosis."""
        ...

    @property
    def is_statistically_significant(self) -> bool:
        """Whether DSR meets the significance threshold."""
        ...


class CscvPboView(Protocol):
    """Structural view of a CSCV Probability of Backtest Overfitting result."""

    @property
    def pbo(self) -> float:
        """Probability of backtest overfitting in [0, 1]."""
        ...

    @property
    def logit_mean(self) -> float:
        """Mean OOS relative-rank logit across CSCV combinations."""
        ...

    @property
    def logit_median(self) -> float:
        """Median OOS relative-rank logit across CSCV combinations."""
        ...

    @property
    def oos_rank_mean(self) -> float:
        """Mean normalized OOS rank of IS-optimal trials."""
        ...

    @property
    def oos_sharpe_mean(self) -> float:
        """Mean OOS Sharpe of IS-optimal trials."""
        ...

    @property
    def is_oos_rank_corr(self) -> float:
        """Correlation between IS and OOS Sharpe across combinations."""
        ...

    @property
    def n_partitions(self) -> int:
        """Number of symmetric chronological partitions."""
        ...

    @property
    def n_combinations(self) -> int:
        """Number of evaluated train/test partition combinations."""
        ...

    @property
    def n_trials(self) -> int:
        """Number of trial return series evaluated."""
        ...

    @property
    def degradation_slope(self) -> float:
        """OLS slope of OOS Sharpe on IS Sharpe."""
        ...


class WalkForwardSplitView(Protocol):
    """Structural view of one chronological Purge/Embargo Walk-Forward split."""

    @property
    def fold_index(self) -> int:
        """Zero-based Walk-Forward fold index."""
        ...

    @property
    def train_start(self) -> str:
        """Inclusive training start date."""
        ...

    @property
    def train_end(self) -> str:
        """Inclusive training end date after purge."""
        ...

    @property
    def test_start(self) -> str:
        """Inclusive OOS test start date."""
        ...

    @property
    def test_end(self) -> str:
        """Inclusive OOS test end date."""
        ...

    @property
    def purged_days(self) -> int:
        """Number of training days purged before test start."""
        ...

    @property
    def embargo_days(self) -> int:
        """Post-test embargo buffer days."""
        ...

    @property
    def train_indices(self) -> tuple[int, ...]:
        """Date indices included in the training slice."""
        ...

    @property
    def test_indices(self) -> tuple[int, ...]:
        """Date indices included in the OOS test slice."""
        ...


@dataclass(frozen=True, slots=True)
class WalkForwardFoldSpec:
    """Application-owned fold metrics handed to the validation summary port."""

    fold_index: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    in_sample_sharpe: float
    out_of_sample_sharpe: float
    out_of_sample_annual_return_pct: float
    out_of_sample_max_drawdown_pct: float
    best_params: Mapping[str, float | int | str]


class WalkForwardSummaryView(Protocol):
    """Structural view of an aggregated Walk-Forward summary."""

    @property
    def folds(self) -> tuple[WalkForwardFoldSpec, ...]:
        """Per-fold IS/OOS metrics."""
        ...

    @property
    def oos_sharpe_mean(self) -> float:
        """Mean OOS Sharpe across folds."""
        ...

    @property
    def oos_sharpe_median(self) -> float:
        """Median OOS Sharpe across folds."""
        ...

    @property
    def oos_positive_fold_ratio(self) -> float:
        """Fraction of folds with positive OOS Sharpe."""
        ...

    @property
    def is_oos_sharpe_ratio(self) -> float:
        """Ratio of mean OOS Sharpe to mean IS Sharpe."""
        ...

    @property
    def combined_oos_return_pct(self) -> float:
        """Compounded return (%) over stitched OOS daily returns."""
        ...

    @property
    def combined_oos_sharpe(self) -> float:
        """Annualized Sharpe over stitched OOS daily returns."""
        ...

    @property
    def verification_status(self) -> WalkForwardVerificationStatus:
        """Honest verification status: ``verified`` or ``insufficient_window``."""
        ...

    @property
    def required_min_days(self) -> int | None:
        """Minimum trading sessions required for >=1 Walk-Forward fold."""
        ...

    @property
    def observed_days(self) -> int | None:
        """Observed trading sessions available in the evaluated window."""
        ...


class ValidationToolsPort(Protocol):
    """Port binding DSR, CSCV PBO, and Purge/Embargo Walk-Forward math."""

    def compute_deflated_sharpe(
        self,
        daily_returns: Sequence[float],
        *,
        n_trials: int = 1,
        trial_sharpes: Sequence[float] = (),
    ) -> DeflatedSharpeView:
        """Compute Deflated Sharpe Ratio probability using 244 trading days."""
        ...

    def compute_cscv_pbo(
        self,
        trial_returns: Sequence[Sequence[float]],
        *,
        n_partitions: int = 8,
    ) -> CscvPboView:
        """Compute CSCV Probability of Backtest Overfitting."""
        ...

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
        """Generate chronological Walk-Forward splits with Purge & Embargo."""
        ...

    def summarize_walk_forward(
        self,
        folds: Sequence[WalkForwardFoldSpec],
        *,
        combined_oos_daily_returns: Sequence[float],
        required_min_days: int | None = None,
        observed_days: int | None = None,
    ) -> WalkForwardSummaryView:
        """Aggregate fold metrics and stitched OOS performance."""
        ...
