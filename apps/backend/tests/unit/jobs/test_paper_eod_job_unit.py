"""PAP-06 EOD job recovery and reconciliation behavior."""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from ditto_apps.jobs.paper_eod import PaperEodJob
from ditto_platform.foundation import logger


def test_eod_recovers_then_reconciles() -> None:
    operator = Mock()
    operator.recover.return_value = (Mock(),)
    handler = Mock()
    handler.reconcile.return_value = Mock(balanced=True, checksum="paper-eod:ok")
    job = PaperEodJob(operator=operator, command_handler=handler)

    result = job.run(
        session_id="session-1",
        idempotency_key="eod-1",
    )

    operator.recover.assert_called_once_with("session-1")
    assert result.reconciliation_checksum == "paper-eod:ok"
    assert result.recovered_execution_count == 1


def test_eod_fails_closed_on_unbalanced_reconciliation() -> None:
    operator = Mock()
    operator.recover.return_value = ()
    handler = Mock()
    handler.reconcile.return_value = Mock(balanced=False, checksum="paper-eod:bad")
    job = PaperEodJob(operator=operator, command_handler=handler)

    with pytest.raises(RuntimeError, match="unbalanced"):
        job.run(session_id="session-1", idempotency_key="eod-1")


def test_eod_logs_completed_and_unbalanced_operational_events() -> None:
    events: list[dict[str, object]] = []
    sink_id = logger.add(
        lambda msg: events.append(dict(msg.record["extra"])),
        level="DEBUG",
    )
    operator = Mock()
    operator.recover.return_value = ()
    handler = Mock()
    job = PaperEodJob(operator=operator, command_handler=handler)

    try:
        handler.reconcile.return_value = Mock(balanced=True, checksum="ok")
        job.run(session_id="session-1", idempotency_key="eod-1")
        handler.reconcile.return_value = Mock(balanced=False, checksum="bad")
        with pytest.raises(RuntimeError, match="unbalanced"):
            job.run(session_id="session-1", idempotency_key="eod-2")
    finally:
        logger.remove(sink_id)

    eod_events = [e for e in events if e.get("event") == "paper_eod_completed"]
    assert [e["status"] for e in eod_events] == ["completed", "unbalanced"]
