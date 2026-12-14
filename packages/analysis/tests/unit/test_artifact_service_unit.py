"""Unit tests for ResearchArtifactService file I/O and immutable snapshots."""

from __future__ import annotations

import hashlib
from pathlib import Path

import polars as pl
import pytest
from ditto_analysis.errors import (
    ExperimentConflictError,
    ExperimentIntegrityError,
    ExperimentSpecError,
    ResearchDatasetError,
)
from ditto_analysis.research.artifact_service import (
    ResearchArtifactService,
    validate_artifact_relative_path,
)
from ditto_analysis.storage.sqlite.research.export import sqlite_dataset_bytes


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        " /leading",
        "/absolute/path.json",
        "../escape.json",
        "a/../b.json",
        "a//b.json",
        "a\\b.json",
        "C:drive.json",
        "bad\x00name.json",
    ],
)
def test_validate_artifact_relative_path_rejects_invalid(bad_path: str) -> None:
    with pytest.raises(ExperimentSpecError):
        validate_artifact_relative_path(bad_path)


def test_immutable_publish_replays_identical_and_rejects_conflict(
    tmp_path: Path,
) -> None:
    service = ResearchArtifactService(artifact_root=tmp_path)
    payload = b'{"ok":true}\n'
    first_digest = service.publish_immutable_artifact("reports/a.json", payload)
    assert first_digest == hashlib.sha256(payload).hexdigest()
    assert service.publish_immutable_artifact("reports/a.json", payload) == first_digest

    with pytest.raises(ExperimentConflictError):
        service.publish_immutable_artifact("reports/a.json", b'{"ok":false}\n')


def test_json_and_parquet_roundtrip_and_missing_errors(tmp_path: Path) -> None:
    service = ResearchArtifactService(artifact_root=tmp_path)
    frame = pl.DataFrame({"a": [1, 2], "b": ["x", "y"]})
    service.write_parquet("frames/sample.parquet", frame)
    assert service.read_parquet("frames/sample.parquet").equals(frame)

    service.write_json("meta/info.json", {"version": 1})
    assert service.read_json("meta/info.json") == {"version": 1}

    with pytest.raises(FileNotFoundError):
        service.read_parquet("frames/missing.parquet")
    with pytest.raises(FileNotFoundError):
        service.read_json("meta/missing.json")

    (tmp_path / "meta" / "list.json").write_bytes(b"[1, 2, 3]")
    with pytest.raises(ResearchDatasetError):
        service.read_json("meta/list.json")


def test_publish_research_snapshot_idempotent_and_integrity_checked(
    tmp_path: Path,
) -> None:
    service = ResearchArtifactService(artifact_root=tmp_path)
    frame = pl.DataFrame({"instrument_id": [1, 2], "value": [0.1, 0.2]})
    first = service.publish_research_snapshot(
        namespace="datasets/demo",
        prefix="rds",
        identity_field="snapshot_id",
        frame=frame,
        metadata={"dataset_id": "demo", "row_count": 2},
        created_at="2026-12-01T00:00:00Z",
        extra_json_files={"build_report.json": {"row_count": 2}},
    )
    second = service.publish_research_snapshot(
        namespace="datasets/demo",
        prefix="rds",
        identity_field="snapshot_id",
        frame=frame,
        metadata={"dataset_id": "demo", "row_count": 2},
        created_at="2026-12-02T00:00:00Z",
        extra_json_files={"build_report.json": {"row_count": 2}},
    )
    assert second == first

    manifest = tmp_path / first.data_path.replace("data.parquet", "metadata.json")
    manifest.write_bytes(b'{"tampered":true}')
    with pytest.raises(ExperimentIntegrityError):
        service.publish_research_snapshot(
            namespace="datasets/demo",
            prefix="rds",
            identity_field="snapshot_id",
            frame=frame,
            metadata={"dataset_id": "demo", "row_count": 2},
            created_at="2026-12-01T00:00:00Z",
            extra_json_files={"build_report.json": {"row_count": 2}},
        )


def test_export_dataset_supports_csv_parquet_and_sqlite(tmp_path: Path) -> None:
    service = ResearchArtifactService(
        artifact_root=tmp_path,
        sqlite_export=sqlite_dataset_bytes,
    )
    frame = pl.DataFrame({"x": [1, 2], "y": [3.5, 4.5]})

    csv_receipt = service.export_dataset("exports/out.csv", frame, fmt="csv")
    assert csv_receipt["format"] == "csv"
    assert csv_receipt["row_count"] == 2
    assert (tmp_path / "exports/out.csv.manifest.json").exists()

    sqlite_receipt = service.export_dataset("exports/out.sqlite", frame, fmt="sqlite")
    assert sqlite_receipt["format"] == "sqlite"
    assert sqlite_receipt["table_name"] == "dataset"

    with pytest.raises(ResearchDatasetError):
        service.export_dataset("exports/bad.bin", frame, fmt="xml")  # ty: ignore[invalid-argument-type]
