"""Register retained evidence for isolated system fixtures."""

from datetime import datetime
from pathlib import Path

import polars as pl
from ditto_application.published_history import ETF_CHART_SCOPE, STOCK_FACTOR_VERSIONS
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotDraft
from ditto_data.catalog.source_snapshot_store import SQLiteProviderSnapshotStore
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_platform.foundation.json_types import JsonValue
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from packages.application.tests.published_materialization_support import (
    publish_market_inputs,
)


def retain_fixture_payload(
    client: SQLiteClient,
    state_root: Path,
    *,
    dataset_id: str,
    source: str,
    payload: pl.DataFrame,
    created_at: datetime,
) -> ProviderSnapshot:
    dates = payload.get_column("trade_date").cast(pl.String).to_list()
    start, end = min(dates), max(dates)
    artifact = FilesystemProviderPayloadStore(state_root).retain_payload(
        dataset_id=dataset_id, source=source, payload=payload
    )
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id=dataset_id,
            source=source,
            request_start=start,
            request_end=end,
            schema_version=f"fixture.{dataset_id}.v1",
            checksum=artifact.checksum,
            canonical_asset=DataAssetRef(dataset_id=dataset_id, namespace="market"),
            request_parameters_hash=f"fixture:{dataset_id}:recorded",
            response_metadata=(("fixture", "isolated-recorded"),),
            row_count=artifact.row_count,
            payload_uri=artifact.uri,
            payload_retained=True,
            created_at=created_at,
        )
    )
    SQLiteProviderSnapshotStore(client).append_snapshot(snapshot)
    return snapshot


def publish_fixture_market(
    state_root: Path,
    rows: dict[str, tuple[ProviderSnapshot, pl.DataFrame]],
    *,
    asset_class: str,
    roster: list[dict[str, JsonValue]] | None = None,
    scope_key: str | None = None,
) -> str:
    """Publish retained fixture receipts as ordinary canonical market inputs."""
    frames: dict[str, pl.DataFrame] = {}
    observations: list[dict[str, JsonValue]] = []
    ticker_ids: dict[str, int] = {}
    for dataset, (receipt, frame) in rows.items():
        normalized = frame.with_columns(
            pl.col("trade_date").cast(pl.Date),
            pl.lit(receipt.snapshot_id).alias("source_snapshot_id"),
            pl.lit(receipt.source).alias("source"),
        )
        if "knowledge_date" in normalized.columns:
            normalized = normalized.with_columns(pl.col("knowledge_date").cast(pl.Date))
        if {"source_ticker", "instrument_id"}.issubset(normalized.columns):
            ticker_ids.update(
                normalized.select("source_ticker", "instrument_id").unique().iter_rows()
            )
        name = STOCK_FACTOR_VERSIONS if dataset == "adj_factor" else dataset
        if name == STOCK_FACTOR_VERSIONS:
            normalized = normalized.with_columns(
                pl.lit(receipt.created_at).alias("available_at"),
                pl.lit(receipt.created_at).alias("observed_at"),
                pl.lit(True).alias("factor_present"),
                pl.lit(1).alias("priority"),
            )
        frames[name] = normalized
        observations.append(
            {
                "dataset": receipt.dataset_id,
                "snapshot_id": receipt.snapshot_id,
                "received_at": receipt.created_at.isoformat(),
                "verified": True,
            }
        )
    return publish_market_inputs(
        CanonicalDataService(state_root / "canonical"),
        frames,
        asset_class=asset_class,
        roster=roster,
        ticker_ids=ticker_ids or None,
        scope_key=scope_key
        or ("csi_a_share" if asset_class == "stock" else ETF_CHART_SCOPE),
        sources=observations,
        source_observations=tuple(
            sorted(receipt.snapshot_id for receipt, _ in rows.values())
        ),
        source_cutoff=max(receipt.created_at for receipt, _ in rows.values()),
    )


def publish_fixture_etf_nav(
    client: SQLiteClient,
    state_root: Path,
    points: pl.DataFrame,
    *,
    observed: datetime,
) -> None:
    """Seed the same standard publication consumed by the instrument chart."""
    nav = points.with_columns(pl.col("trade_date").cast(pl.Date))
    receipt = retain_fixture_payload(
        client,
        state_root,
        dataset_id="etf_nav",
        source="tushare",
        payload=nav,
        created_at=observed,
    )
    rows = nav.with_columns(
        pl.col("trade_date").alias("disclosed_on"),
        pl.lit(observed.date()).alias("knowledge_date"),
        pl.lit(observed).alias("available_at"),
        pl.lit(receipt.snapshot_id).alias("source_snapshot_id"),
    )
    CanonicalDataService(state_root / "canonical").publish(
        {
            "etf_nav": CanonicalDataset(
                rows, "trade_date", ("instrument_id", "trade_date")
            )
        },
        PublicationInputs(
            scope_key="etf_nav",
            source_observations=(receipt.snapshot_id,),
            source_cutoff=observed,
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=(),
            context={
                "measured_start": receipt.request_start,
                "measured_end": receipt.request_end,
                "missing_acc_nav": nav.height,
                "unknown_disclosures": 0,
            },
        ),
    )
