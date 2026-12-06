"""The close deployment must wait for actual Prefect child run states."""

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from ditto_apps.jobs import close_session
from ditto_apps.jobs.flows import history_publication
from ditto_apps.jobs.tasks import t0_meta
from ditto_apps.models.close_session import ClosePublicationReceipt
from ditto_data.models import Dataset
from prefect import flow
from prefect.client.orchestration import get_client
from prefect.runtime import flow_run
from prefect.settings import PREFECT_LOCAL_STORAGE_PATH, temporary_settings


@pytest.mark.usefixtures("prefect_test_session")
@pytest.mark.parametrize("gap", [False, True])
def test_publish_waits_for_ingestion_and_repair_waits_for_publish(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, gap: bool
) -> None:
    day = date(2026, 11, 19)
    checked_at = datetime(2026, 11, 19, 14, 30, tzinfo=UTC)
    version = "a" * 64
    applied = False
    child_ids: list[UUID] = []

    @flow(name="test-close-ingestion")
    def ingest(trade_date: str) -> None:
        assert trade_date == day.isoformat()
        assert flow_run.id
        child_ids.append(UUID(flow_run.id))
        if gap:
            raise RuntimeError("fixture upstream transient failure")

    def close(
        trade_date: date, *, repair_attempts: int | None = None
    ) -> ClosePublicationReceipt:
        nonlocal applied
        assert trade_date == day
        with get_client(sync_client=True) as client:
            upstream = client.read_flow_run(child_ids[-1])
        assert upstream.state is not None
        assert upstream.state.is_final()
        if repair_attempts is None:
            assert upstream.state.is_failed() == gap
            assert flow_run.id
            child_ids.append(UUID(flow_run.id))
        else:
            assert gap
            assert not applied
            assert upstream.state.is_completed()
            applied = True
        if gap and not applied:
            return ClosePublicationReceipt(
                trade_date=day, checked_at=checked_at, status="waiting"
            )
        return ClosePublicationReceipt(
            trade_date=day,
            checked_at=checked_at,
            status="published",
            data_version_id=version,
            factor_status="not_configured",
        )

    monkeypatch.setattr(
        close_session, "make_app_container", lambda: SimpleNamespace(close=lambda: None)
    )
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    monkeypatch.setattr(history_publication, "daily_ingestion_flow", ingest)
    monkeypatch.setattr(history_publication, "run_close_session", close)

    def publish_statements() -> str:
        assert applied is gap
        return "b" * 64

    def get(service: type) -> SimpleNamespace:
        assert service is history_publication.PrepareFinancialStatements
        return SimpleNamespace(run=publish_statements)

    monkeypatch.setattr(
        history_publication,
        "make_app_container",
        lambda *, read_only_metadata: SimpleNamespace(get=get, close=lambda: None),
    )
    result = history_publication.nightly_close_flow(trade_date=day.isoformat())

    publication = result["publication"]
    initial = result["initial_publication"]
    assert isinstance(publication, dict)
    assert isinstance(initial, dict)
    assert publication["data_version_id"] == version
    assert result["financial_statement_data_version_id"] == "b" * 64
    assert initial["status"] == ("waiting" if gap else "published")
    assert applied is gap


@pytest.mark.usefixtures("prefect_test_session")
def test_persisted_close_executes_each_ingest_task_for_the_same_day(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    attempted: list[str] = []

    def ingest(
        *, dataset: Dataset, trade_date: str, source: str, force: bool
    ) -> dict[str, object]:
        assert (trade_date, source, force) == ("2026-11-20", "tushare", False)
        attempted.append(dataset.value)
        return {"dataset": dataset.value, "status": "success"}

    monkeypatch.setattr(t0_meta, "run_ingest_dataset", ingest)

    @flow(persist_result=True)
    def close() -> list[str]:
        return [
            t0_meta.create_ingest_task(dataset)(trade_date="2026-11-20")["dataset"]
            for dataset in (Dataset.STOCK_DAILY, Dataset.DIVIDEND)
        ]

    with temporary_settings({PREFECT_LOCAL_STORAGE_PATH: str(tmp_path)}):
        assert close() == ["stock_daily", "dividend"]
    assert attempted == ["stock_daily", "dividend"]
