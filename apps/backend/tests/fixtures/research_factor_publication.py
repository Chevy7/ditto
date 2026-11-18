"""Write a complete fixed factor run for route and research-storage fixtures."""

from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path

import orjson
import polars as pl
from dishka import Container
from ditto_application.processes.materialization.manifest_builder import (
    build_manifest_record,
)
from ditto_application.processes.materialization.types import DerivedInput
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.models.derived import DerivedPartitionRecord, DerivedRunRecord
from ditto_features.services.derived_catalog_service import DerivedCatalogService
from ditto_platform.foundation import SQLiteClient
from packages.application.tests.published_materialization_support import (
    publish_market_inputs,
)


def publish_factor_run(
    container: Container,
    data_root: Path,
    *,
    derived_id: str,
    version: int,
    sources: tuple[str, ...] = ("market:20260311-001",),
) -> str:
    """Publish owned factor bytes and their complete canonical input identity."""
    root = data_root / f"derived/artifacts/series/{derived_id}/v{version}"
    frame = pl.read_parquet(root / "2026.parquet")
    canonical = container.get(CanonicalDataService)
    calendar = container.get(SQLiteClient).fetchall(
        "SELECT trade_date FROM trading_calendar WHERE is_open = 1 ORDER BY trade_date"
    )
    version_id = publish_market_inputs(
        canonical,
        {
            "stock_daily": frame.select(
                "instrument_id", "trade_date", pl.col("value").alias("close")
            ).unique(["instrument_id", "trade_date"], keep="last"),
            "calendar": pl.DataFrame(
                {
                    "trade_date": [
                        date.fromisoformat(row["trade_date"]) for row in calendar
                    ],
                    "is_open": [True] * len(calendar),
                }
            ),
        },
        source_observations=sources,
    )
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
            source_snapshot_id=f"canonical:{version_id}",
            source_snapshot_ids=(f"canonical:{version_id}",),
            data_version_id=version_id,
            data_limitations=canonical.bind(version_id).manifest.inputs.limitations,
        ),
        knowledge_cutoff="2027-01-01T00:00:00+00:00",
    )
    payload = (root / "2026.parquet").read_bytes()
    run_id = "run-" + sha256(payload + manifest.manifest_hash.encode()).hexdigest()
    run_root = root / "_runs" / run_id
    run_root.mkdir(parents=True, exist_ok=True)
    (run_root / "2026.parquet").write_bytes(payload)
    (run_root / "artifact_metadata.json").write_bytes(
        orjson.dumps(
            {
                "run_id": run_id,
                "derived_id": derived_id,
                "version": version,
                "coverage": {"start": "2026-03-10", "end": "2026-03-11"},
                "input_snapshots": [f"canonical:{version_id}"],
                "publication": {
                    "manifest_hash": manifest.manifest_hash,
                    "compatibility_manifest": manifest.payload,
                },
            }
        )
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
            request_start="2026-03-10",
            request_end="2026-03-11",
            compute_start="2026-03-10",
            compute_end="2026-03-11",
            source_snapshot_id=f"canonical:{version_id}",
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
