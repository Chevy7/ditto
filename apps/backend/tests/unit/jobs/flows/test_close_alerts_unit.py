"""Test the close alert flows without a real recipient or schedule registration."""

from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from ditto_apps.jobs.flows import close_alerts
from prefect.client.schemas.objects import StateType, WorkerStatus


def test_host_recovery_reuses_queued_run_and_backfills_a_missed_run(
    monkeypatch,
) -> None:
    now = datetime.fromisoformat("2026-11-30T22:01:00+08:00")
    day = now.date()
    scheduled = now - timedelta(minutes=6)
    version = "a" * 40
    monkeypatch.setenv("DITTO_GIT_SHA", version)
    client = Mock()
    deployment = client.read_deployment_by_name.return_value
    deployment.id = uuid4()
    deployment.version = version
    deployment.paused = False
    original = Mock(
        id=uuid4(),
        auto_scheduled=True,
        expected_start_time=scheduled,
        parameters={},
        deployment_version=version,
        state_type=StateType.SCHEDULED,
    )
    client.read_flow_runs.return_value = [original]
    observed = close_alerts.recover_nightly_run(client, day, now)
    assert observed.status == "scheduled"
    assert observed.flow_run_id == str(original.id)
    assert observed.missed_at == scheduled
    client.create_flow_run_from_deployment.assert_not_called()

    client.read_flow_runs.return_value = []
    replay = client.create_flow_run_from_deployment.return_value
    replay.id = uuid4()
    replay.deployment_version = version
    replay.state_type = StateType.SCHEDULED
    queued = close_alerts.recover_nightly_run(client, day, now)
    assert queued.status == "requeued"
    assert queued.missed_at == scheduled
    assert queued.flow_run_id == str(replay.id)
    assert client.create_flow_run_from_deployment.call_args.kwargs["parameters"] == {
        "trade_date": day.isoformat()
    }
    assert (
        client.create_flow_run_from_deployment.call_args.kwargs["idempotency_key"]
        == f"ditto-close-recovery:{day}"
    )
    replay.state_type = StateType.CRASHED
    exhausted = close_alerts.recover_nightly_run(client, day, now)
    assert exhausted.status == "blocked"
    assert exhausted.issues == ("NIGHTLY_RECOVERY_EXHAUSTED",)
    replay.state_type = StateType.RUNNING
    replay.infrastructure_pid = "1234"
    monkeypatch.setattr(close_alerts.os, "kill", Mock(side_effect=ProcessLookupError()))
    assert close_alerts.recover_nightly_run(client, day, now).issues == (
        "NIGHTLY_RECOVERY_EXHAUSTED",
    )
    replay.deployment_version = "b" * 40
    assert close_alerts.recover_nightly_run(client, day, now).issues == (
        "NIGHTLY_RUN_VERSION_MISMATCH",
    )


@pytest.mark.parametrize(
    ("state", "execution_version", "status", "issues"),
    [
        (StateType.COMPLETED, "a" * 40, "completed", ()),
        (StateType.COMPLETED, "c" * 40, "blocked", ("NIGHTLY_RUN_VERSION_MISMATCH",)),
        (StateType.COMPLETED, None, "blocked", ("NIGHTLY_RUN_VERSION_MISMATCH",)),
        (StateType.PENDING, "a" * 40, "blocked", ("NIGHTLY_RUN_VERSION_MISMATCH",)),
    ],
)
def test_recheck_after_deployment_preserves_only_verified_completed_runs(
    monkeypatch, state, execution_version, status, issues
) -> None:
    day = date(2026, 12, 4)
    scheduled = close_alerts.nightly_scheduled_at(day)
    deployed = "b" * 40
    monkeypatch.setenv("DITTO_GIT_SHA", deployed)
    client = Mock()
    client.read_deployment_by_name.return_value = Mock(
        id=uuid4(), version=deployed, paused=False
    )
    original = Mock(
        id=uuid4(),
        auto_scheduled=True,
        expected_start_time=scheduled,
        parameters={},
        deployment_version="a" * 40,
        flow_version=execution_version,
        state_type=state,
        infrastructure_pid=None,
    )
    client.read_flow_runs.return_value = [original]

    observed = close_alerts.recover_nightly_run(
        client, day, scheduled + timedelta(hours=4)
    )

    assert observed.status == status
    assert observed.issues == issues
    assert observed.deployment_version == deployed
    assert observed.queued_version == original.deployment_version
    assert observed.execution_version == execution_version
    assert observed.flow_run_id == observed.original_flow_run_id == str(original.id)
    client.create_flow_run_from_deployment.assert_not_called()


def test_host_records_a_stale_pending_claim_without_starting_another_run(
    monkeypatch,
) -> None:
    day = date(2026, 11, 30)
    scheduled = close_alerts.nightly_scheduled_at(day)
    version = "a" * 40
    monkeypatch.setenv("DITTO_GIT_SHA", version)
    client = Mock()
    client.read_deployment_by_name.return_value = Mock(
        id=uuid4(), version=version, paused=False
    )
    claimed = scheduled + timedelta(seconds=5)
    original = Mock(
        id=uuid4(),
        auto_scheduled=True,
        expected_start_time=scheduled,
        deployment_version=version,
        state_type=StateType.PENDING,
        state=Mock(timestamp=claimed),
        infrastructure_pid=None,
    )
    client.read_flow_runs.return_value = [original]
    early = close_alerts.recover_nightly_run(
        client, day, scheduled + timedelta(seconds=30)
    )
    assert early.status == "pending"
    unresolved = close_alerts.recover_nightly_run(
        client, day, scheduled + timedelta(minutes=6)
    )
    assert unresolved.status == "blocked"
    assert unresolved.flow_run_id == str(original.id)
    assert unresolved.missed_at == claimed
    assert unresolved.issues == ("NIGHTLY_RUN_CLAIM_UNCONFIRMED",)
    client.create_flow_run_from_deployment.assert_not_called()


def test_host_distinguishes_an_exit_from_a_missing_schedule(monkeypatch) -> None:
    day = date(2026, 11, 30)
    scheduled = close_alerts.nightly_scheduled_at(day)
    version = "a" * 40
    monkeypatch.setenv("DITTO_GIT_SHA", version)
    monkeypatch.setattr(close_alerts.os, "kill", Mock(side_effect=ProcessLookupError()))
    client = Mock()
    client.read_deployment_by_name.return_value = Mock(
        id=uuid4(), version=version, paused=False
    )
    original = Mock(
        id=uuid4(),
        auto_scheduled=True,
        expected_start_time=scheduled,
        deployment_version=version,
        state_type=StateType.RUNNING,
        state=Mock(timestamp=scheduled),
        infrastructure_pid="1234",
    )
    client.read_flow_runs.return_value = [original]
    client.create_flow_run_from_deployment.return_value = Mock(
        id=uuid4(), deployment_version=version, state_type=StateType.SCHEDULED
    )

    now = scheduled + timedelta(minutes=6)
    observed = close_alerts.recover_nightly_run(client, day, now)
    assert observed.status == "requeued"
    assert observed.original_flow_run_id == str(original.id)
    assert observed.missed_at == now
    assert observed.initial_issues == ("NIGHTLY_RUN_PROCESS_EXITED",)
    client.create_flow_run_from_deployment.assert_called_once()


@pytest.mark.parametrize("defect", [None, "worker", "schedule", "terminal", "api"])
def test_preflight_checks_the_current_nightly_handoff(
    mocker, monkeypatch, defect
) -> None:
    code_version = "a" * 40
    monkeypatch.setenv("DITTO_GIT_SHA", code_version)
    now = datetime.now(UTC)
    target = datetime(2026, 11, 30, 13, 55, tzinfo=UTC)
    client = mocker.Mock()
    client.read_deployment_by_name.return_value = SimpleNamespace(
        id=uuid4(),
        work_pool_name="data",
        version=code_version,
        last_polled=now,
        paused=False,
    )
    client.read_workers_for_work_pool.return_value = [
        SimpleNamespace(
            status=WorkerStatus.ONLINE,
            last_heartbeat_time=now - timedelta(minutes=3)
            if defect == "worker"
            else now,
        )
    ]
    client.read_flow_runs.return_value = (
        []
        if defect == "schedule"
        else [
            SimpleNamespace(
                auto_scheduled=True,
                deployment_version=code_version,
                expected_start_time=target,
                state_type=StateType.FAILED
                if defect == "terminal"
                else StateType.SCHEDULED,
            )
        ]
    )
    mocker.patch.object(close_alerts, "get_client", return_value=nullcontext(client))
    mocker.patch.object(close_alerts, "resolve_trade_date", return_value="2026-11-30")
    app = mocker.patch.object(close_alerts, "make_app_container")
    app.return_value.get.return_value.calendar_status.return_value = "open"
    mocker.patch.object(close_alerts, "api_ready", return_value=defect != "api")
    mail = mocker.patch.object(
        close_alerts, "send_close_alert", return_value="smtp_accepted"
    )

    if defect is None:
        assert close_alerts.nightly_close_preflight_flow("http://api") == {
            "status": "ready",
            "trade_date": "2026-11-30",
        }
        mail.assert_not_called()
    else:
        expected = {
            "worker": "NIGHTLY_WORKER_POLL_MISSING",
            "schedule": "NIGHTLY_SCHEDULE_MISSING",
            "terminal": "NIGHTLY_SCHEDULE_MISSING",
            "api": "FORMAL_API_NOT_READY",
        }
        with pytest.raises(RuntimeError, match=expected[defect]):
            close_alerts.nightly_close_preflight_flow("http://api")
        assert mail.call_args.args[1:] == ("preflight_failed", (expected[defect],))


def test_close_failure_automation_scopes_replay_to_one_deployment(mocker) -> None:
    client = mocker.Mock()
    close, notifier, existing = uuid4(), uuid4(), uuid4()
    client.read_deployment_by_name.side_effect = [
        SimpleNamespace(id=close),
        SimpleNamespace(id=notifier),
    ]
    client.read_automations_by_name.return_value = [SimpleNamespace(id=existing)]
    mocker.patch.object(close_alerts, "get_client", return_value=nullcontext(client))

    close_alerts.install_close_failure_automation()

    automation_id, payload = client.update_automation.call_args.args
    assert automation_id == existing
    assert payload.trigger.match_related["prefect.resource.id"] == [
        f"prefect.deployment.{close}"
    ]
    assert payload.trigger.expect == {
        "prefect.flow-run.Failed",
        "prefect.flow-run.Crashed",
    }
    assert payload.actions[0].deployment_id == notifier


def test_failure_alert_uses_explicit_business_day(mocker) -> None:
    deployment, run_id = uuid4(), uuid4()
    client = mocker.Mock()
    client.read_deployment_by_name.return_value = SimpleNamespace(id=deployment)
    client.read_flow_run.return_value = SimpleNamespace(
        deployment_id=deployment,
        state_type=StateType.FAILED,
        state_name="Failed",
        parameters={"trade_date": "2026-11-27"},
        expected_start_time=datetime(2026, 11, 30, 13, 55, tzinfo=UTC),
    )
    mocker.patch.object(close_alerts, "get_client", return_value=nullcontext(client))
    mail = mocker.patch.object(
        close_alerts, "send_close_alert", return_value="smtp_accepted"
    )

    assert close_alerts.nightly_close_failure_flow(f"prefect.flow-run.{run_id}") == {
        "status": "smtp_accepted",
        "flow_run_id": str(run_id),
    }
    mail.assert_called_once_with(
        date(2026, 11, 27), "nightly_failed", (f"Failed: {run_id}",)
    )


@pytest.mark.parametrize(
    ("environment", "match", "ready"),
    [
        ("production", True, True),
        ("development", True, False),
        ("production", False, False),
    ],
)
def test_api_preflight_checks_exact_production_cohort(
    respx_mock, monkeypatch, environment: str, match: bool, ready: bool
) -> None:
    code_version = "a" * 40
    monkeypatch.setenv("DITTO_GIT_SHA", code_version)
    respx_mock.get("http://formal.local/readyz").respond(200, json={"status": "ready"})
    respx_mock.get("http://formal.local/api/v1/status").mock(
        return_value=httpx.Response(
            200,
            json={
                "environment": environment,
                "git_sha": code_version if match else "b" * 40,
            },
        )
    )
    assert close_alerts.api_ready("http://formal.local") is ready
