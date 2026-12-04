"""Read exact Fuyao bytes retained by the close reconciliation chain."""

from datetime import datetime
from functools import partial
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from re import fullmatch

import polars as pl
from dishka import Provider, Scope, provide
from ditto_application.processes.ingestion.prepare_history import (
    PaidRightsSnapshotReader,
)
from ditto_data.services.paid_rights import RetainedPaidRightsSnapshot
from ditto_data.sources.base import SourceFetchError
from ditto_data.sources.fuyao.source import FuyaoSource
from ditto_platform.foundation import logger

from ditto_apps.models.close_session import CloseAdjustmentReceipt

RETAINED_ADJUSTMENTS_PATH = "fuyao/dumps/adjustment-factors/retained"


def read_retained_adjustment_dump(data_root: Path, digest: str) -> pl.DataFrame:
    """Verify and decode the same bytes, independently of the daily file name."""
    if fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ValueError("invalid fuyao dump digest")
    content = (data_root / RETAINED_ADJUSTMENTS_PATH / f"{digest}.parquet").read_bytes()
    if sha256(content).hexdigest() != digest:
        raise ValueError("fuyao retained dump checksum mismatch")
    events = FuyaoSource.adjustment_factors_frame(BytesIO(content), full_ticker=True)
    if (
        events.is_empty()
        or events["trade_date"].null_count()
        or events["ticker"].null_count()
    ):
        raise ValueError("fuyao retained dump has missing event identities")
    return events


def _observed_adjustments(
    data_root: Path, cutoff: datetime
) -> list[tuple[datetime, str]]:
    """Find the original receipts establishing local visibility."""
    if cutoff.utcoffset() is None:
        raise ValueError("fuyao preparation cutoff requires a timezone")
    root = data_root / "operations" / "close-session" / "adjustments"
    observations: list[tuple[datetime, str]] = []
    for path in root.glob("*/*.json"):
        try:
            receipt = CloseAdjustmentReceipt.model_validate_json(path.read_bytes())
        except (OSError, ValueError):
            logger.warning("Unreadable Fuyao observation receipt", path=str(path))
            continue
        observed, digest = receipt.fuyao_observed_at, receipt.fuyao_sha256
        if (
            observed is not None
            and observed.utcoffset() is not None
            and digest is not None
            and fullmatch(r"[0-9a-f]{64}", digest) is not None
            and receipt.primary_cutoff.utcoffset() is not None
            and observed <= receipt.primary_cutoff
            and receipt.completed_at.utcoffset() is not None
            and observed <= receipt.completed_at <= cutoff
        ):
            observations.append((observed, digest))
    return observations


def verify_retained_adjustment_snapshot(
    data_root: Path, digest: str, cutoff: datetime
) -> None:
    """Require the exact dump and its retained timely acquisition receipt."""
    if not any(
        checksum == digest for _, checksum in _observed_adjustments(data_root, cutoff)
    ):
        raise ValueError(f"Fuyao dump {digest} has no observation by the cutoff")
    read_retained_adjustment_dump(data_root, digest)


def read_fuyao_paid_rights(
    data_root: Path, cutoff: datetime
) -> RetainedPaidRightsSnapshot | None:
    """Select one observed, retained snapshot available by the preparation cutoff."""
    observations = _observed_adjustments(data_root, cutoff)
    if not observations:
        return None
    observed, digest = max(observations)
    try:
        events = read_retained_adjustment_dump(data_root, digest)
        dimensions = {"ticker", "trade_date"}
        if events.schema["ticker"] != pl.String or any(
            not dtype.is_numeric()
            for name, dtype in events.schema.items()
            if name not in dimensions
        ):
            raise ValueError("invalid types in Fuyao adjustment event data")
        events = events.with_columns(pl.exclude(dimensions).cast(pl.Float64))
    except (OSError, ValueError, SourceFetchError, pl.exceptions.PolarsError):
        logger.exception("Unusable Fuyao paid-rights snapshot", checksum=digest)
        return None
    return RetainedPaidRightsSnapshot(digest, observed, events)


class RetainedPaidRightsProvider(Provider):
    """Bind history preparation to the configured retained observations."""

    scope = Scope.APP

    @provide
    def paid_rights_snapshot_reader(self, data_root: Path) -> PaidRightsSnapshotReader:
        """Load exact data from the selected host state root."""
        return partial(read_fuyao_paid_rights, data_root)
