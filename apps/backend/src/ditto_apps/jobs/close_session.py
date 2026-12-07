"""Shared evidence-driven close publication and deadline adapters."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time
from enum import StrEnum
from functools import cache, partial
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from zoneinfo import ZoneInfo

import orjson
from dishka import Container
from ditto_application.exceptions import AppError
from ditto_application.processes.ingestion.advance_history import (
    CLOSE_ETF_HISTORY,
    PublishCloseHistory,
)
from ditto_application.processes.ingestion.eod_readiness import EodReadinessReport
from ditto_application.processes.ingestion.frozen_history import peak_rss_bytes
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.processes.ingestion.workstation_baseline import (
    WorkstationBaselineService,
)
from ditto_platform.foundation import logger
from ditto_platform.foundation.concurrency.filelock import (
    FileLockManager,
    LockAcquisitionError,
)
from ditto_platform.foundation.observability.logging import failure_detail
from ditto_platform.foundation.util.io import atomic_bytes_write
from ditto_platform.services.notification.config import NotificationSettings
from ditto_platform.services.notification.template import TemplateEngine
from prefect.runtime import flow_run
from pydantic import BaseModel

from ditto_apps.close_events import close_event_scope
from ditto_apps.config.runtime import configured_config_root, configured_state_root
from ditto_apps.jobs.close_mail import notify_close_session, read_close_mail
from ditto_apps.models.close_session import (
    CloseAdjustmentReceipt,
    CloseDatasetEvidence,
    CloseDeadlineReceipt,
    CloseFactorReceipt,
    CloseMailEvent,
    CloseMarginEvidence,
    ClosePublicationReceipt,
    CloseReadinessResponse,
    CloseReleaseReference,
    CloseReleaseVerification,
    CloseScheduleEvidence,
)
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.adjustment_reconciliation import (
    reconcile_close_adjustment,
)
from ditto_apps.registry.contexts.canonical_recovery import (
    CloseReleaseVerifications,
    latest_close_release,
)
from ditto_apps.registry.contexts.ingestion import (
    CloseReceiptContext,
    build_eod_readiness_verifier,
    close_operations_root,
    publish_close_history,
    read_actionable_close_ingest_failures,
    read_close_margin,
    repair_missing_close_inputs,
    resolve_previous_close,
)
from ditto_apps.registry.contexts.materialization import create_materialization_bundle

_SHANGHAI = ZoneInfo("Asia/Shanghai")


class CloseScope(StrEnum):
    """The scopes of the nightly close publication."""

    A_SHARE = FULL_A_SHARE_HISTORY
    ETF = CLOSE_ETF_HISTORY


_CLOSE_SCOPES = tuple(CloseScope)


class CloseEvidenceError(ValueError):
    """The evidence file for a business day could not be read."""


class CloseSessionEvidence:
    """Persist the current outcome and the original cutoff observations."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @contextmanager
    def lock(
        self, day: date, *, lane: str = "publish", timeout: float = 30.0
    ) -> Iterator[None]:
        """Serialize repeat wakeups and preserve the first completed receipt."""
        with FileLockManager(self.root / "locks").acquire(
            f"{day.isoformat()}-{lane}", timeout=timeout
        ):
            yield

    def _read_evidence[M: BaseModel](self, path: Path, model: type[M]) -> M:
        try:
            return model.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            raise
        except (OSError, ValueError) as exc:
            raise CloseEvidenceError(
                f"CLOSE_EVIDENCE_INVALID {path.relative_to(self.root)}: {exc}"
            ) from exc

    def read(self, day: date) -> ClosePublicationReceipt | None:
        """Read the most recent outcome for the original business day."""
        path = self.root / f"{day.isoformat()}.json"
        try:
            receipt = self._read_evidence(path, ClosePublicationReceipt)
        except FileNotFoundError:
            return None
        if receipt.trade_date != day:
            raise CloseEvidenceError(
                f"CLOSE_EVIDENCE_INVALID {path.name}: "
                + f"recorded date {receipt.trade_date}"
            )
        return receipt

    def write(self, receipt: ClosePublicationReceipt) -> None:
        """Atomically replace the current receipt."""
        atomic_bytes_write(
            receipt.model_dump_json().encode(),
            self.root / f"{receipt.trade_date.isoformat()}.json",
        )

    def archive_publication(self, receipt: ClosePublicationReceipt) -> None:
        """Retain the superseded receipt and its original observation."""
        content = receipt.model_dump_json().encode()
        path = (
            self.root
            / "publications"
            / receipt.trade_date.isoformat()
            / f"{sha256(content).hexdigest()}.json"
        )
        if not path.exists():
            atomic_bytes_write(content, path)

    def publications(self, day: date) -> list[ClosePublicationReceipt]:
        """Read superseded publication and invalidation receipts."""
        directory = self.root / "publications" / day.isoformat()
        return sorted(
            (
                self._read_evidence(path, ClosePublicationReceipt)
                for path in sorted(directory.glob("*.json"))
            ),
            key=lambda item: item.checked_at,
        )

    def record_publication(
        self, prior: ClosePublicationReceipt | None, receipt: ClosePublicationReceipt
    ) -> ClosePublicationReceipt:
        """Archive transitions and keep the original time of a repeated failure."""
        if prior == receipt:
            return receipt
        if (
            prior is not None
            and (prior.data_version_id or prior.etf_data_version_id)
            and (
                prior.status != receipt.status
                or prior.data_version_id != receipt.data_version_id
                or prior.etf_data_version_id != receipt.etf_data_version_id
                or prior.published_at != receipt.published_at
                or prior.etf_published_at != receipt.etf_published_at
                or prior.scope_issues != receipt.scope_issues
                or prior.scope_issue_details != receipt.scope_issue_details
            )
        ):
            self.archive_publication(prior)
        elif prior is not None and prior.invalidated_at and prior.scope_issues:
            receipt = receipt.model_copy(update={"checked_at": prior.checked_at})
        if prior != receipt:
            self.write(receipt)
        return receipt

    def adjustments(self, day: date) -> list[CloseAdjustmentReceipt]:
        """Read completed observations for the original business day in time order."""
        directory = self.root / "adjustments" / day.isoformat()
        return sorted(
            (
                self._read_evidence(path, CloseAdjustmentReceipt)
                for path in directory.glob("*.json")
            ),
            key=lambda item: item.completed_at,
        )

    def record_adjustment(
        self, receipt: CloseAdjustmentReceipt, *, attempt_id: str | None = None
    ) -> CloseAdjustmentReceipt:
        """Append one result per input and rule, retaining later evidence separately."""
        identity = receipt.model_dump(
            mode="json", exclude={"completed_at", "primary_cutoff"}
        )
        if receipt.fuyao_observed_at is None and attempt_id is not None:
            identity["attempt_id"] = attempt_id
        digest = sha256(orjson.dumps(identity, option=orjson.OPT_SORT_KEYS)).hexdigest()
        day = receipt.trade_date
        path = self.root / "adjustments" / day.isoformat() / f"{digest}.json"
        with self.lock(day, lane="adjustments"):
            if path.exists():
                return CloseAdjustmentReceipt.model_validate_json(path.read_bytes())
            atomic_bytes_write(receipt.model_dump_json().encode(), path)
        return receipt

    def _recovery_path(self, day: date) -> Path:
        return self.root / "recovery-errors" / f"{day.isoformat()}.json"

    def _read_recovery_error(self, day: date) -> ClosePublicationReceipt | None:
        try:
            return self._read_evidence(
                self._recovery_path(day), ClosePublicationReceipt
            )
        except FileNotFoundError:
            return None

    def record_recovery_error(
        self, day: date, error: Exception, *, phase: str = "read_evidence"
    ) -> ClosePublicationReceipt:
        """Keep the diagnostic for this day even if its receipt cannot be persisted."""
        reason = (
            str(error)
            if isinstance(error, CloseEvidenceError)
            else f"CLOSE_RECOVERY_ERROR {phase} {type(error).__name__}"
        )
        report = ClosePublicationReceipt(
            trade_date=day,
            checked_at=datetime.now(UTC),
            status="blocked",
            reason=reason,
        )
        path = self._recovery_path(day)
        try:
            with self.lock(day, lane="recovery"):
                try:
                    prior = self._read_recovery_error(day)
                except CloseEvidenceError:
                    prior = None
                if (
                    prior is not None
                    and prior.recovered_at is None
                    and prior.reason == reason
                ):
                    return prior
                if prior is None or prior.recovered_at is not None:
                    atomic_bytes_write(report.model_dump_json().encode(), path)
        except (OSError, LockAcquisitionError) as write_error:
            reason = (
                f"{reason} | CLOSE_RECOVERY_RECEIPT_WRITE_FAILED "
                f"{type(write_error).__name__}"
            )
            logger.error(
                "Close recovery receipt write failed", trade_date=day, reason=reason
            )
            return report.model_copy(update={"reason": reason})
        if not isinstance(error, CloseEvidenceError):
            logger.error("Close recovery session failed", trade_date=day, reason=reason)
        else:
            logger.warning(
                "Close recovery evidence invalid", trade_date=day, reason=reason
            )
        return report

    def resolve_recovery_error(self, day: date) -> None:
        """Keep the diagnostic with its resolution after the day can be processed."""
        path = self._recovery_path(day)
        if not path.exists():
            return
        with self.lock(day, lane="recovery"):
            prior = self._read_recovery_error(day)
            if prior is not None and prior.recovered_at is None:
                resolved = prior.model_copy(update={"recovered_at": datetime.now(UTC)})
                atomic_bytes_write(resolved.model_dump_json().encode(), path)

    def _evidence_days(self, paths: Iterator[Path]) -> Iterator[date]:
        for path in paths:
            try:
                yield date.fromisoformat(path.stem)
            except ValueError:
                logger.warning(
                    "Close evidence date is invalid",
                    path=str(path.relative_to(self.root)),
                )

    def recheck_publications_before(
        self, target: date, *, start: date = date.min
    ) -> None:
        """Discover older bad releases before scanning the durable repair queue."""
        for day in sorted(self._evidence_days(self.root.glob("????-??-??.json"))):
            if not start <= day < target:
                continue
            try:
                with self.lock(day, timeout=0):
                    prior = self.read(day)
                    if prior is not None and prior.status == "published":
                        self.record_publication(prior, _recheck_publication(prior))
            except LockAcquisitionError:
                # The active publisher owns qualification for this business day.
                continue
            except Exception as error:
                self.record_recovery_error(day, error, phase="recheck_publication")

    def open_days(self, through: date, *, start: date = date.min) -> tuple[date, ...]:
        """List unresolved or damaged targets through the repair window."""
        days = {
            *self._evidence_days(self.root.glob("????-??-??.json")),
            *self._evidence_days((self.root / "deadlines").glob("????-??-??")),
            *self._evidence_days((self.root / "publications").glob("????-??-??")),
            *self._evidence_days((self.root / "schedule").glob("????-??-??.json")),
            *self._evidence_days(
                (self.root / "recovery-errors").glob("????-??-??.json")
            ),
        }
        return tuple(
            day
            for day in sorted(days)
            if start <= day <= through and self._day_needs_followup(day)
        )

    def _day_needs_followup(self, day: date) -> bool:
        try:
            receipt = self.read(day)
            diagnostic = self._read_recovery_error(day)
            cutoffs = self.read_cutoffs(day)
            schedule = self.read_schedule(day)
            self.publications(day)
        except Exception as error:
            self.record_recovery_error(day, error)
            return True
        return (
            (receipt is not None and close_needs_followup(receipt))
            or (
                schedule is not None
                and schedule.missed_at is not None
                and receipt is None
            )
            or (diagnostic is not None and diagnostic.recovered_at is None)
            or any(
                close_needs_followup(cutoff.publication)
                and (
                    receipt is None
                    or (
                        cutoff.publication.scope_issues
                        and cutoff.publication.invalidated_at is not None
                        and cutoff.publication.invalidated_at > receipt.checked_at
                    )
                )
                for cutoff in cutoffs
            )
        )

    def read_schedule(self, day: date) -> CloseScheduleEvidence | None:
        """Read the latest host observation for the original business day."""
        path = self.root / "schedule" / f"{day.isoformat()}.json"
        try:
            outcome = self._read_evidence(path, CloseScheduleEvidence)
        except FileNotFoundError:
            return None
        if outcome.scheduled_at.astimezone(_SHANGHAI).date() != day:
            raise CloseEvidenceError(
                f"CLOSE_EVIDENCE_INVALID {path.name}: wrong session"
            )
        return outcome

    def record_schedule(self, day: date, outcome: CloseScheduleEvidence) -> None:
        """Preserve the first missed time and original run across recovery polls."""
        prior = self.read_schedule(day)
        if prior is not None:
            outcome = outcome.model_copy(
                update={
                    "missed_at": prior.missed_at or outcome.missed_at,
                    "original_flow_run_id": prior.original_flow_run_id
                    or outcome.original_flow_run_id,
                    "initial_issues": prior.initial_issues
                    or prior.issues
                    or outcome.initial_issues
                    or outcome.issues,
                }
            )
        elif not outcome.initial_issues:
            outcome = outcome.model_copy(update={"initial_issues": outcome.issues})
        path = self.root / "schedule" / f"{day.isoformat()}.json"
        atomic_bytes_write(outcome.model_dump_json().encode(), path)

    def read_cutoffs(self, day: date) -> list[CloseDeadlineReceipt]:
        """Return the initial outcome of each scheduled checkpoint."""
        directory = self.root / "deadlines" / day.isoformat()
        return [
            self._read_cutoff(day, path) for path in sorted(directory.glob("*.json"))
        ]

    def _read_cutoff(self, day: date, path: Path) -> CloseDeadlineReceipt:
        cutoff = self._read_evidence(path, CloseDeadlineReceipt)
        if cutoff.publication.trade_date != day:
            raise CloseEvidenceError(
                f"CLOSE_EVIDENCE_INVALID {path.relative_to(self.root)}: "
                + f"recorded date {cutoff.publication.trade_date}"
            )
        return cutoff

    def record_cutoff(
        self,
        report: ClosePublicationReceipt,
        scheduled: datetime,
        checked: datetime,
        missing: tuple[str, ...],
        *,
        first_verified_at: datetime | None = None,
        scope_verified_at: dict[str, datetime] | None = None,
    ) -> CloseDeadlineReceipt:
        """Keep and return the first observation of a scheduled checkpoint."""
        filename = f"{scheduled.date().isoformat()}-{scheduled:%H%M}.json"
        path = self.root / "deadlines" / report.trade_date.isoformat() / filename
        if path.exists():
            return self._read_cutoff(report.trade_date, path)
        status = "open_at_check"
        if report.status == "skipped":
            status = "closed"
        elif not close_needs_followup(report):
            ready_at = (
                report.factors_checked_at or report.checked_at
                if report.factor_status == "complete"
                else report.checked_at
            )
            times = tuple(
                completed
                for completed in (
                    report.published_at,
                    report.etf_published_at,
                    first_verified_at,
                    report.factors_checked_at
                    if report.factor_status == "complete"
                    else None,
                    report.recovered_at
                    if report.invalidated_at and report.invalidated_at <= scheduled
                    else None,
                )
                if completed is not None
            )
            if any(completed > scheduled for completed in times):
                status = "published_after_deadline"
            elif (
                report.published_at
                and report.etf_published_at
                and first_verified_at is not None
                and ready_at <= scheduled
            ):
                status = "ready_by_deadline"
            else:
                status = "unknown_at_deadline"
        observation = CloseDeadlineReceipt(
            scheduled_at=scheduled,
            checked_at=checked,
            status=status,
            publication=report,
            missing=missing,
            scope_status=_scope_cutoff_status(report, scheduled, scope_verified_at)
            if scope_verified_at is not None
            else {},
            adjustment_reconciliation=next(
                (
                    item
                    for item in reversed(self.adjustments(report.trade_date))
                    if item.completed_at <= scheduled
                ),
                None,
            ),
        )
        atomic_bytes_write(observation.model_dump_json().encode(), path)
        return observation


def close_publication_enabled() -> bool:
    """The consolidated production entrypoints require explicit deployment opt-in."""
    return os.getenv("DITTO_PUBLISH_A_SHARE_HISTORY", "").lower() in {"1", "true"}


@contextmanager
def nightly_close_guard(day: date) -> Iterator[bool]:
    """Keep the overnight fallback from racing the active close chain for one date."""
    container = make_app_container()
    try:
        store = CloseSessionEvidence(close_operations_root(container))
    finally:
        container.close()
    with ExitStack() as stack:
        try:
            stack.enter_context(store.lock(day, lane="nightly", timeout=0))
        except LockAcquisitionError:
            yield False
        else:
            yield True


def run_close_session(
    day: date,
    *,
    scheduled_cutoff: datetime | None = None,
    repair_attempts: int | None = None,
    reconcile_publication: bool = False,
) -> ClosePublicationReceipt:
    """Consume completed receipts and run the existing publisher when qualified."""
    root = configured_state_root()
    context = close_event_scope(root / "logs") if root is not None else nullcontext()
    with (
        context,
        logger.contextualize(
            flow_run_id=flow_run.id,
            trade_date=day.isoformat(),
            scheduled_cutoff=scheduled_cutoff.isoformat() if scheduled_cutoff else None,
        ),
    ):
        started = perf_counter()
        logger.info(
            "Close publication entered",
            event="close_publication_start",
            process_peak_rss_bytes=peak_rss_bytes(),
        )
        try:
            receipt = _run_close_session(
                day, scheduled_cutoff, repair_attempts, reconcile_publication
            )
        except Exception as exc:
            # Long enough to hold both sides of a schema mismatch.
            detail = failure_detail(exc, limit=4000)
            # The first line goes in as an argument: loguru formats a message that
            # carries extras, and exception text is full of braces.
            logger.warning(
                "Close publication failed: {}",
                detail.partition(chr(10))[0],
                event="close_publication_outcome",
                outcome="error",
                failure_type=type(exc).__name__,
                failure_detail=detail,
                process_peak_rss_bytes=peak_rss_bytes(),
                duration_seconds=perf_counter() - started,
            )
            raise
        logger.info(
            "Close publication outcome",
            event="close_publication_outcome",
            outcome=receipt.status,
            process_peak_rss_bytes=peak_rss_bytes(),
            duration_seconds=perf_counter() - started,
        )
        return receipt


def _run_close_session(
    day: date,
    scheduled_cutoff: datetime | None,
    repair_attempts: int | None,
    reconcile_publication: bool,
) -> ClosePublicationReceipt:
    container = make_app_container()
    try:
        store = CloseSessionEvidence(close_operations_root(container))
        if scheduled_cutoff is not None:
            return _check_close_deadline(container, store, day, scheduled_cutoff)
        try:
            with store.lock(day):
                return _run_locked_close(
                    container,
                    store,
                    day,
                    repair_attempts,
                    reconcile_publication=reconcile_publication,
                )
        except LockAcquisitionError:
            prior = store.read(day)
            if prior is not None:
                return _recheck_publication(prior)
            return ClosePublicationReceipt(
                trade_date=day,
                checked_at=datetime.now(UTC),
                status="waiting",
                reason="PUBLICATION_IN_PROGRESS",
            )
    finally:
        container.close()


def _registered_publication(
    verifications: CloseReleaseVerifications,
    day: date,
    prior: ClosePublicationReceipt | None,
) -> ClosePublicationReceipt | None:
    """Project committed scope identities even if the process exited after commit."""
    registrations = verifications.registrations(day)
    if not registrations:
        return prior
    existing = prior or ClosePublicationReceipt(
        trade_date=day, checked_at=datetime.now(UTC), status="waiting"
    )
    fields = {
        "data_version_id": existing.data_version_id,
        "published_at": existing.published_at,
        "etf_data_version_id": existing.etf_data_version_id,
        "etf_published_at": existing.etf_published_at,
    }
    for scope, (version_field, time_field) in (
        (FULL_A_SHARE_HISTORY, ("data_version_id", "published_at")),
        (CLOSE_ETF_HISTORY, ("etf_data_version_id", "etf_published_at")),
    ):
        if registration := registrations.get(scope):
            if (
                registration.registered_at is not None
                or fields[version_field] != registration.version_id
            ):
                fields[time_field] = registration.registered_at
            fields[version_field] = registration.version_id
    if prior is not None and prior.model_dump(include=set(fields)) == fields:
        return prior
    reset_factors = fields["data_version_id"] != existing.data_version_id
    base = (
        ClosePublicationReceipt(
            trade_date=day,
            checked_at=datetime.now(UTC),
            status="published",
            invalidated_at=existing.invalidated_at,
        )
        if reset_factors
        else existing
    )
    return base.model_copy(
        update={
            **fields,
            "checked_at": datetime.now(UTC),
            "status": "published",
            "reason": None,
        }
    )


def _observe_committed_publication(
    container: Container,
    store: CloseSessionEvidence,
    day: date,
    *,
    scopes: tuple[CloseScope, ...] = _CLOSE_SCOPES,
) -> tuple[ClosePublicationReceipt | None, CloseVerificationOutcome]:
    original = store.read(day)
    verifications = CloseReleaseVerifications.from_container(container, store.root)
    candidate = _registered_publication(verifications, day, original)
    if candidate is None:
        return None, CloseVerificationOutcome(
            day,
            scopes,
            {},
            dict.fromkeys((scope.value for scope in scopes), "SCOPE_RECEIPT_MISSING"),
            {},
        )
    observed, outcome = _record_release_verifications(
        verifications, candidate, scopes=scopes, force=True, original=original
    )
    if observed.scope_issues and candidate is not original and not outcome.scope_issues:
        observed = observed.model_copy(
            update={"invalidated_at": candidate.invalidated_at}
        )
    if original is not None and original.scope_issues and not observed.scope_issues:
        observed = observed.model_copy(
            update={"recovered_at": observed.recovered_at or datetime.now(UTC)}
        )
    recorded = store.record_publication(original, observed)
    return _advance_workstation_baseline(
        container, store, recorded, verifications=verifications
    ), outcome


def _advance_workstation_baseline(
    container: Container,
    store: CloseSessionEvidence,
    recorded: ClosePublicationReceipt,
    *,
    verifications: CloseReleaseVerifications | None = None,
) -> ClosePublicationReceipt:
    if _stale_code_identity() is not None:
        return recorded
    issue = None
    try:
        if verifications is None:
            verifications = CloseReleaseVerifications.from_container(
                container, store.root
            )
        if verifications.has_active_baseline():
            invalidated = frozenset(
                version
                for scope, version in (
                    (FULL_A_SHARE_HISTORY, recorded.data_version_id),
                    (CLOSE_ETF_HISTORY, recorded.etf_data_version_id),
                )
                if version
                and (recorded.scope_issues or {}).get(scope) == "VERSION_UNAVAILABLE"
            )
            container.get(WorkstationBaselineService).advance(
                _published_versions(recorded),
                day=recorded.trade_date,
                invalidated=invalidated,
            )
    except (AppError, OSError, ValueError) as error:
        issue = type(error).__name__
        logger.warning(
            "Workstation baseline advancement pending",
            trade_date=recorded.trade_date.isoformat(),
            reason=str(error),
        )
    if issue != recorded.workstation_baseline_issue:
        recorded = store.record_publication(
            recorded, recorded.model_copy(update={"workstation_baseline_issue": issue})
        )
    return recorded


def _check_close_deadline(
    container: Container, store: CloseSessionEvidence, day: date, scheduled: datetime
) -> ClosePublicationReceipt:
    with store.lock(day, lane="notice"):
        report = build_eod_readiness_verifier(container).verify(
            trade_date=day, retry=False
        )
        try:
            with store.lock(day, timeout=0):
                observed, _ = _observe_committed_publication(container, store, day)
        except LockAcquisitionError:
            prior = store.read(day)
            observed = _recheck_publication(prior) if prior is not None else None
        if observed is None:
            observed = ClosePublicationReceipt(
                trade_date=day,
                checked_at=report.checked_at,
                status="skipped" if report.status == "skipped" else "waiting",
            )
        first = _first_scope_verification(container, store, observed, scheduled)
        cutoff = store.record_cutoff(
            observed,
            scheduled,
            report.checked_at,
            report.missing,
            first_verified_at=max(first.values())
            if len(first) == len(_CLOSE_SCOPES)
            else None,
            scope_verified_at=first,
        )
        if cutoff.status in {
            "open_at_check",
            "published_after_deadline",
        } and close_needs_followup(observed):
            gaps = _current_close_alert_gaps(
                observed
            ) + read_actionable_close_ingest_failures(container, day, report.missing)
            if gaps:
                _notify(container, store, day, "overdue", gaps)
        return observed


def _current_close_alert_gaps(receipt: ClosePublicationReceipt) -> tuple[str, ...]:
    labels = {FULL_A_SHARE_HISTORY: "A 股", CLOSE_ETF_HISTORY: "ETF"}
    details = receipt.scope_issue_details or {}
    gaps = tuple(
        f"{labels[scope]} · {details.get(scope, reason)}"
        for scope, reason in (receipt.scope_issues or {}).items()
        if scope in labels
        and reason not in {"REQUIRED_INPUTS_PENDING", "SCOPE_RECEIPT_MISSING"}
    )
    if receipt.status == "blocked" and not receipt.scope_issues and receipt.reason:
        gaps += (receipt.reason,)
    if receipt.factor_status == "blocked":
        gaps += (f"因子 · {receipt.reason or 'FACTOR_OUTPUT_MISSING'}",)
    return gaps


def _first_scope_verification(
    container: Container,
    store: CloseSessionEvidence,
    receipt: ClosePublicationReceipt,
    scheduled: datetime,
) -> dict[str, datetime]:
    published_at = {
        FULL_A_SHARE_HISTORY: receipt.published_at,
        CLOSE_ETF_HISTORY: receipt.etf_published_at,
    }
    first: dict[str, datetime] = {}
    verifications = CloseReleaseVerifications.from_container(container, store.root)
    history = store.publications(receipt.trade_date) if receipt.invalidated_at else []
    for scope, version in _published_versions(receipt).items():
        try:
            proof = verifications.read_first(version, scope)
        except (ValueError, OSError):
            continue
        registered_at = published_at[scope]
        if proof.trade_date == receipt.trade_date and (
            registered_at is None or proof.verified_at >= registered_at
        ):
            available = _scope_verification_after_invalidation(
                scope, version, proof.verified_at, scheduled, [*history, receipt]
            )
            if available is not None:
                first[scope] = available
    return first


def _scope_verification_after_invalidation(
    scope: str,
    version: str,
    first: datetime,
    scheduled: datetime,
    receipts: list[ClosePublicationReceipt],
) -> datetime | None:
    """Use the earliest retained recovery for that exact scope and version."""
    affected = [
        fact
        for fact in receipts
        if scope in (fact.scope_issues or {})
        and (
            fact.data_version_id
            if scope == FULL_A_SHARE_HISTORY
            else fact.etf_data_version_id
        )
        == version
    ]
    invalidated = max(
        (fact.checked_at for fact in affected if fact.checked_at <= scheduled),
        default=None,
    )
    if invalidated is None:
        # A later check may have overwritten the initial scope observation.
        # The shared invalidation time leaves the scope's recovery time uncertain.
        if any(
            fact.invalidated_at and fact.invalidated_at <= scheduled
            for fact in affected
        ):
            return None
        return first
    return min(
        (
            max(first, fact.recovered_at or fact.checked_at)
            for fact in receipts
            if fact.checked_at > invalidated
            and _published_versions(fact).get(scope) == version
        ),
        default=None,
    )


def _scope_cutoff_status(
    report: ClosePublicationReceipt, scheduled: datetime, first: dict[str, datetime]
) -> dict[str, str]:
    usable = _published_versions(report)
    result: dict[str, str] = {}
    for scope, registered in (
        (FULL_A_SHARE_HISTORY, report.published_at),
        (CLOSE_ETF_HISTORY, report.etf_published_at),
    ):
        verified = first.get(scope)
        if report.status == "skipped":
            result[scope] = "closed"
        elif scope not in usable:
            result[scope] = "open_at_check"
        elif registered is None or verified is None:
            result[scope] = "unknown_at_deadline"
        elif max(registered, verified) > scheduled:
            result[scope] = "published_after_deadline"
        else:
            result[scope] = "ready_by_deadline"
    return result


# 运行时代码所在的检出路径：其下有未提交改动时，发布身份就说不清了。
_RUNTIME_SOURCE_PATHS = (":(glob)packages/*/src/**", "apps/backend/src")


def _stale_code_identity() -> str | None:
    """收盘版本只能由与检出同身份的进程发布；身份滞后于检出时说明原因。"""
    # shortcut: 树在发布时核对而不是在导入时，夜间窗口内在主检出改了又还原的运行时代码
    # 看不到；主检出经常在这个窗口被编辑时，升级为导入时记下树的状态。
    identity = os.getenv("DITTO_RESEARCH_CODE_VERSION")
    root = configured_config_root()
    if not identity or root is None or not (root / ".git").exists():
        return None
    try:
        head = _git(root, "rev-parse", "HEAD")
        dirty = _git(
            root,
            "status",
            "--porcelain",
            "--untracked-files=all",
            "--",
            *_RUNTIME_SOURCE_PATHS,
        )
    except RuntimeError as error:
        # 核对不了就不放行，但要落回执：逃出去的异常只会留下上一条回执的原因。
        return f"code identity cannot be verified against {root}: {error}"
    if head != identity:
        return (
            f"code identity {identity} predates checkout HEAD {head};"
            " restart the process that holds it"
        )
    if dirty:
        return "checkout has uncommitted runtime sources; commit or revert them first"
    return None


def _git(root: Path, *arguments: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git executable is required to verify the code identity")
    completed = subprocess.run(  # noqa: S603 - resolved git executable, read-only query
        (git, "-C", str(root), *arguments),
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip()[:200]
        raise RuntimeError(f"git {arguments[0]} failed: {detail}")
    return completed.stdout.strip()


def _run_locked_close(
    container: Container,
    store: CloseSessionEvidence,
    day: date,
    repair_attempts: int | None,
    *,
    reconcile_publication: bool,
) -> ClosePublicationReceipt:
    verifier = build_eod_readiness_verifier(container)
    report = verifier.verify(trade_date=day, retry=False)
    prior, _ = _observe_committed_publication(container, store, day)
    qualified = _published_versions(prior) if prior is not None else {}
    if repair_attempts is not None and len(qualified) != len(_CLOSE_SCOPES):
        release = (
            _read_release_reference(store) if report.calendar_status == "open" else None
        )
        if repair_missing_close_inputs(
            container,
            report,
            repair_attempts,
            release.through if release else None,
            etf_limits_pending=(
                CLOSE_ETF_HISTORY not in qualified
                and (prior is None or prior.etf_data_version_id is None)
            ),
            **({"stock_current": True} if FULL_A_SHARE_HISTORY in qualified else {}),
        ):
            report = verifier.verify(trade_date=day, retry=False)
    if repair_attempts is not None:
        _reconcile_after_repair(container, store, day)
        prior = _recover_published_etf_limits(
            container, store, report, prior, repair_attempts
        )
    receipt = _advance_session(
        container, store, report, prior, reconcile_publication=reconcile_publication
    )
    receipt = store.record_publication(store.read(day), receipt)
    if (
        prior is None
        and not _published_versions(receipt)
        and report.calendar_status == "open"
        and report.checked_at >= datetime.combine(day, time(15), _SHANGHAI)
    ):
        receipt = _advance_workstation_baseline(container, store, receipt)
    if FULL_A_SHARE_HISTORY in _published_versions(
        receipt
    ) and receipt.factor_status in {
        "waiting",
        "blocked",
    }:
        # 因子产物的清单盖的是进程的代码身份：身份滞后时不物化，留给重启后的进程。
        stale = _stale_code_identity()
        receipt = (
            receipt.model_copy(update={"reason": stale})
            if stale is not None
            else _finish_factors(receipt)
        )
        store.write(receipt)

    if not close_needs_followup(receipt):
        with store.lock(day, lane="notice"):
            overdue = read_close_mail(store.root, day, "overdue")
            if overdue is not None and overdue.status == "smtp_accepted":
                _notify(container, store, day, "recovered", ())
    return receipt


def _recover_published_etf_limits(
    container: Container,
    store: CloseSessionEvidence,
    report: EodReadinessReport,
    prior: ClosePublicationReceipt | None,
    max_attempts: int,
) -> ClosePublicationReceipt | None:
    if (
        prior is None
        or CLOSE_ETF_HISTORY not in _published_versions(prior)
        or report.calendar_status != "open"
        or _stale_code_identity() is not None
    ):
        return prior
    day = report.trade_date
    try:
        publisher = container.get(PublishCloseHistory)
        if not publisher.etf_native_limits_pending(day):
            return prior
        if not publisher.can_refresh_etf_native_limits(day):
            if not repair_missing_close_inputs(
                container,
                report,
                max_attempts,
                stock_current=True,
                etf_limits_pending=True,
            ):
                return prior
            if not container.get(PublishCloseHistory).can_refresh_etf_native_limits(
                day
            ):
                return prior
        publish_close_history(day.isoformat(), scope_key=CloseScope.ETF)
        observed, _ = _observe_committed_publication(
            container, store, day, scopes=(CloseScope.ETF,)
        )
    except (AppError, OSError, ValueError) as error:
        logger.warning(
            "ETF native limit recovery pending",
            trade_date=day.isoformat(),
            reason=str(error),
        )
        return prior
    return observed or prior


def _reconcile_after_repair(
    container: Container, store: CloseSessionEvidence, day: date
) -> None:
    """Recheck repaired main-source inputs against the original Fuyao observation."""
    try:
        observations = store.adjustments(day)
        if not observations:
            return
        prior = observations[-1]
        if (
            prior.status not in {"partial", "pending"}
            or prior.fuyao_sha256 is None
            or prior.fuyao_observed_at is None
        ):
            return
        repaired = reconcile_close_adjustment(
            container,
            day,
            {
                "status": "success",
                "sha256": prior.fuyao_sha256,
                "observed_at": prior.fuyao_observed_at.isoformat(),
            },
        )
        store.record_adjustment(repaired)
    except Exception:
        logger.exception(
            "Close adjustment follow-up unavailable",
            event="close_adjustment_followup_failed",
            trade_date=day.isoformat(),
        )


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


def close_needs_followup(receipt: ClosePublicationReceipt) -> bool:
    """Return whether the data release or its registered factors remain open."""
    return (
        receipt.workstation_baseline_issue is not None
        or receipt.status in {"waiting", "blocked"}
        or (
            receipt.status == "published"
            and receipt.factor_status in {"waiting", "blocked"}
        )
    )


def _advance_session(
    container: Container,
    store: CloseSessionEvidence,
    report: EodReadinessReport,
    prior: ClosePublicationReceipt | None,
    *,
    reconcile_publication: bool,
) -> ClosePublicationReceipt:
    now = datetime.now(UTC)
    day = report.trade_date
    receipt = prior or ClosePublicationReceipt(
        trade_date=day,
        checked_at=now,
        status="skipped" if report.status == "skipped" else "waiting",
        reason=None if report.status == "skipped" else "REQUIRED_INPUTS_PENDING",
    )
    if report.status == "skipped" and not (
        receipt.data_version_id or receipt.etf_data_version_id
    ):
        return (
            receipt
            if receipt.status == "skipped"
            else ClosePublicationReceipt(
                trade_date=day, checked_at=now, status="skipped"
            )
        )
    if report.calendar_status != "open" or now < datetime.combine(
        day, time(15), _SHANGHAI
    ):
        return receipt

    known = {
        CloseScope.A_SHARE: receipt.data_version_id,
        CloseScope.ETF: receipt.etf_data_version_id,
    }
    qualified = _published_versions(receipt)
    pending = tuple(
        scope
        for scope in _CLOSE_SCOPES
        if scope not in qualified and (known[scope] is None or reconcile_publication)
    )
    if not pending:
        return receipt
    if stale := _stale_code_identity():
        return receipt.model_copy(
            update={"checked_at": now, "status": "blocked", "reason": stale}
        )
    errors: dict[str, tuple[str, str]] = {}
    for scope in pending:
        missing = _required_scope_gaps(scope, report)
        if missing:
            errors[scope] = ("REQUIRED_INPUTS_PENDING", ", ".join(missing))
            continue
        try:
            published = publish_close_history(day.isoformat(), scope_key=scope)
        except (AppError, ValueError, OSError) as error:
            waiting_for_input = (
                isinstance(error, AppError)
                and error.details.get("close_inputs_pending") is True
            )
            code = (
                "REQUIRED_INPUTS_PENDING"
                if waiting_for_input
                else "SCOPE_PUBLICATION_BLOCKED"
            )
            errors[scope] = (code, str(error))
            continue
        if published:
            observed, _ = _observe_committed_publication(
                container, store, day, scopes=(scope,)
            )
            receipt = observed or receipt
    if not errors:
        return receipt
    issues = {
        **(receipt.scope_issues or {}),
        **{scope: error[0] for scope, error in errors.items()},
    }
    details = {
        **(receipt.scope_issue_details or {}),
        **{scope: error[1] for scope, error in errors.items()},
    }
    return receipt.model_copy(
        update={
            "checked_at": datetime.now(UTC),
            "status": "waiting"
            if not (receipt.data_version_id or receipt.etf_data_version_id)
            and all(code == "REQUIRED_INPUTS_PENDING" for code, _ in errors.values())
            else "blocked",
            "reason": next(iter(errors.values()))[1],
            "scope_issues": issues,
            "scope_issue_details": details,
        }
    )


def _required_scope_gaps(
    scope: CloseScope, report: EodReadinessReport
) -> tuple[str, ...]:
    if scope is CloseScope.A_SHARE:
        return report.missing
    if report.status == "ready" or any(
        item.dataset == "index_daily" and item.ready for item in report.datasets
    ):
        return ()
    return ("index_daily",)


def _finish_factors(receipt: ClosePublicationReceipt) -> ClosePublicationReceipt:
    if receipt.data_version_id is None:
        raise ValueError("close factor input requires an exact publication")
    started = perf_counter()
    try:
        with create_materialization_bundle() as bundle:
            outputs = bundle.materialization_service.materialize_close_session(
                trade_date=receipt.trade_date.isoformat(),
                data_version_id=receipt.data_version_id,
                scope_key=FULL_A_SHARE_HISTORY,
            )
    except (AppError, ValueError, OSError) as error:
        return receipt.model_copy(
            update={
                "factor_status": "blocked",
                "reason": str(error),
                "factor_seconds": perf_counter() - started,
            }
        )
    expected = len(outputs)
    completed = sum(output.qualified for output in outputs)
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
            "factor_outputs": tuple(
                CloseFactorReceipt(**asdict(output)) for output in outputs
            ),
            "factors_checked_at": datetime.now(UTC),
            "factor_seconds": perf_counter() - started,
            "reason": "FACTOR_OUTPUT_MISSING"
            if status == "blocked"
            else receipt.reason
            if receipt.scope_issues
            else None,
        }
    )


def resume_close_sessions(
    scheduled_day: str,
    *,
    max_attempts: int,
    required_start: date,
    budget_deadline: float | None = None,
    current_only: bool = False,
) -> list[dict[str, object]]:
    """Recheck outstanding original days within the nightly repair window."""
    container = make_app_container()
    try:
        target = resolve_previous_close(container, date.fromisoformat(scheduled_day))
        store = CloseSessionEvidence(close_operations_root(container))
        if current_only:
            days = [target] if required_start <= target else []
        else:
            store.recheck_publications_before(target, start=required_start)
            days = _close_recovery_days(container, store, target, start=required_start)
    finally:
        container.close()
    results: list[dict[str, object]] = []
    for day in days:
        if budget_deadline is not None and perf_counter() >= budget_deadline:
            results.append(
                {
                    "trade_date": day.isoformat(),
                    "status": "waiting",
                    "reason": "CLOSE_REPAIR_BUDGET_DEFERRED",
                }
            )
            continue
        results.append(
            _close_recovery_outcome(
                store,
                day,
                partial(_run_nightly_repair, day, max_attempts),
                isolate_unexpected=True,
            )
        )
    return results


def _close_recovery_days(
    container: Container,
    store: CloseSessionEvidence,
    target: date,
    *,
    start: date = date.min,
) -> list[date]:
    verifications = CloseReleaseVerifications.from_container(container, store.root)
    missing = {
        day
        for day in verifications.registered_days(target)
        if start <= day and not (store.root / f"{day.isoformat()}.json").is_file()
    }
    return sorted(
        {target, *store.open_days(through=target, start=start), *missing}, reverse=True
    )


def _run_nightly_repair(day: date, max_attempts: int) -> ClosePublicationReceipt:
    with nightly_close_guard(day) as acquired:
        return (
            run_close_session(day, repair_attempts=max_attempts)
            if acquired
            else ClosePublicationReceipt(
                trade_date=day,
                checked_at=datetime.now(UTC),
                status="waiting",
                reason="CLOSE_ALREADY_RUNNING",
            )
        )


def _close_recovery_outcome(
    store: CloseSessionEvidence,
    day: date,
    run: Callable[[], ClosePublicationReceipt],
    *,
    isolate_unexpected: bool = False,
) -> dict[str, object]:
    phase = "read_evidence"
    try:
        store.read_cutoffs(day)
        store.publications(day)
        store.adjustments(day)
        phase = "run_session"
        receipt = run()
        if not close_needs_followup(receipt):
            phase = "resolve_recovery_error"
            store.resolve_recovery_error(day)
    except Exception as error:
        if not isolate_unexpected and not isinstance(error, CloseEvidenceError):
            raise
        receipt = store.record_recovery_error(day, error, phase=phase)
    return receipt.model_dump(mode="json")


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
        if morning:
            store.recheck_publications_before(target)
        days = _close_recovery_days(container, store, target) if morning else [target]
    finally:
        container.close()
    return [
        _close_recovery_outcome(
            store, item, partial(run_close_session, item, scheduled_cutoff=scheduled)
        )
        for item in days
    ]


def read_close_session(
    day: date | None = None, *, receipts: CloseReceiptContext | None = None
) -> CloseReadinessResponse:
    """Project source rows, exact publication and email outcomes without fetching."""
    with ExitStack() as stack:
        if receipts is None:
            container = make_app_container()
            stack.callback(container.close)
            verifier = build_eod_readiness_verifier(container)
            store = CloseSessionEvidence(close_operations_root(container))
            verifications = CloseReleaseVerifications.from_container(
                container, store.root
            )
            previous_close = partial(resolve_previous_close, container)
            margin = partial(read_close_margin, container)
        else:
            verifier = receipts.verifier
            store = CloseSessionEvidence(receipts.root)
            verifications = receipts.verifications
            previous_close = receipts.previous_close
            margin = receipts.margin
        if day is None:
            now = datetime.now(_SHANGHAI)
            day = now.date()
            if now.time() < time(15):
                day = previous_close(day)
        report = verifier.verify(trade_date=day, retry=False)
        original = store.read(day)
        publication = _registered_publication(verifications, day, original)
        registration_only = publication is not original
        verified_at: dict[str, datetime] = {}
        if receipts is not None:
            publication, release, etf_release, verified_at = _read_verified_releases(
                store, verifications, publication
            )
        else:
            release = _read_release_reference(store)
            etf_release = _read_release_reference(store, scope_key=CLOSE_ETF_HISTORY)
            if publication is not None:
                publication = _recheck_publication(publication, release, etf_release)
        if registration_only and publication is not None and publication.scope_issues:
            # A missing first witness is a qualification gap, not a previous
            # product observation that became invalid.
            publication = publication.model_copy(
                update={"invalidated_at": original.invalidated_at if original else None}
            )
        adjustments = store.adjustments(day)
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
            publication=publication,
            publication_history=store.publications(day),
            last_available_release=release,
            last_available_etf_release=etf_release,
            scope_verified_at=verified_at,
            workstation_baseline=verifications.baseline_status(),
            margin=CloseMarginEvidence.model_validate(margin(day)),
            deadlines=store.read_cutoffs(day),
            schedule=store.read_schedule(day),
            adjustment_reconciliation=adjustments[-1] if adjustments else None,
            first_adjustment_reconciliation=adjustments[0]
            if len(adjustments) > 1
            else None,
            mail=[
                item
                for item in (
                    read_close_mail(store.root, day, "overdue"),
                    read_close_mail(store.root, day, "recovered"),
                )
                if item is not None
            ],
        )


def _published_versions(receipt: ClosePublicationReceipt) -> dict[str, str]:
    if receipt.status != "published" and not (
        receipt.status == "blocked" and receipt.scope_issues
    ):
        return {}
    return {
        scope: version
        for scope, version in (
            (FULL_A_SHARE_HISTORY, receipt.data_version_id),
            (CLOSE_ETF_HISTORY, receipt.etf_data_version_id),
        )
        if version is not None and scope not in (receipt.scope_issues or {})
    }


@dataclass(frozen=True, slots=True)
class CloseVerificationOutcome:
    """Exact observations for the requested scopes of one business day."""

    trade_date: date
    requested_scopes: tuple[CloseScope, ...]
    verified_at: dict[str, datetime]
    scope_issues: dict[str, str]
    scope_issue_details: dict[str, str]

    @property
    def status(self) -> str:
        """Distinguish complete observations from partial and failed requests."""
        if not self.verified_at:
            return "failed"
        return "partial" if self.scope_issues else "verified"


def _record_release_verifications(
    verifications: CloseReleaseVerifications,
    receipt: ClosePublicationReceipt,
    *,
    scopes: tuple[CloseScope, ...] = _CLOSE_SCOPES,
    force: bool = False,
    original: ClosePublicationReceipt | None = None,
) -> tuple[ClosePublicationReceipt, CloseVerificationOutcome]:
    eligible = receipt.status == "published" or bool(receipt.scope_issues)
    versions = {
        FULL_A_SHARE_HISTORY: receipt.data_version_id if eligible else None,
        CLOSE_ETF_HISTORY: receipt.etf_data_version_id if eligible else None,
    }
    previous_issues = receipt.scope_issues or {}
    verified_at: dict[str, datetime] = {}
    issues: dict[str, str] = {}
    details: dict[str, str] = {}
    for requested in scopes:
        scope = requested.value
        version = versions[scope]
        if version is None:
            issues[scope] = previous_issues.get(scope, "SCOPE_RECEIPT_MISSING")
            if detail := (receipt.scope_issue_details or {}).get(scope):
                details[scope] = detail
            continue
        try:
            proof = None
            if not force and scope not in previous_issues:
                try:
                    proof = verifications.read(version, scope)
                except (OSError, ValueError):
                    pass
            if (
                proof is None
                or proof.trade_date != receipt.trade_date
                or (receipt.recovered_at and proof.verified_at < receipt.recovered_at)
            ):
                proof = verifications.record(
                    version,
                    scope,
                    receipt.trade_date,
                    archive_previous=scope in previous_issues,
                )
            verified_at[scope] = proof.verified_at
        except (OSError, ValueError) as error:
            issues[scope] = "VERSION_UNAVAILABLE"
            details[scope] = str(error)
            logger.warning(
                "Close archive verification receipt unavailable",
                trade_date=receipt.trade_date.isoformat(),
                scope=scope,
                data_version_id=version,
                reason=str(error),
            )

    def qualification(
        _: date, scope: str, version: str | None, __: CloseReleaseReference | None
    ) -> ScopeIssue:
        if scope in scopes:
            return issues.get(scope), details.get(scope)
        return _retained_scope_qualification(
            verifications, receipt, original, scope, version
        )

    return (
        _recheck_publication(receipt, recover=True, check_scope=qualification),
        CloseVerificationOutcome(
            receipt.trade_date, scopes, verified_at, issues, details
        ),
    )


def _retained_scope_qualification(
    verifications: CloseReleaseVerifications,
    receipt: ClosePublicationReceipt,
    original: ClosePublicationReceipt | None,
    scope: str,
    version: str | None,
) -> ScopeIssue:
    if version is None:
        return (
            (receipt.scope_issues or {}).get(scope, "SCOPE_RECEIPT_MISSING"),
            (receipt.scope_issue_details or {}).get(scope),
        )
    if original is not None:
        prior_version = (
            original.data_version_id
            if scope == FULL_A_SHARE_HISTORY
            else original.etf_data_version_id
        )
        prior_issue = (original.scope_issues or {}).get(scope)
        if original is receipt or (prior_version == version and prior_issue):
            return prior_issue, (original.scope_issue_details or {}).get(scope)

    # An unrequested scope still needs a retained verification witness.
    registered_at = (
        receipt.published_at
        if scope == FULL_A_SHARE_HISTORY
        else receipt.etf_published_at
    )
    try:
        proof = verifications.read(version, scope)
        if registered_at is not None and proof.verified_at < registered_at:
            raise ValueError("close verification predates registration")
    except (OSError, ValueError) as error:
        return "VERSION_UNAVAILABLE", str(error)
    if proof.trade_date != receipt.trade_date:
        return "VERSION_TARGET_MISMATCH", proof.trade_date.isoformat()
    return None, None


def refresh_close_verifications(
    day: date, *, scopes: tuple[CloseScope, ...] = _CLOSE_SCOPES
) -> CloseVerificationOutcome:
    """Fully verify the requested scopes and persist their updated qualification."""
    container = make_app_container()
    try:
        store = CloseSessionEvidence(close_operations_root(container))
        with store.lock(day):
            _, result = _observe_committed_publication(
                container, store, day, scopes=scopes
            )
            return result
    finally:
        container.close()


def archive_closed_history(day: date) -> ClosePublicationReceipt:
    """Repair one historical close from retained evidence without running a deadline."""
    container = make_app_container()
    try:
        store = CloseSessionEvidence(close_operations_root(container))
        with store.lock(day):
            report = build_eod_readiness_verifier(container).verify(
                trade_date=day, retry=False
            )
            if report.status != "ready":
                raise CloseEvidenceError("历史收盘原件尚未齐备")
            observed, outcome = _observe_committed_publication(container, store, day)
            if observed is not None and outcome.status == "verified":
                return observed
            if (
                observed is None
                or observed.data_version_id is None
                or FULL_A_SHARE_HISTORY not in outcome.verified_at
            ):
                raise CloseEvidenceError("历史 A 股发布原件未通过对象核验")
            if stale := _stale_code_identity():
                raise CloseEvidenceError(stale)
            publish_close_history(
                day.isoformat(), historical_stock=observed.data_version_id
            )
            observed, outcome = _observe_committed_publication(container, store, day)
            if observed is None or outcome.status != "verified":
                raise CloseEvidenceError("历史双范围发布存档未通过对象核验")
            return observed
    finally:
        container.close()


def _read_verified_releases(
    store: CloseSessionEvidence,
    verifications: CloseReleaseVerifications,
    publication: ClosePublicationReceipt | None,
) -> tuple[
    ClosePublicationReceipt | None,
    CloseReleaseReference | None,
    CloseReleaseReference | None,
    dict[str, datetime],
]:
    @cache
    def read_proof(version: str, scope: str) -> CloseReleaseVerification:
        return verifications.read(version, scope)

    try:
        registered = verifications.current_versions()
    except ValueError:
        registered = {}

    dates: dict[str, datetime] = {}
    if publication is not None:
        prior_issues = publication.scope_issues or {}
        prior_details = publication.scope_issue_details or {}

        def check(
            target: date,
            scope: str,
            version: str | None,
            _: CloseReleaseReference | None,
        ) -> ScopeIssue:
            if scope in prior_issues:
                return prior_issues[scope], prior_details.get(scope)
            if version is None:
                return "SCOPE_RECEIPT_MISSING", None
            try:
                proof = read_proof(version, scope)
            except (OSError, ValueError) as error:
                return "VERSION_UNAVAILABLE", str(error)
            if proof.trade_date != target:
                return "VERSION_TARGET_MISMATCH", proof.trade_date.isoformat()
            dates[scope] = proof.verified_at
            return None, None

        publication = _recheck_publication(publication, check_scope=check)
    return (
        publication,
        _verified_reference(
            store,
            read_proof,
            registered.get(FULL_A_SHARE_HISTORY),
            FULL_A_SHARE_HISTORY,
            publication,
        ),
        _verified_reference(
            store,
            read_proof,
            registered.get(CLOSE_ETF_HISTORY),
            CLOSE_ETF_HISTORY,
            publication,
        ),
        dates,
    )


def _verified_reference(
    store: CloseSessionEvidence,
    read_proof: Callable[[str, str], CloseReleaseVerification],
    version: str | None,
    scope: str,
    publication: ClosePublicationReceipt | None,
) -> CloseReleaseReference | None:
    if version is None:
        return None
    try:
        proof = read_proof(version, scope)
        receipt = (
            publication
            if publication is not None and publication.trade_date == proof.trade_date
            else store.read(proof.trade_date)
        )
    except (OSError, ValueError):
        return None
    if (
        receipt is None
        or receipt.trade_date != proof.trade_date
        or _published_versions(receipt).get(scope) != version
    ):
        return None
    return CloseReleaseReference(
        data_version_id=version,
        through=proof.trade_date,
        published_at=(
            receipt.published_at
            if scope == FULL_A_SHARE_HISTORY
            else receipt.etf_published_at
        ),
        verified_at=proof.verified_at,
    )


type ScopeIssue = tuple[str | None, str | None]
type ScopeCheck = Callable[
    [date, str, str | None, CloseReleaseReference | None], ScopeIssue
]


def _recheck_publication(
    receipt: ClosePublicationReceipt,
    stock_release: CloseReleaseReference | None = None,
    etf_release: CloseReleaseReference | None = None,
    *,
    recover: bool = False,
    check_scope: ScopeCheck | None = None,
) -> ClosePublicationReceipt:
    if receipt.status != "published" and not receipt.scope_issues:
        return receipt
    issues: dict[str, str] = {}
    details: dict[str, str] = {}
    previous_issues = receipt.scope_issues or {}
    previous_details = receipt.scope_issue_details or {}
    for scope, version, current in (
        (FULL_A_SHARE_HISTORY, receipt.data_version_id, stock_release),
        (CLOSE_ETF_HISTORY, receipt.etf_data_version_id, etf_release),
    ):
        if not recover and scope in previous_issues:
            issue = previous_issues[scope]
            detail = previous_details.get(scope)
        else:
            issue, detail = (check_scope or _scope_issue)(
                receipt.trade_date, scope, version, current
            )
        if issue is not None:
            issues[scope] = issue
        if detail is not None:
            details[scope] = detail
    if not issues:
        if not recover or not receipt.scope_issues:
            return receipt
        now = datetime.now(UTC)
        return receipt.model_copy(
            update={
                "status": "published",
                "reason": None,
                "scope_issues": None,
                "scope_issue_details": None,
                "checked_at": now,
                "recovered_at": now,
            }
        )
    if receipt.scope_issues == issues and receipt.scope_issue_details == (
        details or None
    ):
        return receipt
    now = datetime.now(UTC)
    return receipt.model_copy(
        update={
            "status": "blocked",
            "checked_at": now,
            "invalidated_at": receipt.invalidated_at
            or (
                now
                if (
                    FULL_A_SHARE_HISTORY in issues
                    and receipt.data_version_id is not None
                )
                or (
                    CLOSE_ETF_HISTORY in issues
                    and receipt.etf_data_version_id is not None
                )
                else None
            ),
            "recovered_at": None,
            "scope_issue_details": details or None,
            "reason": issues.get(
                FULL_A_SHARE_HISTORY, "ETF_PUBLICATION_REVIEW_REQUIRED"
            ),
            "scope_issues": issues,
        }
    )


def _scope_issue(
    target: date,
    scope: str,
    version: str | None,
    current: CloseReleaseReference | None,
) -> tuple[str | None, str | None]:
    if version is None:
        return "SCOPE_RECEIPT_MISSING", None
    if current is not None and current.data_version_id == version:
        through = current.through
    else:
        try:
            resolved, through = (
                latest_close_release(version)
                if scope == FULL_A_SHARE_HISTORY
                else latest_close_release(version, scope_key=scope)
            )
            if resolved != version:
                raise ValueError("resolved release differs from receipt version")
        except (ValueError, OSError) as exc:
            return "VERSION_UNAVAILABLE", str(exc)
    if through != target:
        return "VERSION_TARGET_MISMATCH", through.isoformat()
    return None, None


def _read_release_reference(
    store: CloseSessionEvidence, *, scope_key: str = FULL_A_SHARE_HISTORY
) -> CloseReleaseReference | None:
    try:
        version, through = (
            latest_close_release()
            if scope_key == FULL_A_SHARE_HISTORY
            else latest_close_release(scope_key=scope_key)
        )
    except (ValueError, OSError):
        return None
    try:
        receipt = store.read(through)
    except CloseEvidenceError:
        return None
    published_at = None
    if receipt is not None and receipt.trade_date == through:
        if scope_key in (receipt.scope_issues or {}):
            return None
        if scope_key == FULL_A_SHARE_HISTORY and receipt.data_version_id == version:
            published_at = receipt.published_at
        if scope_key == CLOSE_ETF_HISTORY and receipt.etf_data_version_id == version:
            published_at = receipt.etf_published_at
    return CloseReleaseReference(
        data_version_id=version, through=through, published_at=published_at
    )
