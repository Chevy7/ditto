"""Write a complete fixed Lake v2 factor run for route and research-storage fixtures."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path

import polars as pl
from dishka import Container
from ditto_application.processes.materialization.manifest_builder import (
    build_manifest_record,
)
from ditto_application.processes.materialization.types import DerivedInput
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.models.derived import DerivedPartitionRecord, DerivedRunRecord
from ditto_features.services.derived_catalog_service import DerivedCatalogService
from packages.application.tests.lake_v2_test_support import (
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
)


def publish_factor_run(
    container: Container,
    data_root: Path,
    *,
    derived_id: str,
    version: int,
    sources: tuple[str, ...] = ("market:20260311-001",),
) -> str:
    """Publish owned factor bytes and their Lake v2 input identity."""
    del sources
    root = data_root / f"derived/artifacts/series/{derived_id}/v{version}"
    frame = pl.read_parquet(root / "2026.parquet")
    store = container.get(ReferenceStore)
    writer = container.get(LakePartitionWriter)
    lake_market = container.get(LakeMarketReader)

    days = frame["trade_date"].cast(pl.Date)
    min_day = days.min()
    max_day = days.max()
    start_day = min_day if isinstance(min_day, date) else date(2026, 3, 10)
    end_day = max_day if isinstance(max_day, date) else date(2026, 3, 11)
    seed_weekday_calendar(store, date(2026, 1, 1), date(2026, 12, 31))
    iids = sorted(int(v) for v in frame["instrument_id"].unique().to_list())
    seed_instruments(
        store,
        iids,
        asset_class="stock",
        list_dates={iid: date(2020, 1, 1) for iid in iids},
    )
    bars = (
        frame.select("instrument_id", "trade_date", pl.col("value").alias("close"))
        .unique(["instrument_id", "trade_date"], keep="last")
        .with_columns(
            pl.col("close").fill_null(10.0),
        )
    )
    write_equity_bars(writer, bars)
    version_id = lake_market.version_id("eq_bar_daily")

    spec = DerivedSpec(
        id=derived_id,
        version=version,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression="market.close",
    )
    manifest = build_manifest_record(
        spec=spec,
        compile_identity=ExpressionCompiler().compile(spec).compile_identity,
        inputs=DerivedInput(
            frame=frame,
            source_snapshot_id=version_id,
            source_snapshot_ids=(version_id,),
            data_version_id=version_id,
            data_limitations=(),
        ),
        knowledge_cutoff="2027-01-01T00:00:00+00:00",
    )
    payload = (root / "2026.parquet").read_bytes()
    run_id = "run-" + sha256(payload + manifest.manifest_hash.encode()).hexdigest()
    run_root = root / "_runs" / run_id
    run_root.mkdir(parents=True, exist_ok=True)
    (run_root / "2026.parquet").write_bytes(payload)
    (run_root / "artifact_metadata.json").write_bytes(
        json.dumps(
            {
                "run_id": run_id,
                "derived_id": derived_id,
                "version": version,
                "coverage": {
                    "start": start_day.isoformat(),
                    "end": end_day.isoformat(),
                },
                "input_snapshots": [version_id],
                "publication": {
                    "manifest_hash": manifest.manifest_hash,
                    "compatibility_manifest": manifest.payload,
                },
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    catalog = container.get(DerivedCatalogService)
    now = datetime.now(UTC).isoformat()
    catalog.save_run(
        DerivedRunRecord(
            run_id=run_id,
            derived_id=derived_id,
            version=version,
            mode="REPAIR",
            trigger="MANUAL",
            request_start=start_day.isoformat(),
            request_end=end_day.isoformat(),
            compute_start=start_day.isoformat(),
            compute_end=end_day.isoformat(),
            source_snapshot_id=version_id,
            status="SUCCESS",
            rows_written=frame.height,
            partitions_written=("2026",),
            error_message=None,
            created_at=now,
            started_at=now,
            finished_at=now,
        )
    )
    catalog.save_partitions(
        (
            DerivedPartitionRecord(
                run_id=run_id,
                derived_id=derived_id,
                version=version,
                partition_key="2026",
                partition_path=(run_root / "2026.parquet")
                .relative_to(data_root)
                .as_posix(),
                row_count=frame.height,
                checksum=sha256(payload).hexdigest(),
                written_at=now,
            ),
        )
    )
    return version_id
