"""
修补 Flow.

该模块实现数据修补功能：
- 重试失败任务
- 扫描并修补数据空洞
- 每日修补流程
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from time import perf_counter, sleep
from typing import cast
from zoneinfo import ZoneInfo

from ditto_application.catalog_freshness import pledge_report_pending
from ditto_application.config import TaskTier, get_datasets_by_tier
from ditto_application.fund_share_coverage import FUND_SHARE_PENDING_ERRORS
from ditto_application.processes.ingestion.published_refresh import MARGIN_FIRST_FETCH
from ditto_application.processes.ingestion.retry_manager import (
    RepairIncomplete,
    UnresolvedScope,
)
from ditto_application.processes.ingestion.sparse_recovery_models import (
    SparsePITReattestationRequest,
)
from ditto_application.processes.ingestion.workstation_baseline import (
    WorkstationBaselineService,
)
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_platform.foundation import logger
from prefect import flow
from prefect.runtime import flow_run
from pydantic import BaseModel, ConfigDict, Field

from ditto_apps.close_events import log_scheduled_outcome
from ditto_apps.config.runtime import margin_first_fetch_effective_on
from ditto_apps.jobs.close_session import (
    close_publication_enabled,
    resume_close_sessions,
)
from ditto_apps.jobs.flows.daily import resolve_trade_date
from ditto_apps.registry import create_ingestion_bundle
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.bundle import IngestionBundle

__all__ = [
    "CONSUMER_CRITICAL_HOLE_DATASETS",
    "LATE_PUBLISHING_REFRESH_DATASETS",
    "LATE_PUBLISHING_REFRESH_WINDOW_DAYS",
    "HoleStepLimits",
    "RepairEnumeration",
    "daily_repair_flow",
    "repair_holes_flow",
    "retry_failed_flow",
    "run_sparse_pit_reattestation",
    "sparse_pit_reattestation_flow",
]

# 空洞扫描的消费者关键数据集（#623：补偿按消费者依赖选择，禁全注册表
# 盲扫）。只有这些核心价格链数据集按日历扫空洞；其余数据集只按真实
# 失败记录进入重试补偿。
CONSUMER_CRITICAL_HOLE_DATASETS: tuple[str, ...] = (
    "etf_daily",
    "stock_daily",
    "adj_factor",
    "fund_adj",
)

# 两融仍保留夜间近窗重取。ETF 份额由早间任务按合格回执补缺。
LATE_PUBLISHING_REFRESH_DATASETS: tuple[str, ...] = ("margin_trading",)
# ponytail: 窗口=5 交易日是经验值（实测补发 ≤2 交易日），非源契约——源侧
# 补发晚于窗口的部分行日会滑出重取范围，出窗残检由 ops audit-capital-coverage
# 按需复跑承担；若源侧节奏劣化再扩窗或加出窗告警。
LATE_PUBLISHING_REFRESH_WINDOW_DAYS = 5
ETF_SHARE_FIRST_FETCH = time(8, 45)
ETF_SHARE_RETRY_FETCH = time(10, 45)

# local-095 T1：夜链空洞枚举窗口默认同必需窗口宽度，上限 20。窗口外的历史日
# 不再夜扫，转为历史债（显式回补与已接受缺口承担）——两轮资格收紧曾让约
# 3,600 个已有存储行的历史日一夜成洞，全历史夜扫每晚 4–7 小时、约 2 万次请求。
MAX_HOLE_SCAN_WINDOW_DAYS = 20
# 同上：枚举的运行时长预算（分钟）。超限即停并报告剩余数，语义同「超出上限
# 待办」；终态判定不受预算影响。
DEFAULT_TIME_BUDGET_MINUTES = 30.0
# 一场夜链的收尾时刻：夜链 02:00 起跑、默认预算 30 分钟，再留半小时余量。
# 此前的失败属于当天这一夜，此后的属于次日的夜——「连续未解夜数」据此计。
# 调整调度时刻或预算时同步改动。
NIGHTLY_REPAIR_END = time(3, 0)


class RepairEnumeration(BaseModel):
    """
    夜链枚举的控制参数：并行度、空洞窗口、运行时长预算。

    Prefect 部署按名覆盖，例如 ``{"enumeration": {"time_budget_minutes": 45}}``；
    取值范围由字段约束声明，非法值在开工前被拒。
    """

    model_config = ConfigDict(frozen=True)

    parallel: int = Field(default=1, ge=1)
    hole_window_days: int = Field(
        default=LATE_PUBLISHING_REFRESH_WINDOW_DAYS,
        ge=1,
        le=MAX_HOLE_SCAN_WINDOW_DAYS,
    )
    time_budget_minutes: float = Field(default=DEFAULT_TIME_BUDGET_MINUTES, gt=0)


class HoleStepLimits(BaseModel):
    """夜链交给单个空洞步骤的枚举边界；默认值即不带限制（手动全量修补）。"""

    model_config = ConfigDict(frozen=True)

    parallel: int = Field(default=1, ge=1)
    scan_window_days: int | None = Field(default=None, ge=1)
    excluded_dates: tuple[str, ...] = ()
    budget_seconds: float | None = None


def run_sparse_pit_reattestation(
    *,
    dataset: str,
    signal_date: str,
    source: str = "tushare",
) -> dict[str, object]:
    """Run application-owned full-history sparse PIT recovery synchronously."""
    with create_ingestion_bundle(source=source) as bundle:
        result = bundle.sparse_pit_reattestation.run(
            SparsePITReattestationRequest(
                dataset=dataset,
                source=source,
                signal_date=signal_date,
            )
        )
    return result.to_dict()


@flow(
    name="sparse-pit-reattestation",
    description="全量重摄取稀疏 PIT 历史并重建可验证 L1/L2 证据",
)
def sparse_pit_reattestation_flow(
    dataset: str,
    signal_date: str,
    source: str = "tushare",
) -> dict[str, object]:
    """Schedule the same sparse recovery used by the synchronous ops CLI."""
    result = run_sparse_pit_reattestation(
        dataset=dataset,
        signal_date=signal_date,
        source=source,
    )
    if result.get("passed") is not True:
        error = result.get("error")
        error_code = error if isinstance(error, str) else "SPARSE_REATTEST_FAILED"
        raise RuntimeError(error_code)
    return result


@flow(name="retry-failed", description="重试失败任务")
def retry_failed_flow(
    dataset: str,
    max_attempts: int = 3,
    limit: int = 10,
    source: str = "tushare",
    required_start: str | None = None,
    required_end: str | None = None,
    accepted_gaps: list[dict[str, str]] | None = None,
) -> dict[str, object]:
    """
    重试失败任务流程。

    Args:
        dataset: 数据集名称（如 "stock_daily"）
        max_attempts: 最大尝试次数筛选条件
        limit: 重试的最大任务数量
        source: 数据源名称
        required_start: 必需日期起点；历史研究须显式传入
        required_end: 必需日期终点
        accepted_gaps: 含精确范围、错误及裁决证据的历史例外

    Returns:
        重试结果字典

    """
    with create_ingestion_bundle(source=source) as bundle:
        required_start, required_end = _required_window(
            source, required_start, required_end
        )
        # 执行重试
        result = bundle.retry_manager.retry_failed(
            dataset=dataset,
            max_attempts=max_attempts,
            limit=limit,
        )

        counts: dict[str, object] = {
            "retried_count": result.retried_count,
            "success_count": result.success_count,
        }
        required_state = _blocking_verdict(
            counts,
            lambda: bundle.retry_manager.require_resolved(
                datasets=[dataset],
                start=required_start,
                end=required_end,
                accepted_gaps=accepted_gaps,
            ),
        )
        return {
            "required_state": required_state,
            "dataset": result.dataset,
            **counts,
            "total_failed": result.total_failed,
            "still_failed_count": result.still_failed_count,
            # #658 B1B：满足重试资格但超出本轮 limit 未执行的任务数——
            # limit 截断不得让未处理项从补偿报告中消失。
            "pending_beyond_limit": result.pending_beyond_limit,
            # #623：被失败分类排除出自动重试的失败（永久/源缺失/不支持），
            # 保留原因与补偿范围供人工裁决。
            "excluded_failures": [
                {
                    "trade_date": log.trade_date,
                    "error_code": log.error_code,
                    "error_message": log.error_message,
                    "attempts": log.attempts,
                }
                for log in result.excluded_failures
            ],
            "message": (
                f"重试完成: {result.success_count}/{result.retried_count} 成功"
            ),
        }


@flow(name="repair-holes", description="扫描并修补数据空洞")
def repair_holes_flow(
    dataset: str,
    source: str = "tushare",
    refetch_window_days: int = 0,
    required_start: str | None = None,
    required_end: str | None = None,
    accepted_gaps: list[dict[str, str]] | None = None,
    limits: HoleStepLimits = HoleStepLimits(),
) -> dict[str, object]:
    """
    扫描并修补数据空洞流程。

    该流程会：
    1. 取枚举窗口内的交易日（默认日历全部）
    2. 对比完成事实，找出空洞
    3. 回补空洞日期（近端在前）

    Args:
        dataset: 数据集名称
        source: 数据源名称
        required_start: 必需日期起点；历史研究须显式传入
        required_end: 必需日期终点
        accepted_gaps: 含精确范围、错误及裁决证据的历史例外
        refetch_window_days: 追加近 N 个交易日 force 重取（#625 晚发布
            数据集；0 表示仅扫空洞）
        limits: 枚举边界（local-095 T1）：并行度、近 N 个交易日的枚举窗口
            （None 从日历首日起——手动全量修补，历史债的出口）、不枚举的
            日期（必需窗口外尝试耗尽的失败键）、时间预算

    Returns:
        修补结果字典

    """
    with create_ingestion_bundle(source=source) as bundle:
        required_start, required_end = _required_window(
            source, required_start, required_end
        )
        # 回补缺失数据
        result = bundle.backfill_manager.backfill_missing(
            dataset=dataset,
            source=source,
            parallel=limits.parallel,
            force_refresh_days=refetch_window_days,
            scan_window_days=limits.scan_window_days,
            excluded_dates=limits.excluded_dates,
            budget_seconds=limits.budget_seconds,
        )
        counts: dict[str, object] = {
            "repaired_count": result.success_count,
            "isolated_count": result.isolated_count,
            "pending_beyond_budget": result.pending_beyond_budget,
        }
        required_state = _blocking_verdict(
            counts,
            lambda: bundle.retry_manager.require_resolved(
                datasets=[dataset],
                start=required_start,
                end=required_end,
                accepted_gaps=accepted_gaps,
            ),
        )
        return {
            "required_state": required_state,
            "dataset": result.dataset,
            **counts,
            "holes_count": result.total_dates,
            "failed_count": result.failed_count,
            "message": (
                (
                    f"近窗重取完成: {result.success_count} 个会话已重取"
                    if refetch_window_days > 0
                    else f"修补完成: {result.success_count} 个空洞已修补"
                )
                if result.total_dates > 0
                else "没有发现空洞"
            ),
        }


@flow(name="daily-repair", description="每日修补流程")
def daily_repair_flow(
    datasets: list[str] | None = None,
    max_attempts: int = 3,
    retry_limit: int = 10,
    source: str = "tushare",
    *,
    required_dates: tuple[str, str] | None = None,
    accepted_gaps: list[dict[str, str]] | None = None,
    enumeration: RepairEnumeration = RepairEnumeration(),
) -> dict[str, object]:
    """
    每日修补流程。

    该流程按近端优先运行三个步骤（local-095 T1）：
    1. 重试失败的任务（仅瞬态失败，#623 失败分类）
    2. 晚发布数据集近窗 force 重取（#625：margin_trading 的
       SUCCESS/空帧或部分行观察被固化，须 force 重取直至源侧补全）
    3. 扫描并修补数据空洞（仅消费者关键数据集，仅近枚举窗口内的交易日，
       日期降序）

    窗口外的历史日不夜扫，转为历史债，由显式回补（不带窗口的 repair-holes /
    backfill-missing）与已接受缺口承担。必需窗口外尝试耗尽的失败键不进任何
    枚举，单列为隔离计数；必需窗口内的键不受隔离，继续每夜重试并阻断。

    补偿目标按真实失败记录选择（datasets=None 时自动发现有瞬态失败的
    数据集），不做全注册表每日回补；被分类排除的失败（永久/源缺失/
    不支持）在 summary.excluded_failure_groups 留痕待人工裁决。

    适合每日凌晨运行。

    Args:
        datasets: 显式修补的数据集列表；None 时按失败记录自动发现
            （重试=瞬态 FAIL 数据集，空洞=消费者关键数据集，近窗刷新=
            晚发布数据集）
        max_attempts: 重试的最大尝试次数；也是窗口外隔离的耗尽阈值
        retry_limit: 重试的最大任务数
        source: 数据源名称
        required_dates: 必需日期起止；历史研究须显式传入
        accepted_gaps: 含精确范围、错误及裁决证据的历史例外
        enumeration: 夜链枚举的控制参数——并行度、空洞窗口（近 N 个交易日，
            默认同必需窗口宽度）与运行时长预算；超限即停并报告剩余数，
            语义同「超出上限待办」，终态判定不受预算影响

    Returns:
        修补结果汇总

    """
    # 不经 Prefect 参数校验的直接调用也走同一条字段约束：非法值在开工前被拒。
    enumeration = RepairEnumeration.model_validate(enumeration)
    scheduled_day = resolve_trade_date("")
    previous_day = (date.fromisoformat(scheduled_day) - timedelta(days=1)).isoformat()
    required_start, required_end = _required_window(
        source, *(required_dates or (None, previous_day))
    )
    budget_deadline = perf_counter() + enumeration.time_budget_minutes * 60
    automatic = source == "tushare" and datasets is None and required_dates is None
    resume_close = automatic and close_publication_enabled()
    close_publications = (
        _scheduled_close_repair(
            scheduled_day,
            required_start,
            max_attempts,
            budget_deadline,
            current_only=True,
        )
        if resume_close
        else []
    )
    scope = _RepairScope(source, required_start, required_end, accepted_gaps)
    plan = _plan_nightly_repair(
        scheduled_day,
        scope,
        datasets,
        max_attempts,
        retry_limit,
        budget_deadline,
        automatic=automatic,
    )
    orchestration_errors: set[str] = set()
    retry_results: dict[str, dict[str, object]] = {}
    holes_results: dict[str, dict[str, object]] = {}
    refresh_results: dict[str, dict[str, object]] = {}
    deferred_datasets: list[str] = []
    stage_run = _RepairStageRun(
        scheduled_day,
        {
            "source": source,
            "required_start": required_start,
            "required_end": required_end,
            "accepted_gaps": accepted_gaps,
        },
        budget_deadline,
        enumeration,
        plan.excluded_dates,
        deferred_datasets,
        orchestration_errors,
    )
    # 近端优先（local-095 T1）：晚发布近窗刷新排在空洞扫描之前。
    for stage, results, stage_datasets, operation, parameters in (
        (
            "retry",
            retry_results,
            plan.retry_datasets,
            retry_failed_flow,
            {"max_attempts": max_attempts, "limit": retry_limit},
        ),
        (
            "late_refresh",
            refresh_results,
            plan.refresh_datasets,
            repair_holes_flow,
            {"refetch_window_days": LATE_PUBLISHING_REFRESH_WINDOW_DAYS},
        ),
        ("holes", holes_results, plan.holes_datasets, repair_holes_flow, {}),
    ):
        _run_stage(stage, results, stage_datasets, operation, parameters, stage_run)

    # 汇总结果
    total_retried = _count(retry_results, "retried_count")
    total_repaired = _count(holes_results, "repaired_count")
    total_refreshed = _count(refresh_results, "repaired_count")
    isolated_skipped = _count(holes_results, "isolated_count") + _count(
        refresh_results, "isolated_count"
    )
    pending_beyond_budget = _count(holes_results, "pending_beyond_budget") + _count(
        refresh_results, "pending_beyond_budget"
    )

    if resume_close and perf_counter() < budget_deadline:
        close_publications = _scheduled_close_repair(
            scheduled_day, required_start, max_attempts, budget_deadline
        )
    close_blocked_dates = [
        str(receipt["trade_date"])
        for receipt in close_publications
        if receipt["status"] == "blocked"
    ]
    # #658 批次1B：终态按账本当前未解决行判定——三个 flow 全部执行后重查
    # (dataset, source, trade_date)，先 retry 失败后 holes/refresh 成功的不算
    # 最终失败；耗尽/非瞬态持续可见，不以本轮尝试次数加总冒充终态。
    with create_ingestion_bundle(source=source) as bundle:
        final_unresolved = bundle.retry_manager.final_failure_state(
            max_attempts=max_attempts,
        )
        unobserved_remaining = _unobserved_keys(
            bundle,
            plan.probe_datasets,
            source,
            required_start,
            required_end,
            accepted_gaps,
        )
        message = (
            "修补完成: 重试 "
            + f"{total_retried} 个任务, 修补 {total_repaired} 个空洞, "
            + f"近窗刷新 {total_refreshed} 个会话"
            + f", 隔离 {plan.isolated_count} 个窗口外耗尽键"
            + f", 历史债 {plan.history_debt} 项"
            + _budget_suffix(pending_beyond_budget, deferred_datasets)
            + (
                f"; 必需窗口内未解键自首个尝试起已历 {plan.required_nights} 夜"
                if plan.required_nights
                else ""
            )
            + _final_unresolved_suffix(final_unresolved)
        )
        summary: dict[str, object] = {
            "retry_datasets": plan.retry_datasets,
            "holes_datasets": plan.holes_datasets,
            "refresh_datasets": plan.refresh_datasets,
            "total_retried": total_retried,
            "total_repaired": total_repaired,
            "total_refreshed": total_refreshed,
            "excluded_failure_groups": plan.excluded_groups,
            "final_unresolved": final_unresolved,
            "enumeration": enumeration.model_dump(),
            "history_debt": plan.history_debt,
            "isolated_count": plan.isolated_count,
            "isolated_skipped": isolated_skipped,
            "pending_beyond_budget": pending_beyond_budget,
            "close_blocked_dates": close_blocked_dates,
            "budget_deferred_datasets": deferred_datasets,
            "max_nights_since_first_attempt": plan.required_nights,
            "probed_unobserved_keys": plan.probed,
            "unobserved_required_keys": unobserved_remaining,
            "message": message,
        }
        # 阻断夜拿不到返回值：汇总在终态判定之前落进 close 事件证据。
        log_scheduled_outcome(
            message,
            event="repair_nightly_summary",
            flow_run_id=flow_run.id,
            scheduled_date=scheduled_day,
            history_debt=plan.history_debt,
            isolated_count=plan.isolated_count,
            isolated_skipped=isolated_skipped,
            pending_beyond_budget=pending_beyond_budget,
            max_nights_since_first_attempt=plan.required_nights,
            close_blocked_dates=close_blocked_dates,
            probed_unobserved_keys=plan.probed,
            unobserved_required_keys=unobserved_remaining,
        )
        if unobserved_remaining:
            dataset, day = unobserved_remaining[0]
            raise RepairIncomplete(
                f"{len(unobserved_remaining)} required keys have no observation;"
                + f" first={dataset}/{source}/{day}"
            )
        required_state = bundle.retry_manager.require_resolved(
            datasets=datasets,
            start=required_start,
            end=required_end,
            accepted_gaps=accepted_gaps,
            pending_publication=plan.pending_publication,
        )
    _require_successful_repair(orchestration_errors, close_blocked_dates)
    return {
        "close_publications": close_publications,
        "required_state": required_state,
        "retry_result": retry_results,
        "holes_result": holes_results,
        "refresh_result": refresh_results,
        "summary": summary,
    }


def _scheduled_close_repair(
    scheduled_day: str,
    required_start: str,
    max_attempts: int,
    deadline: float,
    *,
    current_only: bool = False,
) -> list[dict[str, object]]:
    return resume_close_sessions(
        scheduled_day,
        max_attempts=max_attempts,
        required_start=date.fromisoformat(required_start),
        budget_deadline=deadline,
        current_only=current_only,
    )


@dataclass(frozen=True, slots=True)
class _RepairScope:
    source: str
    start: str
    end: str
    accepted_gaps: list[dict[str, str]] | None


@dataclass(frozen=True, slots=True)
class _NightlyRepairPlan:
    retry_datasets: list[str]
    refresh_datasets: list[str]
    holes_datasets: list[str]
    probe_datasets: tuple[str, ...]
    probed: list[dict[str, object]]
    pending_publication: frozenset[tuple[str, str, str]]
    excluded_groups: list[dict[str, object]]
    excluded_dates: dict[str, set[str]]
    isolated_count: int
    required_nights: int
    history_debt: int


def _plan_nightly_repair(
    scheduled_day: str,
    scope: _RepairScope,
    datasets: list[str] | None,
    max_attempts: int,
    retry_limit: int,
    deadline: float,
    *,
    automatic: bool,
) -> _NightlyRepairPlan:
    effective = margin_first_fetch_effective_on() if automatic else None
    day = date.fromisoformat(scheduled_day)
    restrict_margin = effective is not None and day >= effective
    margin_exclusion: str | None = None
    pending_publication: set[tuple[str, str, str]] = set()
    with create_ingestion_bundle(source=scope.source) as bundle:
        retries, excluded_groups = (
            bundle.retry_manager.compensation_selection(max_attempts=max_attempts)
            if datasets is None
            else (list(datasets), [])
        )
        ledger: UnresolvedScope = bundle.retry_manager.unresolved_by_scope(
            datasets=datasets,
            start=scope.start,
            end=scope.end,
            accepted_gaps=scope.accepted_gaps,
        )
        probes = _observation_datasets(datasets)
        if automatic:
            sessions = bundle.metadata_facade.list_trading_days(scope.start, scope.end)
            pending_publication.update(
                ("fund_share", session, code)
                for session in sessions
                for code in FUND_SHARE_PENDING_ERRORS
            )
            pending_publication.update(
                ("pledge_ratio", session, "EMPTY_DATA_UNEXPECTED")
                for session in sessions
                if pledge_report_pending(session, day)
            )
            retries = [name for name in retries if name != "fund_share"]
            probes = tuple(name for name in probes if name != "fund_share")
        if restrict_margin:
            # The dedicated 09:50 deployment owns the first attempt. The
            # near-window refresh only repairs older dates here.
            previous, known = bundle.metadata_facade.previous_session_or_gap(day)
            margin_exclusion = previous.isoformat() if known else None
            scheduled = flow_run.scheduled_start_time.astimezone(
                ZoneInfo("Asia/Shanghai")
            )
            if (
                margin_exclusion
                and scheduled.date() == day
                and scheduled.time() < MARGIN_FIRST_FETCH
            ):
                pending_publication.update(
                    ("margin_trading", margin_exclusion, code)
                    for code in ("EMPTY_DATA_UNEXPECTED", "MARGIN_COVERAGE_PENDING")
                )
            retries = [name for name in retries if name != "margin_trading"]
            probes = tuple(name for name in probes if name != "margin_trading")
        unobserved = _unobserved_keys(
            bundle, probes, scope.source, scope.start, scope.end, scope.accepted_gaps
        )
        probed = _observe_unattempted(bundle, unobserved[:retry_limit], deadline)

    holes = list(CONSUMER_CRITICAL_HOLE_DATASETS if datasets is None else datasets)
    refresh = list(LATE_PUBLISHING_REFRESH_DATASETS) if datasets is None else []
    tonight = set(holes + refresh)
    isolated = {
        name: dates
        for name, dates in ledger.exhausted_outside(max_attempts).items()
        if name in tonight
    }
    isolated_count = sum(len(dates) for dates in isolated.values())
    if restrict_margin:
        if margin_exclusion is None:
            refresh.remove("margin_trading")
        else:
            isolated.setdefault("margin_trading", set()).add(margin_exclusion)
    if excluded_groups:
        logger.warning(
            "非瞬态失败不自动补偿, 待人工裁决",
            event="repair_excluded_failure_groups",
            groups=excluded_groups,
        )
    return _NightlyRepairPlan(
        retries,
        refresh,
        holes,
        probes,
        probed,
        frozenset(pending_publication),
        excluded_groups,
        isolated,
        isolated_count,
        ledger.max_nights_since_first_attempt(
            scheduled_day, night_end=NIGHTLY_REPAIR_END
        ),
        sum(1 for log in ledger.outside if log.dataset in tonight),
    )


@dataclass(frozen=True, slots=True)
class _RepairStageRun:
    scheduled_day: str
    scope: dict[str, object]
    deadline: float
    enumeration: RepairEnumeration
    isolated: dict[str, set[str]]
    deferred_datasets: list[str]
    orchestration_errors: set[str]


def _run_stage(
    stage: str,
    results: dict[str, dict[str, object]],
    stage_datasets: list[str],
    operation: Callable[..., dict[str, object]],
    parameters: Mapping[str, object],
    run: _RepairStageRun,
) -> None:
    started, clock = datetime.now(UTC), perf_counter()
    for dataset in stage_datasets:
        remaining = run.deadline - perf_counter()
        if remaining <= 0:
            # 预算耗尽后不再启动新的数据集；它的剩余量要扫描才知道，按数据集记名。
            run.deferred_datasets.append(dataset)
            results[dataset] = {"dataset": dataset, "budget_deferred": True}
            continue
        # 重试受 retry_limit 约束，只需要开工前的预算检查。
        step_limits = (
            {}
            if stage == "retry"
            else {
                "limits": HoleStepLimits(
                    parallel=run.enumeration.parallel,
                    scan_window_days=run.enumeration.hole_window_days,
                    excluded_dates=tuple(sorted(run.isolated.get(dataset, ()))),
                    budget_seconds=remaining,
                )
            }
        )
        results[dataset] = _repair_step(
            operation,
            dataset,
            run.orchestration_errors,
            **run.scope,
            **parameters,
            **step_limits,
        )
    _record_repair_stage(stage, run.scheduled_day, started, clock, results)


def _observation_datasets(datasets: list[str] | None) -> tuple[str, ...]:
    if datasets is not None:
        return tuple(datasets)
    return tuple(
        dataset.value
        for tier in (TaskTier.T0_META, TaskTier.T1_INCREMENTAL)
        for dataset in get_datasets_by_tier(tier)
    )


def _unobserved_keys(
    bundle: IngestionBundle,
    datasets: tuple[str, ...],
    source: str,
    start: str,
    end: str,
    accepted_gaps: list[dict[str, str]] | None,
) -> tuple[tuple[str, str], ...]:
    return tuple(
        (dataset, day)
        for dataset, day in bundle.backfill_manager.unobserved_required_keys(
            datasets, source, start, end
        )
        if not any(
            gap["dataset"] == dataset
            and gap["source"] == source
            and gap["error_code"] == "NEVER_ATTEMPTED"
            and gap["start"] <= day <= gap["end"]
            for gap in accepted_gaps or ()
        )
    )


def _observe_unattempted(
    bundle: IngestionBundle, keys: tuple[tuple[str, str], ...], deadline: float
) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    for dataset, day in keys:
        if perf_counter() >= deadline:
            break
        try:
            outcome = bundle.coordinator.ingest_date(dataset, day, force=True)
        except Exception:
            logger.exception(
                "repair_observation_probe_crashed", dataset=dataset, trade_date=day
            )
            results.append({"dataset": dataset, "trade_date": day, "status": "crashed"})
            continue
        results.append(
            {
                "dataset": dataset,
                "trade_date": day,
                "status": outcome.status,
                "error": outcome.error,
            }
        )
    return results


def _require_successful_repair(
    orchestration_errors: set[str], close_blocked_dates: list[str]
) -> None:
    if orchestration_errors:
        raise RuntimeError(
            f"repair orchestration failed: {sorted(orchestration_errors)}"
        )
    if close_blocked_dates:
        raise RuntimeError(f"close recovery blocked: {', '.join(close_blocked_dates)}")


def _count(results: dict[str, dict[str, object]], key: str) -> int:
    """各步结果里某个计数字段的合计；出错或顺延的步骤没有该字段。"""
    return sum(cast(int, value.get(key, 0)) for value in results.values())


def _budget_suffix(pending: int, deferred: list[str]) -> str:
    """预算后缀：超限即停时如实报告剩余数与顺延的数据集。"""
    if not pending and not deferred:
        return ""
    return f"; 预算耗尽, 剩余 {pending} 项待办" + (
        f", 顺延 {len(deferred)} 个数据集" if deferred else ""
    )


def _record_repair_stage(
    stage: str,
    scheduled_day: str,
    start: datetime,
    clock: float,
    results: dict[str, dict[str, object]],
) -> None:
    log_scheduled_outcome(
        "Repair stage outcome",
        event="repair_stage_outcome",
        flow_run_id=flow_run.id,
        scheduled_date=scheduled_day,
        stage=stage,
        started_at=start.isoformat(),
        ended_at=datetime.now(UTC).isoformat(),
        duration_seconds=perf_counter() - clock,
        work_count=_count(
            results, "retried_count" if stage == "retry" else "repaired_count"
        ),
        isolated_skipped=_count(results, "isolated_count"),
        pending_beyond_budget=_count(results, "pending_beyond_budget"),
    )


def _required_window(
    source: str, start: str | None, end: str | None
) -> tuple[str, str]:
    """日常默认近五个交易日，历史消费者显式覆盖此范围。"""
    end = end or datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    if start is None:
        with create_ingestion_bundle(source=source) as bundle:
            days = bundle.metadata_facade.list_trading_days("2014-01-01", end)
        if not days:
            raise ValueError("repair requires a populated trading calendar")
        start = days[-LATE_PUBLISHING_REFRESH_WINDOW_DAYS:][0]
    return start, end


def _repair_step(
    operation: Callable[..., dict[str, object]],
    dataset: str,
    errors: set[str],
    **parameters: object,
) -> dict[str, object]:
    """单个补偿失败不阻断兄弟任务；后续成功可治愈同一数据集。"""
    try:
        result = operation(dataset=dataset, **parameters)
        errors.discard(dataset)
        return result
    except Exception as exc:
        # 阻断不是编排错误；这一步阻断前已完成的计数随异常带出，汇总才如实。
        blocked = isinstance(exc, RepairIncomplete)
        if not blocked:
            errors.add(dataset)
        logger.exception(
            "数据集补偿失败", dataset=dataset, error_type=type(exc).__name__
        )
        return {
            "dataset": dataset,
            "error": f"{type(exc).__name__}: {exc}",
            **(exc.details if blocked else {}),
        }


def _blocking_verdict(
    counts: dict[str, object], require: Callable[[], dict[str, object]]
) -> dict[str, object]:
    """单步的终态判定：必需范围仍有未解键时照常阻断，并把本步计数挂到异常上。"""
    try:
        return require()
    except RepairIncomplete as exc:
        raise RepairIncomplete(str(exc), details=counts) from exc


def _final_unresolved_suffix(final_unresolved: dict[str, object]) -> str:
    """终态后缀：有遗留未解决失败时如实报告，不静默绿色收尾."""
    unresolved_total = cast(int, final_unresolved.get("unresolved_total", 0))
    if unresolved_total <= 0:
        return ""
    exhausted = sum(
        cast(int, group["exhausted"])
        for group in cast(
            list[dict[str, object]], final_unresolved.get("unresolved_groups", [])
        )
    )
    return (
        f"; 遗留未解决 {unresolved_total} 项"
        f"(其中重试耗尽 {exhausted} 项, 样本与分桶见 final_unresolved)"
    )


@flow(
    name="margin-published-refresh",
    description="按交易日历刷新上一交易日两融并保留首次观察",
)
def margin_published_refresh_flow(finalize: bool = False) -> dict[str, object]:
    """定时任务以计划日归属证据，迟执行不能把其他日期冒充准时。"""
    shanghai = ZoneInfo("Asia/Shanghai")
    scheduled = flow_run.scheduled_start_time.astimezone(shanghai)
    effective = margin_first_fetch_effective_on()
    if not finalize and effective is not None and scheduled.date() >= effective:
        # Prefect may launch just ahead of the cron boundary. Read the actual
        # clock again once due so a source event never enters the earlier cutoff.
        while (remaining := (scheduled - datetime.now(shanghai)).total_seconds()) > 0:
            sleep(remaining)
    with create_ingestion_bundle(source="tushare") as bundle:
        return bundle.published_refresh.margin(
            scheduled_day=scheduled.date().isoformat(),
            finalize=finalize,
            first_fetch_on=effective,
        )


def _etf_share_sessions(
    calendar: MetadataQueryFacade, scheduled_day: date
) -> tuple[list[str], date | None]:
    """Select known recent sessions without searching past a calendar gap."""
    day = scheduled_day
    sessions: list[str] = []
    for _ in range(LATE_PUBLISHING_REFRESH_WINDOW_DAYS):
        day, known = calendar.previous_session_or_gap(day)
        if not known:
            return sessions, day
        sessions.append(day.isoformat())
    return sessions, None


@flow(name="etf-share-published-refresh", description="早间补取未齐的沪深 ETF 日份额")
def etf_share_published_refresh_flow() -> dict[str, object]:
    """Use the scheduled day to select sessions and the actual clock for evidence."""
    shanghai = ZoneInfo("Asia/Shanghai")
    scheduled = flow_run.scheduled_start_time.astimezone(shanghai)
    scheduled_day = scheduled.date().isoformat()
    if scheduled.time() < ETF_SHARE_FIRST_FETCH:
        return {"status": "not_due", "scheduled_day": scheduled_day}
    while (remaining := (scheduled - datetime.now(shanghai)).total_seconds()) > 0:
        sleep(remaining)
    container = make_app_container()
    try:
        with create_ingestion_bundle(source="tushare", _container=container) as bundle:
            sessions, calendar_gap = _etf_share_sessions(
                bundle.metadata_facade, scheduled.date()
            )
            if not sessions:
                raise RuntimeError(f"ETF share calendar missing at {calendar_gap}")
            results = [
                bundle.coordinator.ingest_date("fund_share", day) for day in sessions
            ]
            if close_publication_enabled():
                container.get(WorkstationBaselineService).refresh_listed_share()
    finally:
        container.close()

    failures = [item for item in results if item.status == "failed"]
    unexpected = [
        item for item in failures if item.error not in FUND_SHARE_PENDING_ERRORS
    ]
    failure_detail = None
    if calendar_gap is not None:
        failure_detail = f"ETF share calendar missing at {calendar_gap}"
    elif unexpected:
        first = unexpected[0]
        failure_detail = f"ETF share {first.trade_date}: {first.error or first.message}"
    status = (
        "failed"
        if failure_detail
        else "pending_publication"
        if failures
        else "complete"
    )
    log_scheduled_outcome(
        "ETF share morning refresh",
        event="etf_share_refresh_outcome",
        dataset="fund_share",
        source="tushare",
        flow_run_id=flow_run.id,
        scheduled_date=scheduled_day,
        trade_date=sessions[0],
        outcome=status,
        failed_count=len(failures),
        failure_detail=failure_detail,
    )
    if failure_detail:
        raise RuntimeError(failure_detail)
    return {
        "status": status,
        "scheduled_day": scheduled_day,
        "trade_date": sessions[0],
        "sessions": [
            {"trade_date": item.trade_date, "status": item.status, "error": item.error}
            for item in results
        ],
    }


@flow(name="fred-published-refresh", description="FRED按既定系列频率有界回看")
def fred_published_refresh_flow() -> dict[str, object]:
    """独立 source=fred，避免以中国宏观入口覆盖美国系列。"""
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    with create_ingestion_bundle(source="fred") as bundle:
        return bundle.published_refresh.fred(day=day)
