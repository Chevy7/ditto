"""
权重分配器 — 将 score/selection/volatility 转换为权重.

提供四种内置分配策略与缓冲换仓支持：
- EqualWeightAllocator: 等权分配
- InverseVolAllocator: 波动率倒数加权分配
- ScoreWeightAllocator: 按 score 加权分配
- RiskParityAllocator: 等风险贡献（ERC / 风险平价）分配
- apply_buffer_rebalance: 排名阈值缓冲换仓（K_1 入池 / K_2 出池 / 缓冲带保留）

AllocationStage 是 DecisionStage 适配器，将 WeightAllocator 包装为
Pipeline 可消费的 Stage。
"""

from __future__ import annotations

import math
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np
import numpy.typing as npt
import polars as pl

__all__ = [
    "AllocationStage",
    "BufferRebalanceResult",
    "EqualWeightAllocator",
    "InverseVolAllocator",
    "RiskParityAllocator",
    "ScoreWeightAllocator",
    "WeightAllocator",
    "apply_buffer_rebalance",
    "compute_erc_weights",
]


class WeightAllocator(Protocol):
    """权重分配器 — 将 score/selection 转换为权重。"""

    def allocate(self, frame: pl.DataFrame) -> pl.DataFrame:
        """在 frame 上添加 weight 列。"""
        ...


@dataclass(frozen=True)
class EqualWeightAllocator:
    """
    等权分配 — 所有标的无差别分配.

    Attributes:
        cash_target: 目标现金比例（0.0 = 全仓）

    """

    cash_target: float = 0.0

    def allocate(self, frame: pl.DataFrame) -> pl.DataFrame:
        """在 frame 上添加等权 weight 列。"""
        n = frame.height
        if n == 0:
            return frame.with_columns(pl.lit(0.0).alias("weight"))
        weight_per = (1.0 - self.cash_target) / n
        return frame.with_columns(pl.lit(weight_per).alias("weight"))


@dataclass(frozen=True)
class InverseVolAllocator:
    """
    波动率倒数加权分配 — 低波动率标的获得更高权重.

    分配逻辑:
      weight_i = (1/vol_i) / sum(1/vol_j) * (1 - cash_target)

    边界处理:
      - 空 frame → 返回空 frame + weight 列（全 0）
      - 全零波动率 → 等权分配
      - 部分零波动率 → 零波动率标的权重为 0
      - 单标的 → 权重 = (1 - cash_target)

    Attributes:
        vol_column: 波动率列名
        cash_target: 目标现金比例（0.0 = 全仓）

    """

    vol_column: str = "volatility"
    cash_target: float = 0.0

    def allocate(self, frame: pl.DataFrame) -> pl.DataFrame:
        """在 frame 上添加波动率倒数加权的 weight 列。"""
        if frame.height == 0:
            return frame.with_columns(pl.lit(0.0).alias("weight"))

        vol_col = pl.col(self.vol_column)
        total_investable = 1.0 - self.cash_target

        # All-zero volatility → equal weight
        if frame.select((vol_col == 0).all()).item():
            weight_per = total_investable / frame.height
            return frame.with_columns(pl.lit(weight_per).alias("weight"))

        # Compute inverse vol: zero vol → 0.0, else 1/vol
        result = frame.with_columns(
            pl.when(vol_col == 0)
            .then(pl.lit(0.0))
            .otherwise(1.0 / vol_col)
            .alias("_inv_vol"),
        )

        # Normalize: inv_vol / sum(inv_vol) * total_investable
        inv_vol_sum = result.select(pl.col("_inv_vol").sum()).item()
        result = result.with_columns(
            (pl.col("_inv_vol") / inv_vol_sum * total_investable).alias("weight"),
        ).drop("_inv_vol")

        return result


@dataclass(frozen=True)
class ScoreWeightAllocator:
    """
    按 score 加权分配 — score 高的权重大.

    分配逻辑:
      1. null score -> weight = 0.0
      2. 若所有有效 score 相同 -> 等权分配
      3. 归一化 score 到 [0, 1]，然后按比例分配权重
      4. 应用 min_weight 下限

    Attributes:
        score_column: score 列名
        cash_target: 目标现金比例
        min_weight: 单标的最低权重（0 = 不限制）

    """

    score_column: str = "score"
    cash_target: float = 0.0
    min_weight: float = 0.0

    def allocate(self, frame: pl.DataFrame) -> pl.DataFrame:
        """在 frame 上添加按 score 加权的 weight 列。"""
        if frame.height == 0:
            return frame.with_columns(pl.lit(0.0).alias("weight"))

        score_col = pl.col(self.score_column)

        # 1. All-null scores -> weight = 0.0
        if frame.select(score_col.is_null().all()).item():
            return frame.with_columns(pl.lit(0.0).alias("weight"))

        # 2. Compute normalized weight: null -> 0.0, else proportional
        # Shift scores so min becomes 0 (making all positive before normalizing)
        non_null = frame.filter(score_col.is_not_null())
        score_min = non_null.select(score_col.min()).item()
        score_max = non_null.select(score_col.max()).item()

        # If all scores are the same -> equal weight for non-null rows
        if score_max == score_min:
            n_valid = non_null.height
            weight_per = (1.0 - self.cash_target) / n_valid
            return frame.with_columns(
                pl.when(score_col.is_null())
                .then(pl.lit(0.0))
                .otherwise(pl.lit(weight_per))
                .alias("weight"),
            )

        # Shift so min score maps to 0 (all scores become >= 0)
        shift = score_min
        score_range = score_max - shift  # always > 0 since max != min
        total_investable = 1.0 - self.cash_target

        # Compute proportional weights (null -> 0.0)
        shifted_col = (score_col - shift) / score_range
        result = frame.with_columns(
            pl.when(score_col.is_null())
            .then(pl.lit(0.0))
            .otherwise(shifted_col)
            .alias("_proportional"),
        )

        # Normalize: proportional / sum(proportional) * total_investable
        weight_sum = result.select(pl.col("_proportional").sum()).item()
        result = result.with_columns(
            (pl.col("_proportional") / weight_sum * total_investable).alias(
                "weight",
            ),
        ).drop("_proportional")

        # 3. Apply min_weight floor
        if self.min_weight > 0:
            result = result.with_columns(
                pl.when(
                    (pl.col("weight") > 0) & (pl.col("weight") < self.min_weight),
                )
                .then(pl.lit(self.min_weight))
                .otherwise(pl.col("weight"))
                .alias("weight"),
            )

        return result


@dataclass(frozen=True)
class RiskParityAllocator:
    """
    等风险贡献（Equal Risk Contribution / Risk Parity）权重分配器.

    当显式提供正定协方差矩阵 ``covariance`` 时，通过循环坐标下降（Spinu/CCD）求解
    精确等风险贡献权重：对所有资产 ``i`` 满足 ``w_i * (Sigma @ w)_i = const``；
    否则退化为对角协方差风险平价（``w_i ∝ 1 / vol_i``），与对角矩阵下的精确 ERC 等价。
    """

    vol_column: str = "volatility"
    cash_target: float = 0.0
    covariance: tuple[tuple[float, ...], ...] | None = None
    max_iter: int = 500
    tol: float = 1e-11

    def allocate(self, frame: pl.DataFrame) -> pl.DataFrame:
        """在 frame 上添加风险平价 weight 列。"""
        n = frame.height
        if n == 0:
            return frame.with_columns(pl.lit(0.0).alias("weight"))
        if self.covariance is not None:
            cov = np.asarray(self.covariance, dtype=np.float64)
            if cov.shape != (n, n):
                raise ValueError(
                    f"covariance shape {cov.shape} does not match frame height {n}"
                )
            weights = compute_erc_weights(
                cov,
                cash_target=self.cash_target,
                max_iter=self.max_iter,
                tol=self.tol,
            )
            return frame.with_columns(pl.Series("weight", weights.tolist()))

        if self.vol_column not in frame.columns:
            return EqualWeightAllocator(cash_target=self.cash_target).allocate(frame)
        return InverseVolAllocator(
            vol_column=self.vol_column,
            cash_target=self.cash_target,
        ).allocate(frame)


_COV_NDIM = 2


def _validate_erc_cov(
    cov: npt.NDArray[np.float64], cash_target: float
) -> npt.NDArray[np.float64]:
    if not (0.0 <= cash_target < 1.0):
        raise ValueError("cash_target must be in [0, 1)")
    mat = np.asarray(cov, dtype=np.float64)
    if mat.ndim != _COV_NDIM or mat.shape[0] != mat.shape[1]:
        raise ValueError("covariance matrix must be square 2D")
    if mat.size > 0 and not np.all(np.isfinite(mat)):
        raise ValueError("covariance matrix must contain finite entries")
    return mat


def compute_erc_weights(
    cov: npt.NDArray[np.float64],
    *,
    cash_target: float = 0.0,
    max_iter: int = 500,
    tol: float = 1e-11,
) -> npt.NDArray[np.float64]:
    """
    Solve Equal Risk Contribution weights for a symmetric PSD covariance matrix.

    Uses Spinu's convex formulation solved via exact closed-form cyclical
    coordinate descent on ``y > 0``: ``0.5 y^T Sigma y - sum(ln(y_i))``,
    then normalizes ``w = y / sum(y) * (1 - cash_target)``.
    """
    mat = _validate_erc_cov(cov, cash_target)
    n = mat.shape[0]
    total_investable = 1.0 - cash_target
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    if n == 1:
        return np.array([total_investable], dtype=np.float64)

    sym = 0.5 * (mat + mat.T)
    diag = np.diag(sym)
    if np.all(diag <= 0.0):
        return np.full(n, total_investable / n, dtype=np.float64)
    if np.any(diag <= 0.0):
        raise ValueError("covariance diagonal variances must be strictly positive")

    # Initialize with diagonal inverse-vol solution for fast convergence.
    y = 1.0 / np.sqrt(diag)
    y = y / np.sum(y)
    # Solve min 0.5 y^T Sigma y - sum_i (1/n) * ln(y_i)
    budget = 1.0 / float(n)
    for _ in range(max_iter):
        y_prev = y.copy()
        sigma_y = sym @ y
        for i in range(n):
            a = float(sym[i, i])
            b = float(sigma_y[i] - a * y[i])
            disc = b * b + 4.0 * a * budget
            y_new = (-b + math.sqrt(max(disc, 0.0))) / (2.0 * a)
            y_new = max(1e-15, y_new)
            delta = y_new - y[i]
            y[i] = y_new
            sigma_y += sym[:, i] * delta
        diff = float(np.max(np.abs(y - y_prev)))
        if diff < tol:
            break

    w_sum = float(np.sum(y))
    if w_sum <= 0.0 or not math.isfinite(w_sum):
        return np.full(n, total_investable / n, dtype=np.float64)
    return (y / w_sum) * total_investable


@dataclass(frozen=True, slots=True)
class BufferRebalanceResult:
    """Selected target universe & buffer retention diagnostics for rebalancing."""

    selected_ids: tuple[int, ...]
    retained_in_buffer_ids: tuple[int, ...]
    entered_ids: tuple[int, ...]
    exited_ids: tuple[int, ...]


def apply_buffer_rebalance(
    *,
    current_holdings: Collection[int],
    ranked_instrument_ids: Sequence[int],
    enter_rank: int,
    exit_rank: int,
    target_count: int | None = None,
) -> BufferRebalanceResult:
    """
    Apply K_1/K_2 rank-buffer threshold selection on an ordered ranking.

    ``ranked_instrument_ids`` is ordered best-to-worst (index 0 => rank 1).
    Existing holdings with rank ``<= exit_rank`` stay; new entries must have
    rank ``<= enter_rank``; holdings in ``(enter_rank, exit_rank]`` are held
    without triggering turnover.
    """
    if enter_rank <= 0:
        raise ValueError("enter_rank must be positive")
    if exit_rank < enter_rank:
        raise ValueError("exit_rank must be >= enter_rank")
    cap = enter_rank if target_count is None else target_count
    if cap <= 0:
        raise ValueError("target_count must be positive")

    rank_by_id = {int(iid): idx + 1 for idx, iid in enumerate(ranked_instrument_ids)}
    held = {int(i) for i in current_holdings}

    retained: list[int] = []
    retained_buffer: list[int] = []
    exited: list[int] = []
    for iid in sorted(held, key=lambda x: (rank_by_id.get(x, 10**9), x)):
        rank = rank_by_id.get(iid)
        if rank is not None and rank <= exit_rank:
            retained.append(iid)
            if rank > enter_rank:
                retained_buffer.append(iid)
        else:
            exited.append(iid)

    retained_set = set(retained)
    open_slots = max(0, cap - len(retained))
    entered = [
        int(raw_iid)
        for raw_iid in ranked_instrument_ids[:enter_rank]
        if int(raw_iid) not in retained_set
    ][:open_slots]

    selected = tuple(
        sorted(
            (*retained, *entered),
            key=lambda x: (rank_by_id.get(x, 10**9), x),
        )
    )
    return BufferRebalanceResult(
        selected_ids=selected,
        retained_in_buffer_ids=tuple(retained_buffer),
        entered_ids=tuple(entered),
        exited_ids=tuple(exited),
    )


@dataclass(frozen=True)
class AllocationStage:
    """
    Pipeline Stage 适配器 — 包装 WeightAllocator.

    将任意 WeightAllocator 适配为 DecisionStage Protocol，
    使其可被 StrategyPipeline 消费。

    Attributes:
        allocator: 权重分配器实例

    """

    allocator: WeightAllocator

    def process(self, frame: pl.DataFrame, context: object) -> pl.DataFrame:
        """
        委托给 allocator.allocate.

        context: 接收 DecisionStage Protocol 的 StrategyContext，
        但本 stage 不使用。类型为 object 因 portfolio 禁止依赖 strategy。
        """
        return self.allocator.allocate(frame)
