"""Integration tests for G6A unified Web bootstrap and .bootstrap.lock coordination."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.processes.ingestion.system_actions import (
    BootstrapExecutionConfig,
    SystemOperatorActions,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.bootstrap import BootstrapSources, DataLakeBootstrap
from ditto_data.ingestion.bootstrap_lock import is_bootstrap_lock_active
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow


@pytest.mark.integration
def test_web_start_bootstrap_seeds_empty_root_via_unified_engine_and_holds_lock(
    tmp_path: Path,
) -> None:
    """Empty root: Web start_bootstrap seeds calendar, instruments, aliases & lake."""
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    doctor = DataLakeDoctor(
        lake_reader=reader,
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    lock_observed_active_during_run = [False]
    alias_synced = [False]

    def _sample_eq(year: int) -> pl.DataFrame:
        lock_observed_active_during_run[0] = is_bootstrap_lock_active(tmp_path)
        return pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(year, 6, 3)],
                "open": [10.0],
                "high": [10.5],
                "low": [9.8],
                "close": [10.2],
                "pre_close": [10.0],
                "volume": [1000.0],
                "amount": [10200.0],
                "adj_factor": [1.0],
                "up_limit": [11.0],
                "down_limit": [9.0],
                "limit_rule": ["NORMAL"],
                "is_suspended": [False],
                "adj_status": ["OK"],
            }
        )

    def _sync_aliases() -> int:
        alias_synced[0] = True
        return 1

    def _factory(
        _start: date, _end: date, target_datasets: tuple[str, ...]
    ) -> DataLakeBootstrap:
        return DataLakeBootstrap(
            reference_store=ref_store,
            catalog_store=cat_store,
            lake_writer=writer,
            doctor=doctor,
            sources=BootstrapSources(
                calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
                instrument_fetcher=lambda: [
                    InstrumentMasterRow(
                        instrument_id=1,
                        vendor_code="000001.SZ",
                        ticker="000001",
                        name="平安银行",
                        asset_class="stock",
                        exchange="SZSE",
                        list_date=date(1991, 4, 3),
                    )
                ],
                alias_syncer=_sync_aliases,
                yearly_dataset_fetcher=lambda _ds, y: _sample_eq(y),
                dataset_keys=target_datasets,
            ),
        )

    actions = SystemOperatorActions(
        wave_scheduler=MagicMock(),
        doctor=doctor,
        backup_service=MagicMock(),
        fallback_guard=MagicMock(),
        bootstrap_config=BootstrapExecutionConfig(
            bootstrap_factory=_factory,
            state_root=tmp_path,
            fetch_lanes=4,
        ),
    )

    snap = actions.start_bootstrap(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 3),
        datasets=("eq_bar_daily",),
        run_async=False,
    )

    assert snap.status == "completed"
    assert snap.completed_datasets == 1
    assert snap.failed_datasets == 0
    assert snap.progress_pct == 100.0
    assert snap.datasets[0].dataset_key == "eq_bar_daily"
    assert snap.datasets[0].status == "succeeded"
    assert snap.datasets[0].rows_written == 1
    # Calendar, instruments, and aliases were all seeded on the empty root
    assert ref_store.is_trading_day(date(2026, 6, 3)) is True
    assert ref_store.get_instrument(1) is not None
    assert alias_synced[0] is True
    # Unified .bootstrap.lock was held during run and released cleanly afterwards
    assert lock_observed_active_during_run[0] is True
    assert is_bootstrap_lock_active(tmp_path) is False


@pytest.mark.integration
def test_web_bootstrap_canonical_order_empty_rejection_cancel_and_l3_detail(
    tmp_path: Path,
) -> None:
    """Verify canonical order, datasets=[] rejection, cancel reporting & L3 detail."""
    from ditto_application.exceptions import AppProcessError
    from ditto_data.sources.base import SourceFetchError

    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    doctor = DataLakeDoctor(
        lake_reader=reader,
        catalog_store=cat_store,
        reference_store=ref_store,
    )

    seen_order: list[tuple[str, ...]] = []

    def _order_factory(
        _start: date, _end: date, target_datasets: tuple[str, ...]
    ) -> DataLakeBootstrap:
        seen_order.append(target_datasets)
        return DataLakeBootstrap(
            reference_store=ref_store,
            catalog_store=cat_store,
            lake_writer=writer,
            doctor=doctor,
            sources=BootstrapSources(
                calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
                instrument_fetcher=lambda: [],
                yearly_dataset_fetcher=lambda _ds, _y: pl.DataFrame(),
                dataset_keys=target_datasets,
            ),
        )

    actions = SystemOperatorActions(
        wave_scheduler=MagicMock(),
        doctor=doctor,
        backup_service=MagicMock(),
        fallback_guard=MagicMock(),
        bootstrap_config=BootstrapExecutionConfig(
            bootstrap_factory=_order_factory,
            state_root=tmp_path,
        ),
    )

    with pytest.raises(AppProcessError, match="must not be empty"):
        actions.start_bootstrap(
            start_date=date(2026, 1, 1),
            end_date=date(2026, 6, 3),
            datasets=[],
            run_async=False,
        )

    actions.start_bootstrap(
        start_date=None,
        end_date=date(2026, 6, 3),
        datasets=None,
        run_async=False,
    )
    order = seen_order[0]
    assert order.index("corp_dividend_events") < order.index("eq_bar_daily")
    assert order.index("etf_dividend_events") < order.index("etf_bar_daily")
    assert order.index("idx_bar_daily") < order.index("fut_index_basis_daily")
    assert order.index("fin_statement_vintages") < order.index("fin_metric_vintages")

    # Mid-Pass-1 cancel + L3 permission degradation detail preservation
    def _l3_factory(
        _start: date, _end: date, target_datasets: tuple[str, ...]
    ) -> DataLakeBootstrap:
        def _fetch(ds: str, _y: int) -> pl.DataFrame:
            if ds == "eq_dragon_tiger_seat_daily":
                raise SourceFetchError(
                    "抱歉\uff0c您没有接口访问权限",
                    source="tushare",
                    details={"failure_code": "SOURCE_PERMISSION_DENIED"},
                )
            cancel_actions.cancel_bootstrap()
            return pl.DataFrame()

        return DataLakeBootstrap(
            reference_store=ref_store,
            catalog_store=cat_store,
            lake_writer=writer,
            doctor=doctor,
            sources=BootstrapSources(
                calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
                instrument_fetcher=lambda: [],
                yearly_dataset_fetcher=_fetch,
                dataset_keys=target_datasets,
            ),
        )

    cancel_actions = SystemOperatorActions(
        wave_scheduler=MagicMock(),
        doctor=doctor,
        backup_service=MagicMock(),
        fallback_guard=MagicMock(),
        bootstrap_config=BootstrapExecutionConfig(
            bootstrap_factory=_l3_factory,
            state_root=tmp_path,
        ),
    )
    snap = cancel_actions.start_bootstrap(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 3),
        datasets=("eq_dragon_tiger_seat_daily", "eq_bar_daily", "etf_bar_daily"),
        run_async=False,
    )
    assert snap.status == "failed"
    assert snap.progress_pct < 100.0
    assert snap.error is not None
    assert "cancelled" in snap.error.lower()
    assert snap.datasets[0].dataset_key == "eq_dragon_tiger_seat_daily"
    assert snap.datasets[0].detail is not None
    assert "permission_denied" in snap.datasets[0].detail
    assert snap.datasets[1].status == "failed"


@pytest.mark.integration
def test_upstream_circuit_open_alert_rule_registered_and_dispatches(
    tmp_path: Path,
) -> None:
    """ops_upstream_circuit_open P0 rule is registered in Q11 catalog and dispatches."""
    from collections.abc import Collection
    from datetime import datetime
    from typing import Any

    from ditto_application.processes.alerts import (
        ALERT_RULE_CATALOG,
        AlertChannelReadiness,
        TieredAlertService,
    )
    from ditto_application.processes.alerts.preferences_store import (
        SQLiteAlertPreferencesStore,
    )
    from ditto_platform.foundation.db import SQLitePool
    from ditto_platform.services.notification import (
        ChannelDeliveryResult,
        NotificationLevel,
    )

    assert "ops_upstream_circuit_open" in ALERT_RULE_CATALOG
    assert ALERT_RULE_CATALOG["ops_upstream_circuit_open"].tier == "P0"

    cat_store = LakeCatalogStore(tmp_path)
    pool = SQLitePool(str(tmp_path / "ws.sqlite"))
    pref_store = SQLiteAlertPreferencesStore(pool)
    pref_store.init_schema()
    sent: list[tuple[str, str, str]] = []

    class _StubTransport:
        def channel_readiness(self) -> AlertChannelReadiness:
            return AlertChannelReadiness(
                macos_available=True, macos_enabled=True, email_configured=True
            )

        def send_direct(
            self,
            *,
            title: str,
            body: str,
            level: NotificationLevel,
            channels: Collection[str],
            subtitle: str | None = None,
            sound: str | None = None,
        ) -> dict[str, ChannelDeliveryResult]:
            _ = level, subtitle, sound
            sent.extend((channel, title, body) for channel in channels)
            return {
                ch: ChannelDeliveryResult(channel=ch, ok=True, status="sent")
                for ch in channels
            }

        def extra_legacy_channels(self) -> frozenset[str]:
            return frozenset()

        def send_legacy_template(
            self,
            template: str,
            context: dict[str, Any],
            level: NotificationLevel,
            timestamp: datetime | None = None,
            *,
            channels: Collection[str] | None = None,
        ) -> dict[str, bool]:
            _ = template, context, level, timestamp, channels
            return {}

    svc = TieredAlertService(
        catalog_store=cat_store,
        preferences_store=pref_store,
        transport=_StubTransport(),
    )
    outcome = svc.notify_upstream_circuit_open(
        provider="tushare",
        reason="failure_rate=70% (7/10 in 60s)",
        target_date="2026-06-03",
    )
    assert outcome.suppressed_reason is None
    assert outcome.channel_results["macos"].ok is True
    assert outcome.channel_results["email"].ok is True
    assert sorted(channel for channel, _, _ in sent) == ["email", "macos"]
    assert sent[0][1:] == sent[1][1:]
    assert "tushare" in sent[0][1]
    assert sorted(row.channel for row in cat_store.list_alert_dispatch_log()) == [
        "email",
        "macos",
    ]


@pytest.mark.integration
def test_unified_bootstrap_handles_doctor_failure_unresolved_and_lock_busy(
    tmp_path: Path,
) -> None:
    """Verify doctor failure, unresolved partitions, checkpoint skip, and lock busy."""
    from ditto_data.ingestion.bootstrap_lock import acquire_bootstrap_lock
    from ditto_data.ingestion.doctor import DoctorCheckItem, DoctorReport

    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root)
    real_doctor = DataLakeDoctor(
        lake_reader=reader,
        catalog_store=cat_store,
        reference_store=ref_store,
    )

    class _FailingDoctor(DataLakeDoctor):
        def run(self, *, reconcile_catalog: bool = False) -> DoctorReport:
            del reconcile_catalog
            return DoctorReport(
                ok=False,
                checked_at="2026-06-03T00:00:00+00:00",
                duration_ms=1.0,
                sqlite_integrity="ok",
                sqlite_size_bytes=1024,
                sqlite_budget_bytes=50_000_000,
                sqlite_within_budget=True,
                latest_backup_valid=None,
                parquet_files_checked=0,
                parquet_errors=(),
                dataset_watermarks_count=0,
                open_anomaly_count=0,
                recent_drift_count=0,
                checks=(
                    DoctorCheckItem(
                        name="non_null_sla",
                        status="fail",
                        detail="simulated sla breach",
                        duration_ms=1.0,
                    ),
                ),
            )

    failing_doctor = _FailingDoctor(
        lake_reader=reader,
        catalog_store=cat_store,
        reference_store=ref_store,
    )

    # 1. Doctor failure with 0 failed partitions -> status="failed" with check name
    actions_doc_fail = SystemOperatorActions(
        wave_scheduler=MagicMock(),
        doctor=failing_doctor,
        backup_service=MagicMock(),
        fallback_guard=MagicMock(),
        bootstrap_config=BootstrapExecutionConfig(
            bootstrap_factory=lambda _s, _e, ds: DataLakeBootstrap(
                reference_store=ref_store,
                catalog_store=cat_store,
                lake_writer=writer,
                doctor=failing_doctor,
                sources=BootstrapSources(
                    calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
                    instrument_fetcher=lambda: [],
                    yearly_dataset_fetcher=lambda _d, _y: pl.DataFrame(),
                    dataset_keys=ds,
                ),
            ),
            state_root=tmp_path,
        ),
    )
    assert actions_doc_fail.cancel_bootstrap() is False
    snap_doc = actions_doc_fail.start_bootstrap(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 3),
        datasets=("corp_dividend_events",),
        run_async=False,
    )
    assert snap_doc.status == "failed"
    assert snap_doc.error is not None
    assert "non_null_sla" in snap_doc.error

    mixed = actions_doc_fail.start_bootstrap(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 3),
        datasets=("eq_bar_daily", "corp_dividend_events"),
        run_async=False,
    )
    assert mixed.status == "failed"
    assert mixed.error is not None
    assert "non_null_sla" in mixed.error
    assert mixed.failed_datasets == mixed.completed_datasets == 1
    assert any(
        item.dataset_key == "eq_bar_daily"
        and item.status == "failed"
        and "open trading" in (item.detail or "")
        for item in mixed.datasets
    )

    # 2. Unresolved C2 partition failure -> applied onto dataset progress item
    def _fail_c2(_ds: str, _y: int) -> pl.DataFrame:
        raise RuntimeError("c2 outage")

    actions_c2_fail = SystemOperatorActions(
        wave_scheduler=MagicMock(),
        doctor=real_doctor,
        backup_service=MagicMock(),
        fallback_guard=MagicMock(),
        bootstrap_config=BootstrapExecutionConfig(
            bootstrap_factory=lambda _s, _e, ds: DataLakeBootstrap(
                reference_store=ref_store,
                catalog_store=cat_store,
                lake_writer=writer,
                doctor=real_doctor,
                sources=BootstrapSources(
                    calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
                    instrument_fetcher=lambda: [],
                    yearly_dataset_fetcher=_fail_c2,
                    dataset_keys=ds,
                ),
            ),
            state_root=tmp_path,
        ),
    )
    snap_c2 = actions_c2_fail.start_bootstrap(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 3),
        datasets=("eq_moneyflow_daily",),
        run_async=False,
    )
    assert snap_c2.status == "failed"
    assert snap_c2.failed_datasets == 1
    assert snap_c2.datasets[0].status == "failed"
    assert snap_c2.datasets[0].detail is not None
    assert "c2 outage" in snap_c2.datasets[0].detail

    # 3. Lock contention during Web bootstrap -> BootstrapLockBusyError captured
    with acquire_bootstrap_lock(tmp_path, kind="cli_bootstrap"):
        snap_busy = actions_c2_fail.start_bootstrap(
            start_date=date(2026, 1, 1),
            end_date=date(2026, 6, 3),
            datasets=("eq_bar_daily",),
            run_async=False,
        )
    assert snap_busy.status == "failed"
    assert snap_busy.error is not None
    assert "Bootstrap lock" in snap_busy.error

    # 4. Pre-existing checkpoint hit -> skipped progress event mapped cleanly
    cat_store.save_bootstrap_checkpoint({"fut_index_basis_daily:all:2026-2026"})
    snap_skip = SystemOperatorActions(
        wave_scheduler=MagicMock(),
        doctor=real_doctor,
        backup_service=MagicMock(),
        fallback_guard=MagicMock(),
        bootstrap_config=BootstrapExecutionConfig(
            bootstrap_factory=lambda _s, _e, ds: DataLakeBootstrap(
                reference_store=ref_store,
                catalog_store=cat_store,
                lake_writer=writer,
                doctor=real_doctor,
                sources=BootstrapSources(
                    calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
                    instrument_fetcher=lambda: [],
                    yearly_dataset_fetcher=lambda _d, _y: pl.DataFrame(),
                    dataset_keys=ds,
                ),
            ),
            state_root=tmp_path,
        ),
    ).start_bootstrap(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 3),
        datasets=("fut_index_basis_daily",),
        run_async=False,
    )
    assert snap_skip.status == "completed"
    assert snap_skip.datasets[0].status == "skipped"


@pytest.mark.integration
@pytest.mark.parametrize("failure", ["parameter", "transport"])
def test_web_bootstrap_error_remains_redacted_after_reopening(
    tmp_path: Path, failure: str
) -> None:
    from ditto_data.sources.tushare.transport.gateway_response import (
        validate_tushare_response,
    )

    ref = ReferenceStore(tmp_path)
    cat = LakeCatalogStore(tmp_path)
    root = tmp_path / "lake"
    doctor = DataLakeDoctor(
        lake_reader=LakePartitionReader(lake_root=root),
        catalog_store=cat,
        reference_store=ref,
    )
    detail = "参数错误 https://example.invalid/data?key=fixture-only-value"

    def fetch(_ds: str, _year: int) -> pl.DataFrame:
        if failure == "parameter":
            validate_tushare_response({"code": 403, "msg": detail})
        raise OSError(detail)

    actions = SystemOperatorActions(
        wave_scheduler=MagicMock(),
        doctor=doctor,
        backup_service=MagicMock(),
        fallback_guard=MagicMock(),
        bootstrap_config=BootstrapExecutionConfig(
            bootstrap_factory=lambda _s, _e, ds: DataLakeBootstrap(
                reference_store=ref,
                catalog_store=cat,
                lake_writer=LakePartitionWriter(lake_root=root, catalog_store=cat),
                doctor=doctor,
                sources=BootstrapSources(
                    calendar_fetcher=lambda: [(date(2026, 6, 3), True)],
                    instrument_fetcher=lambda: [],
                    yearly_dataset_fetcher=fetch,
                    dataset_keys=ds,
                ),
            ),
            state_root=tmp_path,
        ),
    )
    initial = actions.start_bootstrap(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 3),
        datasets=("eq_bar_daily",),
        run_async=False,
    )
    for snap in (initial, actions.get_bootstrap_status()):
        assert snap.status == "failed"
        assert snap.error is not None
        assert "参数错误" in snap.error
        assert snap.datasets[0].detail is not None
        assert "参数错误" in snap.datasets[0].detail
        assert "fixture-only-value" not in repr(snap)
