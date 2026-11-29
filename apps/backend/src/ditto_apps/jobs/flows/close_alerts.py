"""Check the evening handoff and surface terminal close failures."""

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
from prefect.client.schemas.objects import StateType, WorkerStatus
from prefect.events.schemas.automations import AutomationCore, EventTrigger
from prefect.exceptions import ObjectNotFound

from ditto_apps.jobs.close_mail import notify_close_session
from ditto_apps.jobs.close_session import CloseSessionEvidence
from ditto_apps.jobs.flows.daily import resolve_trade_date
from ditto_apps.models.close_session import CloseAlertEvent
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.ingestion import close_operations_root

NIGHTLY_CLOSE = "nightly-close/nightly-close-prod"
CLOSE_FAILURE_NOTIFIER = "nightly-close-failure/nightly-close-failure-prod"
_AUTOMATION_NAME = "Ditto nightly close failed or crashed"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_RECENT_POLL = timedelta(seconds=90)
_TERMINAL_FAILURE = frozenset({StateType.FAILED, StateType.CRASHED})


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
    pool = deployment.work_pool_name
    workers = client.read_workers_for_work_pool(pool) if pool else []
    recent_worker = any(
        worker.status is WorkerStatus.ONLINE
        and worker.last_heartbeat_time is not None
        and now - _RECENT_POLL <= worker.last_heartbeat_time <= now
        for worker in workers
    )
    polled = deployment.last_polled
    if not recent_worker or polled is None or not now - _RECENT_POLL <= polled <= now:
        gaps.append("NIGHTLY_WORKER_POLL_MISSING")

    scheduled = datetime.combine(day, time(21, 55), tzinfo=_SHANGHAI)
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


def _api_ready(api_origin: str) -> bool:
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


def _send_notification(day: date, event: CloseAlertEvent, gaps: tuple[str, ...]) -> str:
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
    if not _api_ready(api_origin):
        gaps += ("FORMAL_API_NOT_READY",)
    if gaps:
        receipt = _send_notification(day, "preflight_failed", gaps)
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
    receipt = _send_notification(
        day, "nightly_failed", (f"{run.state_name}: {run_id}",)
    )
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
