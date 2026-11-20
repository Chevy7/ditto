"""Structured close evidence emitted by CLI and Prefect ingestion entrypoints."""

from __future__ import annotations

import os
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

import orjson
from ditto_platform.foundation import logger

if TYPE_CHECKING:
    from loguru import Record

CLOSE_EVENTS = frozenset(
    {
        "provider_request_start",
        "provider_request_end",
        "ingestion_start",
        "ingestion_attempt_end",
        "ingestion_stage_start",
        "ingestion_stage_end",
        "daily_ingestion_outcome",
        "repair_stage_outcome",
    }
)
CLOSE_EVENT_FIELDS = frozenset(
    {
        "event",
        "flow_run_id",
        "task_run_id",
        "entrypoint",
        "ingestion_attempt_id",
        "request_id",
        "source",
        "endpoint",
        "dataset",
        "trade_date",
        "scheduled_date",
        "stage",
        "outcome",
        "status_code",
        "row_count",
        "started_at",
        "ended_at",
        "duration_seconds",
        "failed_count",
        "success_count",
        "skipped_count",
        "work_count",
        "retry_limit",
        "max_attempts",
    }
)
_installed: set[Path] = set()
_lock = Lock()


def install_close_event_log(log_root: Path) -> None:
    """Use Loguru's file sink without changing existing logging consumers."""
    path = log_root / f"close-run-{os.getpid()}.jsonl"
    with _lock:
        if path not in _installed:
            logger.add(
                path, format=_close_record, filter=_is_close_event, rotation="20 MB"
            )
            _installed.add(path)


def _is_close_event(record: Record) -> bool:
    event = record["extra"].get("event")
    return isinstance(event, str) and event in CLOSE_EVENTS


def _close_record(record: Record) -> str:
    extra = record["extra"]
    data = {key: extra[key] for key in CLOSE_EVENT_FIELDS & extra.keys()}
    data.setdefault(
        "ended_at" if str(extra.get("event")).endswith("outcome") else "recorded_at",
        record["time"].isoformat(),
    )
    return orjson.dumps(data).decode().replace("{", "{{").replace("}", "}}") + "\n"
