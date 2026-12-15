"""Seam 2 acceptance suite for local-184 (single-process runtime closure).

Exercises real SQLite databases, real OS file locks, real FastAPI probes
(``/healthz``, ``/readyz``, ``/api/v1/status``, ``/api/v1/system/data-health``,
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
import pytest
from ditto_application.data_lake_waves import WaveName
from ditto_application.processes.ingestion.wave_catchup import (
    SHANGHAI_TZ,
    WaveCatchupProbe,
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
from ditto_apps.registry.runtime_handles import RuntimeDatabaseHandles
from ditto_data.state.control_store import StateControlStore
from ditto_execution.di import initialize_execution_storage
from ditto_platform.foundation import (
    SQLiteMigration,
    SQLiteMigrationError,
    SQLitePool,
    read_sqlite_user_version,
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
                    for key in ("metadata_db", "trading_db", "state_db", "scheduler")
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
    for sub in ("trading", "state", "metadata", "state/attachments/acc1"):
        (state_root / sub).mkdir(parents=True, exist_ok=True)

    trading_pool = SQLitePool(str(state_root / "trading" / "trading.sqlite"))
    initialize_execution_storage(trading_pool)
    with trading_pool.get_connection() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS seam2_marker ("
            "id INTEGER PRIMARY KEY, note TEXT NOT NULL)"
        )
        conn.execute("INSERT INTO seam2_marker VALUES (1, 'ledger-truth-v1')")
        conn.commit()
    trading_pool.close_all()

    state_store = StateControlStore(state_root / "state")
    state_store.upsert_trading_calendar("SSE", [(date(2026, 6, 12), True)])

    meta_pool = SQLitePool(str(state_root / "metadata" / "metadata.sqlite"))
    with meta_pool.get_connection() as conn:
        conn.execute("CREATE TABLE seam2_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.execute("INSERT INTO seam2_meta VALUES ('strategy', 'momentum_v3')")
        conn.commit()
    meta_pool.close_all()

    (state_root / "state" / "attachments" / "acc1" / "slip.txt").write_text(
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
            state_root,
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
            state_root,
            backup_dir=gfs_dir,
            clock=lambda: fake_now[0],
            disk_usage_fn=lambda _: _FakeDiskUsage(10**12, 10**11, 50 * 1024**3),
        )
        for day_i in range(36):
            fake_now[0] = datetime(2026, 5, 1, 22, 15, tzinfo=UTC) + timedelta(
                days=day_i
            )
            gfs_svc.backup(profile="core", dbs=["trading"], force=True)
        retained_gfs = list(gfs_dir.glob("ditto-core-*.tar.gz"))
        assert 7 <= len(retained_gfs) <= 11

        capped = gfs_svc.backup(
            profile="core", dbs=["trading"], force=True, max_dir_bytes=1
        )
        assert capped.retained_archives == 2
    finally:
        webhook_server.shutdown()
        webhook_server.server_close()


def _assert_restored_state_matches(state_root: Path) -> None:
    reopened_trading = SQLitePool(str(state_root / "trading" / "trading.sqlite"))
    reopened_meta = SQLitePool(str(state_root / "metadata" / "metadata.sqlite"))
    reopened_state = StateControlStore(state_root / "state")
    try:
        assert reopened_trading.ping() is True
        assert reopened_trading.user_version() == 1
        with reopened_trading.get_connection() as conn:
            row = conn.execute("SELECT note FROM seam2_marker").fetchone()
            assert row is not None
            assert row[0] == "ledger-truth-v1"
        assert reopened_state.is_trading_day(date(2026, 6, 12)) is True
        assert reopened_state.user_version() == 1
        with reopened_meta.get_connection() as conn:
            row = conn.execute("SELECT v FROM seam2_meta WHERE k='strategy'").fetchone()
            assert row is not None
            assert row[0] == "momentum_v3"
        slip = (state_root / "state" / "attachments" / "acc1" / "slip.txt").read_text(
            encoding="utf-8"
        )
        assert slip == "order-fill-slip-001\n"
    finally:
        reopened_trading.close_all()
        reopened_meta.close_all()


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
        state_root / "metadata",
        state_root / "trading",
    ):
        folder.mkdir(parents=True, exist_ok=True)

    metadata_pool = SQLitePool(str(state_root / "metadata" / "metadata.sqlite"))
    trading_pool = SQLitePool(str(state_root / "trading" / "trading.sqlite"))
    initialize_execution_storage(trading_pool)
    state_store = StateControlStore(state_root / "state")
    state_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 12), True),
            (date(2026, 6, 13), False),
            (date(2026, 6, 15), False),
        ],
    )
    probe = WaveCatchupProbe(state_store)

    webhook_server, webhook_url, webhook_receipts = _start_local_webhook_server()
    alert_manager = AlertManager(
        TemplateEngine([_template_dir()]),
        [WebhookSender(NotificationSettings(webhook_url=webhook_url))],
    )
    handles = RuntimeDatabaseHandles(
        metadata_pool=metadata_pool,
        trading_pool=trading_pool,
        state_store=state_store,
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
        caught = await scheduler.patrol_tick()
        assert [o.wave for o in caught] == ["wave1", "wave2"]
        assert await scheduler.patrol_tick() == ()
        assert ran_waves == ["wave4", "wave1", "wave2"]

        clock_now[0] = datetime(2026, 6, 15, 21, 0, tzinfo=SHANGHAI_TZ)
        assert await scheduler.patrol_tick() == ()
        clock_now[0] = datetime(2026, 6, 13, 21, 0, tzinfo=SHANGHAI_TZ)
        assert await scheduler.patrol_tick() == ()

        clock_now[0] = datetime(2026, 6, 12, 22, 20, tzinfo=SHANGHAI_TZ)
        failed = await scheduler.patrol_tick()
        assert [o.wave for o in failed] == ["wave3"]
        assert any(r["category"] == "backup_failure" for r in webhook_receipts)

        await _assert_non_blocking_readyz_during_subprocess()
    finally:
        scheduler.shutdown(wait=False)
        webhook_server.shutdown()
        webhook_server.server_close()
        metadata_pool.close_all()
        trading_pool.close_all()
        fastapi_app.state.wave_scheduler = None
        fastapi_app.state.runtime_handles = None
        fastapi_app.state.runtime_initialized = False


@pytest.mark.integration
def test_seam2_part2_sqlite_sequential_migrations_upgrade_and_atomic_rollback(
    tmp_path: Path,
) -> None:
    """Seam 2.2: 3 DBs enroll at v1, auto-upgrade sequentially, and roll back."""
    meta_db = tmp_path / "metadata" / "metadata.sqlite"
    trading_db = tmp_path / "trading" / "trading.sqlite"
    meta_db.parent.mkdir(parents=True, exist_ok=True)
    trading_db.parent.mkdir(parents=True, exist_ok=True)

    meta_pool = SQLitePool(str(meta_db))
    trading_pool = SQLitePool(str(trading_db))
    initialize_execution_storage(trading_pool)
    state_store = StateControlStore(tmp_path / "state")
    try:
        assert meta_pool.user_version() >= 0
        assert trading_pool.user_version() == 1
        assert state_store.user_version() == 1
    finally:
        meta_pool.close_all()
        trading_pool.close_all()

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
        state_root / "trading" / "trading.sqlite", isolation_level=None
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

    # 3a. Active read connection + CLI `--profile core` -> trading only
    reader = sqlite3.connect(
        f"file:{(state_root / 'trading' / 'trading.sqlite').as_posix()}?mode=ro",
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
    assert core_payload["included_dbs"] == ["trading"]
    assert core_payload["compression"] == "gzip"
    core_archive = Path(core_payload["archive_path"])
    with tarfile.open(core_archive, "r:gz") as tar:
        assert "dbs/trading.sqlite" in tar.getnames()
        assert "dbs/ditto.sqlite" not in tar.getnames()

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

    # 3c. Explicit DITTO_BACKUP_ENABLED_DBS=trading,ditto includes ditto.sqlite
    monkeypatch.setenv("DITTO_BACKUP_ENABLED_DBS", "trading,ditto")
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
    assert json.loads(res_two.output)["included_dbs"] == ["trading", "ditto"]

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
    assert full_payload["included_dbs"] == ["trading", "ditto", "metadata"]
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
        "trading",
        "ditto",
        "metadata",
    ]
    _assert_restored_state_matches(state_root)
