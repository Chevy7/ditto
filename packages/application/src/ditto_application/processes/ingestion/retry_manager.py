"""重试管理器 — RetryManager."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ditto_data.ingestion.ingestion_log_store import (
    IngestionLogStore,
)
from ditto_data.models.ingestion import (
    IngestionFailedErrorGroup,
    IngestionLog,
    IngestionResult,
    RetryResult,
    classify_ingestion_failure,
    is_retryable_ingestion_failure,
)
from ditto_platform.foundation import logger

from ditto_application.catalog_freshness import snapshot_repair_priority
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.result_handler import count_results
from ditto_application.processes.ingestion.source_selection import (
    IngestionCoordinatorLike,
)

# 与 reader/store 既有默认一致的尝试上限（既有签名保持原字面量）。
DEFAULT_MAX_ATTEMPTS = 3

_SHANGHAI = ZoneInfo("Asia/Shanghai")


class RepairIncomplete(AppProcessError):
    """必需范围仍有未解账本项；Prefect 必须记录 Failed。"""


@dataclass(frozen=True)
class UnresolvedScope:
    """
    账本未解决行按必需范围分桶（local-095 T1）：终态判定与修补汇总共用同一口径。

    ``required`` 是窗口内未解行——阻断，不因尝试耗尽而豁免；``outside`` 是窗口外
    且未被已接受缺口覆盖的行——历史债。
    """

    required: tuple[IngestionLog, ...]
    accepted: int
    outside: tuple[IngestionLog, ...]

    def exhausted_outside(
        self, max_attempts: int = DEFAULT_MAX_ATTEMPTS
    ) -> dict[str, set[str]]:
        """窗口外尝试耗尽的失败日（按数据集）——窗口外隔离的枚举排除集。"""
        exhausted: dict[str, set[str]] = {}
        for log in self.outside:
            if log.attempts >= max_attempts:
                exhausted.setdefault(log.dataset, set()).add(log.trade_date)
        return exhausted

    def max_nights_since_first_attempt(self, as_of: str, *, night_end: time) -> int:
        """
        窗口内未解键自首个尝试起经历过的夜链夜数（最大值）.

        一「夜」是一场夜链：``night_end`` 之前的尝试属于当天这一场（含夜链运行
        期间自己写下的），之后的属于次日的夜。名称即口径——这是「连续未解夜数」
        的账本代理，不是它本身：账本只记首个尝试时间、不记失败起始时间，曾成功
        后又回 FAIL 的键会多计（补失败起始列的迁移见 local-095 T6）；无可用
        时间戳的行不参与。
        """
        as_of_day = date.fromisoformat(as_of)
        nights: list[int] = []
        for log in self.required:
            if log.first_attempt_at is None:
                continue
            try:
                nights.append(_nights_since(log.first_attempt_at, as_of_day, night_end))
            except ValueError:
                # 时间戳无法解析的行不参与夜数——只是诊断量，不让它阻断夜链。
                continue
        return max(nights, default=0)


def _nights_since(first_attempt_at: str, as_of: date, night_end: time) -> int:
    first = datetime.fromisoformat(first_attempt_at)
    if first.tzinfo is None:
        # 写入方落的是宿主本地时间（无时区）。
        first = first.replace(tzinfo=_SHANGHAI)
    first = first.astimezone(_SHANGHAI)
    first_night = first.date() + timedelta(days=first.time() >= night_end)
    return max(1, (as_of - first_night).days + 1)


class RetryManager:
    """重试管理器（#623：补偿只选瞬态失败，按真实失败记录而非全注册表）。"""

    def __init__(
        self,
        coordinator: IngestionCoordinatorLike,
        ingestion_log_store: IngestionLogStore,
        source: str = "tushare",
    ) -> None:
        """

        初始化 RetryManager。

        Args:
            coordinator: 摄取协调器
            ingestion_log_store: 摄取日志服务
            source: 数据源标识符

        """
        self._coordinator = coordinator

        self._ingestion_log_store = ingestion_log_store

        self._source = source

    def release_failed_key(self, dataset: str, day: str, *, max_attempts: int) -> bool:
        """Reopen one exhausted key for future repair."""
        return self._ingestion_log_store.release_failed_key(
            dataset, self._source, day, max_attempts=max_attempts
        )

    def get_failed_dates(
        self,
        dataset: str,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        limit: int = 10,
    ) -> list[str]:
        """
        获取需要自动重试的交易日期列表（仅瞬态失败）。

        永久错误/源缺失/不支持分类的失败不进入自动重试：重试不改变
        结果，只会烧配额（#623）。被排除的失败经 ``retry_failed`` 的
        ``excluded_failures`` 保留原因与补偿范围。

        Args:
            dataset: 数据集名称（例如 "stock_daily"）
            max_attempts: 最大尝试次数筛选条件
            limit: 返回的最大日期数量

        Returns:
            待重试的交易日期列表（YYYY-MM-DD）

        """
        eligible_logs = self._ingestion_log_store.list_failed_logs(
            dataset=dataset,
            source=self._source,
            limit=limit,
            max_attempts=max_attempts,
            # SQL 内过滤瞬态：永久失败行 attempts 冻结，若 Python 侧再
            # 过滤会占满 LIMIT 窗口饿死更新的瞬态失败（#623 correctness F1）
            failure_filter="transient",
        )

        return self._prioritize_failed_dates(
            [log.trade_date for log in eligible_logs],
            dataset=dataset,
        )

    def _prioritize_failed_dates(
        self,
        failed_dates: list[str],
        *,
        dataset: str,
    ) -> list[str]:
        return sorted(
            failed_dates,
            key=lambda trade_date: snapshot_repair_priority(
                logs=self._ingestion_log_store,
                dataset=dataset,
                source=self._source,
                trade_date=trade_date,
            ),
        )

    def _error_groups(
        self,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> list[IngestionFailedErrorGroup]:
        return self._ingestion_log_store.list_failed_error_groups(
            source=self._source,
            max_attempts=max_attempts,
        )

    def compensation_selection(
        self,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> tuple[list[str], list[dict[str, object]]]:
        """
        每日补偿编排的单次查询选择（#623）。

        返回 (瞬态失败数据集升序列表, 非瞬态失败分组投影)。补偿目标按
        真实失败记录驱动，天然有界（最多注册表 45 项且仅含实际 FAIL
        者），不扫全注册表；非瞬态失败（永久/源缺失/不支持）不进入
        自动补偿，投影含 ``kind`` 分类与补偿范围供人工裁决。
        """
        groups = self._error_groups(max_attempts)
        retryable = sorted(
            {
                group.dataset
                for group in groups
                if is_retryable_ingestion_failure(group.error_code)
            }
        )
        excluded: list[dict[str, object]] = [
            {
                "dataset": group.dataset,
                "error_code": group.error_code,
                "kind": classify_ingestion_failure(group.error_code).value,
                "failure_count": group.failure_count,
                "oldest_trade_date": group.oldest_trade_date,
                "newest_trade_date": group.newest_trade_date,
            }
            for group in groups
            if not is_retryable_ingestion_failure(group.error_code)
        ]
        return retryable, excluded

    def excluded_failure_groups(
        self,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> list[IngestionFailedErrorGroup]:
        """
        非瞬态失败分组（永久/源缺失/不支持）——补偿报告用。

        满足尝试次数门槛但按失败分类不自动重试的失败：保留原因与
        补偿范围供人工裁决（#623 验收条款）。
        """
        return [
            group
            for group in self._error_groups(max_attempts)
            if not is_retryable_ingestion_failure(group.error_code)
        ]

    def final_failure_state(
        self,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        sample_limit: int = 20,
    ) -> dict[str, object]:
        """
        三个补偿 flow 执行后的最终未解决失败投影（#658 批次1B）。

        以账本当前行为准（status=FAIL）：先 retry 失败、后 holes/refresh
        成功的 (dataset, source, trade_date) 已按主键翻转 SUCCESS，不算
        最终失败；不以本轮各 flow 的尝试次数加总冒充终态。耗尽
        （attempts≥max）、未耗尽非瞬态持续可见；样本行带截断标记，
        全量计数见 unresolved_groups。
        """
        groups = self._ingestion_log_store.list_unresolved_failure_groups(
            source=self._source,
            max_attempts=max_attempts,
        )
        samples = self._ingestion_log_store.list_unresolved_failures(
            source=self._source,
            limit=sample_limit + 1,
        )
        truncated = len(samples) > sample_limit
        return {
            "unresolved_groups": [
                {
                    "dataset": group.dataset,
                    "total": group.total,
                    "exhausted": group.exhausted,
                    "pending_transient": group.pending_transient,
                    "pending_non_transient": group.pending_non_transient,
                    "oldest_trade_date": group.oldest_trade_date,
                    "newest_trade_date": group.newest_trade_date,
                }
                for group in groups
            ],
            "unresolved_total": sum(group.total for group in groups),
            "unresolved_sample": [
                {
                    "dataset": log.dataset,
                    "source": log.source,
                    "trade_date": log.trade_date,
                    "error_code": log.error_code,
                    "attempts": log.attempts,
                }
                for log in samples[:sample_limit]
            ],
            "sample_truncated": truncated,
        }

    def retry_failed(
        self,
        dataset: str,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        limit: int = 10,
    ) -> RetryResult:
        """
        重试失败的任务（仅瞬态失败）。

        非瞬态失败满足尝试门槛也被排除出重试，随结果的
        ``excluded_failures`` 返回原因与范围。

        Args:
            dataset: 数据集名称（例如 "stock_daily"）
            max_attempts: 最大尝试次数筛选条件
            limit: 重试的最大任务数量

        Returns:
            重试结果

        """
        transient_logs = self._ingestion_log_store.list_failed_logs(
            dataset=dataset,
            source=self._source,
            limit=limit,
            max_attempts=max_attempts,
            failure_filter="transient",
        )
        # #658 B1B correctness F3：精确计数超限积压——limit+1 探测只能给出
        # 0/1 截断信号（50 条失败 limit=10 会误报 1），操作者据此误判
        # 补偿轮数。非瞬态侧的全量计数由 daily 终态 unresolved_groups 覆盖。
        retryable_total = self._ingestion_log_store.count_retryable_failures(
            dataset=dataset,
            source=self._source,
            max_attempts=max_attempts,
        )
        pending_beyond_limit = max(retryable_total - limit, 0)
        excluded = self._ingestion_log_store.list_failed_logs(
            dataset=dataset,
            source=self._source,
            limit=limit,
            max_attempts=max_attempts,
            failure_filter="non_transient",
        )
        failed_dates = self._prioritize_failed_dates(
            [log.trade_date for log in transient_logs],
            dataset=dataset,
        )

        total_failed = len(failed_dates)
        if excluded:
            logger.warning(
                "失败按分类排除出自动重试",
                event="retry_excluded_failures",
                dataset=dataset,
                excluded_count=len(excluded),
                kinds=sorted(
                    {
                        classify_ingestion_failure(log.error_code).value
                        for log in excluded
                    }
                ),
            )

        results: list[IngestionResult] = []

        logger.info(
            "开始重试失败任务",
            event="retry_failed_start",
            dataset=dataset,
            total_failed=total_failed,
            max_attempts=max_attempts,
        )

        for trade_date in failed_dates:
            result = self._coordinator.ingest_date(
                dataset=dataset,
                trade_date=trade_date,
                force=True,
            )

            results.append(result)

        # 统计结果

        counts = count_results(results)

        retry_result = RetryResult(
            dataset=dataset,
            total_failed=total_failed,
            retried_count=len(results),
            success_count=counts.success,
            still_failed_count=counts.failed,
            results=tuple(results),
            excluded_failures=tuple(excluded),
            pending_beyond_limit=pending_beyond_limit,
        )

        logger.info(
            "重试失败任务完成",
            event="retry_failed_complete",
            dataset=dataset,
            total_failed=total_failed,
            retried_count=len(results),
            success_count=counts.success,
            still_failed_count=counts.failed,
        )

        return retry_result

    def unresolved_by_scope(
        self,
        *,
        datasets: list[str] | None = None,
        start: str | None = None,
        end: str | None = None,
        accepted_gaps: list[dict[str, str]] | None = None,
    ) -> UnresolvedScope:
        """账本未解决行按必需范围分桶；范围外与明确接受的历史项留账，不以重试资格豁免。"""
        if start is not None:
            date.fromisoformat(start)
        if end is not None:
            date.fromisoformat(end)
        if start and end and start > end:
            raise AppProcessError("repair scope start must not follow end")
        accepted = accepted_gaps or []
        _validate_accepted_gaps(accepted)
        # SQLite LIMIT -1 is unbounded: the diagnostic sample is never a decision input.
        logs = self._ingestion_log_store.list_unresolved_failures(
            source=self._source, limit=-1
        )
        required: list[IngestionLog] = []
        outside: list[IngestionLog] = []
        accepted_count = 0
        for log in logs:
            in_scope = not (
                (datasets is not None and log.dataset not in datasets)
                or (start is not None and log.trade_date < start)
                or (end is not None and log.trade_date > end)
            )
            if in_scope:
                # 历史例外不能豁免显式研究所依赖的必需输入。
                required.append(log)
            elif any(
                gap["dataset"] == log.dataset
                and gap["source"] == log.source
                and gap["start"] <= log.trade_date <= gap["end"]
                and gap["error_code"] == log.error_code
                for gap in accepted
            ):
                accepted_count += 1
            else:
                outside.append(log)
        return UnresolvedScope(
            required=tuple(required),
            accepted=accepted_count,
            outside=tuple(outside),
        )

    def require_resolved(
        self,
        *,
        datasets: list[str] | None = None,
        start: str | None = None,
        end: str | None = None,
        accepted_gaps: list[dict[str, str]] | None = None,
        pending_publication: frozenset[tuple[str, str, str]] = frozenset(),
    ) -> dict[str, object]:
        """判定本次到期的未解项，等待发布的精确失败键保留在账本。"""
        scope = self.unresolved_by_scope(
            datasets=datasets,
            start=start,
            end=end,
            accepted_gaps=accepted_gaps,
        )
        blocking: list[IngestionLog] = []
        waiting: list[dict[str, str | None]] = []
        for log in scope.required:
            if (log.dataset, log.trade_date, log.error_code) in pending_publication:
                waiting.append(
                    {
                        "dataset": log.dataset,
                        "trade_date": log.trade_date,
                        "error_code": log.error_code,
                    }
                )
            else:
                blocking.append(log)
        result: dict[str, object] = {
            "required_unresolved": len(blocking),
            "accepted": scope.accepted,
            "outside_scope": len(scope.outside),
            "datasets": datasets,
            "start": start,
            "end": end,
        }
        if waiting:
            result["pending_publication"] = waiting
        logger.info("修补最终必需范围", event="repair_required_final", **result)
        if blocking:
            first = blocking[0]
            raise RepairIncomplete(
                f"{self._source}: {len(blocking)} required unresolved failures; "
                + f"first={first.dataset}/{first.trade_date}"
                + f"/{first.error_code}"
            )
        return result


def _validate_accepted_gaps(accepted: list[dict[str, str]]) -> None:
    """历史例外需要范围及人工裁决证据。"""
    for gap in accepted:
        if not all(
            gap.get(k)
            for k in ("dataset", "source", "start", "end", "error_code", "evidence")
        ):
            raise AppProcessError(
                "accepted gap needs exact scope, error and decision evidence"
            )
        date.fromisoformat(gap["start"])
        date.fromisoformat(gap["end"])
        if gap["start"] > gap["end"]:
            raise AppProcessError("invalid accepted gap interval")


__all__ = ["DEFAULT_MAX_ATTEMPTS", "RetryManager", "UnresolvedScope"]
