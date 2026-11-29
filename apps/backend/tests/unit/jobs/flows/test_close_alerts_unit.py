"""Test the close alert flows without a real recipient or schedule registration."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from ditto_apps.jobs.flows import close_alerts
from prefect.client.schemas.objects import StateType, WorkerStatus


@pytest.mark.parametrize("defect", [None, "worker", "schedule", "api"])
def test_preflight_checks_the_current_nightly_handoff(mocker, defect) -> None:
    now = datetime.now(UTC)
    target = datetime(2026, 11, 30, 13, 55, tzinfo=UTC)
    client = mocker.Mock()
    client.read_deployment_by_name.return_value = SimpleNamespace(
        id=uuid4(),
        work_pool_name="data",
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
                expected_start_time=target,
                state_type=StateType.SCHEDULED,
            )
        ]
    )
    mocker.patch.object(close_alerts, "get_client", return_value=nullcontext(client))
    mocker.patch.object(close_alerts, "resolve_trade_date", return_value="2026-11-30")
    app = mocker.patch.object(close_alerts, "make_app_container")
    app.return_value.get.return_value.calendar_status.return_value = "open"
    mocker.patch.object(close_alerts, "_api_ready", return_value=defect != "api")
    mail = mocker.patch.object(
        close_alerts, "_send_notification", return_value="smtp_accepted"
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
