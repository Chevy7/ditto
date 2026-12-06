"""Check the evening handoff and surface terminal close failures."""

import os
import re
from datetime import UTC, date, datetime, time, timedelta
from os import getenv
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_platform.services.notification.config import NotificationSettings
from ditto_platform.services.notification.template import TemplateEngine
from prefect import flow
from prefect.client.orchestration import SyncPrefectClient, get_client
from prefect.client.schemas.filters import (
    FlowRunFilter,
    FlowRunFilterDeploymentId,
    FlowRunFilterExpectedStartTime,
)
from prefect.client.schemas.objects import FlowRun, StateType, WorkerStatus
from prefect.events.schemas.automations import AutomationCore, EventTrigger
from prefect.exceptions import ObjectNotFound
from prefect.states import Scheduled

from ditto_apps.jobs.close_mail import notify_close_session
from ditto_apps.jobs.close_session import CloseSessionEvidence
from ditto_apps.jobs.flows.daily import resolve_trade_date
from ditto_apps.models.close_session import CloseAlertEvent, CloseScheduleEvidence
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.ingestion import close_operations_root

NIGHTLY_CLOSE = "nightly-close/nightly-close-prod"
CLOSE_FAILURE_NOTIFIER = "nightly-close-failure/nightly-close-failure-prod"
_AUTOMATION_NAME = "Ditto nightly close failed or crashed"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_RECENT_POLL = timedelta(seconds=90)
_TERMINAL_FAILURE = frozenset({StateType.FAILED, StateType.CRASHED})
_ACTIVE = frozenset(
    {
        StateType.SCHEDULED,
        StateType.PENDING,
        StateType.RUNNING,
        StateType.PAUSED,
        StateType.CANCELLING,
    }
)
_CLAIM_GRACE = timedelta(minutes=1)
_CATCH_UP_WINDOW = timedelta(minutes=30)


def nightly_scheduled_at(day: date) -> datetime:
    """The original Shanghai scheduling boundary for this business session."""
    return datetime.combine(day, time(21, 55), tzinfo=_SHANGHAI)


def _orchestration_gaps(
    client: SyncPrefectClient, day: date, now: datetime
) -> tuple[str, ...]:
    try:
        deployment = client.read_deployment_by_name(NIGHTLY_CLOSE)
    except ObjectNotFound:
        return ("NIGHTLY_DEPLOYMENT_MISSING",)
    gaps: list[str] = []
    code_version = getenv("DITTO_GIT_SHA")
    if not code_version or deployment.version != code_version:
        gaps.append("NIGHTLY_DEPLOYMENT_VERSION_MISMATCH")
    polled = deployment.last_polled
    if (
        not worker_recent(client, deployment.work_pool_name, now)
        or polled is None
        or not now - _RECENT_POLL <= polled <= now
    ):
        gaps.append("NIGHTLY_WORKER_POLL_MISSING")

    scheduled = nightly_scheduled_at(day)
    runs = client.read_flow_runs(
        flow_run_filter=FlowRunFilter(
            deployment_id=FlowRunFilterDeploymentId(any_=[deployment.id]),
            expected_start_time=FlowRunFilterExpectedStartTime.model_validate(
                {
                    "after_": scheduled - timedelta(seconds=1),
                    "before_": scheduled + timedelta(seconds=1),
                }
            ),
        ),
    )
    scheduled_runs = [
        run
        for run in runs
        if run.auto_scheduled
        and run.expected_start_time == scheduled
        and run.state_type is StateType.SCHEDULED
        and run.deployment_version == code_version
    ]
    if deployment.paused or len(scheduled_runs) != 1:
        gaps.append("NIGHTLY_SCHEDULE_MISSING")
    return tuple(gaps)


def worker_recent(client: SyncPrefectClient, pool: str | None, now: datetime) -> bool:
    """Read the worker heartbeat from the work pool, independent of API health."""
    workers = client.read_workers_for_work_pool(pool) if pool else []
    return any(
        worker.status is WorkerStatus.ONLINE
        and worker.last_heartbeat_time is not None
        and now - _RECENT_POLL <= worker.last_heartbeat_time <= now
        for worker in workers
    )


def recover_nightly_run(
    client: SyncPrefectClient, day: date, now: datetime
) -> CloseScheduleEvidence:
    """Resume the original queue or register one traceable replacement."""
    scheduled = nightly_scheduled_at(day)
    observation = CloseScheduleEvidence(
        scheduled_at=scheduled, checked_at=now, status="not_due"
    )
    try:
        deployment = client.read_deployment_by_name(NIGHTLY_CLOSE)
    except ObjectNotFound:
        return observation.model_copy(
            update={"status": "blocked", "issues": ("NIGHTLY_DEPLOYMENT_MISSING",)}
        )
    observation.deployment_version = deployment.version
    version = getenv("DITTO_GIT_SHA")
    if not version or deployment.version != version or deployment.paused:
        observation.status = "blocked"
        observation.issues = (
            ("NIGHTLY_DEPLOYMENT_VERSION_MISMATCH",)
            if (not version or deployment.version != version)
            else ("NIGHTLY_DEPLOYMENT_PAUSED",)
        )
        return observation
    runs = client.read_flow_runs(
        flow_run_filter=FlowRunFilter(
            deployment_id=FlowRunFilterDeploymentId(any_=[deployment.id]),
            expected_start_time=FlowRunFilterExpectedStartTime.model_validate(
                {
                    "after_": scheduled - timedelta(seconds=1),
                    "before_": max(now, scheduled) + timedelta(seconds=1),
                }
            ),
        )
    )
    same_day = [
        run
        for run in runs
        if (run.auto_scheduled and run.expected_start_time == scheduled)
        or run.parameters.get("trade_date") == day.isoformat()
    ]
    original = next(
        (
            run
            for run in same_day
            if run.auto_scheduled and run.expected_start_time == scheduled
        ),
        None,
    )
    observation.original_flow_run_id = (
        str(original.id) if original is not None else None
    )
    usable_run = next(
        (
            run
            for run in same_day
            if run.state_type is StateType.COMPLETED
            or (run.state_type in _ACTIVE and not _orphaned(run))
        ),
        None,
    )
    if usable_run is not None:
        return _observe_existing_run(observation, usable_run, version)
    if now <= scheduled + _CLAIM_GRACE:
        return observation
    missed_at, cause = _missed_original_run(original, scheduled, now)
    observation.missed_at = missed_at
    observation.initial_issues = (cause,)
    if now >= scheduled + _CATCH_UP_WINDOW:
        observation.status = "repair_window"
        observation.issues = ("NIGHTLY_AWAITING_NEAR_WINDOW_REPAIR",)
        return observation
    replay = client.create_flow_run_from_deployment(
        deployment.id,
        parameters={"trade_date": day.isoformat()},
        state=Scheduled(scheduled_time=scheduled),
        idempotency_key=f"ditto-close-recovery:{day}",
        name=f"close-recovery-{day}",
    )
    observation.flow_run_id = str(replay.id)
    observation.queued_version = replay.deployment_version
    if replay.deployment_version != version:
        observation.status = "blocked"
        observation.issues = ("NIGHTLY_RUN_VERSION_MISMATCH",)
    elif (
        replay.state_type in _TERMINAL_FAILURE
        or replay.state_type is StateType.CANCELLED
        or _orphaned(replay)
    ):
        observation.status = "blocked"
        observation.issues = ("NIGHTLY_RECOVERY_EXHAUSTED",)
    elif replay.state_type is StateType.SCHEDULED:
        observation.status = "requeued"
    else:
        observation = _observe_existing_run(observation, replay, version)
    return observation


def _missed_original_run(
    original: FlowRun | None, scheduled: datetime, now: datetime
) -> tuple[datetime, str]:
    if original is None:
        return scheduled, "NIGHTLY_SCHEDULE_MISSING"
    if _orphaned(original):
        return now, "NIGHTLY_RUN_PROCESS_EXITED"
    state_type = original.state_type
    occurred_at = original.state.timestamp if original.state is not None else now
    return occurred_at, (
        f"NIGHTLY_RUN_{state_type.value}" if state_type else "NIGHTLY_RUN_UNAVAILABLE"
    )


def _observe_existing_run(
    observation: CloseScheduleEvidence, run: FlowRun, expected_version: str
) -> CloseScheduleEvidence:
    """Preserve the existing worker claim and its recorded identity."""
    observation.flow_run_id = str(run.id)
    observation.queued_version = run.deployment_version
    if isinstance(run.flow_version, str) and re.fullmatch(
        r"[0-9a-f]{40}", run.flow_version
    ):
        observation.execution_version = run.flow_version
    if (
        run.state_type is StateType.COMPLETED
        and observation.execution_version is not None
        and observation.execution_version == observation.queued_version
    ):
        observation.status = "completed"
        return observation
    if run.deployment_version != expected_version or (
        observation.execution_version is not None
        and observation.execution_version != expected_version
    ):
        observation.status = "blocked"
        observation.issues = ("NIGHTLY_RUN_VERSION_MISMATCH",)
    elif run.state_type is not None:
        observation.status = run.state_type.value.lower()
        if (
            run.state_type is StateType.SCHEDULED
            and observation.checked_at > observation.scheduled_at + _CLAIM_GRACE
        ):
            observation.missed_at = observation.scheduled_at
            observation.initial_issues = ("NIGHTLY_RUN_UNCLAIMED",)
        if run.state_type is StateType.PENDING and not run.infrastructure_pid:
            # Prefect writes PENDING before spawning and recording the child PID.
            claimed_at = run.state.timestamp if run.state else observation.scheduled_at
            if observation.checked_at > claimed_at + _CLAIM_GRACE:
                observation.status = "blocked"
                observation.missed_at = observation.missed_at or max(
                    claimed_at, observation.scheduled_at
                )
                observation.issues = ("NIGHTLY_RUN_CLAIM_UNCONFIRMED",)
    return observation


def _orphaned(run: FlowRun) -> bool:
    """Recognize a recorded local process that has actually exited."""
    if run.state_type not in {StateType.PENDING, StateType.RUNNING}:
        return False
    pid = run.infrastructure_pid
    if pid is None or not pid.isdecimal() or int(pid) <= 0:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except (PermissionError, OverflowError):
        return False
    return False


def api_ready(api_origin: str) -> bool:
    """Require loopback API readiness and the exact deployed identity."""
    try:
        with httpx.Client(base_url=api_origin, timeout=5, trust_env=False) as client:
            readiness = client.get("/readyz")
            if not readiness.is_success or readiness.json().get("status") != "ready":
                return False
            response = client.get("/api/v1/status")
            if not response.is_success:
                return False
            identity = response.json()
            code_version = getenv("DITTO_GIT_SHA")
            return (
                identity.get("environment") == "production"
                and bool(code_version)
                and identity.get("git_sha") == code_version
            )
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def send_close_alert(day: date, event: CloseAlertEvent, gaps: tuple[str, ...]) -> str:
    """Send through the existing per-business-day alert receipt."""
    container = make_app_container()
    try:
        store = CloseSessionEvidence(close_operations_root(container))
        with store.lock(day, lane=event):
            receipt = notify_close_session(
                store.root,
                day,
                event,
                gaps=gaps,
                settings=container.get(NotificationSettings),
                templates=container.get(TemplateEngine),
            )
        return receipt.status
    finally:
        container.close()


@flow(name="nightly-close-preflight", persist_result=True)
def nightly_close_preflight_flow(api_origin: str) -> dict[str, object]:
    """Verify the actual nightly worker, queued run and formal API readiness."""
    day = date.fromisoformat(resolve_trade_date(""))
    container = make_app_container()
    try:
        calendar = container.get(MetadataQueryFacade).calendar_status(day.isoformat())
    finally:
        container.close()
    if calendar == "closed":
        return {"status": "closed", "trade_date": day.isoformat()}
    try:
        with get_client(sync_client=True) as client:
            gaps = _orchestration_gaps(client, day, datetime.now(UTC))
    except (httpx.HTTPError, OSError):
        gaps = ("PREFECT_UNREACHABLE",)
    if calendar == "missing":
        gaps += ("NIGHTLY_CALENDAR_MISSING",)
    if not api_ready(api_origin):
        gaps += ("FORMAL_API_NOT_READY",)
    if gaps:
        receipt = send_close_alert(day, "preflight_failed", gaps)
        raise RuntimeError(
            f"Nightly close preflight failed ({receipt}): {', '.join(gaps)}"
        )
    return {"status": "ready", "trade_date": day.isoformat()}


@flow(name="nightly-close-failure", persist_result=True)
def nightly_close_failure_flow(flow_run_resource: str) -> dict[str, str]:
    """Use the failed run's own business date for a deduplicated close alert."""
    prefix = "prefect.flow-run."
    if not flow_run_resource.startswith(prefix):
        raise ValueError("Expected a Prefect flow-run resource")
    run_id = UUID(flow_run_resource.removeprefix(prefix))
    with get_client(sync_client=True) as client:
        run = client.read_flow_run(run_id)
        deployment = client.read_deployment_by_name(NIGHTLY_CLOSE)
    if run.deployment_id != deployment.id:
        raise ValueError("Expected a run from the nightly close deployment")
    if run.state_type not in _TERMINAL_FAILURE:
        return {"status": "no_longer_failed", "flow_run_id": str(run_id)}
    explicit_day = run.parameters.get("trade_date")
    if isinstance(explicit_day, str) and explicit_day:
        day = date.fromisoformat(explicit_day)
    else:
        event_time = run.expected_start_time or run.start_time
        if event_time is None:
            raise ValueError("Nightly close run has no business date")
        day = event_time.astimezone(_SHANGHAI).date()
    receipt = send_close_alert(day, "nightly_failed", (f"{run.state_name}: {run_id}",))
    return {"status": receipt, "flow_run_id": str(run_id)}


def install_close_failure_automation() -> None:
    """Upsert the automation scoped to the exact nightly close deployment."""
    with get_client(sync_client=True) as client:
        close = client.read_deployment_by_name(NIGHTLY_CLOSE)
        notifier = client.read_deployment_by_name(CLOSE_FAILURE_NOTIFIER)
        trigger = EventTrigger(
            match={"prefect.resource.id": "prefect.flow-run.*"},
            match_related={
                "prefect.resource.id": f"prefect.deployment.{close.id}",
                "prefect.resource.role": "deployment",
            },
            expect={"prefect.flow-run.Failed", "prefect.flow-run.Crashed"},
            for_each={"prefect.resource.id"},
        )
        automation = AutomationCore.model_validate(
            {
                "name": _AUTOMATION_NAME,
                "description": "Notify on terminal nightly close failure.",
                "trigger": trigger,
                "actions": [
                    {
                        "type": "run-deployment",
                        "source": "selected",
                        "deployment_id": notifier.id,
                        "parameters": {"flow_run_resource": "{{ event.resource.id }}"},
                    }
                ],
            }
        )
        existing = client.read_automations_by_name(_AUTOMATION_NAME)
        if len(existing) > 1:
            raise ValueError(
                "Multiple nightly close failure automations share one name"
            )
        if existing:
            client.update_automation(existing[0].id, automation)
        else:
            client.create_automation(automation)
