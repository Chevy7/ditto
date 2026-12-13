"""Analysis — 研究分析错误定义。"""

from ditto_kernel.exceptions import DittoError

__all__ = [
    "AccountPeriodReviewIntegrityError",
    "AnalysisError",
    "ExperimentConflictError",
    "ExperimentIntegrityError",
    "ExperimentPersistenceError",
    "ExperimentSpecError",
    "NextDayPlanIntegrityError",
    "ResearchDatasetError",
    "ResearchJudgmentIntegrityError",
]


class AnalysisError(DittoError):
    """分析层基础错误。"""


class ResearchDatasetError(AnalysisError):
    """研究数据集操作错误。"""


class NextDayPlanIntegrityError(AnalysisError):
    """持久化次日计划的身份与载荷不一致（append-only 记录被破坏）。"""


class ResearchJudgmentIntegrityError(AnalysisError):
    """持久化研究判断的身份与载荷不一致（append-only 记录被破坏）。"""


class AccountPeriodReviewIntegrityError(AnalysisError):
    """持久化账户期间复盘的身份与载荷不一致（append-only 记录被破坏）。"""


class ExperimentSpecError(AnalysisError):
    """An immutable research artifact specification is invalid."""


class ExperimentPersistenceError(AnalysisError):
    """Research artifact persistence failed without leaking SQLite details."""


class ExperimentIntegrityError(ExperimentPersistenceError):
    """Persisted research artifact lineage or immutable payload is inconsistent."""


class ExperimentConflictError(ExperimentPersistenceError):
    """An idempotent replay or optimistic revision conflicts with durable state."""
