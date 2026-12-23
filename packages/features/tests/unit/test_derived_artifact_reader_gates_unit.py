"""#418 读侧诚实门禁：完成才可读＋身份漂移拒绝＋部分写入不可读."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from hashlib import sha256
from pathlib import Path

import polars as pl
import pytest
from ditto_features.errors import DerivedIntegrityError, DerivedVersionError
from ditto_features.materialization.provenance import SourceSnapshotProvenance
from ditto_features.models.derived import (
    DerivedCheckpointRecord,
    DerivedCheckpointStatus,
    DerivedPartitionRecord,
    DerivedRunRecord,
    DerivedSpecRecord,
    DerivedStateRecord,
    DerivedVersionRecord,
)
from ditto_features.services import DerivedArtifactReader
from ditto_features.storage.derived_artifact_writer import run_metadata_path


class _FakeCatalog:
    """协议级内存目录，只承载 reader 门禁所需事实."""

    def __init__(self, *, version_status: str = "published") -> None:
        spec = DerivedSpecRecord(
            derived_id="factor.momentum_1m",
            version=1,
            role="factor",
            materialization_profile="SERIES",
            spec_hash="hash-1",
            spec_json={"id": "factor.momentum_1m"},
            created_at="2026-10-04T10:00:00+08:00",
        )
        version = DerivedVersionRecord(
            derived_id=spec.derived_id,
            version=1,
            status=version_status,
            engine_version="unified-derived-v1",
            is_online=True,
            is_primary=True,
            created_at="2026-10-04T10:00:00+08:00",
            updated_at=None,
        )
        self._specs = {(spec.derived_id, spec.version): spec}
        self._versions = {(version.derived_id, version.version): version}
        self._states = {
            spec.derived_id: DerivedStateRecord(
                derived_id=spec.derived_id,
                active_version=1,
                coverage_start="2026-09-01",
                coverage_end="2026-09-30",
                watermark="2026-09-30",
                latest_run_id="drv-1",
                latest_run_status="SUCCESS",
                total_rows=2,
                updated_at="2026-10-04T10:00:00+08:00",
            )
        }
        self._checkpoints: dict[tuple[str, int, str], DerivedCheckpointRecord] = {}

    def get_latest_successful_run(
        self, derived_id: str, version: int
    ) -> DerivedRunRecord | None:
        raise AssertionError("reader gate tests must not query catalog runs")

    def get_run(
        self, derived_id: str, version: int, run_id: str
    ) -> DerivedRunRecord | None:
        # reader 门禁测试不触达 run 维度，误用即测试假设失效。
        raise AssertionError("reader gate tests must not query catalog runs")

    def list_partitions(
        self, derived_id: str, version: int, run_id: str
    ) -> list[DerivedPartitionRecord]:
        raise AssertionError("reader gate tests must not list catalog partitions")

    def get_spec(self, derived_id: str, version: int) -> DerivedSpecRecord | None:
        return self._specs.get((derived_id, version))

    def get_version(self, derived_id: str, version: int) -> DerivedVersionRecord | None:
        return self._versions.get((derived_id, version))

    def get_state(self, derived_id: str) -> DerivedStateRecord | None:
        return self._states.get(derived_id)

    def list_versions(self, derived_id: str) -> tuple[DerivedVersionRecord, ...]:
        return tuple(
            record
            for (record_derived_id, _), record in self._versions.items()
            if record_derived_id == derived_id
        )

    def list_checkpoints(
        self, derived_id: str, version: int
    ) -> tuple[DerivedCheckpointRecord, ...]:
        return tuple(
            record
            for (
                record_derived_id,
                record_version,
                _,
            ), record in self._checkpoints.items()
            if record_derived_id == derived_id and record_version == version
        )

    def put_checkpoint(self, record: DerivedCheckpointRecord) -> None:
        self._checkpoints[(record.derived_id, record.version, record.partition_key)] = (
            record
        )


def _write_partition(artifact_root: Path) -> Path:
    version_root = (
        artifact_root / "derived" / "artifacts" / "series" / "factor.momentum_1m" / "v1"
    )
    version_root.mkdir(parents=True, exist_ok=True)
    path = version_root / "2026.parquet"
    pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "trade_date": [date(2026, 9, 29), date(2026, 9, 30)],
            "value": [0.1, 0.2],
        }
    ).write_parquet(path)
    return path


def _complete_checkpoint(path: Path) -> DerivedCheckpointRecord:
    return DerivedCheckpointRecord(
        derived_id="factor.momentum_1m",
        version=1,
        partition_key="2026",
        status=DerivedCheckpointStatus.COMPLETE.value,
        rows_written=2,
        checksum=sha256(path.read_bytes()).hexdigest(),
        error_message=None,
        started_at="2026-10-04T10:00:00+08:00",
        completed_at="2026-10-04T10:00:01+08:00",
    )


def test_complete_published_partition_reads(tmp_path: Path) -> None:
    catalog = _FakeCatalog()
    path = _write_partition(tmp_path)
    catalog.put_checkpoint(_complete_checkpoint(path))
    reader = DerivedArtifactReader(catalog_service=catalog, artifact_root=tmp_path)
    frame = reader.read_frame(
        derived_id="factor.momentum_1m",
        version=1,
        start="2026-09-01",
        end="2026-09-30",
    )
    assert frame.height == 2


def test_unpublished_version_refused(tmp_path: Path) -> None:
    catalog = _FakeCatalog(version_status="draft")
    path = _write_partition(tmp_path)
    catalog.put_checkpoint(_complete_checkpoint(path))
    reader = DerivedArtifactReader(catalog_service=catalog, artifact_root=tmp_path)
    with pytest.raises(DerivedVersionError, match="not published"):
        reader.read_frame(
            derived_id="factor.momentum_1m",
            version=1,
            start="2026-09-01",
            end="2026-09-30",
        )


def test_partial_write_payload_committed_refused(tmp_path: Path) -> None:
    """部分写入（rename 后、COMPLETE 前）不可读."""
    catalog = _FakeCatalog()
    path = _write_partition(tmp_path)
    checkpoint = replace(
        _complete_checkpoint(path),
        status=DerivedCheckpointStatus.PAYLOAD_COMMITTED.value,
        completed_at=None,
    )
    catalog.put_checkpoint(checkpoint)
    reader = DerivedArtifactReader(catalog_service=catalog, artifact_root=tmp_path)
    with pytest.raises(DerivedIntegrityError, match="not COMPLETE"):
        reader.read_frame(
            derived_id="factor.momentum_1m",
            version=1,
            start="2026-09-01",
            end="2026-09-30",
        )


def test_missing_checkpoint_row_refused(tmp_path: Path) -> None:
    catalog = _FakeCatalog()
    _write_partition(tmp_path)
    reader = DerivedArtifactReader(catalog_service=catalog, artifact_root=tmp_path)
    with pytest.raises(DerivedIntegrityError, match="not COMPLETE"):
        reader.read_frame(
            derived_id="factor.momentum_1m",
            version=1,
            start="2026-09-01",
            end="2026-09-30",
        )


def test_checksum_drift_refused(tmp_path: Path) -> None:
    """身份漂移：同 artifact id 的文件内容与目录 checksum 不一致."""
    catalog = _FakeCatalog()
    path = _write_partition(tmp_path)
    catalog.put_checkpoint(_complete_checkpoint(path))
    tampered = pl.read_parquet(path).with_columns(pl.col("value") * 10.0)
    tampered.write_parquet(path)
    reader = DerivedArtifactReader(catalog_service=catalog, artifact_root=tmp_path)
    with pytest.raises(DerivedIntegrityError, match="checksum drift"):
        reader.read_frame(
            derived_id="factor.momentum_1m",
            version=1,
            start="2026-09-01",
            end="2026-09-30",
        )


def test_inflight_tmp_residue_not_globbed(tmp_path: Path) -> None:
    """#694：写入者唯一名 tmp 残留不匹配 *.parquet glob，无窗口读取不受污染.

    旧共享名 ``2026.tmp.parquet`` 会被无窗口 glob 命中并 fail closed；
    新命名 ``*.tmp`` 结尾使残留惰性化——读取只见到 checkpoint 完整的分区.
    """
    catalog = _FakeCatalog()
    path = _write_partition(tmp_path)
    catalog.put_checkpoint(_complete_checkpoint(path))
    (path.parent / "2026.parquet.12345-deadbeef.tmp").write_bytes(b"half-written")
    reader = DerivedArtifactReader(catalog_service=catalog, artifact_root=tmp_path)
    frame = reader.read_frame(derived_id="factor.momentum_1m", version=1)
    assert frame.height == 2


class _RunCatalog(_FakeCatalog):
    """Catalog stub returning one DerivedRunRecord for manifest gate tests."""

    def __init__(self, run: DerivedRunRecord) -> None:
        super().__init__()
        self._run = run

    def get_run(
        self, derived_id: str, version: int, run_id: str
    ) -> DerivedRunRecord | None:
        if (
            self._run.derived_id == derived_id
            and self._run.version == version
            and self._run.run_id == run_id
        ):
            return self._run
        return None


def _write_signed_run_metadata(
    artifact_root: Path,
    *,
    source_ids: list[str],
    data_version_id: str | None,
) -> DerivedRunRecord:
    provenance = SourceSnapshotProvenance.from_ids(source_ids)
    run = DerivedRunRecord(
        run_id="drv-lake-1",
        derived_id="factor.momentum_1m",
        version=1,
        mode="full",
        trigger="manual",
        request_start="2026-09-01",
        request_end="2026-09-30",
        compute_start="2026-09-01",
        compute_end="2026-09-30",
        source_snapshot_id=provenance.source_snapshot_id,
        status="SUCCESS",
        rows_written=2,
        partitions_written=("2026",),
        error_message=None,
        created_at="2026-10-04T10:00:00+08:00",
        started_at="2026-10-04T10:00:00+08:00",
        finished_at="2026-10-04T10:00:01+08:00",
    )
    unsigned_manifest: dict[str, object] = {
        "source_snapshot_id": provenance.source_snapshot_id,
        "source_snapshot_ids": list(provenance.source_snapshot_ids),
        "data_version_id": data_version_id,
    }
    manifest_hash = sha256(
        json.dumps(
            unsigned_manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
    ).hexdigest()
    manifest = {**unsigned_manifest, "manifest_hash": manifest_hash}
    payload = {
        "run_id": run.run_id,
        "derived_id": run.derived_id,
        "version": run.version,
        "coverage": {"start": run.request_start, "end": run.request_end},
        "input_snapshots": list(provenance.source_snapshot_ids),
        "publication": {
            "manifest_hash": manifest_hash,
            "compatibility_manifest": manifest,
        },
    }
    meta_path = run_metadata_path(
        artifact_root,
        profile="SERIES",
        derived_id=run.derived_id,
        version=run.version,
        run_id=run.run_id,
    )
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_bytes(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    return run


@pytest.mark.unit
def test_lake_v2_source_with_missing_data_version_id_fails_closed(
    tmp_path: Path,
) -> None:
    """#22: Non-empty lake-v2 source_snapshot_ids must reject data_version_id=None."""
    run = _write_signed_run_metadata(
        tmp_path,
        source_ids=["lake-v2:stock_daily:gen-7"],
        data_version_id=None,
    )
    reader = DerivedArtifactReader(
        catalog_service=_RunCatalog(run),
        artifact_root=tmp_path,
    )
    with pytest.raises(ValueError, match="derived run canonical identity mismatch"):
        reader.read_run_manifest(run.derived_id, run.version, run.run_id)


@pytest.mark.unit
def test_lake_v2_source_with_matching_and_mismatched_data_version_id(
    tmp_path: Path,
) -> None:
    """#22: Matching lake-v2 id passes; mismatched lake-v2 id fails closed."""
    ok_root = tmp_path / "ok"
    ok_run = _write_signed_run_metadata(
        ok_root,
        source_ids=["lake-v2:stock_daily:gen-7"],
        data_version_id="lake-v2:stock_daily:gen-7",
    )
    ok_reader = DerivedArtifactReader(
        catalog_service=_RunCatalog(ok_run),
        artifact_root=ok_root,
    )
    manifest = ok_reader.read_run_manifest(
        ok_run.derived_id, ok_run.version, ok_run.run_id
    )
    assert manifest is not None
    assert manifest["data_version_id"] == "lake-v2:stock_daily:gen-7"

    bad_root = tmp_path / "bad"
    bad_run = _write_signed_run_metadata(
        bad_root,
        source_ids=["lake-v2:stock_daily:gen-7"],
        data_version_id="lake-v2:stock_daily:gen-8",
    )
    bad_reader = DerivedArtifactReader(
        catalog_service=_RunCatalog(bad_run),
        artifact_root=bad_root,
    )
    with pytest.raises(ValueError, match="derived run canonical identity mismatch"):
        bad_reader.read_run_manifest(
            bad_run.derived_id, bad_run.version, bad_run.run_id
        )
