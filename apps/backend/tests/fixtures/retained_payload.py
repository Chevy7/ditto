"""Register Lake v2 market evidence for isolated system fixtures."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import polars as pl
from apps.backend.tests.fixtures.lake_v2_seed import (
    lake_version_id,
    write_fixture_dataset,
)
from ditto_platform.foundation.json_types import JsonValue
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient

_PRIMARY_ORDER = ("calendar", "stock_daily", "etf_daily", "index_daily")


@dataclass(frozen=True, slots=True)
class FixtureSnapshot:
    """Lightweight Lake v2 receipt handle returned to system fixtures."""

    snapshot_id: str
    dataset_id: str
    source: str
    created_at: datetime
    row_count: int


def retain_fixture_payload(
    client: SQLiteClient,
    state_root: Path,
    *,
    dataset_id: str,
    source: str,
    payload: pl.DataFrame,
    created_at: datetime,
) -> FixtureSnapshot:
    """Write ``payload`` directly into Lake v2 storage and return a receipt handle."""
    _ = client
    version_id = write_fixture_dataset(state_root, dataset_id, payload)
    return FixtureSnapshot(
        snapshot_id=version_id,
        dataset_id=dataset_id,
        source=source,
        created_at=created_at,
        row_count=payload.height,
    )


def publish_fixture_market(
    state_root: Path,
    rows: dict[str, tuple[FixtureSnapshot, pl.DataFrame]],
    *,
    asset_class: str,
    roster: list[dict[str, JsonValue]] | None = None,
    scope_key: str | None = None,
) -> str:
    """Publish fixture frames into Tier 1 Lake v2 Parquet and return its version id."""
    _ = (roster, scope_key)
    ordered = [name for name in _PRIMARY_ORDER if name in rows]
    ordered.extend(name for name in rows if name not in _PRIMARY_ORDER)
    for dataset in ordered:
        _, frame = rows[dataset]
        write_fixture_dataset(state_root, dataset, frame)
    primary = "etf_bars_nav_daily" if asset_class == "etf" else "eq_bars_daily"
    return lake_version_id(state_root, primary)


def publish_fixture_etf_nav(
    client: SQLiteClient,
    state_root: Path,
    points: pl.DataFrame,
    *,
    observed: datetime,
) -> None:
    """Overlay ETF unit_nav rows onto Lake v2 ``etf_bars_nav_daily`` partitions."""
    _ = (client, observed)
    write_fixture_dataset(state_root, "etf_nav", points)
