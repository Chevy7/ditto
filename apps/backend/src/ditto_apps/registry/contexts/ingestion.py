"""摄入上下文工厂。"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import cast

from dishka import AsyncContainer, Container
from ditto_application.catalog_freshness import PersistedIngestionEvidenceVerifier
from ditto_application.commands.quality_check import CheckDataQualityHandler
from ditto_application.exceptions import AppBuilderError
from ditto_application.fund_share_coverage import FundShareCoverage
from ditto_application.market_context_observations import CONTEXT_OBSERVATION_KEYS
from ditto_application.processes.ingestion.advance_history import (
    CLOSE_ETF_HISTORY,
    PublishCloseHistory,
)
from ditto_application.processes.ingestion.backfill_manager import (
    BackfillCompletionReaders,
    BackfillManager,
    audit_repair_holes,
)
from ditto_application.processes.ingestion.bootstrap_planner import BootstrapPlanner
from ditto_application.processes.ingestion.coordinator_factory import (
    CoordinatorRuntimeContext,
    CoordinatorServices,
    create_coordinator,
)
from ditto_application.processes.ingestion.eod_readiness import (
    EodReadinessReport,
    EodReadinessVerifier,
    close_source_input_pending,
    repairable_close_inputs,
)
from ditto_application.processes.ingestion.evidence_commit import (
    IngestionEvidenceCommitter,
)
from ditto_application.processes.ingestion.prepare_context_observations import (
    PrepareContextObservations,
)
from ditto_application.processes.ingestion.prepare_etf_listings import (
    PrepareETFListings,
)
from ditto_application.processes.ingestion.prepare_etf_nav import PrepareEtfNav
from ditto_application.processes.ingestion.prepare_financial_indicators import (
    PrepareFinancialIndicators,
)
from ditto_application.processes.ingestion.prepare_index_weights import (
    PrepareIndexWeights,
)
from ditto_application.processes.ingestion.prepare_pledge_history import (
    PreparePledgeHistory,
)
from ditto_application.processes.ingestion.published_refresh import (
    MARGIN_FIRST_FETCH,
    MARGIN_MORNING_WINDOW,
    SHANGHAI,
    MarginReadinessQuery,
    PublishedRefreshProcess,
)
from ditto_application.processes.ingestion.retry_manager import RetryManager
from ditto_application.processes.ingestion.sparse_recovery import (
    SparsePITReattestationProcess,
)
from ditto_application.published_history import (
    ETF_BASIC_DATASET,
    ETF_NAV_DATASET,
    FINANCIAL_INDICATOR_DATASET,
    INDEX_WEIGHT_DATASET,
    PLEDGE_RATIO_DATASET,
)
from ditto_application.queries.backtest import BacktestHistoricalCoverageQuery
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.provider_snapshot import ProviderSnapshotQuery
from ditto_application.queries.publication_verification import (
    publications_ready,
    verify_publications,
)
from ditto_application.queries.strategy import StrategyQueryFacade
from ditto_data.catalog import (
    DataCatalogReader,
    DataCatalogWriter,
)
from ditto_data.catalog.provider_payload import (
    FilesystemProviderPayloadStore,
    ProviderPayloadReader,
    ProviderPayloadWriter,
)
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_health_evidence import SourceHealthEvidenceReader
from ditto_data.catalog.source_snapshot import ProviderSnapshotReader
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.ingestion.ingestion_cursor_store import IngestionCursorStore
from ditto_data.ingestion.ingestion_log_store import IngestionLogStore
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.ingestion.published_refresh_evidence import (
    PublishedRefreshEvidenceStore,
)
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_data.services.macro_service import MacroService
from ditto_data.services.market_service import MarketService
from ditto_data.services.market_write_service import MarketWriteService
from ditto_data.services.metadata_service import CalendarSessionQuery, MetadataService
from ditto_data.services.source_accessor import SourceAccessor
from ditto_data.sources.exchange_transformers import ExchangeTransformers
from ditto_data.sources.fred.indicators import FRED_INDICATORS
from ditto_data.sources.fuyao.source import FuyaoDailyKDumpFetcher
from ditto_data.sources.protocols import MarketFetcher
from ditto_data.sources.reference_config import EtfReferenceConfigSource
from ditto_data.sources.registry import SourceRegistry
from ditto_platform.foundation import FileLockManager, logger
from prefect.runtime import flow_run, task_run

from ditto_apps.close_events import close_event_scope
from ditto_apps.config.runtime import margin_first_fetch_effective_on
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.bundle import IngestionBundle
from ditto_apps.registry.contexts.canonical_recovery import CloseReleaseVerifications


class _MarketFetcherOverrideRegistry:
    """
    组合根单源 MarketFetcher 覆盖（#439 手动回填专用）.

    只覆盖 ``(source, MarketFetcher)`` 一个绑定，其余查询透传底座；
    不参与 source=auto 选源，仅由显式 ``market_fetcher_override`` 注入。
    """

    def __init__(
        self,
        base: SourceRegistry,
        source_name: str,
        fetcher: MarketFetcher | FuyaoDailyKDumpFetcher,
    ) -> None:
        self._base = base
        self._source_name = source_name
        self._fetcher = fetcher

    def get[FetcherT](self, name: str, protocol: type[FetcherT]) -> FetcherT:
        if name == self._source_name and protocol is MarketFetcher:
            # 协议子集实现（与 FuyaoSource 注册同口径），不支持的方法
            # 由数据集白名单前置挡住或以取数错误暴露
            return cast("FetcherT", self._fetcher)
        return self._base.get(name, protocol)


@contextmanager
def create_ingestion_bundle(
    source: str = "tushare",
    *,
    market_fetcher_override: MarketFetcher | FuyaoDailyKDumpFetcher | None = None,
    _container: Container | None = None,
) -> Generator[IngestionBundle]:
    """
    创建摄入上下文组合包（单容器）.

    解决 ARCH-004：替代嵌套的 create_ingestion_context + create_ingestion_log_context，
    确保单个 flow 只创建一个容器实例。

    #394 之后跳过/覆盖/PIT 证据全部消费 completed provider snapshots,
    摄取必须产出快照事实,因此证据 saga 恒开启。

    Args:
        source: 数据源名称。
        market_fetcher_override: 显式覆盖 (source, MarketFetcher) 绑定
            （#439 fuyao dump 手动回填；None = 使用容器注册的真实源）.

    Yields:
        IngestionBundle: 包含协调器、管理器和查询 facade

    Example:
        >>> with create_ingestion_bundle() as bundle:
        ...     result = bundle.coordinator.ingest(...)
        ...     bundle.metadata_facade.is_trading_day(...)

    """
    container = _container if _container is not None else make_app_container()
    try:
        # 获取所有服务
        metadata_service = container.get(MetadataService)
        market_service = container.get(MarketService)
        market_write_service = container.get(MarketWriteService)
        fundamental_store = container.get(FundamentalStore)
        capital_store = container.get(CapitalStore)
        macro_service = container.get(MacroService)
        source_accessor = container.get(SourceAccessor)
        source_registry: SourceRegistry | _MarketFetcherOverrideRegistry = (
            container.get(SourceRegistry)
        )
        if market_fetcher_override is not None:
            source_registry = _MarketFetcherOverrideRegistry(
                source_registry, source, market_fetcher_override
            )
        ingestion_log_store = container.get(IngestionLogStore)
        ingestion_cursor_store = container.get(IngestionCursorStore)
        exchange_transformers = container.get(ExchangeTransformers)
        quality_checker = container.get(CheckDataQualityHandler)
        catalog_reader = container.get(DataCatalogReader)
        catalog_writer = container.get(DataCatalogWriter)
        provider_payload_writer = container.get(ProviderPayloadWriter)
        provider_payload_reader = container.get(ProviderPayloadReader)
        snapshot_reader = container.get(ProviderSnapshotReader)
        lifecycle_reader = container.get(PartitionLifecycleReader)
        fund_share_coverage = container.get(FundShareCoverage)
        prepare_context = container.get(PrepareContextObservations)
        publish_observations = {
            ETF_BASIC_DATASET: container.get(PrepareETFListings).run,
            ETF_NAV_DATASET: container.get(PrepareEtfNav).run,
            INDEX_WEIGHT_DATASET: container.get(PrepareIndexWeights).run,
            FINANCIAL_INDICATOR_DATASET: container.get(PrepareFinancialIndicators).run,
            PLEDGE_RATIO_DATASET: container.get(PreparePledgeHistory).run,
            **dict.fromkeys(CONTEXT_OBSERVATION_KEYS, prepare_context.run),
        }
        evidence_committer = container.get(IngestionEvidenceCommitter)
        # 维护者确认的 ETF 参考事实声明源（#408）：composition root 按配置根
        # 解析注入摄取协调器；不经过 SourceAccessor（外部源访问器）。
        etf_reference_config = container.get(EtfReferenceConfigSource)
        evidence_verifier = PersistedIngestionEvidenceVerifier(
            snapshots=snapshot_reader,
            lifecycle=lifecycle_reader,
            ingestion_logs=ingestion_log_store,
        )

        # 创建协调器
        with (
            close_event_scope(container.get(DataStoreSettings).data_root / "logs"),
            _ingestion_origin(),
            create_coordinator(
                CoordinatorServices(
                    metadata_service=metadata_service,
                    market_service=market_service,
                    market_write_service=market_write_service,
                    fundamental_store=fundamental_store,
                    capital_store=capital_store,
                    macro_service=macro_service,
                    source_accessor=source_accessor,
                    ingestion_log_store=ingestion_log_store,
                    source_registry=source_registry,
                    etf_reference_config=etf_reference_config,
                ),
                source_name=source,
                runtime=CoordinatorRuntimeContext(
                    ingestion_cursor_store=ingestion_cursor_store,
                    quality_checker=quality_checker,
                    catalog_reader=catalog_reader,
                    catalog_writer=catalog_writer,
                    evidence_committer=evidence_committer,
                    provider_payload_writer=provider_payload_writer,
                    provider_payload_reader=provider_payload_reader,
                    snapshot_reader=snapshot_reader,
                    lifecycle_reader=lifecycle_reader,
                    source_health_reader=container.get(SourceHealthEvidenceReader),
                    fund_share_coverage=fund_share_coverage,
                    file_locks=container.get(FileLockManager),
                ),
            ) as coordinator,
        ):
            # 创建管理器
            backfill_manager = BackfillManager(
                coordinator=coordinator,
                metadata_service=metadata_service,
                bootstrap_planner=container.get(BootstrapPlanner),
                completion_readers=BackfillCompletionReaders(
                    snapshot_reader, lifecycle_reader
                ),
                source_health_reader=container.get(SourceHealthEvidenceReader),
                fund_share_qualifies=fund_share_coverage.qualifies,
                publish_observations=publish_observations,
            )
            retry_manager = RetryManager(
                coordinator=coordinator,
                ingestion_log_store=ingestion_log_store,
                source=source,
            )
            sparse_pit_reattestation = SparsePITReattestationProcess(
                ingestion=coordinator,
                snapshots=snapshot_reader,
                lifecycle=lifecycle_reader,
                verifier=evidence_verifier,
            )
            # 创建查询 facade
            metadata_facade = MetadataQueryFacade(metadata_service=metadata_service)

            yield IngestionBundle(
                coordinator=coordinator,
                published_refresh=PublishedRefreshProcess(
                    coordinator=coordinator,
                    calendar=metadata_facade,
                    snapshots=snapshot_reader,
                    lifecycle=lifecycle_reader,
                    audit=container.get(ProviderSnapshotQuery),
                    fred_series=tuple(FRED_INDICATORS),
                    evidence=PublishedRefreshEvidenceStore(
                        container.get(DataStoreSettings).data_root
                        / "operations"
                        / "published-refresh"
                    ),
                ),
                backfill_manager=backfill_manager,
                retry_manager=retry_manager,
                sparse_pit_reattestation=sparse_pit_reattestation,
                metadata_facade=metadata_facade,
                exchange_transformers=exchange_transformers,
                snapshot_reader=snapshot_reader,
                lifecycle_reader=lifecycle_reader,
                publish_observations=publish_observations,
            )
    finally:
        if _container is None:
            container.close()


def read_repair_holes(
    datasets: tuple[str, ...], source: str, start: str, end: str
) -> dict[str, tuple[int, tuple[str, ...]]]:
    """Use the repair planner and retained facts in a read-only metadata session."""
    container = make_app_container(read_only_metadata=True)
    try:
        reader = container.get(SourceHealthEvidenceReader)
        metadata = container.get(MetadataService)
        if not metadata.get_last_trading_day():
            raise ValueError("repair census requires a populated trading calendar")
        planner = container.get(BootstrapPlanner)
        share_qualifies = container.get(FundShareCoverage).qualifies
        return {
            dataset: audit_repair_holes(
                planner,
                reader,
                share_qualifies,
                dataset=dataset,
                source=source,
                start=start,
                end=end,
            )
            for dataset in datasets
        }
    finally:
        container.close()


def _publish_close_scope(
    container: Container,
    close: PublishCloseHistory,
    trade_date: str,
    scope_key: str,
    qualify: Callable[[dict[str, str]], None],
) -> dict[str, str]:
    try:
        return close.run_scope(trade_date, scope_key, qualify)
    except AppBuilderError as error:
        if scope_key == CLOSE_ETF_HISTORY:
            missing_limits = error.details.get("missing_etf_limit_day") == trade_date
            missing_quotes = error.details.get("missing_quote_days") == [trade_date]
            if missing_limits or missing_quotes:
                log = container.get(IngestionLogStore).get_log(
                    "etf_limit" if missing_limits else "etf_daily",
                    "tushare",
                    trade_date,
                )
                if log is not None and close_source_input_pending(log.error_code):
                    error.details["close_inputs_pending"] = True
                elif missing_limits and log is not None and log.error_code:
                    raise AppBuilderError(
                        f"{error} · {log.error_code}",
                        details={**error.details, "close_inputs_pending": False},
                    ) from error
        raise


def publish_close_history(
    trade_date: str,
    *,
    on_publish: Callable[[dict[str, datetime]], None] | None = None,
    historical_stock: str | None = None,
    scope_key: str | None = None,
) -> dict[str, str]:
    """Prepare and qualify the requested exact release before pointer changes."""
    if scope_key is not None and historical_stock is not None:
        raise ValueError("Archive repair requires joint registration")
    container = make_app_container()
    try:
        close = container.get(PublishCloseHistory)
        gaps = (
            close.missing_etf_dividend_tails(trade_date)
            if scope_key in (None, CLOSE_ETF_HISTORY)
            else ()
        )
        if gaps and historical_stock is not None:
            raise AppBuilderError("历史 ETF 分红原件尚未齐备")
        if gaps:
            with create_ingestion_bundle(
                source="tushare", _container=container
            ) as bundle:
                for gap in gaps:
                    result = bundle.coordinator.ingest_by_instrument(
                        "etf_dividend", gap
                    )
                    if result.status != "success":
                        reason = " · ".join(
                            filter(None, (result.error, result.message))
                        )
                        raise AppBuilderError(
                            f"ETF 分红覆盖待补 {gap.instrument_id} "
                            + f"{gap.start_date}..{gap.end_date}: {reason}",
                            details={
                                "close_inputs_pending": close_source_input_pending(
                                    result.error
                                ),
                            },
                        )

        def qualify(versions: dict[str, str]) -> None:
            checks = verify_publications(
                container.get(StrategyQueryFacade),
                container.get(BacktestHistoricalCoverageQuery),
                date.fromisoformat(trade_date),
                versions=versions,
            )
            eligible = (
                any(row["eligible"] is True for row in checks)
                if scope_key is not None
                else publications_ready(checks)
            )
            if not eligible:
                logger.warning(
                    "Close strategy qualification blocked",
                    event="close_strategy_qualification_blocked",
                    trade_date=trade_date,
                    checks=checks,
                )
                failures = [
                    f"{row.get('strategy_id', row.get('scope_key'))}: {row['reason']}"
                    for row in checks
                    if row["eligible"] is not True
                ]
                raise AppBuilderError("策略发布预检阻断。 " + " | ".join(failures))

        versions = (
            _publish_close_scope(container, close, trade_date, scope_key, qualify)
            if scope_key is not None
            else close.run(
                trade_date,
                qualify,
                historical_stock=historical_stock,
                on_publish=on_publish,
            )
        )
        if not versions:
            return versions
        logger.info(
            "Close publication committed",
            event="close_publication_committed",
            trade_date=trade_date,
            data_versions=versions,
        )
        return versions
    finally:
        container.close()


def build_eod_readiness_verifier(
    container: Container,
    *,
    reingest: Callable[[str, str], object] | None = None,
) -> EodReadinessVerifier:
    """Read persisted close evidence without constructing a provider client."""
    calendar = container.get(CalendarSessionQuery)
    return EodReadinessVerifier(
        container.get(ProviderSnapshotReader),
        container.get(PartitionLifecycleReader),
        container.get(ProviderPayloadReader),
        calendar=calendar.calendar_status,
        reingest=reingest,
    )


@dataclass(frozen=True, slots=True)
class CloseReceiptContext:
    """Use the web application's established reader and connection lifetimes."""

    root: Path
    verifier: EodReadinessVerifier
    verifications: CloseReleaseVerifications
    calendar: CalendarSessionQuery
    margin_query: MarginReadinessQuery

    def previous_close(self, day: date) -> date:
        """Find the previous session through live calendar evidence."""
        return self.calendar.previous_session_or_gap(day)[0]

    def margin(self, day: date) -> dict[str, object]:
        """Read the day's margin evidence through the shared readers."""
        return _close_margin(
            self.calendar, day, lambda: self.margin_query, self.root.parent
        )


async def close_receipt_context(container: AsyncContainer) -> CloseReceiptContext:
    """Reuse the app-scoped SQLite pool and live evidence readers."""
    calendar = await container.get(CalendarSessionQuery)
    snapshots = await container.get(ProviderSnapshotReader)
    lifecycle = await container.get(PartitionLifecycleReader)
    payloads = (
        await container.get(FilesystemProviderPayloadStore)
    ).close_health_reader()
    audit = SnapshotReadService(snapshots, payloads, lifecycle)
    settings = await container.get(DataStoreSettings)
    root = _close_operations_path(settings)
    return CloseReceiptContext(
        root=root,
        verifier=EodReadinessVerifier(
            snapshots, lifecycle, payloads, calendar=calendar.calendar_status
        ),
        verifications=await CloseReleaseVerifications.from_app(container, root),
        calendar=calendar,
        margin_query=MarginReadinessQuery(snapshots, lifecycle, audit.read),
    )


CLOSE_SESSION_EVIDENCE_PATH = "operations/close-session"


def _close_operations_path(settings: DataStoreSettings) -> Path:
    return settings.data_root / CLOSE_SESSION_EVIDENCE_PATH


def close_operations_root(container: Container) -> Path:
    """Return the runtime evidence directory owned by the close flow."""
    return _close_operations_path(container.get(DataStoreSettings))


def resolve_previous_close(container: Container, scheduled_day: date) -> date:
    """Walk contiguous explicit calendar evidence up to the prior open session."""
    calendar = container.get(CalendarSessionQuery)
    return calendar.previous_session_or_gap(scheduled_day)[0]


@contextmanager
def _ingestion_origin() -> Generator[None]:
    if (run_id := flow_run.id) is None:
        yield
        return
    with logger.contextualize(
        entrypoint="prefect", flow_run_id=run_id, task_run_id=task_run.id
    ):
        yield


def read_close_margin(container: Container, trade_date: date) -> dict[str, object]:
    """Read the published-refresh projection without invoking ingestion."""
    return _close_margin(
        container.get(CalendarSessionQuery),
        trade_date,
        lambda: MarginReadinessQuery(
            container.get(ProviderSnapshotReader),
            container.get(PartitionLifecycleReader),
            container.get(ProviderSnapshotQuery).read_for_audit,
        ),
        close_operations_root(container).parent,
    )


def _close_margin(
    calendar: CalendarSessionQuery,
    trade_date: date,
    query: Callable[[], MarginReadinessQuery],
    operations_root: Path,
) -> dict[str, object]:
    status = calendar.calendar_status(trade_date.isoformat())
    if status != "open":
        return {
            "status": "not_trading_day" if status == "closed" else "calendar_missing"
        }
    scheduled, known = calendar.next_session_or_gap(trade_date)
    if not known:
        return {"status": "calendar_missing", "trade_date": trade_date}
    now = datetime.now(SHANGHAI)
    effective = margin_first_fetch_effective_on()
    if effective is not None and scheduled >= effective:
        first_fetch_at = datetime.combine(scheduled, MARGIN_FIRST_FETCH, SHANGHAI)
        latest = query().read(
            trade_date.isoformat(), first_fetch_at, first_fetch_at, cutoff=now
        )
        original = PublishedRefreshEvidenceStore(
            operations_root / "published-refresh"
        ).read_margin(scheduled, "first_fetch")
        if (
            original is not None
            and original.get("trade_date") != trade_date.isoformat()
        ):
            raise ValueError("margin first-fetch receipt has the wrong business date")
        latest_status = (
            "complete" if latest["latest_ready"] else latest["latest_status"]
        )
        return {
            "trade_date": trade_date,
            "status": "not_due" if now < first_fetch_at else latest_status,
            "latest_status": latest_status,
            "latest": latest["latest"],
            "first_fetch_at": first_fetch_at,
            "first_fetch_checked_at": original.get("recorded_at") if original else None,
            "first_fetch_status": original.get("status") if original else None,
            "first_fetch_error": original.get("error") if original else None,
        }
    deadline = datetime.combine(scheduled, MARGIN_MORNING_WINDOW[1], SHANGHAI)
    return {
        "trade_date": trade_date,
        "deadline": deadline,
        **query().read(
            trade_date.isoformat(),
            datetime.combine(scheduled, MARGIN_MORNING_WINDOW[0], SHANGHAI),
            deadline,
            cutoff=now,
        ),
    }


def repair_missing_close_inputs(
    container: Container,
    report: EodReadinessReport,
    max_attempts: int,
    last_release_day: date | None = None,
    *,
    stock_current: bool = False,
    etf_limits_pending: bool = False,
) -> tuple[str, ...]:
    """Retry missing core and publication inputs for an unpublished close."""
    logs = container.get(IngestionLogStore)
    datasets = repairable_close_inputs(
        report,
        latest_log=logs.get_log,
        max_attempts=max_attempts,
        etf_limits_pending=etf_limits_pending,
    )
    target = report.trade_date
    dividend_days: tuple[date, ...] = ()
    if stock_current:
        datasets = tuple(
            dataset for dataset in datasets if dataset in {"index_daily", "etf_limit"}
        )
    if report.calendar_status == "open" and not stock_current:
        start = (
            min(target, last_release_day + timedelta(days=1))
            if last_release_day is not None
            else target
        )
        dividend_days = build_eod_readiness_verifier(
            container
        ).repairable_dividend_days(
            start, target, latest_log=logs.get_log, max_attempts=max_attempts
        )
    if datasets or dividend_days:
        with create_ingestion_bundle(_container=container) as bundle:
            for dataset in datasets:
                bundle.coordinator.ingest_date(dataset, target.isoformat(), force=True)
            for day in dividend_days:
                bundle.coordinator.ingest_date("dividend", day.isoformat(), force=True)
    return (*datasets, "dividend") if dividend_days else datasets


def read_actionable_close_ingest_failures(
    container: Container, day: date, missing: tuple[str, ...]
) -> tuple[str, ...]:
    """Distinguish known permanent provider errors from ordinary arrival gaps."""
    if not missing:
        return ()
    logs = container.get(IngestionLogStore)
    actionable = {
        "SOURCE_AUTH_ERROR",
        "SOURCE_PERMISSION_DENIED",
        "SOURCE_PARAMETER_ERROR",
        "SOURCE_CONTRACT_ERROR",
    }
    return tuple(
        f"{dataset} · {log.error_code}"
        for dataset in missing
        if (log := logs.get_log(dataset, "tushare", day.isoformat())) is not None
        and log.error_code in actionable
    )
