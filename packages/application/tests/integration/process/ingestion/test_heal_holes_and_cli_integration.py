"""Integration tests for heal-holes operator action, CLI command & .bootstrap.lock."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.cli_facade import (
    HealHolesOptions,
    run_cli_heal_holes,
)
from ditto_application.processes.ingestion.system_actions import (
    BootstrapExecutionConfig,
    SystemOperatorActions,
)
from ditto_apps.cli.commands.data import app as data_cli_app
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.bootstrap_lock import (
    acquire_bootstrap_lock,
    is_bootstrap_lock_active,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.wave_scheduler import DataLakeWaveScheduler, WaveTaskPayload
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow
from typer.testing import CliRunner


def _eq_bar(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [day],
            "open": [10.0],
            "high": [10.2],
            "low": [9.8],
            "close": [10.1],
            "pre_close": [10.0],
            "volume": [1000.0],
            "amount": [10100.0],
            "adj_factor": [1.0],
            "up_limit": [11.0],
            "down_limit": [9.0],
            "limit_rule": ["NORMAL"],
            "is_suspended": [False],
            "adj_status": ["OK"],
        }
    )


def _seed_lake_with_hole(tmp_path: Path) -> tuple[Path, Path, date]:
    data_root = tmp_path / "data"
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    days = [date(2026, 6, 1) + timedelta(days=i) for i in range(5)]
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(1991, 4, 3),
            )
        ]
    )
    hole_day = days[2]
    writer = LakePartitionWriter(
        lake_root=data_root / "lake",
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    frame = pl.concat([_eq_bar(d) for d in days if d != hole_day])
    writer.write_partition("eq_bar_daily", frame, partition_key="2026")
    return data_root, state_root, hole_day


@pytest.mark.integration
def test_system_actions_heal_holes_holds_lock_and_rejects_contention(
    tmp_path: Path,
) -> None:
    """SystemOperatorActions.heal_holes holds .bootstrap.lock & heals missing day."""
    data_root, state_root, hole_day = _seed_lake_with_hole(tmp_path)
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    reader = LakePartitionReader(data_root / "lake")
    writer = LakePartitionWriter(
        lake_root=data_root / "lake",
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    doctor = DataLakeDoctor(
        lake_reader=reader,
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    lock_active_inside_fetch = [False]

    def _fetch_eq(day: date) -> WaveTaskPayload:
        lock_active_inside_fetch[0] = is_bootstrap_lock_active(state_root)
        return WaveTaskPayload(
            frame=_eq_bar(day),
            partition_key=str(day.year),
            merge_existing=True,
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={"eq_bar_daily": _fetch_eq},
    )
    actions = SystemOperatorActions(
        wave_scheduler=scheduler,
        doctor=doctor,
        backup_service=MagicMock(),
        fallback_guard=MagicMock(),
        bootstrap_config=BootstrapExecutionConfig(
            bootstrap_factory=MagicMock(),
            state_root=state_root,
            fetch_lanes=3,
        ),
    )

    dry = actions.heal_holes(datasets=("eq_bar_daily",), dry_run=True)
    assert dry.is_dry_run is True
    assert dry.total_detected_holes == 1
    assert dry.datasets[0].detected_missing_dates == (hole_day,)

    # Lock contention raises AppProcessError
    with acquire_bootstrap_lock(state_root, kind="cli_bootstrap"):
        with pytest.raises(AppProcessError, match="Bootstrap lock"):
            actions.heal_holes(datasets=("eq_bar_daily",), dry_run=False)

    healed = actions.heal_holes(datasets=("eq_bar_daily",), dry_run=False)
    assert healed.ok is True
    assert healed.total_healed_holes == 1
    assert healed.total_remaining_holes == 0
    assert lock_active_inside_fetch[0] is True
    assert is_bootstrap_lock_active(state_root) is False


@pytest.mark.integration
def test_cli_heal_holes_dry_run_validation_and_doctor_holes_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI heal-holes --dry-run and doctor surface exact missing trading dates."""
    data_root, state_root, hole_day = _seed_lake_with_hole(tmp_path)
    runner = CliRunner()

    # 1. Invalid date range exits with code 2
    bad = runner.invoke(
        data_cli_app,
        [
            "heal-holes",
            "--data-root",
            str(data_root),
            "--state-root",
            str(state_root),
            "--start-date",
            "2026-06-10",
            "--end-date",
            "2026-06-01",
            "--dry-run",
        ],
    )
    assert bad.exit_code == 2

    # 2. Dry-run reports exact missing date without fetching
    dry_res = runner.invoke(
        data_cli_app,
        [
            "heal-holes",
            "--data-root",
            str(data_root),
            "--state-root",
            str(state_root),
            "--datasets",
            "eq_bar_daily",
            "--dry-run",
        ],
    )
    assert dry_res.exit_code == 0, dry_res.output
    dry_json = json.loads(dry_res.output)
    assert dry_json["dry_run"] is True
    assert dry_json["total_detected_holes"] == 1
    assert dry_json["datasets"][0]["detected_missing_dates"] == [hole_day.isoformat()]

    # 3. Doctor JSON output exposes calendar_holes and exits 1 due to C0 hole
    doc_res = runner.invoke(
        data_cli_app,
        [
            "doctor",
            "--data-root",
            str(data_root),
            "--state-root",
            str(state_root),
        ],
    )
    assert doc_res.exit_code == 1
    doc_json = json.loads(doc_res.output)
    assert doc_json["ok"] is False
    assert doc_json["calendar_holes"][0]["dataset_key"] == "eq_bar_daily"
    assert doc_json["calendar_holes"][0]["missing_sample"] == [hole_day.isoformat()]

    # 4. Direct run_cli_heal_holes respects .bootstrap.lock contention
    with acquire_bootstrap_lock(state_root, kind="web_bootstrap"):
        with pytest.raises(AppProcessError, match="Bootstrap lock"):
            run_cli_heal_holes(
                data_root=data_root,
                state_root=state_root,
                options=HealHolesOptions(datasets=("eq_bar_daily",), is_dry_run=False),
            )

        # CLI heal-holes reports lock busy with exit code 2
        busy_cli = runner.invoke(
            data_cli_app,
            [
                "heal-holes",
                "--data-root",
                str(data_root),
                "--state-root",
                str(state_root),
                "--datasets",
                "eq_bar_daily",
            ],
        )
        assert busy_cli.exit_code == 2

    # 5. Live run_cli_heal_holes with stubbed failing handler exercises lock &
    #    non-dry-run path offline without overwriting ready watermark (exit 1)
    def _failing_handler(_target: date) -> tuple[pl.DataFrame, str]:
        raise RuntimeError("simulated upstream failure")

    monkeypatch.setattr(
        "ditto_application.processes.ingestion.cli_facade.build_lake_wave_handlers",
        lambda **_kwargs: {"eq_bar_daily": _failing_handler},
    )
    monkeypatch.setattr(
        "ditto_application.processes.ingestion.cli_facade.build_lake_wave3_handlers",
        lambda **_kwargs: {},
    )
    monkeypatch.setattr(
        "ditto_application.processes.ingestion.cli_facade.build_lake_wave4_handlers",
        lambda **_kwargs: {},
    )
    live_res = runner.invoke(
        data_cli_app,
        [
            "heal-holes",
            "--data-root",
            str(data_root),
            "--state-root",
            str(state_root),
            "--datasets",
            "eq_bar_daily",
        ],
    )
    assert live_res.exit_code == 1
    live_json = json.loads(live_res.output)
    assert live_json["ok"] is False
    assert live_json["total_attempted_holes"] == 1
    assert live_json["datasets"][0]["failed_dates"] == [hole_day.isoformat()]
