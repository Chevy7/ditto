"""Unit contract for guarded R2 data-product operations."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import orjson
import pytest
from ditto_apps.cli.main import app
from ditto_apps.models.close_session import ClosePublicationReceipt
from typer.testing import CliRunner


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.mark.parametrize(("status", "exit_code"), [("waiting", 1), ("published", 0)])
def test_manual_close_respects_shared_evidence_gate(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, status: str, exit_code: int
) -> None:
    day = date(2026, 11, 19)
    published = status == "published"
    version = "a" * 64
    gate = MagicMock(
        return_value=ClosePublicationReceipt(
            status="published" if published else "waiting",
            trade_date=day,
            checked_at=datetime(2026, 11, 19, 14, tzinfo=UTC),
            data_version_id=version if published else None,
        )
    )
    monkeypatch.setattr("ditto_apps.cli.commands.data_products.run_close_session", gate)

    result = runner.invoke(
        app, ["data-products", "publish-closed-history", "--date", day.isoformat()]
    )

    assert result.exit_code == exit_code
    payload = orjson.loads(result.output)
    assert payload["status"] == ("completed" if published else "waiting")
    assert payload["data_version_id"] == (version if published else None)
    gate.assert_called_once_with(day, reconcile_publication=True)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("operation", "extra_args"),
    [
        ("bootstrap", ["--start-date", "2020-01-01", "--end-date", "2020-01-31"]),
        ("repair", []),
    ],
)
def test_dangerous_command_previews_without_execution(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    extra_args: list[str],
) -> None:
    """Every dangerous operation defaults to a side-effect-free preview."""
    execute = MagicMock()
    monkeypatch.setattr(
        "ditto_apps.cli.commands.data_products.execute_data_product_operation",
        execute,
    )
    result = runner.invoke(
        app,
        ["data-products", operation, "stock_daily", *extra_args],
    )
    assert result.exit_code == 0
    payload = orjson.loads(result.output)
    assert payload["mode"] == "preview"
    assert payload["confirmation_phrase"] == (
        f"data-product:{operation}:stock_daily:confirm"
    )
    execute.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "operation",
    [
        "bootstrap",
        "repair",
    ],
)
def test_dangerous_command_rejects_wrong_confirmation(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    """A truthy flag is insufficient; the exact preview phrase is required."""
    execute = MagicMock()
    monkeypatch.setattr(
        "ditto_apps.cli.commands.data_products.execute_data_product_operation",
        execute,
    )
    result = runner.invoke(
        app,
        [
            "data-products",
            operation,
            "stock_daily",
            "--confirm",
            "yes",
        ],
    )
    assert result.exit_code == 2
    assert "confirmation does not match preview" in result.output
    execute.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "operation",
    [
        "bootstrap",
        "repair",
    ],
)
def test_exact_confirmation_executes_selected_operation_once(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    """An exact confirmation crosses the guard and invokes one operation."""
    execute = MagicMock(return_value={"status": "completed"})
    monkeypatch.setattr(
        "ditto_apps.cli.commands.data_products.execute_data_product_operation",
        execute,
    )
    result = runner.invoke(
        app,
        [
            "data-products",
            operation,
            "stock_daily",
            "--confirm",
            f"data-product:{operation}:stock_daily:confirm",
        ],
    )
    assert result.exit_code == 0
    assert orjson.loads(result.output)["status"] == "completed"
    assert execute.call_count == 1


@pytest.mark.unit
def test_confirmed_bootstrap_without_end_date_fails_closed(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#539 回归：缺 --end-date 的已确认 bootstrap 走 AppCommandError 而非 TypeError."""
    from contextlib import nullcontext

    bundle = MagicMock()
    monkeypatch.setattr(
        "ditto_apps.cli.commands.data_products.create_ingestion_bundle",
        MagicMock(return_value=nullcontext(bundle)),
    )
    result = runner.invoke(
        app,
        [
            "data-products",
            "bootstrap",
            "stock_daily",
            "--start-date",
            "2020-01-01",
            "--confirm",
            "data-product:bootstrap:stock_daily:confirm",
        ],
    )
    assert result.exit_code == 2
    assert "--end-date is required to execute bootstrap" in result.output
    bundle.backfill_manager.backfill_range.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("operation", ["bootstrap", "repair"])
def test_ingestion_operation_exits_nonzero_when_any_chunk_failed(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    """Automation must not mistake a rendered partial result for success."""
    execute = MagicMock(
        return_value={
            "status": "completed",
            "success_count": 2,
            "skipped_count": 0,
            "failed_count": 1,
        }
    )
    monkeypatch.setattr(
        "ditto_apps.cli.commands.data_products.execute_data_product_operation",
        execute,
    )

    result = runner.invoke(
        app,
        [
            "data-products",
            operation,
            "stock_daily",
            "--confirm",
            f"data-product:{operation}:stock_daily:confirm",
        ],
    )

    assert result.exit_code == 1
    assert orjson.loads(result.output)["failed_count"] == 1


@pytest.mark.unit
def test_bootstrap_forwards_repeatable_instrument_ids(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    execute = MagicMock(return_value={"status": "completed"})
    monkeypatch.setattr(
        "ditto_apps.cli.commands.data_products.execute_data_product_operation",
        execute,
    )

    result = runner.invoke(
        app,
        [
            "data-products",
            "bootstrap",
            "index_daily",
            "--instrument-id",
            "3",
            "--instrument-id",
            "9",
            "--confirm",
            "data-product:bootstrap:index_daily:confirm",
        ],
    )

    assert result.exit_code == 0
    options = execute.call_args.args[2]
    assert options.instrument_ids == (3, 9)


def test_read_snapshot_outputs_audit_content_and_closes_container(runner, monkeypatch):
    from dataclasses import dataclass

    import polars as pl
    from ditto_application.queries.provider_snapshot import ProviderSnapshotQuery

    @dataclass
    class Snapshot:
        snapshot_id: str

    query = MagicMock(spec=ProviderSnapshotQuery)
    query.read_for_audit.return_value = SimpleNamespace(
        snapshot=Snapshot("pinned-id"),
        previous_snapshot_id="prior-id",
        observed_at=None,
        frame=pl.DataFrame({"close": [10.0]}),
    )
    container = MagicMock()
    container.get.return_value = query
    monkeypatch.setattr(
        "ditto_apps.cli.commands.data_products.make_app_container", lambda: container
    )
    result = runner.invoke(app, ["data-products", "read-snapshot", "pinned-id"])
    assert result.exit_code == 0, result.output
    assert orjson.loads(result.output) == {
        "use": "audit",
        "snapshot": {"snapshot_id": "pinned-id"},
        "previous_snapshot_id": "prior-id",
        "observed_at": None,
        "rows": [{"close": 10.0}],
    }
    query.read_for_audit.assert_called_once_with("pinned-id")
    container.get.assert_called_once_with(ProviderSnapshotQuery)
    container.close.assert_called_once()


def test_canonical_orphan_cli_previews_then_removes_only_unregistered_files(
    tmp_path, monkeypatch, runner
):
    from ditto_data.services.canonical_data import CanonicalDataService
    from packages.data.tests.integration.test_canonical_publication import (
        _dataset,
        _inputs,
    )

    canonical = CanonicalDataService(tmp_path / "canonical")
    identity = canonical.publish({"stock_daily": _dataset()}, _inputs())
    orphan = canonical.root / "objects" / ("f" * 64 + ".parquet")
    orphan.write_bytes(b"failed publication")
    container = MagicMock()
    container.get.return_value = canonical
    monkeypatch.setattr(
        "ditto_apps.registry.contexts.canonical_recovery.make_app_container",
        lambda: container,
    )
    preview = runner.invoke(app, ["data-products", "canonical-orphans"])
    assert preview.exit_code == 0, preview.output
    assert orjson.loads(preview.output)["paths"] == [
        str(orphan.relative_to(canonical.root))
    ]
    assert orphan.exists()
    applied = runner.invoke(app, ["data-products", "canonical-orphans", "--apply"])
    assert applied.exit_code == 0, applied.output
    assert not orphan.exists()
    assert canonical.bind().version_id == identity
