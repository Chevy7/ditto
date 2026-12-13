"""策略上下文工厂。"""

from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from ditto_application.processes.execution.backtest_audit import (
    REPORT_WRITE_FAILURE,
    BacktestReportRecovery,
)
from ditto_application.processes.execution.strategy_run_process import StrategyFacade
from ditto_application.processes.strategy.seed_bootstrap import SeedStrategyBootstrap
from ditto_application.strategy_spec_deserialization import (
    canonical_spec_hash_for_record,
)
from ditto_strategy.models import StrategySpecRecord
from ditto_strategy.storage.sqlite.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from ditto_strategy.storage.sqlite.services.strategy_run_service import (
    StrategyRunLifecycleStore,
    StrategyRunWriterProtocol,
)

from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.bundle import StrategyBundle
from ditto_apps.registry.infra.config import data_store_settings_type

_SEED_VERSION = 1
_SEED_ACTOR = "seed"
_UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _utc_now_iso() -> str:
    """Stable ISO-8601 UTC timestamp for governance events."""
    return datetime.now(UTC).strftime(_UTC_FMT)


@dataclass(frozen=True)
class _SeedCreateAdapter:
    """Catalog-backed seed draft creation port."""

    catalog: StrategyCatalogService

    def create(
        self,
        *,
        strategy_id: str,
        name: str,
        spec_json: dict[str, object],
        tags: tuple[str, ...],
    ) -> int:
        now = _utc_now_iso()
        record = StrategySpecRecord(
            strategy_id=strategy_id,
            name=name,
            spec_json=spec_json,
            tags=tags,
            version=_SEED_VERSION,
            created_at=now,
        )
        record = replace(record, spec_hash=canonical_spec_hash_for_record(record))
        self.catalog.save_spec(record, state="draft")
        return _SEED_VERSION


@dataclass(frozen=True)
class _SeedPublishAdapter:
    """Catalog-backed seed publish/activate port (idempotent)."""

    catalog: StrategyCatalogService

    def publish(self, *, strategy_id: str, version: int) -> None:
        self.catalog.activate_version(
            strategy_id=strategy_id,
            version=version,
            updated_at=_utc_now_iso(),
        )


def unfinished_workbench_backtests() -> tuple[str, ...]:
    """Read recoverable workbench submissions through the lifecycle store."""
    with closing(make_app_container()) as container:
        return container.get(StrategyRunWriterProtocol).unfinished_workbench_backtests(
            REPORT_WRITE_FAILURE
        )


@contextmanager
def create_strategy_bundle() -> Generator[StrategyBundle]:
    """创建策略上下文组合包（单容器）。"""
    container = make_app_container()
    try:
        catalog_service = container.get(StrategyCatalogService)
        runs = container.get(StrategyRunLifecycleStore)
        writer = container.get(StrategyRunWriterProtocol)
        database = container.get(
            data_store_settings_type()
        ).resolved_sqlite_path.resolve()
        yield StrategyBundle(
            strategy_facade=container.get(StrategyFacade),
            catalog_service=catalog_service,
            run_service=runs,
            recover_report=container.get(BacktestReportRecovery),
            run_writer=writer,
            backtest_attempts=writer,
            workbench_lock_root=database.with_name(f"{database.name}.backtest-locks"),
            seed_bootstrap=SeedStrategyBootstrap(
                catalog=catalog_service,
                create_port=_SeedCreateAdapter(catalog_service),
                publish_port=_SeedPublishAdapter(catalog_service),
            ),
        )
    finally:
        container.close()
