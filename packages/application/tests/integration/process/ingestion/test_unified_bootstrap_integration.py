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
                        ts_code="000001.SZ",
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
    sent: list[tuple[str, str]] = []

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
            sent.append((title, body))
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
    assert len(sent) == 1
    assert "tushare" in sent[0][0]
