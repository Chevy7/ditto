"""Structured close evidence emitted by CLI and scheduled ingestion entrypoints."""

from __future__ import annotations

import os
import re
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

import orjson
from ditto_platform.foundation import logger

from ditto_apps.config.runtime import configured_state_root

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
        "etf_share_refresh_outcome",
        "repair_stage_outcome",
        "repair_nightly_summary",
        "close_publication_start",
        "close_publication_outcome",
        "close_publication_stages_completed",
        "canonical_publication_batch_committed",
        "canonical_publication_staging_complete",
        "canonical_objects_verified",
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
        "provider_request_id",
        "run_id",
        "request_start",
        "request_end",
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
        "duration_ms",
        "duration_seconds",
        "failed_count",
        "success_count",
        "skipped_count",
        "work_count",
        # local-095 T1 修补汇总：窗口外隔离（深度 / 今晚跳过的候选）/ 历史债 /
        # 预算外待办 / 未解键自首个尝试起的夜数
        "isolated_count",
        "isolated_skipped",
        "history_debt",
        "pending_beyond_budget",
        "close_blocked_dates",
        "max_nights_since_first_attempt",
        "retry_limit",
        "max_attempts",
        "recorded_at",
        "code_revision",
        "scheduled_cutoff",
        "scope_key",
        "failure_type",
        # 取数失败时底层异常的原文（查询串与用户信息已抹掉）
        "failure_detail",
        "file_lock_seconds",
        "transaction_wait_seconds",
        "commit_seconds",
        "preparation_seconds",
        "qualification_seconds",
        "registration_and_commit_seconds",
        "staged_file_bytes",
        "verified_file_bytes",
        "object_count",
        "process_peak_rss_bytes",
    }
)
_installed: set[Path] = set()
_lock = Lock()


@contextmanager
def close_event_scope(log_root: Path) -> Generator[None]:
    """Route attempt events to the runtime root that owns this ingestion."""
    path = (log_root / f"close-run-{os.getpid()}.jsonl").resolve()
    identity = str(path)
    with _lock:
        if path not in _installed:
            logger.add(
                path,
                format=_close_record,
                filter=lambda record: _is_close_event(record, identity),
                rotation="20 MB",
            )
            _installed.add(path)
    revision = os.getenv("DITTO_GIT_SHA", "")
    with logger.contextualize(
        close_log_identity=identity,
        code_revision=revision if re.fullmatch(r"[0-9a-f]{40}", revision) else None,
    ):
        yield


def log_scheduled_outcome(message: str, **fields: object) -> None:
    """Record a flow-level outcome after its ingestion task contexts exited."""
    if (state_root := configured_state_root()) is None:
        logger.info(message, **fields)
        return
    with close_event_scope(state_root / "logs"):
        logger.info(message, **fields)


def _is_close_event(record: Record, identity: str) -> bool:
    extra = record["extra"]
    event = extra.get("event")
    return (
        isinstance(event, str)
        and event in CLOSE_EVENTS
        and extra.get("close_log_identity") == identity
    )


def _close_record(record: Record) -> str:
    extra = record["extra"]
    data = {
        key: extra[key]
        for key in CLOSE_EVENT_FIELDS & extra.keys()
        if extra[key] is not None
    }
    data.setdefault(
        "ended_at" if str(extra.get("event")).endswith("outcome") else "recorded_at",
        record["time"].isoformat(),
    )
    # Loguru 把返回串当格式串解析，"<词>" 会被当成颜色标记：不认识的丢掉整条事件，
    # 认识的（如 <b>）被静默剥掉。JSON 里 "<" 只出现在字符串内，转义后读回不变。
    record_text = orjson.dumps(data).decode().replace("<", "\\u003c")
    return record_text.replace("{", "{{").replace("}", "}}") + "\n"
