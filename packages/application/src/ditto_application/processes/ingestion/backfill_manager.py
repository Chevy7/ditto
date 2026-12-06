"""全量回补管理器 — BackfillManager."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from time import perf_counter
from zoneinfo import ZoneInfo

from ditto_data.catalog import default_dataset_metadata
from ditto_data.catalog.source_health_evidence import SourceHealthEvidenceReader
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotReader
from ditto_data.ingestion.partition_state import (
    PartitionLifecycleReader,
    PartitionLifecycleStatus,
)
from ditto_data.models.ingestion import (
    BackfillResult,
    IngestionResult,
)
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.instrument import InstrumentIngestParams
from ditto_platform.foundation import logger

from ditto_application.catalog_freshness import (
    completed_covering_snapshot,
    observation_exemption,
    source_coverage_for_scope,
)
from ditto_application.exceptions import AppProcessError
from ditto_application.fund_share_coverage import fund_share_market_sources
from ditto_application.processes.ingestion.bootstrap_planner import (
    BootstrapChunk,
    BootstrapPlan,
    BootstrapPlanner,
)
from ditto_application.processes.ingestion.dataset_registry import (
    INDEX_WEIGHT_UNIVERSE,
)
from ditto_application.processes.ingestion.result_handler import count_results
from ditto_application.processes.ingestion.source_selection import (
    IngestionCoordinatorLike,
)

# 修补扫描上界时区：A 股数据车道以上海日历日定义"已过去的会话"。
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def repair_scan_horizon(now: datetime | None = None) -> str:
    """
    修补扫描的最新日期：上海昨日（ISO YYYY-MM-DD）。

    ``get_last_trading_day`` 返回的是日历表末端——交易日历提前数年
    发布，未来会话的数据尚未存在、对空洞修补恒为假阳性（#613 部署
    后 nightly repair 曾扫到 2027-12-31，每晚 ~1.1k 请求纯烧配额并
    灌 FAIL 账）。当日数据在 21:55 EOD 波前同样未发布，留给次日扫描。
    """
    current = now or datetime.now(_SHANGHAI)
    if current.tzinfo is None:
        # 朴素时钟在非上海宿主上会被 astimezone 当作宿主本地时间，
        # 得出错误的日界——拒绝而不是猜。
        raise AppProcessError(
            "repair_scan_horizon requires a timezone-aware datetime",
            details={"reason": "REPAIR_HORIZON_NAIVE_DATETIME"},
        )
    return (current.astimezone(_SHANGHAI).date() - timedelta(days=1)).isoformat()


@dataclass(frozen=True, slots=True)
class BackfillCompletionReaders:
    """The receipt and lifecycle readers that establish a completed backfill."""

    snapshots: ProviderSnapshotReader
    lifecycle: PartitionLifecycleReader


class BackfillManager:
    """全量回补管理器。"""

    def __init__(
        self,
        coordinator: IngestionCoordinatorLike,
        metadata_service: MetadataService,
        bootstrap_planner: BootstrapPlanner | None = None,
        *,
        completion_readers: BackfillCompletionReaders | None = None,
        fund_share_qualifies: Callable[[ProviderSnapshot, str], bool] | None = None,
        source_health_reader: SourceHealthEvidenceReader | None = None,
        publish_observations: Mapping[str, Callable[[], str]] | None = None,
    ) -> None:
        """
        初始化 BackfillManager。

        Args:
            coordinator: 摄取协调器端口。
            metadata_service: MetadataService 实例。
            bootstrap_planner: 日程和分块感知的持久回补规划器。
            completion_readers: 回执和分区生命周期共同提供的完成证据。
            fund_share_qualifies: 基金份额市场回执与现行值的资格判断。
            source_health_reader: 目标范围内的原件、检查点与摄取尝试。
            publish_observations: 数据集回补完成后发布规范观测版本。

        """
        self._coordinator = coordinator
        self._metadata_service = metadata_service
        self._bootstrap_planner = bootstrap_planner or BootstrapPlanner(
            metadata_service=metadata_service
        )
        self._snapshot_reader = (
            completion_readers.snapshots if completion_readers else None
        )
        self._lifecycle_reader = (
            completion_readers.lifecycle if completion_readers else None
        )
        self._fund_share_qualifies = fund_share_qualifies
        self._source_health_reader = source_health_reader
        self._publish_observations = dict(publish_observations or {})

    def unobserved_required_keys(
        self, datasets: Collection[str], source: str, start: str, end: str
    ) -> tuple[tuple[str, str], ...]:
        """Return missing day-level attempts, newest business dates first."""
        if self._source_health_reader is None:
            return ()
        metadata = default_dataset_metadata()
        keys = tuple(
            (dataset, source)
            for dataset in sorted(set(datasets))
            if (spec := metadata.get(dataset)) is not None
            and spec.supports_source(source)
            and spec.supports_date_ingestion
        )
        trading_days = self._metadata_service.list_trading_days
        days = tuple(reversed(trading_days(start, end)))
        evidence = source_coverage_for_scope(self._source_health_reader, keys, days)
        return tuple(
            (dataset, day)
            for day in days
            for dataset, provider in keys
            if not evidence[dataset, provider, day].attempted_on_request_date
            and observation_exemption(dataset, day, trading_days) is None
        )

    def backfill_range(
        self,
        dataset: str,
        start_date: str,
        end_date: str,
        parallel: int = 1,
        source: str = "tushare",
        instrument_ids: tuple[int, ...] = (),
        *,
        include_complete: bool = False,
    ) -> BackfillResult:
        """
        全量回补指定日期范围。

        Args:
            dataset: 数据集名称。
            start_date: 开始日期 (YYYY-MM-DD)。
            end_date: 结束日期 (YYYY-MM-DD)。
            parallel: 并行度，默认为 1（串行）。
            source: 数据源标识符（默认: "tushare"）。
            instrument_ids: 可选的显式标的范围；为空时按日期全市场回补。
            include_complete: 连 COMPLETE 检查点的 chunk 一并重拉（行级
                补数通道，#575：完成度台账是日期级事实，掩盖行级缺口；
                重拉幂等去重，用于缺口修复而非常规回补）。

        Returns:
            BackfillResult: 回补结果。

        """
        logger.info(
            "开始回补数据",
            event="backfill_range_start",
            dataset=dataset,
            start_date=start_date,
            end_date=end_date,
            parallel=parallel,
        )

        plan = self._bootstrap_planner.plan(
            dataset_id=dataset,
            source=source,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
            include_complete=include_complete,
        )
        if not plan.chunks:
            return BackfillResult(
                dataset=dataset,
                total_dates=0,
                success_count=0,
                skipped_count=0,
                failed_count=0,
                results=(),
            )

        result = self._execute_plan(
            plan=plan,
            parallel=parallel,
            log_event="backfill_range_complete",
        )
        self._publish_completed_observations(dataset, source, result.success_count)
        return result

    def _publish_completed_observations(
        self, dataset: str, source: str, successful: int
    ) -> None:
        publish = self._publish_observations.get(dataset)
        if source == "tushare" and successful and publish is not None:
            logger.info(
                "Published completed backfill observations",
                dataset=dataset,
                data_version_id=publish(),
            )

    def backfill_index_weight(
        self,
        start_date: str,
        end_date: str,
        parallel: int = 1,
        source: str = "tushare",
    ) -> BackfillResult:
        """
        按权重端点服务宇宙逐指数回补月度权重（#196）.

        index_weight 是月度观察事实，逐日全宇宙回补不可行（trading_days
        规划 × 178 指数/日）；改为把权重服务宇宙（宽基+风格 23 指数）
        解析为 instrument_ids 走 instrument_range 年度 chunk——每指数每年
        一次区间请求，checkpoint 断点续传。
        """
        codes = list(INDEX_WEIGHT_UNIVERSE)
        resolved = self._metadata_service.instrument.resolve_instrument_ids_batch(
            identifiers=codes,
            source=source,
            asof=None,
        )
        unresolved = sorted(set(codes) - resolved.keys())
        if unresolved:
            logger.warning(
                "index_weight 回补宇宙存在未注册指数, 已跳过",
                event="index_weight_universe_unresolved",
                codes=unresolved,
            )
        instrument_ids = tuple(sorted(set(resolved.values())))
        if not instrument_ids:
            # 空 instrument_ids 的契约语义是"按日期全市场回补"——恰好落回
            # 逐日全宇宙的不可行路径，fail fast 而非静默退化。
            raise AppProcessError(
                "index_weight universe resolved to zero instruments",
                field="instrument_ids",
                value=unresolved,
            )
        return self.backfill_range(
            "index_weight",
            start_date,
            end_date,
            parallel=parallel,
            source=source,
            instrument_ids=instrument_ids,
        )

    def backfill_missing(
        self,
        dataset: str,
        source: str = "tushare",
        parallel: int = 1,
        *,
        force_refresh_days: int = 0,
        scan_window_days: int | None = None,
        excluded_dates: Collection[str] = (),
        budget_seconds: float | None = None,
    ) -> BackfillResult:
        """
        回补缺失的交易日。

        Args:
            dataset: 数据集名称。
            source: 数据源标识符（默认: "tushare"）。
            parallel: 并行度，默认为 1（串行）。
            force_refresh_days: 追加近 N 个交易日的 force 重取（#625 晚发布
                数据集）。晚发布源的 T 日数据在当日 EOD 波常为空帧或部分行
                （如 fund_share 2026-10-26 仅 765/1807 行），SUCCESS/部分行
                被 skip 决策固化后空洞扫描不可见——近窗重取以同业务键幂等
                合并，直到源侧补全后自然收敛。0 表示不启用。
            scan_window_days: 枚举下界改为扫描上界往前近 N 个交易日（local-095
                T1 夜链窗口）；None 从日历首日起——显式回补路径，历史债的出口。
            excluded_dates: 不枚举的日期（必需窗口外尝试耗尽的失败键）；其中
                确为候选的计入 isolated_count。
            budget_seconds: 枚举的时间预算；超限即停，未尝试的候选计入
                pending_beyond_budget。

        Returns:
            BackfillResult: 回补结果。

        """
        if scan_window_days is not None and scan_window_days < 1:
            raise AppProcessError("scan_window_days must be a positive integer")
        logger.info(
            "开始回补缺失数据",
            event="backfill_missing_start",
            dataset=dataset,
            parallel=parallel,
        )

        first_date = self._metadata_service.calendar.get_first_trading_day()
        last_date = self._metadata_service.get_last_trading_day()
        if not first_date or not last_date:
            return BackfillResult(
                dataset=dataset,
                total_dates=0,
                success_count=0,
                skipped_count=0,
                failed_count=0,
                results=(),
            )
        # 日历表末端是未来数年——钳到上海昨日，未来会话不进扫描
        # （假空洞会以 EMPTY_DATA_UNEXPECTED 每晚重试烧配额）。
        last_date = min(last_date, repair_scan_horizon())
        scan_start = first_date
        if scan_window_days is not None:
            recent = self._trailing_trading_days(scan_window_days, horizon=last_date)
            scan_start = min(recent) if recent else last_date
        deadline = None if budget_seconds is None else perf_counter() + budget_seconds

        # 块 id 由块内首末分区日拼成：从所在分块周期的起点规划，窗口计划的块 id
        # 才与整段区间摄取写入的块 id 一致，卡住的块才会被重放（#640）；日级
        # 枚举仍只限窗口内。
        plan_start = (
            self._bootstrap_planner.chunk_period_start(dataset, scan_start)
            if scan_window_days is not None
            else scan_start
        )
        plan = self._bootstrap_planner.plan(
            dataset_id=dataset,
            source=source,
            start_date=plan_start,
            end_date=last_date,
            include_complete=True,
        )
        # #640：非 COMPLETE 的既有 chunk（#640 阻断残留/进程中断）先按
        # chunk 重放——日级补偿永不推进月块 checkpoint，has_pending_date
        # 会让整月空洞扫描每晚重拉且永不收敛（correctness review #640 W1）。
        replay_results, pending_chunk_dates = self._replay_incomplete_chunks(
            plan, parallel=parallel
        )
        expected_dates = [
            day
            for day in _planned_dates(plan)
            if day >= scan_start and day not in pending_chunk_dates
        ]
        if not expected_dates and not replay_results:
            return BackfillResult(
                dataset=dataset,
                total_dates=0,
                success_count=0,
                skipped_count=0,
                failed_count=0,
                results=(),
            )

        evidenced_dates = self._completed_snapshot_dates(
            dataset=dataset,
            source=source,
            expected_dates=expected_dates,
        )
        missing_dates = set(expected_dates) - evidenced_dates
        trailing_dates: set[str] = set()
        if force_refresh_days > 0:
            trailing_dates = self._trailing_trading_days(
                force_refresh_days, horizon=last_date
            )
        # 窗口外尝试耗尽的键不进任何夜链枚举，单列计数（local-095 T1）。
        excluded = set(excluded_dates)
        isolated_count = len((missing_dates | trailing_dates) & excluded)
        missing_dates -= excluded
        trailing_dates -= excluded
        if not missing_dates and not trailing_dates:
            if replay_results:
                counts = count_results(replay_results)
                return BackfillResult(
                    dataset=dataset,
                    total_dates=len(pending_chunk_dates),
                    success_count=counts.success,
                    skipped_count=counts.skipped,
                    failed_count=counts.failed,
                    results=tuple(replay_results),
                    isolated_count=isolated_count,
                )
            return BackfillResult(
                dataset=dataset,
                total_dates=0,
                success_count=0,
                skipped_count=0,
                failed_count=0,
                results=(),
                isolated_count=isolated_count,
            )

        # force 只作用于晚发布近窗（#625 correctness W2）：近窗日被 SUCCESS/
        # 空帧或部分行观察固化，必须绕过 skip 决策；普通空洞（无 SUCCESS
        # 日志）不 force 也会正常摄取，历史值不受 KEEP_LAST 覆写。
        # 全部候选日期降序、近窗强刷与普通空洞混排：近端待办一律排在历史
        # 待办之前（local-095 T1 近端优先）。
        # shortcut: 预算只在逐日串行路径生效，parallel>1 一次性提交全部候选，
        # 夜链部署 parallel=1；改并行部署时再换成有界提交。
        part = self._execute_backfill(
            dataset=dataset,
            trade_dates=sorted(missing_dates | trailing_dates, reverse=True),
            parallel=parallel,
            log_event="backfill_missing_complete",
            forced_dates=trailing_dates,
            deadline=deadline,
        )
        counts = count_results([*replay_results, *part.results])
        self._publish_completed_observations(dataset, source, counts.success)
        return BackfillResult(
            dataset=dataset,
            total_dates=len(part.results) + len(pending_chunk_dates),
            success_count=counts.success,
            skipped_count=counts.skipped,
            failed_count=counts.failed,
            results=(*replay_results, *part.results),
            isolated_count=isolated_count,
            pending_beyond_budget=part.pending_beyond_budget,
        )

    def _replay_incomplete_chunks(
        self,
        plan: BootstrapPlan,
        *,
        parallel: int,
    ) -> tuple[list[IngestionResult], set[str]]:
        """
        按 chunk 重放非 COMPLETE 的既有分区（#640 收敛通道）.

        日级补偿（retry_failed/backfill_missing 逐日通路）永不推进月块
        checkpoint——被 #640 阻断或进程中断残留的月块若不按 chunk 重放，
        has_pending_date 会让整月 skip/验证被拒、空洞扫描每晚重拉且永不
        收敛。重放后仍非 COMPLETE 的 chunk 分区日从日级缺口剔除：其缺口
        由 chunk 重试通道持有，日级重拉只烧配额不推进状态。无 lifecycle
        读端口（降级装配）时退化为不重放，保持既有日级语义。
        """
        if self._lifecycle_reader is None:
            return [], set()
        pending = [
            chunk
            for chunk in plan.chunks
            if (
                checkpoint := self._lifecycle_reader.get_latest_checkpoint(
                    chunk.chunk_id
                )
            )
            is not None
            and checkpoint.status is not PartitionLifecycleStatus.COMPLETE
        ]
        if not pending:
            return [], set()
        replay_plan = BootstrapPlan(
            dataset_id=plan.dataset_id,
            source=plan.source,
            target_start=plan.target_start,
            target_end=plan.target_end,
            chunks=tuple(pending),
        )
        result = self._execute_plan(
            plan=replay_plan,
            parallel=parallel,
            log_event="backfill_missing_chunk_replay",
        )
        pending_dates = {
            partition_date
            for chunk in pending
            for partition_date in chunk.partition_dates
        }
        return list(result.results), pending_dates

    def _trailing_trading_days(self, count: int, *, horizon: str) -> set[str]:
        """
        扫描上界往前的近 N 个交易日（#625 晚发布近窗）.

        horizon 复用调用方已钳制到上海昨日的上界，避免同一次调用内
        双读时钟在午夜跨越时窗口漂移（correctness I3）。
        """
        # 多取一段日历日保证覆盖长假后仍 ≥N 个交易日：N 个交易日约占 7N/5 个
        # 日历日，再加 20 日余量——上限 20 个交易日跨一次长假（≤12 日）仍取满。
        lookback_days = max(30, 7 * count // 5 + 20)
        lookback_start = (
            date.fromisoformat(horizon) - timedelta(days=lookback_days)
        ).isoformat()
        days = self._metadata_service.calendar.list_trading_days(
            lookback_start, horizon
        )
        return set(days[-count:])

    def _completed_snapshot_dates(
        self,
        *,
        dataset: str,
        source: str,
        expected_dates: list[str],
    ) -> set[str]:
        """
        期望日期里已被 completed snapshot 覆盖的日期(#394 完成事实)。

        没有完成事实端口时退化为空集——所有期望日期都视为空洞,
        由下游 skip 决策兜底,避免把未证实的日期静默视为完整。
        """
        if self._snapshot_reader is None or self._lifecycle_reader is None:
            return set()
        if self._source_health_reader is not None:
            return _scoped_completed_dates(
                self._source_health_reader,
                self._fund_share_qualifies,
                dataset,
                source,
                expected_dates,
            )
        sources = (
            fund_share_market_sources(source) if dataset == "fund_share" else (source,)
        )
        return {
            day
            for day in expected_dates
            for origin in sources
            if (
                snapshot := completed_covering_snapshot(
                    self._snapshot_reader,
                    self._lifecycle_reader,
                    dataset=dataset,
                    source=origin,
                    trade_date=day,
                )
            )
            is not None
            and _qualifies_market_receipt(snapshot, day, self._fund_share_qualifies)
        }

    def _execute_backfill(
        self,
        dataset: str,
        trade_dates: list[str],
        parallel: int,
        log_event: str,
        *,
        forced_dates: Collection[str] = frozenset(),
        deadline: float | None = None,
    ) -> BackfillResult:
        """
        执行回补：并行/串行摄取 + 结果统计。

        Args:
            dataset: 数据集名称。
            trade_dates: 待回补的交易日期列表。
            parallel: 并行度。
            log_event: 完成日志事件名。
            forced_dates: 绕过 skip 决策强制重取的日期（晚发布近窗刷新用）；
                其余日期按普通空洞处理。
            deadline: perf_counter 截止时刻；到点后不再尝试剩余日期。

        Returns:
            BackfillResult: 回补结果。

        """
        results: list[IngestionResult] = []

        if parallel > 1:
            with ThreadPoolExecutor(max_workers=parallel) as executor:
                futures: dict[Future[IngestionResult], str] = {
                    executor.submit(
                        self._coordinator.ingest_date, dataset, d, d in forced_dates
                    ): d
                    for d in trade_dates
                }
                for future in as_completed(futures):
                    results.append(future.result())
        else:
            for trade_date in trade_dates:
                if deadline is not None and perf_counter() >= deadline:
                    break
                results.append(
                    self._coordinator.ingest_date(
                        dataset, trade_date, trade_date in forced_dates
                    )
                )

        counts = count_results(results)
        backfill_result = BackfillResult(
            dataset=dataset,
            total_dates=len(results),
            success_count=counts.success,
            skipped_count=counts.skipped,
            failed_count=counts.failed,
            results=tuple(results),
            pending_beyond_budget=len(trade_dates) - len(results),
        )

        logger.info(
            "回补完成",
            event=log_event,
            dataset=dataset,
            total_dates=backfill_result.total_dates,
            success_count=backfill_result.success_count,
            skipped_count=backfill_result.skipped_count,
            failed_count=backfill_result.failed_count,
            pending_beyond_budget=backfill_result.pending_beyond_budget,
        )

        return backfill_result

    def _execute_plan(
        self,
        *,
        plan: BootstrapPlan,
        parallel: int,
        log_event: str,
    ) -> BackfillResult:
        """Execute planner chunks atomically when the coordinator supports it."""
        requires_instrument_chunks = any(
            chunk.execution_mode == "instrument_range" for chunk in plan.chunks
        )
        supported_chunk_method = (
            getattr(type(self._coordinator), "ingest_planned_instrument_chunk", None)
            if requires_instrument_chunks
            else getattr(type(self._coordinator), "ingest_chunk", None)
        )
        if not callable(supported_chunk_method):
            return self._execute_backfill(
                dataset=plan.dataset_id,
                trade_dates=_planned_dates(plan),
                parallel=parallel,
                log_event=log_event,
            )

        def execute(typed_chunk: BootstrapChunk) -> IngestionResult:
            if typed_chunk.execution_mode == "instrument_range":
                if len(typed_chunk.instrument_ids) != 1:
                    raise AppProcessError(
                        "instrument bootstrap chunk must own exactly one instrument"
                    )
                return self._coordinator.ingest_planned_instrument_chunk(
                    plan.dataset_id,
                    chunk_id=typed_chunk.chunk_id,
                    params=InstrumentIngestParams(
                        instrument_id=typed_chunk.instrument_ids[0],
                        start_date=typed_chunk.request_start,
                        end_date=typed_chunk.request_end,
                    ),
                )
            return self._coordinator.ingest_chunk(
                plan.dataset_id,
                chunk_id=typed_chunk.chunk_id,
                request_start=typed_chunk.request_start,
                request_end=typed_chunk.request_end,
                partition_dates=typed_chunk.partition_dates,
            )

        results: list[IngestionResult] = []
        if parallel > 1:
            with ThreadPoolExecutor(max_workers=parallel) as executor:
                futures = [executor.submit(execute, chunk) for chunk in plan.chunks]
                results.extend(future.result() for future in as_completed(futures))
        else:
            results.extend(execute(chunk) for chunk in plan.chunks)
        counts = count_results(results)
        result = BackfillResult(
            dataset=plan.dataset_id,
            total_dates=plan.expected_partition_count,
            success_count=counts.success,
            skipped_count=counts.skipped,
            failed_count=counts.failed,
            results=tuple(results),
        )
        logger.info(
            "回补完成",
            event=log_event,
            dataset=plan.dataset_id,
            total_dates=result.total_dates,
            chunk_count=len(plan.chunks),
            success_count=result.success_count,
            skipped_count=result.skipped_count,
            failed_count=result.failed_count,
        )
        return result


def audit_repair_holes(
    planner: BootstrapPlanner,
    reader: SourceHealthEvidenceReader,
    share_qualifies: Callable[[ProviderSnapshot, str], bool],
    *,
    dataset: str,
    source: str,
    start: str,
    end: str,
) -> tuple[int, tuple[str, ...]]:
    """Count expected dates and uncovered dates using the active repair policy."""
    horizon = min(end, repair_scan_horizon())
    if start > horizon:
        return 0, ()
    plan = planner.plan(
        dataset_id=dataset,
        source=source,
        start_date=start,
        end_date=horizon,
        include_complete=True,
    )
    expected = _planned_dates(plan)
    covered = _scoped_completed_dates(
        reader, share_qualifies, dataset, source, expected
    )
    return len(expected), tuple(day for day in expected if day not in covered)


def _scoped_completed_dates(
    reader: SourceHealthEvidenceReader,
    share_qualifies: Callable[[ProviderSnapshot, str], bool] | None,
    dataset: str,
    source: str,
    expected: list[str],
) -> set[str]:
    sources = (
        fund_share_market_sources(source) if dataset == "fund_share" else (source,)
    )
    scoped = source_coverage_for_scope(
        reader, tuple((dataset, origin) for origin in sources), tuple(expected)
    )
    return {
        day
        for day in expected
        if any(
            (snapshot := scoped[dataset, origin, day].snapshot) is not None
            and _qualifies_market_receipt(snapshot, day, share_qualifies)
            for origin in sources
        )
    }


def _qualifies_market_receipt(
    snapshot: ProviderSnapshot,
    day: str,
    share_qualifies: Callable[[ProviderSnapshot, str], bool] | None,
) -> bool:
    return snapshot.dataset_id != "fund_share" or (
        share_qualifies is not None and share_qualifies(snapshot, day)
    )


def _planned_dates(plan: BootstrapPlan) -> list[str]:
    """Flatten deterministic planner chunks into unique ordered partitions."""
    return sorted(
        {
            partition_date
            for chunk in plan.chunks
            for partition_date in chunk.partition_dates
        }
    )


__all__ = ["BackfillManager"]
