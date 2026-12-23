"""Unit tests for ResearchArtifactService."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import cast

import polars as pl
import pytest
from ditto_analysis.errors import ExperimentConflictError, ResearchDatasetError
from ditto_analysis.research.artifact_service import ResearchArtifactService
from polars.testing import assert_frame_equal


class TestReadParquet:
    def test_reads_parquet_file(self, tmp_path: Path) -> None:
        frame = pl.DataFrame({"a": [1, 2], "b": [3.0, 4.0]})
        frame.write_parquet(tmp_path / "data.parquet")

        service = ResearchArtifactService(artifact_root=tmp_path)
        result = service.read_parquet("data.parquet")

        assert_frame_equal(result, frame)

    def test_raises_for_missing_file(self, tmp_path: Path) -> None:
        service = ResearchArtifactService(artifact_root=tmp_path)
        with pytest.raises(FileNotFoundError, match=r"nonexistent\.parquet"):
            service.read_parquet("nonexistent.parquet")


class TestWriteParquet:
    def test_writes_parquet_and_creates_parent_dirs(self, tmp_path: Path) -> None:
        frame = pl.DataFrame({"x": [1, 2, 3]})

        service = ResearchArtifactService(artifact_root=tmp_path)
        service.write_parquet("deep/nested/dir/data.parquet", frame)

        written = tmp_path / "deep" / "nested" / "dir" / "data.parquet"
        assert written.exists()
        result = pl.read_parquet(written)
        assert_frame_equal(result, frame)

    def test_overwrites_existing_file(self, tmp_path: Path) -> None:
        pl.DataFrame({"x": [1]}).write_parquet(tmp_path / "data.parquet")

        updated = pl.DataFrame({"x": [2, 3]})
        service = ResearchArtifactService(artifact_root=tmp_path)
        service.write_parquet("data.parquet", updated)

        result = pl.read_parquet(tmp_path / "data.parquet")
        assert_frame_equal(result, updated)


class TestReadJson:
    def test_reads_json_file(self, tmp_path: Path) -> None:
        data = {"key": "value", "num": 42}
        (tmp_path / "meta.json").write_bytes(
            json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )

        service = ResearchArtifactService(artifact_root=tmp_path)
        result = service.read_json("meta.json")

        assert result == data

    def test_raises_for_missing_file(self, tmp_path: Path) -> None:
        service = ResearchArtifactService(artifact_root=tmp_path)
        with pytest.raises(FileNotFoundError, match=r"nonexistent\.json"):
            service.read_json("nonexistent.json")

    def test_raises_for_non_object_json(self, tmp_path: Path) -> None:
        (tmp_path / "list.json").write_bytes(
            json.dumps([1, 2, 3], ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        )

        service = ResearchArtifactService(artifact_root=tmp_path)
        with pytest.raises(ResearchDatasetError, match="expected JSON object"):
            service.read_json("list.json")


class TestWriteJson:
    def test_writes_json_and_creates_parent_dirs(self, tmp_path: Path) -> None:
        data = {"key": "value", "num": 42}

        service = ResearchArtifactService(artifact_root=tmp_path)
        service.write_json("deep/dir/meta.json", data)

        path = tmp_path / "deep" / "dir" / "meta.json"
        assert path.exists()
        loaded = json.loads(path.read_bytes())
        assert loaded == data

    def test_writes_sorted_keys(self, tmp_path: Path) -> None:
        service = ResearchArtifactService(artifact_root=tmp_path)
        service.write_json("meta.json", {"z": 1, "a": 2})

        loaded = json.loads((tmp_path / "meta.json").read_bytes())
        keys = list(loaded.keys())
        assert keys == ["a", "z"]


class TestExportDataset:
    """Tests for multi-format dataset export."""

    def test_export_parquet_default(self, tmp_path: Path) -> None:
        """Default format is parquet."""
        frame = pl.DataFrame({"a": [1, 2], "b": [3.0, 4.0]})

        service = ResearchArtifactService(artifact_root=tmp_path)
        service.export_dataset("out/data.parquet", frame)

        result = pl.read_parquet(tmp_path / "out" / "data.parquet")
        assert_frame_equal(result, frame)

    def test_export_csv(self, tmp_path: Path) -> None:
        """Export to CSV format."""
        frame = pl.DataFrame({"a": [1, 2], "b": [3.0, 4.0]})

        service = ResearchArtifactService(artifact_root=tmp_path)
        service.export_dataset("out/data.csv", frame, fmt="csv")

        result = pl.read_csv(tmp_path / "out" / "data.csv")
        assert_frame_equal(result, frame)

    def test_export_feather(self, tmp_path: Path) -> None:
        """Export to Feather (IPC) format."""
        frame = pl.DataFrame({"a": [1, 2], "b": [3.0, 4.0]})

        service = ResearchArtifactService(artifact_root=tmp_path)
        service.export_dataset("out/data.feather", frame, fmt="feather")

        result = pl.read_ipc(tmp_path / "out" / "data.feather")
        assert_frame_equal(result, frame)

    def test_export_creates_parent_directories(self, tmp_path: Path) -> None:
        """Parent directories are created automatically."""
        frame = pl.DataFrame({"x": [10]})

        service = ResearchArtifactService(artifact_root=tmp_path)
        service.export_dataset("deep/nested/data.csv", frame, fmt="csv")

        path = tmp_path / "deep" / "nested" / "data.csv"
        assert path.exists()

    def test_export_raises_for_unsupported_format(self, tmp_path: Path) -> None:
        """Unsupported format raises ResearchDatasetError."""
        frame = pl.DataFrame({"x": [1]})

        service = ResearchArtifactService(artifact_root=tmp_path)
        # 负向用例：fmt 为 Literal 导出格式白名单，非法值由运行时校验拒绝。
        exporter = cast("Callable[..., object]", service.export_dataset)
        with pytest.raises(ResearchDatasetError, match="unsupported format"):
            exporter("data.xlsx", frame, fmt="xlsx")

    def test_export_refuses_existing_different_file(self, tmp_path: Path) -> None:
        """Export conflicts preserve the existing file."""
        frame1 = pl.DataFrame({"x": [1]})
        frame1.write_csv(tmp_path / "data.csv")

        frame2 = pl.DataFrame({"x": [2, 3]})

        service = ResearchArtifactService(artifact_root=tmp_path)
        with pytest.raises(ExperimentConflictError):
            service.export_dataset("data.csv", frame2, fmt="csv")

        result = pl.read_csv(tmp_path / "data.csv")
        assert_frame_equal(result, frame1)
