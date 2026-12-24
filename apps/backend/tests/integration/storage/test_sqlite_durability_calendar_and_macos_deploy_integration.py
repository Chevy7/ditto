"""Integration tests for SQLite FULL sync policy, trading calendar API, & macOS deploy.

Covers:
1. Per-DB PRAGMA synchronous policy read-back: workstation & reference == FULL (2),
   lake_catalog == NORMAL (1) across worker threads.
2. GET /api/v1/system/trading-calendar returns ordered open dates from reference.sqlite.
3. Mac mini verifiable deploy precheck, missing C1 watermark block, cutover receipt,
   v8 -> v7 anti-blind-rollback hard block, compatible rollback, and core backup DR
   restore of manual ledger + reference + strategy_trial_dedup.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

import pytest
from ditto_application.config.backup_spec import ditto_backup_layout
from ditto_application.processes.maintenance.macos_deploy import (
    ACTIVE_RELEASE_STATE_FILENAME,
    RELEASE_MANIFEST_FILENAME,
    MacOSDeployError,
    MacOSDeployRuntime,
    MacOSDeployTarget,
    execute_macos_cutover,
    execute_macos_rollback,
    read_release_manifest,
    render_launchd_plist,
    run_macos_deploy_precheck,
)
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_apps.cli.commands.ops import app as ops_app
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.infra.workstation_storage import initialize_workstation_storage
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore, LakeCommitRecord
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    SQLiteClient,
    SQLitePool,
    WorkstationDatabase,
    open_sqlite_path,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
)
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.storage.sqlite.trial_counter import (
    SQLiteStrategyTrialCounterStore,
)
from ditto_strategy.trial_counter import TrialDedupEntry
from typer.testing import CliRunner

pytestmark = [pytest.mark.integration]

_RUNNER = CliRunner()


class _FakeDiskUsage(NamedTuple):
    total: int
    used: int
    free: int


def _seed_release_dir(
    release_dir: Path,
    *,
    version: str = "0.1.0",
    web_version: str | None = None,
) -> Path:
    release_dir.mkdir(parents=True, exist_ok=True)
    (release_dir / "package.json").write_text(
        json.dumps({"name": "ditto", "version": version}), encoding="utf-8"
    )
    (release_dir / "pyproject.toml").write_text(
        f'[project]\nname = "ditto"\nversion = "{version}"\n', encoding="utf-8"
    )
    web_pkg = release_dir / "apps" / "web" / "package.json"
    web_pkg.parent.mkdir(parents=True, exist_ok=True)
    web_pkg.write_text(
        json.dumps({"name": "@ditto/web", "version": web_version or version}),
        encoding="utf-8",
    )
    openapi = release_dir / "contracts" / "openapi" / "v1.json"
    openapi.parent.mkdir(parents=True, exist_ok=True)
    openapi.write_text(
        '{"openapi":"3.1.0","info":{"version":"1.0.0"}}', encoding="utf-8"
    )
    web_dist = release_dir / "apps" / "web" / "dist"
    web_dist.mkdir(parents=True, exist_ok=True)
    (web_dist / "index.html").write_text(
        "<html><body>Ditto</body></html>", encoding="utf-8"
    )

    # Copy real plist template from repository root
    repo_root = Path(__file__).resolve().parents[5]
    src_tpl = repo_root / "deploy" / "macos" / "org.ditto.workstation.plist.template"
    dst_tpl = release_dir / "deploy" / "macos" / "org.ditto.workstation.plist.template"
    dst_tpl.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_tpl, dst_tpl)
    return release_dir


def _seed_state_with_all_watermarks(
    state_root: Path,
    *,
    omit_datasets: frozenset[str] = frozenset(),
) -> None:
    (state_root / "workstation").mkdir(parents=True, exist_ok=True)
    ws_pool = SQLitePool(
        str(state_root / "workstation" / "workstation.sqlite"), synchronous="FULL"
    )
    try:
        initialize_workstation_storage(ws_pool)
    finally:
        ws_pool.close_all()

    ref_store = ReferenceStore(state_root)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 9, 30), True),
            (date(2026, 10, 1), False),
            (date(2026, 10, 8), True),
            (date(2026, 10, 9), True),
        ],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=600519,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2001, 8, 27),
                is_active=True,
            )
        ]
    )

    cat_store = LakeCatalogStore(state_root)
    for ds_key, spec in LAKE_DATASET_SPECS.items():
        if ds_key in omit_datasets:
            continue
        cat_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key=ds_key,
                partition_key="2026",
                wave=spec.wave,
                latest_business_date=date(2026, 10, 9),
                row_count=100,
                checksum_sha256="a" * 64,
                source="tushare",
            )
        )


def test_per_database_sqlite_synchronous_policy_verified_across_threads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify workstation/reference use FULL (2) and lake_catalog uses NORMAL (1)."""
    for env_var in (
        "SQLITE_PATH",
        "DITTO_WORKSTATION_SQLITE_PATH",
        "DITTO_TRADING_SQLITE_PATH",
    ):
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))

    container = make_app_container()
    try:
        ws_db = container.get(WorkstationDatabase)
        ref_store = container.get(ReferenceStore)
        cat_store = container.get(LakeCatalogStore)

        ws_modes: list[int] = []
        ref_modes: list[int] = []
        cat_modes: list[int] = []

        def _worker() -> None:
            ws_modes.append(ws_db.pool.synchronous_mode())
            with ref_store._connect(readonly=False) as rconn:
                ref_modes.append(int(rconn.execute("PRAGMA synchronous").fetchone()[0]))
            with cat_store._connect(readonly=False) as cconn:
                cat_modes.append(int(cconn.execute("PRAGMA synchronous").fetchone()[0]))

        threads = [threading.Thread(target=_worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        assert set(ws_modes) == {2}
        assert set(ref_modes) == {2}
        assert set(cat_modes) == {1}

        # Direct open_sqlite_path honors explicit synchronous="FULL"
        with open_sqlite_path(
            tmp_path / "workstation" / "workstation.sqlite", synchronous="FULL"
        ) as direct_conn:
            assert int(direct_conn.execute("PRAGMA synchronous").fetchone()[0]) == 2
    finally:
        container.close()


def test_system_trading_calendar_endpoint_returns_ordered_open_dates(
    tmp_path: Path,
) -> None:
    """GET /api/v1/system/trading-calendar returns ordered SSE open dates."""
    from dishka import Provider, Scope, make_async_container, provide
    from dishka.integrations.fastapi import setup_dishka
    from ditto_apps.api.routes.system_ops import router as system_ops_router
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    _seed_state_with_all_watermarks(tmp_path)
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    health_svc = SystemDataHealthQueryService(
        reference_store=ref_store,
        catalog_store=cat_store,
        fallback_guard=FuyaoEmergencyFallbackGuard(state_root=tmp_path),
    )

    class _Provider(Provider):
        scope = Scope.APP

        @provide
        def health(self) -> SystemDataHealthQueryService:
            return health_svc

    app = FastAPI()
    app.include_router(system_ops_router, prefix="/api/v1")
    setup_dishka(make_async_container(_Provider()), app)

    with TestClient(app) as client:
        resp = client.get("/api/v1/system/trading-calendar?exchange=SSE")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["exchange"] == "SSE"
        assert data["open_dates"] == ["2026-09-30", "2026-10-08", "2026-10-09"]
        assert data["earliest_date"] == "2026-09-30"
        assert data["latest_date"] == "2026-10-09"
        assert data["session_count"] == 3


def test_macos_deploy_precheck_and_cutover_receipt(
    tmp_path: Path,
) -> None:
    """Precheck blocks bad manifests/missing C1; cutover writes manifest and plist."""
    state_root = tmp_path / "state"
    config_root = tmp_path / "config"
    cache_root = tmp_path / "cache"
    plist_path = tmp_path / "LaunchAgents" / "org.ditto.workstation.plist"

    # 1. Manifest version mismatch fails closed
    bad_rel = _seed_release_dir(
        tmp_path / "bad_rel", version="0.1.0", web_version="0.2.0"
    )
    _seed_state_with_all_watermarks(state_root)
    bad_pre = run_macos_deploy_precheck(
        release_dir=bad_rel,
        state_root=state_root,
        doctor_runner=lambda _sr: (True, ()),
    )
    assert bad_pre.ok is False
    assert any("version mismatch" in err for err in bad_pre.errors)

    # 2. Missing C1 dataset watermark (`eq_valuation_daily`) blocks cutover!
    missing_c1_state = tmp_path / "missing_c1_state"
    _seed_state_with_all_watermarks(
        missing_c1_state, omit_datasets=frozenset({"eq_valuation_daily"})
    )
    good_rel = _seed_release_dir(tmp_path / "rel_v8", version="0.1.0")
    with pytest.raises(MacOSDeployError) as exc_c1:
        run_macos_deploy_precheck(
            release_dir=good_rel,
            state_root=missing_c1_state,
            doctor_runner=lambda _sr: (True, ()),
            strict=True,
        )
    assert exc_c1.value.details["code"] == "MACOS_CORE_WATERMARK_MISSING"
    assert "eq_valuation_daily" in str(exc_c1.value)

    # 3. Full verifiable cutover succeeds with injected launchctl/plutil & HTTP probes
    ran_cmds: list[tuple[str, ...]] = []

    def _fake_cmd(argv: Sequence[str]) -> tuple[int, str, str]:
        ran_cmds.append(tuple(argv))
        return 0, "ok", ""

    def _fake_http(url: str) -> tuple[int, dict[str, object]]:
        if url.endswith("/readyz"):
            return 200, {"status": "ready"}
        return 200, {
            "git_sha": "abc1234567890",
            "scheduler": {"alive": True},
        }

    bk_svc = WorkstationBackupService(
        ditto_backup_layout(state_root),
        disk_usage_fn=lambda _: _FakeDiskUsage(10**12, 10**11, 50 * 1024**3),
    )
    target = MacOSDeployTarget(
        release_dir=good_rel,
        state_root=state_root,
        config_root=config_root,
        cache_root=cache_root,
        plist_path=plist_path,
        port=8199,
    )
    runtime = MacOSDeployRuntime(
        run_cmd=_fake_cmd,
        http_get_json=_fake_http,
        backup_service=bk_svc,
        doctor_runner=lambda _sr: (True, ()),
        retry_delay_seconds=0.0,
    )
    receipt = execute_macos_cutover(
        target,
        git_sha="abc1234567890",
        environment_lock_hash="env-sha256-lock",
        runtime=runtime,
    )
    assert receipt.mode == "cutover"
    assert receipt.readyz_ok is True
    assert receipt.scheduler_alive is True
    assert receipt.status_git_sha == "abc1234567890"
    assert receipt.pre_cutover_backup_path is not None
    assert Path(receipt.pre_cutover_backup_path).is_file()
    assert plist_path.is_file()
    assert (plist_path.stat().st_mode & 0o777) == 0o600
    assert "<string>8199</string>" in plist_path.read_text(encoding="utf-8")
    assert any(cmd[0] == "plutil" for cmd in ran_cmds)
    assert any(cmd[0] == "launchctl" for cmd in ran_cmds)

    manifest = read_release_manifest(good_rel)
    assert manifest.max_supported_sqlite_versions == {
        "workstation": 8,
        "reference": 3,
        "lake_catalog": 2,
    }


def test_macos_rollback_blocks_schema_downgrade_and_allows_compatible_release(
    tmp_path: Path,
) -> None:
    """Rollback hard-blocks v8 -> v7 downgrade and allows schema-compatible rollback."""
    state_root = tmp_path / "state"
    config_root = tmp_path / "config"
    cache_root = tmp_path / "cache"
    plist_path = tmp_path / "LaunchAgents" / "org.ditto.workstation.plist"
    _seed_state_with_all_watermarks(state_root)

    def _fake_cmd(_argv: Sequence[str]) -> tuple[int, str, str]:
        return 0, "ok", ""

    old_v7_rel = _seed_release_dir(tmp_path / "rel_v7", version="0.1.0")
    old_manifest = {
        "product_version": "0.1.0",
        "git_sha": "old0000007",
        "api_contract_sha256": hashlib.sha256(b"old").hexdigest(),
        "environment_lock_hash": "old-lock",
        "max_supported_sqlite_versions": {
            "workstation": 7,
            "reference": 3,
            "lake_catalog": 2,
        },
        "pre_cutover_backup_path": "/backups/pre-cutover-core.tar.gz",
        "created_at": "2026-12-23T00:00:00Z",
    }
    (old_v7_rel / RELEASE_MANIFEST_FILENAME).write_text(
        json.dumps(old_manifest), encoding="utf-8"
    )

    v7_target = MacOSDeployTarget(
        release_dir=old_v7_rel,
        state_root=state_root,
        config_root=config_root,
        cache_root=cache_root,
        plist_path=plist_path,
        port=8199,
    )
    with pytest.raises(MacOSDeployError) as exc_rb:
        execute_macos_rollback(
            v7_target,
            runtime=MacOSDeployRuntime(
                run_cmd=_fake_cmd,
                http_get_json=lambda _url: (200, {"status": "ready"}),
                retry_delay_seconds=0.0,
            ),
        )
    assert exc_rb.value.details["code"] == "MACOS_ROLLBACK_SCHEMA_INCOMPATIBLE"
    assert "restore-workstation" in str(exc_rb.value)

    # CLI confirmation gate & hard block exit code 1
    cli_no_yes = _RUNNER.invoke(
        ops_app,
        [
            "deploy-macos",
            "--mode",
            "rollback",
            "--release-dir",
            str(old_v7_rel),
            "--state-root",
            str(state_root),
        ],
    )
    assert cli_no_yes.exit_code == 2
    cli_blocked = _RUNNER.invoke(
        ops_app,
        [
            "deploy-macos",
            "--mode",
            "rollback",
            "--release-dir",
            str(old_v7_rel),
            "--state-root",
            str(state_root),
            "--plist-path",
            str(plist_path),
            "--yes",
        ],
    )
    assert cli_blocked.exit_code == 1
    assert (
        json.loads(cli_blocked.stdout)["reason"] == "MACOS_ROLLBACK_SCHEMA_INCOMPATIBLE"
    )

    # Rollback to a schema-compatible release (workstation <= 8) succeeds cleanly
    compat_prev = _seed_release_dir(tmp_path / "rel_v8_prev", version="0.1.0")
    (compat_prev / RELEASE_MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                **old_manifest,
                "git_sha": "compat8888",
                "max_supported_sqlite_versions": {
                    "workstation": 8,
                    "reference": 3,
                    "lake_catalog": 2,
                },
            }
        ),
        encoding="utf-8",
    )
    compat_target = MacOSDeployTarget(
        release_dir=compat_prev,
        state_root=state_root,
        config_root=config_root,
        cache_root=cache_root,
        plist_path=plist_path,
        port=8199,
    )
    rb_receipt = execute_macos_rollback(
        compat_target,
        runtime=MacOSDeployRuntime(
            run_cmd=_fake_cmd,
            http_get_json=lambda url: (
                (200, {"status": "ready"})
                if url.endswith("/readyz")
                else (200, {"git_sha": "compat8888", "scheduler": {"alive": True}})
            ),
            retry_delay_seconds=0.0,
        ),
    )
    assert rb_receipt.mode == "rollback"
    assert rb_receipt.status_git_sha == "compat8888"


def test_core_backup_and_restore_conserves_manual_ledger_reference_and_trial_dedup(
    tmp_path: Path,
) -> None:
    """Standalone core backup restore recovers 100% of RPO=0 state."""
    src_root = tmp_path / "orig_state"
    _seed_state_with_all_watermarks(src_root)

    ws_path = src_root / "workstation" / "workstation.sqlite"
    ws_pool = SQLitePool(str(ws_path), synchronous="FULL")
    try:
        journal = SqliteAccountEventJournal(SQLiteClient(ws_pool), ensure_schema=False)
        acct = AccountDefinition(
            account_id="manual-dr-1",
            kind=AccountKind.MANUAL,
            name="DR Manual Ledger",
            opened_at=datetime(2026, 10, 8, 9, 0, tzinfo=UTC),
            currency="CNY",
        )
        journal.create_account(acct)
        journal.append(
            create_account_event(
                account=acct,
                draft=AccountEventDraft(
                    event_id="ev-dr-deposit",
                    event_type=AccountEventType.DEPOSIT,
                    trade_date="2026-10-08",
                    settlement_date="2026-10-08",
                    recorded_at=datetime(2026, 10, 8, 9, 1, tzinfo=UTC),
                    idempotency_key="dr-dep-1",
                    actor="tester",
                    source=AccountEventSource.MANUAL_ENTRY,
                    gross_amount=Decimal("500000.00"),
                    note="initial cash",
                ),
            )
        )
        trial_store = SQLiteStrategyTrialCounterStore(ws_pool)
        trial_store.record_strategy_trials_idempotent(
            "dr_wf_family",
            (TrialDedupEntry("walk_forward_design:sha256:dr1", "fp-dr1", 1.42),),
            trial_scope="walk_forward_design",
        )
    finally:
        ws_pool.close_all()

    bk_svc = WorkstationBackupService(
        ditto_backup_layout(src_root),
        disk_usage_fn=lambda _: _FakeDiskUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = bk_svc.backup(profile="core", force=True)
    assert receipt.archive_path is not None

    # Copy backup archive + sidecar out of src_root, then remove src_root entirely
    ext_dir = tmp_path / "external_backup"
    ext_dir.mkdir(parents=True, exist_ok=True)
    ext_archive = ext_dir / receipt.archive_path.name
    shutil.copy2(receipt.archive_path, ext_archive)
    sidecar = Path(f"{receipt.archive_path}.sha256")
    if sidecar.is_file():
        shutil.copy2(sidecar, Path(f"{ext_archive}.sha256"))

    shutil.rmtree(src_root)
    assert not src_root.exists()

    dr_root = tmp_path / "restored_state"
    dr_root.mkdir(parents=True, exist_ok=True)
    res = WorkstationBackupService(ditto_backup_layout(dr_root)).restore(ext_archive)
    assert res.restored_dbs == ("workstation", "reference")

    with closing(
        sqlite3.connect(dr_root / "workstation" / "workstation.sqlite")
    ) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM ledger_event WHERE event_id = 'ev-dr-deposit'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM strategy_trial_dedup "
                "WHERE strategy_family = 'dr_wf_family'"
            ).fetchone()[0]
            == 1
        )
    restored_ref = ReferenceStore(dr_root, read_only=True)
    assert restored_ref.get_instrument(600519) is not None
    assert restored_ref.is_trading_day(date(2026, 10, 8)) is True


def test_macos_deploy_edge_guards_active_backup_plist_safety_and_missing_db(
    tmp_path: Path,
) -> None:
    """Verify rollback uses active pre-upgrade backup, safe plist lint, & empty root."""
    # 1. Empty state_root with default doctor_runner returns ok=False without crashing
    rel = _seed_release_dir(tmp_path / "rel_empty", version="0.1.0")
    empty_state = tmp_path / "empty_state"
    empty_state.mkdir()
    empty_rep = run_macos_deploy_precheck(release_dir=rel, state_root=empty_state)
    assert empty_rep.ok is False
    assert empty_rep.doctor_ok is False

    # 2. render_launchd_plist preserves live plist when plutil fails and escapes XML
    plist_path = tmp_path / "LaunchAgents" / "org.ditto.workstation.plist"
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_path.write_text("<valid-v1/>", encoding="utf-8")
    template = rel / "deploy" / "macos" / "org.ditto.workstation.plist.template"
    vals = {
        "__DITTO_BIN__": "/opt/a&b/ditto",
        "__DITTO_WEB_DIST_DIR__": "/opt/dist",
        "__DITTO_CONFIG_ROOT__": "/opt/cfg",
        "__DITTO_STATE_ROOT__": "/opt/state",
        "__DITTO_CACHE_ROOT__": "/opt/cache",
        "__DITTO_LOG_DIR__": "/opt/logs",
        "__DITTO_PRODUCT_VERSION__": "0.1.0",
        "__DITTO_GIT_SHA__": "sha1",
        "__DITTO_API_CONTRACT_SHA256__": "c1",
        "__DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH__": "l1",
    }
    with pytest.raises(MacOSDeployError) as exc_lint:
        render_launchd_plist(
            template_path=template,
            output_plist=plist_path,
            values=vals,
            run_cmd=lambda _argv: (1, "", "xml syntax error"),
        )
    assert exc_lint.value.details["code"] == "MACOS_PLIST_INVALID"
    assert plist_path.read_text(encoding="utf-8") == "<valid-v1/>"
    render_launchd_plist(
        template_path=template,
        output_plist=plist_path,
        values=vals,
        run_cmd=lambda _argv: (0, "OK", ""),
    )
    assert "/opt/a&amp;b/ditto" in plist_path.read_text(encoding="utf-8")

    # 3. Rollback blocks missing DB key in manifest AND cites active pre-upgrade backup
    sr = tmp_path / "state_rb"
    _seed_state_with_all_watermarks(sr)
    (sr / "runtime").mkdir(parents=True, exist_ok=True)
    (sr / "runtime" / ACTIVE_RELEASE_STATE_FILENAME).write_text(
        json.dumps(
            {
                "active_release_dir": str(tmp_path / "rel_v9"),
                "pre_cutover_backup_path": "/backups/day30-pre-v9.tar.gz",
            }
        ),
        encoding="utf-8",
    )
    old_rel = _seed_release_dir(tmp_path / "rel_old", version="0.1.0")
    (old_rel / RELEASE_MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "product_version": "0.1.0",
                "git_sha": "old001",
                "api_contract_sha256": "abc",
                "environment_lock_hash": "lock",
                # Intentionally omit "workstation" to verify fail-closed guard!
                "max_supported_sqlite_versions": {"reference": 3, "lake_catalog": 2},
                "pre_cutover_backup_path": "/backups/day1-stale.tar.gz",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(MacOSDeployError) as exc_rb:
        execute_macos_rollback(
            MacOSDeployTarget(
                release_dir=old_rel,
                state_root=sr,
                config_root=tmp_path / "cfg",
                cache_root=tmp_path / "cache",
                plist_path=plist_path,
                port=8199,
            ),
            runtime=MacOSDeployRuntime(
                run_cmd=lambda _argv: (0, "ok", ""),
                http_get_json=lambda _url: (200, {"status": "ready"}),
                retry_delay_seconds=0.0,
            ),
        )
    assert exc_rb.value.details["code"] == "MACOS_ROLLBACK_SCHEMA_INCOMPATIBLE"
    assert "/backups/day30-pre-v9.tar.gz" in str(exc_rb.value)
    assert "/backups/day1-stale.tar.gz" not in str(exc_rb.value)


def test_frontend_dataset_cache_invalidation_map_matches_all_39_lake_datasets() -> None:
    """Web DATASET_QUERY_PREFIX_MAP must match LAKE_DATASET_SPECS 1-to-1 (39 keys)."""
    import re

    repo_root = Path(__file__).resolve().parents[5]
    ts_path = (
        repo_root / "apps/web/src/features/system/model/dataset-cache-invalidation.ts"
    )
    text = ts_path.read_text(encoding="utf-8")
    block = text.split("export const DATASET_QUERY_PREFIX_MAP")[1].split(
        "export const ALL_LIVE_DOMAIN_QUERY_PREFIXES"
    )[0]
    web_keys = set(re.findall(r"^\t([a-z][a-z0-9_]+):", block, flags=re.MULTILINE))
    backend_keys = set(LAKE_DATASET_SPECS.keys())
    assert web_keys == backend_keys, (
        f"missing={sorted(backend_keys - web_keys)}, "
        f"extra={sorted(web_keys - backend_keys)}"
    )


def test_deploy_macos_cli_modes_and_error_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover deploy-macos CLI precheck/cutover/rollback branches and exit codes."""
    from ditto_application.processes.maintenance.macos_deploy import (
        MacOSCutoverReceipt,
        MacOSDeployPrecheckReport,
    )
    from ditto_apps.cli.commands import ops_deploy

    rel = _seed_release_dir(tmp_path / "rel_cli", version="0.1.0")
    sr = tmp_path / "state_cli"
    _seed_state_with_all_watermarks(sr)

    # 1. Unsupported mode -> exit 2
    bad_mode = _RUNNER.invoke(ops_app, ["deploy-macos", "--mode", "bogus"])
    assert bad_mode.exit_code == 2
    assert "unsupported mode" in json.loads(bad_mode.stdout)["reason"]

    # 2. Cutover without --git-sha (and no env) -> exit 2
    monkeypatch.delenv("DITTO_GIT_SHA", raising=False)
    no_sha = _RUNNER.invoke(
        ops_app,
        [
            "deploy-macos",
            "--mode",
            "cutover",
            "--release-dir",
            str(rel),
            "--state-root",
            str(sr),
            "--yes",
        ],
    )
    assert no_sha.exit_code == 2
    assert json.loads(no_sha.stdout)["reason"] == "MACOS_GIT_SHA_REQUIRED"

    # 3. Precheck ok -> exit 0, precheck fail -> exit 1
    monkeypatch.setattr(
        ops_deploy,
        "run_macos_deploy_precheck",
        lambda **_kw: MacOSDeployPrecheckReport(
            ok=True,
            product_version="0.1.0",
            git_sha="sha1",
            api_contract_sha256="c1",
            registered_dataset_count=39,
            populated_dataset_count=39,
            missing_core_datasets=(),
            doctor_ok=True,
            doctor_failed_checks=(),
            sqlite_versions={"workstation": 8},
            max_supported_sqlite_versions={"workstation": 8},
            errors=(),
        ),
    )
    ok_pre = _RUNNER.invoke(
        ops_app,
        ["deploy-macos", "--mode", "precheck", "--release-dir", str(rel)],
    )
    assert ok_pre.exit_code == 0
    assert json.loads(ok_pre.stdout)["ok"] is True

    monkeypatch.setattr(
        ops_deploy,
        "run_macos_deploy_precheck",
        lambda **_kw: MacOSDeployPrecheckReport(
            ok=False,
            product_version="0.1.0",
            git_sha=None,
            api_contract_sha256="c1",
            registered_dataset_count=39,
            populated_dataset_count=0,
            missing_core_datasets=("eq_bar_daily",),
            doctor_ok=False,
            doctor_failed_checks=("integrity",),
            sqlite_versions={},
            max_supported_sqlite_versions={"workstation": 8},
            errors=("missing core",),
        ),
    )
    fail_pre = _RUNNER.invoke(
        ops_app,
        ["deploy-macos", "--mode", "precheck", "--release-dir", str(rel)],
    )
    assert fail_pre.exit_code == 1

    # 4. Cutover & Rollback happy paths via CLI
    dummy_receipt = MacOSCutoverReceipt(
        mode="cutover",
        release_dir=str(rel),
        plist_path=str(tmp_path / "p.plist"),
        port=8100,
        product_version="0.1.0",
        git_sha="abc123",
        api_contract_sha256="c1",
        pre_cutover_backup_path="/b.tar.gz",
        readyz_ok=True,
        status_git_sha="abc123",
        scheduler_alive=True,
        sqlite_versions={"workstation": 8},
        completed_at="2026-12-24T00:00:00Z",
    )
    monkeypatch.setattr(
        ops_deploy, "execute_macos_cutover", lambda *_a, **_kw: dummy_receipt
    )
    ok_cut = _RUNNER.invoke(
        ops_app,
        [
            "deploy-macos",
            "--mode",
            "cutover",
            "--release-dir",
            str(rel),
            "--git-sha",
            "abc123",
            "--yes",
        ],
    )
    assert ok_cut.exit_code == 0
    assert json.loads(ok_cut.stdout)["mode"] == "cutover"

    monkeypatch.setattr(
        ops_deploy, "execute_macos_rollback", lambda *_a, **_kw: dummy_receipt
    )
    ok_rb = _RUNNER.invoke(
        ops_app,
        ["deploy-macos", "--mode", "rollback", "--release-dir", str(rel), "--yes"],
    )
    assert ok_rb.exit_code == 0


def test_macos_deploy_internal_helpers_and_failure_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover _default_run_cmd, _default_http_get_json, manifest & verify errors."""
    import io
    import sys
    import urllib.error
    import urllib.request
    from email.message import Message

    from ditto_application.processes.maintenance import macos_deploy as md

    # 1. _default_run_cmd runs a real subprocess without shell
    rc, out, _err = md._default_run_cmd((sys.executable, "-c", "print('ok')"))
    assert rc == 0
    assert out.strip() == "ok"

    # 2. _default_http_get_json: 200 JSON, HTTPError (JSON + non-JSON), OSError
    class _FakeResp:
        status = 200

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self) -> bytes:
            return b'{"status":"ready"}'

    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_kw: _FakeResp())
    assert md._default_http_get_json("http://127.0.0.1:8100/readyz") == (
        200,
        {"status": "ready"},
    )

    def _raise_http_json(*_a: object, **_kw: object) -> object:
        raise urllib.error.HTTPError(
            "http://127.0.0.1:8100/readyz",
            503,
            "unavailable",
            Message(),
            io.BytesIO(b'{"detail":"down"}'),
        )

    monkeypatch.setattr(urllib.request, "urlopen", _raise_http_json)
    assert md._default_http_get_json("http://127.0.0.1:8100/readyz") == (
        503,
        {"detail": "down"},
    )

    def _raise_http_bad(*_a: object, **_kw: object) -> object:
        raise urllib.error.HTTPError(
            "http://127.0.0.1:8100/readyz",
            502,
            "bad",
            Message(),
            io.BytesIO(b"not-json"),
        )

    monkeypatch.setattr(urllib.request, "urlopen", _raise_http_bad)
    assert md._default_http_get_json("http://127.0.0.1:8100/readyz") == (502, {})

    def _raise_os(*_a: object, **_kw: object) -> object:
        raise OSError("refused")

    monkeypatch.setattr(urllib.request, "urlopen", _raise_os)
    code, body = md._default_http_get_json("http://127.0.0.1:8100/readyz")
    assert code == 0
    assert "refused" in str(body["error"])

    # 3. Manifest & contract validation error paths
    empty_rel = tmp_path / "empty_rel"
    empty_rel.mkdir()
    with pytest.raises(MacOSDeployError):
        md.verify_three_manifests_and_contract(empty_rel)
    with pytest.raises(MacOSDeployError):
        read_release_manifest(empty_rel)

    (empty_rel / RELEASE_MANIFEST_FILENAME).write_text("[]", encoding="utf-8")
    with pytest.raises(MacOSDeployError):
        read_release_manifest(empty_rel)
    (empty_rel / RELEASE_MANIFEST_FILENAME).write_text(
        json.dumps({"max_supported_sqlite_versions": {}}), encoding="utf-8"
    )
    with pytest.raises(MacOSDeployError):
        read_release_manifest(empty_rel)


def test_macos_deploy_launchd_verify_and_version_ceiling_errors(
    tmp_path: Path,
) -> None:
    """Cover placeholder, launchctl fallback/error, live verify & version ceilings."""
    from ditto_application.processes.maintenance import macos_deploy as md

    bad_tpl = tmp_path / "bad.plist"
    bad_tpl.write_text("<plist>__DITTO_MISSING__</plist>", encoding="utf-8")
    with pytest.raises(MacOSDeployError) as exc_ph:
        render_launchd_plist(
            template_path=bad_tpl,
            output_plist=tmp_path / "out.plist",
            values={},
            run_cmd=lambda _a: (0, "", ""),
        )
    assert exc_ph.value.details["code"] == "MACOS_PLIST_INCOMPLETE"

    calls: list[tuple[str, ...]] = []

    def _fallback_launchctl(argv: Sequence[str]) -> tuple[int, str, str]:
        calls.append(tuple(argv))
        return (1, "", "already loaded") if argv[1] == "bootstrap" else (0, "", "")

    md._kickstart_launchd(
        plist_path=tmp_path / "out.plist",
        run_cmd=_fallback_launchctl,
        retry_delay_seconds=0.0,
    )
    assert any(c[1] == "kickstart" for c in calls)

    with pytest.raises(MacOSDeployError) as exc_ld:
        md._kickstart_launchd(
            plist_path=tmp_path / "out.plist",
            run_cmd=lambda _a: (1, "", "denied"),
            retry_delay_seconds=0.0,
        )
    assert exc_ld.value.details["code"] == "MACOS_LAUNCHD_FAILED"

    with pytest.raises(MacOSDeployError) as exc_live:
        md._verify_live_endpoints(
            port=8199,
            expected_git_sha="expected",
            http_get_json=lambda _u: (503, {}),
            max_attempts=2,
            retry_delay_seconds=0.0,
        )
    assert exc_live.value.details["code"] == "MACOS_LIVE_VERIFY_FAILED"

    sr = tmp_path / "state_ver"
    _seed_state_with_all_watermarks(sr)
    good_rel = _seed_release_dir(tmp_path / "rel_ver", version="0.1.0")
    rep_low = run_macos_deploy_precheck(
        release_dir=good_rel,
        state_root=sr,
        supported_sqlite_versions={"workstation": 7, "reference": 3},
        doctor_runner=lambda _s: (True, ()),
    )
    assert rep_low.ok is False
    assert any("exceeds" in e for e in rep_low.errors)
    assert any("absent" in e for e in rep_low.errors)


def test_macos_deploy_preserves_custom_env_and_waits_for_bootout_unload(
    tmp_path: Path,
) -> None:
    """Plist rendering preserves custom env vars; kickstart waits for bootout unload."""
    import plistlib

    from ditto_application.processes.maintenance import macos_deploy as md

    # 1. Existing plist has custom operator env vars + stale release SHA
    plist_path = tmp_path / "LaunchAgents" / "org.ditto.workstation.plist"
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    existing_doc = {
        "Label": "org.ditto.workstation",
        "EnvironmentVariables": {
            "DITTO_GIT_SHA": "old_sha",
            "TUSHARE_HTTP_BASE_URL": "https://proxy.example.invalid/",
            "DITTO_PUBLISH_A_SHARE_HISTORY": "true",
        },
    }
    plist_path.write_bytes(plistlib.dumps(existing_doc))

    template = tmp_path / "template.plist"
    template.write_bytes(
        plistlib.dumps(
            {
                "Label": "org.ditto.workstation",
                "ProgramArguments": ["__DITTO_BIN__", "serve", "--port", "8100"],
                "EnvironmentVariables": {
                    "DITTO_GIT_SHA": "__DITTO_GIT_SHA__",
                    "DITTO_STATE_ROOT": "__DITTO_STATE_ROOT__",
                },
            }
        )
    )
    render_launchd_plist(
        template_path=template,
        output_plist=plist_path,
        values={
            "__DITTO_BIN__": "/opt/ditto/bin/ditto",
            "__DITTO_GIT_SHA__": "new_sha_2026",
            "__DITTO_STATE_ROOT__": "/opt/ditto/data",
        },
        run_cmd=lambda _a: (0, "OK", ""),
    )
    merged = plistlib.loads(plist_path.read_bytes())
    env = merged["EnvironmentVariables"]
    # Template-managed keys take the new release values
    assert env["DITTO_GIT_SHA"] == "new_sha_2026"
    assert env["DITTO_STATE_ROOT"] == "/opt/ditto/data"
    # Custom operator env vars are carried forward intact
    assert env["TUSHARE_HTTP_BASE_URL"] == "https://proxy.example.invalid/"
    assert env["DITTO_PUBLISH_A_SHARE_HISTORY"] == "true"

    # 2. _kickstart_launchd polls `launchctl print` until unloaded before `bootstrap`
    seq: list[str] = []
    print_calls = 0

    def _racy_launchctl(argv: Sequence[str]) -> tuple[int, str, str]:
        nonlocal print_calls
        sub = argv[1]
        seq.append(sub)
        if sub == "print":
            print_calls += 1
            # Still loaded on first 2 checks, unloaded on 3rd check
            return (0, "state = running", "") if print_calls < 3 else (113, "", "")
        return 0, "", ""

    md._kickstart_launchd(
        plist_path=plist_path,
        run_cmd=_racy_launchctl,
        retry_delay_seconds=0.0,
        max_unload_attempts=5,
    )
    assert seq == ["bootout", "print", "print", "print", "bootstrap"]


def test_macos_deploy_precheck_and_cutover_reject_historical_sqlite_versions(
    tmp_path: Path,
) -> None:
    """B3: Precheck & cutover block historical workstation v7, ref v2, and cat v1."""
    rel = _seed_release_dir(tmp_path / "rel_v8", version="0.1.0")
    plist_path = tmp_path / "LaunchAgents" / "org.ditto.workstation.plist"

    # 1. workstation v7 with valid reference v3 & catalog v2 watermarks -> MUST block!
    ws_v7_state = tmp_path / "ws_v7_state"
    _seed_state_with_all_watermarks(ws_v7_state)
    with closing(
        sqlite3.connect(ws_v7_state / "workstation" / "workstation.sqlite")
    ) as c:
        c.execute("PRAGMA user_version = 7")
        c.commit()

    pre_v7 = run_macos_deploy_precheck(
        release_dir=rel,
        state_root=ws_v7_state,
        doctor_runner=lambda _sr: (True, ()),
        strict=False,
    )
    assert pre_v7.ok is False
    assert any(
        "below target release minimum supported baseline v8" in e for e in pre_v7.errors
    )

    ran_cmds: list[tuple[str, ...]] = []
    with pytest.raises(MacOSDeployError) as cut_exc:
        execute_macos_cutover(
            MacOSDeployTarget(
                release_dir=rel,
                state_root=ws_v7_state,
                config_root=tmp_path / "cfg",
                cache_root=tmp_path / "cache",
                plist_path=plist_path,
                port=8199,
            ),
            git_sha="abc1234567890",
            runtime=MacOSDeployRuntime(
                run_cmd=lambda argv: ran_cmds.append(tuple(argv)) or (0, "", ""),
                http_get_json=lambda _url: (200, {"status": "ready"}),
                doctor_runner=lambda _sr: (True, ()),
                retry_delay_seconds=0.0,
            ),
        )
    assert cut_exc.value.details["code"] == "MACOS_SQLITE_VERSION_INCOMPATIBLE"
    assert ran_cmds == []
    assert not plist_path.exists()

    # 2. lake_catalog v1 (missing dataset_watermark) -> structured ok=False, zero crash!
    cat_v1_state = tmp_path / "cat_v1_state"
    cat_db = cat_v1_state / "catalog" / "lake_catalog.sqlite"
    cat_db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(cat_db)) as c:
        c.execute("CREATE TABLE dataset_watermarks (dataset_key TEXT PRIMARY KEY)")
        c.execute("PRAGMA user_version = 1")
        c.commit()

    pre_cat_v1 = run_macos_deploy_precheck(
        release_dir=rel,
        state_root=cat_v1_state,
        strict=False,
    )
    assert pre_cat_v1.ok is False
    assert any(
        "below target release minimum supported baseline v2" in e
        for e in pre_cat_v1.errors
    )

    # 3. reference v2 -> structured ok=False, zero crash!
    ref_v2_state = tmp_path / "ref_v2_state"
    ref_db = ref_v2_state / "reference" / "reference.sqlite"
    ref_db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(ref_db)) as c:
        c.execute("CREATE TABLE instrument_master (instrument_id INTEGER PRIMARY KEY)")
        c.execute("PRAGMA user_version = 2")
        c.commit()

    pre_ref_v2 = run_macos_deploy_precheck(
        release_dir=rel,
        state_root=ref_v2_state,
        strict=False,
    )
    assert pre_ref_v2.ok is False
    assert any(
        "below target release minimum supported baseline v3" in e
        for e in pre_ref_v2.errors
    )

    # 4. Default real DataLakeDoctor runner path executes cleanly on valid v8/v3/v2.
    valid_state = tmp_path / "valid_doctor_state"
    _seed_state_with_all_watermarks(valid_state)
    pre_real_doctor = run_macos_deploy_precheck(
        release_dir=rel,
        state_root=valid_state,
        strict=False,
    )
    assert pre_real_doctor.sqlite_versions == {
        "workstation": 8,
        "reference": 3,
        "lake_catalog": 2,
    }
    assert not any(
        c.startswith("doctor_init:") for c in pre_real_doctor.doctor_failed_checks
    )

    # 5. Non-empty unversioned v0 workstation.sqlite fails precheck & cutover.
    ws_v0_state = tmp_path / "ws_v0_state"
    _seed_state_with_all_watermarks(ws_v0_state)
    with closing(
        sqlite3.connect(ws_v0_state / "workstation" / "workstation.sqlite")
    ) as c:
        c.execute("PRAGMA user_version = 0")
        c.commit()
    pre_v0 = run_macos_deploy_precheck(
        release_dir=rel,
        state_root=ws_v0_state,
        doctor_runner=lambda _sr: (True, ()),
        strict=False,
    )
    assert pre_v0.ok is False
    assert any(
        "below target release minimum supported baseline v8" in e for e in pre_v0.errors
    )

    # 6. Rollback hard-blocks when disk DB is below min_supported_sqlite_versions.
    z2_rel = _seed_release_dir(tmp_path / "rel_z2_rollback", version="0.1.0")
    (z2_rel / RELEASE_MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "product_version": "0.1.0",
                "git_sha": "z2rollbacksha",
                "api_contract_sha256": "deadbeef",
                "environment_lock_hash": "lock",
                "max_supported_sqlite_versions": {
                    "workstation": 8,
                    "reference": 3,
                    "lake_catalog": 2,
                },
                "min_supported_sqlite_versions": {
                    "workstation": 8,
                    "reference": 3,
                    "lake_catalog": 2,
                },
                "created_at": "2026-12-24T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(MacOSDeployError) as rb_exc:
        execute_macos_rollback(
            MacOSDeployTarget(
                release_dir=z2_rel,
                state_root=ws_v7_state,
                config_root=tmp_path / "cfg",
                cache_root=tmp_path / "cache",
                plist_path=plist_path,
                port=8199,
            ),
            runtime=MacOSDeployRuntime(
                run_cmd=lambda argv: ran_cmds.append(tuple(argv)) or (0, "", ""),
                http_get_json=lambda _url: (200, {"status": "ready"}),
                retry_delay_seconds=0.0,
            ),
        )
    assert rb_exc.value.details["code"] == "MACOS_ROLLBACK_SCHEMA_INCOMPATIBLE"
    assert "minimum baseline v8" in str(rb_exc.value)
