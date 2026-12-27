"""Separate signal eligibility from the dated, versioned EOD package receipt."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

from ditto_data.catalog.lake_catalog_store import IngestionRunRow
from ditto_data.ingestion.signal_gate import PerStrategyGateDecision
from ditto_data.ingestion.waves import WAVE_DEFINITIONS
from ditto_strategy.specs.store import EodSignalPackage

_SHANGHAI = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True, slots=True)
class SignalDispatch:
    """The Wave 2 schedule stays fixed even when recovery happens later."""

    scheduled_at: datetime
    state: Literal[
        "pending", "missing", "recovered_not_sent", "sent", "reissued", "unknown"
    ]
    issued_at: datetime | None = None
    item_count: int | None = None
    recovered_at: datetime | None = None


def recovered_datasets(
    day: date, runs: Sequence[IngestionRunRow], *, through: datetime
) -> dict[str, datetime]:
    """Require both failure and later recovery evidence for this exact day."""
    history: list[tuple[datetime, str, str, str, int]] = []
    for run in runs:
        if (
            run.target_date != day
            or not run.finished_at
            or run.wave not in {"wave1", "wave2", "wave3"}
        ):
            continue
        try:
            at = datetime.fromisoformat(run.finished_at)
        except ValueError:
            continue
        if at.tzinfo and at <= through:
            history.append(
                (at, run.dataset_key, run.wave, run.status, run.rows_written)
            )
    failed: dict[str, datetime] = {}
    restored: dict[str, datetime] = {}
    for at, key, wave, status, count in sorted(history):
        if status in {"failed", "empty_suspect"}:
            if wave in {"wave1", "wave2"}:
                failed[key] = at
            restored.pop(key, None)
        elif status in {"success", "degraded"} and count > 0 and key in failed:
            if wave == "wave3" and at > failed[key]:
                restored[key] = at
            failed.pop(key)
    return restored


def describe_dispatch(
    gate: PerStrategyGateDecision,
    day: date,
    now: datetime,
    recovered: Mapping[str, datetime],
    package: EodSignalPackage | None,
) -> SignalDispatch:
    scheduled = datetime.combine(
        day,
        time.fromisoformat(WAVE_DEFINITIONS["wave2"].schedule_time_shanghai),
        tzinfo=_SHANGHAI,
    )
    restored = max(
        (
            at
            for key in gate.required_datasets
            if (at := recovered.get(key)) and scheduled < at <= now
        ),
        default=None,
    )
    if package is None:
        if now < scheduled:
            return SignalDispatch(scheduled, "pending")
        if gate.status == "emitted" and restored:
            return SignalDispatch(
                scheduled, "recovered_not_sent", recovered_at=restored
            )
        return SignalDispatch(scheduled, "missing")
    at = package.created_at
    if not at.tzinfo or at > now or at.astimezone(_SHANGHAI).date() < day:
        return SignalDispatch(scheduled, "unknown")
    if restored and restored <= at:
        return SignalDispatch(scheduled, "reissued", at, len(package.items), restored)
    return SignalDispatch(scheduled, "sent", at, len(package.items))
