"""Shared evidence-driven close publication and deadline adapters."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import orjson
from dishka import Container
from ditto_application.exceptions import AppError
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_platform.foundation import logger
from ditto_platform.foundation.concurrency.filelock import (
    FileLockManager,
    LockAcquisitionError,
)
from ditto_platform.foundation.util.io import atomic_bytes_write
from ditto_platform.services.notification.config import NotificationSettings
from ditto_platform.services.notification.template import TemplateEngine

from ditto_apps.jobs.close_mail import notify_close_session, read_close_mail
from ditto_apps.models.close_session import (
    CloseDatasetEvidence,
    CloseMailEvent,
    CloseMarginEvidence,
    ClosePublicationReceipt,
    CloseReadinessResponse,
    CloseReleaseReference,
)
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.canonical_recovery import latest_close_release
from ditto_apps.registry.contexts.ingestion import (
    advance_closed_a_share_history,
    build_eod_readiness_verifier,
    close_operations_root,
    read_close_margin,
    resolve_previous_close,
)
from ditto_apps.registry.contexts.materialization import create_materialization_bundle

_SHANGHAI = ZoneInfo("Asia/Shanghai")


class CloseSessionEvidence:
    """Persist the current outcome and the original cutoff observations."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @contextmanager
    def lock(self, day: date, *, lane: str = "publish") -> Iterator[None]:
        """Serialize repeat wakeups and preserve the first completed receipt."""
        with FileLockManager(self.root / "locks").acquire(f"{day.isoformat()}-{lane}"):
            yield

    def read(self, day: date) -> ClosePublicationReceipt | None:
        """Read the most recent outcome for the original business day."""
        try:
            return ClosePublicationReceipt.model_validate_json(
                (self.root / f"{day.isoformat()}.json").read_bytes()
            )
        except FileNotFoundError:
            return None

    def write(self, receipt: ClosePublicationReceipt) -> None:
        """Atomically replace the current receipt."""
        atomic_bytes_write(
            receipt.model_dump_json().encode(),
            self.root / f"{receipt.trade_date.isoformat()}.json",
        )

    def open_days(self, through: date) -> tuple[date, ...]:
        """List unresolved targets through the repair window."""
        receipts = (
            ClosePublicationReceipt.model_validate_json(path.read_bytes())
            for path in self.root.glob("????-??-??.json")
        )
        return tuple(
            sorted(
                item.trade_date
                for item in receipts
                if item.trade_date <= through
                and (
                    item.status in {"waiting", "blocked"}
                    or (
                        item.status == "published"
                        and item.factor_status in {"waiting", "blocked"}
                    )
                )
            )
        )

    def record_cutoff(
        self,
        report: ClosePublicationReceipt,
        scheduled: datetime,
        checked: datetime,
        missing: tuple[str, ...],
    ) -> None:
        """Keep the first recorded observation of a scheduled checkpoint."""
        filename = f"{scheduled.date().isoformat()}-{scheduled:%H%M}.json"
        path = self.root / "deadlines" / report.trade_date.isoformat() / filename
        if not path.exists():
            atomic_bytes_write(
                orjson.dumps(
                    {
                        "scheduled_at": scheduled.isoformat(),
                        "checked_at": checked.isoformat(),
                        "publication": report.model_dump(mode="json"),
                        "missing": missing,
                    }
                ),
                path,
            )


def close_publication_enabled() -> bool:
    """The consolidated production entrypoints require explicit deployment opt-in."""
    return os.getenv("DITTO_PUBLISH_A_SHARE_HISTORY", "").lower() in {"1", "true"}


def run_close_session(
    day: date,
    *,
    scheduled_cutoff: datetime | None = None,
) -> ClosePublicationReceipt:
    """Consume completed receipts and run the existing publisher when qualified."""
    container = make_app_container()
    try:
        store = CloseSessionEvidence(close_operations_root(container))
        if scheduled_cutoff is not None:
            _check_close_deadline(container, store, day, scheduled_cutoff)
        try:
            with store.lock(day):
                return _run_locked_close(container, store, day)
        except LockAcquisitionError:
            return store.read(day) or ClosePublicationReceipt(
                trade_date=day,
                checked_at=datetime.now(UTC),
                status="waiting",
                reason="PUBLICATION_IN_PROGRESS",
            )
    finally:
        container.close()


def _check_close_deadline(
    container: Container, store: CloseSessionEvidence, day: date, scheduled: datetime
) -> None:
    with store.lock(day, lane="notice"):
        report = build_eod_readiness_verifier(container).verify(
            trade_date=day, retry=False
        )
        observed = store.read(day) or ClosePublicationReceipt(
            trade_date=day,
            checked_at=report.checked_at,
            status="skipped" if report.status == "skipped" else "waiting",
        )
        store.record_cutoff(observed, scheduled, report.checked_at, report.missing)
        if _requires_close_notice(observed):
            _notify(
                container,
                store,
                day,
                "overdue",
                report.missing or (observed.reason or "CANONICAL_PUBLICATION",),
            )


def _run_locked_close(
    container: Container, store: CloseSessionEvidence, day: date
) -> ClosePublicationReceipt:
    report = build_eod_readiness_verifier(container).verify(trade_date=day, retry=False)
    receipt = _advance_session(report.status, day, store.read(day))
    store.write(receipt)
    if receipt.status == "published" and receipt.factor_status in {
        "waiting",
        "blocked",
    }:
        receipt = _finish_factors(receipt)
        store.write(receipt)

    if not _requires_close_notice(receipt):
        with store.lock(day, lane="notice"):
            overdue = read_close_mail(store.root, day, "overdue")
            if overdue is not None and overdue.status == "smtp_accepted":
                _notify(container, store, day, "recovered", ())
    return receipt


def _notify(
    container: Container,
    store: CloseSessionEvidence,
    day: date,
    event: CloseMailEvent,
    gaps: tuple[str, ...],
) -> None:
    try:
        notify_close_session(
            store.root,
            day,
            event,
            gaps=gaps,
            settings=container.get(NotificationSettings),
            templates=container.get(TemplateEngine),
        )
    except Exception as error:
        logger.error(
            "Close email dispatcher failed",
            event="close_mail_error",
            trade_date=day.isoformat(),
            error_type=type(error).__name__,
        )


def _requires_close_notice(receipt: ClosePublicationReceipt) -> bool:
    return receipt.status in {"waiting", "blocked"} or (
        receipt.status == "published"
        and receipt.factor_status in {"waiting", "blocked"}
    )


def _advance_session(
    status: str, day: date, prior: ClosePublicationReceipt | None
) -> ClosePublicationReceipt:
    now = datetime.now(UTC)
    if prior is not None and prior.data_version_id is not None:
        try:
            latest_close_release(prior.data_version_id)
        except ValueError:
            return ClosePublicationReceipt(
                trade_date=day,
                checked_at=now,
                status="blocked",
                reason="VERSION_UNAVAILABLE",
            )
        return prior
    if status == "skipped":
        state = "skipped"
        reason = None
    elif status != "ready" or now < datetime.combine(day, time(15), _SHANGHAI):
        state = "waiting"
        reason = "REQUIRED_INPUTS_PENDING"
    else:
        try:
            version = advance_closed_a_share_history(
                day.isoformat(), collect_missing=False
            )
        except (AppError, ValueError, OSError) as error:
            return ClosePublicationReceipt(
                trade_date=day, checked_at=now, status="blocked", reason=str(error)
            )
        if version is not None:
            return ClosePublicationReceipt(
                trade_date=day,
                checked_at=datetime.now(UTC),
                status="published",
                data_version_id=version,
            )
        state = "skipped"
        reason = None
    return ClosePublicationReceipt(
        trade_date=day, checked_at=now, status=state, reason=reason
    )


def _finish_factors(receipt: ClosePublicationReceipt) -> ClosePublicationReceipt:
    try:
        with create_materialization_bundle() as bundle:
            results = bundle.materialization_service.materialize_daily(
                trade_date=receipt.trade_date.isoformat(),
                data_version_id=receipt.data_version_id,
                scope_key=FULL_A_SHARE_HISTORY,
            )
    except (AppError, ValueError, OSError) as error:
        return receipt.model_copy(
            update={"factor_status": "blocked", "reason": str(error)}
        )
    expected = len(results)
    completed = sum(item.rows_written > 0 for item in results)
    status = (
        "not_configured"
        if expected == 0
        else ("complete" if completed == expected else "blocked")
    )
    return receipt.model_copy(
        update={
            "factor_status": status,
            "expected_factors": expected,
            "completed_factors": completed,
            "reason": "FACTOR_OUTPUT_MISSING" if status == "blocked" else None,
        }
    )


def resume_close_sessions(scheduled_day: str) -> list[dict[str, object]]:
    """Recheck outstanding original days after the independent repair stages."""
    container = make_app_container()
    try:
        target = resolve_previous_close(container, date.fromisoformat(scheduled_day))
        store = CloseSessionEvidence(close_operations_root(container))
        days = sorted({target, *store.open_days(through=target)})
    finally:
        container.close()
    return [run_close_session(day).model_dump(mode="json") for day in days]


def run_close_deadline(scheduled_day: str, *, morning: bool) -> list[dict[str, object]]:
    """Record the checkpoint for each outstanding business day through its target."""
    day = date.fromisoformat(scheduled_day)
    scheduled = datetime.combine(
        day, time(7, 30) if morning else time(22, 45), _SHANGHAI
    )
    if datetime.now(UTC) < scheduled:
        raise ValueError("close deadline cannot be checked before its scheduled time")
    container = make_app_container()
    try:
        target = resolve_previous_close(container, day) if morning else day
        store = CloseSessionEvidence(close_operations_root(container))
        days = (
            sorted({target, *store.open_days(through=target)}) if morning else [target]
        )
    finally:
        container.close()
    return [
        run_close_session(item, scheduled_cutoff=scheduled).model_dump(mode="json")
        for item in days
    ]


def read_close_session(day: date | None = None) -> CloseReadinessResponse:
    """Project source rows, exact publication and email outcomes without fetching."""
    container = make_app_container()
    try:
        verifier = build_eod_readiness_verifier(container)
        if day is None:
            now = datetime.now(_SHANGHAI)
            day = now.date()
            if now.time() < time(15):
                day = resolve_previous_close(container, day)
        report = verifier.verify(trade_date=day, retry=False)
        store = CloseSessionEvidence(close_operations_root(container))
        return CloseReadinessResponse(
            trade_date=day,
            checked_at=report.checked_at,
            status=report.status,
            calendar_status=report.calendar_status,
            purpose=report.purpose,
            source=report.source,
            datasets=[
                CloseDatasetEvidence.model_validate(asdict(item))
                for item in report.datasets
            ],
            publication=store.read(day),
            last_available_release=_read_release_reference(),
            margin=CloseMarginEvidence.model_validate(
                read_close_margin(container, day)
            ),
            mail=[
                item
                for item in (
                    read_close_mail(store.root, day, "overdue"),
                    read_close_mail(store.root, day, "recovered"),
                )
                if item is not None
            ],
        )
    finally:
        container.close()


def _read_release_reference() -> CloseReleaseReference | None:
    try:
        version, through = latest_close_release()
    except ValueError:
        return None
    return CloseReleaseReference(data_version_id=version, through=through)
