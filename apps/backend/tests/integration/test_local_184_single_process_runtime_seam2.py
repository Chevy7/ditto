"""Seam 2 acceptance suite for local-184 (single-process runtime closure).

Exercises real SQLite databases, real OS file locks, real FastAPI probes
(``/healthz``, ``/readyz``, ``/api/v1/system/status``, ``/api/v1/system/data-health``,
``POST /api/v1/system/actions/trigger-wave``), a real loopback HTTP webhook
receiver, real ``spawn`` subprocess execution, and the real ``ditto ops`` CLI
in an isolated temporary ``state_root`` without mocking SQLite or file locks.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import tarfile
import threading
import time
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import polars as pl
import pytest
from ditto_application.config.backup_spec import (
    ditto_backup_layout,
)
from ditto_apps.cli.main import app as cli_app
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.jobs.scheduler import (
    EmbeddedWaveScheduler,
    SchedulerOptions,
    WaveExecutionOutcome,
)
from ditto_apps.jobs.subprocess_executor import BoundedSubprocessExecutor
from ditto_apps.main import app as fastapi_app
from ditto_apps.main import lifespan as fastapi_lifespan
from ditto_apps.registry.container import make_async_app_container
from ditto_apps.registry.infra.workstation_storage import (
    initialize_workstation_storage,
)
from ditto_apps.registry.runtime_handles import RuntimeDatabaseHandles
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.wave_catchup import (
    SHANGHAI_TZ,
    WaveCatchupProbe,
)
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveTaskPayload,
)
from ditto_data.ingestion.waves import WaveName
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_platform.foundation import (
    SQLiteMigration,
    SQLiteMigrationError,
    SQLitePool,
    read_sqlite_user_version,
    reset_for_testing,
    run_sqlite_migrations,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
    WorkstationBackupSpaceError,
)
from ditto_platform.services import (
    AlertManager,
    NotificationLevel,
    NotificationSettings,
    TemplateEngine,
    WebhookSender,
)
from typer.testing import CliRunner


class _FakeDiskUsage(NamedTuple):
    total: int
    used: int
    free: int


def _template_dir() -> Path:
    return (
        Path(__file__).resolve().parents[2]
        / "src"
        / "ditto_apps"
        / "registry"
        / "infra"
        / "notification_templates"
    )


def _start_local_webhook_server() -> tuple[HTTPServer, str, list[dict[str, Any]]]:
    received: list[dict[str, Any]] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            received.append(json.loads(raw))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            del format, args

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/alert", received


async def _assert_non_blocking_readyz_during_subprocess() -> None:
    subprocess_exec = BoundedSubprocessExecutor(max_workers=1)
    try:
        worker_pid = await subprocess_exec.run_async(os.getpid)
        assert worker_pid != os.getpid()

        transport = httpx.ASGITransport(app=fastapi_app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            heavy_task = asyncio.create_task(subprocess_exec.run_async(time.sleep, 0.6))
            latencies: list[float] = []
            while not heavy_task.done():
                t0 = time.perf_counter()
                resp = await client.get("/readyz")
                elapsed = time.perf_counter() - t0
                assert resp.status_code == 200
                body = resp.json()
                assert body["status"] == "ready"
                assert all(
                    body["checks"][key]["ok"] is True
                    for key in (
                        "workstation_db",
                        "reference_db",
                        "lake_catalog_db",
                        "scheduler",
                    )
                )
                latencies.append(elapsed)
                await asyncio.sleep(0.03)
            await heavy_task
            assert len(latencies) >= 4
            assert sorted(latencies)[len(latencies) // 2] < 0.25

            healthz = await client.get("/healthz")
            assert healthz.status_code == 200
            features = healthz.json()["features"]
            assert features["scheduler"] is True
            assert "prefect" not in features
            assert "observability" not in features
    finally:
        subprocess_exec.shutdown(wait=True)


def _seed_three_workstation_dbs(state_root: Path) -> None:
    for sub in ("workstation", "reference", "catalog", "workstation/attachments/acc1"):
        (state_root / sub).mkdir(parents=True, exist_ok=True)

    ws_pool = SQLitePool(str(state_root / "workstation" / "workstation.sqlite"))
    initialize_workstation_storage(ws_pool)
    with ws_pool.get_connection() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS seam2_marker ("
            "id INTEGER PRIMARY KEY, note TEXT NOT NULL)"
        )
        conn.execute("INSERT INTO seam2_marker VALUES (1, 'ledger-truth-v1')")
        conn.commit()
    ws_pool.close_all()

    ref_store = ReferenceStore(state_root)
    ref_store.upsert_trading_calendar("SSE", [(date(2026, 6, 12), True)])
    LakeCatalogStore(state_root)

    (state_root / "workstation" / "attachments" / "acc1" / "slip.txt").write_text(
        "order-fill-slip-001\n", encoding="utf-8"
    )


def _verify_gfs_cap_and_low_space_breaker(state_root: Path, tmp_path: Path) -> None:
    webhook_server, webhook_url, webhook_receipts = _start_local_webhook_server()
    alert_mgr = AlertManager(
        TemplateEngine([_template_dir()]),
        [WebhookSender(NotificationSettings(webhook_url=webhook_url))],
    )
    try:
        low_space_svc = WorkstationBackupService(
            ditto_backup_layout(state_root),
            disk_usage_fn=lambda _: _FakeDiskUsage(
                100 * 1024**3, 99 * 1024**3, 1 * 1024**3
            ),
            on_failure_alert=lambda summary, detail: alert_mgr.send_alert(
                "system_ops_alert",
                {
                    "category": "backup_failure",
                    "summary": summary,
                    "detail": detail,
                    "wave": None,
                    "target_date": "2026-06-12",
                    "timestamp": datetime.now(UTC).isoformat(),
                },
                level=NotificationLevel.ERROR,
            ),
        )
        with pytest.raises(WorkstationBackupSpaceError):
            low_space_svc.backup(profile="core", force=True)
        assert any(r["category"] == "backup_failure" for r in webhook_receipts)

        gfs_dir = tmp_path / "gfs_backups"
        fake_now = [datetime(2026, 5, 1, 22, 15, tzinfo=UTC)]
        gfs_svc = WorkstationBackupService(
            ditto_backup_layout(state_root),
            backup_dir=gfs_dir,
            clock=lambda: fake_now[0],
            disk_usage_fn=lambda _: _FakeDiskUsage(10**12, 10**11, 50 * 1024**3),
        )
        for day_i in range(36):
            fake_now[0] = datetime(2026, 5, 1, 22, 15, tzinfo=UTC) + timedelta(
                days=day_i
            )
            gfs_svc.backup(profile="core", dbs=["workstation"], force=True)
        retained_gfs = list(gfs_dir.glob("ditto-core-*.tar.gz"))
        assert 7 <= len(retained_gfs) <= 11

        capped = gfs_svc.backup(
            profile="core", dbs=["workstation"], force=True, max_dir_bytes=1
        )
        assert capped.retained_archives == 2
    finally:
        webhook_server.shutdown()
        webhook_server.server_close()


def _assert_restored_state_matches(state_root: Path) -> None:
    reopened_ws = SQLitePool(str(state_root / "workstation" / "workstation.sqlite"))
    reopened_ref = ReferenceStore(state_root)
    reopened_cat = LakeCatalogStore(state_root)
    try:
        assert reopened_ws.ping() is True
        assert reopened_ws.user_version() == 6
        with reopened_ws.get_connection() as conn:
            row = conn.execute("SELECT note FROM seam2_marker").fetchone()
            assert row is not None
            assert row[0] == "ledger-truth-v1"
        assert reopened_ref.is_trading_day(date(2026, 6, 12)) is True
        assert reopened_ref.db.user_version() == 3
        assert reopened_cat.db.user_version() == 2
        slip = (
            state_root / "workstation" / "attachments" / "acc1" / "slip.txt"
        ).read_text(encoding="utf-8")
        assert slip == "order-fill-slip-001\n"
    finally:
        reopened_ws.close_all()


def _make_catchup_runner(
    clock_now: list[datetime],
    ran_waves: list[WaveName],
) -> Any:
    def _runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        ran_waves.append(wave)
        iso = clock_now[0].isoformat()
        if wave == "wave3":
            return WaveExecutionOutcome(
                wave=wave,
                target_date=day.isoformat(),
                status="failed",
                started_at=iso,
                finished_at=iso,
                duration_ms=8.0,
                backup_status="failed",
                backup_error="Simulated wave3 backup failure",
                error_message="Simulated wave3 backup failure",
            )
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="success",
            started_at=iso,
            finished_at=iso,
            duration_ms=8.0,
        )

    return _runner


@pytest.mark.integration
@pytest.mark.asyncio
async def test_seam2_part1_scheduler_catchup_holiday_skip_readyz_and_webhook_alerts(
    tmp_path: Path,
) -> None:
    """Seam 2.1: catch-up, holiday skip, non-blocking /readyz & real HTTP webhook."""
    config_root = tmp_path / "config"
    state_root = tmp_path / "state"
    cache_root = tmp_path / "cache"
    for folder in (
        config_root,
        state_root,
        cache_root,
        state_root / "workstation",
        state_root / "reference",
        state_root / "catalog",
    ):
        folder.mkdir(parents=True, exist_ok=True)

    workstation_pool = SQLitePool(
        str(state_root / "workstation" / "workstation.sqlite")
    )
    initialize_workstation_storage(workstation_pool)
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 12), True),
            (date(2026, 6, 13), False),
            (date(2026, 6, 15), False),
        ],
    )
    probe = WaveCatchupProbe(ref_store, cat_store)

    webhook_server, webhook_url, webhook_receipts = _start_local_webhook_server()
    alert_manager = AlertManager(
        TemplateEngine([_template_dir()]),
        [WebhookSender(NotificationSettings(webhook_url=webhook_url))],
    )
    handles = RuntimeDatabaseHandles(
        workstation_pool=workstation_pool,
        reference_store=ref_store,
        catalog_store=cat_store,
        catchup_probe=probe,
        alert_manager=alert_manager,
    )

    clock_now = [datetime(2026, 6, 12, 9, 0, tzinfo=SHANGHAI_TZ)]
    ran_waves: list[WaveName] = []
    scheduler = EmbeddedWaveScheduler(
        state_root=state_root,
        catchup_probe=probe,
        alert_manager=alert_manager,
        clock=lambda: clock_now[0],
        wave_runner=_make_catchup_runner(clock_now, ran_waves),
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
    )
    scheduler.start()
    fastapi_app.state.runtime_paths = RuntimePaths(
        config_root=config_root,
        state_root=state_root,
        cache_root=cache_root,
    )
    fastapi_app.state.runtime_handles = handles
    fastapi_app.state.wave_scheduler = scheduler
    fastapi_app.state.runtime_initialized = True

    try:
        first = await scheduler.reconcile_due_waves(reason="startup")
        assert [o.wave for o in first] == ["wave4"]

        clock_now[0] = datetime(2026, 6, 12, 21, 0, tzinfo=SHANGHAI_TZ)
        assert [o.wave for o in await scheduler.patrol_tick()] == ["wave1", "wave2"]
        assert await scheduler.patrol_tick() == ()
        assert ran_waves == ["wave4", "wave1", "wave2"]

        # local-214 D2.5: 3 auto-retries with (5m, 15m, 30m) backoff before alert.
        for retry_dt, expect_alert in (
            (datetime(2026, 6, 12, 22, 20, tzinfo=SHANGHAI_TZ), False),
            (datetime(2026, 6, 12, 22, 26, tzinfo=SHANGHAI_TZ), False),
            (datetime(2026, 6, 12, 22, 42, tzinfo=SHANGHAI_TZ), False),
            (datetime(2026, 6, 12, 23, 13, tzinfo=SHANGHAI_TZ), True),
        ):
            clock_now[0] = retry_dt
            assert [o.wave for o in await scheduler.patrol_tick()] == ["wave3"]
            assert any(r["category"] == "backup_failure" for r in webhook_receipts) is (
                expect_alert
            )

        # Monday holiday wakes up after missed Sat 07:00 weekly -> catches up once,
        # then subsequent holiday & Saturday ticks skip cleanly (zero daily waves).
        clock_now[0] = datetime(2026, 6, 15, 21, 0, tzinfo=SHANGHAI_TZ)
        weekly_catchup = await scheduler.patrol_tick()
        assert [(o.wave, o.target_date) for o in weekly_catchup] == [
            ("weekly", "2026-06-13")
        ]
        assert await scheduler.patrol_tick() == ()
        clock_now[0] = datetime(2026, 6, 13, 21, 0, tzinfo=SHANGHAI_TZ)
        assert await scheduler.patrol_tick() == ()

        await _assert_non_blocking_readyz_during_subprocess()
    finally:
        scheduler.shutdown(wait=False)
        webhook_server.shutdown()
        webhook_server.server_close()
        workstation_pool.close_all()
        fastapi_app.state.wave_scheduler = None
        fastapi_app.state.runtime_handles = None
        fastapi_app.state.runtime_initialized = False


@pytest.mark.integration
def test_seam2_part2_sqlite_sequential_migrations_upgrade_and_atomic_rollback(
    tmp_path: Path,
) -> None:
    """Seam 2.2: 3 ADR 0024 DBs enroll cleanly, auto-upgrade & roll back."""
    ws_db = tmp_path / "workstation" / "workstation.sqlite"
    ws_db.parent.mkdir(parents=True, exist_ok=True)

    ws_pool = SQLitePool(str(ws_db))
    initialize_workstation_storage(ws_pool)
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    try:
        assert ws_pool.user_version() == 6
        assert ref_store.db.user_version() == 3
        assert cat_store.db.user_version() == 2
    finally:
        ws_pool.close_all()

    evolve_db = tmp_path / "evolve.sqlite"
    with sqlite3.connect(evolve_db) as conn:
        conn.execute("CREATE TABLE seed_items (id INTEGER PRIMARY KEY, label TEXT)")
        conn.execute("INSERT INTO seed_items VALUES (1, 'preserved')")
        conn.commit()
        assert read_sqlite_user_version(conn) == 0

    migs = (
        SQLiteMigration(
            version=1,
            name="v1_baseline",
            sql=(
                "CREATE TABLE IF NOT EXISTS seed_items ("
                "id INTEGER PRIMARY KEY, label TEXT);"
            ),
        ),
        SQLiteMigration(
            version=2,
            name="v2_add_notes",
            sql="CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL);",
        ),
    )
    conn = sqlite3.connect(evolve_db)
    try:
        res = run_sqlite_migrations(conn, migs)
        assert res.previous_version == 0
        assert res.current_version == 2
        assert res.applied_versions == (1, 2)

        broken_migs = (
            *migs,
            SQLiteMigration(
                version=3,
                name="v3_broken_ddl",
                sql=(
                    "CREATE TABLE partial_should_rollback (id INTEGER PRIMARY KEY);\n"
                    "INSERT INTO missing_table_boom VALUES (1);"
                ),
            ),
        )
        with pytest.raises(SQLiteMigrationError):
            run_sqlite_migrations(conn, broken_migs)

        assert read_sqlite_user_version(conn) == 2
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        missing_partial = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='partial_should_rollback'"
        ).fetchone()
        assert missing_partial is None
        assert conn.execute("SELECT label FROM seed_items WHERE id=1").fetchone() == (
            "preserved",
        )
    finally:
        conn.close()


def _assert_locked_restore_fails_closed(
    runner: CliRunner,
    archive: Path,
    state_root: Path,
) -> None:
    live_writer = sqlite3.connect(
        state_root / "workstation" / "workstation.sqlite", isolation_level=None
    )
    try:
        live_writer.execute("BEGIN IMMEDIATE")
        res_locked = runner.invoke(
            cli_app,
            [
                "ops",
                "restore-workstation",
                "--archive",
                str(archive),
                "--state-root",
                str(state_root),
            ],
        )
        assert res_locked.exit_code == 1
        assert (
            json.loads(res_locked.output)["reason"] == "WORKSTATION_RESTORE_ACTIVE_LOCK"
        )
        live_writer.execute("ROLLBACK")
    finally:
        live_writer.close()


@pytest.mark.integration
def test_seam2_part3_tiered_backup_cli_guardrails_and_locked_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 2.3: real `ditto ops` CLI backup/restore, 4 guardrails & write-lock gate."""
    state_root = tmp_path / "workstation_state"
    ext_dest = tmp_path / "external_ssd"
    _seed_three_workstation_dbs(state_root)

    runner = CliRunner()
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)

    # 3a. Active read connection + CLI `--profile core` -> workstation + reference
    ws_db_posix = (state_root / "workstation" / "workstation.sqlite").as_posix()
    reader = sqlite3.connect(
        f"file:{ws_db_posix}?mode=ro",
        uri=True,
    )
    try:
        assert reader.execute("SELECT note FROM seam2_marker").fetchone() == (
            "ledger-truth-v1",
        )
        res_core = runner.invoke(
            cli_app,
            [
                "ops",
                "backup-workstation",
                "--state-root",
                str(state_root),
                "--profile",
                "core",
            ],
        )
    finally:
        reader.close()

    assert res_core.exit_code == 0, res_core.output
    core_payload = json.loads(res_core.output)
    assert core_payload["status"] == "completed"
    assert core_payload["included_dbs"] == ["workstation", "reference"]
    assert core_payload["compression"] == "gzip"
    core_archive = Path(core_payload["archive_path"])
    with tarfile.open(core_archive, "r:gz") as tar:
        assert "dbs/workstation.sqlite" in tar.getnames()
        assert "dbs/reference.sqlite" in tar.getnames()
        assert "dbs/lake_catalog.sqlite" not in tar.getnames()

    # 3b. Unchanged repeat CLI call skips disk write (0 incremental bytes)
    res_skip = runner.invoke(
        cli_app,
        [
            "ops",
            "backup-workstation",
            "--state-root",
            str(state_root),
            "--profile",
            "core",
        ],
    )
    assert res_skip.exit_code == 0, res_skip.output
    assert json.loads(res_skip.output)["status"] == "skipped_unchanged"

    # 3c. Explicit DITTO_BACKUP_ENABLED_DBS adds lake_catalog.sqlite
    monkeypatch.setenv("DITTO_BACKUP_ENABLED_DBS", "workstation,reference,lake_catalog")
    res_two = runner.invoke(
        cli_app,
        [
            "ops",
            "backup-workstation",
            "--state-root",
            str(state_root),
            "--profile",
            "core",
        ],
    )
    assert res_two.exit_code == 0, res_two.output
    assert json.loads(res_two.output)["included_dbs"] == [
        "workstation",
        "reference",
        "lake_catalog",
    ]

    # 3d. Manual `--profile full --dest <ext>` exports all 3 DBs + attachments
    res_full = runner.invoke(
        cli_app,
        [
            "ops",
            "backup-workstation",
            "--state-root",
            str(state_root),
            "--profile",
            "full",
            "--dest",
            str(ext_dest),
        ],
    )
    assert res_full.exit_code == 0, res_full.output
    full_payload = json.loads(res_full.output)
    assert full_payload["included_dbs"] == ["workstation", "reference", "lake_catalog"]
    assert full_payload["attachments_count"] == 1
    full_archive = Path(full_payload["archive_path"])
    assert full_archive.parent == ext_dest

    # 3e. GFS 7d+4w, dir space cap (>=2 kept), and <2 GiB breaker + webhook alert
    _verify_gfs_cap_and_low_space_breaker(state_root, tmp_path)

    # 3f. Active SQLite write lock -> CLI restore-workstation fails closed
    _assert_locked_restore_fails_closed(runner, full_archive, state_root)

    # 3g. Wipe state_root, restore via CLI, and read back identical state
    shutil.rmtree(state_root)
    res_restore = runner.invoke(
        cli_app,
        [
            "ops",
            "restore-workstation",
            "--archive",
            str(full_archive),
            "--state-root",
            str(state_root),
        ],
    )
    assert res_restore.exit_code == 0, res_restore.output
    assert json.loads(res_restore.output)["restored_dbs"] == [
        "workstation",
        "reference",
        "lake_catalog",
    ]
    _assert_restored_state_matches(state_root)


@pytest.mark.integration
def test_seam2_wave_identity_backup_failure_and_legacy_trading_v1_upgrade(
    tmp_path: Path,
) -> None:
    """Verify real wave identity, backup failure gating, and legacy trading v1."""
    # 1. Legacy user_version=0 trading.sqlite lacking execution_audit link columns
    legacy_trading = tmp_path / "legacy_trading.sqlite"
    with sqlite3.connect(legacy_trading) as conn:
        conn.execute(
            """
            CREATE TABLE execution_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                record_type TEXT NOT NULL,
                instrument_id INTEGER,
                instrument_scope TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            INSERT INTO execution_audit (
                run_id, trade_date, record_type,
                instrument_id, instrument_scope, payload
            )
            VALUES ('run-legacy', '2026-06-12', 'risk_scan', 1, 'instrument', '{}')
            """
        )
        conn.commit()
        assert read_sqlite_user_version(conn) == 0

    legacy_pool = SQLitePool(str(legacy_trading))
    try:
        initialize_workstation_storage(legacy_pool)
        assert legacy_pool.user_version() == 6
        cols = {
            str(row[1])
            for row in legacy_pool.get_connection().execute(
                "PRAGMA table_info(execution_audit)"
            )
        }
        assert {"correlation_id", "order_id", "fill_id"}.issubset(cols)
    finally:
        legacy_pool.close_all()

    # 2. Real DataLakeWaveScheduler + LakePartitionWriter for wave3:
    #    records wave="wave3" and fails completeness when backup fails.
    ws_root = tmp_path / "wave_ws"
    lake_root = ws_root / "lake"
    (ws_root / "workstation").mkdir(parents=True, exist_ok=True)
    ref_store = ReferenceStore(ws_root)
    cat_store = LakeCatalogStore(ws_root)
    ws_pool = SQLitePool(str(ws_root / "workstation" / "workstation.sqlite"))
    initialize_workstation_storage(ws_pool)
    ws_pool.close_all()

    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    target = date(2026, 6, 12)

    def _etf_handler(day: date) -> WaveTaskPayload:
        frame = pl.DataFrame(
            {
                "instrument_id": [510300],
                "trade_date": [day],
                "ticker": ["510300.SH"],
                "etf_category": ["broad"],
                "open": [4.0],
                "high": [4.1],
                "low": [3.95],
                "close": [4.05],
                "pre_close": [4.0],
                "volume": [1_000_000.0],
                "amount": [4_050_000.0],
                "adj_factor": [1.0],
                "adj_status": ["OK"],
                "unit_nav": [4.04],
                "accum_nav": [4.04],
                "nav_as_of_date": [day],
                "nav_available_date": [day],
                "nav_premium_rate": [0.0025],
                "lagged_premium_rate": [0.001],
                "fund_shares": [1_000_000_000.0],
                "share_as_of_date": [day],
                "share_change_1d": [0.0],
                "est_net_flow_cny": [0.0],
                "settlement_cycle": [1],
                "price_limit_rate": [0.1],
                "up_limit": [4.4],
                "down_limit": [3.6],
                "limit_rule": ["etf_10pct"],
                "limit_source": ["exchange"],
                "is_limit_up": [False],
                "is_limit_down": [False],
                "source": ["tushare"],
            }
        )
        return WaveTaskPayload(
            frame=frame,
            partition_key=str(day.year),
            source="tushare",
        )

    def _cn_macro_handler(day: date) -> WaveTaskPayload:
        frame = pl.DataFrame(
            {
                "indicator_code": ["CN_YIELD_10Y"],
                "obs_date": [day],
                "period_end": [day],
                "available_date": [day],
                "value": [2.15],
                "frequency": ["D"],
                "source": ["chinabond"],
            }
        )
        return WaveTaskPayload(
            frame=frame,
            partition_key="all",
            source="chinabond",
        )

    backup_svc = WorkstationBackupService(
        ditto_backup_layout(ws_root),
        disk_usage_fn=lambda _: _FakeDiskUsage(10**12, 10**11, 50 * 1024**3),
    )
    failing_scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        backup_service=lambda: (_ for _ in ()).throw(RuntimeError("disk offline")),
        task_handlers={
            "etf_bars_nav_daily": _etf_handler,
            "macro_cn_indicators_pit": _cn_macro_handler,
        },
    )
    probe = WaveCatchupProbe(ref_store, cat_store, state_root=ws_root)

    fail_report = failing_scheduler.run_wave("wave3", target_date=target)
    assert fail_report.failed_datasets == ()
    assert fail_report.backup_status == "failed"
    runs_w3 = cat_store.list_ingestion_runs(wave="wave3", limit=10)
    assert any(
        r.dataset_key == "etf_bars_nav_daily"
        and r.wave == "wave3"
        and r.status == "success"
        for r in runs_w3
    )
    # Without a successful backup receipt for target_date, wave3 MUST NOT be complete!
    assert probe.is_wave_complete("wave3", target, persisted_completed=False) is False

    # Now run wave3 with real WorkstationBackupService -> wave3 completes cleanly!
    ok_scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        backup_service=lambda: backup_svc.backup(profile="core"),
        task_handlers={
            "etf_bars_nav_daily": _etf_handler,
            "macro_cn_indicators_pit": _cn_macro_handler,
        },
    )
    ok_report = ok_scheduler.run_wave("wave3", target_date=target)
    assert ok_report.failed_datasets == ()
    assert ok_report.backup_status in {"completed", "skipped_unchanged"}
    assert probe.is_wave_complete("wave3", target, persisted_completed=False) is True


async def _assert_live_lifespan_readyz_v1() -> None:
    """Boot real FastAPI lifespan and assert all 3 SQLite DBs + scheduler are ready."""
    fastapi_app.state.dishka_container = make_async_app_container()
    async with fastapi_lifespan(fastapi_app):
        transport = httpx.ASGITransport(app=fastapi_app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            ready = await client.get("/readyz")
            assert ready.status_code == 200
            body = ready.json()
            assert body["status"] == "ready"
            checks = body["checks"]
            expected_details = {
                "workstation_db": "ok (v6)",
                "reference_db": "ok (v3)",
                "lake_catalog_db": "ok (v2)",
            }
            for key, expected_detail in expected_details.items():
                assert checks[key]["ok"] is True
                assert checks[key]["detail"] == expected_detail
            assert checks["scheduler"]["ok"] is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_seam2_real_lifespan_boot_all_three_dbs_and_post_restore_boot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boot real FastAPI lifespan, verify 3 DBs v1 + R4 risk, backup & re-boot."""
    state_root = tmp_path / "live_state"
    config_root = tmp_path / "live_config"
    cache_root = tmp_path / "live_cache"
    ext_dest = tmp_path / "ext_backup"
    config_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(config_root))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("DITTO_ENV", "testing")
    monkeypatch.setenv("DITTO_SCHEDULER_AUTO_CATCHUP", "0")
    monkeypatch.setenv("TUSHARE_TOKEN", "seam2-lifespan-test-token")
    monkeypatch.delenv("SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)

    prior_container = getattr(fastapi_app.state, "dishka_container", None)
    reset_for_testing()
    try:
        # 1. Boot real lifespan against empty state_root
        await _assert_live_lifespan_readyz_v1()

        # Verify R4 risk tables are enrolled in workstation.sqlite v5 baseline!
        ws_conn = sqlite3.connect(state_root / "workstation" / "workstation.sqlite")
        try:
            assert read_sqlite_user_version(ws_conn) == 6
            tables = {
                str(row[0])
                for row in ws_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            assert {
                "risk_events",
                "risk_state_snapshots",
                "daily_risk_reports",
            }.issubset(tables)
        finally:
            ws_conn.close()
        assert not (state_root / "metadata" / "metadata.sqlite").exists()

        # 2. Full backup -> wipe state_root -> CLI restore -> re-boot real lifespan!
        runner = CliRunner()
        res_bak = runner.invoke(
            cli_app,
            [
                "ops",
                "backup-workstation",
                "--state-root",
                str(state_root),
                "--profile",
                "full",
                "--dest",
                str(ext_dest),
            ],
        )
        assert res_bak.exit_code == 0, res_bak.output
        archive_path = Path(json.loads(res_bak.output)["archive_path"])

        shutil.rmtree(state_root)
        assert not state_root.exists()

        res_res = runner.invoke(
            cli_app,
            [
                "ops",
                "restore-workstation",
                "--archive",
                str(archive_path),
                "--state-root",
                str(state_root),
            ],
        )
        assert res_res.exit_code == 0, res_res.output

        reset_for_testing()
        await _assert_live_lifespan_readyz_v1()
    finally:
        fastapi_app.state.dishka_container = prior_container
        reset_for_testing()
