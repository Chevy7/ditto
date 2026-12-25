"""Package hygiene and runtime version governance tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from scripts.architecture import check_architecture_smells as _mod
from tooling.quality.package_hygiene import (
    check_cross_package_exports,
    check_dependency_isolation,
)


@pytest.mark.timeout(30)
def test_single_package_hygiene_passes() -> None:
    errors = [
        *check_dependency_isolation(Path.cwd()),
        *check_cross_package_exports(Path.cwd()),
    ]
    assert errors == [], "\n".join(errors)


def test_runtime_package_versions_removed() -> None:
    result: list[str] = _mod.check_runtime_package_versions_removed(Path.cwd())
    assert result == [], "\n".join(result)
