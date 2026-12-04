"""
每日增量摄取 Flow。

该模块实现 T0 → T1 → T3 的依赖编排：
- T0: 元数据任务（calendar, stock_basic, etf_basic）
- T1: 增量任务（etf_daily, stock_daily, stock_status, adj_factor, fund_adj）
- T3: 数据质量检查（覆盖所有有 DQ 规则的数据集）

Flow 功能：
- 非交易日跳过逻辑
- 汇总所有结果
- 触发 DQC 检查

使用 Prefect 原生依赖机制（@task + wait_for）实现声明式编排。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime
from itertools import chain
from typing import Any, cast
from zoneinfo import ZoneInfo

from ditto_application.config import (
    DatasetRef,
    IngestionScope,
    TaskTier,
    get_dataset_config_by_value,
    get_datasets_by_tier,
    get_parallel_datasets,
    resolve_ingestion_scope,
)
from ditto_application.fund_share_coverage import FUND_SHARE_PENDING_ERRORS
from ditto_application.processes.ingestion.result_handler import (
    count_results,
    ingestion_failure_details,
)
from ditto_platform.foundation import logger
from prefect import flow, task
from prefect.futures import PrefectFuture
from prefect.runtime import flow_run

from ditto_apps.close_events import log_scheduled_outcome
from ditto_apps.config.runtime import margin_first_fetch_effective_on
from ditto_apps.jobs.close_session import close_publication_enabled
from ditto_apps.jobs.tasks import (
    create_ingest_task_t0,
    create_ingest_task_t1_adj,
    create_ingest_task_t1_bars,
    dq_batch_check,
)
from ditto_apps.jobs.tasks.dq_batch import run_dq_batch_check
from ditto_apps.jobs.tasks.dq_reconcile import (
    dq_reconcile_adj_factor,
    run_dq_reconcile_adj_factor,
)
from ditto_apps.jobs.tasks.fuyao_dump import fuyao_dump_adjustment_factors
from ditto_apps.jobs.tasks.t0_meta import run_ingest_dataset
from ditto_apps.registry import create_ingestion_bundle


class DailyIngestionBusinessFailure(RuntimeError):
    """
    夜间摄取存在业务 FAIL（#623 状态一致传播）。

    10-27/10-28/10-29 实证：业务 FAIL（限流/代码错误）与 Prefect
    COMPLETED 并存，告警不可行动。flow 在全部任务跑完、汇总构建并
    留痕后抛出本异常，使 flow run 状态与业务结果一致；消息携带
    逐数据集 error 与失败分类。EOD 编排消费摄取结果自行降级告警，
    以 ``fail_on_business_failure=False`` 显式退出本行为。
    """


def _crashed_ingestion_result(
    dataset: str, trade_date: str, exc: Exception
) -> dict[str, object]:
    """
    票 local-031：单数据集崩溃/超时（含 Prefect task 超时）的降级结果。

    转为 failed 结果（UNKNOWN_ERROR，#623 词汇表既有码）而非放任异常
    劫持链尾——失败可见性由 ``_raise_on_business_failure`` 保持响亮；
    dqc/reconcile 尾部恒跑（11-06/11-13 两次同模式断链实锤，票
    local-019 留档）。except Exception 是隔离层语义（转换非吞掉），
    KeyboardInterrupt/SystemExit 仍穿透。
    """
    logger.error(
        "ingest task crashed; failure isolated to its dataset",
        event="ingestion_task_crash",
        dataset=dataset,
        trade_date=trade_date,
        error=f"{type(exc).__name__}: {exc}",
    )
    return {
        "dataset": dataset,
        "trade_date": trade_date,
        "status": "failed",
        "row_count": None,
        "checksum": None,
        "message": f"{type(exc).__name__}: {exc}",
        "error": "UNKNOWN_ERROR",
    }


def _ingest_isolated(
    *,
    dataset: DatasetRef,
    trade_date: str,
    source: str,
    force: bool,
) -> dict[str, object]:
    """同步路径的单数据集隔离（票 local-031，语义同 _crashed_ingestion_result）。"""
    try:
        return run_ingest_dataset(
            dataset=dataset,
            trade_date=trade_date,
            source=source,
            force=force,
        )
    except Exception as exc:
        return _crashed_ingestion_result(dataset.value, trade_date, exc)


def _collect_results_isolated(
    pairs: Iterable[tuple[PrefectFuture[dict[str, object]], str]],
    *,
    trade_date: str,
) -> dict[str, dict[str, object]]:
    """
    Isolate per-future crashes on the Prefect collection path.

    票 local-031：单任务崩溃/超时转降级结果，不剥夺其余数据集与链尾
    dqc/reconcile。
    """
    results: dict[str, dict[str, object]] = {}
    for future, dataset in pairs:
        try:
            payload = future.result()
            actual_dataset = payload.get("dataset")
            actual_day = payload.get("trade_date")
            actual = (actual_dataset, actual_day)
            if actual != (dataset, trade_date):
                raise ValueError(f"Ingestion result identity mismatch: {actual!r}")
        except Exception as exc:
            payload = _crashed_ingestion_result(dataset, trade_date, exc)
        results[dataset] = payload
    return results


def _index_results(
    raw_results: Iterable[dict[str, object]],
) -> dict[str, dict[str, object]]:
    """按 dataset 统一索引同步结果与 Prefect future 结果。"""
    results: dict[str, dict[str, object]] = {}
    for result in raw_results:
        dataset_name = cast(str, result.get("dataset", "unknown"))
        results[dataset_name] = result
    return results


def _dataset_value(dataset: object) -> str:
    value = getattr(dataset, "value", None)
    return value if isinstance(value, str) else ""


def _scheduled_run_date() -> str | None:
    """
    Prefect 定时触发的计划日（Asia/Shanghai 日历日）。

    非 flow 运行上下文（CLI/单测）返回 None。读取异常时告警并返回 None：
    调用方退回执行时墙钟——迟执行补跑会因此归属执行日而非计划日，
    该退化须在运行日志中可见（correctness #613 F2）。
    """
    try:
        from prefect.runtime import flow_run as runtime_flow_run  # noqa: PLC0415
    except Exception:  # pragma: no cover - prefect 缺失仅出现于极端裁剪环境
        return None
    try:
        scheduled = runtime_flow_run.scheduled_start_time
    except Exception as exc:
        logger.warning(
            "scheduled_start_time read failed; late run may fall back to "
            + "execution day",
            error=str(exc),
        )
        return None
    if scheduled is None:
        return None
    return scheduled.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()


def resolve_trade_date(trade_date: str) -> str:
    """
    空 trade_date 解析为计划运行日的 Asia/Shanghai 日历日。

    Prefect 3.6 部署参数对纯字符串原样透传（`{{ date }}` 不再运行时渲染），
    定时触发必须由 flow 运行时自取日期。优先取 scheduled_start_time：
    迟执行的补跑（worker 宕机恢复后）仍归属计划日；非 Prefect 上下文
    退回墙钟当日。显式传入的日期原样保留。
    """
    if trade_date:
        return trade_date
    scheduled_date = _scheduled_run_date()
    if scheduled_date is not None:
        return scheduled_date
    return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def _daily_metadata_source(dataset: DatasetRef, source: str) -> str:
    """Observe maintained reference declarations alongside the main-source data."""
    if dataset.value == "etf_reference" and source == "tushare":
        return "config"
    return source


def _daily_ingestion_scope(
    required_datasets: tuple[str, ...] | None,
    *,
    defer_margin: bool = False,
) -> IngestionScope:
    """Select the required closure, reserving active margin refreshes for T+1."""
    scope = (
        resolve_ingestion_scope(required_datasets)
        if required_datasets is not None
        else IngestionScope(
            t0_datasets=tuple(get_datasets_by_tier(TaskTier.T0_META)),
            t1_levels=tuple(
                tuple(level) for level in get_parallel_datasets(TaskTier.T1_INCREMENTAL)
            ),
        )
    )
    if not defer_margin:
        return scope
    return IngestionScope(
        t0_datasets=scope.t0_datasets,
        t1_levels=tuple(
            tuple(dataset for dataset in level if dataset.value != "margin_trading")
            for level in scope.t1_levels
        ),
    )


def run_check_trading_day(trade_date: str) -> bool:
    """执行交易日判断业务，供 Prefect task 与同步 CLI 共用。"""
    with create_ingestion_bundle() as bundle:
        if not close_publication_enabled():
            return bundle.metadata_facade.is_trading_day(trade_date)
        calendar = bundle.metadata_facade
        status = calendar.calendar_status(trade_date)
        if status == "missing":
            bundle.coordinator.ingest_date("calendar", trade_date, force=True)
            status = calendar.calendar_status(trade_date)
        if status == "missing":
            raise ValueError(
                f"close ingestion requires calendar evidence for {trade_date}"
            )
        return status == "open"


@task(name="check_trading_day")
def check_trading_day(trade_date: str) -> bool:
    """
    检查指定日期是否为交易日。

    Args:
        trade_date: 交易日期 (YYYY-MM-DD)

    Returns:
        是否为交易日

    """
    return run_check_trading_day(trade_date)


def _skipped_ingestion_result(trade_date: str) -> dict[str, object]:
    """构造非交易日稳定结果。"""
    return {
        "trade_date": trade_date,
        "skipped": True,
        "reason": "非交易日",
        "t0_results": {},
        "t1_results": {},
        "dqc_results": {},
        "reconcile_results": {},
        "fuyao_dump": None,
        "summary": {
            "trade_date": trade_date,
            "total_tasks": 0,
            "success_count": 0,
            "failed_count": 0,
            "skipped_count": 0,
        },
    }


def _completed_ingestion_result(
    *,
    trade_date: str,
    t0_results: dict[str, dict[str, object]],
    t1_results: dict[str, dict[str, object]],
    dqc_results: dict[str, Any],
    reconcile_results: dict[str, Any],
    fuyao_dump: dict[str, object] | None = None,
) -> dict[str, object]:
    """
    由同一业务结果构造同步与 Prefect 返回契约.

    fuyao dump 刷新仅在 Prefect 例行链执行（sync/CLI 路径不触网）；
    None 表示本路径未运行 dump 任务。
    """
    all_results = {**t0_results, **t1_results}
    counts = count_results(all_results)
    failed_details = ingestion_failure_details(all_results)
    reconcile_skipped = reconcile_results.get("skipped") is True
    reconcile_skip_reason = reconcile_results.get("skip_reason")
    return {
        "trade_date": trade_date,
        "skipped": False,
        "reason": None,
        "t0_results": t0_results,
        "t1_results": t1_results,
        "dqc_results": dqc_results,
        "reconcile_results": reconcile_results,
        "fuyao_dump": fuyao_dump,
        "summary": {
            "trade_date": trade_date,
            "total_tasks": len(all_results),
            "success_count": counts.success,
            "failed_count": counts.failed,
            "skipped_count": counts.skipped,
            # #623：业务失败明细（error + 失败分类）与对账降级可见性
            "failed_datasets": failed_details,
            "reconcile_skipped": reconcile_skipped,
            "reconcile_skip_reason": (
                reconcile_skip_reason
                if isinstance(reconcile_skip_reason, str)
                else None
            ),
        },
    }


def _raise_on_business_failure(
    result: dict[str, object],
    *,
    fail_on_business_failure: bool,
    allow_pending_fund_share: bool,
) -> None:
    """Propagate blockers while allowing recent optional shares to arrive later."""
    if not fail_on_business_failure:
        return
    summary = cast(dict[str, object], result.get("summary", {}))
    failed_count = cast(int, summary.get("failed_count", 0))
    if failed_count <= 0:
        return
    details = cast(
        list[dict[str, str]],
        summary.get("failed_datasets", []),
    )
    if allow_pending_fund_share:
        blockers = [
            item
            for item in details
            if item["dataset"] != "fund_share"
            or item["error"] not in FUND_SHARE_PENDING_ERRORS
        ]
        failed_count -= len(details) - len(blockers)
        details = blockers
    if failed_count <= 0:
        return
    trade_date = cast(str, result.get("trade_date", ""))
    digest = ", ".join(
        f"{item['dataset']}({item['error']}/{item['kind']})" for item in details
    )
    logger.error(
        "daily ingestion business failures",
        event="daily_ingestion_business_failure",
        trade_date=trade_date,
        failed_count=failed_count,
        details=details,
    )
    msg = (
        f"daily-ingestion {trade_date}: {failed_count} dataset failure(s) "
        f"[dataset(error/kind)]: {digest}"
    )
    raise DailyIngestionBusinessFailure(msg)


def _recent_fund_share_day(trade_date: str) -> bool:
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    return (today - date.fromisoformat(trade_date)).days in (0, 1)


def run_daily_ingestion(
    trade_date: str = "",
    source: str = "tushare",
    force: bool = False,
    required_datasets: tuple[str, ...] | None = None,
) -> dict[str, object]:
    """
    顺序执行每日摄取业务，可限制为策略依赖闭包。

    trade_date 为空时取 Asia/Shanghai 当日（定时触发路径）。

    仅同步执行 T0/T1/T3 业务函数与 adj_factor 对账；fuyao dump 例行刷新
    只在 Prefect 部署链运行（不触网，保持 CLI/测试确定性，#617）。
    """
    trade_date = resolve_trade_date(trade_date)
    if not run_check_trading_day(trade_date):
        return _skipped_ingestion_result(trade_date)

    scope = _daily_ingestion_scope(required_datasets)
    t0_results = _index_results(
        _ingest_isolated(
            dataset=dataset,
            trade_date=trade_date,
            source=_daily_metadata_source(dataset, source),
            force=force,
        )
        for dataset in scope.t0_datasets
    )

    t1_results = _index_results(
        _ingest_isolated(
            dataset=dataset,
            trade_date=trade_date,
            source=source,
            force=force,
        )
        for level in scope.t1_levels
        for dataset in level
    )
    ingestion_results = {**t0_results, **t1_results}
    dqc_results = run_dq_batch_check(
        trade_date=trade_date,
        datasets=list(ingestion_results),
        market_wide=True,
        ingestion_results=ingestion_results,
    )
    reconcile_results = run_dq_reconcile_adj_factor(trade_date)
    return _completed_ingestion_result(
        trade_date=trade_date,
        t0_results=t0_results,
        t1_results=t1_results,
        dqc_results=dqc_results,
        reconcile_results=reconcile_results,
    )


@flow(name="daily-ingestion", description="每日增量数据摄取流程")
def daily_ingestion_flow(
    trade_date: str = "",
    source: str = "tushare",
    force: bool = False,
    required_datasets: tuple[str, ...] | None = None,
    fail_on_business_failure: bool = True,
) -> dict[str, object]:
    """
    每日增量数据摄取流程。

    该流程实现 T0 → T1 → T3 的依赖编排：
    1. 验证交易日
    2. 提交例行 fuyao dump 刷新（与 T0/T1 并行，#617）
    3. 执行 T0 元数据任务（并行）
    4. 执行 T1 增量任务（并行，依赖 T0）
    5. 触发 T3 数据质量检查（覆盖所有有 DQ 规则的数据集）
    6. 例行 adj_factor 跨源对账（等待 DQC 与 fuyao dump，#515 A3）

    使用 Prefect 原生依赖机制（@task + wait_for）实现声明式编排。

    Args:
        trade_date: 交易日期 (YYYY-MM-DD)；为空时取 Asia/Shanghai 当日
            （定时部署触发路径，Prefect 3.6 参数模板不渲染 `{{ date }}`）
        source: 数据源名称
        force: 是否强制重新摄取
        required_datasets: 显式策略依赖；提供时仅执行其依赖闭包。
        fail_on_business_failure: 存在阻断本次用途的业务 FAIL 时抛
            :class:`DailyIngestionBusinessFailure` 使 flow run 状态与
            业务结果一致（#623）。消费摄取结果自行降级告警的编排
            （EOD pipeline）显式传 False。

    Returns:
        摄取结果字典，包含：
        - trade_date: 交易日期
        - skipped: 是否跳过（非交易日）
        - reason: 跳过原因
        - t0_results: T0 任务结果
        - t1_results: T1 任务结果
        - dqc_results: DQC 检查结果
        - summary: 汇总统计

    Raises:
        DailyIngestionBusinessFailure: fail_on_business_failure=True 且
            存在业务 FAIL（在汇总构建并留痕后抛出）。

    """
    # 0. 定时触发未携带日期时自取当日
    trade_date = resolve_trade_date(trade_date)

    # 1. 检查交易日
    is_trading = check_trading_day(trade_date=trade_date)

    # 如果非交易日，直接返回
    if not is_trading:
        return _record_skipped_ingestion(trade_date)

    effective = margin_first_fetch_effective_on()
    scope = _daily_ingestion_scope(
        required_datasets,
        defer_margin=source == "tushare"
        and effective is not None
        and datetime.now(ZoneInfo("Asia/Shanghai")).date() >= effective,
    )

    # 1.5 例行 fuyao adjustment-factors dump 刷新（#617）：纯源下载，与
    # T0/T1 并行；为链尾 adj_factor 对账提供当日 dump（陈旧守卫要求 dump
    # 日期 ≥ 目标交易日）。任务内自兜失败，status 字段显式报告。
    dump_future = fuyao_dump_adjustment_factors.submit()

    # 2. 提交 T0 任务（并行执行）
    t0_tasks: dict[str, PrefectFuture[dict[str, object]]] = {}
    for dataset in scope.t0_datasets:
        t0_task = create_ingest_task_t0(dataset)
        dependencies = get_dataset_config_by_value(dataset).depends_on
        t0_tasks[dataset.value] = t0_task.submit(
            trade_date=trade_date,
            source=_daily_metadata_source(dataset, source),
            force=force,
            wait_for=[t0_tasks[dependency.value] for dependency in dependencies],
        )
    t0_futures = list(t0_tasks.values())
    t0_named = [(future, name) for name, future in t0_tasks.items()]

    # 3. 提交 T1 任务（按依赖层级并行执行）
    # T1 数据集按依赖关系分层：
    # - Level 0: etf_daily, stock_daily (只依赖 T0)
    # - Level 1: stock_status/adj_factor/fund_adj (依赖日行情数据)
    t1_futures: list[PrefectFuture[dict[str, object]]] = []
    t1_named: list[tuple[PrefectFuture[dict[str, object]], str]] = []
    level_futures: list[list[PrefectFuture[dict[str, object]]]] = []

    for level_idx, level in enumerate(scope.t1_levels):
        # 确定等待的任务：第一层等待 T0，后续层等待前面所有层
        if level_idx == 0:
            wait_for_futures = t0_futures
        else:
            # 收集前面所有层的 futures
            wait_for_futures = list(chain.from_iterable(level_futures))

        current_level_futures: list[PrefectFuture[dict[str, object]]] = []
        for dataset in level:
            # 根据数据集类型选择对应的 task 创建函数
            if _dataset_value(dataset) in {"adj_factor", "fund_adj"}:
                task = create_ingest_task_t1_adj(dataset)
            else:
                task = create_ingest_task_t1_bars(dataset)

            future = task.submit(
                trade_date=trade_date,
                source=source,
                force=force,
                wait_for=wait_for_futures,
            )
            current_level_futures.append(future)
            t1_futures.append(future)
            t1_named.append((future, _dataset_value(dataset)))

        # 记录本层的 futures，供后续层依赖
        level_futures.append(current_level_futures)

    # 4. 收集结果（票 local-031：逐任务隔离，崩溃/超时转降级结果不劫持链尾）
    t0_results = _collect_results_isolated(t0_named, trade_date=trade_date)
    t1_results = _collect_results_isolated(t1_named, trade_date=trade_date)
    ingestion_results = {**t0_results, **t1_results}

    # 5. 触发 DQC。票 local-031（对抗轴 F6）：不加 wait_for=t1_futures——
    # 上面的隔离收集已逐 future 阻塞（顺序保持），而 Prefect 的 wait_for
    # 会把上游 Failed 传播为下游 NotReady（UnfinishedRun），单任务崩溃
    # 再次劫持链尾；DQC 自身崩溃同样转降级结果，对账仍恒跑。
    dqc_future = dq_batch_check.submit(
        trade_date=trade_date,
        datasets=list(ingestion_results),
        market_wide=True,
        ingestion_results=ingestion_results,
    )
    try:
        dqc_results = cast(
            dict[str, Any],
            dqc_future.result(),
        )
    except Exception as exc:
        logger.error(
            "dq batch check crashed; degrading to per-dataset errors",
            event="dqc_task_crash",
            trade_date=trade_date,
            error=f"{type(exc).__name__}: {exc}",
        )
        dqc_results = {
            "trade_date": trade_date,
            "results_by_dataset": {
                dataset: {"status": "failed", "error": "UNKNOWN_ERROR"}
                for dataset in ingestion_results
            },
            "degraded": True,
        }

    # Collect the download's terminal result before submitting reconciliation.
    # A failed Prefect future degrades to an evidence receipt, not NotReady.
    try:
        fuyao_dump_result = cast(dict[str, object], dump_future.result())
    except Exception as exc:
        fuyao_dump_result = cast(
            dict[str, object],
            {"status": "failed", "message": f"{type(exc).__name__}: {exc}"},
        )

    reconcile_future = dq_reconcile_adj_factor.submit(
        trade_date=trade_date, dump=fuyao_dump_result
    )
    try:
        reconcile_results = cast(dict[str, Any], reconcile_future.result())
    except Exception as exc:
        logger.error(
            "dq reconcile crashed; degrading to skip",
            event="reconcile_task_crash",
            trade_date=trade_date,
            error=f"{type(exc).__name__}: {exc}",
        )
        reconcile_results = {
            "trade_date": trade_date,
            "dataset": "adj_factor",
            "passed": False,
            "skipped": True,
            "skip_reason": f"reconcile_task_crash: {type(exc).__name__}",
        }

    # 6. 汇总统计
    result = _completed_ingestion_result(
        trade_date=trade_date,
        t0_results=t0_results,
        t1_results=t1_results,
        dqc_results=dqc_results,
        reconcile_results=reconcile_results,
        fuyao_dump=fuyao_dump_result,
    )

    # 7. 业务 FAIL 不冒充可用：编排状态与业务结果一致传播（#623）。
    #    全部任务已跑完、汇总已构建留痕后才抛出——不牺牲兄弟数据集。
    return _finish_daily_ingestion(
        result,
        trade_date,
        fail_on_business_failure,
        allow_pending_fund_share=(
            source == "tushare"
            and required_datasets is None
            and _recent_fund_share_day(trade_date)
        ),
    )


def _finish_daily_ingestion(
    result: dict[str, object],
    trade_date: str,
    fail_on_business_failure: bool,
    *,
    allow_pending_fund_share: bool,
) -> dict[str, object]:
    _log_ingestion_outcome(result, trade_date)
    _raise_on_business_failure(
        result,
        fail_on_business_failure=fail_on_business_failure,
        allow_pending_fund_share=allow_pending_fund_share,
    )
    return result


def _log_ingestion_outcome(result: dict[str, object], trade_date: str) -> None:
    summary = cast(dict[str, object], result["summary"])
    log_scheduled_outcome(
        "Daily ingestion business outcome",
        event="daily_ingestion_outcome",
        outcome="closed" if result.get("skipped") is True else "completed",
        flow_run_id=flow_run.id,
        trade_date=trade_date,
        ended_at=datetime.now(UTC).isoformat(),
        failed_count=summary.get("failed_count"),
        success_count=summary.get("success_count"),
        skipped_count=summary.get("skipped_count"),
    )


def _record_skipped_ingestion(trade_date: str) -> dict[str, object]:
    result = _skipped_ingestion_result(trade_date)
    _log_ingestion_outcome(result, trade_date)
    return result
