"""Compose the close diagnostic from the configured catalog and read-only mappings."""

from collections.abc import Mapping
from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
from dishka import Container
from ditto_application.processes.quality.adjustment_reconciliation import (
    LOOKBACK_DAYS,
    RULE_VERSION,
    AdjustmentReconciler,
)
from ditto_platform.foundation import logger

from ditto_apps.models.close_session import CloseAdjustmentReceipt
from ditto_apps.registry.fuyao_dump import read_retained_adjustment_events

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def reconcile_close_adjustment(
    container: Container, target: date, dump: Mapping[str, object]
) -> CloseAdjustmentReceipt:
    """Compare only the Fuyao receipt supplied by this run."""
    cutoff = datetime.now(UTC)
    receipt = CloseAdjustmentReceipt(
        trade_date=target,
        status="secondary_unavailable",
        rule_version=RULE_VERSION,
        primary_window_start=target - timedelta(days=LOOKBACK_DAYS),
        primary_cutoff=cutoff,
        completed_at=cutoff,
    )
    receipt, events = _verify_fuyao(container, receipt, dump)
    try:
        reconciler = container.get(AdjustmentReconciler)
        primary = reconciler.load(target, cutoff)
    except Exception:
        logger.exception(
            "Unable to verify Tushare adjustment inputs",
            event="close_adjustment_primary_unavailable",
            trade_date=target.isoformat(),
        )
        if events is None:
            return receipt.model_copy(update={"completed_at": datetime.now(UTC)})
        return receipt.model_copy(
            update={
                "status": "pending",
                "reason": "PRIMARY_EVIDENCE_UNVERIFIED",
                "secondary_events": events.height,
                "completed_at": datetime.now(UTC),
            }
        )
    receipt = receipt.model_copy(
        update={
            "primary_snapshot_ids": primary.snapshot_ids,
            "target_factor_snapshot_id": primary.target_factor_snapshot_id,
            "completed_at": datetime.now(UTC),
        }
    )
    if events is None:
        return receipt

    try:
        result = reconciler.compare(target, cutoff, primary, events)
    except Exception:
        logger.exception(
            "Unable to compare the retained adjustment observations",
            event="close_adjustment_comparison_failed",
            trade_date=target.isoformat(),
        )
        return receipt.model_copy(
            update={
                "status": "pending",
                "reason": "COMPARISON_UNAVAILABLE",
                "secondary_events": events.height,
                "completed_at": datetime.now(UTC),
            }
        )
    return CloseAdjustmentReceipt.model_validate(
        receipt.model_dump()
        | asdict(result)
        | {
            "reason": "PRIMARY_TARGET_MISSING" if result.status == "pending" else None,
            "completed_at": datetime.now(UTC),
        }
    )


def _verify_fuyao(
    container: Container,
    receipt: CloseAdjustmentReceipt,
    dump: Mapping[str, object],
) -> tuple[CloseAdjustmentReceipt, pl.DataFrame | None]:
    target, cutoff = receipt.trade_date, receipt.primary_cutoff
    if dump.get("status") != "success":
        reason = (
            "FUYAO_UNCONFIGURED"
            if dump.get("status") == "skipped"
            else "FUYAO_DOWNLOAD_FAILED"
        )
        return receipt.model_copy(update={"reason": reason}), None

    digest = dump.get("sha256")
    observed_value = dump.get("observed_at")
    try:
        observed = (
            datetime.fromisoformat(observed_value)
            if isinstance(observed_value, str)
            else None
        )
    except ValueError:
        observed = None
    if not isinstance(digest, str) or observed_value is None:
        return receipt.model_copy(update={"reason": "FUYAO_BINDING_MISSING"}), None
    if observed is None or observed.utcoffset() is None or observed > cutoff:
        return receipt.model_copy(update={"reason": "FUYAO_OBSERVATION_INVALID"}), None
    receipt = receipt.model_copy(
        update={"fuyao_sha256": digest, "fuyao_observed_at": observed}
    )
    if observed < datetime.combine(target, time(15), tzinfo=_SHANGHAI):
        return receipt.model_copy(update={"reason": "FUYAO_STALE"}), None
    try:
        return receipt, read_retained_adjustment_events(
            container.get(Path), digest, target
        )
    except Exception:
        logger.exception(
            "Unable to verify the retained Fuyao observation",
            event="close_adjustment_fuyao_unavailable",
            trade_date=target.isoformat(),
        )
        return receipt.model_copy(update={"reason": "FUYAO_ARTIFACT_UNVERIFIED"}), None
