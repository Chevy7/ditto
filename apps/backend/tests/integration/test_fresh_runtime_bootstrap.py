"""Greenfield runtime bootstrap integration contract."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest
from apps.backend.tests.fixtures.fresh_runtime import (
    FreshRuntimeNotEmptyError,
    create_fresh_runtime,
)

pytestmark = [pytest.mark.integration, pytest.mark.serial]


def _marker(path: Path) -> tuple[int, int]:
    with sqlite3.connect(path) as connection:
        return (
            int(connection.execute("PRAGMA application_id").fetchone()[0]),
            int(connection.execute("PRAGMA user_version").fetchone()[0]),
        )


def test_fresh_runtime_creates_all_isolated_current_schemas(tmp_path: Path) -> None:
    data_root = tmp_path / "fresh-runtime"

    manifest = create_fresh_runtime(data_root)

    assert manifest.data_root == data_root.resolve()
    assert manifest.schema_version == 1
    assert {item.relative_path for item in manifest.schemas} == {
        "workstation/workstation.sqlite",
        "reference/reference.sqlite",
        "catalog/lake_catalog.sqlite",
    }
    assert all(item.user_version >= 1 for item in manifest.schemas)
    with sqlite3.connect(
        data_root / "workstation" / "workstation.sqlite"
    ) as connection:
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table'"
            )
        }
    assert {
        "ledger_event",
        "execution_audit",
        "paper_session",
    } <= tables
    assert "trade_intents" not in tables
    assert (data_root / "market" / "stock" / "bars" / "daily").is_dir()
    assert not (data_root / "factors" / "factors_narrow").exists()


def test_fresh_runtime_refuses_any_preexisting_payload(tmp_path: Path) -> None:
    data_root = tmp_path / "not-empty"
    data_root.mkdir()
    sentinel = data_root / "user-file.txt"
    sentinel.write_text("preserve me", encoding="utf-8")

    with pytest.raises(FreshRuntimeNotEmptyError):
        create_fresh_runtime(data_root)

    assert sentinel.read_text(encoding="utf-8") == "preserve me"


def test_fresh_runtime_can_enter_and_exit_the_real_app_lifespan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = tmp_path / "fresh-runtime"
    create_fresh_runtime(data_root)
    monkeypatch.setenv("DITTO_STATE_ROOT", str(data_root))
    monkeypatch.setenv("TUSHARE_TOKEN", "fresh-bootstrap-test-token")

    from ditto_application.config.backup_spec import ditto_backup_layout
    from ditto_apps.main import lifespan
    from ditto_apps.registry.container import make_async_app_container
    from ditto_platform.foundation import reset_for_testing
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupPolicy,
        WorkstationBackupService,
        WorkstationRestoreLockError,
    )
    from fastapi import FastAPI

    backup_svc = WorkstationBackupService(
        ditto_backup_layout(data_root),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    ref_backup = backup_svc.backup(profile="core", dbs=("reference",))
    archive_path = ref_backup.archive_path
    assert archive_path is not None

    async def probe() -> None:
        # Model a fresh server process instead of reusing the session fixture's
        # process-global test provider with a different temporary log root.
        reset_for_testing()
        runtime_app = FastAPI()
        runtime_app.state.dishka_container = make_async_app_container()
        async with lifespan(runtime_app):
            assert runtime_app.state.settings is not None
            # Even when ditto-api is idle with zero open ditto.sqlite handles,
            # the lifespan server runtime lock MUST block workstation restore.
            with pytest.raises(
                WorkstationRestoreLockError, match="server runtime lock"
            ):
                backup_svc.restore(archive_path)

    asyncio.run(probe())
    # Once lifespan finishes cleanly, restore succeeds.
    assert backup_svc.restore(archive_path).status == "completed"


def test_fresh_runtime_handles_hash_and_question_paths(tmp_path: Path) -> None:
    tricky_root = tmp_path / "fresh#1?v=2"
    manifest = create_fresh_runtime(tricky_root)
    assert {item.relative_path for item in manifest.schemas} == {
        "workstation/workstation.sqlite",
        "reference/reference.sqlite",
        "catalog/lake_catalog.sqlite",
    }
    assert not (tmp_path / "fresh").exists()
