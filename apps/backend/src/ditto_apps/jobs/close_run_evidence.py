"""Report scheduled runs and real provider intervals from their original records."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from datetime import date, datetime, time, timedelta
from functools import partial
from http import HTTPStatus
from pathlib import Path
from typing import cast
from uuid import UUID
from zoneinfo import ZoneInfo

import orjson
from prefect.client.orchestration import SyncPrefectClient, get_client
from prefect.client.schemas.filters import (
    FlowFilter,
    FlowFilterName,
    FlowRunFilter,
    FlowRunFilterExpectedStartTime,
    TaskRunFilter,
    TaskRunFilterFlowRunId,
)
from prefect.client.schemas.objects import FlowRun, TaskRun
from prefect.settings import PREFECT_API_URL
from prefect.types._datetime import DateTime

from ditto_apps.close_events import CLOSE_EVENT_FIELDS, CLOSE_EVENTS
from ditto_apps.config.runtime import configured_state_root
from ditto_apps.jobs.close_mail import read_close_mail
from ditto_apps.jobs.close_session import CloseSessionEvidence

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_FLOWS = [
    "nightly-close",
    "repair-close-session",
    "daily-ingestion",
    "daily-repair",
    "closed-a-share-history",
    "close-session-deadline",
    "margin-published-refresh",
    "fred-published-refresh",
]
_PAGE_SIZE = 100
_DAILY_FAIL = re.compile(r"daily-ingestion \d{4}-\d{2}-\d{2}: (\d+) dataset failure")


def load_close_events(logs: Sequence[Path]) -> Iterator[dict[str, object]]:
    """Read only the evidence fields that can be shared in the exported report."""
    for path in logs:
        with path.open("rb") as stream:
            for line in stream:
                try:
                    value: object = orjson.loads(line)
                except orjson.JSONDecodeError:
                    continue
                if not isinstance(value, dict):
                    continue
                record = cast(dict[str, object], value)
                if (
                    isinstance((event := record.get("event")), str)
                    and event in CLOSE_EVENTS
                ):
                    yield {
                        key: record[key] for key in CLOSE_EVENT_FIELDS & record.keys()
                    }


def summarize_request_intervals(
    events: Iterable[dict[str, object]], *, start: datetime, end: datetime
) -> dict[str, dict[str, int | None]]:
    """Count overlaps of completed intervals; unfinished requests stay unknown."""
    attempts = _provider_attempts(events)
    samples: dict[str, Counter[str]] = defaultdict(Counter)
    points: dict[str, list[tuple[datetime, int]]] = defaultdict(list)
    for (source, _), event in attempts.items():
        started = _timestamp(event.get("started_at"))
        finished = _timestamp(event.get("ended_at"))
        if (
            started is None
            or started >= end
            or (finished is not None and finished <= start)
        ):
            continue
        samples[source]["attempts"] += 1
        if finished is None or finished < started:
            samples[source]["unknown_ends"] += 1
            continue
        samples[source]["measured"] += 1
        if event.get("outcome") in ("http_error", "request_error", "timeout"):
            samples[source]["failed"] += 1
        if event.get("outcome") == "timeout":
            samples[source]["timeouts"] += 1
        if event.get("status_code") == HTTPStatus.TOO_MANY_REQUESTS:
            samples[source]["rate_limited"] += 1
        if started < finished:
            points[source].extend(((max(started, start), 1), (min(finished, end), -1)))
    return {
        source: {
            "attempts": count["attempts"],
            "measured": count["measured"],
            "failed": count["failed"] if count["measured"] else None,
            "timeouts": count["timeouts"] if count["measured"] else None,
            "rate_limited": count["rate_limited"] if count["measured"] else None,
            "peak_observed": _peak(points[source]) if count["measured"] else None,
            "unknown_ends": count["unknown_ends"],
        }
        for source, count in sorted(samples.items())
    }


def _provider_attempts(
    events: Iterable[dict[str, object]],
) -> dict[tuple[str, str], dict[str, object]]:
    attempts: dict[tuple[str, str], dict[str, object]] = {}
    for event in events:
        source, request_id = event.get("source"), event.get("request_id")
        if not isinstance(source, str) or not isinstance(request_id, str):
            continue
        key = source, request_id
        if key not in attempts or event.get("event") == "provider_request_end":
            attempts[key] = event
    return attempts


def _peak(points: list[tuple[datetime, int]]) -> int:
    current = maximum = 0
    for _, direction in sorted(points):
        current += direction
        maximum = max(maximum, current)
    return maximum


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def project_flow_run(
    run: FlowRun, tasks: Sequence[TaskRun], events: Sequence[dict[str, object]]
) -> dict[str, object]:
    """Preserve orchestration status and business outcome as independent facts."""
    complete_tasks = [
        task
        for task in tasks
        if task.start_time is not None and task.end_time is not None
    ]
    starts = [task.start_time for task in complete_tasks if task.start_time is not None]
    ends = [task.end_time for task in complete_tasks if task.end_time is not None]
    outcomes = [
        event for event in events if event.get("event") == "daily_ingestion_outcome"
    ]
    message = run.state.message if run.state is not None else None
    old_failure = _DAILY_FAIL.search(message or "")
    return {
        "flow_run_id": str(run.id),
        "name": run.name,
        "parent_task_run_id": run.parent_task_run_id,
        "deployment_id": run.deployment_id,
        "queued_deployment_version": run.deployment_version,
        "prefect_flow_version": run.flow_version,
        "observed_code_revisions": sorted(
            {
                revision
                for event in events
                if isinstance((revision := event.get("code_revision")), str)
            }
        ),
        "observed_trade_dates": sorted(
            {
                day
                for event in events
                if isinstance((day := event.get("trade_date")), str)
            }
        ),
        "scheduled": run.auto_scheduled,
        "scheduled_at": run.expected_start_time,
        "started_at": run.start_time,
        "ended_at": run.end_time,
        "state": run.state_name,
        "attempts": run.run_count,
        "queue_seconds": _elapsed(run.expected_start_time, run.start_time),
        "wall_seconds": _elapsed(run.start_time, run.end_time),
        "task_states": dict(Counter(task.state_name or "unknown" for task in tasks)),
        "task_measured_count": len(complete_tasks),
        "task_wall_span_seconds": _elapsed(min(starts), max(ends))
        if starts and ends
        else None,
        "task_cumulative_seconds": (
            sum(
                (_elapsed(task.start_time, task.end_time) or 0.0)
                for task in complete_tasks
            )
            if complete_tasks
            else None
        ),
        "business_status": outcomes[-1].get("outcome") if outcomes else None,
        "business_failures": outcomes[-1].get("failed_count")
        if outcomes
        else (int(old_failure[1]) if old_failure is not None else None),
        "stages": [
            event
            for event in events
            if event.get("event")
            in {
                "repair_stage_outcome",
                "repair_nightly_summary",
                "close_publication_start",
                "close_publication_outcome",
                "close_publication_stages_completed",
                "canonical_publication_batch_committed",
                "canonical_publication_staging_complete",
                "canonical_objects_verified",
            }
        ],
    }


def _elapsed(start: datetime | None, end: datetime | None) -> float | None:
    return (
        (end - start).total_seconds() if start is not None and end is not None else None
    )


def close_run_evidence(
    first: date, last: date, *, logs: Sequence[Path] = ()
) -> dict[str, object]:
    """Read Prefect without starting a server, then combine with local observations."""
    if first > last:
        raise ValueError("close evidence sample window is reversed")
    if not PREFECT_API_URL.value():
        raise ValueError(
            "set PREFECT_API_URL to the existing server to read run evidence"
        )
    start = datetime.combine(first, time.min, _SHANGHAI)
    end = datetime.combine(last + timedelta(days=1), time.min, _SHANGHAI)
    state_root = configured_state_root()
    paths = logs or (
        tuple((state_root / "logs").glob("close-run-*.jsonl"))
        if state_root is not None
        else ()
    )
    events = tuple(load_close_events(paths))
    by_run: dict[str, list[dict[str, object]]] = defaultdict(list)
    for event in events:
        if isinstance((identifier := event.get("flow_run_id")), str):
            by_run[identifier].append(event)
    with get_client(sync_client=True) as client:
        runs: list[FlowRun] = []
        while True:
            page = client.read_flow_runs(
                flow_filter=FlowFilter(name=FlowFilterName(any_=_FLOWS)),
                flow_run_filter=FlowRunFilter(
                    expected_start_time=FlowRunFilterExpectedStartTime(
                        after_=cast(DateTime, start),
                        before_=cast(DateTime, end - timedelta(microseconds=1)),
                    )
                ),
                offset=len(runs),
                limit=_PAGE_SIZE,
            )
            runs.extend(page)
            if len(page) < _PAGE_SIZE:
                break
        tasks = _read_tasks(client, runs)
    entries = [
        project_flow_run(run, tasks[run.id], by_run[str(run.id)]) for run in runs
    ]
    as_of = datetime.now(_SHANGHAI)
    return {
        "from": first,
        "through": last,
        "as_of": as_of,
        "prefect_run_count": len(runs),
        "recorded_schedule_count": sum(run.auto_scheduled for run in runs),
        "submitted_request_count": sum(
            not run.auto_scheduled and run.parent_task_run_id is None for run in runs
        ),
        "due_unstarted_count": sum(
            run.auto_scheduled
            and run.start_time is None
            and run.expected_start_time is not None
            and run.expected_start_time <= as_of
            for run in runs
        ),
        "unrecorded_schedule_count": None,
        "providers": summarize_request_intervals(events, start=start, end=end),
        "runs": entries,
        "close_sessions": _local_sessions(state_root, first, last),
        "event_samples": [
            event
            for event in events
            if (
                started := _timestamp(
                    event.get("started_at")
                    or event.get("ended_at")
                    or event.get("recorded_at")
                )
            )
            is not None
            and start <= started < end
        ],
    }


def _local_sessions(
    state_root: Path | None, first: date, last: date
) -> list[dict[str, object]]:
    if state_root is None:
        return []
    store = CloseSessionEvidence(state_root / "operations" / "close-session")
    session_evidence: list[dict[str, object]] = []
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        streams = {
            "publication": partial(store.read, day),
            "publication_history": partial(store.publications, day),
            "deadlines": partial(store.read_cutoffs, day),
            "adjustments": partial(store.adjustments, day),
            "mail_overdue": partial(read_close_mail, store.root, day, "overdue"),
            "mail_recovered": partial(read_close_mail, store.root, day, "recovered"),
        }
        result: dict[str, object] = {}
        errors: list[str] = []
        for name, read in streams.items():
            try:
                value = read()
            except (OSError, ValueError):
                errors.append(name)
                continue
            if isinstance(value, list):
                result[name] = [item.model_dump(mode="json") for item in value]
            else:
                result[name] = value.model_dump(mode="json") if value else None
        if any(result.values()) or errors:
            session_evidence.append({"trade_date": day, **result, "unreadable": errors})
    return session_evidence


def _read_tasks(
    client: SyncPrefectClient, runs: Sequence[FlowRun]
) -> dict[UUID, list[TaskRun]]:
    tasks: dict[UUID, list[TaskRun]] = defaultdict(list)
    if not runs:
        return tasks
    offset = 0
    while True:
        page = client.read_task_runs(
            task_run_filter=TaskRunFilter(
                flow_run_id=TaskRunFilterFlowRunId(any_=[run.id for run in runs])
            ),
            offset=offset,
            limit=_PAGE_SIZE,
        )
        for task in page:
            if task.flow_run_id is not None:
                tasks[task.flow_run_id].append(task)
        if len(page) < _PAGE_SIZE:
            return tasks
        offset += len(page)
