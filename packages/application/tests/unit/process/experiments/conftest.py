"""Shared fixtures for model-candidate artifact publication/recovery tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest


@pytest.fixture
def memory_artifact_index(tmp_path: Path) -> Any:
    from packages.application.tests.unit.process.experiments._helpers import (
        MemoryArtifactIndex,
    )

    return MemoryArtifactIndex(tmp_path)


@pytest.fixture
def artifact_service(tmp_path: Path, memory_artifact_index: Any) -> Any:
    from ditto_analysis.research.artifact_service import ResearchArtifactService

    return ResearchArtifactService(
        artifact_root=tmp_path,
        indexed_artifact_root=tmp_path,
        artifact_reader=memory_artifact_index,
        artifact_writer=memory_artifact_index,
    )
